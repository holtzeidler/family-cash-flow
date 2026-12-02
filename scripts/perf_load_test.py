#!/usr/bin/env python3
"""
BalanceWhiz repeatable performance & controlled concurrency harness.

Zero new external dependencies (pure Python 3 stdlib: asyncio, http.client, ssl).
Supports local isolated targets and live staging targets with strict safety gates:
  - Remote targets need --confirm-staging-only, an https host containing a "staging" label
    that is not a known production host (checked offline, before any socket opens), a
    synthetic account email (local part starts with "perf-"), and credentials supplied only via
    environment variables (BW_TEST_EMAIL, BW_TEST_PASSWORD, BW_STAGING_PASSWORD, BW_BEARER_TOKEN).
  - Remote targets MUST report deployment == "staging", isolated_from_production == true,
    and stripe_mode != "live" from GET /api/debug/public-config.
  - Hard stop conditions abort immediately on HTTP 409, repeated 5xx, network failures,
    or rolling P95 latency exceeding --stop-p95-ms (default 5000 ms).
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
import http.client
import json
import os
from pathlib import Path
import ssl
import statistics
import sys
import time
from typing import Any, Optional
from urllib.parse import urlencode, urlparse


DEFAULT_STOP_P95_MS = 5000.0
DEFAULT_MAX_5XX = 5
DEFAULT_MAX_NET_ERRORS = 5


@dataclass
class Sample:
    endpoint: str
    method: str
    status: int
    ms: float
    error: str = ""
    is_timeout: bool = False
    bytes_out: int = 0


@dataclass
class ProcSample:
    ts: float
    rss_mb: float
    hwm_mb: float
    threads: int
    fds: int
    cpu_pct: float


@dataclass
class SafetyAbort(Exception):
    reason: str


class SyncHttpSession:
    """Thread-affine persistent HTTP/1.1 connection wrapper using stdlib http.client."""

    def __init__(self, base_url: str, timeout_s: float = 30.0) -> None:
        parsed = urlparse(base_url.rstrip("/"))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid base URL: {base_url}")
        self.scheme = parsed.scheme
        self.host = parsed.hostname or ""
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout_s = timeout_s
        self._conn: Optional[http.client.HTTPConnection] = None
        self._ssl_ctx = ssl.create_default_context() if self.scheme == "https" else None

    def _connect(self) -> http.client.HTTPConnection:
        if self._conn is not None:
            return self._conn
        if self.scheme == "https":
            self._conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout_s, context=self._ssl_ctx
            )
        else:
            self._conn = http.client.HTTPConnection(
                self.host, self.port, timeout=self.timeout_s
            )
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Optional[dict[str, str]] = None,
        json_body: Any = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        full_path = f"{self.base_path}{path}" if path.startswith("/") else f"{self.base_path}/{path}"
        hdrs = {"Accept": "application/json", "Connection": "keep-alive"}
        if headers:
            hdrs.update(headers)
        body_bytes: Optional[bytes] = None
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"

        last_exc: Optional[Exception] = None
        for attempt in range(2):
            conn = self._connect()
            try:
                conn.request(method, full_path, body=body_bytes, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                return int(resp.status), raw, resp_headers
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError) as exc:
                last_exc = exc
                self.close()
                if attempt == 0:
                    continue
                raise
            except Exception:
                self.close()
                raise
        raise last_exc or RuntimeError("HTTP request failed")


def is_loopback_host(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


# Hostnames that must never be load-tested, checked before any socket is opened.
PRODUCTION_HOST_DENYLIST = frozenset(
    {
        "balancewhiz.com",
        "www.balancewhiz.com",
        "api.balancewhiz.com",
        "family-cash-flow-api.onrender.com",
    }
)
SYNTHETIC_EMAIL_LOCAL_PREFIX = "perf-"
STAGING_OPT_IN_FLAG = "--confirm-staging-only"


def assert_remote_host_is_staging(base_url: str) -> None:
    """Offline hostname gate for non-loopback targets (runs before any network I/O)."""
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https":
        raise RuntimeError("Remote targets must use https.")
    if not host:
        raise RuntimeError("Target URL has no hostname.")
    if host in PRODUCTION_HOST_DENYLIST:
        raise RuntimeError(f"Refusing production hostname: {host}")
    if "staging" not in host:
        raise RuntimeError(f"Refusing host without a 'staging' label: {host}")


def assert_synthetic_email(email: str) -> None:
    """Remote runs must use a team-owned synthetic account (local part starts with 'perf-')."""
    local, _, domain = (email or "").strip().lower().partition("@")
    if not local or not domain:
        raise RuntimeError("BW_TEST_EMAIL must be a full synthetic account email.")
    if not local.startswith(SYNTHETIC_EMAIL_LOCAL_PREFIX):
        raise RuntimeError(
            f"Refusing non-synthetic account: local part must start with {SYNTHETIC_EMAIL_LOCAL_PREFIX!r}."
        )


def verify_target_safety(
    base_url: str,
    *,
    allow_local: bool,
    require_writes: bool,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Validate /api/debug/public-config before any load test runs."""
    local = is_loopback_host(base_url)
    if local and not allow_local:
        raise RuntimeError("Loopback target requires --allow-local.")
    if not local:
        assert_remote_host_is_staging(base_url)

    sess = SyncHttpSession(base_url, timeout_s=timeout_s)
    try:
        status, raw, _ = sess.request("GET", "/api/debug/public-config")
    finally:
        sess.close()
    if status != 200:
        raise RuntimeError(f"Safety check failed: GET /api/debug/public-config returned HTTP {status}")
    cfg = json.loads(raw.decode("utf-8"))

    if local:
        if cfg.get("stripe_mode") == "live":
            raise RuntimeError("Refusing to run: local target has live Stripe key configured.")
        if cfg.get("database_host_kind") == "neon" and not cfg.get("isolated_from_production"):
            raise RuntimeError("Refusing to run: target reports non-isolated Neon database.")
        return cfg

    # Strict remote staging checks
    errors: list[str] = []
    if cfg.get("deployment") != "staging":
        errors.append(f"deployment={cfg.get('deployment')!r} (expected 'staging')")
    if cfg.get("isolated_from_production") is not True:
        errors.append(f"isolated_from_production={cfg.get('isolated_from_production')!r} (expected True)")
    if cfg.get("stripe_mode") == "live":
        errors.append("stripe_mode='live' (must never be live)")
    if require_writes and cfg.get("writes_enabled") is not True:
        errors.append(f"writes_enabled={cfg.get('writes_enabled')!r} (writes disabled on target)")
    db_name = str(cfg.get("database_name") or "").lower()
    if "prod" in db_name and "staging" not in db_name:
        errors.append(f"suspicious database_name={db_name!r}")
    if errors:
        raise RuntimeError("SAFETY GATE REFUSED REMOTE TARGET: " + "; ".join(errors))
    return cfg


