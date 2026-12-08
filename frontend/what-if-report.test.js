// What If? report wiring in app.js, run against a small fake page: inputs update the scenario as they change,
// the baseline comes only from the cached calendar-month-daily requests, a newer load always wins,
// Reset restores the defaults, and nothing is ever written.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const W = require("./what-if-scenario.js");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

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
  };
  return e;
}

function setup(opts) {
  opts = opts || {};
  const ids = [
    "reportWhatIf",
    "whatIfAmount",
    "whatIfDate",
    "whatIfDesc",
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
  ];
  const els = {};
  ids.forEach((id) => (els[id] = el("div")));
  els.whatIfHorizon.children = [30, 60, 90].map((d) => {
    const b = el("button");
    b.setAttribute("data-whatif-days", d);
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
    document: { getElementById: (id) => els[id] || null },
    window: { BwWhatIf: W },
    state: { activeFamilyId: 1, accounts: [] },
    calendarMode: { value: "both" },
    reportsViewPanel: { hidden: opts.reportsHidden === true },
    Chart: FakeChart,
    threshold: opts.threshold === undefined ? 500 : opts.threshold,
    balance: opts.balance == null ? 1000 : opts.balance,
    mode: "ok",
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
    "setWhatIfDays",
    "resetWhatIfInputs",
    "wireWhatIfReport",
    "activateWhatIfReport",
    "refreshWhatIfReport",
    "destroyWhatIfChart",
    "whatIfKpi",
    "whatIfResultCards",
    "renderWhatIfReport",
    "drawWhatIfChart",
  ]
    .map((n) => sliceFn(n, n === "refreshWhatIfReport" ? "async " : ""))
    .join("\n");
  const stateDecl =
    app.match(/let whatIfDays = 90;[\s\S]*?let whatIfBaseline = [^;]+;/)[0] +
    "\n" +
    app.match(/const WHAT_IF_UNAVAILABLE_HTML = [^\n]+/)[0] +
    "\n" +
    app.match(/const WHAT_IF_BLUE = [^\n]+/)[0];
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
    `${stateDecl}
     ${src}
     return {
       wireWhatIfReport, activateWhatIfReport, refreshWhatIfReport, renderWhatIfReport, setWhatIfDays, isWhatIfVisible,
       get baseline() { return whatIfBaseline; }, get days() { return whatIfDays; }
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
    (s) => s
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

(async () => {
  // 1. Defaults, then activation loads the baseline once through the cached month requests.
  {
    const t = setup();
    t.api.wireWhatIfReport();
    assert.strictEqual(t.els.whatIfAmount.value, "");
    assert.strictEqual(t.els.whatIfDate.value, todayIso, "payment date defaults to today");
    assert.strictEqual(t.els.whatIfDate.min, todayIso, "past dates cannot be picked");
    assert.strictEqual(t.api.days, 90, "defaults to Next 90 days");
    assert.ok(t.els.whatIfHorizon.children[2].classes.has("is-active"));
    assert.strictEqual(t.calls.length, 0, "wiring alone makes no requests");

    t.api.activateWhatIfReport();
    await flush();
    assert.ok(t.calls.length >= 3 && t.calls.length <= 5, "90 days span 3-4 months");
    t.calls.forEach((c) => assert.deepStrictEqual([c.fid, c.mode], [1, "both"]));
    assert.strictEqual(t.api.baseline.status, "ready");
    assert.ok(/^[A-Z][a-z]{2} \d+ – [A-Z][a-z]{2} \d+, \d{4}$|^[A-Z][a-z]{2} \d+ – [A-Z][a-z]{2} \d+$/.test(t.els.whatIfRangeText.textContent), t.els.whatIfRangeText.textContent);
    assert.ok(!/Next 90 days/.test(t.els.whatIfRangeText.textContent), "the range is shown once, without repeating the preset name");
    // Empty state: an invitation, with no hypothetical numbers, takeaway or chart.
    assert.strictEqual(t.els.whatIfStats.hidden, true, "no scenario until an amount is entered");
    assert.strictEqual(t.els.whatIfTakeaway.hidden, true);
    assert.strictEqual(t.els.whatIfChartWrap.hidden, true, "no chart before a valid scenario");
    assert.strictEqual(t.charts.length, 0, "nothing is drawn before a valid scenario");
    assert.strictEqual(t.els.whatIfState.hidden, false);
    assert.ok(/Enter an expense to see its impact/.test(t.els.whatIfState.innerHTML), t.els.whatIfState.innerHTML);
    assert.strictEqual(t.els.whatIfHint.hidden, true, "no yellow instruction banner");
    assert.ok(!/Enter an amount to see how it would change your balance/.test(t.els.whatIfHint.innerHTML + t.els.whatIfState.innerHTML));
    let c;

    // 2. Typing updates the scenario immediately, with no further requests.
    const before = t.calls.length;
    typeInto(t.els.whatIfAmount, "200");
    c = lastChart(t);
    assert.deepStrictEqual(c.config.data.datasets.map((d) => d.label), ["Current forecast", "With expense", "Preferred buffer"]);
    assert.strictEqual(t.els.whatIfState.hidden, true, "the invitation goes away once the scenario is valid");
    const scen = c.config.data.datasets[1];
    assert.ok(scen.borderDash && scen.borderDash.length, "what-if forecast is dashed");
    assert.strictEqual(scen.borderColor, "#2F6FB0", "blue, clearly distinct from the green current line");
    assert.notStrictEqual(scen.borderColor, c.config.data.datasets[0].borderColor, "and contrasts with the current line");
    assert.deepStrictEqual(c.config.data.datasets[0].data.slice(0, 2), [1000, 1000]);
    assert.strictEqual(c.config.data.datasets[1].data[0], 800, "payment today lowers the balance from today");
    assert.ok(c.config.plugins.some((p) => p.id === "bwWhatIfMarker"), "expense date is marked on the chart");
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    const statsHtml = t.els.whatIfStats.innerHTML;
    assert.ok(/Current lowest balance/.test(statsHtml) && /New lowest balance/.test(statsHtml), statsHtml);
    assert.ok(/Remaining headroom/.test(statsHtml) && /Preferred buffer \$500\.00/.test(statsHtml), statsHtml);
    assert.strictEqual((statsHtml.match(/class="reports-kpi /g) || []).length, 3, "three compact cards");
    assert.ok(/\$300\.00/.test(statsHtml), statsHtml);
    assert.strictEqual(t.els.whatIfTakeaway.hidden, false);
    assert.ok(/stays above your preferred buffer through/.test(t.els.whatIfTakeaway.textContent));
    assert.ok(t.els.whatIfTakeaway.className.includes("--good"));
    assert.ok(t.charts.slice(0, -1).every((x) => x.destroyed), "previous chart instances are destroyed");

    typeInto(t.els.whatIfAmount, "900");
    assert.ok(t.els.whatIfTakeaway.className.includes("--warn"));
    assert.ok(/below your preferred buffer/.test(t.els.whatIfTakeaway.textContent));
    typeInto(t.els.whatIfAmount, "1500");
    assert.ok(t.els.whatIfTakeaway.className.includes("--bad"));
    assert.ok(/negative/.test(t.els.whatIfTakeaway.textContent));

    // The description is optional and only labels the chart marker.
    typeInto(t.els.whatIfDesc, "New tires");
    assert.strictEqual(t.els.whatIfTakeaway.hidden, false);

    // 3. Horizon: a date after the range prompts to extend; extending includes it. No new requests.
    typeInto(t.els.whatIfAmount, "100");
    const day45 = W.addDays(todayIso, 45);
    t.els.whatIfDate.value = day45;
    t.els.whatIfDate.fire("change");
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    t.els.whatIfHorizon.fire("click", { target: { closest: () => t.els.whatIfHorizon.children[0] } });
    assert.strictEqual(t.api.days, 30);
    assert.ok(t.els.whatIfHorizon.children[0].classes.has("is-active") && !t.els.whatIfHorizon.children[2].classes.has("is-active"));
    assert.strictEqual(t.els.whatIfStats.hidden, true, "no results for a date outside the range");
    assert.ok(/after this range/.test(t.els.whatIfHint.innerHTML), t.els.whatIfHint.innerHTML);
    const ext = /data-whatif-extend="(\d+)"/.exec(t.els.whatIfHint.innerHTML);
    assert.ok(ext && ext[1] === "60", "offers the smallest range that includes the date");
    assert.strictEqual(t.els.whatIfChartWrap.hidden, true, "no chart for an invalid scenario");
    assert.ok(/Complete your scenario/.test(t.els.whatIfState.innerHTML));
    t.els.reportWhatIf.fire("click", { target: { closest: (s) => (s === "[data-whatif-extend]" ? { getAttribute: () => "60" } : null) } });
    assert.strictEqual(t.api.days, 60);
    assert.strictEqual(t.els.whatIfStats.hidden, false);
    assert.strictEqual(lastChart(t).config.data.labels.length, 60);
    assert.strictEqual(t.calls.length, before, "input and horizon changes never refetch");

    // 4. Reset restores every default.
    t.els.whatIfReset.fire("click", { target: t.els.whatIfReset });
    assert.strictEqual(t.els.whatIfAmount.value, "");
    assert.strictEqual(t.els.whatIfDesc.value, "");
    assert.strictEqual(t.els.whatIfDate.value, todayIso);
    assert.strictEqual(t.api.days, 90);
    assert.strictEqual(t.els.whatIfStats.hidden, true);
    assert.strictEqual(t.els.whatIfTakeaway.hidden, true);
    assert.strictEqual(t.els.whatIfChartWrap.hidden, true);
    assert.ok(/Enter an expense to see its impact/.test(t.els.whatIfState.innerHTML), "back to the invitation");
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
  ["reports", "calendar", "settings", "transactions"].forEach((page) => {
    const html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
    assert.ok(html.includes('id="reportWhatIf"'), `${page}: What If? card present`);
    assert.ok(html.includes('<h2 class="reports-card__title">What If?</h2>'), `${page}: title`);
    assert.ok(html.includes("See the impact of a purchase before you commit."), `${page}: description`);
    assert.ok(html.includes("Your actual forecast won't change."), `${page}: reassurance`);
    ["whatIfAmount", "whatIfDate", "whatIfDesc", "whatIfReset"].forEach((id) => assert.ok(html.includes(`id="${id}"`), `${page}: ${id}`));
    assert.ok(html.includes('>What are you considering?</h3>') && html.includes('>Impact on your forecast</h3>'), `${page}: section headings`);
    for (const lbl of ["Expense amount", "Payment date", "Description (optional)"]) {
      assert.ok(new RegExp(`<label class="reports-whatif__label" for="whatIf[A-Za-z]+">${lbl.replace(/[()]/g, "\\$&")}</label>`).test(html), `${page}: persistent label ${lbl}`);
    }
    assert.ok(html.includes('class="reports-whatif__prefix"'), `${page}: dollar prefix`);
    assert.ok(/<button type="button" id="whatIfReset" class="reports-whatif__reset">Reset<\/button>/.test(html), `${page}: reset control`);
    const panelEnd = html.indexOf('class="reports-whatif__results"');
    assert.ok(html.indexOf('id="whatIfReset"') < panelEnd && html.indexOf('id="whatIfHorizon"') > panelEnd, `${page}: reset is in the input panel, ranges in the results`);
    assert.ok(!/Enter an amount to see how it would change your balance/.test(html), `${page}: no instruction banner`);
    assert.ok(html.indexOf('id="whatIfTakeaway"') < html.indexOf('id="whatIfChartWrap"'), `${page}: conclusion sits above the chart`);
    assert.ok(/data-whatif-days="30"[^>]*>Next 30 days/.test(html) && /data-whatif-days="60"[^>]*>Next 60 days/.test(html), `${page}: 30/60 presets`);
    assert.ok(/is-active" data-whatif-days="90"[^>]*>Next 90 days/.test(html), `${page}: Next 90 days is the default`);
    assert.ok(!/data-whatif-days="custom"/.test(html), `${page}: no custom range`);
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
