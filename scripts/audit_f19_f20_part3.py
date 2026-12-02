#!/usr/bin/env python3
"""
Part 3 targeted tests (completing F19-4/F20-6, F19-7, F20-9, F20-1b, and F20-5 cache inspection).
Local SQLite only.
"""
import asyncio
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

CHROME_PATH = "/usr/bin/google-chrome-stable"
sys.path.insert(0, str(Path(__file__).parent))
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


async def run_part3():
    results = {}
    out_path = Path("/tmp/f19_f20_part3_results.json")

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
        # 1. F19-4 & F20-6: saveUncategorizedAssignments partial fail & calendar cache
        # =====================================================================
        print("[RUN] P3-F19-4/F20-6: saveUncategorizedAssignments partial fail & calendar cache", flush=True)
        ctx, page = await new_page()
        try:
            m0 = date.today().replace(day=1)
            day10 = m0.replace(day=10).isoformat()
            acct = create_user_and_family(
                starting_balance="1000.00",
                expense_amount=None,
                extra_txs=[
                    {"date": day10, "amount": "50.00", "description": "Uncat One", "category_id": None},
                    {"date": m0.replace(day=11).isoformat(), "amount": "60.00", "description": "Uncat Two", "category_id": None},
                    {"date": m0.replace(day=12).isoformat(), "amount": "70.00", "description": "Uncat Three", "category_id": None},
                ],
            )
            fid = acct["family_id"]
            tx_ids = acct["extra_ids"]
            await login_and_open(page, acct)
            snap_before = await cal_snapshot(page, day10)

            put_count = 0
            put_log_1 = []
            async def fail_second_put(route):
                nonlocal put_count
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    put_count += 1
                    put_log_1.append(route.request.url)
                    if put_count == 2:
                        await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500 on item 2"}')
                        return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/transactions/.*"), fail_second_put)
            await page.evaluate(
                f"""async () => {{
                  for (const id of {json.dumps(tx_ids)}) {{
                    uncatPendingCategoryByTxId.set(id, {acct['groceries_cat_id']});
                  }}
                  await saveUncategorizedAssignments();
                }}"""
            )
            await page.wait_for_timeout(500)
            pending_after_fail = await page.evaluate("() => Array.from(uncatPendingCategoryByTxId.entries())")
            db_after_fail = db_state_for_family(fid)["transactions"]

            # Now succeed on retry and check whether Calendar updates WITHOUT reload!
            await page.unroute(re.compile(rf".*/api/families/{fid}/transactions/.*"))
            retry_puts = []
            async def log_retry_puts(route):
                if route.request.method == "PUT" and f"/api/families/{fid}/transactions/" in route.request.url:
                    retry_puts.append(route.request.url)
                await route.continue_()
            await page.route(re.compile(rf".*/api/families/{fid}/transactions/.*"), log_retry_puts)

            await page.evaluate("async () => { await saveUncategorizedAssignments(); }")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            snap_after_save_no_reload = await cal_snapshot(page, day10)

            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_after_reload = await cal_snapshot(page, day10)

            results["F19-4_F20-6"] = {
                "groceries_cat_id": acct["groceries_cat_id"],
                "put_log_first": put_log_1,
                "pending_after_fail": pending_after_fail,
                "db_after_fail": db_after_fail,
                "retry_puts": retry_puts,
                "day10_lines_before": snap_before["cellTxLines"],
                "day10_lines_after_save_no_reload": snap_after_save_no_reload["cellTxLines"],
                "day10_lines_after_reload": snap_after_reload["cellTxLines"],
            }
            save()
            print("  DONE P3-F19-4/F20-6", flush=True)
        except Exception as e:
            results["F19-4_F20-6"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 2. F20-9: Recurring series edit/override + month nav + post-save daily 500
        # =====================================================================
        print("[RUN] P3-F20-9: Recurring series edit/override + month nav + post-save daily 500", flush=True)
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
            cell_html = await page.evaluate(f"() => document.querySelector('.cal-cell[data-iso=\"{day10_m0}\"]')?.innerHTML || ''")
            m0_before = await cal_snapshot(page, day10_m0)
            await page.click("#calendarNextMonth")
            await wait_calendar_settled(page)
            m1_before = await cal_snapshot(page, day10_m1)
            await page.click("#calendarPrevMonth")
            await wait_calendar_settled(page)

            # Click recurring line inside cell (match .cal-tx-part OR .cal-day-tx-line)
            tx_loc = page.locator(f'.cal-cell[data-iso="{day10_m0}"] .cal-tx-part, .cal-cell[data-iso="{day10_m0}"] .cal-day-tx-line').first
            await tx_loc.click()
            await page.wait_for_selector("#txEditModal.modal-overlay--open")
            await page.fill("#txEditAmount", "300")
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

            # Override M+1 ("Only this occurrence") to $400 while failing post-save /calendar-month-daily -> verify R1!
            async def fail_daily(route):
                if "/calendar-month-daily" in route.request.url:
                    await route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated 500"}')
                    return
                await route.continue_()

            await page.route(re.compile(rf".*/api/families/{fid}/calendar-month-daily.*"), fail_daily)
            tx_loc_m1 = page.locator(f'.cal-cell[data-iso="{day10_m1}"] .cal-tx-part, .cal-cell[data-iso="{day10_m1}"] .cal-day-tx-line').first
            await tx_loc_m1.click()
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
                "exp_created": exp,
                "cell_html_sample": cell_html[:400],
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
            print("  DONE P3-F20-9", flush=True)
        except Exception as e:
            results["F20-9"] = {"error": repr(e), "cell_html_sample": locals().get("cell_html", "")[:500]}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 3. F19-7: Tx Edit double-click guard & aborted POST retry duplication
        # =====================================================================
        print("[RUN] P3-F19-7: Tx Edit double-click guard & aborted POST retry duplication", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)

            # 7a: Double-click #txEditSave under 1.0s async delay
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
            await page.evaluate(
                f"""() => {{
                  setCategoryFieldValue('txAddCategoryId', {acct['other_cat_id']});
                  if (typeof syncTxAddSubmitState === 'function') syncTxAddSubmitState();
                  const btn = document.getElementById('txAddSave');
                  if (btn) btn.disabled = false;
                }}"""
            )
            await page.fill("#txAddNotes", "Dropped Connection Grocery")
            await page.wait_for_timeout(200)
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)

            err_after_drop = await page.inner_text("#txAddErr")
            modal_open_after_drop = await page.locator("#txAddModal.modal-overlay--open").count()
            db_after_drop = db_state_for_family(fid)["transactions"]
            # User sees error and clicks Add Transaction again (retry)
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
                "modal_open_after_drop": modal_open_after_drop,
                "db_txs_after_dropped_post": [t for t in db_after_drop if float(t["amount"]) == 75.0],
                "db_txs_after_user_retry": [t for t in db_after_retry if float(t["amount"]) == 75.0],
                "day12_balance_after_retry": snap_after_retry["cellBalance"],
                "day12_lines_after_retry": snap_after_retry["cellTxLines"],
            }
            save()
            print("  DONE P3-F19-7", flush=True)
        except Exception as e:
            results["F19-7"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        # =====================================================================
        # 4. F20-5 deep check (cffPeriodResultCache directly after rememberCalendarMonthDaily) + F20-1b (starting_balance_date edit)
        # =====================================================================
        print("[RUN] P3-F20-5-deep & F20-1b: cffPeriodResultCache direct check + starting_balance_date edit", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            await login_and_open(page, acct)
            # Populate 90d and 30d in cffPeriodResultCache ($800)
            await page.click('[data-cff-range="90d"]')
            await page.wait_for_timeout(700)
            await page.click('[data-cff-range="30d"]')
            await page.wait_for_timeout(500)
            cff_before = await page.evaluate(
                "() => ({ keys: Array.from(cffPeriodResultCache.keys()), vals: Array.from(cffPeriodResultCache.values()).map(v => v.summary?.endingBalance) })"
            )

            # Out-of-band edit $200 -> $600 (true balance $400)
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
            m4 = shift_month(date.today().replace(day=1), 4).strftime("%Y-%m")
            await page.evaluate(f"async () => {{ await requestCalendarMonthDaily({fid}, 'both', '{m4}', {{ padMonths: 1 }}); }}")
            await page.wait_for_timeout(500)
            cff_after_drift_before_click = await page.evaluate(
                "() => ({ epoch: calendarDataEpoch, keys: Array.from(cffPeriodResultCache.keys()), vals: Array.from(cffPeriodResultCache.values()).map(v => v.summary?.endingBalance) })"
            )
            # IMMEDIATELY click 90d (before any other chart refresh) -> hits stale cffPeriodResultCache?
            await page.click('[data-cff-range="90d"]')
            await page.wait_for_timeout(500)
            chart_90d_immediate = (await cal_snapshot(page))["chartEnding"]

            # Also test F20-1b: edit account starting_balance_date from Dec 1 -> Dec 25 (moves $200 expense BEFORE start date -> balance changes $400 -> $1000!)
            await page.click("#navSettingsView")
            await page.wait_for_timeout(500)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.locator(".settings-account-edit-btn").first.click()
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            dec25 = date.today().replace(day=25).isoformat()
            await page.fill("#accountStartingBalanceDate", dec25)
            await page.click("#saveAccountEditBtn")
            await page.wait_for_timeout(1200)

            await page.click("#navCalendarView")
            await page.wait_for_timeout(800)
            await wait_calendar_settled(page)
            snap_date_edit_no_reload = await cal_snapshot(page, dec25)
            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            snap_date_edit_reload = await cal_snapshot(page, dec25)

            results["F20-5_deep_and_F20-1b"] = {
                "cff_before": cff_before,
                "cff_after_drift_before_click": cff_after_drift_before_click,
                "chart_90d_immediate_after_drift": chart_90d_immediate,
                "expected_true_balance": "$400",
                "F20-1b_dec25_no_reload": snap_date_edit_no_reload["cellBalance"],
                "F20-1b_dec25_after_reload": snap_date_edit_reload["cellBalance"],
            }
            save()
            print("  DONE P3-F20-5-deep & F20-1b", flush=True)
        except Exception as e:
            results["F20-5_deep_and_F20-1b"] = {"error": repr(e)}
            save()
        finally:
            await ctx.close()

        await browser.close()

    save()
    print(f"PART 3 COMPLETED -> {out_path}", flush=True)


if __name__ == "__main__":
    asyncio.run(run_part3())
