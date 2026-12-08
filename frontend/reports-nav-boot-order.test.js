// setActiveTopView() runs once while app.js loads, inside a try/catch that hides errors.
// A top-level `let`/`const` declared further down the file is still uninitialized then,
// so reading it throws and the Reports menu (initReportsLeftNav) is never built: every
// report shows stacked on the page. Keep the state those functions read declared first.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function bodyOf(name) {
  const start = src.indexOf(`\nfunction ${name}(`);
  assert.ok(start >= 0, `${name} not found`);
  const open = src.indexOf("{", src.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) return src.slice(open, i + 1);
  }
  throw new Error(`${name} body not closed`);
}

const bootCall = src.indexOf("\ntry {\n  setActiveTopView(getInitialTopViewFromUrlOrStorage());");
assert.ok(bootCall > 0, "initial setActiveTopView call not found");

const declared = new Map();
const re = /^(?:let|const)\s+([A-Za-z_$][\w$]*)/gm;
let m;
while ((m = re.exec(src))) declared.set(m[1], m.index);

for (const fn of ["setActiveTopView", "ensureReportsOpeningRange"]) {
  const body = bodyOf(fn);
  for (const [name, idx] of declared) {
    if (idx < bootCall) continue;
    assert.ok(
      !new RegExp(`(^|[^\\w$.])${name.replace(/\$/g, "\\$")}(?![\\w$])`).test(body),
      `${fn} reads top-level "${name}", which is declared after the initial setActiveTopView call`
    );
  }
}

// The two flags that broke Reports navigation must be declared before the boot call.
for (const name of ["reportsOpeningRangeApplied", "reportsRangeUserChosen"]) {
  assert.ok(declared.has(name), `${name} declaration missing`);
  assert.ok(declared.get(name) < bootCall, `${name} must be declared before the initial view call`);
}

// A page that loads Reports must still ship the nav builder and be wired from the view switch.
assert.ok(/ensureReportsOpeningRange\(\);\s*initReportsLeftNav\(\);/.test(bodyOf("setActiveTopView")));

// Selecting Safe to Move must repaint from its own range, not the Balance Trendline data.
const safeBranch = src.slice(
  src.indexOf('if (reportId === "reportSafeTransfer") {'),
  src.indexOf('if (reportId === "reportRiskHeatmap") {')
);
assert.ok(safeBranch.length > 40 && safeBranch.includes("paintSafeToMovePanel()"));
assert.ok(
  !safeBranch.includes("lastProjectionDailyForReports"),
  "Safe to Move must not be redrawn from the Balance Trendline daily balances"
);

console.log("reports-nav-boot-order.test.js passed");
