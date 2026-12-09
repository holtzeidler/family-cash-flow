# Staging environment

Use staging to try changes with real deploy mechanics (static build, API, cookies, CORS) **before** they reach production users on [balancewhiz.com](https://balancewhiz.com).

## Architecture

| | Production | Staging |
|---|------------|---------|
| **Branch** | `main` | `staging` |
| **Frontend** | GitHub Pages (`balancewhiz.com`) | Render static site `family-cash-flow-web-staging` |
| **API** | Render `family-cash-flow-api` | Render `family-cash-flow-api-staging` |
| **Database** | Neon production (`ep-ancient-union-…`) | Separate **Neon staging project** (test accounts only) |
| **Frontend build secret** | `API_BASE` | `API_BASE_STAGING` |

GitHub Pages supports **one** live site per repo, so staging frontend lives on Render. Production stays on GitHub Pages + Render API (unchanged).

## One-time setup

### 1. Create the `staging` branch

```bash
git checkout main
git pull
git checkout -b staging
git push -u origin staging
```

Keep `staging` as a long-lived branch. Merge feature branches into `staging` first, then `staging` → `main` when ready.

### 2. Sync Render blueprint

`render.yaml` defines production API (`main`), staging API + DB (`staging`), and staging static frontend (`staging`).

In [Render Dashboard](https://dashboard.render.com/):

1. **Blueprint** → Sync / apply from this repo (or add services manually from `render.yaml`).
2. Confirm three web services and one staging database exist.
3. **Do not** point staging API at the production `DATABASE_URL`.

### 3. Staging API environment variables

On **`family-cash-flow-api-staging`**, set (in addition to blueprint defaults):

| Variable | Example / notes |
|----------|-----------------|
| `ENV` | `production` (needed for cross-origin auth cookies with static hosting) |
| `CORS_ORIGINS` | Staging frontend origin only, e.g. `https://staging.balancewhiz.com` (no path). Must be **`CORS_ORIGINS`** (plural) — `CORS_ORIGIN` is ignored. |
| `APP_PUBLIC_BASE_URL` | Same as staging frontend URL (invite/reset links) |
| `JWT_SECRET` | Generate a new secret (do not reuse production) |
| `DATABASE_URL` | Pooled URL of the separate **Neon staging project**. Never production (`ep-ancient-union-…`) and never the retired staging branch (`ep-polished-boat-…`, which held a copy of production data). Set the same value on `family-cash-flow-trial-reminders-staging`. |
| `PRODUCTION_DATABASE_HOST` | `ep-ancient-union-and21kx9-pooler` — staging refuses to start if `DATABASE_URL` matches this host, pooled or direct. |
| `STAGING_DATABASE_HOST` | The staging project's endpoint ID, without `-pooler` (Neon → staging project → Branches → Computes). Staging starts only when `DATABASE_URL` matches it (or a database whose name includes `staging`). The retired `ep-polished-boat-…` host is always refused, even if this variable still names it. |
| `STAGING_AUTH_EMAIL_ALLOWLIST` | Comma-separated **test-only** emails allowed to register/login on staging (e.g. `you+staging@gmail.com`). Production accounts are rejected even if the staging DB was copied from prod. Ignored while `STAGING_ACCESS_PASSWORD` is set. |
| `STAGING_ACCESS_PASSWORD` | Optional. One shared staging password that replaces the allowlist (see **Staging password mode** below). Unset keeps the allowlist. Ignored outside staging. Never commit or log the value. |
| `RESEND_API_KEY` | Already set on staging. Used by the Resend SDK. Never commit or log the value. Temporary `POST /api/platform/email-test?template=welcome` (platform admin) previews a transactional template only to `tracy@balancewhiz.com`. Preview/test CTAs use `https://balancewhiz.com` (not staging) so Microsoft does not treat the send as phishing. Real transactional mail still uses `APP_PUBLIC_BASE_URL`. Use `template=design` for the generic design preview, `template=trial-ending` for the 3-day trial reminder, `template=plan-monthly` or `template=plan-annual` for the plan-selection confirmation, or `template=annual-renewal` for the annual renewal reminder, or `template=payment-failed-monthly` or `template=payment-failed-annual` for a failed payment, or `template=cancel-monthly` or `template=cancel-annual` for a scheduled cancellation, or `template=trial-expired` for a trial that ended without a plan,     or `template=subscription-ended` for a subscription Stripe ended after unpaid retries, or `template=reactivate-resumed` or `template=reactivate-restored` for the two reactivation confirmations, or `template=payment-method-updated` for a saved payment method change. Those previews do not run the reminder job, expire an account, fail a Stripe payment, cancel a subscription, charge a card, change a Stripe subscription, or update a payment method. The job is the staging cron `family-cash-flow-trial-reminders-staging` (twice a day). It sends the 3-day trial reminder and the 7-day annual renewal reminder, emails only addresses on `STAGING_AUTH_EMAIL_ALLOWLIST`, and refuses the production database. The annual reminder reads the Stripe renewal amount and date; the cron needs `STRIPE_SECRET_KEY` (same key as the staging API, not committed). |
| `TRANSACTIONAL_REPLY_TO` | Optional. Defaults to `support@balancewhiz.com` (the public contact mailbox). Replies to transactional mail go here, not to the sender address. |
| `RESEND_FROM` | Not needed for product email on staging. Staging's Resend key belongs to the team that owns `updates.balancewhiz.com`, so the shared email service always sends staging mail from `BalanceWhiz <notifications@updates.balancewhiz.com>`. Production sends from its `RESEND_FROM`. |

Copy optional mail/contact vars from production only if you want staging to send real email (usually skip for staging).

**Manual API service:** set **Dockerfile Path** to `backend/Dockerfile` (not repo-root `Dockerfile`).

### 4. Staging static site (`family-cash-flow-web-staging`)

After the staging API is live, set:

| Variable | Value |
|----------|--------|
| `API_BASE` | Staging API root, e.g. `https://family-cash-flow-api-staging.onrender.com` (no trailing slash) |

**Build command:** `chmod +x scripts/build-frontend-static.sh && ./scripts/build-frontend-static.sh public-staging`  
**Publish directory:** `public-staging`  
**Branch:** `staging`

Render runs `scripts/build-frontend-static.sh` on each `staging` push. Staging builds use a **chart-line favicon** (not the production **Bw** logo) so browser tabs are easy to tell apart.

Regenerate staging favicons after editing `frontend/assets/staging-favicon.svg`:

```bash
.venv-favicon/bin/python scripts/generate-staging-favicons.py
# or: python3 scripts/generate-staging-favicons.py  (requires Pillow)
```

### 5. Custom domain: `staging.balancewhiz.com` (GoDaddy DNS)

**DNS registrar:** GoDaddy (same as production `balancewhiz.com`).

#### A. Add domain in Render first

1. [Render Dashboard](https://dashboard.render.com) → **`family-cash-flow-web-staging`**
2. **Settings** → **Custom Domains** → **Add Custom Domain**
3. Enter `staging.balancewhiz.com`
4. Copy the **CNAME target** Render shows (usually `family-cash-flow-web-staging.onrender.com` — use Render’s exact value)

#### B. Add CNAME in GoDaddy

1. Sign in at [godaddy.com](https://www.godaddy.com) → **My Products**
2. Find **balancewhiz.com** → **DNS** (or **Manage DNS**)
3. On the **DNS Records** tab, click **Add** (or **Add New Record**)
4. Fill in:

| Field | Value |
|--------|--------|
| **Type** | CNAME |
| **Name** | `staging` |
| **Value** | Paste Render’s CNAME target (e.g. `family-cash-flow-web-staging.onrender.com`) |
| **TTL** | 1 Hour (default is fine) |

5. **Save**
image.pngimage.pngimage.png
GoDaddy’s **Name** field is only the subdomain (`staging`), not the full `staging.balancewhiz.com`.

**Do not** use GoDaddy **Forwarding** for this — use a **DNS CNAME record** only.

#### C. Update staging API after DNS

On **`family-cash-flow-api-staging`** → **Environment**, set:

| Variable | Value |
|----------|--------|
| `CORS_ORIGINS` | `https://staging.balancewhiz.com` |
| `APP_PUBLIC_BASE_URL` | `https://staging.balancewhiz.com` |

Save and wait for redeploy. DNS + Render SSL often take **5–30 minutes**.

Verify DNS:

```bash
dig staging.balancewhiz.com CNAME +short
```

Verify CORS on the staging API (should show `cors_middleware_enabled: true`):

```bash
curl -s https://family-cash-flow-api-staging.onrender.com/api/debug/public-config
```

Then open `https://staging.balancewhiz.com/calendar/` and sign in with a **staging test account**.

### 6. GitHub Actions secrets

Create a GitHub **environment** named `staging` (Settings → Environments → New environment).

Add secrets (environment or repository level):

| Secret | Purpose |
|--------|---------|
| `API_BASE_STAGING` | Staging Render API URL — used by `.github/workflows/pages-staging.yml` to verify builds |
| `RENDER_DEPLOY_HOOK_STAGING_WEB` | Optional — Render deploy hook URL to re-deploy static site after CI build |

Production secret `API_BASE` is unchanged and still used only by `.github/workflows/pages.yml` on `main`.

### 7. Production API CORS (unchanged)

Production `CORS_ORIGINS` should list **production** frontend origins only (e.g. `https://balancewhiz.com`, `https://www.balancewhiz.com`). Do not add staging URLs to production API.

## Day-to-day workflow

**Default:** all new commits and deploys go to **`staging`** first. Only promote to production when you explicitly choose to (merge `staging` → `main`).

```
feature/my-change  →  PR into staging  →  test on staging URLs  →  PR staging → main  →  production deploy
```

1. Develop on a feature branch; open PR to **`staging`**.
2. Merge to `staging` → Render deploys staging API + static site; GitHub runs **Staging — build and verify frontend**.
3. Smoke-test staging (login, calendar balances, reconcile, Cash Outlook).
4. Open PR **`staging` → `main`**; merge when satisfied.
5. `main` push deploys production frontend (GitHub Pages) and production API (Render `main` branch).

### Hotfixes

For urgent production fixes: branch from `main`, fix, merge to `staging` for a quick check (optional but recommended), then merge to `main`.

## URLs (defaults after blueprint)

Replace with your Render service names if different:

- Staging app: `https://staging.balancewhiz.com` (Render default: `https://family-cash-flow-web-staging.onrender.com`)
- Staging API: `https://family-cash-flow-api-staging.onrender.com`
- Staging API docs: `https://family-cash-flow-api-staging.onrender.com/docs`
- Staging API config check: `https://family-cash-flow-api-staging.onrender.com/api/debug/public-config`

## Local development

Staging does not replace local dev:

```bash
cd backend && uvicorn app.main:app --reload --port 8000
# Open frontend with API pointing at localhost (or use existing local flow)
```

Use staging when you need to validate **deployed** behavior, not every edit.

## Auth and data isolation

Staging and production do **not** share login sessions:

- `staging.balancewhiz.com` and `balancewhiz.com` are different origins — `sessionStorage` and cookies do not sync.
- You must type email and password separately on each site.
- A production login on staging only works if that **user row exists in the staging database** (usually because `DATABASE_URL` points at production, or the staging DB was cloned from prod).

To keep environments separate:

1. **`DATABASE_URL`** on `family-cash-flow-api-staging` must use the staging database only (see troubleshooting below).
2. **`STAGING_AUTH_EMAIL_ALLOWLIST`** on the staging API — list only test addresses (e.g. `you+staging@gmail.com`). When set, production emails cannot register or sign in on staging, even on a copied database.
3. **`JWT_SECRET`** must differ from production (tokens are not interchangeable across APIs).

Sign in on staging with a **dedicated test account**, not your main production email.

### Staging password mode

Setting `STAGING_ACCESS_PASSWORD` on `family-cash-flow-api-staging` replaces the email allowlist with one shared password:

- Each browser asks once for the password (the **BalanceWhiz Staging** prompt). The API returns a signed pass that lasts 30 days; the browser keeps the pass, never the password.
- Every API request needs that pass, including requests from accounts that were already signed in. Without it the API answers 403, and the site shows the prompt again without signing the account out.
- After unlocking, any email can sign up (with email confirmation) and any staging account can sign in.
- Changing the password ends every existing pass; everyone enters the new password once.
- Wrong passwords: 10 per address per 15 minutes, and 100 across all addresses per 15 minutes, then the API answers 429.
- Lifecycle emails from the staging API go to any staging account. The staging cron keeps using the allowlist unless it also has `STAGING_ACCESS_PASSWORD`.
- To go back to the allowlist, delete `STAGING_ACCESS_PASSWORD` and redeploy. Do not use Render's **Rollback** button to reach a deploy from before the October database cutover; it restores the old environment variables.

`GET /api/staging/access` reports `mode` (`password` or `allowlist`) and whether the browser's pass is valid. It does not exist outside staging.

## Troubleshooting

| Symptom | Check |
|---------|--------|
| “We're having trouble connecting” on account setup | Staging API `/api/debug/public-config`: `cors_middleware_enabled` must be `true`. Fix `CORS_ORIGINS` (plural), not `CORS_ORIGIN`; redeploy and recheck. |
| Login works on prod, not staging | `CORS_ORIGINS` on staging API matches staging frontend origin exactly; `ENV=production` on staging API |
| `API_BASE` / `__API_BASE__` in browser | Re-deploy staging static site after setting `API_BASE` on Render |
| Staging shows production data | Staging API `DATABASE_URL` must be the separate Neon staging project, never **ep-ancient-union-…** or the retired **ep-polished-boat-…**. Platform Admin → Overview shows the connected host. |
| Staging deploy fails with "Staging refused to start" | `DATABASE_URL` is production or the retired staging branch, or `STAGING_DATABASE_HOST` doesn't match the staging project's endpoint ID. Render keeps the previous deploy running. |
| Production login works on staging | Set `STAGING_AUTH_EMAIL_ALLOWLIST` to test emails only; fix `DATABASE_URL` if prod data still appears |
| Staging password prompt keeps coming back | The password changed or the pass expired; enter the current password. If it never stops, check `GET /api/staging/access` on the staging API, and confirm the browser allows site storage. |
| Staging password prompt never appears | `STAGING_ACCESS_PASSWORD` is not set on the staging API, or the deploy that added it has not finished. `GET /api/staging/access` shows `"mode": "allowlist"`. |
| CI fails on `staging` push | GitHub secret `API_BASE_STAGING` set in `staging` environment |
| Login/signup sends you to production | Signup links must be relative (`/account-setup/`), not `https://balancewhiz.com/...` |
| Production broke after staging merge | Re-test on staging before `staging` → `main`; consider branch protection on `main` |

## Files

- `render.yaml` — production + staging Render services
- `.github/workflows/pages.yml` — production frontend (`main`)
- `.github/workflows/pages-staging.yml` — staging build verification + optional deploy hook
- `scripts/build-frontend-static.sh` — shared static frontend build (bakes `API_BASE`)

## Stripe Customer Portal (staging)

Portal sessions always return to `APP_PUBLIC_BASE_URL/settings/billing?portal=return` (server-built; not client-supplied). Do not inject CSS or JS into Stripe’s hosted portal.

Deep links from BalanceWhiz (when Customer Portal features are enabled in the Stripe Dashboard):

| BalanceWhiz action | Stripe `flow_data` |
|---|---|
| Update payment method | `payment_method_update` |
| Switch to annual / monthly | **Not the portal.** `POST /switch-billing-interval` updates the Stripe subscription immediately (`proration_behavior=none`, `billing_cycle_anchor=now`) so the customer is charged the full new price today and the billing cycle resets. |
| Cancel subscription | **Not the portal.** `POST /schedule-subscription-cancel` sets `cancel_at_period_end=true` and re-fetches Stripe. Access continues through the paid period end. |
| Keep my subscription | **Not the portal.** `POST /resume-subscription` clears the scheduled cancel so renewal resumes. |
| View invoices | standard portal homepage (Stripe has no invoice-history deep link) |

**Branding** (Dashboard → Settings → Billing → Customer portal): set BalanceWhiz name, logo, brand color, and support email. The “sandbox” badge is Stripe test-mode only and disappears in live mode. Hosted copy such as “Don’t cancel subscription” and the sidebar “Return to …” link prominence are **not** customizable via API — improve clarity in BalanceWhiz before/after the redirect instead. Do **not** enable customers to switch products/prices in the portal — monthly↔annual is handled in BalanceWhiz so Stripe cannot invoice both a prorated year and a full year.

