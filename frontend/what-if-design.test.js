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
  assert.deepStrictEqual(above.map((c) => c.label), ["Current lowest balance", "Lowest balance with expense", "Above preferred buffer"]);
  assert.strictEqual(above[0].value, "$2,000.00");
  assert.strictEqual(above[1].value, "$1,700.00");
  assert.strictEqual(above[2].value, "$500.00");
  assert.strictEqual(above[2].sub, "Preferred buffer $1,200.00");
  assert.strictEqual(above[2].tone, "calm");
  assert.strictEqual(above[0].sub, "Dec 8", "dates come with the lowest balances");
  assert.deepStrictEqual(above.slice(0, 2).map((c) => c.tone), ["calm", "calm"], "both lowest balances use the status colours");

  const exact = cardsFor(run([200000], "800", 1200).result, fmtDay);
  assert.deepStrictEqual([exact[2].label, exact[2].value, exact[2].sub], ["Shortfall vs. preferred buffer", "$0.00", "Exactly at your $1,200.00 buffer"]);
  assert.strictEqual(exact[2].tone, "warn");

  const below = cardsFor(run([200000], "1000", 1200).result, fmtDay);
  assert.deepStrictEqual([below[2].label, below[2].value, below[2].tone], ["Shortfall vs. preferred buffer", "$200.00", "warn"]);
  assert.deepStrictEqual(below.slice(0, 2).map((c) => c.tone), ["calm", "warn"]);

  const neg = cardsFor(run([200000], "2500", 1200).result, fmtDay);
  assert.strictEqual(neg[1].value, "\u2212$500.00");
  assert.strictEqual(neg[1].tone, "risk");
  assert.deepStrictEqual([neg[2].label, neg[2].value, neg[2].tone], ["Shortfall vs. preferred buffer", "$1,700.00", "risk"]);

  // The current lowest balance follows the same colours as the hypothetical one.
  const tone = (balances, amt, buffer) => cardsFor(run(balances, amt, buffer).result, fmtDay).map((c) => c.tone);
  assert.deepStrictEqual(tone([100000], "50", 1200).slice(0, 2), ["warn", "warn"], "already below the buffer");
  assert.deepStrictEqual(tone([-20000], "50", 1200).slice(0, 2), ["risk", "risk"], "already negative");
  assert.deepStrictEqual(tone([120000], "0.01", 1200).slice(0, 2), ["warn", "warn"], "exactly at the buffer, then below");
  assert.deepStrictEqual(tone([0, 50000], "1", null).slice(0, 2), ["warn", "risk"], "$0 with no buffer, then negative");
  assert.deepStrictEqual(tone([50000], "1", null).slice(0, 2), ["calm", "calm"], "above $0 with no buffer");
  assert.ok(!/Remaining headroom|New lowest balance|Against your buffer/.test(sliceFn("whatIfResultCards")), "old labels are gone");

  const none = cardsFor(run([200000], "300", null).result, fmtDay);
  assert.deepStrictEqual([none[2].label, none[2].value], ["Preferred buffer", "Not set"], "no buffer, no invented headroom");
}

