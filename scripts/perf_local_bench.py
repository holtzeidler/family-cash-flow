#!/usr/bin/env python3
"""
Local multi-scale and concurrency benchmark runner.

Seeds disposable SQLite databases with synthetic data, starts a loopback-only uvicorn
per dataset, and measures latency, concurrency ramps, and an event-loop blocking probe.
Never contacts any remote host and never reads real credentials: the JWT secret and
bench user password are random per run. SQLite is not Neon Postgres, so absolute
numbers do not transfer to deployed environments.

Usage:  python3 scripts/perf_local_bench.py
Env:    BW_PERF_DEPS_DIR  optional extra site-packages dir (e.g. pip --target install)
        BW_PERF_WORK_DIR  optional work dir (default: fresh temp dir, removed on success)
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import random
import shutil
import socket
import statistics
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
DEPS_DIR = os.environ.get("BW_PERF_DEPS_DIR", "")
sys.path.insert(0, str(SCRIPTS_DIR))
if DEPS_DIR:
    sys.path.insert(0, DEPS_DIR)
sys.path.insert(0, str(BACKEND_DIR))

from perf_load_test import (
    JourneyRunner,
    SyncHttpSession,
    build_month_list,
    percentile,
    read_proc_sample,
    run_stage,
)


WORK_DIR = Path(os.environ.get("BW_PERF_WORK_DIR") or tempfile.mkdtemp(prefix="bw-perf-bench-"))
DB_ROOT = WORK_DIR / "dbs"
OUT_JSON = WORK_DIR / "results.json"

TEST_EMAIL = "perf-bench@example.com"
TEST_PASSWORD = secrets.token_urlsafe(18)
JWT_SECRET = secrets.token_urlsafe(32)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


SEED_WORKER_CODE = r"""
import json, os, random, sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

cfg = json.loads(sys.argv[1])
if cfg["deps_dir"]:
    sys.path.insert(0, cfg["deps_dir"])
sys.path.insert(0, cfg["backend_dir"])
db_path = Path(cfg["db_path"])
for suffix in ("", "-wal", "-shm"):
    p = Path(str(db_path) + suffix)
    if p.exists():
        p.unlink()

for k in (
    "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "RESEND_API_KEY", "RESEND_FROM",
    "CONTACT_SMTP_HOST", "CONTACT_SMTP_USER", "CONTACT_SMTP_PASSWORD",
    "CONTACT_EMAIL_TO", "CONTACT_EMAIL_FROM", "STAGING_AUTH_EMAIL_ALLOWLIST",
    "STAGING_ACCESS_PASSWORD", "MAINT_TOKEN",
):
    os.environ[k] = ""
