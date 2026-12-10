function getApiBase() {
  const b = window.API_BASE && window.API_BASE !== "__API_BASE__" ? window.API_BASE : "";
  return b.replace(/\/$/, "");
}

/**
 * Mode for the password-reset experience.
 *
 *   "beta-friendly"     — On any non-success response (network error, 5xx,
 *                         404 from a misrouted API, etc.) show the friendly
 *                         help card that nudges new users toward signup.
 *                         The submit path itself still calls the same neutral
 *                         backend endpoint, so we never *explicitly* reveal
 *                         whether an account exists — but the on-screen copy
 *                         and signup CTA are more helpful during onboarding.
 *
 *   "production-secure" — Always show a generic, neutral error message and
 *                         hide the help card entirely. Used once the product
 *                         is publicly listed and account enumeration matters.
 *
 * The default below can be overridden by setting `window.BW_RESET_MODE` in a
 * preceding script or via a build step.
 */
const BW_RESET_MODE =
  typeof window !== "undefined" && (window.BW_RESET_MODE === "production-secure" || window.BW_RESET_MODE === "beta-friendly")
    ? window.BW_RESET_MODE
    : "beta-friendly";

/**
 * Some HTTP detail strings come from upstream defaults (e.g. FastAPI's plain
 * "Not Found" or a CDN's "Bad Gateway"). We never want to surface those to a
 * user trying to reset their password — they sound alarming and broken.
 */
function _isGenericHttpDetail(detail) {
  const s = String(detail || "").trim().toLowerCase();
  return (
    s === "" ||
    s === "not found" ||
    s === "bad request" ||
    s === "internal server error" ||
    s === "service unavailable" ||
    s === "bad gateway" ||
    s === "gateway timeout" ||
    s === "method not allowed"
  );
}

const BW_API_ACCESS_TOKEN_KEY = "bw_api_access_token";
const BW_ACCOUNT_SETUP_DRAFT_KEY = "bw_account_setup_draft";
const BW_ONBOARDING_RECOVERY_PENDING_KEY = "bw_onboarding_recovery_pending";

function clearOnboardingDraftStorage() {
  try {
    sessionStorage.removeItem(BW_ACCOUNT_SETUP_DRAFT_KEY);
  } catch (_) {}
  try {
    localStorage.removeItem(BW_ACCOUNT_SETUP_DRAFT_KEY);
  } catch (_) {}
  try {
    sessionStorage.removeItem(BW_ONBOARDING_RECOVERY_PENDING_KEY);
  } catch (_) {}
  try {
    localStorage.removeItem(BW_ONBOARDING_RECOVERY_PENDING_KEY);
  } catch (_) {}
}

function readOnboardingDraftEmail() {
  let raw = "";
  try {
    raw = sessionStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
  } catch (_) {}
  if (!raw) {
    try {
      raw = localStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
    } catch (_) {}
  }
  if (!raw) return "";
  try {
    const parsed = JSON.parse(raw);
    return String(parsed && parsed.signupEmail ? parsed.signupEmail : "").trim().toLowerCase();
  } catch (_) {
    return "";
  }
}

function keepOnboardingDraftForLogin(email) {
  const loginEmail = String(email || "").trim().toLowerCase();
  const draftEmail = readOnboardingDraftEmail();
  if (draftEmail && loginEmail && draftEmail !== loginEmail) {
    clearOnboardingDraftStorage();
    return;
  }
  try {
    const sessionDraft = sessionStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
    const localDraft = localStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
    if (!sessionDraft && localDraft) sessionStorage.setItem(BW_ACCOUNT_SETUP_DRAFT_KEY, localDraft);
    if (sessionDraft && !localDraft) localStorage.setItem(BW_ACCOUNT_SETUP_DRAFT_KEY, sessionDraft);
  } catch (_) {}
}

function readStoredApiAccessToken() {
  try {
    const sessionToken = sessionStorage.getItem(BW_API_ACCESS_TOKEN_KEY);
    if (sessionToken && String(sessionToken).trim()) return String(sessionToken).trim();
  } catch (_) {}
  try {
    const persistentToken = localStorage.getItem(BW_API_ACCESS_TOKEN_KEY);
    if (persistentToken && String(persistentToken).trim()) return String(persistentToken).trim();
  } catch (_) {}
  return "";
}

