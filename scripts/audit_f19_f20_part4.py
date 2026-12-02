#!/usr/bin/env python3
"""
Part 4: Final two targeted checks (F19-7 tx double-click guard & aborted POST retry duplication,
and F20-1b account starting_balance_date edit on a freshly cached calendar). Local SQLite only.
"""
import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path

CHROME_PATH = "/usr/bin/google-chrome-stable"
sys.path.insert(0, str(Path(__file__).parent))
from audit_f19_f20_tests import (
    cal_snapshot,
    create_user_and_family,
    db_state_for_family,
    login_and_open,
    wait_calendar_settled,
)
from playwright.async_api import async_playwright


async def run_part4():
    results = {}
    out_path = Path("/tmp/f19_f20_part4_results.json")

    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME_PATH, headless=True)

        async def new_page():
            ctx = await browser.new_context(viewport={"width": 1440, "height": 960})
            page = await ctx.new_page()
            page.set_default_timeout(20000)
            return ctx, page

        # 1. F19-7: Tx Edit & Tx Add double-click guards + server-committed-but-aborted POST retry duplication
        print("[RUN] P4-F19-7: Tx Edit/Add double-click guards & aborted POST retry duplication", flush=True)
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

            # 7b: Double-click #txAddSave under 1.0s async delay (expect guarded: only 1 POST)
            add_delay_count = 0
            async def delay_tx_post(route):
                nonlocal add_delay_count
                if route.request.method == "POST" and re.search(rf"/api/families/{fid}/transactions(\?|$)", route.request.url):
                    add_delay_count += 1
                    await asyncio.sleep(1.0)
                await route.continue_()

            day11 = date.today().replace(day=11).isoformat()
            await page.route(re.compile(rf".*/api/families/{fid}/transactions.*"), delay_tx_post)
            await page.evaluate(f"() => openTxAddModal({{ date: '{day11}' }})")
            await page.wait_for_selector("#txAddModal.modal-overlay--open")
            await page.wait_for_selector("#txAddSave", state="visible")
            await page.fill("#txAddAmount", "33")
            await page.evaluate(f"() => {{ setCategoryFieldValue('txAddCategoryId', {acct['other_cat_id']}); }}")
            await page.fill("#txAddNotes", "Double Click Test")
            await page.wait_for_timeout(150)
            await page.click("#txAddSave")
            await asyncio.sleep(0.1)
            add_btn_disabled = await page.is_disabled("#txAddSave")
            if not add_btn_disabled:
                await page.click("#txAddSave")
            await asyncio.sleep(1.6)
            await page.unroute(re.compile(rf".*/api/families/{fid}/transactions.*"))

            # 7c: POST /transactions commits on server, then network drops before response reaches client -> user retries!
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
            await page.evaluate(f"() => openTxAddModal({{ date: '{day12}' }})")
            await page.wait_for_selector("#txAddModal.modal-overlay--open")
            await page.wait_for_selector("#txAddSave", state="visible")
            await page.fill("#txAddAmount", "75")
            await page.evaluate(f"() => {{ setCategoryFieldValue('txAddCategoryId', {acct['other_cat_id']}); }}")
            await page.fill("#txAddNotes", "Dropped Connection Grocery")
            await page.wait_for_timeout(150)
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)

            err_after_drop = await page.inner_text("#txAddErr")
            modal_open_after_drop = await page.locator("#txAddModal.modal-overlay--open").count()
            save_visible_after_drop = await page.locator("#txAddSave").is_visible()
            db_after_drop = db_state_for_family(fid)["transactions"]

            # User sees error and clicks Add Transaction again (retry) — reopen modal if needed
            if not save_visible_after_drop:
                await page.evaluate(f"() => openTxAddModal({{ date: '{day12}' }})")
                await page.wait_for_selector("#txAddSave", state="visible")
                await page.fill("#txAddAmount", "75")
                await page.evaluate(f"() => {{ setCategoryFieldValue('txAddCategoryId', {acct['other_cat_id']}); }}")
                await page.fill("#txAddNotes", "Dropped Connection Grocery")
                await page.wait_for_timeout(150)
            await page.click("#txAddSave")
            await page.wait_for_timeout(1200)
            await wait_calendar_settled(page)
            db_after_retry = db_state_for_family(fid)["transactions"]
            snap_after_retry = await cal_snapshot(page, day12)

            results["F19-7"] = {
                "edit_btn_disabled_in_flight": edit_btn_disabled,
                "edit_put_count": put_count,
                "add_btn_disabled_in_flight": add_btn_disabled,
                "add_delay_post_count": add_delay_count,
                "post_tx_calls_on_drop_plus_retry": post_tx_calls,
                "err_after_drop": err_after_drop,
                "modal_open_after_drop": modal_open_after_drop,
                "save_visible_after_drop": save_visible_after_drop,
                "db_txs_75_after_dropped_post": [t for t in db_after_drop if float(t["amount"]) == 75.0],
                "db_txs_75_after_user_retry": [t for t in db_after_retry if float(t["amount"]) == 75.0],
                "day12_balance_after_retry": snap_after_retry["cellBalance"],
                "day12_lines_after_retry": snap_after_retry["cellTxLines"],
            }
            print("  F19-7 RESULT:", json.dumps(results["F19-7"], indent=2), flush=True)
        finally:
            await ctx.close()

        # 2. F20-1b: Standalone edit of Account starting_balance_date (Dec 1 -> Dec 25) on cached calendar
        print("[RUN] P4-F20-1b: Edit account starting_balance_date on cached calendar", flush=True)
        ctx, page = await new_page()
        try:
            acct = create_user_and_family(starting_balance="1000.00", expense_amount="200.00", expense_day=20)
            fid = acct["family_id"]
            dec25 = date.today().replace(day=25).isoformat()
            await login_and_open(page, acct)
            before_dec25 = (await cal_snapshot(page, dec25))["cellBalance"]

            await page.click("#navSettingsView")
            await page.wait_for_timeout(500)
            await page.click('[data-settings-key="accounts"]')
            await page.wait_for_timeout(400)
            await page.locator(".settings-account-edit-btn").first.click()
            await page.wait_for_selector("#accountModal.modal-overlay--open")
            await page.fill("#accountStartingBalanceDate", dec25)
            await page.click("#saveAccountEditBtn")
            await page.wait_for_timeout(1200)

            await page.click("#navCalendarView")
            await page.wait_for_timeout(800)
            await wait_calendar_settled(page)
            no_reload_dec25 = await cal_snapshot(page, dec25)

            await page.reload(wait_until="domcontentloaded")
            await wait_calendar_settled(page)
            reload_dec25 = await cal_snapshot(page, dec25)

            results["F20-1b"] = {
                "before_dec25": before_dec25,
                "after_date_edit_no_reload_dec25": no_reload_dec25["cellBalance"],
                "after_date_edit_no_reload_chart": no_reload_dec25["chartEnding"],
                "after_reload_dec25": reload_dec25["cellBalance"],
                "after_reload_chart": reload_dec25["chartEnding"],
            }
            print("  F20-1b RESULT:", json.dumps(results["F20-1b"], indent=2), flush=True)
        finally:
            await ctx.close()

        await browser.close()

    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"PART 4 COMPLETED -> {out_path}", flush=True)


if __name__ == "__main__":
    asyncio.run(run_part4())
