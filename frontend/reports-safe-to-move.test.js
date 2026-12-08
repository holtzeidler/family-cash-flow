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
  `${sliceFn("normalizeIsoDate")}
   ${sliceFn("fmtMonthDay")}
   ${sliceFn("safeToMoveRowsFromDaily")}
   ${sliceFn("computeSafeToTransferSeries")}
   ${sliceFn("summarizeSafeToMove")}
   ${sliceFn("safeToMoveRecoveryLine")}
   ${sliceFn("describeSafeToMove")}
   return {
     safeToMoveRowsFromDaily,
     computeSafeToTransferSeries,
     summarizeSafeToMove,
     safeToMoveRecoveryLine,
     describeSafeToMove,
   };`
)();

const START = "2026-12-07";
const FLOOR = 1000;

function seriesFor(rows) {
  return api.computeSafeToTransferSeries(
    rows.map((row) => ({ total_balance: row.balance })),
    FLOOR
  );
}

{
  const daily = [];
  for (let day = 8; day <= 30; day++) {
    daily.push({ date: `2026-11-${String(day).padStart(2, "0")}`, total_balance: 0 });
  }
  for (let day = 1; day <= 6; day++) {
    daily.push({ date: `2026-12-0${day}`, total_balance: null });
  }
  daily.push({ date: START, total_balance: "2500.00" });
  daily.push({ date: "2026-12-08", total_balance: "" });
  const rows = api.safeToMoveRowsFromDaily(daily, START);
  assert.deepStrictEqual(rows, [{ date: START, balance: 2500 }]);
  assert.deepStrictEqual(seriesFor(rows), [1500]);
}

{
  const rows = api.safeToMoveRowsFromDaily(
    [
      { date: "2026-12-07", total_balance: 0 },
      { date: "2026-12-08", total_balance: "0.00" },
    ],
    START
  );
  assert.deepStrictEqual(
    rows.map((row) => row.balance),
    [0, 0]
  );
  assert.deepStrictEqual(seriesFor(rows), [0, 0]);
  const described = api.describeSafeToMove(rows, seriesFor(rows), FLOOR, null);
  assert.strictEqual(described.anyBelowBuffer, true);
  assert.ok(described.summaryLead.includes("below your preferred checking balance"));
  assert.strictEqual(described.summaryNote, "");
}

{
  const rows = [
    { date: "2026-12-07", balance: 5000 },
    { date: "2026-12-08", balance: 1200 },
    { date: "2026-12-20", balance: 4000 },
  ];
  const series = seriesFor(rows);
  assert.deepStrictEqual(series, [200, 200, 3000]);
  const stats = api.summarizeSafeToMove(series);
  assert.strictEqual(stats.most, 3000);
  assert.strictEqual(stats.least, 200);
  assert.strictEqual(stats.average, (200 + 200 + 3000) / 3);
  assert.strictEqual(stats.count, 3);
  const described = api.describeSafeToMove(rows, series, FLOOR, null);
  assert.strictEqual(described.summaryLead, "Extra cash stays available through this range.");
  assert.deepStrictEqual(described.annotations, []);
}

{
  const rows = [
    { date: "2026-12-07", balance: 5000 },
    { date: "2026-12-08", balance: 800 },
    { date: "2026-12-15", balance: 4000 },
  ];
  const series = seriesFor(rows);
  assert.deepStrictEqual(series, [0, 0, 3000]);
  const described = api.describeSafeToMove(rows, series, FLOOR, { description: "Paycheck" });
  assert.strictEqual(described.anyBelowBuffer, true);
  assert.ok(described.summaryLead.includes("Dec 8"));
  assert.strictEqual(described.recoveryLine, "Extra cash becomes available after your Dec 15 paycheck.");
  assert.deepStrictEqual(described.annotations, []);
}

{
  const rows = [
    { date: "2026-12-07", balance: 1800 },
    { date: "2026-12-10", balance: 1000 },
    { date: "2026-12-18", balance: 2600 },
  ];
  const series = seriesFor(rows);
  assert.deepStrictEqual(series, [0, 0, 1600]);
  const described = api.describeSafeToMove(rows, series, FLOOR, { description: "Bonus" });
  assert.strictEqual(described.anyBelowBuffer, false);
  assert.strictEqual(described.summaryLead, "No extra cash available to move on Dec 7.");
  assert.ok(described.summaryNote.includes("does not mean your account is empty"));
  assert.strictEqual(described.recoveryLine, "Extra cash becomes available after Bonus on Dec 18.");
  assert.strictEqual(described.annotations[0].label, "No extra cash");
  assert.strictEqual(described.annotations[0].kind, "neutral");
}

{
  const stats = api.summarizeSafeToMove([1500, null, 500]);
  assert.strictEqual(stats.most, 1500);
  assert.strictEqual(stats.least, 500);
  assert.strictEqual(stats.average, 1000);
  assert.strictEqual(stats.count, 2);
}

