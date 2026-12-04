"""One DB checkout and one session check per authenticated request, with the same auth rules.

The token check runs on the request's own DB session, and the last-seen middleware reuses
that result. Revoked, unverified and cross-family requests must still be refused.
Uses a disposable local database. Does not call Stripe, send email, or print tokens.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "e2e"))

from smoke_guard import (  # noqa: E402
    apply_safe_environment,
    assert_loaded_settings,
    assert_process_is_safe,
    smoke_db_path,
)
from verified_signup import signup_verified  # noqa: E402

_DB = smoke_db_path("balancewhiz-smoke-request-session.db")
_DB.parent.mkdir(parents=True, exist_ok=True)
for _extra in (_DB, Path(str(_DB) + "-wal"), Path(str(_DB) + "-shm")):
    if _extra.exists():
        _extra.unlink()

apply_safe_environment(_DB)
assert_process_is_safe(_DB)

sys.path.insert(0, str(ROOT / "backend"))
import app.main as main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402

assert_loaded_settings(
    database_url=main.settings.DATABASE_URL,
    env=main.settings.ENV,
    stripe_key=main.settings.STRIPE_SECRET_KEY,
    resend_key=main.settings.RESEND_API_KEY,
    smtp_host=main.settings.CONTACT_SMTP_HOST,
    db_filename=_DB.name,
)


def _email() -> str:
    return f"bw-smoke-{uuid.uuid4().hex[:12]}@example.com"


def _user(client: TestClient) -> tuple[str, int, int]:
    res = signup_verified(client, email=_email())
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    families = client.get("/api/families", headers=headers)
    assert families.status_code == 200, families.text
    return token, int(me.json()["user"]["id"]), int(families.json()[0]["id"])


def _protected(fid: int) -> list[tuple[str, str]]:
    return [
        ("GET", "/api/auth/me"),
        ("GET", "/api/families"),
        ("GET", f"/api/families/{fid}/accounts"),
        ("GET", f"/api/families/{fid}/calendar-month-daily?month=2026-12&mode=both"),
        ("GET", f"/api/families/{fid}/transactions?start_date=2026-11-01&end_date=2026-12-31"),
        ("GET", f"/api/families/{fid}/reconciled-days?month=2026-12"),
    ]


def _sql(stmt: str, **params) -> None:
    with main.engine.begin() as conn:
        conn.execute(text(stmt), params)


def _last_seen(user_id: int):
    with main.engine.connect() as conn:
        return conn.execute(text("SELECT last_seen_at FROM users WHERE id = :u"), {"u": user_id}).scalar()


def _wait_last_seen(user_id: int, timeout_s: float = 3.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = _last_seen(user_id)
        if value is not None:
            return value
        time.sleep(0.05)
    return None


def _forget_touch(user_id: int) -> None:
    with main._LAST_SEEN_LOCK:
        main._LAST_SEEN_TOUCHED.pop(user_id, None)
    _sql("UPDATE users SET last_seen_at = NULL WHERE id = :u", u=user_id)


def _public(client: TestClient, headers: dict):
    return client.post("/api/auth/check-email", headers=headers, json={"email": _email()})


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def test_one_checkout_and_one_session_check_per_request(client):
    token, _, fid = _user(client)
    headers = {"Authorization": f"Bearer {token}"}
    counts = {"checkout": 0, "session_check": 0}
    lock = threading.Lock()

    def on_checkout(*_args):
        with lock:
            counts["checkout"] += 1

    def on_execute(_conn, _cursor, statement, *_args):
        if statement.lower().lstrip().startswith("select users.session_version, users.email_verified_at"):
            with lock:
                counts["session_check"] += 1

    for method, path in _protected(fid):
        client.request(method, path, headers=headers)
    time.sleep(0.3)
    event.listen(main.engine, "checkout", on_checkout)
    event.listen(main.engine, "before_cursor_execute", on_execute)
    try:
        for method, path in _protected(fid):
            with lock:
                counts.update(checkout=0, session_check=0)
            res = client.request(method, path, headers=headers)
            assert res.status_code == 200, (path, res.text)
            assert counts == {"checkout": 1, "session_check": 1}, (path, counts)
    finally:
        event.remove(main.engine, "checkout", on_checkout)
        event.remove(main.engine, "before_cursor_execute", on_execute)
    assert main._request_auth.get() is None


def test_revoked_session_is_rejected_on_every_protected_route(client):
    token, user_id, fid = _user(client)
    headers = {"Authorization": f"Bearer {token}"}
    for method, path in _protected(fid):
        assert client.request(method, path, headers=headers).status_code == 200, path

    _sql("UPDATE users SET session_version = session_version + 1 WHERE id = :u", u=user_id)

    for method, path in _protected(fid):
        assert client.request(method, path, headers=headers).status_code == 401, path
        client.cookies.set("access_token", token)
        assert client.request(method, path).status_code == 401, path
        client.cookies.clear()
    created = client.post(
        f"/api/families/{fid}/accounts",
        headers=headers,
        json={"name": "Checking", "type": "checking", "starting_balance": "10.00", "starting_balance_date": "2026-12-01"},
    )
    assert created.status_code == 401
    assert main._decode_user_id_from_token_optional(token) is None


def test_unverified_email_is_still_rejected(client):
    token, user_id, fid = _user(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    _sql("UPDATE users SET email_verified_at = NULL WHERE id = :u", u=user_id)

    for method, path in _protected(fid):
        assert client.request(method, path, headers=headers).status_code == 401, path


def test_user_cannot_reach_another_family(client):
    token_a, _, fid_a = _user(client)
    token_b, _, fid_b = _user(client)
    headers_b = {"Authorization": f"Bearer {token_b}"}
    assert fid_a != fid_b
    for method, path in _protected(fid_a)[2:]:
        assert client.request(method, path, headers=headers_b).status_code == 403, path
    for method, path in _protected(fid_b)[2:]:
        assert client.request(method, path, headers=headers_b).status_code == 200, path
    created = client.post(
        f"/api/families/{fid_a}/accounts",
        headers=headers_b,
        json={"name": "Intruder", "type": "checking", "starting_balance": "1.00", "starting_balance_date": "2026-12-01"},
    )
    assert created.status_code == 403
    listed = client.get(f"/api/families/{fid_a}/accounts", headers={"Authorization": f"Bearer {token_a}"})
    assert listed.status_code == 200
    assert all(acc["name"] != "Intruder" for acc in listed.json())


def test_last_seen_updates_for_current_sessions_only(client):
    token, user_id, fid = _user(client)
    headers = {"Authorization": f"Bearer {token}"}

    _forget_touch(user_id)
    assert client.get(f"/api/families/{fid}/accounts", headers=headers).status_code == 200
    assert _wait_last_seen(user_id) is not None

    # A route that does not authenticate still records activity for a current session.
    _forget_touch(user_id)
    assert _public(client, headers).status_code == 200
    assert _wait_last_seen(user_id) is not None

    # A revoked session records nothing, on protected and unprotected routes alike.
    _sql("UPDATE users SET session_version = session_version + 1 WHERE id = :u", u=user_id)
    _forget_touch(user_id)
    assert client.get(f"/api/families/{fid}/accounts", headers=headers).status_code == 401
    assert _public(client, headers).status_code == 200
    time.sleep(0.5)
    assert _last_seen(user_id) is None
