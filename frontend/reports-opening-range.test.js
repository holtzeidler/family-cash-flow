const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const reportsHtml = fs.readFileSync(path.join(__dirname, "reports/index.html"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

const api = new Function(
  `${sliceFn("toISODate")}
   ${sliceFn("isoAtNoon")}
   ${sliceFn("isoAddDays")}
   ${sliceFn("daysInclusiveBetween")}
   ${sliceFn("normalizeIsoDate")}
   ${sliceFn("reportsPlottableDayCount")}
   ${sliceFn("rollingPastRangeFrom")}
   ${sliceFn("forwardReportsRange")}
   ${sliceFn("chartRangeEndIso")}
   ${sliceFn("chooseReportsOpeningRange")}
   ${sliceFn("chooseSafeToMoveOpeningRange")}
   ${sliceFn("reportsBalanceSeriesFromCalendarDays")}
   ${sliceFn("calendarMonthDailyDays")}
   return {
     reportsPlottableDayCount,
     chooseReportsOpeningRange,
     chooseSafeToMoveOpeningRange,
     reportsBalanceSeriesFromCalendarDays,
     calendarMonthDailyDays,
   };`
)();

const TODAY = "2026-12-07";

{
  const opened = api.chooseReportsOpeningRange(TODAY, TODAY, null);
  assert.strictEqual(opened.kind, "forward");
  assert.strictEqual(opened.start, TODAY);
  assert.strictEqual(opened.end, "2027-01-05");
  assert.strictEqual(opened.days, 30);
  assert.strictEqual(api.reportsPlottableDayCount("2026-11-08", TODAY, TODAY), 1);
}

{
  const opened = api.chooseReportsOpeningRange(TODAY, "2026-12-20", null);
  assert.strictEqual(opened.kind, "forward");
  assert.strictEqual(opened.start, "2026-12-20");
  assert.strictEqual(opened.end, "2027-01-18");
  assert.strictEqual(api.reportsPlottableDayCount("2026-11-08", TODAY, "2026-12-20"), 0);
}

{
  const thin = api.chooseReportsOpeningRange(TODAY, "2026-11-25", null);
  assert.strictEqual(thin.kind, "forward");
  assert.strictEqual(thin.start, TODAY);
  const established = api.chooseReportsOpeningRange(TODAY, "2026-11-24", null);
  assert.strictEqual(established.kind, "rolling");
  assert.strictEqual(established.start, "2026-11-08");
  assert.strictEqual(established.end, TODAY);
  assert.strictEqual(established.days, 30);
  assert.strictEqual(api.reportsPlottableDayCount(established.start, established.end, "2026-10-01"), 30);
  const safe = api.chooseSafeToMoveOpeningRange(TODAY, "2026-11-24", null);
  assert.strictEqual(safe.kind, "forward");
  assert.strictEqual(safe.start, TODAY);
  assert.strictEqual(safe.end, "2027-01-05");
  assert.strictEqual(safe.days, 30);
}

{
  const custom = api.chooseReportsOpeningRange(TODAY, TODAY, {
    kind: "custom",
    start: "2026-06-01",
    end: "2026-06-10",
  });
  assert.strictEqual(custom.kind, "custom");
  assert.strictEqual(custom.start, "2026-06-01");
  assert.strictEqual(custom.end, "2026-06-10");
  assert.strictEqual(custom.days, 10);
}

{
  const rolling = api.chooseReportsOpeningRange(TODAY, TODAY, { kind: "rolling", days: 60 });
  assert.strictEqual(rolling.kind, "rolling");
  assert.strictEqual(rolling.days, 60);
  assert.strictEqual(rolling.start, "2026-10-09");
  assert.strictEqual(rolling.end, TODAY);
}

{
  const forward = api.chooseReportsOpeningRange(TODAY, "2026-12-20", { kind: "forward", days: 30 });
  assert.strictEqual(forward.start, "2026-12-20");
  assert.strictEqual(forward.days, 30);
  const safeForward = api.chooseSafeToMoveOpeningRange(TODAY, "2026-12-20", { kind: "forward", days: 60 });
  assert.strictEqual(safeForward.kind, "forward");
  assert.strictEqual(safeForward.start, "2026-12-20");
  assert.strictEqual(safeForward.days, 60);
  const safeCustom = api.chooseSafeToMoveOpeningRange(TODAY, TODAY, {
    kind: "custom",
    start: "2026-12-10",
    end: "2026-12-20",
  });
  assert.strictEqual(safeCustom.kind, "custom");
  assert.strictEqual(safeCustom.start, "2026-12-10");
  assert.strictEqual(safeCustom.end, "2026-12-20");
  assert.strictEqual(safeCustom.days, 11);
  const safeAnchored = api.chooseSafeToMoveOpeningRange(TODAY, TODAY, {
    kind: "anchored",
    start: "2026-12-15",
    days: 30,
  });
  assert.strictEqual(safeAnchored.start, "2026-12-15");
  assert.strictEqual(safeAnchored.end, "2027-01-13");
  assert.strictEqual(safeAnchored.days, 30);
}

{
  const days = [
    { date: "2026-11-30", end: "10.00", tx_net: "1" },
    { date: "2026-12-01", end: null, tx_net: "0" },
    { date: "2026-12-02", end: "0.00", tx_net: "-10" },
    { date: "2026-12-03", end: "1500.25", tx_net: "40.00", verified: true, verified_amount: "1500.25" },
    { date: "2026-12-04", end: "", tx_net: "0" },
  ];
  const series = api.reportsBalanceSeriesFromCalendarDays(days, "2026-11-01", "2026-12-07", "2026-12-02");
  assert.deepStrictEqual(
    series.map((row) => [row.date, row.total_balance, row.net_cashflow]),
    [
      ["2026-12-02", 0, -10],
      ["2026-12-03", 1500.25, 40],
    ]
  );
  assert.strictEqual(series.length, 2);
}

{
  const one = api.reportsBalanceSeriesFromCalendarDays(
    [{ date: "2026-12-07", end: "80", tx_net: "0" }],
    TODAY,
    TODAY,
    TODAY
  );
  assert.strictEqual(one.length, 1);
  assert.strictEqual(one[0].total_balance, 80);
}

{
  const before = api.reportsBalanceSeriesFromCalendarDays(
    [{ date: "2026-11-01", end: "0", tx_net: "0" }],
    "2026-11-01",
    "2026-11-20",
    "2026-12-01"
  );
  assert.deepStrictEqual(before, []);
}

{
  assert.strictEqual(api.calendarMonthDailyDays(null), null);
  assert.strictEqual(api.calendarMonthDailyDays({ daily: [] }), null);
  assert.strictEqual(api.calendarMonthDailyDays("days"), null);
  assert.deepStrictEqual(api.calendarMonthDailyDays({ days: [] }), []);
  const days = api.calendarMonthDailyDays({
    days: [
      { date: "2026-12-07", end: "80.00", tx_net: "-20" },
      { date: "2026-12-08", end: null },
    ],
  });
  const series = api.reportsBalanceSeriesFromCalendarDays(days, TODAY, "2026-12-08", TODAY);
  assert.deepStrictEqual(series.map((row) => [row.date, row.total_balance]), [["2026-12-07", 80]]);
}

{
  let earliest = "2026-12-07";
  const copyApi = new Function(
    "getEarliest",
    `${sliceFn("projectionChartUnavailableCopy")}
     function getFamilyEarliestStartingBalanceIso() { return getEarliest(); }
     function formatChartRangeLongLabel(iso) { return iso; }
     return projectionChartUnavailableCopy;`
  )(() => earliest);
  const withStart = copyApi();
  assert.strictEqual(withStart.title, "No forecast in this range.");
  assert.strictEqual(withStart.detail, "Your balance forecast starts on 2026-12-07.");
  assert.strictEqual(withStart.actionLabel, "View next 30 days");
  earliest = null;
  const missing = copyApi();
  assert.strictEqual(missing.title, "Your forecast will appear here once you add a starting balance.");
  assert.strictEqual(missing.actionLabel, "");
}

assert.ok(reportsHtml.includes("See how your checking balance changes over time."));
assert.ok(app.includes('btn.textContent = copy.actionLabel;'));
assert.ok(app.includes("void viewReportsNext30Days()"));
assert.ok(app.includes("Showing ${formatChartRangeLongLabel(chartItems[0].date)}"));
assert.ok(!app.includes("No forecast data before your starting balance for this range."));
assert.ok(app.includes("lastProjectionDailyForReports?.length >= 1"));
assert.ok(app.includes("requestCalendarMonthDaily(state.activeFamilyId, mode, ym)"));

console.log("reports opening range ok");
