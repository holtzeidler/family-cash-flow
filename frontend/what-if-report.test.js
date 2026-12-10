// What If? report wiring in app.js, run against a small fake page: inputs update the scenario as they change,
// the baseline comes only from the cached calendar-month-daily requests, longer ranges load only when needed,
// a newer load always wins, Reset restores the defaults, expired access sees a locked state, and nothing is written.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const W = require("./what-if-scenario.js");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const trial = fs.readFileSync(path.join(__dirname, "trial-status-notice.js"), "utf8");
// The real entitlement rule, shared with every other billing lock in the app.
const entitlement = new Function(
  "cachedBillingStatusForActiveFamily",
  ["isComplimentaryAccessActive", "isBillingWriteLocked"]
    .map((n) => {
      const start = trial.indexOf(`function ${n}(`);
      return trial.slice(start, trial.indexOf("\n}\n", start) + 3);
    })
    .join("\n") + "\nreturn { isBillingWriteLocked };"
)(() => null);

function sliceFn(name, from) {
  const start = app.indexOf(`${from || ""}function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  assert.ok(end > start, `closed ${name}`);
  return app.slice(start, end + 3);
}

// ---- fake page ---------------------------------------------------------------------------------------------------
function el(tag) {
  const e = {
    tag,
    value: "",
    hidden: false,
    textContent: "",
    innerHTML: "",
    className: "",
    min: "",
    style: {},
    attrs: {},
    listeners: {},
    classes: new Set(),
    children: [],
    classList: {
      toggle(c, on) {
        if (on) e.classes.add(c);
        else e.classes.delete(c);
      },
    },
    setAttribute(k, v) {
      e.attrs[k] = String(v);
    },
    getAttribute(k) {
      return e.attrs[k];
    },
    addEventListener(t, fn) {
      (e.listeners[t] = e.listeners[t] || []).push(fn);
    },
    fire(t, ev) {
      (e.listeners[t] || []).forEach((fn) => fn(ev || { target: e }));
    },
    getContext: () => ({}),
    querySelectorAll: () => e.children,
    selectionStart: null,
    setSelectionRange(a) {
      e.selectionStart = a;
    },
  };
  return e;
}

function setup(opts) {
  opts = opts || {};
  const ids = [
    "reportWhatIf",
    "whatIfAmount",
    "whatIfDate",
    "whatIfHorizon",
    "whatIfReset",
    "whatIfRangeText",
    "whatIfHint",
    "whatIfState",
    "whatIfStats",
    "whatIfTakeaway",
    "whatIfLegend",
    "whatIfChartCanvas",
    "whatIfChartEmpty",
    "whatIfChartWrap",
    "whatIfHorizonNote",
    "whatIfPanel",
    "whatIfResults",
    "whatIfLocked",
    "whatIfChoosePlan",
  ];
  const els = {};
  ids.forEach((id) => (els[id] = el("div")));
  els.whatIfHorizon.children = ["30", "60", "90", "6m", "12m"].map((id) => {
    const b = el("button");
    b.setAttribute("data-whatif-range", id);
    return b;
  });
  els.reportWhatIf.hidden = opts.hidden === true;

  const charts = [];
  class FakeChart {
    constructor(_ctx, config) {
      this.config = config;
      this.destroyed = false;
      charts.push(this);
    }
    destroy() {
      this.destroyed = true;
    }
  }
  const calls = [];
  const pending = [];
  const env = {
    document: { getElementById: (id) => els[id] || null, activeElement: null },
    window: { BwWhatIf: W },
    state: { activeFamilyId: 1, accounts: [] },
    calendarMode: { value: "both" },
    reportsViewPanel: { hidden: opts.reportsHidden === true },
    Chart: FakeChart,
    threshold: opts.threshold === undefined ? 500 : opts.threshold,
    balance: opts.balance == null ? 1000 : opts.balance,
    mode: "ok",
    billing: opts.billing === undefined ? { entitled: true, phase: "active" } : opts.billing,
    billingChecks: 0,
  };

  const requestCalendarMonthDaily = (fid, mode, ym) => {
    calls.push({ fid, mode, ym });
    const make = () => {
      if (env.mode === "fail") return Promise.reject(new Error("down"));
      const [y, m] = ym.split("-").map(Number);
      const n = new Date(Date.UTC(y, m, 0)).getUTCDate();
      const days = [];
      for (let d = 1; d <= n; d++) {
        days.push({ date: `${ym}-${String(d).padStart(2, "0")}`, end: env.balance.toFixed(2), verified: false });
      }
      return Promise.resolve({ days });
    };
    if (env.hold) {
      return new Promise((resolve, reject) => pending.push({ run: () => make().then(resolve, reject) }));
    }
    return make();
  };

  const src = [
    "toISODate",
    "monthsOverlappingIsoRange",
    "calendarMonthDailyDays",
    "whatIfEls",
    "isWhatIfVisible",
    "whatIfCurrentRange",
    "setWhatIfRange",
    "onWhatIfDateChange",
    "resetWhatIfInputs",
    "wireWhatIfReport",
    "activateWhatIfReport",
    "refreshWhatIfReport",
    "destroyWhatIfChart",
    "whatIfKpi",
    "whatIfTakeawayHtml",
    "whatIfResultCards",
    "renderWhatIfReport",
    "reportsPhoneChart",
    "drawWhatIfChart",
  ]
    .map((n) => sliceFn(n, n === "refreshWhatIfReport" ? "async " : ""))
    .join("\n");
  const stateDecl =
    app.match(/let whatIfRange = "90";[\s\S]*?let whatIfBaseline = [^;]+;/)[0] +
    "\n" +
    app.match(/const WHAT_IF_UNAVAILABLE_HTML = [^\n]+/)[0] +
    "\n" +
    app.match(/const WHAT_IF_BLUE = [^\n]+/)[0] +
    "\n" +
    app.match(/const WHAT_IF_GREEN = [^\n]+/)[0];
  const api = new Function(
    "document",
    "window",
    "state",
    "calendarMode",
    "reportsViewPanel",
    "Chart",
    "requestCalendarMonthDaily",
    "getFamilyEarliestStartingBalanceIso",
    "readStoredMinBalanceThresholdForReports",
    "escapeHtml",
    "fmtMoney",
    "ensureProjectionChartDefaults",
    "formatProjectionTooltipDate",
    "formatProjectionAxisDate",
    "ensureBillingWriteLockReady",
    "isBillingWriteLocked",
    "billingChoosePlanHref",
    `${stateDecl}
     ${src}
     return {
       wireWhatIfReport, activateWhatIfReport, refreshWhatIfReport, renderWhatIfReport, setWhatIfRange, isWhatIfVisible,
       get baseline() { return whatIfBaseline; }, get range() { return whatIfRange; }
     };`
  )(
    env.document,
    env.window,
    env.state,
    env.calendarMode,
    env.reportsViewPanel,
    FakeChart,
    requestCalendarMonthDaily,
    () => "2020-01-01",
    () => env.threshold,
    (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"),
    (n) => Number(n).toFixed(2),
    () => {},
    (s) => s,
    (s) => s,
    () => {
      env.billingChecks++;
      return Promise.resolve(env.billing);
    },
    entitlement.isBillingWriteLocked,
    () => "/checkout/?family_id=1"
  );
  return { api, els, charts, calls, pending, env };
}

const flush = () => new Promise((r) => setImmediate(r));
const typeInto = (input, v) => {
  input.value = v;
  input.fire("input");
};
const todayIso = (() => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
})();
const lastChart = (t) => t.charts[t.charts.length - 1];
const todayLabel = W.fmtDate(todayIso, Number(todayIso.slice(0, 4)));

// The expense marker's text, drawn by the chart plugin onto a recording canvas.
function markerText(t) {
  const plugin = lastChart(t).config.plugins.find((p) => p.id === "bwWhatIfMarker");
  const drawn = [];
  const noop = () => {};
  const ctx = { save: noop, restore: noop, beginPath: noop, moveTo: noop, lineTo: noop, stroke: noop, setLineDash: noop, rect: noop, fill: noop };
  ctx.measureText = () => ({ width: 60 });
  ctx.fillText = (s) => drawn.push(s);
  plugin.afterDatasetsDraw({ ctx, chartArea: { left: 0, right: 600, top: 0, bottom: 300 }, scales: { x: { getPixelForValue: () => 100 } } });
  return drawn.join("");
}

// One keystroke applied the way a browser does before "input" fires: the selection is replaced, the caret moves,
// and the event carries its inputType. `sel` is [start, end]; without it the caret stays where it was.
function key(input, k, sel) {
  const v = input.value;
  const at = input.selectionStart == null ? v.length : input.selectionStart;
  let [s, e] = sel || [at, at];
  let inputType = "insertText";
  if (k === "Backspace") {
    if (s === e) s = Math.max(0, s - 1);
    inputType = "deleteContentBackward";
    k = "";
  } else if (k === "Delete") {
    if (s === e) e = Math.min(v.length, e + 1);
    inputType = "deleteContentForward";
    k = "";
  }
  input.value = v.slice(0, s) + k + v.slice(e);
  input.selectionStart = s + k.length;
  input.fire("input", { target: input, inputType });
}
const typeKeys = (input, text, sel) => [...text].forEach((ch, i) => key(input, ch, i === 0 ? sel : undefined));
const selectAll = (input) => [0, input.value.length];

// What is on screen right now: cards, takeaway, the dashed line, the marker and the chart's accessible name.
function view(t) {
  const ch = lastChart(t);
  const scen = ch && !ch.destroyed ? ch.config.data.datasets.find((d) => d.label === "With expense") : null;
  return {
    cards: t.els.whatIfStats.hidden ? [] : [...t.els.whatIfStats.innerHTML.matchAll(/reports-kpi__value">([^<]*)</g)].map((m) => m[1]),
    takeaway: t.els.whatIfTakeaway.hidden ? "" : t.els.whatIfTakeaway.innerHTML.replace(/<\/?strong>/g, "").replace(/&#39;/g, "'").replace(/&amp;/g, "&"),
    line: scen ? scen.data[0] : null,
    marker: scen ? markerText(t) : "",
    aria: t.els.whatIfChartCanvas.attrs["aria-label"],
    loading: !t.els.whatIfState.hidden && /Loading/.test(t.els.whatIfState.innerHTML),
  };
}

// Every part of the result matches an expense of `cents` paid today against a flat `balance`.
function expectScenario(t, cents, why, balance) {
  const left = (balance == null ? 1000 : balance) * 100 - cents;
  const v = view(t);
  assert.strictEqual(v.loading, false, `${why}: no loading state`);
  assert.strictEqual(v.cards[1], W.fmtCents(left), `${why}: lowest balance with expense`);
  assert.ok(v.takeaway.startsWith(`A ${W.fmtCents(cents)} expense on ${todayLabel} would leave ${W.fmtCents(left)} that day.`), `${why}: ${v.takeaway}`);
  assert.strictEqual(v.line, left / 100, `${why}: dashed line`);
  assert.strictEqual(v.marker, `${W.fmtCents(-cents)} · ${todayLabel}`, `${why}: marker`);
  assert.strictEqual(v.aria, `Chart comparing your current forecast with a ${W.fmtCents(cents)} expense on ${todayLabel}`, `${why}: chart label`);
}

// Only the current forecast: no cards, takeaway, dashed line or marker left over from an earlier amount.
function expectBaselineOnly(t, why) {
  const v = view(t);
  assert.deepStrictEqual(v.cards, [], `${why}: no cards`);
  assert.strictEqual(v.takeaway, "", `${why}: no takeaway`);
  assert.strictEqual(v.line, null, `${why}: no dashed line`);
  assert.strictEqual(v.marker, "", `${why}: no marker`);
  assert.strictEqual(v.aria, "Chart of your current forecast", why);
  assert.strictEqual(t.els.whatIfHorizonNote.hidden, true, why);
  assert.strictEqual(t.els.whatIfChartWrap.hidden, false, `${why}: the forecast stays drawn`);
}

async function loaded(opts) {
  const t = setup(opts);
  t.api.activateWhatIfReport();
  await flush();
  await flush();
  assert.strictEqual(t.api.baseline.status, "ready");
  t.env.document.activeElement = t.els.whatIfAmount;
  return t;
}

(async () => {
  // 1. Defaults, then activation loads the baseline once through the cached month requests.
  {
    const t = setup();
    t.api.wireWhatIfReport();
    assert.strictEqual(t.els.whatIfAmount.value, "");
    assert.strictEqual(t.els.whatIfDate.value, todayIso, "payment date defaults to today");
    assert.strictEqual(t.els.whatIfDate.min, todayIso, "past dates cannot be picked");
    assert.strictEqual(t.api.range, "90", "defaults to Next 90 days");
    assert.ok(t.els.whatIfHorizon.children[2].classes.has("is-active"));
    assert.strictEqual(t.calls.length, 0, "wiring alone makes no requests");

    t.api.activateWhatIfReport();
    await flush();
    assert.ok(t.calls.length >= 3 && t.calls.length <= 5, "90 days span 3-4 months; longer ranges are not loaded up front");
    t.calls.forEach((c) => assert.deepStrictEqual([c.fid, c.mode], [1, "both"]));
    assert.strictEqual(t.api.baseline.status, "ready");
    assert.ok(/^[A-Z][a-z]{2} \d+ – [A-Z][a-z]{2} \d+, \d{4}$|^[A-Z][a-z]{2} \d+ – [A-Z][a-z]{2} \d+$/.test(t.els.whatIfRangeText.textContent), t.els.whatIfRangeText.textContent);
    assert.ok(!/Next 90 days/.test(t.els.whatIfRangeText.textContent), "the range is shown once, without repeating the preset name");
    // Before an expense: the current forecast alone, with no hypothetical line, numbers or takeaway.
    const forecastOnly = (t, why) => {
      const ch = lastChart(t);
      assert.ok(ch && !ch.destroyed, `${why}: the current forecast is drawn`);
      assert.deepStrictEqual(ch.config.data.datasets.map((d) => d.label), ["Current forecast", "Preferred buffer"], `${why}: no hypothetical line`);
      assert.strictEqual(t.els.whatIfChartWrap.hidden, false, why);
      assert.strictEqual(t.els.whatIfStats.hidden, true, `${why}: no comparison cards`);
      assert.strictEqual(t.els.whatIfTakeaway.hidden, true, `${why}: no takeaway`);
      assert.strictEqual(t.els.whatIfHorizonNote.hidden, true, why);
      assert.strictEqual(t.els.whatIfState.hidden, true, `${why}: no placeholder box`);
      assert.ok(!/With expense/.test(t.els.whatIfLegend.innerHTML) && /Current forecast/.test(t.els.whatIfLegend.innerHTML), `${why}: legend matches`);
      assert.strictEqual(t.els.whatIfChartCanvas.attrs["aria-label"], "Chart of your current forecast", why);
      return ch;
    };
    const initial = forecastOnly(t, "initial");
    assert.deepStrictEqual(initial.config.data.datasets[0].data.slice(0, 2), [1000, 1000], "the authoritative balances");
    assert.strictEqual(initial.config.data.labels.length, 90, "the default Next 90 days");
    assert.strictEqual(t.els.whatIfHint.hidden, true, "no yellow instruction banner");
    assert.ok(!/Enter an amount to see how it would change your balance/.test(t.els.whatIfHint.innerHTML + t.els.whatIfState.innerHTML));
    let c;

    // 2. Typing updates the scenario immediately, with no further requests.
    const before = t.calls.length;
    typeInto(t.els.whatIfAmount, "200");
    c = lastChart(t);
    assert.deepStrictEqual(c.config.data.datasets.map((d) => d.label), ["Current forecast", "With expense", "Preferred buffer"]);
    assert.strictEqual(t.els.whatIfState.hidden, true, "the invitation goes away once the scenario is valid");
    assert.strictEqual(t.els.whatIfChartCanvas.attrs["aria-label"], `Chart comparing your current forecast with a $200.00 expense on ${todayLabel}`);
    assert.ok(/With expense/.test(t.els.whatIfLegend.innerHTML), "legend adds the hypothetical line");
    const cur = c.config.data.datasets[0];
    assert.strictEqual(cur.borderColor, "rgba(11, 61, 46, 0.94)", "current forecast is solid green");
    assert.ok(!cur.borderDash && !cur.segment, "one colour throughout, never red below $0");
    const scen = c.config.data.datasets[1];
    assert.ok(scen.borderDash && scen.borderDash.length, "what-if forecast is dashed");
    assert.strictEqual(scen.borderColor, "#2F6FB0", "blue, clearly distinct from the green current line");
    assert.notStrictEqual(scen.borderColor, c.config.data.datasets[0].borderColor, "and contrasts with the current line");
    assert.deepStrictEqual(c.config.data.datasets[0].data.slice(0, 2), [1000, 1000]);
    assert.strictEqual(c.config.data.datasets[1].data[0], 800, "payment today lowers the balance from today");
    assert.ok(c.config.plugins.some((p) => p.id === "bwWhatIfMarker"), "expense date is marked on the chart");
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    const statsHtml = t.els.whatIfStats.innerHTML;
    assert.ok(/Current lowest balance/.test(statsHtml) && /Lowest balance with expense/.test(statsHtml), statsHtml);
    assert.ok(/Above preferred buffer/.test(statsHtml) && /Preferred buffer \$500\.00/.test(statsHtml), statsHtml);
    assert.strictEqual((statsHtml.match(/reports-kpi--calm/g) || []).length, 3, "both lowest balances and the headroom share the healthy colour");
    assert.strictEqual((statsHtml.match(/class="reports-kpi /g) || []).length, 3, "three compact cards");
    assert.ok(/\$300\.00/.test(statsHtml), statsHtml);
    assert.strictEqual(t.els.whatIfTakeaway.hidden, false);
    assert.strictEqual(view(t).takeaway, `A $200.00 expense on ${todayLabel} would leave $800.00 that day. Your balance would stay above your preferred buffer.`);
    assert.strictEqual(t.els.whatIfTakeaway.innerHTML, `A <strong>$200.00</strong> expense on ${todayLabel} would leave <strong>$800.00</strong> that day. Your balance would stay above your preferred buffer.`, "only the amounts are emphasised");
    assert.ok(/<span class="reports-whatif__label-full">Current lowest balance<\/span><span class="reports-whatif__label-short" aria-hidden="true">Current low<\/span>/.test(statsHtml), "phones get a short label; the full one stays for screen readers");
    assert.ok(/aria-hidden="true">Low with expense</.test(statsHtml) && /aria-hidden="true">Above buffer</.test(statsHtml), statsHtml);
    // Desktop keeps the padded axis; phones start at $0 when every balance is positive.
    assert.strictEqual(c.config.options.scales.y.min, undefined, "desktop axis unchanged");
    assert.ok(c.config.options.scales.y.suggestedMin < 0, "desktop axis keeps its padding below $0");
    t.env.window.matchMedia = () => ({ matches: true });
    typeInto(t.els.whatIfAmount, "201");
    c = lastChart(t);
    assert.strictEqual(c.config.options.scales.y.min, 0, "phone axis starts at $0 when nothing goes negative");
    assert.strictEqual(c.config.options.scales.y.suggestedMin, undefined);
    typeInto(t.els.whatIfAmount, "1500");
    c = lastChart(t);
    assert.strictEqual(c.config.options.scales.y.min, undefined, "a negative balance keeps the padded axis on phones");
    assert.ok(c.config.options.scales.y.suggestedMin < Math.min(...c.config.data.datasets[1].data));
    delete t.env.window.matchMedia;
    typeInto(t.els.whatIfAmount, "200");
    c = lastChart(t);
    assert.ok(t.els.whatIfTakeaway.className.includes("--good"));
    assert.strictEqual(t.els.whatIfHorizonNote.hidden, false);
    assert.ok(/^Based on your forecast through /.test(t.els.whatIfHorizonNote.textContent), "the evaluated horizon is stated");
    assert.strictEqual(markerText(t), `\u2212$200.00 · ${todayLabel}`, "the marker names the amount and the date");
    assert.ok(t.charts.slice(0, -1).every((x) => x.destroyed), "previous chart instances are destroyed");

    typeInto(t.els.whatIfAmount, "900");
    assert.ok(t.els.whatIfTakeaway.className.includes("--warn"));
    assert.strictEqual(view(t).takeaway, `A $900.00 expense on ${todayLabel} would leave $100.00 that day. This would take your balance below your preferred buffer.`);
    assert.ok(/>Shortfall vs\. preferred buffer</.test(t.els.whatIfStats.innerHTML) && />\$400\.00</.test(t.els.whatIfStats.innerHTML), "shortfall against the buffer");
    assert.ok(/reports-kpi--calm[\s\S]*Current lowest[\s\S]*reports-kpi--warn[\s\S]*Lowest balance with expense/.test(t.els.whatIfStats.innerHTML), "each lowest balance is coloured by its own status");
    typeInto(t.els.whatIfAmount, "500");
    assert.ok(/>Shortfall vs\. preferred buffer</.test(t.els.whatIfStats.innerHTML) && />\$0\.00</.test(t.els.whatIfStats.innerHTML) && /Exactly at your \$500\.00 buffer/.test(t.els.whatIfStats.innerHTML), "exactly at the buffer");
    assert.strictEqual(view(t).takeaway, `A $500.00 expense on ${todayLabel} would leave $500.00 that day. This would bring your balance down to exactly your preferred buffer.`);
    typeInto(t.els.whatIfAmount, "1500");
    assert.ok(t.els.whatIfTakeaway.className.includes("--bad"));
    assert.strictEqual(view(t).takeaway, `A $1,500.00 expense on ${todayLabel} would leave \u2212$500.00 that day. This would make your balance negative.`);
    assert.ok(/reports-kpi--risk[\s\S]*Lowest balance with expense/.test(t.els.whatIfStats.innerHTML));

    // Commas appear while typing, decimals stay as typed, and the amount evaluated is unchanged.
    typeInto(t.els.whatIfAmount, "1250.5");
    assert.strictEqual(t.els.whatIfAmount.value, "1,250.5", "grouped while typing, decimals untouched");
    const midTyping = t.els.whatIfStats.innerHTML;
    t.els.whatIfAmount.fire("blur");
    assert.strictEqual(t.els.whatIfAmount.value, "1,250.50", "cents completed once entered");
    typeInto(t.els.whatIfAmount, t.els.whatIfAmount.value);
    assert.strictEqual(t.els.whatIfStats.innerHTML, midTyping, "the formatted amount evaluates identically");
    t.els.whatIfAmount.fire("blur");
    assert.strictEqual(t.els.whatIfAmount.value, "1,250.50", "formatting again changes nothing");
    typeInto(t.els.whatIfAmount, "12x");
    t.els.whatIfAmount.fire("blur");
    assert.strictEqual(t.els.whatIfAmount.value, "12x", "invalid input is left for the customer to fix");

    // 3. Ranges. Choosing a shorter range that excludes the date offers the shortest one that includes it;
    // within the loaded 90 days, range and input changes never refetch.
    typeInto(t.els.whatIfAmount, "100");
    const day45 = W.addDays(todayIso, 45);
    t.els.whatIfDate.value = day45;
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "90", "a date inside the range keeps it");
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    t.els.whatIfHorizon.fire("click", { target: { closest: () => t.els.whatIfHorizon.children[0] } });
    assert.strictEqual(t.api.range, "30");
    assert.ok(t.els.whatIfHorizon.children[0].classes.has("is-active") && !t.els.whatIfHorizon.children[2].classes.has("is-active"));
    assert.strictEqual(t.els.whatIfStats.hidden, true, "no results for a date outside the range");
    assert.strictEqual(t.els.whatIfHorizonNote.hidden, true);
    assert.ok(/after this range, which ends/.test(t.els.whatIfHint.innerHTML), t.els.whatIfHint.innerHTML);
    const ext = /data-whatif-extend="([^"]+)">([^<]+)</.exec(t.els.whatIfHint.innerHTML);
    assert.ok(ext && ext[1] === "60" && ext[2] === "Show next 60 days", "offers the smallest range that includes the date");
    forecastOnly(t, "date outside the range");
    assert.strictEqual(lastChart(t).config.data.labels.length, 30, "the selected 30 days");
    t.els.reportWhatIf.fire("click", { target: { closest: (s) => (s === "[data-whatif-extend]" ? { getAttribute: () => "60" } : null) } });
    assert.strictEqual(t.api.range, "60");
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    assert.strictEqual(lastChart(t).config.data.labels.length, 60);
    assert.strictEqual(t.calls.length, before, "input and range changes inside the loaded 90 days never refetch");

    // A later payment date extends automatically to the shortest range that includes it.
    t.els.whatIfDate.value = W.addDays(todayIso, 75);
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "90", "day 76 needs Next 90 days");
    assert.ok(t.els.whatIfHorizon.children[2].classes.has("is-active"));
    assert.strictEqual(lastChart(t).config.data.labels.length, 90);
    assert.strictEqual(t.calls.length, before, "still inside the loaded window");

    // Past 90 days: Next 6 months loads, showing "loading" rather than a partial result, then the full range.
    const day120 = W.addDays(todayIso, 120);
    t.els.whatIfDate.value = day120;
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "6m");
    assert.strictEqual(t.els.whatIfStats.hidden, true, "nothing is shown while the longer range loads");
    assert.ok(/Loading your forecast/.test(t.els.whatIfState.innerHTML));
    await flush();
    await flush();
    const six = W.rangeFor(todayIso, "2020-01-01", "6m");
    assert.strictEqual(t.api.baseline.throughIso, six.endIso);
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    assert.strictEqual(lastChart(t).config.data.labels.length, six.days, "the whole 6 months, never truncated");
    assert.strictEqual(lastChart(t).config.data.labels[six.days - 1], six.endIso);
    assert.ok(new RegExp(`through ${W.fmtDate(six.endIso, Number(todayIso.slice(0, 4))).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\.`).test(t.els.whatIfHorizonNote.textContent), t.els.whatIfHorizonNote.textContent);
    const sixMonths = new Set(t.calls.slice(before).map((c) => c.ym));
    assert.ok(sixMonths.size >= 6 && sixMonths.size <= 8, `6 months span 6-7 months, got ${sixMonths.size}`);
    const afterSix = t.calls.length;

    // Beyond 12 months: an explanation that names the limit, and no results.
    const tooFar = W.addDays(todayIso, 400);
    t.els.whatIfDate.value = tooFar;
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "6m", "no range covers it, so the range stays");
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.ok(/beyond the 12 months this report evaluates/.test(t.els.whatIfHint.innerHTML), t.els.whatIfHint.innerHTML);
    assert.strictEqual(t.calls.length, afterSix, "nothing is loaded for a date that can't be evaluated");

    // Inside 12 months: Next 12 months loads in full.
    t.els.whatIfDate.value = W.addDays(todayIso, 300);
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "12m");
    await flush();
    await flush();
    const twelve = W.rangeFor(todayIso, "2020-01-01", "12m");
    assert.strictEqual(lastChart(t).config.data.labels.length, twelve.days);
    assert.strictEqual(t.els.whatIfHint.hidden, true);
    const allMonths = new Set(t.calls.map((c) => c.ym));
    assert.ok(allMonths.size >= 12 && allMonths.size <= 13, `12 months span 12-13 months, got ${allMonths.size}`);

    // Going back to a shorter range uses what is already loaded.
    const afterTwelve = t.calls.length;
    t.els.whatIfDate.value = day45;
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.api.range, "12m", "an earlier date never shrinks the range on its own");
    t.els.whatIfHorizon.fire("click", { target: { closest: () => t.els.whatIfHorizon.children[1] } });
    assert.strictEqual(t.api.range, "60");
    assert.strictEqual(lastChart(t).config.data.labels.length, 60);
    assert.strictEqual(t.calls.length, afterTwelve, "shorter ranges are slices of the loaded baseline");

    // 4. Reset restores every default.
    t.els.whatIfReset.fire("click", { target: t.els.whatIfReset });
    assert.strictEqual(t.els.whatIfAmount.value, "");
    assert.strictEqual(t.els.whatIfDate.value, todayIso);
    assert.strictEqual(t.api.range, "90");
    assert.ok(t.els.whatIfHorizon.children[2].classes.has("is-active") && !t.els.whatIfHorizon.children[4].classes.has("is-active"));
    assert.strictEqual(t.els.whatIfHorizonNote.hidden, true);
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.strictEqual(t.els.whatIfTakeaway.hidden, true);
    forecastOnly(t, "after Reset");
    assert.strictEqual(lastChart(t).config.data.labels.length, 90, "back to Next 90 days");
    assert.deepStrictEqual(lastChart(t).config.data.datasets[0].data, initial.config.data.datasets[0].data, "the original forecast, unchanged");
  }

  // 4b. An existing scenario can be edited again and again without Reset, Enter, leaving the field or any button:
  // every keystroke recalculates the cards, takeaway, dashed line and marker from the cached baseline.
  {
    const t = await loaded();
    const amt = t.els.whatIfAmount;
    const requests = t.calls.length;

    // Repeated changes, increasing and decreasing.
    typeKeys(amt, "200");
    expectScenario(t, 20000, "first amount");
    const steps = [["350", 35000], ["1000", 100000], ["250", 25000], ["5000", 500000], ["50", 5000], ["1250.75", 125075]];
    for (const [typed, cents] of steps) {
      typeKeys(amt, typed, selectAll(amt));
      expectScenario(t, cents, `changed to ${typed}`);
    }
    assert.strictEqual(amt.value, "1,250.75", "grouped as typed");

    // Selecting the whole amount and replacing it, one keystroke at a time.
    key(amt, "8", selectAll(amt));
    assert.strictEqual(amt.value, "8");
    expectScenario(t, 800, "whole amount replaced by one digit");
    key(amt, "0");
    expectScenario(t, 8000, "second digit");
    key(amt, "0");
    key(amt, "0");
    assert.strictEqual(amt.value, "8,000");
    expectScenario(t, 800000, "fourth digit adds the comma");

    // Editing individual digits of a comma-formatted amount.
    typeKeys(amt, "12500", selectAll(amt));
    assert.strictEqual(amt.value, "12,500");
    key(amt, "Backspace", [2, 2]);
    assert.deepStrictEqual([amt.value, amt.selectionStart], ["1,500", 1], "deleting the 2 regroups and keeps the caret by the 1");
    expectScenario(t, 150000, "middle digit removed");
    key(amt, "Backspace", [2, 2]);
    assert.deepStrictEqual([amt.value, amt.selectionStart], ["500", 0], "Backspace just after a comma removes the digit before it");
    expectScenario(t, 50000, "digit before the comma removed");
    typeKeys(amt, "12500", selectAll(amt));
    key(amt, "Delete", [2, 2]);
    assert.strictEqual(amt.value, "1,200", "Delete just before a comma removes the digit after it");
    expectScenario(t, 120000, "forward delete");
    key(amt, "9", [2, 3]);
    assert.strictEqual(amt.value, "1,900", "one selected digit replaced");
    expectScenario(t, 190000, "replaced digit");
    key(amt, "7", [1, 1]);
    assert.deepStrictEqual([amt.value, amt.selectionStart], ["17,900", 2], "inserted digit regroups; the caret follows it");
    expectScenario(t, 1790000, "inserted digit");
    key(amt, "Backspace", [amt.value.length, amt.value.length]);
    expectScenario(t, 179000, "last digit removed");

    // Clearing restores the forecast alone immediately; entering again brings the scenario straight back.
    key(amt, "Backspace", selectAll(amt));
    assert.strictEqual(amt.value, "");
    expectBaselineOnly(t, "cleared");
    assert.strictEqual(t.els.whatIfHint.hidden, true, "no instruction banner after clearing");
    key(amt, "4");
    expectScenario(t, 400, "re-entered first digit");
    key(amt, "0");
    key(amt, "0");
    expectScenario(t, 40000, "re-entered");

    // Invalid or incomplete amounts never leave the previous result on screen.
    for (const bad of ["12x", ".", "0", "0.00", "1.2.3", "-50"]) {
      typeKeys(amt, "300", selectAll(amt));
      expectScenario(t, 30000, `before ${bad}`);
      amt.value = bad;
      amt.selectionStart = bad.length;
      amt.fire("input", { target: amt, inputType: "insertFromPaste" });
      expectBaselineOnly(t, `invalid ${bad}`);
    }
    typeKeys(amt, "300", selectAll(amt));
    expectScenario(t, 30000, "valid again");

    // Rapid successive input: each keystroke is evaluated in order and the last one wins, with no extra requests.
    key(amt, "Backspace", selectAll(amt));
    let expected = "";
    for (const ch of "987654.32") {
      key(amt, ch);
      expected += ch;
      const cents = W.parseAmount(expected).cents;
      expectScenario(t, cents, `rapid ${expected}`);
    }
    assert.strictEqual(amt.value, "987,654.32");
    for (let i = 0; i < 40; i++) typeKeys(amt, String(100 + i * 7), selectAll(amt));
    expectScenario(t, (100 + 39 * 7) * 100, "after 40 rapid replacements");
    assert.strictEqual(t.calls.length, requests, "amount changes never request the forecast again");
  }

  // 4c. After the out-of-range recovery link, the amount keeps driving the scenario.
  {
    const t = await loaded();
    const amt = t.els.whatIfAmount;
    const requests = t.calls.length;
    typeKeys(amt, "100");
    t.els.whatIfHorizon.fire("click", { target: { closest: () => t.els.whatIfHorizon.children[0] } });
    t.els.whatIfDate.value = W.addDays(todayIso, 45);
    t.els.whatIfDate.fire("input");
    assert.strictEqual(t.api.range, "60", "a later date moves to the shortest range that includes it");
    t.els.whatIfHorizon.fire("click", { target: { closest: () => t.els.whatIfHorizon.children[0] } });
    assert.ok(/data-whatif-extend="60"/.test(t.els.whatIfHint.innerHTML), "the recovery link is offered");
    expectBaselineOnly(t, "date outside the range");
    typeKeys(amt, "999", selectAll(amt));
    expectBaselineOnly(t, "amount changes while out of range still show no stale result");
    t.els.reportWhatIf.fire("click", { target: { closest: (s) => (s === "[data-whatif-extend]" ? { getAttribute: () => "60" } : null) } });
    assert.strictEqual(t.api.range, "60");
    const day45 = W.fmtDate(W.addDays(todayIso, 45), Number(todayIso.slice(0, 4)));
    const afterLink = (cents) => {
      const v = view(t);
      assert.ok(v.takeaway.startsWith(`A ${W.fmtCents(cents)} expense on ${day45} would leave ${W.fmtCents(100000 - cents)} that day.`), v.takeaway);
      assert.strictEqual(v.cards[1], W.fmtCents(100000 - cents));
      assert.strictEqual(v.marker, `${W.fmtCents(-cents)} · ${day45}`);
    };
    afterLink(99900);
    for (const [typed, cents] of [["250", 25000], ["1,500", 150000], ["75", 7500]]) {
      typeKeys(amt, typed, selectAll(amt));
      afterLink(cents);
    }
    key(amt, "Backspace", selectAll(amt));
    expectBaselineOnly(t, "cleared after the link");
    typeKeys(amt, "60");
    afterLink(6000);
    assert.strictEqual(t.calls.length, requests, "all inside the loaded 90 days");
  }

  // 4d. Mobile keyboards: events without an inputType, replacement text from suggestions, word deletion, a pasted
  // amount with symbols, no caret position, and edits while the field isn't focused all recalculate the same way.
  {
    const t = await loaded();
    const amt = t.els.whatIfAmount;
    const requests = t.calls.length;
    const fire = (value, inputType, caret) => {
      amt.value = value;
      amt.selectionStart = caret === undefined ? value.length : caret;
      amt.fire("input", inputType ? { target: amt, inputType } : { target: amt });
    };
    fire("2500", null);
    assert.strictEqual(amt.value, "2,500", "formatted without an inputType");
    expectScenario(t, 250000, "no inputType");
    fire("1200", "insertReplacementText");
    expectScenario(t, 120000, "suggestion replaces the value");
    fire("", "deleteWordBackward", 0);
    expectBaselineOnly(t, "long-press delete clears it");
    fire("$ 1 250", "insertFromPaste");
    assert.strictEqual(amt.value, "1,250");
    expectScenario(t, 125000, "pasted with symbols");
    fire("640", "insertText", null);
    expectScenario(t, 64000, "no caret position reported");
    t.env.document.activeElement = null;
    fire("3200", "insertReplacementText", 1);
    assert.strictEqual(amt.value, "3,200");
    assert.strictEqual(amt.selectionStart, 1, "the caret is only moved while focused");
    expectScenario(t, 320000, "updated while not focused");
    t.env.document.activeElement = amt;
    amt.fire("blur");
    assert.strictEqual(amt.value, "3,200");
    key(amt, "Backspace", [amt.value.length, amt.value.length]);
    expectScenario(t, 32000, "editing again after the keyboard closed");
    assert.strictEqual(t.calls.length, requests);
  }

  // 4e. A background reload of the same forecast (other reports trigger these) keeps the results on screen and
  // evaluating while it runs, then recalculates the current amount with the new data. An older response never
  // replaces a newer one, and a different family or mode still waits for its own forecast.
  {
    const t = await loaded();
    const amt = t.els.whatIfAmount;
    typeKeys(amt, "200");
    expectScenario(t, 20000, "before the reload");
    t.env.hold = true;
    t.env.balance = 1500;
    const older = t.api.refreshWhatIfReport();
    await flush();
    const olderCalls = t.pending.splice(0);
    expectScenario(t, 20000, "reload in flight: results stay");
    typeKeys(amt, "300", selectAll(amt));
    expectScenario(t, 30000, "still recalculating during the reload");
    t.env.balance = 2000;
    const newer = t.api.refreshWhatIfReport();
    await flush();
    const newerCalls = t.pending.splice(0);
    typeKeys(amt, "450", selectAll(amt));
    expectScenario(t, 45000, "two reloads in flight");
    newerCalls.forEach((p) => p.run());
    await newer;
    expectScenario(t, 45000, "newer data applied to the current amount", 2000);
    olderCalls.forEach((p) => p.run());
    await older;
    expectScenario(t, 45000, "the older response is ignored", 2000);
    typeKeys(amt, "700", selectAll(amt));
    expectScenario(t, 70000, "edits after the reload", 2000);
    // A reload for another mode cannot reuse this forecast.
    t.env.calendarMode.value = "projected";
    const other = t.api.refreshWhatIfReport();
    await flush();
    assert.strictEqual(view(t).loading, true, "another mode waits for its own forecast");
    assert.deepStrictEqual(view(t).cards, []);
    t.pending.splice(0).forEach((p) => p.run());
    await other;
    expectScenario(t, 70000, "the new mode's forecast", 2000);
  }

  // 5. A newer scenario load always wins over an older, slower one.
  {
    const t = setup();
    t.api.wireWhatIfReport();
    t.env.hold = true;
    t.env.balance = 1000;
    const slow = t.api.refreshWhatIfReport();
    await flush();
    const slowCalls = t.pending.splice(0);
    t.env.balance = 2000;
    const fast = t.api.refreshWhatIfReport();
    await flush();
    const fastCalls = t.pending.splice(0);
    fastCalls.forEach((p) => p.run());
    await fast;
    assert.strictEqual(t.api.baseline.status, "ready");
    assert.strictEqual(t.api.baseline.rows[0].end, "2000.00");
    slowCalls.forEach((p) => p.run());
    await slow;
    assert.strictEqual(t.api.baseline.rows[0].end, "2000.00", "the older response did not overwrite the newer one");
    typeInto(t.els.whatIfAmount, "100");
    assert.strictEqual(lastChart(t).config.data.datasets[0].data[0], 2000);
  }

  // 6. A failed load shows an honest unavailable state, never an approximation. A family switch discards old data.
  {
    const t = setup();
    t.api.wireWhatIfReport();
    t.env.mode = "fail";
    typeInto(t.els.whatIfAmount, "100");
    await t.api.refreshWhatIfReport();
    assert.strictEqual(t.api.baseline.status, "unavailable");
    assert.ok(/Forecast unavailable/.test(t.els.whatIfState.innerHTML) && /data-whatif-retry/.test(t.els.whatIfState.innerHTML));
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.strictEqual(t.els.whatIfTakeaway.hidden, true);
    assert.strictEqual(t.els.whatIfChartWrap.hidden, true, "no chart is drawn from missing data");

    t.env.mode = "ok";
    await t.api.refreshWhatIfReport();
    assert.strictEqual(t.api.baseline.status, "ready");
    t.env.state.activeFamilyId = 2; // another family: the loaded baseline no longer applies
    t.api.renderWhatIfReport();
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.ok(/Loading your forecast/.test(t.els.whatIfState.innerHTML));
  }

  // 7. New customers: no forecast yet.
  {
    const t = setup();
    t.api.wireWhatIfReport();
    t.env.mode = "ok";
    const orig = t.api.refreshWhatIfReport;
    await orig();
    // Rows exist with balances in this fake, so emulate an account without balances by blanking the baseline.
    t.api.baseline.rows.forEach((r) => (r.end = null));
    t.api.renderWhatIfReport();
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.ok(/No forecast yet/.test(t.els.whatIfState.innerHTML), t.els.whatIfState.innerHTML);
  }

  // 8. Nothing is drawn or requested while the report is not on screen.
  {
    const t = setup({ hidden: true });
    t.api.wireWhatIfReport();
    typeInto(t.els.whatIfAmount, "100");
    assert.strictEqual(t.charts.length, 0, "no chart while the card is hidden");
    assert.strictEqual(t.calls.length, 0, "no requests while the card is hidden");
    const t2 = setup({ reportsHidden: true });
    assert.strictEqual(t2.api.isWhatIfVisible(), false);
  }

  // 8b. Subscription access uses the app's own entitlement rule: the tool for active subscriptions, trials and
  // complimentary access; a locked invitation for expired trials and inactive subscriptions, with no forecast loaded.
  {
    const open = [
      ["active subscription", { entitled: true, phase: "active", status: "active" }],
      ["active free trial", { entitled: true, phase: "trial", status: "trialing" }],
      ["complimentary access", { entitled: false, phase: "complimentary", complimentary_access_active: true }],
      ["billing status unavailable", null],
    ];
    for (const [name, billing] of open) {
      const t = setup({ billing });
      t.api.activateWhatIfReport();
      await flush();
      await flush();
      assert.strictEqual(t.els.whatIfLocked.hidden, true, `${name}: not locked`);
      assert.strictEqual(t.els.whatIfPanel.hidden, false, `${name}: inputs shown`);
      assert.strictEqual(t.els.whatIfResults.hidden, false, `${name}: results shown`);
      assert.strictEqual(t.api.baseline.status, "ready", `${name}: forecast loaded`);
      typeInto(t.els.whatIfAmount, "100");
      assert.strictEqual(t.els.whatIfStats.hidden, false, `${name}: scenario evaluates`);
    }
    const locked = [
      ["expired trial", { entitled: false, phase: "expired", status: "" }],
      ["inactive subscription", { entitled: false, phase: "canceled", status: "canceled", stripe_subscription_id: "sub_1" }],
      ["expired phase without an entitled flag", { phase: "expired" }],
    ];
    for (const [name, billing] of locked) {
      const t = setup({ billing });
      t.api.activateWhatIfReport();
      await flush();
      await flush();
      assert.strictEqual(t.els.whatIfLocked.hidden, false, `${name}: locked state shown`);
      assert.strictEqual(t.els.whatIfPanel.hidden, true, `${name}: no inputs`);
      assert.strictEqual(t.els.whatIfResults.hidden, true, `${name}: no results`);
      assert.strictEqual(t.els.whatIfChoosePlan.getAttribute("href"), "/checkout/?family_id=1", `${name}: the existing subscription flow`);
      assert.strictEqual(t.calls.length, 0, `${name}: no forecast requests`);
      assert.strictEqual(t.charts.length, 0, `${name}: nothing drawn`);
      typeInto(t.els.whatIfAmount, "100");
      assert.strictEqual(t.els.whatIfStats.hidden, true, `${name}: typing reveals nothing`);
      assert.strictEqual(t.els.whatIfLocked.hidden, false);
    }
    // Reactivating (a new status on the next load) restores the tool.
    const t = setup({ billing: { entitled: false, phase: "expired" } });
    t.api.activateWhatIfReport();
    await flush();
    assert.strictEqual(t.els.whatIfLocked.hidden, false);
    t.env.billing = { entitled: true, phase: "active" };
    await t.api.refreshWhatIfReport();
    assert.strictEqual(t.els.whatIfLocked.hidden, true);
    assert.strictEqual(t.els.whatIfPanel.hidden, false);
    assert.strictEqual(t.api.baseline.status, "ready");
    // Access is per family: another family is re-checked rather than inheriting the lock.
    const f = setup({ billing: { entitled: false, phase: "expired" } });
    f.api.activateWhatIfReport();
    await flush();
    f.env.state.activeFamilyId = 2;
    f.api.renderWhatIfReport();
    assert.strictEqual(f.els.whatIfLocked.hidden, true, "a different family is not shown the first family's lock");
    assert.ok(/Loading your forecast/.test(f.els.whatIfState.innerHTML));
  }

  // 9. Source checks: loading is tied to visibility, and nothing here can write financial data.
  {
    assert.ok(/if \(isWhatIfVisible\(\)\) void refreshWhatIfReport\(\);/.test(sliceFn("renderReportsOperationalPanels")), "reloads only while visible");
    assert.ok(/reportId === "reportWhatIf"[\s\S]*activateWhatIfReport\(\)/.test(sliceFn("reflowReportChartFor")), "loads on activation");
    const start = app.indexOf("function whatIfEls()");
    const end = app.indexOf("function projectionChartUnavailableCopy()");
    const block = app.slice(start, end).replace(/\/\/.*$/gm, "");
    assert.ok(!/\bapi\(|fetch\(|XMLHttpRequest|localStorage|sessionStorage|indexedDB|\.method\s*=|"(POST|PUT|PATCH|DELETE)"/.test(block), "the What If block has no write path");
    assert.ok(/requestCalendarMonthDaily\(/.test(block), "reads the shared cached month requests");
    assert.ok(!/state\.[A-Za-z]+\s*=[^=]|state\.[A-Za-z.]+\.(push|splice|set|delete)\(/.test(block), "app state is not modified");
    assert.ok(!/loadReportsAuthoritativeBalanceSeries|refreshProjectionChart|calendarMonthDailyCache/.test(block), "does not touch the Balance Trendline or the cache");
  }

  // 10. Markup and wording on every page that carries Reports, and the module loads before app.js.
  const reportPages = ["reports", "calendar", "settings", "transactions"];
  if (fs.existsSync(path.join(__dirname, "reimbursements/index.html"))) reportPages.push("reimbursements");
  reportPages.forEach((page) => {
    const html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
    assert.ok(html.includes('id="reportWhatIf"'), `${page}: What If? card present`);
    assert.ok(html.includes('<h2 class="reports-card__title">What If?</h2>'), `${page}: title`);
    assert.ok(html.includes('<p class="reports-card__desc">See how an upcoming expense could affect your cash flow.</p>'), `${page}: description`);
    assert.ok(!html.includes("See the impact of a purchase"), `${page}: old description removed`);
    assert.ok(html.includes("Your actual forecast won't change."), `${page}: reassurance`);
    ["whatIfAmount", "whatIfDate", "whatIfReset", "whatIfHorizonNote", "whatIfPanel", "whatIfResults"].forEach((id) => assert.ok(html.includes(`id="${id}"`), `${page}: ${id}`));
    assert.ok(!/whatIfDesc|Description \(optional\)/.test(html), `${page}: no description field`);
    assert.ok(/<div id="whatIfLocked" class="reports-whatif__locked" hidden>/.test(html), `${page}: locked state, hidden by default`);
    assert.ok(html.includes(">Explore your options with BalanceWhiz</h3>"), `${page}: locked heading`);
    assert.ok(html.includes("Reactivate your subscription to explore potential expenses and see how they could affect your forecast."), `${page}: locked copy`);
    assert.ok(/<a id="whatIfChoosePlan" class="reports-whatif__locked-cta" href="\/checkout\/">Choose a plan<\/a>/.test(html), `${page}: Choose a plan`);
    assert.ok(html.includes('>What are you considering?</h3>') && html.includes('>Impact on your forecast</h3>'), `${page}: section headings`);
    for (const lbl of ["Expense amount", "Payment date"]) {
      assert.ok(new RegExp(`<label class="reports-whatif__label" for="whatIf[A-Za-z]+">${lbl.replace(/[()]/g, "\\$&")}</label>`).test(html), `${page}: persistent label ${lbl}`);
    }
    assert.ok(html.includes('class="reports-whatif__prefix"'), `${page}: dollar prefix`);
    assert.ok(/<button type="button" id="whatIfReset" class="reports-whatif__reset">Reset<\/button>/.test(html), `${page}: reset control`);
    const panelEnd = html.indexOf('class="reports-whatif__results"');
    assert.ok(html.indexOf('id="whatIfReset"') < panelEnd && html.indexOf('id="whatIfHorizon"') > panelEnd, `${page}: reset is in the input panel, ranges in the results`);
    assert.ok(!/Enter an amount to see how it would change your balance/.test(html), `${page}: no instruction banner`);
    assert.ok(html.indexOf('id="whatIfTakeaway"') < html.indexOf('id="whatIfChartWrap"'), `${page}: conclusion sits above the chart`);
    const ranges = [...html.matchAll(/data-whatif-range="([^"]+)"[^>]*>([^<]+)</g)].map((m) => [m[1], m[2]]);
    assert.deepStrictEqual(ranges, W.RANGES.map((r) => [r.id, r.label]), `${page}: the five ranges, in order`);
    assert.ok(/is-active" data-whatif-range="90" aria-pressed="true"[^>]*>Next 90 days/.test(html), `${page}: Next 90 days is the default`);
    const shorts = [...html.matchAll(/data-whatif-range="[^"]+" aria-pressed="(?:true|false)" aria-label="([^"]+)" data-short="([^"]+)">([^<]+)</g)].map((m) => [m[1], m[2], m[3]]);
    assert.deepStrictEqual(shorts, W.RANGES.map((r, i) => [r.label, ["30d", "60d", "90d", "6mo", "12mo"][i], r.label]), `${page}: short phone labels keep the full name as the accessible label`);
    assert.strictEqual((html.match(/reports-horizon__btn is-active" data-whatif-range/g) || []).length, 1, `${page}: one default`);
    assert.ok(!/data-whatif-range="custom"/.test(html), `${page}: no custom range`);
    assert.ok(html.indexOf("what-if-scenario.js") > 0 && html.indexOf("what-if-scenario.js") < html.indexOf("app.js?v="), `${page}: module loads before app.js`);
    assert.ok(html.indexOf('id="reportWhatIf"') > html.indexOf('id="chartPanel"') && html.indexOf('id="reportWhatIf"') < html.indexOf('id="reportCashTiming"'), `${page}: placed right after Balance Trendline`);
  });
  // Scope for the first version: one hypothetical expense only.
  const card = fs.readFileSync(path.join(__dirname, "reports", "index.html"), "utf8");
  const section = card.slice(card.indexOf('id="reportWhatIf"'), card.indexOf('id="reportCashTiming"'));
  assert.ok(!/income|recurring|save scenario|convert|add to forecast/i.test(section.replace(/Your actual forecast won't change\./, "")), "no income, recurring, saved or convert options");

  console.log("what-if-report.test.js ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
