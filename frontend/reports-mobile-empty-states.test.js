// Reports empty states say what the account's data supports, and the phone layout keeps titles, dates and figures
// readable without page overflow. Presentation only: no financial calculation is involved.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  return app.slice(start, app.indexOf("\n}\n", start) + 3);
}

function sliceConst(name) {
  const start = app.indexOf(`const ${name} = {`);
  assert.ok(start >= 0, `found ${name}`);
  return app.slice(start, app.indexOf("\n};\n", start) + 4);
}

const TODAY = "2026-12-09";

function context(env) {
  const fn = new Function(
    "env",
    `const { earliest, mode, loadedFid, rules, status, daily } = env;
     const state = { activeFamilyId: 7, expectedTransactions: rules };
     const expectedTxLoadedFid = loadedFid;
     const reportsBalanceStatus = status;
     const lastProjectionDailyForReports = daily;
     const calendarMode = { value: mode };
     function getFamilyEarliestStartingBalanceIso() { return earliest; }
     function toISODate() { return "${TODAY}"; }
     function nextOccurrenceIsoForRecurringList(tx) { return tx.next || null; }
     ${sliceFn("reportsHistoryEmptyContext")}
     return reportsHistoryEmptyContext;`
  )(env);
  return (start, end) => fn(start, end);
}

const base = { earliest: "2026-12-01", mode: "both", loadedFid: 7, rules: [], status: "loading", daily: [] };

// New customer: the range reaches back to the starting balance and the forecast has upcoming items.
assert.strictEqual(context({ ...base, rules: [{ next: "2026-12-15" }] })("2026-11-09", TODAY), "new");
assert.strictEqual(
  context({ ...base, status: "ready", daily: [{ date: "2026-12-20", net_cashflow: -120 }] })("2026-11-09", TODAY),
  "new",
  "an upcoming forecast item also counts"
);
// Established customer choosing a range that starts after the starting balance: an ordinary empty range.
assert.strictEqual(context({ ...base, earliest: "2025-01-01", rules: [{ next: "2026-12-15" }] })("2026-11-09", TODAY), "range");
// A range that ends before today can't speak for history either.
assert.strictEqual(context({ ...base, rules: [{ next: "2026-12-15" }] })("2026-11-09", "2026-12-05"), "range");
// No transactions at all: nothing since the starting balance and no recurring items.
assert.strictEqual(context(base)("2026-11-09", TODAY), "none");
// Recurring items not loaded for this account: never claim "none" or "new".
assert.strictEqual(context({ ...base, loadedFid: 3, rules: [{ next: "2026-12-15" }] })("2026-11-09", TODAY), "range");
// Expected-only view leaves posted transactions out, so emptiness says nothing about history.
assert.strictEqual(context({ ...base, mode: "expected", rules: [{ next: "2026-12-15" }] })("2026-11-09", TODAY), "range");
// The range ends before the starting balance.
assert.strictEqual(context(base)("2026-10-01", "2026-11-15"), "before-start");
// Without a starting balance there is no history to reason about.
assert.strictEqual(context({ ...base, earliest: "" })("2026-11-09", TODAY), "range");
// Forecast still loading or unavailable: only loaded recurring items can make it "new".
assert.strictEqual(
  context({ ...base, rules: [{ next: "2027-01-03" }], status: "unavailable", daily: [{ date: "2026-12-20", net_cashflow: 5 }] })(
    "2026-11-09",
    TODAY
  ),
  "new"
);

// Exact copy for new customers, with links to the forecast views.
const copy = new Function(`${sliceConst("REPORTS_EMPTY_COPY")} return REPORTS_EMPTY_COPY;`)();
assert.deepStrictEqual(copy.incomeExpense.new, {
  title: "Your forecast is underway",
  detail: "As your transactions occur, you'll see your income and expenses here. For now, explore your upcoming cash flow.",
  link: { label: "View Balance Trendline", report: "chartPanel" },
});
assert.deepStrictEqual(copy.txnBreakdown.new, {
  title: "Your transaction history starts here",
  detail: "As you build your transaction history, you'll see where your money goes by group and category.",
  link: { label: "View upcoming transactions", href: "/transactions/?when=upcoming" },
});
assert.ok(copy.incomeExpense.none.title && copy.txnBreakdown.none.title, "accounts with no transactions get their own message");
assert.ok(!copy.incomeExpense.range.link && !copy.txnBreakdown.range.link, "an empty date range has no onboarding link");