def unlock_staging_and_login(
    base_url: str,
    *,
    staging_password: str,
    email: str,
    password: str,
    bearer_token: str,
    timeout_s: float = 30.0,
) -> tuple[dict[str, str], int, Optional[int], Optional[int]]:
    """Obtain staging pass (if needed), auth token, primary family_id, account_id, category_id."""
    sess = SyncHttpSession(base_url, timeout_s=timeout_s)
    headers: dict[str, str] = {}
    try:
        if not is_loopback_host(base_url):
            st, raw, _ = sess.request("GET", "/api/staging/access")
            if st == 200:
                info = json.loads(raw.decode("utf-8"))
                if info.get("mode") == "password" and not info.get("pass_valid"):
                    if not staging_password:
                        raise RuntimeError(
                            "Target requires the staging access password in env BW_STAGING_PASSWORD."
                        )
                    st2, raw2, _ = sess.request(
                        "POST", "/api/staging/access", json_body={"password": staging_password}
                    )
                    if st2 != 200:
                        raise RuntimeError(f"Staging password unlock failed: HTTP {st2} {raw2.decode(errors='replace')}")
                    headers["X-Staging-Access"] = json.loads(raw2.decode("utf-8"))["pass"]
        elif staging_password:
            st2, raw2, _ = sess.request(
                "POST", "/api/staging/access", json_body={"password": staging_password}
            )
            if st2 == 200:
                headers["X-Staging-Access"] = json.loads(raw2.decode("utf-8"))["pass"]

        token = bearer_token.strip()
        if not token:
            if not email or not password:
                raise RuntimeError("Set BW_BEARER_TOKEN, or both BW_TEST_EMAIL and BW_TEST_PASSWORD.")
            st, raw, _ = sess.request(
                "POST",
                "/api/auth/login",
                headers=headers,
                json_body={"email": email, "password": password, "keep_me_logged_in": False},
            )
            if st != 200:
                raise RuntimeError(f"Login failed: HTTP {st} {raw.decode(errors='replace')}")
            token = str(json.loads(raw.decode("utf-8")).get("access_token") or "")
            if not token:
                raise RuntimeError("Login returned no access_token.")
        headers["Authorization"] = f"Bearer {token}"

        st, raw, _ = sess.request("GET", "/api/families", headers=headers)
        if st != 200:
            raise RuntimeError(f"GET /api/families failed: HTTP {st}")
        fams = json.loads(raw.decode("utf-8"))
        if not fams:
            raise RuntimeError("User has no families.")
        family_id = int(fams[0]["id"])

        st, raw, _ = sess.request("GET", f"/api/families/{family_id}/accounts", headers=headers)
        accounts = json.loads(raw.decode("utf-8")) if st == 200 else []
        account_id = int(accounts[0]["id"]) if accounts else None

        st, raw, _ = sess.request("GET", f"/api/families/{family_id}/categories", headers=headers)
        cats = json.loads(raw.decode("utf-8")) if st == 200 else []
        category_id = int(cats[0]["id"]) if cats else None

        return headers, family_id, account_id, category_id
    finally:
        sess.close()


