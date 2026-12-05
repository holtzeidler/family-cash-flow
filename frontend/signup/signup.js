function getApiBase() {
  const b = window.API_BASE && window.API_BASE !== "__API_BASE__" ? window.API_BASE : "";
  return b.replace(/\/$/, "");
}

/** Show/hide password fields (account setup + signup). Eye buttons stay clickable but out of tab order. */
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

/** Cross-site cookie fallback (GitHub Pages → API); cleared on logout / 401. */
const BW_API_ACCESS_TOKEN_KEY = "bw_api_access_token";
const BW_FORECAST_READY_POPUP_KEY = "bw_forecast_ready_popup";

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

function apiBearerAuthHeaders() {
  const t = readStoredApiAccessToken();
  if (t) return { Authorization: `Bearer ${t}` };
  return {};
}

async function request(path, method, body, { timeoutMs = 20000 } = {}) {
  const apiBase = getApiBase();
  const fullPath = `${apiBase}${path}`;
  const startedAt = Date.now();
  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  let timeoutId = 0;
  if (ctrl && timeoutMs > 0) {
    timeoutId = window.setTimeout(() => {
      try {
        ctrl.abort();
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
      ...(ctrl ? { signal: ctrl.signal } : {}),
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
    const aborted =
      (e && e.name === "AbortError") ||
      (typeof DOMException !== "undefined" && e instanceof DOMException && e.name === "AbortError");
    return {
      ok: false,
      status: null,
      data: null,
      elapsedMs: Date.now() - startedAt,
      networkError: aborted
        ? "That took too long — the server may be waking up. Please try again."
        : (e && e.message) || "Network error",
    };
  } finally {
    if (timeoutId) window.clearTimeout(timeoutId);
  }
}

async function requestWithRetry(path, method, body, { maxMs = 9000, minDelayMs = 260 } = {}) {
  const started = Date.now();
  let attempt = 0;
  while (true) {
    attempt += 1;
    const r = await request(path, method, body);
    if (r.ok) return r;
    // Only retry on network-level failures (cold start / transient fetch issues).
    if (!r.networkError) return r;
    const elapsed = Date.now() - started;
    if (elapsed >= maxMs) return r;
    // Back off quickly but cap so we still make several attempts.
    const delay = Math.min(1500, minDelayMs * attempt);
    await new Promise((res) => window.setTimeout(res, delay));
  }
}

const createRequestIds = new Map();

function newClientRequestId() {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  } catch (_) {}
  let out = "";
  for (let i = 0; i < 32; i += 1) out += Math.floor(Math.random() * 16).toString(16);
  return `${out.slice(0, 8)}-${out.slice(8, 12)}-${out.slice(12, 16)}-${out.slice(16, 20)}-${out.slice(20)}`;
}

// POST that creates a record. requestWithRetry resends the same body, so the id is the same on every retry.
// A failed attempt keeps its id only for an identical resubmission; success or any edit starts a new one.
async function requestCreateWithRetry(path, body, options, draftRequestId) {
  if (typeof draftRequestId === "string" && /^[A-Za-z0-9_-]{16,64}$/.test(draftRequestId)) {
    return requestWithRetry(path, "POST", { ...body, client_request_id: draftRequestId }, options);
  }
  const fingerprint = JSON.stringify(body);
  const previous = createRequestIds.get(path);
  const id = previous && previous.fingerprint === fingerprint ? previous.id : newClientRequestId();
  createRequestIds.set(path, { fingerprint, id });
  const result = await requestWithRetry(path, "POST", { ...body, client_request_id: id }, options);
  if (result && result.ok) createRequestIds.delete(path);
  return result;
}

/** FastAPI may return `detail` as a string, object, or list of validation errors. */
function formatApiDetail(detail) {
  if (detail == null) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const parts = [];
    for (const item of detail) {
      if (typeof item === "string") {
        parts.push(item);
        continue;
      }
      if (item && typeof item === "object") {
        const loc = Array.isArray(item.loc) ? item.loc.filter((x) => x !== "body").join(".") : "";
        const m = item.msg != null ? String(item.msg) : "";
        if (loc && m) parts.push(`${loc}: ${m}`);
        else if (m) parts.push(m);
      }
    }
    return parts.filter(Boolean).join(" ");
  }
  if (typeof detail === "object") {
    if (detail.msg != null) return String(detail.msg);
    if (detail.message != null) return String(detail.message);
    try {
      return JSON.stringify(detail);
    } catch (_) {
      return String(detail);
    }
  }
  return String(detail);
}

function calloutText(msg, fallback = "Something went wrong. Please try again.") {
  if (msg == null || msg === "") return "";
  if (typeof msg === "string") return msg;
  const formatted = formatApiDetail(msg);
  return formatted || fallback;
}

function setCallout(el, msg, mode = "pending") {
  if (!el) return;
  const text = calloutText(msg);
  el.textContent = text;
  el.className = mode ? `callout callout--${mode}` : "callout";
  el.style.display = text ? "block" : "none";
}

async function goApp() {
  let needs = false;
  let me = null;
  try {
    me = await request("/api/auth/me", "GET");
    needs = !!(me.ok && me.data && me.data.needs_onboarding);
  } catch (_) {}
  const dest = typeof postLoginPath === "function" ? postLoginPath(needs, "") : needs ? "/account-setup/?resume=1" : "/calendar";
  try {
    const t = sessionStorage.getItem("bw_invite_token");
    if (!t || !String(t).trim()) {
      window.location.replace(dest);
      return;
    }
    const enc = encodeURIComponent(String(t).trim());
    const inv = await request(`/api/public/invites/by-token/${enc}`, "GET");
    if (!inv.ok || !inv.data || !inv.data.ok) {
      try {
        sessionStorage.removeItem("bw_invite_token");
      } catch (_) {}
      window.location.replace(dest);
      return;
    }
    const invited = String(inv.data.invitee_email || "")
      .trim()
      .toLowerCase();
    const logged =
      me && me.ok && me.data && me.data.user && me.data.user.email
        ? String(me.data.user.email)
            .trim()
            .toLowerCase()
        : "";
    if (logged && invited && logged !== invited) {
      window.location.replace("/invite/?token=" + enc);
      return;
    }
    window.location.replace("/invite/?token=" + enc);
  } catch (_) {
    window.location.replace(dest);
  }
}

function messageFromFailure(resp, fallback) {
  if (resp.networkError) {
    const raw = String(resp.networkError || "").trim();
    const norm = raw.toLowerCase();
    if (
      norm.includes("failed to fetch") ||
      norm.includes("networkerror") ||
      norm.includes("load failed") ||
      norm.includes("the internet connection appears to be offline")
    ) {
      return "We’re having trouble connecting. Please wait a moment and try again.";
    }
    return "We hit a network issue. Please try again.";
  }
  if (resp.status === 409) return "Email already registered.";
  if (resp.status === 400 && resp.data && resp.data.detail) {
    const msg = formatApiDetail(resp.data.detail);
    if (msg) return msg;
  }
  if (resp.status >= 500) {
    return "Something went wrong on our end. Please try again in a minute. If it keeps happening, contact support@balancewhiz.com.";
  }
  if (resp.data && resp.data.detail) {
    const msg = formatApiDetail(resp.data.detail);
    if (msg) return msg;
  }
  if (resp.data && typeof resp.data.message === "string" && resp.data.message.trim()) {
    return resp.data.message.trim();
  }
  return fallback;
}

async function verifySessionWithProgress(targetInfoEl, opts = {}) {
  const silent = !!(opts && opts.silent);
  const onStatus = opts && typeof opts.onStatus === "function" ? opts.onStatus : null;
  const attempts = silent ? [0, 350, 900] : [0, 800, 1800, 3200];
  for (let i = 0; i < attempts.length; i++) {
    if (attempts[i] > 0) await new Promise((resolve) => setTimeout(resolve, attempts[i]));
    const status = "Almost ready…";
    if (onStatus) onStatus(status);
    else if (!silent) setCallout(targetInfoEl, "Logging in....", "pending");
    const me = await request("/api/auth/me", "GET");
    if (me.ok && me.data && me.data.user) return { ok: true };
  }
  return { ok: false };
}

function prefetchCalendarPage() {
  try {
    if (document.querySelector('link[data-bw-prefetch="calendar"]')) return;
    const link = document.createElement("link");
    link.rel = "prefetch";
    link.href = "/calendar/";
    link.setAttribute("data-bw-prefetch", "calendar");
    document.head.appendChild(link);
  } catch (_) {}
}

async function ensureMinOverlayDuration(startedAt, minMs) {
  const remaining = minMs - (Date.now() - startedAt);
  if (remaining > 0) await new Promise((r) => setTimeout(r, remaining));
}

function parsePlanFromQuery() {
  try {
    const p = new URLSearchParams(window.location.search);
    const v = String(p.get("plan") || "").trim().toLowerCase();
    return v === "pro" || v === "base" ? v : "";
  } catch (_) {
    return "";
  }
}

function persistBillingSelectionFromQuery() {
  const plan = parsePlanFromQuery();
  if (!plan) return;
  try {
    localStorage.setItem("bw_billing_plan", plan);
    localStorage.setItem("bw_billing_frequency", "monthly");
  } catch (_) {}
}

const signupCalloutEl = document.getElementById("signupCallout");
const signupPlanNoteEl = document.getElementById("signupPlanNote");
const signupBannerHead = document.getElementById("signupBannerHead");
const signupBtn = document.getElementById("signupBtn");
const accountSetupAccountSectionEl = document.getElementById("accountSetupAccountSection");
const accountSetupTransactionsSectionEl = document.getElementById("accountSetupTransactionsSection");
const addMoreTxBtn = document.getElementById("addMoreTxBtn");
const accountSetupBackBtn = document.getElementById("accountSetupBackBtn");
const accountSetupSkipBtn = document.getElementById("accountSetupSkipBtn");

const BW_ACCOUNT_SETUP_DRAFT_KEY = "bw_account_setup_draft";
/** Set only after signup when calendar may need to finish draft POSTs for this session. */
const BW_ONBOARDING_RECOVERY_PENDING_KEY = "bw_onboarding_recovery_pending";

function purgeLegacyAccountSetupDraftLocalStorage() {
  try {
    localStorage.removeItem(BW_ACCOUNT_SETUP_DRAFT_KEY);
  } catch (_) {}
  try {
    localStorage.removeItem(BW_ONBOARDING_RECOVERY_PENDING_KEY);
  } catch (_) {}
}

function writeAccountSetupDraftStorage(json) {
  try {
    sessionStorage.setItem(BW_ACCOUNT_SETUP_DRAFT_KEY, json);
  } catch (_) {}
  // Also keep a copy that survives closing the window, so login can finish setup.
  try {
    localStorage.setItem(BW_ACCOUNT_SETUP_DRAFT_KEY, json);
  } catch (_) {}
}

function accountSetupSignupEmailFromDom() {
  if (!isAccountSetupPath()) return "";
  return String(document.getElementById("email")?.value || "")
    .trim()
    .toLowerCase();
}

function readAccountSetupPersonName(id) {
  return String(document.getElementById(id)?.value || "")
    .replace(/\s+/g, " ")
    .trim();
}

function accountSetupStep0NameError() {
  const firstName = readAccountSetupPersonName("firstName");
  const lastName = readAccountSetupPersonName("lastName");
  if (!firstName) return { message: "First name is required.", focusId: "firstName" };
  if (firstName.length > 80) return { message: "First name is too long.", focusId: "firstName" };
  if (!lastName) return { message: "Last name is required.", focusId: "lastName" };
  if (lastName.length > 80) return { message: "Last name is too long.", focusId: "lastName" };
  return null;
}

function persistAccountSetupDraftObject(obj) {
  const next = obj && typeof obj === "object" && !Array.isArray(obj) ? { ...obj } : {};
  const signupEmail = accountSetupSignupEmailFromDom();
  if (signupEmail) next.signupEmail = signupEmail;
  const firstName = readAccountSetupPersonName("firstName");
  const lastName = readAccountSetupPersonName("lastName");
  if (firstName) next.firstName = firstName;
  if (lastName) next.lastName = lastName;
  delete next.password;
  delete next.password2;
  delete next.changeToken;
  delete next.change_token;
  delete next.access_token;
  delete next.verify;
  writeAccountSetupDraftStorage(JSON.stringify(next));
}

function removeAccountSetupDraftStorage() {
  try {
    sessionStorage.removeItem(BW_ACCOUNT_SETUP_DRAFT_KEY);
  } catch (_) {}
  purgeLegacyAccountSetupDraftLocalStorage();
  try {
    sessionStorage.removeItem(BW_ONBOARDING_RECOVERY_PENDING_KEY);
  } catch (_) {}
}

function markOnboardingRecoveryPending() {
  try {
    sessionStorage.setItem(BW_ONBOARDING_RECOVERY_PENDING_KEY, "1");
  } catch (_) {}
  try {
    localStorage.setItem(BW_ONBOARDING_RECOVERY_PENDING_KEY, "1");
  } catch (_) {}
}

function accountSetupDraftTxFingerprint(t) {
  if (!t || typeof t !== "object") return "";
  return [
    String(t.kind || "").trim().toLowerCase(),
    Number(t.amount),
    String(t.date || "").trim(),
    String(t.category || "").trim().toLowerCase(),
  ].join("|");
}

/** Union income/expense rows from two persisted copies (session vs local). */
function mergeAccountSetupDraftTransactions(a, b) {
  const out = [];
  const seen = new Set();
  for (const t of [...(Array.isArray(a) ? a : []), ...(Array.isArray(b) ? b : [])]) {
    const fp = accountSetupDraftTxFingerprint(t);
    if (!fp || seen.has(fp)) continue;
    seen.add(fp);
    out.push(t);
  }
  return out;
}

function accountSetupDraftIsoDate(value) {
  const raw = String(value || "").trim();
  return /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : "";
}

function draftAccountIsComplete(account) {
  return !!(account && String(account.name || "").trim() && accountSetupDraftIsoDate(account.starting_balance_date));
}

/** Prefer the copy that has account + the most transactions; union transaction lists. */
function mergeAccountSetupDraftObjects(sessionObj, localObj) {
  if (!sessionObj || typeof sessionObj !== "object") return localObj;
  if (!localObj || typeof localObj !== "object") return sessionObj;
  const sessionTx = Array.isArray(sessionObj.transactions) ? sessionObj.transactions : [];
  const localTx = Array.isArray(localObj.transactions) ? localObj.transactions : [];
  const transactions = mergeAccountSetupDraftTransactions(sessionTx, localTx);
  const sessionAccount = draftAccountIsComplete(sessionObj.account) ? sessionObj.account : null;
  const localAccount = draftAccountIsComplete(localObj.account) ? localObj.account : null;
  const datedAccount = accountSetupDraftIsoDate(localObj.account && localObj.account.starting_balance_date)
    ? localObj.account
    : accountSetupDraftIsoDate(sessionObj.account && sessionObj.account.starting_balance_date)
      ? sessionObj.account
      : null;
  const account = sessionAccount || localAccount || datedAccount || localObj.account || sessionObj.account || null;
  const sessionSurvey = Array.isArray(sessionObj.surveyHelpWith) ? sessionObj.surveyHelpWith : [];
  const localSurvey = Array.isArray(localObj.surveyHelpWith) ? localObj.surveyHelpWith : [];
  const surveyHelpWith = localSurvey.length >= sessionSurvey.length ? localSurvey : sessionSurvey;
  const sessionV = Number(sessionObj.wizardFlowVersion);
  const localV = Number(localObj.wizardFlowVersion);
  const wizardFlowVersion =
    Number.isFinite(sessionV) && Number.isFinite(localV)
      ? Math.max(sessionV, localV)
      : Number.isFinite(localV)
        ? localV
        : Number.isFinite(sessionV)
          ? sessionV
          : ACCOUNT_SETUP_WIZARD_FLOW_VERSION;
  const sessionStep = Number(sessionObj.wizardStep);
  const localStep = Number(localObj.wizardStep);
  const wizardStep =
    Number.isFinite(sessionStep) && Number.isFinite(localStep) ? Math.max(sessionStep, localStep) : localObj.wizardStep ?? sessionObj.wizardStep;
  return {
    ...sessionObj,
    ...localObj,
    wizardFlowVersion,
    wizardStep,
    account,
    transactions,
    surveyHelpWith,
    surveyOther: localObj.surveyOther != null && String(localObj.surveyOther).trim() !== "" ? localObj.surveyOther : sessionObj.surveyOther,
  };
}

/** Recurring/one-time rows must start on or after the account starting-balance date (API rule). */
function accountSetupEffectiveTxDate(txDate, draft) {
  const d = String(txDate || "").trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return d;
  const acctStart = String(draft?.account?.starting_balance_date || "").trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(acctStart) && d < acctStart) return acctStart;
  return d;
}

function readAccountSetupDraftJsonFromStorage() {
  let sessionJson = "";
  let localJson = "";
  try {
    sessionJson = sessionStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
  } catch (_) {}
  try {
    localJson = localStorage.getItem(BW_ACCOUNT_SETUP_DRAFT_KEY) || "";
  } catch (_) {}
  if (sessionJson && localJson && sessionJson !== localJson) {
    try {
      const merged = mergeAccountSetupDraftObjects(JSON.parse(sessionJson), JSON.parse(localJson));
      return JSON.stringify(merged);
    } catch (_) {}
  }
  return sessionJson || localJson || "";
}

/** Bumped when step order changes; used to migrate persisted `wizardStep`. */
const ACCOUNT_SETUP_WIZARD_FLOW_VERSION = 3;
/** Logical wizard step (0–4) → `accountSetupWizardPanel{N}` — email, checking, income, expense, survey (last). */
const ACCOUNT_SETUP_PANEL_FOR_STEP = [0, 1, 2, 3, 4];
/** v2 order was email → survey → checking → income → expense (`wizardStep` index). Maps step → panel index. */
const V2_ACCOUNT_SETUP_PANEL_FOR_STEP = [0, 4, 1, 2, 3];

/** Pre–survey-as-step-1 layout: [email, checking, income, expense, survey] → v2 step indices. */
const LEGACY_ACCOUNT_SETUP_WIZARD_STEP_TO_NEW = [0, 2, 3, 4, 1];
function normalizePersistedAccountSetupWizardStep(raw) {
  const o = raw && typeof raw === "object" ? raw : {};
  const v = Number(o.wizardFlowVersion);
  const ws = Number(o.wizardStep);
  if (v === ACCOUNT_SETUP_WIZARD_FLOW_VERSION) {
    return Number.isFinite(ws) && ws >= 0 && ws <= 4 ? ws : 0;
  }
  if (v === 2 && Number.isFinite(ws) && ws >= 0 && ws <= 4) {
    const panel = V2_ACCOUNT_SETUP_PANEL_FOR_STEP[ws];
    return Number.isFinite(panel) ? panel : 0;
  }
  if (Number.isFinite(ws) && ws >= 0 && ws <= 4) {
    const v2 = LEGACY_ACCOUNT_SETUP_WIZARD_STEP_TO_NEW[ws];
    if (!Number.isFinite(v2)) return 0;
    const panel = V2_ACCOUNT_SETUP_PANEL_FOR_STEP[v2];
    return Number.isFinite(panel) ? panel : 0;
  }
  return 0;
}

/** Account setup wizard: category list (value = stored description id). */
const ACCOUNT_SETUP_CATEGORY_ITEMS = [
  { kind: "income", group: "Income & reimbursements", value: "Paycheck", label: "Paycheck" },
  { kind: "income", group: "Income & reimbursements", value: "Reimbursement", label: "Reimbursement" },
  { kind: "income", group: "Income & reimbursements", value: "Transfer In", label: "Transfer In" },
  { kind: "income", group: "Income & reimbursements", value: "Other Income", label: "Other Income" },
  { kind: "expense", group: "Home", value: "Mortgage/Rent", label: "Mortgage/Rent" },
  { kind: "expense", group: "Home", value: "Home Maintenance", label: "Home Maintenance" },
  { kind: "expense", group: "Home", value: "Utility", label: "Utility" },
  { kind: "expense", group: "Loans & payments", value: "Car Loan", label: "Car Loan" },
  { kind: "expense", group: "Loans & payments", value: "Credit Card Payment", label: "Credit Card Payment" },
  { kind: "expense", group: "Transfers & investing", value: "Transfers", label: "Transfers" },
  { kind: "expense", group: "Transfers & investing", value: "Investment", label: "Investment" },
  { kind: "both", group: "Transfers & investing", value: "Cash & ATM", label: "Cash & ATM" },
  { kind: "expense", group: "Other", value: "Insurance", label: "Insurance" },
  { kind: "expense", group: "Other", value: "Subscription", label: "Subscription" },
  { kind: "expense", group: "Other", value: "Charity", label: "Charity" },
  { kind: "expense", group: "Other", value: "Gifts", label: "Gifts" },
  { kind: "expense", group: "Other", value: "Miscellaneous", label: "Miscellaneous" },
];

