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
// The first load still clears a blank chart. A later failure keeps the forecast already on screen.
const refreshFn = app.slice(
  app.indexOf("async function refreshCashFlowForecastChart"),
  app.indexOf("(function bindCashFlowForecastChart")
);
assert.ok(refreshFn.includes("showCffChartUnavailable()"), "a first-load error shows the forecast as unavailable");
assert.ok(refreshFn.includes("showCffUpdateFailed"), "a later error keeps the previous forecast");
assert.ok(refreshFn.includes("cffHasForecast"), "update failures are distinct from the first load");
assert.ok(refreshFn.includes("cffCacheRangeToken"), "custom dates join the cache key");
assert.ok(refreshFn.includes("windowRange.startIso"), "the chart loads only the requested window");
assert.ok(refreshFn.includes("gen !== cffRefreshGen"), "stale responses are dropped");
assert.ok(!refreshFn.includes("/projection"), "forecast chart refresh must not call /projection");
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
  assert.ok(html.includes('data-cff-range="custom"'), `${shell}: custom follows the presets`)
  assert.ok(html.indexOf('data-cff-range="1y"') < html.indexOf('data-cff-range="custom"'), `${shell}: custom is after 1 year`)
  const customAt = html.indexOf('id="cffChartCustom"')
  const collapseAt = html.indexOf('cffChartCollapseBtn')
  const bodyAt = html.indexOf('id="cffChartBody"')
  const appliedAt = html.indexOf('id="cffAppliedRange"')
  const metricsAt = html.indexOf('id="cffChartMetrics"')
  assert.ok(collapseAt > 0 && customAt > collapseAt && bodyAt > customAt, `${shell}: date form sits below the header`)
  assert.ok(appliedAt > bodyAt && metricsAt > appliedAt, `${shell}: applied range is above the metrics`)
  assert.ok(html.includes('id="cffCustomStart"') && html.includes('id="cffCustomEnd"'), `${shell}: from and to fields`)
  assert.ok(html.includes('id="cffCustomApply"') && html.includes('id="cffCustomCancel"'), `${shell}: apply and cancel`)
  assert.ok(html.includes('cff-chart__metric-value-row'), `${shell}: lowest value row for date beside amount`)
}

const bindSrc = app.slice(app.indexOf("(function bindCashFlowForecastChart"), app.indexOf("\n// Chart\n"));
const clickSrc = bindSrc.slice(bindSrc.indexOf('for (const btn of document.querySelectorAll("[data-cff-range]")'));
assert.ok(clickSrc.indexOf('key === "custom"') < clickSrc.indexOf("refreshCashFlowForecastChart"), "choosing Custom does not fetch");
assert.ok(clickSrc.includes("openCffCustomForm()"), "Custom opens the date form");
assert.ok(bindSrc.indexOf("cffValidateCustomRange") < bindSrc.indexOf("refreshCashFlowForecastChart({ key: \"custom\""), "Apply validates before fetching");
assert.ok(!/cffCustom(Start|End)"\)\.addEventListener\(\s*"(input|change)"/.test(bindSrc), "editing dates does not fetch");
assert.ok(app.includes("invalidateLowBalanceAlertCache"), "financial edits still invalidate the forecast cache");
assert.ok(app.slice(app.indexOf("function invalidateLowBalanceAlertCache"), app.indexOf("function invalidateLowBalanceAlertCache") + 180).includes("clearCashHealthData"), "invalidation clears daily balances");

const css = fs.readFileSync(path.join(root, "styles.css"), "utf8");
assert.ok(css.includes(".cff-chart--loading"), "styles cover loading state");
assert.ok(css.includes(".cff-chart__loading"), "styles cover loading overlay");
assert.ok(/\.cff-chart__canvas-wrap\{[^}]*height:\s*144px/s.test(css), "canvas wrap keeps stable height");

console.log("cash-flow-forecast-chart-wiring.test.js: ok");
