"""Failure-injection helpers for the calendar data-accuracy tests.

Everything here talks to the disposable smoke server only. Each account is new,
so tests can change it freely.
"""

from __future__ import annotations

import json
import re
import time
import uuid
import urllib.request
from collections import Counter
from datetime import date
from urllib.parse import parse_qs, urlparse

from smoke_guard import SMOKE_ORIGIN, assert_bot_email, latest_confirm_url

PASSWORD = "SmokeOnly1!"

MSG_CASH_FLOW = "Unable to load your cash flow. Please try again."
MSG_BALANCES = "Your projected balances could not be updated."
MSG_STALE = "Showing previously loaded information. Balances may be out of date."

_ENDPOINTS = {
    "transactions": re.compile(r"/api/families/\d+/transactions(\?|$)"),
    "expected": re.compile(r"/api/families/\d+/expected-calendar(\?|$)"),
    "daily": re.compile(r"/api/families/\d+/calendar-month-daily(\?|$)"),
}


def api(method, path, token=None, body=None):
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


def month_str(day: date) -> str:
    return day.strftime("%Y-%m")


def create_account(*, starting_balance="1000.00", expense_amount="200.00", expense_day=20):
    """A fresh account: checking on the 1st of this month, optional $200 expense."""
    today = date.today()
    start = today.replace(day=1)
    email = f"bw-smoke-fail{uuid.uuid4().hex[:10]}@example.com"
    assert_bot_email(email)
    api(
        "POST",
        "/api/auth/verification/start",
        body={"email": email, "password": PASSWORD, "first_name": "Fail", "last_name": "Bot"},
    )
    confirm_url = ""
    deadline = time.time() + 8
    while time.time() < deadline:
        confirm_url = latest_confirm_url(email)
        if confirm_url:
            break
        time.sleep(0.2)
    assert confirm_url, "confirmation link was not captured"
    verify = str(parse_qs(urlparse(confirm_url).query).get("verify", [""])[0] or "").strip()
    verified = api("POST", "/api/auth/verify-email", body={"token": verify})
    access = str((verified or {}).get("access_token") or "").strip()
    complete = api("POST", "/api/auth/onboarding/complete", token=access, body={})
    token = str((complete or {}).get("access_token") or access).strip()
    family_id = int(api("GET", "/api/families", token=token)[0]["id"])
    api(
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
    expense_iso = start.replace(day=expense_day).isoformat()
    tx_id = None
    if expense_amount:
        categories = api("GET", f"/api/families/{family_id}/categories", token=token)
        other = next(int(c["id"]) for c in categories if c.get("name") in ("Other Expense", "Other"))
        created = api(
            "POST",
            f"/api/families/{family_id}/transactions",
            token=token,
            body={
                "date": expense_iso,
                "kind": "expense",
                "amount": expense_amount,
                "description": "Failure test expense",
                "category_id": other,
            },
        )
        tx_id = (created or {}).get("id")
    return {
        "email": email,
        "token": token,
        "family_id": family_id,
        "month": month_str(start),
        "start_iso": start.isoformat(),
        "expense_iso": expense_iso,
        "before_expense_iso": start.replace(day=expense_day - 1).isoformat(),
        "tx_id": tx_id,
        "today_iso": today.isoformat(),
    }


class Faults:
    """Make chosen API reads return a plain 500, and count what was blocked."""

    def __init__(self, page):
        self.failing: set[str] = set()
        self.blocked = Counter()
        self.seen = Counter()
        page.route(re.compile(r".*/api/families/\d+/(transactions|expected-calendar|calendar-month-daily)\b.*"), self._handle)

    def _kind(self, url):
        for name, pattern in _ENDPOINTS.items():
            if pattern.search(url):
                return name
        return None

    def _handle(self, route):
        request = route.request
        kind = self._kind(request.url)
        if request.method != "GET" or kind is None:
            route.continue_()
            return
        self.seen[kind] += 1
        if kind in self.failing:
            self.blocked[kind] += 1
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"detail": "Internal Server Error: Traceback (most recent call last) boom"}),
            )
            return
        route.continue_()

    def fail(self, *kinds):
        self.failing.update(kinds)

    def heal(self, *kinds):
        if kinds:
            self.failing.difference_update(kinds)
        else:
            self.failing.clear()


def snapshot(page, iso=None):
    """What a user can see about the month right now."""
    return page.evaluate(
        """(iso) => {
          const txt = (el) => (el ? el.innerText.replace(/\\s+/g, ' ').trim() : '');
          const vis = (el) => !!(el && el.offsetParent !== null && getComputedStyle(el).display !== 'none');
          const cell = iso ? document.querySelector(`.cal-cell[data-iso="${iso}"]`) : null;
          const errs = [...document.querySelectorAll('#calendarErr, #txErr, #bwForecastStatusRibbon, #bwCalendarDataBanner')]
            .filter(vis).map((el) => txt(el)).filter(Boolean);
          return {
            summaryStatus: typeof monthSummaryStatus === 'string' ? monthSummaryStatus : null,
            totals: txt(document.getElementById('totals')),
            balance: cell ? txt(cell.querySelector('.cal-balance')) : null,
            txLines: cell ? [...cell.querySelectorAll('.cal-tx-part, .cal-day-tx-line')].map(txt) : [],
            errors: errs,
            cashHealth: txt(document.getElementById('sidebarLowBalanceBanner')),
            chartErr: vis(document.getElementById('cffChartErr')) ? txt(document.getElementById('cffChartErr')) : '',
            chartEnding: txt(document.getElementById('cffMetricEnding')),
          };
        }""",
        iso,
    )


def parse_money(text):
    if text is None:
        return None
    match = re.search(r"-?\$?\s*(-?[\d,]+(?:\.\d+)?)", text.replace("−", "-"))
    if not match:
        return None
    value = float(match.group(1).replace(",", ""))
    return -abs(value) if "-" in text.split("$")[0] or text.strip().startswith("-") else value
