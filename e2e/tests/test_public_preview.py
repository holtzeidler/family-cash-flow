"""Public sample forecast. Fictional data stays in the browser."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from smoke_guard import SMOKE_ORIGIN
from support import assert_action_accessible, assert_no_horizontal_overflow, assert_route_ok


def _month_label(year: int, month: int) -> str:
    return f"{calendar.month_name[month]} {year}"


def _apply_hypothetical(page, amount: str, day: str | None = None) -> None:
    if not page.locator("#previewExplore").evaluate("el => el.open"):
        page.locator("#previewExplore summary").click()
    if day is not None:
        page.locator("#previewExpenseDay").select_option(day)
    page.locator("#previewExpenseAmount").fill(amount)
    page.locator("#previewApplyExpense").click()


def _freeze(page, year: int, month: int, day: int) -> None:
    page.add_init_script(
        f"""
        (() => {{
          const fixed = new Date({year}, {month - 1}, {day}, 12, 0, 0);
          const RealDate = Date;
          function MockDate(...args) {{
            if (args.length === 0) return new RealDate(fixed.getTime());
            return new RealDate(...args);
          }}
          MockDate.now = () => fixed.getTime();
          MockDate.parse = RealDate.parse;
          MockDate.UTC = RealDate.UTC;
          MockDate.prototype = RealDate.prototype;
          window.Date = MockDate;
        }})();
        """
    )


def _assert_tour_card_in_view(page) -> None:
    box = page.locator("#previewTourDialog").bounding_box()
    viewport = page.viewport_size
    assert box is not None and viewport is not None
    assert box["width"] > 40 and box["height"] > 40
    assert box["x"] >= -1
    assert box["y"] >= -1
    assert box["x"] + box["width"] <= viewport["width"] + 1
    assert box["y"] + box["height"] <= viewport["height"] + 1
    for control in page.locator("#previewTourDialog button, #previewTourDialog a").all():
        if not control.is_visible():
            continue
        control_box = control.bounding_box()
        assert control_box is not None
        assert control_box["x"] >= -1
        assert control_box["y"] >= -1
        assert control_box["x"] + control_box["width"] <= viewport["width"] + 1
        assert control_box["y"] + control_box["height"] <= viewport["height"] + 1


def _assert_sample_tour_placement(page) -> None:
    """Steps 2–4 sit beside the sidebar on a wide screen, and off it when narrow."""
    _assert_tour_card_in_view(page)
    placed = page.evaluate(
        """() => {
          const card = document.getElementById('previewTourDialog');
          const cardBox = card.getBoundingClientRect();
          const counter = document.getElementById('previewTourCounter').textContent || '';
          const step = Number(counter.split(' ')[0]);
          const spot = document.querySelector('.bw-tour-target');
          const target = spot ? spot.getBoundingClientRect() : null;
          const arrow = card.querySelector('.bw-tour-tooltip__arrow');
          return {
            step,
            width: cardBox.width,
            vw: window.innerWidth,
            card: { left: cardBox.left, right: cardBox.right, top: cardBox.top, bottom: cardBox.bottom },
            target: target ? { left: target.left, right: target.right, top: target.top, bottom: target.bottom } : null,
            arrow: arrow && !arrow.hidden ? arrow.getAttribute('data-side') : ''
          };
        }"""
    )
    wide = placed["vw"] >= 1100
    if wide:
        assert 420 <= placed["width"] <= 460
    else:
        assert placed["width"] <= placed["vw"] - 20
    target = placed["target"]
    if placed["step"] == 1 and target:
        assert placed["card"]["left"] >= target["left"] - 1
        assert placed["card"]["top"] >= target["top"] - 1
        assert placed["card"]["right"] <= target["right"] + 1
    elif placed["step"] in (2, 3, 4) and target:
        overlaps = not (
            placed["card"]["right"] <= target["left"] + 2
            or placed["card"]["left"] >= target["right"] - 2
            or placed["card"]["bottom"] <= target["top"] + 2
            or placed["card"]["top"] >= target["bottom"] - 2
        )
        assert not overlaps
        if wide:
            assert placed["card"]["left"] >= target["right"] - 2
            assert placed["arrow"] == "left"
        else:
            assert placed["arrow"] in ("top", "bottom")
    elif placed["step"] == 5:
        assert placed["arrow"] == ""


def _iso(year: int, month: int, day: int, offset: int) -> str:
    return (date(year, month, day) + timedelta(days=offset)).isoformat()


def _cell(page, iso: str):
    return page.locator(f'.cal-cell[data-iso="{iso}"]')


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _track_api(page):
    api_calls = []
    writes = []

    def _track(request):
        if "/api/" in request.url:
            api_calls.append(request.url)
        if request.method not in ("GET", "HEAD") and request.url.startswith(SMOKE_ORIGIN):
            writes.append(f"{request.method} {request.url}")

    page.on("request", _track)
    return api_calls, writes


def _assert_forecast_untouched(api_calls, writes):
    assert [url for url in api_calls if "/api/auth/me" not in url] == []
    assert writes == []


@pytest.mark.smoke_title("Sample forecast month math")
def test_sample_forecast_month_and_balances(page, guard):
    api_calls, writes = _track_api(page)
    _freeze(page, 2026, 10, 15)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.locator("#previewMonthLabel")).to_have_text("October 2026")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("heading", name="Explore a sample forecast")).to_be_visible()
    expect(page.locator(".preview-mode__badge")).to_have_count(0)
    expect(page.locator(".preview-header-label")).to_have_count(0)
    expect(page.locator("#previewTryExpense")).to_have_count(0)
    expect(page.locator("#homeLoginLink")).to_have_text("Log in")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    expect(page.locator(".preview-mode__text")).to_have_text("Fictional finances. Nothing is saved.")
    expect(page.locator(".preview-sample-chip")).to_have_count(0)
    banner_box = page.evaluate(
        """() => {
          const nav = document.querySelector('.top-nav').getBoundingClientRect();
          const banner = document.querySelector('.preview-mode').getBoundingClientRect();
          return { navBottom: nav.bottom, top: banner.top, bottom: banner.bottom, height: banner.height };
        }"""
    )
    assert banner_box["height"] > 32
    assert banner_box["top"] >= banner_box["navBottom"] - 1
    page.evaluate("window.scrollTo(0, 120)")
    scrolled = page.evaluate(
        """() => {
          const nav = document.querySelector('.top-nav').getBoundingClientRect();
          const banner = document.querySelector('.preview-mode');
          const box = banner.getBoundingClientRect();
          const hit = document.elementFromPoint(box.left + box.width / 2, box.top + 12);
          return {
            navBottom: nav.bottom,
            top: box.top,
            bottom: box.bottom,
            height: box.height,
            uncovered: !!(hit && banner.contains(hit))
          };
        }"""
    )
    assert scrolled["height"] > 32
    assert scrolled["top"] >= scrolled["navBottom"] - 1
    assert scrolled["bottom"] > scrolled["navBottom"] + 40
    assert scrolled["uncovered"]
    page.evaluate("window.scrollTo(0, 0)")
    expect(page.locator(".top-nav__tab")).to_have_count(0)
    expect(page.locator("#previewIncome")).to_have_text("$2,800")
    expect(page.locator("#previewExpenses")).to_have_text("$7,050")
    expect(page.locator("#previewNet")).to_have_text("$-4,250")
    expect(page.locator("#previewCashWarning")).to_have_count(0)
    expect(page.locator("#previewLowBalance")).to_have_text("$4,150")
    expect(page.locator("#previewBufferGap")).to_have_text("$1,650 above your $2,500 buffer.")
    def cell(offset):
        return _cell(page, _iso(2026, 10, 15, offset))

    expect(cell(-8)).to_have_attribute("data-end", "8400")
    adjusted = cell(-6)
    expect(adjusted).to_have_attribute("data-end", "8400")
    expect(adjusted).to_have_attribute("data-projected", "8400")
    expect(adjusted).to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(adjusted.locator(".cal-balance-status-pill--adjusted")).to_have_text("↺ Adjusted")
    reconciled_day = cell(-3)
    expect(reconciled_day).to_have_attribute("data-end", "8400")
    expect(reconciled_day).to_have_attribute("data-projected", "8400")
    expect(reconciled_day).to_have_class(re.compile(r"cal-cell--reconciled"))
    expect(reconciled_day).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(reconciled_day.locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(cell(-5)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance|cal-cell--reconciled"))
    expect(cell(0)).to_have_attribute("data-end", "8400")
    expect(cell(2)).to_have_attribute("data-end", "7550")
    expect(cell(2)).to_contain_text("Credit card payment")
    expect(cell(4)).to_have_attribute("data-end", "6650")
    expect(cell(5)).to_have_attribute("data-end", "4650")
    expect(cell(5)).to_contain_text("Transfer to savings")
    expect(cell(6)).to_have_attribute("data-end", "7450")
    expect(cell(6)).not_to_have_class(re.compile(r"cal-cell--bal-warn|cal-cell--bal-risk"))
    expect(cell(8)).to_have_attribute("data-end", "6250")
    expect(cell(12)).to_have_attribute("data-end", "4400")
    expect(cell(14)).to_have_attribute("data-end", "4150")
    expect(page.locator(".cal-cell--bal-warn, .cal-cell--bal-low, .cal-cell--bal-risk")).to_have_count(0)
    expect(page.locator(".cal-cell[data-iso]")).to_have_count(31)
    expect(page.locator(".cal-dow").first).to_have_text("Sun")

    page.locator("#calendarNextMonth").click()
    expect(page.locator("#previewMonthLabel")).to_have_text("November 2026")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,030")
    expect(page.locator("#previewBufferGap")).to_have_text("$1,530 above your $2,500 buffer.")
    expect(page.locator("#previewIncome")).to_have_text("$2,800")
    expect(page.locator("#previewExpenses")).to_have_text("$120")
    expect(_cell(page, "2026-11-01")).to_have_attribute("data-end", "4030")
    expect(_cell(page, "2026-11-04")).to_have_attribute("data-end", "6830")
    expect(page.locator(".cal-cell--bal-warn, .cal-cell--bal-low, .cal-cell--bal-risk")).to_have_count(0)
    expect(page.locator(".cal-balance-status-pill--reconciled")).to_have_count(0)

    page.locator("#calendarPrevMonth").click()
    expect(page.locator("#previewMonthLabel")).to_have_text("October 2026")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,150")
    _assert_forecast_untouched(api_calls, writes)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample details stay read only")
def test_sample_forecast_readonly_details(page, guard):
    _freeze(page, 2026, 10, 15)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    _cell(page, _iso(2026, 10, 15, 2)).locator("button", has_text="Credit card payment").click()
    expect(page.locator("#previewDetail")).to_be_visible()
    expect(page.locator("#previewDetailTitle")).to_contain_text("October 17, 2026")
    expect(page.locator("#previewDetailList")).to_contain_text("Credit card payment")
    expect(page.locator("#previewDetailList")).to_contain_text("$850.00")
    expect(page.locator("#previewDetail")).to_contain_text("Read only")
    expect(page.locator("#previewDetail input, #previewDetail textarea, #previewDetail select")).to_have_count(0)
    page.locator("#previewDetailClose").click()
    _cell(page, "2026-10-01").click()
    expect(page.locator("#previewDetailList")).to_contain_text("No transactions this day")
    expect(page.locator("#previewDetailBalance")).to_contain_text("Ending balance $8,400.00")
    guard.assert_clean()


@pytest.mark.smoke_title("Hypothetical expense stays in the browser")
def test_sample_forecast_hypothetical_and_reset(page, guard):
    api_calls, writes = _track_api(page)
    _freeze(page, 2026, 10, 15)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    stored = page.evaluate(
        "() => Object.keys(localStorage).sort().concat(Object.keys(sessionStorage).sort())"
    )
    purchase = _cell(page, _iso(2026, 10, 15, 4))
    month_low = _cell(page, _iso(2026, 10, 15, 14))
    page.locator("#previewExplore summary").click()
    expect(page.locator("#previewExpenseAmount")).to_have_attribute("placeholder", "e.g., 1,500")
    expect(page.locator("#previewExpenseAmount")).to_have_value("")
    expect(page.locator("#previewApplyExpense")).to_have_text("See impact")
    expect(page.locator("#previewReset")).to_be_hidden()
    expect(page.locator("#previewExplore")).to_contain_text(
        "Try a purchase, such as $1,500 for furniture, and see how the days ahead change. Nothing is saved."
    )
    page.locator("#previewApplyExpense").click()
    expect(page.locator("#previewExpenseErr")).to_contain_text("Enter an amount greater than zero.")
    expect(purchase).to_have_attribute("data-end", "6650")
    page.locator("#previewExpenseDay").select_option("19")
    page.locator("#previewExpenseAmount").fill("1500")
    expect(purchase).to_have_attribute("data-end", "6650")
    page.locator("#previewApplyExpense").click()
    expect(page.locator("#previewReset")).to_be_visible()
    expect(page.locator("#previewReset")).to_have_text("Reset scenario")
    expect(purchase).to_have_attribute("data-end", "5150")
    expect(purchase).not_to_have_class(re.compile(r"cal-cell--bal-risk|cal-cell--bal-warn"))
    expect(_cell(page, _iso(2026, 10, 15, 6))).to_have_attribute("data-end", "5950")
    expect(month_low).to_have_attribute("data-end", "2650")
    expect(page.locator("#previewLowBalance")).to_have_text("$2,650")
    expect(page.locator("#previewBufferGap")).to_have_text("$150 above your $2,500 buffer.")
    expect(page.locator("#previewCashWarning")).to_have_count(0)
    expect(page.locator("#previewExpenses")).to_have_text("$8,550")
    expect(page.locator("#previewNet")).to_have_text("$-5,750")
    expect(purchase.locator(".preview-tx-scenario")).to_have_text("Scenario")
    purchase.locator("button", has_text="Hypothetical expense").click()
    expect(page.locator("#previewDetailList")).to_contain_text("Demo only. Not saved.")
    page.locator("#previewDetailClose").click()
    page.locator("#previewExpenseAmount").fill("2200")
    page.locator("#previewApplyExpense").click()
    expect(month_low).to_have_attribute("data-end", "1950")
    expect(month_low).to_have_class(re.compile(r"cal-cell--bal-warn"))
    expect(page.locator("#previewCashWarning")).to_contain_text(
        "Your forecast drops to $1,950 on Oct 29 — $550 below your $2,500 safety buffer."
    )
    page.locator("#previewReset").click()
    expect(page.locator("#previewExpenseAmount")).to_have_value("")
    expect(page.locator("#previewReset")).to_be_hidden()
    expect(_cell(page, _iso(2026, 10, 15, -3))).to_have_attribute("data-end", "8400")
    expect(_cell(page, _iso(2026, 10, 15, -3)).locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(purchase).to_have_attribute("data-end", "6650")
    expect(month_low).to_have_attribute("data-end", "4150")
    expect(_cell(page, _iso(2026, 10, 15, 6))).to_have_attribute("data-end", "7450")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,150")
    expect(page.locator("#previewBufferGap")).to_have_text("$1,650 above your $2,500 buffer.")
    page.locator("#calendarNextMonth").click()
    expect(_cell(page, "2026-11-01")).to_have_attribute("data-end", "4030")
    _apply_hypothetical(page, "1500", "1")
    expect(_cell(page, "2026-11-01")).to_have_attribute("data-end", "2530")
    expect(page.locator("#previewLowBalance")).to_have_text("$2,530")
    expect(page.locator("#previewBufferGap")).to_have_text("$30 above your $2,500 buffer.")
    expect(page.locator("#previewCashWarning")).to_have_count(0)
    page.locator("#previewReset").click()
    expect(_cell(page, "2026-11-01")).to_have_attribute("data-end", "4030")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,030")
    after = page.evaluate(
        "() => Object.keys(localStorage).sort().concat(Object.keys(sessionStorage).sort())"
    )
    assert after == stored
    _assert_forecast_untouched(api_calls, writes)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample reconciliation adjusts only later days")
def test_sample_forecast_reconciliation(page, guard):
    api_calls, writes = _track_api(page)
    _freeze(page, 2026, 10, 15)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")

    def cell(offset):
        return _cell(page, _iso(2026, 10, 15, offset))

    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    page.locator("#previewReconcile summary").click()
    expect(page.locator("#previewReconcileLead")).to_have_text("Example for October 11. Not your bank balance.")
    expect(page.locator("#previewReconcileForecast")).to_have_text("$8,400")
    expect(page.locator("#previewReconcileBank")).to_have_value("8,250")
    expect(page.locator("#previewReconcileDiff")).to_have_text("−$150")
    page.locator("#previewApplyReconcile").click()
    demo = cell(-4)
    expect(demo).to_have_attribute("data-end", "8250")
    expect(demo).to_have_attribute("data-projected", "8400")
    expect(demo).to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(demo.locator(".cal-balance-status-pill--adjusted")).to_have_text("↺ Adjusted")
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    expect(cell(-8)).to_have_attribute("data-end", "8400")
    expect(cell(-6)).to_have_attribute("data-end", "8400")
    expect(cell(-6).locator(".cal-balance-status-pill--adjusted")).to_have_text("↺ Adjusted")
    confirmed = cell(-3)
    expect(confirmed).to_have_attribute("data-end", "8250")
    expect(confirmed).to_have_attribute("data-projected", "8250")
    expect(confirmed).to_have_class(re.compile(r"cal-cell--reconciled"))
    expect(confirmed.locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(confirmed.locator(".cal-balance-status-pill--adjusted")).to_have_count(0)
    expect(cell(2)).to_have_attribute("data-end", "7400")
    expect(cell(4)).to_have_attribute("data-end", "6500")
    expect(cell(4)).not_to_have_class(re.compile(r"cal-cell--bal-warn|cal-cell--bal-risk"))
    expect(cell(6)).to_have_attribute("data-end", "7300")
    expect(cell(14)).to_have_attribute("data-end", "4000")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,000")
    expect(page.locator("#previewBufferGap")).to_have_text("$1,500 above your $2,500 buffer.")
    expect(page.locator("#previewIncome")).to_have_text("$2,800")
    expect(page.locator("#previewExpenses")).to_have_text("$7,050")
    expect(page.locator("#previewNet")).to_have_text("$-4,250")
    demo.click()
    expect(page.locator("#previewDetailBalance")).to_contain_text("Forecast was $8,400.00")
    expect(page.locator("#previewDetailBalance")).to_contain_text("Fictional bank balance $8,250.00")
    expect(page.locator("#previewDetailBalance")).to_contain_text("Starting balance $8,400.00")
    page.locator("#previewDetailClose").click()

    _apply_hypothetical(page, "2200", "19")
    expect(cell(-4)).to_have_attribute("data-end", "8250")
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    expect(cell(-3)).to_have_attribute("data-end", "8250")
    expect(cell(-3).locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(cell(4)).to_have_attribute("data-end", "4300")
    expect(cell(14)).to_have_attribute("data-end", "1800")
    expect(cell(14)).to_have_class(re.compile(r"cal-cell--bal-warn"))
    expect(cell(6)).to_have_attribute("data-end", "5100")
    expect(page.locator("#previewCashWarning")).to_contain_text(
        "Your forecast drops to $1,800 on Oct 29 — $700 below your $2,500 safety buffer."
    )
    expect(page.locator("#previewExpenses")).to_have_text("$9,250")
    expect(page.locator("#previewNet")).to_have_text("$-6,450")

    page.locator("#previewResetReconcile").click()
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(cell(-3)).to_have_attribute("data-end", "8400")
    expect(cell(-3).locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(cell(4)).to_have_attribute("data-end", "4450")
    expect(cell(14)).to_have_attribute("data-end", "1950")
    expect(cell(6)).to_have_attribute("data-end", "5250")
    page.locator("#previewReset").click()
    expect(cell(4)).to_have_attribute("data-end", "6650")
    expect(cell(14)).to_have_attribute("data-end", "4150")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,150")

    page.locator("#previewApplyReconcile").click()
    _apply_hypothetical(page, "100", "11")
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).to_have_attribute("data-projected", "8300")
    expect(cell(-4)).to_have_attribute("data-end", "8250")
    expect(cell(-3)).to_have_attribute("data-end", "8250")
    expect(cell(-3)).to_have_attribute("data-projected", "8250")
    expect(cell(-3).locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    expect(page.locator("#previewReconcileDiff")).to_have_text("−$50")
    page.locator("#calendarNextMonth").click()
    expect(page.locator("#previewExpenses")).to_have_text("$120")
    expect(_cell(page, "2026-11-01")).to_have_attribute("data-end", "3880")
    page.locator("#calendarPrevMonth").click()
    expect(cell(-4)).to_have_attribute("data-end", "8250")
    page.locator("#previewResetReconcile").click()
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    _assert_forecast_untouched(api_calls, writes)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample bank balance edits before it is applied")
def test_sample_forecast_reconcile_amount(page, guard):
    api_calls, writes = _track_api(page)
    _freeze(page, 2026, 10, 15)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")

    def cell(offset):
        return _cell(page, _iso(2026, 10, 15, offset))

    bank = page.locator("#previewReconcileBank")
    diff = page.locator("#previewReconcileDiff")
    apply = page.locator("#previewApplyReconcile")
    page.locator("#previewReconcile summary").click()
    expect(bank).to_have_value("8,250")
    expect(bank).to_have_attribute("placeholder", "e.g., 8,250")
    expect(bank).to_have_attribute("inputmode", "decimal")
    expect(diff).to_have_text("−$150")
    expect(page.locator("#previewReconcileForecast")).to_have_text("$8,400")
    expect(apply).to_have_text("Apply this balance")
    expect(apply).to_be_enabled()

    bank.fill("9000")
    expect(diff).to_have_text("+$600")
    expect(page.locator("#previewReconcileForecast")).to_have_text("$8,400")
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    bank.press("Enter")
    expect(cell(-4)).to_have_attribute("data-end", "9000")
    expect(cell(-4)).to_have_attribute("data-projected", "8400")
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    expect(cell(4)).to_have_attribute("data-end", "7250")
    expect(apply).to_be_disabled()
    expect(apply).to_have_text("Balance applied")

    bank.fill("8000")
    expect(diff).to_have_text("−$400")
    expect(cell(-4)).to_have_attribute("data-end", "9000")
    apply.click()
    expect(cell(-4)).to_have_attribute("data-end", "8000")
    expect(cell(-3)).to_have_attribute("data-end", "8000")
    expect(cell(-5)).to_have_attribute("data-end", "8400")
    expect(cell(4)).to_have_attribute("data-end", "6250")

    bank.fill("8400")
    expect(diff).to_have_text("$0")
    expect(cell(-4)).to_have_attribute("data-end", "8000")
    apply.click()
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).to_have_attribute("data-projected", "8400")
    expect(cell(-4)).to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(cell(4)).to_have_attribute("data-end", "6650")
    expect(cell(14)).to_have_attribute("data-end", "4150")

    for invalid in ("abc", "0", "-25", "", "$", "12.3.4"):
        bank.fill(invalid)
        expect(diff).to_have_text("—")
        apply.click()
        expect(page.locator("#previewReconcileErr")).to_have_text("Enter an amount greater than zero.")
        expect(bank).to_have_attribute("aria-invalid", "true")
        expect(cell(-4)).to_have_attribute("data-end", "8400")
        expect(cell(4)).to_have_attribute("data-end", "6650")

    bank.fill("8600")
    expect(page.locator("#previewReconcileErr")).to_be_hidden()
    expect(bank).not_to_have_attribute("aria-invalid", "true")
    expect(diff).to_have_text("+$200")
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    apply.click()
    expect(cell(-4)).to_have_attribute("data-end", "8600")
    expect(cell(4)).to_have_attribute("data-end", "6850")
    bank.fill("8700")
    apply.click()
    expect(cell(-4)).to_have_attribute("data-end", "8700")
    expect(cell(4)).to_have_attribute("data-end", "6950")
    expect(apply).to_be_disabled()
    bank.fill("$8,700")
    expect(apply).to_be_disabled()
    expect(cell(-4)).to_have_attribute("data-end", "8700")

    page.locator("#previewResetReconcile").click()
    expect(bank).to_have_value("8,250")
    expect(diff).to_have_text("−$150")
    expect(page.locator("#previewReconcileErr")).to_be_hidden()
    expect(apply).to_be_enabled()
    expect(apply).to_have_text("Apply this balance")
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(cell(4)).to_have_attribute("data-end", "6650")

    bank.fill("9100")
    apply.click()
    expect(cell(-4)).to_have_attribute("data-end", "9100")
    expect(diff).to_have_text("+$700")
    page.locator("#previewReplay").click()
    page.locator("#previewTourNext").click()
    page.locator("#previewTourNext").click()
    expect(page.get_by_role("heading", name="Keep your forecast accurate")).to_be_visible()
    expect(page.locator("#previewReconcile")).to_have_js_property("open", True)
    expect(bank).to_have_value("8,250")
    expect(bank).to_have_js_property("readOnly", True)
    expect(diff).to_have_text("−$150")
    expect(page.locator("#previewReconcileForecast")).to_have_text("$8,400")
    expect(page.locator("#previewReconcileLead")).to_have_text("Example for October 11. Not your bank balance.")
    expect(apply).to_be_disabled()
    expect(cell(-4)).to_have_attribute("data-end", "8400")
    expect(cell(-4)).not_to_have_class(re.compile(r"cal-cell--adjusted-balance"))
    expect(cell(4)).to_have_attribute("data-end", "6650")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(bank).to_have_value("9100")
    expect(bank).to_have_js_property("readOnly", False)
    expect(diff).to_have_text("+$700")
    expect(cell(-4)).to_have_attribute("data-end", "9100")
    expect(cell(4)).to_have_attribute("data-end", "7350")

    for width, height in ((390, 844), (320, 700)):
        page.set_viewport_size({"width": width, "height": height})
        if not page.locator("#previewExplore").evaluate("el => el.open"):
            page.locator("#previewExplore summary").click()
        metrics = page.locator("#previewReconcileBank").evaluate(
            """(el) => {
              const field = getComputedStyle(el);
              const expense = getComputedStyle(document.getElementById("previewExpenseAmount"));
              const box = el.getBoundingClientRect();
              return {
                fontSize: field.fontSize,
                fontWeight: field.fontWeight,
                radius: field.borderTopLeftRadius,
                expenseFontSize: expense.fontSize,
                expenseWeight: expense.fontWeight,
                expenseRadius: expense.borderTopLeftRadius,
                right: box.right,
                left: box.left,
                width: box.width,
              };
            }"""
        )
        assert metrics["fontSize"] == "16px"
        assert metrics["fontSize"] == metrics["expenseFontSize"]
        assert metrics["fontWeight"] == metrics["expenseWeight"]
        assert metrics["radius"] == metrics["expenseRadius"]
        assert metrics["left"] >= -1
        assert metrics["right"] <= width + 1
        assert metrics["width"] >= 80
        assert_action_accessible(page, bank)
        assert_action_accessible(page, apply)
        assert_no_horizontal_overflow(page)

    _assert_forecast_untouched(api_calls, writes)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample forecast links keep the public signup path")
def test_sample_forecast_signup_and_homepage(page, guard):
    response = page.goto("/")
    assert_route_ok(response, "/")
    expect(page.locator("a.landing-hero__cta").first).to_have_text("Start my free forecast")
    expect(page.locator("a.landing-hero__cta.home-cta--guest")).to_have_attribute(
        "href", "/account-setup/?fresh=1"
    )
    sample = page.locator("a.landing-hero__sample")
    expect(sample).to_have_text("Try a sample forecast")
    expect(sample).to_have_attribute("href", "/preview/")
    sample.click()
    page.wait_for_url(re.compile(r"/preview/?$"))
    expect(page.locator("#previewSignup")).to_have_attribute("href", "/account-setup/?fresh=1")
    expect(page.locator("#previewSignup")).to_have_text("Start my free forecast")
    expect(page.locator("#previewSignup")).to_be_visible()
    setup = page.goto("/account-setup/?fresh=1")
    assert_route_ok(setup, "/account-setup/")
    expect(page.locator("#accountSetupWizardEyebrow")).to_have_text("Create your account")
    expect(page.locator("#accountSetupWizardSubeyebrow")).to_have_text(
        "Start your 14-day free trial. No credit card required."
    )
    expect(page.locator("#accountSetupWizardReassurance")).to_have_text(
        "Start your 14-day free trial. No credit card required."
    )
    expect(page.get_by_text("$5.99")).to_have_count(0)
    expect(page.locator("#accountSetupBackToSample")).to_have_text("Explore a sample forecast")
    expect(page.locator("#accountSetupBackToSample")).to_have_attribute("href", "/preview/")
    expect(page.locator("#homeLogoutBtn")).to_be_hidden()
    expect(page.locator("#homeForecastLink")).to_be_hidden()
    expect(page.locator("#homeLoginLink")).to_be_visible()
    page.locator("#accountSetupBackToSample").click()
    page.wait_for_url(re.compile(r"/preview/?$"))
    expect(page.locator("#previewSignup")).to_be_visible()
    guard.assert_clean()


@pytest.mark.smoke_title("Signed-in forecast shell is unchanged")
def test_signed_in_forecast_shell_unchanged(page, guard):
    response = page.request.get(SMOKE_ORIGIN + "/calendar/")
    assert response.ok
    body = response.text()
    assert 'id="calendarGrid"' in body
    assert "previewWhatIf" not in body
    assert "Try a hypothetical expense" not in body
    assert "app.js" in body
    guard.assert_clean()


@pytest.mark.smoke_title("Public walkthrough is optional")
def test_public_preview_walkthrough(page, guard):
    api_calls, writes = _track_api(page)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile(r"Mortgage"))).to_be_visible()
    expect(page.get_by_role("button", name=re.compile(r"Paycheck")).first).to_be_visible()
    page.locator("#previewReplay").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page.locator("#previewTourCounter")).to_have_text("1 of 5")
    expect(page.get_by_text("See upcoming income, expenses, and the checking balance for each day.")).to_be_visible()
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    _assert_sample_tour_placement(page)
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourCounter")).to_have_text("2 of 5")
    _assert_sample_tour_placement(page)
    page.locator("#previewTourBack").click()
    expect(page.locator("#previewTourCounter")).to_have_text("1 of 5")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#previewTourCounter")).to_have_text("2 of 5")
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourCounter")).to_have_text("3 of 5")
    expect(page.get_by_role("heading", name="Keep your forecast accurate")).to_be_visible()
    expect(page.locator("#previewReconcile")).to_have_js_property("open", True)
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    _assert_sample_tour_placement(page)
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourCounter")).to_have_text("4 of 5")
    expect(page.locator("#previewTourTitle")).to_have_text("Explore")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    expect(page.locator("#previewExplore")).to_have_js_property("open", True)
    _assert_sample_tour_placement(page)
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourCounter")).to_have_text("5 of 5")
    expect(page.get_by_role("heading", name="Now see your own future balance.")).to_be_visible()
    expect(page.get_by_text("Your own forecast stays private to your account.")).to_be_visible()
    expect(page.get_by_text("Free for 14 days · No credit card required")).to_be_visible()
    expect(page.locator("#previewTourStart")).to_have_attribute("href", "/account-setup/?fresh=1")
    expect(page.locator("#previewTourStart")).to_have_text("Start my free forecast")
    expect(page.locator("#previewTourNext")).to_be_hidden()
    expect(page.locator("#previewTourFaq")).to_have_count(0)
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    _assert_sample_tour_placement(page)
    page.locator("#previewTourBack").click()
    expect(page.locator("#previewTourCounter")).to_have_text("4 of 5")
    _assert_sample_tour_placement(page)
    expect(page.locator("#previewExplore")).to_have_js_property("open", True)
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    page.locator("#previewTourNext").click()
    page.locator("#previewTourContinue").click()
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    expect(page.locator(".bw-tour-target")).to_have_count(0)
    page.locator("#previewReplay").click()
    expect(page.locator("#previewTourCounter")).to_have_text("1 of 5")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()
    _assert_forecast_untouched(api_calls, writes)
    assert_no_horizontal_overflow(page)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample forecast fits common screen widths")
def test_sample_forecast_fits_common_widths(page, guard):
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.locator("#previewReconcile summary")).to_contain_text("Update bank balance")
    expect(page.locator("#previewExplore summary")).to_contain_text("Try a hypothetical expense")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    page.locator("#previewReconcile summary").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", True)
    expect(page.locator("#previewReconcile .preview-demo__chevron")).to_be_visible()
    page.keyboard.press("Enter")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    for width, height in ((1280, 800), (1440, 900), (1920, 1080), (768, 1024), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert_no_horizontal_overflow(page)
        for selector in ("#previewSignup", "#homeLoginLink", "#previewReplay", "#calendarGoToday"):
            assert_action_accessible(page, page.locator(selector))
    guard.assert_clean()


@pytest.mark.smoke_title("Public sample forecast fits a phone")
def test_public_preview_mobile(page, guard):
    page.set_viewport_size({"width": 390, "height": 800})
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.locator("#preview-calendar")).to_be_visible()
    expect(page.get_by_text("Credit card").first).to_be_visible()
    expect(page.locator("#previewSignup")).to_be_visible()
    expect(page.locator("#sidebarCashHealthCard")).to_be_visible()
    page.locator("#previewReplay").click()
    expect(page.locator("#previewTourCounter")).to_have_text("1 of 5")
    expect(page.locator("#previewTourTitle")).to_have_text("Look ahead")
    _assert_sample_tour_placement(page)
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourTitle")).to_have_text("See what's coming")
    expect(page.locator("#previewTourBody")).to_contain_text("planned $2,000 transfer to savings")
    expect(page.locator("#previewTourBody")).to_contain_text("$2,500 buffer")
    _assert_sample_tour_placement(page)
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewReconcile")).to_have_js_property("open", True)
    _assert_sample_tour_placement(page)
    page.keyboard.press("Escape")
    expect(page.locator("#previewReconcile")).to_have_js_property("open", False)
    page.set_viewport_size({"width": 320, "height": 700})
    page.locator("#previewReplay").click()
    page.locator("#previewTourNext").click()
    page.locator("#previewTourNext").click()
    page.locator("#previewTourNext").click()
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourCounter")).to_have_text("5 of 5")
    expect(page.locator("#previewExplore")).to_have_js_property("open", False)
    _assert_sample_tour_placement(page)
    page.locator("#previewTourContinue").click()
    page.set_viewport_size({"width": 390, "height": 800})
    page.locator("#previewExplore summary").click()
    expect(page.locator("#previewExpenseAmount")).to_have_value("")
    page.locator("#previewExpenseAmount").fill("80")
    expect(page.locator("#previewLowBalance")).to_have_text("$4,400")
    page.locator("#previewApplyExpense").click()
    expect(page.locator("#previewLowBalance")).not_to_have_text("$4,400")
    expect(page.locator("#previewReset")).to_be_visible()
    page.locator("#previewReset").click()
    expect(page.locator("#previewLowBalance")).to_have_text("$4,400")
    expect(page.locator("#previewReset")).to_be_hidden()
    assert_no_horizontal_overflow(page)
    page.set_viewport_size({"width": 320, "height": 700})
    assert_no_horizontal_overflow(page)
    guard.assert_clean()


@pytest.mark.smoke_title("Sample forecast stays ahead of today across a year boundary")
def test_sample_forecast_rolls_across_new_year(page, guard):
    _freeze(page, 2026, 12, 30)
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.locator("#previewMonthLabel")).to_have_text("January 2027")
    expect(page.locator("#previewCashWarning")).to_have_count(0)
    expect(page.locator("#previewLowBalance")).to_have_text("$4,030")
    expect(page.locator("#previewBufferGap")).to_have_text("$1,530 above your $2,500 buffer.")
    expect(_cell(page, "2027-01-04")).to_have_attribute("data-end", "4650")
    expect(_cell(page, "2027-01-04")).to_contain_text("Transfer to savings")
    expect(_cell(page, "2027-01-16")).to_have_attribute("data-end", "4030")
    expect(_cell(page, "2027-01-16")).not_to_have_class(re.compile(r"cal-cell--bal-low|cal-cell--bal-warn"))
    expect(_cell(page, "2027-01-19")).to_have_attribute("data-end", "6830")
    page.locator("#calendarPrevMonth").click()
    expect(page.locator("#previewMonthLabel")).to_have_text("December 2026")
    confirmed = _cell(page, "2026-12-27")
    expect(confirmed).to_have_attribute("data-end", "8400")
    expect(confirmed.locator(".cal-balance-status-pill--reconciled")).to_have_text("✓ Reconciled")
    adjusted = _cell(page, "2026-12-24")
    expect(adjusted).to_have_attribute("data-end", "8400")
    expect(adjusted.locator(".cal-balance-status-pill--adjusted")).to_have_text("↺ Adjusted")
    guard.assert_clean()


@pytest.mark.smoke_title("Phone sample opens on the next 14 days")
def test_sample_forecast_phone_agenda(page, guard):
    _freeze(page, 2026, 10, 15)
    page.set_viewport_size({"width": 390, "height": 844})
    response = page.goto("/preview/month/")
    assert_route_ok(response, "/preview/")
    expect(page.locator("#previewMonthLabel")).to_have_text("Next 14 days")
    expect(page.locator("#previewShowAgenda")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".cal-cell[data-iso]")).to_have_count(14)
    expect(page.locator(".cal-cell[data-iso]").first).to_have_attribute("data-iso", "2026-10-15")
    expect(_cell(page, "2026-10-20")).to_have_attribute("data-end", "4650")
    expect(_cell(page, "2026-10-20")).to_contain_text("Transfer to savings")
    expect(page.locator(".cal-cell--bal-low, .cal-cell--bal-warn, .cal-cell--bal-risk")).to_have_count(0)
    expect(page.locator(".cal-dow")).to_have_count(0)
    expect(page.locator("#preview-calendar")).to_have_class(re.compile(r"preview-calendar--agenda"))
    page.locator("#previewShowMonth").click()
    expect(page.locator("#previewMonthLabel")).to_have_text("October 2026")
    expect(page.locator(".cal-cell[data-iso]")).to_have_count(31)
    expect(page.locator("#preview-calendar")).to_have_class(re.compile(r"calendar--mobile"))
    assert_no_horizontal_overflow(page)
    page.set_viewport_size({"width": 768, "height": 1024})
    expect(page.locator(".cal-dow")).to_have_count(0)
    expect(page.locator("#preview-calendar")).to_have_class(re.compile(r"calendar--mobile"))
    expect(page.locator(".cal-cell[data-iso]")).to_have_count(31)
    assert_no_horizontal_overflow(page)
    page.set_viewport_size({"width": 1024, "height": 900})
    expect(page.locator(".cal-dow").first).to_have_text("Sun")
    expect(page.locator("#preview-calendar")).not_to_have_class(re.compile(r"calendar--mobile"))
    expect(page.locator(".cal-cell[data-iso]")).to_have_count(31)
    assert_no_horizontal_overflow(page)
    guard.assert_clean()


def _assert_intro_popup_clear(page) -> None:
    _assert_tour_card_in_view(page)
    placed = page.evaluate(
        """() => {
          const card = document.getElementById('previewTourDialog').getBoundingClientRect();
          const spots = [...document.querySelectorAll('.bw-tour-target')];
          const overlap = spots.some((el) => {
            const target = el.getBoundingClientRect();
            const x = Math.min(card.right, target.right) - Math.max(card.left, target.left);
            const y = Math.min(card.bottom, target.bottom) - Math.max(card.top, target.top);
            return x > 2 && y > 2;
          });
          return { overlap, width: card.width, vw: window.innerWidth };
        }"""
    )
    assert placed["overlap"] is False
    if placed["vw"] >= 1100:
        assert 420 <= placed["width"] <= 460


@pytest.mark.smoke_title("Seven day sample introduces the monthly forecast")
def test_seven_day_sample_leads_to_the_month(page, guard):
    api_calls, writes = _track_api(page)
    anchor = date(2026, 10, 15)
    _freeze(page, anchor.year, anchor.month, anchor.day)
    response = page.goto("/preview/")
    assert_route_ok(response, "/preview/")
    expect(page.locator(".preview-mode__text")).to_have_text("Fictional finances. Nothing is saved.")
    expect(page.locator("#preview-calendar .cal-cell")).to_have_count(7)
    expect(page.locator("#preview-calendar .cal-balance-status-pill--starting")).to_have_text("Starting Point")
    expect(_cell(page, _iso(2026, 10, 15, 0))).to_have_attribute("data-end", "8400")
    expect(_cell(page, _iso(2026, 10, 15, 0))).to_contain_text("$8,400")
    expect(_cell(page, _iso(2026, 10, 15, 2))).to_contain_text("Credit card payment")
    expect(_cell(page, _iso(2026, 10, 15, 2))).to_contain_text("-$850")
    expect(_cell(page, _iso(2026, 10, 15, 2))).to_have_attribute("data-end", "7550")
    expect(_cell(page, _iso(2026, 10, 15, 4))).to_contain_text("Auto insurance")
    expect(_cell(page, _iso(2026, 10, 15, 4))).to_contain_text("-$900")
    expect(_cell(page, _iso(2026, 10, 15, 4))).to_have_attribute("data-end", "6650")
    expect(_cell(page, _iso(2026, 10, 15, 5))).to_contain_text("Transfer to savings")
    expect(_cell(page, _iso(2026, 10, 15, 5))).to_contain_text("-$2,000")
    expect(_cell(page, _iso(2026, 10, 15, 5))).to_have_attribute("data-end", "4650")
    expect(page.locator(".cal-cell--bal-risk, .cal-cell--bal-warn")).to_have_count(0)
    expect(page.locator("#previewMonthLink")).to_have_attribute("href", "/preview/month/")
    expect(_cell(page, _iso(2026, 10, 15, 6))).to_contain_text("Paycheck")
    expect(_cell(page, _iso(2026, 10, 15, 6))).to_contain_text("+$2,800")
    expect(_cell(page, _iso(2026, 10, 15, 6))).to_have_attribute("data-end", "7450")
    expect(page.locator("#previewInsightTitle")).to_have_text("Put $2,000 to work.")
    expect(page.locator(".preview-insight__body")).to_contain_text("move $2,000 into savings")
    expect(page.locator(".preview-insight__link")).to_have_attribute("href", "/preview/month/")
    dates_match = page.evaluate(
        """() => {
          const headers = [...document.querySelectorAll('#previewDow .cal-dow')].map((el) => el.textContent);
          return [...document.querySelectorAll('#preview-calendar .cal-cell')].map((cell, index) => {
            const iso = cell.getAttribute('data-iso');
            const parts = iso.split('-').map(Number);
            const when = new Date(parts[0], parts[1] - 1, parts[2]);
            const weekday = when.toLocaleDateString('en-US', { weekday: 'short' });
            const label = cell.querySelector('.cal-daynum').getAttribute('data-mobile-label');
            const dayNum = Number(cell.querySelector('.cal-daynum-num').textContent);
            return weekday === headers[index] && label.indexOf(weekday) === 0 && dayNum === parts[2];
          });
        }"""
    )
    assert dates_match == [True, True, True, True, True, True, True]
    footer = page.evaluate(
        """() => {
          const rect = document.querySelector('.app-footer').getBoundingClientRect();
          const scrollHeight = document.documentElement.scrollHeight;
          return {
            gapBelow: scrollHeight - (rect.bottom + window.scrollY),
            scrollHeight,
            innerHeight: window.innerHeight,
          };
        }"""
    )
    assert footer["gapBelow"] < 8
    page.set_viewport_size({"width": 1280, "height": 1100})
    tall_footer = page.evaluate(
        """() => {
          const rect = document.querySelector('.app-footer').getBoundingClientRect();
          return {
            gapBelow: document.documentElement.scrollHeight - (rect.bottom + window.scrollY),
            footerBottom: rect.bottom,
            innerHeight: window.innerHeight,
            scrollHeight: document.documentElement.scrollHeight,
          };
        }"""
    )
    assert tall_footer["gapBelow"] < 8
    assert tall_footer["scrollHeight"] <= tall_footer["innerHeight"] + 2
    assert abs(tall_footer["footerBottom"] - tall_footer["innerHeight"]) < 8
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(page.get_by_role("dialog")).to_have_count(0)

    payday = anchor + timedelta(days=6)
    page.locator("#previewReplay").click()
    expect(page.locator("#previewTourSkip")).to_have_count(0)
    titles = [
        (
            "Start with your checking balance",
            "Here, we're starting with $8,400.",
        ),
        (
            "See what's coming",
            "Your $850 credit card payment and $900 auto insurance bill are coming up.",
        ),
        (
            "Make your money work harder",
            "this household plans to move $2,000 into savings",
        ),
        (
            "Look ahead to payday",
            f"Your $2,800 paycheck arrives {payday.strftime('%B')} {payday.day}",
        ),
        (
            "Make decisions with confidence",
            "That's the power of knowing what's ahead.",
        ),
    ]
    for index, (title, body) in enumerate(titles, start=1):
        expect(page.locator("#previewTourTitle")).to_have_text(title)
        expect(page.locator("#previewTourBody")).to_contain_text(body)
        expect(page.locator("#previewTourCounter")).to_have_text(f"{index} of 5")
        expect(page.locator("#previewTourSkip")).to_have_count(0)
        _assert_intro_popup_clear(page)
        if index == 1:
            expect(page.locator("#previewTourBack")).to_be_hidden()
            expect(page.locator(".bw-tour-target .cal-balance-status-pill--starting")).to_be_visible()
        if index == 2:
            page.locator("#previewTourBack").click()
            expect(page.locator("#previewTourTitle")).to_have_text(titles[0][0])
            page.locator("#previewTourNext").click()
        if index == 3:
            expect(page.locator(".bw-tour-target--strong")).to_have_count(0)
            expect(page.locator(".bw-tour-target")).to_contain_text("Transfer to savings")
            expect(page.locator(".bw-tour-target")).to_contain_text("$4,650")
            page.locator("#previewTourClose").click()
            expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)
            expect(page).to_have_url(re.compile(r"/preview/?$"))
            page.locator("#previewReplay").click()
            for _ in range(index - 1):
                page.locator("#previewTourNext").click()
        if index == 5:
            expect(page.locator(".bw-tour-target")).to_have_count(0)
            expect(page.locator("#previewTourNext")).to_have_text("Finish")
        if index < 5:
            page.locator("#previewTourNext").click()
    page.locator("#previewTourNext").click()
    expect(page.locator("#previewTourTitle")).to_have_text("Ready to see what's ahead for your own money?")
    expect(page.locator("#previewTourBody")).to_have_text(
        "See how BalanceWhiz can help you make the most of your money and your time."
    )
    expect(page.locator("#previewTourTrial")).to_have_text("Free for 14 days · No credit card required")
    expect(page.locator("#previewTourExplore")).to_have_text("Explore a full month")
    expect(page.locator("#previewTourExplore")).to_have_attribute("href", "/preview/month/")
    expect(page.locator("#previewTourSignup")).to_have_text("Start my free forecast")
    expect(page.locator("#previewTourSignup")).to_have_attribute("href", "/account-setup/?fresh=1")
    expect(page.locator(".bw-tour-target")).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/preview/?$"))
    page.evaluate(
        """() => {
          document.documentElement.setAttribute('data-bw-home-auth', 'in');
          document.documentElement.setAttribute('data-bw-onboarding', 'done');
        }"""
    )
    expect(page.locator("#previewTourSignup")).to_have_text("Go to my forecast")
    expect(page.locator("#previewTourSignup")).to_have_attribute("href", "/calendar/")
    expect(page.locator("#previewSignup")).to_have_text("Go to my forecast")
    expect(page.locator("#previewTourTrial")).to_be_hidden()
    page.evaluate("() => document.documentElement.setAttribute('data-bw-home-auth', 'out')")
    expect(page.locator("#previewTourSignup")).to_have_text("Start my free forecast")
    page.locator("#previewTourClose").click()
    expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)
    expect(page.locator("#previewReplay")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/preview/?$"))

    page.locator("#previewReplay").click()
    page.locator("#previewTourClose").click()
    expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)

    page.locator("#previewReplay").click()
    for _ in range(5):
        page.locator("#previewTourNext").click()
    page.locator("#previewTourDismiss").click()
    expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)
    page.locator("#previewReplay").click()
    for _ in range(5):
        page.locator("#previewTourNext").click()
    page.locator("#previewTourExplore").click()
    page.wait_for_url(re.compile(r"/preview/month/?$"))
    expect(page.locator("#previewReconcile")).to_be_visible()
    for offset, end in ((0, "8400"), (2, "7550"), (5, "4650"), (6, "7450")):
        expect(_cell(page, _iso(2026, 10, 15, offset))).to_have_attribute("data-end", end)
    expect(_cell(page, _iso(2026, 10, 15, 2)).locator("button", has_text="Credit card payment")).to_be_visible()
    expect(_cell(page, _iso(2026, 10, 15, 5)).locator("button", has_text="Transfer to savings")).to_be_visible()
    expect(_cell(page, _iso(2026, 10, 15, 6)).locator("button", has_text="Paycheck")).to_be_visible()
    expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)
    page.locator("#previewReplay").click()
    expect(page.locator("#previewTourTitle")).to_have_text("Look ahead")
    page.keyboard.press("Escape")
    expect(page.locator(".bw-tour-tooltip--open")).to_have_count(0)
    _assert_forecast_untouched(api_calls, writes)

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/preview/")
    expect(page.locator("#preview-calendar .cal-cell")).to_have_count(7)
    expect(page.locator("#preview-calendar")).to_have_class(re.compile(r"calendar--mobile"))
    page.locator("#previewReplay").click()
    _assert_intro_popup_clear(page)
    page.locator("#previewTourNext").click()
    _assert_intro_popup_clear(page)
    assert_no_horizontal_overflow(page)
    page.set_viewport_size({"width": 768, "height": 1024})
    assert_no_horizontal_overflow(page)
    guard.assert_clean()


@pytest.mark.smoke_title("FAQ opens the public sample forecast")
def test_faq_links_to_public_preview(page, guard):
    response = page.goto("/help.html")
    assert_route_ok(response, "/help.html")
    link = page.get_by_role("link", name="Take a quick walkthrough")
    expect(link).to_have_attribute("href", re.compile(r"preview/?$"))
    expect(page.locator(".help-callout__hint")).to_contain_text("no account needed")
    expect(page.locator("body")).not_to_contain_text("sign in first")
    questions = page.locator(".help-faq__question").all_inner_texts()
    assert questions == [
        "What is BalanceWhiz?",
        "Do I connect my bank?",
        "Do I need to enter every transaction?",
        "How often should I update BalanceWhiz?",
        "What if a bill changes from month to month?",
        "Can I use BalanceWhiz with multiple checking accounts?",
        "What happens if my balance is getting too low?",
        "How do I reset my password?",
        "How does the free trial and billing work?",
    ]
    page.locator(".help-faq__item").nth(3).locator("summary").click()
    expect(page.get_by_text("There’s no required schedule.")).to_be_visible()
    link.click()
    page.wait_for_url(re.compile(r"/preview/?$"))
    expect(page.locator("#preview-calendar")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.locator("#previewReplay")).to_have_text("Take a quick tour")
    expect(page.locator(".preview-tool--tour")).to_have_count(0)
    guard.assert_clean()
