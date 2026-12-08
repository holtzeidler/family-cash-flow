// Forecast balances come only from a complete calendar-month-daily reply. A failed, missing, malformed,
// or unexpectedly empty reply is "unavailable" (or "stale" when a current good load exists). It is never
// replaced with balances worked out in the browser. These tests run the real loader against stubbed requests.
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const appSrc = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function extractFunction(src, name) {
  const marker = "function " + name + "(";
  const at = src.indexOf(marker);
  assert.ok(at !== -1, "missing function " + name);
  const isAsync = src.slice(Math.max(0, at - 6), at) === "async ";
  const start = isAsync ? at - 6 : at;
  const open = src.indexOf("{", src.indexOf(")", at));
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    const ch = src[i];
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  assert.fail("unclosed function " + name);
}

const FUNCTIONS = [
  "strictMoneyValue",
  "monthDailyRowsTrustworthy",
  "classifyMonthDailyReply",
  "calendarMonthDailyDays",
  "normalizeIsoDate",
  "calendarMonthDailyKey",
  "rememberCalendarMonthDaily",
  "splitCalendarMonthDailyDays",
  "rememberCalendarMonthDailyPayload",
  "requestCalendarMonthDaily",
  "calendarMonthDailyRowsFor",
  "shiftMonthStr",
  "noteCalendarGoodLoad",
  "calendarGoodLoadStillCurrent",
  "noteCalendarBalancesFailed",
  "familyHasNoAccounts",
  "emptyMonthDailyMeansNoAccounts",
  "loadCalendarMonthDaily",
];

const MONTH = "2026-12";

