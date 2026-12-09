// Monthly Cash Flow (shared desktop sidebar): Income and Expenses are neutral; only Net cash flow carries colour.
var fs = require("fs");
var path = require("path");
var assert = require("assert");

var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

var shared = css.slice(css.lastIndexOf("/*", css.indexOf("Shared financial summary sidebar (Cash Health")));
var rules = (shared.replace(/\/\*[\s\S]*?\*\//g, "").match(/[^{}]+\{[^{}]*\}/g) || []).map(function (r) {
  return { sels: r.slice(0, r.indexOf("{")).split(",").map(function (s) { return s.trim(); }), body: r.slice(r.indexOf("{") + 1, r.lastIndexOf("}")) };
});
var M = "body[data-bw-view] .app-layout .sidebar #sidebarBodyMonth";
function last(sel) {
  var hit = rules.filter(function (r) { return r.sels.indexOf(M + sel) >= 0; });
  assert.ok(hit.length, "shared rule " + sel);
  return hit[hit.length - 1].body;
}

var base = last(" .total .v");
assert.ok(/font-size:\s*14px/.test(base) && /font-weight:\s*500/.test(base) && /color:\s*var\(--sb-ink\)/.test(base), "one size, weight and neutral ink for amounts");
assert.ok(/color:\s*var\(--sb-ink\)/.test(last(" .total--income .v.ok")), "income neutral");
assert.ok(/color:\s*var\(--sb-ink\)/.test(last(" .total--expense .v.danger")), "expenses neutral");
[" .total--income .v.ok", " .total--expense .v.danger"].forEach(function (sel) {
  assert.ok(!/font-|letter-spacing|padding|margin/.test(last(sel)), sel + ": colour only");
});
assert.ok(/color-mix\(in srgb, var\(--ok\) 78%, #64748b\)/.test(last(" .total--net .v.ok")), "net positive green");
assert.ok(/var\(--sb-neg\)/.test(last(" .total--net .v.danger")), "net negative muted red");
var net = last(" .total--net .v");
assert.ok(/font-size:\s*16px/.test(net) && /font-weight:\s*600/.test(net), "net size unchanged");

// Tone follows the displayed (rounded) net: zero is neutral, never green or red.
function fn(name) {
  var i = app.indexOf("function " + name + "(");
  return app.slice(i, app.indexOf("\n}\n", i) + 2);
}
function render(t) {
  var kids = [];
  var totalsEl = { innerHTML: "", classList: { contains: function () { return false; } }, appendChild: function (c) { kids.push(c); } };
  var doc = { createElement: function () { return { className: "", innerHTML: "" }; } };
  new Function("totalsEl", "document", "fmtMoney0", fn("fmtSidebarSummaryLabel") + fn("renderTotals") + "renderTotals(arguments[3]);")(
    totalsEl,
    doc,
    function (n) { return Number(n).toLocaleString("en-US"); },
    t
  );
  return kids;
}
function netClass(n) {
  return /class="v ([a-z]+)"/.exec(render({ income: 10, expense: 5, net: n })[2].innerHTML)[1];
}
assert.strictEqual(netClass(22430), "ok");
assert.strictEqual(netClass(-152), "danger");
assert.strictEqual(netClass(0), "neutral");
assert.strictEqual(netClass(-0.4), "neutral", "shown as $0");
assert.strictEqual(netClass(0.2), "ok", "shown as $1");
var rows = render({ income: 61025, expense: 38596, net: 22430 });
assert.ok(rows[0].innerHTML.indexOf("$61,025") > 0 && rows[1].innerHTML.indexOf("$38,596") > 0 && rows[2].innerHTML.indexOf("$22,430") > 0, "amounts unchanged");

console.log("monthly-cash-flow-colors.test.js ok");
