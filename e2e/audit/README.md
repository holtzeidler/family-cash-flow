# Failure and scaling audit (local only)

`failure_audit.py` is a repeatable Playwright runner for two audit phases. It is a measurement tool, not a pytest regression suite: it has no `test_` prefix, lives outside `e2e/tests`, and is not collected by `pytest`.

- **Phase 2 (browser scaling)**: `/calendar` load waterfall (requests, bytes, `renderCalendar` passes), Forecast chart period switches, Transactions search latency, Reports toggles, and trace/DOM/heap growth over 20 navigation cycles. Uses a minimal account and a synthetic 2,200-transaction account.
- **Phase 4 (fault injection and recovery)**: API 500s on `/transactions`, `/expected-calendar`, `/calendar-month-daily`; `/api/auth/me` bootstrap failure; slow and hung requests; offline and reconnect; 401 mid-session; rapid-switch races; double-click submits; automatic POST retry after a dropped response (`apiRequest()` and `signup.js`); multi-tab logout and storage; error-message leakage.

## Safety

- Target is fixed to `http://127.0.0.1:8765`, the same disposable server used by `scripts/run-balancewhiz-smoke.sh`. There is no flag or environment variable to point it at staging or production, and the script exits if the origin is not loopback.
- It starts its own API with `e2e/run_smoke_server.py` (fresh SQLite under `e2e/.smoke-run`, no Stripe, no email, `ENV=development`) and then checks `/api/debug/public-config` to confirm SQLite smoke database, no Stripe, no email delivery, and not production before running any test.
- Accounts are `bw-smoke-*@example.com` bot accounts created through the existing `seed_smoke.py` helpers. No real mailboxes, credentials, or tokens are stored in the script; access tokens are issued at run time and are not written to the results file.
- The script writes directly to SQLite only through `smoke_guard.smoke_db_path()`, which refuses any file not named `balancewhiz-smoke*` inside `e2e/.smoke-run`.
- It does not modify application code. Some tests intentionally return 500/401 responses or drop responses through Playwright routing in the browser; the real server is never altered.
- Do not run it while another smoke run is using port 8765. If you re-run immediately, wait up to about a minute for the port to leave `TIME_WAIT`.

## Run

From the repo root, using the same virtualenv as the smoke suite (created on first `scripts/run-balancewhiz-smoke.sh` run):

```bash
e2e/.venv/bin/python e2e/audit/failure_audit.py --phase2
e2e/.venv/bin/python e2e/audit/failure_audit.py --phase4
e2e/.venv/bin/python e2e/audit/failure_audit.py --all
```

`--phase4-tail` runs only tests 4.9 to 4.12 and reuses `e2e/.smoke-run/audit/audit_phase4_partial.json` written by an earlier `--phase4` run.

Phase 4 includes real 35s, 68s, and 33s waits, so a full `--phase4` run takes several minutes. A system Chrome is used when found on `PATH`; otherwise Playwright's own Chromium is used (`e2e/.venv/bin/playwright install chromium`).

## Output

Results go to `e2e/.smoke-run/audit/audit_results.json` (gitignored) and the server log to `e2e/.smoke-run/audit-server.log`. Each Phase 4 entry records observed UI state, request counts, SQLite row counts, console errors, and page errors. Findings are classified in the audit report as confirmed defect (code-verified), reproducible failure (observed in a run), or theoretical risk.

Some Phase 4 sub-checks depend on environment: for example the billing buttons are hidden because the smoke server has Stripe disabled, and some month-navigation checks can hit the client month cache. Treat a result field that says the control was not visible or not triggered as "not exercised", not as a pass.
