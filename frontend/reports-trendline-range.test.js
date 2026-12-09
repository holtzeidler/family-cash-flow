// Balance Trendline is forward-looking by default for every customer and keeps its own range.
// Income vs. Expense and Transaction Breakdown stay historical and share a separate range.
// Safe to Move is untouched. These tests run the real app.js functions against a small fake DOM.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

const FUNCTIONS = [
  "toISODate",
  "isoAtNoon",
  "isoAddDays",
  "daysInclusiveBetween",
  "chartRangeEndIso",
  "chartRangeRollingPast",
  "reportsPlottableDayCount",
  "rollingPastRangeFrom",
  "forwardReportsRange",
  "chooseReportsOpeningRange",
  "chooseTrendlineOpeningRange",
  "reportsTrendPresetMatch",
  "reportsRangeScopeOfEl",
  "reportsRangeEls",
  "reportsRangeToolbars",
  "isReportsRangeCustom",
  "setReportsRangeHorizonActive",
  "getReportsRangeDays",
  "setReportsRangeDays",
  "setReportsRangeDates",
  "markReportsRangeChosen",
  "ensureReportsRangeEndForCustom",
  "syncReportsChartCustomUi",
  "syncReportsChartDateMirrors",
  "readReportsDateRange",
  "applyReportsHorizonPresetDays",
  "applyTrendForwardPreset",
  "syncReportsPresetHighlight",
  "readReportsRangePref",
  "writeReportsRangePref",
  "readTrendRangePref",
  "writeTrendRangePref",
  "applyReportsRangeChoice",
  "ensureReportsOpeningRange",
  "resetReportsOpeningRange",
];

/** Fake DOM with the three Reports toolbars the real pages carry. */
function makeEnv({ earliest, family = 7, storage = {} }) {
  const elements = {};
  const makeToolbar = (startIds) => {
    const buttons = ["30", "60", "90", "custom"].map((d) => ({
      dataset: { reportDays: d },
      active: false,
      classList: {
        toggle(_cls, on) {
          this.owner.active = !!on;
        },
      },
    }));
    buttons.forEach((b) => (b.classList.owner = b));
    const toolbar = {
      buttons,
      querySelector(sel) {
        if (sel.includes('data-report-days="custom"') && sel.includes(".is-active")) {
          return buttons[3].active ? buttons[3] : null;
        }
        return null;
      },
      querySelectorAll() {
        return buttons;
      },
    };
    for (const id of startIds) {
      elements[id] = { id, value: "", hidden: false, closest: () => toolbar };
    }
    return toolbar;
  };
  const trendBar = makeToolbar(["chartStart"]);
  const ieBar = makeToolbar(["ieChartStart"]);
  const tbBar = makeToolbar(["tbChartStart"]);
  for (const [id, bar] of [
    ["chartEnd", trendBar],
    ["ieChartEnd", ieBar],
    ["tbChartEnd", tbBar],
  ]) {
    elements[id] = { id, value: "", hidden: false, closest: () => bar };
  }
  for (const id of ["chartEndWrap", "ieChartEndWrap", "tbChartEndWrap"]) elements[id] = { id, hidden: true };
  elements.chartDaysRange = { id: "chartDaysRange", value: "30" };
  elements.chartDaysLabel = { id: "chartDaysLabel", textContent: "" };

  const store = { ...storage };
  const localStorage = {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => {
      store[k] = String(v);
    },
  };
  const state = { activeFamilyId: family, accountsLoadedFid: family, earliest };
  const factory = new Function(
    "document",
    "localStorage",
    "state",
    `const chartStart = document.getElementById("chartStart");
     const chartEnd = document.getElementById("chartEnd");
     const chartDaysRange = document.getElementById("chartDaysRange");
     const chartDaysLabel = document.getElementById("chartDaysLabel");
     let reportsRangeUserChosen = false;
     let reportsOpeningRangeApplied = false;
     let trendRangeUserChosen = false;
     let trendOpeningRangeApplied = false;
     let reportsHistoryDays = 30;
     const REPORTS_RANGE_PREF_PREFIX = "bw_reports_range_v1_";
     const TRENDLINE_RANGE_PREF_PREFIX = "bw_trendline_range_v1_";
     const resetSafeToMoveOpeningRange = () => {};
     // The real syncChartRangeDisplay also paints text lines; the preset highlight is what matters here.
     const syncChartRangeDisplay = () => {
       for (const scope of ["trend", "history"]) {
         if (reportsRangeEls(scope).starts[0]?.value) syncReportsPresetHighlight(scope, readReportsDateRange(scope));
       }
     };
     const getFamilyEarliestStartingBalanceIso = () => state.earliest;
     ${FUNCTIONS.map(sliceFn).join("\n")}
     return {
       ensureReportsOpeningRange, resetReportsOpeningRange, readReportsDateRange, applyTrendForwardPreset,
       applyReportsHorizonPresetDays, isReportsRangeCustom, setReportsRangeHorizonActive,
       ensureReportsRangeEndForCustom, markReportsRangeChosen, writeTrendRangePref, writeReportsRangePref,
       readTrendRangePref, readReportsRangePref, syncReportsPresetHighlight, syncReportsChartDateMirrors,
       reportsTrendPresetMatch, chooseTrendlineOpeningRange, chooseReportsOpeningRange, toISODate, isoAddDays,
       flags: () => ({ trendRangeUserChosen, reportsRangeUserChosen, trendOpeningRangeApplied, reportsOpeningRangeApplied }),
     };`
  );
  const api = factory({ getElementById: (id) => elements[id] || null }, localStorage, state);
  const active = (bar) => bar.buttons.filter((b) => b.active).map((b) => b.dataset.reportDays);
  return { api, elements, store, state, trendBar, ieBar, tbBar, active };
}

