// Shared financial summary sidebar (desktop): one set of rules for every page that shows the cards.
// Presentation only. Forecast and Transactions render identically; Reports keeps its navigation-only sidebar.
var fs = require("fs");
var path = require("path");
var assert = require("assert");
var summary = require("./cash-health-summary.js");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

var marker = "Shared financial summary sidebar (Cash Health";
var at = css.indexOf(marker);
assert.ok(at > 0, "shared summary section present");
var tail = css.slice(css.lastIndexOf("/*", at));
// It lives inside the final desktop-only media block (nothing after it but that block's closing brace).
assert.strictEqual(tail.slice(tail.lastIndexOf("}") + 1).trim(), "", "section is at the end of the desktop block");
var inner = tail.replace(/\/\*[\s\S]*?\*\//g, "");
var rules = (inner.match(/[^{}]+\{[^{}]*\}/g) || []).map(function (r) {
  return { sel: r.slice(0, r.indexOf("{")).trim(), body: r.slice(r.indexOf("{") + 1, r.lastIndexOf("}")) };
});
assert.ok(rules.length > 20, "expected the Forecast-only rule set");

var S = 'body[data-bw-view] .app-layout .sidebar';
rules.forEach(function (r) {
  r.sel.split(",").forEach(function (raw) {
    var sel = raw.trim();
    assert.ok(sel.indexOf(S) === 0, "shared sidebar selector (no page scope): " + sel);
    assert.ok(!/transactions|settings|reports|reimbursements/.test(sel), "no other page: " + sel);
  });
});
assert.ok(!/@media|grid-template-columns|width:\s*\d+px/.test(inner.replace(/width: 1px/g, "")), "no layout/width/media changes");
assert.ok(!/calendar|transactions|settings|reimbursements/.test(inner), "no page-specific rules in the shared section");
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
  var k = rules.filter(function (r) {
    return /position:\s*absolute/.test(r.body) && r.sel.indexOf("cash-health-card__kicker") >= 0;
  })[0];
  assert.ok(k, "kicker visually hidden");
  ["healthy", "below", "negative"].forEach(function (tone) {
    assert.ok(k.sel.indexOf(".cash-health-card--" + tone + " .cash-health-card__kicker") >= 0, tone + " kicker hidden");
  });
  assert.ok(k.sel.indexOf("--pending") < 0 && !/(^|,)\s*[^,]*\.sidebar \.cash-health-card__kicker\s*(,|$)/.test(k.sel), "loading kicker stays visible");
  assert.ok(/position:\s*absolute/.test(k.body) && /clip/.test(k.body) && /width:\s*1px/.test(k.body), "visually hidden technique");
  assert.ok(!/display:\s*none|visibility:\s*hidden|font-size:\s*0/.test(k.body), "not removed from the accessibility tree");
  assert.ok(/--sb-primary-size:\s*20px/.test(css), "amount ~20px (shared token)");
  var lab = rule("#sidebarMonthLow .cash-health-month-low__label");
  var px = function (b) { return parseFloat(/font-size:\s*([\d.]+)px/.exec(b)[1]); };
  // Lowest balance: amount and date share one size (12-13px) and regular weight; no bold.
  var both = rules.filter(function (r) {
    return r.sel.indexOf("#sidebarMonthLow .cash-health-month-low__amount") >= 0 && r.sel.indexOf("__when") >= 0;
  })[0];
  assert.ok(both, "amount and date styled together");
  assert.ok(px(both.body) >= 12 && px(both.body) <= 13 && /font-weight:\s*400/.test(both.body), "amount and date 13px regular");
  assert.ok(px(lab.body) <= px(both.body), "label not larger than the figures");
  assert.ok(!/font-weight:\s*(5|6|7)\d\d/.test(rule("#sidebarMonthLow .cash-health-month-low__amount").body), "no bold on the amount");
  assert.ok(/display:\s*none/.test(rule("#sidebarMonthLow .cash-health-month-low__year").body), "current-year dates drop the year");
  var horizon = rule(".sidebar-cash-health__horizon");
  assert.ok(px(horizon.body) === 12 && /--sb-heading-color/.test(horizon.body), "Next 90 days: 12px, muted");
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
  assert.strictEqual(
    rules.filter(function (r) { return r.sel.indexOf("cash-health-card__kicker") >= 0; }).length,
    1,
    "one kicker rule for all result states"
  );
}

