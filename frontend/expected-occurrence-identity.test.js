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

const sandbox = {};
vm.runInNewContext(
  [
    extractFunction(appSrc, "normalizeIsoDate"),
    extractFunction(appSrc, "txnBreakdownDedupeKey"),
    extractFunction(appSrc, "expectedOccurrenceIdentity"),
    extractFunction(appSrc, "suppressedExpectedOccurrenceIds"),
    extractFunction(appSrc, "expectedItemsForForecast"),
    extractFunction(appSrc, "dedupeCalendarDayTransactions"),
    extractFunction(appSrc, "isTxnBreakdownExpectedRow"),
    extractFunction(appSrc, "dedupeTxnBreakdownActualAndExpected"),
  ].join("\n") +
    "\nthis.expectedItemsForForecast = expectedItemsForForecast;" +
    "\nthis.dedupeCalendarDayTransactions = dedupeCalendarDayTransactions;" +
    "\nthis.dedupeTxnBreakdownActualAndExpected = dedupeTxnBreakdownActualAndExpected;",
  sandbox
);

const expenseA = {
  expected_transaction_id: 2,
  date: "2026-12-15",
  occurrence_date: "2026-12-15",
  kind: "expense",
  amount: "55.00",
  category_id: 4,
  description: "Utilities",
};
const expenseB = { ...expenseA, expected_transaction_id: 8, description: "Second utilities" };
const incomeA = {
  expected_transaction_id: 3,
  date: "2026-12-16",
  occurrence_date: "2026-12-16",
  kind: "income",
  amount: "80.00",
  category_id: 1,
  description: "Pay",
};
const incomeB = { ...incomeA, expected_transaction_id: 9, description: "Second pay" };
const onceA = { ...expenseA, expected_transaction_id: 11, date: "2026-12-20", occurrence_date: "2026-12-20" };
const onceB = { ...onceA, expected_transaction_id: 12, description: "One-time copy" };
const moved = { ...expenseA, expected_transaction_id: 2, occurrence_date: "2026-11-15", date: "2026-12-15" };
const duplicate = { ...expenseA };

const both = sandbox.expectedItemsForForecast(
  [expenseA, expenseB, incomeA, incomeB, onceA, onceB, moved, duplicate],
  [],
  "expected"
);
assert(both.length === 7, "distinct series, one-time items, and a moved occurrence all stay");
assert(
  both.filter((it) => it.expected_transaction_id === 2).length === 2,
  "two occurrences of one series both stay"
);

const paired = sandbox.dedupeCalendarDayTransactions(
  [expenseA, expenseB, incomeA, incomeB],
  [
    { id: 1, date: "2026-12-15", kind: "expense", amount: "55.00", category_id: 4 },
    { id: 4, date: "2026-12-16", kind: "income", amount: "80.00", category_id: 1 },
  ]
);
assert(paired.actuals.length === 2, "both posted transactions stay");
assert(
  paired.expected.map((it) => it.expected_transaction_id).sort((a, b) => a - b).join(",") === "8,9",
  "one posted transaction hides only the lower matching occurrence"
);

const twoPosted = sandbox.dedupeCalendarDayTransactions(
  [expenseA, expenseB],
  [
    { id: 1, date: "2026-12-15", kind: "expense", amount: "55.00", category_id: 4 },
    { id: 2, date: "2026-12-15", kind: "expense", amount: "55.00", category_id: 4 },
  ]
);
assert(twoPosted.actuals.length === 2, "two identical posted expenses both stay");
assert(twoPosted.expected.length === 0, "two posted expenses hide two matching expected occurrences");

const breakdown = sandbox.dedupeTxnBreakdownActualAndExpected([
  { id: 1, date: "2026-12-15", kind: "expense", amount: 55, category_id: 4 },
  { id: "exp-2-2026-12-15", expected_transaction_id: 2, occurrence_date: "2026-12-15", date: "2026-12-15", kind: "expense", amount: 55, category_id: 4 },
  { id: "exp-8-2026-12-15", expected_transaction_id: 8, occurrence_date: "2026-12-15", date: "2026-12-15", kind: "expense", amount: 55, category_id: 4 },
]);
assert(
  breakdown.map((row) => row.id).join(",") === "1,exp-8-2026-12-15",
  "day breakdown keeps the unpaired expected row"
);

assert(appSrc.includes('window.location.href = "/"'), "logout leaves the page so memory caches do not survive");
assert(
  appSrc.includes("function invalidateCalendarMonthDaily()") &&
    appSrc.slice(appSrc.indexOf("function invalidateCalendarMonthDaily()"), appSrc.indexOf("function invalidateCalendarMonthDaily()") + 500).includes("calendarMonthItemsCache.clear()"),
  "forecast invalidation drops cached month items"
);
assert(
  appSrc.includes("expectedItemsForForecast(") && appSrc.includes("function computeMonthSummaryTotalsFromState"),
  "Monthly Cash Flow uses the same occurrence pairing"
);

console.log("expected occurrence identity ok");
