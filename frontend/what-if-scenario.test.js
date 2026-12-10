// What If? scenario math: one hypothetical expense over the authoritative Forecast daily balances.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const W = require("./what-if-scenario.js");

const TODAY = "2026-12-08";

function deepFreeze(o) {
  Object.freeze(o);
  Object.values(o).forEach((v) => {
    if (v && typeof v === "object" && !Object.isFrozen(v)) deepFreeze(v);
  });
  return o;
}

/** calendar-month-daily style rows: balances are API strings, one per day from startIso. */
function rows(startIso, dollars, verified) {
  const v = new Set(verified || []);
  return dollars.map((d, i) => {
    const date = W.addDays(startIso, i);
    return { date, end: typeof d === "string" ? d : d.toFixed(2), verified: v.has(date) };
  });
}
function flat(startIso, dollars, n) {
  return rows(startIso, Array.from({ length: n }, () => dollars));
}
function run(over) {
  return W.evaluate(
    Object.assign(
      { rows: flat(TODAY, 1000, 90), todayIso: TODAY, earliestIso: "2026-01-01", range: "90", amountRaw: "", payIso: TODAY, bufferNumber: 500 },
      over
    )
  );
}

// ---- amounts and whole cents ----------------------------------------------------------------------
assert.deepStrictEqual(W.parseAmount("250"), { ok: true, cents: 25000 });
assert.deepStrictEqual(W.parseAmount("$1,250.50"), { ok: true, cents: 125050 });
assert.deepStrictEqual(W.parseAmount("0.1"), { ok: true, cents: 10 });
assert.deepStrictEqual(W.parseAmount(".05"), { ok: true, cents: 5 });
assert.deepStrictEqual(W.parseAmount(" 19.99 "), { ok: true, cents: 1999 });
["", "   "].forEach((s) => assert.strictEqual(W.parseAmount(s).reason, "empty"));
["abc", "-5", "1.234", "1e3", "12,34,5x", "."].forEach((s) => assert.strictEqual(W.parseAmount(s).ok, false, s));
assert.strictEqual(W.parseAmount("0").reason, "zero");
assert.strictEqual(W.parseAmount("0.00").reason, "zero");
assert.strictEqual(W.parseAmount("99999999999").reason, "toolarge");
assert.strictEqual(W.moneyToCents("1234.56"), 123456);
assert.strictEqual(W.moneyToCents("-0.07"), -7);
assert.strictEqual(W.moneyToCents("10"), 1000);
assert.strictEqual(W.moneyToCents("0.1"), 10);
assert.strictEqual(W.moneyToCents(0.1 + 0.2), 30, "floating point noise never leaks into cents");
assert.strictEqual(W.moneyToCents(null), null);
assert.strictEqual(W.moneyToCents("n/a"), null);
assert.strictEqual(W.fmtCents(123456), "$1,234.56");
assert.strictEqual(W.fmtCents(-5), "\u2212$0.05");
assert.strictEqual(W.fmtCents(100000000), "$1,000,000.00");
// Entered amounts are grouped with commas, cents kept exactly as typed.
assert.strictEqual(W.formatAmountInput("1250"), "1,250");
assert.strictEqual(W.formatAmountInput("1250.5"), "1,250.50");
assert.strictEqual(W.formatAmountInput("1250.00"), "1,250.00");
assert.strictEqual(W.formatAmountInput("1250."), "1,250.00");
assert.strictEqual(W.formatAmountInput("$1000000"), "1,000,000");
assert.strictEqual(W.formatAmountInput("1,2,5,0"), "1,250", "stray commas are regrouped");
assert.strictEqual(W.formatAmountInput(".05"), "0.05");
assert.strictEqual(W.formatAmountInput("999"), "999");
["", "abc", "0", "-5", "1.234"].forEach((raw) => assert.strictEqual(W.formatAmountInput(raw), raw, `left as typed: ${raw}`));
["1,250.50", "12,345", "1,000,000.99"].forEach((v) => assert.strictEqual(W.formatAmountInput(v), v, "formatting is idempotent"));
["1250.5", "1000000", "7.07"].forEach((raw) =>
  assert.strictEqual(W.parseAmount(W.formatAmountInput(raw)).cents, W.parseAmount(raw).cents, "formatting never changes the amount")
);
// While typing: commas appear as digits are added, the caret stays beside the same digit, decimals are untouched.
{
  const typed = (value, caret, opts) => W.formatAmountTyping(value, caret, opts);
  // Typing 1, 2, 5, 0, ., 5 one key at a time, caret at the end.
  let v = "";
  const seen = [];
  for (const k of "1250.5") {
    const r = typed(v + k, (v + k).length);
    assert.strictEqual(r.caret, r.value.length, `caret stays at the end after ${k}`);
    v = r.value;
    seen.push(v);
  }
  assert.deepStrictEqual(seen, ["1", "12", "125", "1,250", "1,250.", "1,250.5"]);
  assert.deepStrictEqual(typed("1234567.89", 10), { value: "1,234,567.89", caret: 12 });
  assert.deepStrictEqual(typed("1,250.", 6), { value: "1,250.", caret: 6 }, "a trailing decimal point is kept");
  assert.deepStrictEqual(typed("1,250.0", 7), { value: "1,250.0", caret: 7 }, "a trailing zero in cents is kept");
  assert.deepStrictEqual(typed(".5", 2), { value: ".5", caret: 2 }, "a leading decimal point is kept");
  // Editing in the middle keeps the caret after the digit just typed.
  assert.deepStrictEqual(typed("12,9345", 4), { value: "129,345", caret: 3 }, "9 typed after 12");
  assert.deepStrictEqual(typed("1,2350", 5), { value: "12,350", caret: 5 }, "caret stays after the 5");
  assert.deepStrictEqual(typed("1,250", 0), { value: "1,250", caret: 0 });
  // Removing a digit regroups; removing only a comma removes the digit beside it instead.
  assert.deepStrictEqual(typed("1,50", 2, { prev: "1,250", inputType: "deleteContentBackward" }), { value: "150", caret: 1 });
  assert.deepStrictEqual(typed("1250", 1, { prev: "1,250", inputType: "deleteContentBackward" }), { value: "250", caret: 0 }, "Backspace after a comma removes the 1");
  assert.deepStrictEqual(typed("1250", 1, { prev: "1,250", inputType: "deleteContentForward" }), { value: "150", caret: 1 }, "Delete before a comma removes the 2");
  assert.deepStrictEqual(typed("1250", 1, { prev: "1,250", inputType: "insertText" }), { value: "1,250", caret: 1 }, "only deletions do this");
  // Pasted symbols are cleaned; anything that isn't an amount is left exactly as typed.
  assert.deepStrictEqual(typed("$ 2500", 6), { value: "2,500", caret: 5 });
  ["abc", "12x", "-5", "1.2.3"].forEach((raw) => assert.strictEqual(typed(raw, raw.length), null, `left as typed: ${raw}`));
  assert.deepStrictEqual(typed("", 0), { value: "", caret: 0 });
  // The formatted text always evaluates to the same amount as what was typed.
  ["1250.5", "1000000", "7.07", "0.5", "12,34"].forEach((raw) =>
    assert.deepStrictEqual(W.parseAmount(typed(raw, raw.length).value), W.parseAmount(raw), `same amount: ${raw}`)
  );
  assert.strictEqual(W.parseAmount(typed("1.234", 5).value).ok, false, "a third decimal is not rounded away: it stays invalid");
}

