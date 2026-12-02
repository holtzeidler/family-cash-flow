"""Phase 2 (browser scaling) and Phase 4 (fault injection / recovery) audit runner.

LOCAL ONLY. Starts its own disposable API via e2e/run_smoke_server.py on
127.0.0.1:8765 with a fresh SQLite file under e2e/.smoke-run, seeds
bw-smoke-*@example.com bot accounts, and drives headless Chromium against it.
It has no option to target staging or production, never reads backend/.env,
and refuses to run if the server it talks to is not the smoke database.

Not collected by pytest (no test_ prefix, outside e2e/tests). See e2e/audit/README.md.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

E2E_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(E2E_DIR))

from smoke_guard import SMOKE_ORIGIN, SMOKE_PORT, smoke_db_path, smoke_run_dir  # noqa: E402

LOCAL_HOSTS = ("http://127.0.0.1:",)
RESULTS_DIR = smoke_run_dir() / "audit"
RESULTS_PATH = RESULTS_DIR / "audit_results.json"
PARTIAL_PATH = RESULTS_DIR / "audit_phase4_partial.json"


def chrome_executable() -> str | None:
    """Prefer a system Chrome when present; otherwise let Playwright use its own Chromium."""
    return shutil.which("google-chrome-stable") or shutil.which("google-chrome")


def assert_local_smoke_target() -> None:
    """Refuse anything that is not the loopback smoke server (never staging or production)."""
    if not SMOKE_ORIGIN.startswith(LOCAL_HOSTS) or SMOKE_PORT != 8765:
        raise SystemExit("Audit refused to start: target is not the local smoke server.")


def assert_smoke_database_in_use() -> None:
    """Confirm the running API is the disposable SQLite smoke instance with no billing or email."""
    status, cfg = http_json("GET", "/api/debug/public-config")
    if status != 200 or not isinstance(cfg, dict):
        raise SystemExit("Audit refused to continue: could not read /api/debug/public-config from the smoke server.")
    problems = []
    if cfg.get("env") == "production":
        problems.append("ENV is production")
    if cfg.get("database_host_kind") != "sqlite" or cfg.get("database_name") != "balancewhiz-smoke.db":
        problems.append("database is not the smoke SQLite file")
    if cfg.get("stripe_mode") != "none" or cfg.get("stripe_billing_configured"):
        problems.append("Stripe is configured")
    if cfg.get("contact_form_delivery") != "none":
        problems.append("email delivery is configured")
    if problems:
        raise SystemExit("Audit refused to continue: " + "; ".join(problems) + ".")


FORBIDDEN_ERROR_PATTERNS = [
    (r"\bRender\b", "Render"),
    (r"\bNeon\b", "Neon"),
    (r"staging API", "staging API"),
    (r"API_BASE", "API_BASE"),
    (r"SameSite", "SameSite"),
    (r"/api/[a-z]", "/api/ path"),
    (r"GitHub Pages", "GitHub Pages"),
    (r"Traceback \(most recent", "Python traceback"),
    (r"at https?://[^\s]+:\d+:\d+", "JS stack frame"),
    (r"\bTypeError\b|\bReferenceError\b", "JS exception name"),
]


def http_json(method: str, path: str, token: str | None = None, body: dict | None = None, timeout: int = 30):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(SMOKE_ORIGIN + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def start_smoke_server() -> tuple[subprocess.Popen, Any]:
    run_dir = smoke_run_dir()
    run_dir.mkdir(parents=True, exist_ok=True)
    log_fh = open(run_dir / "audit-server.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(E2E_DIR / "run_smoke_server.py")],
        cwd=str(E2E_DIR),
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 60
    last_err = "not ready"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Smoke server exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(SMOKE_ORIGIN + "/api/health", timeout=2) as r:
                if r.status == 200:
                    last_err = ""
                    break
        except Exception as exc:
            last_err = str(exc)
            time.sleep(0.3)
    if last_err:
        proc.terminate()
        raise RuntimeError(f"Smoke server failed to start: {last_err}")

    seed = subprocess.run(
        [sys.executable, str(E2E_DIR / "seed_smoke.py")],
        cwd=str(E2E_DIR),
        capture_output=True,
        text=True,
    )
    if seed.returncode != 0:
        proc.terminate()
        raise RuntimeError(f"seed_smoke.py failed: {seed.stderr or seed.stdout}")
    return proc, log_fh


def stop_smoke_server(proc: subprocess.Popen | None, log_fh: Any) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if log_fh is not None:
        log_fh.close()


def create_scale_account(num_txns: int = 2200) -> dict[str, Any]:
    """Create a second disposable smoke account seeded with ~2,200 synthetic transactions."""
    from seed_smoke import PASSWORD, _register  # type: ignore

    email = "bw-smoke-scale@example.com"
    token = _register(email)
    _, families = http_json("GET", "/api/families", token=token)
    family_id = int(families[0]["id"])
    _, acct = http_json(
        "POST",
        f"/api/families/{family_id}/accounts",
        token=token,
        body={
            "name": "Scale Checking",
            "type": "checking",
            "starting_balance": "12500.00",
            "starting_balance_date": "2024-01-01",
        },
    )
    account_id = int(acct["id"])
    # Seed default categories
    http_json("POST", f"/api/families/{family_id}/categories/seed-defaults", token=token)
    _, cats = http_json("GET", f"/api/families/{family_id}/categories", token=token)
    cat_ids = [int(c["id"]) for c in (cats or []) if c.get("id")]
    if not cat_ids:
        raise RuntimeError("No categories seeded for scale account")

    # Add 10 recurring expected transactions
    recurring_specs = [
        ("Biweekly Paycheck", "income", "3200.00", "biweekly", "2024-01-05", False),
        ("Mortgage Payment", "expense", "2150.00", "monthly", "2024-01-01", False),
        ("Electric Utility", "expense", "185.00", "monthly", "2024-01-12", True),
        ("Internet Fiber", "expense", "85.00", "monthly", "2024-01-15", False),
        ("Auto Insurance", "expense", "160.00", "monthly", "2024-01-18", False),
        ("Phone Plan", "expense", "95.00", "monthly", "2024-01-20", False),
        ("Streaming Bundle", "expense", "45.00", "monthly", "2024-01-22", False),
        ("Childcare", "expense", "750.00", "twice_monthly", "2024-01-01", False),
        ("Water Bill", "expense", "90.00", "quarterly", "2024-01-10", True),
        ("Annual Property Tax", "expense", "1800.00", "yearly", "2024-06-15", False),
    ]
    for idx, (desc, kind, amt, rec, start_iso, var) in enumerate(recurring_specs):
        body: dict[str, Any] = {
            "account_id": account_id,
            "start_date": start_iso,
            "recurrence": rec,
            "description": desc,
            "kind": kind,
            "amount": amt,
            "variable": var,
            "category_id": cat_ids[idx % len(cat_ids)],
        }
        if rec == "twice_monthly":
            body["second_day_of_month"] = 15
        http_json("POST", f"/api/families/{family_id}/expected-transactions", token=token, body=body)

    # Bulk-insert synthetic actual transactions directly into disposable SQLite
    db_file = smoke_db_path()
    conn = sqlite3.connect(str(db_file))
    try:
        cols_info = conn.execute("PRAGMA table_info(transactions)").fetchall()
        col_names = {c[1] for c in cols_info}
        start_d = date(2024, 1, 2)
        total_days = 1100  # ~3 years covering 2024..2027
        rows = []
        merchants = [
            "Whole Foods Market",
            "Target Store",
            "Shell Gas Station",
            "Trader Joes",
            "Coffee Roasters",
            "Amazon Marketplace",
            "Neighborhood Pharmacy",
            "City Hardware",
            "Local Bakery",
            "Side Consulting",
        ]
        # Make category 0 ("heavy category") receive ~45% of expenses for drilldown stress
        for i in range(num_txns):
            d = start_d + timedelta(days=(i * total_days) // num_txns)
            is_income = (i % 14 == 0)
            kind = "income" if is_income else "expense"
            amt = round(150.0 + (i % 20) * 25.0, 2) if is_income else round(8.5 + (i % 65) * 4.25, 2)
            # 120 uncategorized transactions (recent + future) to test uncategorized render scaling
            if i >= num_txns - 120:
                cid = None
                desc = f"Uncategorized Charge #{i}"
            elif not is_income and i % 2 == 0:
                cid = cat_ids[0]
                desc = f"{merchants[0]} #{i}"
            else:
                cid = cat_ids[(i % (len(cat_ids) - 1)) + 1] if len(cat_ids) > 1 else cat_ids[0]
                desc = f"{merchants[i % len(merchants)]} #{i}"
            notes = f"Synthetic audit memo {i}" if i % 3 == 0 else None
            row_map = {
                "family_id": family_id,
                "date": d.isoformat(),
                "description": desc,
                "notes": notes,
                "kind": kind,
                "amount": f"{amt:.2f}",
                "reimbursable": 0,
                "category_id": cid,
                "fg_color": None,
                "bg_color": None,
            }
            use_cols = [c for c in row_map.keys() if c in col_names]
            rows.append(tuple(row_map[c] for c in use_cols))

        placeholders = ",".join("?" for _ in use_cols)
        col_sql = ",".join(use_cols)
        conn.executemany(f"INSERT INTO transactions ({col_sql}) VALUES ({placeholders})", rows)
        conn.commit()
        count_check = conn.execute("SELECT COUNT(*) FROM transactions WHERE family_id = ?", (family_id,)).fetchone()[0]
    finally:
        conn.close()

    return {
        "email": email,
        "password": PASSWORD,
        "token": token,
        "family_id": family_id,
        "account_id": account_id,
        "tx_count": count_check,
        "category_count": len(cat_ids),
        "primary_category_id": cat_ids[0],
    }


def query_db(sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(str(smoke_db_path()))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


class TelemetryCollector:
    def __init__(self, page):
        self.page = page
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self._req_start: dict[int, float] = {}
        page.on("console", self._on_console)
        page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        page.on("request", self._on_request)
        page.on("response", self._on_response)

    def _on_console(self, msg):
        if msg.type == "error":
            text = msg.text or ""
            if "favicon" not in text.lower():
                self.console_errors.append(text)

    def _on_request(self, req):
        self._req_start[id(req)] = time.perf_counter()

    def _on_response(self, resp):
        req = resp.request
        t0 = self._req_start.pop(id(req), time.perf_counter())
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        size = 0
        try:
            cl = resp.header_value("content-length")
            if cl and cl.isdigit():
                size = int(cl)
            else:
                size = len(resp.body())
        except Exception:
            size = 0
        url = resp.url
        path = url.replace(SMOKE_ORIGIN, "") if url.startswith(SMOKE_ORIGIN) else url
        self.requests.append(
            {
                "method": req.method,
                "path": path,
                "is_api": "/api/" in path or path.startswith("/create-") or path.startswith("/switch-") or path.startswith("/schedule-") or path.startswith("/resume-") or path.startswith("/preview-"),
                "status": resp.status,
                "bytes": size,
                "ms": dt_ms,
                "ts": round(time.perf_counter(), 3),
            }
        )

    def reset_requests(self):
        self.requests.clear()


def install_lcp_observer(page):
    page.add_init_script(
        """() => {
          window.__auditLcpMs = null;
          try {
            new PerformanceObserver((list) => {
              const entries = list.getEntries();
              if (entries.length) {
                window.__auditLcpMs = Math.round(entries[entries.length - 1].startTime);
              }
            }).observe({ type: 'largest-contentful-paint', buffered: true });
          } catch (_) {}
        }"""
    )


def login_page(page, email: str, password: str, keep_logged_in: bool = False):
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
    page.locator("#email").fill(email)
    page.locator("#password").fill(password)
    if keep_logged_in:
        cb = page.locator("#keepMeLoggedIn")
        if cb.count() and not cb.is_checked():
            cb.check()
    page.locator("#loginBtn").click()
    page.wait_for_url(re.compile(r"/calendar"), timeout=25_000)
    page.wait_for_selector(".cal-cell .cal-balance", timeout=25_000)
    page.wait_for_timeout(1200)


def wait_calendar_idle(page, timeout_ms: int = 15_000):
    page.wait_for_function(
        """() => {
          const p = document.getElementById('calendarPanel');
          const cffLoad = document.getElementById('cffChartLoading');
          const gridReady = !!document.querySelector('.cal-cell .cal-balance');
          return gridReady && (!p || !p.classList.contains('calendar-panel--loading')) && (!cffLoad || cffLoad.hidden);
        }""",
        timeout=timeout_ms,
    )


def measure_calendar_load(browser, creds: dict[str, Any], viewport: dict[str, int], collapsed_chart: bool, label: str) -> dict[str, Any]:
    ctx = browser.new_context(viewport=viewport)
    page = ctx.new_page()
    # Pre-authenticate via API token in sessionStorage to isolate /calendar initial load waterfall
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
    page.evaluate(
        """([tok, collapsed]) => {
          sessionStorage.setItem('bw_api_access_token', tok);
          localStorage.setItem('bw_tour_seen', '1');
          if (collapsed) localStorage.setItem('familyCashFlow_cffChartCollapsed', '1');
          else localStorage.removeItem('familyCashFlow_cffChartCollapsed');
        }""",
        [creds["token"], collapsed_chart],
    )
    install_lcp_observer(page)
    tel = TelemetryCollector(page)

    t0 = time.perf_counter()
    page.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
    wait_calendar_idle(page, timeout_ms=25_000)
    interactive_ms = round((time.perf_counter() - t0) * 1000, 1)
    # Wait an extra 2.5s so secondary loads (projection, 18-month upcoming, mobile prefetch) complete
    page.wait_for_timeout(2500)
    settled_ms = round((time.perf_counter() - t0) * 1000, 1)

    metrics = page.evaluate(
        """() => {
          const nav = performance.getEntriesByType('navigation')[0];
          const calTrace = Array.isArray(window.__bwCalendarTrace) ? window.__bwCalendarTrace : [];
          const apiTrace = Array.isArray(window.__bwApiTrace) ? window.__bwApiTrace : [];
          const renderCalls = calTrace.filter(e => e.event === 'renderCalendar').length;
          const renderDone = calTrace.filter(e => e.event === 'renderCalendar-done').length;
          const chartInstances = window.Chart && window.Chart.instances ? Object.keys(window.Chart.instances).length : 0;
          const cffCollapsed = document.getElementById('cffChartCollapseBtn')?.getAttribute('aria-expanded') === 'false';
          const cffEnding = document.getElementById('cffMetricEnding')?.textContent?.trim() || '';
          return {
            domContentLoadedMs: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
            loadEventMs: nav ? Math.round(nav.loadEventEnd) : null,
            lcpMs: window.__auditLcpMs,
            renderCalendarCalls: renderCalls,
            renderCalendarDone: renderDone,
            apiTraceLen: apiTrace.length,
            calTraceLen: calTrace.length,
            chartInstances,
            cffCollapsed,
            cffEnding,
          };
        }"""
    )

    api_reqs = [r for r in tel.requests if r["is_api"]]
    total_bytes = sum(r["bytes"] for r in tel.requests)
    api_bytes = sum(r["bytes"] for r in api_reqs)
    projection_hits = [r for r in api_reqs if "/projection" in r["path"]]
    upcoming_tx_hits = [r for r in api_reqs if "/transactions?" in r["path"]]
    daily_hits = [r for r in api_reqs if "/calendar-month-daily" in r["path"]]
    expected_hits = [r for r in api_reqs if "/expected-calendar" in r["path"]]

    result = {
        "label": label,
        "viewport": viewport,
        "collapsed_chart": collapsed_chart,
        "interactive_ms": interactive_ms,
        "settled_ms": settled_ms,
        "total_requests": len(tel.requests),
        "api_requests": len(api_reqs),
        "total_bytes": total_bytes,
        "api_bytes": api_bytes,
        "projection_calls": len(projection_hits),
        "transactions_list_calls": len(upcoming_tx_hits),
        "transactions_list_bytes": sum(r["bytes"] for r in upcoming_tx_hits),
        "calendar_month_daily_calls": len(daily_hits),
        "expected_calendar_calls": len(expected_hits),
        "metrics": metrics,
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()
    return result


def run_phase2(browser, minimal_creds: dict[str, Any], scale_creds: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"calendar_loads": [], "chart_switches": {}, "tx_search": {}, "reports": {}, "memory_20_cycles": {}}

    # 1. Initial /calendar load waterfall: minimal vs scale, expanded vs collapsed, desktop vs mobile
    for name, creds in [("minimal", minimal_creds), ("scale_2200", scale_creds)]:
        out["calendar_loads"].append(
            measure_calendar_load(browser, creds, {"width": 1280, "height": 800}, False, f"{name}_desktop_expanded")
        )
        out["calendar_loads"].append(
            measure_calendar_load(browser, creds, {"width": 1280, "height": 800}, True, f"{name}_desktop_collapsed")
        )
        out["calendar_loads"].append(
            measure_calendar_load(browser, creds, {"width": 390, "height": 844}, False, f"{name}_mobile_expanded")
        )

    # 2. Chart period switches + Forecast -> Transactions -> Forecast cache wipe (minimal & scale)
    for name, creds in [("minimal", minimal_creds), ("scale_2200", scale_creds)]:
        ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
        page.evaluate(
            """(tok) => {
              sessionStorage.setItem('bw_api_access_token', tok);
              localStorage.setItem('bw_tour_seen', '1');
              localStorage.removeItem('familyCashFlow_cffChartCollapsed');
            }""",
            creds["token"],
        )
        tel = TelemetryCollector(page)
        page.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
        wait_calendar_idle(page, timeout_ms=25_000)
        page.wait_for_timeout(1500)

        steps = []
        for rng in ["90d", "6m", "1y", "30d"]:
            tel.reset_requests()
            t0 = time.perf_counter()
            page.locator(f'.cff-chart__range[data-cff-range="{rng}"]').click()
            page.wait_for_function(
                """(want) => {
                  const btn = document.querySelector(`.cff-chart__range[data-cff-range="${want}"]`);
                  const loading = document.getElementById('cffChartLoading');
                  return btn && btn.classList.contains('is-active') && (!loading || loading.hidden);
                }""",
                arg=rng,
                timeout=20_000,
            )
            dt = round((time.perf_counter() - t0) * 1000, 1)
            page.wait_for_timeout(200)
            api_reqs = [r for r in tel.requests if r["is_api"]]
            steps.append(
                {
                    "range": rng,
                    "ms": dt,
                    "api_calls": len(api_reqs),
                    "daily_calls": sum(1 for r in api_reqs if "/calendar-month-daily" in r["path"]),
                    "ending_text": page.locator("#cffMetricEnding").text_content().strip(),
                }
            )

        # Now click 1y (should be cached -> 0 calls), then switch Transactions -> Forecast -> click 1y again!
        tel.reset_requests()
        t0 = time.perf_counter()
        page.locator('.cff-chart__range[data-cff-range="1y"]').click()
        page.wait_for_function("() => document.getElementById('cffChartLoading')?.hidden", timeout=10_000)
        cached_1y_ms = round((time.perf_counter() - t0) * 1000, 1)
        cached_1y_calls = sum(1 for r in tel.requests if r["is_api"])

        # Switch Forecast -> Transactions -> Forecast
        page.locator("#navTransactionView").click()
        page.wait_for_timeout(1200)
        tel.reset_requests()
        t0 = time.perf_counter()
        page.locator("#navCalendarView").click()
        page.wait_for_function("() => document.getElementById('cffChartLoading')?.hidden", timeout=15_000)
        page.wait_for_timeout(500)
        return_forecast_ms = round((time.perf_counter() - t0) * 1000, 1)
        return_forecast_calls = [r["path"] for r in tel.requests if r["is_api"]]
        # Check if cffPeriodResultCache was wiped by checking 30d/1y redraw
        cache_size_after_tab = page.evaluate(
            "() => typeof cffPeriodResultCache !== 'undefined' ? cffPeriodResultCache.size : null"
        )

        out["chart_switches"][name] = {
            "steps": steps,
            "cached_1y_before_tab_switch": {"ms": cached_1y_ms, "api_calls": cached_1y_calls},
            "after_transactions_return": {
                "ms": return_forecast_ms,
                "api_calls": len(return_forecast_calls),
                "cache_size_after_return": cache_size_after_tab,
            },
            "console_errors": tel.console_errors,
            "page_errors": tel.page_errors,
        }

        # 3. /transactions search typing latency
        page.locator("#navTransactionView").click()
        page.wait_for_function("() => !document.getElementById('txListMain')?.textContent?.includes('Loading')", timeout=20_000)
        page.wait_for_timeout(800)
        tx_dom_initial = page.evaluate(
            """() => ({
              ledgerRows: document.querySelectorAll('#txListMain .tx-row, #txListMain .tm-row, #txListMain > div').length,
              uncatRows: document.querySelectorAll('#uncatTxList .uncat-item').length,
              uncatSelectOptions: document.querySelectorAll('#uncatTxList option').length,
              hasLoadMore: !document.getElementById('tmLoadMoreWrap')?.hidden,
            })"""
        )
        keystroke_latencies = []
        search_input = page.locator("#tmSearch")
        search_input.click()
        for ch in "Whole ":
            lat = page.evaluate(
                """(ch) => new Promise(resolve => {
                  const el = document.getElementById('tmSearch');
                  const t0 = performance.now();
                  el.value += ch;
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  requestAnimationFrame(() => requestAnimationFrame(() => resolve(Math.round((performance.now() - t0) * 10) / 10)));
                })""",
                ch,
            )
            keystroke_latencies.append(lat)
        page.wait_for_timeout(600)
        out["tx_search"][name] = {
            "initial_dom": tx_dom_initial,
            "keystroke_ms": keystroke_latencies,
            "avg_keystroke_ms": round(sum(keystroke_latencies) / len(keystroke_latencies), 1),
            "max_keystroke_ms": max(keystroke_latencies),
        }

        # 4. /reports load + multi-year custom range + Grouped/Stacked toggle + category drilldown
        tel.reset_requests()
        t0 = time.perf_counter()
        page.locator("#navReportsView").click()
        page.wait_for_timeout(2500)
        reports_init_ms = round((time.perf_counter() - t0) * 1000, 1)
        reports_init_api = [r for r in tel.requests if r["is_api"]]

        # Switch to Transaction Breakdown sub-report, then Custom 3-year range (2024-01-01 to 2026-12-31)
        page.locator('#reportsLeftNav button:has-text("Transaction Breakdown")').click()
        page.wait_for_selector('#reportTxnBreakdown .reports-horizon__btn[data-report-days="custom"]', state="visible", timeout=10_000)
        page.wait_for_timeout(800)
        tel.reset_requests()
        t0 = time.perf_counter()
        page.locator('#reportTxnBreakdown .reports-horizon__btn[data-report-days="custom"]').click()
        page.evaluate(
            """() => {
              const s = document.getElementById('tbChartStart');
              const e = document.getElementById('tbChartEnd');
              s.value = '2024-01-01';
              s.dispatchEvent(new Event('change', { bubbles: true }));
              e.value = '2026-12-31';
              e.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        # Wait until breakdown table has rows or network quiets
        page.wait_for_timeout(4500)
        tb_3y_ms = round((time.perf_counter() - t0) * 1000, 1)
        tb_3y_api = [r for r in tel.requests if r["is_api"]]
        tb_expected_calls = sum(1 for r in tb_3y_api if "/expected-calendar" in r["path"])
        tb_tx_bytes = sum(r["bytes"] for r in tb_3y_api if "/transactions?" in r["path"])

        # Drill down into top group -> top category in Transaction Breakdown
        drill_info: dict[str, Any] = {"drilled": False}
        first_row = page.locator("#txnBreakdownTableBody tr").first
        if first_row.count() > 0:
            t_drill0 = time.perf_counter()
            first_row.click()
            page.wait_for_timeout(500)
            # If clicking group opened categories, click first category to open individual txns
            if page.locator("#txnBreakdownTxPanel").is_hidden():
                cat_row = page.locator("#txnBreakdownTableBody tr").first
                if cat_row.count() > 0:
                    t_drill0 = time.perf_counter()
                    cat_row.click()
                    page.wait_for_timeout(500)
            drill_ms = round((time.perf_counter() - t_drill0) * 1000, 1)
            tx_tr_count = page.locator("#txnBreakdownTxBody tr").count()
            drill_info = {
                "drilled": True,
                "tx_panel_visible": page.locator("#txnBreakdownTxPanel").is_visible(),
                "rendered_tr_count": tx_tr_count,
                "drill_wall_ms": drill_ms,
            }

        # Switch to Income vs Expense sub-report, then toggle Grouped vs Stacked to verify redundant API refetch
        page.locator('#reportsLeftNav button:has-text("Income vs Expense")').click()
        page.wait_for_selector("#incomeExpenseGroupedBtn", state="visible", timeout=10_000)
        page.wait_for_timeout(800)
        tel.reset_requests()
        page.locator("#incomeExpenseGroupedBtn").click()
        page.wait_for_timeout(1200)
        ie_toggle_api_calls = sum(1 for r in tel.requests if r["is_api"])

        out["reports"][name] = {
            "initial_tab_switch_ms": reports_init_ms,
            "initial_api_calls": len(reports_init_api),
            "custom_3y_ms": tb_3y_ms,
            "custom_3y_api_calls": len(tb_3y_api),
            "custom_3y_expected_calendar_calls": tb_expected_calls,
            "custom_3y_transactions_bytes": tb_tx_bytes,
            "category_drilldown": drill_info,
            "grouped_toggle_redundant_api_calls": ie_toggle_api_calls,
            "console_errors": list(tel.console_errors),
            "page_errors": list(tel.page_errors),
        }

        # 5. 20-cycle navigation/chart memory growth (run on scale_2200)
        if name == "scale_2200":
            cdp = ctx.new_cdp_session(page)
            cdp.send("Performance.enable")

            def snap():
                m = {x["name"]: x["value"] for x in cdp.send("Performance.getMetrics")["metrics"]}
                js = page.evaluate(
                    """() => ({
                      apiTraceLen: (window.__bwApiTrace || []).length,
                      calTraceLen: (window.__bwCalendarTrace || []).length,
                      chartInstances: window.Chart && window.Chart.instances ? Object.keys(window.Chart.instances).length : 0,
                      domNodes: document.getElementsByTagName('*').length,
                    })"""
                )
                js["jsHeapUsedMB"] = round(m.get("JSHeapUsedSize", 0) / (1024 * 1024), 2)
                js["jsHeapTotalMB"] = round(m.get("JSHeapTotalSize", 0) / (1024 * 1024), 2)
                return js

            before = snap()
            for cyc in range(20):
                page.locator("#navCalendarView").click()
                page.wait_for_timeout(120)
                rng = "90d" if cyc % 2 == 0 else "30d"
                page.locator(f'.cff-chart__range[data-cff-range="{rng}"]').click()
                page.wait_for_timeout(150)
                page.locator("#navTransactionView").click()
                page.wait_for_timeout(120)
                page.locator("#navReportsView").click()
                page.wait_for_timeout(150)
            page.wait_for_timeout(800)
            after = snap()
            out["memory_20_cycles"] = {
                "before": before,
                "after": after,
                "delta": {
                    "apiTraceLen": after["apiTraceLen"] - before["apiTraceLen"],
                    "calTraceLen": after["calTraceLen"] - before["calTraceLen"],
                    "domNodes": after["domNodes"] - before["domNodes"],
                    "jsHeapUsedMB": round(after["jsHeapUsedMB"] - before["jsHeapUsedMB"], 2),
                },
            }

        ctx.close()
    return out


def scan_forbidden(text: str) -> list[str]:
    found = []
    for pat, label in FORBIDDEN_ERROR_PATTERNS:
        if re.search(pat, text or ""):
            found.append(label)
    return found


def make_authed_page(browser, token: str, url: str = "/calendar/"):
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
    page.evaluate(
        """(tok) => {
          sessionStorage.setItem('bw_api_access_token', tok);
          localStorage.setItem('bw_tour_seen', '1');
        }""",
        token,
    )
    tel = TelemetryCollector(page)
    if url:
        page.goto(f"{SMOKE_ORIGIN}{url}", wait_until="load")
    return ctx, page, tel


def open_day_add_modal(page, iso: str):
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_selector(f'.cal-cell[data-iso="{iso}"] .cal-balance', timeout=15_000)
    page.wait_for_timeout(300)
    for _ in range(3):
        page.locator(f'.cal-cell[data-iso="{iso}"]').evaluate("el => el.click()")
        try:
            page.wait_for_selector("#txAddModal.modal-overlay--open", timeout=4_000)
            return
        except Exception:
            page.wait_for_timeout(400)
    page.wait_for_selector("#txAddModal.modal-overlay--open", timeout=10_000)


def select_first_tx_add_category(page):
    chip = page.locator("#txAddQuickChips .tx-quick-chip").first
    if chip.count() > 0 and chip.is_visible():
        chip.click()
        return
    page.evaluate(
        """() => {
          const cat = (typeof state !== 'undefined' && Array.isArray(state.categories) && state.categories[0]) ? state.categories[0] : null;
          if (cat && typeof setCategoryFieldValue === 'function') {
            setCategoryFieldValue('txAddCategoryId', cat.id);
          }
        }"""
    )


def run_phase4(browser, active_creds: dict[str, Any]) -> dict[str, Any]:
    results: dict[str, Any] = {}
    fid = active_creds["family_id"]
    tok = active_creds["token"]

    # ------------------------------------------------------------------
    # TEST 4.1: Financial data accuracy when /transactions or /expected-calendar returns 500
    #           while /calendar-month-daily succeeds (and vice versa!)
    # ------------------------------------------------------------------
    t41: dict[str, Any] = {}
    for scenario in ["tx_500", "expected_500", "both_tx_and_expected_500", "daily_500"]:
        ctx, page, tel = make_authed_page(browser, tok, url="")

        def make_handler(sc):
            def handler(route):
                u = route.request.url
                if sc in ("tx_500", "both_tx_and_expected_500") and f"/api/families/{fid}/transactions" in u and route.request.method == "GET":
                    route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated DB failure"}')
                    return
                if sc in ("expected_500", "both_tx_and_expected_500") and f"/api/families/{fid}/expected-calendar" in u:
                    route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated expected failure"}')
                    return
                if sc == "daily_500" and f"/api/families/{fid}/calendar-month-daily" in u:
                    route.fulfill(status=500, content_type="application/json", body='{"detail":"Simulated daily failure"}')
                    return
                route.continue_()
            return handler

        page.route("**/api/**", make_handler(scenario))
        page.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
        # Navigate to 2026-09 (the seeded month with $1,000 balance and $200 expense)
        page.wait_for_selector("#monthInput", timeout=15_000)
        page.wait_for_timeout(1500)
        page.locator("#monthInput").evaluate(
            "(el) => { el.value = '2026-09'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
        )
        page.wait_for_timeout(2500)

        snap = page.evaluate(
            """() => {
              const txt = (id) => document.getElementById(id)?.textContent?.trim() || '';
              const vis = (id) => {
                const el = document.getElementById(id);
                if (!el) return false;
                const st = getComputedStyle(el);
                return !el.hidden && st.display !== 'none' && st.visibility !== 'hidden';
              };
              const sep10 = document.querySelector('.cal-cell[data-iso="2026-09-10"]');
              return {
                calPanelLoading: document.getElementById('calendarPanel')?.classList.contains('calendar-panel--loading'),
                monthSummaryStatusJs: typeof monthSummaryStatus !== 'undefined' ? monthSummaryStatus : null,
                sidebarText: (document.querySelector('.sidebar')?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 500),
                totalsText: Array.from(document.querySelectorAll('#totalIncome, #totalExpense, #totalNet, #sidebarMonthIncome, #sidebarMonthExpense, #sidebarMonthNet, [id*="Total"], [id*="Summary"]')).map(el => el.id + '=' + (el.textContent || '').trim()).filter(s => !s.endsWith('=')).join(' | '),
                calErrVisible: vis('calErr') || vis('txErr') || vis('familiesErr'),
                calErrText: [txt('calErr'), txt('txErr'), txt('familiesErr')].filter(Boolean).join(' | '),
                sep10Balance: sep10?.querySelector('.cal-balance')?.textContent?.trim() || '',
                sep10Txns: sep10?.querySelector('.cal-day-txns')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                needsReviewText: document.getElementById('sidebarPendingList')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                cffErrText: txt('cffChartErr'),
                cffEnding: txt('cffMetricEnding'),
              };
            }"""
        )
        t41[scenario] = {
            "ui_snapshot": snap,
            "console_errors": tel.console_errors,
            "page_errors": tel.page_errors,
        }
        ctx.close()
    results["4_1_financial_accuracy_on_500"] = t41

    # ------------------------------------------------------------------
    # TEST 4.2: /transactions bootstrap failure when /api/auth/me returns 500
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="")
    page.route(
        "**/api/auth/me",
        lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail":"Internal Server Error"}'),
    )
    page.goto(f"{SMOKE_ORIGIN}/transactions/", wait_until="load")
    page.wait_for_timeout(8000)
    tx_boot_snap = page.evaluate(
        """() => ({
          txListMainHtmlLen: (document.getElementById('txListMain')?.innerHTML || '').length,
          txListMainText: (document.getElementById('txListMain')?.innerText || '').replace(/\\s+/g, ' ').trim(),
          hasLoadingSkeleton: !!document.querySelector('#txListMain .tm-loading, #txListMain .skeleton, [aria-busy="true"]'),
          tmLoadingFn: typeof tmTransactionsListLoading === 'function' ? tmTransactionsListLoading() : null,
          userPill: document.getElementById('userPill')?.textContent?.trim() || '',
          txErrText: document.getElementById('txErr')?.textContent?.trim() || '',
          txErrVisible: (() => { const el = document.getElementById('txErr'); return !!(el && getComputedStyle(el).display !== 'none' && el.textContent.trim()); })(),
          familiesErrText: document.getElementById('familiesErr')?.textContent?.trim() || '',
        })"""
    )
    results["4_2_transactions_bootstrap_me_500"] = {
        "after_8s": tx_boot_snap,
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.3: Slow API response (35s delay -> >30s per-attempt timeout) AND 62s watchdog vs 90s retry
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="")
    # First load normal calendar on 2026-09 so auth/families are warm
    page.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_timeout(800)

    # Intercept next month (2026-10) calendar-month-daily:
    # Attempt 1 hangs for 35s (>30s AbortController timeout); Attempt 2 succeeds immediately.
    slow_attempts: list[float] = []
    t_slow_start = time.perf_counter()

    def handle_35s_slow(route):
        if "month=2026-10" in route.request.url and "/calendar-month-daily" in route.request.url:
            slow_attempts.append(round(time.perf_counter() - t_slow_start, 2))
            if len(slow_attempts) == 1:
                time.sleep(35)
                try:
                    route.continue_()
                except Exception:
                    pass
                return
        route.continue_()

    page.route("**/api/**", handle_35s_slow)
    t_slow_start = time.perf_counter()
    page.locator("#monthInput").evaluate(
        "(el) => { el.value = '2026-10'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_function(
        "() => !!document.querySelector('.cal-cell[data-iso=\"2026-10-01\"] .cal-balance')",
        timeout=50_000,
    )
    slow_35s_recovery_s = round(time.perf_counter() - t_slow_start, 2)
    results["4_3a_slow_35s_calendar_retry_recovery"] = {
        "attempt_timestamps_s": slow_attempts,
        "recovered": True,
        "recovery_seconds": slow_35s_recovery_s,
        "console_errors": list(tel.console_errors),
        "page_errors": list(tel.page_errors),
    }
    ctx.close()

    # Test 4.3b: 62s hung /calendar-month-daily -> prove 60s watchdog fires while apiRequest (90s) is STILL retrying!
    ctx, page, tel = make_authed_page(browser, tok, url="")
    page.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_timeout(800)

    hang_attempts: list[float] = []
    t_hang_start = time.perf_counter()

    def handle_65s_hang(route):
        if "month=2026-11" in route.request.url and "/calendar-month-daily" in route.request.url:
            hang_attempts.append(round(time.perf_counter() - t_hang_start, 2))
            # Never fulfill — let client AbortController time out at 30s, 60s, etc.
            return
        route.continue_()

    page.route("**/api/**", handle_65s_hang)
    t_hang_start = time.perf_counter()
    page.locator("#monthInput").evaluate(
        "(el) => { el.value = '2026-11'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    # Wait 63 seconds to observe the 60s watchdog trigger while retries continue
    page.wait_for_timeout(63_000)
    snap_at_63s = page.evaluate(
        """() => ({
          calPanelLoading: document.getElementById('calendarPanel')?.classList.contains('calendar-panel--loading'),
          txErrText: document.getElementById('txErr')?.textContent?.trim() || '',
          calGridText: (document.getElementById('calendarGrid')?.innerText || '').slice(0, 200),
        })"""
    )
    attempts_at_63s = list(hang_attempts)
    # Wait 5 more seconds to verify whether another retry fires or requests remain in flight after watchdog fired
    page.wait_for_timeout(5_000)
    attempts_at_68s = list(hang_attempts)
    results["4_3b_calendar_60s_watchdog_vs_90s_retry"] = {
        "attempts_by_63s_timestamps_s": attempts_at_63s,
        "attempts_by_68s_timestamps_s": attempts_at_68s,
        "ui_at_63s": snap_at_63s,
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.4: Unbounded timeout on Billing actions (/create-checkout-session & apiForm /switch-billing-interval)
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="")
    # Mock billing-status so the checkout button is visible & enabled
    page.route(
        "**/api/families/*/billing-status*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "family_id": fid,
                    "entitled": True,
                    "phase": "trial",
                    "status": "trialing",
                    "trial_days_remaining": 10,
                    "billing_configured": True,
                    "can_manage_billing": True,
                }
            ),
        ),
    )
    checkout_aborted = {"aborted": False, "started": False}

    def hang_checkout(route):
        checkout_aborted["started"] = True
        # Hold indefinitely — never fulfill or abort from server side
        return

    page.route("**/create-checkout-session", hang_checkout)
    page.on("requestfailed", lambda req: checkout_aborted.update({"aborted": True}) if "/create-checkout-session" in req.url else None)

    page.goto(f"{SMOKE_ORIGIN}/settings/", wait_until="load")
    page.wait_for_timeout(1500)
    page.locator('.settings-nav-item[data-settings-key="billing"]').first.click()
    page.wait_for_timeout(1200)

    # Select monthly choice and click Continue to secure checkout
    monthly_btn = page.locator("#billingSubscribeMonthly")
    if monthly_btn.is_visible():
        monthly_btn.click()
        page.wait_for_timeout(200)
    cta = page.locator("#billingContinueCheckout")
    checkout_test: dict[str, Any] = {"cta_visible": cta.is_visible()}
    if cta.is_visible() and cta.is_enabled():
        cta.click()
        # Wait 33s (past apiRequest's 30s timeout) to prove startBillingSecureCheckout has NO AbortController
        page.wait_for_timeout(33_000)
        checkout_test.update(
            {
                "request_started": checkout_aborted["started"],
                "request_aborted_by_33s": checkout_aborted["aborted"],
                "cta_still_disabled_at_33s": cta.is_disabled(),
                "cta_text_at_33s": cta.text_content().strip(),
                "cta_aria_busy_at_33s": cta.get_attribute("aria-busy"),
                "checkout_error_text": page.locator("#billingCheckoutError").text_content().strip(),
            }
        )

    # Also test apiForm() directly on /switch-billing-interval (hung 33s)
    apiform_aborted = {"aborted": False, "started": False}
    page.route("**/switch-billing-interval", lambda route: apiform_aborted.update({"started": True}))
    page.on("requestfailed", lambda req: apiform_aborted.update({"aborted": True}) if "/switch-billing-interval" in req.url else None)
    apiform_res = page.evaluate(
        """(fid) => new Promise((resolve) => {
          let settled = false;
          const fd = new FormData();
          fd.set('family_id', String(fid));
          fd.set('target_lookup', 'cash_forecast_annual');
          apiForm('/switch-billing-interval', fd).then(
            () => { settled = true; resolve({ settled: true, outcome: 'resolved' }); },
            (err) => { settled = true; resolve({ settled: true, outcome: 'rejected', msg: err && err.message }); }
          );
          setTimeout(() => { if (!settled) resolve({ settled: false, outcome: 'still_pending_at_33s' }); }, 33000);
        })""",
        fid,
    )
    results["4_4_billing_unbounded_timeouts"] = {
        "checkout_button_33s": checkout_test,
        "apiForm_switch_interval_33s": {
            "started": apiform_aborted["started"],
            "aborted_by_33s": apiform_aborted["aborted"],
            **apiform_res,
        },
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.5: Simulated offline / interrupted network mid-workflow + recovery
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_timeout(800)
    # Go offline mid-workflow and try to add a transaction on 2026-09-12
    page.locator("#monthInput").evaluate("(el) => { el.value = '2026-09'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
    open_day_add_modal(page, "2026-09-12")
    page.locator("#txAddAmount").fill("42.00")
    page.locator("#txAddNotes").fill("Offline test tx")
    # Pick first category via quick chip or helper
    select_first_tx_add_category(page)
    ctx.set_offline(True)
    t_off = time.perf_counter()
    page.locator("#txAddSave").click()
    # Wait 5s while offline: observe that apiRequest keeps retrying silently (button stays busy!)
    page.wait_for_timeout(5000)
    mid_offline = {
        "save_disabled_at_5s_offline": page.locator("#txAddSave").is_disabled(),
        "modal_still_open_at_5s": page.locator("#txAddModal.modal-overlay--open").count() > 0,
        "err_at_5s": page.locator("#txAddErr").text_content().strip(),
    }
    # Now restore network online -> verify whether retry succeeds cleanly and creates exactly 1 row!
    ctx.set_offline(False)
    page.wait_for_function("() => !document.getElementById('txAddModal')?.classList.contains('modal-overlay--open')", timeout=25_000)
    recovered_ms = round((time.perf_counter() - t_off) * 1000, 1)
    rows_offline = query_db("SELECT id, description, amount FROM transactions WHERE family_id = ? AND notes = 'Offline test tx'", (fid,))
    results["4_5_offline_mid_workflow_and_recovery"] = {
        "mid_offline": mid_offline,
        "recovered_when_online": True,
        "recovered_total_ms": recovered_ms,
        "db_rows_created": len(rows_offline),
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.6: 401 session expiration during transaction save & month navigation
    # ------------------------------------------------------------------
    t46: dict[str, Any] = {}
    # 4.6a: 401 during transaction save
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.locator("#monthInput").evaluate("(el) => { el.value = '2026-09'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
    open_day_add_modal(page, "2026-09-14")
    page.locator("#txAddAmount").fill("19.99")
    select_first_tx_add_category(page)
    page.route(
        f"**/api/families/{fid}/transactions",
        lambda route: route.fulfill(status=401, content_type="application/json", body='{"detail":"Not authenticated"}')
        if route.request.method == "POST"
        else route.continue_(),
    )
    page.locator("#txAddSave").click()
    redirected_save = False
    try:
        page.wait_for_url(re.compile(r"/login\.html"), timeout=10_000)
        redirected_save = True
    except Exception:
        redirected_save = False
    t46["401_on_tx_save"] = {
        "redirected_to_login": redirected_save,
        "final_url": page.url,
        "token_cleared": page.evaluate("() => !sessionStorage.getItem('bw_api_access_token') && !localStorage.getItem('bw_api_access_token')"),
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # 4.6b: 401 during month navigation
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.route(
        "**/api/families/*/calendar-month-daily*",
        lambda route: route.fulfill(status=401, content_type="application/json", body='{"detail":"Session expired"}'),
    )
    page.locator("#monthInput").evaluate("(el) => { el.value = '2026-12'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
    redirected_nav = False
    try:
        page.wait_for_url(re.compile(r"/login\.html"), timeout=10_000)
        redirected_nav = True
    except Exception:
        redirected_nav = False
    t46["401_on_month_nav"] = {
        "redirected_to_login": redirected_nav,
        "final_url": page.url,
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()
    results["4_6_401_session_expiration"] = t46

    # ------------------------------------------------------------------
    # TEST 4.7: Rapid forecast period switching with delayed earlier response
    #           + Rapid Reports filter switching race condition
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_timeout(800)

    # Delay any month far in the future (used by 1y) by 2.5s; keep current/next month fast
    def delay_1y_months(route):
        u = route.request.url
        if "/calendar-month-daily" in u and any(m in u for m in ("2027-0", "2027-1")):
            time.sleep(2.5)
        route.continue_()

    page.route("**/api/**", delay_1y_months)
    # Rapid clicks: 30d -> 90d -> 6m -> 1y -> 30d
    for rng in ["30d", "90d", "6m", "1y", "30d"]:
        page.locator(f'.cff-chart__range[data-cff-range="{rng}"]').click()
        page.wait_for_timeout(80)
    # Wait past the 2.5s delayed 1y response to see if stale 1y overwrites 30d
    page.wait_for_timeout(3500)
    cff_race = page.evaluate(
        """() => {
          const active = document.querySelector('.cff-chart__range.is-active')?.getAttribute('data-cff-range') || '';
          const chart = Object.values(window.Chart?.instances || {}).find(c => c?.canvas?.id === 'cffChartCanvas');
          const labelCount = chart ? (chart.data?.labels || []).length : null;
          return {
            activeRangeBtn: active,
            renderedPointCount: labelCount,
            loadingHidden: !!document.getElementById('cffChartLoading')?.hidden,
            endingText: document.getElementById('cffMetricEnding')?.textContent?.trim() || '',
          };
        }"""
    )

    # Now test Reports race condition: switch Expenses (delayed 2.5s with synthetic $9999 marker) -> Income (fast $111)
    page.unroute("**/api/**")
    page.locator("#navReportsView").click()
    page.wait_for_timeout(2000)

    tb_req_seq = {"n": 0}

    def race_reports(route):
        u = route.request.url
        if "/transactions?" in u and route.request.method == "GET":
            tb_req_seq["n"] += 1
            seq = tb_req_seq["n"]
            if seq == 1:
                # Delay request #1 (slow stale response for 90d)
                time.sleep(2.5)
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        [
                            {
                                "id": 999901,
                                "family_id": fid,
                                "date": date.today().isoformat(),
                                "description": "STALE_RACE_RESPONSE_MARKER",
                                "notes": "",
                                "kind": "expense",
                                "amount": "9999.00",
                                "category_id": None,
                            }
                        ]
                    ),
                )
                return
            elif seq == 2:
                # Fast fresh response for 30d
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        [
                            {
                                "id": 999902,
                                "family_id": fid,
                                "date": date.today().isoformat(),
                                "description": "FRESH_CURRENT_RESPONSE_MARKER",
                                "notes": "",
                                "kind": "expense",
                                "amount": "111.00",
                                "category_id": None,
                            }
                        ]
                    ),
                )
                return
        route.continue_()

    page.route("**/api/**", race_reports)
    page.locator('#reportsLeftNav button:has-text("Transaction Breakdown")').click()
    page.wait_for_selector('#reportTxnBreakdown .reports-horizon__btn[data-report-days="90"]', state="visible", timeout=10_000)
    page.wait_for_timeout(300)
    tb_req_seq["n"] = 0
    # Click 90d (triggers slow req #1), then 150ms later click 30d (triggers fast req #2)
    page.locator('#reportTxnBreakdown .reports-horizon__btn[data-report-days="90"]').click()
    page.wait_for_timeout(150)
    page.locator('#reportTxnBreakdown .reports-horizon__btn[data-report-days="30"]').click()
    page.wait_for_timeout(600)
    mid_tb_text = page.locator("#reportTxnBreakdown").inner_text()
    # Now wait 3s for slow req #1 to resolve and check if it overwrites req #2!
    page.wait_for_timeout(3000)
    final_tb_text = page.locator("#reportTxnBreakdown").inner_text()
    results["4_7_rapid_switch_races"] = {
        "forecast_chart_30d_90d_6m_1y_30d": cff_race,
        "reports_breakdown_stale_overwrite": {
            "requests_intercepted": tb_req_seq["n"],
            "mid_has_111": "111" in mid_tb_text,
            "final_has_stale_9999": "9,999" in final_tb_text or "9999" in final_tb_text,
            "final_has_fresh_111": "111" in final_tb_text,
            "active_horizon_btn": page.locator("#reportTxnBreakdown .reports-horizon__btn.is-active").get_attribute("data-report-days"),
        },
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.8: Navigating away while a request is pending
    # ------------------------------------------------------------------
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.route(
        "**/api/families/*/calendar-month-daily*",
        lambda route: (time.sleep(2.5), route.continue_()),
    )
    page.locator('.cff-chart__range[data-cff-range="1y"]').click()
    page.wait_for_timeout(150)
    # Immediately navigate away to Settings while 1y requests are pending
    page.locator("#navSettingsView").click()
    page.wait_for_timeout(3500)
    nav_away_snap = page.evaluate(
        """() => ({
          activeView: document.body.dataset.bwView,
          settingsVisible: !document.getElementById('settingsViewPanel')?.hidden,
          calendarHidden: !!document.getElementById('calendarViewPanel')?.hidden,
        })"""
    )
    results["4_8_navigate_away_pending_request"] = {
        "after_3_5s": nav_away_snap,
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()
    PARTIAL_PATH.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("  [checkpoint] saved 4.1..4.8", flush=True)
    return results


def run_phase4_tail(browser, active_creds: dict[str, Any], results: dict[str, Any]) -> dict[str, Any]:
    fid = active_creds["family_id"]
    tok = active_creds["token"]

    # ------------------------------------------------------------------
    # TEST 4.9: Double-clicking Save/Submit buttons under 1.5s latency
    #           (addAccountBtn, catEditSave, txEditDelete, txAddSave, familyInviteBtn)
    # ------------------------------------------------------------------
    dbl: dict[str, Any] = {}
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.wait_for_timeout(600)

    # Add 1.5s latency on mutations and count exact POST/PUT/DELETE dispatches
    mut_counts: dict[str, int] = {}

    def slow_mutations(route):
        m = route.request.method
        u = route.request.url
        if m in ("POST", "PUT", "DELETE") and "/api/families/" in u:
            key = f"{m} {re.sub(r'/api/families/\\d+', '/api/families/:id', u.split('?')[0].replace(SMOKE_ORIGIN, ''))}"
            mut_counts[key] = mut_counts.get(key, 0) + 1
            time.sleep(1.5)
        route.continue_()

    page.route("**/api/**", slow_mutations)

    # 4.9a(i): saveAccountEditBtn double-click on existing account
    page.locator("#navSettingsView").click()
    page.wait_for_timeout(400)
    page.locator('.settings-nav-item[data-settings-key="accounts"]').first.click()
    page.wait_for_timeout(500)
    page.locator(".settings-account-edit-btn").first.click()
    page.wait_for_selector("#accountModal.modal-overlay--open", timeout=10_000)
    page.locator("#accountStartingBalance").fill("5123.45")
    mut_counts.clear()
    page.locator("#saveAccountEditBtn").click()
    page.wait_for_timeout(40)
    save_acct_disabled = page.locator("#saveAccountEditBtn").is_disabled()
    try:
        page.locator("#saveAccountEditBtn").click(timeout=500, force=True)
    except Exception:
        pass
    page.wait_for_timeout(2500)
    dbl["saveAccountEditBtn"] = {
        "button_disabled_during_flight": save_acct_disabled,
        "dispatched_requests": dict(mut_counts),
        "double_fired": sum(mut_counts.values()) > 1,
    }

    # 4.9a(ii): addAccountBtn double-click on a fresh 0-account user (where #openAccountModalBtn is visible)
    from seed_smoke import _register  # type: ignore

    zero_email = "bw-smoke-zeroacct@example.com"
    zero_tok = _register(zero_email)
    _, zero_fams = http_json("GET", "/api/families", token=zero_tok)
    zero_fid = int(zero_fams[0]["id"])
    # Freshly registered family automatically gets a 14-day active trial (editable)
    ctx_z, page_z, tel_z = make_authed_page(browser, zero_tok, url="/settings/")
    page_z.wait_for_timeout(1200)
    z_mut_counts: dict[str, int] = {}

    def z_slow_mutations(route):
        m = route.request.method
        u = route.request.url
        if m in ("POST", "PUT", "DELETE") and "/api/families/" in u:
            key = f"{m} {re.sub(r'/api/families/\\d+', '/api/families/:id', u.split('?')[0].replace(SMOKE_ORIGIN, ''))}"
            z_mut_counts[key] = z_mut_counts.get(key, 0) + 1
            time.sleep(1.5)
        route.continue_()

    page_z.route("**/api/**", z_slow_mutations)
    page_z.locator('.settings-nav-item[data-settings-key="accounts"]').first.click()
    page_z.wait_for_timeout(500)
    page_z.locator("#openAccountModalBtn").click()
    page_z.wait_for_selector("#accountName", state="visible", timeout=10_000)
    acct_name = "DblClickAcct"
    page_z.locator("#accountName").fill(acct_name)
    page_z.locator("#accountStartingBalance").fill("500")
    page_z.locator("#accountStartingBalanceDate").fill("2026-09-01")
    z_mut_counts.clear()
    page_z.locator("#addAccountBtn").click()
    page_z.wait_for_timeout(40)
    add_acct_disabled = page_z.locator("#addAccountBtn").is_disabled()
    try:
        page_z.locator("#addAccountBtn").click(timeout=500, force=True)
    except Exception:
        pass
    page_z.wait_for_timeout(2500)
    acct_rows = query_db("SELECT id, name FROM accounts WHERE family_id = ? AND name = ?", (zero_fid, acct_name))
    dbl["addAccountBtn"] = {
        "button_disabled_during_flight": add_acct_disabled,
        "dispatched_requests": dict(z_mut_counts),
        "db_rows_created": len(acct_rows),
        "duplicate_created": len(acct_rows) > 1,
    }
    ctx_z.close()

    # 4.9b: catEditSave double-click
    page.locator('.settings-nav-item[data-settings-key="categories"]').first.click()
    page.wait_for_timeout(800)
    # Open edit modal for first category via JS click on its edit button or menu
    cat_edit_opened = page.evaluate(
        """() => {
          const btn = document.querySelector('#categoriesTree button[data-cat-edit], #categoriesTree .cats-row__edit, #categoriesTree [data-action="edit-category"]');
          if (btn) { btn.click(); return true; }
          if (typeof openCatEditModal === 'function' && state && state.categories && state.categories[0]) {
            openCatEditModal('category', state.categories[0]);
            return true;
          }
          return false;
        }"""
    )
    if cat_edit_opened:
        page.wait_for_selector("#catEditModal.modal-overlay--open", timeout=5_000)
        orig_cat = page.locator("#catEditName").input_value()
        page.locator("#catEditName").fill(orig_cat + " X")
        mut_counts.clear()
        page.locator("#catEditSave").click()
        page.wait_for_timeout(40)
        cat_save_disabled = page.locator("#catEditSave").is_disabled()
        try:
            page.locator("#catEditSave").click(timeout=500, force=True)
        except Exception:
            pass
        page.wait_for_timeout(2500)
        cat_err_txt = page.locator("#catEditErr").text_content().strip()
        if page.locator("#catEditModal.modal-overlay--open").count() > 0:
            page.evaluate("() => { if (typeof closeCatEditModal === 'function') closeCatEditModal(); }")
            page.wait_for_timeout(250)
        dbl["catEditSave"] = {
            "opened": True,
            "button_disabled_during_flight": cat_save_disabled,
            "err_text": cat_err_txt,
            "dispatched_requests": dict(mut_counts),
            "double_fired": sum(mut_counts.values()) > 1,
        }
    else:
        dbl["catEditSave"] = {"opened": False}

    # 4.9c: txAddSave double-click (expected to be guarded!)
    page.locator("#navCalendarView").click()
    page.wait_for_timeout(800)
    page.locator("#monthInput").evaluate("(el) => { el.value = '2026-09'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
    open_day_add_modal(page, "2026-09-16")
    page.locator("#txAddAmount").fill("33.33")
    page.locator("#txAddNotes").fill("DblClickTxAdd")
    select_first_tx_add_category(page)
    mut_counts.clear()
    page.locator("#txAddSave").click()
    page.wait_for_timeout(40)
    txadd_disabled_during = page.locator("#txAddSave").is_disabled()
    try:
        page.locator("#txAddSave").click(timeout=400)
    except Exception:
        pass
    page.wait_for_timeout(2500)
    tx_dbl_rows = query_db("SELECT id FROM transactions WHERE family_id = ? AND notes = 'DblClickTxAdd'", (fid,))
    dbl["txAddSave"] = {
        "button_disabled_during_flight": txadd_disabled_during,
        "dispatched_requests": dict(mut_counts),
        "db_rows_created": len(tx_dbl_rows),
        "duplicate_created": len(tx_dbl_rows) > 1,
    }

    # 4.9d: txEditDelete double-click (delete the transaction we just created!)
    if tx_dbl_rows:
        tx_id_to_del = tx_dbl_rows[0][0]
        # Open edit modal for that exact transaction
        page.locator(f'.cal-day-tx-line[data-tx-id="{tx_id_to_del}"]').first.click()
        page.wait_for_selector("#txEditModal.modal-overlay--open", timeout=10_000)
        mut_counts.clear()
        # Click 1: open bwConfirm and confirm -> DELETE starts in-flight (1.5s latency)
        page.locator("#txEditDelete").click()
        page.wait_for_selector("#bwConfirmModal.modal-overlay--open #bwConfirmOk", timeout=5_000)
        page.locator("#bwConfirmOk").click()
        page.wait_for_timeout(80)
        del_disabled_during_flight = page.locator("#txEditDelete").is_disabled()
        # Click 2 while first DELETE is still in-flight!
        second_click_triggered = False
        try:
            page.locator("#txEditDelete").click(timeout=600)
            page.wait_for_selector("#bwConfirmModal.modal-overlay--open #bwConfirmOk", timeout=1500)
            page.locator("#bwConfirmOk").click()
            second_click_triggered = True
        except Exception:
            pass
        page.wait_for_timeout(2500)
        dbl["txEditDelete"] = {
            "button_disabled_during_flight": del_disabled_during_flight,
            "second_confirm_triggered_while_in_flight": second_click_triggered,
            "dispatched_requests": dict(mut_counts),
            "double_fired": sum(mut_counts.values()) > 1,
            "console_errors_snapshot": list(tel.console_errors),
        }

    # 4.9e: familyInviteBtn — verify whether Collaborators pane is hidden for customers
    page.locator("#navSettingsView").click()
    page.wait_for_timeout(400)
    dbl["familyInviteBtn"] = page.evaluate(
        """() => ({
          nav_collaborators_hidden: !!document.querySelector('.settings-nav-item[data-settings-key="collaborators"]')?.hidden,
          pane_collaborators_hidden: !!document.querySelector('[data-settings-pane="collaborators"]')?.hidden,
          invite_wrap_hidden: !!document.getElementById('familyInviteWrap')?.hidden,
          note: 'Collaborators UI intentionally hidden for all customers via syncHouseholdSettingsUi()',
        })"""
    )

    dbl["console_errors"] = tel.console_errors
    dbl["page_errors"] = tel.page_errors
    results["4_9_double_click_submit"] = dbl
    ctx.close()

    # ------------------------------------------------------------------
    # TEST 4.10: Auto-retry duplicate transaction on ambiguous POST drop/timeout (REL-1!)
    #            Both app.js apiRequest() AND signup.js requestWithRetry()
    # ------------------------------------------------------------------
    t410: dict[str, Any] = {}
    ctx, page, tel = make_authed_page(browser, tok, url="/calendar/")
    wait_calendar_idle(page, timeout_ms=20_000)
    page.locator("#monthInput").evaluate("(el) => { el.value = '2026-09'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
    open_day_add_modal(page, "2026-09-18")
    page.locator("#txAddAmount").fill("77.77")
    page.locator("#txAddNotes").fill("AmbiguousPostRetryTest")
    select_first_tx_add_category(page)

    post_attempts = {"count": 0}

    def ambiguous_post_handler(route):
        if route.request.method == "POST" and f"/api/families/{fid}/transactions" in route.request.url:
            post_attempts["count"] += 1
            if post_attempts["count"] == 1:
                # Forward to real server so transaction #1 COMMITS to SQLite, then drop response to browser!
                req_body = route.request.post_data_json
                status, _ = http_json("POST", f"/api/families/{fid}/transactions", token=tok, body=req_body)
                assert status in (200, 201), f"Backend forward failed: {status}"
                route.abort("failed")
                return
        route.continue_()

    page.route("**/api/**", ambiguous_post_handler)
    page.locator("#txAddSave").click()
    page.wait_for_function("() => !document.getElementById('txAddModal')?.classList.contains('modal-overlay--open')", timeout=25_000)
    page.wait_for_timeout(1000)
    dup_rows = query_db(
        "SELECT id, date, description, amount, notes FROM transactions WHERE family_id = ? AND notes = 'AmbiguousPostRetryTest'",
        (fid,),
    )
    t410["app_js_apiRequest_post_drop_after_commit"] = {
        "user_clicks": 1,
        "http_post_attempts_by_client": post_attempts["count"],
        "db_rows_created": len(dup_rows),
        "duplicate_created": len(dup_rows) > 1,
        "rows": [list(r) for r in dup_rows],
        "console_errors": tel.console_errors,
        "page_errors": tel.page_errors,
    }
    ctx.close()

    # Also test signup.js requestWithRetry on POST /transactions (drop response after server commit)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    tel = TelemetryCollector(page)
    page.goto(f"{SMOKE_ORIGIN}/account-setup/", wait_until="load")
    page.evaluate("(tok) => sessionStorage.setItem('bw_api_access_token', tok)", tok)
    signup_attempts = {"count": 0}

    def signup_ambiguous_post(route):
        if route.request.method == "POST" and f"/api/families/{fid}/transactions" in route.request.url:
            signup_attempts["count"] += 1
            if signup_attempts["count"] == 1:
                req_body = route.request.post_data_json
                http_json("POST", f"/api/families/{fid}/transactions", token=tok, body=req_body)
                route.abort("failed")
                return
        route.continue_()

    page.route("**/api/**", signup_ambiguous_post)
    signup_retry_res = page.evaluate(
        """async (fid) => {
          if (typeof requestWithRetry !== 'function') return { available: false };
          const r = await requestWithRetry(`/api/families/${fid}/transactions`, 'POST', {
            date: '2026-09-19',
            description: 'SignupRetryDup',
            notes: 'SignupRetryDupTest',
            kind: 'expense',
            amount: 88.88,
            category_id: null,
            reimbursable: false,
          }, { maxMs: 12000 });
          return { available: true, ok: r.ok, status: r.status };
        }""",
        fid,
    )
    signup_dup_rows = query_db(
        "SELECT id, description, amount FROM transactions WHERE family_id = ? AND notes = 'SignupRetryDupTest'",
        (fid,),
    )
    t410["signup_js_requestWithRetry_post_drop_after_commit"] = {
        "result": signup_retry_res,
        "http_post_attempts_by_client": signup_attempts["count"],
        "db_rows_created": len(signup_dup_rows),
        "duplicate_created": len(signup_dup_rows) > 1,
    }
    ctx.close()
    results["4_10_auto_retry_duplicate_writes"] = t410

    # ------------------------------------------------------------------
    # TEST 4.11: Multi-tab simultaneous sessions, logout (500 & 200), residual storage keys,
    #            and /checkout/ persistent localStorage bearer token
    # ------------------------------------------------------------------
    t411: dict[str, Any] = {}
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    tab_a = ctx.new_page()
    tab_b = ctx.new_page()
    tel_a = TelemetryCollector(tab_a)
    tel_b = TelemetryCollector(tab_b)

    # Real UI login with "Keep me logged in" checked so localStorage token + user prefs exist
    login_page(tab_a, active_creds["email"], active_creds["password"], keep_logged_in=True)
    # Seed realistic app keys that users accumulate during normal usage
    tab_a.evaluate(
        """() => {
          localStorage.setItem('bw_billing_plan', 'pro');
          localStorage.setItem('bw_billing_start', '2026-09-01');
          localStorage.setItem('bw_tour_seen', '1');
          localStorage.setItem('familyCashFlow_pendingAttentionChecked', JSON.stringify(['2026-09-10']));
          localStorage.setItem('familyCashFlow_cffChartCollapsed', '0');
          sessionStorage.setItem('bw_invite_token', 'stale-invite-tok-123');
        }"""
    )
    tab_b.goto(f"{SMOKE_ORIGIN}/calendar/", wait_until="load")
    wait_calendar_idle(tab_b, timeout_ms=20_000)

    # 4.11a: Logout in Tab A when /api/auth/logout returns 500
    tab_a.route(
        "**/api/auth/logout",
        lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail":"Logout failed"}'),
    )
    tab_a.locator("#logoutBtn").click()
    tab_a.wait_for_timeout(1500)
    t411["logout_api_500"] = {
        "tab_a_url_after_500_logout": tab_a.url,
        "stayed_on_calendar": "/calendar" in tab_a.url,
        "localStorage_token_still_present": tab_a.evaluate("() => !!localStorage.getItem('bw_api_access_token')"),
        "sessionStorage_token_still_present": tab_a.evaluate("() => !!sessionStorage.getItem('bw_api_access_token')"),
    }

    # 4.11b: Logout in Tab A when /api/auth/logout returns 200
    tab_a.unroute("**/api/auth/logout")
    tab_a.locator("#logoutBtn").click()
    tab_a.wait_for_url(re.compile(r"(/$|/login\.html)"), timeout=15_000)
    tab_a.wait_for_timeout(800)
    residual_ls = tab_a.evaluate("() => Object.keys(localStorage).sort()")
    residual_ss = tab_a.evaluate("() => Object.keys(sessionStorage).sort()")
    # Check Tab B state without reloading Tab B
    tab_b.wait_for_timeout(800)
    t411["logout_api_200_and_tab_b"] = {
        "tab_a_final_url": tab_a.url,
        "residual_localStorage_keys": residual_ls,
        "residual_sessionStorage_keys": residual_ss,
        "tab_b_still_on_calendar": "/calendar" in tab_b.url,
        "tab_b_still_shows_balances": tab_b.locator(".cal-cell .cal-balance").count() > 0,
        "tab_a_console_errors": tel_a.console_errors,
        "tab_b_console_errors": tel_b.console_errors,
    }
    ctx.close()

    # 4.11c: /checkout/ with persistent localStorage token (sessionStorage empty, cookies cleared)
    ctx_co = browser.new_context(viewport={"width": 1280, "height": 800})
    pg_co = ctx_co.new_page()
    tel_co = TelemetryCollector(pg_co)
    pg_co.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
    pg_co.evaluate(
        """(tok) => {
          localStorage.setItem('bw_api_access_token', tok);
          sessionStorage.removeItem('bw_api_access_token');
        }""",
        tok,
    )
    ctx_co.clear_cookies()
    pg_co.goto(f"{SMOKE_ORIGIN}/checkout/", wait_until="load")
    pg_co.wait_for_timeout(2000)
    co_snap = pg_co.evaluate(
        """() => ({
          navCtaText: document.getElementById('checkoutNavCta')?.textContent?.trim() || '',
          navCtaHref: document.getElementById('checkoutNavCta')?.getAttribute('href') || '',
          btnText: document.getElementById('checkout-and-portal-button')?.textContent?.trim() || '',
          btnDisabled: !!document.getElementById('checkout-and-portal-button')?.disabled,
          statusText: document.getElementById('checkoutStatus')?.textContent?.trim() || '',
          errText: document.getElementById('checkoutErr')?.textContent?.trim() || '',
        })"""
    )
    t411["checkout_persistent_localStorage_token_only"] = {
        "ui": co_snap,
        "api_requests": [r for r in tel_co.requests if r["is_api"]],
    }
    ctx_co.close()
    results["4_11_multitab_logout_storage_checkout"] = t411

    # ------------------------------------------------------------------
    # TEST 4.12: Error message inspection across faults (leakage scan)
    # ------------------------------------------------------------------
    err_checks: dict[str, Any] = {}

    # 4.12a: Login page 500 error message
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.route(
        "**/api/auth/login",
        lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail":"Internal Server Error"}'),
    )
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="load")
    page.locator("#email").fill(active_creds["email"])
    page.locator("#password").fill(active_creds["password"])
    page.locator("#loginBtn").click()
    page.wait_for_timeout(1500)
    login_500_msg = page.locator("#loginCallout").text_content().strip()
    err_checks["login_500"] = {"message": login_500_msg, "leaked_terms": scan_forbidden(login_500_msg)}
    ctx.close()

    # 4.12b: Login cookie-verify failure message (200 login with no access_token + 401 on /api/auth/me)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.route(
        "**/api/auth/login",
        lambda route: route.fulfill(status=200, content_type="application/json", body='{"ok":true}'),
    )
    page.route(
        "**/api/auth/me",
        lambda route: route.fulfill(status=401, content_type="application/json", body='{"detail":"Not authenticated"}'),
    )
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="load")
    page.locator("#email").fill(active_creds["email"])
    page.locator("#password").fill(active_creds["password"])
    page.locator("#loginBtn").click()
    page.wait_for_timeout(8500)
    login_cookie_msg = page.locator("#loginCallout").text_content().strip()
    err_checks["login_cookie_verify_fail"] = {"message": login_cookie_msg, "leaked_terms": scan_forbidden(login_cookie_msg)}
    ctx.close()

    # 4.12c: Checkout page timeout error message (hang /api/families for 15s > FETCH_MS=14s)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(f"{SMOKE_ORIGIN}/login.html", wait_until="domcontentloaded")
    page.evaluate("(tok) => sessionStorage.setItem('bw_api_access_token', tok)", tok)
    page.route("**/api/families", lambda route: None)  # hang past 14s timeout
    page.goto(f"{SMOKE_ORIGIN}/checkout/", wait_until="load")
    page.wait_for_timeout(15_500)
    co_timeout_msg = (
        (page.locator("#checkoutErr").text_content() or "").strip()
        or (page.locator("#checkoutStatus").text_content() or "").strip()
    )
    err_checks["checkout_timeout_14s"] = {"message": co_timeout_msg, "leaked_terms": scan_forbidden(co_timeout_msg)}
    ctx.close()

    # 4.12d: Billing apiForm 500 toast sanitization bypass
    ctx, page, tel = make_authed_page(browser, tok, url="/settings/")
    page.wait_for_timeout(1200)
    page.route(
        "**/switch-billing-interval",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            body='{"detail":"stripe.error.APIConnectionError: internal upstream detail"}',
        ),
    )
    toast_msg = page.evaluate(
        """async (fid) => {
          const fd = new FormData();
          fd.set('family_id', String(fid));
          fd.set('target_lookup', 'cash_forecast_annual');
          try {
            await apiForm('/switch-billing-interval', fd);
          } catch (err) {
            showBwToast(err && err.message ? err.message : 'fallback');
          }
          return document.getElementById('bwToast')?.textContent?.trim() || '';
        }""",
        fid,
    )
    err_checks["billing_apiForm_500_toast"] = {
        "message": toast_msg,
        "raw_5xx_detail_leaked": "APIConnectionError" in toast_msg,
    }
    ctx.close()

    results["4_12_error_message_inspection"] = err_checks
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase2", action="store_true")
    parser.add_argument("--phase4", action="store_true")
    parser.add_argument("--phase4-tail", action="store_true")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    do_p2 = args.all or args.phase2 or (not args.phase2 and not args.phase4 and not args.phase4_tail)
    do_p4 = args.all or args.phase4 or (not args.phase2 and not args.phase4 and not args.phase4_tail)
    do_p4_tail = args.phase4_tail

    assert_local_smoke_target()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    proc, log_fh = start_smoke_server()
    try:
        assert_smoke_database_in_use()
        seed_data = json.loads((smoke_run_dir() / "seed.json").read_text(encoding="utf-8"))
        # Log in as seeded active account to get bearer token
        st, login_data = http_json(
            "POST",
            "/api/auth/login",
            body={"email": seed_data["active"]["email"], "password": seed_data["active"]["password"]},
        )
        assert st == 200 and login_data.get("access_token"), f"Active login failed: {st}"
        _, fams = http_json("GET", "/api/families", token=login_data["access_token"])
        active_creds = {
            "email": seed_data["active"]["email"],
            "password": seed_data["active"]["password"],
            "token": login_data["access_token"],
            "family_id": int(fams[0]["id"]),
        }

        report: dict[str, Any] = {"meta": {"origin": SMOKE_ORIGIN, "chrome": chrome_executable() or "playwright-chromium"}}
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=chrome_executable(),
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--enable-precise-memory-info"],
            )
            if do_p2:
                print("Seeding 2,200 synthetic transactions...", flush=True)
                scale_creds = create_scale_account(2200)
                report["meta"]["scale_account"] = {k: v for k, v in scale_creds.items() if k not in ("token", "password")}
                print("Running Phase 2 browser measurements...", flush=True)
                report["phase2"] = run_phase2(browser, active_creds, scale_creds)
                print("Phase 2 complete.", flush=True)
            if do_p4:
                print("Running Phase 4 failure & recovery tests (full)...", flush=True)
                p4_head = run_phase4(browser, active_creds)
                report["phase4"] = run_phase4_tail(browser, active_creds, p4_head)
                print("Phase 4 complete.", flush=True)
            elif do_p4_tail:
                print("Running Phase 4 tail tests (4.9..4.12)...", flush=True)
                p4_head = json.loads(PARTIAL_PATH.read_text(encoding="utf-8"))
                report["phase4"] = run_phase4_tail(browser, active_creds, p4_head)
                print("Phase 4 tail complete.", flush=True)
            browser.close()

        RESULTS_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote results to {RESULTS_PATH}", flush=True)
    finally:
        stop_smoke_server(proc, log_fh)


if __name__ == "__main__":
    main()
