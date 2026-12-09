// Transaction Breakdown: every donut slice uses the same color as its table swatch, through sorting, flow filters,
// drill-downs and redraws (opening the report again used to repaint slices in palette order). Slice shares, table
// percentages and the center total agree.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  return app.slice(start, end + 3);
}
const blockStart = app.indexOf("// Solid brand-friendly categorical colors");
const blockEnd = app.indexOf("/** Chart.js plugin: writes the label and amount");
assert.ok(blockStart > 0 && blockEnd > blockStart);

const fns = [
  "fmtMoney",
  "normalizeNameForCompare",
  "isTxnBreakdownCashMovement",
  "isTxnBreakdownTransfer",
  "txnBreakdownMatchesFlow",
  "txnBreakdownFlowAmount",
  "filterTxnBreakdownTxs",
  "aggregateTxnBreakdownGroups",
  "aggregateTxnBreakdownCategories",
  "finalizeTxnBreakdownRows",
  "sortTxnBreakdownRows",
  "txnBreakdownActiveChartRows",
  "drawTxnBreakdownChart",
  "renderTxnBreakdownTable",
  "txnBreakdownFlowLabel",
  "renderTxnBreakdownFromCache",
];

function makeEnv() {
  const els = new Map();
  const el = (id) => {
    if (!els.has(id)) {
      els.set(id, {
        id,
        style: {},
        kids: [],
        textContent: "",
        setAttribute() {},
        replaceChildren() { this.kids = []; },
        appendChild(c) { this.kids.push(c); },
      });
    }
    return els.get(id);
  };
  const document = {
    getElementById: el,
    createElement: () => ({ className: "", innerHTML: "", classList: { add() {} }, setAttribute() {}, addEventListener() {} }),
    querySelectorAll: () => [],
  };
  const charts = [];
  const summaries = [];
  class Chart {
    constructor(canvas, config) {
      this.config = config;
      charts.push(config);
    }
    destroy() {}
  }
  const factory = new Function(
    "document",
    "Chart",
    "summaries",
    `
    ${fns.map(sliceFn).join("\n")}
    ${app.slice(blockStart, blockEnd)}
    const txnBreakdownCenterPlugin = {};
    const txnBreakdownUi = { flow: "expense", level: "groups", groupId: null, groupName: "", categoryId: null, categoryName: "", sortKey: "amount", sortDir: "desc" };
    let txnBreakdownChartInstance = null;
    let lastTxnBreakdownRowsForChart = null;
    let lastTxnBreakdownColorMapForChart = null;
    let lastTxnBreakdownTxCache = [];
    function escapeHtml(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
    function ensureProjectionChartDefaults() {}
    function applyTxnBreakdownLayout() {}
    function destroyTxnBreakdownChart() { txnBreakdownChartInstance = null; }
    function hideTxnBreakdownChartSummary() {}
    function renderTxnBreakdownChartSummary(row, color) { summaries.push({ name: row.name, color }); }
    function renderTxnBreakdownDrillNav() {}
    function renderTxnBreakdownTxList() {}
    function getFamilyEarliestStartingBalanceIso() { return ""; }
    function readReportsDateRange() { return {}; }
    function formatChartRangeLongLabel(x) { return x; }
    return {
      ui: txnBreakdownUi,
      memory: txnBreakdownColorMemory,
      PALETTE: TXN_BREAKDOWN_COLORS,
      setTxs(t) { lastTxnBreakdownTxCache = t; },
      render: renderTxnBreakdownFromCache,
      // What the Reports panel does when Transaction Breakdown is shown again.
      redrawFromCache() { if (lastTxnBreakdownRowsForChart?.length) drawTxnBreakdownChart(lastTxnBreakdownRowsForChart, lastTxnBreakdownColorMapForChart); },
      redrawWithoutMap() { drawTxnBreakdownChart(lastTxnBreakdownRowsForChart); },
      center: txnBreakdownCenterSummary,
    };
    `
  );
  return { api: factory(document, Chart, summaries), el, charts, summaries };
}

