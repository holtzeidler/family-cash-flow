// What If? interaction design: result cards, scenario panel styling, responsive rules, access policy.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const W = require("./what-if-scenario.js");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
const flat = css.replace(/\s+/g, " ");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

const cardsFor = new Function("window", `${sliceFn("whatIfResultCards")}\n return whatIfResultCards;`)({ BwWhatIf: W });

const todayIso = "2026-12-08";
const rows = (balances) =>
  balances.map((b, i) => ({ date: W.addDays(todayIso, i), end: (b / 100).toFixed(2), verified: false }));
const run = (balances, amountRaw, buffer, payIso) =>
  W.evaluate({ rows: rows(balances.concat(Array(90).fill(balances[balances.length - 1])).slice(0, 90)), todayIso, earliestIso: null, range: "90", amountRaw, payIso: payIso || todayIso, bufferNumber: buffer });
const fmtDay = (iso) => W.fmtDate(iso, 2026);

// Result cards: current lowest, new lowest, then headroom / below buffer with the buffer as context.
{
  const above = cardsFor(run([200000, 200000], "300", 1200).result, fmtDay);
  assert.deepStrictEqual(above.map((c) => c.label), ["Current lowest balance", "New lowest balance", "Remaining headroom"]);
  assert.strictEqual(above[0].value, "$2,000.00");
  assert.strictEqual(above[1].value, "$1,700.00");
  assert.strictEqual(above[2].value, "$500.00");
  assert.strictEqual(above[2].sub, "Preferred buffer $1,200.00");
  assert.strictEqual(above[2].tone, "calm");
  assert.strictEqual(above[0].sub, "Dec 8", "dates come with the lowest balances");
  assert.deepStrictEqual(above.slice(0, 2).map((c) => c.tone), ["calm", "calm"], "both lowest balances use the status colours");

  const exact = cardsFor(run([200000], "800", 1200).result, fmtDay);
  assert.strictEqual(exact[2].value, "Exactly at buffer");
  assert.strictEqual(exact[2].tone, "warn");

  const below = cardsFor(run([200000], "1000", 1200).result, fmtDay);
  assert.deepStrictEqual([below[2].label, below[2].value, below[2].tone], ["Below preferred buffer", "$200.00", "warn"]);
  assert.deepStrictEqual(below.slice(0, 2).map((c) => c.tone), ["calm", "warn"]);

  const neg = cardsFor(run([200000], "2500", 1200).result, fmtDay);
  assert.strictEqual(neg[1].value, "\u2212$500.00");
  assert.strictEqual(neg[1].tone, "risk");
  assert.deepStrictEqual([neg[2].label, neg[2].value, neg[2].tone], ["Below preferred buffer", "$1,700.00", "risk"]);

  // The current lowest balance follows the same colours as the hypothetical one.
  const tone = (balances, amt, buffer) => cardsFor(run(balances, amt, buffer).result, fmtDay).map((c) => c.tone);
  assert.deepStrictEqual(tone([100000], "50", 1200).slice(0, 2), ["warn", "warn"], "already below the buffer");
  assert.deepStrictEqual(tone([-20000], "50", 1200).slice(0, 2), ["risk", "risk"], "already negative");
  assert.deepStrictEqual(tone([120000], "0.01", 1200).slice(0, 2), ["warn", "warn"], "exactly at the buffer, then below");
  assert.deepStrictEqual(tone([0, 50000], "1", null).slice(0, 2), ["warn", "risk"], "$0 with no buffer, then negative");
  assert.deepStrictEqual(tone([50000], "1", null).slice(0, 2), ["calm", "calm"], "above $0 with no buffer");
  assert.ok(!/Shortfall/.test(sliceFn("whatIfResultCards")));

  const none = cardsFor(run([200000], "300", null).result, fmtDay);
  assert.deepStrictEqual([none[2].label, none[2].value], ["Preferred buffer", "Not set"], "no buffer, no invented headroom");
}

// Takeaway never blames the expense for a shortfall that already existed.
{
  const already = run([-20000, -20000], "50", 1200).result.takeaway.text;
  assert.ok(/already goes negative/.test(already));
  const same = run([-20000, 100000], "50", 1200, W.addDays(todayIso, 1)).result.takeaway.text;
  assert.strictEqual(same, "Your forecast already goes negative. This expense doesn\u2019t lower your lowest balance.");
  const fresh = run([200000], "2500", 1200).result.takeaway;
  assert.ok(/This expense would make your balance negative/.test(fresh.text) && fresh.tone === "bad");
  for (const amt of ["100", "800", "1000", "2500"]) {
    assert.ok(!/afford|safe to|guarantee/i.test(run([200000], amt, 1200).result.takeaway.text));
  }
}

