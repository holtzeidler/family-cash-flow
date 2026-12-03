var fs = require("fs");
var path = require("path");
var assert = require("assert");

var signup = fs.readFileSync(path.join(__dirname, "signup.js"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8");
var html = fs.readFileSync(path.join(__dirname, "..", "account-setup", "index.html"), "utf8");
var accountSetupCategory = fs.readFileSync(path.join(__dirname, "account-setup-category.js"), "utf8");
eval(accountSetupCategory);

function topLevelFunction(src, name) {
  var start = src.indexOf("\nasync function " + name + "(");
  if (start < 0) start = src.indexOf("\nfunction " + name + "(");
  if (start < 0) throw new Error("missing " + name);
  return src.slice(start, src.indexOf("\n}\n", start) + 3);
}
function topLevelConst(src, name) {
  var start = src.indexOf("\nconst " + name + " =");
  if (start < 0) throw new Error("missing " + name);
  return src.slice(start, src.indexOf("\n};\n", start) + 4);
}
function sourceBetween(src, from, to) {
  var start = src.indexOf(from);
  var end = src.indexOf(to, start);
  if (start < 0 || end < 0) throw new Error("missing " + from);
  return "\n" + src.slice(start, end);
}

var DETAIL_409 = "This entry changed after it was first submitted. Please review it and submit again.";

/* A small server with the same create-key rules as the real endpoints. */
function makeServer(opts) {
  opts = opts || {};
  var server = {
    accounts: (opts.accounts || []).map(function (a) { return Object.assign({}, a); }),
    transactions: (opts.transactions || []).map(function (a) { return Object.assign({}, a); }),
    expected: (opts.expected || []).map(function (a) { return Object.assign({}, a); }),
    posts: [],
    nextId: 1000,
    failFromPost: opts.failFromPost == null ? Infinity : opts.failFromPost,
    loseResponseOnPost: opts.loseResponseOnPost == null ? -1 : opts.loseResponseOnPost,
    readsFail: !!opts.readsFail,
  };
  function sameTx(row, b) {
    return row.date === b.date && row.kind === b.kind && Number(row.amount) === Number(b.amount) && row.description === b.description;
  }
  function sameExpected(row, b) {
    return row.start_date === b.start_date && row.kind === b.kind && Number(row.amount) === Number(b.amount) && row.description === b.description;
  }
  function sameAccount(row, b) {
    return row.name === b.name && Number(row.starting_balance) === Number(b.starting_balance);
  }
  server.handle = function (p, method, body) {
    if (method === "GET") {
      if (server.readsFail) return { ok: false, status: 503, data: null };
      if (/\/categories$/.test(p)) return { ok: true, status: 200, data: [{ id: 1, name: "Paycheck", group_id: 1, group_name: "Income" }, { id: 2, name: "Mortgage/Rent", group_id: 2, group_name: "Housing" }] };
      if (/\/accounts$/.test(p)) return { ok: true, status: 200, data: server.accounts.slice() };
      if (/\/expected-transactions$/.test(p)) return { ok: true, status: 200, data: server.expected.slice() };
      if (/\/transactions\?/.test(p)) return { ok: true, status: 200, data: { items: server.transactions.slice() } };
      return { ok: false, status: 404, data: null };
    }
    var table = /\/accounts$/.test(p) ? server.accounts : /\/expected-transactions$/.test(p) ? server.expected : /\/transactions$/.test(p) ? server.transactions : null;
    if (!table) return { ok: false, status: 404, data: null };
    var same = table === server.accounts ? sameAccount : table === server.expected ? sameExpected : sameTx;
    var index = server.posts.length;
    server.posts.push({ path: p, body: body });
    if (index >= server.failFromPost) return { ok: false, status: 0, networkError: "Network error", data: null };
    var existing = body.client_request_id ? table.find(function (r) { return r.client_request_id === body.client_request_id; }) : null;
    var row;
    if (existing) {
      if (!same(existing, body)) return { ok: false, status: 409, data: { detail: DETAIL_409 } };
      row = existing;
    } else {
      row = Object.assign({ id: server.nextId++ }, body);
      table.push(row);
    }
    if (index === server.loseResponseOnPost) return { ok: false, status: 0, networkError: "Network error", data: null };
    return { ok: true, status: 200, data: row };
  };
  return server;
}

/* The real signup.js save code, with an in-memory draft store. */
var signupCode = [
  "formatApiDetail",
  "accountSetupDraftRequestId",
  "isReplayAlreadySavedResponse",
  "ensureAccountSetupDraftRequestIds",
  "maybeCreateFirstAccountFromDraft",
  "onboardingCategoryLookupKey",
  "signupCategoryIdByKey",
  "ensureOnboardingCategoryId",
  "maybeCreateFirstTransactionFromDraft",
].map(function (n) { return topLevelFunction(signup, n); }).join("\n") +
  "\nconst ACCOUNT_SETUP_REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{16,64}$/;" +
  topLevelConst(signup, "ONBOARDING_CATEGORY_ALIAS_KEYS") +
  sourceBetween(signup, "const createRequestIds = new Map();", "/** FastAPI may return");

function makeSignup(server, store) {
  var make = new Function(
    "request",
    "requestWithRetry",
    "ensureFamilyIdForSignupDraft",
    "accountSetupEffectiveTxDate",
    "onboardingCategoryGroupIdForKind",
    "readAccountSetupDraftRaw",
    "persistAccountSetupDraftObject",
    signupCode +
      "\nreturn { ensure: ensureAccountSetupDraftRequestIds, account: maybeCreateFirstAccountFromDraft, txs: maybeCreateFirstTransactionFromDraft };"
  );
  var viaServer = async function (p, m, b) { return server.handle(p, m, b); };
  return make(
    viaServer,
    viaServer,
    async function () { return { ok: true, familyId: 1 }; },
    function (d) { return d; },
    onboardingCategoryGroupIdForKind,
    function () { return store.draft ? JSON.parse(JSON.stringify(store.draft)) : null; },
    function (o) { store.draft = JSON.parse(JSON.stringify(o)); }
  );
}

/* Normalised draft, as readAccountSetupDraft returns it. */
function readDraft(store) {
  var d = store.draft;
  return {
    account: d.account,
    transactions: (d.transactions || []).map(function (t) { return Object.assign({}, t); }),
  };
}

/* Finish the way doSignup does: keys first, then account, then items. */
async function runFinish(server, store) {
  var s = makeSignup(server, store);
  s.ensure();
  var draft = readDraft(store);
  var acct = await s.account(draft, 1);
  var txResult = await s.txs(draft, acct.accountId, 1);
  if (acct.ok && txResult.ok) store.draft = null;
  else if (txResult && Array.isArray(txResult.unsaved)) store.draft.transactions = txResult.unsaved;
  return { acct: acct, tx: txResult };
}

/* The real app.js recovery code. */
var recoveryCode = [
  "onboardingCategoryLookupKey",
  "onboardingDraftRequestId",
  "isDraftReplayAlreadySavedError",
  "onboardingDraftIsRecent",
  "onboardingRecoveryIsAllowedForDraft",
  "onboardingRecoveryDecision",
  "onboardingServerDataIsForeign",
  "onboardingDraftTxFingerprint",
  "loadOnboardingRecoveryServerState",
  "createDraftItemWithRequestId",
  "resolveRecoveryAccountIdFromDraft",
  "tryRecoverAccountSetupDraft",
].map(function (n) { return topLevelFunction(app, n); }).join("\n") +
  topLevelConst(app, "ONBOARDING_CATEGORY_ALIAS_KEYS") +
  "\nconst BW_DRAFT_REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{16,64}$/;\nconst BW_UNMARKED_DRAFT_MAX_AGE_DAYS = 7;" +
  sourceBetween(app, "const createRequestIds = new Map();", "async function apiRequest(");

async function runRecovery(server, store, env) {
  env = env || {};
  var state = {
    activeFamilyId: 1,
    needsOnboarding: false,
    user: { email: env.email || "a@example.com" },
    accounts: [],
  };
  var cleared = false;
  async function api(p, m, b) {
    var r = server.handle(p, m, b);
    if (!r.ok) throw new Error(r.status === 409 ? r.data.detail : "HTTP " + r.status);
    return r.data;
  }
  var make = new Function(
    "state", "api", "loadCategories", "loadFamilies", "loadAccounts", "readAccountSetupDraftJsonRaw", "writeAccountSetupDraftJson",
    "clearAccountSetupDraftJsonStorage", "onboardingRecoveryPendingMarkerSet", "categoryIdForOnboardingDraftLabel",
    "openSetupItemNeedingCategory", "document", "window",
    recoveryCode + "\nreturn tryRecoverAccountSetupDraft;"
  );
  var recover = make(
    state, api, async function () {}, async function () {},
    async function () {
      var r = server.handle("/api/families/1/accounts", "GET");
      if (!r.ok) throw new Error("HTTP " + r.status);
      state.accounts = r.data;
    },
    function () { return store.draft ? JSON.stringify(store.draft) : ""; },
    function (d) { store.draft = JSON.parse(JSON.stringify(d)); },
    function () { cleared = true; store.draft = null; },
    function () { return !!env.pending; },
    async function (label) { return String(label).toLowerCase() === "paycheck" ? 1 : 2; },
    function () { return Promise.resolve(); },
    { querySelector: function () { return null; } },
    {}
  );
  var returned = await recover();
  return { returned: returned, cleared: cleared, state: state };
}

function isoDaysAgo(n) {
  var d = new Date(Date.now() - n * 86400000);
  return d.toISOString().slice(0, 10);
}

function freshDraft(extra) {
  var start = isoDaysAgo(0);
  return Object.assign(
    {
      signupEmail: "a@example.com",
      account: { name: "Checking", type: "checking", starting_balance: 2500, starting_balance_date: start },
      transactions: [
        { kind: "income", amount: 3000, category: "Paycheck", date: start, recurring: true, recurrence: "monthly" },
        { kind: "expense", amount: 1200, category: "Mortgage/Rent", date: start, recurring: true, recurrence: "monthly" },
      ],
    },
    extra || {}
  );
}

function descriptions(rows) {
  return rows.map(function (r) { return r.description + ":" + Number(r.amount); }).sort();
}

(async function () {
  /* The decision rule */
  var decide = new Function(
    topLevelFunction(app, "onboardingRecoveryDecision") + "\nreturn onboardingRecoveryDecision;"
  )();
  assert.strictEqual(decide({ pending: true, serverStateKnown: true, serverHasData: true, draftIsRecent: false }), "recover", "marked draft always recovers");
  assert.strictEqual(decide({ pending: false, serverStateKnown: true, serverHasData: true, draftIsRecent: true }), "discard", "unmarked draft over existing data is discarded");
  assert.strictEqual(decide({ pending: false, serverStateKnown: true, serverHasData: false, draftIsRecent: true }), "recover", "unmarked recent draft over an empty account recovers");
  assert.strictEqual(decide({ pending: false, serverStateKnown: true, serverHasData: false, draftIsRecent: false }), "discard", "unmarked old draft is discarded");
  assert.strictEqual(decide({ pending: true, serverStateKnown: true, serverHasData: true, serverDataIsForeign: true, draftIsRecent: true }), "discard", "marked draft over data set up elsewhere is discarded");
  assert.strictEqual(decide({ pending: true, serverStateKnown: true, serverHasData: true, serverDataIsForeign: false, draftIsRecent: true }), "recover", "marked draft over its own partial save recovers");
  assert.strictEqual(decide({ pending: true, serverStateKnown: false, serverHasData: false, draftIsRecent: true }), "keep", "unreadable server state keeps the draft");
  assert.strictEqual(decide({ pending: false, serverStateKnown: false, serverHasData: true, draftIsRecent: false }), "keep", "unreadable server state keeps an unmarked draft too");

  /* Every draft item gets a stable key, and a second pass keeps them */
  {
    var server = makeServer();
    var store = { draft: freshDraft() };
    var s = makeSignup(server, store);
    assert.strictEqual(s.ensure(), true);
    var keys = [store.draft.account.client_request_id].concat(store.draft.transactions.map(function (t) { return t.client_request_id; }));
    assert.ok(keys.every(function (k) { return /^[A-Za-z0-9_-]{16,64}$/.test(k); }), "valid keys on the account and every item");
    assert.strictEqual(new Set(keys).size, 3, "keys are distinct");
    assert.strictEqual(s.ensure(), false, "keys are not regenerated");
    assert.deepStrictEqual([store.draft.account.client_request_id].concat(store.draft.transactions.map(function (t) { return t.client_request_id; })), keys);
  }

  /* Normal finish: everything saved once, draft cleared */
  {
    var server = makeServer();
    var store = { draft: freshDraft() };
    var r = await runFinish(server, store);
    assert.ok(r.acct.ok && r.tx.ok);
    assert.strictEqual(server.accounts.length, 1);
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"]);
    assert.strictEqual(store.draft, null);
  }

  /* Interrupted completion: the second item never reached the server. Recovery adds only that one. */
  {
    var server = makeServer({ failFromPost: 2 });
    var store = { draft: freshDraft() };
    var r = await runFinish(server, store);
    assert.ok(!r.tx.ok, "finish reports the interruption");
    assert.strictEqual(server.accounts.length, 1);
    assert.deepStrictEqual(descriptions(server.expected), ["Paycheck:3000"], "first item saved before the interruption");
    assert.strictEqual(store.draft.transactions.length, 1, "only the unsaved item stays in the draft");
    server.failFromPost = Infinity;
    var rec = await runRecovery(server, store, { pending: true });
    assert.strictEqual(rec.returned, true);
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"], "nothing lost, nothing duplicated");
    assert.strictEqual(server.accounts.length, 1);
    assert.strictEqual(store.draft, null, "draft cleared after recovery");
  }

  /* Interrupted completion where the server saved the item but the page never saw the reply */
  {
    var server = makeServer({ loseResponseOnPost: 1, failFromPost: 2 });
    var store = { draft: freshDraft() };
    var r = await runFinish(server, store);
    assert.ok(!r.tx.ok);
    assert.strictEqual(server.expected.length, 1, "server saved the first item");
    assert.strictEqual(store.draft.transactions.length, 2, "page kept both items because it never saw the reply");
    server.failFromPost = Infinity;
    var rec = await runRecovery(server, store, { pending: true });
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"], "replay returns the saved item instead of adding another");
    assert.strictEqual(server.accounts.length, 1);
    assert.strictEqual(store.draft, null);
  }

  /* Closed before the account POST was answered: recovery's account create replays the same key */
  {
    var server = makeServer({ loseResponseOnPost: 0 });
    var store = { draft: freshDraft() };
    var r = await runFinish(server, store);
    assert.ok(!r.acct.ok, "account reply was lost");
    assert.strictEqual(server.accounts.length, 1);
    var rec = await runRecovery(server, store, { pending: true });
    assert.strictEqual(server.accounts.length, 1, "no second account");
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"]);
  }

  /* A saved item the customer already edited: recovery does not fail or overwrite it */
  {
    var server = makeServer({ loseResponseOnPost: 1, failFromPost: 2 });
    var store = { draft: freshDraft() };
    await runFinish(server, store);
    server.failFromPost = Infinity;
    server.expected[0].amount = 3050;
    var rec = await runRecovery(server, store, { pending: true });
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3050"], "edited amount stands, no duplicate");
    assert.strictEqual(store.draft, null, "draft clears without a confusing failure");
  }

  /* Finishing again on the same page after a partial save is safe too */
  {
    var server = makeServer({ failFromPost: 2 });
    var store = { draft: freshDraft() };
    await runFinish(server, store);
    server.failFromPost = Infinity;
    var r2 = await runFinish(server, store);
    assert.ok(r2.acct.ok && r2.tx.ok);
    assert.strictEqual(server.accounts.length, 1);
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"]);
  }

  /* Cross-device: finished on another device, then an old draft shows up. No replay, forecast data unchanged. */
  {
    var start = isoDaysAgo(0);
    var server = makeServer({
      accounts: [{ id: 7, name: "Checking", starting_balance: 2600, starting_balance_date: start, client_request_id: "device-b-account-key-0001" }],
      expected: [{ id: 50, kind: "income", amount: 3100, start_date: start, description: "Paycheck", client_request_id: "device-b-paycheck-key-0001" }],
    });
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: false });
    assert.strictEqual(rec.returned, false);
    assert.strictEqual(server.posts.length, 0, "nothing was sent");
    assert.deepStrictEqual(descriptions(server.expected), ["Paycheck:3100"], "forecast data unchanged");
    assert.strictEqual(store.draft, null, "stale draft removed");
  }

  /* Cross-device with a leftover marker on the stale device: server holds a different account, so no replay */
  {
    var start = isoDaysAgo(0);
    var server = makeServer({
      accounts: [{ id: 7, name: "Checking", starting_balance: 2600, starting_balance_date: start, client_request_id: "device-b-account-key-0001" }],
      expected: [{ id: 50, kind: "income", amount: 3100, start_date: start, description: "Paycheck", client_request_id: "device-b-paycheck-key-0001" }],
    });
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: true });
    assert.strictEqual(rec.returned, false);
    assert.strictEqual(server.posts.length, 0, "nothing was sent");
    assert.deepStrictEqual(descriptions(server.expected), ["Paycheck:3100"]);
    assert.strictEqual(store.draft, null);
  }

  /* Stale draft from before this release (no keys, no marker) over existing data */
  {
    var start = isoDaysAgo(0);
    var server = makeServer({
      accounts: [{ id: 7, name: "Checking", starting_balance: 2600, starting_balance_date: start }],
      expected: [{ id: 50, kind: "income", amount: 3100, start_date: start, description: "Paycheck" }],
    });
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: false });
    assert.strictEqual(server.posts.length, 0);
    assert.strictEqual(store.draft, null);
  }

  /* Genuinely interrupted setup with no marker (closed while the finish call was in flight):
     the account is empty on the server and the draft is recent, so it is recovered. */
  {
    var server = makeServer();
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: false });
    assert.strictEqual(rec.returned, true);
    assert.strictEqual(server.accounts.length, 1);
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"]);
    assert.strictEqual(store.draft, null);
  }

  /* An old unmarked draft is not replayed even into an empty account */
  {
    var server = makeServer();
    var store = { draft: freshDraft() };
    store.draft.account.starting_balance_date = isoDaysAgo(40);
    var rec = await runRecovery(server, store, { pending: false });
    assert.strictEqual(server.posts.length, 0);
    assert.strictEqual(store.draft, null);
  }

  /* Pre-release interrupted setup: marker set, no keys, some items already on the server */
  {
    var start = isoDaysAgo(0);
    var server = makeServer({
      accounts: [{ id: 7, name: "Checking", starting_balance: 2500, starting_balance_date: start }],
      expected: [{ id: 50, kind: "income", amount: 3000, start_date: start, description: "Paycheck" }],
    });
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: true });
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"], "saved item is matched and not duplicated, missing item is added");
    assert.strictEqual(server.accounts.length, 1);
    assert.strictEqual(store.draft, null);
  }

  /* A recovery that is itself interrupted can be retried and keeps its keys */
  {
    var start = isoDaysAgo(0);
    var server = makeServer({
      accounts: [{ id: 7, name: "Checking", starting_balance: 2500, starting_balance_date: start }],
      failFromPost: 1,
    });
    var store = { draft: freshDraft() };
    await runRecovery(server, store, { pending: true });
    assert.strictEqual(server.expected.length, 1);
    var keyed = store.draft.transactions;
    assert.ok(keyed.length >= 1 && keyed.every(function (t) { return /^[A-Za-z0-9_-]{16,64}$/.test(t.client_request_id); }), "keys stored for the retry");
    server.failFromPost = Infinity;
    await runRecovery(server, store, { pending: true });
    assert.deepStrictEqual(descriptions(server.expected), ["Mortgage/Rent:1200", "Paycheck:3000"]);
    assert.strictEqual(store.draft, null);
  }

  /* Server state cannot be read: keep the draft, send nothing */
  {
    var server = makeServer({ readsFail: true });
    var store = { draft: freshDraft() };
    var rec = await runRecovery(server, store, { pending: true });
    assert.strictEqual(rec.returned, false);
    assert.strictEqual(server.posts.length, 0);
    assert.ok(store.draft, "draft kept for the next visit");
  }

  /* A draft for a different email is dropped */
  {
    var server = makeServer();
    var store = { draft: freshDraft({ signupEmail: "someone-else@example.com" }) };
    await runRecovery(server, store, { pending: true });
    assert.strictEqual(server.posts.length, 0);
    assert.strictEqual(store.draft, null);
  }

  /* A user who has not finished setup is left alone */
  {
    var server = makeServer();
    var store = { draft: freshDraft() };
    var env = { pending: true };
    var make2 = new Function("state", "readAccountSetupDraftJsonRaw", "clearAccountSetupDraftJsonStorage", "onboardingRecoveryIsAllowedForDraft",
      topLevelFunction(app, "tryRecoverAccountSetupDraft") + "\nreturn tryRecoverAccountSetupDraft;");
    var out = await make2({ needsOnboarding: true }, function () { return JSON.stringify(store.draft); }, function () { store.draft = null; }, function () { return true; })();
    assert.strictEqual(out, false);
    assert.ok(store.draft, "draft kept while onboarding is still open");
  }

  /* No-account state: no minimum-balance warnings, an actionable prompt instead */
  {
    var familyHasNoAccounts = new Function("state", topLevelFunction(app, "familyHasNoAccounts") + "\nreturn familyHasNoAccounts;");
    assert.strictEqual(familyHasNoAccounts({ activeFamilyId: 1, accountsLoadedFid: 1, accounts: [] })(), true);
    assert.strictEqual(familyHasNoAccounts({ activeFamilyId: 1, accountsLoadedFid: 0, accounts: [] })(), false, "not before accounts have loaded");
    assert.strictEqual(familyHasNoAccounts({ activeFamilyId: 1, accountsLoadedFid: 2, accounts: [] })(), false, "not for another family's load");
    assert.strictEqual(familyHasNoAccounts({ activeFamilyId: 1, accountsLoadedFid: 1, accounts: [{ id: 1 }] })(), false);
    assert.ok(/function readStoredMinBalanceThresholdForReports\(\) \{\s*if \(familyHasNoAccounts\(\)\) return null;/.test(app), "no minimum floor without an account");
    assert.ok(/const minBalFloor = familyHasNoAccounts\(\) \? null/.test(app), "calendar days show no floor warning without an account");
    assert.ok(app.indexOf("No checking account yet") < 0, "alarming message removed");
    var banner = topLevelFunction(app, "showAddCheckingAccountPrompt");
    assert.ok(banner.indexOf("Add your checking account to see your forecast.") > 0 && banner.indexOf("Add checking account") > 0);
    assert.ok(banner.indexOf("/settings/?section=accounts") > 0, "uses the existing Settings accounts form");
  }

  /* Logging in must not mark a draft as an interrupted finish */
  var loginSrc = fs.readFileSync(path.join(__dirname, "..", "login.js"), "utf8");
  assert.ok(!/RECOVERY_PENDING_KEY, "1"/.test(loginSrc), "login.js does not set the pending marker");

  /* Copy */
  assert.ok(signup.indexOf("Your setup is saved on this device until you finish. Started on another device? Enter it again here.") > 0);
  assert.ok(signup.indexOf("Your progress is saved on this device until you finish.") > 0);

  console.log("onboarding-recovery.test.js: ok");
})().catch(function (e) {
  console.error(e);
  process.exit(1);
});