function clearStoredApiAccessToken() {
  try {
    sessionStorage.removeItem(BW_API_ACCESS_TOKEN_KEY);
  } catch (_) {}
  try {
    localStorage.removeItem(BW_API_ACCESS_TOKEN_KEY);
  } catch (_) {}
}

function storeApiAccessToken(token, persistent) {
  clearStoredApiAccessToken();
  const value = String(token || "").trim();
  if (!value) return;
  try {
    sessionStorage.setItem(BW_API_ACCESS_TOKEN_KEY, value);
  } catch (_) {}
  if (!persistent) return;
  try {
    localStorage.setItem(BW_API_ACCESS_TOKEN_KEY, value);
  } catch (_) {}
}

function apiBearerAuthHeaders() {
  const t = readStoredApiAccessToken();
  if (t) return { Authorization: `Bearer ${t}` };
  return {};
}

async function request(path, method, body, { timeoutMs = 45000 } = {}) {
  const apiBase = getApiBase();
  const fullPath = `${apiBase}${path}`;
  const startedAt = Date.now();
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  let timeoutId = null;
  if (controller && timeoutMs > 0) {
    timeoutId = window.setTimeout(() => {
      try {
        controller.abort();
      } catch (_) {}
    }, timeoutMs);
  }
  try {
    const res = await fetch(fullPath, {
      method,
      headers: {
        ...apiBearerAuthHeaders(),
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      credentials: "include",
      body: body ? JSON.stringify(body) : undefined,
      signal: controller ? controller.signal : undefined,
    });
    let data = null;
    try {
      data = await res.json();
    } catch (_) {}
    return {
      ok: res.ok,
      status: res.status,
      data,
      elapsedMs: Date.now() - startedAt,
      networkError: null,
    };
  } catch (e) {
    const aborted = e && (e.name === "AbortError" || String(e.message || "").toLowerCase().includes("abort"));
    return {
      ok: false,
      status: null,
      data: null,
      elapsedMs: Date.now() - startedAt,
      networkError: aborted
        ? "The server is taking too long to respond. If this is your first visit in a while, wait a moment and try again."
        : (e && e.message) || "Network error",
    };
  } finally {
    if (timeoutId != null) window.clearTimeout(timeoutId);
  }
}

/** Retry only transient fetch failures (cold API wake-up, brief offline blips). */
async function requestWithRetry(path, method, body, { maxMs = 10000, minDelayMs = 400, onRetry } = {}) {
  const started = Date.now();
  let attempt = 0;
  while (true) {
    attempt += 1;
    const r = await request(path, method, body);
    if (r.ok) return r;
    if (!r.networkError) return r;
    const elapsed = Date.now() - started;
    if (elapsed >= maxMs) return r;
    if (typeof onRetry === "function") onRetry(attempt, elapsed);
    const delay = Math.min(1500, minDelayMs * attempt);
    await new Promise((res) => window.setTimeout(res, delay));
  }
}

function isTransientNetworkMessage(raw) {
  const norm = String(raw || "")
    .trim()
    .toLowerCase();
  return (
    norm.includes("failed to fetch") ||
    norm.includes("networkerror") ||
    norm.includes("network error") ||
    norm.includes("load failed") ||
    norm.includes("the internet connection appears to be offline")
  );
}

function friendlyNetworkMessage(raw) {
  if (isTransientNetworkMessage(raw)) {
    return "We're having trouble connecting. This often clears up in a moment—please try again.";
  }
  return "We hit a network issue. Please try again in a moment.";
}

function setCallout(el, msg, mode = "pending") {
  if (!el) return;
  el.textContent = msg || "";
  el.className = mode ? `callout callout--${mode}` : "callout";
  el.style.display = msg ? "block" : "none";
}

const SERVER_ERROR_MESSAGE =
  "Something went wrong on our end. Please try again in a minute. If it keeps happening, contact support@balancewhiz.com.";
const SESSION_NOT_READY_MESSAGE =
  "We couldn't finish signing you in on this device. Please try again, and make sure your browser allows cookies for this site.";
const SITE_UNAVAILABLE_MESSAGE =
  "BalanceWhiz is temporarily unavailable. Please try again in a few minutes.";

function logSessionNotReadyForDevs() {
  try {
    console.warn("[BalanceWhiz login] Login succeeded but the session was not visible to /api/auth/me.");
  } catch (_) {}
}

function readRequestedNextPath() {
  try {
    return new URLSearchParams(window.location.search || "").get("next") || "";
  } catch (_) {
    return "";
  }
}

async function readNeedsOnboarding() {
  try {
    const me = await request("/api/auth/me", "GET", null, { timeoutMs: 8000 });
    return !!(me.ok && me.data && me.data.needs_onboarding);
  } catch (_) {
    return false;
  }
}

function postLoginDestination(needsOnboarding) {
  if (typeof postLoginPath === "function") {
    return postLoginPath(!!needsOnboarding, readRequestedNextPath());
  }
  if (needsOnboarding) return "/account-setup/?resume=1";
  const raw = String(readRequestedNextPath() || "").trim();
  if (raw.startsWith("/") && !raw.startsWith("//") && !raw.includes("://")) return raw;
  return "/calendar";
}

async function goApp() {
  try {
    const t = sessionStorage.getItem("bw_invite_token");
    if (!t || !String(t).trim()) {
      window.location.href = postLoginDestination(await readNeedsOnboarding());
      return;
    }
    const enc = encodeURIComponent(String(t).trim());
    const inviteCheck = Promise.all([
      request("/api/auth/me", "GET", null, { timeoutMs: 12000 }),
      request(`/api/public/invites/by-token/${enc}`, "GET", null, { timeoutMs: 12000 }),
    ]);
    const timedOut = new Promise((resolve) => {
      window.setTimeout(() => resolve("timeout"), 12000);
    });
    const raced = await Promise.race([inviteCheck, timedOut]);
    if (raced === "timeout") {
      window.location.href = postLoginDestination(await readNeedsOnboarding());
      return;
    }
    const [me, inv] = raced;
    if (!inv.ok || !inv.data || !inv.data.ok) {
      try {
        sessionStorage.removeItem("bw_invite_token");
      } catch (_) {}
      window.location.href = "./";
      return;
    }
    const invited = String(inv.data.invitee_email || "")
      .trim()
      .toLowerCase();
    const logged =
      me.ok && me.data && me.data.user && me.data.user.email
        ? String(me.data.user.email)
            .trim()
            .toLowerCase()
        : "";
    if (logged && invited && logged !== invited) {
      window.location.href = "./invite/?token=" + enc;
      return;
    }
    window.location.href = "./invite/?token=" + enc;
  } catch (_) {
    window.location.href = "./";
  }
}

const loginCalloutEl = document.getElementById("loginCallout");
const loginBtn = document.getElementById("loginBtn");
const authFlowTitle = document.getElementById("authFlowTitle");
const flows = {
  login: document.getElementById("loginFlowLogin"),
  forgotRequest: document.getElementById("forgot"),
  forgotSent: document.getElementById("loginFlowForgotSent"),
  reset: document.getElementById("loginFlowReset"),
  resetSuccess: document.getElementById("loginFlowResetSuccess"),
};

let activeResetToken = "";

function showPwFlowErr(el, msg) {
  if (!el) return;
  el.textContent = msg || "";
  // Prefer the [hidden] attribute over inline display so the element can be
  // styled with `display: flex` / `grid` from CSS without being clobbered.
  // For legacy callers that still rely on `style.display`, also clear it.
  if (msg) {
    el.hidden = false;
    if (el.style.display === "none") el.style.removeProperty("display");
  } else {
    el.hidden = true;
    if (el.style.display) el.style.removeProperty("display");
  }
}

function setLoginCardChromeVisible(visible) {
  const forgotBtn = document.getElementById("loginForgotBtn");
  const signup = document.querySelector(".login-page__signup-prompt");
  if (forgotBtn) forgotBtn.hidden = !visible;
  if (signup) signup.hidden = !visible;
}

function showFlow(name) {
  const titles = {
    login: "Welcome back",
    forgotRequest: "Reset your password",
    forgotSent: "Check your email",
    reset: "Create a new password",
    resetSuccess: "Password updated",
  };
  if (authFlowTitle) authFlowTitle.textContent = titles[name] || titles.login;
  for (const k of Object.keys(flows)) {
    const el = flows[k];
    if (!el) continue;
    el.hidden = k !== name;
  }
  setLoginCardChromeVisible(name === "login");
  if (document.body) document.body.setAttribute("data-auth-flow", name);
  const loginSection = document.getElementById("loginSection");
  if (loginSection) {
    const isPwAlt =
      name === "forgotRequest" || name === "forgotSent" || name === "reset" || name === "resetSuccess";
    loginSection.classList.toggle("auth-section--pw-alt", isPwAlt);
    loginSection.classList.toggle("auth-section--pw-confirm", name === "forgotSent" || name === "resetSuccess");
  }
  setCallout(loginCalloutEl, "", "");
  // Leaving the forgot-request flow should always wipe any leftover error
  // card so it doesn't reappear on the next visit.
  if (name !== "forgotRequest") {
    const card = document.getElementById("pwForgotHelpCard");
    if (card) card.hidden = true;
    const errEl = document.getElementById("pwForgotRequestErr");
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
  }
}

function clearResetQuery() {
  try {
    const u = new URL(window.location.href);
    u.searchParams.delete("reset");
    const qs = u.searchParams.toString();
    window.history.replaceState({}, "", u.pathname + (qs ? `?${qs}` : "") + u.hash);
  } catch (_) {}
}

function backToLogin() {
  activeResetToken = "";
  clearResetQuery();
  showFlow("login");
}

function showSlowConnectHint() {
  setCallout(loginCalloutEl, "Still connecting…", "pending");
  if (loginBtn) loginBtn.textContent = "Connecting…";
}

async function doLogin() {
  if (!loginBtn) return;
  setBusy(true);
  setCallout(loginCalloutEl, "", "");
  const slowHintTimer = window.setTimeout(showSlowConnectHint, 2200);
  try {
    clearStoredApiAccessToken();
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    const keepMeLoggedIn = document.getElementById("keepMeLoggedIn")?.checked === true;
    keepOnboardingDraftForLogin(email);
    const loginResp = await requestWithRetry("/api/auth/login", "POST", { email, password, keep_me_logged_in: keepMeLoggedIn }, {
      // Cover measured Render free cold starts (~40–50s) without forcing a hard refresh.
      maxMs: 90000,
      onRetry() {
        showSlowConnectHint();
      },
    });
    if (!loginResp.ok) {
      setCallout(loginCalloutEl, messageFromFailure(loginResp, "Login failed"), "error");
      return;
    }
    let tok = "";
    try {
      tok =
        loginResp.data && loginResp.data.access_token != null ? String(loginResp.data.access_token).trim() : "";
      if (tok) storeApiAccessToken(tok, keepMeLoggedIn);
    } catch (_) {}

    // Login already proved credentials; bearer token is enough to open the app without
    // polling /api/auth/me (the old retry loop added up to ~6s of artificial delay).
    if (tok) {
      setCallout(loginCalloutEl, "Opening app...", "ok");
      await goApp();
      return;
    }

    const check = await verifySessionWithProgress(loginCalloutEl);
    if (!check.ok) {
      logSessionNotReadyForDevs();
      setCallout(loginCalloutEl, SESSION_NOT_READY_MESSAGE, "error");
      return;
    }
    setCallout(loginCalloutEl, "Session ready. Opening app...", "ok");
    await goApp();
  } catch (e) {
    const raw = (e && e.message) || "";
    setCallout(
      loginCalloutEl,
      raw && isTransientNetworkMessage(raw) ? friendlyNetworkMessage(raw) : raw || "Login failed",
      "error"
    );
  } finally {
    window.clearTimeout(slowHintTimer);
    setBusy(false);
  }
}

function setSectionOpen(sectionEl, toggleBtnEl, bodyEl, isOpen) {
  if (!sectionEl || !bodyEl) return;
  sectionEl.classList.toggle("auth-section--open", !!isOpen);
  if (toggleBtnEl) toggleBtnEl.setAttribute("aria-expanded", isOpen ? "true" : "false");
  bodyEl.hidden = !isOpen;
}

function initAccordion() {
  const loginSection = document.getElementById("loginSection");
  const loginBody = document.getElementById("loginSectionBody");
  setSectionOpen(loginSection, null, loginBody, true);
}

initAccordion();

function getClientOrigin() {
  return window.location.origin;
}

function setBusy(isBusy) {
  if (!loginBtn) return;
  loginBtn.disabled = isBusy;
  loginBtn.textContent = isBusy ? "Logging in..." : "Log in";
}

function logNetworkHintForDevs(networkError) {
  if (!location.hostname.endsWith("github.io")) return;
  const apiBase = getApiBase() || "(empty)";
  const origin = getClientOrigin();
  try {
    console.warn(
      "[BalanceWhiz login] Network request failed:",
      networkError || "(unknown)",
      `API_BASE=${apiBase}`,
      `Origin=${origin}`
    );
  } catch (_) {}
}

function hasStoredBearerToken() {
  return !!readStoredApiAccessToken();
}

/** Cookie propagation on cross-site hosts can lag; retry only when we lack a bearer token. */
async function verifySessionWithProgress() {
  const attempts = hasStoredBearerToken() ? [0] : [0, 800, 1800, 3200];
  for (let i = 0; i < attempts.length; i++) {
    if (attempts[i] > 0) {
      await new Promise((resolve) => setTimeout(resolve, attempts[i]));
    }
    const me = await request("/api/auth/me", "GET");
    if (me.ok && me.data && me.data.user) {
      return { ok: true, elapsedMs: me.elapsedMs };
    }
  }
  return { ok: false };
}

function messageFromFailure(resp, fallback) {
  if (resp.networkError) {
    logNetworkHintForDevs(resp.networkError);
    return friendlyNetworkMessage(resp.networkError);
  }
  if (resp.status === 401) return "Invalid email or password.";
  if (resp.status === 409 && resp.data && resp.data.detail) return resp.data.detail;
  if (resp.status >= 500) {
    try {
      console.warn("[BalanceWhiz login] Server error:", resp.status);
    } catch (_) {}
    return SERVER_ERROR_MESSAGE;
  }
  if (resp.data && resp.data.detail) return resp.data.detail;
  return fallback;
}

function showForgotHelpCard(show, opts) {
  const card = document.getElementById("pwForgotHelpCard");
  if (!card) return;
  card.hidden = !show;
  if (!show) return;
  // Allow overriding the title / body for context-specific failures (rate
  // limit, server unreachable, etc.) while keeping the default optimistic
  // new-account framing.
  const titleEl = card.querySelector("[data-bw-help-title]");
  const textEl = card.querySelector("[data-bw-help-text]");
  if (opts && opts.title && titleEl) titleEl.textContent = String(opts.title);
  if (opts && opts.text && textEl) textEl.textContent = String(opts.text);
}

function resetForgotMessaging() {
  const errEl = document.getElementById("pwForgotRequestErr");
  showPwFlowErr(errEl, "");
  showForgotHelpCard(false);
  // Restore defaults so the next failure starts from the canonical copy.
  const titleEl = document.querySelector("#pwForgotHelpCard [data-bw-help-title]");
  const textEl = document.querySelector("#pwForgotHelpCard [data-bw-help-text]");
  if (titleEl) titleEl.textContent = "We couldn’t find an account with that email.";
  if (textEl)
    textEl.textContent =
      "Double-check the address you entered, or create a new BalanceWhiz account to start forecasting.";
}

async function sendPasswordResetRequest() {
  const btn = document.getElementById("pwForgotSendBtn");
  const emailEl = document.getElementById("pwForgotEmail");
  const errEl = document.getElementById("pwForgotRequestErr");
  const email = emailEl && emailEl.value ? String(emailEl.value).trim() : "";
  resetForgotMessaging();

  if (!email) {
    showPwFlowErr(errEl, "Please enter your email.");
    return;
  }
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    showPwFlowErr(errEl, "That email address doesn’t look quite right — please double-check it.");
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.textContent = "Sending…";
  }
  try {
    const r = await requestWithRetry("/api/public/password-reset/request", "POST", { email }, { maxMs: 10000 });

    // Happy path — the backend always returns 200 OK regardless of whether
    // the email exists, so the success screen is neutral by design.
    if (r.ok) {
      showFlow("forgotSent");
      return;
    }

    // Rate-limited — surface a small inline notice; not a "broken" state.
    if (r.status === 429) {
      showPwFlowErr(
        errEl,
        "Too many requests right now. Please wait a few minutes and try again."
      );
      return;
    }

    // Everything else: network failure, 404 from a misrouted API, 5xx, etc.
    // Avoid showing technical/raw upstream details. In beta-friendly mode we
    // also offer the "create a new BalanceWhiz account" path so the user has
    // a clear next step — without revealing whether their email exists.
    if (BW_RESET_MODE === "production-secure") {
      showPwFlowErr(
        errEl,
        "We couldn’t send a reset link right now. Please try again in a moment."
      );
      return;
    }

    let detail = r.data && r.data.detail ? String(r.data.detail) : "";
    if (_isGenericHttpDetail(detail) || r.networkError) detail = "";

    if (r.networkError) {
      showForgotHelpCard(true, {
        title: "We couldn’t reach BalanceWhiz right now.",
        text:
          "Check your connection and try again in a moment. If it keeps failing, you can also create a new account or contact support.",
      });
    } else if (r.status && r.status >= 500) {
      showForgotHelpCard(true, {
        title: "Our server is taking a moment.",
        text:
          "Please try again in 30–60 seconds. If this keeps happening, you can create a new BalanceWhiz account or contact support.",
      });
    } else if (detail) {
      // Use the upstream's detail when it sounds human (not "Not Found").
      showForgotHelpCard(true, {
        title: "We couldn’t send your reset link.",
        text: `${detail} Double-check the address, or create a new BalanceWhiz account to start forecasting.`,
      });
    } else {
      showForgotHelpCard(true);
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Send reset link";
    }
  }
}

