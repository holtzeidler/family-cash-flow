/**
 * Customer-facing error copy must not leak infrastructure or vendor detail
 * (Render, Neon, API_BASE, CORS, raw Stripe errors, 5xx status text), and must
 * keep 4xx validation messages users need.
 */
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const read = (p) => fs.readFileSync(path.join(__dirname, p), "utf8");
const appSrc = read("app.js");
const loginSrc = read("login.js");
const signupSrc = read("signup/signup.js");
const checkoutSrc = read("checkout/index.html");
const contactSrc = read("contactus/contactus.js");

function extractFunction(src, name, prefix) {
  const marker = (prefix || "") + "function " + name + "(";
  const start = src.indexOf(marker);
  assert.ok(start !== -1, "missing function " + name);
  const open = src.indexOf("{", src.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  assert.fail("unclosed function " + name);
}

function extractConst(src, name) {
  const start = src.indexOf("const " + name + " =");
  assert.ok(start !== -1, "missing const " + name);
  const end = src.indexOf(";\n", start);
  return src.slice(start, end + 1);
}

const LEAK = /render|neon|api_base|cors|samesite|staging api|stripe\.error|apiconnectionerror|upstream|\/api\/|\(\s*5\d\d\s*\)|traceback|sqlalchemy|psycopg|internal server error/i;

// ---- app.js: friendlyUserFacingError / toast / apiForm -------------------------------------
const appCtx = { console: { warn() {} } };
vm.createContext(appCtx);
vm.runInContext(
  [
    extractFunction(appSrc, "isTransientNetworkError"),
    extractFunction(appSrc, "friendlyNetworkErrorMessage"),
    extractFunction(appSrc, "friendlyServerErrorMessage"),
    extractConst(appSrc, "TECHNICAL_ERROR_PATTERN"),
    extractFunction(appSrc, "looksLikeTechnicalErrorText"),
    extractFunction(appSrc, "formatApiDetail"),
    extractFunction(appSrc, "friendlyUserFacingError"),
  ].join("\n"),
  appCtx
);
const friendly = (m) => vm.runInContext("friendlyUserFacingError", appCtx)(m);
const serverMsg = vm.runInContext("friendlyServerErrorMessage()", appCtx);
const networkMsg = vm.runInContext("friendlyNetworkErrorMessage()", appCtx);

assert.ok(!LEAK.test(serverMsg), "server error copy is clean");
assert.ok(!LEAK.test(networkMsg), "network error copy is clean");

const mustHide = [
  "stripe.error.APIConnectionError: internal upstream detail",
  "Server error (500). This may happen while Render/Neon are waking up.",
  "Request failed (502)",
  "Internal Server Error",
  "psycopg2.OperationalError: could not connect to server",
  "Frontend build is missing API_BASE",
  "Render env CORS_ORIGINS must include exactly: https://x",
  "No such price: 'price_123'",
  "GET /api/auth/me returned 500",
];
for (const raw of mustHide) {
  const out = friendly(raw);
  assert.ok(out && !LEAK.test(out), "must hide: " + raw + " -> " + out);
}

const mustKeep = [
  "Invalid email or password.",
  "Subscribe to update your Cash Forecast.",
  "Amount must be greater than zero.",
  "Your card was declined.",
  "Request failed (404)",
  "category: Field required",
];
for (const raw of mustKeep) {
  assert.strictEqual(friendly(raw), raw, "must keep: " + raw);
}
assert.strictEqual(friendly(""), "");

async function runApiForm(status, body) {
  const warnings = [];
  const ctx = {
    console: { warn: (...a) => warnings.push(a.join(" ")) },
    window: { location: { href: "" } },
    FormData: class {},
    fetch: async () => ({
      ok: status < 400,
      status,
      json: async () => body,
    }),
    apiBaseUrl: () => "https://api.example.test",
    apiBearerAuthHeaders: () => ({}),
    billingSameSiteHeaders: () => ({}),
    throwIfBillingWriteLocked: () => {},
    clearStoredApiAccessToken: () => {},
    apiDetailCode: () => "",
    handleBillingNotEntitledResponse: async () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(
    [
      extractFunction(appSrc, "isTransientNetworkError"),
      extractFunction(appSrc, "friendlyNetworkErrorMessage"),
      extractFunction(appSrc, "friendlyServerErrorMessage"),
      extractConst(appSrc, "TECHNICAL_ERROR_PATTERN"),
      extractFunction(appSrc, "looksLikeTechnicalErrorText"),
      extractFunction(appSrc, "formatApiDetail"),
      extractFunction(appSrc, "friendlyUserFacingError"),
      extractFunction(appSrc, "apiForm", "async "),
    ].join("\n"),
    ctx
  );
  try {
    await vm.runInContext("apiForm('/switch-billing-interval', new FormData())", ctx);
    return { message: null, warnings };
  } catch (err) {
    return { message: err.message, warnings };
  }
}

async function main() {
  const five = await runApiForm(500, { detail: "stripe.error.APIConnectionError: internal upstream detail" });
  assert.strictEqual(five.message, serverMsg, "apiForm 5xx shows plain copy");
  assert.ok(five.warnings.join(" ").includes("500"), "apiForm keeps technical detail in the console");

  const fiveNoBody = await runApiForm(503, {});
  assert.strictEqual(fiveNoBody.message, serverMsg, "apiForm 503 without a body shows plain copy");

  const fourTechnical = await runApiForm(400, { detail: "stripe.error.InvalidRequestError: No such price" });
  assert.ok(!LEAK.test(fourTechnical.message), "apiForm hides raw vendor text on 4xx");

  const fourValidation = await runApiForm(400, { detail: "Choose a different billing interval." });
  assert.strictEqual(fourValidation.message, "Choose a different billing interval.", "apiForm keeps 4xx messages");

  // ---- app.js wiring: toast, checkout, portal, site-misconfigured -----------------------------
  const toast = extractFunction(appSrc, "showBwToast");
  assert.ok(toast.includes("friendlyUserFacingError("), "showBwToast sanitizes message text");

  const checkoutMsg = extractFunction(appSrc, "checkoutSessionErrorMessage");
  assert.ok(/>=\s*500/.test(checkoutMsg), "checkout 5xx uses plain copy");
  assert.ok(!/Checkout failed \(/.test(appSrc), "checkout status code is not shown to users");
  assert.ok(!/Portal failed \(/.test(appSrc), "portal status code is not shown to users");
  assert.ok(!appSrc.includes("GitHub Pages build is missing API_BASE"), "setup instructions are not shown to users");
  assert.ok(!appSrc.includes('"API not configured"'), "pill does not mention API configuration");

  // ---- login.js ---------------------------------------------------------------------------------
  const loginCtx = {
    console: { warn() {} },
    logNetworkHintForDevs() {},
    friendlyNetworkMessage: () => "net",
  };
  vm.createContext(loginCtx);
  vm.runInContext(
    [
      extractConst(loginSrc, "SERVER_ERROR_MESSAGE"),
      extractConst(loginSrc, "SESSION_NOT_READY_MESSAGE"),
      extractFunction(loginSrc, "messageFromFailure"),
    ].join("\n"),
    loginCtx
  );
  const loginMsg = vm.runInContext("messageFromFailure", loginCtx);
  for (const status of [500, 502, 503]) {
    const out = loginMsg({ status, data: { detail: "boom" } }, "Login failed");
    assert.ok(!LEAK.test(out), "login " + status + " copy is clean: " + out);
    assert.ok(out.includes("support@balancewhiz.com"), "login 5xx copy gives a next step");
  }
  assert.strictEqual(loginMsg({ status: 401, data: null }, "x"), "Invalid email or password.");
  assert.strictEqual(loginMsg({ status: 400, data: { detail: "Check your email." } }, "x"), "Check your email.");
  assert.ok(!LEAK.test(vm.runInContext("SESSION_NOT_READY_MESSAGE", loginCtx)), "session copy is clean");
  assert.ok(!loginSrc.includes("fetchServerPublicConfig"), "login no longer appends server config JSON");
  assert.ok(!loginSrc.includes("/api/debug/public-config"), "login does not call the debug endpoint");
  assert.ok(!loginSrc.includes("SameSite=None"), "login does not show cookie setup advice");

  // ---- signup.js ---------------------------------------------------------------------------------
  assert.ok(!/Server error \(/.test(signupSrc), "signup does not show status codes");

  // ---- checkout page -----------------------------------------------------------------------------
  assert.ok(!checkoutSrc.includes("staging API may be waking up"), "checkout does not mention the staging API");
  assert.ok(!checkoutSrc.includes("missing API_BASE on this site build"), "checkout does not mention API_BASE");
  assert.ok(!checkoutSrc.includes("Stripe keys or public URL"), "checkout does not mention server configuration");
  assert.ok(!/Checkout failed \(/.test(checkoutSrc), "checkout does not show status codes");
  const checkoutCtx = { console: { warn() {} } };
  vm.createContext(checkoutCtx);
  const grab = (re, label) => {
    const m = checkoutSrc.match(re);
    assert.ok(m, "checkout: missing " + label);
    return m[0];
  };
  vm.runInContext(
    [
      grab(/var CHECKOUT_GENERIC_MESSAGE =[\s\S]*?;\n/, "generic message"),
      grab(/var CHECKOUT_CONNECTION_MESSAGE =[\s\S]*?;\n/, "connection message"),
      grab(/var TECHNICAL_ERROR_RE =[\s\S]*?;\n/, "technical pattern"),
      grab(/var NETWORK_ERROR_RE =[\s\S]*?;\n/, "network pattern"),
      extractFunction(checkoutSrc, "checkoutUserMessage"),
    ].join("\n"),
    checkoutCtx
  );
  const checkoutUser = vm.runInContext("checkoutUserMessage", checkoutCtx);
  for (const raw of [
    "stripe.error.APIConnectionError: internal upstream detail",
    "Checkout failed (500).",
    "Billing isn’t fully configured on the server yet (Stripe keys or public URL).",
    "",
  ]) {
    assert.ok(!LEAK.test(checkoutUser(raw)), "checkout hides: " + raw);
  }
  assert.ok(!LEAK.test(checkoutUser("Failed to fetch")), "checkout network copy is clean");
  assert.strictEqual(checkoutUser("Failed to fetch"), vm.runInContext("CHECKOUT_CONNECTION_MESSAGE", checkoutCtx));
  assert.strictEqual(
    checkoutUser("Your card was declined."),
    "Your card was declined.",
    "checkout keeps card messages"
  );

  // ---- contact page ------------------------------------------------------------------------------
  assert.ok(
    !/Render|CORS|RESEND|SMTP|family-cash-flow-api/.test(contactSrc.replace(/\/\/.*$/gm, "")),
    "contact page shows no hosting or mail-provider setup advice"
  );
  assert.ok(!contactSrc.includes("Admin diagnostics"), "contact page does not send customers to admin diagnostics");
}

main()
  .then(() => console.log("user-facing-errors tests passed"))
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });
