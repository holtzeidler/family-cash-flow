// Balance Trendline: five compact summary cards, one source for card and chart annotations, no repeated text.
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

let storedBuffer = null;
const legendEl = { innerHTML: "" };
const api = new Function(
  "storedBufferRef",
  "legendEl",
  `const document = { getElementById: (id) => (id === "reportsBalanceLegend" ? legendEl : null) };
   function readStoredMinBalanceThresholdForReports() { return storedBufferRef.value; }
   ${["escapeHtml", "normalizeIsoDate", "fmtMoney", "fmtMonthDay", "fmtDateMedDisplay", "daysInclusiveBetween", "reportsBufferState", "reportsExtremeNetIndex", "buildReportsBalanceSummary", "reportsSummaryMoney", "renderReportsBalanceLegend"].map(sliceFn).join("\n")}
   return { buildReportsBalanceSummary, reportsExtremeNetIndex, renderReportsBalanceLegend, reportsSummaryMoney };`
)({ get value() { return storedBuffer; } }, legendEl);

const iso = (n) => {
  const d = new Date(Date.UTC(2027, 0, 1 + n));
  return d.toISOString().slice(0, 10);
};
const days = (n, start = 0) => Array.from({ length: n }, (_, i) => iso(start + i));

function render(dates, values, nets, buffer) {
  storedBuffer = buffer;
  const daily = dates.map((d, i) => ({ date: d, total_balance: values[i], net_cashflow: nets[i] }));
  api.renderReportsBalanceLegend(daily, dates, values);
  const html = legendEl.innerHTML;
  const cards = [...html.matchAll(/<div class="reports-kpi([^"]*)">\s*<div class="reports-kpi__label">([^<]*)<\/div>\s*<div class="reports-kpi__value">([^<]*)<\/div>\s*<div class="reports-kpi__sub">([^<]*)<\/div>/g)].map(
    (m) => ({ cls: m[1].trim(), label: m[2], value: m[3], sub: m[4] })
  );
  return { html, cards };
}

const LABELS = ["Lowest Balance", "First Below Buffer", "First Negative Balance", "Largest Outflow", "Preferred Buffer"];

// Multiple negative stretches, the user's illustrative 60-day shape.
{
  const dates = days(6);
  const values = [3000, 1098, -152, -10209.64, 800, -300];
  const nets = [0, -1902, -1250.5, -21694.6, 2000, -1100];
  const { cards, html } = render(dates, values, nets, 1200);
  assert.deepStrictEqual(cards.map((c) => c.label), LABELS, "five cards in order");
  assert.deepStrictEqual(cards[0].value, "−$10,209.64");
  assert.strictEqual(cards[0].sub, "Jan 4");
  assert.ok(cards[0].cls.includes("reports-kpi--risk"));
  assert.strictEqual(cards[1].value, "$1,098.00");
  assert.strictEqual(cards[1].sub, "Jan 2");
  assert.ok(cards[1].cls.includes("reports-kpi--warn"));
  assert.strictEqual(cards[2].value, "−$152.00", "first negative, not the later ones");
  assert.strictEqual(cards[2].sub, "Jan 3");
  assert.ok(cards[2].cls.includes("reports-kpi--risk"));
  assert.strictEqual(cards[3].value, "−$21,694.60");
  assert.strictEqual(cards[3].sub, "Jan 4");
  assert.strictEqual(cards[4].value, "$1,200.00");
  assert.strictEqual(cards[4].sub, "", "buffer shows an amount only");
  assert.ok(!/in range|saved buffer|Status/i.test(html), "no redundant card text");
}

// Healthy balances stay calm: no warning classes, "None" for the two shortfall cards.
{
  const { cards } = render(days(4), [5000, 4800, 5200, 5100], [0, -200, 400, -100], 1200);
  assert.strictEqual(cards[0].value, "$4,800.00");
  assert.ok(!/risk|warn/.test(cards[0].cls));
  assert.strictEqual(cards[1].value, "None");
  assert.strictEqual(cards[2].value, "None");
  assert.ok(!/risk|warn/.test(cards[1].cls + cards[2].cls));
  assert.strictEqual(cards[3].value, "−$200.00");
}