const probe = makeEnv({ earliest: null });
const TODAY = probe.api.toISODate(new Date());
const plus = (iso, n) => probe.api.isoAddDays(iso, n);
const minus = (iso, n) => probe.api.isoAddDays(iso, -n);

// Pure opening choice: every customer starts forward; the old shared range is never an input.
{
  const choose = probe.api.chooseTrendlineOpeningRange;
  const fresh = choose(TODAY, TODAY, null);
  assert.deepStrictEqual(fresh, { kind: "forward", start: TODAY, end: plus(TODAY, 29), days: 30 });
  const established = choose(TODAY, minus(TODAY, 400), null);
  assert.strictEqual(established.kind, "forward", "existing customers also open on the next 30 days");
  assert.strictEqual(established.start, TODAY);
  const futureStart = choose(TODAY, plus(TODAY, 12), null);
  assert.strictEqual(futureStart.start, plus(TODAY, 12), "starts on a future starting-balance date");
  assert.strictEqual(futureStart.end, plus(TODAY, 41));
  assert.strictEqual(choose(TODAY, TODAY, { kind: "rolling", days: 60 }).kind, "forward", "old rolling choice is ignored");
  assert.strictEqual(choose(TODAY, TODAY, { kind: "rolling", days: 60 }).days, 30);
  assert.strictEqual(choose(TODAY, TODAY, { kind: "forward", days: 90 }).days, 90);
  const custom = choose(TODAY, TODAY, { kind: "custom", start: "2026-06-01", end: "2026-06-10" });
  assert.deepStrictEqual(custom, { kind: "custom", start: "2026-06-01", end: "2026-06-10", days: 10 });
  assert.strictEqual(choose(TODAY, TODAY, { kind: "custom", start: "2026-06-10", end: "2026-06-01" }).kind, "forward");

  const m = probe.api.reportsTrendPresetMatch;
  assert.strictEqual(m(TODAY, plus(TODAY, 29), TODAY, null), 30);
  assert.strictEqual(m(TODAY, plus(TODAY, 59), TODAY, null), 60);
  assert.strictEqual(m(TODAY, plus(TODAY, 89), TODAY, minus(TODAY, 5)), 90);
  assert.strictEqual(m(plus(TODAY, 3), plus(TODAY, 32), TODAY, null), 0, "hand-edited From lights no preset");
  assert.strictEqual(m(plus(TODAY, 12), plus(TODAY, 41), TODAY, plus(TODAY, 12)), 30, "future starting-balance start");
  assert.strictEqual(m(minus(TODAY, 29), TODAY, TODAY, null), 0, "a past window is not a Next preset");
}