async function runResetTokenValidate() {
  const busy = document.getElementById("pwResetBusy");
  const formWrap = document.getElementById("pwResetFormWrap");
  const invalidWrap = document.getElementById("pwResetInvalidWrap");
  if (busy) busy.hidden = false;
  if (formWrap) formWrap.hidden = true;
  if (invalidWrap) invalidWrap.hidden = true;
  const enc = encodeURIComponent(activeResetToken);
  const r = await request(`/api/public/password-reset/validate?token=${enc}`, "GET");
  if (busy) busy.hidden = true;
  if (r.ok) {
    if (formWrap) formWrap.hidden = false;
    const p1 = document.getElementById("pwResetNew");
    const p2 = document.getElementById("pwResetConfirm");
    if (p1) p1.value = "";
    if (p2) p2.value = "";
    showPwFlowErr(document.getElementById("pwResetFormErr"), "");
  } else {
    if (invalidWrap) invalidWrap.hidden = false;
  }
}

async function submitNewPassword() {
  const errEl = document.getElementById("pwResetFormErr");
  const btn = document.getElementById("pwResetSaveBtn");
  const p1 = document.getElementById("pwResetNew");
  const p2 = document.getElementById("pwResetConfirm");
  const a = p1 && p1.value ? String(p1.value) : "";
  const b = p2 && p2.value ? String(p2.value) : "";
  showPwFlowErr(errEl, "");
  if (a.length < 8) {
    showPwFlowErr(errEl, "Password must be at least 8 characters.");
    return;
  }
  if (a !== b) {
    showPwFlowErr(errEl, "Passwords do not match.");
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Saving…";
  }
  try {
    const r = await request("/api/public/password-reset/complete", "POST", {
      token: activeResetToken,
      new_password: a,
    });
    if (!r.ok) {
      const msg =
        r.data && r.data.detail
          ? String(r.data.detail)
          : "This reset link has expired or has already been used.";
      showPwFlowErr(errEl, msg);
      return;
    }
    activeResetToken = "";
    clearResetQuery();
    showFlow("resetSuccess");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Save new password";
    }
  }
}