// Below the buffer but never negative.
{
  const { cards } = render(days(3), [2000, 900, 1500], [0, -1100, 600], 1200);
  assert.ok(cards[0].cls.includes("reports-kpi--warn"));
  assert.strictEqual(cards[1].value, "$900.00");
  assert.strictEqual(cards[2].value, "None");
  assert.ok(!cards[2].cls.includes("risk"));
}

// A balance exactly at the buffer is not below it; whole-cent comparison.
{
  const s = api.buildReportsBalanceSummary(days(3), [1200, 1200.004, 1199.99], [0, 0, 0], 1200);
  assert.strictEqual(s.firstBelowBuffer.iso, iso(2), "1199.99 is below 1200.00; 1200.004 rounds to 1200.00");
}

// Already below the buffer / negative on day one: say so, never imply a new shortfall that day.
{
  const { cards } = render(days(3), [-50, -20, 400], [0, 30, 420], 1200);
  assert.strictEqual(cards[1].sub, "Already below at start");
  assert.strictEqual(cards[2].sub, "Already negative at start");
  assert.strictEqual(cards[2].value, "−$50.00");
  const s = api.buildReportsBalanceSummary(days(3), [900, 1500, 1500], [0, 600, 0], 1200);
  assert.strictEqual(s.firstBelowBuffer.atStart, true);
  assert.strictEqual(s.firstNegative, null);
}

// No buffer configured (unset, zero or negative).
for (const buffer of [null, undefined, 0, -5, ""]) {
  const { cards } = render(days(3), [100, -20, 50], [0, -120, 70], buffer);
  assert.strictEqual(cards[1].value, "—", `buffer ${buffer}`);
  assert.strictEqual(cards[1].sub, "No buffer set");
  assert.strictEqual(cards[4].value, "Not set");
  assert.strictEqual(cards[2].value, "−$20.00", "negative still reported without a buffer");
}

// No outflows at all, and unknown day nets.
{
  const { cards } = render(days(3), [100, 200, 300], [0, 100, 100], 50);
  assert.strictEqual(cards[3].value, "None");
  assert.strictEqual(cards[3].sub, "");
  const unknown = render(days(3), [100, 200, 300], [undefined, null, "x"], 50).cards;
  assert.strictEqual(unknown[3].value, "—", "missing nets are not reported as zero outflow");
}

// Unavailable or incomplete data renders nothing instead of guessing.
{
  legendEl.innerHTML = "stale";
  storedBuffer = 1200;
  api.renderReportsBalanceLegend([], [], []);
  assert.strictEqual(legendEl.innerHTML, "");
  assert.strictEqual(api.buildReportsBalanceSummary(days(2), [100, "n/a"], [0, 0], 10), null);
  assert.strictEqual(api.buildReportsBalanceSummary(days(2), [100, null], [0, 0], 10), null);
  assert.strictEqual(api.buildReportsBalanceSummary([], [], [], 10), null);
}

// Long custom historical ranges carry the year; short ranges do not.
{
  const long = days(400, -380);
  const values = long.map((_, i) => (i === 10 ? -75.5 : 2000));
  const nets = long.map((_, i) => (i === 20 ? -3000 : 0));
  const { cards } = render(long, values, nets, 1200);
  assert.ok(/\b\d{4}$/.test(cards[0].sub), `year on long range: ${cards[0].sub}`);
  assert.ok(/\b\d{4}$/.test(cards[3].sub));
  const short = render(days(30), values.slice(0, 30), nets.slice(0, 30), 1200).cards;
  assert.ok(!/\d{4}/.test(short[0].sub));
}