// Takeaway never blames the expense for a shortfall that already existed.
{
  const already = run([-20000, -20000], "50", 1200).result.takeaway.text;
  assert.strictEqual(
    already,
    "A $50.00 expense on Dec 8 would leave \u2212$250.00 that day. Your current forecast already projects a negative balance, and this expense would increase the shortfall by $50.00."
  );
  const same = run([-20000, 100000], "50", 1200, W.addDays(todayIso, 1)).result.takeaway.text;
  assert.strictEqual(
    same,
    "A $50.00 expense on Dec 9 would leave $950.00 that day; your lowest balance stays \u2212$200.00 on Dec 8. Your current forecast already projects a negative balance."
  );
  const fresh = run([200000], "2500", 1200).result.takeaway;
  assert.ok(/This would make your balance negative/.test(fresh.text) && fresh.tone === "bad");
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
  // Amount and date are the same control: one height, one border, one type size, labels aligned on one line.
  const money = flat.match(/#reportWhatIf \.reports-whatif__money \{ display: flex;([^}]*)\}/)[1];
  assert.ok(!/height|border|font-size/.test(money), "the amount box adds no size or border of its own");
  const inner = flat.match(/#reportWhatIf \.reports-whatif__money \.reports-whatif__input \{([^}]*)\}/)[1];
  assert.ok(!/font-size|font-weight/.test(inner), "amount text matches the date field");
  assert.ok(/#reportWhatIf \.reports-whatif__prefix \{[^}]*font-size: 1rem/.test(flat), "dollar prefix at input size");
  assert.ok(!/reports-whatif__[a-z-]+ \{[^}]*height: 52px/.test(flat), "no oversized amount box");
  assert.ok(/#reportWhatIf \.reports-whatif__fields \{ display: grid; grid-template-columns: minmax\(220px, 1\.3fr\) minmax\(170px, 1fr\) auto; gap: 12px 14px; align-items: start; \}/.test(flat), "amount, date and Reset in one row, labels top-aligned");
  assert.ok(/#reportWhatIf \.reports-whatif__reset \{ appearance: none; align-self: end; height: 44px;/.test(flat), "Reset lines up with the fields");
  assert.ok(/@supports \(-webkit-touch-callout: none\) \{ #reportWhatIf \.reports-whatif__input--date \{ -webkit-appearance: none;/.test(flat), "iOS date field keeps the shared height");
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
  assert.ok(/@media \(max-width: 560px\) \{[^@]*#reportWhatIf \.reports-kpi-strip \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \} #reportWhatIf \.reports-kpi:last-child:nth-child\(odd\) \{ grid-column: 1 \/ -1; \}/.test(flat), "cards wrap on mobile; the third spans the row");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-horizon__btn\{ min-height: 40px;/.test(flat), "range buttons are comfortable touch targets");
  // Phone polish: one row of short presets, Reset in the panel corner, no duplicate headings, lighter takeaway.
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-horizon\{ display: grid; grid-template-columns: repeat\(5, minmax\(0, 1fr\)\);/.test(flat), "five presets in one row on phones");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-horizon__btn::after\{ content: attr\(data-short\);/.test(flat), "presets show their short labels");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-whatif__reset\{ position: absolute; top: 6px; right: 4px; height: 40px;/.test(flat), "Reset sits in the panel's upper-right with a 40px target");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-card__title, body\[data-bw-view="reports"\] #reportWhatIf \.reports-whatif__panel-title\{ position: absolute; width: 1px;/.test(flat), "duplicate headings are visually hidden on phones");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-whatif__takeaway\{[^}]*font-weight: 400;/.test(flat) && /#reportWhatIf \.reports-whatif__takeaway strong \{ font-weight: inherit; \}/.test(flat), "regular-weight takeaway on phones; desktop unchanged");
  assert.ok(/#reportWhatIf \.reports-whatif__label-short \{ display: none; \}/.test(flat), "short card labels are phone-only");
  assert.ok(/body\[data-bw-view="reports"\] #reportWhatIf \.reports-kpi:last-child:nth-child\(odd\)\{ flex-wrap: wrap;/.test(flat), "the full-width card wraps instead of squeezing");
  const legend = sliceFn("drawWhatIfChart");
  assert.ok(legend.includes('"Current forecast"') && legend.includes('"With expense"') && legend.includes('"Preferred buffer"'));
  // Neutral borders: status colour lives only in the amounts.
  assert.ok(/#reportWhatIf \.reports-kpi--calm, #reportWhatIf \.reports-kpi--warn, #reportWhatIf \.reports-kpi--risk \{ border-color: rgba\(17, 24, 39, 0\.1\); box-shadow: none; \}/.test(flat), "no coloured card borders");
  assert.ok(/#reportWhatIf \.reports-kpi--calm \.reports-kpi__value \{ color: rgba\(4, 108, 78/.test(flat), "green amounts kept");
  assert.ok(/\.reports-kpi--warn \.reports-kpi__value\{ color: rgba\(146, 64, 14/.test(flat) && /\.reports-kpi--risk \.reports-kpi__value\{ color: rgba\(153, 49, 62/.test(flat), "amber and muted red amounts kept");
  const takeaway = flat.match(/#reportWhatIf \.reports-whatif__takeaway \{([^}]*)\}/)[1];
  assert.ok(/border: 1px solid rgba\(17, 24, 39, 0\.1\)/.test(takeaway) && !/border-left/.test(takeaway), "neutral takeaway border");
  assert.ok(!/reports-whatif__takeaway--(good|warn|bad) \{/.test(flat), "no tone borders on the takeaway");
  // Lines are coloured by series only: solid green current (also below $0), dashed blue with the expense.
  assert.ok(app.includes('const WHAT_IF_GREEN = "rgba(11, 61, 46, 0.94)";'));
  assert.ok(!/segment/.test(legend), "no per-segment colouring in What If?");
  assert.ok(/#reportWhatIf \.reports-whatif__swatch \{[^}]*border-top: 3px solid rgba\(11, 61, 46, 0\.94\)/.test(flat), "legend swatch matches the green line");
  // Other reports keep their own colouring: the Balance Trendline still turns red below $0.
  assert.ok(/185, 28, 28/.test(sliceFn("drawProjectionChart") || ""), "Balance Trendline colours are unchanged");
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
