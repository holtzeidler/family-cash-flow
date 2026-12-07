const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

const start = app.indexOf("function cffLoadingLabel");
const end = app.indexOf("(function bindCashFlowForecastChart");
assert.ok(start >= 0 && end > start, "found forecast chart status functions");
const chartSource = app.slice(start, end);

// Boot order: the status gate exists before any code can request a chart refresh.
assert.ok(
  app.indexOf('let authBootstrapStatus = "pending"') > 0 &&
    app.indexOf('let authBootstrapStatus = "pending"') < app.indexOf("function setActiveTopView"),
  "auth gate starts pending before the first view activation"
);
assert.ok(!chartSource.includes('setCffChartStatus("Sign in to see your forecast."'), "sign-in text only goes through the signed-out branch");
assert.ok(/authBootstrapStatus === "signed_out"[\s\S]{0,120}Sign in to see your forecast\./.test(chartSource), "sign-in text keyed on signed_out");
assert.ok(/authBootstrapStatus === "pending"[\s\S]{0,120}Loading forecast…/.test(chartSource), "pending shows Loading forecast…");

function fakeEl(id) {
  const attrs = {};
  const el = {
    id,
    hidden: id === "cffChartEmpty" || id === "cffChartLoading" || id === "cffChartErr",
    textContent: "",
    dataset: {},
    children: [],
    listeners: {},
    classList: {
      set: new Set(),
      toggle(name, on) {
        if (on) this.set.add(name);
        else this.set.delete(name);
      },
      contains(name) {
        return this.set.has(name);
      },
    },
    setAttribute(k, v) {
      attrs[k] = v;
    },
    removeAttribute(k) {
      delete attrs[k];
    },
    appendChild(child) {
      this.children.push(child);
    },
    addEventListener(type, fn) {
      this.listeners[type] = fn;
    },
  };
  Object.defineProperty(el, "textContent", {
    get() {
      return this._text || "";
    },
    set(v) {
      this._text = String(v);
      if (v === "") this.children = [];
    },
  });
  return el;
}

function makeHarness(opts = {}) {
  const els = new Map();
  const doc = {
    getElementById(id) {
      if (!els.has(id)) els.set(id, fakeEl(id));
      return els.get(id);
    },
    createElement(tag) {
      return fakeEl(tag);
    },
  };
  const calls = { loadRows: 0, reload: 0 };
  const env = {
    document: doc,
    window: { location: { reload() { calls.reload += 1; } } },
    state: { activeFamilyId: opts.familyId || null },
    calls,
    failRows: !!opts.failRows,
  };
  const factory = new Function(
    "env",
    `const { document, window, state, calls } = env;
     let authBootstrapStatus = ${JSON.stringify(opts.status || "pending")};
     const calendarMode = { value: "both" };
     const toISODate = () => "2026-12-03";
     const cffApi = {
       cffRangeForPreset: () => ({ startIso: "2026-12-03", endIso: "2027-01-02" }),
       cffPointsFromRows: () => [{ date: "2026-12-03", end: 1 }, { date: "2026-12-04", end: 2 }],
       cffSummarizePoints: () => ({}),
       cffDrawChart: () => {},
       cffLoadingMessage: () => "Loading 30-day forecast…",
     };
     const Chart = function () {};
     let cffChartInstanceRef = { current: null };
     let cffRangeKey = "30d";
     let cffNeedsRefresh = true;
     let cffRefreshGen = 0;
     let cffRefreshInflight = null;
     let cffInflightRangeKey = null;
     let cffHasPainted = false;
     let cffHasForecast = false;
     let cffCustomRange = null;
     let cffHighlightKey = null;
     let cffPendingRetry = null;
     let cffCloseFormOnSuccess = false;
     const cffPeriodResultCache = new Map();
     function cffPanelEl() { return document.getElementById("cffChartPanel"); }
     function cffIsCollapsed() { return false; }
     function cffPeriodCacheKey(fid, mode, rangeKey, todayIso) { return [fid, mode, rangeKey, todayIso].join("|"); }
     function fmtDate(v) { return v; }
     function fmtMoney(v) { return String(v); }
     async function loadCashHealthWindowRows() {
       calls.loadRows += 1;
       if (env.failRows) throw new Error("boom");
       return [];
     }
     ${chartSource}
     return {
       refresh: refreshCashFlowForecastChart,
       setStatus: setAuthBootstrapStatus,
       getStatus: () => authBootstrapStatus,
     };`
  );
  return { api: factory(env), els, doc, env, calls };
}