assert.strictEqual(
  api.safeToMoveRecoveryLine("2026-12-15", { description: "Salary" }),
  "Extra cash becomes available after your Dec 15 paycheck."
);
assert.ok(reportsHtml.includes("See how much extra cash you could move out of checking while maintaining your preferred balance through the selected date."));
assert.ok(!reportsHtml.includes("maintaining your preferred balance.</p>"));
assert.ok(app.includes("Most available to move"));
assert.ok(app.includes("Least available to move"));
assert.ok(app.includes("Average available to move"));
assert.ok(!app.includes("Highest safe to move"));
assert.ok(!app.includes("return 0;\n    return Math.max(0, projectedBalance - floor);"));

const rangeApi = new Function(
  `${sliceFn("toISODate")}
   ${sliceFn("isoAtNoon")}
   ${sliceFn("isoAddDays")}
   ${sliceFn("normalizeIsoDate")}
   ${sliceFn("formatChartRangeLongLabel")}
   ${sliceFn("reportsBalanceSeriesFromCalendarDays")}
   ${sliceFn("calendarMonthDailyDays")}
   ${sliceFn("reportsLoadIsCurrent")}
   ${sliceFn("safeToMoveHorizonNote")}
   return {
     reportsBalanceSeriesFromCalendarDays,
     calendarMonthDailyDays,
     reportsLoadIsCurrent,
     safeToMoveHorizonNote,
     formatChartRangeLongLabel,
   };`
)();

const calendarDays = [
  { date: "2026-12-07", end: "5000.00", tx_net: "-250.00", verified: false },
  { date: "2026-12-08", end: "1200.00", tx_net: "-3800.00", verified: true, verified_amount: "1200.00" },
  { date: "2026-12-09", end: "400.00", tx_net: "-800.00", verified: false },
];

function availableOn(startIso, endIso, earliest) {
  const series = rangeApi.reportsBalanceSeriesFromCalendarDays(calendarDays, startIso, endIso, earliest);
  const amounts = api.computeSafeToTransferSeries(series, FLOOR);
  return { series, amounts };
}

{
  const day = availableOn("2026-12-07", "2026-12-07", "2026-12-07");
  assert.strictEqual(day.series.length, 1);
  assert.strictEqual(day.series[0].total_balance, 5000);
  assert.strictEqual(day.series[0].net_cashflow, -250);
  assert.deepStrictEqual(day.amounts, [4000]);
  const withNextBill = availableOn("2026-12-07", "2026-12-08", "2026-12-07");
  assert.strictEqual(withNextBill.series[1].total_balance, 1200);
  assert.strictEqual(withNextBill.series[1].total_balance, Number(calendarDays[1].verified_amount));
  assert.deepStrictEqual(withNextBill.amounts, [200, 200]);
  const extended = availableOn("2026-12-07", "2026-12-09", "2026-12-07");
  assert.deepStrictEqual(extended.amounts, [0, 0, 0]);
  const shortened = availableOn("2026-12-07", "2026-12-07", "2026-12-07");
  assert.deepStrictEqual(shortened.amounts, [4000]);
  assert.ok(shortened.amounts[0] > withNextBill.amounts[0]);
}

{
  const established = availableOn("2026-12-07", "2026-12-08", "2026-10-01");
  const newer = availableOn("2026-11-08", "2026-12-08", "2026-12-07");
  assert.deepStrictEqual(
    newer.series.map((row) => [row.date, row.total_balance]),
    established.series.map((row) => [row.date, row.total_balance])
  );
  assert.deepStrictEqual(newer.amounts, [200, 200]);
  const beforeStart = rangeApi.reportsBalanceSeriesFromCalendarDays(
    [{ date: "2026-11-08", end: "", tx_net: "0" }, { date: "2026-12-07", end: "0.00", tx_net: "5" }, { date: "2026-12-08", end: "nope", tx_net: "1" }],
    "2026-11-08",
    "2026-12-08",
    "2026-12-07"
  );
  assert.deepStrictEqual(beforeStart.map((row) => [row.date, row.total_balance]), [["2026-12-07", 0]]);
}

{
  assert.strictEqual(rangeApi.calendarMonthDailyDays(null), null);
  assert.strictEqual(rangeApi.calendarMonthDailyDays({ daily: [{ total_balance: 0 }] }), null);
  assert.strictEqual(rangeApi.calendarMonthDailyDays({ days: "5000" }), null);
  assert.deepStrictEqual(rangeApi.calendarMonthDailyDays({ days: [] }), []);
  const endLabel = rangeApi.formatChartRangeLongLabel("2026-12-07");
  assert.strictEqual(
    rangeApi.safeToMoveHorizonNote("2026-12-07"),
    `Expenses after ${endLabel} are not included. Select a longer date range to account for upcoming expenses further out.`
  );
  assert.ok(!rangeApi.safeToMoveHorizonNote("2026-12-07").toLowerCase().includes("indefinitely"));
}