// Existing customer with an old shared historical range: Trendline goes forward, history keeps its range.
{
  const env = makeEnv({
    earliest: minus(TODAY, 300),
    storage: { bw_reports_range_v1_7: JSON.stringify({ kind: "rolling", days: 60 }) },
  });
  env.api.ensureReportsOpeningRange();
  const trend = env.api.readReportsDateRange("trend");
  assert.strictEqual(trend.start, TODAY);
  assert.strictEqual(trend.endIso, plus(TODAY, 29));
  assert.strictEqual(trend.days, 30);
  assert.deepStrictEqual(env.active(env.trendBar), ["30"], "Next 30 days is lit on the Trendline");
  const history = env.api.readReportsDateRange("history");
  assert.strictEqual(history.start, minus(TODAY, 59));
  assert.strictEqual(history.endIso, TODAY);
  assert.strictEqual(history.days, 60);
  assert.deepStrictEqual(env.active(env.ieBar), ["60"]);
  assert.deepStrictEqual(env.active(env.tbBar), ["60"]);
  assert.strictEqual(env.elements.tbChartStart.value, history.start, "Income vs. Expense and Breakdown share a range");
}

// Existing customer with an old shared custom historical range: also not inherited by the Trendline.
{
  const env = makeEnv({
    earliest: minus(TODAY, 300),
    storage: { bw_reports_range_v1_7: JSON.stringify({ kind: "custom", start: "2026-01-01", end: "2026-01-31" }) },
  });
  env.api.ensureReportsOpeningRange();
  assert.strictEqual(env.api.readReportsDateRange("trend").start, TODAY);
  assert.strictEqual(env.api.isReportsRangeCustom("trend"), false);
  const history = env.api.readReportsDateRange("history");
  assert.strictEqual(history.start, "2026-01-01");
  assert.strictEqual(history.endIso, "2026-01-31");
  assert.strictEqual(env.api.isReportsRangeCustom("history"), true);
}

// New customer: Trendline starts today (or on a future starting-balance date); history keeps its opening choice.
{
  const env = makeEnv({ earliest: minus(TODAY, 2) });
  env.api.ensureReportsOpeningRange();
  assert.strictEqual(env.api.readReportsDateRange("trend").start, TODAY);
  assert.strictEqual(env.api.readReportsDateRange("trend").days, 30);
  const future = makeEnv({ earliest: plus(TODAY, 20) });
  future.api.ensureReportsOpeningRange();
  assert.strictEqual(future.api.readReportsDateRange("trend").start, plus(TODAY, 20));
  assert.strictEqual(future.api.readReportsDateRange("trend").endIso, plus(TODAY, 49));
}

// A legacy "forward" value in the old shared key came from the Trendline: history ignores it and stays historical.
{
  const env = makeEnv({
    earliest: minus(TODAY, 300),
    storage: { bw_reports_range_v1_7: JSON.stringify({ kind: "forward", days: 30 }) },
  });
  env.api.ensureReportsOpeningRange();
  const history = env.api.readReportsDateRange("history");
  assert.strictEqual(history.endIso, TODAY, "history still ends today");
  assert.strictEqual(history.days, 30);
  assert.strictEqual(env.api.readReportsDateRange("trend").start, TODAY);
}

