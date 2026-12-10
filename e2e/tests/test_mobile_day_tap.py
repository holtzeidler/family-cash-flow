"""iPhone Forecast: one tap on a day card opens Add with that date, and scrolling does not."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from smoke_guard import SMOKE_ORIGIN
from support import login, show_month
from test_core_workflows import _add_planned_item, _register_checking

ADD_OPEN = "#txAddModal.modal-overlay--open"


def _phone_page(browser):
    ctx = browser.new_context(
        base_url=SMOKE_ORIGIN,
        viewport={"width": 390, "height": 664},
        screen={"width": 390, "height": 844},
        device_scale_factor=3,
        has_touch=True,
        is_mobile=True,
    )
    ctx.add_init_script("try { localStorage.setItem('bw_tour_seen_v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    return ctx, page, errors


def _calendar_ready(page):
    expect(page.locator(".calendar--mobile")).to_be_visible()
    expect(page.locator("#calendarPanel")).not_to_have_class(re.compile(r"calendar-panel--(loading|placing)\b"))


def _day(page, iso: str):
    cell = page.locator(f'.calendar--mobile .cal-cell[data-iso="{iso}"]')
    cell.scroll_into_view_if_needed()
    expect(cell).to_be_visible()
    return cell


def _assert_add_opens(page, target, iso: str):
    target.scroll_into_view_if_needed()
    target.tap()
    expect(page.locator(ADD_OPEN)).to_be_visible()
    expect(page.locator("#txAddDate")).to_have_value(iso)
    box = page.locator("#txAddModal .modal--tx-add").bounding_box()
    vh = page.viewport_size["height"]
    assert box and box["y"] >= 0 and box["y"] + box["height"] <= vh + 1, (box, vh)
    expect(page.locator("#txAddSave")).to_be_in_viewport()
    page.locator("#txAddCancel").tap()
    expect(page.locator(ADD_OPEN)).to_have_count(0)


def _tap_open_space(page, cell, iso: str):
    """Tap a point on the card that no date, balance or transaction covers."""
    cell.scroll_into_view_if_needed()
    spot = cell.evaluate(
        """(c) => {
          const r = c.getBoundingClientRect();
          for (let y = r.bottom - 3; y > r.top + 2; y -= 3) {
            for (let x = r.left + r.width * 0.45; x < r.right - 3; x += 6) {
              const hit = document.elementFromPoint(x, y);
              if (hit === c || (hit && hit.classList.contains("cal-cell-fill") && c.contains(hit))) {
                return { x: x - r.left, y: y - r.top };
              }
            }
          }
          return null;
        }"""
    )
    assert spot, f"no open space on {iso}"
    cell.tap(position=spot)
    expect(page.locator(ADD_OPEN)).to_be_visible()
    expect(page.locator("#txAddDate")).to_have_value(iso)
    page.locator("#txAddCancel").tap()
    expect(page.locator(ADD_OPEN)).to_have_count(0)


def _assert_no_visible_plus(page):
    sizes = page.eval_on_selector_all(
        ".calendar--mobile .cal-day-add",
        "(els) => els.map((b) => { const r = b.getBoundingClientRect(); return r.width * r.height; })",
    )
    assert sizes and max(sizes) <= 1, sizes


def _touch_drag(page, target):
    box = target.bounding_box()
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for step in range(1, 9):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - 18 * step}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


@pytest.mark.smoke_title("iPhone Forecast: tapping a day opens Add with that date")
def test_mobile_day_tap_opens_add(browser):
    today = date.today()
    start = today.replace(day=1) - timedelta(days=20)
    email = _register_checking("1000.00", start.isoformat())
    ctx, page, errors = _phone_page(browser)
    try:
        login(page, email, "SmokeOnly1!")
        _calendar_ready(page)

        today_iso = today.isoformat()
        future = today + timedelta(days=5)
        past = today - timedelta(days=3)
        future_in_view = future.month == today.month
        past_in_view = past.month == today.month

        # No per-day plus is drawn; the header Add stays in reach after scrolling and uses today.
        _assert_no_visible_plus(page)
        page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(300)
        header_add = page.locator("#topNavAddTx")
        expect(header_add).to_be_in_viewport()
        hb = header_add.bounding_box()
        assert hb and hb["width"] >= 44 and hb["height"] >= 44, hb
        _assert_add_opens(page, header_add, today_iso)

        # Today: the date header and the open card space add; the balance keeps Reconcile this date.
        day = _day(page, today_iso)
        expect(day).to_have_class(re.compile(r"\bcal-cell--today\b"))
        _assert_add_opens(page, day.locator(".cal-daynum"), today_iso)
        _tap_open_space(page, _day(page, today_iso), today_iso)
        day.locator(".cal-ledger-metrics").tap()
        expect(page.locator(".reports-risk-tip [data-bw-bal-action='reconcile-this-date']")).to_be_visible()
        expect(page.locator(ADD_OPEN)).to_have_count(0)

        if past_in_view:
            _assert_add_opens(page, _day(page, past.isoformat()).locator(".cal-daynum"), past.isoformat())

        if future_in_view:
            fday = _day(page, future.isoformat())
            # An empty day: the date and the balance share the card's vertical centre.
            centres = fday.evaluate(
                """(c) => [c, c.querySelector('.cal-daynum'), c.querySelector('.cal-stat.cal-balance')].map((el) => {
                  const r = el.getBoundingClientRect(); return r.top + r.height / 2; })"""
            )
            assert abs(centres[1] - centres[0]) <= 3 and abs(centres[2] - centres[0]) <= 3, centres
            _assert_add_opens(page, fday.locator(".cal-daynum"), future.isoformat())
            _assert_add_opens(page, fday.locator(".cal-ledger-metrics"), future.isoformat())

            # Keyboard: the per-day button stays focusable and adds on that date.
            fday.locator(".cal-day-add").focus()
            page.keyboard.press("Enter")
            expect(page.locator(ADD_OPEN)).to_be_visible()
            expect(page.locator("#txAddDate")).to_have_value(future.isoformat())
            page.locator("#txAddCancel").tap()
            expect(page.locator(ADD_OPEN)).to_have_count(0)

            # A scroll that starts on a day card never opens Add (touch drags need Chromium's CDP).
            if browser.browser_type.name == "chromium":
                _touch_drag(page, fday)
                page.wait_for_timeout(400)
                expect(page.locator(ADD_OPEN)).to_have_count(0)

            # Populated day: the transaction opens Edit; the date header still adds.
            _add_planned_item(page, future.isoformat(), "25", kind="expense")
            _calendar_ready(page)
            page.wait_for_timeout(400)
            fday = _day(page, future.isoformat())
            line = fday.locator(".cal-day-tx-line.cal-tx-part, .cal-day-tx-line--expected").first
            expect(line).to_be_visible()
            line.tap()
            expect(page.locator("#txEditModal.modal-overlay--open, .modal-overlay--open .modal--expected-edit").first).to_be_visible()
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            if page.locator(".modal-overlay--open").count():
                page.locator(".modal-overlay--open .tx-edit-dismiss--close, .modal-overlay--open #txEditCancel").first.tap()
            expect(page.locator(".modal-overlay--open")).to_have_count(0)
            _assert_add_opens(page, _day(page, future.isoformat()).locator(".cal-daynum"), future.isoformat())

        # After changing months.
        nxt = (today.replace(day=28) + timedelta(days=10)).replace(day=10)
        show_month(page, nxt.strftime("%Y-%m"), nxt.isoformat())
        _calendar_ready(page)
        _tap_open_space(page, _day(page, nxt.isoformat()), nxt.isoformat())
        _assert_add_opens(page, _day(page, nxt.isoformat()).locator(".cal-daynum"), nxt.isoformat())

        # After a refresh.
        page.reload()
        _calendar_ready(page)
        shown = page.locator(".calendar--mobile .cal-cell:not(.cal-cell--out):not(.cal-cell--before-start)").first
        iso = shown.get_attribute("data-iso")
        _tap_open_space(page, _day(page, iso), iso)
        _assert_add_opens(page, _day(page, iso).locator(".cal-daynum"), iso)
        _assert_no_visible_plus(page)

        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.smoke_title("Desktop Forecast: no header Add, calendar unchanged")
def test_desktop_forecast_has_no_header_add(page):
    today = date.today()
    email = _register_checking("1000.00", today.replace(day=1).isoformat())
    page.set_viewport_size({"width": 1280, "height": 900})
    page.add_init_script("try { localStorage.setItem('bw_tour_seen_v1', '1'); } catch (_) {}")
    login(page, email, "SmokeOnly1!")
    expect(page.locator(f'.cal-cell[data-iso="{today.isoformat()}"]').first).to_be_visible()
    expect(page.locator(".calendar--mobile")).to_have_count(0)
    expect(page.locator("#topNavAddTx")).to_be_hidden()
    expect(page.locator("#calAddTxBtn")).to_be_visible()