function tableRows(env) {
  return env.el("txnBreakdownTableBody").kids.map((tr) => {
    const name = /reports-tb-name__text">([^<]*)</.exec(tr.innerHTML)[1].replace(/&amp;/g, "&");
    const sw = /background:(#[0-9A-Fa-f]{6})/.exec(tr.innerHTML);
    const cells = tr.innerHTML.match(/<td class="num[^"]*">([^<]*)<\/td>/g).map((c) => c.replace(/<[^>]+>/g, ""));
    return { name, color: sw ? sw[1] : null, amount: cells[0], pct: cells[1] };
  });
}
function footer(env) {
  const tr = env.el("txnBreakdownTableFoot").kids[0];
  return tr.innerHTML.match(/<td class="num">([^<]*)<\/td>/g).map((c) => c.replace(/<[^>]+>/g, ""));
}
function chartColors(config) {
  const out = new Map();
  config.data.labels.forEach((l, i) => out.set(l, config.data.datasets[0].backgroundColor[i]));
  return out;
}
function assertChartMatchesTable(env, label) {
  const config = env.charts[env.charts.length - 1];
  const slices = chartColors(config);
  const table = tableRows(env);
  assert.strictEqual(slices.size, table.length, `${label}: one slice per table row`);
  for (const row of table) {
    assert.ok(row.color, `${label}: ${row.name} has a swatch`);
    assert.strictEqual(slices.get(row.name), row.color, `${label}: ${row.name} slice color matches its swatch`);
  }
  // Proportions: slice share = table %; center total = table total.
  const data = config.data.datasets[0].data;
  const sum = data.reduce((a, b) => a + b, 0);
  for (const row of table) {
    const i = config.data.labels.indexOf(row.name);
    assert.strictEqual(((data[i] / sum) * 100).toFixed(1) + "%", row.pct, `${label}: ${row.name} share`);
  }
  const center = config.options.plugins.txnBreakdownCenter.summary;
  const foot = footer(env);
  if (!center.mixed) assert.strictEqual(center.value, foot[0], `${label}: center total equals table total`);
  assert.ok(Math.abs(parseFloat(foot[1]) - 100) < 0.05, `${label}: table percentages sum to 100%`);
  return slices;
}

const tx = (id, groupId, groupName, catId, category, amount, kind = "expense") => ({
  id, date: "2026-12-01", description: category, kind, amount, category, category_id: catId, groupId, groupName,
});
// Insertion order differs from amount order, so palette-order coloring would visibly disagree with the swatches.
const TXS = [
  tx(1, 1, "Transfers", 11, "Savings Transfer", 400),
  tx(2, 2, "Home", 21, "Groceries", 900),
  tx(3, 3, "Financial", 31, "Credit Card Payment", 1250),
  tx(4, 4, "3rd Party", 41, "Venmo", 300),
  tx(5, 5, "Auto & Transport", 51, "Gas", 2100),
  tx(6, 2, "Home", 22, "Dining", 650),
  tx(7, 6, "Bills & Utilities", 61, "Electric", 1700),
  tx(8, 7, "Kids", 71, "School", 1600),
  tx(9, 8, "Income", 81, "Paycheck", 8000, "income"),
  tx(10, 5, "Auto & Transport", 52, "Parking", 150),
];

{
  const env = makeEnv();
  env.api.setTxs(TXS);
  env.api.render();
  const first = assertChartMatchesTable(env, "initial render");
  // The defect needs palette order to differ from the stable colors; make sure this data exercises it.
  const config = env.charts[env.charts.length - 1];
  const paletteOrder = config.data.labels.map((_, i) => env.api.PALETTE[i % env.api.PALETTE.length]);
  assert.ok(paletteOrder.some((c, i) => c !== config.data.datasets[0].backgroundColor[i]), "fixture would expose palette-order coloring");

  // Showing the report again redraws from the cached rows: colors must not change.
  env.api.redrawFromCache();
  assert.deepStrictEqual([...assertChartMatchesTable(env, "redraw on panel show")], [...first]);
  env.api.redrawWithoutMap();
  assert.deepStrictEqual([...assertChartMatchesTable(env, "redraw without a map")], [...first]);

  // Sorting only reorders the table.
  for (const [sortKey, sortDir] of [["name", "asc"], ["name", "desc"], ["pct", "asc"], ["amount", "asc"], ["amount", "desc"]]) {
    env.api.ui.sortKey = sortKey;
    env.api.ui.sortDir = sortDir;
    env.api.render();
    assert.deepStrictEqual([...assertChartMatchesTable(env, `sort ${sortKey} ${sortDir}`)], [...first]);
  }

  // Flow filters: Transfers tab, Net Flow, back to Expenses.
  for (const flow of ["transfer", "net", "income", "expense"]) {
    env.api.ui.flow = flow;
    env.api.render();
    const rows = tableRows(env);
    if (rows.length > 1) assertChartMatchesTable(env, `flow ${flow}`);
    else if (rows.length === 1) assert.strictEqual(env.summaries[env.summaries.length - 1].color, rows[0].color, `flow ${flow}: single-row summary color`);
  }
  env.api.render();
  for (const [name, color] of assertChartMatchesTable(env, "back to expenses")) assert.strictEqual(first.get(name), color, `${name} kept its color`);

  // Drill into a group, then back out.
  Object.assign(env.api.ui, { level: "categories", groupId: 2, groupName: "Home" });
  env.api.render();
  const home = assertChartMatchesTable(env, "Home categories");
  env.api.redrawFromCache();
  assert.deepStrictEqual([...assertChartMatchesTable(env, "Home categories redraw")], [...home]);
  Object.assign(env.api.ui, { level: "groups", groupId: null, groupName: "" });
  env.api.render();
  for (const [name, color] of assertChartMatchesTable(env, "back to groups")) assert.strictEqual(first.get(name), color, `${name} kept its color after drill-down`);
}

// Net Flow with only one sign: center shows the signed total, same as the table.
{
  const env = makeEnv();
  env.api.setTxs(TXS.filter((t) => t.kind === "expense"));
  env.api.ui.flow = "net";
  env.api.render();
  assertChartMatchesTable(env, "net one-sided");
  assert.ok(footer(env)[0].startsWith("-$"));
}

// The Reports panel path passes the cached map; the chart has no palette-order fallback left.
{
  const showPath = app.slice(app.indexOf('if (reportId === "reportTxnBreakdown")'), app.indexOf('if (reportId === "reportSafeTransfer")'));
  assert.ok(showPath.includes("drawTxnBreakdownChart(lastTxnBreakdownRowsForChart, lastTxnBreakdownColorMapForChart)"));
  const draw = sliceFn("drawTxnBreakdownChart");
  assert.ok(!/TXN_BREAKDOWN_COLORS\[/.test(draw), "no index-based color in the chart");
}

console.log("reports-txn-breakdown-colors.test.js ok");