// Independence: changing one scope never moves the other.
{
  const env = makeEnv({ earliest: minus(TODAY, 300) });
  env.api.ensureReportsOpeningRange();
  const historyBefore = JSON.stringify(env.api.readReportsDateRange("history"));
  env.api.applyTrendForwardPreset(90);
  assert.strictEqual(env.api.readReportsDateRange("trend").endIso, plus(TODAY, 89));
  assert.strictEqual(JSON.stringify(env.api.readReportsDateRange("history")), historyBefore);

  const trendBefore = JSON.stringify(env.api.readReportsDateRange("trend"));
  env.api.applyReportsHorizonPresetDays(90);
  env.api.setReportsRangeHorizonActive("history", "90");
  const h = env.api.readReportsDateRange("history");
  assert.strictEqual(h.start, minus(TODAY, 89));
  assert.strictEqual(h.endIso, TODAY);
  assert.strictEqual(JSON.stringify(env.api.readReportsDateRange("trend")), trendBefore);

  // Custom historical dates on the Trendline stay on the Trendline.
  env.api.setReportsRangeHorizonActive("trend", "custom");
  env.elements.chartStart.value = "2026-05-01";
  env.elements.chartEnd.value = "2026-05-31";
  const custom = env.api.readReportsDateRange("trend");
  assert.deepStrictEqual([custom.start, custom.endIso, custom.days], ["2026-05-01", "2026-05-31", 31]);
  assert.strictEqual(env.api.isReportsRangeCustom("trend"), true);
  assert.strictEqual(env.api.isReportsRangeCustom("history"), false, "history is not custom");
  assert.strictEqual(env.api.readReportsDateRange("history").endIso, TODAY);
  assert.deepStrictEqual(env.active(env.ieBar), ["90"], "history preset highlight is unchanged");

  // History mirrors stay together; the Trendline is not one of them.
  env.elements.ieChartStart.value = "2026-02-01";
  env.api.syncReportsChartDateMirrors("history");
  assert.strictEqual(env.elements.tbChartStart.value, "2026-02-01");
  assert.strictEqual(env.elements.chartStart.value, "2026-05-01");
}

// Manually selected ranges survive switching between reports, and each scope saves under its own key.
{
  const env = makeEnv({ earliest: minus(TODAY, 300) });
  env.api.ensureReportsOpeningRange();
  env.api.markReportsRangeChosen("trend");
  env.api.writeTrendRangePref({ kind: "custom", start: "2026-02-01", end: "2026-02-28" });
  env.elements.chartStart.value = "2026-02-01";
  env.elements.chartEnd.value = "2026-02-28";
  env.api.setReportsRangeHorizonActive("trend", "custom");
  // Switching reports re-runs the opening logic; it must not overwrite what the customer chose.
  env.api.ensureReportsOpeningRange();
  env.api.ensureReportsOpeningRange();
  assert.strictEqual(env.elements.chartStart.value, "2026-02-01");
  assert.strictEqual(env.elements.chartEnd.value, "2026-02-28");
  assert.ok(env.store.bw_trendline_range_v1_7, "Trendline saves under its own key");
  assert.ok(!("bw_reports_range_v1_7" in env.store), "the old shared key is not written for the Trendline");

  // After a reload the saved Trendline range comes back; the history range is independent.
  const reload = makeEnv({ earliest: minus(TODAY, 300), storage: env.store });
  reload.api.ensureReportsOpeningRange();
  assert.strictEqual(reload.elements.chartStart.value, "2026-02-01");
  assert.strictEqual(reload.api.isReportsRangeCustom("trend"), true);
  assert.strictEqual(reload.api.readReportsDateRange("history").endIso, TODAY);

  // A saved Next 60 days preset reopens as Next 60 days.
  const saved = makeEnv({
    earliest: minus(TODAY, 300),
    storage: { bw_trendline_range_v1_7: JSON.stringify({ kind: "forward", days: 60 }) },
  });
  saved.api.ensureReportsOpeningRange();
  assert.strictEqual(saved.api.readReportsDateRange("trend").days, 60);
  assert.strictEqual(saved.api.readReportsDateRange("trend").start, TODAY);
}

