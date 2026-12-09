"""What If?: an existing scenario recalculates on every amount edit, on desktop and on a phone, with no new requests."""

from __future__ import annotations

import datetime as dt

import pytest
from playwright.sync_api import expect

from smoke_guard import SMOKE_ORIGIN
from support import login
from test_core_workflows import _register_checking

SNAP = """() => {
  const ch = typeof whatIfChartInstance !== "undefined" ? whatIfChartInstance : null;
  const scen = ch ? ch.data.datasets.find((d) => d.label === "With expense") : null;
  const stats = document.getElementById("whatIfStats");
  const takeaway = document.getElementById("whatIfTakeaway");
  const notice = document.getElementById("whatIfState");
  return {
    value: document.getElementById("whatIfAmount").value,
    cards: stats.hidden ? [] : [...stats.querySelectorAll(".reports-kpi__value")].map((x) => x.textContent),
    takeaway: takeaway.hidden ? "" : takeaway.textContent,
    line: scen ? scen.data[0] : null,
    aria: document.getElementById("whatIfChartCanvas").getAttribute("aria-label") || "",
    loading: !notice.hidden && /Loading/.test(notice.textContent),
  };
}"""


def _snap(page):
    return page.evaluate(SNAP)


def _expect_scenario(page, cents: int, why: str):
    left = 100000 - cents
    money = lambda c: ("\u2212$" if c < 0 else "$") + f"{abs(c) / 100:,.2f}"
    s = _snap(page)
    assert not s["loading"], (why, s)
    assert s["cards"] and s["cards"][1] == money(left), (why, s)
    assert s["takeaway"].startswith(f"A {money(cents)} expense on "), (why, s)
    assert f"would leave {money(left)} that day" in s["takeaway"], (why, s)
    assert s["line"] == left / 100, (why, s)
    assert f"with a {money(cents)} expense on" in s["aria"], (why, s)


def _expect_baseline_only(page, why: str):
    s = _snap(page)
    assert s["cards"] == [] and s["takeaway"] == "" and s["line"] is None, (why, s)
    assert s["aria"] == "Chart of your current forecast", (why, s)


def _caret(amt, start: int, end: int | None = None):
    amt.evaluate("(el, r) => el.setSelectionRange(r[0], r[1])", [start, start if end is None else end])


def _replace(page, amt, text: str):
    amt.select_text()
    page.keyboard.type(text)


def _run(page, phone: bool):
    email = _register_checking("1000.00", dt.date.today().isoformat())
    login(page, email, "SmokeOnly1!")
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto("/reports/")
    page.wait_for_function("() => typeof reportsActivateReport === 'function'")
    page.evaluate("() => reportsActivateReport('reportWhatIf')")
    page.wait_for_function("() => whatIfBaseline.status === 'ready' && !!whatIfChartInstance", timeout=30_000)
    # Other reports on the page finish their own loads first; only requests made after this point are counted.
    page.wait_for_load_state("networkidle")
    requests: list[str] = []
    page.on("request", lambda r: "calendar-month-daily" in r.url and requests.append(r.url))

    amt = page.locator("#whatIfAmount")
    amt.scroll_into_view_if_needed()
    if phone:
        amt.tap()
    else:
        amt.click()
    page.keyboard.type("200")
    _expect_scenario(page, 20000, "first amount")

    # Repeated changes, up and down, without Reset.
    for typed, cents in (("350", 35000), ("1000", 100000), ("250", 25000), ("5000", 500000), ("50", 5000)):
        _replace(page, amt, typed)
        _expect_scenario(page, cents, f"changed to {typed}")

    # Digit edits inside a comma-formatted amount.
    _replace(page, amt, "12500")
    expect(amt).to_have_value("12,500")
    _caret(amt, 2)
    page.keyboard.press("Backspace")
    expect(amt).to_have_value("1,500")
    _expect_scenario(page, 150000, "middle digit removed")
    _caret(amt, 2)
    page.keyboard.press("Backspace")
    expect(amt).to_have_value("500")
    _expect_scenario(page, 50000, "Backspace after a comma")
    _caret(amt, 0)
    page.keyboard.type("1")
    expect(amt).to_have_value("1,500")
    _caret(amt, 1)
    page.keyboard.type("7")
    expect(amt).to_have_value("17,500")
    _expect_scenario(page, 1750000, "inserted digit")
    _caret(amt, 3, 4)
    page.keyboard.type("9")
    expect(amt).to_have_value("17,900")
    _expect_scenario(page, 1790000, "replaced one digit")

    # Clearing shows the forecast alone at once; entering again brings the scenario straight back.
    amt.select_text()
    page.keyboard.press("Backspace")
    _expect_baseline_only(page, "cleared")
    page.keyboard.type("4")
    _expect_scenario(page, 400, "first digit again")
    page.keyboard.type("00")
    _expect_scenario(page, 40000, "re-entered")

    # Leaving the field and coming back.
    amt.evaluate("(el) => el.blur()")
    if phone:
        amt.tap()
    else:
        amt.click()
    _replace(page, amt, "640")
    _expect_scenario(page, 64000, "after leaving the field")

    # Rapid typing.
    amt.select_text()
    page.keyboard.type("987654.32", delay=0)
    expect(amt).to_have_value("987,654.32")
    _expect_scenario(page, 98765432, "rapid typing")

    # The out-of-range recovery link, then more amount changes.
    page.locator('#whatIfHorizon [data-whatif-range="30"]').click()
    page.locator("#whatIfDate").fill((dt.date.today() + dt.timedelta(days=45)).isoformat())
    page.locator("#whatIfDate").dispatch_event("change")
    page.locator('#whatIfHorizon [data-whatif-range="30"]').click()
    link = page.locator("[data-whatif-extend]")
    expect(link).to_be_visible()
    _expect_baseline_only(page, "date outside the range")
    link.click()
    for typed, cents in (("250", 25000), ("1500", 150000), ("75", 7500)):
        _replace(page, amt, typed)
        s = _snap(page)
        money = f"${cents / 100:,.2f}"
        assert s["takeaway"].startswith(f"A {money} expense on "), (typed, s)
        assert s["line"] == 1000.0, ("before the later payment date the line is unchanged", s)

    assert requests == [], f"amount and range changes requested the forecast again: {requests}"
    assert errors == [], errors


@pytest.mark.smoke_title("What If? recalculates every amount edit on desktop")
def test_what_if_amount_edits_desktop(page, guard):
    _run(page, phone=False)
    guard.assert_clean()


@pytest.mark.smoke_title("What If? recalculates every amount edit on a phone")
def test_what_if_amount_edits_phone(browser):
    ctx = browser.new_context(
        base_url=SMOKE_ORIGIN,
        viewport={"width": 390, "height": 664},
        screen={"width": 390, "height": 844},
        device_scale_factor=3,
        has_touch=True,
        is_mobile=True,
        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    )
    ctx.add_init_script("try { localStorage.setItem('bw_tour_seen_v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    try:
        _run(page, phone=True)
    finally:
        ctx.close()
