const fs = require("fs");
const path = require("path");
const vm = require("vm");

const appSrc = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function assert(condition, message) {
  if (!condition) {
    console.error(message);
    process.exit(1);
  }
}

function extractFunction(src, name) {
  const marker = "function " + name + "(";
  const start = src.indexOf(marker);
  assert(start !== -1, "missing function " + name);
  const open = src.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    const ch = src[i];
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  assert(false, "unclosed function " + name);
}

const labels = appSrc.slice(
  appSrc.indexOf("const RECURRENCE_OPTION_LABELS"),
  appSrc.indexOf("function recurrenceLabel")
);
const sandbox = { RECURRENCE_OPTION_LABELS: null };
vm.runInNewContext(labels + "\nthis.RECURRENCE_OPTION_LABELS = RECURRENCE_OPTION_LABELS;", sandbox);
const estimatedMonthlyFromRecurrence = vm.runInNewContext(
  extractFunction(appSrc, "estimatedMonthlyFromRecurrence") + "\nestimatedMonthlyFromRecurrence;",
  {}
);
const obligationRecurrenceLabel = vm.runInNewContext(
  labels +
    extractFunction(appSrc, "recurrenceLabel") +
    "\n" +
    extractFunction(appSrc, "obligationRecurrenceLabel") +
    "\nobligationRecurrenceLabel;",
  {}
);

assert(estimatedMonthlyFromRecurrence(100, "weekly") === 434.5, "weekly monthly estimate is amount × 4.345");
assert(estimatedMonthlyFromRecurrence(100, "biweekly") === 217.25, "biweekly monthly estimate is amount × 2.1725");
assert(estimatedMonthlyFromRecurrence(80, "monthly") === 80, "monthly estimate equals the payment");
assert(estimatedMonthlyFromRecurrence(1200, "yearly") === 100, "annual estimate is amount / 12");
assert(estimatedMonthlyFromRecurrence(1200, "annual") === 100, "annual alias is amount / 12");

assert(obligationRecurrenceLabel("weekly") === "Weekly", "weekly label");
assert(obligationRecurrenceLabel("monthly") === "Monthly", "monthly label");
assert(obligationRecurrenceLabel("yearly") === "Annually", "annual label");
assert(obligationRecurrenceLabel("biweekly") === "Every 2 weeks", "biweekly label stays specific");

const render = extractFunction(appSrc, "renderReportsObligations");
const freqAt = render.indexOf('class="reports-obligation-freq"');
const nextAt = render.indexOf('class="reports-obligation-next"');
assert(freqAt !== -1 && nextAt !== -1 && freqAt < nextAt, "frequency cell comes before the next due date");
assert(render.includes('list.length > 1'), "single-item groups skip the subtotal row");
assert(render.includes("Total monthly expenses"), "unfiltered total label");
assert(render.includes("Filtered monthly total"), "filtered total label");
assert(render.includes("groupFilter || largeOnly"), "filters change the total label");
assert(render.includes("addDaysIso(todayIso, 7)"), "seven-day window is unchanged");
assert(render.includes("r.nextIso >= todayIso && r.nextIso <= weekEndIso"), "upcoming window includes today through seven days ahead");
assert(render.includes("due7.reduce((a, r) => a + r.amt"), "seven-day total sums payment amounts");
assert(render.includes("REPORTS_OBL_LARGE_THRESHOLD"), "large-payment threshold is unchanged");
assert(!render.includes("OBLIGATION_GROUP_ICONS"), "category emojis are not rendered");
assert(appSrc.includes('label: "Recurring expenses"'), "navigation entry renamed");

const header =
  "<th scope=\"col\">Description</th>\n                        <th scope=\"col\" class=\"num\">Payment</th>\n                        <th scope=\"col\" class=\"reports-ob-freq-col\">Frequency</th>\n                        <th scope=\"col\">Next due</th>\n                        <th scope=\"col\" class=\"num reports-ob-est-col\">Est. monthly</th>";
for (const file of ["reports/index.html", "calendar/index.html", "settings/index.html", "transactions/index.html"]) {
  const html = fs.readFileSync(path.join(__dirname, file), "utf8");
  assert(html.includes(">Recurring expenses</h2>"), file + " title");
  assert(
    html.includes("See your regular bills, when they're due and what they cost each month."),
    file + " description"
  );
  assert(html.includes(">Estimated monthly total</div>"), file + " monthly metric");
  assert(html.includes(">Largest payment</div>"), file + " largest metric");
  assert(html.includes(">Due in next 7 days</div>"), file + " week metric");
  assert(html.includes(">Large payments only</span>"), file + " filter label");
  assert(html.includes("Payments of $2,500 or more, or at least $2,500 estimated per month."), file + " helper");
  assert(html.includes(header), file + " column order");
  assert(!html.includes("Recurring cash commitments"), file + " old name removed");
}

console.log("recurring expenses report ok");
