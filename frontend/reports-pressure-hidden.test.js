// Cash flow Pressure Points is hidden from the customer-facing Reports experience (menu, mobile
// picker, direct activation) while its implementation is kept for possible future use.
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

// --- Minimal fake DOM, enough to run the real initReportsLeftNav -----------------------------
class FakeNode {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.listeners = {};
    this.hidden = false;
    this.className = "";
    this.textContent = "";
    this.value = "";
    this.htmlFor = "";
    this.classList = { toggle() {} };
  }
  appendChild(c) {
    this.children.push(c);
    return c;
  }
  insertBefore(c) {
    this.children.unshift(c);
    return c;
  }
  replaceChildren() {
    this.children = [];
  }
  setAttribute(k, v) {
    this.attrs[k] = v;
  }
  getAttribute(k) {
    return this.attrs[k];
  }
  removeAttribute(k) {
    delete this.attrs[k];
  }
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
  fire(type) {
    (this.listeners[type] || []).forEach((fn) => fn({}));
  }
  insertAdjacentElement() {}
  remove() {}
  scrollIntoView() {}
  get previousElementSibling() {
    return null;
  }
  all() {
    return this.children.flatMap((c) => [c, ...c.all()]);
  }
  querySelectorAll(sel) {
    assert.ok(/button\[data-target\]/.test(sel), "unexpected selector " + sel);
    return this.all().filter((n) => n.tagName === "BUTTON" && n.attrs["data-target"]);
  }
}

function setup(withWhatIf) {
  const reportIds = [
    "chartPanel",
    "reportWhatIf",
    "reportCashTiming",
    "reportTxnBreakdown",
    "reportSafeTransfer",
    "reportRiskHeatmap",
    "reportObligations",
    "reportCashPressure",
  ];
  const cards = {};
  reportIds.forEach((id) => (cards[id] = new FakeNode("section")));
  const hub = new FakeNode("div");
  const sidebar = new FakeNode("aside");
  const lookups = [];
  const doc = {
    body: new FakeNode("body"),
    getElementById(id) {
      lookups.push(id);
      if (cards[id]) return cards[id];
      if (id === "sidebarCashHealthCard") return new FakeNode("section");
      return null;
    },
    querySelector: () => sidebar,
    createElement: (tag) => new FakeNode(tag),
  };
  const reflowed = [];
  const reportsViewPanel = { dataset: {}, querySelector: () => hub };
  const consts = app.match(/const REPORTS_HIDDEN_IDS = [^;]+;/);
  assert.ok(consts, "REPORTS_HIDDEN_IDS declared");
  const init = new Function(
    "document",
    "window",
    "reportsViewPanel",
    "requestAnimationFrame",
    "reflowReportChartFor",
    "wireWhatIfReport",
    "revealReportsContentTop",
    `${consts[0]}
     ${sliceFn("reportsIsHiddenId")}
     ${sliceFn("reportsResolveVisibleId")}
     ${sliceFn("syncReportsPressureViewBodyFlag")}
     ${sliceFn("initReportsLeftNav")}
     return { initReportsLeftNav, reportsIsHiddenId, reportsResolveVisibleId };`
  )(
    doc,
    withWhatIf ? { addEventListener() {}, BwWhatIf: {} } : { addEventListener() {} },
    reportsViewPanel,
    (fn) => fn(),
    (id) => reflowed.push(id),
    () => {},
    () => {}
  );
  return { init, cards, hub, sidebar, doc, lookups, reflowed };
}

// 1. The menu and the mobile picker never offer Pressure Points; every other report is still there.
{
  const env = setup();
  env.init.initReportsLeftNav();
  const buttons = env.sidebar.all().concat(env.hub.all());
  const sidebarNav = env.hub.all(); // mobile wrapper lives in the hub
  void buttons;
  void sidebarNav;

  // Reach the desktop nav through the card that was inserted after (it is created in-function, so
  // rebuild the visible labels from what activation exposes instead).
  const mobileSelect = env.hub.all().find((n) => n.tagName === "SELECT");
  assert.ok(mobileSelect, "mobile report picker built");
  const options = mobileSelect.all().filter((n) => n.tagName === "OPTION");
  const values = options.map((o) => o.value);
  const labels = options.map((o) => o.textContent);
  assert.deepStrictEqual(values, [
    "chartPanel",
    "reportCashTiming",
    "reportTxnBreakdown",
    "reportSafeTransfer",
    "reportRiskHeatmap",
    "reportObligations",
  ]);
  assert.ok(!labels.includes("Pressure Points"), "label not offered");
  assert.ok(labels.includes("Balance Trendline") && labels.includes("Risk Calendar") && labels.includes("Safe to Move"));

  // 2. The hidden card is out of the page, and the default report is the only one showing.
  assert.strictEqual(env.cards.reportCashPressure.hidden, true, "Pressure Points card hidden");
  assert.strictEqual(env.cards.chartPanel.hidden, false, "Balance Trendline is the default");
  ["reportCashTiming", "reportTxnBreakdown", "reportSafeTransfer", "reportRiskHeatmap", "reportObligations"].forEach((id) =>
    assert.strictEqual(env.cards[id].hidden, true, `${id} waits for selection`)
  );

  // 3. A stale or direct selection of the hidden report lands on Balance Trendline.
  mobileSelect.value = "reportCashPressure";
  mobileSelect.fire("change");
  assert.strictEqual(env.cards.reportCashPressure.hidden, true, "still hidden after direct activation");
  assert.strictEqual(env.cards.chartPanel.hidden, false, "falls back to Balance Trendline");
  assert.strictEqual(env.doc.body.attrs["data-bw-pressure-report"], undefined, "no pressure view flag");
  assert.strictEqual(env.reflowed[env.reflowed.length - 1], "chartPanel", "only Balance Trendline is reflowed");
  assert.ok(!env.reflowed.includes("reportCashPressure"), "hidden report is never reflowed");

  // 4. Other reports still activate normally.
  mobileSelect.value = "reportRiskHeatmap";
  mobileSelect.fire("change");
  assert.strictEqual(env.cards.reportRiskHeatmap.hidden, false);
  assert.strictEqual(env.cards.chartPanel.hidden, true);
  assert.strictEqual(env.reflowed[env.reflowed.length - 1], "reportRiskHeatmap");
}

