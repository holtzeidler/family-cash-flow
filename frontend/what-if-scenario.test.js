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
      { rows: flat(TODAY, 1000, 90), todayIso: TODAY, earliestIso: "2026-01-01", days: 90, amountRaw: "", payIso: TODAY, bufferNumber: 500 },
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

// ---- calendar-day windows ---------------------------------------------------------------------------
assert.deepStrictEqual(W.rangeFor("2026-12-08", "2026-01-01", 90), { startIso: "2026-12-08", endIso: "2027-03-07", days: 90 });
assert.deepStrictEqual(W.rangeFor("2026-12-08", "2026-01-01", 30), { startIso: "2026-12-08", endIso: "2027-01-06", days: 30 });
assert.strictEqual(W.rangeFor("2026-12-08", "2026-01-01", 45).days, 90, "unknown horizon falls back to 90");
// Spring-forward and fall-back never change the count: days are UTC calendar days.
assert.strictEqual(W.rangeFor("2026-03-01", null, 30).endIso, "2026-03-30");
assert.strictEqual(W.rangeFor("2026-03-01", null, 90).endIso, "2026-05-29");
assert.strictEqual(W.rangeFor("2026-10-20", null, 30).endIso, "2026-11-18");
assert.strictEqual(W.rangeFor("2026-09-15", null, 90).endIso, "2026-12-13");
// A starting balance still in the future moves the window start (new customers).
assert.deepStrictEqual(W.rangeFor("2026-12-08", "2026-12-20", 30), { startIso: "2026-12-20", endIso: "2027-01-18", days: 30 });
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
  assert.ok(/stays above your preferred buffer through Mar 7/.test(r.result.takeaway.text), r.result.takeaway.text);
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
  assert.ok(/exactly to your preferred buffer on Dec 10/.test(r.result.takeaway.text), r.result.takeaway.text);
}

// ---- 3. Falls below the buffer, and goes negative -----------------------------------------------------------
{
  const below = run({ amountRaw: "600.01", payIso: "2026-12-10" });
  assert.strictEqual(below.result.scenarioLow.cents, 39999);
  assert.strictEqual(below.result.gapCents, -10001);
  assert.strictEqual(below.result.scenarioState, "below");
  assert.strictEqual(below.result.takeaway.tone, "warn");
  assert.ok(/\$100\.01 below your preferred buffer on Dec 10/.test(below.result.takeaway.text), below.result.takeaway.text);

  const neg = run({ amountRaw: "1,000.01", payIso: "2026-12-10" });
  assert.strictEqual(neg.result.scenarioLow.cents, -1);
  assert.strictEqual(neg.result.scenarioState, "negative");
  assert.strictEqual(neg.result.takeaway.tone, "bad");
  assert.ok(/negative on Dec 10, \$0\.01 below \$0/.test(neg.result.takeaway.text), neg.result.takeaway.text);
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
  assert.ok(/already goes negative/.test(after.result.takeaway.text), after.result.takeaway.text);
  assert.ok(/doesn.t lower that point/.test(after.result.takeaway.text), after.result.takeaway.text);

  // Paid before the low point: worsens the existing shortfall, and says so separately.
  const before = run({ rows: data, amountRaw: "50", payIso: "2026-12-10" });
  assert.strictEqual(before.result.scenarioLow.cents, -25000);
  assert.ok(/already goes negative \(lowest \u2212\$200\.00 on Dec 15\)/.test(before.result.takeaway.text), before.result.takeaway.text);
  assert.ok(/lower the lowest point by \$50\.00, to \u2212\$250\.00/.test(before.result.takeaway.text), before.result.takeaway.text);

  // Already below the buffer (not negative): existing risk first, the added impact second.
  const dips = rows(TODAY, Array.from({ length: 90 }, (_, i) => (i === 10 ? 300 : 1000)));
  const w = run({ rows: dips, amountRaw: "100", payIso: "2026-12-09" });
  assert.strictEqual(w.result.baseState, "below");
  assert.strictEqual(w.result.scenarioState, "below");
  assert.ok(/already dips \$200\.00 below your preferred buffer \(Dec 18\)\. This expense would take it \$300\.00 below on Dec 18\./.test(w.result.takeaway.text), w.result.takeaway.text);
  const toNeg = run({ rows: dips, amountRaw: "400", payIso: "2026-12-09" });
  assert.strictEqual(toNeg.result.scenarioState, "negative");
  assert.ok(/already dips below your preferred buffer/.test(toNeg.result.takeaway.text) && /negative on Dec 18/.test(toNeg.result.takeaway.text), toNeg.result.takeaway.text);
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

// ---- 6. Changing the horizon; expenses outside the selected range -----------------------------------------------------
{
  const in45 = "2027-01-22"; // day 46 of the forecast
  const thirty = run({ days: 30, amountRaw: "100", payIso: in45 });
  assert.strictEqual(thirty.status, "after_range");
  assert.strictEqual(thirty.extendToDays, 60, "prompts for the smallest horizon that includes the date");
  assert.ok(/ends Jan 6/.test(thirty.hint) && /next 60 days/.test(thirty.hint), thirty.hint);
  assert.strictEqual(thirty.result, null);
  const sixty = run({ days: 60, amountRaw: "100", payIso: in45 });
  assert.strictEqual(sixty.status, "ok");
  assert.strictEqual(sixty.series.length, 60);
  const ninety = run({ days: 90, amountRaw: "100", payIso: in45 });
  assert.strictEqual(ninety.series.length, 90);
  assert.ok(/through Mar 7/.test(ninety.result.takeaway.text), "the evaluated horizon is named");
  const sixtyEnd = run({ days: 60, amountRaw: "100", payIso: "2027-02-05" });
  assert.strictEqual(sixtyEnd.status, "ok", "last day of the 60-day range is included");
  assert.strictEqual(run({ days: 60, amountRaw: "100", payIso: "2027-02-06" }).status, "after_range");
  const beyond = run({ days: 90, amountRaw: "100", payIso: "2027-03-08" });
  assert.strictEqual(beyond.status, "after_range");
  assert.strictEqual(beyond.extendToDays, null, "nothing beyond 90 days is evaluated");
  assert.ok(/beyond the 90 days/.test(beyond.hint) && /through Mar 7/.test(beyond.hint), beyond.hint);
  // Changing the horizon changes only what is evaluated: the same input over a shorter window.
  assert.strictEqual(run({ days: 30, amountRaw: "100", payIso: "2026-12-20" }).series.length, 30);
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
  assert.ok(/verified balance on Jan 5 resets the forecast/.test(r.result.takeaway.text), r.result.takeaway.text);
  // A verified balance on the payment day itself is treated as taken before the payment.
  const same = rows(TODAY, Array.from({ length: 90 }, () => 1000), [TODAY]);
  const s = run({ rows: same, amountRaw: "300", payIso: TODAY });
  assert.strictEqual(s.result.cutoffDate, "");
  assert.strictEqual(s.series[0].scenario, 70000);
  assert.strictEqual(s.series[89].scenario, 70000);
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
  assert.doesNotThrow(() => run({ rows: frozen, amountRaw: "99999", payIso: "2027-01-01", days: 30 }));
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
  assert.ok(/stays above \$0 through Mar 7/.test(none.result.takeaway.text), none.result.takeaway.text);
  assert.strictEqual(run({ amountRaw: "300", bufferNumber: 0 }).result.bufferCents, null, "a $0 buffer counts as not set");
  assert.ok(/negative/.test(run({ amountRaw: "1500", bufferNumber: null }).result.takeaway.text));
}

console.log("what-if-scenario.test.js ok");
