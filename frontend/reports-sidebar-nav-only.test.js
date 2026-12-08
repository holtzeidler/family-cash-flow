// Reports sidebar is report navigation only: Cash Health (with Needs review + Reconciliation) and
// Monthly Cash Flow are hidden while Reports is active, everything else is unchanged.
// Presentation/visibility only: visibility is driven by body[data-bw-view], so switching pages restores it.
var fs = require("fs");
var path = require("path");
var assert = require("assert");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

var marker = "Reports sidebar = report navigation only";
var at = css.indexOf(marker);
assert.ok(at > 0, "nav-only block present");
var endAt = css.indexOf("Desktop sidebar visual refinement (presentation only).", at);
assert.ok(endAt > at, "nav-only block sits before the final desktop refinement block");
var block = css.slice(at, endAt);

function ruleFor(selectorPart) {
  var rules = block.match(/[^{}]+\{[^{}]*\}/g) || [];
  return rules.filter(function (r) {
    return r.slice(0, r.indexOf("{")).indexOf(selectorPart) >= 0;
  });
}

// 1. Hidden only while Reports is active, never anywhere else.
{
  var hide = block.match(/body\[data-bw-view="reports"\] #sidebarCashHealthCard,\s*body\[data-bw-view="reports"\] \.sidebar \.sidebar-section\[data-sidebar-key="month"\]\s*\{\s*display:\s*none\s*!important;?\s*\}/);
  assert.ok(hide, "Cash Health (incl. Needs review + Reconciliation) and Monthly Cash Flow hidden on Reports");
  var all = css.replace(/\/\*[\s\S]*?\*\//g, "").match(/[^{}]+\{[^{}]*display:\s*none\s*!important[^{}]*\}/g) || [];
  all.forEach(function (rule) {
    var sels = rule.slice(0, rule.indexOf("{")).split(",");
    if (!/sidebarCashHealthCard|data-sidebar-key="month"/.test(rule.slice(0, rule.indexOf("{")))) return;
    sels.forEach(function (raw) {
      var sel = raw.replace(/\/\*[\s\S]*?\*\//g, "").trim();
      if (!/sidebarCashHealthCard|data-sidebar-key="month"/.test(sel)) return;
      // Existing mobile/collapsed-summary rules and the Settings rule are fine; none may hide it everywhere.
      assert.ok(
        /^body\[data-bw-view="(reports|settings)"\]/.test(sel) || /^body\.mobile-summary-collapsed/.test(sel) || /^\[data-sidebar-key/.test(sel) || sel.indexOf("mobile-summary-collapsed") >= 0 || sel.indexOf("@media") >= 0,
        "no global hide of sidebar cards: " + sel
      );
    });
  });
  // Needs review / Reconciliation live inside the Cash Health card, so they go with it.
  ["Reports"].forEach(function () {
    var cardAt = fs.readFileSync(path.join(__dirname, "reports", "index.html"), "utf8");
    var open = cardAt.indexOf('id="sidebarCashHealthCard"');
    var close = cardAt.indexOf("</section>", open);
    var inner = cardAt.slice(open, close);
    ["sidebarPendingTxCard", "sidebarReconcileRow", "forecastConfidenceCard", "sidebarMonthLow"].forEach(function (id) {
      assert.ok(inner.indexOf('id="' + id + '"') > 0, id + " is inside the hidden Cash Health card");
    });
  });
}

// 2. Nothing is removed from the other pages: markup and the visibility logic are unchanged.
["reports", "calendar", "transactions", "settings", "reimbursements"].forEach(function (page) {
  var file = path.join(__dirname, page, "index.html");
  if (!fs.existsSync(file)) return;
  var html = fs.readFileSync(file, "utf8");
  assert.ok(/id="sidebarCashHealthCard"/.test(html), page + ": Cash Health card still in markup");
  assert.ok(/data-sidebar-key="month"/.test(html), page + ": Monthly Cash Flow card still in markup");
  assert.ok(/id="sidebarPendingTxCard"/.test(html) && /id="sidebarReconcileRow"/.test(html), page + ": Needs review + Reconciliation still in markup");
});
{
  var m = app.match(/function syncSidebarCashHealthCardVisibility\(\) \{[\s\S]*?\n\}/);
  assert.ok(m, "visibility function present");
  assert.ok(/v === "calendar" \|\| v === "transactions" \|\| v === "reports" \|\| v === "reimbursements"/.test(m[0]), "JS visibility rules unchanged (hiding is CSS-only)");
  assert.ok(/document\.body\.dataset\.bwView = v/.test(app), "view switch updates body[data-bw-view] (restores sidebar without refresh)");
  assert.ok(/syncReportsLeftNavVisibility\(v\)/.test(app), "report nav toggled on every top-level view switch");
}

// 3. Navigation hierarchy: larger names, clear group headings, distinct selected report.
{
  var item = ruleFor(".reports-left-nav__item{")[0] || ruleFor(".reports-left-nav__item\n")[0];
  var itemRules = (block.match(/[^{}]+\{[^{}]*\}/g) || []).filter(function (r) {
    return /\.reports-left-nav__item\s*\{/.test(r);
  });
  assert.strictEqual(itemRules.length, 1, "one base item rule");
  var itemCss = itemRules[0];
  // Previously 0.68rem on Reports: slightly larger now (still modest).
  assert.ok(/font-size:\s*0\.8125rem/.test(itemCss), "report names are 13px (was ~10.9px)");
  assert.ok(/padding:\s*8px 10px/.test(itemCss), "more vertical breathing room on items");
  var titleCss = (block.match(/[^{}]*reports-left-nav__section-title\s*\{[^{}]*\}/) || [""])[0];
  assert.ok(/text-transform:\s*uppercase/.test(titleCss) && /font-weight:\s*700/.test(titleCss), "group headings are small caps labels");
  var activeCss = (block.match(/[^{}]*reports-left-nav__item\.is-active\s*\{[^{}]*\}/) || [""])[0];
  assert.ok(/font-weight:\s*650/.test(activeCss) && /inset 3px 0 0/.test(activeCss) && /background:/.test(activeCss), "selected report has weight, tint and accent bar");
  assert.ok(/margin-top:\s*20px/.test(block), "space between report groups");
  // Report names (500) are heavier than nothing, lighter than the selected one (650), headings differ by case.
  assert.ok(/font-weight:\s*500/.test(itemCss), "report names medium weight");
}

// 4. Sidebar width and the mobile picker are untouched.
assert.ok(/body\[data-bw-view="reports"\] \.app-layout\{\s*grid-template-columns:\s*clamp\(218px, 18vw, 238px\) minmax\(0, 1fr\);/.test(css), "sidebar width unchanged");
assert.ok(!/grid-template-columns/.test(block), "nav-only block does not touch layout columns");
assert.ok(/body\[data-bw-view="reports"\] #reportsLeftNav\{\s*display:\s*none\s*!important;/.test(css), "phones still hide the sidebar copy of the menu");
assert.ok(/body\[data-bw-view="reports"\] \.reports-mobile-nav\{\s*display:\s*block;/.test(css), "mobile in-page report picker still shown");
assert.ok(/reportsMobileNav/.test(app) && /reports-mobile-nav__select/.test(app), "mobile picker still built by script");
{
  var phone = block.slice(block.indexOf("@media (max-width: 900px)"));
  assert.ok(/\.sidebar\{\s*padding: 0 0 4px;/.test(phone), "no empty sidebar gap above the picker on phones");
  assert.ok(!/reports-mobile-nav/.test(phone), "picker styling untouched");
}

// 5. Presentation only: nothing in the block touches data, only display/spacing/type/colour.
{
  var bodyOnly = block.replace(/\/\*[\s\S]*?\*\//g, "").replace(/@media[^{]*/g, "");
  var props = (bodyOnly.match(/[a-z-]+(?=:\s)/g) || []);
  var allowed = new Set(["display", "padding", "border", "border-radius", "background", "gap", "margin-top", "padding-top", "font-size", "font-weight", "letter-spacing", "text-transform", "color", "line-height", "border-color", "outline", "outline-offset", "box-shadow"]);
  props.forEach(function (p) {
    assert.ok(allowed.has(p), "only presentation properties in the nav-only block: " + p);
  });
}

// 6. No data/API/caching code changed: the nav build + report loaders are not hidden-state dependent.
assert.ok(!/sidebarCashHealthCard\.hidden\s*=\s*true[^\n]*reports/.test(app), "no JS-based hiding added");

console.log("reports-sidebar-nav-only.test.js ok");