function escapeHtmlPlain(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function escapeRegexChars(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightCategoryLabel(label, query) {
  const esc = escapeHtmlPlain(label);
  const q = query.trim();
  if (!q) return esc;
  const re = new RegExp(`(${escapeRegexChars(q)})`, "gi");
  return esc.replace(re, "<mark>$1</mark>");
}

function rankCategorySearch(query, item) {
  const q = query.trim().toLowerCase();
  const label = item.label.toLowerCase();
  const group = (item.group || "").toLowerCase();
  if (!q) return 1;
  if (label === q) return 100000;
  const tokens = q.split(/\s+/).filter(Boolean);
  if (tokens.length && tokens.every((t) => label.includes(t))) return 95000;
  if (label.startsWith(q)) return 92000;
  if (tokens.length && tokens.every((t) => label.includes(t) || group.includes(t))) return 88000;
  if (label.includes(q)) return 85000;
  if (group.includes(q)) return 80000;
  const words = label.split(/[\s/&,\-]+/).filter(Boolean);
  if (words.some((w) => w.startsWith(q))) return 75000;
  let qi = 0;
  for (let li = 0; li < label.length && qi < q.length; li++) {
    if (label[li] === q[qi]) qi++;
  }
  if (qi === q.length) return 50000;
  return 0;
}

function getAccountSetupCategoryKindForHiddenId(hiddenId) {
  if (hiddenId === "asTxCategory") {
    return String(document.querySelector('input[name="asTxKind"]:checked')?.value || "")
      .trim()
      .toLowerCase();
  }
  if (hiddenId === "asExpTxCategory") {
    return String(document.querySelector('input[name="asExpTxKind"]:checked')?.value || "")
      .trim()
      .toLowerCase();
  }
  return "";
}

function accountSetupCategoryItemMatchesKind(item, kind) {
  const itemKind = String(item && item.kind || "").trim().toLowerCase();
  const normalized = String(kind || "").trim().toLowerCase();
  if (!normalized) return true;
  return itemKind === normalized || itemKind === "both";
}

function getAccountSetupCategoryItemsForKind(kind) {
  const normalized = String(kind || "").trim().toLowerCase();
  if (!normalized) return [...ACCOUNT_SETUP_CATEGORY_ITEMS];
  return ACCOUNT_SETUP_CATEGORY_ITEMS.filter((item) => accountSetupCategoryItemMatchesKind(item, normalized));
}

/** Preset row must match txn kind; custom labels are bound via data-as-category-kind on the hidden input. */
function accountSetupStoredCategoryMatchesKind(hidden, kind) {
  if (!hidden) return true;
  const normalizedKind = String(kind || "").trim().toLowerCase();
  const current = String(hidden.value || "").trim();
  if (!current || !normalizedKind) return true;
  const item =
    ACCOUNT_SETUP_CATEGORY_ITEMS.find((e) => e.value === current) ||
    ACCOUNT_SETUP_CATEGORY_ITEMS.find((e) => e.label.trim().toLowerCase() === current.toLowerCase());
  if (item) return accountSetupCategoryItemMatchesKind(item, normalizedKind);
  const bound = String(hidden.dataset.asCategoryKindForCustom || "").trim().toLowerCase();
  if (bound) return bound === normalizedKind;
  return true;
}

function accountSetupCategoryExactMatchItem(query, kind) {
  const raw = String(query || "").trim();
  const k = String(kind || "").trim().toLowerCase();
  if (!raw || !k) return null;
  const items = getAccountSetupCategoryItemsForKind(k);
  const low = raw.toLowerCase();
  return (
    items.find((i) => i.label.trim().toLowerCase() === low) ||
    items.find((i) => String(i.value || "").trim().toLowerCase() === low) ||
    null
  );
}

function bindAccountSetupCategoryKindFromTxn(hiddenEl, categoryStr, txnKind) {
  if (!hiddenEl) return;
  const c = String(categoryStr || "").trim();
  delete hiddenEl.dataset.asCategoryKindForCustom;
  if (!c || c === "Uncategorized") return;
  const item =
    ACCOUNT_SETUP_CATEGORY_ITEMS.find((e) => e.value === c) ||
    ACCOUNT_SETUP_CATEGORY_ITEMS.find((e) => e.label.trim().toLowerCase() === c.toLowerCase());
  if (!item) hiddenEl.dataset.asCategoryKindForCustom = String(txnKind || "").trim().toLowerCase();
}

function filterCategoriesForSearch(query, kind = "") {
  const items = getAccountSetupCategoryItemsForKind(kind);
  const q = query.trim();
  if (!q) return items;
  const scored = items.map((item) => ({
    item,
    score: rankCategorySearch(query, item),
  }))
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score || a.item.label.localeCompare(b.item.label));
  return scored.map((x) => x.item);
}

function accountSetupSyncCategorySearchDisplay(hiddenId) {
  const hidden = document.getElementById(hiddenId);
  const inputId = hiddenId === "asTxCategory" ? "asTxCategorySearch" : "asExpTxCategorySearch";
  const input = document.getElementById(inputId);
  if (!hidden || !input) return;
  const v = String(hidden.value || "").trim();
  if (!v) {
    input.value = "";
    return;
  }
  const item = ACCOUNT_SETUP_CATEGORY_ITEMS.find((i) => i.value === v);
  input.value = item ? item.label : v;
}

function clearAccountSetupCategoryCombobox(hiddenId) {
  const inputId = hiddenId === "asTxCategory" ? "asTxCategorySearch" : "asExpTxCategorySearch";
  const listId = hiddenId === "asTxCategory" ? "asTxCategoryList" : "asExpTxCategoryList";
  const hidden = document.getElementById(hiddenId);
  const input = document.getElementById(inputId);
  const list = document.getElementById(listId);
  if (hidden) {
    hidden.value = "";
    delete hidden.dataset.asCategoryKindForCustom;
  }
  if (input) input.value = "";
  if (list) {
    list.hidden = true;
    list.innerHTML = "";
  }
  if (input) input.setAttribute("aria-expanded", "false");
  clearAccountSetupCategoryError(hiddenId === "asExpTxCategory" ? "asExp" : "asTx");
}

/** @type {Map<string, () => void>} */
const accountSetupCategoryResolvers = new Map();

/** Save can run before the search box's delayed blur commits typed text, so commit it first. */
function flushAccountSetupCategoryInput(hiddenId) {
  const resolve = accountSetupCategoryResolvers.get(hiddenId);
  if (resolve) resolve();
}

function initAccountSetupCategoryCombobox(hiddenId, inputId, listId) {
  const hidden = document.getElementById(hiddenId);
  const input = document.getElementById(inputId);
  const list = document.getElementById(listId);
  if (!hidden || !input || !list || input.dataset.categoryComboInit === "1") return;
  input.dataset.categoryComboInit = "1";
  hidden.addEventListener("change", () => {
    if (String(hidden.value || "").trim()) clearAccountSetupCategoryError(hiddenId === "asExpTxCategory" ? "asExp" : "asTx");
  });

  let activeIdx = -1;

  function optionElements() {
    return [...list.querySelectorAll(".category-search__option")];
  }

  function setActive(i) {
    const opts = optionElements();
    if (!opts.length) return;
    activeIdx = Math.max(0, Math.min(i, opts.length - 1));
    opts.forEach((el, j) => el.classList.toggle("category-search__option--active", j === activeIdx));
  }

  function commit(item) {
    const isCustom = !!(item && item.isCustom);
    if (isCustom) {
      hidden.dataset.asCategoryKindForCustom = getAccountSetupCategoryKindForHiddenId(hiddenId);
    } else {
      delete hidden.dataset.asCategoryKindForCustom;
    }
    hidden.value = item.value;
    input.value = item.label;
    list.hidden = true;
    list.innerHTML = "";
    input.setAttribute("aria-expanded", "false");
    hidden.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function resolveInputOnBlur() {
    const raw = input.value.trim();
    const allowedKind = getAccountSetupCategoryKindForHiddenId(hiddenId);
    if (!raw) {
      hidden.value = "";
      delete hidden.dataset.asCategoryKindForCustom;
      hidden.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    const cur = ACCOUNT_SETUP_CATEGORY_ITEMS.find((i) => i.value === hidden.value);
    const shown = String(cur ? cur.label : hidden.value || "").trim();
    if (shown && (shown === raw || String(hidden.value).trim() === raw)) return;
    const exactPreset = accountSetupCategoryExactMatchItem(raw, allowedKind);
    if (exactPreset) {
      commit(exactPreset);
      return;
    }
    if (hidden.value) {
      hidden.value = "";
      delete hidden.dataset.asCategoryKindForCustom;
      hidden.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  accountSetupCategoryResolvers.set(hiddenId, resolveInputOnBlur);

  function renderDropdown() {
    const q = input.value;
    const allowedKind = getAccountSetupCategoryKindForHiddenId(hiddenId);
    const items = filterCategoriesForSearch(q, allowedKind);
    list.innerHTML = "";
    let lastGroup = null;
    items.forEach((item) => {
      if (item.group !== lastGroup) {
        lastGroup = item.group;
        const gl = document.createElement("li");
        gl.className = "category-search__group-label";
        gl.setAttribute("role", "presentation");
        gl.textContent = item.group;
        list.appendChild(gl);
      }
      const li = document.createElement("li");
      li.className = "category-search__option";
      li.setAttribute("role", "option");
      li.innerHTML = highlightCategoryLabel(item.label, q);
      li.addEventListener("mousedown", (e) => e.preventDefault());
      li.addEventListener("click", () => commit(item));
      list.appendChild(li);
    });
    const rawQ = q.trim();
    if (rawQ && !accountSetupCategoryExactMatchItem(rawQ, allowedKind)) {
      const addLi = document.createElement("li");
      addLi.className = "category-search__option category-search__option--create";
      addLi.setAttribute("role", "option");
      addLi.dataset.createName = rawQ;
      const safe = escapeHtmlPlain(rawQ);
      addLi.innerHTML = `<span class="category-search__plus" aria-hidden="true">+</span><span class="category-search__create-text">Add “${safe}” as new category</span>`;
      addLi.addEventListener("mousedown", (e) => e.preventDefault());
      addLi.addEventListener("click", () => commit({ value: rawQ, label: rawQ, isCustom: true }));
      list.appendChild(addLi);
    }
    const opts = optionElements();
    activeIdx = opts.length ? 0 : -1;
    opts.forEach((el, j) => el.classList.toggle("category-search__option--active", j === activeIdx));
  }

  input.addEventListener("focus", () => {
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    renderDropdown();
  });

  input.addEventListener("input", () => {
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    renderDropdown();
  });

  input.addEventListener("blur", () => {
    window.setTimeout(() => {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      resolveInputOnBlur();
    }, 180);
  });

  input.addEventListener("keydown", (e) => {
    const k = e.key;
    if (k === "Escape") {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      accountSetupSyncCategorySearchDisplay(hiddenId);
      return;
    }
    if (k === "ArrowDown") {
      e.preventDefault();
      if (list.hidden) {
        list.hidden = false;
        input.setAttribute("aria-expanded", "true");
        renderDropdown();
      } else {
        const o2 = optionElements();
        if (o2.length) setActive(activeIdx + 1);
      }
      return;
    }
    if (k === "ArrowUp") {
      e.preventDefault();
      if (!list.hidden) {
        const o2 = optionElements();
        if (o2.length) setActive(activeIdx - 1);
      }
      return;
    }
    if (k === "Enter") {
      const allowedKind = getAccountSetupCategoryKindForHiddenId(hiddenId);
      const items = filterCategoriesForSearch(input.value, allowedKind);
      const opts = optionElements();
      if (!list.hidden && opts.length && activeIdx >= 0 && activeIdx < opts.length) {
        e.preventDefault();
        const el = opts[activeIdx];
        if (el.classList.contains("category-search__option--create")) {
          const nm = String(el.dataset.createName || "").trim();
          if (nm) commit({ value: nm, label: nm, isCustom: true });
        } else if (activeIdx < items.length) {
          commit(items[activeIdx]);
        }
      }
    }
  });

  accountSetupSyncCategorySearchDisplay(hiddenId);
}

// Prefetch check-email during Step 0 so Enter→Next feels instant.
const BW_EMAIL_CHECK_CACHE_MS = 5 * 60 * 1000;
let bwEmailCheckCache = { email: "", checkedAt: 0, exists: null, pending: null };
/** Bumped when final signup starts so a slow Step-0 precheck cannot modal after register succeeds. */
let bwEmailPrecheckStep0Generation = 0;
let bwSignupInFlight = false;

function hasSignupAccessToken() {
  return !!readStoredApiAccessToken();
}

function shouldShowDuplicateEmailModalFromPrecheck() {
  if (bwSignupInFlight) return false;
  if (hasSignupAccessToken()) return false;
  return true;
}

function clearEmailCheckCache() {
  bwEmailCheckCache = { email: "", checkedAt: 0, exists: null, pending: null };
}

/** Always hits the API (no stale "available" cache) before register. */
async function precheckEmailExistsFresh(email) {
  const e = String(email || "").trim().toLowerCase();
  if (!e) return null;
  if (bwEmailCheckCache.email === e) clearEmailCheckCache();
  return precheckEmailExists(email);
}

async function precheckEmailExists(email) {
  const e = String(email || "").trim().toLowerCase();
  if (!e) return null;
  const now = Date.now();
  if (bwEmailCheckCache.email === e && bwEmailCheckCache.pending) return bwEmailCheckCache.pending;
  if (bwEmailCheckCache.email === e && bwEmailCheckCache.exists != null && now - bwEmailCheckCache.checkedAt < BW_EMAIL_CHECK_CACHE_MS) {
    return { ok: true, exists: !!bwEmailCheckCache.exists, cached: true };
  }
  bwEmailCheckCache = { email: e, checkedAt: 0, exists: null, pending: null };
  const p = (async () => {
    const chk = await request("/api/auth/check-email", "POST", { email: e });
    const stillCurrent = () => bwEmailCheckCache.email === e && bwEmailCheckCache.pending === p;
    if (chk.ok) {
      const exists = !!(chk.data && chk.data.exists === true);
      if (stillCurrent()) {
        bwEmailCheckCache = { email: e, checkedAt: Date.now(), exists, pending: null };
      }
      return { ok: true, exists, cached: false };
    }
    if (stillCurrent()) bwEmailCheckCache = { email: e, checkedAt: 0, exists: null, pending: null };
    return { ok: false, exists: null, cached: false };
  })();
  bwEmailCheckCache.pending = p;
  return p;
}

/** Shorter debounce once the address looks complete so the prefetch often finishes before Next. */
function emailLooksPlausibleForPrecheckDebounce(em) {
  const s = String(em || "").trim();
  if (s.length < 6 || !s.includes("@")) return false;
  const at = s.lastIndexOf("@");
  if (at <= 0) return false;
  const domain = s.slice(at + 1);
  return domain.includes(".") && domain.length >= 3;
}

/** Fire-and-forget request to reduce perceived latency when the hosting provider cold-starts the API. */
function scheduleAuthApiWarmup() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  const apiBase = getApiBase();
  if (!apiBase) return;
  const run = () => {
    void fetch(`${apiBase}/api/auth/check-email`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify({ email: "bw-api-warmup@example.com" }),
    }).catch(() => {});
  };
  if (typeof window.requestAnimationFrame === "function") window.requestAnimationFrame(run);
  else window.setTimeout(run, 0);
}

function accountSetupStep0FieldsPassClientGate() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return false;
  if (getAccountSetupWizardStep() !== 0) return false;
  const email = (document.getElementById("email")?.value || "").trim();
  const password = document.getElementById("password")?.value || "";
  const password2 = document.getElementById("password2")?.value || "";
  if (!email || password.length < 8 || password !== password2) return false;
  return true;
}

/** Overlap network with click / Enter so Next often hits a warm cache or in-flight request. */
function speculativePrecheckEmailIfStep0Ready() {
  if (!accountSetupStep0FieldsPassClientGate()) return;
  const email = (document.getElementById("email")?.value || "").trim();
  void precheckEmailExists(email);
}

function openAccountSetupDuplicateEmailModal() {
  const el = document.getElementById("accountSetupDuplicateEmailModal");
  if (!el) return;
  if (!shouldShowDuplicateEmailModalFromPrecheck()) return;
  try {
    if (getAccountSetupWizardStep() === 0) {
      lockAccountSetupWizardStepTransition();
      document.getElementById("email")?.focus();
    } else {
      lockAccountSetupWizardStepTransition();
      setAccountSetupWizardStep(0);
      document.getElementById("email")?.focus();
    }
  } catch (_) {}
  el.classList.add("modal-overlay--open");
  el.setAttribute("aria-hidden", "false");
}

function closeAccountSetupDuplicateEmailModal() {
  const el = document.getElementById("accountSetupDuplicateEmailModal");
  if (!el) return;
  el.classList.remove("modal-overlay--open");
  el.setAttribute("aria-hidden", "true");
}

(function initAccountSetupDuplicateEmailModal() {
  const m = document.getElementById("accountSetupDuplicateEmailModal");
  if (!m) return;
  const closeBtn = document.getElementById("accountSetupDuplicateEmailClose");
  closeBtn?.addEventListener("click", () => closeAccountSetupDuplicateEmailModal());
  m.addEventListener("click", (e) => {
    if (e.target === m) closeAccountSetupDuplicateEmailModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!m.classList.contains("modal-overlay--open")) return;
    e.preventDefault();
    closeAccountSetupDuplicateEmailModal();
  });
})();

/**
 * Ignore extra primary-button activations right after a wizard step change.
 * A double-click on "Next" from step 0 would otherwise run step 2 (checking) with empty
 * account fields — which is valid — and skip straight to step 3.
 */
let accountSetupWizardStepLockUntil = 0;
function isAccountSetupWizardStepLocked() {
  return performance.now() < accountSetupWizardStepLockUntil;
}
function lockAccountSetupWizardStepTransition(ms = 480) {
  accountSetupWizardStepLockUntil = performance.now() + ms;
}

function getAccountSetupStep3Phase() {
  const p2 = document.getElementById("accountSetupWizardPanel2");
  if (!p2) return "intro";
  return p2.getAttribute("data-step3-phase") === "form" ? "form" : "intro";
}

function persistDraftStep3Phase(phase) {
  try {
    const raw = readAccountSetupDraftRaw() || {};
    raw.step3Phase = phase;
    persistAccountSetupDraftObject(raw);
  } catch (_) {}
}

function setAccountSetupStep3Phase(phase) {
  const p2 = document.getElementById("accountSetupWizardPanel2");
  const intro = document.getElementById("accountSetupWizardStep3Intro");
  const form = document.getElementById("accountSetupWizardStep3Form");
  if (!p2 || !intro || !form) return;
  const isForm = phase === "form";
  p2.setAttribute("data-step3-phase", isForm ? "form" : "intro");
  if (!isForm) {
    p2.dataset.afterSave = "";
  }
  intro.hidden = isForm;
  form.hidden = !isForm;
  persistDraftStep3Phase(isForm ? "form" : "intro");
  syncAccountSetupWizardShellButtons();
  if (isForm) refreshAccountSetupScheduleLayout();
  revealAccountSetupStepHead();
}

function isAccountSetupStep3AfterSave() {
  const p2 = document.getElementById("accountSetupWizardPanel2");
  return !!p2 && p2.dataset.afterSave === "1";
}

function setAccountSetupStep3AfterSave(on) {
  const p2 = document.getElementById("accountSetupWizardPanel2");
  if (!p2) return;
  p2.dataset.afterSave = on ? "1" : "";
  const msg = document.getElementById("accountSetupStep3Success");
  if (msg) msg.hidden = !on;
  syncAccountSetupWizardShellButtons();
}

function getAccountSetupTransactionCounts() {
  let draft = null;
  try { draft = readAccountSetupDraftRaw() || {}; } catch (_) { draft = {}; }
  const txs = Array.isArray(draft.transactions) ? draft.transactions : [];
  let incomeCount = 0;
  let expenseCount = 0;
  for (const tx of txs) {
    const kind = String((tx && tx.kind) || "").trim().toLowerCase();
    if (kind === "income") incomeCount += 1;
    else if (kind === "expense") expenseCount += 1;
  }
  return {
    incomeCount,
    expenseCount,
    totalCount: incomeCount + expenseCount,
  };
}

function accountSetupSavedRecurrenceLabel(txOrValue) {
  const labels = {
    once: "One time",
    weekly: "Weekly",
    biweekly: "Every 2 weeks",
    twice_monthly: "Twice a month",
    monthly: "Monthly",
    quarterly: "Every 3 months",
    semiannual: "Twice yearly",
    yearly: "Every year",
  };
  if (txOrValue && typeof txOrValue === "object") {
    const key = txOrValue.recurring && txOrValue.recurrence ? String(txOrValue.recurrence).trim() : "once";
    return labels[key] || "";
  }
  return labels[String(txOrValue || "").trim()] || "";
}

function accountSetupSavedDateLabel(iso) {
  const date = parseAccountSetupIsoDate(iso);
  if (!date) return "";
  try {
    return ACCOUNT_SETUP_LONG_DATE_FORMATTER.format(date);
  } catch (_) {
    return "";
  }
}

function accountSetupSavedAmountLabel(amount) {
  const n = Number(amount);
  if (!Number.isFinite(n)) return "";
  try {
    return n.toLocaleString("en-US", { style: "currency", currency: "USD" });
  } catch (_) {
    return `$${n}`;
  }
}

function accountSetupIncomeLooksLikePaycheck(txs) {
  const list = Array.isArray(txs) ? txs : [];
  for (const tx of list) {
    const kind = String((tx && tx.kind) || "").trim().toLowerCase();
    if (kind !== "income") continue;
    const label = String((tx && (tx.category || tx.description)) || "").trim().toLowerCase();
    if (label === "paycheck" || label.includes("paycheck")) return true;
  }
  return false;
}

function accountSetupStep3MoreGuidance(txs) {
  const list = Array.isArray(txs) ? txs : [];
  let income = 0;
  let expense = 0;
  for (const tx of list) {
    const kind = String((tx && tx.kind) || "").trim().toLowerCase();
    if (kind === "income") income += 1;
    else if (kind === "expense") expense += 1;
  }
  if (income > 0 && expense > 0) {
    return "You're ready to see your first forecast! You can always add more transactions later.";
  }
  if (income > 0) {
    if (accountSetupIncomeLooksLikePaycheck(list)) {
      return "Your paycheck is added! Add a bill to improve your forecast, or continue to your calendar.";
    }
    return "Your income is added! Add a bill to improve your forecast, or continue to your calendar.";
  }
  if (expense > 0) {
    return "Add income to make your forecast more complete, or continue for now.";
  }
  return "";
}

function buildAccountSetupStep3SavedItem(tx) {
  const name =
    String((tx && (tx.category || tx.description)) || "").trim() || "Uncategorized";
  const scheduleParts = [accountSetupSavedRecurrenceLabel(tx), accountSetupSavedDateLabel(tx && tx.date)].filter(Boolean);
  const item = document.createElement("li");
  item.className = "account-setup-step3-saved__item";
  const main = document.createElement("div");
  main.className = "account-setup-step3-saved__main";
  const nameEl = document.createElement("span");
  nameEl.className = "account-setup-step3-saved__name";
  name.split("/").forEach((segment, i) => {
    if (i > 0) nameEl.append("/", document.createElement("wbr"));
    nameEl.append(segment);
  });
  main.append(nameEl);
  const metaEl = document.createElement("div");
  metaEl.className = "account-setup-step3-saved__meta";
  scheduleParts.forEach((part, i) => {
    if (i > 0) metaEl.append(" · ");
    const partEl = document.createElement("span");
    partEl.className = "account-setup-step3-saved__metaPart";
    partEl.textContent = part;
    metaEl.append(partEl);
  });
  const amountEl = document.createElement("div");
  amountEl.className = "account-setup-step3-saved__amount";
  amountEl.textContent = accountSetupSavedAmountLabel(tx && tx.amount);
  item.append(main, metaEl, amountEl);
  return item;
}

function buildAccountSetupStep3SavedGroup(key, title, items) {
  const group = document.createElement("section");
  group.className = `account-setup-step3-saved__group account-setup-step3-saved__group--${key}`;
  const headingId = `accountSetupStep3Saved${title}Heading`;
  group.setAttribute("aria-labelledby", headingId);
  const heading = document.createElement("h2");
  heading.className = "account-setup-step3-saved__heading";
  heading.id = headingId;
  const count = document.createElement("span");
  count.className = "account-setup-step3-saved__count";
  count.textContent = `${items.length} added`;
  heading.append(title, " ", count);
  const listEl = document.createElement("ul");
  listEl.className = "account-setup-step3-saved__items";
  items.forEach((tx) => listEl.appendChild(buildAccountSetupStep3SavedItem(tx)));
  group.append(heading, listEl);
  return group;
}

function renderAccountSetupStep3SavedList() {
  const list = document.getElementById("accountSetupStep3List");
  const lead = document.getElementById("accountSetupStep3Lead");
  const more = document.getElementById("accountSetupStep3More");
  const summary = document.getElementById("accountSetupStep3Summary");
  if (summary) {
    summary.textContent = "";
    summary.hidden = true;
  }
  let draft = {};
  try { draft = readAccountSetupDraftRaw() || {}; } catch (_) { draft = {}; }
  const txs = Array.isArray(draft.transactions) ? draft.transactions : [];
  const hasAny = txs.length > 0;
  if (lead) lead.hidden = hasAny;
  if (more) {
    if (hasAny) {
      more.textContent = accountSetupStep3MoreGuidance(txs);
    }
    more.hidden = !hasAny;
  }
  if (!list) return;
  list.replaceChildren();
  list.hidden = !hasAny;
  const isIncome = (tx) => String((tx && tx.kind) || "").trim().toLowerCase() === "income";
  const incomeTxs = txs.filter(isIncome);
  const billTxs = txs.filter((tx) => !isIncome(tx));
  if (incomeTxs.length) list.appendChild(buildAccountSetupStep3SavedGroup("income", "Income", incomeTxs));
  if (billTxs.length) list.appendChild(buildAccountSetupStep3SavedGroup("bills", "Bills", billTxs));
}

function formatAccountSetupStep3Summary(incomeCount, expenseCount) {
  const i = Number(incomeCount) || 0;
  const e = Number(expenseCount) || 0;
  if (!i && !e) return "";
  const iPart = i === 1 ? "1 income" : `${i} income`;
  const ePart = e === 1 ? "1 bill" : `${e} bills`;
  if (i && e) return `✓ ${iPart} added · ✓ ${ePart} added`;
  if (i) return `✓ ${iPart} added`;
  return `✓ ${ePart} added`;
}

function getAccountSetupStep3HubFocusTarget() {
  const { incomeCount, expenseCount, totalCount } = getAccountSetupTransactionCounts();
  if (!incomeCount) return document.getElementById("asTxHubAddIncomeBtn");
  if (!expenseCount) return document.getElementById("asTxHubAddExpenseBtn");
  if (totalCount > 0) return signupBtn || document.getElementById("asTxHubAddExpenseBtn");
  return document.getElementById("asTxHubAddIncomeBtn");
}

function setAccountSetupStep3ActionLabel(button, label) {
  if (!button) return;
  const labelEl = button.querySelector(".account-setup-step3-actionBtn__label");
  if (labelEl) labelEl.textContent = label;
  else button.textContent = label;
}

function syncAccountSetupStep3HubState() {
  const panel = document.getElementById("accountSetupWizardPanel2");
  const intro = document.getElementById("accountSetupWizardStep3Intro");
  if (!panel || !intro) return;
  const summary = document.getElementById("accountSetupStep3Summary");

  if (summary) {
    summary.textContent = "";
    summary.hidden = true;
  }
  try { renderAccountSetupStep3SavedList(); } catch (_) {}

  const { incomeCount, expenseCount } = getAccountSetupTransactionCounts();
  const incomeBtn = document.getElementById("asTxHubAddIncomeBtn");
  const expenseBtn = document.getElementById("asTxHubAddExpenseBtn");
  const choiceWrap = intro.querySelector(".account-setup-tx-choice-wrap");

  if (incomeBtn) {
    incomeBtn.disabled = false;
    incomeBtn.classList.remove("is-complete");
    setAccountSetupStep3ActionLabel(incomeBtn, incomeCount > 0 ? "Add another income" : "Add income");
    incomeBtn.classList.toggle("account-setup-step3-actionBtn--secondary", incomeCount > 0);
  }
  if (expenseBtn) {
    expenseBtn.disabled = false;
    expenseBtn.classList.remove("is-complete");
    setAccountSetupStep3ActionLabel(expenseBtn, expenseCount > 0 ? "Add another bill" : "Add bill");
    const emphasizeBill = incomeCount > 0 && expenseCount === 0;
    expenseBtn.classList.toggle("account-setup-step3-actionBtn--emphasize", emphasizeBill);
  }
  if (choiceWrap) {
    choiceWrap.dataset.hubPriority =
      incomeCount > 0 && expenseCount === 0 ? "bill" : incomeCount === 0 && expenseCount > 0 ? "income" : "";
  }
}

function getAccountSetupExpensePhase() {
  const p3 = document.getElementById("accountSetupWizardPanel3");
  if (!p3) return "intro";
  return p3.getAttribute("data-expense-phase") === "form" ? "form" : "intro";
}

function persistDraftExpensePhase(phase) {
  try {
    const raw = readAccountSetupDraftRaw() || {};
    raw.expensePhase = phase;
    persistAccountSetupDraftObject(raw);
  } catch (_) {}
}

function setAccountSetupExpensePhase(phase) {
  const p3 = document.getElementById("accountSetupWizardPanel3");
  const intro = document.getElementById("accountSetupWizardStep4Intro");
  const form = document.getElementById("accountSetupWizardStep4Form");
  if (!p3 || !form) return;
  const isForm = phase === "form";
  p3.setAttribute("data-expense-phase", isForm ? "form" : "intro");
  if (!isForm) {
    p3.dataset.afterSave = "";
  }
  if (intro) intro.hidden = isForm;
  form.hidden = !isForm;
  persistDraftExpensePhase(isForm ? "form" : "intro");
  syncAccountSetupWizardShellButtons();
  if (isForm) refreshAccountSetupScheduleLayout();
  revealAccountSetupStepHead();
}

function isAccountSetupExpenseAfterSave() {
  const p3 = document.getElementById("accountSetupWizardPanel3");
  return !!p3 && p3.dataset.afterSave === "1";
}

function setAccountSetupExpenseAfterSave(on) {
  const p3 = document.getElementById("accountSetupWizardPanel3");
  if (!p3) return;
  p3.dataset.afterSave = on ? "1" : "";
  const msg = document.getElementById("accountSetupStep4Success");
  if (msg) msg.hidden = !on;
  syncAccountSetupWizardShellButtons();
}

let accountSetupResumeMode = false;
let accountSetupVerifiedNoFamily = false;

function syncAccountSetupBackButtonVisibility() {
  if (!accountSetupBackBtn) return;
  if (!document.getElementById("accountSetupWizard")) return;
  const s = getAccountSetupWizardStep();
  if (s <= 0 || ((accountSetupResumeMode || accountSetupVerifiedNoFamily) && s <= 1)) {
    accountSetupBackBtn.style.display = "none";
    return;
  }
  accountSetupBackBtn.style.removeProperty("display");
}

/**
 * Logical step → user-facing "Step N of 4" mapping. The wizard has five logical
 * steps (0..4) but only four perceptible phases — both transaction panels (2 and 3)
 * share Step 3 of 4 because they are the same "recurring items" activity.
 */
function getAccountSetupDisplayStepNumber(step) {
  if (step <= 0) return 1;
  if (step === 1) return 2;
  if (step === 2 || step === 3) return 3;
  return 4;
}

/** One sample link. "Back" only when this visit came from a sample forecast. */
function syncAccountSetupSampleLink() {
  const link = document.getElementById("accountSetupBackToSample");
  if (!link) return;
  let backHref = "";
  try {
    const ref = document.referrer || "";
    if (ref) {
      const url = new URL(ref);
      if (url.origin === window.location.origin) {
        const path = url.pathname || "";
        if (path === "/preview" || path.indexOf("/preview/") === 0) {
          backHref = path.endsWith("/") ? path : path + "/";
          if (url.search) backHref += url.search;
        }
      }
    }
  } catch (_) {}
  if (backHref) {
    link.textContent = "Back to sample forecast";
    link.setAttribute("href", backHref);
  } else {
    link.textContent = "Explore a sample forecast";
    link.setAttribute("href", "/preview/");
  }
  link.hidden = false;
}

/** Per-step copy. Title + subtitle are intentionally outcome-oriented, not "now…". */
function getAccountSetupStepCopy(step, ctx) {
  const phase3 = ctx && ctx.step3Phase;
  switch (step) {
    case 0:
      return {
        title: "Create your account",
        subtitle: "Start your 14-day free trial. No credit card required.",
      };
    case 1:
      return {
        title: "Start with your current checking balance",
        subtitle:
          "This gives us the starting point for your forecast. Your setup is saved on this device until you finish. Started on another device? Enter it again here.",
      };
    case 2: {
      if (phase3 === "form") {
        return {
          title: "Add an upcoming paycheck or bill",
          subtitle: "Add what’s coming in and going out so we can start forecasting your balance.",
        };
      }
      return {
        title: "Add your first income & expenses",
        subtitle: "Start building your checking forecast. Your progress is saved on this device until you finish.",
      };
    }
    case 3:
      return {
        title: "Add another recurring item",
        subtitle: "Start with the recurring bills that have the biggest impact on checking.",
      };
    case 4:
      return {
        title: "What matters most to you?",
        subtitle: "Choose what you'd most like help with.",
        subtitleMore: "You can select more than one.",
        optionalMark: "(optional)",
      };
    default:
      return { title: "Let’s build your forecast", subtitle: "Start simple. You can refine everything later." };
  }
}

function showAccountSetupStep0Error(message, focusFieldId) {
  setCallout(signupCalloutEl, message, "error");
  try {
    signupCalloutEl?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (_) {}
  if (focusFieldId) {
    window.setTimeout(() => {
      try {
        document.getElementById(focusFieldId)?.focus({ preventScroll: true });
      } catch (_) {}
    }, 0);
  }
}

function initAccountSetupWizardShell() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  try {
    syncAccountSetupWizardShellButtons();
  } catch (_) {}
}

function syncAccountSetupWizardShellButtons() {
  const s = getAccountSetupWizardStep();
  const stepLabel = document.getElementById("accountSetupWizardStepLabel");
  const eyebrow = document.getElementById("accountSetupWizardEyebrow");
  const reassurance = document.getElementById("accountSetupWizardReassurance");
  const subEyebrow = document.getElementById("accountSetupWizardSubeyebrow");
  const saveInc = document.getElementById("asTxSaveIncomeBtn");
  const cancelInc = document.getElementById("asTxCancelIncomeBtn");
  const saveExp = document.getElementById("asExpSaveBtn");
  const cancelExp = document.getElementById("asExpCancelBtn");
  const hubAddIncome = document.getElementById("asTxHubAddIncomeBtn");
  const hubAddExpense = document.getElementById("asTxHubAddExpenseBtn");
  const successAddExpense = document.getElementById("asStep3SuccessAddExpenseBtn");
  const successAddIncome = document.getElementById("asStep3SuccessAddIncomeBtn");
  const successContinue = document.getElementById("asStep3ContinueBtn");
  const actionsShell = document.getElementById("accountSetupActions");
  const continueGateHint = document.getElementById("accountSetupContinueGateHint");
  const forecastReadyHint = document.getElementById("accountSetupStep3ForecastReady");
  if (!document.getElementById("accountSetupWizard")) return;

  const hideContinueGateHint = () => {
    if (continueGateHint) continueGateHint.hidden = true;
    if (forecastReadyHint) forecastReadyHint.hidden = true;
    if (signupBtn) signupBtn.removeAttribute("aria-describedby");
  };

  try {
  hideContinueGateHint();
  for (const el of [saveInc, cancelInc, saveExp, cancelExp]) {
    if (el) el.style.display = "none";
  }
  if (addMoreTxBtn) addMoreTxBtn.style.display = "none";
  // Default: hide skip. We'll selectively show it on Step 3 once a tx exists.
  if (accountSetupSkipBtn) accountSetupSkipBtn.style.display = "none";
  if (actionsShell) actionsShell.classList.remove("account-setup-actions--step3-success");

  // Step-aware narrative copy: "Step N of 4" label + a precise headline and subline.
  // We read the draft once for the title decision (form/after-save/intro) to keep
  // the headline in sync with what's already on screen.
  try {
    const draft = readAccountSetupDraftRaw() || {};
    const txs = Array.isArray(draft.transactions) ? draft.transactions : [];
    const copy = getAccountSetupStepCopy(s, {
      step3Phase: getAccountSetupStep3Phase(),
      step3After: isAccountSetupStep3AfterSave(),
      hasAnyTransaction: txs.length > 0,
    });
    if (stepLabel) stepLabel.textContent = `Step ${getAccountSetupDisplayStepNumber(s)} of 4`;
    if (eyebrow) eyebrow.textContent = copy.title;
    if (reassurance) reassurance.hidden = true;
    if (subEyebrow) {
      subEyebrow.replaceChildren();
      if (copy.subtitleMore) {
        const first = document.createElement("span");
        first.className = "account-setup-wizard__subline";
        first.textContent = copy.subtitle;
        const second = document.createElement("span");
        second.className = "account-setup-wizard__subline";
        second.textContent = copy.subtitleMore;
        if (copy.optionalMark) {
          const mark = document.createElement("span");
          mark.className = "account-setup-wizard__optional";
          mark.textContent = copy.optionalMark;
          second.append(" ", mark);
        }
        subEyebrow.append(first, second);
      } else {
        subEyebrow.textContent = copy.subtitle;
        if (copy.optionalMark) {
          const mark = document.createElement("span");
          mark.className = "account-setup-wizard__optional";
          mark.textContent = copy.optionalMark;
          subEyebrow.append(" ", mark);
        }
      }
      subEyebrow.hidden = false;
    }
    syncAccountSetupSampleLink();
  } catch (_) {
    if (stepLabel) stepLabel.textContent = `Step ${getAccountSetupDisplayStepNumber(s)} of 4`;
    if (eyebrow) eyebrow.textContent = "Let’s build your forecast";
    if (reassurance) reassurance.hidden = true;
    if (subEyebrow) subEyebrow.hidden = false;
    syncAccountSetupSampleLink();
  }

  try {
    if (s === 2) syncAccountSetupStep3HubState();
  } catch (_) {}

  if (s < 2) {
    if (signupBtn) {
      signupBtn.style.display = "";
      signupBtn.disabled = false;
      signupBtn.textContent = s === 0 ? "Create my account" : "Next";
      signupBtn.classList.remove("secondary");
      signupBtn.classList.add("top-nav__logout");
    }
    return;
  }

  if (s === 2) {
    const phase = getAccountSetupStep3Phase();
    if (phase === "form") {
      hideContinueGateHint();
      if (saveInc) saveInc.style.display = "inline-flex";
      if (cancelInc) cancelInc.style.display = "inline-flex";
      if (signupBtn) signupBtn.style.display = "none";
      if (saveInc) saveInc.textContent = isAccountSetupStep3AfterSave() ? "Next" : "Save transaction";
      if (cancelInc) cancelInc.textContent = "Cancel";
      if (addMoreTxBtn) addMoreTxBtn.style.display = "none";
      const msg = document.getElementById("accountSetupStep3Success");
      if (msg) msg.hidden = true;
      if (successAddExpense) successAddExpense.hidden = true;
      if (successAddIncome) successAddIncome.hidden = true;
      if (successContinue) successContinue.hidden = true;
    } else {
      if (signupBtn) {
        signupBtn.style.display = "";
        const { incomeCount, expenseCount, totalCount } = getAccountSetupTransactionCounts();
        const hasMinForForecast = incomeCount >= 1 && expenseCount >= 1;
        signupBtn.textContent = "Continue";
        signupBtn.classList.remove("secondary");
        signupBtn.classList.add("top-nav__logout");
        signupBtn.disabled = totalCount < 1;
        if (forecastReadyHint) forecastReadyHint.hidden = true;
        if (continueGateHint) {
          continueGateHint.hidden = totalCount >= 1;
        }
        signupBtn.removeAttribute("aria-describedby");
        if (totalCount < 1) {
          signupBtn.setAttribute("aria-describedby", "accountSetupContinueGateHint");
        } else if (hasMinForForecast) {
          signupBtn.setAttribute("aria-describedby", "accountSetupStep3More");
        }
      }
      if (accountSetupSkipBtn) accountSetupSkipBtn.style.display = "none";
      if (hubAddIncome) hubAddIncome.disabled = false;
      if (hubAddExpense) hubAddExpense.disabled = false;
      if (successContinue) successContinue.hidden = true;
    }
    return;
  }

  if (s === 3) {
    const phase = getAccountSetupExpensePhase();
    if (phase === "form") {
      if (saveExp) saveExp.style.display = "inline-flex";
      if (cancelExp) cancelExp.style.display = "inline-flex";
      if (signupBtn) signupBtn.style.display = "none";
      const after = isAccountSetupExpenseAfterSave();
      if (saveExp) saveExp.textContent = after ? "Add Another Transaction" : "Next";
      if (cancelExp) cancelExp.textContent = after ? "Continue Setup" : "Cancel";
      const msg = document.getElementById("accountSetupStep4Success");
      if (msg) {
        const textEl = msg.querySelector(".account-setup-step3-form__successText");
        if (textEl) textEl.textContent = "✓ Your forecast is taking shape";
        msg.hidden = !after;
        if (after) {
          try { renderAccountSetupSuccessSummary("accountSetupStep4SuccessSummary"); } catch (_) {}
        }
      }
    } else if (signupBtn) {
      signupBtn.style.display = "none";
    }
    return;
  }

  if (s === 4) {
    if (signupBtn) {
      signupBtn.style.display = "";
      signupBtn.textContent = "See My Forecast";
      signupBtn.disabled = false;
      // Ensure primary styling in the final step as well.
      signupBtn.classList.remove("secondary");
      signupBtn.classList.add("top-nav__logout");
    }
  }
  } finally {
    syncAccountSetupBackButtonVisibility();
  }
}

function initAccountSetupCardAccordion() {
  if (!isAccountSetupPath()) return;
  if (document.getElementById("accountSetupWizard")) return;
  const wrap = document.getElementById("accountSetupCards");
  if (!wrap) return;
  if (wrap.dataset.asAccordionInit === "1") return;
  wrap.dataset.asAccordionInit = "1";

  const cards = [...wrap.querySelectorAll("section.account-setup-card[data-as-card]")];
  if (!cards.length) return;

  function setCollapsed(card, collapsed) {
    card.classList.toggle("is-collapsed", collapsed);
    const btn = card.querySelector("button.account-setup-card__toggle");
    if (btn) btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  }

  for (const card of cards) {
    const btn = card.querySelector("button.account-setup-card__toggle");
    if (!btn) continue;
    btn.addEventListener("click", () => {
      const isCollapsed = card.classList.contains("is-collapsed");
      if (isCollapsed) {
        // True accordion behavior: expanding one collapses the others.
        for (const other of cards) {
          setCollapsed(other, other !== card);
        }
      } else {
        // Allow collapsing the currently-open card.
        setCollapsed(card, true);
      }
    });
  }

  // Initialize aria-expanded from the current DOM state.
  for (const c of cards) {
    const btn = c.querySelector("button.account-setup-card__toggle");
    if (!btn) continue;
    const collapsed = c.classList.contains("is-collapsed");
    btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  }
}

function isAccountSetupPath() {
  try {
    return String(window.location.pathname || "").includes("account-setup");
  } catch (_) {
    return false;
  }
}

function isSignupPath() {
  try {
    return String(window.location.pathname || "").includes("/signup");
  } catch (_) {
    return false;
  }
}

function getAccountSetupWizardStep() {
  const w = document.getElementById("accountSetupWizard");
  if (!w) return 0;
  const n = parseInt(w.dataset.step || "0", 10);
  return Number.isFinite(n) ? Math.min(4, Math.max(0, n)) : 0;
}

function persistAccountSetupWizardMeta(stepIndex) {
  try {
    const prev = readAccountSetupDraftRaw();
    const raw = prev && typeof prev === "object" && !Array.isArray(prev) ? { ...prev } : {};
    raw.wizardStep = stepIndex;
    raw.wizardFlowVersion = ACCOUNT_SETUP_WIZARD_FLOW_VERSION;
    persistAccountSetupDraftObject(raw);
  } catch (_) {}
}

/** Put the step label, progress, and heading at the top. No motion. */
function revealAccountSetupStepHead() {
  const head = document.querySelector("#accountSetupWizard .account-setup-wizard__stepHead");
  if (!head) {
    try { window.scrollTo(0, 0); } catch (_) {}
    return;
  }
  try {
    head.scrollIntoView({ block: "start", inline: "nearest", behavior: "auto" });
  } catch (_) {
    try { window.scrollTo(0, 0); } catch (__) {}
  }
}

function setAccountSetupWizardStep(step, opts = {}) {
  const skipPersist = !!opts.skipPersist;
  const w = document.getElementById("accountSetupWizard");
  const track = document.getElementById("accountSetupWizardTrack");
  if (!w || !track) return;
  const s = Math.min(4, Math.max(0, step));
  w.dataset.step = String(s);
  const activePanelIndex = ACCOUNT_SETUP_PANEL_FOR_STEP[s];
  /* Show one panel at a time (avoid translateX(%): % is vs. track width and can misalign panels). */
  if (track.style.transform) track.style.removeProperty("transform");

  for (let i = 0; i < 5; i++) {
    const p = document.getElementById(`accountSetupWizardPanel${i}`);
    if (!p) continue;
    const active = i === activePanelIndex;
    p.classList.toggle("account-setup-wizard__panel--active", active);
    p.setAttribute("aria-hidden", active ? "false" : "true");
    if (active) p.removeAttribute("inert");
    else p.setAttribute("inert", "");
  }

  const displayStepNum = getAccountSetupDisplayStepNumber(s);
  const pct = (displayStepNum / 4) * 100;
  w.style.setProperty("--as-wizard-progress-pct", `${pct}%`);
  const prog = document.getElementById("accountSetupWizardProgress");
  if (prog) prog.setAttribute("aria-valuenow", String(displayStepNum));

  if (addMoreTxBtn) addMoreTxBtn.style.display = "none";
  syncAccountSetupWizardShellButtons();

  if (!skipPersist) persistAccountSetupWizardMeta(s);

  // Step 2: land on the editable account name so it feels obviously customizable.
  if (s === 1) {
    focusAccountSetupAccountNameInput();
    applyAccountStartingBalanceDate();
  }

  if (s < 2 && document.getElementById("accountSetupWizardPanel2")) {
    const p2 = document.getElementById("accountSetupWizardPanel2");
    const intro = document.getElementById("accountSetupWizardStep3Intro");
    const form = document.getElementById("accountSetupWizardStep3Form");
    p2.setAttribute("data-step3-phase", "intro");
    if (intro) intro.hidden = false;
    if (form) form.hidden = true;
    const kt = document.getElementById("accountSetupKindToggle");
    if (kt) kt.classList.remove("account-setup-kind-toggle--income-only");
  }
  if (s < 3 && document.getElementById("accountSetupWizardPanel3")) {
    const p3 = document.getElementById("accountSetupWizardPanel3");
    const intro3 = document.getElementById("accountSetupWizardStep4Intro");
    const form3 = document.getElementById("accountSetupWizardStep4Form");
    p3.setAttribute("data-expense-phase", "intro");
    if (intro3) intro3.hidden = false;
    if (form3) form3.hidden = true;
    const kte = document.getElementById("accountSetupExpenseKindToggle");
    if (kte) kte.classList.remove("account-setup-kind-toggle--expense-only");
  }
  revealAccountSetupStepHead();
}

function toMoneyNumber(raw) {
  const p = parseAccountSetupCushionRaw(raw);
  return p.ok && !p.empty ? p.num : null;
}

/** Display dollars in onboarding fields (comma grouping; decimals only when typed). */
function formatAccountSetupMoneyDisplay(raw, num) {
  const n = typeof num === "number" ? num : null;
  if (n == null || !Number.isFinite(n)) return "";
  const rawStr = String(raw ?? "").trim();
  const showDecimals = rawStr.includes(".") || Math.abs(n % 1) > 1e-9;
  if (showDecimals) {
    return n.toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }
  return n.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function formatAccountSetupMoneyField(el) {
  if (!el) return;
  const parsed = parseAccountSetupCushionRaw(el.value);
  if (!parsed.ok || parsed.empty) return;
  el.value = formatAccountSetupMoneyDisplay(el.value, parsed.num);
}

function bindAccountSetupMoneyField(el) {
  if (!el || el.dataset.bwMoneyBound === "1") return;
  el.dataset.bwMoneyBound = "1";
  el.addEventListener("blur", () => formatAccountSetupMoneyField(el));
  el.addEventListener("focus", () => {
    const parsed = parseAccountSetupCushionRaw(el.value);
    if (!parsed.ok || parsed.empty) return;
    const n = parsed.num;
    el.value = Math.abs(n % 1) > 1e-9 ? String(n) : String(Math.trunc(n));
  });
}

function initAccountSetupMoneyFields() {
  for (const id of [
    "accountStartingBalance",
    "accountSetupKeepInChecking",
    "asTxAmount",
    "asExpTxAmount",
  ]) {
    const el = document.getElementById(id);
    bindAccountSetupMoneyField(el);
    formatAccountSetupMoneyField(el);
  }
}

/** Default minimum balance saved on signup when the user does not enter their own. */
const DEFAULT_SIGNUP_MIN_BALANCE_THRESHOLD = 1000;

/** User-entered cushion amount, or the signup default when the field is blank. */
function resolveSignupMinBalanceThreshold(cushionP) {
  if (cushionP && cushionP.ok && !cushionP.empty && Number.isFinite(cushionP.num) && cushionP.num > 0) {
    return cushionP.num;
  }
  return DEFAULT_SIGNUP_MIN_BALANCE_THRESHOLD;
}

function resolveMinBalanceThresholdFromSignupDraft(draft) {
  const raw = draft?.account?.balance_threshold_min;
  if (raw !== undefined && raw !== null && raw !== "") {
    const n = Number(raw);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return DEFAULT_SIGNUP_MIN_BALANCE_THRESHOLD;
}

/** Same rules as app balance-threshold inputs: optional, allows $/commas. */
function parseAccountSetupCushionRaw(raw) {
  const trimmed = String(raw ?? "").trim();
  if (!trimmed) return { ok: true, empty: true, num: null };
  const cleaned = trimmed.replace(/[$,\s]/g, "");
  if (!cleaned || cleaned === "-" || cleaned === "." || cleaned === "-.") return { ok: false };
  const n = Number(cleaned);
  if (!Number.isFinite(n) || n < 0) return { ok: false };
  return { ok: true, empty: false, num: n };
}

function accountSetupCheckingCushionRawFromDom() {
  return String(document.getElementById("accountSetupKeepInChecking")?.value ?? "").trim();
}

function getAccountSetupStep() {
  if (!isAccountSetupPath()) return "account";
  if (document.getElementById("accountSetupWizard")) {
    return getAccountSetupWizardStep() >= 2 ? "transactions" : "account";
  }
  if (!accountSetupTransactionsSectionEl) return "account";
  return accountSetupTransactionsSectionEl.hidden ? "account" : "transactions";
}

function setAccountSetupStep(step) {
  if (!isAccountSetupPath()) return;
  if (document.getElementById("accountSetupWizard")) {
    if (step === "transactions") setAccountSetupWizardStep(2);
    else setAccountSetupWizardStep(1);
    return;
  }
  if (!accountSetupAccountSectionEl || !accountSetupTransactionsSectionEl) return;
  const s = step === "transactions" ? "transactions" : "account";
  accountSetupAccountSectionEl.hidden = s !== "account";
  accountSetupTransactionsSectionEl.hidden = s !== "transactions";
  if (signupBtn) signupBtn.textContent = s === "account" ? "Next" : "Create Account";
  if (addMoreTxBtn) addMoreTxBtn.style.display = s === "transactions" ? "inline-flex" : "none";
}

function isoTodayLocal() {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function rememberAccountSetupBalanceDate(dateValue) {
  const next = accountSetupDraftIsoDate(dateValue);
  if (!next) return;
  const raw = readAccountSetupDraftRaw() || {};
  const account = raw.account && typeof raw.account === "object" ? { ...raw.account } : {};
  if (accountSetupDraftIsoDate(account.starting_balance_date) === next) return;
  account.starting_balance_date = next;
  if (!account.type) account.type = "checking";
  raw.account = account;
  persistAccountSetupDraftObject(raw);
}

/** Show the saved date, or today when none was entered. Assign it after the field is visible. */
function applyAccountStartingBalanceDate() {
  if (!isAccountSetupPath()) return;
  const el = document.getElementById("accountStartingBalanceDate");
  const panel = document.getElementById("accountSetupWizardPanel1");
  if (!el || !panel) return;
  if (panel.hasAttribute("inert") || getComputedStyle(panel).display === "none") return;
  const draft = readAccountSetupDraftRaw();
  const saved = draft && draft.account ? draft.account.starting_balance_date : "";
  const next =
    typeof accountSetupBalanceDateValue === "function"
      ? accountSetupBalanceDateValue(saved, el.value, isoTodayLocal())
      : accountSetupDraftIsoDate(el.value) || accountSetupDraftIsoDate(saved) || isoTodayLocal();
  if (!accountSetupDraftIsoDate(next)) return;
  const write = () => {
    if (!el.isConnected) return;
    el.value = next;
  };
  write();
  window.requestAnimationFrame(write);
  rememberAccountSetupBalanceDate(next);
}

function bindAccountSetupBalanceDate() {
  const el = document.getElementById("accountStartingBalanceDate");
  if (!el || el.dataset.bwDateBound === "1") return;
  el.dataset.bwDateBound = "1";
  const save = () => {
    const value = accountSetupDraftIsoDate(el.value);
    if (value) rememberAccountSetupBalanceDate(value);
  };
  el.addEventListener("change", save);
  el.addEventListener("input", save);
  document.getElementById("accountSetupBackToSample")?.addEventListener("click", save);
}

function ensureAccountStartingBalanceDateDefault() {
  applyAccountStartingBalanceDate();
}

function ensureAccountSetupDefaultAccountName() {
  if (!isAccountSetupPath()) return;
  const el = document.getElementById("accountName");
  if (!el) return;
  try {
    const raw = readAccountSetupDraftRaw();
    if (raw && raw.account && String(raw.account.name || "").trim()) return;
  } catch (_) {}
  if (!String(el.value || "").trim()) el.value = "Checking";
}

function focusAccountSetupAccountNameInput() {
  const el = document.getElementById("accountName");
  if (!el) return;
  window.setTimeout(() => {
    try {
      el.focus({ preventScroll: true });
      if (String(el.value || "").trim()) el.select();
    } catch (_) {}
  }, 0);
}

function canAdvanceAccountSetupAccountStep({
  accountName,
  accountStartingBalanceRaw,
  accountStartingBalance,
  accountStartingBalanceDate,
  checkingCushionRaw = "",
}) {
  const cushionP = parseAccountSetupCushionRaw(String(checkingCushionRaw ?? ""));
  const anyAccount =
    !!accountName ||
    (accountStartingBalanceRaw != null && String(accountStartingBalanceRaw).trim() !== "") ||
    !!accountStartingBalanceDate;
  if (anyAccount) {
    if (!accountName)
      return {
        ok: false,
        message: "Account name is required (or leave the account section blank).",
        focusFieldId: "accountName",
      };
    if (accountStartingBalance == null)
      return {
        ok: false,
        message:
          "Enter today's available balance in Starting Balance (the first dollar field under Account name). The lower field is for your cushion only—not your current balance.",
        focusFieldId: "accountStartingBalance",
      };
    if (!accountStartingBalanceDate)
      return {
        ok: false,
        message: "Choose a Balance as of date (or leave the account section blank).",
        focusFieldId: "accountStartingBalanceDate",
      };
    if (!cushionP.ok) {
      return {
        ok: false,
        message: "Use a number for your comfortable minimum balance, or clear the field to use the $1,000 default.",
        focusFieldId: "accountSetupKeepInChecking",
      };
    }
  }
  const cushionThresholdMin = anyAccount ? resolveSignupMinBalanceThreshold(cushionP) : null;
  return { ok: true, anyAccount, cushionThresholdMin };
}

/** Applies account-step validation error banner and focuses the offending field when possible. */
function showAccountSetupAccountGateError(gate) {
  if (!gate || gate.ok) return false;
  setCallout(signupCalloutEl, gate.message, "error");
  const fid = gate.focusFieldId;
  if (fid && typeof fid === "string") {
    window.setTimeout(() => {
      try {
        const el = document.getElementById(fid);
        if (!el) return;
        el.scrollIntoView({ block: "nearest", behavior: "smooth" });
        el.focus({ preventScroll: true });
      } catch (_) {}
    }, 0);
  }
  return true;
}

function goToAccountSetup() {
  if (!signupBtn) return;
  setCallout(signupCalloutEl, "", "");
  const q = window.location.search || "";
  window.location.assign("/account-setup" + q);
}

function goToSignupFromAccountSetup() {
  if (!signupBtn) return;
  setCallout(signupCalloutEl, "", "");
  try {
    const existingDraft = readAccountSetupDraftRaw() || {};
    const existingTransactions = Array.isArray(existingDraft.transactions) ? existingDraft.transactions : [];

    const accountName = (document.getElementById("accountName")?.value || "").trim();
    const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
    const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
    const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
    const checkingCushionRaw = accountSetupCheckingCushionRawFromDom();
    const gate = canAdvanceAccountSetupAccountStep({
      accountName,
      accountStartingBalanceRaw,
      accountStartingBalance,
      accountStartingBalanceDate,
      checkingCushionRaw,
    });
    if (showAccountSetupAccountGateError(gate)) return;

    const parsedTx = readAccountSetupTransactionFromInputs();
    const anyTx = !parsedTx.empty;
    if (anyTx) {
      if (!parsedTx.ok) {
        rejectAccountSetupParsedTransaction("asTx", parsedTx);
        return;
      }
    }
    persistAccountSetupDraftObject({
        ...existingDraft,
        ...(gate.anyAccount
          ? {
              account: {
                name: accountName,
                type: "checking",
                starting_balance: accountStartingBalance,
                starting_balance_date: accountStartingBalanceDate,
                balance_threshold_min: gate.cushionThresholdMin,
              },
            }
          : {}),
        ...(anyTx
          ? {
              transactions: [...existingTransactions, parsedTx.tx],
            }
          : { transactions: existingTransactions }),
        step: "transactions",
    });
  } catch (e) {
    setCallout(signupCalloutEl, (e && e.message) || "Could not continue.", "error");
    return;
  }
  const q = window.location.search || "";
  window.location.assign("/account-setup/" + (q || ""));
}

function readAccountSetupDraftRaw() {
  const raw = readAccountSetupDraftJsonFromStorage();
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch (_) {
    return null;
  }
}

const ACCOUNT_SETUP_REPEAT_RECURRENCES = new Set([
  "monthly",
  "twice_monthly",
  "biweekly",
  "weekly",
  "semiannual",
  "yearly",
  "quarterly",
]);

const ACCOUNT_SETUP_LONG_DATE_FORMATTER = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
});
const ACCOUNT_SETUP_MONTH_DAY_FORMATTER = new Intl.DateTimeFormat("en-US", {
  month: "long",
  day: "numeric",
});
const ACCOUNT_SETUP_WEEKDAY_FORMATTER = new Intl.DateTimeFormat("en-US", {
  weekday: "long",
});

function normalizeAccountSetupRecurrenceSelection(raw) {
  const v = String(raw || "").trim().toLowerCase();
  if (!v || v === "once") return null;
  return ACCOUNT_SETUP_REPEAT_RECURRENCES.has(v) ? v : null;
}

function accountSetupFrequencyKind(prefix) {
  const group = prefix === "asExp" ? "asExpTxKind" : "asTxKind";
  const kind = String(document.querySelector(`input[name="${group}"]:checked`)?.value || "").trim();
  return kind === "income" ? "income" : "expense";
}

function accountSetupFrequencyQuestion(kind) {
  return kind === "income" ? "How often do you get paid?" : "How often do you pay this?";
}

function accountSetupFrequencyRequiredMessage(kind) {
  return kind === "income" ? "Choose how often you get paid." : "Choose how often you pay this.";
}

function accountSetupFrequencyErrorEl(prefix) {
  return document.getElementById(prefix === "asExp" ? "asExpFrequencyError" : "asTxFrequencyError");
}

function clearAccountSetupFrequencyError(prefix) {
  const err = accountSetupFrequencyErrorEl(prefix);
  if (err) {
    err.textContent = "";
    err.hidden = true;
  }
  const fields = getAccountSetupScheduleFields(prefix);
  if (fields.recurrenceEl) fields.recurrenceEl.removeAttribute("aria-invalid");
}

function showAccountSetupFrequencyError(prefix, message) {
  const err = accountSetupFrequencyErrorEl(prefix);
  if (err) {
    err.textContent = message || accountSetupFrequencyRequiredMessage(accountSetupFrequencyKind(prefix));
    err.hidden = false;
  }
  const fields = getAccountSetupScheduleFields(prefix);
  if (fields.recurrenceEl) {
    fields.recurrenceEl.setAttribute("aria-invalid", "true");
    try {
      fields.recurrenceEl.focus();
    } catch (_) {}
  }
}

function accountSetupCategoryFieldIds(prefix) {
  return prefix === "asExp"
    ? { hiddenId: "asExpTxCategory", searchId: "asExpTxCategorySearch", errorId: "asExpTxCategoryError" }
    : { hiddenId: "asTxCategory", searchId: "asTxCategorySearch", errorId: "asTxCategoryError" };
}

function clearAccountSetupCategoryError(prefix) {
  const ids = accountSetupCategoryFieldIds(prefix);
  const err = document.getElementById(ids.errorId);
  if (err) {
    err.textContent = "";
    err.hidden = true;
  }
  document.getElementById(ids.searchId)?.removeAttribute("aria-invalid");
}

function showAccountSetupCategoryError(prefix, message) {
  const ids = accountSetupCategoryFieldIds(prefix);
  const err = document.getElementById(ids.errorId);
  if (err) {
    err.textContent = message || ACCOUNT_SETUP_CATEGORY_REQUIRED_MESSAGE;
    err.hidden = false;
  }
  const search = document.getElementById(ids.searchId);
  if (search) {
    search.setAttribute("aria-invalid", "true");
    try {
      search.focus();
    } catch (_) {}
  }
}

function rejectAccountSetupParsedTransaction(prefix, parsed) {
  const msg = (parsed && parsed.message) || "Please complete the transaction.";
  if (parsed && parsed.categoryMissing) {
    clearAccountSetupFrequencyError(prefix);
    showAccountSetupCategoryError(prefix, msg);
    return;
  }
  if (parsed && parsed.frequencyMissing) {
    showAccountSetupFrequencyError(prefix, msg);
    return;
  }
  clearAccountSetupFrequencyError(prefix);
  const focusId = /second monthly/i.test(msg)
    ? accountSetupSecondDayFocusId(prefix)
    : /date|first day/i.test(msg)
      ? prefix === "asExp"
        ? "asExpTxDate"
        : "asTxDate"
      : null;
  revealAccountSetupFormError(msg, focusId);
}

function parseAccountSetupIsoDate(iso) {
  const raw = String(iso || "").trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return null;
  const y = Number(raw.slice(0, 4));
  const m = Number(raw.slice(5, 7));
  const d = Number(raw.slice(8, 10));
  if (!Number.isFinite(y) || !Number.isFinite(m) || !Number.isFinite(d)) return null;
  return new Date(y, m - 1, d, 12, 0, 0, 0);
}

function formatAccountSetupOrdinalDay(n, opts = {}) {
  const day = Number(n);
  if (!Number.isFinite(day) || day < 1) return "";
  if (opts.useLastDayLabel && day === 31) return "last day";
  const mod100 = day % 100;
  const mod10 = day % 10;
  let suffix = "th";
  if (mod100 < 11 || mod100 > 13) {
    if (mod10 === 1) suffix = "st";
    else if (mod10 === 2) suffix = "nd";
    else if (mod10 === 3) suffix = "rd";
  }
  return `${day}${suffix}`;
}

/** `yyyy-mm-dd` for `<input type="date">`; prefers the checking account starting-balance date when set. */
function accountSetupDefaultNextDateIso() {
  try {
    const bal = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(bal)) return bal;
  } catch (_) {}
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function revealAccountSetupFormError(message, focusElId) {
  setCallout(signupCalloutEl, message || "Please complete the transaction.", "error");
  try {
    signupCalloutEl?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (_) {}
  if (focusElId) {
    try {
      document.getElementById(focusElId)?.focus();
    } catch (_) {}
  }
}

function getAccountSetupScheduleFields(prefix) {
  const p = prefix === "asExp" ? "asExp" : "asTx";
  return {
    ...getAccountSetupScheduleBaseFields(p),
    secondMonthlyDateEl: document.getElementById(`${p}SecondMonthlyDate`),
    secondMonthlyDateError: document.getElementById(`${p}SecondMonthlyDateError`),
  };
}

function getAccountSetupScheduleBaseFields(prefix) {
  if (prefix === "asExp") {
    return {
      recurrenceEl: document.getElementById("asExpRecurrence"),
      dateEl: document.getElementById("asExpTxDate"),
      secondDayWrap: document.getElementById("asExpSecondDayWrap"),
      secondDayEl: document.getElementById("asExpSecondDayOfMonth"),
      secondYearlyEl: document.getElementById("asExpSecondYearlyDate"),
      secondLabelEl: document.getElementById("asExpSecondOccurrenceLabel"),
      summaryEl: document.getElementById("asExpScheduleSummary"),
      endsRow: document.getElementById("asExpEndsRow"),
      endsModeEl: document.getElementById("asExpEndsMode"),
      endDateWrap: document.getElementById("asExpEndDateWrap"),
      endDateEl: document.getElementById("asExpEndDate"),
      endCountWrap: document.getElementById("asExpEndCountWrap"),
      endCountEl: document.getElementById("asExpEndCount"),
    };
  }
  return {
    recurrenceEl: document.getElementById("asTxRecurrence"),
    dateEl: document.getElementById("asTxDate"),
    secondDayWrap: document.getElementById("asTxSecondDayWrap"),
    secondDayEl: document.getElementById("asTxSecondDayOfMonth"),
    secondYearlyEl: document.getElementById("asTxSecondYearlyDate"),
    secondLabelEl: document.getElementById("asTxSecondOccurrenceLabel"),
    summaryEl: document.getElementById("asTxScheduleSummary"),
    endsRow: document.getElementById("asTxEndsRow"),
    endsModeEl: document.getElementById("asTxEndsMode"),
    endDateWrap: document.getElementById("asTxEndDateWrap"),
    endDateEl: document.getElementById("asTxEndDate"),
    endCountWrap: document.getElementById("asTxEndCountWrap"),
    endCountEl: document.getElementById("asTxEndCount"),
  };
}

function populateAccountSetupSecondDayOptions(selectEl) {
  if (!selectEl || selectEl.tagName !== "SELECT" || selectEl.dataset.secondDayInit === "1") return;
  selectEl.dataset.secondDayInit = "1";
  selectEl.innerHTML = "";
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Choose second date";
  selectEl.appendChild(placeholder);
  for (let day = 1; day <= 31; day += 1) {
    const opt = document.createElement("option");
    opt.value = String(day);
    opt.textContent = day === 31 ? "Last day" : formatAccountSetupOrdinalDay(day);
    selectEl.appendChild(opt);
  }
}

function accountSetupIsoOnDay(year, monthIndex, day) {
  const first = new Date(year, monthIndex, 1, 12, 0, 0, 0);
  const lastDay = new Date(first.getFullYear(), first.getMonth() + 1, 0, 12, 0, 0, 0).getDate();
  const d = Math.min(day, lastDay);
  return `${first.getFullYear()}-${String(first.getMonth() + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

/** Dates after Next Date and before its next monthly repeat, so each day of the month appears once. */
function accountSetupSecondMonthlyDateRange(startIso) {
  const start = parseAccountSetupIsoDate(startIso);
  if (!start) return null;
  const min = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1, 12, 0, 0, 0);
  const nextRepeat = parseAccountSetupIsoDate(accountSetupIsoOnDay(start.getFullYear(), start.getMonth() + 1, start.getDate()));
  const max = new Date(nextRepeat.getFullYear(), nextRepeat.getMonth(), nextRepeat.getDate() - 1, 12, 0, 0, 0);
  return {
    min: accountSetupIsoOnDay(min.getFullYear(), min.getMonth(), min.getDate()),
    max: accountSetupIsoOnDay(max.getFullYear(), max.getMonth(), max.getDate()),
  };
}

/** Stored second day (1–31, 31 = last day) → its first date after Next Date. */
function accountSetupSecondDayToIso(startIso, day) {
  const start = parseAccountSetupIsoDate(startIso);
  const n = Number(day);
  if (!start || !Number.isFinite(n) || n < 1 || n > 31) return "";
  const sameMonth = accountSetupIsoOnDay(start.getFullYear(), start.getMonth(), n);
  if (sameMonth > String(startIso)) return sameMonth;
  return accountSetupIsoOnDay(start.getFullYear(), start.getMonth() + 1, n);
}

/** Picked date → stored second day; the last day of any month is saved as 31 ("last day"). */
function accountSetupSecondDayFromIso(iso) {
  const d = parseAccountSetupIsoDate(iso);
  if (!d) return null;
  const lastDay = new Date(d.getFullYear(), d.getMonth() + 1, 0, 12, 0, 0, 0).getDate();
  return d.getDate() === lastDay ? 31 : d.getDate();
}

function syncAccountSetupSecondMonthlyDate(fields, active, startIso) {
  const dateEl = fields.secondMonthlyDateEl;
  const errorEl = fields.secondMonthlyDateError;
  if (!dateEl) return;
  const setError = (msg) => {
    if (errorEl) {
      errorEl.textContent = msg;
      errorEl.hidden = !msg;
    }
    dateEl.setAttribute("aria-invalid", msg ? "true" : "false");
  };
  dateEl.hidden = !active;
  if (!active) {
    dateEl.value = "";
    delete dateEl.dataset.touched;
    setError("");
    return;
  }
  const range = accountSetupSecondMonthlyDateRange(startIso);
  if (range) {
    dateEl.min = range.min;
    dateEl.max = range.max;
  } else {
    dateEl.removeAttribute("min");
    dateEl.removeAttribute("max");
  }
  const value = String(fields.secondDayEl?.value || "").trim();
  dateEl.value = value ? accountSetupSecondDayToIso(startIso, value) : "";
  const startDay = /^\d{4}-\d{2}-\d{2}$/.test(String(startIso || "")) ? Number(String(startIso).slice(8, 10)) : NaN;
  let error = "";
  if (value && Number(value) === startDay) {
    error = `Choose a day other than the ${formatAccountSetupOrdinalDay(startDay)}.`;
  } else if (!value && dateEl.dataset.touched === "1") {
    error = "Choose the second date.";
  }
  setError(error);
}

function accountSetupSecondDayFocusId(prefix) {
  const fields = getAccountSetupScheduleFields(prefix);
  if (!fields.secondMonthlyDateEl) return null;
  fields.secondMonthlyDateEl.dataset.touched = "1";
  syncAccountSetupScheduleUi(prefix);
  return fields.secondMonthlyDateEl.id;
}

function inferAccountSetupSecondDayValue(startIso) {
  const start = parseAccountSetupIsoDate(startIso);
  if (!start) return "";
  const day = start.getDate();
  if (day <= 15) return "31";
  return "15";
}

function accountSetupScheduleSummaryText(recurrence, startIso, secondDayValue) {
  if (!recurrence) return "";
  const start = parseAccountSetupIsoDate(startIso);
  if (!start) return "Pick a next date and we’ll set the schedule automatically.";
  if (recurrence === "weekly") {
    return `Repeats weekly on ${ACCOUNT_SETUP_WEEKDAY_FORMATTER.format(start)}.`;
  }
  if (recurrence === "biweekly") {
    return `Repeats every 2 weeks starting ${ACCOUNT_SETUP_LONG_DATE_FORMATTER.format(start)}.`;
  }
  if (recurrence === "twice_monthly") {
    const second = Number(secondDayValue);
    if (!Number.isFinite(second) || second < 1 || second > 31) {
      return `Next date sets the first monthly date (${formatAccountSetupOrdinalDay(start.getDate())}). Choose the second date.`;
    }
    if (second === start.getDate()) {
      return `Next date sets the first monthly date (${formatAccountSetupOrdinalDay(start.getDate())}). Choose a different second date.`;
    }
    const shortMonthNote = second >= 29 && second <= 30 ? " In shorter months, it falls on the last day." : "";
    return `Repeats twice monthly on the ${formatAccountSetupOrdinalDay(start.getDate())} and ${formatAccountSetupOrdinalDay(second, { useLastDayLabel: true })}.${shortMonthNote}`;
  }
  if (recurrence === "monthly") {
    return `Repeats monthly on the ${formatAccountSetupOrdinalDay(start.getDate())}.`;
  }
  if (recurrence === "quarterly") {
    return `Repeats every 3 months on the ${formatAccountSetupOrdinalDay(start.getDate())}.`;
  }
  if (recurrence === "semiannual") {
    const secondIso = String(secondDayValue || "").trim();
    const second = secondIso && /^\d{4}-\d{2}-\d{2}$/.test(secondIso) ? parseAccountSetupIsoDate(secondIso) : null;
    if (!second) {
      return `Next date sets the first yearly date (${ACCOUNT_SETUP_MONTH_DAY_FORMATTER.format(start)}). Choose the second date.`;
    }
    return `Repeats twice yearly on ${ACCOUNT_SETUP_MONTH_DAY_FORMATTER.format(start)} and ${ACCOUNT_SETUP_MONTH_DAY_FORMATTER.format(second)}.`;
  }
  if (recurrence === "yearly") {
    return `Repeats every year on ${ACCOUNT_SETUP_MONTH_DAY_FORMATTER.format(start)}.`;
  }
  return "";
}

function refreshAccountSetupScheduleLayout() {
  syncAccountSetupScheduleUi("asTx");
  syncAccountSetupScheduleUi("asExp");
  try {
    requestAnimationFrame(() => {
      document.querySelectorAll(".account-setup-tx-schedule-block").forEach((el) => {
        void el.offsetHeight;
      });
    });
  } catch (_) {}
}

function syncAccountSetupScheduleUi(prefix) {
  const fields = getAccountSetupScheduleFields(prefix);
  const frequencyKind = accountSetupFrequencyKind(prefix);
  const frequencyQuestion = accountSetupFrequencyQuestion(frequencyKind);
  const frequencyLabel = document.querySelector(`label[for="${fields.recurrenceEl?.id || ""}"]`);
  if (frequencyLabel) frequencyLabel.textContent = frequencyQuestion;
  if (fields.recurrenceEl) fields.recurrenceEl.title = frequencyQuestion;
  if (fields.dateEl) {
    const cur = String(fields.dateEl.value || "").trim();
    if (!cur) fields.dateEl.value = accountSetupDefaultNextDateIso();
  }
  const recurrenceRaw = String(fields.recurrenceEl?.value || "").trim().toLowerCase();
  if (recurrenceRaw) clearAccountSetupFrequencyError(prefix);
  const recurrence = normalizeAccountSetupRecurrenceSelection(recurrenceRaw);
  const repeats = !!recurrence;
  const startIso = String(fields.dateEl?.value || "").trim();
  if (fields.secondDayEl) populateAccountSetupSecondDayOptions(fields.secondDayEl);

  const usesSecond = recurrence === "twice_monthly" || recurrence === "semiannual";
  if (fields.secondDayWrap) fields.secondDayWrap.hidden = !usesSecond;
  if (fields.secondLabelEl) {
    fields.secondLabelEl.textContent = recurrence === "semiannual" ? "Second yearly date" : "Also occurs on";
  }
  if (fields.secondDayEl) {
    const userPicked = fields.secondDayEl.dataset.userPicked === "1";
    const current = String(fields.secondDayEl.value || "").trim();
    const needsSuggestedDefault =
      recurrence === "twice_monthly" &&
      startIso &&
      ((!current && !userPicked) || (!userPicked && Number(current) === Number(startIso.slice(8, 10))));
    if (needsSuggestedDefault) fields.secondDayEl.value = inferAccountSetupSecondDayValue(startIso);
    if (recurrence !== "twice_monthly") {
      fields.secondDayEl.value = "";
      delete fields.secondDayEl.dataset.userPicked;
    }
    fields.secondDayEl.disabled = recurrence !== "twice_monthly";
    syncAccountSetupSecondMonthlyDate(fields, recurrence === "twice_monthly", startIso);
  }
  if (fields.secondYearlyEl) {
    fields.secondYearlyEl.hidden = recurrence !== "semiannual";
    if (recurrence === "semiannual" && startIso) {
      const cur = String(fields.secondYearlyEl.value || "").trim();
      const sm = Number(startIso.slice(5, 7));
      const sd = Number(startIso.slice(8, 10));
      const needsDefault =
        !cur ||
        (cur.length >= 10 && Number(cur.slice(5, 7)) === sm && Number(cur.slice(8, 10)) === sd);
      if (needsDefault) {
        const start = parseAccountSetupIsoDate(startIso);
        if (start) {
          const shifted = new Date(start.getFullYear(), start.getMonth() + 6, start.getDate(), 12, 0, 0, 0);
          fields.secondYearlyEl.value = `${shifted.getFullYear()}-${String(shifted.getMonth() + 1).padStart(2, "0")}-${String(shifted.getDate()).padStart(2, "0")}`;
        }
      }
    }
    if (recurrence !== "semiannual") fields.secondYearlyEl.value = "";
    fields.secondYearlyEl.disabled = recurrence !== "semiannual";
  }

  if (fields.endsRow) fields.endsRow.hidden = true;
  if (!repeats) {
    if (fields.endsModeEl) fields.endsModeEl.value = "never";
    if (fields.endDateWrap) fields.endDateWrap.hidden = true;
    if (fields.endCountWrap) fields.endCountWrap.hidden = true;
    if (fields.endDateEl) {
      fields.endDateEl.value = "";
      fields.endDateEl.disabled = true;
    }
    if (fields.endCountEl) {
      fields.endCountEl.value = "";
      fields.endCountEl.disabled = true;
    }
  } else {
    const endsMode = String(fields.endsModeEl?.value || "never").trim().toLowerCase();
    if (fields.endDateWrap) fields.endDateWrap.hidden = endsMode !== "on_date";
    if (fields.endCountWrap) fields.endCountWrap.hidden = endsMode !== "after_count";
    if (fields.endDateEl) {
      if (endsMode !== "on_date") fields.endDateEl.value = "";
      fields.endDateEl.disabled = endsMode !== "on_date";
    }
    if (fields.endCountEl) {
      if (endsMode !== "after_count") fields.endCountEl.value = "";
      fields.endCountEl.disabled = endsMode !== "after_count";
    }
  }

  if (fields.summaryEl) {
    const secondVal =
      recurrence === "semiannual"
        ? String(fields.secondYearlyEl?.value || "").trim()
        : String(fields.secondDayEl?.value || "").trim();
    let summary = accountSetupScheduleSummaryText(recurrence, startIso, secondVal);
    if (!summary && recurrenceRaw === "once") {
      const onceStart = parseAccountSetupIsoDate(startIso);
      summary = onceStart
        ? `Happens once on ${ACCOUNT_SETUP_LONG_DATE_FORMATTER.format(onceStart)}.`
        : "Happens once.";
    }
    fields.summaryEl.textContent = summary;
    fields.summaryEl.hidden = !summary;
  }
}

function readAccountSetupScheduleFromInputs(prefix, startDateIso) {
  const fields = getAccountSetupScheduleFields(prefix);
  const recurrenceRaw = String(fields.recurrenceEl?.value || "").trim().toLowerCase();
  if (!recurrenceRaw) {
    return {
      recurring: false,
      recurrence: null,
      second_day_of_month: null,
      second_occurrence_month: null,
      end_date: null,
      end_count: null,
      message: accountSetupFrequencyRequiredMessage(accountSetupFrequencyKind(prefix)),
      frequencyMissing: true,
    };
  }
  const recurrence = normalizeAccountSetupRecurrenceSelection(recurrenceRaw);
  if (!recurrence) {
    if (recurrenceRaw !== "once") {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        second_occurrence_month: null,
        end_date: null,
        end_count: null,
        message: accountSetupFrequencyRequiredMessage(accountSetupFrequencyKind(prefix)),
        frequencyMissing: true,
      };
    }
    return {
      recurring: false,
      recurrence: null,
      second_day_of_month: null,
      second_occurrence_month: null,
      end_date: null,
      end_count: null,
      message: "",
    };
  }

  let secondDayOfMonth = null;
  if (recurrence === "twice_monthly") {
    const raw = String(fields.secondDayEl?.value || "").trim();
    const n = raw ? Number(raw) : NaN;
    if (!Number.isFinite(n) || n < 1 || n > 31) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "Choose the second monthly date.",
      };
    }
    const startDay = /^\d{4}-\d{2}-\d{2}$/.test(String(startDateIso || "")) ? Number(String(startDateIso).slice(8, 10)) : NaN;
    if (Number.isFinite(startDay) && n === startDay) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "The second monthly date must differ from the next date.",
      };
    }
    secondDayOfMonth = n;
  }
  let secondOccurrenceMonth = null;
  if (recurrence === "semiannual") {
    const secondIso = String(fields.secondYearlyEl?.value || "").trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(secondIso)) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        second_occurrence_month: null,
        end_date: null,
        end_count: null,
        message: "Choose the second yearly date.",
      };
    }
    const sm = Number(secondIso.slice(5, 7));
    const sd = Number(secondIso.slice(8, 10));
    const startSm = /^\d{4}-\d{2}-\d{2}$/.test(String(startDateIso || "")) ? Number(String(startDateIso).slice(5, 7)) : NaN;
    const startSd = /^\d{4}-\d{2}-\d{2}$/.test(String(startDateIso || "")) ? Number(String(startDateIso).slice(8, 10)) : NaN;
    if (sm === startSm && sd === startSd) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        second_occurrence_month: null,
        end_date: null,
        end_count: null,
        message: "The second yearly date must differ from the next date.",
      };
    }
    secondDayOfMonth = sd;
    secondOccurrenceMonth = sm;
  }

  // Ends stays hidden during onboarding. Ignore any leftover control value.
  const endsMode = "never";
  let endDate = null;
  let endCount = null;
  if (endsMode === "on_date") {
    endDate = String(fields.endDateEl?.value || "").trim() || null;
    if (!endDate) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "Choose when this repeating item ends.",
      };
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(endDate)) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "Ends on must be a date",
      };
    }
    if (startDateIso && endDate < startDateIso) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "Ends on cannot be before the start date",
      };
    }
  } else if (endsMode === "after_count") {
    const raw = String(fields.endCountEl?.value || "").trim();
    const n = raw === "" ? NaN : Number(raw);
    if (!Number.isFinite(n) || n < 1 || Math.floor(n) !== n) {
      return {
        recurring: false,
        recurrence: null,
        second_day_of_month: null,
        end_date: null,
        end_count: null,
        message: "Ends after must be a whole number ≥ 1",
      };
    }
    endCount = n;
  }

  return {
    recurring: true,
    recurrence,
    second_day_of_month: secondDayOfMonth,
    second_occurrence_month: secondOccurrenceMonth,
    end_date: endDate,
    end_count: endCount,
    message: "",
  };
}

function readAccountSetupTransactionFromInputs() {
  const txKind = String(document.querySelector('input[name="asTxKind"]:checked')?.value || "").trim();
  const txAmountRaw = document.getElementById("asTxAmount")?.value || "";
  const txAmount = toMoneyNumber(txAmountRaw);
  flushAccountSetupCategoryInput("asTxCategory");
  const txCategoryEl = document.getElementById("asTxCategory");
  const txCategory = (txCategoryEl?.value || "").trim();
  const txDate = String(document.getElementById("asTxDate")?.value || "").trim();
  const txNotes = (document.getElementById("asTxNotes")?.value || "").trim();
  const txVariable = !!document.getElementById("asTxVariable")?.checked;
  const recurrence = normalizeAccountSetupRecurrenceSelection(document.getElementById("asTxRecurrence")?.value || "");
  const repeats = !!recurrence;
  const txBgColor = String(document.getElementById("asTxBgColor")?.value || "").trim();
  const anyTx =
    (txAmountRaw != null && String(txAmountRaw).trim() !== "") ||
    !!txCategory ||
    !!txDate ||
    !!txNotes ||
    repeats ||
    !!txBgColor;
  if (!anyTx) return { ok: false, empty: true, tx: null, message: "" };
  if (!txKind) return { ok: false, empty: false, tx: null, message: "Transaction type is required." };
  if (txAmount == null || txAmount <= 0) return { ok: false, empty: false, tx: null, message: "Transaction amount is required." };
  const categoryMessage = accountSetupCategoryValidationMessage(
    txCategory,
    accountSetupStoredCategoryMatchesKind(txCategoryEl, txKind)
  );
  if (categoryMessage) return { ok: false, empty: false, tx: null, message: categoryMessage, categoryMissing: true };
  if (!txDate) return { ok: false, empty: false, tx: null, message: "Next date is required — choose the first day this should occur." };
  const schedule = readAccountSetupScheduleFromInputs("asTx", txDate);
  if (schedule.frequencyMissing) {
    return { ok: false, empty: false, tx: null, message: schedule.message, frequencyMissing: true };
  }
  if (repeats && schedule.message) return { ok: false, empty: false, tx: null, message: schedule.message };
  return {
    ok: true,
    empty: false,
    tx: {
      kind: txKind,
      amount: txAmount,
      category: txCategory,
      date: txDate,
      notes: txNotes,
      variable: repeats ? txVariable : false,
      recurring: schedule.recurring,
      recurrence: schedule.recurrence,
      second_day_of_month: schedule.second_day_of_month,
      second_occurrence_month: schedule.second_occurrence_month,
      end_date: schedule.end_date,
      end_count: schedule.end_count,
      bg_color: txBgColor || null,
    },
    message: "",
  };
}

function setAccountSetupKindRadioValue(groupName, value) {
  const radio = document.querySelector(`input[name="${groupName}"][value="${value}"]`);
  if (!radio) return null;
  radio.checked = true;
  radio.dispatchEvent(new Event("change", { bubbles: true }));
  return radio;
}

/** @param {"income"|"expense"|void} forKind When set (e.g. hub buttons), form resets to that type; otherwise the current type is preserved when possible. */
function resetAccountSetupTransactionForm(forKind) {
  setAccountSetupStep3AfterSave(false);
  const preservedKind =
    forKind === "income" || forKind === "expense"
      ? forKind
      : String(document.querySelector('input[name="asTxKind"]:checked')?.value || "").trim();
  const amountEl = document.getElementById("asTxAmount");
  const dateEl = document.getElementById("asTxDate");
  const notesEl = document.getElementById("asTxNotes");
  const varEl = document.getElementById("asTxVariable");
  const recSel = document.getElementById("asTxRecurrence");
  const endsModeEl = document.getElementById("asTxEndsMode");
  const secondDayEl = document.getElementById("asTxSecondDayOfMonth");
  const endCountEl = document.getElementById("asTxEndCount");
  const endDateEl = document.getElementById("asTxEndDate");
  const bgEl = document.getElementById("asTxBgColor");
  if (amountEl) amountEl.value = "";
  clearAccountSetupCategoryCombobox("asTxCategory");
  if (notesEl) notesEl.value = "";
  if (varEl) varEl.checked = false;
  if (recSel) recSel.value = "";
  if (endsModeEl) endsModeEl.value = "never";
  if (secondDayEl) {
    secondDayEl.value = "";
    delete secondDayEl.dataset.userPicked;
  }
  if (endCountEl) endCountEl.value = "";
  if (endDateEl) endDateEl.value = "";
  if (bgEl) bgEl.value = "";
  clearAccountSetupFrequencyError("asTx");
  const swatches = document.getElementById("asTxColorSwatches");
  if (swatches) for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
  let resolved =
    preservedKind === "income" || preservedKind === "expense"
      ? preservedKind
      : (() => {
          const formEl = document.getElementById("accountSetupWizardStep3Form");
          const incomeOnly = formEl && !formEl.hidden;
          return incomeOnly ? "income" : "expense";
        })();
  setAccountSetupKindRadioValue("asTxKind", resolved);
  syncAccountSetupScheduleUi("asTx");
}

function addMoreTransactionsFromAccountSetup() {
  if (!isAccountSetupPath()) return;
  setCallout(signupCalloutEl, "", "");
  const rawDraft = readAccountSetupDraftRaw() || {};
  const accountName = (document.getElementById("accountName")?.value || "").trim();
  const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
  const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
  const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();

  const gate = canAdvanceAccountSetupAccountStep({
    accountName,
    accountStartingBalanceRaw,
    accountStartingBalance,
    accountStartingBalanceDate,
    checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
  });
  if (showAccountSetupAccountGateError(gate)) {
    setAccountSetupStep("account");
    return;
  }

  const parsed = readAccountSetupTransactionFromInputs();
  if (!parsed.ok) {
    if (!parsed.empty) rejectAccountSetupParsedTransaction("asTx", parsed);
    return;
  }

  const existing = Array.isArray(rawDraft.transactions) ? rawDraft.transactions : [];
  persistAccountSetupDraftObject({
      ...rawDraft,
      wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
      wizardStep: 2,
      step3Phase: "form",
      ...(gate.anyAccount
        ? {
            account: {
              name: accountName,
              type: "checking",
              starting_balance: accountStartingBalance,
              starting_balance_date: accountStartingBalanceDate,
              balance_threshold_min: gate.cushionThresholdMin,
            },
          }
        : {}),
      transactions: [...existing, parsed.tx],
      step: "transactions",
  });

  resetAccountSetupTransactionForm();
}

function accountSetupCancelIncomeClick() {
  if (!isAccountSetupPath()) return;
  if (isAccountSetupStep3AfterSave()) {
    setCallout(signupCalloutEl, "", "");
    // Continue setup: advance to the survey (primary goal) step.
    try {
      const rawDraft = readAccountSetupDraftRaw() || {};
      persistAccountSetupDraftObject({
          ...rawDraft,
          wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
          wizardStep: 4,
          step3Phase: "form",
          expensePhase: "intro",
        });

    } catch (_) {}
    lockAccountSetupWizardStepTransition();
    setAccountSetupWizardStep(4, { skipPersist: true });
    document.querySelector("[data-as-survey-opt]")?.focus();
    return;
  }
  setCallout(signupCalloutEl, "", "");
  accountSetupCategoryFixIndex = -1;
  setAccountSetupStep3Phase("intro");
  resetAccountSetupTransactionForm();
  document.getElementById("asTxHubAddIncomeBtn")?.focus();
}

async function accountSetupSaveIncomeClick() {
  if (!isAccountSetupPath()) return;
  if (isAccountSetupStep3AfterSave()) {
    // Add another transaction: clear the form but keep it open.
    setCallout(signupCalloutEl, "", "");
    setAccountSetupStep3AfterSave(false);
    resetAccountSetupTransactionForm();
    setAccountSetupStep3Phase("form");
    document.getElementById("asTxAmount")?.focus();
    return;
  }
  setCallout(signupCalloutEl, "", "");
  const rawDraft = readAccountSetupDraftRaw() || {};
  const existing = Array.isArray(rawDraft.transactions) ? rawDraft.transactions : [];
  const accountName = (document.getElementById("accountName")?.value || "").trim();
  const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
  const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
  const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
  const gate = canAdvanceAccountSetupAccountStep({
    accountName,
    accountStartingBalanceRaw,
    accountStartingBalance,
    accountStartingBalanceDate,
    checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
  });
  if (showAccountSetupAccountGateError(gate)) {
    setAccountSetupWizardStep(1);
    return;
  }
  const parsed = readAccountSetupTransactionFromInputs();
  if (!parsed.ok) {
    rejectAccountSetupParsedTransaction("asTx", parsed);
    return;
  }
  const fixIdx = accountSetupCategoryFixIndex;
  accountSetupCategoryFixIndex = -1;
  const txs =
    fixIdx >= 0 && fixIdx < existing.length
      ? existing.map((t, i) => (i === fixIdx ? parsed.tx : t))
      : [...existing, parsed.tx];
  try {
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "intro",
        ...(gate.anyAccount
          ? {
              account: {
                name: accountName,
                type: "checking",
                starting_balance: accountStartingBalance,
                starting_balance_date: accountStartingBalanceDate,
                balance_threshold_min: gate.cushionThresholdMin,
              },
            }
          : {}),
        transactions: txs,
      });

  } catch (_) {}
  // Return to the stable Step 3 hub with updated progress state.
  lockAccountSetupWizardStepTransition();
  setAccountSetupWizardStep(2, { skipPersist: true });
  setAccountSetupStep3AfterSave(false);
  setAccountSetupStep3Phase("intro");
  setCallout(signupCalloutEl, "", "");
  getAccountSetupStep3HubFocusTarget()?.focus();
}

function advanceAccountSetupWizardToExpenseForm() {
  const rawDraft = readAccountSetupDraftRaw() || {};
  try {
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 3,
        expensePhase: "form",
      });

  } catch (_) {}
  lockAccountSetupWizardStepTransition();
  setAccountSetupWizardStep(3, { skipPersist: true });
  setAccountSetupExpensePhase("form");
  const ex = document.querySelector('input[name="asExpTxKind"][value="expense"]');
  if (ex) ex.checked = true;
  document.getElementById("asExpTxAmount")?.focus();
}

function advanceAccountSetupWizardToIncomeFormFromSuccess() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  if (isAccountSetupWizardStepLocked()) return;
  setCallout(signupCalloutEl, "", "");
  try {
    const rawDraft = readAccountSetupDraftRaw() || {};
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "form",
      });

  } catch (_) {}
  setAccountSetupWizardStep(2, { skipPersist: true });
  setAccountSetupStep3AfterSave(false);
  setAccountSetupStep3Phase("form");
  resetAccountSetupTransactionForm("income");
  document.getElementById("asTxAmount")?.focus();
}

function accountSetupTxHubAddIncomeClick() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  // Do not gate on the wizard step lock — users often tap Income immediately after
  // landing on this hub, and a silent no-op feels like the site is stuck.
  if (getAccountSetupWizardStep() !== 2 || getAccountSetupStep3Phase() !== "intro") return;
  setCallout(signupCalloutEl, "", "");
  try {
    const rawDraft = readAccountSetupDraftRaw() || {};
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "form",
      });

  } catch (_) {}
  setAccountSetupStep3Phase("form");
  resetAccountSetupTransactionForm("income");
  document.getElementById("asTxAmount")?.focus();
}

function accountSetupTxHubAddExpenseClick() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  // Same as Income: hub option clicks must respond even during the brief Next lock.
  if (getAccountSetupWizardStep() !== 2 || getAccountSetupStep3Phase() !== "intro") return;
  setCallout(signupCalloutEl, "", "");
  try {
    const rawDraft = readAccountSetupDraftRaw() || {};
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "form",
        expensePhase: "intro",
      });

  } catch (_) {}
  setAccountSetupStep3Phase("form");
  resetAccountSetupTransactionForm("expense");
  document.getElementById("asTxAmount")?.focus();
}

function accountSetupTxHubContinueClick() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  // Hub Continue should work even if the prior step's Next lock is still active.
  if (getAccountSetupWizardStep() !== 2 || getAccountSetupStep3Phase() !== "intro") return;
  if (getAccountSetupTransactionCounts().totalCount < 1) return;
  if (reopenAccountSetupItemNeedingCategory()) return;
  setCallout(signupCalloutEl, "", "");
  lockAccountSetupWizardStepTransition();
  setAccountSetupWizardStep(4, { skipPersist: true });
  document.querySelector("[data-as-survey-opt]")?.focus();
}

function readAccountSetupExpenseTransactionFromInputs() {
  const txKind = String(document.querySelector('input[name="asExpTxKind"]:checked')?.value || "").trim();
  const txAmountRaw = document.getElementById("asExpTxAmount")?.value || "";
  const txAmount = toMoneyNumber(txAmountRaw);
  flushAccountSetupCategoryInput("asExpTxCategory");
  const txCategoryEl = document.getElementById("asExpTxCategory");
  const txCategory = (txCategoryEl?.value || "").trim();
  const txDate = String(document.getElementById("asExpTxDate")?.value || "").trim();
  const txNotes = (document.getElementById("asExpTxNotes")?.value || "").trim();
  const txVariable = !!document.getElementById("asExpVariable")?.checked;
  const recurrence = normalizeAccountSetupRecurrenceSelection(document.getElementById("asExpRecurrence")?.value || "");
  const repeats = !!recurrence;
  const txBgColor = String(document.getElementById("asExpTxBgColor")?.value || "").trim();
  const anyTx =
    (txAmountRaw != null && String(txAmountRaw).trim() !== "") ||
    !!txCategory ||
    !!txDate ||
    !!txNotes ||
    repeats ||
    !!txBgColor;
  if (!anyTx) return { ok: false, empty: true, tx: null, message: "" };
  if (!txKind) return { ok: false, empty: false, tx: null, message: "Transaction type is required." };
  if (txAmount == null || txAmount <= 0) return { ok: false, empty: false, tx: null, message: "Transaction amount is required." };
  const categoryMessage = accountSetupCategoryValidationMessage(
    txCategory,
    accountSetupStoredCategoryMatchesKind(txCategoryEl, txKind)
  );
  if (categoryMessage) return { ok: false, empty: false, tx: null, message: categoryMessage, categoryMissing: true };
  if (!txDate) return { ok: false, empty: false, tx: null, message: "Next date is required — choose the first day this should occur." };
  const schedule = readAccountSetupScheduleFromInputs("asExp", txDate);
  if (schedule.frequencyMissing) {
    return { ok: false, empty: false, tx: null, message: schedule.message, frequencyMissing: true };
  }
  if (repeats && schedule.message) return { ok: false, empty: false, tx: null, message: schedule.message };
  return {
    ok: true,
    empty: false,
    tx: {
      kind: txKind,
      amount: txAmount,
      category: txCategory,
      date: txDate,
      notes: txNotes,
      variable: repeats ? txVariable : false,
      recurring: schedule.recurring,
      recurrence: schedule.recurrence,
      second_day_of_month: schedule.second_day_of_month,
      second_occurrence_month: schedule.second_occurrence_month,
      end_date: schedule.end_date,
      end_count: schedule.end_count,
      bg_color: txBgColor || null,
    },
    message: "",
  };
}

function resetAccountSetupExpenseForm() {
  setAccountSetupExpenseAfterSave(false);
  const amountEl = document.getElementById("asExpTxAmount");
  const dateEl = document.getElementById("asExpTxDate");
  const notesEl = document.getElementById("asExpTxNotes");
  const varEl = document.getElementById("asExpVariable");
  const recSel = document.getElementById("asExpRecurrence");
  const endsModeEl = document.getElementById("asExpEndsMode");
  const secondDayEl = document.getElementById("asExpSecondDayOfMonth");
  const endCountEl = document.getElementById("asExpEndCount");
  const endDateEl = document.getElementById("asExpEndDate");
  const bgEl = document.getElementById("asExpTxBgColor");
  if (amountEl) amountEl.value = "";
  clearAccountSetupCategoryCombobox("asExpTxCategory");
  if (notesEl) notesEl.value = "";
  if (varEl) varEl.checked = false;
  if (recSel) recSel.value = "";
  if (endsModeEl) endsModeEl.value = "never";
  if (secondDayEl) {
    secondDayEl.value = "";
    delete secondDayEl.dataset.userPicked;
  }
  if (endCountEl) endCountEl.value = "";
  if (endDateEl) endDateEl.value = "";
  if (bgEl) bgEl.value = "";
  clearAccountSetupFrequencyError("asExp");
  const swatches = document.getElementById("asExpTxColorSwatches");
  if (swatches) for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
  setAccountSetupKindRadioValue("asExpTxKind", "expense");
  syncAccountSetupScheduleUi("asExp");
}

function addMoreExpensesFromAccountSetup() {
  if (!isAccountSetupPath()) return;
  setCallout(signupCalloutEl, "", "");
  const rawDraft = readAccountSetupDraftRaw() || {};
  const accountName = (document.getElementById("accountName")?.value || "").trim();
  const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
  const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
  const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
  const gate = canAdvanceAccountSetupAccountStep({
    accountName,
    accountStartingBalanceRaw,
    accountStartingBalance,
    accountStartingBalanceDate,
    checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
  });
  if (showAccountSetupAccountGateError(gate)) {
    setAccountSetupWizardStep(1);
    return;
  }
  const parsed = readAccountSetupExpenseTransactionFromInputs();
  if (!parsed.ok) {
    if (!parsed.empty) rejectAccountSetupParsedTransaction("asExp", parsed);
    return;
  }
  const existing = Array.isArray(rawDraft.transactions) ? rawDraft.transactions : [];
  persistAccountSetupDraftObject({
      ...rawDraft,
      wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
      wizardStep: 3,
      expensePhase: "form",
      ...(gate.anyAccount
        ? {
            account: {
              name: accountName,
              type: "checking",
              starting_balance: accountStartingBalance,
              starting_balance_date: accountStartingBalanceDate,
              balance_threshold_min: gate.cushionThresholdMin,
            },
          }
        : {}),
      transactions: [...existing, parsed.tx],
      step: "transactions",
  });
  resetAccountSetupExpenseForm();
}

function accountSetupCancelExpenseClick() {
  if (!isAccountSetupPath()) return;
  if (isAccountSetupExpenseAfterSave()) {
    setCallout(signupCalloutEl, "", "");
    setAccountSetupExpenseAfterSave(false);
    resetAccountSetupExpenseForm();
    try {
      const rawDraft = readAccountSetupDraftRaw() || {};
      persistAccountSetupDraftObject({
          ...rawDraft,
          wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
          wizardStep: 2,
          step3Phase: "intro",
          expensePhase: "intro",
        });

    } catch (_) {}
    lockAccountSetupWizardStepTransition();
    setAccountSetupWizardStep(2, { skipPersist: true });
    setAccountSetupExpensePhase("intro");
    setAccountSetupStep3Phase("intro");
    document.getElementById("asTxHubAddIncomeBtn")?.focus();
    return;
  }
  setCallout(signupCalloutEl, "", "");
  resetAccountSetupExpenseForm();
  try {
    const rawDraft = readAccountSetupDraftRaw() || {};
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "intro",
        expensePhase: "intro",
      });

  } catch (_) {}
  lockAccountSetupWizardStepTransition();
  setAccountSetupWizardStep(2, { skipPersist: true });
  setAccountSetupExpensePhase("intro");
  setAccountSetupStep3Phase("intro");
  document.getElementById("asTxHubAddIncomeBtn")?.focus();
}

async function accountSetupSaveExpenseClick() {
  if (!isAccountSetupPath()) return;
  if (isAccountSetupExpenseAfterSave()) {
    setCallout(signupCalloutEl, "", "");
    setAccountSetupExpenseAfterSave(false);
    resetAccountSetupExpenseForm();
    setAccountSetupExpensePhase("form");
    document.getElementById("asExpTxAmount")?.focus();
    return;
  }
  setCallout(signupCalloutEl, "", "");
  const rawDraft = readAccountSetupDraftRaw() || {};
  const existing = Array.isArray(rawDraft.transactions) ? rawDraft.transactions : [];
  const accountName = (document.getElementById("accountName")?.value || "").trim();
  const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
  const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
  const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
  const gate = canAdvanceAccountSetupAccountStep({
    accountName,
    accountStartingBalanceRaw,
    accountStartingBalance,
    accountStartingBalanceDate,
    checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
  });
  if (showAccountSetupAccountGateError(gate)) {
    setAccountSetupWizardStep(1);
    return;
  }
  const parsed = readAccountSetupExpenseTransactionFromInputs();
  if (!parsed.ok) {
    rejectAccountSetupParsedTransaction("asExp", parsed);
    return;
  }
  const txs = [...existing, parsed.tx];
  try {
    persistAccountSetupDraftObject({
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "intro",
        expensePhase: "intro",
        ...(gate.anyAccount
          ? {
              account: {
                name: accountName,
                type: "checking",
                starting_balance: accountStartingBalance,
                starting_balance_date: accountStartingBalanceDate,
                balance_threshold_min: gate.cushionThresholdMin,
              },
            }
          : {}),
        transactions: txs,
      });

  } catch (_) {}
  lockAccountSetupWizardStepTransition();
  // Return to the stable Step 3 hub with updated progress state.
  setAccountSetupWizardStep(2, { skipPersist: true });
  setAccountSetupStep3AfterSave(false);
  setAccountSetupStep3Phase("intro");
  setCallout(signupCalloutEl, "", "");
  getAccountSetupStep3HubFocusTarget()?.focus();
}

const ACCOUNT_SETUP_SURVEY_IDS = [
  "avoid_overdrafts",
  "safe_to_move",
  "upcoming_bills",
  "money_anxiety",
  "keep_in_savings",
  "other",
];
const ACCOUNT_SETUP_SURVEY_ID_ALIASES = {
  safe_to_spend: "safe_to_move",
  prepare_bills: "upcoming_bills",
  reduce_anxiety: "money_anxiety",
  maximize_interest: "keep_in_savings",
};

function normalizeAccountSetupSurveyIds(values) {
  const out = [];
  const seen = new Set();
  const list = Array.isArray(values) ? values : [];
  for (const raw of list) {
    const key = String(raw || "").trim();
    const id = ACCOUNT_SETUP_SURVEY_ID_ALIASES[key] || key;
    if (!ACCOUNT_SETUP_SURVEY_IDS.includes(id) || seen.has(id)) continue;
    seen.add(id);
    out.push(id);
  }
  return out;
}

function readAccountSetupSurveySelectionFromDom() {
  const wrap = document.getElementById("accountSetupWizardPanel4");
  const buttons = wrap ? [...wrap.querySelectorAll("[data-as-survey-opt]")] : [];
  const selected = normalizeAccountSetupSurveyIds(
    buttons
      .filter((b) => b.classList.contains("is-active"))
      .map((b) => b.getAttribute("data-as-survey-opt"))
  );
  const otherVal = String(document.getElementById("accountSetupSurveyOther")?.value || "").trim();
  return {
    surveyHelpWith: selected,
    surveyOther: selected.includes("other") ? otherVal : "",
  };
}

function persistAccountSetupSurveySelection() {
  try {
    const rawDraft = readAccountSetupDraftRaw() || {};
    persistAccountSetupDraftObject({
      ...rawDraft,
      wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
      ...readAccountSetupSurveySelectionFromDom(),
    });
  } catch (_) {}
}

function hydrateAccountSetupSurveyFromDraft(o) {
  if (!o || typeof o !== "object") return;
  const wrap = document.getElementById("accountSetupWizardPanel4");
  if (!wrap) return;
  let opts = o.surveyHelpWith;
  if (opts == null) return;
  if (typeof opts === "string") opts = [opts];
  if (!Array.isArray(opts)) return;
  const selected = normalizeAccountSetupSurveyIds(opts);
  const buttons = [...wrap.querySelectorAll("[data-as-survey-opt]")];
  for (const b of buttons) {
    const k = String(b.getAttribute("data-as-survey-opt") || "");
    const on = !!k && selected.includes(k);
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  }
  const hasOther = selected.includes("other");
  const otherWrap = document.getElementById("accountSetupSurveyOtherWrap");
  const otherInput = document.getElementById("accountSetupSurveyOther");
  if (otherWrap) otherWrap.hidden = !hasOther;
  if (otherInput && o.surveyOther != null) otherInput.value = String(o.surveyOther);
}

function fillAccountSetupTransactionForm(tx) {
  const txAmountEl = document.getElementById("asTxAmount");
  const txCategoryEl = document.getElementById("asTxCategory");
  const txDateEl = document.getElementById("asTxDate");
  const txNotesEl = document.getElementById("asTxNotes");
  const txRecSelEl = document.getElementById("asTxRecurrence");
  const txEndDateEl = document.getElementById("asTxEndDate");
  const txEndCountEl = document.getElementById("asTxEndCount");
  const txBgColorEl = document.getElementById("asTxBgColor");
  const k = String(tx.kind || "").trim().toLowerCase();
  const kindEl = k ? document.querySelector(`input[name="asTxKind"][value="${k}"]`) : null;
  if (kindEl) kindEl.checked = true;
  if (txAmountEl && tx.amount != null) {
    txAmountEl.value = formatAccountSetupMoneyDisplay("", Number(tx.amount));
  }
  if (txCategoryEl && tx.category) {
    const c = String(tx.category).trim();
    txCategoryEl.value = c === "Uncategorized" ? "" : c;
    bindAccountSetupCategoryKindFromTxn(txCategoryEl, c === "Uncategorized" ? "" : c, tx.kind);
    accountSetupSyncCategorySearchDisplay("asTxCategory");
  }
  if (txDateEl && tx.date) txDateEl.value = String(tx.date);
  if (txNotesEl && tx.notes) txNotesEl.value = String(tx.notes);
  const txSecondDayEl = document.getElementById("asTxSecondDayOfMonth");
  const txEndsModeEl = document.getElementById("asTxEndsMode");
  const on = !!tx.recurring && !!tx.recurrence;
  const hydratedRecurrence = String(tx.recurrence || "") === "bimonthly" ? "twice_monthly" : String(tx.recurrence || "");
  if (txRecSelEl) txRecSelEl.value = on ? hydratedRecurrence : "once";
  const txSecondYearlyEl = document.getElementById("asTxSecondYearlyDate");
  if (hydratedRecurrence === "semiannual" && txSecondYearlyEl && tx.second_day_of_month != null && tx.second_occurrence_month != null) {
    const y = String(tx.date || "").slice(0, 4) || String(new Date().getFullYear());
    txSecondYearlyEl.value = `${y}-${String(tx.second_occurrence_month).padStart(2, "0")}-${String(tx.second_day_of_month).padStart(2, "0")}`;
  } else if (txSecondDayEl && tx.second_day_of_month != null) {
    txSecondDayEl.value = String(tx.second_day_of_month);
    txSecondDayEl.dataset.userPicked = "1";
  }
  if (txEndsModeEl) txEndsModeEl.value = tx.end_date ? "on_date" : tx.end_count != null ? "after_count" : "never";
  if (txEndDateEl && tx.end_date) txEndDateEl.value = String(tx.end_date);
  if (txEndCountEl && tx.end_count != null) txEndCountEl.value = String(tx.end_count);
  if (txBgColorEl && tx.bg_color) txBgColorEl.value = String(tx.bg_color);
  syncAccountSetupScheduleUi("asTx");
}

/** Index of the saved item being given a category; its save replaces the item instead of adding one. */
let accountSetupCategoryFixIndex = -1;

/**
 * Reopen the first saved item that has no usable category so the user picks one.
 * Returns true when an item was reopened and the caller should stop.
 */
function reopenAccountSetupItemNeedingCategory() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return false;
  const rawDraft = readAccountSetupDraftRaw() || {};
  const txs = Array.isArray(rawDraft.transactions) ? rawDraft.transactions : [];
  const idx = accountSetupDraftCategoryFixIndex(txs);
  if (idx < 0) return false;
  const tx = txs[idx];
  try {
    persistAccountSetupDraftObject({
      ...rawDraft,
      wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
      wizardStep: 2,
      step3Phase: "form",
    });
  } catch (_) {}
  setCallout(signupCalloutEl, "", "");
  setAccountSetupWizardStep(2, { skipPersist: true });
  setAccountSetupStep3AfterSave(false);
  setAccountSetupStep3Phase("form");
  resetAccountSetupTransactionForm(String(tx.kind || "").toLowerCase() === "income" ? "income" : "expense");
  fillAccountSetupTransactionForm(tx);
  const variableEl = document.getElementById("asTxVariable");
  if (variableEl) variableEl.checked = !!tx.variable;
  accountSetupCategoryFixIndex = idx;
  showAccountSetupCategoryError("asTx", ACCOUNT_SETUP_CATEGORY_REQUIRED_MESSAGE);
  return true;
}

function hydrateAccountSetupDraft() {
  if (!isAccountSetupPath()) return;
  const merged = readAccountSetupDraftRaw();
  if (!merged) return;
  try {
    persistAccountSetupDraftObject(merged);
  } catch (_) {}
  const raw = readAccountSetupDraftJsonFromStorage();
  if (!raw) return;
  try {
    const o = JSON.parse(raw);
    const tzEl = document.getElementById("timeZone");
    const emailEl = document.getElementById("email");
    const firstNameEl = document.getElementById("firstName");
    const lastNameEl = document.getElementById("lastName");
    if (emailEl && !String(emailEl.value || "").trim() && o.signupEmail) emailEl.value = String(o.signupEmail);
    if (firstNameEl && !String(firstNameEl.value || "").trim() && o.firstName) firstNameEl.value = String(o.firstName);
    if (lastNameEl && !String(lastNameEl.value || "").trim() && o.lastName) lastNameEl.value = String(o.lastName);
    const accNameEl = document.getElementById("accountName");
    const accBalEl = document.getElementById("accountStartingBalance");
    const accDateEl = document.getElementById("accountStartingBalanceDate");
    const accCushionEl = document.getElementById("accountSetupKeepInChecking");
    if (tzEl && o.timeZone) tzEl.value = String(o.timeZone);
    if (o.account) {
      if (accNameEl && o.account.name) accNameEl.value = String(o.account.name);
      if (accBalEl && o.account.starting_balance != null) {
        accBalEl.value = formatAccountSetupMoneyDisplay("", Number(o.account.starting_balance));
      }
      if (accDateEl && o.account.starting_balance_date) accDateEl.value = String(o.account.starting_balance_date);
      if (accCushionEl && o.account && Object.prototype.hasOwnProperty.call(o.account, "balance_threshold_min")) {
        const m = o.account.balance_threshold_min;
        accCushionEl.value =
          m != null && m !== "" && Number.isFinite(Number(m))
            ? formatAccountSetupMoneyDisplay("", Number(m))
            : "";
      }
    }
    const lastTx = Array.isArray(o.transactions) && o.transactions.length ? o.transactions[o.transactions.length - 1] : o.transaction;
    if (lastTx) {
      const k = String(lastTx.kind || "").trim().toLowerCase();
      if (k === "expense") {
        const kindElE = document.querySelector(`input[name="asExpTxKind"][value="expense"]`);
        if (kindElE) kindElE.checked = true;
        const eAmt = document.getElementById("asExpTxAmount");
        const eCat = document.getElementById("asExpTxCategory");
        const eDate = document.getElementById("asExpTxDate");
        const eNotes = document.getElementById("asExpTxNotes");
        const eRecSel = document.getElementById("asExpRecurrence");
        const eSecondDay = document.getElementById("asExpSecondDayOfMonth");
        const eEndsMode = document.getElementById("asExpEndsMode");
        const eEndDate = document.getElementById("asExpEndDate");
        const eEndCount = document.getElementById("asExpEndCount");
        const eBg = document.getElementById("asExpTxBgColor");
        if (eAmt && lastTx.amount != null) {
          eAmt.value = formatAccountSetupMoneyDisplay("", Number(lastTx.amount));
        }
        if (eCat && lastTx.category) {
          const c = String(lastTx.category).trim();
          eCat.value = c === "Uncategorized" ? "" : c;
          bindAccountSetupCategoryKindFromTxn(eCat, c === "Uncategorized" ? "" : c, lastTx.kind);
          accountSetupSyncCategorySearchDisplay("asExpTxCategory");
        }
        if (eDate && lastTx.date) eDate.value = String(lastTx.date);
        if (eNotes && lastTx.notes) eNotes.value = String(lastTx.notes);
        const eRecurring = !!lastTx.recurring && !!lastTx.recurrence;
        const eHydratedRecurrence =
          String(lastTx.recurrence || "") === "bimonthly" ? "twice_monthly" : String(lastTx.recurrence || "");
        if (eRecSel) eRecSel.value = eRecurring ? eHydratedRecurrence : "once";
        const eSecondYearly = document.getElementById("asExpSecondYearlyDate");
        if (eHydratedRecurrence === "semiannual" && eSecondYearly && lastTx.second_day_of_month != null && lastTx.second_occurrence_month != null) {
          const y = String(lastTx.date || "").slice(0, 4) || String(new Date().getFullYear());
          eSecondYearly.value = `${y}-${String(lastTx.second_occurrence_month).padStart(2, "0")}-${String(lastTx.second_day_of_month).padStart(2, "0")}`;
        } else if (eSecondDay && lastTx.second_day_of_month != null) {
          eSecondDay.value = String(lastTx.second_day_of_month);
          eSecondDay.dataset.userPicked = "1";
        }
        if (eEndsMode) eEndsMode.value = lastTx.end_date ? "on_date" : lastTx.end_count != null ? "after_count" : "never";
        if (eEndDate && lastTx.end_date) eEndDate.value = String(lastTx.end_date);
        if (eEndCount && lastTx.end_count != null) eEndCount.value = String(lastTx.end_count);
        if (eBg && lastTx.bg_color) eBg.value = String(lastTx.bg_color);
        syncAccountSetupScheduleUi("asExp");
      } else {
        fillAccountSetupTransactionForm(lastTx);
      }
    }
    if (document.getElementById("accountSetupWizard")) {
      let target = normalizePersistedAccountSetupWizardStep(o);
      if (readStoredApiAccessToken() && typeof accountSetupVerifiedResumeStep === "function") {
        accountSetupVerifiedNoFamily = true;
        target = accountSetupVerifiedResumeStep(o);
      }
      const wsRaw = o.wizardStep;
      if (
        (!Number.isFinite(Number(wsRaw)) || wsRaw === "" || wsRaw === undefined || wsRaw === null) &&
        Number(o.wizardFlowVersion) !== ACCOUNT_SETUP_WIZARD_FLOW_VERSION
      ) {
        if (o.step === "transactions" || (Array.isArray(o.transactions) && o.transactions.length)) target = 2;
        else if (o.account && o.account.name) target = 1;
      }
      setAccountSetupWizardStep(target, { skipPersist: true });
      if (target === 4) hydrateAccountSetupSurveyFromDraft(o);
      if (target === 2 && document.getElementById("accountSetupWizardPanel2")) {
        const wantForm = String(o.step3Phase || "") === "form";
        if (wantForm) setAccountSetupStep3Phase("form");
        else syncAccountSetupWizardShellButtons();
      }
      if (target === 3 && document.getElementById("accountSetupWizardPanel3")) {
        const wantExpenseForm = String(o.expensePhase || "") === "form";
        if (wantExpenseForm) setAccountSetupExpensePhase("form");
        else syncAccountSetupWizardShellButtons();
      }
      return;
    }
    const step = String(o.step || "").trim().toLowerCase();
    if (step === "transactions") setAccountSetupStep("transactions");
  } catch (_) {}
}

function showSignupPlanBanner() {
  if (signupBannerHead) signupBannerHead.hidden = false;
}

function setBusy(isBusy) {
  if (!signupBtn) return;
  signupBtn.disabled = isBusy;
  for (const id of [
    "asTxSaveIncomeBtn",
    "asTxCancelIncomeBtn",
    "asExpSaveBtn",
    "asExpCancelBtn",
    "asTxHubAddIncomeBtn",
    "asTxHubAddExpenseBtn",
  ]) {
    const el = document.getElementById(id);
    if (el) el.disabled = isBusy;
  }
  if (isAccountSetupPath()) {
    if (!isBusy) syncAccountSetupWizardShellButtons();
    return;
  }
  signupBtn.textContent = isBusy ? "Creating..." : "Create Account";
}

const ACCOUNT_SETUP_REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{16,64}$/;

function accountSetupDraftRequestId(item) {
  const id = item && typeof item.client_request_id === "string" ? item.client_request_id.trim() : "";
  return ACCOUNT_SETUP_REQUEST_ID_PATTERN.test(id) ? id : null;
}

/**
 * Give the draft account and every draft item a stable create key before anything is sent.
 * The keys live in the stored draft, so a closed tab or a later recovery resends the same key
 * and the server returns the record it already created instead of adding a second one.
 */
function ensureAccountSetupDraftRequestIds() {
  const raw = readAccountSetupDraftRaw();
  if (!raw || typeof raw !== "object") return false;
  let changed = false;
  if (raw.account && typeof raw.account === "object" && !accountSetupDraftRequestId(raw.account)) {
    raw.account = { ...raw.account, client_request_id: newClientRequestId() };
    changed = true;
  }
  const list = Array.isArray(raw.transactions) ? raw.transactions : [];
  if (list.some((t) => t && typeof t === "object" && !accountSetupDraftRequestId(t))) {
    raw.transactions = list.map((t) =>
      t && typeof t === "object" && !accountSetupDraftRequestId(t) ? { ...t, client_request_id: newClientRequestId() } : t
    );
    changed = true;
  }
  if (changed) persistAccountSetupDraftObject(raw);
  return changed;
}

/** The server already holds this key with different details (for example the customer edited the record). */
function isReplayAlreadySavedResponse(result) {
  if (!result || result.ok || result.status !== 409) return false;
  return /changed after it was first submitted/i.test(formatApiDetail(result.data && result.data.detail));
}

function readAccountSetupDraft() {
  const raw = readAccountSetupDraftJsonFromStorage();
  if (!raw) return null;
  try {
    const o = JSON.parse(raw);
    const rawAcc =
      o && o.account && o.account.name && o.account.starting_balance_date != null ? o.account : null;
    const account = rawAcc
      ? {
          name: String(rawAcc.name),
          type: String(rawAcc.type || "checking"),
          starting_balance: Number(rawAcc.starting_balance ?? 0),
          starting_balance_date: String(rawAcc.starting_balance_date),
          client_request_id: accountSetupDraftRequestId(rawAcc),
          ...(Object.prototype.hasOwnProperty.call(rawAcc, "balance_threshold_min")
            ? {
                balance_threshold_min:
                  rawAcc.balance_threshold_min == null || rawAcc.balance_threshold_min === ""
                    ? null
                    : Number(rawAcc.balance_threshold_min),
              }
            : {}),
        }
      : null;
    const txListRaw = Array.isArray(o?.transactions) ? o.transactions : o?.transaction ? [o.transaction] : [];
    const transactions = txListRaw
      .map((t) => ({
        kind: String(t?.kind || ""),
        amount: Number(t?.amount),
        category: String(t?.category || ""),
        date: String(t?.date || ""),
        notes: t?.notes != null ? String(t.notes) : "",
        variable: !!t?.variable,
        recurring: !!t?.recurring,
        recurrence: t?.recurrence != null && String(t.recurrence).trim() !== "" ? String(t.recurrence) : null,
        second_day_of_month:
          t?.second_day_of_month != null && Number.isFinite(Number(t.second_day_of_month))
            ? Number(t.second_day_of_month)
            : null,
        second_occurrence_month:
          t?.second_occurrence_month != null && Number.isFinite(Number(t.second_occurrence_month))
            ? Number(t.second_occurrence_month)
            : null,
        end_date: t?.end_date != null && String(t.end_date).trim() !== "" ? String(t.end_date) : null,
        end_count:
          t?.end_count != null && Number.isFinite(Number(t.end_count)) ? Number(t.end_count) : null,
        bg_color: t?.bg_color != null ? String(t.bg_color) : null,
        client_request_id: accountSetupDraftRequestId(t),
      }))
      .filter((t) => t.kind && t.date && Number.isFinite(t.amount) && t.amount > 0);
    return { timeZone: "", account, transactions };
  } catch (_) {
    return null;
  }
}

/**
 * Create the user's first account from the wizard draft. Returns:
 *   { ok: true,  accountId: number }            — account created successfully
 *   { ok: true,  accountId: null, skipped: true } — nothing to create (no draft.account)
 *   { ok: false, accountId: null, error: string } — creation failed; draft should be retained
 *
 * Timeouts are intentionally generous (cold-start tolerance) because we'd rather wait a few
 * extra seconds than lose the user's onboarding data. The calendar page has a fallback that
 * retries from the draft if anything was missed.
 */
async function ensureFamilyIdForSignupDraft(knownFamilyId) {
  const explicit = Number(knownFamilyId);
  if (Number.isFinite(explicit) && explicit > 0) return { ok: true, familyId: explicit };
  const fams = await requestWithRetry("/api/families", "GET", null, { maxMs: 12000 });
  if (fams.ok && Array.isArray(fams.data) && fams.data.length > 0 && fams.data[0]?.id) {
    return { ok: true, familyId: fams.data[0].id };
  }
  return { ok: false, familyId: null, error: "no_family" };
}

async function maybeCreateFirstAccountFromDraft(draft, knownFamilyId) {
  if (!draft || !draft.account) {
    return { ok: true, accountId: null, skipped: true };
  }
  let familyId = null;
  try {
    const fam = await ensureFamilyIdForSignupDraft(knownFamilyId);
    if (!fam.ok || !fam.familyId) {
      return { ok: false, accountId: null, error: fam.error || "no_family" };
    }
    familyId = fam.familyId;
  } catch (e) {
    return { ok: false, accountId: null, error: (e && e.message) || "families_fetch_failed" };
  }

  const a = draft.account;
  try {
    const created = await requestCreateWithRetry(
      `/api/families/${encodeURIComponent(String(familyId))}/accounts`,
      {
        name: a.name,
        type: a.type,
        starting_balance: a.starting_balance,
        starting_balance_date: a.starting_balance_date,
      },
      { maxMs: 12000 },
      a.client_request_id
    );
    if (created && created.ok && created.data && created.data.id) {
      return { ok: true, accountId: Number(created.data.id), familyId };
    }
    if (isReplayAlreadySavedResponse(created)) {
      const existing = await requestWithRetry(
        `/api/families/${encodeURIComponent(String(familyId))}/accounts`,
        "GET",
        null,
        { maxMs: 12000 }
      );
      const rows = existing && existing.ok && Array.isArray(existing.data) ? existing.data : [];
      const match = rows.find((row) => String(row && row.name) === String(a.name)) || rows[0];
      if (match && match.id) return { ok: true, accountId: Number(match.id), familyId };
    }
    return { ok: false, accountId: null, error: `account_create_failed_${created?.status || "network"}` };
  } catch (e) {
    return { ok: false, accountId: null, error: (e && e.message) || "account_create_threw" };
  }
}

function onboardingCategoryLookupKey(name) {
  return String(name || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "");
}

/** Onboarding labels that don't match the seeded category name exactly. */
const ONBOARDING_CATEGORY_ALIAS_KEYS = {
  utility: "utilities",
  subscription: "subscriptions",
  reimbursement: "otherincome",
  investment: "investmenttransfer",
  miscellaneous: "other",
};

async function signupCategoryIdByKey(familyId) {
  const byKey = new Map();
  /** @type {Map<number, string>} */
  const groupNames = new Map();
  try {
    const resp = await request(`/api/families/${encodeURIComponent(String(familyId))}/categories`, "GET");
    const rows = resp && resp.ok && Array.isArray(resp.data) ? resp.data : [];
    for (const c of rows) {
      const key = onboardingCategoryLookupKey(c && c.name);
      const id = c && c.id != null ? Number(c.id) : NaN;
      if (key && Number.isFinite(id) && id > 0 && !byKey.has(key)) byKey.set(key, id);
      const gid = c && c.group_id != null ? Number(c.group_id) : NaN;
      if (Number.isFinite(gid) && gid > 0 && !groupNames.has(gid)) groupNames.set(gid, String(c.group_name || ""));
    }
  } catch (_) {}
  return { byKey, groupNames };
}

async function ensureOnboardingCategoryId(familyId, lookup, label, kind) {
  const { byKey, groupNames } = lookup;
  const raw = String(label || "").trim();
  const key = onboardingCategoryLookupKey(raw);
  if (!key || key === "uncategorized") return null;
  const want = ONBOARDING_CATEGORY_ALIAS_KEYS[key] || key;
  if (byKey.has(want)) return byKey.get(want);
  if (byKey.has(key)) return byKey.get(key);
  const groupId = onboardingCategoryGroupIdForKind(groupNames, kind);
  try {
    const created = await requestWithRetry(
      `/api/families/${encodeURIComponent(String(familyId))}/categories`,
      "POST",
      groupId ? { name: raw, group_id: groupId } : { name: raw },
      { maxMs: 12000 }
    );
    const id = created && created.ok && created.data && created.data.id != null ? Number(created.data.id) : NaN;
    if (Number.isFinite(id) && id > 0) {
      byKey.set(key, id);
      return id;
    }
  } catch (_) {}
  return null;
}

/**
 * Create the user's first transactions from the wizard draft. Returns:
 *   { ok: true,  createdCount, totalCount }   — every applicable item created
 *   { ok: false, createdCount, totalCount, error, unsaved }
 * unsaved lists the draft items that were not created, so recovery doesn't duplicate the rest.
 * An item is never created without a category.
 */
async function maybeCreateFirstTransactionFromDraft(draft, createdAccountId, knownFamilyId) {
  if (!draft) return { ok: true, createdCount: 0, totalCount: 0 };
  let familyId = null;
  try {
    const fam = await ensureFamilyIdForSignupDraft(knownFamilyId);
    if (!fam.ok || !fam.familyId) {
      return { ok: false, createdCount: 0, totalCount: 0, error: fam.error || "no_family" };
    }
    familyId = fam.familyId;
  } catch (e) {
    return { ok: false, createdCount: 0, totalCount: 0, error: (e && e.message) || "families_fetch_failed" };
  }

  const list = Array.isArray(draft.transactions) ? draft.transactions : [];
  let createdCount = 0;
  let totalApplicable = 0;
  let lastError = null;
  const unsaved = [];
  const categoryLookup = await signupCategoryIdByKey(familyId);

  for (const t of list) {
    const description = (t.category || "").trim() || "Transaction";
    const amount = Number(t.amount);
    if (!Number.isFinite(amount) || amount <= 0) continue;
    totalApplicable += 1;
    const txDate = accountSetupEffectiveTxDate(t.date, draft);
    const categoryId = await ensureOnboardingCategoryId(familyId, categoryLookup, t.category, t.kind);
    if (!categoryId) {
      lastError = "category_unavailable";
      unsaved.push(t);
      continue;
    }
    let created = false;
    try {
      if (t.recurring) {
        const accountId = Number(createdAccountId);
        if (!Number.isFinite(accountId) || accountId <= 0) {
          lastError = "missing_account_for_recurring";
          unsaved.push(t);
          continue;
        }
        const r = await requestCreateWithRetry(
          `/api/families/${encodeURIComponent(String(familyId))}/expected-transactions`,
          {
            account_id: accountId,
            start_date: txDate,
            end_date: t.end_date || null,
            end_count: t.end_date ? null : t.end_count ?? null,
            recurrence: t.recurrence || "monthly",
            second_day_of_month:
              t.recurrence === "twice_monthly" || t.recurrence === "semiannual" ? t.second_day_of_month ?? null : null,
            second_occurrence_month: t.recurrence === "semiannual" ? t.second_occurrence_month ?? null : null,
            description,
            notes: t.notes ? t.notes : null,
            kind: t.kind,
            amount,
            variable: !!t.variable,
            category_id: categoryId,
            bg_color: t.bg_color ? t.bg_color : null,
            fg_color: null,
          },
          { maxMs: 12000 },
          t.client_request_id
        );
        if (r && (r.ok || isReplayAlreadySavedResponse(r))) created = true;
        else lastError = `expected_create_failed_${r?.status || "network"}`;
      } else {
        const r = await requestCreateWithRetry(
          `/api/families/${encodeURIComponent(String(familyId))}/transactions`,
          {
            date: txDate,
            description,
            notes: t.notes ? t.notes : null,
            kind: t.kind,
            amount,
            category_id: categoryId,
            fg_color: null,
            bg_color: t.bg_color ? t.bg_color : null,
            reimbursable: false,
          },
          { maxMs: 12000 },
          t.client_request_id
        );
        if (r && (r.ok || isReplayAlreadySavedResponse(r))) created = true;
        else lastError = `transaction_create_failed_${r?.status || "network"}`;
      }
    } catch (e) {
      lastError = (e && e.message) || "transaction_create_threw";
    }
    if (created) createdCount += 1;
    else unsaved.push(t);
  }

  if (totalApplicable === 0) return { ok: true, createdCount: 0, totalCount: 0, familyId, unsaved };
  return {
    ok: createdCount === totalApplicable,
    createdCount,
    totalCount: totalApplicable,
    error: createdCount === totalApplicable ? null : lastError,
    unsaved,
  };
}

/** Leave only the items that were not created for /calendar recovery. */
function keepUnsavedAccountSetupTransactions(txResult, extra) {
  const raw = readAccountSetupDraftRaw() || {};
  const next = { ...raw, ...(extra || {}) };
  if (txResult && Array.isArray(txResult.unsaved)) next.transactions = txResult.unsaved;
  persistAccountSetupDraftObject(next);
}

const BW_FORECAST_INTRO_KEY = "bw_forecast_intro_family";

/** The setup wizard already treats one income and one expense as enough to forecast. */
function draftIncludesIncomeAndExpense(draft) {
  const txs = draft && Array.isArray(draft.transactions) ? draft.transactions : [];
  let income = false;
  let expense = false;
  for (const t of txs) {
    const kind = String((t && t.kind) || "").toLowerCase();
    if (kind === "income") income = true;
    if (kind === "expense") expense = true;
  }
  return income && expense;
}

function noteForecastGettingStarted(draft, familyId) {
  try {
    if (!familyId) return;
    if (draftIncludesIncomeAndExpense(draft)) localStorage.removeItem(BW_FORECAST_INTRO_KEY);
    else localStorage.setItem(BW_FORECAST_INTRO_KEY, String(familyId));
  } catch (_) {}
}

async function maybePatchForecastThresholdsFromDraft(draft, knownFamilyId) {
  const minNum = resolveMinBalanceThresholdFromSignupDraft(draft);
  let familyId = null;
  try {
    const fam = await ensureFamilyIdForSignupDraft(knownFamilyId);
    if (!fam.ok || !fam.familyId) return { ok: false, error: fam.error || "no_family" };
    familyId = fam.familyId;
  } catch (e) {
    return { ok: false, error: (e && e.message) || "families_fetch_failed" };
  }
  try {
    const r = await requestWithRetry(
      `/api/families/${encodeURIComponent(String(familyId))}/forecast-thresholds`,
      "PATCH",
      { balance_threshold_min: minNum },
      { maxMs: 12000 }
    );
    if (r && r.ok) return { ok: true, skipped: false };
    return { ok: false, error: `threshold_patch_${r?.status || "network"}` };
  } catch (e) {
    return { ok: false, error: (e && e.message) || "threshold_patch_threw" };
  }
}

function captureVisibleCheckingAccountIntoDraft() {
  const accountName = String(document.getElementById("accountName")?.value || "").trim();
  const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
  const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
  const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
  const gate = canAdvanceAccountSetupAccountStep({
    accountName,
    accountStartingBalanceRaw,
    accountStartingBalance,
    accountStartingBalanceDate,
    checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
  });
  if (!gate || !gate.anyAccount) return;
  const raw = readAccountSetupDraftRaw() || {};
  persistAccountSetupDraftObject({
    ...raw,
    wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
    account: {
      ...(raw.account && typeof raw.account === "object" ? raw.account : {}),
      name: accountName,
      type: "checking",
      starting_balance: accountStartingBalance,
      starting_balance_date: accountStartingBalanceDate,
      balance_threshold_min: gate.cushionThresholdMin,
    },
  });
}

async function endSessionForFreshAccountSetup() {
  const params = new URLSearchParams(String(window.location.search || ""));
  const invited = String(params.get("invite") || "").trim();
  if (invited) {
    clearStoredApiAccessToken();
    try {
      await request("/api/auth/logout", "POST");
    } catch (_) {}
    document.documentElement.removeAttribute("data-bw-home-auth");
    return "";
  }
  let user = null;
  let me = null;
  try {
    me = await request("/api/auth/me", "GET");
    user = me.ok && me.data && me.data.user ? me.data.user : null;
  } catch (_) {}
  if (!user) {
    clearStoredApiAccessToken();
    document.documentElement.removeAttribute("data-bw-home-auth");
    return "";
  }
  let hasAccount = false;
  try {
    const fams = await request("/api/families", "GET");
    const familyId =
      fams.ok && Array.isArray(fams.data) && fams.data[0] && fams.data[0].id ? fams.data[0].id : null;
    if (familyId) {
      const accounts = await request(`/api/families/${encodeURIComponent(String(familyId))}/accounts`, "GET");
      hasAccount = !!(accounts.ok && Array.isArray(accounts.data) && accounts.data.length > 0);
    }
  } catch (_) {}
  const needsOnboarding = !!(me && me.ok && me.data && me.data.needs_onboarding);
  if (!needsOnboarding && hasAccount) {
    window.location.replace("/calendar/");
    return "redirect";
  }
  document.documentElement.setAttribute("data-bw-home-auth", "in");
  return "";
}

async function maybeEnterAccountSetupResume() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return "";
  let resumeSetup = false;
  try {
    resumeSetup = new URLSearchParams(String(window.location.search || "")).get("resume") === "1";
  } catch (_) {}
  if (!resumeSetup) return "";
  const me = await request("/api/auth/me", "GET");
  const user = me.ok && me.data && me.data.user ? me.data.user : null;
  if (!user) return "";
  const email = String(user.email || "").trim().toLowerCase();
  const draft = readAccountSetupDraftRaw();
  const draftEmail = draft && draft.signupEmail ? String(draft.signupEmail).trim().toLowerCase() : "";
  const needsOnboarding = !!(me.ok && me.data && me.data.needs_onboarding);
  if (draftEmail && email && draftEmail !== email) {
    removeAccountSetupDraftStorage();
    if (!needsOnboarding) {
      window.location.replace("/calendar");
      return "redirect";
    }
  }
  let hasFamily = false;
  try {
    const fams = await request("/api/families", "GET");
    hasFamily = !!(fams.ok && Array.isArray(fams.data) && fams.data.length);
  } catch (_) {}
  if (typeof accountSetupShouldLeaveWizard === "function" ? accountSetupShouldLeaveWizard(needsOnboarding, hasFamily) : !needsOnboarding && hasFamily) {
    window.location.replace("/calendar/");
    return "redirect";
  }
  return "";
}

async function finishResumeAccountSetup() {
  if (bwSignupInFlight) return;
  if (reopenAccountSetupItemNeedingCategory()) return;
  bwSignupInFlight = true;
  setBusy(true);
  const startedAt = Date.now();
  let overlay = null;
  try {
    overlay = ensureForecastBuildOverlay();
    setCallout(signupCalloutEl, "", "");
    showForecastBuildOverlay(overlay, { steadyProgress: true, rotateMessages: false });
    setForecastBuildOverlayMessage(overlay, "Putting everything together…");
    bumpForecastBuildOverlayProgress(overlay, 28);
    prefetchCalendarPage();
    ensureAccountSetupDraftRequestIds();
    const draft = readAccountSetupDraft();
    if (!draft || !draft.account || !draft.account.name) {
      hideForecastBuildOverlay(overlay);
      setAccountSetupWizardStep(1);
      setCallout(signupCalloutEl, "Enter your checking account balance to continue.", "error");
      return;
    }
    const accountResult = await maybeCreateFirstAccountFromDraft(draft);
    const createdAccountId = accountResult && accountResult.accountId ? accountResult.accountId : null;
    if (!accountResult || !accountResult.ok || !createdAccountId) {
      hideForecastBuildOverlay(overlay);
      setCallout(signupCalloutEl, "We couldn't save your checking account. Please try again.", "error");
      return;
    }
    setForecastBuildOverlayMessage(overlay, "Saving your income and bills…");
    bumpForecastBuildOverlayProgress(overlay, 52);
    const txResult = await maybeCreateFirstTransactionFromDraft(draft, createdAccountId);
    noteForecastGettingStarted(draft, accountResult && accountResult.familyId);
    try {
      await maybePatchForecastThresholdsFromDraft(draft);
    } catch (_) {}
    if (txResult && txResult.ok) {
      try { removeAccountSetupDraftStorage(); } catch (_) {}
    } else {
      try {
        markOnboardingRecoveryPending();
        keepUnsavedAccountSetupTransactions(txResult);
      } catch (_) {}
    }
    await ensureMinOverlayDuration(startedAt, 1200);
    bumpForecastBuildOverlayProgress(overlay, 78);
    setForecastBuildOverlayMessage(overlay, "Opening your forecast…");
    finishForecastBuildOverlayProgress(overlay);
    try { sessionStorage.setItem(BW_FORECAST_READY_POPUP_KEY, "1"); } catch (_) {}
    await goApp();
  } catch (e) {
    if (overlay) hideForecastBuildOverlay(overlay);
    setCallout(signupCalloutEl, calloutText(e && e.message ? e.message : e, "Could not finish setup."), "error");
  } finally {
    bwSignupInFlight = false;
    setBusy(false);
  }
}

async function doSignup() {
  if (!signupBtn) return;
  if (bwSignupInFlight) return;
  if (reopenAccountSetupItemNeedingCategory()) return;
  bwSignupInFlight = true;
  bwEmailPrecheckStep0Generation += 1;
  setBusy(true);
  const isAccountSetup = isAccountSetupPath();
  const startedAt = Date.now();
  const minOverlayMs = 3200;
  let overlay = null;
  try {
    overlay = ensureForecastBuildOverlay();
    if (isAccountSetup) {
      setCallout(signupCalloutEl, "", "");
      showForecastBuildOverlay(overlay, { steadyProgress: true, rotateMessages: false });
      setForecastBuildOverlayMessage(overlay, "Preparing your forecast…");
      prefetchCalendarPage();
    } else {
      setCallout(signupCalloutEl, "Creating your account...", "pending");
    }
  } catch (_) {
    setCallout(signupCalloutEl, "Creating your account...", "pending");
  }
  try {
    ensureAccountSetupDraftRequestIds();
    const draft = readAccountSetupDraft();
    if (!draft) {
      if (isAccountSetup && overlay) hideForecastBuildOverlay(overlay);
      setCallout(signupCalloutEl, "Please complete account setup first.", "error");
      const q = window.location.search || "";
      window.location.assign("/account-setup" + q);
      return;
    }
    const email = (document.getElementById("email")?.value || draft.signupEmail || "").trim().toLowerCase();
    if (!readStoredApiAccessToken()) {
      let signedIn = false;
      try {
        const me = await request("/api/auth/me", "GET");
        signedIn = !!(me.ok && me.data && me.data.user);
      } catch (_) {}
      if (!signedIn) {
        if (isAccountSetup && overlay) hideForecastBuildOverlay(overlay);
        if (isAccountSetup && document.getElementById("accountSetupVerifyRecovery")) {
          showAccountSetupVerifyRecovery("Sign in to finish setting up your account.");
        } else {
          setCallout(signupCalloutEl, "Sign in to finish setting up your account.", "error");
        }
        return;
      }
    }

    if (isAccountSetup && overlay) {
      setForecastBuildOverlayMessage(overlay, "Putting everything together…");
      bumpForecastBuildOverlayProgress(overlay, 28);
    }

    const regBody = {};
    try {
      const rawGoals = readAccountSetupDraftRaw();
      if (rawGoals && Array.isArray(rawGoals.surveyHelpWith)) {
        const goals = normalizeAccountSetupSurveyIds(rawGoals.surveyHelpWith);
        regBody.onboarding_goals = goals;
        if (goals.includes("other")) {
          const note = String(rawGoals.surveyOther || "").trim();
          if (note) regBody.onboarding_goal_other = note;
        }
      }
    } catch (_) {}

    const reg = await requestWithRetry(
      "/api/auth/onboarding/complete",
      "POST",
      regBody,
      { maxMs: 14000 }
    );
    if (!reg.ok) {
      if (isAccountSetup && overlay) hideForecastBuildOverlay(overlay);
      const detail = formatApiDetail(reg.data && reg.data.detail);
      setCallout(signupCalloutEl, detail || messageFromFailure(reg, "Signup failed."), "error");
      return;
    }
    try {
      const createdUserId = reg.data && reg.data.user ? reg.data.user.id : null;
      if (reg.data && reg.data.trial_started === true && window.bwGa && typeof window.bwGa.noteTrialStarted === "function") {
        window.bwGa.noteTrialStarted(createdUserId);
      }
    } catch (_) {}
    try {
      const tok = reg.data && reg.data.access_token != null ? String(reg.data.access_token).trim() : "";
      if (tok) sessionStorage.setItem(BW_API_ACCESS_TOKEN_KEY, tok);
    } catch (_) {}
    try {
      bwEmailPrecheckStep0Generation += 1;
      bwEmailCheckCache = { email, checkedAt: Date.now(), exists: true, pending: null };
    } catch (_) {}
    // Mark recovery ASAP after register so a mid-setup close/cold-start still finishes
    // on /calendar even if account/tx POSTs never complete.
    try {
      markOnboardingRecoveryPending();
      const raw = readAccountSetupDraftRaw() || {};
      persistAccountSetupDraftObject({ ...raw, signupEmail: email });
    } catch (_) {}

    if (isAccountSetup && overlay) {
      setForecastBuildOverlayMessage(overlay, "Saving your income and bills…");
      bumpForecastBuildOverlayProgress(overlay, 52);
    }

    const check = await verifySessionWithProgress(signupCalloutEl, {
      silent: isAccountSetup,
      onStatus: isAccountSetup && overlay
        ? (msg) => {
            setForecastBuildOverlayTitle(overlay, "Mapping out your cash flow…");
            setForecastBuildOverlayMessage(overlay, msg);
          }
        : null,
    });
    if (!check.ok) {
      if (isAccountSetup && overlay) hideForecastBuildOverlay(overlay);
      setCallout(
        signupCalloutEl,
        "Account was created, but we could not confirm your session. Try the Login page with the same email and password.",
        "error"
      );
      return;
    }

    // Set an initial billing anchor date so Settings → Billing can show next billing date.
    try {
      const existing = localStorage.getItem("bw_billing_start") || "";
      if (!existing) {
        const now = new Date();
        const y = now.getFullYear();
        const m = String(now.getMonth() + 1).padStart(2, "0");
        const d = String(now.getDate()).padStart(2, "0");
        localStorage.setItem("bw_billing_start", `${y}-${m}-${d}`);
      }
    } catch (_) {}

    // If the user entered a starter account during setup, create it now.
    // We deliberately wait for both helpers to finish (with cold-start-tolerant timeouts)
    // before redirecting — otherwise the user lands on /calendar with no data.
    const familyId = accountSetupFamilyIdAfterComplete(reg.data);
    const accountResult = await maybeCreateFirstAccountFromDraft(draft, familyId);
    const createdAccountId = accountResult && accountResult.accountId ? accountResult.accountId : null;
    const [txResult, thresholdResult] = await Promise.all([
      maybeCreateFirstTransactionFromDraft(draft, createdAccountId, familyId),
      maybePatchForecastThresholdsFromDraft(draft, familyId),
    ]);
    noteForecastGettingStarted(draft, accountResult && accountResult.familyId);
    if (thresholdResult && !thresholdResult.ok && !thresholdResult.skipped) {
      try {
        if (window.console && console.warn) console.warn("[signup] forecast threshold update failed", thresholdResult);
      } catch (_) {}
    }

    // Only clear the draft when everything that should have been created actually was.
    // Otherwise we leave it in sessionStorage so the /calendar bootstrap can finish the job.
    const accountStepOk =
      !draft.account || (accountResult && accountResult.ok && (accountResult.accountId || accountResult.skipped));
    const txStepOk = txResult && txResult.ok;
    const onboardingFinished =
      accountResult &&
      accountResult.ok &&
      accountResult.accountId &&
      txResult &&
      txResult.ok &&
      Number(txResult.createdCount) > 0 &&
      Number(txResult.createdCount) === Number(txResult.totalCount);
    if (onboardingFinished) {
      try {
        if (window.bwGa && typeof window.bwGa.noteOnboardingCompleted === "function") {
          window.bwGa.noteOnboardingCompleted();
        }
      } catch (_) {}
    }
    if (accountStepOk && txStepOk) {
      try {
        removeAccountSetupDraftStorage();
      } catch (_) {}
    } else {
      try {
        markOnboardingRecoveryPending();
        keepUnsavedAccountSetupTransactions(txResult, { signupEmail: email });
      } catch (_) {}
      try {
        if (window.console && console.warn) {
          console.warn("[signup] partial setup; leaving draft for /calendar recovery", {
            accountResult,
            txResult,
          });
        }
      } catch (_) {}
    }

    if (isAccountSetup && overlay) {
      await ensureMinOverlayDuration(startedAt, minOverlayMs);
      bumpForecastBuildOverlayProgress(overlay, 78);
      setForecastBuildOverlayTitle(overlay, "Preparing your forecast…");
      setForecastBuildOverlayMessage(overlay, "Opening your forecast…");
      finishForecastBuildOverlayProgress(overlay);
    }
    setCallout(signupCalloutEl, "", "");
    try {
      sessionStorage.setItem(BW_FORECAST_READY_POPUP_KEY, "1");
    } catch (_) {}
    // Keep the overlay visible until navigation — hiding early left users on the survey step.
    await goApp();
  } catch (e) {
    if (isAccountSetup && overlay) hideForecastBuildOverlay(overlay);
    setCallout(signupCalloutEl, calloutText(e && e.message ? e.message : e, "Signup failed."), "error");
  } finally {
    bwSignupInFlight = false;
    setBusy(false);
  }
}

/**
 * Full-screen overlay while signup + initial forecast data are created.
 * Work runs during the overlay; the bar completes when work finishes (not on a
 * fixed timer). `durationMs` is a ceiling for the fill animation only.
 */
const FORECAST_BUILD_MESSAGES = [
  "Building your cash timeline…",
  "Calculating recurring impacts…",
  "Looking for low-balance periods…",
  "Aligning paydays and bills…",
  "Almost ready…",
];

const FORECAST_BUILD_PROGRESS_CAP = 92;
const FORECAST_BUILD_PROGRESS_TICK_MS = 110;

function stopForecastBuildOverlayRotation(overlayEl) {
  if (!overlayEl || !overlayEl._bwMsgInterval) return;
  try {
    clearInterval(overlayEl._bwMsgInterval);
  } catch (_) {}
  overlayEl._bwMsgInterval = null;
}

function stopForecastBuildOverlayProgress(overlayEl) {
  if (!overlayEl || !overlayEl._bwProgressInterval) return;
  try {
    clearInterval(overlayEl._bwProgressInterval);
  } catch (_) {}
  overlayEl._bwProgressInterval = null;
}

function forecastBuildOverlayFillPct(overlayEl) {
  const fill = overlayEl?.querySelector(".bw-build-overlay__barFill");
  if (!fill) return 0;
  const inline = parseFloat(String(fill.style.width || "").replace("%", ""));
  if (Number.isFinite(inline) && inline > 0) return inline;
  return 0;
}

function startForecastBuildOverlayProgress(overlayEl) {
  const fill = overlayEl?.querySelector(".bw-build-overlay__barFill");
  if (!fill) return;
  stopForecastBuildOverlayProgress(overlayEl);
  fill.classList.remove("bw-build-overlay__barFill--indeterminate");
  fill.style.transform = "";
  fill.style.animation = "";
  fill.style.transition = `width ${FORECAST_BUILD_PROGRESS_TICK_MS}ms linear`;
  fill.style.width = "0%";
  let pct = 0;
  overlayEl._bwProgressInterval = window.setInterval(() => {
    if (pct >= FORECAST_BUILD_PROGRESS_CAP) return;
    const remaining = FORECAST_BUILD_PROGRESS_CAP - pct;
    const step = Math.max(0.3, remaining * 0.05);
    pct = Math.min(FORECAST_BUILD_PROGRESS_CAP, pct + step);
    fill.style.width = `${pct}%`;
  }, FORECAST_BUILD_PROGRESS_TICK_MS);
}

function bumpForecastBuildOverlayProgress(overlayEl, floorPct) {
  const fill = overlayEl?.querySelector(".bw-build-overlay__barFill");
  if (!fill) return;
  const current = forecastBuildOverlayFillPct(overlayEl);
  const next = Math.max(current, Math.min(FORECAST_BUILD_PROGRESS_CAP, floorPct));
  if (next <= current) return;
  fill.style.transition = "width 320ms linear";
  fill.style.width = `${next}%`;
}

function finishForecastBuildOverlayProgress(overlayEl) {
  const fill = overlayEl?.querySelector(".bw-build-overlay__barFill");
  stopForecastBuildOverlayProgress(overlayEl);
  if (!fill) return;
  fill.classList.remove("bw-build-overlay__barFill--indeterminate");
  fill.style.transform = "";
  fill.style.animation = "";
  fill.style.transition = "width 420ms ease-out";
  fill.style.width = "100%";
}

function setForecastBuildOverlayTitle(overlayEl, text) {
  if (!overlayEl) return;
  const titleEl = overlayEl.querySelector(".bw-build-overlay__title");
  if (!titleEl) return;
  const next = String(text || "");
  titleEl.textContent = next;
  const card = overlayEl.querySelector(".bw-build-overlay__card");
  if (card) card.setAttribute("aria-label", next.replace(/…$/, "") || "Preparing your forecast");
}

function setForecastBuildOverlayMessage(overlayEl, text) {
  if (!overlayEl) return;
  stopForecastBuildOverlayRotation(overlayEl);
  const msgEl = overlayEl.querySelector("#bwForecastBuildMessage");
  if (!msgEl) return;
  msgEl.textContent = String(text || "");
  msgEl.classList.add("bw-build-overlay__message--show");
}

function ensureForecastBuildOverlay() {
  const existing = document.getElementById("bwForecastBuildOverlay");
  if (existing) return existing;
  const wrap = document.createElement("div");
  wrap.id = "bwForecastBuildOverlay";
  wrap.className = "bw-build-overlay";
  wrap.hidden = true;
  wrap.innerHTML = `
    <div class="bw-build-overlay__card" role="status" aria-live="polite" aria-label="Preparing your forecast">
      <div class="bw-build-overlay__title">Preparing your forecast…</div>
      <div class="bw-build-overlay__message" id="bwForecastBuildMessage">Building your cash timeline…</div>
      <div class="bw-build-overlay__bar" aria-hidden="true">
        <div class="bw-build-overlay__barFill"></div>
      </div>
    </div>
  `;
  document.body.appendChild(wrap);
  return wrap;
}

function showForecastBuildOverlay(
  overlayEl,
  { durationMs = 5000, rotateMessages = true, indeterminate = false, steadyProgress = false } = {}
) {
  if (!overlayEl) return;
  overlayEl.hidden = false;
  overlayEl.classList.add("bw-build-overlay--open");
  const fill = overlayEl.querySelector(".bw-build-overlay__barFill");
  const useSteadyProgress = steadyProgress || indeterminate;
  if (fill) {
    fill.classList.remove("bw-build-overlay__barFill--indeterminate");
    if (useSteadyProgress) {
      startForecastBuildOverlayProgress(overlayEl);
    } else {
      stopForecastBuildOverlayProgress(overlayEl);
      fill.style.transition = "none";
      fill.style.width = "0%";
      requestAnimationFrame(() => {
        fill.style.transition = `width ${Math.max(0, durationMs)}ms linear`;
        fill.style.width = "100%";
      });
    }
  }
  const msgEl = overlayEl.querySelector("#bwForecastBuildMessage");
  if (!msgEl) return;
  stopForecastBuildOverlayRotation(overlayEl);
  if (!rotateMessages) {
    msgEl.classList.add("bw-build-overlay__message--show");
    return;
  }
  let idx = 0;
  msgEl.textContent = FORECAST_BUILD_MESSAGES[0];
  msgEl.classList.remove("bw-build-overlay__message--show");
  requestAnimationFrame(() => msgEl.classList.add("bw-build-overlay__message--show"));
  overlayEl._bwMsgInterval = window.setInterval(() => {
    idx = (idx + 1) % FORECAST_BUILD_MESSAGES.length;
    msgEl.classList.remove("bw-build-overlay__message--show");
    window.setTimeout(() => {
      msgEl.textContent = FORECAST_BUILD_MESSAGES[idx];
      msgEl.classList.add("bw-build-overlay__message--show");
    }, 220);
  }, 2400);
}

function hideForecastBuildOverlay(overlayEl) {
  if (!overlayEl) return;
  stopForecastBuildOverlayRotation(overlayEl);
  stopForecastBuildOverlayProgress(overlayEl);
  overlayEl.classList.remove("bw-build-overlay--open");
  overlayEl.hidden = true;
  const fill = overlayEl.querySelector(".bw-build-overlay__barFill");
  if (fill) {
    fill.classList.remove("bw-build-overlay__barFill--indeterminate");
    fill.style.transform = "";
    fill.style.animation = "";
    fill.style.transition = "none";
    fill.style.width = "0%";
  }
}

async function finishForecastBuildOverlay(overlayEl, { message = "Opening your forecast…" } = {}) {
  if (!overlayEl) return;
  setForecastBuildOverlayMessage(overlayEl, message);
  finishForecastBuildOverlayProgress(overlayEl);
  await new Promise((r) => setTimeout(r, 440));
  hideForecastBuildOverlay(overlayEl);
}

// Plan note is only used on account-setup; the create-account card has a static header.
try {
  const plan = parsePlanFromQuery();
  if (isAccountSetupPath() && signupPlanNoteEl && plan) {
    signupPlanNoteEl.style.display = "block";
    signupPlanNoteEl.classList.toggle("signup-plan-note--pro", plan === "pro");
    signupPlanNoteEl.textContent = plan === "pro" ? "Selected Plan: Add Budgeting" : "Selected Plan: Cash Forecast";
    showSignupPlanBanner();
  }
} catch (_) {}
try {
  persistBillingSelectionFromQuery();
} catch (_) {}

try {
  const t = new URLSearchParams(location.search).get("invite");
  if (t && String(t).trim()) sessionStorage.setItem("bw_invite_token", String(t).trim());
  else sessionStorage.removeItem("bw_invite_token");
} catch (_) {}

async function applyInvitePrefill() {
  const raw = new URLSearchParams(location.search).get("invite") || sessionStorage.getItem("bw_invite_token") || "";
  const token = String(raw || "").trim();
  if (!token) return;
  try {
    sessionStorage.setItem("bw_invite_token", token);
  } catch (_) {}
  const enc = encodeURIComponent(token);
  const r = await request(`/api/public/invites/by-token/${enc}`, "GET");
  if (!r.ok || !r.data || !r.data.ok) return;
  const emailEl = document.getElementById("email");
  if (emailEl) {
    emailEl.value = String(r.data.invitee_email || "");
    emailEl.readOnly = true;
  }
  if (signupPlanNoteEl) {
    signupPlanNoteEl.style.display = "block";
    signupPlanNoteEl.classList.remove("signup-plan-note--pro");
    signupPlanNoteEl.textContent = "You are signing up to accept a family invitation. Use the email above.";
    showSignupPlanBanner();
  }
}

void (async () => {
  await applyInvitePrefill();
  if (isAccountSetupPath()) {
    let freshStart = false;
    try {
      const params = new URLSearchParams(String(window.location.search || ""));
      freshStart = params.get("fresh") === "1";
      if (freshStart) {
        removeAccountSetupDraftStorage();
        clearEmailVerifyPending();
      }
    } catch (_) {}
    if (freshStart) {
      const freshRoute = await endSessionForFreshAccountSetup();
      if (freshRoute === "redirect") return;
    }
    const accountSetupLoginBtn = document.getElementById("homeLoginLink");
    if (accountSetupLoginBtn && accountSetupLoginBtn.id !== "signupBtn") {
      accountSetupLoginBtn.addEventListener("click", () => {
        removeAccountSetupDraftStorage();
      });
    }
    scheduleAuthApiWarmup();
  }
  hydrateAccountSetupDraft();
  try {
    const resumed = await maybeEnterAccountSetupResume();
    if (resumed === "redirect") return;
  } catch (_) {}
  let emailGate = "";
  try {
    emailGate = await bootAccountSetupEmailGate();
  } catch (_) {}
  if (emailGate !== "verify" && emailGate !== "check") {
    try {
      const placed = await placeVerifiedAccountSetup();
      if (placed === "redirect") return;
    } catch (_) {}
  }
  try {
    initAccountSetupMoneyFields();
  } catch (_) {}
  try {
    initAccountSetupTransactionUi();
  } catch (_) {}
  try {
    bindAccountSetupBalanceDate();
    ensureAccountStartingBalanceDateDefault();
    ensureAccountSetupDefaultAccountName();
  } catch (_) {}
  window.addEventListener("pageshow", () => {
    try {
      applyAccountStartingBalanceDate();
    } catch (_) {}
  });
  initAccountSetupWizardShell();

  // Warm up the email availability check while the user is still typing Step 0.
  try {
    const emailEl = document.getElementById("email");
    if (emailEl) {
      let t = null;
      const kickPrecheckIfStep0 = () => {
        if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
        if (getAccountSetupWizardStep() !== 0) return;
        const em = String(emailEl.value || "").trim();
        if (!em.includes("@") || em.length < 5) return;
        if (t) window.clearTimeout(t);
        const delay = emailLooksPlausibleForPrecheckDebounce(em) ? 90 : 220;
        t = window.setTimeout(() => void precheckEmailExists(em), delay);
      };
      emailEl.addEventListener("input", kickPrecheckIfStep0);
      emailEl.addEventListener("blur", () => void precheckEmailExists(emailEl.value));
      document.getElementById("password")?.addEventListener("input", kickPrecheckIfStep0);
      document.getElementById("password2")?.addEventListener("input", kickPrecheckIfStep0);
      const pref = String(emailEl.value || "").trim();
      if (pref.includes("@")) void precheckEmailExists(pref);
    }
  } catch (_) {}
  initAccountSetupWizardShell();
})();

const BW_EMAIL_VERIFY_PENDING_KEY = "bw_email_verify_pending";
const BW_EMAIL_VERIFY_RESEND_MS = 60000;
let bwEmailVerifyStarting = false;
let bwEmailVerifyResendTimer = 0;
let bwEmailVerifyGateBound = false;

function readEmailVerifyPending() {
  try {
    const raw = sessionStorage.getItem(BW_EMAIL_VERIFY_PENDING_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const email = String(parsed && parsed.email ? parsed.email : "").trim().toLowerCase();
    const changeToken = String(parsed && parsed.changeToken ? parsed.changeToken : "").trim();
    const requestedAt = Number(parsed && parsed.requestedAt);
    if (!email || !changeToken || !Number.isFinite(requestedAt)) return null;
    return { email, changeToken, requestedAt };
  } catch (_) {
    return null;
  }
}

function writeEmailVerifyPending(pending) {
  const safe = {
    email: String(pending.email || "").trim().toLowerCase(),
    changeToken: String(pending.changeToken || "").trim(),
    requestedAt: Number(pending.requestedAt) || Date.now(),
  };
  try {
    sessionStorage.setItem(BW_EMAIL_VERIFY_PENDING_KEY, JSON.stringify(safe));
  } catch (_) {}
}

function clearEmailVerifyPending() {
  try {
    sessionStorage.removeItem(BW_EMAIL_VERIFY_PENDING_KEY);
  } catch (_) {}
}

function setAccountSetupEmailGate(mode) {
  const wizard = document.getElementById("accountSetupWizard");
  const check = document.getElementById("accountSetupEmailCheck");
  const recovery = document.getElementById("accountSetupVerifyRecovery");
  if (check) check.hidden = mode !== "check";
  if (recovery) recovery.hidden = mode !== "recovery";
  if (wizard) wizard.hidden = mode !== "wizard";
  if (mode !== "check" && bwEmailVerifyResendTimer) {
    window.clearInterval(bwEmailVerifyResendTimer);
    bwEmailVerifyResendTimer = 0;
  }
  if (mode === "check") syncAccountSetupResendButton();
}

function syncAccountSetupResendButton() {
  const button = document.getElementById("accountSetupResendBtn");
  const pending = readEmailVerifyPending();
  if (!button || !pending) return;
  const remain = Math.ceil((pending.requestedAt + BW_EMAIL_VERIFY_RESEND_MS - Date.now()) / 1000);
  if (remain > 0) {
    button.disabled = true;
    button.textContent = `Resend email (${remain}s)`;
    return;
  }
  button.disabled = false;
  button.textContent = "Resend email";
}

function showAccountSetupCheckEmail(email) {
  const address = document.getElementById("accountSetupEmailCheckAddress");
  if (address) address.textContent = email;
  const note = document.getElementById("accountSetupEmailCheckNote");
  if (note) note.textContent = "";
  try {
    const url = new URL(window.location.href);
    if (url.searchParams.has("fresh")) {
      url.searchParams.delete("fresh");
      const query = url.searchParams.toString();
      window.history.replaceState({}, "", url.pathname + (query ? `?${query}` : "") + url.hash);
    }
  } catch (_) {}
  setAccountSetupEmailGate("check");
  if (bwEmailVerifyResendTimer) window.clearInterval(bwEmailVerifyResendTimer);
  bwEmailVerifyResendTimer = window.setInterval(syncAccountSetupResendButton, 1000);
  syncAccountSetupResendButton();
}

function accountSetupVerifyRecoveryCopy(message) {
  const text = String(message || "").trim();
  if (/already been used/i.test(text)) {
    return {
      title: "Email already confirmed",
      message: "This confirmation link has already been used. Sign in to continue setting up BalanceWhiz.",
    };
  }
  if (/expired/i.test(text)) {
    return {
      title: "Link expired",
      message: "This confirmation link has expired. Request a new link to continue setting up BalanceWhiz.",
    };
  }
  if (/not valid/i.test(text)) {
    return {
      title: "Link not recognized",
      message: "This confirmation link is not valid. Request a new link to continue setting up BalanceWhiz.",
    };
  }
  if (/already has an account/i.test(text)) {
    return {
      title: "Account already exists",
      message: "This email already has an account. Sign in to continue.",
    };
  }
  if (/sign in to finish/i.test(text)) {
    return {
      title: "Sign in to continue",
      message: "Sign in to finish setting up your account.",
    };
  }
  return {
    title: "Check your confirmation link",
    message: text || "This confirmation link is not valid. Request a new link to continue setting up BalanceWhiz.",
  };
}

function showAccountSetupVerifyRecovery(message) {
  const copy = accountSetupVerifyRecoveryCopy(message);
  const title = document.getElementById("accountSetupVerifyRecoveryTitle");
  const el = document.getElementById("accountSetupVerifyRecoveryMessage");
  if (title) title.textContent = copy.title;
  if (el) el.textContent = copy.message;
  setAccountSetupEmailGate("recovery");
}

function stripAccountSetupVerifyQuery() {
  try {
    const url = new URL(window.location.href);
    if (!url.searchParams.has("verify")) return;
    url.searchParams.delete("verify");
    const query = url.searchParams.toString();
    window.history.replaceState({}, "", url.pathname + (query ? `?${query}` : "") + url.hash);
  } catch (_) {}
}

function verificationDetail(res, fallback) {
  if (res && res.status >= 500) {
    return "Something went wrong on our end. Please try again in a minute. If it keeps happening, contact support@balancewhiz.com.";
  }
  const detail = formatApiDetail(res && res.data ? res.data.detail : "");
  return detail || fallback;
}

async function beginAccountSetupEmailVerification(fields) {
  if (bwEmailVerifyStarting) return;
  bwEmailVerifyStarting = true;
  const button = document.getElementById("signupBtn");
  const previousLabel = button ? button.textContent : "";
  if (button) {
    button.disabled = true;
    button.textContent = "Sending...";
  }
  try {
    const cached = await precheckEmailExistsFresh(fields.email);
    if (cached && cached.ok && cached.exists === true) {
      showAccountSetupStep0Error("That email is already registered. Log in or use a different email.", "email");
      openAccountSetupDuplicateEmailModal();
      return;
    }
    const pending = readEmailVerifyPending();
    const body = {
      email: fields.email,
      password: fields.password,
      first_name: fields.firstName,
      last_name: fields.lastName,
    };
    if (pending && pending.changeToken && pending.email) {
      body.previous_email = pending.email;
      body.change_token = pending.changeToken;
    }
    try {
      persistAccountSetupDraftObject(readAccountSetupDraftRaw() || {});
    } catch (_) {}
    const res = await request("/api/auth/verification/start", "POST", body);
    if (!res.ok) {
      setCallout(signupCalloutEl, verificationDetail(res, "We couldn't send the confirmation email. Please try again. No account was created."), "error");
      return;
    }
    const changeToken = res.data && res.data.change_token ? String(res.data.change_token).trim() : "";
    if (!changeToken) {
      setCallout(signupCalloutEl, "We couldn't send the confirmation email. Please try again.", "error");
      return;
    }
    writeEmailVerifyPending({ email: fields.email, changeToken, requestedAt: Date.now() });
    clearStoredApiAccessToken();
    const password = document.getElementById("password");
    const password2 = document.getElementById("password2");
    if (password) password.value = "";
    if (password2) password2.value = "";
    showAccountSetupCheckEmail(fields.email);
  } finally {
    bwEmailVerifyStarting = false;
    if (button) {
      button.disabled = false;
      button.textContent = previousLabel || "Create my account";
    }
  }
}

async function resendAccountSetupVerification() {
  const pending = readEmailVerifyPending();
  const note = document.getElementById("accountSetupEmailCheckNote");
  if (!pending) {
    setAccountSetupEmailGate("wizard");
    return;
  }
  const remain = pending.requestedAt + BW_EMAIL_VERIFY_RESEND_MS - Date.now();
  if (remain > 0) {
    syncAccountSetupResendButton();
    return;
  }
  const button = document.getElementById("accountSetupResendBtn");
  if (button) button.disabled = true;
  const res = await request("/api/auth/verification/resend", "POST", {
    email: pending.email,
    change_token: pending.changeToken,
  });
  if (!res.ok) {
    if (note) {
      note.textContent = "We couldn't send a new email. Please try again. Your current link still works until it expires.";
    }
    syncAccountSetupResendButton();
    return;
  }
  writeEmailVerifyPending({ email: pending.email, changeToken: pending.changeToken, requestedAt: Date.now() });
  if (note) note.textContent = "Check your inbox for the newest link.";
  syncAccountSetupResendButton();
}

async function redeemAccountSetupVerificationLink() {
  const params = new URLSearchParams(String(window.location.search || ""));
  const token = String(params.get("verify") || "").trim();
  if (!token) return false;
  const res = await request("/api/auth/verify-email", "POST", { token });
  if (res.networkError) {
    setCallout(signupCalloutEl, res.networkError, "error");
    return true;
  }
  stripAccountSetupVerifyQuery();
  if (!res.ok) {
    const detail = verificationDetail(res, "This confirmation link is not valid. Request a new one.");
    if (res.status === 400 && /already been used/i.test(detail) && readStoredApiAccessToken()) {
      clearEmailVerifyPending();
      accountSetupVerifiedNoFamily = true;
      setAccountSetupEmailGate("wizard");
      const draft = readAccountSetupDraft();
      const savedStep = draft && Number(draft.wizardStep);
      setAccountSetupWizardStep(Number.isFinite(savedStep) && savedStep > 0 ? savedStep : 1);
      return true;
    }
    showAccountSetupVerifyRecovery(detail);
    return true;
  }
  const accessToken = res.data && res.data.access_token != null ? String(res.data.access_token).trim() : "";
  if (accessToken) {
    try {
      sessionStorage.setItem(BW_API_ACCESS_TOKEN_KEY, accessToken);
    } catch (_) {}
  }
  clearEmailVerifyPending();
  accountSetupVerifiedNoFamily = true;
  try {
    const createdUserId = res.data && res.data.user ? res.data.user.id : null;
    if (window.bwGa && typeof window.bwGa.noteSignUp === "function") window.bwGa.noteSignUp(createdUserId);
  } catch (_) {}
  setAccountSetupEmailGate("wizard");
  setAccountSetupWizardStep(1);
  return true;
}

function bindAccountSetupEmailGate() {
  if (bwEmailVerifyGateBound) return;
  bwEmailVerifyGateBound = true;
  document.getElementById("accountSetupResendBtn")?.addEventListener("click", () => {
    void resendAccountSetupVerification();
  });
  document.getElementById("accountSetupChangeEmailBtn")?.addEventListener("click", () => {
    setAccountSetupEmailGate("wizard");
    setAccountSetupWizardStep(0, { skipPersist: true });
    document.getElementById("email")?.focus();
  });
  document.getElementById("accountSetupVerifyRecoveryRetry")?.addEventListener("click", () => {
    setAccountSetupEmailGate("wizard");
    setAccountSetupWizardStep(0, { skipPersist: true });
    document.getElementById("email")?.focus();
  });
}

async function bootAccountSetupEmailGate() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return "";
  bindAccountSetupEmailGate();
  const params = new URLSearchParams(String(window.location.search || ""));
  if (params.get("verify")) {
    await redeemAccountSetupVerificationLink();
    return "verify";
  }
  const pending = readEmailVerifyPending();
  if (pending && !readStoredApiAccessToken()) {
    showAccountSetupCheckEmail(pending.email);
    return "check";
  }
  return "";
}

async function accountSetupMe() {
  try {
    const me = await request("/api/auth/me", "GET");
    if (me.ok && me.data && me.data.user) return me.data;
  } catch (_) {}
  return null;
}

async function verifiedAccountSetupSession() {
  return !!(await accountSetupMe());
}

async function accountSetupFamilyList() {
  try {
    const fams = await request("/api/families", "GET");
    if (fams.ok && Array.isArray(fams.data)) return fams.data;
  } catch (_) {}
  return null;
}

/** Finish setup only for a verified session, through onboarding completion. */
async function completeVerifiedAccountSetup() {
  if (bwSignupInFlight) return;
  const verified = await verifiedAccountSetupSession();
  if (accountSetupFinishDecision(verified) !== "complete-onboarding") {
    showAccountSetupVerifyRecovery("Sign in to finish setting up your account.");
    return;
  }
  const me = await accountSetupMe();
  const families = await accountSetupFamilyList();
  if (families == null) {
    setCallout(signupCalloutEl, "We couldn't confirm your account. Please try again.", "error");
    return;
  }
  const needsOnboarding = !!(me && me.needs_onboarding);
  const leave =
    typeof accountSetupShouldLeaveWizard === "function"
      ? accountSetupShouldLeaveWizard(needsOnboarding, families.length > 0)
      : !needsOnboarding && families.length > 0;
  if (leave) {
    window.location.replace("/calendar/");
    return;
  }
  void doSignup();
}

/** A verified user who still needs setup stays here, even if an empty family already exists. */
async function placeVerifiedAccountSetup() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return "";
  const check = document.getElementById("accountSetupEmailCheck");
  const recovery = document.getElementById("accountSetupVerifyRecovery");
  if ((check && !check.hidden) || (recovery && !recovery.hidden)) return "";
  const me = await accountSetupMe();
  if (!me) return "";
  const families = await accountSetupFamilyList();
  if (families == null) return "";
  const needsOnboarding = !!me.needs_onboarding;
  const leave =
    typeof accountSetupShouldLeaveWizard === "function"
      ? accountSetupShouldLeaveWizard(needsOnboarding, families.length > 0)
      : !needsOnboarding && families.length > 0;
  if (leave) {
    window.location.replace("/calendar/");
    return "redirect";
  }
  accountSetupVerifiedNoFamily = true;
  const draft = readAccountSetupDraftRaw() || {};
  const step = accountSetupVerifiedResumeStep(draft);
  setAccountSetupWizardStep(step);
  if (step === 4) {
    try {
      hydrateAccountSetupSurveyFromDraft(draft);
    } catch (_) {}
  }
  return "";
}

let signupPrimaryHandling = false;

// Expose a global handler so legacy inline onclick still works if present.
function onSignupPrimaryClick() {
  if (signupPrimaryHandling) return;
  signupPrimaryHandling = true;
  try {
    onSignupPrimaryClickInner();
  } finally {
    signupPrimaryHandling = false;
  }
}

function onSignupPrimaryClickInner() {
  if (isAccountSetupPath()) {
    if (document.getElementById("accountSetupWizard")) {
      if (isAccountSetupWizardStepLocked()) return;
      setCallout(signupCalloutEl, "", "");
      const st = getAccountSetupWizardStep();
      if (st === 0) {
        const email = (document.getElementById("email")?.value || "").trim();
        const password = document.getElementById("password")?.value || "";
        const password2 = document.getElementById("password2")?.value || "";
        const nameError = accountSetupStep0NameError();
        if (nameError) {
          showAccountSetupStep0Error(nameError.message, nameError.focusId);
          return;
        }
        if (!email) {
          showAccountSetupStep0Error("Email is required.", "email");
          return;
        }
        if (!password || password.length < 8) {
          showAccountSetupStep0Error("Password must be at least 8 characters.", "password");
          return;
        }
        if (password !== password2) {
          showAccountSetupStep0Error("Passwords do not match.", "password2");
          return;
        }
        const emailChecked = email.toLowerCase();
        if (
          bwEmailCheckCache.email === emailChecked &&
          bwEmailCheckCache.exists === true &&
          Date.now() - bwEmailCheckCache.checkedAt < BW_EMAIL_CHECK_CACHE_MS
        ) {
          showAccountSetupStep0Error("That email is already registered. Log in or use a different email.", "email");
          openAccountSetupDuplicateEmailModal();
          return;
        }
        setCallout(signupCalloutEl, "", "");
        void beginAccountSetupEmailVerification({
          email,
          password,
          firstName: readAccountSetupPersonName("firstName"),
          lastName: readAccountSetupPersonName("lastName"),
        });
        return;
      }
      if (st === 1) {
        applyAccountStartingBalanceDate();
        const accountName = (document.getElementById("accountName")?.value || "").trim();
        const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
        const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
        const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
        const gate = canAdvanceAccountSetupAccountStep({
          accountName,
          accountStartingBalanceRaw,
          accountStartingBalance,
          accountStartingBalanceDate,
          checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
        });
        if (showAccountSetupAccountGateError(gate)) return;
        if (!gate.anyAccount) {
          setCallout(signupCalloutEl, "Please complete this step to continue.", "error");
          return;
        }
        try {
          const rawDraft = readAccountSetupDraftRaw() || {};
          persistAccountSetupDraftObject({
              ...rawDraft,
              wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
              wizardStep: 2,
              step3Phase: "intro",
              expensePhase: "intro",
              ...(gate.anyAccount
                ? {
                    account: {
                      name: accountName,
                      type: "checking",
                      starting_balance: accountStartingBalance,
                      starting_balance_date: accountStartingBalanceDate,
                      balance_threshold_min: gate.cushionThresholdMin,
                    },
                  }
                : {}),
            });

        } catch (_) {}
        lockAccountSetupWizardStepTransition();
        setAccountSetupWizardStep(2, { skipPersist: true });
        setAccountSetupStep3Phase("intro");
        document.getElementById("asTxHubAddIncomeBtn")?.focus();
        return;
      }
      if (st === 2) {
        if (getAccountSetupStep3Phase() !== "intro") return;
        if (getAccountSetupTransactionCounts().totalCount < 1) return;
        accountSetupTxHubContinueClick();
        return;
      }
      if (st === 3) {
        return;
      }
      if (st === 4) {
        setCallout(signupCalloutEl, "", "");
        try {
          const selection = readAccountSetupSurveySelectionFromDom();
          const rawDraft = readAccountSetupDraftRaw() || {};
          persistAccountSetupDraftObject({
              ...rawDraft,
              wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
              wizardStep: 4,
              ...selection,
            });

        } catch (_) {}
        if (bwSignupInFlight) return;
        void completeVerifiedAccountSetup();
        return;
      }
    }

    if (getAccountSetupStep() === "account") {
      setCallout(signupCalloutEl, "", "");
      try {
        const accountName = (document.getElementById("accountName")?.value || "").trim();
        const accountStartingBalanceRaw = document.getElementById("accountStartingBalance")?.value || "";
        const accountStartingBalance = toMoneyNumber(accountStartingBalanceRaw);
        const accountStartingBalanceDate = String(document.getElementById("accountStartingBalanceDate")?.value || "").trim();
        const gate = canAdvanceAccountSetupAccountStep({
          accountName,
          accountStartingBalanceRaw,
          accountStartingBalance,
          accountStartingBalanceDate,
          checkingCushionRaw: accountSetupCheckingCushionRawFromDom(),
        });
        if (showAccountSetupAccountGateError(gate)) {
          setAccountSetupStep("account");
          return;
        }
        persistAccountSetupDraftObject({
            ...(gate.anyAccount
              ? {
                  account: {
                    name: accountName,
                    type: "checking",
                    starting_balance: accountStartingBalance,
                    starting_balance_date: accountStartingBalanceDate,
                    balance_threshold_min: gate.cushionThresholdMin,
                  },
                }
              : {}),
            step: "transactions",
          });

      } catch (_) {}
      setAccountSetupStep("transactions");
      return;
    }
    void goToSignupFromAccountSetup();
  }
  else if (isSignupPath()) void doSignup();
  else void goToAccountSetup();
}

function onAccountSetupSkipAccountClick() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  if (isAccountSetupWizardStepLocked()) return;
  const st = getAccountSetupWizardStep();
  if (st !== 1 && st !== 2) return;
  setCallout(signupCalloutEl, "", "");
  if (st === 1) {
    try {
      const rawDraft = readAccountSetupDraftRaw() || {};
      const next = {
        ...rawDraft,
        wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
        wizardStep: 2,
        step3Phase: "intro",
        expensePhase: "intro",
      };
      delete next.account;
      persistAccountSetupDraftObject(next);
    } catch (_) {}
    lockAccountSetupWizardStepTransition();
    setAccountSetupWizardStep(2, { skipPersist: true });
    setAccountSetupStep3Phase("intro");
    document.getElementById("asTxHubAddIncomeBtn")?.focus();
    return;
  }

  // Step 3 Skip: jump to survey (Step 4).
  lockAccountSetupWizardStepTransition();
  setAccountSetupWizardStep(4, { skipPersist: true });
  document.querySelector("[data-as-survey-opt]")?.focus();
}
window.__bwSignup = onSignupPrimaryClick;
if (signupBtn) {
  signupBtn.addEventListener("pointerdown", () => speculativePrecheckEmailIfStep0Ready(), { capture: true });
  signupBtn.addEventListener("click", onSignupPrimaryClick);
}
accountSetupSkipBtn?.addEventListener("click", onAccountSetupSkipAccountClick);
const password2El = document.getElementById("password2");
if (password2El) {
  password2El.addEventListener("keydown", (e) => {
    const k = String(e.key || "");
    if (k !== "Enter" && k !== "NumpadEnter" && (e.keyCode || 0) !== 13) return;
    speculativePrecheckEmailIfStep0Ready();
    // Mirror clicking "Next" from the password confirm field.
    e.preventDefault();
    onSignupPrimaryClick();
  });
}

const accountStartingBalanceEl = document.getElementById("accountStartingBalance");
if (accountStartingBalanceEl) {
  accountStartingBalanceEl.addEventListener("keydown", (e) => {
    const k = String(e.key || "");
    if (k !== "Enter" && k !== "NumpadEnter" && (e.keyCode || 0) !== 13) return;
    if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
    if (getAccountSetupWizardStep() !== 1) return;
    // Mirror clicking "Next" from the starting balance field.
    e.preventDefault();
    onSignupPrimaryClick();
  });
}

const accountSetupKeepInCheckingEl = document.getElementById("accountSetupKeepInChecking");
if (accountSetupKeepInCheckingEl) {
  accountSetupKeepInCheckingEl.addEventListener("keydown", (e) => {
    const k = String(e.key || "");
    if (k !== "Enter" && k !== "NumpadEnter" && (e.keyCode || 0) !== 13) return;
    if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
    if (getAccountSetupWizardStep() !== 1) return;
    e.preventDefault();
    onSignupPrimaryClick();
  });
}

if (addMoreTxBtn) addMoreTxBtn.addEventListener("click", addMoreTransactionsFromAccountSetup);
document.getElementById("asTxSaveIncomeBtn")?.addEventListener("click", () => void accountSetupSaveIncomeClick());
document.getElementById("asTxCancelIncomeBtn")?.addEventListener("pointerdown", accountSetupCancelIncomeClick, { capture: true });
document.getElementById("asTxCancelIncomeBtn")?.addEventListener("click", () => accountSetupCancelIncomeClick());
document.getElementById("asTxHubAddIncomeBtn")?.addEventListener("click", () => accountSetupTxHubAddIncomeClick());
document.getElementById("asTxHubAddExpenseBtn")?.addEventListener("click", () => accountSetupTxHubAddExpenseClick());
document.getElementById("asStep3SuccessAddIncomeBtn")?.addEventListener("click", () => advanceAccountSetupWizardToIncomeFormFromSuccess());
document.getElementById("asStep3SuccessAddExpenseBtn")?.addEventListener("click", () => advanceAccountSetupWizardToExpenseForm());
document.getElementById("asStep3ContinueBtn")?.addEventListener("click", () => accountSetupCancelIncomeClick());
document.getElementById("asExpSaveBtn")?.addEventListener("click", () => void accountSetupSaveExpenseClick());
document.getElementById("asExpCancelBtn")?.addEventListener("pointerdown", accountSetupCancelExpenseClick, { capture: true });
document.getElementById("asExpCancelBtn")?.addEventListener("click", () => accountSetupCancelExpenseClick());
try {
  const p4 = document.getElementById("accountSetupWizardPanel4");
  if (p4) {
    const buttons = [...p4.querySelectorAll("[data-as-survey-opt]")];
    const otherWrap = document.getElementById("accountSetupSurveyOtherWrap");
    const otherInput = document.getElementById("accountSetupSurveyOther");
    const syncOtherWrap = () => {
      const otherBtn = buttons.find((b) => String(b.getAttribute("data-as-survey-opt")) === "other");
      const on = !!(otherBtn && otherBtn.classList.contains("is-active"));
      if (otherWrap) otherWrap.hidden = !on;
      if (!on && otherInput) otherInput.value = "";
    };
    for (const b of buttons) {
      b.addEventListener("click", () => {
        b.classList.toggle("is-active");
        b.setAttribute("aria-pressed", b.classList.contains("is-active") ? "true" : "false");
        syncOtherWrap();
        persistAccountSetupSurveySelection();
        if (String(b.getAttribute("data-as-survey-opt")) === "other" && b.classList.contains("is-active") && otherInput) {
          otherInput.focus();
        }
      });
    }
    otherInput?.addEventListener("input", () => persistAccountSetupSurveySelection());
  }
} catch (_) {}
function handleAccountSetupBack(e) {
  // pointerdown and click both reach this handler. One gesture should move one step.
  const now = Date.now();
  if (now - (handleAccountSetupBack._at || 0) < 400) return;
  handleAccountSetupBack._at = now;
  // Avoid preventDefault here: on some browsers it can cancel the subsequent click,
  // making the Back button feel unresponsive.
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  const s = getAccountSetupWizardStep();
  if (s <= 0) return;
  if ((accountSetupResumeMode || accountSetupVerifiedNoFamily) && s <= 1) return;
  setCallout(signupCalloutEl, "", "");
  if (s === 2 && getAccountSetupStep3Phase() === "form") {
    // From the transaction form (pre-save), Back should return to the Step 3 intro hub.
    if (!isAccountSetupStep3AfterSave()) {
      try {
        const rawDraft = readAccountSetupDraftRaw() || {};
        persistAccountSetupDraftObject({
            ...rawDraft,
            wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
            wizardStep: 2,
            step3Phase: "intro",
            expensePhase: "intro",
          });

      } catch (_) {}
      setAccountSetupStep3Phase("intro");
      try {
        document.getElementById("asTxHubAddIncomeBtn")?.focus();
      } catch (_) {}
      return;
    }

    // If Back is ever visible in the post-save state, return to the account step.
    lockAccountSetupWizardStepTransition();
    setAccountSetupWizardStep(1, { skipPersist: true });
    try {
      const rawDraft = readAccountSetupDraftRaw() || {};
      persistAccountSetupDraftObject({
          ...rawDraft,
          wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
          wizardStep: 1,
          step3Phase: "form",
          expensePhase: "intro",
        });

    } catch (_) {}
    focusAccountSetupAccountNameInput();
    return;
  }
  if (s === 3 && getAccountSetupExpensePhase() === "form") {
    // From the expense form, Back should return to the Step 3 confirmation view.
    lockAccountSetupWizardStepTransition();
    setAccountSetupWizardStep(2, { skipPersist: true });
    setAccountSetupStep3Phase("form");
    setAccountSetupStep3AfterSave(true);
    setAccountSetupExpensePhase("intro");
    try {
      const rawDraft = readAccountSetupDraftRaw() || {};
      persistAccountSetupDraftObject({
          ...rawDraft,
          wizardFlowVersion: ACCOUNT_SETUP_WIZARD_FLOW_VERSION,
          wizardStep: 2,
          step3Phase: "form",
          expensePhase: "intro",
        });

    } catch (_) {}
    return;
  }
  if (s === 4) {
    persistAccountSetupSurveySelection();
    const raw = readAccountSetupDraftRaw() || {};
    const wantExpenseForm = String(raw.expensePhase || "") === "form";
    // If the user never opened the expense form, going "back" from the survey should
    // return to the transactions hub (step 2). Step 3 has no intro UI, so showing it
    // in "intro" mode would appear blank.
    if (wantExpenseForm) {
      setAccountSetupWizardStep(3, { skipPersist: true });
      setAccountSetupExpensePhase("form");
      document.getElementById("asExpTxAmount")?.focus();
    } else {
      setAccountSetupWizardStep(2, { skipPersist: true });
      setAccountSetupStep3Phase("intro");
      document.getElementById("asTxHubAddIncomeBtn")?.focus();
    }
    return;
  }
  setAccountSetupWizardStep(s - 1);
  const ns = s - 1;
  if (ns === 0) document.getElementById("firstName")?.focus();
  else if (ns === 1) document.getElementById("accountName")?.focus();
  else if (ns === 2) {
    const raw = readAccountSetupDraftRaw() || {};
    if (String(raw.step3Phase || "") === "form") document.getElementById("asTxAmount")?.focus();
    else document.getElementById("asTxHubAddIncomeBtn")?.focus();
  } else if (ns === 3) {
    const raw = readAccountSetupDraftRaw() || {};
    if (String(raw.expensePhase || "") === "form") document.getElementById("asExpTxAmount")?.focus();
    else document.getElementById("asTxHubAddExpenseBtn")?.focus();
  }
}

if (accountSetupBackBtn) {
  // Use pointerdown so it still works even if a later click is swallowed.
  accountSetupBackBtn.addEventListener("pointerdown", handleAccountSetupBack, { capture: true });
  accountSetupBackBtn.addEventListener("click", handleAccountSetupBack);
}

/**
 * Quick-pick category chips for the onboarding transaction forms.
 *
 * Most users entering their first 2–3 recurring items pick from a tiny set of
 * categories (paycheck, mortgage, credit card, utility, etc.). The chips skip
 * the category combobox search entirely: clicking a chip sets the hidden
 * category id, mirrors the label into the visible search box, and dispatches
 * the "change" event so recurrence defaults still fire. Do not move focus:
 * returning to Amount reopens the iOS numeric keyboard and jumps the scroll.
 */
const ACCOUNT_SETUP_INCOME_CHIPS = [
  { label: "Paycheck", value: "Paycheck" },
  { label: "Transfer in", value: "Transfer In" },
  { label: "Other income", value: "Other Income" },
];
const ACCOUNT_SETUP_EXPENSE_CHIPS = [
  { label: "Mortgage / Rent", value: "Mortgage/Rent" },
  { label: "Credit Card", value: "Credit Card Payment" },
  { label: "Utility", value: "Utility" },
  { label: "Insurance", value: "Insurance" },
  { label: "Subscription", value: "Subscription" },
];

function applyAccountSetupChipSelection(prefix, value) {
  const hidden = document.getElementById(prefix + "Category");
  const search = document.getElementById(prefix + "CategorySearch");
  if (hidden) {
    hidden.value = value || "";
    delete hidden.dataset.asCategoryKindForCustom;
    hidden.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (search) {
    search.value = value || "";
    // Briefly highlight the input so users see what was filled in.
    try {
      search.classList.add("category-search__input--prefilled");
      window.setTimeout(() => search.classList.remove("category-search__input--prefilled"), 600);
    } catch (_) {}
  }
}

function renderAccountSetupCategoryChips(prefix, kind) {
  const containerId = prefix === "asTx" ? "asTxQuickChips" : "asExpTxQuickChips";
  const container = document.getElementById(containerId);
  if (!container) return;
  const chips = String(kind).toLowerCase() === "income" ? ACCOUNT_SETUP_INCOME_CHIPS : ACCOUNT_SETUP_EXPENSE_CHIPS;
  // If chips already rendered for this kind, just update active state.
  if (container.dataset.kind === kind) {
    const cur = (document.getElementById(prefix + "Category")?.value || "").trim();
    for (const btn of container.querySelectorAll(".as-quick-chip")) {
      btn.classList.toggle("is-active", btn.getAttribute("data-chip-value") === cur);
    }
    return;
  }
  container.dataset.kind = kind;
  container.innerHTML = "";
  const cur = (document.getElementById(prefix + "Category")?.value || "").trim();
  for (const chip of chips) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "as-quick-chip";
    btn.textContent = chip.label;
    btn.setAttribute("data-chip-value", chip.value);
    if (chip.value === cur) btn.classList.add("is-active");
    btn.addEventListener("click", () => {
      for (const other of container.querySelectorAll(".as-quick-chip")) other.classList.remove("is-active");
      btn.classList.add("is-active");
      applyAccountSetupChipSelection(prefix, chip.value);
    });
    container.appendChild(btn);
  }
}

function syncAccountSetupCategorySelectionForKind(hiddenId) {
  const hidden = document.getElementById(hiddenId);
  if (!hidden) return;
  const current = String(hidden.value || "").trim();
  if (!current) return;
  const kind = getAccountSetupCategoryKindForHiddenId(hiddenId);
  if (accountSetupStoredCategoryMatchesKind(hidden, kind)) return;
  clearAccountSetupCategoryCombobox(hiddenId);
}

function accountSetupVariableHintForKind(kind) {
  return String(kind || "").trim().toLowerCase() === "income"
    ? "Useful if your paycheck or income isn’t always the same."
    : "Useful for credit cards, utilities, and other changing bills.";
}

function syncAccountSetupVariableHint(prefix, kind) {
  const text = accountSetupVariableHintForKind(kind);
  const hint = document.getElementById(`${prefix}VariableHint`);
  if (hint) hint.textContent = text;
  const label = document.querySelector(`label[for="${prefix}Variable"]`);
  if (label) label.title = text;
}

function initAccountSetupQuickChips() {
  if (!isAccountSetupPath() || !document.getElementById("accountSetupWizard")) return;
  // Panel 2 chips follow the visible Type radio.
  let asTxKindSticky = /** @type {string|null} */ (null);
  const update2 = () => {
    const checked = document.querySelector('input[name="asTxKind"]:checked');
    const kind = checked ? String(checked.value) : "expense";
    if (asTxKindSticky != null && kind && asTxKindSticky !== kind) {
      const amountEl = document.getElementById("asTxAmount");
      if (amountEl) amountEl.value = "";
      const notesEl = document.getElementById("asTxNotes");
      if (notesEl) notesEl.value = "";
      clearAccountSetupCategoryCombobox("asTxCategory");
      const recSel = document.getElementById("asTxRecurrence");
      if (recSel) recSel.value = "";
      clearAccountSetupFrequencyError("asTx");
      const endsModeEl = document.getElementById("asTxEndsMode");
      if (endsModeEl) endsModeEl.value = "never";
      const secondDayEl = document.getElementById("asTxSecondDayOfMonth");
      if (secondDayEl) {
        secondDayEl.value = "";
        delete secondDayEl.dataset.userPicked;
      }
      const endCountEl = document.getElementById("asTxEndCount");
      if (endCountEl) endCountEl.value = "";
      const endDateEl = document.getElementById("asTxEndDate");
      if (endDateEl) endDateEl.value = "";
      const varEl = document.getElementById("asTxVariable");
      if (varEl) varEl.checked = false;
      const bgEl = document.getElementById("asTxBgColor");
      if (bgEl) bgEl.value = "";
      const swatches = document.getElementById("asTxColorSwatches");
      if (swatches) for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
      syncAccountSetupScheduleUi("asTx");
    }
    asTxKindSticky = kind;
    syncAccountSetupVariableHint("asTx", kind);
    syncAccountSetupCategorySelectionForKind("asTxCategory");
    renderAccountSetupCategoryChips("asTx", kind);
    const list = document.getElementById("asTxCategoryList");
    const input = document.getElementById("asTxCategorySearch");
    if (list && input && input.getAttribute("aria-expanded") === "true") {
      list.hidden = false;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  };
  for (const r of document.querySelectorAll('input[name="asTxKind"]')) {
    r.addEventListener("change", update2);
  }
  update2();

  // Panel 3 is expense-only by visible affordance, but we still mirror the radio.
  const update3 = () => {
    const checked = document.querySelector('input[name="asExpTxKind"]:checked');
    const kind = checked ? checked.value : "expense";
    syncAccountSetupVariableHint("asExp", kind);
    syncAccountSetupScheduleUi("asExp");
    syncAccountSetupCategorySelectionForKind("asExpTxCategory");
    renderAccountSetupCategoryChips("asExpTx", kind);
    const list = document.getElementById("asExpTxCategoryList");
    const input = document.getElementById("asExpTxCategorySearch");
    if (list && input && input.getAttribute("aria-expanded") === "true") {
      list.hidden = false;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  };
  for (const r of document.querySelectorAll('input[name="asExpTxKind"]')) {
    r.addEventListener("change", update3);
  }
  update3();
}

/**
 * Counts the income/expense items in the draft and renders a compact "✓ N
 * income, ✓ N expense(s)" summary list on the success state of each panel.
 * Pure derived UI — never persists state.
 */
function renderAccountSetupSuccessSummary(listId) {
  const list = document.getElementById(listId);
  if (!list) return;
  let draft = null;
  try { draft = readAccountSetupDraftRaw() || {}; } catch (_) { draft = {}; }
  const txs = Array.isArray(draft.transactions) ? draft.transactions : [];
  let incomeCount = 0;
  let expenseCount = 0;
  for (const t of txs) {
    const kind = String((t && t.kind) || "").toLowerCase();
    if (kind === "income") incomeCount += 1;
    else if (kind === "expense") expenseCount += 1;
  }
  list.innerHTML = "";
  const items = [];
  if (incomeCount === 1) items.push("Income added");
  else if (incomeCount > 1) items.push(`${incomeCount} income sources`);
  if (expenseCount === 1) items.push("Recurring bill added");
  else if (expenseCount > 1) items.push(`${expenseCount} recurring bills`);
  if (items.length === 0) {
    const li = document.createElement("li");
    li.className = "account-setup-success-summary__empty";
    li.textContent = "Add your first item to see your forecast start to take shape.";
    list.appendChild(li);
    return;
  }
  for (const text of items) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="account-setup-success-summary__check" aria-hidden="true">✓</span><span>${text}</span>`;
    list.appendChild(li);
  }
}

function initAccountSetupTransactionUi() {
  if (!isAccountSetupPath()) return;
  if (document.getElementById("accountSetupWizard")) {
    const swatches = document.getElementById("asTxColorSwatches");
    const bgEl = document.getElementById("asTxBgColor");
    const clearBtn = document.getElementById("asTxColorClear");
    if (swatches) {
      for (const btn of swatches.querySelectorAll("button.cat-swatch")) {
        const bg = String(btn.getAttribute("data-bg") || "").trim();
        if (bg) btn.style.background = bg;
        btn.addEventListener("click", () => {
          if (bgEl) bgEl.value = bg;
          for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
          btn.classList.add("is-active");
        });
      }
    }
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        if (bgEl) bgEl.value = "";
        if (swatches) for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
      });
    }

    function bindScheduleUi(prefix) {
      const fields = getAccountSetupScheduleFields(prefix);
      if (fields.secondDayEl) populateAccountSetupSecondDayOptions(fields.secondDayEl);
      for (const el of [fields.recurrenceEl, fields.dateEl, fields.secondDayEl, fields.endsModeEl]) {
        el?.addEventListener("change", () => syncAccountSetupScheduleUi(prefix));
      }
      fields.endDateEl?.addEventListener("input", () => syncAccountSetupScheduleUi(prefix));
      fields.endCountEl?.addEventListener("input", () => syncAccountSetupScheduleUi(prefix));
      fields.secondMonthlyDateEl?.addEventListener("change", () => {
        if (!fields.secondDayEl) return;
        const n = accountSetupSecondDayFromIso(fields.secondMonthlyDateEl.value);
        fields.secondDayEl.value = n == null ? "" : String(n);
        fields.secondDayEl.dataset.userPicked = "1";
        fields.secondMonthlyDateEl.dataset.touched = "1";
        syncAccountSetupScheduleUi(prefix);
      });
      syncAccountSetupScheduleUi(prefix);
    }

    bindScheduleUi("asTx");
    bindScheduleUi("asExp");
    initAccountSetupCategoryCombobox("asTxCategory", "asTxCategorySearch", "asTxCategoryList");
    initAccountSetupCategoryCombobox("asExpTxCategory", "asExpTxCategorySearch", "asExpTxCategoryList");
    initAccountSetupQuickChips();
    const expSwatches = document.getElementById("asExpTxColorSwatches");
    const expBgEl = document.getElementById("asExpTxBgColor");
    const expClearBtn = document.getElementById("asExpTxColorClear");
    if (expSwatches) {
      for (const btn of expSwatches.querySelectorAll("button.cat-swatch")) {
        const bg = String(btn.getAttribute("data-bg") || "").trim();
        if (bg) btn.style.background = bg;
        btn.addEventListener("click", () => {
          if (expBgEl) expBgEl.value = bg;
          for (const b of expSwatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
          btn.classList.add("is-active");
        });
      }
    }
    if (expClearBtn) {
      expClearBtn.addEventListener("click", () => {
        if (expBgEl) expBgEl.value = "";
        if (expSwatches) for (const b of expSwatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
      });
    }
    setAccountSetupWizardStep(getAccountSetupWizardStep(), { skipPersist: true });
    return;
  }
  const swatches = document.getElementById("asTxColorSwatches");
  const bgEl = document.getElementById("asTxBgColor");
  const clearBtn = document.getElementById("asTxColorClear");
  if (swatches) {
    for (const btn of swatches.querySelectorAll("button.cat-swatch")) {
      const bg = String(btn.getAttribute("data-bg") || "").trim();
      if (bg) btn.style.background = bg;
      btn.addEventListener("click", () => {
        if (bgEl) bgEl.value = bg;
        for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
        btn.classList.add("is-active");
      });
    }
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      if (bgEl) bgEl.value = "";
      if (swatches) for (const b of swatches.querySelectorAll("button.cat-swatch")) b.classList.remove("is-active");
    });
  }
  setAccountSetupStep(getAccountSetupStep());
}

try {
  initAccountSetupCardAccordion();
} catch (_) {}

