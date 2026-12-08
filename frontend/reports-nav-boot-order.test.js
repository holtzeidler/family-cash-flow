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
for (const name of [
  "reportsOpeningRangeApplied",
  "reportsRangeUserChosen",
  "trendOpeningRangeApplied",
  "trendRangeUserChosen",
  "reportsHistoryDays",
]) {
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


// The load-time view switch must not pick a Reports date range before a family exists.
// Both ids are 0 then, and two zeros used to count as a match: a premature forward default
// was applied and the real, family-aware default (saved choice, history) never ran.
{
  const fnSrc = (name) => {
    const start = src.indexOf(`\nfunction ${name}(`) + 1;
    return src.slice(start, src.indexOf("\n}\n", start) + 3);
  };
  const run = (family) => {
    const calls = [];
    const api = new Function(
      "state",
      "calls",
      `let reportsOpeningRangeApplied = false;
       let reportsRangeUserChosen = false;
       let trendOpeningRangeApplied = false;
       let trendRangeUserChosen = false;
       const chartStart = {};
       const document = { getElementById: (id) => (id === "ieChartStart" ? {} : null) };
       const toISODate = () => "2026-12-08";
       const getFamilyEarliestStartingBalanceIso = () => "2026-09-01";
       const readReportsRangePref = () => null;
       const readTrendRangePref = () => null;
       const chooseReportsOpeningRange = (t, e, p) => ({ kind: "rolling", days: 30, fam: state.activeFamilyId });
       const chooseTrendlineOpeningRange = (t, e, p) => ({ kind: "forward", days: 30, fam: state.activeFamilyId });
       const applyReportsRangeChoice = (scope, c) => calls.push({ scope, ...c });
       ${fnSrc("ensureReportsOpeningRange")}
       return {
         ensure: ensureReportsOpeningRange,
         applied: () => reportsOpeningRangeApplied && trendOpeningRangeApplied,
         anyApplied: () => reportsOpeningRangeApplied || trendOpeningRangeApplied,
       };`
    )(family, calls);
    return { api, calls };
  };
  const boot = run({ activeFamilyId: 0, accountsLoadedFid: 0 });
  boot.api.ensure();
  assert.strictEqual(boot.calls.length, 0, "no range is chosen before a family is known");
  assert.strictEqual(boot.api.anyApplied(), false, "no opening range is applied until a family loads");
  const nullBoot = run({ activeFamilyId: null, accountsLoadedFid: undefined });
  nullBoot.api.ensure();
  assert.strictEqual(nullBoot.calls.length, 0);
  const loaded = run({ activeFamilyId: 7, accountsLoadedFid: 7 });
  loaded.api.ensure();
  loaded.api.ensure();
  assert.deepStrictEqual(
    loaded.calls.map((c) => c.scope).sort(),
    ["history", "trend"],
    "each report scope is chosen exactly once, after the family's accounts load"
  );
  assert.strictEqual(loaded.api.applied(), true);
  const waiting = run({ activeFamilyId: 7, accountsLoadedFid: 0 });
  waiting.api.ensure();
  assert.strictEqual(waiting.calls.length, 0, "waits for the family's accounts");

  const safeSrc = fnSrc("ensureSafeToMoveOpeningRange");
  assert.ok(/if \(!state\.activeFamilyId\) return;/.test(safeSrc), "Safe to Move also waits for a family");
}

console.log("reports-nav-boot-order.test.js passed");
