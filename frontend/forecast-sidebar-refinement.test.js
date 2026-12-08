// Forecast sidebar refinement: presentation only, scoped to the desktop Forecast (calendar) sidebar.
var fs = require("fs");
var path = require("path");
var assert = require("assert");
var summary = require("./cash-health-summary.js");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

var marker = "Forecast sidebar only (body[data-bw-view=\"calendar\"])";
var at = css.indexOf(marker);
assert.ok(at > 0, "Forecast-only section present");
var tail = css.slice(css.lastIndexOf("/*", at));
// It lives inside the final desktop-only media block (nothing after it but that block's closing brace).
assert.strictEqual(tail.slice(tail.lastIndexOf("}") + 1).trim(), "", "section is at the end of the desktop block");
var inner = tail.replace(/\/\*[\s\S]*?\*\//g, "");
var rules = (inner.match(/[^{}]+\{[^{}]*\}/g) || []).map(function (r) {
  return { sel: r.slice(0, r.indexOf("{")).trim(), body: r.slice(r.indexOf("{") + 1, r.lastIndexOf("}")) };
});
assert.ok(rules.length > 20, "expected the Forecast-only rule set");

var S = 'body[data-bw-view="calendar"] .app-layout .sidebar';
rules.forEach(function (r) {
  r.sel.split(",").forEach(function (raw) {
    var sel = raw.trim();
    assert.ok(sel.indexOf(S) === 0, "Forecast-only selector: " + sel);
    assert.ok(!/transactions|settings|reports|reimbursements/.test(sel), "no other page: " + sel);
  });
});
assert.ok(!/@media|grid-template-columns|width:\s*\d+px/.test(inner.replace(/width: 1px/g, "")), "no layout/width/media changes");
function rootRule() {
  return rules.filter(function (r) {
    return r.sel === S;
  })[0];
}
function rule(selPart, propRe) {
  var hit = rules.filter(function (r) {
    return r.sel.indexOf(selPart) >= 0 && (!propRe || propRe.test(r.body));
  });
  assert.ok(hit.length, "rule for " + selPart + (propRe ? " " + propRe : ""));
  return hit[0];
}

// 1. Cash Health: the kicker (and its warning icon) leave the screen but stay for assistive tech.
{
  var k = rule(".cash-health-card--negative .cash-health-card__kicker");
  assert.ok(/position:\s*absolute/.test(k.body) && /clip/.test(k.body) && /width:\s*1px/.test(k.body), "visually hidden technique");
  assert.ok(!/display:\s*none|visibility:\s*hidden|font-size:\s*0/.test(k.body), "not removed from the accessibility tree");
  assert.ok(/--sb-primary-size:\s*20px/.test(rootRule().body), "amount ~20px");
  assert.ok(/#sidebarMonthLow \.cash-health-month-low__amount/.test(inner), "lowest-balance amount styled");
  var amt = rule("#sidebarMonthLow .cash-health-month-low__amount");
  var lab = rule("#sidebarMonthLow .cash-health-month-low__label");
  var px = function (b) { return parseFloat(/font-size:\s*([\d.]+)px/.exec(b)[1]); };
  assert.ok(px(amt.body) > px(lab.body), "monthly low amount larger than its label");
  assert.ok(/font-weight:\s*600/.test(amt.body), "amount semibold");
  var when = rule(".cash-health-card__when");
  assert.ok(px(when.body) < 20 && /--sb-support-color/.test(when.body), "date smaller and neutral");
}
// The sentence, tone and behaviour still come from the same copy: only styling hides it.
{
  var copy = summary.buildCashHealthCopy(
    { state: "negative", windowDays: 90, todayIso: "2026-12-08", anchor: { date: "2027-01-14", amount: -152 }, lowest: { date: "2027-01-14", amount: -152 } },
    null
  );
  assert.strictEqual(copy.kicker, "Negative balance projected", "warning wording preserved in the copy / detail view");
  assert.ok(copy.ariaLabel.indexOf("Negative balance projected") === 0, "button aria-label announces the warning");
  var fn = function (name) {
    var i = app.indexOf("function " + name + "(");
    var j = app.indexOf("\n}\n", i);
    return app.slice(i, j + 2);
  };
  var html = new Function(
    "escapeHtml",
    fn("cashHealthStatusIconHtml") + fn("cashHealthCardHtml") + "return cashHealthCardHtml;"
  )(function (s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
  })(copy);
  assert.ok(html.indexOf("cash-health-card__kicker") >= 0 && html.indexOf("Negative balance projected") >= 0, "kicker text stays in the markup");
  assert.ok(html.indexOf('aria-label="Negative balance projected.') >= 0, "aria-label on the detail button");
  assert.ok(html.indexOf("data-cash-health-open") >= 0 && html.indexOf("cash-health-card__chevron") >= 0, "chevron + detail click kept");
  // Other states keep their visible kicker: only the negative tone is hidden.
  assert.ok(!/cash-health-card--(below|healthy)[^{,]*cash-health-card__kicker/.test(inner), "below-buffer and healthy kickers untouched");
}

// 2. Needs Review.
{
  assert.ok(/color:\s*var\(--accent\)/.test(rule("#sidebarPendingTitle").body), "dark green heading (--accent #0B3D2E)");
  var chip = rule("#sidebarPendingStatus:has(.pending-count__n)");
  assert.ok(/rgba\(11, 61, 46/.test(chip.body) && /border-radius:\s*999px/.test(chip.body), "subtle green count indicator");
  assert.ok(/pending-count__p\s*\{/.test(inner) && /display:\s*none/.test(rule(".pending-count__p").body), "parentheses hidden only in the Forecast sidebar");
  assert.ok(!/background:/.test(rule("#sidebarPendingTxCard:not(.sidebar-pending--empty)").body), "no card background tint");
  assert.ok(/margin-top:\s*var\(--sb-card-gap\)/.test(rule("#sidebarPendingTxCard:not(.sidebar-pending--empty)").body), "gap above Needs Review (was overridden to 0)");
  assert.ok(/--sb-card-gap:\s*12px/.test(rootRule().body), "card gap 12px");
  var name = rule("#sidebarPendingTxCard .pending-attn-name");
  assert.ok(/font-size:\s*14\.5px/.test(name.body), "names slightly larger");
}
assert.ok(inner.indexOf(".pending-attn-meta") < 0, "estimate/due-date style left as the refinement defines it (12.5px regular muted)");
assert.ok(inner.indexOf(".is-overdue") < 0 && inner.indexOf(".is-critical") < 0, "overdue and critical indicators untouched");
assert.ok(inner.indexOf("pending-attn-indicator") < 0 && inner.indexOf("pending-attn-chevron") < 0, "chevrons and dividers untouched");

// The count markup keeps "(2)" as text for every other view and is announced without the parentheses.
{
  var i = app.indexOf("const setPendingCount = (n) => {");
  assert.ok(i > 0, "count helper");
  var body = app.slice(i, app.indexOf("};", i) + 2);
  var el = { innerHTML: "", hidden: true };
  new Function("sidebarPendingStatus", "const f = " + body.replace("const setPendingCount = ", "") + "; f(2);")(el);
  assert.ok(el.hidden === false);
  assert.strictEqual(el.innerHTML.replace(/<[^>]+>/g, ""), "(2)", "text content is still (2)");
  assert.strictEqual((el.innerHTML.match(/aria-hidden="true"/g) || []).length, 2, "parentheses hidden from assistive tech");
  assert.ok(app.indexOf("setPendingCount(reviewRows.length)") > 0, "used for the count");
  assert.ok(app.indexOf('setPendingStatus("Unavailable")') > 0, "unavailable state unchanged");
}

// 3. Reconciliation keeps its date and full-width button (refinement rules intact).
assert.ok(/button\.sidebar-reconcile__action\s*\{[^}]*width:\s*100%/.test(css), "full-width Reconcile balance button");
assert.ok(/id="sidebarReconcileDetail"/.test(fs.readFileSync(path.join(__dirname, "calendar", "index.html"), "utf8")), "date stays in the Reconciliation card");

// 4. Monthly Cash Flow.
{
  assert.ok(/--sb-ink/.test(rule("totals-compact__row--expense .totals-compact__v").body), "expenses neutral dark");
  assert.ok(!/totals-compact__row--income/.test(inner), "income green untouched");
  assert.ok(/--sb-neg/.test(rule("totals-compact__row--net .totals-compact__v.danger").body), "red only for negative net");
  var kk = rule("#sidebarBodyMonth .totals-compact__k");
  var vv = rule("#sidebarBodyMonth .totals-compact__v");
  var net = rules.filter(function (r) {
    return /totals-compact__row--net \.totals-compact__v$/.test(r.sel);
  })[0];
  var pxv = function (b) { return parseFloat(/font-size:\s*([\d.]+)px/.exec(b)[1]); };
  assert.ok(pxv(kk.body) < pxv(vv.body), "labels smaller than amounts");
  assert.ok(pxv(net.body) > pxv(vv.body), "net cash flow is the most prominent figure");
  assert.ok(/border-top:\s*1px solid/.test(css.slice(css.indexOf("totals-compact__row--net {"))), "subtle divider above net kept");
  rule(".sidebar-fqh__row--reconciled");
  assert.ok(/display:\s*none/.test(rule(".sidebar-fqh__row--reconciled").body), "duplicate Reconciled through row removed from the card");
  assert.ok(app.indexOf("sidebar-fqh__row sidebar-fqh__row--reconciled") > 0, "row still built, only hidden in the Forecast sidebar");
  assert.ok(app.indexOf("Cash pressure") > 0, "other hint rows still built");
  assert.ok(/#sidebarForecastHints:not\(:has\(/.test(inner), "empty hints container collapses");
}

// 5. Contrast: text colours used for the new hierarchy meet 4.5:1 on white.
function lum(hex) {
  var n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
    .map(function (v) {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    })
    .reduce(function (a, v, i) { return a + v * [0.2126, 0.7152, 0.0722][i]; }, 0);
}
function contrast(hex) {
  return 1.05 / (lum(hex) + 0.05);
}
function mix(a, b, pct) {
  var pa = parseInt(a.slice(1), 16), pb = parseInt(b.slice(1), 16);
  var ch = function (s) { return Math.round(((pa >> s) & 255) * pct + ((pb >> s) & 255) * (1 - pct)); };
  return "#" + [16, 8, 0].map(function (s) { return ch(s).toString(16).padStart(2, "0"); }).join("");
}
[["accent heading / count", "#0B3D2E"], ["support text", "#5b6778"], ["ink", "#1e293b"], ["muted negative", mix("#a73744", "#78716c", 0.72)], ["income green", "#005a4a"]].forEach(function (c) {
  assert.ok(contrast(c[1]) >= 4.5, c[0] + " contrast " + contrast(c[1]).toFixed(2) + " >= 4.5");
});

// 6. Scope: tour highlights and non-Forecast sidebars untouched.
assert.ok(css.indexOf("#sidebarPendingTxCard.bw-tour-target--needs-review") > 0, "tour highlight rules kept");
assert.ok(css.indexOf("#sidebarCashHealthCard.bw-tour-support-highlight--sidebar-soft::before") > 0, "tour Cash Health highlight kept");
["calendar", "transactions", "settings", "reports"].forEach(function (p) {
  var f = path.join(__dirname, p, "index.html");
  if (fs.existsSync(f)) assert.ok(/id="sidebarPendingStatus"/.test(fs.readFileSync(f, "utf8")), p + ": sidebar markup unchanged");
});

console.log("forecast-sidebar-refinement.test.js ok");