// Scenario panel: subtle brand green, restrained border, rounded, persistent labels, strong focus states.
{
  const panel = flat.match(/#reportWhatIf \.reports-whatif__panel \{([^}]*)\}/)[1];
  assert.ok(/background: rgba\(11, 61, 46, 0\.0[2-5]/.test(panel), "very subtle brand green");
  assert.ok(/border: 1px solid rgba\(11, 61, 46/.test(panel) && /border-radius: 14px/.test(panel));
  const input = flat.match(/#reportWhatIf \.reports-whatif__input, #reportWhatIf \.reports-whatif__money \{([^}]*)\}/)[1];
  assert.ok(/height: 44px/.test(input) && /border: 1\.5px solid/.test(input) && /border-radius: 10px/.test(input), "larger controls, stronger borders");
  assert.ok(/#reportWhatIf \.reports-whatif__money:focus-within/.test(flat) && /#reportWhatIf \.reports-whatif__input:focus/.test(flat), "clear focus states");
  const money = flat.match(/#reportWhatIf \.reports-whatif__money \{ display: flex;([^}]*)\}/)[1];
  assert.ok(/height: 52px/.test(money), "the amount is the tallest control");
  assert.ok(/#reportWhatIf \.reports-whatif__money \.reports-whatif__input \{[^}]*font-size: 1\.5rem/.test(flat), "and the largest type");
  assert.ok(/#reportWhatIf \.reports-whatif__prefix \{[^}]*font-size: 1\.4rem/.test(flat), "clear dollar prefix");
  assert.ok(/#reportWhatIf \.reports-whatif__fields \{ display: grid; grid-template-columns: minmax\(220px, 1\.3fr\) minmax\(170px, 1fr\) auto;/.test(flat), "amount, date and Reset in one row on desktop");
  assert.ok(!/reports-whatif__field--desc/.test(flat), "no description field styles remain");
  assert.ok(/@media \(max-width: 560px\) \{[^@]*reports-whatif__fields \{ grid-template-columns: minmax\(0, 1fr\);/.test(flat), "fields stack on mobile");
  assert.ok(/#reportWhatIf \.reports-whatif__input,\s*#reportWhatIf \.reports-whatif__money \{ font-size: 16px;/.test(flat), "16px inputs on mobile (no iOS zoom)");
  assert.ok(!/reports-whatif__hint \{[^}]*background: rgba\(255, 251, 235/.test(flat), "no yellow banner styling");
}

// Results and chart: separated section, compact chart, blue dashed hypothetical line, distinct empty state.
{
  assert.ok(/#reportWhatIf \.reports-whatif__results \{ margin-top: 18px; padding-top: 14px; border-top: 1px solid/.test(flat));
  const h = Number(flat.match(/#reportWhatIf \.reports-whatif__chart \{ height: (\d+)px;/)[1]);
  assert.ok(h <= 240, `desktop chart height ${h}px is reduced`);
  assert.ok(/#reportWhatIf \.reports-whatif__state \{[^}]*border: 1\.5px dashed/.test(flat), "empty state is a neutral dashed invitation");
  assert.ok(/#reportWhatIf \.reports-whatif__swatch--whatif \{ border-top: 3px dashed #2F6FB0;/.test(flat));
  assert.ok(app.includes('const WHAT_IF_BLUE = "#2F6FB0";'));
  assert.ok(/borderColor: WHAT_IF_BLUE/.test(sliceFn("drawWhatIfChart")));
  assert.ok(/#reportWhatIf \.reports-whatif__takeaway \{[^}]*font-size: 0\.95rem/.test(flat), "conclusion is prominent");
  assert.ok(/@media \(max-width: 560px\) \{[^@]*#reportWhatIf \.reports-kpi-strip \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/.test(flat), "cards wrap on mobile");
  const legend = sliceFn("drawWhatIfChart");
  assert.ok(legend.includes('"Current forecast"') && legend.includes('"With expense"') && legend.includes('"Preferred buffer"'));
}

// Access policy: reuses the app's billing entitlement (no rule of its own), reads forecast data only, never writes.
{
  const start = app.indexOf("function whatIfEls()");
  const block = app.slice(start, app.indexOf("function projectionChartUnavailableCopy()")).replace(/\/\/.*$/gm, "");
  assert.ok(/await ensureBillingWriteLockReady\(\)/.test(block) && /isBillingWriteLocked\(billing\)/.test(block), "the shared entitlement check");
  assert.ok(/billingChoosePlanHref\(\)/.test(block), "Choose a plan uses the existing subscription flow");
  assert.ok(!/viewOnly|activeFamilyAccessMode|\.entitled|\.phase|complimentary/i.test(block), "no separate access rules in What If?");
  assert.ok(!/\bapi\(|fetch\(|"(POST|PUT|PATCH|DELETE)"/.test(block), "no writes");
  const refresh = block.slice(block.indexOf("async function refreshWhatIfReport"));
  assert.ok(refresh.indexOf("whatIfAccess.locked") < refresh.indexOf("requestCalendarMonthDaily("), "a locked family loads no forecast");
  // Locked styling: a calm invitation, and hidden blocks really disappear.
  assert.ok(/#reportWhatIf \.reports-whatif__locked\[hidden\],\s*#reportWhatIf \.reports-whatif__panel\[hidden\],\s*#reportWhatIf \.reports-whatif__results\[hidden\] \{\s*display: none;/.test(css));
  assert.ok(/#reportWhatIf \.reports-whatif__locked-cta \{[^}]*background: rgba\(11, 61, 46/.test(flat), "brand-green Choose a plan button");
}

console.log("what-if-design.test.js ok");