function wirePasswordResetUi() {
  const forgotBtn = document.getElementById("loginForgotBtn");
  if (forgotBtn) {
    forgotBtn.addEventListener("click", () => {
      const mainEmail = document.getElementById("email");
      const fe = document.getElementById("pwForgotEmail");
      if (fe && mainEmail) fe.value = String(mainEmail.value || "").trim();
      resetForgotMessaging();
      showFlow("forgotRequest");
    });
  }
  const backSelectors = [
    "pwForgotBackLogin1",
    "pwForgotHelpBackBtn",
    "pwForgotSentBackBtn",
    "pwResetFormBackBtn",
    "pwResetInvalidBackBtn",
    "pwResetSuccessBtn",
  ];
  for (const id of backSelectors) {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("click", () => {
        resetForgotMessaging();
        backToLogin();
      });
    }
  }
  // Re-typing in the email field should clear stale error messaging so the
  // form doesn't feel "broken" while the user iterates.
  const fe = document.getElementById("pwForgotEmail");
  if (fe) fe.addEventListener("input", () => resetForgotMessaging());
  const sendBtn = document.getElementById("pwForgotSendBtn");
  if (fe) {
    fe.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      if (sendBtn?.disabled) return;
      void sendPasswordResetRequest();
    });
  }
  if (sendBtn) sendBtn.addEventListener("click", () => void sendPasswordResetRequest());
  const saveBtn = document.getElementById("pwResetSaveBtn");
  if (saveBtn) saveBtn.addEventListener("click", () => void submitNewPassword());
  const reqNew = document.getElementById("pwResetInvalidRequestBtn");
  if (reqNew) {
    reqNew.addEventListener("click", () => {
      clearResetQuery();
      activeResetToken = "";
      showFlow("forgotRequest");
    });
  }
}