// 2. Needs Review.
{
  assert.ok(/color:\s*var\(--accent\)/.test(rule("#sidebarPendingTitle").body), "dark green heading (--accent #0B3D2E)");
  var chip = rule("#sidebarPendingStatus:has(.pending-count__n)");
  assert.ok(/rgba\(11, 61, 46/.test(chip.body) && /border-radius:\s*999px/.test(chip.body), "subtle green count indicator");
  assert.ok(/pending-count__p\s*\{/.test(inner) && /display:\s*none/.test(rule(".pending-count__p").body), "parentheses hidden only in the Forecast sidebar");
  assert.ok(!/background:/.test(rule("#sidebarPendingTxCard:not(.sidebar-pending--empty)").body), "no card background tint");
  assert.ok(/margin-top:\s*var\(--sb-card-gap\)/.test(rule("#sidebarPendingTxCard:not(.sidebar-pending--empty)").body), "gap above Needs Review (was overridden to 0)");
  assert.ok(/--sb-card-gap:\s*12px/.test(css), "card gap 12px (shared token)");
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

// 4. Monthly Cash Flow. The Forecast sidebar renders the .total markup (#totals is not --compact there).
{
  var calHtml = fs.readFileSync(path.join(__dirname, "calendar", "index.html"), "utf8");
  assert.ok(/<div class="totals" id="totals">/.test(calHtml), "Forecast uses the non-compact totals markup");
  assert.ok(/<div class="totals" id="totals">/.test(fs.readFileSync(path.join(__dirname, "transactions", "index.html"), "utf8")), "Transactions renders the same .total markup");
  assert.ok(/incomeEl\.className = "total total--income"/.test(app) && /expenseEl\.className = "total total--expense"/.test(app), ".total rows are what render there");
  assert.ok(!/totals-compact/.test(inner), "no dead compact-markup rules in the Forecast section");
  var T = "#sidebarBodyMonth ";
  var pxv = function (b) { return parseFloat(/font-size:\s*([\d.]+)px/.exec(b)[1]); };
  var k = rule(T + ".total .k");
  var v = rule(T + ".total .v");
  var netk = rule(T + ".total--net .k");
  var netv = rule(T + ".total--net .v", /font-size/);
  assert.ok(pxv(k.body) === 13 && /font-weight:\s*400/.test(k.body) && /--sb-support-color/.test(k.body), "Income/Expenses labels 13px regular muted");
  assert.ok(pxv(netk.body) === 13, "Net cash flow label 13px");
  assert.ok(pxv(v.body) === 14 && /font-weight:\s*500/.test(v.body), "Income/Expenses amounts 14px medium");
  assert.ok(pxv(netv.body) >= 15 && pxv(netv.body) <= 16 && /font-weight:\s*600/.test(netv.body), "Net 15-16px semibold");
  assert.ok(pxv(netv.body) > pxv(v.body), "Net slightly more prominent than the other rows");
  assert.ok(/--sb-ink/.test(rule(T + ".total--expense .v.danger").body), "expenses neutral dark");
  assert.ok(/--sb-ink/.test(rule(T + ".total--income .v.ok").body), "income neutral dark (only net carries colour)");
  assert.ok(/--sb-neg/.test(rule(T + ".total--net .v.danger").body), "negative net muted red");
  var padRule = rules.filter(function (r) {
    return /#sidebarBodyMonth \.total$/.test(r.sel);
  })[0];
  assert.ok(padRule && /padding-top:\s*4px/.test(padRule.body) && /padding-bottom:\s*4px/.test(padRule.body), "rows tightened (was 6px)");
}
// Cascade check (the previous attempt targeted markup that never renders): every other rule that can style the
// expense amount, labels or amounts has lower specificity than the Forecast rules, and none is !important.
{
  var spec = function (sel) {
    var s = sel.replace(/\[[^\]]*\]/g, " .a ").replace(/:(not|has|is)\(([^()]*)\)/g, " $2 ");
    var ids = (s.match(/#[\w-]+/g) || []).length;
    var cls = (s.match(/\.[\w-]+/g) || []).length + (s.match(/:[\w-]+/g) || []).filter(function (x) { return !/^::/.test(x); }).length;
    var els = s.replace(/#[\w-]+|\.[\w-]+|:+[\w-]+|[>+~*]/g, " ").split(/\s+/).filter(Boolean).length;
    return ids * 10000 + cls * 100 + els;
  };
  var flat = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/@media[^{]*\{/g, "");
  var all = flat.match(/[^{}]+\{[^{}]*\}/g) || [];
  var ours = {};
  rules.forEach(function (r) { ours[r.sel] = true; });
  function strongest(prop, test) {
    var best = 0;
    all.forEach(function (r) {
      var sel = r.slice(0, r.indexOf("{")), body = r.slice(r.indexOf("{") + 1);
      if (!new RegExp("(^|;|\\s)" + prop + ":").test(body)) return;
      sel.split(",").forEach(function (raw) {
        var one = raw.trim();
        if (ours[one] || !test(one)) return;
        assert.ok(!/!important/.test(body) || !new RegExp(prop + ":[^;]*!important").test(body), "no !important on " + prop + " for " + one);
        best = Math.max(best, spec(one));
      });
    });
    return best;
  }
  var T2 = 'body[data-bw-view] .app-layout .sidebar #sidebarBodyMonth ';
  var expense = function (one) { return /#sidebarBodyMonth/.test(one) && /total--expense|\.v\.danger|\.total \.v|\.v\b/.test(one) && !/totals-compact|total--net|total--income/.test(one) && !/reports"\]|settings"\]/.test(one); };
  assert.ok(spec(T2 + ".total--expense .v.danger") > strongest("color", expense), "expense colour beats every competing rule");
  var kEl = function (one) { return /#sidebarBodyMonth/.test(one) && /\.k$/.test(one.trim()) && !/totals-compact|total--/.test(one) && !/reports"\]|settings"\]/.test(one); };
  assert.ok(spec(T2 + ".total .k") > strongest("font-size", kEl), "label size wins");
  assert.ok(spec(T2 + ".total .k") > strongest("font-weight", kEl), "label weight wins");
  assert.ok(spec(T2 + ".total .k") > strongest("color", kEl), "label colour wins");
  var vEl = function (one) { return /#sidebarBodyMonth/.test(one) && /\.v$/.test(one.trim()) && !/total--|totals-compact/.test(one) && !/reports"\]|settings"\]/.test(one); };
  assert.ok(spec(T2 + ".total .v") > strongest("font-size", vEl), "amount size wins");
  assert.ok(spec(T2 + ".total .v") > strongest("font-weight", vEl), "amount weight wins");
  var nEl = function (one) { return /#sidebarBodyMonth/.test(one) && /total--net \.v$/.test(one.trim()) && !/reports"\]|settings"\]/.test(one); };
  assert.ok(spec(T2 + ".total--net .v") > strongest("font-size", nEl), "net size wins");
  assert.ok(spec(T2 + ".total--net .v") > strongest("font-weight", nEl), "net weight wins");
  assert.ok(app.indexOf("sidebar-fqh__row sidebar-fqh__row--reconciled") > 0, "reconciled-through row still built, only hidden in the Forecast sidebar");
  assert.ok(/display:\s*none/.test(rule(".sidebar-fqh__row--reconciled").body), "duplicate Reconciled through row hidden");
  assert.ok(/#sidebarForecastHints:not\(:has\(/.test(inner), "empty hints container collapses");
}

// Lowest-balance date: the year is its own span only when the date is in the current calendar year.
{
  var i = app.indexOf("const whenFull = fmtDateMedDisplay(low.iso);");
  assert.ok(i > 0, "year split present");
  var seg = app.slice(i, app.indexOf("if (typeof valueEl.replaceChildren", i));
  function run(iso, thisYear) {
    var out = [];
    var mk = function (tag) {
      return { tag: tag, className: "", textContent: "", kids: [], appendChild: function (c) { this.kids.push(c); } };
    };
    var doc = { createElement: mk, createTextNode: function (t) { return { text: t }; } };
    var fmt = function (x) {
      var d = new Date(x + "T12:00:00");
      return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
    };
    var D = function () { return { getFullYear: function () { return thisYear; } }; };
    var whenEl = mk("span");
    new Function("document", "fmtDateMedDisplay", "low", "whenEl", "Date", seg + "; return whenEl;")(doc, fmt, { iso: iso }, whenEl, D);
    return whenEl;
  }
  var cur = run("2026-12-20", 2026);
  assert.strictEqual(cur.textContent, " on Dec 20", "current year: date without year");
  assert.strictEqual(cur.kids[0].className, "cash-health-month-low__year");
  assert.strictEqual(cur.kids[0].textContent, ", 2026", "year kept in its own (CSS-hidden) span");
  var other = run("2027-01-04", 2026);
  assert.strictEqual(other.textContent, " on Jan 4, 2027", "other years keep the year");
  assert.strictEqual(other.kids.length, 0);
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

// 5b. Consistency across pages + Reports exception + Transactions content alignment.
{
  var T = css;
  // Every summary card rule is shared; page-scoped legacy rules cannot out-rank them for the same properties.
  ["calendar", "transactions"].forEach(function (p) {
    var html = fs.readFileSync(path.join(__dirname, p, "index.html"), "utf8");
    ["sidebarCashHealthCard", "sidebarPendingTxCard", "sidebarReconcileRow", "sidebarBodyMonth"].forEach(function (id) {
      assert.ok(html.indexOf('id="' + id + '"') > 0, p + ": " + id);
    });
  });
  var hint = rules.filter(function (r) {
    return /\.sidebar-fqh__row$/.test(r.sel);
  })[0];
  assert.ok(/font-size:\s*10\.25px/.test(hint.body), "hint rows same scale on every page (Transactions used 9.5px)");
  // Reports keeps navigation only.
  assert.ok(/body\[data-bw-view="reports"\] #sidebarCashHealthCard,\s*body\[data-bw-view="reports"\] \.sidebar \.sidebar-section\[data-sidebar-key="month"\]\s*\{\s*display:\s*none\s*!important/.test(css), "Reports hides the summary cards");
  // Transactions content: left-aligned against the sidebar on desktop only.
  var tm = css.indexOf("/* Transactions (desktop): content sits against the sidebar");
  assert.ok(tm > 0, "transactions alignment block");
  var tmBlock = css.slice(tm, css.indexOf("/* ==========", tm));
  assert.ok(/@media \(min-width: 1121px\)/.test(tmBlock), "desktop only (mobile/tablet unchanged)");
  assert.ok(/\.main-column\s*\{\s*align-items:\s*stretch/.test(tmBlock), "content no longer centred in the wide column");
  assert.ok(/margin-left:\s*0/.test(tmBlock) && /margin-right:\s*auto/.test(tmBlock), "panel starts at the sidebar gutter");
  assert.ok(!/grid-template-columns|[\s;{](max-)?width:/.test(tmBlock), "sidebar width and content max-width untouched");
}

// 6. Scope: tour highlights and non-Forecast sidebars untouched.
assert.ok(css.indexOf("#sidebarPendingTxCard.bw-tour-target--needs-review") > 0, "tour highlight rules kept");
assert.ok(css.indexOf("#sidebarCashHealthCard.bw-tour-support-highlight--sidebar-soft::before") > 0, "tour Cash Health highlight kept");
["calendar", "transactions", "settings", "reports"].forEach(function (p) {
  var f = path.join(__dirname, p, "index.html");
  if (fs.existsSync(f)) assert.ok(/id="sidebarPendingStatus"/.test(fs.readFileSync(f, "utf8")), p + ": sidebar markup unchanged");
});

console.log("forecast-sidebar-refinement.test.js ok");
