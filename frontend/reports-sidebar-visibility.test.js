// The Reports submenu is inserted into the shared sidebar the first time Reports opens.
// It must show only while Reports is the active page, and come back unchanged on return.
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

// Behavior: walk the pages the way a customer does and read the submenu's visibility each time.
{
  const nav = { id: "reportsLeftNav", hidden: false, activeItem: "reportSafeTransfer" };
  const doc = { getElementById: (id) => (id === "reportsLeftNav" ? nav : null) };
  const sync = new Function("document", `${sliceFn("syncReportsLeftNavVisibility")}\nreturn syncReportsLeftNavVisibility;`)(doc);

  const walk = [
    ["reports", false],
    ["calendar", true],
    ["transactions", true],
    ["settings", true],
    ["reimbursements", true],
    ["calendar", true],
    ["reports", false],
    ["settings", true],
    ["reports", false],
  ];
  for (const [view, hidden] of walk) {
    sync(view);
    assert.strictEqual(nav.hidden, hidden, `${view}: Reports submenu ${hidden ? "hidden" : "visible"}`);
  }
  // Same element and the same selected report after leaving and coming back.
  assert.strictEqual(nav.activeItem, "reportSafeTransfer");

  // A page with no submenu yet (direct load of Forecast, Transactions or Settings) is fine.
  const none = new Function("document", `${sliceFn("syncReportsLeftNavVisibility")}\nreturn syncReportsLeftNavVisibility;`)({
    getElementById: () => null,
  });
  for (const view of ["calendar", "transactions", "settings", "reports", ""]) {
    assert.doesNotThrow(() => none(view));
  }
}

// Wiring: every view switch goes through setActiveTopView, which applies the rule for all views.
{
  const body = sliceFn("setActiveTopView");
  const calls = body.match(/syncReportsLeftNavVisibility\(v\)/g) || [];
  assert.strictEqual(calls.length, 2, "once for every view, once right after the submenu is built");
  const first = body.indexOf("syncReportsLeftNavVisibility(v)");
  const reportsBranch = body.indexOf('if (v === "reports") {');
  assert.ok(first > 0 && first < reportsBranch, "applied for every view, not only inside the Reports branch");
  assert.ok(
    /initReportsLeftNav\(\);\s*syncReportsLeftNavVisibility\(v\);/.test(body),
    "a submenu built on first Reports visit is shown right away"
  );
  assert.ok(
    body.indexOf("syncReportsLeftNavVisibility(v)") > body.indexOf("settingsSidebarNav.hidden"),
    "handled alongside the Settings submenu"
  );
  // Views are only ever switched here.
  assert.strictEqual((app.match(/dataset\.bwView\s*=/g) || []).length, 1, "single view-switch path");
}

// The menu is built once and kept, so the selected report and its range are still there on return.
{
  const init = sliceFn("initReportsLeftNav");
  assert.ok(init.includes('reportsViewPanel.dataset.reportsNavInit === "1"'), "not rebuilt on later visits");
  assert.ok(!/reportsLeftNav[^\n]*\.remove\(\)/.test(sliceFn("setActiveTopView")), "leaving Reports does not destroy the menu");
  assert.ok(!sliceFn("setActiveTopView").includes("resetReportsOpeningRange"), "leaving Reports keeps its date ranges");
}

// Nothing in CSS keeps the submenu on screen when it is hidden, and the sidebar layout rules are unchanged.
{
  assert.ok(/\[hidden\]\s*\{\s*display:\s*none\s*!important/.test(css), "global [hidden] rule hides it");
  const rules = css.match(/[^{}]*#reportsLeftNav[^{}]*\{[^}]*\}/g) || [];
  assert.ok(rules.length >= 2);
  for (const rule of rules) {
    assert.ok(
      !/display:\s*(?!none)[a-z-]+\s*!important/.test(rule),
      `no rule forces #reportsLeftNav visible: ${rule.trim().slice(0, 80)}`
    );
  }
  // Phones use the in-page report picker; the sidebar copy stays off there.
  assert.ok(/body\[data-bw-view="reports"\] #reportsLeftNav\s*\{\s*display:\s*none\s*!important/.test(css));
}

// Every page that carries the shared sidebar also carries the Cash Health card the submenu is placed under.
for (const page of ["reports", "calendar", "transactions", "settings", "reimbursements"]) {
  const file = path.join(__dirname, page, "index.html");
  if (!fs.existsSync(file)) continue;
  const html = fs.readFileSync(file, "utf8");
  assert.ok(html.includes('id="sidebarCashHealthCard"'), `${page}: sidebar Cash Health card`);
  assert.ok(html.includes('id="settingsSidebarNav"'), `${page}: settings submenu hook`);
  assert.ok(!html.includes('id="reportsLeftNav"'), `${page}: the submenu is built by script, not shipped visible`);
}

console.log("reports-sidebar-visibility.test.js passed");
