var fs = require("fs");
var path = require("path");
var assert = require("assert");

var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function functionBody(src, name) {
  var start = src.indexOf("function " + name + "(");
  assert.ok(start >= 0, name);
  var next = src.indexOf("\nfunction ", start + 1);
  var nextAsync = src.indexOf("\nasync function ", start + 1);
  var end = [next, nextAsync, src.length]
    .filter(function (i) {
      return i > start;
    })
    .sort(function (a, b) {
      return a - b;
    })[0];
  return src.slice(start, end);
}

var saved = functionBody(app, "afterBalanceCheckInSaved");
assert.ok(
  saved.indexOf("refreshSidebarForecastHints()") > saved.indexOf("renderCalendar()"),
  "a saved check-in repaints this month's lowest balance from the reloaded daily balances"
);
assert.ok(saved.indexOf("refreshLowBalanceAlert()") > 0, "the 90-day Cash Health card still refreshes");
assert.ok(saved.indexOf("refreshForecastConfidence()") > 0, "forecast confidence still refreshes");

var paint = new Function(
  "state",
  "monthInput",
  "monthSummaryStatus",
  "document",
  [
    functionBody(app, "normalizeIsoDate"),
    functionBody(app, "fmtMoney"),
    functionBody(app, "fmtSignedMoneyDetail"),
    functionBody(app, "fmtDateMedDisplay"),
    functionBody(app, "ymBounds"),
    functionBody(app, "getFamilyEarliestStartingBalanceIso"),
    functionBody(app, "clampIsoRangeToStartingBalance"),
    functionBody(app, "isDateBeforeEarliestStartingBalance"),
    functionBody(app, "familyHasNoAccounts"),
    functionBody(app, "sidebarSummaryPresentation"),
    functionBody(app, "paintSummarySlot"),
    functionBody(app, "tmForecastLowInMonthYm"),
    functionBody(app, "paintSidebarMonthLow"),
    "return paintSidebarMonthLow;",
  ].join("\n")
);

function el() {
  var node = {
    hidden: false,
    textContent: "",
    classList: { toggle: function () {}, remove: function () {}, add: function () {} },
    removeAttribute: function () {},
    replaceChildren: function () {
      var parts = Array.prototype.slice.call(arguments);
      node.children = parts;
      node.textContent = parts.map(function (p) { return p && p.textContent ? p.textContent : ""; }).join("");
    },
  };
  return node;
}

var valueEl = el();
var rowEl = el();
var documentStub = {
  createElement: function () {
    return { className: "", textContent: "" };
  },
  getElementById: function (id) {
    if (id === "sidebarMonthLow") return rowEl;
    if (id === "sidebarMonthLowValue") return valueEl;
    return null;
  },
};
var state = {
  activeFamilyId: 1,
  accountsLoadedFid: 1,
  accounts: [{ starting_balance_date: "2026-01-01" }],
  monthDailyBalances: new Map([
    ["2026-12-02", { end: 20766.77 }],
    ["2026-12-15", { end: 9876.54 }],
  ]),
};
var monthInput = { value: "2026-12" };

paint(state, monthInput, "ready", documentStub)();
assert.strictEqual(valueEl.textContent, "$9,876.54 on Dec 15, 2026");

state.monthDailyBalances.set("2026-12-02", { end: 1200 });
paint(state, monthInput, "ready", documentStub)();
assert.strictEqual(valueEl.textContent, "$1,200.00 on Dec 2, 2026");
assert.strictEqual(valueEl.children[0].className, "cash-health-month-low__amount");
assert.strictEqual(valueEl.children[1].className, "cash-health-month-low__when");

state.monthDailyBalances.set("2026-12-02", { end: -2674.5 });
paint(state, monthInput, "ready", documentStub)();
assert.strictEqual(valueEl.textContent, "−$2,674.50 on Dec 2, 2026");
assert.ok(valueEl.textContent.indexOf("$-") < 0, "minus stays in front of the dollar sign");

console.log("cash-health-month-low.test.js ok");