// Transaction Breakdown: when other views have activity, name the missing view instead of "new".
{
  const run = (cache, flow, level, ctx) =>
    new Function(
      "env",
      `const { cache, flow, level, ctx } = env;
       const lastTxnBreakdownTxCache = cache;
       const txnBreakdownUi = { flow, level };
       ${sliceConst("REPORTS_EMPTY_COPY")}
       function reportsHistoryEmptyContext() { return ctx; }
       function getFamilyEarliestStartingBalanceIso() { return "2026-12-01"; }
       function formatChartRangeLongLabel(iso) { return iso; }
       ${sliceFn("txnBreakdownFlowLabel")}
       ${sliceFn("txnBreakdownEmptyCopy")}
       return txnBreakdownEmptyCopy("2026-11-09", "${TODAY}");`
    )({ cache, flow, level, ctx });
  assert.strictEqual(run([{ id: 1 }], "transfer", "groups", "new").title, "No transfers in this range");
  assert.strictEqual(run([{ id: 1 }], "net", "groups", "new").title, "No activity in this range");
  assert.strictEqual(run([], "expense", "groups", "new").title, "Your transaction history starts here");
  assert.strictEqual(run([], "expense", "groups", "none").title, "No transactions yet");
  assert.match(run([], "expense", "groups", "before-start").detail, /before your starting balance on 2026-12-01/);
  assert.strictEqual(run([], "expense", "groups", "range").title, "No transactions in this range");
}

