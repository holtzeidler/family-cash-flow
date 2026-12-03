const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function block(startMarker) {
  const start = app.indexOf(startMarker);
  assert.ok(start >= 0, `found ${startMarker}`);
  const end = app.indexOf("\n}\n", start);
  return app.slice(start, end + 3);
}

function deferred() {
  let resolve;
  const promise = new Promise((r) => (resolve = r));
  return { promise, resolve };
}

(async () => {
  // Income vs Expense: a slow earlier response must not overwrite the latest range.
  {
    const drawn = [];
    const waits = new Map();
    let range = { start: "2026-09-01", endIso: "2026-11-30" };
    const factory = new Function(
      "env",
      `const { drawn, waits, getRange } = env;
       const incomeExpenseChartCanvas = {};
       const state = { activeFamilyId: 1 };
       const incomeExpenseErr = { id: "err" };
       const calendarMode = { value: "both" };
       let lastIncomeExpenseAggForChart = null;
       const errors = [];
       function show(el, msg) { if (msg) errors.push(msg); }
       function setIncomeExpenseEmpty() {}
       function readReportsDateRange() { return getRange(); }
       function fetchIncomeExpenseReportItems(start, endIso) { return waits.get(start + "|" + endIso).promise; }
       function destroyIncomeExpenseChart() {}
       function aggregateIncomeExpenseByWeek(items) { return { weeks: items.slice(), label: items.map((i) => i.label).join() }; }
       function filterIncomeExpenseWeeksWithoutActivity(agg) { return agg; }
       function renderIncomeExpenseInsights() {}
       function drawIncomeExpenseChart(agg) { drawn.push(agg.label); }
       const document = { getElementById() { return null; } };
       ${block("async function refreshIncomeExpenseReport(").replace(/^/, "")}
       return { refresh: refreshIncomeExpenseReport, errors };`
    );
    // The counter is declared just above the function in app.js.
    assert.ok(/let incomeExpenseReportGen = 0;\s*\n\s*async function refreshIncomeExpenseReport\(/.test(app), "counter declared before function");
    const src = factory.toString();
    const withCounter = new Function(
      "env",
      `let incomeExpenseReportGen = 0;` + src.slice(src.indexOf("{") + 1, src.lastIndexOf("}"))
    );
    const api = withCounter({ drawn, waits, getRange: () => range });
    waits.set("2026-09-01|2026-11-30", deferred());
    waits.set("2026-11-01|2026-11-30", deferred());
    const slow = api.refresh();
    range = { start: "2026-11-01", endIso: "2026-11-30" };
    const fast = api.refresh();
    waits.get("2026-11-01|2026-11-30").resolve([{ label: "30d" }]);
    await fast;
    waits.get("2026-09-01|2026-11-30").resolve([{ label: "90d" }]);
    await slow;
    assert.deepStrictEqual(drawn, ["30d"], "only the latest range is drawn");
    assert.deepStrictEqual(api.errors, [], "no stale error");

    // A stale failure must not show an error either.
    drawn.length = 0;
    waits.set("a|b", deferred());
    waits.set("c|d", deferred());
    range = { start: "a", endIso: "b" };
    const stale = api.refresh();
    range = { start: "c", endIso: "d" };
    const latest = api.refresh();
    waits.get("c|d").resolve([{ label: "latest" }]);
    await latest;
    waits.get("a|b").promise.catch(() => {});
    waits.get("a|b").resolve(null);
    await stale;
    assert.deepStrictEqual(drawn, ["latest"]);
  }

  // Transaction Breakdown: same guarantee.
  {
    const rendered = [];
    const waits = new Map();
    let range = { start: "s90", endIso: "e" };
    const body = block("async function refreshTxnBreakdownReport(");
    const run = new Function(
      "env",
      `const { rendered, waits, getRange } = env;
       let lastTxnBreakdownTxCache = null;
       let lastTxnBreakdownRowsForChart = null;
       let txnBreakdownReportGen = 0;
       const errors = [];
       const state = { activeFamilyId: 1, categoryTree: { groups: [{}] } };
       function show(el, msg) { if (msg) errors.push(msg); }
       function wireTxnBreakdownControls() {}
       async function loadCategories() {}
       function readReportsDateRange() { return getRange(); }
       function fetchTxnBreakdownTransactions(start) { return waits.get(start).promise; }
       function renderTxnBreakdownFromCache() { rendered.push(lastTxnBreakdownTxCache.label); }
       function destroyTxnBreakdownChart() {}
       const document = { getElementById() { return null; } };
       ${body}
       return { refresh: refreshTxnBreakdownReport, errors };`
    );
    assert.ok(/let txnBreakdownReportGen = 0;\s*\n\s*async function refreshTxnBreakdownReport\(/.test(app), "counter declared before function");
    const api = run({ rendered, waits, getRange: () => range });
    waits.set("s90", deferred());
    waits.set("s30", deferred());
    const slow = api.refresh();
    await Promise.resolve();
    range = { start: "s30", endIso: "e" };
    const fast = api.refresh();
    await Promise.resolve();
    waits.get("s30").resolve({ label: "30d" });
    await fast;
    waits.get("s90").resolve({ label: "90d" });
    await slow;
    assert.deepStrictEqual(rendered, ["30d"], "only the latest range is rendered");
    assert.deepStrictEqual(api.errors, []);

    // A single call still renders normally.
    waits.set("solo", deferred());
    range = { start: "solo", endIso: "e" };
    const only = api.refresh();
    waits.get("solo").resolve({ label: "solo" });
    await only;
    assert.deepStrictEqual(rendered, ["30d", "solo"]);
  }

  // Forecast chart period cache is cleared when signature drift is detected.
  {
    const drift = block("function rememberCalendarMonthDaily(");
    assert.ok(/prev\.sig !== sig[\s\S]*clearCffPeriodResultCache\(\);[\s\S]*calendarMonthDailyCache\.set/.test(drift), "drift branch clears the chart period cache");
    const cleared = [];
    const f = new Function(
      "cleared",
      `let calendarDataEpoch = 0; const calendarMonthDailyCache = new Map(), calendarMonthViewCache = new Map(), calendarMonthWarmInflight = new Map(), calendarMonthItemsCache = new Map();
       let cashHealthItemsCache = new Map();
       function calendarMonthDailyKey(f, m, y) { return f + "|" + m + "|" + y; }
       function requestCashHealthRecompute() {}
       function clearCffPeriodResultCache() { cleared.push(1); }
       ${drift}
       return rememberCalendarMonthDaily;`
    )(cleared);
    f(1, "both", "2026-12", [{ date: "2026-12-20", end: 800, tx_net: -200 }]);
    assert.strictEqual(cleared.length, 0, "first sighting does not clear");
    f(1, "both", "2026-12", [{ date: "2026-12-20", end: 800, tx_net: -200 }]);
    assert.strictEqual(cleared.length, 0, "an unchanged forecast does not clear");
    f(1, "both", "2026-12", [{ date: "2026-12-20", end: 400, tx_net: -600 }]);
    assert.strictEqual(cleared.length, 1, "a changed forecast clears the chart period cache");
  }

  // The Balance card (/projection) is built from recurring transactions, so the shared recurring-edit refresh owns it.
  {
    const bal = "void refreshProjectionChart().catch(() => {});";
    const after = block("async function refreshForecastAfterTransactionEdit(");
    assert.ok(after.includes(bal), "shared post-edit refresh includes the Balance card");
    assert.ok(/invalidateLowBalanceAlertCache\(\);\s*void refreshProjectionChart\(\)[\s\S]*loadMonthAndCalendar\(\)/.test(after), "refresh runs alongside the calendar reload");
  }

  console.log("reports-stale-range.test.js: ok");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