def read_proc_sample(pid: int, prev_cpu: Optional[tuple[float, float]]) -> tuple[Optional[ProcSample], Optional[tuple[float, float]]]:
    try:
        status_text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, prev_cpu

    rss_kb = 0
    hwm_kb = 0
    threads = 0
    for line in status_text.splitlines():
        if line.startswith("VmRSS:"):
            rss_kb = int(line.split()[1])
        elif line.startswith("VmHWM:"):
            hwm_kb = int(line.split()[1])
        elif line.startswith("Threads:"):
            threads = int(line.split()[1])

    try:
        fds = len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        fds = -1

    # /proc/<pid>/stat: comm can contain spaces/parens, split after last ')'
    rparen = stat_text.rfind(")")
    fields = stat_text[rparen + 2 :].split()
    utime = int(fields[11])
    stime = int(fields[12])
    hz = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
    proc_cpu_s = (utime + stime) / float(hz)
    now = time.monotonic()

    cpu_pct = 0.0
    if prev_cpu is not None:
        dt = now - prev_cpu[0]
        if dt > 0:
            cpu_pct = ((proc_cpu_s - prev_cpu[1]) / dt) * 100.0

    return (
        ProcSample(
            ts=now,
            rss_mb=round(rss_kb / 1024.0, 2),
            hwm_mb=round(hwm_kb / 1024.0, 2),
            threads=threads,
            fds=fds,
            cpu_pct=round(cpu_pct, 1),
        ),
        (now, proc_cpu_s),
    )


def build_month_list(anchor: date, count: int) -> list[str]:
    out: list[str] = []
    y, m = anchor.year, anchor.month
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * pct
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def summarize_samples(samples: list[Sample], wall_s: float) -> dict[str, Any]:
    by_ep: dict[str, list[Sample]] = {}
    for s in samples:
        by_ep.setdefault(f"{s.method} {s.endpoint}", []).append(s)

    def _stats(rows: list[Sample]) -> dict[str, Any]:
        lats = sorted(r.ms for r in rows)
        n = len(rows)
        errs = sum(1 for r in rows if r.status >= 400 or r.error)
        s5xx = sum(1 for r in rows if r.status >= 500)
        s409 = sum(1 for r in rows if r.status == 409)
        tos = sum(1 for r in rows if r.is_timeout)
        return {
            "count": n,
            "errors": errs,
            "error_rate_pct": round((errs / n) * 100.0, 2) if n else 0.0,
            "5xx": s5xx,
            "409": s409,
            "timeouts": tos,
            "timeout_rate_pct": round((tos / n) * 100.0, 2) if n else 0.0,
            "min_ms": round(min(lats), 2) if lats else 0.0,
            "p50_ms": round(statistics.median(lats), 2) if lats else 0.0,
            "p95_ms": round(percentile(lats, 0.95), 2) if lats else 0.0,
            "p99_ms": round(percentile(lats, 0.99), 2) if lats else 0.0,
            "max_ms": round(max(lats), 2) if lats else 0.0,
        }

    overall = _stats(samples)
    overall["wall_s"] = round(wall_s, 3)
    overall["rps"] = round(len(samples) / wall_s, 2) if wall_s > 0 else 0.0
    endpoints = {ep: _stats(rows) for ep, rows in sorted(by_ep.items())}
    return {"overall": overall, "endpoints": endpoints}