// ---- calendar-day windows ---------------------------------------------------------------------------
const span = (r) => [r.startIso, r.endIso, r.id, r.days];
assert.deepStrictEqual(span(W.rangeFor("2026-12-08", "2026-01-01", "90")), ["2026-12-08", "2027-03-07", "90", 90]);
assert.deepStrictEqual(span(W.rangeFor("2026-12-08", "2026-01-01", "30")), ["2026-12-08", "2027-01-06", "30", 30]);
assert.strictEqual(W.rangeFor("2026-12-08", "2026-01-01", "45").id, "90", "unknown range falls back to Next 90 days");
assert.strictEqual(W.rangeFor("2026-12-08", "2026-01-01", 30).id, "30", "numeric ids are accepted");
// Month ranges end the day before the same date N months later.
assert.deepStrictEqual(span(W.rangeFor("2026-12-08", null, "6m")), ["2026-12-08", "2027-06-07", "6m", 182]);
assert.deepStrictEqual(span(W.rangeFor("2026-12-08", null, "12m")), ["2026-12-08", "2027-12-07", "12m", 365]);
assert.strictEqual(W.rangeFor("2027-01-01", null, "12m").days, 365);
assert.strictEqual(W.rangeFor("2027-03-01", null, "12m").days, 366, "a leap day inside the year is counted");
assert.strictEqual(W.rangeFor("2027-08-31", null, "6m").endIso, "2028-02-28", "Aug 31 + 6 months clamps to Feb 29, 2028");
assert.strictEqual(W.rangeFor("2026-08-31", null, "6m").endIso, "2027-02-27", "and to Feb 28 in a common year");
assert.strictEqual(W.addMonths("2026-01-31", 1), "2026-02-28");
assert.strictEqual(W.addMonths("2026-11-15", 3), "2027-02-15");
assert.deepStrictEqual(W.RANGES.map((r) => r.label), ["Next 30 days", "Next 60 days", "Next 90 days", "Next 6 months", "Next 12 months"]);
assert.strictEqual(W.DEFAULT_RANGE, "90");
// The shortest range that includes a payment date, at every boundary.
assert.strictEqual(W.shortestRangeIncluding(TODAY, TODAY), "30");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-01-06"), "30", "last day of 30");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-01-07"), "60", "first day after 30");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-02-05"), "60");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-02-06"), "90");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-03-07"), "90");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-03-08"), "6m");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-06-07"), "6m");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-06-08"), "12m");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-12-07"), "12m");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2027-12-08"), "", "nothing past 12 months");
assert.strictEqual(W.shortestRangeIncluding(TODAY, "2026-12-07"), "", "nothing before the start");
assert.strictEqual(W.shortestRangeIncluding(TODAY, ""), "");
// Spring-forward and fall-back never change the count: days are UTC calendar days.
assert.strictEqual(W.rangeFor("2026-03-01", null, 30).endIso, "2026-03-30");
assert.strictEqual(W.rangeFor("2026-03-01", null, 90).endIso, "2026-05-29");
assert.strictEqual(W.rangeFor("2026-10-20", null, 30).endIso, "2026-11-18");
assert.strictEqual(W.rangeFor("2026-09-15", null, 90).endIso, "2026-12-13");
// A starting balance still in the future moves the window start (new customers).
assert.deepStrictEqual(span(W.rangeFor("2026-12-08", "2026-12-20", "30")), ["2026-12-20", "2027-01-18", "30", 30]);
assert.strictEqual(W.baselineFromRows(flat("2026-03-01", 100, 30), "2026-03-01", "2026-03-30").points.length, 30);