function iso(y, m, d) {
  return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

function daysInMonth(ym) {
  const [y, m] = ym.split("-").map(Number);
  return new Date(y, m, 0).getDate();
}

/** Server-shaped rows for one month. `startIso` leaves earlier days with no forecast; `txNet(d)` is that day's net. */
function monthRows(ym, { startIso = "2000-01-01", opening = 1000, txNet = () => 0, verified = {} } = {}) {
  const out = [];
  let carry = opening;
  const [y, m] = ym.split("-").map(Number);
  for (let d = 1; d <= daysInMonth(ym); d += 1) {
    const date = iso(y, m, d);
    if (date < startIso) {
      out.push({ date, start: null, tx_net: null, end: null, verified: false, verified_amount: null, projected_end: null });
      continue;
    }
    const net = txNet(date);
    const calculated = carry + net;
    const v = verified[date];
    const end = v != null ? v : calculated;
    out.push({
      date,
      start: carry.toFixed(2),
      tx_net: net.toFixed(2),
      end: end.toFixed(2),
      verified: v != null,
      verified_amount: v != null ? v.toFixed(2) : null,
      projected_end: v != null ? calculated.toFixed(2) : null,
    });
    carry = end;
  }
  return out;
}

function shift(ym, delta) {
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function makeEnv({ accounts = [{ id: 1 }], accountsLoaded = true, loadAccountsImpl, apiImpl }) {
  const sandbox = {
    console,
    Promise,
    Map,
    Set,
    Number,
    String,
    Array,
    Error,
    Date,
    apiCalls: [],
    accountsFetches: 0,
  };
  sandbox.api = (url) => {
    sandbox.apiCalls.push(url);
    return Promise.resolve().then(() => apiImpl(url, sandbox.apiCalls.length));
  };
  const setup = `
    const state = {
      activeFamilyId: 7,
      accounts: ${JSON.stringify(accountsLoaded ? accounts : [])},
      accountsLoadedFid: ${accountsLoaded ? 7 : 0},
      monthDailyBalances: new Map(),
    };
    const calendarMonthDailyCache = new Map();
    const calendarMonthDailyInflight = new Map();
    const calendarMonthViewCache = new Map();
    const calendarMonthWarmInflight = new Map();
    const calendarMonthItemsCache = new Map();
    let cashHealthItemsCache = new Map();
    let calendarDataEpoch = 0;
    const calendarDataHealth = { items: "ok", balances: "ok" };
    const calendarGoodLoad = { items: null, balances: null };
    const calendarMonth = { value: "${MONTH}" };
    const monthInput = { value: "${MONTH}" };
    const calendarMode = { value: "both" };
    function bwCalendarTrace() {}
    function recomputeLastReconciledIso() {}
    function paintSidebarReconcileRow() {}
    function paintCalendarDataBanner() {}
    function requestCashHealthRecompute() {}
    function clearCffPeriodResultCache() {}
    async function loadAccounts() {
      sandbox.accountsFetches += 1;
      const next = await loadAccountsImpl();
      state.accounts = next;
      state.accountsLoadedFid = 7;
    }
    ${FUNCTIONS.map((name) => extractFunction(appSrc, name)).join("\n")}
    sandbox.state = state;
    sandbox.health = calendarDataHealth;
    sandbox.cache = calendarMonthDailyCache;
    sandbox.load = loadCalendarMonthDaily;
    sandbox.epoch = () => calendarDataEpoch;
    sandbox.bumpEpoch = () => { calendarDataEpoch += 1; };
  `;
  sandbox.sandbox = sandbox;
  sandbox.loadAccountsImpl = loadAccountsImpl || (async () => accounts);
  vm.runInNewContext(setup, sandbox);
  return sandbox;
}

/** A padded reply covering the previous, current, and next month, like the real server. */
function paddedReply(ym, options = {}) {
  return {
    month: ym,
    mode: "both",
    days: [...monthRows(shift(ym, -1), options), ...monthRows(ym, options), ...monthRows(shift(ym, 1), options)],
  };
}

function servePadded(options) {
  return (url) => {
    assert.ok(url.includes("calendar-month-daily"), url);
    return paddedReply(MONTH, options);
  };
}

function cachedMonthCount(env) {
  return env.cache.size;
}

async function run(name, fn) {
  try {
    await fn();
  } catch (err) {
    console.error("FAILED: " + name);
    throw err;
  }
}

(async () => {
  // Static guarantees: the approximate fallback is gone from the Forecast load path.
  await run("fallback code is gone", () => {
    assert.ok(!appSrc.includes("computeMonthDailyBalancesLegacy"), "legacy approximation removed");
    assert.ok(!appSrc.includes("fillInMonthGapsFromClient"), "client gap filling removed");
    const loader = extractFunction(appSrc, "loadCalendarMonthDaily");
    assert.ok(!loader.includes("computeCalendarVisibleDailyBalancesClient"), "loader never computes balances in the browser");
    const month = extractFunction(appSrc, "loadMonthAndCalendar");
    assert.ok(!month.includes("computeCalendarVisibleDailyBalancesClient"), "month load never computes balances in the browser");
    assert.ok(month.includes("Projected balances did not load"), "a failed balance load still fails the daily-balances step");
    assert.ok(extractFunction(appSrc, "noteCalendarBalancesFailed").includes('"stale"'), "stale treatment kept");
    assert.ok(extractFunction(appSrc, "noteCalendarBalancesFailed").includes('"unavailable"'), "unavailable treatment kept");
  });

  await run("valid reply with posted transactions", async () => {
    const env = makeEnv({
      apiImpl: servePadded({
        opening: 1000,
        txNet: (d) => (d === "2026-12-05" ? -250 : d === "2026-12-15" ? 1800 : 0),
      }),
    });
    const result = await env.load(null, {});
    assert.notStrictEqual(result, false);
    assert.strictEqual(env.health.balances, "ok");
    const dec5 = env.state.monthDailyBalances.get("2026-12-05");
    assert.strictEqual(dec5.txNet, -250, "posted transaction effect kept");
    assert.strictEqual(dec5.end, 750);
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-15").end, 2550);
    // Neighbouring months arrive from the same padded request.
    assert.ok(env.state.monthDailyBalances.has("2026-11-30"));
    assert.ok(env.state.monthDailyBalances.has("2027-01-01"));
    assert.strictEqual(env.apiCalls.length, 1, "one padded request, as before");
  });

  await run("verified checkpoints are kept exactly as the server sent them", async () => {
    const env = makeEnv({
      apiImpl: servePadded({ opening: 1000, txNet: (d) => (d === "2026-12-10" ? -100 : 0), verified: { "2026-12-10": 940 } }),
    });
    await env.load(null, {});
    assert.strictEqual(env.health.balances, "ok");
    const day = env.state.monthDailyBalances.get("2026-12-10");
    assert.strictEqual(day.verified, true);
    assert.strictEqual(day.verifiedAmount, 940);
    assert.strictEqual(day.end, 940, "the checkpoint is the day's balance");
    assert.strictEqual(day.projectedEnd, 900, "the calculated balance is shown beside it");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-11").start, 940, "later days carry from the checkpoint");
  });

  await run("quiet month and account with no transactions", async () => {
    const env = makeEnv({ apiImpl: servePadded({ opening: 2500, txNet: () => 0 }) });
    await env.load(null, {});
    assert.strictEqual(env.health.balances, "ok");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-01").end, 2500);
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-31").end, 2500);
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-31").txNet, 0);
  });

  await run("account with no starting balance keeps real zero balances", async () => {
    const env = makeEnv({ apiImpl: servePadded({ opening: 0, txNet: () => 0 }) });
    await env.load(null, {});
    assert.strictEqual(env.health.balances, "ok", "a zero balance is data, not a failure");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-20").end, 0);
  });

  await run("days before the starting balance stay without a forecast", async () => {
    const env = makeEnv({ apiImpl: servePadded({ startIso: "2026-12-10", opening: 800, txNet: () => 0 }) });
    await env.load(null, {});
    assert.strictEqual(env.health.balances, "ok");
    assert.ok(!env.state.monthDailyBalances.has("2026-12-09"), "no balance invented before the starting date");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-10").end, 800);
  });

  await run("a whole month before the starting balance is a valid reply", async () => {
    const env = makeEnv({ apiImpl: servePadded({ startIso: "2027-06-01", opening: 800 }) });
    const result = await env.load(null, {});
    assert.notStrictEqual(result, false);
    assert.strictEqual(env.health.balances, "ok");
    assert.strictEqual(env.state.monthDailyBalances.size, 0, "nothing to plot, nothing invented");
  });

  const malformed = {
    "null body": null,
    "empty object": {},
    "days is null": { month: MONTH, days: null },
    "days is a string": { month: MONTH, days: "none" },
    "days is an object": { month: MONTH, days: {} },
    "bare array": [],
    "row missing balances": { month: MONTH, days: [{ date: "2026-12-01" }] },
    "row balance is not a number": {
      month: MONTH,
      days: [{ date: "2026-12-01", start: "10.00", tx_net: "0.00", end: "oops", verified: false }],
    },
    "row balance is blank": {
      month: MONTH,
      days: [{ date: "2026-12-01", start: "10.00", tx_net: "0.00", end: "", verified: false }],
    },
    "row missing its date": { month: MONTH, days: [{ start: "1.00", tx_net: "0.00", end: "1.00" }] },
    "row is not an object": { month: MONTH, days: ["2026-12-01"] },
    "row has an end but no start": {
      month: MONTH,
      days: [{ date: "2026-12-01", start: null, tx_net: "0.00", end: "10.00", verified: false }],
    },
    "reply covers a different month": { month: MONTH, days: monthRows("2026-09") },
  };
  for (const [label, body] of Object.entries(malformed)) {
    await run("malformed: " + label, async () => {
      const env = makeEnv({ apiImpl: () => body });
      const result = await env.load(null, {});
      assert.strictEqual(result, false, "load reports failure");
      assert.strictEqual(env.health.balances, "unavailable");
      assert.strictEqual(env.state.monthDailyBalances.size, 0, "no balances shown");
      if (label === "reply covers a different month") {
        // Well-formed rows are cached under their own months only, never as the requested month.
        assert.ok(!env.cache.has(`7|both|${MONTH}`), "nothing cached as the visible month");
      } else {
        assert.strictEqual(cachedMonthCount(env), 0, "a damaged reply is never cached");
      }
    });
  }

  await run("failed request is unavailable", async () => {
    const env = makeEnv({
      apiImpl: () => {
        throw new Error("Request failed (503)");
      },
    });
    assert.strictEqual(await env.load(null, {}), false);
    assert.strictEqual(env.health.balances, "unavailable");
    assert.strictEqual(env.state.monthDailyBalances.size, 0);
  });

  await run("empty reply for a family with accounts is incomplete, not empty", async () => {
    const env = makeEnv({ accounts: [{ id: 1 }], apiImpl: () => ({ month: MONTH, mode: "both", days: [] }) });
    assert.strictEqual(await env.load(null, {}), false);
    assert.strictEqual(env.health.balances, "unavailable");
    assert.strictEqual(env.state.monthDailyBalances.size, 0);
    assert.strictEqual(env.accountsFetches, 0, "accounts already known, no extra request");
  });

  await run("empty reply for a family with no accounts is a genuine empty month", async () => {
    const env = makeEnv({ accounts: [], apiImpl: () => ({ month: MONTH, mode: "both", days: [] }) });
    const result = await env.load(null, {});
    assert.notStrictEqual(result, false);
    assert.strictEqual(env.health.balances, "ok");
    assert.strictEqual(env.state.monthDailyBalances.size, 0, "no balances are made up for a family with no accounts");
    assert.strictEqual(env.accountsFetches, 0);
  });

  await run("empty reply before accounts have loaded asks for accounts once", async () => {
    const none = makeEnv({
      accountsLoaded: false,
      loadAccountsImpl: async () => [],
      apiImpl: () => ({ month: MONTH, mode: "both", days: [] }),
    });
    assert.notStrictEqual(await none.load(null, {}), false);
    assert.strictEqual(none.health.balances, "ok");
    assert.strictEqual(none.accountsFetches, 1);

    const some = makeEnv({
      accountsLoaded: false,
      loadAccountsImpl: async () => [{ id: 1 }],
      apiImpl: () => ({ month: MONTH, mode: "both", days: [] }),
    });
    assert.strictEqual(await some.load(null, {}), false);
    assert.strictEqual(some.health.balances, "unavailable", "accounts exist, so the empty reply is incomplete");

    const unknown = makeEnv({
      accountsLoaded: false,
      loadAccountsImpl: async () => {
        throw new Error("offline");
      },
      apiImpl: () => ({ month: MONTH, mode: "both", days: [] }),
    });
    assert.strictEqual(await unknown.load(null, {}), false);
    assert.strictEqual(unknown.health.balances, "unavailable", "unknown is not treated as no accounts");
  });

  await run("successful retry replaces the unavailable state and is cached", async () => {
    let attempt = 0;
    const env = makeEnv({
      apiImpl: () => {
        attempt += 1;
        if (attempt === 1) return { month: MONTH, days: null };
        return paddedReply(MONTH, { opening: 1200, txNet: (d) => (d === "2026-12-02" ? -200 : 0) });
      },
    });
    assert.strictEqual(await env.load(null, {}), false);
    assert.strictEqual(env.health.balances, "unavailable");
    assert.strictEqual(cachedMonthCount(env), 0);

    const retried = await env.load(null, {});
    assert.notStrictEqual(retried, false);
    assert.strictEqual(env.health.balances, "ok");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-02").end, 1000);
    assert.strictEqual(env.apiCalls.length, 2);

    const callsBefore = env.apiCalls.length;
    await env.load(null, {});
    assert.strictEqual(env.apiCalls.length, callsBefore, "the good months are served from cache");
    assert.strictEqual(env.health.balances, "ok");
  });

  await run("a later failure keeps the current good balances as stale", async () => {
    let attempt = 0;
    const env = makeEnv({
      apiImpl: () => {
        attempt += 1;
        if (attempt === 1) return paddedReply(MONTH, { opening: 900 });
        return { month: MONTH, days: [{ date: "2026-12-01" }] };
      },
    });
    await env.load(null, {});
    assert.strictEqual(env.health.balances, "ok");
    env.cache.clear(); // force a refetch without changing the data epoch
    assert.strictEqual(await env.load(null, {}), false);
    assert.strictEqual(env.health.balances, "stale");
    assert.strictEqual(env.state.monthDailyBalances.get("2026-12-01").end, 900, "last good balances stay on screen, flagged");
  });

  await run("a failure after the data changed is unavailable, not stale", async () => {
    let attempt = 0;
    const env = makeEnv({
      apiImpl: () => {
        attempt += 1;
        if (attempt === 1) return paddedReply(MONTH, { opening: 900 });
        throw new Error("Request failed (500)");
      },
    });
    await env.load(null, {});
    env.bumpEpoch(); // a transaction was saved, so older balances are out of date
    env.cache.clear();
    assert.strictEqual(await env.load(null, {}), false);
    assert.strictEqual(env.health.balances, "unavailable");
    assert.strictEqual(env.state.monthDailyBalances.size, 0);
  });

  await run("adjacent-month pass never invents balances or fails the visible month", async () => {
    const env = makeEnv({ apiImpl: servePadded({ opening: 500 }) });
    await env.load(null, { adjacent: false });
    assert.strictEqual(env.health.balances, "ok");
    const before = env.state.monthDailyBalances.get("2026-12-10").end;
    const adjacent = makeEnv({ apiImpl: () => ({ month: "2026-11", days: null }) });
    adjacent.state.monthDailyBalances = new Map(env.state.monthDailyBalances);
    await adjacent.load(null, { adjacentOnly: true });
    assert.strictEqual(adjacent.health.balances, "ok", "a bad neighbour reply does not mark the visible month failed");
    assert.strictEqual(adjacent.state.monthDailyBalances.get("2026-12-10").end, before);
    assert.strictEqual(adjacent.state.monthDailyBalances.size, env.state.monthDailyBalances.size, "nothing was invented");
  });

  console.log("calendar daily balances integrity ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
