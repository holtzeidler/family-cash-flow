// Cash Health on the shared desktop sidebar: healthy, below-buffer and negative share one presentation
// (label above amount + date). Status sentences stay for screen readers and the detail view.
var fs = require("fs");
var path = require("path");
var assert = require("assert");
var summary = require("./cash-health-summary.js");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

var shared = css.slice(css.lastIndexOf("/*", css.indexOf("Shared financial summary sidebar (Cash Health")));
var sharedRules = (shared.replace(/\/\*[\s\S]*?\*\//g, "").match(/[^{}]+\{[^{}]*\}/g) || []).map(function (r) {
  return { sel: r.slice(0, r.indexOf("{")).trim(), body: r.slice(r.indexOf("{") + 1, r.lastIndexOf("}")) };
});
function sharedRule(sel) {
  var hit = sharedRules.filter(function (r) {
    return r.sel.split(",").some(function (s) {
      return s.trim() === sel;
    });
  });
  assert.ok(hit.length, "shared rule " + sel);
  return hit[hit.length - 1];
}

var fn = function (name) {
  var i = app.indexOf("function " + name + "(");
  var j = app.indexOf("\n}\n", i);
  return app.slice(i, j + 2);
};
var cardHtml = new Function(
  "escapeHtml",
  fn("cashHealthStatusIconHtml") + fn("cashHealthCardHtml") + "return cashHealthCardHtml;"
)(function (s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
});

var base = { windowDays: 90, todayIso: "2026-12-08" };
var healthy = summary.buildCashHealthCopy(
  Object.assign({ state: "healthy", lowest: { date: "2027-01-02", amount: 4200 } }, base),
  null
);
var below = summary.buildCashHealthCopy(
  Object.assign({ state: "below", anchor: { date: "2026-12-19", amount: 750 }, lowest: { date: "2026-12-20", amount: 700 } }, base),
  null
);
var negative = summary.buildCashHealthCopy(
  Object.assign({ state: "negative", anchor: { date: "2027-01-14", amount: -152 }, lowest: { date: "2027-01-14", amount: -152 } }, base),
  null
);

// Copy: descriptors are text, so the state never depends on colour alone.
assert.strictEqual(healthy.ariaLabel, "Looking good. Lowest projected balance $4,200 on Jan 2. Next 90 days", "the date is announced");
assert.strictEqual(healthy.label, "Lowest projected balance");
assert.strictEqual(healthy.descriptor, "");
assert.strictEqual(healthy.whenLabel, "on Jan 2", "date of the 90-day lowest balance");
assert.strictEqual(below.label, "First balance below preferred buffer", "below: the first day under the buffer, not the lowest day");
assert.strictEqual(negative.label, "First projected negative balance", "negative: the first day under $0");
assert.strictEqual(below.amountText, "$750", "below shows the anchor (first day below), not the lower $700");
// Descriptors match the calculation: lowest day when healthy, first crossing day otherwise.
(function () {
  function rowsFrom(balances) {
    var rows = new Map();
    var d = new Date(Date.UTC(2026, 11, 8));
    for (var i = 0; i < 90; i++) {
      rows.set(d.toISOString().slice(0, 10), { end: balances(i) });
      d.setUTCDate(d.getUTCDate() + 1);
    }
    return rows;
  }
  function copyFor(balances) {
    var s = summary.summarizeCashHealth(rowsFrom(balances), { todayIso: "2026-12-08", minimum: 1000 });
    return summary.buildCashHealthCopy(s, null);
  }
  var ok = copyFor(function (i) { return i === 20 ? 1500 : 3000; });
  assert.deepStrictEqual([ok.label, ok.amountText, ok.whenLabel], ["Lowest projected balance", "$1,500", "on Dec 28"]);
  var low = copyFor(function (i) { return i === 5 ? 900 : i === 6 ? 400 : i === 40 ? 200 : 3000; });
  assert.deepStrictEqual(
    [low.label, low.amountText, low.whenLabel],
    ["First balance below preferred buffer", "$900", "on Dec 13"],
    "amber amount is the projected balance ($900), not the $100 gap to the $1,000 buffer; later, lower dips do not replace the first"
  );
  var neg = copyFor(function (i) { return i === 3 ? 500 : i === 9 ? -50 : i === 10 ? -300 : i === 50 ? -900 : 3000; });
  assert.deepStrictEqual(
    [neg.label, neg.amountText, neg.whenLabel],
    ["First projected negative balance", "−$50", "on Dec 17"],
    "first day under $0, not the deepest"
  );
})();
var healthyToday = summary.buildCashHealthCopy(Object.assign({ state: "healthy", lowest: { date: "2026-12-08", amount: 4200 } }, base), null);
assert.strictEqual(healthyToday.whenLabel, "today");
var healthyNone = summary.buildCashHealthCopy(Object.assign({ state: "healthy", lowest: null }, base), null);
assert.deepStrictEqual([healthyNone.label, healthyNone.amountText, healthyNone.whenLabel], ["", "", ""], "no figure, no label");
assert.strictEqual(below.descriptor, "");
assert.strictEqual(below.whenLabel, "on Dec 19");
assert.strictEqual(negative.descriptor, "");
assert.strictEqual(negative.amountText, "−$152", "negative amount carries a minus sign");
assert.strictEqual(negative.whenLabel, "on Jan 14");
// Status sentences unchanged (screen readers, detail view, chips).
assert.strictEqual(healthy.kicker, "Looking good");
assert.strictEqual(below.kicker, "Projected below your buffer");
assert.strictEqual(negative.kicker, "Negative balance projected");
assert.ok(healthy.ariaLabel.indexOf("Looking good") === 0);
assert.ok(below.ariaLabel.indexOf("Projected below your buffer. $750 on Dec 19") === 0);
assert.ok(negative.ariaLabel.indexOf("Negative balance projected. −$152 on Jan 14") === 0);
assert.strictEqual(below.chip, "Projected below your buffer Dec 19 · $750");