// ---- 1. Expense that remains above the buffer ---------------------------------------------------------
{
  const r = run({ amountRaw: "200", payIso: "2026-12-20" });
  assert.strictEqual(r.status, "ok");
  assert.strictEqual(r.result.baseLow.cents, 100000);
  assert.strictEqual(r.result.scenarioLow.cents, 80000);
  assert.strictEqual(r.result.scenarioLow.date, "2026-12-20", "date of the lowest hypothetical balance");
  assert.strictEqual(r.result.gapCents, 30000, "$300.00 above the $500 buffer");
  assert.strictEqual(r.result.scenarioState, "above");
  assert.strictEqual(r.result.takeaway.tone, "good");
  assert.strictEqual(r.result.afterPayCents, 80000, "the balance left on the payment day");
  assert.strictEqual(r.result.takeaway.text, "A $200.00 expense on Dec 20 would leave $800.00 that day. Your balance would stay above your preferred buffer.");
  assert.strictEqual(r.result.horizonNote, "Based on your forecast through Mar 7, 2027. Later activity isn\u2019t included.");
  assert.ok(!/afford/i.test(r.result.takeaway.text), "never says an expense is affordable");
  // The scenario series only changes from the payment date on.
  assert.strictEqual(r.series.find((p) => p.date === "2026-12-19").scenario, 100000);
  assert.strictEqual(r.series.find((p) => p.date === "2026-12-20").scenario, 80000);
  assert.strictEqual(r.series[r.series.length - 1].scenario, 80000);
}

// ---- 2. Expense that lands exactly at the buffer -----------------------------------------------------------
{
  const r = run({ amountRaw: "500", payIso: "2026-12-10" });
  assert.strictEqual(r.result.scenarioLow.cents, 50000);
  assert.strictEqual(r.result.gapCents, 0);
  assert.strictEqual(r.result.scenarioState, "at");
  assert.strictEqual(r.result.takeaway.tone, "warn");
  assert.strictEqual(r.result.takeaway.text, "A $500.00 expense on Dec 10 would leave $500.00 that day. This would bring your balance down to exactly your preferred buffer.");
}

// ---- 3. Falls below the buffer, and goes negative -----------------------------------------------------------
{
  const below = run({ amountRaw: "600.01", payIso: "2026-12-10" });
  assert.strictEqual(below.result.scenarioLow.cents, 39999);
  assert.strictEqual(below.result.gapCents, -10001);
  assert.strictEqual(below.result.scenarioState, "below");
  assert.strictEqual(below.result.takeaway.tone, "warn");
  assert.strictEqual(below.result.takeaway.text, "A $600.01 expense on Dec 10 would leave $399.99 that day. This would take your balance below your preferred buffer.");

  const neg = run({ amountRaw: "1,000.01", payIso: "2026-12-10" });
  assert.strictEqual(neg.result.scenarioLow.cents, -1);
  assert.strictEqual(neg.result.scenarioState, "negative");
  assert.strictEqual(neg.result.takeaway.tone, "bad");
  assert.strictEqual(neg.result.takeaway.text, "A $1,000.01 expense on Dec 10 would leave \u2212$0.01 that day. This would make your balance negative.");
}