if (location.hostname.endsWith("github.io") && !getApiBase()) {
  try {
    console.warn("[BalanceWhiz login] Site build is missing API_BASE.");
  } catch (_) {}
  setCallout(loginCalloutEl, SITE_UNAVAILABLE_MESSAGE, "error");
}

window.__bwLogin = () => void doLogin();
if (flows.login) {
  flows.login.addEventListener("submit", (e) => {
    e.preventDefault();
    if (loginBtn?.disabled) return;
    void doLogin();
  });
}
if (loginBtn) loginBtn.addEventListener("click", () => void doLogin());

function initPasswordVisibilityToggles() {
  document.querySelectorAll("[data-password-toggle]").forEach((btn) => {
    if (btn.dataset.bwPwToggleInit === "1") return;
    btn.dataset.bwPwToggleInit = "1";
    const inputId = btn.getAttribute("aria-controls");
    const input = inputId ? document.getElementById(inputId) : null;
    if (!input) return;
    btn.tabIndex = -1;
    const showLabel = "Show password";
    const hideLabel = "Hide password";
    btn.addEventListener("mousedown", (event) => {
      event.preventDefault();
    });
    btn.addEventListener("click", () => {
      const visible = input.type === "text";
      input.type = visible ? "password" : "text";
      btn.setAttribute("aria-pressed", visible ? "false" : "true");
      btn.setAttribute("aria-label", visible ? showLabel : hideLabel);
      btn.title = visible ? showLabel : hideLabel;
    });
  });
}
initPasswordVisibilityToggles();

