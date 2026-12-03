const assert = require("assert");
const fs = require("fs");
const path = require("path");

const root = __dirname;
const app = fs.readFileSync(path.join(root, "app.js"), "utf8");
assert.ok(app.includes("requestCashFlowForecastChartRefresh"), "app wires chart refresh");
assert.ok(app.includes("loadCashHealthWindowRows"), "reuses calendar daily rows loader");
assert.ok(app.includes("cffChartPanel"), "targets cff chart panel");
assert.ok(app.includes("setCffLoading"), "period switches drive loading UX");
assert.ok(app.includes("cffPeriodResultCache"), "caches loaded period payloads");
assert.ok(app.includes("clearCffPeriodResultCache"), "invalidates period cache on data change");
assert.ok(app.includes("cffRefreshGen"), "generation token guards stale responses");
assert.ok(!/api\/families\/\$\{state\.activeFamilyId\}\/projection/.test(
  app.slice(app.indexOf("async function refreshCashFlowForecastChart"), app.indexOf("async function refreshCashFlowForecastChart") + 2200)
), "forecast chart refresh must not call /projection");
// A failed refresh must not leave an older chart or its numbers on screen as if they were current.
const refreshFn = app.slice(
  app.indexOf("async function refreshCashFlowForecastChart"),
  app.indexOf("(function bindCashFlowForecastChart")
);
assert.ok(refreshFn.includes("showCffChartUnavailable()"), "errors show the forecast as unavailable");
const unavailableFn = app.slice(
  app.indexOf("function showCffChartUnavailable"),
  app.indexOf("function requestCashFlowForecastChartRefresh")
);
assert.ok(/cffChartInstanceRef\.current\.destroy/.test(unavailableFn), "errors clear the prior chart");
assert.ok(unavailableFn.includes("paintCffMetrics(null)"), "errors clear the prior metrics");
assert.ok(unavailableFn.includes("cffChartRetry"), "errors offer a retry");

for (const shell of ["calendar", "transactions", "settings", "reports", "reimbursements"]) {
  const htmlPath = path.join(root, shell, "index.html");
  if (!fs.existsSync(htmlPath)) continue; // reimbursements shell is staging-only today
  const html = fs.readFileSync(htmlPath, "utf8");
  assert.ok(html.includes('id="cffChartPanel"'), `${shell} has chart panel`);
  assert.ok(html.includes("Cash flow forecast"), `${shell} has title`);
  assert.ok(html.includes("cash-flow-forecast-chart.js"), `${shell} loads module`);
  assert.ok(html.includes('id="cffChartLoading"'), `${shell} has loading indicator`);
  assert.ok(html.includes('id="cffChartLoadingText"'), `${shell} has loading text`);
  const panelIdx = html.indexOf('id="cffChartPanel"');
  const calIdx = html.indexOf('id="calendarPanel"');
  assert.ok(panelIdx > 0 && calIdx > panelIdx, `${shell}: chart above calendarPanel`);

  const headStart = html.indexOf('cff-chart__head')
  const headEnd = html.indexOf('cff-chart__body')
  const head = html.slice(headStart, headEnd)
  assert.ok(head.includes('cff-chart__ranges'), `${shell}: ranges live in header`)
  assert.ok(head.includes('cffChartCollapseBtn'), `${shell}: collapse in header`)
  assert.ok(html.includes('cff-chart__metric-value-row'), `${shell}: lowest value row for date beside amount`)
}

const css = fs.readFileSync(path.join(root, "styles.css"), "utf8");
assert.ok(css.includes(".cff-chart--loading"), "styles cover loading state");
assert.ok(css.includes(".cff-chart__loading"), "styles cover loading overlay");
assert.ok(/\.cff-chart__canvas-wrap\{[^}]*height:\s*144px/s.test(css), "canvas wrap keeps stable height");

console.log("cash-flow-forecast-chart-wiring.test.js: ok");
