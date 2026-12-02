# Performance audit tools

Audit tooling only. Nothing here changes application code, and nothing runs in CI or on deploy.

| File | Purpose |
| --- | --- |
| `perf_load_test.py` | Stdlib-only HTTP load/concurrency runner. Targets loopback (`--allow-local`) or a **staging** host. |
| `perf_local_bench.py` | Local benchmark: seeds disposable SQLite DBs, starts loopback-only uvicorn, measures latency, concurrency ramps and an event-loop probe. Never touches a remote host. |

SQLite is not Neon Postgres. Local numbers show relative cost and event-loop behavior, not production latency.

## Safety gates in `perf_load_test.py`

Remote targets are refused unless all of these hold. The first three are checked offline, before any socket opens.

1. `--confirm-staging-only` is passed (explicit opt-in).
2. The URL is `https`, the host is not a known production host (`balancewhiz.com`, `www.balancewhiz.com`, `api.balancewhiz.com`, `family-cash-flow-api.onrender.com`) and contains a `staging` label.
3. `BW_TEST_EMAIL` is a synthetic account whose local part starts with `perf-`.
4. `GET /api/debug/public-config` reports `deployment == "staging"`, `isolated_from_production == true`, `stripe_mode != "live"`, and (for `--include-writes`) `writes_enabled == true`.

Loopback targets need `--allow-local` and are refused if they report a live Stripe key or a non-isolated Neon database.

Read-only by default. `--include-writes` adds an isolated create/edit/delete cycle. The runner aborts a stage on rolling P95 above `--stop-p95-ms`, more than `--max-5xx` server errors, or consecutive network errors. VUs are capped by `--max-vus` (default 50).

## Credentials: environment variables only

There are no credential CLI flags, because argv is visible in `ps` and shell history.

| Variable | Meaning |
| --- | --- |
| `BW_TEST_EMAIL` | Synthetic account email, e.g. `perf-synthetic@<team-owned-domain>` |
| `BW_TEST_PASSWORD` | Password of that account |
| `BW_BEARER_TOKEN` | Optional pre-issued JWT, used instead of email/password |
| `BW_STAGING_PASSWORD` | Staging access password, only if staging is in password mode |

Never commit values, paste them in chat or tickets, or put them in output files. The runner does not write credentials to its output.

## Provisioning the synthetic staging account

Use the normal signup flow in the staging UI with a team-owned address (for example a shared mailbox alias such as `perf-synthetic@<team-owned-domain>`; the local part must start with `perf-`). If staging is in allowlist mode, a staging admin adds that address to the allowlist through the normal configuration process. Do not share `DATABASE_URL` or `MAINT_TOKEN` to create accounts, and do not reuse a real person's account.

## Example (staging, read-only)

```bash
export BW_TEST_EMAIL='perf-synthetic@<team-owned-domain>'
export BW_TEST_PASSWORD='<from team password manager>'
export BW_STAGING_PASSWORD='<only if required>'
python3 scripts/perf_load_test.py \
  --base-url https://<staging-api-host> --confirm-staging-only \
  --vus 1,5,10 --duration-s 20 --out perf-staging.json
```

Start at 1 VU and ramp slowly. Render free-tier services cold-start, so the first request can take 40s or more. Run staging tests only with Holt's approval, and never against production.

## Local benchmark

```bash
python3 scripts/perf_local_bench.py
```

Optional: `BW_PERF_DEPS_DIR` for extra site-packages, `BW_PERF_WORK_DIR` for the work directory. The JWT secret and bench password are generated randomly per run. Results go to `results.json` in the work directory (a fresh temp dir by default).