// 5. Desktop menu: no Pressure Points item, "Forecast Risks" keeps its other entries.
{
  const env = setup();
  const created = [];
  const origCreate = env.doc.createElement;
  env.doc.createElement = (tag) => {
    const n = origCreate(tag);
    created.push(n);
    return n;
  };
  env.init.initReportsLeftNav();
  const items = created.filter((n) => n.tagName === "BUTTON" && n.attrs["data-target"]);
  assert.deepStrictEqual(
    items.map((n) => n.textContent),
    ["Balance Trendline", "Income & Expenses", "Transaction Breakdown", "Safe to Move", "Risk Calendar", "Recurring Expenses"]
  );
  assert.ok(!items.some((n) => n.attrs["data-target"] === "reportCashPressure"));
}

// 5b. What If? sits right after Balance Trendline in the menu and the mobile picker when its module is
//     present, and is not offered at all (card hidden) when it is not.
{
  const env = setup(true);
  const created = [];
  const origCreate = env.doc.createElement;
  env.doc.createElement = (tag) => {
    const n = origCreate(tag);
    created.push(n);
    return n;
  };
  env.init.initReportsLeftNav();
  const labels = created.filter((n) => n.tagName === "BUTTON" && n.attrs["data-target"]).map((n) => n.textContent);
  assert.deepStrictEqual(labels.slice(0, 3), ["Balance Trendline", "What If?", "Income & Expenses"]);
  assert.ok(!labels.includes("Pressure Points"));
  const select = env.hub.all().find((n) => n.tagName === "SELECT");
  const values = select.all().filter((n) => n.tagName === "OPTION").map((n) => n.value);
  assert.deepStrictEqual(values.slice(0, 3), ["chartPanel", "reportWhatIf", "reportCashTiming"]);
  assert.strictEqual(env.cards.reportWhatIf.hidden, true, "waits for selection like other reports");
  select.value = "reportWhatIf";
  select.fire("change");
  assert.strictEqual(env.cards.reportWhatIf.hidden, false);
  assert.strictEqual(env.cards.chartPanel.hidden, true);
  assert.strictEqual(env.reflowed[env.reflowed.length - 1], "reportWhatIf");

  const missing = setup(false);
  missing.init.initReportsLeftNav();
  assert.strictEqual(missing.cards.reportWhatIf.hidden, true, "no module, no What If? report");
  const sel2 = missing.hub.all().find((n) => n.tagName === "SELECT");
  assert.ok(!sel2.all().some((n) => n.value === "reportWhatIf"));
}

// 6. Helpers.
{
  const { init } = setup();
  assert.strictEqual(init.reportsIsHiddenId("reportCashPressure"), true);
  assert.strictEqual(init.reportsIsHiddenId("chartPanel"), false);
  assert.strictEqual(init.reportsResolveVisibleId("reportCashPressure"), "chartPanel");
  assert.strictEqual(init.reportsResolveVisibleId(""), "chartPanel");
  assert.strictEqual(init.reportsResolveVisibleId("reportSafeTransfer"), "reportSafeTransfer");
}

// 7. No rendering or data work for the hidden report.
{
  const lookups = [];
  const render = new Function(
    "document",
    `const REPORTS_HIDDEN_IDS = ["reportCashPressure"];
     ${sliceFn("reportsIsHiddenId")}
     ${sliceFn("renderReportsCashPressure")}
     return renderReportsCashPressure;`
  )({ getElementById: (id) => (lookups.push(id), null) });
  render([{ date: "2026-12-10", total_balance: 100 }], { balancesUnavailable: false });
  assert.deepStrictEqual(lookups, [], "hidden report does not touch the DOM");
  assert.ok(/function renderReportsCashPressure\(/.test(app), "implementation retained");
}

// 8. The boot-order contract: the hidden-id list is declared before the first setActiveTopView call.
{
  const boot = app.indexOf("\ntry {\n  setActiveTopView(getInitialTopViewFromUrlOrStorage());");
  assert.ok(boot > 0);
  assert.ok(app.indexOf("const REPORTS_HIDDEN_IDS") < boot, "REPORTS_HIDDEN_IDS declared before boot");
}

// 9. Static markup: the card ships hidden (no flash before JS) but is not deleted.
["reports", "calendar", "transactions", "settings"].forEach(function (page) {
  const html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
  assert.ok(/id="reportCashPressure" hidden>/.test(html), `${page}: Pressure Points card ships hidden`);
  assert.ok(html.includes('id="reportsPressureBody"'), `${page}: markup retained`);
});

console.log("reports-pressure-hidden.test.js ok");