// ---- 4. Existing shortfalls are not blamed on the hypothetical expense ---------------------------------------
{
  // Already negative around Dec 15 (-200), then recovers to +1,000 from Dec 25.
  const dollars = Array.from({ length: 90 }, (_, i) => (i >= 7 && i < 17 ? -200 : 1000));
  const data = rows(TODAY, dollars);

  // Paid after the low point: the existing low is unchanged and nothing new is attributed to the expense.
  const after = run({ rows: data, amountRaw: "50", payIso: "2027-01-05" });
  assert.strictEqual(after.result.baseLow.cents, -20000);
  assert.strictEqual(after.result.scenarioLow.cents, -20000);
  assert.strictEqual(after.result.takeaway.tone, "bad");
  assert.strictEqual(
    after.result.takeaway.text,
    "A $50.00 expense on Jan 5, 2027 would leave $950.00 that day; your lowest balance stays \u2212$200.00 on Dec 15. Your current forecast already projects a negative balance."
  );
  assert.strictEqual(after.result.baseState, "negative");

  // Paid on the existing lowest day: the shortfall deepens by the full amount.
  const onLow = run({ rows: data, amountRaw: "50", payIso: "2026-12-15" });
  assert.strictEqual(onLow.result.scenarioLow.cents, -25000);
  assert.strictEqual(onLow.result.scenarioLow.date, "2026-12-15");
  assert.strictEqual(
    onLow.result.takeaway.text,
    "A $50.00 expense on Dec 15 would leave \u2212$250.00 that day. Your current forecast already projects a negative balance, and this expense would increase the shortfall by $50.00."
  );

  // Paid after the low point: only an expense large enough to create a lower point later on changes it.
  const later = run({ rows: data, amountRaw: "1,000", payIso: "2027-01-05" });
  assert.strictEqual(later.result.scenarioLow.cents, -20000, "1,000 - 1,000 = 0 later; the Dec 15 low still leads");
  const deeper = run({ rows: data, amountRaw: "1,500", payIso: "2027-01-05" });
  assert.strictEqual(deeper.result.scenarioLow.cents, -50000);
  assert.strictEqual(deeper.result.scenarioLow.date, "2027-01-05", "the new lowest day moves to the payment");
  assert.strictEqual(
    deeper.result.takeaway.text,
    "A $1,500.00 expense on Jan 5, 2027 would leave \u2212$500.00 that day. Your current forecast already projects a negative balance, and this expense would increase the shortfall by $300.00."
  );

  // Paid before the low point: worsens the existing shortfall, and says so separately.
  const before = run({ rows: data, amountRaw: "50", payIso: "2026-12-10" });
  assert.strictEqual(before.result.scenarioLow.cents, -25000);
  assert.strictEqual(
    before.result.takeaway.text,
    "A $50.00 expense on Dec 10 would leave $950.00 that day. Your current forecast already projects a negative balance, and this expense would increase the shortfall by $50.00."
  );
  assert.strictEqual(before.result.takeaway.tone, "bad");

  // Already below the buffer (not negative): existing risk first, the added impact second.
  const dips = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 10 ? 300 : 1000)));
  const w = run({ rows: dips, amountRaw: "100", payIso: "2026-12-09" });
  assert.strictEqual(w.result.baseState, "below");
  assert.strictEqual(w.result.scenarioState, "below");
  assert.strictEqual(
    w.result.takeaway.text,
    "A $100.00 expense on Dec 9 would leave $900.00 that day. Your forecast already dips below your preferred buffer, and this expense would take it $100.00 further below."
  );
  assert.strictEqual(w.result.takeaway.tone, "warn");
  const unchangedBelow = run({ rows: dips, amountRaw: "100", payIso: "2027-01-10" });
  assert.strictEqual(
    unchangedBelow.result.takeaway.text,
    "A $100.00 expense on Jan 10, 2027 would leave $900.00 that day; your lowest balance stays $300.00 on Dec 18. That\u2019s already below your preferred buffer."
  );
  assert.strictEqual(unchangedBelow.result.takeaway.tone, "warn");
  const toNeg = run({ rows: dips, amountRaw: "400", payIso: "2026-12-09" });
  assert.strictEqual(toNeg.result.scenarioState, "negative");
  assert.strictEqual(
    toNeg.result.takeaway.text,
    "A $400.00 expense on Dec 9 would leave $600.00 that day. Your forecast already dips below your preferred buffer, and this expense would make your balance negative."
  );
  assert.strictEqual(toNeg.result.takeaway.tone, "bad");
  // Every takeaway opens with the amount, the payment date and the balance left that day.
  [w, toNeg, onLow, before, after, unchangedBelow].forEach((x) => {
    const lead = `A ${W.fmtCents(x.result.amountCents)} expense on ${W.fmtDate(x.result.payIso, 2026)} would leave ${W.fmtCents(x.result.afterPayCents)} that day`;
    assert.ok(x.result.takeaway.text.startsWith(lead), x.result.takeaway.text);
  });

  // The lowest balance doesn't move here, yet every amount still changes the text: the inputs are never invisible.
  const texts = ["100", "250", "999.99"].map((a) => run({ rows: data, amountRaw: a, payIso: "2027-01-05" }));
  texts.forEach((x) => assert.strictEqual(x.result.scenarioLow.cents, -20000, "same lowest balance"));
  assert.strictEqual(new Set(texts.map((x) => x.result.takeaway.text)).size, 3, "a different takeaway for each amount");
  assert.ok(texts[1].result.takeaway.text.startsWith("A $250.00 expense on Jan 5, 2027 would leave $750.00 that day;"), texts[1].result.takeaway.text);
}

// ---- 5. Different dates and amounts: the lowest point follows the payment -------------------------------------------
{
  const dollars = Array.from({ length: 90 }, (_, i) => 1000 + i * 10); // rising balance
  const data = rows(TODAY, dollars);
  const early = run({ rows: data, amountRaw: "100", payIso: TODAY });
  assert.strictEqual(early.result.scenarioLow.date, TODAY);
  assert.strictEqual(early.result.scenarioLow.cents, 90000);
  const late = run({ rows: data, amountRaw: "100", payIso: "2027-02-01" });
  assert.strictEqual(late.result.baseLow.date, TODAY, "existing lowest point is untouched by a later expense");
  assert.strictEqual(late.result.scenarioLow.cents, 100000);
  assert.strictEqual(late.result.scenarioLow.date, TODAY);
  const big = run({ rows: data, amountRaw: "950", payIso: TODAY });
  assert.strictEqual(big.result.scenarioLow.cents, 5000);
  assert.strictEqual(big.result.scenarioState, "below");
}

