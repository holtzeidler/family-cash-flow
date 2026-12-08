// The desktop sidebar refinement is presentation-only: one trailing @media (min-width: 1121px)
// block whose every selector is scoped to the sidebar, with no mobile/tablet or global rules.
var fs = require("fs");
var path = require("path");
var assert = require("assert");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var marker = "Desktop sidebar visual refinement (presentation only).";
var markerAt = css.indexOf(marker);
assert.ok(markerAt > 0, "refinement block present");

var mediaAt = css.indexOf("@media (min-width: 1121px) {", markerAt);
assert.ok(mediaAt > markerAt, "block opens with the desktop-only media query");
var block = css.slice(mediaAt);

// Nothing after the refinement block other than the block itself (it is the last thing in the file).
var depth = 0;
var endAt = -1;
for (var i = 0; i < block.length; i++) {
  if (block[i] === "{") depth++;
  else if (block[i] === "}") {
    depth--;
    if (depth === 0) {
      endAt = i;
      break;
    }
  }
}
assert.ok(endAt > 0, "media block closes");
assert.strictEqual(block.slice(endAt + 1).trim(), "", "refinement block is the final block in styles.css");
var inner = block.slice(block.indexOf("{") + 1, endAt).replace(/\/\*[\s\S]*?\*\//g, "");

// No nested media queries (mobile/tablet), no keyframes, no @import, no global selectors.
assert.ok(!/@media|@keyframes|@import|@font-face/.test(inner), "no nested at-rules");
assert.ok(!/mobile-summary-collapsed|bw-mobile|\.mobile-/.test(inner), "mobile rules untouched");

var scope = "body[data-bw-view] .app-layout .sidebar";
var forecastScope = 'body[data-bw-view="calendar"] .app-layout .sidebar';
var rules = inner.match(/[^{}]+\{[^{}]*\}/g) || [];
assert.ok(rules.length > 30, "expected the full set of refinement rules");
rules.forEach(function (rule) {
  var selectors = rule.slice(0, rule.indexOf("{")).split(",");
  selectors.forEach(function (raw) {
    var sel = raw.replace(/\/\*[\s\S]*?\*\//g, "").trim();
    // The refinement covers every page sidebar; the trailing Forecast-only section is scoped to the calendar view.
    assert.ok(sel.indexOf(scope) === 0 || sel.indexOf(forecastScope) === 0, "selector is sidebar-scoped: " + sel);
    assert.ok(!/#reportsLeftNav|reports-left-nav/.test(sel), "Reports submenu is not restyled: " + sel);
  });
});

// Typography hierarchy targets from the design brief (desktop).
function has(re, msg) {
  assert.ok(re.test(inner), msg);
}
has(/--sb-primary-size:\s*23px/, "primary Cash Health figure 22-24px");
has(/\.cash-health-card__amount\s*\{[^}]*font-size:\s*var\(--sb-primary-size\)[^}]*font-weight:\s*600/, "primary figure semibold");
has(/--sb-heading-size:\s*11\.5px[\s\S]*--sb-heading-weight:\s*500/, "headings 11-12px medium");
has(/--sb-body-size:\s*14px/, "names 14px");
has(/\.pending-attn-name\s*\{[^}]*font-size:\s*14px;[^}]*font-weight:\s*500/, "transaction names 14px medium");
has(/\.pending-attn-meta\s*\{[^}]*font-size:\s*12\.5px;[^}]*font-weight:\s*400/, "dates/estimates 12-13px regular");
has(/totals-compact__row--net \.totals-compact__v\s*\{[^}]*font-size:\s*18px;[^}]*font-weight:\s*600/, "net cash flow 16-18px semibold");
has(/totals-compact__v\s*\{[^}]*font-size:\s*15px;[^}]*font-weight:\s*500/, "income/expenses secondary to net");
has(/button\.sidebar-reconcile__action\s*\{[^}]*font-size:\s*13\.5px;[^}]*font-weight:\s*500/, "action buttons 13-14px medium");
has(/tabular-nums/, "tabular numerals for figures");

// Cash Health, Needs Review, Reconciliation and Monthly Cash Flow are separate card surfaces.
["#sidebarPendingTxCard", "#sidebarReconcileRow", '.card[data-sidebar-key="month"]', "#sidebarCashHealthCard::before"].forEach(function (s) {
  assert.ok(inner.indexOf(scope + " " + s) !== -1, "card surface for " + s);
});

// The established financial colors are not redefined by the refinement.
assert.ok(!/--ok\s*:|--danger\s*:/.test(inner), "green/red tokens are not redefined");

// Markup, JS and the mobile sidebar are not part of this change: version is shared by all pages.
var html = fs.readFileSync(path.join(__dirname, "calendar", "index.html"), "utf8");
assert.ok(/id="sidebarCashHealthCard"/.test(html) && /id="sidebarPendingTxCard"/.test(html) && /id="sidebarReconcileRow"/.test(html), "sidebar DOM unchanged");

console.log("sidebar-desktop-refinement.test.js passed");
