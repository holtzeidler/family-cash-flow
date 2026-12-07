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
assert.ok(reportsHtml.includes("See how much extra cash you could move out of checking while maintaining your preferred balance."));
assert.ok(app.includes("Most available to move"));
assert.ok(app.includes("Least available to move"));
assert.ok(app.includes("Average available to move"));
assert.ok(!app.includes("Highest safe to move"));
assert.ok(!app.includes("return 0;\n    return Math.max(0, projectedBalance - floor);"));

console.log("reports safe to move ok");