// Markup: one structure for every state; the kicker sentence stays in the DOM.
var h = cardHtml(healthy);
var b = cardHtml(below);
var n = cardHtml(negative);
[[h, "Looking good"], [b, "Projected below your buffer"], [n, "Negative balance projected"]].forEach(function (pair) {
  assert.ok(pair[0].indexOf('class="cash-health-card__kicker"') >= 0 && pair[0].indexOf(pair[1]) >= 0, "kicker kept: " + pair[1]);
  assert.ok(pair[0].indexOf('class="cash-health-card__figure"') >= 0, "figure present");
});
assert.ok(
  /<span class="cash-health-card__figure"><span class="cash-health-card__label">Lowest projected balance<\/span><span class="cash-health-card__amount">\$4,200<\/span><span class="cash-health-card__when">on Jan 2<\/span><\/span>/.test(h),
  "healthy: label above, then amount + date"
);
assert.ok(h.indexOf("cash-health-card__label--state") < 0, "healthy label shows everywhere it did before");
assert.ok(cardHtml(healthyNone).indexOf("cash-health-card__label") < 0, "no orphan label without an amount");
assert.ok(h.indexOf("this month") < 0, "no monthly-low figure");
assert.ok(
  /<span class="cash-health-card__figure"><span class="cash-health-card__label cash-health-card__label--state">First balance below preferred buffer<\/span><span class="cash-health-card__amount">\$750<\/span><span class="cash-health-card__when">on Dec 19<\/span><\/span>/.test(b),
  "below: label above, then amount + date"
);
assert.ok(
  /<span class="cash-health-card__figure"><span class="cash-health-card__label cash-health-card__label--state">First projected negative balance<\/span><span class="cash-health-card__amount">−\$152<\/span><span class="cash-health-card__when">on Jan 14<\/span><\/span>/.test(n),
  "negative: label above, then amount + date"
);
[h, b, n].forEach(function (html) {
  assert.ok(html.indexOf("cash-health-card__desc") < 0, "no trailing descriptor in any state");
});
assert.ok(b.indexOf('aria-label="Projected below your buffer.') >= 0 && n.indexOf('aria-label="Negative balance projected.') >= 0, "detail buttons announce the status");
assert.ok(b.indexOf("data-cash-health-open") >= 0 && n.indexOf("data-cash-health-open") >= 0 && h.indexOf("data-cash-health-open") < 0, "detail click unchanged");

