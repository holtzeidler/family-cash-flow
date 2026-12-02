#!/usr/bin/env python3
"""Targeted F-19 (non-atomic financial mutations) and F-20 (financial cache invalidation
& stale responses) fault-injection investigation for BalanceWhiz.

SAFETY:
- Runs STRICTLY against local smoke server http://127.0.0.1:8765 and local disposable
  SQLite DB e2e/.smoke-run/balancewhiz-smoke.db.
- Never touches staging, production, Neon, Stripe, or Resend.
- Read-only with respect to application code.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
E2E_DIR = REPO_ROOT / "e2e"
sys.path.insert(0, str(E2E_DIR))

from smoke_guard import SMOKE_ORIGIN, assert_bot_email, latest_confirm_url, smoke_db_path

from playwright.async_api import async_playwright

assert SMOKE_ORIGIN == "http://127.0.0.1:8765", f"Refusing non-local origin: {SMOKE_ORIGIN}"
DB_PATH = smoke_db_path()
PASSWORD = "SmokeOnly1!"
CHROME = "/usr/bin/google-chrome-stable"


def api_sync(method: str, path: str, token: str | None = None, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(SMOKE_ORIGIN + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else None


def db_query(sql: str, params=()):
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def shift_month(d: date, delta: int) -> date:
    y = d.year + (d.month - 1 + delta) // 12
    m = (d.month - 1 + delta) % 12 + 1
    return date(y, m, 1)


def create_user_and_family(
    *,
    starting_balance: str | None = "1000.00",
    starting_date: date | None = None,
    expense_amount: str | None = "200.00",
    expense_day: int = 20,
    extra_txs: list[dict] | None = None,
    min_threshold: float | None = None,
):
    today = date.today()
    start = starting_date or today.replace(day=1)
    email = f"bw-smoke-f19{uuid.uuid4().hex[:10]}@example.com"
    assert_bot_email(email)
    api_sync(
        "POST",
        "/api/auth/verification/start",
        body={"email": email, "password": PASSWORD, "first_name": "Audit", "last_name": "Bot"},
    )
    confirm_url = ""
    deadline = time.time() + 10
    while time.time() < deadline:
        confirm_url = latest_confirm_url(email)
        if confirm_url:
            break
        time.sleep(0.15)
    assert confirm_url, "confirmation link not captured"
    verify = str(parse_qs(urlparse(confirm_url).query).get("verify", [""])[0] or "").strip()
    verified = api_sync("POST", "/api/auth/verify-email", body={"token": verify})
    access = str((verified or {}).get("access_token") or "").strip()
    complete = api_sync("POST", "/api/auth/onboarding/complete", token=access, body={})
    token = str((complete or {}).get("access_token") or access).strip()
    family_id = int(api_sync("GET", "/api/families", token=token)[0]["id"])
    account_id = None
    if starting_balance is not None:
        acc = api_sync(
            "POST",
            f"/api/families/{family_id}/accounts",
            token=token,
            body={
                "name": "Checking",
                "type": "checking",
                "starting_balance": starting_balance,
                "starting_balance_date": start.isoformat(),
            },
        )
        account_id = int(acc["id"])
    categories = api_sync("GET", f"/api/families/{family_id}/categories", token=token)
    other_cat = next((c for c in categories if c.get("name") in ("Other Expense", "Other")), categories[0])
    groceries_cat = next((c for c in categories if "grocer" in str(c.get("name", "")).lower()), categories[0])

    month_start = today.replace(day=1)
    expense_iso = month_start.replace(day=expense_day).isoformat()
    tx_id = None
    if expense_amount is not None:
        created = api_sync(
            "POST",
            f"/api/families/{family_id}/transactions",
            token=token,
            body={
                "date": expense_iso,
                "kind": "expense",
                "amount": expense_amount,
                "description": "Audit Expense",
                "category_id": int(other_cat["id"]),
            },
        )
        tx_id = int(created["id"])

    extra_ids = []
    for tx in extra_txs or []:
        body = {
            "date": tx["date"],
            "kind": tx.get("kind", "expense"),
            "amount": tx["amount"],
            "description": tx.get("description", "Extra Tx"),
        }
        if "category_id" in tx:
            body["category_id"] = tx["category_id"]
        else:
            body["category_id"] = int(other_cat["id"])
        res = api_sync("POST", f"/api/families/{family_id}/transactions", token=token, body=body)
        extra_ids.append(int(res["id"]))

    if min_threshold is not None:
        api_sync(
            "PATCH",
            f"/api/families/{family_id}/forecast-thresholds",
            token=token,
            body={"balance_threshold_min": float(min_threshold)},
        )

    return {
        "email": email,
        "token": token,
        "family_id": family_id,
        "account_id": account_id,
        "month": month_start.strftime("%Y-%m"),
        "next_month": shift_month(month_start, 1).strftime("%Y-%m"),
        "prev_month": shift_month(month_start, -1).strftime("%Y-%m"),
        "start_iso": start.isoformat(),
        "month_start_iso": month_start.isoformat(),
        "expense_iso": expense_iso,
        "check_iso": month_start.replace(day=15).isoformat(),
        "next_month_day10": shift_month(month_start, 1).replace(day=10).isoformat(),
        "tx_id": tx_id,
        "extra_ids": extra_ids,
        "other_cat_id": int(other_cat["id"]),
        "groceries_cat_id": int(groceries_cat["id"]),
        "groceries_cat_name": str(groceries_cat["name"]),
        "today_iso": today.isoformat(),
    }


async def login_and_open(page, acct: dict, path: str = "/calendar/"):
    await page.goto(SMOKE_ORIGIN + "/login.html", wait_until="domcontentloaded")
    await page.fill("#email", acct["email"])
    await page.fill("#password", PASSWORD)
    await page.click("#loginBtn")
    await page.wait_for_url(re.compile(r"/calendar/?"), timeout=20_000)
    await wait_calendar_settled(page)
    if path != "/calendar/":
        await page.goto(SMOKE_ORIGIN + path, wait_until="domcontentloaded")
        await page.wait_for_timeout(800)


async def wait_calendar_settled(page):
    await page.wait_for_function(
        """() => {
          const p = document.getElementById('calendarPanel');
          const loading = p && p.classList.contains('calendar-panel--loading');
          return !loading && typeof monthSummaryStatus === 'string' && monthSummaryStatus !== 'loading';
        }""",
        timeout=20_000,
    )
    await page.wait_for_timeout(350)


async def cal_snapshot(page, iso: str | None = None):
    return await page.evaluate(
        """(iso) => {
          const txt = (el) => (el ? el.innerText.replace(/\\s+/g, ' ').trim() : '');
          const vis = (el) => !!(el && el.offsetParent !== null && getComputedStyle(el).display !== 'none');
          const cell = iso ? document.querySelector(`.cal-cell[data-iso="${iso}"]`) : null;
          return {
            month: document.getElementById('calendarMonth')?.value || '',
            summaryStatus: typeof monthSummaryStatus === 'string' ? monthSummaryStatus : null,
            totals: txt(document.getElementById('totals')),
            cellBalance: cell ? txt(cell.querySelector('.cal-balance')) : null,
            cellTxLines: cell ? [...cell.querySelectorAll('.cal-tx-part, .cal-day-tx-line')].map(txt) : [],
            cellClasses: cell ? cell.className : null,
            bannerVisible: vis(document.getElementById('bwCalendarDataBanner')),
            bannerText: vis(document.getElementById('bwCalendarDataBanner')) ? txt(document.getElementById('bwCalendarDataBanner')) : '',
            cashHealth: txt(document.getElementById('sidebarLowBalanceBanner')),
            chartEnding: txt(document.getElementById('cffMetricEnding')),
            chartLowest: txt(document.getElementById('cffMetricLowest')),
            chartErr: vis(document.getElementById('cffChartErr')) ? txt(document.getElementById('cffChartErr')) : '',
            reconcileDetail: txt(document.getElementById('sidebarReconcileDetail')),
            calendarDataEpoch: typeof calendarDataEpoch === 'number' ? calendarDataEpoch : null,
            cffCacheSize: typeof cffPeriodResultCache !== 'undefined' ? cffPeriodResultCache.size : null,
            dailyCacheSize: typeof calendarMonthDailyCache !== 'undefined' ? calendarMonthDailyCache.size : null,
            viewCacheSize: typeof calendarMonthViewCache !== 'undefined' ? calendarMonthViewCache.size : null,
          };
        }""",
        iso,
    )


def db_state_for_family(fid: int):
    return {
        "accounts": db_query(
            "SELECT id, name, starting_balance, starting_balance_date FROM accounts WHERE family_id=? ORDER BY id",
            (fid,),
        ),
        "transactions": db_query(
            "SELECT id, date, kind, amount, description, category_id FROM transactions WHERE family_id=? ORDER BY id",
            (fid,),
        ),
        "expected_transactions": db_query(
            "SELECT id, start_date, end_date, recurrence, kind, amount, description FROM expected_transactions WHERE family_id=? ORDER BY id",
            (fid,),
        ),
        "expected_overrides": db_query(
            "SELECT o.id, o.expected_transaction_id, o.occurrence_date, o.cancelled, o.amount, o.moved_to_date "
            "FROM expected_transaction_overrides o JOIN expected_transactions e ON e.id = o.expected_transaction_id "
            "WHERE e.family_id=? ORDER BY o.id",
            (fid,),
        ),
        "verified_balances": db_query(
            "SELECT id, date, amount, projected_amount FROM verified_balances WHERE family_id=? ORDER BY date",
            (fid,),
        ),
        "reconciled_days": db_query(
            "SELECT id, date, reconciled FROM reconciled_days WHERE family_id=? ORDER BY date",
            (fid,),
        ),
    }


async def run_all():
    results = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME, headless=True)

        async def new_page():
            ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
            pg = await ctx.new_page()
            pg.set_default_timeout(20_000)
            return ctx, pg

        # =====================================================================
        # F19-1: convertActualTransactionToRecurring — Step 2 DELETE fails
        # =====================================================================
        print("[RUN] F19-1: convertActualTransactionToRecurring step 2 DELETE -> 500", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            before_snap = await cal_snapshot(page, acct["expense_iso"])

            intercepted = []

            async def fail_delete_tx(route):
                req = route.request
                if req.method == "DELETE" and f"/api/families/{fid}/transactions/{acct['tx_id']}" in req.url:
                    intercepted.append(("DELETE_BLOCKED_500", req.url))
                    await route.fulfill(
                        status=500,
                        content_type="application/json",
                        body=json.dumps({"detail": "Simulated failure on step 2 DELETE"}),
                    )
                    return
                if req.method == "POST" and f"/api/families/{fid}/expected-transactions" in req.url:
                    intercepted.append(("POST_EXPECTED_ALLOWED", req.url))
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/(transactions|expected-transactions).*"), fail_delete_tx)

            # Open actual tx modal, switch recurrence to monthly, click Save
            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.select_option("#instanceRecurrence", "monthly")
            await page.click("#txEditSave")
            await page.wait_for_timeout(800)

            err_text_1 = await page.inner_text("#txEditErr")
            modal_still_open_1 = await page.locator("#txEditModal.modal-overlay--open").count()
            db_after_first_attempt = db_state_for_family(fid)

            # Realistic retry: user sees error in open modal and clicks Save again (now network healed)
            await page.unroute(re.compile(rf".*/api/families/{fid}/(transactions|expected-transactions).*"))
            await page.click("#txEditSave")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            db_after_user_retry = db_state_for_family(fid)
            snap_after_user_retry = await cal_snapshot(page, acct["expense_iso"])

            # Also check a second isolated family WITHOUT retry (just reload after step 2 fail)
            acct2 = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid2 = acct2["family_id"]
            ctx2, page2 = await new_page()
            await login_and_open(page2, acct2)

            async def fail_delete_tx2(route):
                if route.request.method == "DELETE" and f"/api/families/{fid2}/transactions/{acct2['tx_id']}" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page2.route(re.compile(rf".*/api/families/{fid2}/transactions/.*"), fail_delete_tx2)
            await page2.locator(f'.cal-cell[data-iso="{acct2["expense_iso"]}"] .cal-tx-part').first.click()
            await page2.wait_for_selector("#txEditModal.modal-overlay--open")
            await page2.select_option("#instanceRecurrence", "monthly")
            await page2.click("#txEditSave")
            await page2.wait_for_timeout(800)
            await page2.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page2)
            snap_no_retry_after_reload = await cal_snapshot(page2, acct2["expense_iso"])
            db_no_retry = db_state_for_family(fid2)
            await ctx2.close()

            results["F19-1"] = {
                "before_snap": before_snap,
                "intercepted": intercepted,
                "err_text_1": err_text_1,
                "modal_still_open_1": modal_still_open_1,
                "db_after_step2_fail": {
                    "tx_count": len(db_after_first_attempt["transactions"]),
                    "expected_count": len(db_after_first_attempt["expected_transactions"]),
                },
                "db_after_user_retry": {
                    "tx_count": len(db_after_user_retry["transactions"]),
                    "expected_count": len(db_after_user_retry["expected_transactions"]),
                },
                "snap_after_user_retry": snap_after_user_retry,
                "no_retry_reload": {
                    "db_tx_count": len(db_no_retry["transactions"]),
                    "db_expected_count": len(db_no_retry["expected_transactions"]),
                    "snap": snap_no_retry_after_reload,
                },
            }
            print("  F19-1 RESULT:", json.dumps(results["F19-1"], indent=2)[:700], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-2: saveBalanceCheckIn — Step 1 POST verified-balances OK, Step 2 POST reconciled-days -> 500
        # =====================================================================
        print("[RUN] F19-2: saveBalanceCheckIn step 2 POST reconciled-days -> 500", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            today_iso = date.today().isoformat()
            # Seed prior reconciled_days=True on today (the exact date Balance Check-In operates on)
            api_sync("POST", f"/api/families/{fid}/reconciled-days", token=acct["token"], body={"date": today_iso, "reconciled": True})
            await login_and_open(page, acct)
            before_snap = await cal_snapshot(page, acct["expense_iso"])
            before_db = db_state_for_family(fid)

            async def fail_reconciled(route):
                if route.request.method == "POST" and "/reconciled-days" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/reconciled-days.*"), fail_reconciled)

            # Open Balance Check-In modal for today, enter different balance $1500
            await page.evaluate(f"() => openReconcileModal('{today_iso}')")
            await page.wait_for_selector("#reconcileModal.modal-overlay--open")
            if await page.locator("#reconcileMatchNoBtn").is_visible():
                await page.click("#reconcileMatchNoBtn")
            else:
                await page.evaluate("() => enterBalanceCheckInEditMode()")
            await page.fill("#reconcileActualAmount", "1500")
            await page.click("#reconcileSaveBtn")
            await page.wait_for_timeout(800)

            err_text = await page.inner_text("#reconcileErr")
            modal_open = await page.locator("#reconcileModal.modal-overlay--open").count()
            db_after = db_state_for_family(fid)
            snap_immediate = await cal_snapshot(page, acct["expense_iso"])

            await page.unroute(re.compile(rf".*/api/families/{fid}/reconciled-days.*"))
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_after_reload = await cal_snapshot(page, acct["expense_iso"])
            check_cell_after_reload = await cal_snapshot(page, today_iso)

            results["F19-2"] = {
                "before_db": {"verified": before_db["verified_balances"], "reconciled": before_db["reconciled_days"]},
                "err_text": err_text,
                "modal_still_open": modal_open,
                "after_db": {"verified": db_after["verified_balances"], "reconciled": db_after["reconciled_days"]},
                "before_snap_day20": before_snap["cellBalance"],
                "immediate_snap_day20": snap_immediate["cellBalance"],
                "after_reload_snap_day20": snap_after_reload["cellBalance"],
                "after_reload_check_cell": check_cell_after_reload,
            }
            print("  F19-2 RESULT:", json.dumps(results["F19-2"], indent=2)[:700], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-3: confirmBalanceMatchesForecast & saveEditAdjustment — Step 1 DELETE verified-balances OK, Step 2 POST reconciled-days -> 500
        # =====================================================================
        print("[RUN] F19-3: confirmBalanceMatchesForecast & saveEditAdjustment step 2 -> 500", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            # Seed verified balance $1500 on check_iso (day 15) -> day 20 balance becomes $1300
            api_sync("POST", f"/api/families/{fid}/verified-balances", token=acct["token"], body={"date": acct["check_iso"], "amount": 1500.0})
            await login_and_open(page, acct)
            before_snap = await cal_snapshot(page, acct["expense_iso"])
            before_db = db_state_for_family(fid)

            async def fail_reconciled(route):
                if route.request.method == "POST" and "/reconciled-days" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/reconciled-days.*"), fail_reconciled)

            # Trigger saveEditAdjustment matching original forecast ($1000) — real user path from adjusted day
            await page.evaluate(f"() => openEditAdjustmentModal('{acct['check_iso']}', {{ mode: 'edit' }})")
            await page.wait_for_selector("#editAdjustmentModal.modal-overlay--open")
            await page.fill("#editAdjustmentAmount", "1000")
            await page.wait_for_timeout(150)
            await page.click("#editAdjustmentSaveBtn")
            await page.wait_for_timeout(800)

            err_edit = await page.inner_text("#editAdjustmentErr")
            db_after_edit = db_state_for_family(fid)
            snap_immediate_edit = await cal_snapshot(page, acct["expense_iso"])

            await page.unroute(re.compile(rf".*/api/families/{fid}/reconciled-days.*"))
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_reload_edit = await cal_snapshot(page, acct["expense_iso"])

            # Also test confirmBalanceMatchesForecast directly on a fresh verified balance
            api_sync("POST", f"/api/families/{fid}/verified-balances", token=acct["token"], body={"date": acct["check_iso"], "amount": 1500.0})
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            await page.route(re.compile(rf".*/api/families/{fid}/reconciled-days.*"), fail_reconciled)
            await page.evaluate(f"() => {{ reconcileActiveDate = '{acct['check_iso']}'; }}")
            confirm_err = await page.evaluate(
                "async () => { try { await confirmBalanceMatchesForecast(); return null; } catch (e) { return e.message; } }"
            )
            db_after_confirm = db_state_for_family(fid)
            snap_after_confirm = await cal_snapshot(page, acct["expense_iso"])

            results["F19-3"] = {
                "before_db_verified": before_db["verified_balances"],
                "before_snap_day20": before_snap["cellBalance"],
                "saveEditAdjustment_step2_fail": {
                    "err": err_edit,
                    "db_verified_after": db_after_edit["verified_balances"],
                    "db_reconciled_after": db_after_edit["reconciled_days"],
                    "snap_immediate_day20": snap_immediate_edit["cellBalance"],
                    "snap_after_reload_day20": snap_reload_edit["cellBalance"],
                },
                "confirmBalanceMatchesForecast_step2_fail": {
                    "err": confirm_err,
                    "db_verified_after": db_after_confirm["verified_balances"],
                    "db_reconciled_after": db_after_confirm["reconciled_days"],
                    "snap_immediate_day20": snap_after_confirm["cellBalance"],
                },
            }
            print("  F19-3 RESULT:", json.dumps(results["F19-3"], indent=2)[:700], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-4: saveUncategorizedAssignments mid-loop failure + F20-6 stale calendar cache after success
        # =====================================================================
        print("[RUN] F19-4 & F20-6: saveUncategorizedAssignments partial fail & calendar cache", flush=True)
        ctx, page = await new_page()
        try:
            today = date.today()
            m1 = today.replace(day=1)
            acct = create_user_and_family(
                starting_balance="1000.00",
                expense_amount=None,
                extra_txs=[
                    {"date": m1.replace(day=10).isoformat(), "amount": "50.00", "description": "Uncat One", "category_id": None},
                    {"date": m1.replace(day=11).isoformat(), "amount": "60.00", "description": "Uncat Two", "category_id": None},
                    {"date": m1.replace(day=12).isoformat(), "amount": "70.00", "description": "Uncat Three", "category_id": None},
                ],
            )
            fid = acct["family_id"]
            tx_ids = acct["extra_ids"]
            await login_and_open(page, acct)
            day10_iso = m1.replace(day=10).isoformat()
            cal_before = await cal_snapshot(page, day10_iso)

            # Switch to Transactions tab
            await page.click("#navTransactionView")
            await page.wait_for_timeout(1000)

            # Fail PUT on 2nd tx only
            put_log = []

            async def fail_second_put(route):
                req = route.request
                if req.method == "PUT" and f"/api/families/{fid}/transactions/" in req.url:
                    put_log.append(req.url)
                    if f"/transactions/{tx_ids[1]}" in req.url:
                        await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated mid-loop 500"}')
                        return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions/\d+"), fail_second_put)

            # Trigger saveUncategorizedAssignments with all 3 queued (via UI selects if rendered, or verify select visibility)
            select_count = await page.locator("#uncatTxList select").count()
            if select_count >= 3:
                for i in range(3):
                    await page.locator("#uncatTxList select").nth(i).select_option(str(acct["groceries_cat_id"]))
                await page.click("#uncatTxSaveBtn")
                await page.wait_for_timeout(1000)
            else:
                # Populate upcomingActualItems + pending map via the same code path
                await page.evaluate(
                    f"""async () => {{
                      await loadUpcomingTransactionsPanel();
                      for (const id of {json.dumps(tx_ids)}) {{
                        uncatPendingCategoryByTxId.set(id, {acct['groceries_cat_id']});
                      }}
                      await saveUncategorizedAssignments();
                    }}"""
                )

            pending_after_partial = await page.evaluate("() => [...uncatPendingCategoryByTxId.entries()]")
            db_after_partial = db_state_for_family(fid)["transactions"]

            # Now unroute and let retry succeed -> check if Calendar view shows updated category or stale cache!
            await page.unroute(re.compile(rf".*/api/families/{fid}/transactions/\d+"))
            put_log_retry = []

            async def log_retry_puts(route):
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    put_log_retry.append(route.request.url)
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions/\d+"), log_retry_puts)
            if select_count >= 3 and await page.locator("#uncatTxSaveBtn").is_visible():
                await page.click("#uncatTxSaveBtn")
                await page.wait_for_timeout(1000)
            else:
                await page.evaluate("async () => { await saveUncategorizedAssignments(); }")
                await page.wait_for_timeout(500)

            db_after_full = db_state_for_family(fid)["transactions"]
            # Navigate back to Calendar tab (SPA navigation, no full reload)
            await page.click("#navCalendarView")
            await page.wait_for_timeout(1000)
            await wait_calendar_settled(page)
            cal_after_save = await cal_snapshot(page, day10_iso)

            # Reload to compare true server render
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            cal_after_reload = await cal_snapshot(page, day10_iso)

            results["F19-4_and_F20-6"] = {
                "select_count": select_count,
                "put_log_first": put_log,
                "pending_after_partial": pending_after_partial,
                "db_after_partial": db_after_partial,
                "put_log_retry": put_log_retry,
                "db_after_full": db_after_full,
                "cal_before_day10_lines": cal_before["cellTxLines"],
                "cal_after_save_day10_lines": cal_after_save["cellTxLines"],
                "cal_after_reload_day10_lines": cal_after_reload["cellTxLines"],
                "expected_category_name": acct["groceries_cat_name"],
            }
            print("  F19-4/F20-6 RESULT:", json.dumps(results["F19-4_and_F20-6"], indent=2)[:800], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-5: tryRecoverAccountSetupDraft concurrent two-tab race
        # =====================================================================
        print("[RUN] F19-5: tryRecoverAccountSetupDraft two-tab concurrent race", flush=True)
        ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            acct = create_user_and_family(starting_balance=None, expense_amount=None)
            fid = acct["family_id"]
            page1 = await ctx.new_page()
            page2 = await ctx.new_page()

            # Log in on page1 first to get session cookie/token in shared context
            await page1.goto(SMOKE_ORIGIN + "/login.html", wait_until="domcontentloaded")
            await page1.fill("#email", acct["email"])
            await page1.fill("#password", PASSWORD)
            await page1.click("#loginBtn")
            await page1.wait_for_url(re.compile(r"/calendar/?"), timeout=20_000)
            await page1.wait_for_timeout(500)

            # Seed bw_account_setup_draft in shared localStorage (simulating interrupted onboarding recovery)
            draft = {
                "version": 1,
                "email": acct["email"],
                "account": {
                    "name": "Checking",
                    "type": "checking",
                    "starting_balance": 1000,
                    "starting_balance_date": acct["month_start_iso"],
                },
                "transactions": [
                    {
                        "date": acct["expense_iso"],
                        "kind": "expense",
                        "amount": 150,
                        "description": "Starter Bill",
                        "recurrence": "once",
                        "category_id": acct["other_cat_id"],
                    }
                ],
            }
            await page1.evaluate(
                """(d) => {
                  localStorage.setItem('bw_account_setup_draft', JSON.stringify(d));
                  localStorage.setItem('bw_onboarding_recovery_pending', '1');
                }""",
                draft,
            )

            # Delay POST /accounts by 600ms (non-blocking) on context so both tabs enter recovery before clearing draft
            post_acct_calls = []

            async def delay_post_accounts(route):
                if route.request.method == "POST" and f"/api/families/{fid}/accounts" in route.request.url:
                    post_acct_calls.append(time.time())
                    await asyncio.sleep(0.6)
                await route.continue_()

            await ctx.route(re.compile(rf".*/api/families/{fid}/accounts.*"), delay_post_accounts)

            # Open both tabs to /calendar/ concurrently!
            await asyncio.gather(
                page1.goto(SMOKE_ORIGIN + "/calendar/", wait_until="domcontentloaded"),
                page2.goto(SMOKE_ORIGIN + "/calendar/", wait_until="domcontentloaded"),
            )
            await asyncio.sleep(3.5)
            db_after_race = db_state_for_family(fid)
            snap1 = await cal_snapshot(page1, acct["expense_iso"])

            results["F19-5"] = {
                "post_accounts_calls": len(post_acct_calls),
                "db_accounts": db_after_race["accounts"],
                "db_transactions": db_after_race["transactions"],
                "snap1_day20_balance": snap1["cellBalance"],
                "snap1_totals": snap1["totals"],
            }
            print("  F19-5 RESULT:", json.dumps(results["F19-5"], indent=2)[:700], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-6: Double-click #addAccountBtn under true async 1.0s latency
        # =====================================================================
        print("[RUN] F19-6: Double-click #addAccountBtn under non-blocking async delay", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance=None, expense_amount=None)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            await page.click("#navSettingsView")
            await page.wait_for_timeout(600)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.click("#openAccountModalBtn")
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            await page.fill("#accountName", "Checking")
            await page.fill("#accountStartingBalance", "1000")
            await page.fill("#accountStartingBalanceDate", acct["month_start_iso"])

            post_count = 0

            async def delay_acct_post(route):
                nonlocal post_count
                if route.request.method == "POST" and f"/api/families/{fid}/accounts" in route.request.url:
                    post_count += 1
                    await asyncio.sleep(1.0)
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/accounts.*"), delay_acct_post)

            # Fire two rapid clicks (100ms apart) — realistic double-click
            await page.click("#addAccountBtn")
            await asyncio.sleep(0.1)
            btn_disabled_in_flight = await page.is_disabled("#addAccountBtn")
            if not btn_disabled_in_flight:
                await page.click("#addAccountBtn")
            await asyncio.sleep(2.2)

            db_after = db_state_for_family(fid)
            results["F19-6"] = {
                "btn_disabled_in_flight": btn_disabled_in_flight,
                "post_accounts_requests": post_count,
                "db_accounts_count": len(db_after["accounts"]),
                "db_accounts": db_after["accounts"],
            }
            print("  F19-6 RESULT:", json.dumps(results["F19-6"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-1: Edit Account Starting Balance -> Calendar, Chart, Cash Health, Next Month STALE CACHE!
        # =====================================================================
        print("[RUN] F20-1: Edit Account starting_balance ($1000 -> $5000) stale cache check", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(
                starting_balance="1000.00",
                expense_amount="200.00",
                expense_day=20,
                min_threshold=900.0,  # $800 is below $900 target -> triggers Below target; $4800 is healthy!
            )
            fid = acct["family_id"]
            await login_and_open(page, acct)
            snap_m0_before = await cal_snapshot(page, acct["expense_iso"])

            # Visit Next Month so it is also cached in calendarMonthViewCache & calendarMonthDailyCache
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            snap_m1_before = await cal_snapshot(page, acct["next_month_day10"])

            # Return to current month
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)

            # Go to Settings -> Accounts -> Edit Checking starting balance $1000 -> $5000
            await page.click("#navSettingsView")
            await page.wait_for_timeout(500)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.locator(".settings-account-edit-btn").first.click()
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            await page.fill("#accountStartingBalance", "5000")

            daily_requests_after_edit = []

            async def track_daily(route):
                if "/calendar-month-daily" in route.request.url:
                    daily_requests_after_edit.append(route.request.url)
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), track_daily)

            await page.click("#saveAccountEditBtn")
            await page.wait_for_timeout(1200)

            db_after = db_state_for_family(fid)["accounts"]

            # Return to Calendar tab (no full page reload — normal customer workflow!)
            await page.click("#navCalendarView")
            await page.wait_for_timeout(1000)
            await wait_calendar_settled(page)
            snap_m0_after = await cal_snapshot(page, acct["expense_iso"])

            # Navigate to Next Month
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            snap_m1_after = await cal_snapshot(page, acct["next_month_day10"])
            daily_requests_before_reload = list(daily_requests_after_edit)

            # Full page reload to confirm true server balances
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_m0_reload = await cal_snapshot(page, acct["expense_iso"])

            results["F20-1"] = {
                "db_accounts_after": db_after,
                "daily_requests_before_reload": daily_requests_before_reload,
                "daily_requests_total_including_reload": daily_requests_after_edit,
                "before_m0": {
                    "balance_day20": snap_m0_before["cellBalance"],
                    "chart_ending": snap_m0_before["chartEnding"],
                    "cash_health": snap_m0_before["cashHealth"],
                    "epoch": snap_m0_before["calendarDataEpoch"],
                },
                "before_m1_day10": snap_m1_before["cellBalance"],
                "after_edit_no_reload_m0": {
                    "balance_day20": snap_m0_after["cellBalance"],
                    "chart_ending": snap_m0_after["chartEnding"],
                    "cash_health": snap_m0_after["cashHealth"],
                    "epoch": snap_m0_after["calendarDataEpoch"],
                },
                "after_edit_no_reload_m1_day10": snap_m1_after["cellBalance"],
                "after_full_reload_m0": {
                    "balance_day20": snap_m0_reload["cellBalance"],
                    "chart_ending": snap_m0_reload["chartEnding"],
                    "cash_health": snap_m0_reload["cashHealth"],
                },
            }
            print("  F20-1 RESULT:", json.dumps(results["F20-1"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-2: Add Account ($2,000 Checking from 0-account state) -> Calendar, Chart, Cash Health STALE CACHE!
        # =====================================================================
        print("[RUN] F20-2: Add account ($2000 Checking) stale cache check", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance=None, expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            snap_before = await cal_snapshot(page, acct["expense_iso"])

            await page.click("#navSettingsView")
            await page.wait_for_timeout(500)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.click("#openAccountModalBtn")
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            await page.fill("#accountName", "Checking")
            await page.select_option("#accountType", "checking")
            await page.fill("#accountStartingBalance", "2000")
            await page.fill("#accountStartingBalanceDate", acct["month_start_iso"])
            await page.click("#addAccountBtn")
            await page.wait_for_timeout(1200)

            await page.click("#navCalendarView")
            await page.wait_for_timeout(1000)
            await wait_calendar_settled(page)
            snap_after_no_reload = await cal_snapshot(page, acct["expense_iso"])

            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_after_reload = await cal_snapshot(page, acct["expense_iso"])

            results["F20-2"] = {
                "db_accounts": db_state_for_family(fid)["accounts"],
                "before_day20": snap_before["cellBalance"],
                "before_chart_ending": snap_before["chartEnding"],
                "after_add_no_reload_day20": snap_after_no_reload["cellBalance"],
                "after_add_no_reload_chart_ending": snap_after_no_reload["chartEnding"],
                "after_reload_day20": snap_after_reload["cellBalance"],
                "after_reload_chart_ending": snap_after_reload["chartEnding"],
            }
            print("  F20-2 RESULT:", json.dumps(results["F20-2"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-3: Normal Tx Add / Edit / Delete + Month Navigation (verifying R1 & invalidation!)
        # =====================================================================
        print("[RUN] F20-3: Tx Add/Edit/Delete + Month Navigation consistency check", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            # Cache next month
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_initial = (await cal_snapshot(page, acct["next_month_day10"]))["cellBalance"]
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)

            # Edit tx $200 -> $500
            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "500")
            await page.click("#txEditSave")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            m0_after_edit = await cal_snapshot(page, acct["expense_iso"])

            # Navigate to M+1 -> should be $500 (not cached $800!)
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_after_edit = await cal_snapshot(page, acct["next_month_day10"])

            # Navigate back to M and delete tx -> should be $1,000
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)
            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.click("#txEditDelete")
            await page.wait_for_selector("#bwConfirmOk")
            await page.click("#bwConfirmOk")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            m0_after_delete = await cal_snapshot(page, acct["expense_iso"])

            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_after_delete = await cal_snapshot(page, acct["next_month_day10"])

            results["F20-3"] = {
                "m1_initial": m1_initial,
                "m0_after_edit": {"balance": m0_after_edit["cellBalance"], "totals": m0_after_edit["totals"], "chartEnding": m0_after_edit["chartEnding"]},
                "m1_after_edit": m1_after_edit["cellBalance"],
                "m0_after_delete": {"balance": m0_after_delete["cellBalance"], "totals": m0_after_delete["totals"], "chartEnding": m0_after_delete["chartEnding"]},
                "m1_after_delete": m1_after_delete["cellBalance"],
            }
            print("  F20-3 RESULT:", json.dumps(results["F20-3"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-4: Stale in-flight calendar-month-daily race during transaction mutation
        # =====================================================================
        print("[RUN] F20-4: Stale in-flight M+1 daily response racing against M tx edit", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            # Clear M+1 from cache so navigating to M+1 must fetch it
            await page.evaluate(
                f"() => {{ calendarMonthDailyCache.clear(); calendarMonthViewCache.clear(); }}"
            )
            delayed_once = False
            m1_ym = acct["next_month"]

            async def delay_first_m1_daily(route):
                nonlocal delayed_once
                if (
                    not delayed_once
                    and f"month={m1_ym}" in route.request.url
                    and "/calendar-month-daily" in route.request.url
                ):
                    delayed_once = True
                    # Fetch real OLD response now, then hold it for 2.0s before returning!
                    resp = await route.fetch()
                    body = await resp.body()
                    await asyncio.sleep(2.0)
                    await route.fulfill(status=resp.status, headers=resp.headers, body=body)
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), delay_first_m1_daily)

            # Click Next Month (fires slow M+1 request with old $800 balance)
            await page.click("#calendarNextMonth")
            await asyncio.sleep(0.35)
            # Immediately go back to M and edit tx $200 -> $500 while slow M+1 is still in flight
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)
            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "500")
            await page.click("#txEditSave")
            await asyncio.sleep(2.5)  # Wait for slow old M+1 response to arrive!
            await wait_calendar_settled(page)

            # Now navigate to M+1 and see whether it shows $500 or stale $800!
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_after_race = await cal_snapshot(page, acct["next_month_day10"])

            results["F20-4"] = {
                "delayed_once": delayed_once,
                "m1_after_race_day10_balance": m1_after_race["cellBalance"],
                "expected_balance": "$500.00",
            }
            print("  F20-4 RESULT:", json.dumps(results["F20-4"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-5: rememberCalendarMonthDaily signature drift does NOT clear cffPeriodResultCache
        # =====================================================================
        print("[RUN] F20-5: rememberCalendarMonthDaily sig drift vs cffPeriodResultCache", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            # Populate both 30d and 90d in cffPeriodResultCache ($800 ending)
            await page.click('[data-cff-range="90d"]')
            await page.wait_for_timeout(700)
            chart_90d_before = (await cal_snapshot(page))["chartEnding"]
            await page.click('[data-cff-range="30d"]')
            await page.wait_for_timeout(500)
            chart_30d_before = (await cal_snapshot(page))["chartEnding"]

            # Simulate out-of-band edit (e.g. another tab/device) changing tx $200 -> $600 (true balance $400)
            api_sync(
                "PUT",
                f"/api/families/{fid}/transactions/{acct['tx_id']}",
                token=acct["token"],
                body={
                    "date": acct["expense_iso"],
                    "kind": "expense",
                    "amount": 600.0,
                    "description": "Audit Expense",
                    "category_id": acct["other_cat_id"],
                },
            )

            # User navigates forward 4 months (past warm window M-1..M+3 to uncached M+4 with pad_months=1,
            # which returns M+3 with NEW sig -> triggers rememberCalendarMonthDaily() where prev.sig !== sig!)
            for _ in range(4):
                await page.click("#calendarNextMonth")
                await wait_calendar_settled(page)
            # Navigate back 4 months to current month -> calendar fetches fresh $400!
            for _ in range(4):
                await page.click("#calendarPrevMonth")
                await wait_calendar_settled(page)
            cal_after_drift = await cal_snapshot(page, acct["expense_iso"])

            # Now user clicks 90d on Forecast Chart -> hits stale cffPeriodResultCache?
            await page.click('[data-cff-range="90d"]')
            await page.wait_for_timeout(700)
            chart_90d_after = (await cal_snapshot(page))["chartEnding"]

            results["F20-5"] = {
                "chart_30d_before": chart_30d_before,
                "chart_90d_before": chart_90d_before,
                "calendar_day20_after_drift": cal_after_drift["cellBalance"],
                "chart_30d_after_drift": cal_after_drift["chartEnding"],
                "chart_90d_after_drift": chart_90d_after,
                "expected_true_balance": "$400",
            }
            print("  F20-5 RESULT:", json.dumps(results["F20-5"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-7: removeAdjustmentForDate -> refreshAfterBalanceRecordChange fails on GET verified-balances -> stale Cash Health
        # =====================================================================
        print("[RUN] F20-7: removeAdjustmentForDate partial refresh failure -> stale Cash Health", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(
                starting_balance="1000.00",
                expense_amount="200.00",
                expense_day=20,
                min_threshold=900.0,
            )
            fid = acct["family_id"]
            # Add verified balance $1500 on day 15 -> day 20 is $1300 (healthy, above $900)
            api_sync("POST", f"/api/families/{fid}/verified-balances", token=acct["token"], body={"date": acct["check_iso"], "amount": 1500.0})
            await login_and_open(page, acct)
            before_snap = await cal_snapshot(page, acct["expense_iso"])

            # Fail GET /verified-balances during refreshAfterBalanceRecordChange
            async def fail_get_vb(route):
                if route.request.method == "GET" and "/verified-balances" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/verified-balances.*"), fail_get_vb)

            # Remove adjustment via real function
            await page.evaluate(f"() => openRemoveAdjustmentConfirm('{acct['check_iso']}')")
            await page.wait_for_selector("#removeAdjustmentModal.modal-overlay--open")
            await page.click("#removeAdjustmentConfirmBtn")
            await page.wait_for_timeout(1500)

            after_snap = await cal_snapshot(page, acct["expense_iso"])
            db_after = db_state_for_family(fid)["verified_balances"]

            results["F20-7"] = {
                "before_day20": before_snap["cellBalance"],
                "before_cash_health": before_snap["cashHealth"],
                "before_chart_ending": before_snap["chartEnding"],
                "db_verified_after": db_after,
                "after_remove_day20": after_snap["cellBalance"],
                "after_remove_cash_health": after_snap["cashHealth"],
                "after_remove_chart_ending": after_snap["chartEnding"],
            }
            print("  F20-7 RESULT:", json.dumps(results["F20-7"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-8: Reports Out-of-Order Stale Response Overwrite (TRUE non-blocking async delay!)
        # =====================================================================
        print("[RUN] F20-8: Reports out-of-order stale response overwrite (Income/Expense, Breakdown, RiskCal, Projection)", flush=True)
        ctx, page = await new_page()
        try:
            today = date.today()
            m0 = today.replace(day=1)
            # Reports horizon is FORWARD from today:
            # 30d = [today, today+29] -> includes $200 at today+5 ONLY
            # 90d = [today, today+89] -> includes $200 at today+5 AND $1500 at today+50 ($1700 total)
            d_near = (today + timedelta(days=5)).isoformat()
            d_far = (today + timedelta(days=50)).isoformat()
            acct = create_user_and_family(
                starting_balance="5000.00",
                starting_date=m0,
                expense_amount=None,
                extra_txs=[
                    {"date": d_near, "amount": "200.00", "description": "Near Expense", "category_id": None},
                    {"date": d_far, "amount": "1500.00", "description": "Far Expense", "category_id": None},
                ],
            )
            api_sync("PUT", f"/api/families/{acct['family_id']}/transactions/{acct['extra_ids'][0]}", token=acct["token"],
                     body={"date": d_near, "kind": "expense", "amount": 200.0, "description": "Near Expense", "category_id": acct["groceries_cat_id"]})
            api_sync("PUT", f"/api/families/{acct['family_id']}/transactions/{acct['extra_ids'][1]}", token=acct["token"],
                     body={"date": d_far, "kind": "expense", "amount": 1500.0, "description": "Far Expense", "category_id": acct["other_cat_id"]})
            fid = acct["family_id"]

            await login_and_open(page, acct)
            await page.click("#navReportsView")
            await page.wait_for_timeout(1500)

            # --- 8a: refreshTxnBreakdownReport, refreshIncomeExpenseReport, refreshProjectionChart race ---
            # Delay 90d queries (end_date >= d_far or days=90) by 2.0s; let 30d return immediately!
            delayed_wide_calls = []
            fast_narrow_calls = []

            async def stagger_reports(route):
                url = route.request.url
                qs = parse_qs(urlparse(url).query)
                if f"/api/families/{fid}/transactions" in url and "end_date=" in url:
                    ed = (qs.get("end_date") or [""])[0]
                    if ed and ed >= d_far:
                        delayed_wide_calls.append(("tx", ed))
                        resp = await route.fetch()
                        body = await resp.body()
                        await asyncio.sleep(2.0)
                        await route.fulfill(status=resp.status, headers=resp.headers, body=body)
                        return
                    else:
                        fast_narrow_calls.append(("tx", ed))
                elif f"/api/families/{fid}/projection" in url:
                    days_val = int((qs.get("days") or ["30"])[0])
                    if days_val >= 60:
                        delayed_wide_calls.append(("proj", days_val))
                        resp = await route.fetch()
                        body = await resp.body()
                        await asyncio.sleep(2.0)
                        await route.fulfill(status=resp.status, headers=resp.headers, body=body)
                        return
                    else:
                        fast_narrow_calls.append(("proj", days_val))
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/(transactions|projection).*"), stagger_reports)

            # Click "90 days" (fires slow 2.0s requests), then 250ms later click "30 days" (fast)!
            await page.click('#chartPanel .reports-horizon__btn[data-report-days="90"]')
            await asyncio.sleep(0.25)
            await page.click('#chartPanel .reports-horizon__btn[data-report-days="30"]')
            await asyncio.sleep(0.7)

            reports_mid = await page.evaluate(
                """() => ({
                  activeHorizonBtn: document.querySelector('#chartPanel .reports-horizon__btn.is-active')?.dataset?.reportDays || '',
                  activeRange: document.getElementById('chartRangeDisplayText')?.innerText || '',
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbBody: document.getElementById('txnBreakdownTableBody')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            # Wait for slow 90-day responses to arrive and potentially OVERWRITE the 30-day UI!
            await asyncio.sleep(2.2)
            reports_after_slow = await page.evaluate(
                """() => ({
                  activeHorizonBtn: document.querySelector('#chartPanel .reports-horizon__btn.is-active')?.dataset?.reportDays || '',
                  activeRange: document.getElementById('chartRangeDisplayText')?.innerText || '',
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbBody: document.getElementById('txnBreakdownTableBody')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            await page.unroute(re.compile(rf".*/api/families/{fid}/(transactions|projection).*"))

            # --- 8b: refreshRiskCalendarMonth race ---
            m1_day5 = shift_month(m0, 1).replace(day=5).isoformat()
            api_sync("POST", f"/api/families/{fid}/transactions", token=acct["token"],
                     body={"date": m1_day5, "kind": "expense", "amount": 2500.0, "description": "Big NextMonth", "category_id": acct["other_cat_id"]})
            m1_ym = acct["next_month"]
            risk_delayed = False

            async def delay_m1_risk(route):
                nonlocal risk_delayed
                if not risk_delayed and f"month={m1_ym}" in route.request.url and "/calendar-month-daily" in route.request.url:
                    risk_delayed = True
                    resp = await route.fetch()
                    body = await resp.body()
                    await asyncio.sleep(1.8)
                    await route.fulfill(status=resp.status, headers=resp.headers, body=body)
                    return
                await route.continue_()

            await page.evaluate("() => { calendarMonthDailyCache.clear(); }")
            await page.click('#reportsLeftNav button:has-text("Risk Calendar")')
            await page.wait_for_selector("#reportsRiskCalNext", state="visible", timeout=10000)
            await page.wait_for_timeout(400)
            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), delay_m1_risk)
            # Click Next Month twice rapidly on Risk Calendar (M -> M+1 slow, -> M+2 fast)
            await page.click("#reportsRiskCalNext")
            await asyncio.sleep(0.2)
            await page.click("#reportsRiskCalNext")
            await asyncio.sleep(0.6)
            risk_mid = await page.evaluate(
                """() => ({
                  label: document.getElementById('reportsRiskCalMonthLabel')?.innerText || '',
                  viewYm: typeof riskCalendarViewYm === 'string' ? riskCalendarViewYm : '',
                  firstCellIso: document.querySelector('#reportsRiskHeatmapGrid [data-iso]')?.getAttribute('data-iso') || '',
                  insight: document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            await asyncio.sleep(1.8)
            risk_after = await page.evaluate(
                """() => ({
                  label: document.getElementById('reportsRiskCalMonthLabel')?.innerText || '',
                  viewYm: typeof riskCalendarViewYm === 'string' ? riskCalendarViewYm : '',
                  firstCellIso: document.querySelector('#reportsRiskHeatmapGrid [data-iso]')?.getAttribute('data-iso') || '',
                  insight: document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )

            # --- 8c: Check #calendarMode visibility in customer UI ---
            cal_mode_info = await page.evaluate(
                """() => {
                  const el = document.getElementById('calendarMode');
                  if (!el) return { exists: false };
                  const st = window.getComputedStyle(el);
                  const rect = el.getBoundingClientRect();
                  const parentSt = el.parentElement ? window.getComputedStyle(el.parentElement) : null;
                  return {
                    exists: true,
                    hidden: el.hidden,
                    tabIndex: el.tabIndex,
                    display: st.display,
                    visibility: st.visibility,
                    width: rect.width,
                    height: rect.height,
                    parentDisplay: parentSt ? parentSt.display : null,
                  };
                }"""
            )

            results["F20-8"] = {
                "delayed_wide_calls": delayed_wide_calls,
                "fast_narrow_calls": fast_narrow_calls,
                "reports_mid_at_30d": reports_mid,
                "reports_after_slow_90d_arrives": reports_after_slow,
                "risk_delayed": risk_delayed,
                "risk_mid_at_m2": risk_mid,
                "risk_after_slow_m1_arrives": risk_after,
                "calendarMode_ui": cal_mode_info,
            }
            print("  F20-8 RESULT:", json.dumps(results["F20-8"], indent=2)[:1500], flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-9: Recurring edit/delete + post-save refresh failure + month navigation
        # =====================================================================
        print("[RUN] F20-9: Recurring series edit/override + month navigation + post-save daily fail", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount=None)
            fid = acct["family_id"]
            day10_m0 = date.today().replace(day=10).isoformat()
            day10_m1 = acct["next_month_day10"]
            # Create monthly recurring expense $150 on day 10
            exp = api_sync(
                "POST",
                f"/api/families/{fid}/expected-transactions",
                token=acct["token"],
                body={
                    "account_id": acct["account_id"],
                    "start_date": day10_m0,
                    "recurrence": "monthly",
                    "description": "Monthly Gym",
                    "kind": "expense",
                    "amount": 150.0,
                    "category_id": acct["other_cat_id"],
                },
            )
            await login_and_open(page, acct)
            m0_before = await cal_snapshot(page, day10_m0)
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_before = await cal_snapshot(page, day10_m1)
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)

            # Edit recurring item ("This and future occurrences") $150 -> $300
            await page.locator(f'.cal-cell[data-iso="{day10_m0}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "300")
            await page.click("#txEditSave")
            await page.wait_for_selector("#txEditApplyScopeModal.modal-overlay--open")
            await page.click("#txEditApplyScopeSeriesBtn")
            await page.click("#txEditApplyScopeSaveBtn")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            m0_after_series = await cal_snapshot(page, day10_m0)

            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_after_series = await cal_snapshot(page, day10_m1)

            # Now edit M+1 occurrence ("Only this occurrence") to $400 while failing post-save /calendar-month-daily -> verify R1!
            async def fail_daily(route):
                if "/calendar-month-daily" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), fail_daily)
            await page.locator(f'.cal-cell[data-iso="{day10_m1}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "400")
            await page.click("#txEditSave")
            await page.wait_for_selector("#txEditApplyScopeModal.modal-overlay--open")
            await page.click("#txEditApplyScopeInstanceBtn")
            await page.click("#txEditApplyScopeSaveBtn")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            m1_after_override_fail = await cal_snapshot(page, day10_m1)

            await page.unroute(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"))
            if await page.locator("#bwCalendarDataRetry").is_visible():
                await page.click("#bwCalendarDataRetry")
                await page.wait_for_timeout(1000)
                await wait_calendar_settled(page)
            m1_after_retry = await cal_snapshot(page, day10_m1)

            results["F20-9"] = {
                "m0_before": {"bal": m0_before["cellBalance"], "totals": m0_before["totals"]},
                "m1_before": {"bal": m1_before["cellBalance"], "totals": m1_before["totals"]},
                "m0_after_series_300": {"bal": m0_after_series["cellBalance"], "totals": m0_after_series["totals"]},
                "m1_after_series_300": {"bal": m1_after_series["cellBalance"], "totals": m1_after_series["totals"]},
                "m1_after_override_400_daily500": {
                    "bal": m1_after_override_fail["cellBalance"],
                    "banner": m1_after_override_fail["bannerText"],
                    "totals": m1_after_override_fail["totals"],
                    "chartEnding": m1_after_override_fail["chartEnding"],
                },
                "m1_after_retry": {"bal": m1_after_retry["cellBalance"], "totals": m1_after_retry["totals"]},
            }
            print("  F20-9 RESULT:", json.dumps(results["F20-9"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F20-10: Reports stale after Calendar tx edit & Settings account balance edit (no reload)
        # =====================================================================
        print("[RUN] F20-10: Reports freshness after Calendar tx edit & Settings account edit", flush=True)
        ctx, page = await new_page()
        try:
            today = date.today()
            tx_day = (today + timedelta(days=5)).isoformat()
            acct = create_user_and_family(
                starting_balance="1000.00",
                starting_date=today.replace(day=1),
                expense_amount=None,
                extra_txs=[{"date": tx_day, "amount": "200.00", "description": "Report Test Tx"}],
            )
            fid = acct["family_id"]
            tx_id = acct["extra_ids"][0]
            await login_and_open(page, acct)

            # Visit Reports first so all Report views/caches are populated
            await page.click("#navReportsView")
            await page.wait_for_timeout(1400)
            rep_initial = await page.evaluate(
                """() => ({
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            # Also visit Risk Calendar so it is populated
            await page.click('#reportsLeftNav button:has-text("Risk Calendar")')
            await page.wait_for_timeout(800)
            risk_initial = await page.evaluate(
                "() => document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )
            await page.click('#reportsLeftNav button:has-text("Balance Trendline")')
            await page.wait_for_timeout(400)

            # 1) Go to Forecast, edit tx $200 -> $600, return to Reports (no reload)
            await page.click("#navCalendarView")
            await wait_calendar_settled(page)
            await page.locator(f'.cal-cell[data-iso="{tx_day}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "600")
            await page.click("#txEditSave")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)

            await page.click("#navReportsView")
            await page.wait_for_timeout(1400)
            rep_after_tx_edit = await page.evaluate(
                """() => ({
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )

            # 2) Go to Settings -> Accounts -> edit starting balance $1000 -> $5000, return to Reports (no reload)
            await page.click("#navSettingsView")
            await page.wait_for_timeout(500)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.locator(".settings-account-edit-btn").first.click()
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            await page.fill("#accountStartingBalance", "5000")
            await page.click("#saveAccountEditBtn")
            await page.wait_for_timeout(1200)

            await page.click("#navReportsView")
            await page.wait_for_timeout(1400)
            rep_after_acct_edit = await page.evaluate(
                """() => ({
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            await page.click('#reportsLeftNav button:has-text("Risk Calendar")')
            await page.wait_for_timeout(900)
            risk_after_acct_edit = await page.evaluate(
                """() => ({
                  insight: document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  dayCellText: document.querySelector('#reportsRiskHeatmapGrid [data-iso="' + '%s' + '"]')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })""" % tx_day
            )

            results["F20-10"] = {
                "tx_day": tx_day,
                "initial": {"reports": rep_initial, "risk": risk_initial},
                "after_tx_edit_200_to_600": rep_after_tx_edit,
                "after_acct_edit_1000_to_5000": {"reports": rep_after_acct_edit, "risk": risk_after_acct_edit},
            }
            print("  F20-10 RESULT:", json.dumps(results["F20-10"], indent=2), flush=True)
        finally:
            await ctx.close()

        # =====================================================================
        # F19-7: Tx Add/Edit double-click guard + server-committed-but-client-aborted retry duplication
        # =====================================================================
        print("[RUN] F19-7: Tx double-click guard & aborted POST retry duplication", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)

            # 7a: Double-click #txEditSave under 1.0s async delay (expect guarded: only 1 PUT)
            put_count = 0
            async def delay_tx_put(route):
                nonlocal put_count
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    put_count += 1
                    await asyncio.sleep(1.0)
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions/.*"), delay_tx_put)
            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "250")
            await page.click("#txEditSave")
            await asyncio.sleep(0.1)
            edit_btn_disabled = await page.is_disabled("#txEditSave")
            if not edit_btn_disabled:
                await page.click("#txEditSave")
            await asyncio.sleep(1.6)
            await page.unroute(re.compile(rf".*/api/families/{fid}/transactions/.*"))

            # 7b: POST /transactions commits on server, then network drops before response reaches client -> user retries!
            aborted_once = False
            post_tx_calls = 0

            async def commit_then_abort_once(route):
                nonlocal aborted_once, post_tx_calls
                if route.request.method == "POST" and re.search(rf"/api/families/{fid}/transactions(\?|$)", route.request.url):
                    post_tx_calls += 1
                    if not aborted_once:
                        aborted_once = True
                        # Forward to server so it commits in SQLite, then abort client response (realistic timeout/drop!)
                        await route.fetch()
                        await route.abort("failed")
                        return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions.*"), commit_then_abort_once)
            # Open Add Transaction modal for day 12
            day12 = date.today().replace(day=12).isoformat()
            await page.evaluate(f"() => openTxAddModal('{day12}')")
            await page.wait_for_selector("#txAddModal.modal-overlay--open")
            await page.fill("#txAddAmount", "75")
            await page.select_option("#txAddCategoryId", str(acct["other_cat_id"]))
            await page.fill("#txAddNotes", "Dropped Connection Grocery")
            await page.wait_for_timeout(200)
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)

            err_after_drop = await page.inner_text("#txAddErr")
            db_after_drop = db_state_for_family(fid)["transactions"]
            # User sees error and clicks Add Transaction again (retry)
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)
            db_after_retry = db_state_for_family(fid)["transactions"]

            results["F19-7"] = {
                "edit_btn_disabled_in_flight": edit_btn_disabled,
                "edit_put_count": put_count,
                "post_tx_calls": post_tx_calls,
                "err_after_drop": err_after_drop,
                "db_txs_after_dropped_post": [t for t in db_after_drop if float(t["amount"]) == 75.0],
                "db_txs_after_user_retry": [t for t in db_after_retry if float(t["amount"]) == 75.0],
            }
            print("  F19-7 RESULT:", json.dumps(results["F19-7"], indent=2), flush=True)
        finally:
            await ctx.close()

        await browser.close()

    out_path = Path("/tmp/f19_f20_results.json")
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nALL TESTS COMPLETED. Saved to {out_path}", flush=True)


if __name__ == "__main__":
    asyncio.run(run_all())