// Empty and unavailable stay distinct, and genuinely empty reports show no blank chart or $0 table.
{
  const ie = sliceFn("refreshIncomeExpenseReport");
  assert.ok(/setIncomeExpenseEmpty\(\{ start, endIso \}\)/.test(ie), "empty range uses the account context");
  assert.ok(/copy: REPORTS_EMPTY_COPY\.incomeExpense\.range/.test(ie), "weeks without income or expense are never \"new\"");
  const ieCatch = ie.slice(ie.indexOf("} catch (e) {"));
  assert.ok(ieCatch.includes("show(incomeExpenseErr") && !ieCatch.includes("setIncomeExpenseEmpty({"), "errors are not empty states");
  const tb = sliceFn("refreshTxnBreakdownReport");
  const tbCatch = tb.slice(tb.indexOf("} catch (e) {"));
  assert.ok(tbCatch.includes("show(errEl") && tbCatch.includes("paintReportsEmptyState(document.getElementById(\"txnBreakdownChartEmpty\"), null)"));
  assert.ok(sliceFn("drawTxnBreakdownChart").includes('classList.add("reports-tb-body--empty")'));
  assert.ok(sliceFn("applyTxnBreakdownLayout").includes('"reports-tb-body--empty"'), "cleared once there is data");
  assert.ok(/\.reports-tb-body--empty \.reports-tb-table-wrap,/.test(css), "no $0 table");
  assert.ok(/\.income-expense-chart-wrap--reports\.projection-chart-wrap--compact-empty\{/.test(css), "no blank chart");
  // Recurring items and the forecast arrive separately: an empty report is refined when they do.
  assert.ok(sliceFn("loadExpectedTransactionsUncached").includes("refreshReportsHistoryEmptyStates()"));
  assert.ok(sliceFn("refreshProjectionChart").includes("refreshReportsHistoryEmptyStates()"));
}

// The empty-state link opens another report in place; links to other pages are ordinary links.
{
  const created = [];
  const document = {
    createElement(tag) {
      const el = {
        tag,
        children: [],
        style: {},
        listeners: {},
        appendChild(c) { this.children.push(c); },
        replaceChildren() { this.children = []; },
        addEventListener(type, fn) { this.listeners[type] = fn; },
      };
      created.push(el);
      return el;
    },
  };
  const opened = [];
  const paint = new Function(
    "document",
    "opened",
    `let reportsActivateReport = (id) => opened.push(id); ${sliceFn("paintReportsEmptyState")} return paintReportsEmptyState;`
  )(document, opened);
  const host = { style: {}, children: [], appendChild(c) { this.children.push(c); }, replaceChildren() { this.children = []; } };
  paint(host, { title: "T", detail: "D", link: { label: "View Balance Trendline", report: "chartPanel" } });
  assert.strictEqual(host.style.display, "flex");
  assert.deepStrictEqual(host.children.map((c) => c.className), [
    "projection-chart-empty__title",
    "projection-chart-empty__detail",
    "projection-chart-empty__action reports-empty-link",
  ]);
  let prevented = false;
  host.children[2].listeners.click({ preventDefault: () => (prevented = true) });
  assert.ok(prevented && opened[0] === "chartPanel");
  paint(host, null);
  assert.strictEqual(host.style.display, "none");
  assert.strictEqual(host.children.length, 0);
}

// Transactions honours ?when=upcoming before its first load.
assert.ok(/requestedWhen === "upcoming" \|\| requestedWhen === "past"/.test(app));
assert.ok(/state\.ledgerWhen = requestedWhen;/.test(app));

// Range line: same text as before, split so a phone can show only the end date.
{
  const els = [];
  const document = {
    createElement() {
      const el = { children: [], className: "", textContent: "", appendChild(c) { this.children.push(c); } };
      els.push(el);
      return el;
    },
    createTextNode(text) {
      return { className: "", textContent: text };
    },
  };
  const host = { children: [], replaceChildren() { this.children = []; }, appendChild(c) { this.children.push(c); } };
  new Function(
    "document",
    "host",
    `function describeReportsRange() { return { direction: "forward", label: "Next 30 days" }; }
     function formatChartRangeLongLabel(iso) { return iso === "a" ? "Dec 9, 2026" : "Jan 7, 2027"; }
     function toISODate() { return "a"; }
     ${sliceFn("paintReportsRangeLine")}
     paintReportsRangeLine(host, "a", "b");`
  )(document, host);
  const dates = host.children.find((c) => c.className === "reports-range-meta__dates");
  assert.ok(dates, "dates span kept");
  assert.strictEqual(dates.children.map((c) => c.textContent).join(""), "Dec 9, 2026 – Jan 7, 2027");
  assert.deepStrictEqual(dates.children.map((c) => c.className), [
    "reports-range-meta__start",
    "reports-range-meta__sep",
    "reports-range-meta__end",
  ]);
}

// Switching reports re-checks the title once the new report has drawn, without focus moves or smooth scrolling.
{
  const start = app.indexOf("  function activateReport(requestedId) {");
  const body = app.slice(start, app.indexOf("\n  }\n", start));
  const raf = body.slice(body.indexOf("requestAnimationFrame("));
  assert.ok(raf.indexOf("reflowReportChartFor(targetId)") < raf.indexOf("revealReportsContentTop(hub || el)"));
  assert.ok(app.includes("reportsActivateReport = activateReport;"));
}

// Phone charts: fewer, shorter axis labels; the tooltip keeps the full week.
assert.ok(/fmtWeekStartShort\(agg\.weeks\[value\]\)/.test(sliceFn("drawIncomeExpenseChart")));
assert.ok(/return `Week of \$\{fmtWeekRangeLabel\(agg\.weeks\[i\]\)\}`/.test(sliceFn("drawIncomeExpenseChart")));
assert.ok(/maxTicksLimit: onReports && reportsPhoneChart\(\) \? 5 : 8/.test(sliceFn("drawProjectionChart")));

// Phone CSS.
{
  const at = css.indexOf("/* Phone Reports: the desktop design laid out for narrow screens. */");
  assert.ok(at > 0);
  const phone = css.slice(at, css.indexOf("Desktop sidebar visual refinement (presentation only)."));
  assert.ok(/\.reports-mobile-nav__select\{[^}]*font-size: 16px;/.test(phone), "16px menu: no iOS zoom on focus");
  assert.ok(/\.reports-mobile-nav__select\{[^}]*min-height: 46px;/.test(phone), "comfortable tap target");
  assert.ok(/\.reports-hub\{\s*overflow-anchor: none;/.test(phone), "no scroll anchoring on report switch");
  assert.ok(/#reportsViewPanel\{\s*overflow-x: clip;/.test(phone), "no horizontal page overflow");
  assert.ok(/\.projection-chart-canvas\{\s*min-width: 0;/.test(phone), "the Trendline fits the screen");
  assert.ok(/\.reports-kpi-strip\{\s*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/.test(phone), "two-column summary cards");
  assert.ok(/#reportCashTiming \.reports-range-meta,/.test(phone) && /#reportsSafeTransferRange\{\s*display: none;/.test(phone), "no repeated date text");
  assert.ok(/\.reports-range-meta__end::before\{\s*content: "Through ";/.test(phone), "the Trendline keeps its end date");
  assert.ok(/\.reports-obligation-row\{[^}]*grid-template-areas:/.test(phone), "two-line bill rows");
  assert.ok(/@media \(max-width: 400px\)\{[\s\S]*\.reports-horizon__dir\{[^}]*clip-path: inset\(50%\);/.test(phone), "direction word stays readable to screen readers");
}

console.log("reports-mobile-empty-states.test.js ok");