// Outside the desktop sidebar the visible kicker already states the warning, so the warning labels stay off there.
var desktopAt = css.lastIndexOf("@media (min-width: 1121px)");
var before = css.slice(0, desktopAt);
assert.ok(/body\[data-bw-view\] \.cash-health-card__label--state\{\s*display:\s*none;?\s*\}/.test(before), "warning label hidden by default");
assert.ok(/display:\s*block/.test(sharedRule("body[data-bw-view] .app-layout .sidebar .cash-health-card__label--state").body), "shown on desktop");
assert.ok(css.indexOf("desc--state") < 0, "old below-buffer descriptor rules removed");

// Desktop sidebar: same amount typography for every state, tone only changes colour.
var S = "body[data-bw-view] .app-layout .sidebar";
assert.ok(/color:\s*var\(--ok\)/.test(sharedRule(S + " .cash-health-card--healthy .cash-health-card__amount").body), "healthy green");
assert.ok(/rgba\(146, 64, 14/.test(sharedRule(S + " .cash-health-card--below .cash-health-card__amount").body), "below muted amber");
assert.ok(/var\(--sb-neg\)/.test(sharedRule(S + " .cash-health-card--negative .cash-health-card__amount").body), "negative muted red");
["healthy", "below", "negative"].forEach(function (tone) {
  var body = sharedRule(S + " .cash-health-card--" + tone + " .cash-health-card__amount").body;
  assert.ok(!/font-|letter-spacing|line-height|margin|padding/.test(body), tone + ": colour only");
});
["healthy", "below", "negative"].forEach(function (tone) {
  var body = sharedRule(S + " .cash-health-card--" + tone + " .cash-health-card__kicker").body;
  assert.ok(/position:\s*absolute/.test(body) && /clip-path:\s*inset\(50%\)/.test(body), tone + " kicker visually hidden");
});
assert.ok(/margin-top:\s*0/.test(sharedRule(S + " .cash-health-card__figure").body), "same figure spacing for every state");
// Healthy label: its own line, smaller and muted; the date uses the same neutral style as the warning dates.
var labelBase = css.match(/\n\.cash-health-card__label\{([^}]*)\}/);
assert.ok(labelBase && /flex:\s*0 0 100%/.test(labelBase[1]), "label sits on its own line above the amount");
var sbLabel = sharedRule(S + " .cash-health-card__label").body;
assert.ok(/font-size:\s*12px/.test(sbLabel) && /var\(--sb-support-color\)/.test(sbLabel), "smaller, muted label");
assert.ok(/font-size:\s*12\.5px/.test(sharedRule(S + " .cash-health-card__when").body), "date style shared with warnings");

// One horizon: the card no longer carries the calendar-month low (its calculation is kept, only the row is gone).
["calendar", "transactions", "reports", "settings", "reimbursements"].forEach(function (page) {
  var file = path.join(__dirname, page, "index.html");
  if (!fs.existsSync(file)) return;
  var html = fs.readFileSync(file, "utf8");
  assert.ok(html.indexOf('id="sidebarCashHealthCard"') > 0 && html.indexOf('id="cashHealthHorizon"') > 0, page + ": Cash Health header kept");
  assert.ok(html.indexOf("sidebarMonthLow") < 0 && html.indexOf("Lowest balance this month") < 0, page + ": no monthly-low row");
});
assert.ok(app.indexOf("function tmForecastLowInMonthYm(") >= 0, "monthly low calculation kept");
assert.ok(/function paintSidebarMonthLow\(\) \{\n  const el = document\.getElementById\("sidebarMonthLow"\);\n  const valueEl = document\.getElementById\("sidebarMonthLowValue"\);\n  if \(!el \|\| !valueEl\) return;/.test(app), "painter is a no-op without the row");

// Loading / unavailable paths untouched.
assert.ok(app.indexOf('cash-health-card--pending" aria-busy="true"><span class="cash-health-card__body"><span class="cash-health-card__kicker">Checking cash health…</span>') >= 0, "loading card");
assert.ok(
  !sharedRules.some(function (r) {
    return /pending/.test(r.sel) && /cash-health-card__kicker/.test(r.sel);
  }),
  "loading kicker not hidden"
);
assert.strictEqual(summary.buildCashHealthCopy({ state: "unavailable", windowDays: 90, todayIso: "2026-12-08" }, null), null, "unavailable has no card copy");

console.log("cash-health-states.test.js: ok");
