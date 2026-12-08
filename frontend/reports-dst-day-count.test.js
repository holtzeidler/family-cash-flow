// Inclusive day counts for report ranges must use calendar days, never elapsed hours, so spring-forward
// (23h day) and fall-back (25h day) transitions cannot change the selected range, its displayed day
// count, or the chart coverage. Runs the real app.js helpers under several time zones.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");

const ZONES = [
  "America/Chicago", // the owner's zone: spring 2026-03-08, fall 2026-11-01
  "America/New_York",
  "America/Los_Angeles",
  "America/Phoenix", // no DST
  "Europe/London", // spring 2026-03-29, fall 2026-10-25
  "Australia/Sydney", // southern hemisphere: spring-forward in October, fall-back in April
  "UTC",
];

if (!process.env.BW_DST_CHILD) {
  ZONES.forEach(function (tz) {
    const r = spawnSync(process.execPath, [__filename], {
      env: Object.assign({}, process.env, { TZ: tz, BW_DST_CHILD: "1" }),
      encoding: "utf8",
    });
    if (r.status !== 0) {
      process.stderr.write(`[${tz}]\n${r.stdout}${r.stderr}`);
      process.exit(r.status || 1);
    }
  });
  console.log("reports-dst-day-count.test.js ok (" + ZONES.length + " time zones)");
  process.exit(0);
}

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

const chartStart = { value: "" };
const api = new Function(
  "chartStart",
  `${["toISODate", "isoAtNoon", "isoAddDays", "daysInclusiveBetween", "chartRangeEndIso", "getYtdDaysFromChartStart"]
    .map(sliceFn)
    .join("\n")}
   return { toISODate, isoAddDays, daysInclusiveBetween, chartRangeEndIso, getYtdDaysFromChartStart };`
)(chartStart);

// Reference: pure UTC calendar arithmetic, independent of the local zone.
function utcDay(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d) / 864e5;
}
function utcIso(dayNumber) {
  return new Date(dayNumber * 864e5).toISOString().slice(0, 10);
}
function utcInclusive(a, b) {
  return utcDay(b) - utcDay(a) + 1;
}

// 1. Known transitions: ranges that start before, end after, or sit exactly on a transition day.
const cases = [
  ["2026-03-01", "2026-03-30", 30], // spans US spring-forward (Mar 8)
  ["2026-03-08", "2026-03-08", 1], // the 23-hour day itself
  ["2026-03-07", "2026-03-09", 3],
  ["2026-03-08", "2026-04-06", 30],
  ["2026-02-20", "2026-05-20", 90],
  ["2026-10-20", "2026-11-18", 30], // spans US fall-back (Nov 1)
  ["2026-11-01", "2026-11-01", 1], // the 25-hour day itself
  ["2026-10-31", "2026-11-02", 3],
  ["2026-09-15", "2026-12-13", 90],
  ["2026-01-01", "2026-12-31", 365], // whole year, both transitions
  ["2026-03-29", "2026-03-29", 1], // EU spring
  ["2026-10-25", "2026-10-25", 1], // EU fall
];
cases.forEach(function ([start, end, expected]) {
  assert.strictEqual(api.daysInclusiveBetween(start, end), expected, `${start}..${end}`);
  assert.strictEqual(utcInclusive(start, end), expected, `reference ${start}..${end}`);
});

// 2. Every start date over two years x the 30/60/90 presets (+ other common spans):
//    end date = start + (n-1) calendar days, and the displayed count round-trips to n.
const spans = [1, 2, 7, 30, 60, 90, 183, 365];
for (let day = utcDay("2026-01-01"); day <= utcDay("2027-12-31"); day++) {
  const start = utcIso(day);
  spans.forEach(function (n) {
    const end = api.chartRangeEndIso(start, n);
    assert.strictEqual(end, utcIso(day + n - 1), `end for ${start} + ${n} days`);
    assert.strictEqual(api.daysInclusiveBetween(start, end), n, `count for ${start}..${end}`);
  });
}

// 3. Custom ranges: any start/end pair around the transitions matches calendar math.
const anchors = ["2026-03-08", "2026-03-29", "2026-04-05", "2026-10-25", "2026-11-01", "2027-03-14", "2027-11-07"];
anchors.forEach(function (anchor) {
  const base = utcDay(anchor);
  for (let before = -45; before <= 45; before += 3) {
    for (let length = 0; length <= 120; length += 7) {
      const start = utcIso(base + before);
      const end = utcIso(base + before + length);
      assert.strictEqual(api.daysInclusiveBetween(start, end), length + 1, `custom ${start}..${end}`);
    }
  }
});

// 4. Invalid input and reversed ranges keep their old fallback of 1 day.
assert.strictEqual(api.daysInclusiveBetween("", "2026-03-10"), 1);
assert.strictEqual(api.daysInclusiveBetween("2026-03-10", "nope"), 1);
assert.strictEqual(api.daysInclusiveBetween("2026-03-10", "2026-03-01"), 1);

// 5. Year-to-date preset length (start .. Dec 31) is calendar based too.
["2026-01-01", "2026-03-08", "2026-03-09", "2026-06-15", "2026-10-31", "2026-11-01", "2026-12-31"].forEach(function (start) {
  chartStart.value = start;
  const year = start.slice(0, 4);
  assert.strictEqual(api.getYtdDaysFromChartStart(), utcInclusive(start, `${year}-12-31`), `YTD from ${start}`);
});
chartStart.value = "";
assert.strictEqual(api.getYtdDaysFromChartStart(), 365);

console.log(`[${process.env.TZ}] ok`);