// ---- 6. Ranges; expenses outside the selected range ---------------------------------------------------------------------
{
  const in45 = "2027-01-22"; // day 46 of the forecast
  const thirty = run({ range: "30", amountRaw: "100", payIso: in45 });
  assert.strictEqual(thirty.status, "after_range");
  assert.strictEqual(thirty.extendTo, "60", "offers the shortest range that includes the date");
  assert.strictEqual(thirty.hint, "That date is after this range, which ends Jan 6, 2027.", "names the range that applies");
  assert.strictEqual(thirty.result, null, "never a truncated result");
  const sixty = run({ range: "60", amountRaw: "100", payIso: in45 });
  assert.strictEqual(sixty.status, "ok");
  assert.strictEqual(sixty.series.length, 60);
  const ninety = run({ range: "90", amountRaw: "100", payIso: in45 });
  assert.strictEqual(ninety.series.length, 90);
  assert.ok(/through Mar 7, 2027/.test(ninety.result.horizonNote), "the evaluated horizon is named");
  const sixtyEnd = run({ range: "60", amountRaw: "100", payIso: "2027-02-05" });
  assert.strictEqual(sixtyEnd.status, "ok", "last day of the 60-day range is included");
  assert.strictEqual(run({ range: "60", amountRaw: "100", payIso: "2027-02-06" }).status, "after_range");
  const past90 = run({ range: "90", amountRaw: "100", payIso: "2027-03-08" });
  assert.strictEqual(past90.status, "after_range");
  assert.strictEqual(past90.extendTo, "6m");
  assert.ok(/ends Mar 7, 2027/.test(past90.hint), past90.hint);
  // Longer ranges evaluate the full window.
  const year = flat(TODAY, 1000, 365);
  const six = run({ rows: year, range: "6m", amountRaw: "100", payIso: "2027-03-08" });
  assert.strictEqual(six.status, "ok");
  assert.strictEqual(six.series.length, 182);
  assert.ok(/through Jun 7, 2027/.test(six.result.horizonNote), six.result.horizonNote);
  const twelve = run({ rows: year, range: "12m", amountRaw: "100", payIso: "2027-12-07" });
  assert.strictEqual(twelve.status, "ok", "last day of 12 months is included");
  assert.strictEqual(twelve.series.length, 365);
  assert.strictEqual(twelve.series[364].scenario, 90000);
  const beyond = run({ rows: year, range: "12m", amountRaw: "100", payIso: "2027-12-08" });
  assert.strictEqual(beyond.status, "beyond_max");
  assert.strictEqual(beyond.extendTo, "");
  assert.strictEqual(beyond.hint, "That date is beyond the 12 months this report evaluates. Choose a date through Dec 7, 2027.");
  assert.strictEqual(run({ range: "30", amountRaw: "100", payIso: "2028-01-01" }).status, "beyond_max", "from any range");
  // A longer range without the rows to cover it is unavailable, never shown as a shorter one.
  assert.strictEqual(run({ range: "12m", amountRaw: "100", payIso: "2027-01-01" }).status, "unavailable");
  assert.strictEqual(run({ rows: flat(TODAY, 1000, 364), range: "12m", amountRaw: "100" }).status, "unavailable");
  // Changing the range changes only what is evaluated: the same input over a shorter window.
  assert.strictEqual(run({ range: "30", amountRaw: "100", payIso: "2026-12-20" }).series.length, 30);
}

// ---- 7. New customers with limited forecast history ------------------------------------------------------------------------
{
  // Starting balance not reached yet: the forecast window starts there, not today.
  const data = flat("2026-12-20", 800, 90);
  const early = run({ rows: data, earliestIso: "2026-12-20", amountRaw: "100", payIso: TODAY });
  assert.strictEqual(early.range.startIso, "2026-12-20");
  assert.strictEqual(early.status, "before_forecast");
  assert.ok(/starts on Dec 20/.test(early.hint), early.hint);
  const ok = run({ rows: data, earliestIso: "2026-12-20", amountRaw: "100", payIso: "2026-12-25" });
  assert.strictEqual(ok.status, "ok");
  assert.strictEqual(ok.series[0].date, "2026-12-20");
  // A brand-new customer whose starting balance is today still gets the full forward window.
  const today = run({ earliestIso: TODAY, amountRaw: "100", payIso: TODAY });
  assert.strictEqual(today.status, "ok");
  assert.strictEqual(today.series.length, 90);
}

// ---- 8. Missing or unavailable forecast data: never approximated -------------------------------------------------------------
{
  assert.strictEqual(run({ rows: [] , amountRaw: "100"}).status, "empty");
  assert.strictEqual(run({ rows: null, amountRaw: "100" }).status, "empty");
  assert.ok(/No forecast yet/.test(run({ rows: [] }).hint));
  const nulls = rows(TODAY, flat(TODAY, 0, 90).map(() => 0));
  nulls.forEach((r) => (r.end = null));
  assert.strictEqual(run({ rows: nulls, amountRaw: "100" }).status, "empty");
  // One missing day makes the whole baseline unusable instead of being filled in.
  const holey = flat(TODAY, 1000, 90);
  holey.splice(40, 1);
  const h = run({ rows: holey, amountRaw: "100", payIso: "2026-12-20" });
  assert.strictEqual(h.status, "unavailable");
  assert.strictEqual(h.result, null);
  const bad = flat(TODAY, 1000, 90);
  bad[10].end = "oops";
  assert.strictEqual(run({ rows: bad, amountRaw: "100" }).status, "unavailable");
  // Short coverage (e.g. a failed month) is unavailable too.
  assert.strictEqual(run({ rows: flat(TODAY, 1000, 40), amountRaw: "100" }).status, "unavailable");
  assert.strictEqual(run({ todayIso: "nope", earliestIso: null }).status, "unavailable");
}

