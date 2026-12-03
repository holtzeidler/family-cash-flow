"""Create-retry protection (client_request_id) on the three create endpoints.

Uses a disposable local database.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
import uuid
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "e2e"))

from smoke_guard import (  # noqa: E402
    apply_safe_environment,
    assert_loaded_settings,
    assert_process_is_safe,
    smoke_db_path,
)
from verified_signup import signup_verified  # noqa: E402

_DB = smoke_db_path("balancewhiz-smoke-create-idempotency.db")
_DB.parent.mkdir(parents=True, exist_ok=True)
for _extra in (_DB, Path(str(_DB) + "-wal"), Path(str(_DB) + "-shm")):
    if _extra.exists():
        _extra.unlink()

apply_safe_environment(_DB)
assert_process_is_safe(_DB)

sys.path.insert(0, str(ROOT / "backend"))
from app import main as app_main  # noqa: E402
from app.main import Account, ExpectedTransaction, SessionLocal, Transaction, app, settings  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

assert_loaded_settings(
    database_url=settings.DATABASE_URL,
    env=settings.ENV,
    stripe_key=settings.STRIPE_SECRET_KEY,
    resend_key=settings.RESEND_API_KEY,
    smtp_host=settings.CONTACT_SMTP_HOST,
    db_filename=_DB.name,
)

PARALLEL = 12


def _key() -> str:
    return str(uuid.uuid4())


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _count(model, family_id: int) -> int:
    with SessionLocal() as db:
        return int(db.execute(select(func.count(model.id)).where(model.family_id == family_id)).scalar_one() or 0)


def _signup(email: str) -> tuple[TestClient, int]:
    client = TestClient(app)
    client.__enter__()
    created = signup_verified(client, email=email, password="SmokeOnly1!", first_name="Idem", last_name="Potent")
    assert created.status_code == 200, created.text
    return client, int(created.json()["family_id"])


def _account_body(name: str = "Checking", key: str | None = None) -> dict:
    body = {
        "name": name,
        "type": "checking",
        "starting_balance": "1000.00",
        "starting_balance_date": "2026-10-01",
    }
    if key is not None:
        body["client_request_id"] = key
    return body


def _tx_body(account_id: int | None = None, key: str | None = None, **over) -> dict:
    body = {"date": "2026-11-05", "description": "Coffee", "kind": "expense", "amount": "4.50"}
    body.update(over)
    if key is not None:
        body["client_request_id"] = key
    return body


def _expected_body(account_id: int, key: str | None = None, **over) -> dict:
    body = {
        "account_id": account_id,
        "start_date": "2026-11-05",
        "recurrence": "monthly",
        "description": "Rent",
        "kind": "expense",
        "amount": "900.00",
    }
    body.update(over)
    if key is not None:
        body["client_request_id"] = key
    return body


def _post_parallel(app_user_client: TestClient, path: str, body: dict, n: int = PARALLEL):
    """Fire n identical POSTs at once, each from its own client sharing the session cookies."""
    cookies = dict(app_user_client.cookies)
    results: list = [None] * n
    barrier = threading.Barrier(n)

    def worker(i: int) -> None:
        with TestClient(app) as c:
            c.cookies.update(cookies)
            barrier.wait()
            results[i] = c.post(path, json=body)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


# --- create endpoints -------------------------------------------------------------------


def test_account_lost_response_retry_returns_original_and_one_row():
    client, fam = _signup("bw-idem-acct@example.com")
    key = _key()
    first = client.post(f"/api/families/{fam}/accounts", json=_account_body(key=key))
    assert first.status_code == 200, first.text
    retry = client.post(f"/api/families/{fam}/accounts", json=_account_body(key=key))
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert set(first.json()) == {"id", "name", "type", "starting_balance", "starting_balance_date"}
    assert _count(Account, fam) == 1


def test_transaction_lost_response_retry_returns_original_and_one_row():
    client, fam = _signup("bw-idem-tx@example.com")
    assert client.post(f"/api/families/{fam}/accounts", json=_account_body()).status_code == 200
    key = _key()
    first = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key))
    assert first.status_code == 200, first.text
    retry = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key))
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert "client_request_id" not in first.json()
    assert _count(Transaction, fam) == 1
    history = client.get(f"/api/families/{fam}/transactions/{first.json()['id']}/history")
    if history.status_code == 200:
        items = history.json() if isinstance(history.json(), list) else history.json().get("items", [])
        assert len(items) <= 1


def test_expected_transaction_lost_response_retry_returns_original_and_one_row():
    client, fam = _signup("bw-idem-exp@example.com")
    account_id = int(client.post(f"/api/families/{fam}/accounts", json=_account_body()).json()["id"])
    key = _key()
    first = client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, key))
    assert first.status_code == 200, first.text
    retry = client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, key))
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert _count(ExpectedTransaction, fam) == 1


def test_concurrent_duplicates_create_exactly_one_row_without_500s():
    client, fam = _signup("bw-idem-conc@example.com")

    acct_key = _key()
    res = _post_parallel(client, f"/api/families/{fam}/accounts", _account_body(key=acct_key))
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(Account, fam) == 1
    account_id = int(res[0].json()["id"])

    tx_key = _key()
    res = _post_parallel(client, f"/api/families/{fam}/transactions", _tx_body(key=tx_key))
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(Transaction, fam) == 1

    exp_key = _key()
    res = _post_parallel(client, f"/api/families/{fam}/expected-transactions", _expected_body(account_id, exp_key))
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(ExpectedTransaction, fam) == 1


def test_separate_submissions_with_identical_content_are_both_created():
    client, fam = _signup("bw-idem-coffee@example.com")
    account_id = int(client.post(f"/api/families/{fam}/accounts", json=_account_body()).json()["id"])
    a = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=_key()))
    b = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=_key()))
    assert a.status_code == b.status_code == 200
    assert a.json()["id"] != b.json()["id"]
    assert _count(Transaction, fam) == 2

    e1 = client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, _key()))
    e2 = client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, _key()))
    assert e1.status_code == e2.status_code == 200 and e1.json()["id"] != e2.json()["id"]
    assert _count(ExpectedTransaction, fam) == 2

    a1 = client.post(f"/api/families/{fam}/accounts", json=_account_body("Savings", _key()))
    a2 = client.post(f"/api/families/{fam}/accounts", json=_account_body("Savings", _key()))
    assert a1.status_code == a2.status_code == 200 and a1.json()["id"] != a2.json()["id"]
    assert _count(Account, fam) == 3


def test_same_key_with_different_payload_is_409_and_writes_nothing():
    client, fam = _signup("bw-idem-409@example.com")
    account_id = int(client.post(f"/api/families/{fam}/accounts", json=_account_body()).json()["id"])

    key = _key()
    assert client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key)).status_code == 200
    for changed in ({"amount": "9.99"}, {"date": "2026-11-06"}, {"kind": "income"}, {"description": "Tea"}):
        r = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key, **changed))
        assert r.status_code == 409, (changed, r.text)
    assert _count(Transaction, fam) == 1

    ekey = _key()
    assert client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, ekey)).status_code == 200
    for changed in ({"amount": "901.00"}, {"recurrence": "weekly"}, {"start_date": "2026-11-20"}):
        r = client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, ekey, **changed))
        assert r.status_code == 409, (changed, r.text)
    assert _count(ExpectedTransaction, fam) == 1

    akey = _key()
    assert client.post(f"/api/families/{fam}/accounts", json=_account_body("Main", akey)).status_code == 200
    bad = _account_body("Main", akey)
    bad["starting_balance"] = "2000.00"
    assert client.post(f"/api/families/{fam}/accounts", json=bad).status_code == 409
    assert client.post(f"/api/families/{fam}/accounts", json=_account_body("Other name", akey)).status_code == 409
    assert _count(Account, fam) == 2


def test_family_isolation_for_keys_and_denials():
    client_a, fam_a = _signup("bw-idem-iso-a@example.com")
    client_b, fam_b = _signup("bw-idem-iso-b@example.com")
    acct_a = int(client_a.post(f"/api/families/{fam_a}/accounts", json=_account_body()).json()["id"])
    acct_b = int(client_b.post(f"/api/families/{fam_b}/accounts", json=_account_body()).json()["id"])

    shared = _key()
    ta = client_a.post(f"/api/families/{fam_a}/transactions", json=_tx_body(key=shared, description="A only", amount="11.00"))
    tb = client_b.post(f"/api/families/{fam_b}/transactions", json=_tx_body(key=shared, description="B only", amount="22.00"))
    assert ta.status_code == tb.status_code == 200
    assert ta.json()["id"] != tb.json()["id"]
    assert ta.json()["description"] == "A only" and tb.json()["description"] == "B only"
    assert _count(Transaction, fam_a) == 1 and _count(Transaction, fam_b) == 1

    ea = client_a.post(f"/api/families/{fam_a}/expected-transactions", json=_expected_body(acct_a, shared, description="A rent"))
    eb = client_b.post(f"/api/families/{fam_b}/expected-transactions", json=_expected_body(acct_b, shared, description="B rent"))
    assert ea.status_code == eb.status_code == 200 and ea.json()["id"] != eb.json()["id"]

    xa = client_a.post(f"/api/families/{fam_a}/accounts", json=_account_body("A2", shared))
    xb = client_b.post(f"/api/families/{fam_b}/accounts", json=_account_body("B2", shared))
    assert xa.status_code == xb.status_code == 200 and xa.json()["id"] != xb.json()["id"]

    before_a = (_count(Transaction, fam_a), _count(ExpectedTransaction, fam_a), _count(Account, fam_a))
    # B posting into A's family with A's key: denied before any lookup, no data in the body, nothing written.
    denied_tx = client_b.post(f"/api/families/{fam_a}/transactions", json=_tx_body(key=shared, description="A only", amount="11.00"))
    denied_ex = client_b.post(
        f"/api/families/{fam_a}/expected-transactions", json=_expected_body(acct_a, shared, description="A rent")
    )
    denied_ac = client_b.post(f"/api/families/{fam_a}/accounts", json=_account_body("A2", shared))
    for r in (denied_tx, denied_ex, denied_ac):
        assert r.status_code in (403, 404), r.text
        assert "A only" not in r.text and "A rent" not in r.text
    assert (_count(Transaction, fam_a), _count(ExpectedTransaction, fam_a), _count(Account, fam_a)) == before_a

    # Signed-out callers keep getting 401 even with a known key.
    with TestClient(app) as anon:
        assert anon.post(f"/api/families/{fam_a}/transactions", json=_tx_body(key=shared)).status_code == 401


def test_invalid_key_is_422_and_keyless_behaviour_is_unchanged():
    client, fam = _signup("bw-idem-nokey@example.com")
    account_id = int(client.post(f"/api/families/{fam}/accounts", json=_account_body()).json()["id"])
    for bad in ("short", "x" * 65, "has spaces in it 1234567", "bad/chars/in/key/1234"):
        assert client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=bad)).status_code == 422
        assert client.post(f"/api/families/{fam}/accounts", json=_account_body(key=bad)).status_code == 422
        assert client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id, bad)).status_code == 422
    assert _count(Transaction, fam) == 0

    # No key: each call creates a row, exactly as before (including many NULLs in the unique index).
    for _ in range(3):
        assert client.post(f"/api/families/{fam}/transactions", json=_tx_body()).status_code == 200
        assert client.post(f"/api/families/{fam}/expected-transactions", json=_expected_body(account_id)).status_code == 200
        assert client.post(f"/api/families/{fam}/accounts", json=_account_body("Extra")).status_code == 200
    assert _count(Transaction, fam) == 3
    assert _count(ExpectedTransaction, fam) == 3
    assert _count(Account, fam) == 4

    # Explicit null is the same as absent.
    explicit = _tx_body()
    explicit["client_request_id"] = None
    assert client.post(f"/api/families/{fam}/transactions", json=explicit).status_code == 200
    assert _count(Transaction, fam) == 4


def test_failed_first_attempt_leaves_key_usable_and_validation_still_runs():
    client, fam = _signup("bw-idem-fail@example.com")
    assert client.post(f"/api/families/{fam}/accounts", json=_account_body()).status_code == 200
    key = _key()
    bad = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key, category_id=999999))
    assert bad.status_code == 400
    assert _count(Transaction, fam) == 0
    ok = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=key))
    assert ok.status_code == 200
    assert _count(Transaction, fam) == 1


def test_put_routes_ignore_the_optional_field():
    client, fam = _signup("bw-idem-put@example.com")
    assert client.post(f"/api/families/{fam}/accounts", json=_account_body()).status_code == 200
    tx = client.post(f"/api/families/{fam}/transactions", json=_tx_body(key=_key())).json()
    body = _tx_body(key=_key(), amount="5.00")
    updated = client.put(f"/api/families/{fam}/transactions/{tx['id']}", json=body)
    assert updated.status_code == 200, updated.text
    assert _money(updated.json()["amount"]) == Decimal("5.00")
    with SessionLocal() as db:
        row = db.get(Transaction, int(tx["id"]))
        assert row.client_request_id is not None and row.client_request_id != body["client_request_id"]


# --- startup DDL --------------------------------------------------------------------------


def test_startup_ddl_is_idempotent_and_upgrades_a_legacy_schema(tmp_path, monkeypatch):
    app_main._ensure_client_request_id_columns()
    app_main._ensure_client_request_id_columns()

    legacy = tmp_path / "legacy.db"
    con = sqlite3.connect(legacy)
    for table in ("transactions", "expected_transactions", "accounts"):
        con.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, family_id INTEGER NOT NULL)")
        con.execute(f"INSERT INTO {table} (family_id) VALUES (1)")
        con.execute(f"INSERT INTO {table} (family_id) VALUES (1)")
    con.commit()
    con.close()

    from sqlalchemy import create_engine

    legacy_engine = create_engine(f"sqlite:///{legacy}")
    monkeypatch.setattr(app_main, "engine", legacy_engine)
    for _ in range(2):
        app_main._ensure_client_request_id_columns()

    con = sqlite3.connect(legacy)
    for table in ("transactions", "expected_transactions", "accounts"):
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
        assert "client_request_id" in cols
        idx = {r[1]: r[2] for r in con.execute(f"PRAGMA index_list({table})")}
        assert idx.get(f"uq_{table}_family_request_id") == 1
        assert con.execute(f"SELECT COUNT(*) FROM {table} WHERE client_request_id IS NULL").fetchone()[0] == 2
    con.close()


# --- onboarding evidence (no key needed) ---------------------------------------------------


def test_onboarding_complete_is_safe_to_repeat_and_to_race():
    from app.main import FamilyMember

    client = TestClient(app)
    client.__enter__()
    first = signup_verified(client, email="bw-idem-onb@example.com", password="SmokeOnly1!")
    assert first.status_code == 200, first.text
    fam = int(first.json()["family_id"])
    for _ in range(3):
        again = client.post("/api/auth/onboarding/complete", json={})
        assert again.status_code == 200, again.text
        assert int(again.json()["family_id"]) == fam

    racer = TestClient(app)
    racer.__enter__()
    started = signup_verified(racer, email="bw-idem-onb-race@example.com", password="SmokeOnly1!", finish=False)
    assert started.status_code == 200, started.text
    cookies = dict(racer.cookies)
    results: list = [None] * 8
    barrier = threading.Barrier(8)

    def worker(i: int) -> None:
        with TestClient(app) as c:
            c.cookies.update(cookies)
            barrier.wait()
            results[i] = c.post("/api/auth/onboarding/complete", json={})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    codes = [r.status_code for r in results]
    assert all(c in (200, 409) for c in codes), codes
    ok = [r for r in results if r.status_code == 200]
    assert ok, codes
    assert len({int(r.json()["family_id"]) for r in ok}) == 1
    with SessionLocal() as db:
        from app.main import User

        uid = int(db.execute(select(User.id).where(User.email == "bw-idem-onb-race@example.com")).scalar_one())
        owned = int(db.execute(select(func.count(FamilyMember.family_id)).where(FamilyMember.user_id == uid)).scalar_one())
    assert owned == 1


# --- convert one-time to recurring (replace_transaction_id) ------------------------------


def _convert_scenario(email: str):
    """One-time $200 'Gym' on Nov 20 against a $1,000 start: Nov 20 and Dec 20 both end $800."""
    client, fam = _signup(email)
    account_id = int(client.post(f"/api/families/{fam}/accounts", json=_account_body()).json()["id"])
    created = client.post(
        f"/api/families/{fam}/transactions",
        json={"date": "2026-11-20", "kind": "expense", "amount": "200.00", "description": "Gym"},
    )
    assert created.status_code == 200, created.text
    return client, fam, account_id, int(created.json()["id"])


def _convert_body(account_id: int, key: str | None = None, **over) -> dict:
    return _expected_body(account_id, key, start_date="2026-11-20", amount="200.00", description="Gym", **over)


def _convert_state(client: TestClient, fam: int):
    """(one-time Gym rows, Gym series, Nov 20 end, Dec 20 end) as persisted."""
    rows = client.get(f"/api/families/{fam}/transactions", params={"month": "2026-11"}).json()["items"]
    series = client.get(f"/api/families/{fam}/expected-transactions").json()
    nov = client.get(f"/api/families/{fam}/calendar-month-daily", params={"month": "2026-11"}).json()["days"]
    dec = client.get(f"/api/families/{fam}/calendar-month-daily", params={"month": "2026-12"}).json()["days"]
    nov_end = next(d["end"] for d in nov if d["date"] == "2026-11-20")
    dec_end = next(d["end"] for d in dec if d["date"] == "2026-12-20")
    return (
        len([t for t in rows if t["description"] == "Gym"]),
        len([e for e in series if e["description"] == "Gym"]),
        _money(nov_end),
        _money(dec_end),
    )


def _history_actions(client: TestClient, fam: int, subject_type: str, subject_id: int) -> list[str]:
    res = client.get(
        f"/api/families/{fam}/transaction-history",
        params={"subject_type": subject_type, "subject_id": subject_id},
    )
    assert res.status_code == 200, res.text
    return [e["action"] for e in res.json()["events"]]


UNCHANGED = (1, 0, Decimal("800.00"), Decimal("800.00"))
CONVERTED = (0, 1, Decimal("800.00"), Decimal("600.00"))


def test_convert_one_time_to_recurring_in_one_call():
    client, fam, account_id, tx_id = _convert_scenario("bw-c2-success@example.com")
    assert _convert_state(client, fam) == UNCHANGED
    res = client.post(
        f"/api/families/{fam}/expected-transactions", json=_convert_body(account_id, _key(), replace_transaction_id=tx_id)
    )
    assert res.status_code == 200, res.text
    assert _convert_state(client, fam) == CONVERTED
    assert "deleted" in _history_actions(client, fam, "transaction", tx_id)
    assert "created" in _history_actions(client, fam, "expected_series", res.json()["id"])


def test_convert_with_missing_or_other_familys_transaction_is_404_and_creates_nothing():
    other_client, other_fam, _other_account, other_tx_id = _convert_scenario("bw-c2-other@example.com")
    client, fam, account_id, tx_id = _convert_scenario("bw-c2-mine@example.com")
    for bad_id in (tx_id + 9999, other_tx_id):
        res = client.post(
            f"/api/families/{fam}/expected-transactions",
            json=_convert_body(account_id, _key(), replace_transaction_id=bad_id),
        )
        assert res.status_code == 404, res.text
    assert _convert_state(client, fam) == UNCHANGED
    assert _convert_state(other_client, other_fam) == UNCHANGED


def test_failed_conversion_keeps_the_one_time_row_and_creates_no_series(monkeypatch):
    from app import transaction_history

    client, fam, account_id, tx_id = _convert_scenario("bw-c2-fail@example.com")
    quiet = TestClient(app, raise_server_exceptions=False)
    quiet.__enter__()
    quiet.cookies.update(dict(client.cookies))
    real = transaction_history.on_transaction_deleted

    def stage_then_fail(db, *args, **kwargs):
        real(db, *args, **kwargs)
        db.flush()
        raise RuntimeError("induced failure after the series is staged")

    key = _key()
    monkeypatch.setattr(transaction_history, "on_transaction_deleted", stage_then_fail)
    failed = quiet.post(
        f"/api/families/{fam}/expected-transactions", json=_convert_body(account_id, key, replace_transaction_id=tx_id)
    )
    assert failed.status_code == 500
    assert _convert_state(client, fam) == UNCHANGED
    assert _history_actions(client, fam, "transaction", tx_id) == ["created"]
    monkeypatch.undo()
    retry = client.post(
        f"/api/families/{fam}/expected-transactions", json=_convert_body(account_id, key, replace_transaction_id=tx_id)
    )
    assert retry.status_code == 200, retry.text
    assert _convert_state(client, fam) == CONVERTED


def test_identical_retry_after_a_converted_transaction_replays_the_original():
    client, fam, account_id, tx_id = _convert_scenario("bw-c2-replay@example.com")
    body = _convert_body(account_id, _key(), replace_transaction_id=tx_id)
    first = client.post(f"/api/families/{fam}/expected-transactions", json=body)
    assert first.status_code == 200, first.text
    retry = client.post(f"/api/families/{fam}/expected-transactions", json=body)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    changed = client.post(f"/api/families/{fam}/expected-transactions", json={**body, "amount": "250.00"})
    assert changed.status_code == 409, changed.text
    assert _convert_state(client, fam) == CONVERTED


def test_concurrent_identical_conversions_create_one_series_and_no_errors():
    client, fam, account_id, tx_id = _convert_scenario("bw-c2-race@example.com")
    body = _convert_body(account_id, _key(), replace_transaction_id=tx_id)
    res = _post_parallel(client, f"/api/families/{fam}/expected-transactions", body)
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _convert_state(client, fam) == CONVERTED


def test_create_without_replace_field_behaves_as_before_and_put_ignores_it():
    client, fam, account_id, tx_id = _convert_scenario("bw-c2-noflag@example.com")
    res = client.post(f"/api/families/{fam}/expected-transactions", json=_convert_body(account_id, _key()))
    assert res.status_code == 200, res.text
    assert _convert_state(client, fam) == (1, 1, Decimal("800.00"), Decimal("600.00"))
    updated = client.put(
        f"/api/families/{fam}/expected-transactions/{res.json()['id']}",
        json=_convert_body(account_id, replace_transaction_id=tx_id),
    )
    assert updated.status_code == 200, updated.text
    assert _convert_state(client, fam)[0] == 1
