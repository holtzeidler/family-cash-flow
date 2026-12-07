const assert = require("assert");
const {
  CFF_DEFAULT_RANGE,
  CFF_COLLAPSED_KEY,
  cffAddDays,
  cffAddMonths,
  cffNormalizeRangeKey,
  cffLoadingMessage,
  cffCacheRangeToken,
  cffValidateCustomRange,
  cffFormatAppliedRange,
  cffRangeForPreset,
  cffPointsFromRows,
  cffSummarizePoints,
  cffFormatMoney,
  cffLowestMarkerColor,
  cffEnsureFinalAxisTick,
  cffReadCollapsedPreference,
  cffWriteCollapsedPreference,
} = require("./cash-flow-forecast-chart.js");

assert.strictEqual(cffAddDays("2026-12-31", 1), "2027-01-01");
assert.strictEqual(cffAddDays("2028-02-28", 1), "2028-02-29");
assert.strictEqual(cffAddMonths("2026-12-01", 6), "2027-06-01");
assert.strictEqual(cffAddMonths("2026-01-31", 1), "2026-02-28");
assert.strictEqual(cffAddMonths("2024-01-31", 1), "2024-02-29");
assert.strictEqual(cffNormalizeRangeKey("nope"), CFF_DEFAULT_RANGE);
assert.strictEqual(cffNormalizeRangeKey("1y"), "1y");
assert.strictEqual(cffNormalizeRangeKey("custom"), "custom");
assert.strictEqual(cffRangeForPreset("2026-12-07", "custom").key, "custom");
assert.strictEqual(cffRangeForPreset("2026-12-07", "custom").startIso, "");
assert.notStrictEqual(cffLoadingMessage("custom"), cffLoadingMessage("30d"));
assert.strictEqual(cffLoadingMessage("custom"), "Updating forecast…");
assert.strictEqual(cffCacheRangeToken("nope"), "30d");
assert.strictEqual(cffCacheRangeToken("custom", "2026-12-07", "2026-12-07"), "custom|2026-12-07|2026-12-07");
assert.notStrictEqual(
  cffCacheRangeToken("custom", "2026-12-07", "2026-12-08"),
  cffCacheRangeToken("custom", "2026-12-07", "2027-01-05")
);

const horizonToday = "2026-12-07";
const horizon = cffRangeForPreset(horizonToday, "1y");
assert.strictEqual(horizon.endIso, "2027-12-06");
assert.deepStrictEqual(cffValidateCustomRange(horizonToday, horizonToday, horizonToday), {
  ok: true,
  startIso: horizonToday,
  endIso: horizonToday,
  horizonStart: horizonToday,
  horizonEnd: horizon.endIso,
});
assert.strictEqual(cffValidateCustomRange(horizonToday, "2026-12-31", "2027-01-02").ok, true);
assert.strictEqual(cffValidateCustomRange(horizonToday, "2027-02-28", "2027-03-01").ok, true);
assert.strictEqual(cffValidateCustomRange(horizonToday, horizon.endIso, horizon.endIso).ok, true);
assert.strictEqual(cffValidateCustomRange(horizonToday, "2026-12-06", horizonToday).ok, false);
assert.strictEqual(cffValidateCustomRange(horizonToday, horizonToday, "2027-12-07").ok, false);
assert.strictEqual(cffValidateCustomRange(horizonToday, "2027-01-05", "2027-01-04").ok, false);
assert.strictEqual(cffValidateCustomRange(horizonToday, "", horizonToday).ok, false);
assert.strictEqual(cffFormatAppliedRange(horizonToday, horizonToday), "Dec 7, 2026");
assert.strictEqual(cffFormatAppliedRange("2026-12-31", "2027-01-01"), "Dec 31, 2026 – Jan 1, 2027");

