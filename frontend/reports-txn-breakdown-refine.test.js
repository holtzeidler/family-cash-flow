// Transaction Breakdown: richer stable colors, table swatches, an honest donut total, simpler text.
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

const blockStart = app.indexOf("// Solid brand-friendly categorical colors");
const blockEnd = app.indexOf("/** Chart.js plugin: writes the label and amount");
assert.ok(blockStart > 0 && blockEnd > blockStart, "found color and total helpers");
const api = new Function(
  `${sliceFn("fmtMoney")}
   ${app.slice(blockStart, blockEnd)}
   return { TXN_BREAKDOWN_COLORS, txnBreakdownColorMemory, assignTxnBreakdownColors, txnBreakdownColorKey, txnBreakdownCenterSummary };`
)();

const PALETTE = ["#376B59", "#C89B45", "#527FA5", "#826C9E", "#459D98", "#C17C59", "#85994C", "#9BA7B5"];
assert.deepStrictEqual(api.TXN_BREAKDOWN_COLORS, PALETTE, "brand palette, solid hex colors");
assert.ok(!/rgba/.test(app.slice(blockStart, blockEnd)), "no translucent chart colors");

const rows = (names, base = 1000) => names.map((name, i) => ({ id: i, name, amount: base - i * 10 }));
const key = (level, group, name) => api.txnBreakdownColorKey(level, group, name);

// Distinct colors for up to eight slices, and the same name keeps its color across calls.
{
  const names = ["Transfers", "Home", "Financial", "3rd Party", "Other", "Auto & Transport", "Bills & Utilities", "Kids"];
  const first = api.assignTxnBreakdownColors(rows(names), "groups", "");
  assert.strictEqual(new Set(first.values()).size, 8, "eight rows, eight distinct colors");
  for (const c of first.values()) assert.ok(PALETTE.includes(c));
  // A different date range: fewer rows, different order and amounts.
  const second = api.assignTxnBreakdownColors(
    [{ name: "Kids", amount: 900 }, { name: "Home", amount: 500 }, { name: "Other", amount: 10 }],
    "groups",
    ""
  );
  for (const n of ["Kids", "Home", "Other"]) {
    assert.strictEqual(second.get(key("groups", "", n)), first.get(key("groups", "", n)), `${n} keeps its color`);
  }
}

// Same name, different level or parent group, does not borrow a color silently; same inputs always agree.
{
  const a = api.assignTxnBreakdownColors(rows(["Groceries", "Dining"]), "categories", "Home");
  const b = api.assignTxnBreakdownColors(rows(["Groceries", "Dining"]), "categories", "Home");
  assert.deepStrictEqual([...a], [...b]);
  assert.notStrictEqual(a.get(key("categories", "Home", "Groceries")), a.get(key("categories", "Home", "Dining")));
  assert.ok(key("groups", "", "Home") !== key("categories", "Home", "Home"));
}

// More rows than colors: every slice still gets a palette color and nothing throws.
{
  const many = rows(Array.from({ length: 13 }, (_, i) => `Group ${i}`));
  const colors = api.assignTxnBreakdownColors(many, "groups", "");
  assert.strictEqual(colors.size, 13);
  for (const c of colors.values()) assert.ok(PALETTE.includes(c));
  const counts = {};
  for (const c of colors.values()) counts[c] = (counts[c] || 0) + 1;
  assert.ok(Math.max(...Object.values(counts)) <= 2, "repeats are spread out");
}

// Donut total matches the table total for the mode.
{
  const s = api.txnBreakdownCenterSummary;
  const exp = [{ name: "A", amount: 87005.11 }, { name: "B", amount: 17129.66 }, { name: "C", amount: 0.1 }];
  assert.deepStrictEqual(s(exp, "expense", "groups", ""), { label: "Total expenses", value: "$104,134.87", mixed: false });
  assert.strictEqual(s(exp, "income", "groups", "").label, "Total income");
  assert.strictEqual(s(exp, "transfer", "groups", "").label, "Total transfers");
  assert.strictEqual(s(exp, "expense", "categories", "Home").label, "Home expenses", "drill-down names the group");
  assert.strictEqual(s([{ name: "A", amount: 0.1 }, { name: "B", amount: 0.2 }], "expense", "groups", "").value, "$0.30", "whole cents");
  assert.strictEqual(s([], "expense", "groups", ""), null);
  assert.strictEqual(s([{ name: "A", amount: 0 }], "expense", "groups", ""), null);
}

