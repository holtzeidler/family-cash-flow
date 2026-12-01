const assert = require("assert");
const fs = require("fs");
const path = require("path");

const root = __dirname;
const app = fs.readFileSync(path.join(root, "app.js"), "utf8");
assert.ok(app.includes("requestCashFlowForecastChartRefresh"), "app wires chart refresh");
assert.ok(app.includes("loadCashHealthWindowRows"), "reuses calendar daily rows loader");
assert.ok(app.includes("cffChartPanel"), "targets cff chart panel");
assert.ok(!/api\/families\/\$\{state\.activeFamilyId\}\/projection/.test(
  app.slice(app.indexOf("async function refreshCashFlowForecastChart"), app.indexOf("async function refreshCashFlowForecastChart") + 1200)
), "forecast chart refresh must not call /projection");

for (const shell of ["calendar", "transactions", "settings", "reports", "reimbursements"]) {
  const html = fs.readFileSync(path.join(root, shell, "index.html"), "utf8");
  assert.ok(html.includes('id="cffChartPanel"'), `${shell} has chart panel`);
  assert.ok(html.includes("Cash flow forecast"), `${shell} has title`);
  assert.ok(html.includes("cash-flow-forecast-chart.js"), `${shell} loads module`);
  const panelIdx = html.indexOf('id="cffChartPanel"');
  const calIdx = html.indexOf('id="calendarPanel"');
  assert.ok(panelIdx > 0 && calIdx > panelIdx, `${shell}: chart above calendarPanel`);
}

console.log("cash-flow-forecast-chart-wiring.test.js: ok");
