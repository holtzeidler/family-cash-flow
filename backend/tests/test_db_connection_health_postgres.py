"""Pooled PostgreSQL connection health: recovery after a stale/terminated backend.

Runs only when TEST_POSTGRES_URL points at a local server (CI uses a throwaway postgres
service). Creates and drops its own scratch database so it can run alongside the other
Postgres tests. Refuses any non-local host.
"""

from __future__ import annotations

import os
import sys
import time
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

_SCRATCH = "bw_connhealth_" + uuid.uuid4().hex[:10]
_parsed = urlparse(_URL)
_ADMIN = _URL.replace("postgresql+psycopg://", "postgresql://")
with psycopg.connect(_ADMIN, autocommit=True) as _c:
    _c.execute(f'CREATE DATABASE "{_SCRATCH}"')
_SCRATCH_URL = urlunparse(_parsed._replace(path="/" + _SCRATCH))

sys.path.insert(0, str(ROOT / "e2e"))
from smoke_guard import apply_safe_environment, smoke_db_path  # noqa: E402

apply_safe_environment(smoke_db_path("balancewhiz-smoke-postgres-unused.db"))
os.environ["DATABASE_URL"] = _SCRATCH_URL

sys.path.insert(0, str(ROOT / "backend"))
import app.main as main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

assert main.settings.DATABASE_URL.startswith("postgresql+psycopg://")
assert _SCRATCH in main.settings.DATABASE_URL


def teardown_module(module):
    main.engine.dispose()
    with psycopg.connect(_ADMIN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{_SCRATCH}" WITH (FORCE)')


def _terminate_backend_and_wait(pid: int, timeout_s: float = 5.0) -> None:
    with psycopg.connect(_ADMIN, autocommit=True) as admin:
        terminated = admin.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone()[0]
        assert terminated is True, f"pg_terminate_backend({pid}) returned {terminated!r}"
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            still_alive = admin.execute(
                "SELECT 1 FROM pg_stat_activity WHERE pid = %s",
                (pid,),
            ).fetchone()
            if still_alive is None:
                return
            time.sleep(0.05)
    raise AssertionError(f"PostgreSQL backend pid={pid} did not terminate within {timeout_s}s")


@pytest.fixture(scope="module")
def started():
    main.startup_populate_schema()


def test_app_engine_pool_health_settings(started):
    assert main.engine.pool._pre_ping is True
    assert main.engine.pool._recycle == 240
    # Pool sizes stay at SQLAlchemy defaults (not modified by this fix).
    assert main.engine.pool.size() == 5
    assert main.engine.pool._max_overflow == 10


def test_pooled_connection_recovers_after_backend_terminated(started):
    with TestClient(main.app) as client:
        # Reset the pool so exactly one known idle connection is checked in.
        main.engine.dispose()
        with main.engine.connect() as conn:
            stale_pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())

        assert main.engine.pool.checkedin() == 1
        assert main.engine.pool.checkedout() == 0

        _terminate_backend_and_wait(stale_pid)

        # Next request checks out the stale connection; pool_pre_ping invalidates
        # and replaces it transparently before executing the query.
        resp = client.post(
            "/api/auth/check-email",
            json={"email": "stale-pool-recovery@example.com"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"exists": False}

        with main.engine.connect() as conn:
            fresh_pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
        assert fresh_pid != stale_pid


def test_without_pre_ping_stale_pooled_connection_fails(started):
    unhardened = create_engine(main.settings.DATABASE_URL, pool_pre_ping=False)
    try:
        with unhardened.connect() as conn:
            stale_pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())

        assert unhardened.pool.checkedin() == 1
        assert unhardened.pool.checkedout() == 0

        _terminate_backend_and_wait(stale_pid)

        with pytest.raises(OperationalError):
            with unhardened.connect() as conn:
                conn.execute(text("SELECT 1"))
    finally:
        unhardened.dispose()
