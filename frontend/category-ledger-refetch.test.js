const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

// Renaming, moving or deleting a category changes the label on Transactions rows,
// so the Transactions list must be refetched (scheduleLedgerRefetch is debounced).
const markers = [
  'await api(`/api/families/${state.activeFamilyId}/categories/${id}`, "PUT", { name, group_id: groupId });',
  'await api(`/api/families/${state.activeFamilyId}/categories/${pend.id}`, "PUT", { group_id: gid });',
  'await api(`/api/families/${state.activeFamilyId}/categories/${pend.id}`, "DELETE");',
  'await api(`/api/families/${state.activeFamilyId}/categories/${Number(c.id)}`, "PUT", {',
  'const path = `/api/families/${state.activeFamilyId}/categories/${pend.id}?uncategorize_refs=1`;',
];
for (const marker of markers) {
  const at = app.indexOf(marker);
  assert.ok(at >= 0, `found ${marker}`);
  const rest = app.slice(at, at + 900);
  const load = rest.indexOf("await loadMonthAndCalendar()");
  const refetch = rest.indexOf("scheduleLedgerRefetch()");
  assert.ok(load >= 0 && refetch > load, `Transactions list is refetched after the category change: ${marker.slice(0, 60)}`);
}
console.log("category-ledger-refetch.test.js: ok");
