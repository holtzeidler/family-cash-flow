const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function handlerBody(startMarker) {
  const start = app.indexOf(startMarker);
  assert.ok(start >= 0, `found ${startMarker}`);
  const end = app.indexOf("\n});", start);
  assert.ok(end > start, `end of ${startMarker}`);
  return app.slice(start, end);
}

function assertInvalidatesBeforeMonthLoad(body, label) {
  const inv = body.indexOf("invalidateLowBalanceAlertCache()");
  const load = body.indexOf("await loadMonthAndCalendar()");
  assert.ok(inv >= 0, `${label}: clears forecast caches`);
  assert.ok(load > inv, `${label}: clears caches before reloading the month`);
  assert.ok(body.includes("refreshProjectionChart()"), `${label}: refreshes the Reports balance chart`);
}

// Saving or adding an account changes every balance, so the caches behind the
// calendar, forecast chart, Cash Health and Reports must be dropped first.
assertInvalidatesBeforeMonthLoad(handlerBody('addAccountBtn.addEventListener("click"'), "add account");
assertInvalidatesBeforeMonthLoad(handlerBody('saveAccountEditBtn.addEventListener("click"'), "save account edit");

// A double click on Add account must not create two accounts.
const addBody = handlerBody('addAccountBtn.addEventListener("click"');
assert.ok(/if \(addAccountInFlight\) return;/.test(addBody), "add account ignores clicks while one is in flight");
assert.ok(addBody.indexOf("setAddAccountBusy(true)") < addBody.indexOf("apiCreate("), "busy is set before the POST");
assert.ok(/finally \{\s*setAddAccountBusy\(false\);/.test(addBody), "busy is always cleared");
const busyFn = app.slice(app.indexOf("function setAddAccountBusy"), app.indexOf("addAccountBtn.addEventListener"));
assert.ok(busyFn.includes("addAccountBtn.disabled = true"), "button is disabled while adding");
assert.ok(busyFn.includes("aria-busy"), "button exposes busy state");

// Category rename, move and delete change labels shown in the calendar and Transactions.
const catSaves = [
  'await api(`/api/families/${state.activeFamilyId}/categories/${id}`, "PUT", { name, group_id: groupId });',
  'await api(`/api/families/${state.activeFamilyId}/categories/${pend.id}`, "PUT", { group_id: gid });',
  'await api(`/api/families/${state.activeFamilyId}/categories/${pend.id}`, "DELETE");',
  'await api(`/api/families/${state.activeFamilyId}/categories/${Number(c.id)}`, "PUT", {',
  'const path = `/api/families/${state.activeFamilyId}/categories/${pend.id}?uncategorize_refs=1`;',
];
for (const marker of catSaves) {
  const at = app.indexOf(marker);
  assert.ok(at >= 0, `found ${marker}`);
  const rest = app.slice(at, at + 900);
  const inv = rest.indexOf("invalidateLowBalanceAlertCache()");
  const load = rest.indexOf("await loadMonthAndCalendar()");
  assert.ok(inv >= 0 && load > inv, `category change clears caches before reloading the month: ${marker.slice(0, 60)}`);
}
console.log("account-category-refresh.test.js: ok");