// Initialization waits for the family's data, then applies once per scope; a family switch starts over.
{
  const env = makeEnv({ earliest: minus(TODAY, 300) });
  env.state.activeFamilyId = 0;
  env.state.accountsLoadedFid = 0;
  env.api.ensureReportsOpeningRange();
  assert.deepStrictEqual(
    env.api.flags(),
    { trendRangeUserChosen: false, reportsRangeUserChosen: false, trendOpeningRangeApplied: false, reportsOpeningRangeApplied: false },
    "nothing is applied before a family is known"
  );
  env.state.activeFamilyId = 7;
  env.api.ensureReportsOpeningRange();
  assert.strictEqual(env.api.flags().trendOpeningRangeApplied, false, "waits until that family's accounts load");
  env.state.accountsLoadedFid = 7;
  env.api.ensureReportsOpeningRange();
  assert.strictEqual(env.api.flags().trendOpeningRangeApplied, true);
  assert.strictEqual(env.api.flags().reportsOpeningRangeApplied, true);
  env.api.resetReportsOpeningRange();
  assert.deepStrictEqual(env.api.flags(), {
    trendRangeUserChosen: false,
    reportsRangeUserChosen: false,
    trendOpeningRangeApplied: false,
    reportsOpeningRangeApplied: false,
  });
}

// Source-level guards.
{
  // Every range read names its report scope, so nothing falls back to the wrong report.
  const bare = app.match(/readReportsDateRange\(\s*\)/g) || [];
  assert.strictEqual(bare.length, 0, "readReportsDateRange always receives a scope");
  // The summary cards read the charted dates directly, so they cannot disagree with the chart range.
  const trendReaders = ["drawProjectionChart"];
  for (const fn of trendReaders) assert.ok(sliceFn(fn).includes('readReportsDateRange("trend")'), `${fn} reads the Trendline range`);
  for (const fn of ["refreshIncomeExpenseReport", "refreshTxnBreakdownReport", "renderTxnBreakdownFromCache", "drawTxnBreakdownChart"]) {
    const src = app.slice(app.indexOf(`function ${fn}(`));
    assert.ok(src.slice(0, 4000).includes('readReportsDateRange("history")'), `${fn} reads the history range`);
  }
  // Safe to Move keeps its own state and opening range.
  assert.ok(app.includes("function chooseSafeToMoveOpeningRange("));
  assert.ok(app.includes('SAFE_TO_MOVE_RANGE_PREF_PREFIX = "bw_safe_to_move_range_v1_"'));
  const apply = sliceFn("applyReportsChartRange");
  assert.ok(!apply.includes("safeChart"), "Reports range changes never touch Safe to Move controls");
  // The Trendline refresh only reloads the Trendline.
  assert.ok(apply.includes('s === "trend"'));
  assert.ok(!/refreshSafeToMove|paintSafeToMovePanel/.test(apply));
  // Financial sources are untouched by the range split.
  assert.ok(app.includes("loadReportsAuthoritativeBalanceSeries("));
  assert.ok(sliceFn("refreshProjectionChart").includes("loadReportsAuthoritativeBalanceSeries"));
}

// Page markup: Next on the Trendline, Past on the two historical reports, Safe to Move unchanged.
for (const page of ["reports", "calendar", "transactions", "settings", "reimbursements"]) {
  const file = path.join(__dirname, page, "index.html");
  if (!fs.existsSync(file)) continue;
  const html = fs.readFileSync(file, "utf8").replace(/<span class="reports-horizon__dir">(Next|Past) <\/span>/g, "$1 ");
  const trendBar = html.slice(html.indexOf('id="chartStart"') - 1400, html.indexOf('id="chartStart"'));
  for (const n of [30, 60, 90]) {
    assert.ok(trendBar.includes(`data-report-days="${n}">Next ${n} days<`), `${page}: Trendline Next ${n} days`);
    assert.ok(!trendBar.includes(`Past ${n} days`), `${page}: Trendline has no Past preset`);
    assert.ok(html.includes(`data-safe-days="${n}">Next ${n} days<`), `${page}: Safe to Move Next ${n} days`);
  }
  assert.ok(html.includes('data-report-days="custom">Custom<'), page);
  assert.ok(html.includes('id="chartStart"') && html.includes('id="chartEndWrap"'), `${page}: From/To controls kept`);
}

console.log("reports-trendline-range.test.js passed");
