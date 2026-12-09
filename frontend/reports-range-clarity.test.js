const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

const api = new Function(
  `${sliceFn("isoAtNoon")}
   ${sliceFn("isoAddDays")}
   ${sliceFn("daysInclusiveBetween")}
   ${sliceFn("describeReportsRange")}
   ${sliceFn("reportsBufferState")}
   return { describeReportsRange, reportsBufferState };`
)();

const TODAY = "2026-12-08";

// Direction comes from the dates alone: presets, hand-edited From dates and custom ranges agree.
{
  const d = api.describeReportsRange;
  assert.deepStrictEqual(d("2026-10-10", TODAY, TODAY), { direction: "past", label: "Past 60 days" });
  assert.deepStrictEqual(d("2026-11-09", TODAY, TODAY), { direction: "past", label: "Past 30 days" });
  assert.deepStrictEqual(d(TODAY, "2027-01-06", TODAY), { direction: "forward", label: "Next 30 days" });
  assert.deepStrictEqual(d("2026-12-20", "2027-01-18", TODAY), { direction: "forward", label: "Upcoming 30 days" });
  assert.deepStrictEqual(d("2026-10-01", "2026-10-31", TODAY), { direction: "past", label: "Past dates (31 days)" });
  assert.deepStrictEqual(d("2026-11-20", "2027-01-18", TODAY), {
    direction: "mixed",
    label: "Past and upcoming dates (60 days)",
  });
  assert.deepStrictEqual(d(TODAY, TODAY, TODAY), { direction: "today", label: "Today" });
  assert.strictEqual(d("", TODAY, TODAY).label, "");
  assert.strictEqual(d(TODAY, "2026-12-01", TODAY).label, "");
}

// Lowest balance against the preferred buffer, in whole cents.
{
  const s = api.reportsBufferState;
  assert.strictEqual(s(-0.01, 1200), "negative");
  assert.strictEqual(s(-152, null), "negative");
  assert.strictEqual(s(0, 1200), "below");
  assert.strictEqual(s(1199.99, 1200), "below");
  assert.strictEqual(s(1200, 1200), "at");
  assert.strictEqual(s(1200.004, 1200), "at");
  assert.strictEqual(s(1200.01, 1200), "above");
  assert.strictEqual(s(3976, 1200), "above");
  assert.strictEqual(s(0, null), "zero");
  assert.strictEqual(s(0, 0), "zero");
  assert.strictEqual(s(25, 0), "above_zero");
  assert.strictEqual(s(25, undefined), "above_zero");
  assert.strictEqual(s("not a number", 100), "");
}

// Button labels name the direction on every page that carries the report controls.
const pages = ["reports", "calendar", "transactions", "settings", "reimbursements"].filter((p) =>
  fs.existsSync(path.join(__dirname, p, "index.html"))
);
assert.ok(pages.length >= 4);
for (const page of pages) {
  const raw = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
  // The direction word sits in its own span so very narrow phones can hide it visually; it is still the label.
  assert.strictEqual((raw.match(/<span class="reports-horizon__dir">(Next|Past) <\/span>\d+ days<\/button>/g) || []).length, 12, `${page}: every preset names its direction`);
  const html = raw.replace(/<span class="reports-horizon__dir">(Next|Past) <\/span>/g, "$1 ");
  for (const n of [30, 60, 90]) {
    // Balance Trendline looks ahead; Income vs. Expense and Transaction Breakdown look back.
    const past = new RegExp(`data-report-days="${n}">Past ${n} days</button>`, "g");
    assert.strictEqual((html.match(past) || []).length, 2, `${page}: Past ${n} days on the two historical reports`);
    const next = new RegExp(`data-report-days="${n}">Next ${n} days</button>`, "g");
    assert.strictEqual((html.match(next) || []).length, 1, `${page}: Next ${n} days on the Balance Trendline`);
    assert.ok(html.includes(`data-safe-days="${n}">Next ${n} days</button>`), `${page}: Next ${n} days`);
    assert.ok(
      !new RegExp(`data-(report|safe)-days="${n}">${n} days<`).test(html),
      `${page}: no bare "${n} days" Reports button`
    );
  }
  assert.ok(!/aria-label="(Forecast|Report) horizon"/.test(html), `${page}: past ranges are not a forecast horizon`);
  assert.ok(html.includes('aria-label="Safe to Move date range"'), page);
}

// Range lines show the direction plus the exact dates, including the new-customer forward default.
assert.ok(sliceFn("paintReportsRangeLine").includes("describeReportsRange"));
assert.ok(sliceFn("paintReportsRangeLine").includes("reports-range-meta__dates"));
assert.ok(sliceFn("syncChartRangeDisplay").includes("paintReportsRangeLine"));
assert.ok(sliceFn("syncSafeToMoveHorizon").includes("paintReportsRangeLine"));
assert.ok(
  /\.reports-range-meta__dates\{\s*display:\s*none/.test(css.replace(/\s+/g, " ").replace(/ \{/g, "{")) ||
    /reports-range-meta__dates\s*\{\s*display:\s*none/.test(css),
  "custom hides only the repeated dates"
);
assert.ok(!/data-report-days="custom"\]\.is-active\)\s*\.reports-range-meta\s*\{/.test(css), "direction label stays visible");

// A preset stays lit only while it still describes the range.
{
  const sync = sliceFn("syncReportsPresetHighlight");
  assert.ok(sync.includes("endIso === todayIso"));
  const safe = sliceFn("syncSafeToMovePresetHighlight");
  assert.ok(safe.includes("forwardReportsRange"));
}

// Mobile labels wrap instead of overflowing.
assert.ok(
  /body\[data-bw-view="reports"\] \.reports-horizon__btn\{[^}]*white-space:\s*normal/.test(css.replace(/\s+/g, " ").replace(/\{ /g, "{")),
  "mobile preset buttons wrap"
);

// Balance Trendline wording: preferred buffer, five compact summary cards, no scope sentence or status card.
{
  const legend = sliceFn("renderReportsBalanceLegend");
  assert.ok(!/minimum/i.test(legend), "legend has no minimum balance wording");
  for (const text of ["Lowest Balance", "First Below Buffer", "First Negative Balance", "Largest Outflow", "Preferred Buffer"]) {
    assert.ok(legend.includes(text), `legend: ${text}`);
  }
  for (const text of ["not your whole forecast", "Status in range", "Above your buffer", "Negative balance projected", "your saved buffer"]) {
    assert.ok(!legend.includes(text), `legend no longer says: ${text}`);
  }
  assert.ok(!app.includes("Near minimum balance\";\n    statusSub"), "old status copy removed");
  assert.ok(app.includes("`Preferred buffer $${formatChartMoneyShort(floor)}`"), "chart line label");
  assert.ok(app.includes("` Preferred buffer $${fmtMoney(ctx.parsed.y)}`"), "chart tooltip");
  const insights = sliceFn("buildCashInsightsForSurface");
  assert.ok(insights.includes('const floorTerm = "preferred buffer";'));
  assert.ok(!/\$\{fmtMoney\(floor\)\} minimum balance/.test(insights), "insight copy uses floorTerm");
}

console.log("reports-range-clarity.test.js passed");