class JourneyRunner:
    def __init__(
        self,
        *,
        base_url: str,
        headers: dict[str, str],
        family_id: int,
        account_id: Optional[int],
        category_id: Optional[int],
        include_writes: bool,
        timeout_s: float,
        stop_p95_ms: float,
        max_5xx: int,
        max_net_errors: int,
    ) -> None:
        self.base_url = base_url
        self.headers = headers
        self.family_id = family_id
        self.account_id = account_id
        self.category_id = category_id
        self.include_writes = include_writes
        self.timeout_s = timeout_s
        self.stop_p95_ms = stop_p95_ms
        self.max_5xx = max_5xx
        self.max_net_errors = max_net_errors

    def _call(
        self,
        sess: SyncHttpSession,
        endpoint_label: str,
        method: str,
        path: str,
        json_body: Any = None,
    ) -> tuple[Sample, Any]:
        t0 = time.perf_counter()
        status = 0
        err = ""
        is_to = False
        parsed: Any = None
        out_bytes = 0
        try:
            status, raw, _ = sess.request(method, path, headers=self.headers, json_body=json_body)
            out_bytes = len(raw)
            if raw and status < 500:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
        except TimeoutError as exc:
            is_to = True
            err = f"TimeoutError: {exc}"
        except Exception as exc:
            msg = str(exc)
            if "timed out" in msg.lower():
                is_to = True
            err = f"{type(exc).__name__}: {msg[:160]}"
        ms = (time.perf_counter() - t0) * 1000.0
        return Sample(endpoint=endpoint_label, method=method, status=status, ms=ms, error=err, is_timeout=is_to, bytes_out=out_bytes), parsed

    def execute_journey_sync(
        self,
        sess: SyncHttpSession,
        vu_id: int,
        step_idx: int,
        should_stop: Any = None,
        on_sample: Any = None,
    ) -> list[Sample]:
        """One realistic user journey across bootstrap, forecast, reports, ledger, and optional writes."""
        fid = self.family_id
        today = date.today()
        cur_ym = f"{today.year:04d}-{today.month:02d}"
        months_3 = build_month_list(today, 3)
        months_6 = build_month_list(today, 6)
        r_start = (today - timedelta(days=90)).isoformat()
        r_end = today.isoformat()
        out: list[Sample] = []

        def emit(label: str, method: str, path: str, json_body: Any = None) -> tuple[bool, Any]:
            if should_stop is not None and should_stop():
                return False, None
            s, parsed = self._call(sess, label, method, path, json_body=json_body)
            out.append(s)
            if on_sample is not None:
                on_sample(s)
            if s.status == 409 or (should_stop is not None and should_stop()):
                return False, parsed
            return True, parsed

        # 1. Auth & Bootstrap
        for label, path in (
            ("/api/auth/me", "/api/auth/me"),
            ("/api/families", "/api/families"),
            ("/api/families/{id}/accounts", f"/api/families/{fid}/accounts"),
            ("/api/families/{id}/categories/tree", f"/api/families/{fid}/categories/tree"),
            ("/api/families/{id}/forecast-confidence", f"/api/families/{fid}/forecast-confidence"),
        ):
            ok, _ = emit(label, "GET", path)
            if not ok:
                return out

        # 2. Initial Calendar / Forecast load
        for label, path in (
            ("calendar-month-daily(pad=1)", f"/api/families/{fid}/calendar-month-daily?month={cur_ym}&mode=both&pad_months=1"),
            ("transactions(month)", f"/api/families/{fid}/transactions?month={cur_ym}"),
            ("expected-calendar(month)", f"/api/families/{fid}/expected-calendar?month={cur_ym}"),
            ("reconciled-days(month)", f"/api/families/{fid}/reconciled-days?month={cur_ym}"),
            ("verified-balances(month)", f"/api/families/{fid}/verified-balances?month={cur_ym}"),
            ("low-balance-first(5y)", f"/api/families/{fid}/low-balance-first?threshold=0&days=1825"),
        ):
            ok, _ = emit(label, "GET", path)
            if not ok:
                return out

        # 3. Month navigation (next month)
        next_ym = months_3[1]
        ok, _ = emit("calendar-month-daily(nav)", "GET", f"/api/families/{fid}/calendar-month-daily?month={next_ym}&mode=both")
        if not ok:
            return out

        # 4. Forecast chart period switch (alternates 3m / 6m on odd/even turns to mirror UI usage)
        chart_months = months_6 if (step_idx % 2 == 1) else months_3
        chart_label = f"forecast-chart({len(chart_months)}m)-month"
        for ym in chart_months:
            ok, _ = emit(chart_label, "GET", f"/api/families/{fid}/calendar-month-daily?month={ym}&mode=both")
            if not ok:
                return out

        # 5. Reports & projection
        ok, _ = emit(
            "reports/category-totals(90d)",
            "GET",
            f"/api/families/{fid}/reports/category-totals?start_date={r_start}&end_date={r_end}&mode=actual_plus_estimated",
        )
        if not ok:
            return out
        ok, _ = emit("projection(365d)", "GET", f"/api/families/{fid}/projection?days=365")
        if not ok:
            return out

        # 6. Transaction ledger (default + sparse search + cursor page)
        ok, led = emit("transaction-ledger(default)", "GET", f"/api/families/{fid}/transaction-ledger?limit=50")
        if not ok:
            return out
        if isinstance(led, dict) and led.get("next_cursor"):
            qs = urlencode({"limit": 50, "cursor": led["next_cursor"]})
            ok, _ = emit("transaction-ledger(cursor)", "GET", f"/api/families/{fid}/transaction-ledger?{qs}")
            if not ok:
                return out
        ok, _ = emit("transaction-ledger(q=Coffee)", "GET", f"/api/families/{fid}/transaction-ledger?q=Coffee&limit=50")
        if not ok:
            return out

        # 7. Reimbursements read
        ok, _ = emit("reimbursements(GET)", "GET", "/api/reimbursements")
        if not ok:
            return out

        # 8. Optional isolated write-edit-delete roundtrip (safe synthetic tag, cleaned up immediately)
        if self.include_writes:
            tx_date = today.isoformat()
            ok, created = emit(
                "transactions(POST)",
                "POST",
                f"/api/families/{fid}/transactions",
                json_body={
                    "date": tx_date,
                    "description": f"bw-perf-vu{vu_id}-{step_idx}",
                    "kind": "expense",
                    "amount": "12.34",
                    "category_id": self.category_id,
                    "reimbursable": False,
                },
            )
            if isinstance(created, dict) and created.get("id"):
                tx_id = int(created["id"])
                if ok:
                    ok, _ = emit(
                        "transactions(PUT)",
                        "PUT",
                        f"/api/families/{fid}/transactions/{tx_id}",
                        json_body={
                            "date": tx_date,
                            "description": f"bw-perf-vu{vu_id}-{step_idx}-upd",
                            "kind": "expense",
                            "amount": "12.99",
                            "category_id": self.category_id,
                            "reimbursable": False,
                        },
                    )
                # Always attempt cleanup delete even if stopping
                s_del, _ = self._call(sess, "transactions(DELETE)", "DELETE", f"/api/families/{fid}/transactions/{tx_id}")
                out.append(s_del)
                if on_sample is not None:
                    on_sample(s_del)

        return out


