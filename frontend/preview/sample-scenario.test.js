var fs = require("fs");
var path = require("path");
var vm = require("vm");

var scenarioPath = path.join(__dirname, "sample-scenario.js");
var preview = fs.readFileSync(path.join(__dirname, "preview.js"), "utf8");
var intro = fs.readFileSync(path.join(__dirname, "intro.js"), "utf8");
var month = fs.readFileSync(path.join(__dirname, "month/index.html"), "utf8");
var week = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");
var context = { window: {}, console: console };
vm.runInNewContext(fs.readFileSync(scenarioPath, "utf8"), context);
var scenario = context.window.BW_SAMPLE_SCENARIO;

function fail(message) {
  throw new Error(message);
}

function balanceOn(offset, extra) {
  var balance = scenario.TODAY_BALANCE;
  var low = { offset: 0, end: balance };
  var cursor;
  for (cursor = 0; cursor <= scenario.FINAL_PAY_OFFSET; cursor += 1) {
    scenario.SERIES.forEach(function (item) {
      if (item.offset === cursor) balance += item.amount;
    });
    if (extra && extra.offset === cursor) balance -= extra.amount;
    if (balance < low.end) low = { offset: cursor, end: balance };
  }
  var at = scenario.TODAY_BALANCE;
  for (cursor = 0; cursor <= offset; cursor += 1) {
    scenario.SERIES.forEach(function (item) {
      if (item.offset === cursor) at += item.amount;
    });
    if (extra && extra.offset === cursor) at -= extra.amount;
  }
  return { at: at, low: low };
}

var baseline = balanceOn(scenario.FINAL_PAY_OFFSET);
if (scenario.TODAY_BALANCE !== 8400) fail("today");
if (scenario.BUFFER !== 2500) fail("cushion");
if (baseline.low.end !== 4030 || baseline.low.offset !== 17) fail("low " + baseline.low.end);
if (baseline.low.end - scenario.BUFFER !== 1530) fail("cushion gap");
if (baseline.at !== 6830) fail("final " + baseline.at);
if (scenario.TODAY_BALANCE + scenario.DEMO_BANK_DELTA !== 8250) fail("bank example");
var transfer = scenario.SERIES.filter(function (item) { return item.offset === 5; })[0];
if (!transfer || transfer.amount !== -2000 || transfer.offset >= 7) fail("transfer");
var furniture = balanceOn(scenario.FINAL_PAY_OFFSET, { offset: 8, amount: 1500 });
if (furniture.low.end !== 2530) fail("furniture " + furniture.low.end);
if (furniture.low.end < scenario.BUFFER) fail("furniture crossed the cushion");
var warning = balanceOn(scenario.FINAL_PAY_OFFSET, { offset: 8, amount: 2000 });
if (!(warning.low.end < scenario.BUFFER)) fail("warning case stayed above the cushion");

["Spot a problem", "shortage", "4850", "1925", "3240"].forEach(function (stale) {
  if (preview.indexOf(stale) !== -1) fail("preview still has " + stale);
  if (intro.indexOf(stale) !== -1) fail("intro still has " + stale);
});
if (preview.indexOf("BW_SAMPLE_SCENARIO") === -1 || intro.indexOf("BW_SAMPLE_SCENARIO") === -1) {
  fail("previews do not share the scenario");
}
if (preview.indexOf('title: "See what\'s coming"') === -1) fail("month tour title");
if (preview.indexOf("See what's coming.") !== -1) fail("month tour title period");
if (preview.indexOf("$2,000") !== -1 || preview.indexOf("$2,500") !== -1) fail("month tour hardcodes scenario amounts");
if (preview.indexOf("wholeMoney(BUFFER)") === -1) fail("month tour cushion source");
if (preview.indexOf("Free for 14 days · No credit card required") === -1) fail("month tour trial");
if (preview.indexOf("No bank connection required") !== -1) fail("month tour old trial");
if (month.indexOf(">Start my free forecast</a>") === -1) fail("month header cta");
if (week.indexOf(">Start my free forecast</a>") === -1) fail("week header cta");
if (month.indexOf("Create my forecast") !== -1 || week.indexOf("Create my forecast") !== -1) fail("old header cta");
if (month.indexOf("../preview.js?v=28") === -1) fail("month tour script");
if (preview.indexOf("If your actual checking balance differs from your forecast, update it here. Your future balances adjust automatically.") === -1) fail("reconcile tour copy");
if (preview.indexOf("Future days continue from that balance. Nothing is saved.") !== -1) fail("old reconcile tour copy");
if (month.indexOf("../sample-forecast-cta.js?v=2") === -1) fail("month cta script");
if (month.indexOf("../sample-scenario.js?v=2") === -1) fail("month page script");
if (week.indexOf("./sample-scenario.js?v=2") === -1) fail("week page script");
if (week.indexOf("./intro.js?v=10") === -1) fail("week tour script");
if (week.indexOf("./sample-forecast-cta.js?v=2") === -1) fail("week cta script");
var weekFixedNav = week.slice(week.indexOf("@media (max-width: 768px)"));
if (weekFixedNav.indexOf("body.preview-intro .container {\n          padding-top: var(--preview-nav-h") === -1) {
  fail("week content must start below the fixed mobile header");
}
if (weekFixedNav.indexOf("scroll-padding-top: calc(var(--preview-nav-h") === -1) fail("week anchors must land below the header");
if (intro.indexOf('setProperty("--preview-nav-h"') === -1) fail("week tour must measure the header");
if (intro.indexOf("Make your money work harder") === -1) fail("transfer step");
if (intro.indexOf("Make decisions with confidence") === -1) fail("decision step");
if (intro.indexOf("Start my free forecast") === -1) fail("tour signup");
if (intro.indexOf("See a planned savings transfer") !== -1) fail("old transfer heading");
if (week.indexOf("rgba(185, 28, 28") !== -1) fail("red tour highlight");
if (week.indexOf("Put $2,000 to work.") === -1) fail("week insight");
if (week.indexOf("preferred buffer.") === -1 || week.indexOf("preferred checking balance") !== -1) fail("week insight balance");
if (week.indexOf("What your forecast tells you") === -1) fail("week insight eyebrow");
if (month.indexOf("#92400e") !== -1) fail("positive cushion is still orange");
if (transfer.note.indexOf("does not move the money") === -1) fail("transfer note");

function addDays(date, count) {
  var next = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  next.setDate(next.getDate() + count);
  return next;
}
var yearEnd = addDays(new Date(2026, 11, 30), scenario.TRANSFER_OFFSET);
if (yearEnd.getFullYear() !== 2027 || yearEnd.getMonth() !== 0 || yearEnd.getDate() !== 4) fail("year boundary");
var lowDay = addDays(new Date(2026, 11, 30), scenario.LOW_OFFSET);
if (lowDay.getMonth() !== 0 || lowDay.getDate() !== 16) fail("low crosses the year");
var monthEnd = addDays(new Date(2026, 0, 31), 2);
if (monthEnd.getMonth() !== 1 || monthEnd.getDate() !== 2) fail("month boundary");

console.log("sample-scenario.test.js ok");