{
  let gen = 0;
  const failed = ++gen;
  const retried = ++gen;
  assert.strictEqual(rangeApi.reportsLoadIsCurrent(failed, gen), false);
  assert.strictEqual(rangeApi.reportsLoadIsCurrent(retried, gen), true);
  const newerRange = ++gen;
  assert.strictEqual(rangeApi.reportsLoadIsCurrent(retried, gen), false);
  assert.strictEqual(rangeApi.reportsLoadIsCurrent(newerRange, gen), true);
}

{
  const refresh = sliceFn("refreshProjectionChart");
  const load = sliceFn("loadReportsAuthoritativeBalanceSeries");
  const risk = sliceFn("loadRiskCalendarDailyForMonth");
  const riskRefresh = sliceFn("refreshRiskCalendarMonth");
  const unavailable = sliceFn("showReportsAuthoritativeBalancesUnavailable");
  const panels = sliceFn("renderReportsOperationalPanels");
  const action = sliceFn("renderRiskHeatmapActionPanel");
  assert.ok(!refresh.includes("/projection"), "balance refresh does not fall back to /projection");
  assert.ok(!load.includes("/projection"), "balance load does not call /projection");
  assert.ok(!risk.includes("/projection"), "risk calendar does not fall back to /projection");
  assert.ok(!risk.includes("total_balance ?? 0"));
  assert.ok(refresh.includes("reportsLoadIsCurrent"));
  assert.ok(refresh.includes("showReportsAuthoritativeBalancesUnavailable"));
  assert.ok(refresh.includes('const mode = calendarMode?.value || "both"'));
  assert.ok(!refresh.includes("incomeExpense"));
  assert.ok(!refresh.includes("txnBreakdown"));
  assert.ok(load.includes("requestCalendarMonthDaily(fid, mode, ym)"));
  assert.ok(load.includes("calendarMonthDailyDays"));
  assert.ok(risk.includes("calendarMonthDailyDays"));
  assert.ok(riskRefresh.includes("reportsLoadIsCurrent"));
  assert.ok(riskRefresh.includes("showReportsRiskUnavailable"));
  assert.ok(unavailable.includes("Forecast unavailable"));
  assert.ok(unavailable.includes("Try again"));
  assert.ok(unavailable.includes('action: "retry"'));
  assert.ok(panels.includes("renderReportsObligations()"));
  assert.ok(panels.includes("balancesUnavailable: true"));
  assert.ok(!action.includes("total_balance ?? 0"));
  assert.ok(action.includes("riskHeatmapDayBalance"));
}

{
  const desc = "See how much extra cash you could move out of checking while maintaining your preferred balance through the selected date.";
  const pages = ["reports/index.html", "calendar/index.html", "transactions/index.html", "settings/index.html"];
  if (fs.existsSync(path.join(__dirname, "reimbursements/index.html"))) pages.push("reimbursements/index.html");
  for (const page of pages) {
    const html = fs.readFileSync(path.join(__dirname, page), "utf8");
    assert.ok(html.includes(desc), page);
    assert.ok(html.includes('id="reportsSafeTransferRange"'), page);
    assert.ok(html.includes('id="reportsSafeTransferHorizonNote"'), page);
    assert.ok(!html.includes("maintaining your preferred balance.</p>"), page);
    const safeStart = html.indexOf('id="reportSafeTransfer"');
    const safeEnd = html.indexOf('id="reportRiskHeatmap"', safeStart);
    const safe = html.slice(safeStart, safeEnd);
    assert.ok(safe.includes('data-safe-to-move-toolbar="1"'), page);
    assert.ok(safe.includes('data-safe-days="30"'), page);
    assert.ok(safe.includes('data-safe-days="60"'), page);
    assert.ok(safe.includes('data-safe-days="90"'), page);
    assert.ok(safe.includes('data-safe-days="custom"'), page);
    assert.ok(safe.includes('id="safeChartStart"'), page);
    assert.ok(safe.includes('id="safeChartEnd"'), page);
    assert.ok(!safe.includes("data-report-days"), page);
  }
  const safeRefresh = sliceFn("refreshSafeToMove");
  assert.ok(safeRefresh.includes("loadReportsAuthoritativeBalanceSeries"));
  assert.ok(safeRefresh.includes("reportsLoadIsCurrent"));
  assert.ok(safeRefresh.includes("showSafeToMoveUnavailable"));
  assert.ok(!safeRefresh.includes("writeReportsRangePref"));
  assert.ok(!safeRefresh.includes("/projection"));
  const safeEnsure = sliceFn("ensureSafeToMoveOpeningRange");
  assert.ok(safeEnsure.includes("chooseSafeToMoveOpeningRange"));
  assert.ok(safeEnsure.includes("readSafeToMoveRangePref"));
  assert.ok(!safeEnsure.includes("readReportsRangePref"));
  assert.ok(!safeEnsure.includes("chartStart"));
  const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
  assert.ok(/\.reports-safe-horizon__note\{[^}]*white-space:\s*normal/.test(css));
  assert.ok(/@media \(max-width: 900px\)\{[^]*?\.reports-safe-horizon__note\{[^}]*white-space:\s*normal/.test(css));
}

console.log("reports safe to move ok");