async def run_stage(
    runner: JourneyRunner,
    *,
    vus: int,
    duration_s: float,
    iterations_per_vu: int,
    server_pid: Optional[int],
    executor: ThreadPoolExecutor,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    samples: list[Sample] = []
    proc_samples: list[ProcSample] = []
    stop_event = asyncio.Event()
    import threading
    thread_stop = threading.Event()
    abort_reason: Optional[str] = None
    consecutive_net_errors = 0
    total_5xx = 0
    thread_lock = threading.Lock()
    deadline = time.monotonic() + duration_s if duration_s > 0 else float("inf")

    def on_sample_sync(s: Sample) -> None:
        nonlocal consecutive_net_errors, total_5xx, abort_reason
        with thread_lock:
            samples.append(s)
            if s.status == 409 and not abort_reason:
                abort_reason = f"HTTP 409 safety stop triggered on {s.method} {s.endpoint}"
                thread_stop.set()
                loop.call_soon_threadsafe(stop_event.set)
                return
            if s.status >= 500:
                total_5xx += 1
            if s.error:
                consecutive_net_errors += 1
            else:
                consecutive_net_errors = 0
            if runner.max_5xx > 0 and total_5xx >= runner.max_5xx and not abort_reason:
                abort_reason = f"5xx limit reached ({total_5xx} >= {runner.max_5xx})"
                thread_stop.set()
                loop.call_soon_threadsafe(stop_event.set)
            elif runner.max_net_errors > 0 and consecutive_net_errors >= runner.max_net_errors and not abort_reason:
                abort_reason = f"Consecutive network errors ({consecutive_net_errors} >= {runner.max_net_errors})"
                thread_stop.set()
                loop.call_soon_threadsafe(stop_event.set)
            elif runner.stop_p95_ms > 0 and len(samples) >= 20 and not abort_reason:
                recent = sorted(r.ms for r in samples[-100:])
                p95 = percentile(recent, 0.95)
                if p95 > runner.stop_p95_ms:
                    abort_reason = f"Rolling P95 {p95:.1f} ms exceeded stop limit {runner.stop_p95_ms:.1f} ms"
                    thread_stop.set()
                    loop.call_soon_threadsafe(stop_event.set)

    def should_stop_sync() -> bool:
        return thread_stop.is_set() or time.monotonic() >= deadline

    async def vu_worker(vu_id: int) -> None:
        sess = SyncHttpSession(runner.base_url, timeout_s=runner.timeout_s)
        step = 0
        try:
            while not should_stop_sync():
                if iterations_per_vu > 0 and step >= iterations_per_vu:
                    break
                await loop.run_in_executor(
                    executor,
                    runner.execute_journey_sync,
                    sess,
                    vu_id,
                    step,
                    should_stop_sync,
                    on_sample_sync,
                )
                step += 1
        finally:
            await loop.run_in_executor(executor, sess.close)

    async def proc_monitor() -> None:
        if not server_pid:
            return
        prev_cpu = None
        while not stop_event.is_set():
            ps, prev_cpu = read_proc_sample(server_pid, prev_cpu)
            if ps is not None:
                proc_samples.append(ps)
            await asyncio.sleep(0.5)

    t_start = time.perf_counter()
    mon_task = asyncio.create_task(proc_monitor())
    workers = [asyncio.create_task(vu_worker(i + 1)) for i in range(vus)]
    await asyncio.gather(*workers)
    stop_event.set()
    await mon_task
    wall_s = time.perf_counter() - t_start

    summary = summarize_samples(samples, wall_s)
    summary["vus"] = vus
    summary["aborted"] = bool(abort_reason)
    summary["abort_reason"] = abort_reason
    if proc_samples:
        summary["server_resources"] = {
            "samples": len(proc_samples),
            "rss_start_mb": proc_samples[0].rss_mb,
            "rss_max_mb": max(p.rss_mb for p in proc_samples),
            "hwm_max_mb": max(p.hwm_mb for p in proc_samples),
            "threads_max": max(p.threads for p in proc_samples),
            "fds_max": max(p.fds for p in proc_samples),
            "cpu_pct_avg": round(statistics.mean(p.cpu_pct for p in proc_samples[1:]) if len(proc_samples) > 1 else 0.0, 1),
            "cpu_pct_max": max(p.cpu_pct for p in proc_samples),
        }
    return summary


async def main_async(args: argparse.Namespace) -> int:
    base_url = args.base_url.rstrip("/")
    staging_password = os.environ.get("BW_STAGING_PASSWORD", "")
    email = os.environ.get("BW_TEST_EMAIL", "")
    password = os.environ.get("BW_TEST_PASSWORD", "")
    bearer_token = os.environ.get("BW_BEARER_TOKEN", "")
    if not is_loopback_host(base_url):
        assert_remote_host_is_staging(base_url)
        if not args.confirm_staging_only:
            raise RuntimeError(f"Remote targets require the explicit opt-in flag {STAGING_OPT_IN_FLAG}.")
        assert_synthetic_email(email)
    cfg = verify_target_safety(
        base_url,
        allow_local=args.allow_local,
        require_writes=args.include_writes,
        timeout_s=args.timeout_s,
    )
    print(
        f"[safety-ok] target={base_url} deployment={cfg.get('deployment')} "
        f"db={cfg.get('database_host_kind')}:{cfg.get('database_name')} "
        f"stripe={cfg.get('stripe_mode')} isolated={cfg.get('isolated_from_production')}",
        file=sys.stderr,
    )

    headers, family_id, account_id, category_id = unlock_staging_and_login(
        base_url,
        staging_password=staging_password,
        email=email,
        password=password,
        bearer_token=bearer_token,
        timeout_s=args.timeout_s,
    )

    vu_levels = [int(x.strip()) for x in args.vus.split(",") if x.strip()]
    for v in vu_levels:
        if v < 1 or v > args.max_vus:
            raise ValueError(f"Requested VU level {v} outside [1, {args.max_vus}]")

    runner = JourneyRunner(
        base_url=base_url,
        headers=headers,
        family_id=family_id,
        account_id=account_id,
        category_id=category_id,
        include_writes=args.include_writes,
        timeout_s=args.timeout_s,
        stop_p95_ms=args.stop_p95_ms,
        max_5xx=args.max_5xx,
        max_net_errors=args.max_net_errors,
    )

    max_workers = max(16, max(vu_levels) * 2)
    stages: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for idx, v in enumerate(vu_levels):
            if idx > 0 and args.ramp_pause_s > 0:
                await asyncio.sleep(args.ramp_pause_s)
            print(f"[stage] running vus={v} duration_s={args.duration_s} iters={args.iterations} ...", file=sys.stderr)
            res = await run_stage(
                runner,
                vus=v,
                duration_s=args.duration_s,
                iterations_per_vu=args.iterations,
                server_pid=args.server_pid,
                executor=executor,
            )
            stages.append(res)
            ov = res["overall"]
            print(
                f"[stage-done] vus={v} reqs={ov['count']} rps={ov['rps']} "
                f"p50={ov['p50_ms']}ms p95={ov['p95_ms']}ms max={ov['max_ms']}ms "
                f"err={ov['error_rate_pct']}% aborted={res['aborted']} ({res['abort_reason']})",
                file=sys.stderr,
            )
            if res["aborted"]:
                break

    payload = {
        "base_url": base_url,
        "public_config": {
            "deployment": cfg.get("deployment"),
            "database_host_kind": cfg.get("database_host_kind"),
            "database_name": cfg.get("database_name"),
            "stripe_mode": cfg.get("stripe_mode"),
            "isolated_from_production": cfg.get("isolated_from_production"),
        },
        "family_id": family_id,
        "include_writes": args.include_writes,
        "stages": stages,
    }
    text_out = json.dumps(payload, indent=2)
    if args.out:
        Path(args.out).write_text(text_out + "\n", encoding="utf-8")
    else:
        print(text_out)
    return 1 if any(s["aborted"] for s in stages) else 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="BalanceWhiz staging-safe performance & concurrency harness")
    p.add_argument("--base-url", required=True, help="Target API base URL: a staging https host, or loopback with --allow-local")
    p.add_argument("--allow-local", action="store_true", help="Required to run against loopback URLs")
    p.add_argument(
        "--confirm-staging-only",
        action="store_true",
        help="Explicit opt-in required for any non-loopback target; host must still pass the staging gate",
    )
    p.add_argument("--vus", default="1,5,10", help="Comma-separated VU ramp levels (e.g. 1,5,10,25,50)")
    p.add_argument("--max-vus", type=int, default=50, help="Hard upper cap on VUs")
    p.add_argument("--duration-s", type=float, default=20.0, help="Seconds per VU stage (0 = use --iterations only)")
    p.add_argument("--iterations", type=int, default=0, help="Max journeys per VU (0 = unbounded within duration)")
    p.add_argument("--ramp-pause-s", type=float, default=2.0, help="Pause between VU stages")
    p.add_argument("--timeout-s", type=float, default=30.0, help="Per-request socket timeout seconds")
    p.add_argument("--stop-p95-ms", type=float, default=DEFAULT_STOP_P95_MS, help="Abort stage if rolling P95 exceeds ms (0 = disabled)")
    p.add_argument("--max-5xx", type=int, default=DEFAULT_MAX_5XX, help="Abort stage after N 5xx responses (0 = disabled)")
    p.add_argument("--max-net-errors", type=int, default=DEFAULT_MAX_NET_ERRORS, help="Abort stage after N consecutive network errors")
    p.add_argument("--include-writes", action="store_true", help="Include isolated tx create/edit/delete write cycle")
    p.add_argument("--server-pid", type=int, default=None, help="Optional local server PID for /proc RSS/CPU monitoring")
    p.add_argument("--out", default="", help="Optional JSON output path")
    return p.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async(parse_args())))