// ---- 9. Input validation states ----------------------------------------------------------------------------------------------
{
  assert.strictEqual(run({ amountRaw: "" }).status, "needs_amount");
  assert.ok(/Enter an amount/.test(run({ amountRaw: "" }).hint));
  assert.strictEqual(run({ amountRaw: "abc" }).status, "bad_amount");
  assert.strictEqual(run({ amountRaw: "0" }).status, "bad_amount");
  assert.strictEqual(run({ amountRaw: "50", payIso: "" }).status, "needs_date");
  assert.strictEqual(run({ amountRaw: "50", payIso: "2026-12-07" }).status, "past_date");
  assert.ok(/today or a future date/.test(run({ amountRaw: "50", payIso: "2026-12-07" }).hint));
  assert.strictEqual(run({ amountRaw: "50", payIso: "2026-02-30" }).status, "needs_date", "impossible dates are rejected");
  // Non-ok states still return the unmodified current forecast for the chart.
  const idle = run({ amountRaw: "" });
  assert.strictEqual(idle.series.length, 90);
  assert.ok(idle.series.every((p) => p.scenario === null));
  assert.strictEqual(idle.baseline.low.cents, 100000);
}

// ---- 10. Verified balances (checkpoints) follow the engine's own rule --------------------------------------------------------------
{
  // A verified balance on Jan 5 replaces the carried balance: an expense paid before it is absorbed there.
  const data = rows(TODAY, Array.from({ length: 90 }, () => 1000), ["2027-01-05"]);
  const r = run({ rows: data, amountRaw: "300", payIso: "2026-12-20" });
  assert.strictEqual(r.status, "ok");
  assert.strictEqual(r.result.cutoffDate, "2027-01-05");
  assert.strictEqual(r.series.find((p) => p.date === "2027-01-04").scenario, 70000);
  assert.strictEqual(r.series.find((p) => p.date === "2027-01-05").scenario, 100000, "the verified balance is not lowered");
  assert.strictEqual(r.series[r.series.length - 1].scenario, 100000);
  assert.ok(/verified balance on Jan 5, 2027 resets the forecast/.test(r.result.takeaway.text), r.result.takeaway.text);
  // A verified balance on the payment day itself sets that day's end balance, so, as in the engine, a
  // same-day expense is absorbed there and nothing changes on that day or later.
  const same = rows(TODAY, Array.from({ length: 90 }, () => 1000), [TODAY]);
  const s = run({ rows: same, amountRaw: "300", payIso: TODAY });
  assert.strictEqual(s.status, "ok");
  assert.strictEqual(s.result.cutoffDate, TODAY);
  assert.ok(s.series.every((p) => p.scenario === p.base), "a same-day expense lowers nothing");
  assert.strictEqual(s.result.afterPayCents, 100000);
  assert.strictEqual(s.result.scenarioLow.cents, s.result.baseLow.cents);
  assert.strictEqual(
    s.result.takeaway.text,
    "Your verified balance on Dec 8 already sets that day\u2019s balance, so a $300.00 expense dated that day wouldn\u2019t change your forecast. Choose a later date to see its effect. Your lowest balance stays $1,000.00 on Dec 8."
  );
  assert.strictEqual(s.result.takeaway.tone, "good");
  // The same checkpoint with a later payment: the expense applies from that day on.
  const later = run({ rows: same, amountRaw: "300", payIso: "2026-12-09" });
  assert.strictEqual(later.result.cutoffDate, "");
  assert.strictEqual(later.series[0].scenario, 100000);
  assert.strictEqual(later.series[1].scenario, 70000);
  assert.strictEqual(later.series[89].scenario, 70000);
  // A same-day checkpoint already below the buffer keeps that warning.
  const lowSame = run({ rows: rows(TODAY, Array.from({ length: 90 }, () => 100), [TODAY]), amountRaw: "50", payIso: TODAY, bufferNumber: 500 });
  assert.strictEqual(lowSame.result.takeaway.tone, "warn");
  assert.ok(/already below your preferred buffer/.test(lowSame.result.takeaway.text), lowSame.result.takeaway.text);
  // Verified balances before the payment do not matter.
  const past = rows(TODAY, Array.from({ length: 90 }, () => 1000), ["2026-12-09"]);
  assert.strictEqual(run({ rows: past, amountRaw: "300", payIso: "2026-12-20" }).series[89].scenario, 70000);
  // The scenario's buffer comparison also respects the cut: after the checkpoint nothing changes.
  const lowAfter = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 40 ? 200 : 1000)), ["2027-01-05"]);
  const la = run({ rows: lowAfter, amountRaw: "300", payIso: "2026-12-20" });
  assert.strictEqual(la.result.scenarioLow.cents, 20000, "a low point after the checkpoint is unaffected");
}

