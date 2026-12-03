"""The calendar must never show missing or partial financial data as accurate.

Failures are injected with page.route on a disposable smoke account. These tests
deliberately do not use the `guard` fixture, because they cause failed API calls.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from calendar_data_support import (
    MSG_BALANCES,
    MSG_CASH_FLOW,
    MSG_STALE,
    PASSWORD,
    Faults,
    create_account,
    parse_money,
    snapshot,
)
from support import login

BANNER = "#bwCalendarDataBanner"
RETRY = "#bwCalendarDataRetry"


@pytest.fixture(scope="module")
def shared_acct():
    """One account for the tests that only inject read failures. Sign-ups are rate limited."""
    return create_account()


@pytest.fixture(autouse=True)
def _timeouts(page):
    expect.set_options(timeout=20_000)
    page.set_default_timeout(20_000)


def _settled(page):
    expect(page.locator("#calendarPanel")).not_to_have_class(re.compile(r"calendar-panel--loading"))
    page.wait_for_function("() => monthSummaryStatus !== 'loading'")
    page.wait_for_timeout(300)


def _open(page, acct):
    login(page, acct["email"], PASSWORD)
    _settled(page)


def _balance(page, iso):
    return page.locator(f'.cal-cell[data-iso="{iso}"] .cal-balance')


def _tx_part(page, iso):
    return page.locator(f'.cal-cell[data-iso="{iso}"] .cal-tx-part')


def _retry(page):
    page.locator(RETRY).click()
    _settled(page)


def _forget_loaded_months(page):
    """Drop request caches (as an expired cache would) without changing any financial data."""
    page.evaluate(
        """() => {
          calendarMonthItemsCache.clear();
          calendarMonthDailyCache.clear();
          calendarMonthViewCache.clear();
          requestCashHealthRecompute();
        }"""
    )


def _reload_month(page):
    page.evaluate("() => loadMonthAndCalendar()")
    _settled(page)


def _assert_healthy_month(page, acct, balance="$800"):
    expect(page.locator(BANNER)).to_be_hidden()
    expect(page.locator("#calendarGrid .cal-data-unavailable")).to_have_count(0)
    snap = snapshot(page, acct["expense_iso"])
    assert snap["summaryStatus"] == "ready"
    assert "$200" in snap["totals"], snap["totals"]
    assert "Unavailable" not in snap["totals"]
    expect(_balance(page, acct["expense_iso"])).to_contain_text(balance)
    expect(_tx_part(page, acct["expense_iso"]).first).to_be_visible()


def test_successful_retrieval_shows_accurate_data(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    _open(page, acct)
    _assert_healthy_month(page, acct)
    snap = snapshot(page, acct["expense_iso"])
    assert not faults.blocked
    assert MSG_CASH_FLOW not in " ".join(snap["errors"])
    assert snap["chartErr"] == ""
    assert parse_money(snap["chartEnding"]) == 800
    expect(page.locator("#sidebarLowBalanceBanner")).not_to_contain_text("could not be updated")


def test_legitimate_zero_balances_are_not_an_error(page):
    acct = create_account(starting_balance="0.00", expense_amount=None)
    Faults(page)
    _open(page, acct)
    expect(page.locator(BANNER)).to_be_hidden()
    snap = snapshot(page, acct["start_iso"])
    assert snap["summaryStatus"] == "ready"
    assert "Unavailable" not in snap["totals"]
    assert parse_money(snap["balance"]) == 0
    assert parse_money(snap["chartEnding"]) == 0
    assert snap["chartErr"] == ""


def test_initial_transactions_failure_is_unavailable_not_zero(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    faults.fail("transactions")
    _open(page, acct)
    expect(page.locator(BANNER)).to_contain_text(MSG_CASH_FLOW)
    snap = snapshot(page, acct["expense_iso"])
    assert snap["summaryStatus"] == "error"
    assert "Unavailable" in snap["totals"]
    assert "$0" not in snap["totals"]
    expect(page.locator("#calendarGrid .cal-data-unavailable")).to_be_visible()
    expect(_balance(page, acct["expense_iso"])).to_have_count(0)
    assert "Internal Server Error" not in page.locator("body").inner_text()
    assert "Traceback" not in page.locator("body").inner_text()
    assert page.locator(BANNER).locator("p").count() == 1


def test_initial_expected_calendar_failure_is_unavailable(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    faults.fail("expected")
    _open(page, acct)
    expect(page.locator(BANNER)).to_contain_text(MSG_CASH_FLOW)
    snap = snapshot(page, acct["expense_iso"])
    assert snap["summaryStatus"] == "error"
    assert "Unavailable" in snap["totals"]
    faults.heal("expected")
    _retry(page)
    _assert_healthy_month(page, acct)


def test_initial_balances_failure_hides_balances_and_dependents(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    faults.fail("daily")
    _open(page, acct)
    expect(page.locator(BANNER)).to_contain_text(MSG_BALANCES)
    expect(_balance(page, acct["expense_iso"])).to_have_count(0)
    snap = snapshot(page, acct["expense_iso"])
    assert "Internal Server Error" not in page.locator("body").inner_text()
    expect(page.locator("#cffChartErr")).to_be_visible()
    assert snap["chartEnding"].strip() in ("—", "-", ""), snap["chartEnding"]
    assert "Cash health could not be updated" in snap["cashHealth"]
    assert "Below" not in snap["cashHealth"]
    # Transactions loaded, so the month is not mislabeled as unavailable.
    assert snap["summaryStatus"] == "ready"
    assert "$200" in snap["totals"]

    faults.heal("daily")
    _retry(page)
    _assert_healthy_month(page, acct)
    snap = snapshot(page, acct["expense_iso"])
    assert snap["chartErr"] == ""
    assert parse_money(snap["chartEnding"]) == 800
    assert "could not be updated" not in snap["cashHealth"]


def test_failure_after_previous_success_keeps_data_with_stale_warning(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    _open(page, acct)
    _assert_healthy_month(page, acct)
    faults.fail("transactions", "expected", "daily")
    _forget_loaded_months(page)
    _reload_month(page)
    expect(page.locator(BANNER)).to_contain_text(MSG_STALE)
    expect(page.locator(BANNER)).not_to_contain_text("Unable to load")
    snap = snapshot(page, acct["expense_iso"])
    assert snap["summaryStatus"] == "ready"
    assert "$200" in snap["totals"]
    expect(_balance(page, acct["expense_iso"])).to_contain_text("$800")
    assert page.locator(BANNER).locator("p").count() == 1

    faults.heal()
    _retry(page)
    _assert_healthy_month(page, acct)


def test_partial_failure_when_only_balances_fail_keeps_transactions(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    _open(page, acct)
    faults.fail("daily")
    _forget_loaded_months(page)
    _reload_month(page)
    expect(page.locator(BANNER)).to_contain_text(MSG_STALE)
    expect(_tx_part(page, acct["expense_iso"]).first).to_be_visible()
    snap = snapshot(page, acct["expense_iso"])
    assert "$200" in snap["totals"]
    faults.heal()
    _retry(page)
    expect(page.locator(BANNER)).to_be_hidden()


def test_repeated_failures_show_one_message_and_retry_recovers(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    faults.fail("transactions")
    _open(page, acct)
    for _ in range(3):
        _retry(page)
        expect(page.locator(BANNER)).to_have_count(1)
        expect(page.locator(BANNER).locator("p")).to_have_count(1)
        expect(page.locator(BANNER)).to_contain_text(MSG_CASH_FLOW)
        assert snapshot(page)["summaryStatus"] == "error"
    assert faults.blocked["transactions"] >= 3
    faults.heal()
    _retry(page)
    _assert_healthy_month(page, acct)


def test_navigation_after_error_loads_other_months_normally(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    faults.fail("transactions")
    _open(page, acct)
    expect(page.locator(BANNER)).to_contain_text(MSG_CASH_FLOW)
    faults.heal()
    page.locator("#calendarNextMonth").click()
    _settled(page)
    expect(page.locator(BANNER)).to_be_hidden()
    assert snapshot(page)["summaryStatus"] == "ready"
    page.locator("#calendarPrevMonth").click()
    _settled(page)
    _assert_healthy_month(page, acct)


def test_failure_on_navigated_month_does_not_reuse_previous_month(page, shared_acct):
    acct = shared_acct
    faults = Faults(page)
    _open(page, acct)
    _assert_healthy_month(page, acct)
    faults.fail("transactions", "expected")
    _forget_loaded_months(page)
    page.locator("#calendarNextMonth").click()
    _settled(page)
    expect(page.locator(BANNER)).to_contain_text(MSG_CASH_FLOW)
    assert snapshot(page)["summaryStatus"] == "error"
    assert "Failure test expense" not in page.locator("#calendarGrid").inner_text()
    faults.heal()
    _retry(page)
    expect(page.locator(BANNER)).to_be_hidden()


def test_transaction_change_then_failed_balance_refresh_never_shows_old_balance(page):
    acct = create_account()
    faults = Faults(page)
    _open(page, acct)
    _assert_healthy_month(page, acct)
    faults.fail("daily")
    _tx_part(page, acct["expense_iso"]).first.click()
    page.locator("#txEditAmount").fill("300")
    page.locator("#txEditSave").click()
    expect(page.locator(BANNER)).to_contain_text(MSG_BALANCES)
    _settled(page)
    expect(_tx_part(page, acct["expense_iso"]).first).to_contain_text("300")
    expect(_balance(page, acct["expense_iso"])).to_have_count(0)
    assert "$800" not in page.locator("#calendarGrid").inner_text()
    snap = snapshot(page, acct["expense_iso"])
    assert "$800" not in snap["cashHealth"]
    assert parse_money(snap["chartEnding"]) != 800

    faults.heal()
    _retry(page)
    expect(page.locator(BANNER)).to_be_hidden()
    expect(_balance(page, acct["expense_iso"])).to_contain_text("$700")
    assert parse_money(snapshot(page)["chartEnding"]) == 700