// Net Flow never shows a misleading net for mixed signs.
{
  const s = api.txnBreakdownCenterSummary;
  const mixed = s([{ name: "Pay", amount: 5000 }, { name: "Rent", amount: -1800 }], "net", "groups", "");
  assert.deepStrictEqual(mixed, { label: "Total net flow", value: "Mixed", mixed: true });
  assert.strictEqual(s([{ name: "Rent", amount: -1800 }, { name: "Food", amount: -200.5 }], "net", "groups", "").value, "-$2,000.50");
  assert.strictEqual(s([{ name: "Pay", amount: 5000 }], "net", "groups", "").value, "$5,000.00");
}

// Chart wiring: slice colors, white separators, plugin, and the table share one color map.
{
  const draw = sliceFn("drawTxnBreakdownChart");
  assert.ok(draw.includes("colorMap"));
  assert.ok(draw.includes("txnBreakdownCenterSummary("));
  assert.ok(draw.includes("plugins: [txnBreakdownCenterPlugin]"));
  assert.ok(!/rgba\(/.test(draw), "no translucent slice colors");
  const render = sliceFn("renderTxnBreakdownFromCache");
  assert.ok(render.includes("assignTxnBreakdownColors("));
  assert.ok(render.includes("renderTxnBreakdownTable(rows, colorMap)"));
  assert.ok(render.includes("drawTxnBreakdownChart(chartRows, colorMap)"));
  const table = sliceFn("renderTxnBreakdownTable");
  assert.ok(table.includes("reports-tb-swatch"));
  assert.ok(table.includes('aria-hidden="true"'));
  // Data handling is untouched: amounts, shares and sorting still come from the same functions.
  assert.ok(render.includes("aggregateTxnBreakdownGroups(txs, flow)"));
  assert.ok(render.includes("aggregateTxnBreakdownCategories("));
  assert.ok(render.includes("sortTxnBreakdownRows") || table.includes("sortTxnBreakdownRows(rows)"));
}

// Text: new subtitle, no second heading, breadcrumb kept, no repeated date range under the donut.
{
  const render = sliceFn("renderTxnBreakdownFromCache");
  assert.ok(!render.includes("formatChartRangeLongLabel"), "caption no longer repeats the date range");
  assert.ok(!app.includes("txnBreakdownContentTitle"));
  assert.ok(!/Transaction Breakdown — /.test(app));
  const nav = sliceFn("renderTxnBreakdownDrillNav");
  assert.ok(nav.includes('"All Groups"'));
  assert.ok(nav.includes("Back to All Groups") && nav.includes("Back to Categories"));
  assert.ok(!/reports-tb-content-title/.test(css));
  for (const page of ["reports", "calendar", "settings", "transactions"]) {
    const html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
    const a = html.indexOf('id="reportTxnBreakdown"');
    const seg = html.slice(a, html.indexOf('id="reportSafeTransfer"'));
    assert.ok(seg.includes('<h2 class="reports-card__title">Transaction Breakdown</h2>'), page);
    assert.ok(
      seg.includes(
        '<p class="reports-card__desc">Explore your transactions by group and category. Transfers are shown separately from income and expenses in this report.</p>'
      ),
      page
    );
    assert.ok(!seg.includes("txnBreakdownContentTitle"), page);
    assert.ok(seg.includes('id="txnBreakdownNav"'), page);
    // The date line lives in the toolbar like the Balance Trendline, so presets show dates once.
    const toolbar = seg.slice(seg.indexOf('<div class="reports-chart-toolbar">'), seg.indexOf('<div class="reports-tb-controls">'));
    assert.ok(toolbar.includes("data-reports-range-display"), `${page}: range line inside toolbar`);
  }
  const flat = css.replace(/\s+/g, " ");
  assert.ok(/#reportTxnBreakdown \.reports-range-meta__kind ?\{ ?display: ?none/.test(flat), "preset name hidden");
  assert.ok(
    /#reportTxnBreakdown \.reports-chart-toolbar:has\(\.reports-horizon__btn\[data-report-days="custom"\]\.is-active\) \.reports-range-meta__kind ?\{ ?display: ?inline/.test(flat),
    "Custom keeps its description"
  );
  const drillbar = css.slice(css.indexOf(".reports-tb-drillbar{"), css.indexOf(".reports-tb-drillbar--drill{"));
  assert.ok(/margin: 0 0 8px;\s*padding: 5px 12px;/.test(drillbar), "tighter breadcrumb bar");
}

console.log("reports-txn-breakdown-refine.test.js passed");