const yearRows = new Map();
for (let i = 0; i < 365; i++) {
  const iso = cffAddDays(horizonToday, i);
  yearRows.set(iso, { end: i === 10 ? 50 : 2000 - i });
}
const full = cffSummarizePoints(cffPointsFromRows(yearRows, horizonToday, horizon.endIso));
const oneDay = cffSummarizePoints(cffPointsFromRows(yearRows, "2027-03-01", "2027-03-01"));
const slice = cffSummarizePoints(cffPointsFromRows(yearRows, "2027-03-01", "2027-03-15"));
assert.strictEqual(oneDay.ending, oneDay.lowest);
assert.strictEqual(oneDay.endingDate, "2027-03-01");
assert.strictEqual(full.lowestDate, "2026-12-17");
assert.strictEqual(slice.endingDate, "2027-03-15");
assert.notStrictEqual(slice.lowestDate, full.lowestDate);
assert.ok(slice.lowestDate >= "2027-03-01" && slice.lowestDate <= "2027-03-15");
assert.strictEqual(cffLoadingMessage("6m"), "Loading 6-month forecast…");
assert.strictEqual(cffLoadingMessage("1y"), "Loading 1-year forecast…");
assert.strictEqual(cffLoadingMessage("30d"), "Loading 30-day forecast…");
assert.strictEqual(cffLoadingMessage("90d"), "Loading 90-day forecast…");
assert.strictEqual(cffLoadingMessage("nope"), "Loading 30-day forecast…");

const today = "2026-12-01";
const r30 = cffRangeForPreset(today, "30d");
assert.deepStrictEqual(r30, {
  key: "30d",
  label: "30 days",
  startIso: "2026-12-01",
  endIso: "2026-12-30",
});
const r90 = cffRangeForPreset(today, "90d");
assert.strictEqual(r90.startIso, "2026-12-01");
assert.strictEqual(r90.endIso, "2027-02-28");
const r6 = cffRangeForPreset(today, "6m");
assert.strictEqual(r6.startIso, "2026-12-01");
assert.strictEqual(r6.endIso, "2027-05-31");
const r1 = cffRangeForPreset(today, "1y");
assert.strictEqual(r1.startIso, "2026-12-01");
assert.strictEqual(r1.endIso, "2027-11-30");

// Leap-year / month-end boundaries for 6m and 1y
assert.strictEqual(cffRangeForPreset("2024-02-29", "6m").endIso, "2024-08-28");
assert.strictEqual(cffRangeForPreset("2024-02-29", "1y").endIso, "2025-02-27");

const rows = new Map([
  ["2026-12-01", { end: 1000 }],
  ["2026-12-02", { end: 800 }],
  ["2026-12-03", { end: -50 }],
  ["2026-12-04", { end: 200 }],
  ["2026-12-05", { end: null }],
]);
const points = cffPointsFromRows(rows, "2026-12-01", "2026-12-05");
assert.deepStrictEqual(
  points.map((p) => p.date),
  ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
);
const summary = cffSummarizePoints(points);
assert.strictEqual(summary.ending, 200);
assert.strictEqual(summary.endingDate, "2026-12-04");
assert.strictEqual(summary.lowest, -50);
assert.strictEqual(summary.lowestDate, "2026-12-03");
assert.strictEqual(summary.hasNegative, true);
assert.strictEqual(summary.crossesOrTouchesZero, true);

assert.strictEqual(cffFormatMoney(-1250.4), "−$1,250");
assert.strictEqual(cffFormatMoney(99.6), "$100");

assert.ok(cffLowestMarkerColor(540).includes("180, 120, 20"), "non-negative low uses caution amber");
assert.ok(cffLowestMarkerColor(0).includes("180, 120, 20"), "zero low uses caution amber");
assert.ok(cffLowestMarkerColor(-1).includes("167, 55, 68"), "negative low uses danger red");

assert.deepStrictEqual(cffEnsureFinalAxisTick([0, 5, 10, 15, 20, 25], 29), [0, 5, 10, 15, 20, 25, 29]);
assert.deepStrictEqual(cffEnsureFinalAxisTick([0, 5, 10, 15, 20, 28], 29), [0, 5, 10, 15, 20, 29]);
assert.deepStrictEqual(cffEnsureFinalAxisTick([0, 10, 20, 29], 29), [0, 10, 20, 29]);

const mem = {
  _d: {},
  getItem(k) {
    return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null;
  },
  setItem(k, v) {
    this._d[k] = String(v);
  },
};
assert.strictEqual(cffReadCollapsedPreference(mem), false);
cffWriteCollapsedPreference(true, mem);
assert.strictEqual(mem.getItem(CFF_COLLAPSED_KEY), "1");
assert.strictEqual(cffReadCollapsedPreference(mem), true);
cffWriteCollapsedPreference(false, mem);
assert.strictEqual(cffReadCollapsedPreference(mem), false);

console.log("cash-flow-forecast-chart.test.js: ok");
