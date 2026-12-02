#!/usr/bin/env python3
"""
Part 2 targeted fault-injection tests for F-19 and F-20 (local SQLite only).
Captures full untruncated JSON for F19-1, F19-4/F20-6, F19-7, F20-5, F20-8, F20-9, F20-10, F20-11.
"""
import asyncio
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent))
CHROME_PATH = "/usr/bin/google-chrome-stable"
from audit_f19_f20_tests import (
    api_sync,
    cal_snapshot,
    create_user_and_family,
    db_state_for_family,
    login_and_open,
    shift_month,
    wait_calendar_settled,
)
from playwright.async_api import async_playwright


async def run_part2():
    results = {}
    out_path = Path("/tmp/f19_f20_part2_results.json")

    def save():
        out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME_PATH, headless=True)

        async def new_page():
            ctx = await browser.new_context(viewport={"width": 1440, "height": 960})
            page = await ctx.new_page()
            page.set_default_timeout(20000)
            return ctx, page

        # =====================================================================
        # 1. FULL F19-1: convertActualTransactionToRecurring step 2 DELETE -> 500
        # =====================================================================
        print("[RUN] P2-F19-1: convertActualTransactionToRecurring step 2 DELETE -> 500", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            tx_id = acct["tx_id"]
            await login_and_open(page, acct)
            before_snap = await cal_snapshot(page, acct["expense_iso"])

            fail_delete_once = True
            intercepted = []

            async def handle_route(route):
                nonlocal fail_delete_once
                req = route.request
                if req.method == "DELETE" and f"/transactions/{tx_id}" in req.url and fail_delete_once:
                    fail_delete_once = False
                    intercepted.append(("DELETE_FAILED_500", req.url))
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500 on step 2"}')
                    return
                if req.method == "POST" and "/expected-transactions" in req.url:
                    intercepted.append(("POST_EXPECTED_ALLOWED", req.url))
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/(transactions/{tx_id}|expected-transactions).*"), handle_route)

            await page.locator(f'.cal-cell[data-iso="{acct["expense_iso"]}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.select_option("#instanceRecurrence", "monthly")
            await page.click("#txEditSave")
            await page.wait_for_timeout(900)

            err_text_1 = await page.inner_text("#txEditErr")
            modal_still_open_1 = await page.locator("#txEditModal.modal-overlay--open").count()
            db_after_first = db_state_for_family(fid)
            snap_immediate_after_fail = await cal_snapshot(page, acct["expense_iso"])

            # Reload WITHOUT retrying -> does calendar double-count?
            await page.unroute(re.compile(rf".*/api/families/{fid}/(transactions/{tx_id}|expected-transactions).*"))
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_no_retry_reload = await cal_snapshot(page, acct["expense_iso"])

            # Separate user: what happens if user clicks Save a second time when modal stays open?
            ctx2, page2 = await new_page()
            acct2 = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid2 = acct2["family_id"]
            tx_id2 = acct2["tx_id"]
            await login_and_open(page2, acct2)
            fail_once_2 = True

            async def handle_route_2(route):
                nonlocal fail_once_2
                if route.request.method == "DELETE" and f"/transactions/{tx_id2}" in route.request.url and fail_once_2:
                    fail_once_2 = False
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page2.route(re.compile(rf".*/api/families/{fid2}/(transactions/{tx_id2}|expected-transactions).*"), handle_route_2)
            await page2.locator(f'.cal-cell[data-iso="{acct2["expense_iso"]}"] .cal-tx-part').first.click()
            await page2.wait_for_selector("#txEditModal.modal-overlay--open")
            await page2.select_option("#instanceRecurrence", "monthly")
            await page2.click("#txEditSave")
            await page2.wait_for_timeout(900)
            # User retries by clicking Save again!
            await page2.click("#txEditSave")
            await page2.wait_for_timeout(1200)
            await wait_calendar_settled(page2)
            db_after_retry = db_state_for_family(fid2)
            snap_after_retry = await cal_snapshot(page2, acct2["expense_iso"])
            await ctx2.close()

            results["F19-1"] = {
                "before_balance": before_snap["cellBalance"],
                "before_totals": before_snap["totals"],
                "intercepted": intercepted,
                "err_text_1": err_text_1,
                "modal_still_open_1": modal_still_open_1,
                "db_after_step2_fail": {
                    "transactions": db_after_first["transactions"],
                    "expected_transactions": db_after_first["expected_transactions"],
                },
                "snap_immediate_after_fail": {
                    "balance": snap_immediate_after_fail["cellBalance"],
                    "totals": snap_immediate_after_fail["totals"],
                    "lines": snap_immediate_after_fail["cellTxLines"],
                },
                "snap_no_retry_reload": {
                    "balance": snap_no_retry_reload["cellBalance"],
                    "totals": snap_no_retry_reload["totals"],
                    "lines": snap_no_retry_reload["cellTxLines"],
                    "chartEnding": snap_no_retry_reload["chartEnding"],
                },
                "after_user_retry": {
                    "db_tx_count": len(db_after_retry["transactions"]),
                    "db_expected_count": len(db_after_retry["expected_transactions"]),
                    "db_expected": db_after_retry["expected_transactions"],
                    "balance": snap_after_retry["cellBalance"],
                    "totals": snap_after_retry["totals"],
                    "lines": snap_after_retry["cellTxLines"],
                    "chartEnding": snap_after_retry["chartEnding"],
                },
            }
            save()
            print("  DONE P2-F19-1", flush=True)
        except Exception as e:
            results["F19-1"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 2. FULL F19-4 & F20-6: saveUncategorizedAssignments partial fail & calendar cache
        # =====================================================================
        print("[RUN] P2-F19-4/F20-6: saveUncategorizedAssignments partial fail & calendar cache", flush=True)
        ctx, page = await new_page()
        try:
            m0 = date.today().replace(day=1)
            acct = create_user_and_family(
                starting_balance="1000.00",
                expense_amount=None,
                extra_txs=[
                    {"date": m0.replace(day=10).isoformat(), "amount": "50.00", "description": "Uncat One", "category_id": None},
                    {"date": m0.replace(day=11).isoformat(), "amount": "60.00", "description": "Uncat Two", "category_id": None},
                    {"date": m0.replace(day=12).isoformat(), "amount": "70.00", "description": "Uncat Three", "category_id": None},
                ],
            )
            fid = acct["family_id"]
            tx_ids = acct["extra_ids"]
            await login_and_open(page, acct)
            day10 = m0.replace(day=10).isoformat()
            snap_before = await cal_snapshot(page, day10)

            # Fail 2nd PUT
            put_count = 0
            put_log = []
            async def fail_second_put(route):
                nonlocal put_count
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    put_count += 1
                    put_log.append(route.request.url)
                    if put_count == 2:
                        await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500 on item 2"}')
                        return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions/.*"), fail_second_put)
            await page.evaluate("() => openUncatTxModal()")
            await page.wait_for_selector("#uncatTxModal.modal-overlay--open")
            await page.wait_for_timeout(400)
            # Check what controls exist inside #uncatTxModal
            modal_controls = await page.evaluate(
                "() => Array.from(document.querySelectorAll('#uncatTxModal select, #uncatTxModal input, #uncatTxModal button')).map(el => ({tag: el.tagName, id: el.id, cls: el.className}))"
            )
            await page.evaluate(
                f"""() => {{
                  for (const id of {json.dumps(tx_ids)}) {{
                    uncatPendingCategoryByTxId.set(id, {acct['groceries_cat_id']});
                  }}
                  const btn = document.getElementById('uncatTxSaveBtn');
                  if (btn) btn.disabled = false;
                }}"""
            )
            await page.click("#uncatTxSaveBtn")
            await page.wait_for_timeout(1000)

            pending_after_fail = await page.evaluate("() => Array.from(uncatPendingCategoryByTxId.entries())")
            err_after_fail = await page.inner_text("#uncatTxErr")
            db_after_fail = db_state_for_family(fid)["transactions"]

            # Remove fault and retry Save (happy path completion)
            await page.unroute(re.compile(rf".*/api/families/{fid}/transactions/.*"))
            retry_puts = []
            async def log_retry_puts(route):
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    retry_puts.append(route.request.url)
                await route.continue_()
            await page.route(re.compile(rf".*/api/families/{fid}/transactions/.*"), log_retry_puts)

            await page.click("#uncatTxSaveBtn")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            snap_after_save_no_reload = await cal_snapshot(page, day10)

            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_after_reload = await cal_snapshot(page, day10)

            results["F19-4_F20-6"] = {
                "modal_controls_sample": modal_controls[:10],
                "put_log_first": put_log,
                "err_after_fail": err_after_fail,
                "pending_after_fail": pending_after_fail,
                "db_after_fail": db_after_fail,
                "retry_puts": retry_puts,
                "day10_lines_before": snap_before["cellTxLines"],
                "day10_lines_after_save_no_reload": snap_after_save_no_reload["cellTxLines"],
                "day10_lines_after_reload": snap_after_reload["cellTxLines"],
            }
            save()
            print("  DONE P2-F19-4/F20-6", flush=True)
        except Exception as e:
            results["F19-4_F20-6"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 3. F20-5: rememberCalendarMonthDaily sig drift vs cffPeriodResultCache
        # =====================================================================
        print("[RUN] P2-F20-5: rememberCalendarMonthDaily sig drift vs cffPeriodResultCache", flush=True)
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
            epoch_before = (await cal_snapshot(page))["calendarDataEpoch"]

            # Out-of-band edit (another tab/device) changes $200 -> $600 (true balance $400)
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

            # Trigger real padMonths=1 fetch on M+3 (already cached!) by calling requestCalendarMonthDaily with padMonths=1
            # on M+4 (uncached) — this is the exact call made by Cash Health / calendar window fetches.
            m4 = shift_month(date.today().replace(day=1), 4).strftime("%Y-%m")
            await page.evaluate(f"async () => {{ await requestCalendarMonthDaily({fid}, 'both', '{m4}', {{ padMonths: 1 }}); }}")
            await page.wait_for_timeout(600)

            # Navigate Next then Prev on Calendar so Calendar re-renders from freshly cleared cache -> $400!
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)
            cal_after_drift = await cal_snapshot(page, acct["expense_iso"])

            # Now click 90d on Forecast Chart -> does cffPeriodResultCache still return stale $800?
            await page.click('[data-cff-range="90d"]')
            await page.wait_for_timeout(700)
            chart_90d_after = (await cal_snapshot(page))["chartEnding"]

            results["F20-5"] = {
                "epoch_before": epoch_before,
                "epoch_after_drift": cal_after_drift["calendarDataEpoch"],
                "chart_30d_before": chart_30d_before,
                "chart_90d_before": chart_90d_before,
                "calendar_day20_after_drift": cal_after_drift["cellBalance"],
                "chart_30d_after_drift": cal_after_drift["chartEnding"],
                "chart_90d_after_drift": chart_90d_after,
                "expected_true_balance": "$400",
            }
            save()
            print("  DONE P2-F20-5:", json.dumps(results["F20-5"]), flush=True)
        except Exception as e:
            results["F20-5"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 4. F20-8: Reports Out-of-Order Stale Response Overwrite (FIXED backward 30d/90d dates!)
        # =====================================================================
        print("[RUN] P2-F20-8: Reports out-of-order stale response overwrite", flush=True)
        ctx, page = await new_page()
        try:
            today = date.today()
            # Reports 30d = [today-29, today], 90d = [today-89, today]!
            d_near = (today - timedelta(days=5)).isoformat()
            d_far = (today - timedelta(days=50)).isoformat()
            start_earlier = today - timedelta(days=95)
            acct = create_user_and_family(
                starting_balance="5000.00",
                starting_date=start_earlier,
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
            # Switch to Transaction Breakdown so its table is visible and populated
            await page.click('#reportsLeftNav button:has-text("Transaction Breakdown")')
            await page.wait_for_timeout(1000)

            delayed_wide_calls = []
            fast_narrow_calls = []

            async def stagger_reports(route):
                url = route.request.url
                qs = parse_qs(urlparse(url).query)
                if f"/api/families/{fid}/transactions" in url and "start_date=" in url:
                    sd = (qs.get("start_date") or [""])[0]
                    if sd and sd <= d_far:
                        delayed_wide_calls.append(("tx", sd))
                        resp = await route.fetch()
                        body = await resp.body()
                        await asyncio.sleep(2.0)
                        await route.fulfill(status=resp.status, headers=resp.headers, body=body)
                        return
                    else:
                        fast_narrow_calls.append(("tx", sd))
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

            # Click "90 days" (slow 2.0s) in Transaction Breakdown toolbar, then 250ms later click "30 days" (fast)!
            await page.click('#reportTxnBreakdown .reports-horizon__btn[data-report-days="90"]')
            await asyncio.sleep(0.25)
            await page.click('#reportTxnBreakdown .reports-horizon__btn[data-report-days="30"]')
            await asyncio.sleep(0.8)

            reports_mid = await page.evaluate(
                """() => ({
                  activeHorizonBtn: document.querySelector('#reportTxnBreakdown .reports-horizon__btn.is-active')?.dataset?.reportDays || '',
                  activeRange: document.getElementById('chartRangeDisplayText')?.innerText || '',
                  tbRange: document.querySelector('#reportTxnBreakdown [data-reports-range-display]')?.innerText || '',
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbBody: document.getElementById('txnBreakdownTableBody')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            # Wait for delayed 90-day responses to arrive and potentially overwrite the 30-day UI!
            await asyncio.sleep(2.4)
            reports_after_slow = await page.evaluate(
                """() => ({
                  activeHorizonBtn: document.querySelector('#reportTxnBreakdown .reports-horizon__btn.is-active')?.dataset?.reportDays || '',
                  activeRange: document.getElementById('chartRangeDisplayText')?.innerText || '',
                  tbRange: document.querySelector('#reportTxnBreakdown [data-reports-range-display]')?.innerText || '',
                  balanceTakeaway: document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbFoot: document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  tbBody: document.getElementById('txnBreakdownTableBody')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  ieInsights: document.getElementById('incomeExpenseInsights')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                })"""
            )
            await page.unroute(re.compile(rf".*/api/families/{fid}/(transactions|projection).*"))

            # --- 8b: Risk Calendar race ---
            m0 = today.replace(day=1)
            m1_day5 = shift_month(m0, 1).replace(day=5).isoformat()
            # Drop M+1 below $1000 ($3300 - $3000 = $300) and then add $2000 income in M+2 so M+1 and M+2 have DIFFERENT insights!
            m2_day5 = shift_month(m0, 2).replace(day=5).isoformat()
            api_sync("POST", f"/api/families/{fid}/transactions", token=acct["token"],
                     body={"date": m1_day5, "kind": "expense", "amount": 3000.0, "description": "Big Jan Expense", "category_id": acct["other_cat_id"]})
            api_sync("POST", f"/api/families/{fid}/transactions", token=acct["token"],
                     body={"date": m2_day5, "kind": "income", "amount": 2500.0, "description": "Big Feb Income", "category_id": acct["other_cat_id"]})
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
            await page.wait_for_timeout(500)
            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), delay_m1_risk)
            # Click Next Month twice rapidly (M -> M+1 slow, -> M+2 fast)
            await page.click("#reportsRiskCalNext")
            await asyncio.sleep(0.2)
            await page.click("#reportsRiskCalNext")
            await asyncio.sleep(0.7)
            risk_mid = await page.evaluate(
                """() => ({
                  label: document.getElementById('reportsRiskCalMonthLabel')?.innerText || '',
                  viewYm: typeof riskCalendarViewYm === 'string' ? riskCalendarViewYm : '',
                  insight: document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  gridFirst5: Array.from(document.querySelectorAll('#reportsRiskHeatmapGrid > *')).slice(0, 10).map(e => e.innerText.replace(/\\s+/g, ' ').trim()).filter(Boolean).slice(0, 5),
                })"""
            )
            await asyncio.sleep(2.0)
            risk_after = await page.evaluate(
                """() => ({
                  label: document.getElementById('reportsRiskCalMonthLabel')?.innerText || '',
                  viewYm: typeof riskCalendarViewYm === 'string' ? riskCalendarViewYm : '',
                  insight: document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                  gridFirst5: Array.from(document.querySelectorAll('#reportsRiskHeatmapGrid > *')).slice(0, 10).map(e => e.innerText.replace(/\\s+/g, ' ').trim()).filter(Boolean).slice(0, 5),
                })"""
            )

            cal_mode_info = await page.evaluate(
                """() => {
                  const el = document.getElementById('calendarMode');
                  if (!el) return { exists: false };
                  const st = window.getComputedStyle(el);
                  const rect = el.getBoundingClientRect();
                  const p = el.parentElement;
                  return {
                    exists: true, hidden: el.hidden, tabIndex: el.tabIndex,
                    display: st.display, visibility: st.visibility, width: rect.width, height: rect.height,
                    parentClass: p ? p.className : null,
                    parentDisplay: p ? window.getComputedStyle(p).display : null,
                    parentHidden: p ? p.hidden : null,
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
            save()
            print("  DONE P2-F20-8", flush=True)
        except Exception as e:
            results["F20-8"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 5. F20-9: Recurring series edit/override + month navigation + post-save daily 500
        # =====================================================================
        print("[RUN] P2-F20-9: Recurring series edit/override + month nav + post-save daily 500", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount=None)
            fid = acct["family_id"]
            day10_m0 = date.today().replace(day=10).isoformat()
            day10_m1 = acct["next_month_day10"]
            exp = api_sync(
                "POST",
                f"/api/families/{fid}/expected-transactions",
                token=acct["token"],
                body={
                    "account_id": acct["account_id"],
                    "start_date": day10_m0,
                    "recurrence": "monthly",
                    "day_of_month": 10,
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
            # For recurring series, #txEditRecurringUpdateBtn or #txEditSave is shown!
            if await page.locator("#txEditRecurringUpdateBtn").is_visible():
                await page.click("#txEditRecurringUpdateBtn")
            else:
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

            # Edit M+1 occurrence ("Only this occurrence") to $400 while failing post-save /calendar-month-daily -> verify R1!
            async def fail_daily(route):
                if "/calendar-month-daily" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), fail_daily)
            await page.locator(f'.cal-cell[data-iso="{day10_m1}"] .cal-tx-part').first.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "400")
            if await page.locator("#txEditRecurringUpdateBtn").is_visible():
                await page.click("#txEditRecurringUpdateBtn")
            else:
                await page.click("#txEditSave")
            await page.wait_for_selector("#txEditApplyScopeModal.modal-overlay--open")
            await page.click("#txEditApplyScopeInstanceBtn")
            await page.click("#txEditApplyScopeSaveBtn")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            m1_after_override_fail = await cal_snapshot(page, day10_m1)

            await page.unroute(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"))
            retry_visible = await page.locator("#bwCalendarDataRetry").is_visible()
            if retry_visible:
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
                    "bannerVisible": m1_after_override_fail["bannerVisible"],
                    "bannerText": m1_after_override_fail["bannerText"],
                    "totals": m1_after_override_fail["totals"],
                    "chartEnding": m1_after_override_fail["chartEnding"],
                },
                "retry_visible": retry_visible,
                "m1_after_retry": {"bal": m1_after_retry["cellBalance"], "totals": m1_after_retry["totals"]},
            }
            save()
            print("  DONE P2-F20-9", flush=True)
        except Exception as e:
            results["F20-9"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 6. F20-10: Reports freshness after Calendar tx edit & Settings account edit (no reload)
        # =====================================================================
        print("[RUN] P2-F20-10: Reports freshness after Calendar tx edit & Settings account edit", flush=True)
        ctx, page = await new_page()
        try:
            today = date.today()
            # Put tx on today (Dec 2, inside BOTH current month AND 30d Reports window Nov 3 - Dec 2!)
            tx_day = today.isoformat()
            acct = create_user_and_family(
                starting_balance="1000.00",
                starting_date=today.replace(day=1),
                expense_amount=None,
                extra_txs=[{"date": tx_day, "amount": "200.00", "description": "Report Test Tx"}],
            )
            fid = acct["family_id"]
            await login_and_open(page, acct)

            # Visit Reports first so all Report views/caches are populated
            await page.click("#navReportsView")
            await page.wait_for_timeout(1200)
            rep_initial_balance = await page.evaluate(
                "() => document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )
            await page.click('#reportsLeftNav button:has-text("Transaction Breakdown")')
            await page.wait_for_timeout(900)
            rep_initial_tb = await page.evaluate(
                "() => document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )
            await page.click('#reportsLeftNav button:has-text("Risk Calendar")')
            await page.wait_for_timeout(900)
            rep_initial_risk = await page.evaluate(
                "() => document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )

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
            await page.wait_for_timeout(1000)
            await page.click('#reportsLeftNav button:has-text("Transaction Breakdown")')
            await page.wait_for_timeout(900)
            rep_after_tx_tb = await page.evaluate(
                "() => document.getElementById('txnBreakdownTableFoot')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )
            await page.click('#reportsLeftNav button:has-text("Balance Trendline")')
            await page.wait_for_timeout(900)
            rep_after_tx_balance = await page.evaluate(
                "() => document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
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
            await page.wait_for_timeout(1000)
            await page.click('#reportsLeftNav button:has-text("Balance Trendline")')
            await page.wait_for_timeout(900)
            rep_after_acct_balance = await page.evaluate(
                "() => document.getElementById('reportsBalanceTakeaway')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )
            await page.click('#reportsLeftNav button:has-text("Risk Calendar")')
            await page.wait_for_timeout(900)
            rep_after_acct_risk = await page.evaluate(
                "() => document.getElementById('reportsRiskHeatmapInsight')?.innerText?.replace(/\\s+/g, ' ').trim() || ''"
            )

            results["F20-10"] = {
                "tx_day": tx_day,
                "initial": {"balance": rep_initial_balance, "tbFoot": rep_initial_tb, "risk": rep_initial_risk},
                "after_tx_edit_200_to_600": {"balance": rep_after_tx_balance, "tbFoot": rep_after_tx_tb},
                "after_acct_edit_1000_to_5000": {"balance": rep_after_acct_balance, "risk": rep_after_acct_risk},
            }
            save()
            print("  DONE P2-F20-10", flush=True)
        except Exception as e:
            results["F20-10"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 7. F19-7: Tx double-click guard & server-committed-but-aborted POST retry duplication
        # =====================================================================
        print("[RUN] P2-F19-7: Tx double-click guard & aborted POST retry duplication", flush=True)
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
            await asyncio.sleep(1.5)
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
                        await route.fetch()
                        await route.abort("failed")
                        return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions.*"), commit_then_abort_once)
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
            # User retries
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            db_after_retry = db_state_for_family(fid)["transactions"]
            snap_after_retry = await cal_snapshot(page, day12)

            results["F19-7"] = {
                "edit_btn_disabled_in_flight": edit_btn_disabled,
                "edit_put_count": put_count,
                "post_tx_calls": post_tx_calls,
                "err_after_drop": err_after_drop,
                "db_txs_after_dropped_post": [t for t in db_after_drop if float(t["amount"]) == 75.0],
                "db_txs_after_user_retry": [t for t in db_after_retry if float(t["amount"]) == 75.0],
                "day12_balance_after_retry": snap_after_retry["cellBalance"],
                "day12_lines_after_retry": snap_after_retry["cellTxLines"],
            }
            save()
            print("  DONE P2-F19-7", flush=True)
        except Exception as e:
            results["F19-7"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        await browser.close()

    save()
    print(f"PART 2 COMPLETED -> {out_path}", flush=True)


if __name__ == "__main__":
    asyncio.run(run_part2())
