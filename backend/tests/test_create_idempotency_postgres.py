"""Create-retry protection on a real PostgreSQL: the startup DDL on populated tables, and true concurrency.

Runs only when TEST_POSTGRES_URL points at a local server (CI uses a throwaway postgres
service). It creates and drops its own scratch database, so it can run next to the
empty-database startup test. Refuses any non-local host.
"""

from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest

ROOT = Path(__file__).resolve().parents[2]
_URL = (os.environ.get("TEST_POSTGRES_URL") or "").strip()

if not _URL:
    pytest.skip("TEST_POSTGRES_URL is not set", allow_module_level=True)
if urlparse(_URL).hostname not in ("localhost", "127.0.0.1"):
    raise SystemExit("Refusing: TEST_POSTGRES_URL must be a local database.")

import psycopg  # noqa: E402

_SCRATCH = "bw_idem_" + uuid.uuid4().hex[:10]
_parsed = urlparse(_URL)
_ADMIN = _URL.replace("postgresql+psycopg://", "postgresql://")
with psycopg.connect(_ADMIN, autocommit=True) as _c:
    _c.execute(f'CREATE DATABASE "{_SCRATCH}"')
_SCRATCH_URL = urlunparse(_parsed._replace(path="/" + _SCRATCH))

sys.path.insert(0, str(ROOT / "e2e"))
from smoke_guard import apply_safe_environment, smoke_db_path  # noqa: E402
from verified_signup import signup_verified  # noqa: E402

apply_safe_environment(smoke_db_path("balancewhiz-smoke-postgres-unused.db"))
os.environ["DATABASE_URL"] = _SCRATCH_URL

sys.path.insert(0, str(ROOT / "backend"))
import app.main as main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select, text  # noqa: E402

assert main.settings.DATABASE_URL.startswith("postgresql+psycopg://")
assert _SCRATCH in main.settings.DATABASE_URL

TABLES = ("transactions", "expected_transactions", "accounts")
PARALLEL = 16


def teardown_module(module):
    main.engine.dispose()
    with psycopg.connect(_ADMIN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{_SCRATCH}" WITH (FORCE)')


def _index_names(table: str) -> set[str]:
    with main.engine.connect() as conn:
        rows = conn.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = :t"), {"t": table}).fetchall()
    return {r[0] for r in rows}


def _count(model, family_id: int) -> int:
    with main.SessionLocal() as db:
        return int(db.execute(select(func.count(model.id)).where(model.family_id == family_id)).scalar_one() or 0)


def _post_parallel(cookies, path, body, n=PARALLEL):
    results = [None] * n
    barrier = threading.Barrier(n)
    clients = []
    for _ in range(n):
        c = TestClient(main.app)
        c.__enter__()
        c.cookies.update(cookies)
        clients.append(c)

    def worker(i):
        try:
            barrier.wait(timeout=30)
            results[i] = clients[i].post(path, json=body)
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for c in clients:
        c.__exit__(None, None, None)
    return results


@pytest.fixture(scope="module")
def started():
    main.startup_populate_schema()


def test_startup_ddl_upgrades_populated_tables_and_is_idempotent(started):
    client = TestClient(main.app)
    client.__enter__()
    created = signup_verified(client, email="bw-idem-pg-ddl@example.com", password="SmokeOnly1!")
    assert created.status_code == 200, created.text
    fam = int(created.json()["family_id"])
    acct = client.post(
        f"/api/families/{fam}/accounts",
        json={"name": "Checking", "type": "checking", "starting_balance": "100.00", "starting_balance_date": "2026-10-01"},
    )
    assert acct.status_code == 200, acct.text
    for _ in range(2):
        r = client.post(
            f"/api/families/{fam}/transactions",
            json={"date": "2026-11-05", "description": "Pre-existing duplicate", "kind": "expense", "amount": "5.00"},
        )
        assert r.status_code == 200, r.text

    # Put the schema back to its pre-change shape while the rows exist, then boot again.
    with main.engine.begin() as conn:
        for table in TABLES:
            conn.execute(text(f"DROP INDEX IF EXISTS uq_{table}_family_request_id"))
            conn.execute(text(f"ALTER TABLE {table} DROP COLUMN client_request_id"))
    for _ in range(2):
        main.startup_populate_schema()

    with main.engine.connect() as conn:
        for table in TABLES:
            col = conn.execute(
                text(
                    "SELECT is_nullable, character_maximum_length, column_default FROM information_schema.columns "
                    "WHERE table_name = :t AND column_name = 'client_request_id'"
                ),
                {"t": table},
            ).one()
            assert tuple(col) == ("YES", 64, None)
            idx = conn.execute(
                text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": f"uq_{table}_family_request_id"}
            ).scalar_one()
            assert "UNIQUE" in idx and "(family_id, client_request_id)" in idx
        nulls = conn.execute(text("SELECT COUNT(*) FROM transactions WHERE client_request_id IS NULL")).scalar_one()
        assert nulls == 2
    assert _count(main.Transaction, fam) == 2


def test_concurrent_same_key_creates_one_row_on_postgres(started):
    client = TestClient(main.app)
    client.__enter__()
    created = signup_verified(client, email="bw-idem-pg-conc@example.com", password="SmokeOnly1!")
    assert created.status_code == 200, created.text
    fam = int(created.json()["family_id"])
    cookies = dict(client.cookies)

    res = _post_parallel(
        cookies,
        f"/api/families/{fam}/accounts",
        {
            "name": "Checking",
            "type": "checking",
            "starting_balance": "500.00",
            "starting_balance_date": "2026-10-01",
            "client_request_id": str(uuid.uuid4()),
        },
    )
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(main.Account, fam) == 1
    account_id = int(res[0].json()["id"])

    res = _post_parallel(
        cookies,
        f"/api/families/{fam}/transactions",
        {
            "date": "2026-11-05",
            "description": "Coffee",
            "kind": "expense",
            "amount": "4.50",
            "client_request_id": str(uuid.uuid4()),
        },
    )
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(main.Transaction, fam) == 1

    res = _post_parallel(
        cookies,
        f"/api/families/{fam}/expected-transactions",
        {
            "account_id": account_id,
            "start_date": "2026-11-05",
            "recurrence": "monthly",
            "description": "Rent",
            "kind": "expense",
            "amount": "900.00",
            "client_request_id": str(uuid.uuid4()),
        },
    )
    assert [r.status_code for r in res] == [200] * PARALLEL, [r.text for r in res if r.status_code != 200]
    assert len({r.json()["id"] for r in res}) == 1
    assert _count(main.ExpectedTransaction, fam) == 1

    # Different keys with identical content are separate entries.
    body = {"date": "2026-11-05", "description": "Coffee", "kind": "expense", "amount": "4.50"}
    a = client.post(f"/api/families/{fam}/transactions", json={**body, "client_request_id": str(uuid.uuid4())})
    b = client.post(f"/api/families/{fam}/transactions", json={**body, "client_request_id": str(uuid.uuid4())})
    assert a.status_code == b.status_code == 200 and a.json()["id"] != b.json()["id"]
    assert _count(main.Transaction, fam) == 3