wirePasswordResetUi();

try {
  const t = new URLSearchParams(location.search).get("invite");
  if (t && String(t).trim()) sessionStorage.setItem("bw_invite_token", String(t).trim());
  else sessionStorage.removeItem("bw_invite_token");
} catch (_) {}

try {
  const tok = new URLSearchParams(location.search).get("reset");
  if (tok && String(tok).trim().length >= 24) {
    activeResetToken = String(tok).trim();
    showFlow("reset");
    void runResetTokenValidate();
  }
} catch (_) {}

/** Wake the API on idle Render instances so login is faster when the user submits. */
if (getApiBase()) {
  void requestWithRetry("/api/health", "GET", null, { maxMs: 90000 }).catch(() => {});
}

async function redirectIfAlreadySignedIn() {
  try {
    const params = new URLSearchParams(location.search);
    const resetTok = params.get("reset");
    if (resetTok && String(resetTok).trim().length >= 24) return;
    if (location.hash === "#forgot") return;
  } catch (_) {}
  const me = await request("/api/auth/me", "GET", null, { timeoutMs: 8000 });
  if (!me.ok || !me.data || !me.data.user) return;
  try {
    const invite = sessionStorage.getItem("bw_invite_token");
    if (invite && String(invite).trim()) {
      await goApp();
      return;
    }
  } catch (_) {}
  window.location.replace(postLoginDestination(!!(me.data && me.data.needs_onboarding)));
}
void redirectIfAlreadySignedIn();

try {
  const resetTok = new URLSearchParams(location.search).get("reset");
  if (!resetTok && location.hash === "#forgot" && flows.forgotRequest) {
    const fe = document.getElementById("pwForgotEmail");
    const mainEmail = document.getElementById("email");
    if (fe && mainEmail) fe.value = String(mainEmail.value || "").trim();
    showPwFlowErr(document.getElementById("pwForgotRequestErr"), "");
    showFlow("forgotRequest");
  }
} catch (_) {}