// ---- 11. No actual financial data is modified ---------------------------------------------------------------------------------------
{
  const frozen = deepFreeze(rows(TODAY, Array.from({ length: 90 }, (_, i) => 1000 - i), ["2027-01-05"]));
  const snapshot = JSON.stringify(frozen);
  assert.doesNotThrow(() => run({ rows: frozen, amountRaw: "250.25", payIso: "2026-12-30" }));
  assert.doesNotThrow(() => run({ rows: frozen, amountRaw: "99999", payIso: "2027-01-01", range: "30" }));
  assert.strictEqual(JSON.stringify(frozen), snapshot, "baseline rows are never modified");
  // Repeated evaluation is stable: each call builds the scenario from the untouched baseline.
  const a = run({ rows: frozen, amountRaw: "250.25", payIso: "2026-12-30" });
  const b = run({ rows: frozen, amountRaw: "250.25", payIso: "2026-12-30" });
  assert.deepStrictEqual(a.result, b.result);
  // The module has no way to reach the network, storage, the page or the Forecast: it is pure.
  const src = fs.readFileSync(path.join(__dirname, "what-if-scenario.js"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
  assert.ok(!/\b(fetch|XMLHttpRequest|localStorage|sessionStorage|document|window|api\()/.test(src), "scenario module is pure");
}

// ---- 12. Whole-cent comparisons --------------------------------------------------------------------------------------------------------
{
  // 0.1 + 0.2 style noise: a balance of $500.30 minus $0.10 and a $500.20 buffer.
  const r = run({ rows: flat(TODAY, "500.30", 90), amountRaw: "0.10", payIso: TODAY, bufferNumber: 500.2 });
  assert.strictEqual(r.result.scenarioLow.cents, 50020);
  assert.strictEqual(r.result.gapCents, 0, "exactly at the buffer despite float representation");
  assert.strictEqual(r.result.scenarioState, "at");
  const justUnder = run({ rows: flat(TODAY, "500.30", 90), amountRaw: "0.11", payIso: TODAY, bufferNumber: 500.2 });
  assert.strictEqual(justUnder.result.gapCents, -1);
  assert.strictEqual(justUnder.result.scenarioState, "below");
}

// ---- 13. No preferred buffer set -------------------------------------------------------------------------------------------------------------
{
  const none = run({ amountRaw: "300", payIso: TODAY, bufferNumber: null });
  assert.strictEqual(none.result.bufferCents, null);
  assert.strictEqual(none.result.gapCents, null);
  assert.strictEqual(none.result.scenarioState, "above_zero");
  assert.strictEqual(none.result.takeaway.text, "A $300.00 expense on Dec 8 would leave $700.00 that day. Your balance would stay above $0.");
  const toZero = run({ amountRaw: "1000", payIso: TODAY, bufferNumber: null });
  assert.strictEqual(toZero.result.scenarioState, "zero");
  assert.strictEqual(toZero.result.takeaway.text, "A $1,000.00 expense on Dec 8 would leave $0.00 that day. This would bring your balance down to exactly $0.");
  assert.strictEqual(toZero.result.takeaway.tone, "warn");
  assert.strictEqual(run({ amountRaw: "300", bufferNumber: 0 }).result.bufferCents, null, "a $0 buffer counts as not set");
  assert.ok(/negative/.test(run({ amountRaw: "1500", bufferNumber: null }).result.takeaway.text));
}

// ---- 14. Exact-buffer and zero baselines; unchanged lowest balances ----------------------------------------------------------------
{
  // The current forecast already sits exactly on the buffer; a later payment is absorbed by a verified balance first.
  const atBuffer = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 5 ? 500 : 1000)), ["2026-12-20"]);
  const same = run({ rows: atBuffer, amountRaw: "100", payIso: "2026-12-14" });
  assert.strictEqual(same.result.baseState, "at");
  assert.strictEqual(same.result.scenarioLow.cents, 50000, "the exact-buffer day stays the lowest");
  assert.ok(
    same.result.takeaway.text.startsWith(
      "A $100.00 expense on Dec 14 would leave $900.00 that day; your lowest balance stays $500.00 on Dec 13. That\u2019s exactly your preferred buffer."
    ),
    same.result.takeaway.text
  );
  assert.ok(/verified balance on Dec 20 resets the forecast/.test(same.result.takeaway.text));
  assert.strictEqual(same.result.takeaway.tone, "warn");
  const under = run({ rows: atBuffer, amountRaw: "0.01", payIso: TODAY });
  assert.strictEqual(under.result.scenarioState, "below");
  assert.ok(
    under.result.takeaway.text.startsWith(
      "A $0.01 expense on Dec 8 would leave $999.99 that day. This would take your balance below your preferred buffer. Your verified balance on Dec 20"
    ),
    under.result.takeaway.text
  );

  // Zero balance, no buffer: reaching $0 is a warning; going below it is negative.
  const zero = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 3 ? 0 : 400)));
  const z = run({ rows: zero, amountRaw: "50", payIso: "2026-12-20", bufferNumber: null });
  assert.strictEqual(z.result.baseState, "zero");
  assert.strictEqual(z.result.takeaway.text, "A $50.00 expense on Dec 20 would leave $350.00 that day; your lowest balance stays $0.00 on Dec 11. That\u2019s exactly $0.");
  const zNeg = run({ rows: zero, amountRaw: "50", payIso: TODAY, bufferNumber: null });
  assert.strictEqual(zNeg.result.scenarioState, "negative");
  assert.strictEqual(zNeg.result.takeaway.text, "A $50.00 expense on Dec 8 would leave $350.00 that day. This would make your balance negative.");

  // Healthy and unchanged: the payment lands after the lowest days, on a much higher balance.
  const healthy = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i < 10 ? 800 : 2000)));
  const h = run({ rows: healthy, amountRaw: "100", payIso: "2026-12-18" });
  assert.strictEqual(h.result.baseLow.cents, h.result.scenarioLow.cents);
  assert.strictEqual(h.result.takeaway.text, "A $100.00 expense on Dec 18 would leave $1,900.00 that day; your lowest balance stays $800.00 on Dec 8.");
  assert.strictEqual(h.result.takeaway.tone, "good");
}