os.environ["ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{db_path.resolve()}"
os.environ["JWT_SECRET"] = cfg["jwt_secret"]
os.environ["APP_PUBLIC_BASE_URL"] = "http://127.0.0.1:8799"
os.environ["CORS_ORIGINS"] = ""

from app.main import (
    Account, AccountType, Base, Category, CategoryGroup, ExpectedTransaction,
    ExpectedTransactionOverride, Family, FamilyMember, Recurrence,
    ReconciledDay, Reimbursement, SessionLocal, Transaction, TransactionKind,
    User, VerifiedBalance, apply_default_category_seed, engine, hash_password,
    startup_populate_schema,
)
from sqlalchemy import select

Base.metadata.create_all(bind=engine)
startup_populate_schema()

rng = random.Random(42)
today = date.today()
history_start = today - timedelta(days=cfg["history_days"])
now = datetime.utcnow()

with SessionLocal() as db:
    user = User(
        email=cfg["email"],
        name="Phase2 Bench",
        first_name="Phase2",
        last_name="Bench",
        password_hash=hash_password(cfg["password"]),
        platform_role="subscriber",
        email_verified_at=now,
        onboarding_completed_at=now,
        complimentary_access=True,
        session_version=0,
        last_login_at=now,
        last_seen_at=now,
    )
    db.add(user)
    db.flush()

    fam = Family(name="Bench Family", balance_threshold_min=Decimal("500.00"))
    db.add(fam)
    db.flush()

    db.add(FamilyMember(
        family_id=fam.id,
        user_id=user.id,
        role="admin",
        is_family_owner=True,
        access_mode="edit",
    ))
    db.flush()

    apply_default_category_seed(db=db, family_id=fam.id, force=False)
    cats = list(db.execute(select(Category).where(Category.family_id == fam.id)).scalars().all())
    cat_ids = [int(c.id) for c in cats] or [None]
    cat_names = [c.name for c in cats] or ["Other"]

    accounts = []
    for i in range(cfg["num_accounts"]):
        acct = Account(
            family_id=fam.id,
            name=f"Account {i+1}",
            type=AccountType.checking if i == 0 else AccountType.savings,
            starting_balance=Decimal("5000.00") + Decimal(i * 1500),
            starting_balance_date=history_start,
        )
        db.add(acct)
        accounts.append(acct)
    db.flush()
    acct_ids = [int(a.id) for a in accounts]

    merchants = [
        "Whole Foods Market", "Coffee Roasters", "City Electric", "Metro Water",
        "Employer Direct Deposit", "Corner Pharmacy", "Gas Station", "Cloud Streaming",
        "Hardware Store", "Neighborhood Bakery", "Transit Pass", "Dental Clinic",
    ]

    tx_objs = []
    span = max(1, cfg["history_days"])
    for i in range(cfg["num_txns"]):
        d = history_start + timedelta(days=(i * span) // max(1, cfg["num_txns"]))
        is_inc = (i % 12 == 0)
        desc = merchants[i % len(merchants)]
        if i == cfg["num_txns"] // 2:
            desc = "Coffee Roasters Rare Espresso"
        tx_objs.append(Transaction(
            family_id=fam.id,
            date=d,
            description=f"{desc} #{i}",
            notes="bench-note" if i % 5 == 0 else None,
            kind=TransactionKind.income if is_inc else TransactionKind.expense,
            amount=Decimal("2450.00") if is_inc else Decimal(f"{rng.randint(8, 280)}.{rng.randint(0,99):02d}"),
            category_id=cat_ids[i % len(cat_ids)],
            reimbursable=(i % 20 == 0),
        ))
    db.bulk_save_objects(tx_objs)

    recs = [
        Recurrence.weekly, Recurrence.biweekly, Recurrence.twice_monthly,
        Recurrence.monthly, Recurrence.quarterly, Recurrence.semiannual, Recurrence.yearly,
    ]
    exp_objs = []
    for i in range(cfg["num_recurring"]):
        rec = recs[i % len(recs)]
        sdate = history_start + timedelta(days=min(span - 1, i * 14))
        is_inc = (i % 6 == 0)
        exp_objs.append(ExpectedTransaction(
            family_id=fam.id,
            account_id=acct_ids[i % len(acct_ids)],
            start_date=sdate,
            end_date=None if i % 5 != 0 else (today + timedelta(days=730)),
            recurrence=rec,
            day_of_month=sdate.day,
            second_day_of_month=min(28, (sdate.day + 14) % 28 + 1) if rec in (Recurrence.twice_monthly, Recurrence.semiannual) else None,
            second_occurrence_month=((sdate.month + 5) % 12) + 1 if rec == Recurrence.semiannual else None,
            description=f"Recurring {rec.value} #{i}",
            kind=TransactionKind.income if is_inc else TransactionKind.expense,
            amount=Decimal("3200.00") if is_inc else Decimal(f"{rng.randint(25, 950)}.00"),
            category_id=cat_ids[i % len(cat_ids)],
            created_by_user_id=user.id,
        ))
    db.add_all(exp_objs)
    db.flush()

    ov_objs = []
    if exp_objs and cfg["num_overrides"] > 0:
        seen_pairs = set()
        for i in range(cfg["num_overrides"]):
            et = exp_objs[i % len(exp_objs)]
            occ = today + timedelta(days=7 * ((i // len(exp_objs)) + 1) - 14)
            key = (int(et.id), occ)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            if i % 2 == 0:
                ov_objs.append(ExpectedTransactionOverride(
                    expected_transaction_id=et.id,
                    occurrence_date=occ,
                    cancelled=True,
                ))
            else:
                ov_objs.append(ExpectedTransactionOverride(
                    expected_transaction_id=et.id,
                    occurrence_date=occ,
                    cancelled=False,
                    moved_to_date=occ + timedelta(days=2),
                    amount=et.amount + Decimal("15.00"),
                ))
        db.add_all(ov_objs)

    for i in range(cfg["num_reconciled"]):
        d = today - timedelta(days=i + 1)
        if d >= history_start:
            db.add(ReconciledDay(family_id=fam.id, date=d, reconciled=True))

    if cfg["add_recent_vb"]:
        vb_date = today - timedelta(days=30)
        if vb_date < history_start:
            vb_date = history_start
        db.add(VerifiedBalance(
            family_id=fam.id,
            date=vb_date,
            amount=Decimal("12500.00"),
            projected_amount=Decimal("12450.00"),
            created_by_user_id=user.id,
        ))
    for i in range(cfg["num_vbs"]):
        vb_date = today - timedelta(days=60 * (i + 1))
        if vb_date >= history_start:
            db.add(VerifiedBalance(
                family_id=fam.id,
                date=vb_date,
                amount=Decimal("10000.00"),
                projected_amount=Decimal("9950.00"),
                created_by_user_id=user.id,
            ))

    reimb_objs = []
    statuses = ["Needs Review", "Ready to Submit", "Submitted", "Fully Reimbursed"]
    for i in range(cfg["num_reimbursements"]):
        d = today - timedelta(days=(i * 4) % max(1, cfg["history_days"]))
        reimb_objs.append(Reimbursement(
            user_id=user.id,
            date=d,
            vendor=merchants[i % len(merchants)],
            description=f"Reimb #{i}",
            amount=Decimal(f"{rng.randint(15, 450)}.50"),
            category=cat_names[i % len(cat_names)],
            status=statuses[i % len(statuses)],
        ))
    db.bulk_save_objects(reimb_objs)
    db.commit()

    print(json.dumps({
        "user_id": int(user.id),
        "family_id": int(fam.id),
        "account_ids": acct_ids,
        "category_id": int(cat_ids[0]) if cat_ids[0] is not None else None,
        "db_size_bytes": db_path.stat().st_size,
    }))
"""


def seed_dataset_subprocess(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg = {**cfg, "jwt_secret": JWT_SECRET, "deps_dir": DEPS_DIR, "backend_dir": str(BACKEND_DIR)}
    proc = subprocess.run(
        [sys.executable, "-c", SEED_WORKER_CODE, json.dumps(cfg)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Seed failed for {cfg['name']}:\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def start_uvicorn(db_path: Path, port: int) -> tuple[subprocess.Popen, float, Path]:
    env = os.environ.copy()
    for k in (
        "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "RESEND_API_KEY", "RESEND_FROM",
        "CONTACT_SMTP_HOST", "CONTACT_SMTP_USER", "CONTACT_SMTP_PASSWORD",
        "CONTACT_EMAIL_TO", "CONTACT_EMAIL_FROM", "STAGING_AUTH_EMAIL_ALLOWLIST",
        "STAGING_ACCESS_PASSWORD", "MAINT_TOKEN",
    ):
        env[k] = ""
    env["ENV"] = "development"
    env["DATABASE_URL"] = f"sqlite:///{db_path.resolve()}"
    env["JWT_SECRET"] = JWT_SECRET
    env["APP_PUBLIC_BASE_URL"] = f"http://127.0.0.1:{port}"
    env["CORS_ORIGINS"] = ""
    env["PYTHONPATH"] = os.pathsep.join(p for p in (DEPS_DIR, str(BACKEND_DIR)) if p)

    log_path = DB_ROOT / f"uvicorn_{port}.log"
    log_fh = log_path.open("w", encoding="utf-8")
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1",
            "--port", str(port),
            "--workers", "1",
            "--log-level", "warning",
            "--no-access-log",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )
    proc._bw_log_fh = log_fh  # type: ignore[attr-defined]
    sess = SyncHttpSession(f"http://127.0.0.1:{port}", timeout_s=5.0)
    try:
        deadline = time.perf_counter() + 30.0
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                log_fh.flush()
                out = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise RuntimeError(f"uvicorn exited early: {out}")
            try:
                st, _, _ = sess.request("GET", "/api/health")
                if st == 200:
                    return proc, (time.perf_counter() - t0) * 1000.0, log_path
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("uvicorn did not become healthy within 30s")
    finally:
        sess.close()


def stop_uvicorn(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    fh = getattr(proc, "_bw_log_fh", None)
    if fh is not None:
        try:
            fh.close()
        except Exception:
            pass


def measure_one(
    sess: SyncHttpSession,
    headers: dict[str, str],
    method: str,
    path: str,
    body: Any = None,
) -> tuple[float, int, Any, int]:
    t0 = time.perf_counter()
    st, raw, _ = sess.request(method, path, headers=headers, json_body=body)
    ms = (time.perf_counter() - t0) * 1000.0
    parsed = None
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = None
    return ms, st, parsed, len(raw)


def measure_cold_and_warm(
    sess: SyncHttpSession,
    headers: dict[str, str],
    method: str,
    path: str,
    warm_iters: int = 5,
    body: Any = None,
) -> dict[str, Any]:
    cold_ms, cold_st, parsed, size_b = measure_one(sess, headers, method, path, body=body)
    warm_times: list[float] = []
    statuses = [cold_st]
    for _ in range(warm_iters):
        ms, st, _, _ = measure_one(sess, headers, method, path, body=body)
        warm_times.append(ms)
        statuses.append(st)
    warm_sorted = sorted(warm_times)
    return {
        "cold_ms": round(cold_ms, 2),
        "warm_p50_ms": round(statistics.median(warm_sorted), 2),
        "warm_p95_ms": round(percentile(warm_sorted, 0.95), 2),
        "warm_max_ms": round(max(warm_sorted), 2),
        "bytes": size_b,
        "statuses": sorted(set(statuses)),
        "last_parsed": parsed,
    }


def benchmark_dataset(cfg: dict[str, Any], seed_info: dict[str, Any]) -> dict[str, Any]:
    db_path = Path(cfg["db_path"])
    port = find_free_port()
    proc, boot_ms, log_path = start_uvicorn(db_path, port)
    base_url = f"http://127.0.0.1:{port}"
    sess = SyncHttpSession(base_url, timeout_s=60.0)
    try:
        ps_start, _ = read_proc_sample(proc.pid, None)
        fid = seed_info["family_id"]
        acct_id = seed_info["account_ids"][0]
        cat_id = seed_info["category_id"]

        # Cold login + warm login
        login_res = measure_cold_and_warm(
            sess, {}, "POST", "/api/auth/login",
            warm_iters=3,
            body={"email": cfg["email"], "password": cfg["password"], "keep_me_logged_in": False},
        )
        token = login_res["last_parsed"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        today = date.today()
        cur_ym = f"{today.year:04d}-{today.month:02d}"
        months_3 = build_month_list(today, 3)
        months_6 = build_month_list(today, 6)
        months_12 = build_month_list(today, 12)
        d90_start = (today - timedelta(days=90)).isoformat()
        d365_start = (today - timedelta(days=365)).isoformat()
        d3y_start = (today - timedelta(days=1095)).isoformat()
        d_end = today.isoformat()

        results: dict[str, Any] = {}

        def rec(name: str, res: dict[str, Any]) -> dict[str, Any]:
            clean = {k: v for k, v in res.items() if k != "last_parsed"}
            results[name] = clean
            return res

        rec("auth_login", login_res)
        rec("auth_me", measure_cold_and_warm(sess, headers, "GET", "/api/auth/me"))
        rec("families_list", measure_cold_and_warm(sess, headers, "GET", "/api/families"))
        rec("accounts_list", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/accounts"))
        rec("categories_tree", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/categories/tree"))

        # Calendar / Forecast load
        rec("calendar_month_daily_pad1", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/calendar-month-daily?month={cur_ym}&mode=both&pad_months=1"))
        rec("transactions_month", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/transactions?month={cur_ym}"))
        rec("expected_calendar_month", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/expected-calendar?month={cur_ym}"))
        rec("expected_transactions_list", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/expected-transactions"))
        rec("reconciled_days_month", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/reconciled-days?month={cur_ym}"))
        rec("verified_balances_month", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/verified-balances?month={cur_ym}"))
        rec("low_balance_first_5y", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/low-balance-first?threshold=0&days=1825", warm_iters=3))

        # Month navigation
        rec("month_nav_next", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/calendar-month-daily?month={months_3[1]}&mode=both"))
        rec("month_nav_prev", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/calendar-month-daily?month={cur_ym}&mode=both"))

        # Forecast chart windows (30d=1m, 90d=3m, 6m=6m, 1y=12m) — measure wall time of parallel browser fan-out
        def measure_chart_window(label: str, mlist: list[str]) -> None:
            def run_once() -> tuple[float, list[int]]:
                def fetch_m(ym: str) -> int:
                    s = SyncHttpSession(base_url, timeout_s=60.0)
                    try:
                        st, _, _ = s.request("GET", f"/api/families/{fid}/calendar-month-daily?month={ym}&mode=both", headers=headers)
                        return st
                    finally:
                        s.close()
                t0 = time.perf_counter()
                with ThreadPoolExecutor(max_workers=len(mlist)) as ex:
                    sts = list(ex.map(fetch_m, mlist))
                return (time.perf_counter() - t0) * 1000.0, sts

            cold_ms, cold_sts = run_once()
            warms = []
            sts_all = set(cold_sts)
            for _ in range(3):
                ms, sts = run_once()
                warms.append(ms)
                sts_all.update(sts)
            warms.sort()
            results[label] = {
                "cold_ms": round(cold_ms, 2),
                "warm_p50_ms": round(statistics.median(warms), 2),
                "warm_p95_ms": round(percentile(warms, 0.95), 2),
                "warm_max_ms": round(max(warms), 2),
                "requests_per_load": len(mlist),
                "statuses": sorted(sts_all),
            }

        measure_chart_window("forecast_window_30d_1m", months_3[:1])
        measure_chart_window("forecast_window_90d_3m", months_3)
        measure_chart_window("forecast_window_6m_6m", months_6)
        measure_chart_window("forecast_window_1y_12m", months_12)

        # Reports & Projection
        rec("reports_category_totals_90d_actual", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/reports/category-totals?start_date={d90_start}&end_date={d_end}&mode=actual"))
        rec("reports_category_totals_90d_est", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/reports/category-totals?start_date={d90_start}&end_date={d_end}&mode=actual_plus_estimated"))
        rec("reports_category_totals_3y_est", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/reports/category-totals?start_date={d3y_start}&end_date={d_end}&mode=actual_plus_estimated", warm_iters=3))
        rec("expected_calendar_12m", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/expected-calendar?start_date={today.isoformat()}&end_date={(today + timedelta(days=365)).isoformat()}", warm_iters=3))
        rec("projection_365d", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/projection?days=365", warm_iters=3))
        rec("projection_1825d", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/projection?days=1825", warm_iters=3))

        # Reimbursements GET
        rec("reimbursements_get", measure_cold_and_warm(sess, headers, "GET", "/api/reimbursements"))

        # Transaction Ledger (default, search q, sparse miss, deep cursor)
        l_def = rec("ledger_default", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/transaction-ledger?limit=50", warm_iters=3))
        rec("ledger_search_coffee", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/transaction-ledger?q=Coffee&limit=50", warm_iters=3))
        rec("ledger_search_miss", measure_cold_and_warm(sess, headers, "GET", f"/api/families/{fid}/transaction-ledger?q=zzznomatch999&limit=50", warm_iters=3))

        # Deep cursor: follow up to 5 pages
        cursor = (l_def["last_parsed"] or {}).get("next_cursor")
        deep_times = []
        for page_num in range(2, 6):
            if not cursor:
                break
            from urllib.parse import urlencode
            qs = urlencode({"limit": 50, "cursor": cursor})
            ms, st, parsed, _ = measure_one(sess, headers, "GET", f"/api/families/{fid}/transaction-ledger?{qs}")
            deep_times.append({"page": page_num, "ms": round(ms, 2), "status": st})
            cursor = (parsed or {}).get("next_cursor")
        results["ledger_deep_pages"] = deep_times

        # Writes: Tx CRUD, Recurring CRUD, Reconcile, VerifiedBalance, Reimbursement CRUD
        tx_create_ms, tx_edit_ms, tx_del_ms = [], [], []
        for i in range(3):
            ms1, st1, p1, _ = measure_one(sess, headers, "POST", f"/api/families/{fid}/transactions", body={
                "date": today.isoformat(), "description": f"bench-tx-{i}", "kind": "expense", "amount": "42.50", "category_id": cat_id,
            })
            tx_create_ms.append(ms1)
            tid = p1["id"]
            ms2, st2, _, _ = measure_one(sess, headers, "PUT", f"/api/families/{fid}/transactions/{tid}", body={
                "date": today.isoformat(), "description": f"bench-tx-{i}-upd", "kind": "expense", "amount": "45.00", "category_id": cat_id,
            })
            tx_edit_ms.append(ms2)
            ms3, st3, _, _ = measure_one(sess, headers, "DELETE", f"/api/families/{fid}/transactions/{tid}")
            tx_del_ms.append(ms3)
        results["tx_create"] = {"p50_ms": round(statistics.median(tx_create_ms), 2), "max_ms": round(max(tx_create_ms), 2)}
        results["tx_edit"] = {"p50_ms": round(statistics.median(tx_edit_ms), 2), "max_ms": round(max(tx_edit_ms), 2)}
        results["tx_delete"] = {"p50_ms": round(statistics.median(tx_del_ms), 2), "max_ms": round(max(tx_del_ms), 2)}

        rec_c, rec_e, rec_d = [], [], []
        for i in range(3):
            ms1, _, p1, _ = measure_one(sess, headers, "POST", f"/api/families/{fid}/expected-transactions", body={
                "account_id": acct_id, "start_date": today.isoformat(), "recurrence": "monthly",
                "description": f"bench-rec-{i}", "kind": "expense", "amount": "120.00", "category_id": cat_id,
            })
            rec_c.append(ms1)
            eid = p1["id"]
            ms2, _, _, _ = measure_one(sess, headers, "PUT", f"/api/families/{fid}/expected-transactions/{eid}", body={
                "account_id": acct_id, "start_date": today.isoformat(), "recurrence": "monthly",
                "description": f"bench-rec-{i}-upd", "kind": "expense", "amount": "135.00", "category_id": cat_id,
            })
            rec_e.append(ms2)
            ms3, _, _, _ = measure_one(sess, headers, "DELETE", f"/api/families/{fid}/expected-transactions/{eid}")
            rec_d.append(ms3)
        results["recurring_create"] = {"p50_ms": round(statistics.median(rec_c), 2), "max_ms": round(max(rec_c), 2)}
        results["recurring_edit"] = {"p50_ms": round(statistics.median(rec_e), 2), "max_ms": round(max(rec_e), 2)}
        results["recurring_delete"] = {"p50_ms": round(statistics.median(rec_d), 2), "max_ms": round(max(rec_d), 2)}

        # Reconcile & VerifiedBalance
        recon_ms = []
        vb_ms = []
        for i in range(3):
            d_r = (today - timedelta(days=1)).isoformat()
            ms_r, _, _, _ = measure_one(sess, headers, "POST", f"/api/families/{fid}/reconciled-days", body={"date": d_r, "reconciled": True})
            recon_ms.append(ms_r)
            d_vb = today.isoformat()
            ms_v, _, _, _ = measure_one(sess, headers, "POST", f"/api/families/{fid}/verified-balances", body={"date": d_vb, "amount": "12550.00"})
            vb_ms.append(ms_v)
            measure_one(sess, headers, "DELETE", f"/api/families/{fid}/verified-balances/{d_vb}")
        results["reconcile_day_post"] = {"p50_ms": round(statistics.median(recon_ms), 2), "max_ms": round(max(recon_ms), 2)}
        results["verified_balance_post"] = {"p50_ms": round(statistics.median(vb_ms), 2), "max_ms": round(max(vb_ms), 2)}

        # Reimbursement POST
        reimb_p = []
        for i in range(3):
            ms1, _, p1, _ = measure_one(sess, headers, "POST", "/api/reimbursements", body={
                "date": today.isoformat(), "vendor": "Bench Pharmacy", "amount": "29.99", "category": "Healthcare", "status": "Needs Review",
            })
            reimb_p.append(ms1)
            measure_one(sess, headers, "DELETE", f"/api/reimbursements/{p1['id']}")
        results["reimbursements_post"] = {"p50_ms": round(statistics.median(reimb_p), 2), "max_ms": round(max(reimb_p), 2)}

        ps_end, _ = read_proc_sample(proc.pid, None)
        return {
            "name": cfg["name"],
            "db_size_mb": round(seed_info["db_size_bytes"] / (1024 * 1024), 2),
            "uvicorn_boot_ms": round(boot_ms, 2),
            "rss_start_mb": ps_start.rss_mb if ps_start else None,
            "rss_after_single_vu_mb": ps_end.rss_mb if ps_end else None,
            "metrics": results,
        }
    finally:
        sess.close()
        stop_uvicorn(proc)


async def run_concurrency_suite(cfg: dict[str, Any], seed_info: dict[str, Any]) -> dict[str, Any]:
    db_path = Path(cfg["db_path"])
    port = find_free_port()
    proc, _, log_path = start_uvicorn(db_path, port)
    base_url = f"http://127.0.0.1:{port}"
    try:
        sess = SyncHttpSession(base_url, timeout_s=30.0)
        try:
            st, raw, _ = sess.request("POST", "/api/auth/login", json_body={"email": cfg["email"], "password": cfg["password"], "keep_me_logged_in": False})
            token = json.loads(raw.decode("utf-8"))["access_token"]
        finally:
            sess.close()

        runner = JourneyRunner(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            family_id=seed_info["family_id"],
            account_id=seed_info["account_ids"][0],
            category_id=seed_info["category_id"],
            include_writes=True,
            timeout_s=35.0,
            stop_p95_ms=0.0,  # record full saturation curve locally without aborting early
            max_5xx=15,
            max_net_errors=10,
        )
        stages = []
        with ThreadPoolExecutor(max_workers=64) as ex:
            for vus in (1, 5, 10, 25):
                print(f"  -> {cfg['name']} vus={vus} ...", flush=True)
                res = await run_stage(
                    runner,
                    vus=vus,
                    duration_s=10.0,
                    iterations_per_vu=0,
                    server_pid=proc.pid,
                    executor=ex,
                )
                ov = res["overall"]
                print(f"     done vus={vus}: count={ov['count']} p50={ov['p50_ms']}ms p95={ov['p95_ms']}ms max={ov['max_ms']}ms 5xx={ov['5xx']} rps={ov['rps']} aborted={res['aborted']} ({res['abort_reason']})", flush=True)
                stages.append(res)
                await asyncio.sleep(1.0)
        stop_uvicorn(proc)
        log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-3000:] if log_path.exists() else ""
        return {"dataset": cfg["name"], "stages": stages, "uvicorn_log_tail": log_tail}
    finally:
        stop_uvicorn(proc)


def run_event_loop_blocking_probe(cfg: dict[str, Any], seed_info: dict[str, Any]) -> dict[str, Any]:
    """Measure /api/health latency during concurrent heavy sync route vs async OCR route."""
    db_path = Path(cfg["db_path"])
    port = find_free_port()
    proc, _, _ = start_uvicorn(db_path, port)
    base_url = f"http://127.0.0.1:{port}"
    try:
        sess = SyncHttpSession(base_url, timeout_s=30.0)
        st, raw, _ = sess.request("POST", "/api/auth/login", json_body={"email": cfg["email"], "password": cfg["password"], "keep_me_logged_in": False})
        token = json.loads(raw.decode("utf-8"))["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        fid = seed_info["family_id"]

        # Create a 600x400 synthetic PNG receipt using Pillow
        from PIL import Image, ImageDraw
        import io
        img = Image.new("RGB", (800, 500), "white")
        draw = ImageDraw.Draw(img)
        for idx in range(12):
            draw.text((30, 30 + idx * 32), f"2026-11-{10+idx:02d}  Pharmacy Clinic  $45.{10+idx:02d}", fill="black")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        def probe_health_during(fn) -> dict[str, Any]:
            health_ms: list[float] = []
            stop_flag = False

            def pinger():
                hs = SyncHttpSession(base_url, timeout_s=30.0)
                try:
                    while not stop_flag:
                        t0 = time.perf_counter()
                        hs.request("GET", "/api/health")
                        health_ms.append((time.perf_counter() - t0) * 1000.0)
                        time.sleep(0.05)
                finally:
                    hs.close()

            with ThreadPoolExecutor(max_workers=2) as ex:
                fut_ping = ex.submit(pinger)
                time.sleep(0.15)
                heavy_ms, heavy_st = fn()
                stop_flag = True
                fut_ping.result()
            health_ms.sort()
            return {
                "heavy_ms": round(heavy_ms, 2),
                "heavy_status": heavy_st,
                "health_samples": len(health_ms),
                "health_p50_ms": round(statistics.median(health_ms), 2) if health_ms else 0.0,
                "health_max_ms": round(max(health_ms), 2) if health_ms else 0.0,
            }

        # Case A: heavy sync route (ledger search miss)
        def heavy_sync():
            t0 = time.perf_counter()
            st_h, _, _ = sess.request("GET", f"/api/families/{fid}/transaction-ledger?q=zzznomatch999&limit=50", headers=headers)
            return (time.perf_counter() - t0) * 1000.0, st_h

        # Case B: async def OCR route (blocks event loop on Pillow + tesseract subprocess)
        def heavy_async_ocr():
            import urllib.request, uuid
            boundary = uuid.uuid4().hex
            body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="receipt.png"\r\n'
                f"Content-Type: image/png\r\n\r\n"
            ).encode() + png_bytes + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request(
                f"{base_url}/api/reimbursements/import-screenshot",
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
            )
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    _ = resp.read()
                    return (time.perf_counter() - t0) * 1000.0, int(resp.status)
            except Exception as exc:
                return (time.perf_counter() - t0) * 1000.0, getattr(exc, "code", 500)

        res_sync = probe_health_during(heavy_sync)
        res_ocr = probe_health_during(heavy_async_ocr)
        sess.close()
        return {"during_heavy_sync_ledger": res_sync, "during_async_ocr_import": res_ocr}
    finally:
        stop_uvicorn(proc)


def main() -> None:
    if DB_ROOT.exists():
        shutil.rmtree(DB_ROOT)
    DB_ROOT.mkdir(parents=True, exist_ok=True)

    datasets = [
        {
            "name": "minimal_10",
            "db_path": str(DB_ROOT / "minimal.db"),
            "email": TEST_EMAIL, "password": TEST_PASSWORD,
            "num_accounts": 1, "history_days": 90,
            "num_txns": 10, "num_recurring": 3, "num_overrides": 0,
            "num_reconciled": 2, "num_reimbursements": 0,
            "add_recent_vb": False, "num_vbs": 0,
        },
        {
            "name": "scale_500",
            "db_path": str(DB_ROOT / "scale_500.db"),
            "email": TEST_EMAIL, "password": TEST_PASSWORD,
            "num_accounts": 2, "history_days": 365,
            "num_txns": 500, "num_recurring": 15, "num_overrides": 10,
            "num_reconciled": 10, "num_reimbursements": 10,
            "add_recent_vb": True, "num_vbs": 1,
        },
        {
            "name": "scale_2000",
            "db_path": str(DB_ROOT / "scale_2000.db"),
            "email": TEST_EMAIL, "password": TEST_PASSWORD,
            "num_accounts": 3, "history_days": 1095,
            "num_txns": 2000, "num_recurring": 35, "num_overrides": 40,
            "num_reconciled": 50, "num_reimbursements": 50,
            "add_recent_vb": True, "num_vbs": 2,
        },
        {
            "name": "scale_10000_no_vb",
            "db_path": str(DB_ROOT / "scale_10000_no_vb.db"),
            "email": TEST_EMAIL, "password": TEST_PASSWORD,
            "num_accounts": 4, "history_days": 2190,
            "num_txns": 10000, "num_recurring": 70, "num_overrides": 200,
            "num_reconciled": 50, "num_reimbursements": 200,
            "add_recent_vb": False, "num_vbs": 0,
        },
        {
            "name": "scale_10000_with_vb",
            "db_path": str(DB_ROOT / "scale_10000_with_vb.db"),
            "email": TEST_EMAIL, "password": TEST_PASSWORD,
            "num_accounts": 4, "history_days": 2190,
            "num_txns": 10000, "num_recurring": 70, "num_overrides": 200,
            "num_reconciled": 50, "num_reimbursements": 200,
            "add_recent_vb": True, "num_vbs": 0,
        },
    ]

    all_out: dict[str, Any] = {"datasets": [], "concurrency": [], "event_loop_probe": None}
    seeded: dict[str, dict[str, Any]] = {}

    def flush_json() -> None:
        OUT_JSON.write_text(json.dumps(all_out, indent=2) + "\n", encoding="utf-8")

    for cfg in datasets:
        print(f"=== Seeding {cfg['name']} ===", flush=True)
        info = seed_dataset_subprocess(cfg)
        seeded[cfg["name"]] = info
        print(f"=== Benchmarking {cfg['name']} (db={round(info['db_size_bytes']/1048576,2)}MB) ===", flush=True)
        res = benchmark_dataset(cfg, info)
        all_out["datasets"].append(res)
        flush_json()

    for cname in ("scale_10000_no_vb", "scale_10000_with_vb"):
        cfg = next(d for d in datasets if d["name"] == cname)
        print(f"=== Concurrency ramp on {cname} ===", flush=True)
        cres = asyncio.run(run_concurrency_suite(cfg, seeded[cname]))
        all_out["concurrency"].append(cres)
        flush_json()

    print("=== Event-loop blocking probe on scale_10000_no_vb ===", flush=True)
    cfg_10k = next(d for d in datasets if d["name"] == "scale_10000_no_vb")
    all_out["event_loop_probe"] = run_event_loop_blocking_probe(cfg_10k, seeded["scale_10000_no_vb"])
    flush_json()
    print(f"Wrote {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
