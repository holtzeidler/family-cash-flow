var fs = require("fs");
var path = require("path");
var assert = require("assert");

var signup = fs.readFileSync(path.join(__dirname, "signup/signup.js"), "utf8");
var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");

function functionBody(src, name) {
  var start = src.indexOf("function " + name + "(");
  assert.ok(start >= 0, name);
  var next = src.indexOf("\nfunction ", start + 1);
  var end = next > start ? next : src.length;
  return src.slice(start, end);
}

var reveal = functionBody(signup, "revealAccountSetupStepHead");
assert.ok(reveal.indexOf('block: "start"') >= 0, "a new step opens with its heading at the top");
assert.ok(reveal.indexOf('behavior: "auto"') >= 0, "the step change does not animate");

var step = functionBody(signup, "setAccountSetupWizardStep");
assert.ok(step.indexOf("revealAccountSetupStepHead()") > step.indexOf("persistAccountSetupWizardMeta"), "saved progress still persists, then the new step is shown from the top");
assert.ok(functionBody(signup, "setAccountSetupStep3Phase").indexOf("revealAccountSetupStepHead()") >= 0);
assert.ok(functionBody(signup, "setAccountSetupExpensePhase").indexOf("revealAccountSetupStepHead()") >= 0);
assert.ok(functionBody(signup, "focusAccountSetupAccountNameInput").indexOf("preventScroll: true") >= 0, "focusing the account name does not scroll the heading away");

assert.ok(
  css.indexOf("content: attr(data-mobile-label)") >= 0 &&
    css.indexOf(".bw-tour-target--calendar-add .cal-daynum::before") >= 0,
  "the mobile tour highlight keeps the date"
);
assert.ok(css.indexOf('content: "+ Add item"') >= 0, "the add cue stays on the highlighted day");
assert.ok(
  css.indexOf('body[data-bw-view="reports"] .reports-chart-toolbar') >= 0 &&
    css.indexOf("flex-direction: column") >= 0,
  "the reports header stacks on a phone"
);

console.log("mobile-usability-batch.test.js ok");