// ---- 15. Release validation: worsening a shortfall, later payments, future adjustments and checkpoints ----------------------
{
  // A forecast that already reaches -$1,000: a $2,000 expense before that day increases the shortfall by $2,000.
  const dollars = Array.from({ length: 90 }, (_, i) => (i === 20 ? -1000 : 1500));
  const worse = run({ rows: rows(TODAY, dollars), amountRaw: "2,000", payIso: "2026-12-12" });
  assert.strictEqual(worse.result.baseLow.cents, -100000);
  assert.strictEqual(worse.result.scenarioLow.cents, -300000);
  assert.strictEqual(
    worse.result.takeaway.text,
    "A $2,000.00 expense on Dec 12 would leave \u2212$500.00 that day. Your current forecast already projects a negative balance, and this expense would increase the shortfall by $2,000.00."
  );
  assert.strictEqual(worse.result.takeaway.tone, "bad");
  // Only part of the amount deepens the low when the payment falls after it and recovers less: the figure is the real change.
  const partial = run({ rows: rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 5 ? -1000 : i > 30 ? 500 : 1500))), amountRaw: "2,000", payIso: "2027-01-20" });
  assert.strictEqual(partial.result.scenarioLow.cents, -150000);
  assert.ok(partial.result.takeaway.text.endsWith("increase the shortfall by $500.00."), partial.result.takeaway.text);

  // Several weeks out: nothing changes before the payment date, and everything after it is lowered.
  const weeks = run({ amountRaw: "250", payIso: "2027-01-12" }); // five weeks from Dec 8
  const before = weeks.series.filter((p) => p.date < "2027-01-12");
  const after = weeks.series.filter((p) => p.date >= "2027-01-12");
  assert.strictEqual(before.length, 35);
  assert.ok(before.every((p) => p.scenario === p.base), "untouched before the payment");
  assert.ok(after.every((p) => p.scenario === p.base - 25000), "lowered by exactly the amount from the payment on");
  assert.strictEqual(weeks.result.scenarioLow.date, "2027-01-12");

  // A future balance adjustment (a starting balance or deposit that raises the carried balance) is already in the
  // forecast rows; the expense is subtracted on top of it, never recalculated.
  const adjusted = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i < 20 ? 1000 : 4000)));
  const adj = run({ rows: adjusted, amountRaw: "1,500", payIso: "2026-12-15" });
  assert.strictEqual(adj.series.find((p) => p.date === "2026-12-27").scenario, -50000, "before the adjustment");
  assert.strictEqual(adj.series.find((p) => p.date === "2026-12-28").scenario, 250000, "after it, still lowered by the expense");
  assert.strictEqual(adj.result.scenarioLow.cents, -50000);
  assert.strictEqual(adj.result.scenarioState, "negative");

  // A future verified balance absorbs the expense, matching the engine; two checkpoints stop it at the first.
  const checkpoints = rows(TODAY, Array.from({ length: 90 }, () => 1000), ["2026-12-31", "2027-01-31"]);
  const cp = run({ rows: checkpoints, amountRaw: "300", payIso: "2026-12-20" });
  assert.strictEqual(cp.result.cutoffDate, "2026-12-31");
  assert.ok(cp.series.filter((p) => p.date >= "2026-12-31").every((p) => p.scenario === p.base));
  const between = run({ rows: checkpoints, amountRaw: "300", payIso: "2027-01-10" });
  assert.strictEqual(between.result.cutoffDate, "2027-01-31", "the next checkpoint after the payment applies");
  assert.strictEqual(between.series.find((p) => p.date === "2027-01-30").scenario, 70000);

  // Changing the amount, date or range always re-derives every figure from the same untouched baseline.
  const base = flat(TODAY, 1000, 90);
  const first = run({ rows: base, amountRaw: "300", payIso: "2026-12-20" });
  run({ rows: base, amountRaw: "900", payIso: "2027-02-01", range: "60" });
  assert.deepStrictEqual(run({ rows: base, amountRaw: "300", payIso: "2026-12-20" }).result, first.result);
  ["30", "60", "90"].forEach((range) => {
    const r = run({ rows: base, amountRaw: "300", payIso: "2026-12-20", range });
    assert.strictEqual(r.result.baseLow.cents, 100000, `${range}: same current lowest balance`);
    assert.strictEqual(r.series.length, Number(range));
  });
}

console.log("what-if-scenario.test.js ok");
