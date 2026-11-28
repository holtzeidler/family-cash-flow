/**
 * Regression: Edit Save must not look like a silent no-op when the date moves
 * (e.g. Nov 22 → Dec 2) and the free-tier API is cold-starting.
 *
 * Holt prod report: changing Date then Save left the modal open with no feedback
 * until "That took too long — the server may be waking up" appeared.
 */
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const appJs = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

assert.ok(appJs.includes("function setTxEditSaveBusy"), "Edit Save busy helper exists");
assert.ok(appJs.includes("let txEditSaveInFlight = false"), "Edit Save guards overlapping clicks");
assert.ok(
  appJs.includes('setTxEditSaveBusy(true, "Waking server…")'),
  "Edit Save shows Waking server… after a short wait"
);
assert.ok(
  appJs.includes('throw new Error("Date is required")'),
  "Edit Save validates date before calling the API"
);

// Actual (non-recurring) save path must PUT the edited date — date-only moves
// like 2026-11-22 → 2026-12-02 depend on this field.
const putBlock = appJs.match(
  /await api\(`\/api\/families\/\$\{state\.activeFamilyId\}\/transactions\/\$\{id\}`,\s*"PUT",\s*\{([\s\S]*?)\}\);/
);
assert.ok(putBlock, "Edit Save issues PUT /transactions/:id");
assert.ok(/\bdate:\s*rawDate\b/.test(putBlock[1]), "PUT body includes the edited date (rawDate)");

// Recurring date moves go through the apply-scope Save Changes button; that
// path also needs wake UX so a Nov→Dec move is never a silent hang.
assert.ok(
  appJs.includes("txEditApplyScopeSaveInFlight"),
  "Apply-scope Save (date move for recurring) guards in-flight clicks"
);
assert.ok(
  /txEditApplyScopeSaveBtn[\s\S]*Waking server…/.test(appJs),
  "Apply-scope Save shows wake hint while retrying"
);

console.log("edit-save-date-move tests passed");
