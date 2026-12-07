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
    extractFunction(appSrc, "acceptedMonthItemList"),
    extractFunction(appSrc, "calendarSnapshotUsable"),
    extractFunction(appSrc, "calendarLoadStillCurrent"),
  ].join("\n") +
    "\nthis.acceptedMonthItemList = acceptedMonthItemList;" +
    "\nthis.calendarSnapshotUsable = calendarSnapshotUsable;" +
    "\nthis.calendarLoadStillCurrent = calendarLoadStillCurrent;",
  sandbox
);

const { acceptedMonthItemList, calendarSnapshotUsable, calendarLoadStillCurrent } = sandbox;

const januaryBills = [
  { id: 1, date: "2027-01-03", kind: "income", amount: 2200, category_id: 4, expected_transaction_id: 9 },
  { id: 2, date: "2027-01-07", kind: "expense", amount: 55, category_id: 8, expected_transaction_id: 12 },
];
const decemberBills = [
  { id: 8, date: "2026-12-07", kind: "expense", amount: 55, category_id: 8, expected_transaction_id: 12 },
];

// 1. A missing, null, or malformed expected list is not an empty month.
assert(acceptedMonthItemList(null) === null, "null response is incomplete");
assert(acceptedMonthItemList(undefined) === null, "missing response is incomplete");
assert(acceptedMonthItemList({}) === null, "object without items is incomplete");
assert(acceptedMonthItemList({ items: null }) === null, "null items is incomplete");
assert(acceptedMonthItemList({ items: {} }) === null, "non-list items is incomplete");
assert(acceptedMonthItemList([]) === null, "a bare array is incomplete");

// 2. A genuine empty month stays empty and complete.
const empty = acceptedMonthItemList({ items: [] });
assert(Array.isArray(empty) && empty.length === 0, "genuine empty list is accepted");

// 3. Recurring income and expenses in a real list are kept.
const recurring = acceptedMonthItemList({ items: januaryBills });
assert(recurring.length === 2 && recurring[0].amount === 2200 && recurring[1].amount === 55, "recurring lines stay in the list");

// 4. Previous month items are not treated as the newly selected month.
const previousMonth = {
  fid: 3,
  ym: "2026-12",
  mode: "both",
  epoch: 1,
  actualItems: [],
  expectedItems: decemberBills,
  extraActual: [],
  extraExpected: [],
};
assert(
  calendarSnapshotUsable(previousMonth, { fid: 3, ym: "2027-01", mode: "both", epoch: 1 }) === false,
  "December snapshot cannot paint January"
);

// 5. Snapshots must match family, month, mode, and load epoch.
const january = {
  fid: 3,
  ym: "2027-01",
  mode: "both",
  epoch: 2,
  actualItems: [],
  expectedItems: januaryBills,
  extraActual: [],
  extraExpected: [],
};
assert(calendarSnapshotUsable(january, { fid: 3, ym: "2027-01", mode: "both", epoch: 2 }), "matching snapshot is usable");
assert(calendarSnapshotUsable(january, { fid: 9, ym: "2027-01", mode: "both", epoch: 2 }) === false, "wrong family is rejected");
assert(calendarSnapshotUsable(january, { fid: 3, ym: "2027-01", mode: "expected", epoch: 2 }) === false, "wrong mode is rejected");
assert(calendarSnapshotUsable(january, { fid: 3, ym: "2027-01", mode: "both", epoch: 3 }) === false, "stale epoch is rejected");
assert(
  calendarSnapshotUsable({ ...january, expectedItems: null }, { fid: 3, ym: "2027-01", mode: "both", epoch: 2 }) === false,
  "snapshot without an expected list is not complete"
);

// 6. Rapid navigation and out-of-order responses: only the current generation, family, month, and mode apply.
const januaryReq = { gen: 4, fid: 3, month: "2027-01", mode: "both" };
const onFebruary = { gen: 5, fid: 3, month: "2027-02", mode: "both" };
assert(calendarLoadStillCurrent(januaryReq, onFebruary) === false, "a late January response does not apply on February");
assert(
  calendarLoadStillCurrent(
    { gen: 7, fid: 3, month: "2027-03", mode: "both" },
    { gen: 8, fid: 3, month: "2027-01", mode: "both" }
  ) === false,
  "returning to an earlier month ignores the month that was abandoned"
);
assert(
  calendarLoadStillCurrent(januaryReq, { gen: 4, fid: 3, month: "2027-01", mode: "both" }),
  "the in-flight month still applies"
);
assert(
  calendarLoadStillCurrent(januaryReq, { gen: 4, fid: 4, month: "2027-01", mode: "both" }) === false,
  "a family switch drops the previous family's response"
);

// 7. A failed response is not stored; a later valid list is.
const cache = new Map();
function rememberMonth(key, data) {
  const items = acceptedMonthItemList(data);
  if (!items) return false;
  cache.set(key, { items });
  return true;
}
assert(rememberMonth("3|expected|2027-01", { error: "unavailable" }) === false, "failed shape is not cached");
assert(cache.has("3|expected|2027-01") === false, "failed month is absent from the cache");
assert(rememberMonth("3|expected|2027-01", { items: januaryBills }), "a successful retry is cached");
assert(cache.get("3|expected|2027-01").items.length === 2, "retry keeps both recurring lines");
assert(rememberMonth("3|expected|2027-04", { items: [] }), "a new account's empty month is cached as empty");
assert(cache.get("3|expected|2027-04").items.length === 0, "established empty month stays empty");

const loadBody = extractFunction(appSrc, "loadMonthAndCalendar");
assert(loadBody.indexOf("calendarSnapshotUsable") >= 0, "cached months are checked before they paint");
assert(loadBody.indexOf("state.calendarItemsMonth = viewedYm") >= 0, "a complete load records the month its lines belong to");
assert(
  extractFunction(appSrc, "renderCalendar").indexOf("renderCalendar-skipped-stale-month") >= 0,
  "retained lines are not drawn on the newly selected month"
);
assert(
  extractFunction(appSrc, "applyMonthItemsFailure").indexOf("calendarGoodLoadStillCurrent") >= 0,
  "a failed load cannot keep another month's lines"
);
assert(
  loadBody.indexOf('calendarDataHealth.items === "ok"') >= 0,
  "Monthly Cash Flow is marked ready only after the item load succeeds"
);
assert(
  loadBody.indexOf("await Promise.all([dailyPromise, txPromise, expectedPromise])") >= 0,
  "desktop and mobile both wait for expected transactions before the month is complete"
);
const extrasBody = extractFunction(appSrc, "loadCalendarExtras");
assert(extrasBody.indexOf("calendarLoadStillCurrent") >= 0, "neighbor transactions ignore a stale response");
assert(extrasBody.indexOf("state.calendarExtraExpectedItems = []") < 0, "a stale neighbor failure does not wipe the month");
const expectedBody = extractFunction(appSrc, "loadExpectedCalendar");
assert(expectedBody.indexOf("acceptedMonthItemList") >= 0, "expected items must be a real list");
assert(expectedBody.indexOf("state.monthExpectedItems = []") < 0, "loading does not blank the previous month into the new one");
assert(appSrc.indexOf("function forecastCalendarNeedsLoad") >= 0, "returning to the calendar still loads when the month is not ready");
assert(appSrc.indexOf("if (forecastCalendarNeedsLoad()) void loadMonthAndCalendar()") >= 0, "checkout return uses the normal month load");

console.log("calendar load integrity ok");