(async () => {
  // Pending authentication/initialization: Loading, never the sign-in message.
  {
    const h = makeHarness({ status: "pending" });
    await h.api.refresh();
    const empty = h.doc.getElementById("cffChartEmpty");
    assert.strictEqual(empty.hidden, false);
    assert.strictEqual(empty.textContent, "Loading forecast…");
    assert.notStrictEqual(empty.textContent, "Sign in to see your forecast.");
    assert.strictEqual(h.calls.loadRows, 0, "no forecast fetch while pending");
  }

  // Confirmed signed out: sign-in message.
  {
    const h = makeHarness({ status: "pending" });
    await h.api.refresh();
    h.api.setStatus("signed_out");
    await Promise.resolve();
    const empty = h.doc.getElementById("cffChartEmpty");
    assert.strictEqual(empty.hidden, false);
    assert.strictEqual(empty.textContent, "Sign in to see your forecast.");
  }

  // Bootstrap failed or no household: R1 unavailable state with a retry.
  for (const status of ["error", "authenticated"]) {
    const h = makeHarness({ status });
    await h.api.refresh();
    const empty = h.doc.getElementById("cffChartEmpty");
    assert.strictEqual(empty.textContent, "Forecast unavailable", `${status}: unavailable`);
    const err = h.doc.getElementById("cffChartErr");
    assert.strictEqual(err.hidden, false);
    assert.strictEqual(err.children.length, 2);
    assert.strictEqual(err.children[1].id, "cffChartRetry");
    assert.notStrictEqual(empty.textContent, "Sign in to see your forecast.");
  }

  // Pending -> error transition replaces Loading with the unavailable state.
  {
    const h = makeHarness({ status: "pending" });
    await h.api.refresh();
    h.api.setStatus("error");
    await Promise.resolve();
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").textContent, "Forecast unavailable");
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").dataset.cffAuth, undefined);
  }

  // Without a household the retry reloads the page instead of silently doing nothing.
  {
    const h = makeHarness({ status: "error" });
    await h.api.refresh();
    h.doc.getElementById("cffChartErr").children[1].listeners.click();
    assert.strictEqual(h.calls.reload, 1);
  }

  // Pending message is cleared as soon as the real forecast load starts.
  {
    const h = makeHarness({ status: "pending" });
    await h.api.refresh();
    h.env.state.activeFamilyId = 101;
    h.api.setStatus("authenticated");
    await new Promise((r) => setTimeout(r, 0));
    assert.strictEqual(h.calls.loadRows, 0, "setting status with a family does not trigger a second fetch");
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").textContent, "Loading forecast…");
    await h.api.refresh();
    assert.strictEqual(h.calls.loadRows, 1);
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").textContent, "");
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").hidden, true);
  }

  // Signed-out text is also cleared when loading starts (e.g. signs in on the same page).
  {
    const h = makeHarness({ status: "signed_out" });
    await h.api.refresh();
    assert.strictEqual(h.doc.getElementById("cffChartEmpty").textContent, "Sign in to see your forecast.");
    h.env.state.activeFamilyId = 5;
    await h.api.refresh();
    const empty = h.doc.getElementById("cffChartEmpty");
    assert.strictEqual(empty.hidden, true);
    assert.strictEqual(empty.textContent, "");
  }

  // R1: with a household loaded, a failed forecast shows unavailable and Try again refetches.
  {
    const h = makeHarness({ status: "authenticated", familyId: 7, failRows: true });
    await h.api.refresh();
    const empty = h.doc.getElementById("cffChartEmpty");
    assert.strictEqual(empty.textContent, "Forecast unavailable");
    const err = h.doc.getElementById("cffChartErr");
    assert.strictEqual(err.hidden, false);
    assert.strictEqual(h.calls.loadRows, 1);
    const retry = err.children[1];
    assert.strictEqual(retry.id, "cffChartRetry");
    h.env.failRows = false;
    retry.listeners.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.strictEqual(h.calls.loadRows, 2, "retry refetches the forecast");
    assert.strictEqual(h.calls.reload, 0, "retry with a household does not reload the page");
    assert.strictEqual(h.doc.getElementById("cffChartErr").hidden, true, "retry clears the error");
  }

  // A failed range switch keeps the forecast already on screen and can be retried.
  {
    const h = makeHarness({ status: "authenticated", familyId: 9 });
    await h.api.refresh();
    assert.strictEqual(h.doc.getElementById("cffMetricEnding").textContent, "—");
    h.env.failRows = true;
    await h.api.refresh({ key: "90d" });
    assert.strictEqual(h.doc.getElementById("cffMetricEnding").textContent, "—");
    assert.notStrictEqual(h.doc.getElementById("cffChartEmpty").textContent, "Forecast unavailable");
    const err = h.doc.getElementById("cffChartErr");
    assert.strictEqual(err.hidden, false);
    assert.ok(err.children[0].textContent.includes("Couldn't update this forecast."));
    h.env.failRows = false;
    const before = h.calls.loadRows;
    err.children[1].listeners.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.ok(h.calls.loadRows > before, "retry loads the failed range");
    assert.strictEqual(h.doc.getElementById("cffChartErr").hidden, true);
  }

  console.log("cash-flow-forecast-chart-auth-state.test.js: ok");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