// Card and chart annotation share one day picker; ties keep the earliest day; a single outflow annotation.
{
  const nets = [0, -50, -900, -900, 300, 700, 700];
  assert.strictEqual(api.reportsExtremeNetIndex(nets, "outflow"), 2);
  assert.strictEqual(api.reportsExtremeNetIndex(nets, "inflow"), 5);
  assert.strictEqual(api.reportsExtremeNetIndex([0, 5], "outflow"), -1);
  assert.strictEqual(api.reportsExtremeNetIndex([0, -5], "inflow"), -1);
  const draw = sliceFn("drawProjectionChart");
  assert.ok(draw.includes('reportsExtremeNetIndex(dayNets, "outflow")'));
  assert.ok(draw.includes('reportsExtremeNetIndex(dayNets, "inflow")'));
  assert.ok(draw.includes('caption: "Largest outflow"'));
  assert.ok(draw.includes('caption: "Largest inflow"'));
  assert.ok(!/Heaviest outflow day|Strongest inflow day/.test(app), "old annotation captions are gone");
  assert.ok(!draw.includes(".slice(0, 2)"), "no second outflow annotation");
  assert.ok(app.includes('reportsExtremeNetIndex(netList, "outflow")'), "summary card uses the same picker");
}

// Removed text and cards stay removed; titles and navigation are consistent.
{
  const legend = sliceFn("renderReportsBalanceLegend");
  for (const text of ["Status in range", "not your whole forecast", "reports-kpi-scope", "lowest in range"]) {
    assert.ok(!legend.includes(text), text);
  }
  assert.ok(!app.includes("renderReportsBalanceTakeaway"), "bottom cards no longer rendered");
  assert.ok(!app.includes("reportsBalanceTakeaway"));
  assert.ok(!/reports-chart-explainer|reports-kpi-scope|reports-card__takeaway/.test(css), "dead CSS removed");
  for (const file of ["reports", "calendar", "settings", "transactions"]) {
    const html = fs.readFileSync(path.join(__dirname, file, "index.html"), "utf8");
    assert.ok(html.includes('<h2 class="reports-card__title">Balance Trendline</h2>'), file);
    assert.ok(html.includes('<p class="reports-card__desc">See where your balance is headed.</p>'), file);
    assert.ok(!html.includes("reports-chart-explainer"), file);
    assert.ok(!html.includes("reportsBalanceTakeaway"), file);
    assert.ok(!html.includes("projected checking balance after each bill"), file);
    assert.ok(html.includes('<h2 class="reports-card__title">Income &amp; Expenses</h2>'), file);
    assert.ok(html.includes('<h2 class="reports-card__title">Recurring Expenses</h2>'), file);
  }
  for (const label of ['"Balance Trendline"', '"Income & Expenses"', '"Recurring Expenses"']) {
    assert.ok(app.includes(`label: ${label}`), label);
  }
}

// The preset name is not repeated beside the dates; Custom keeps its description.
{
  const flat = css.replace(/\s+/g, " ");
  assert.ok(/#chartPanel \.reports-range-meta__kind\{ display: none; \}/.test(flat.replace(/ \{/g, "{").replace(/\{ /g, "{ ")) || /#chartPanel \.reports-range-meta__kind ?\{ ?display: ?none/.test(flat));
  assert.ok(/#chartPanel \.reports-chart-toolbar:has\(\.reports-horizon__btn\[data-report-days="custom"\]\.is-active\) \.reports-range-meta__kind ?\{ ?display: ?inline/.test(flat));
}

// Responsive layout: five columns, then three, then two with the last card spanning; no saturated fills.
{
  const flat = css.replace(/\s+/g, " ");
  assert.ok(/\.reports-kpi-strip ?\{ ?display: grid; ?grid-template-columns: repeat\(5, minmax\(0, 1fr\)\)/.test(flat));
  assert.ok(/@media \(max-width: 760px\) ?\{ ?\.reports-kpi-strip ?\{ ?grid-template-columns: repeat\(3/.test(flat));
  assert.ok(/@media \(max-width: 520px\) ?\{ ?\.reports-kpi-strip ?\{ ?grid-template-columns: repeat\(2/.test(flat));
  assert.ok(/\.reports-kpi:last-child:nth-child\(odd\) ?\{ ?grid-column: 1 \/ -1/.test(flat));
  const risk = css.slice(css.indexOf(".reports-kpi--risk{"), css.indexOf(".reports-kpi--risk .reports-kpi__value"));
  assert.ok(!/background/.test(risk), "risk card has no filled background");
  const warn = css.slice(css.indexOf(".reports-kpi--warn{"), css.indexOf(".reports-kpi--warn .reports-kpi__value"));
  assert.ok(!/background/.test(warn), "warn card has no filled background");
}

console.log("reports-balance-summary.test.js passed");
