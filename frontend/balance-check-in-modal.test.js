var fs = require("fs");
var path = require("path");
var assert = require("assert");

var pages = ["calendar", "transactions", "settings", "reports", "reimbursements"].filter(function (page) {
  return fs.existsSync(path.join(__dirname, page, "index.html"));
});
var app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
var css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");

assert.ok(pages.indexOf("calendar") >= 0, "calendar page present");
assert.ok(pages.indexOf("transactions") >= 0, "transactions page present");

pages.forEach(function (page) {
  var html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
  var start = html.indexOf('id="reconcileModal"');
  assert.ok(start >= 0, page + " has reconcileModal");
  var end = html.indexOf('id="editAdjustmentModal"', start);
  assert.ok(end > start, page + " has editAdjustmentModal after reconcile");
  var modal = html.slice(start, end);

  assert.ok(modal.indexOf('id="reconcileCloseBtn"') >= 0, page + " has X close button");
  assert.ok(modal.indexOf('aria-label="Close"') >= 0, page + " close has a11y label");
  assert.ok(modal.indexOf("balance-check-in__title-row") >= 0, page + " has title row");
  assert.ok(modal.indexOf("Balance date") >= 0, page + " shows Balance date label");
  assert.ok(modal.indexOf("Reconciliation date") < 0, page + " dropped sr-only Reconciliation date");
  assert.ok(modal.indexOf("Yes, it matches") >= 0, page + " keeps Yes CTA");
  assert.ok(modal.indexOf("No, enter a different balance") >= 0, page + " keeps No CTA");
  assert.ok(modal.indexOf("Make sure your transactions are up to date before reconciling.") >= 0, page + " keeps prep copy");

  var editStart = html.indexOf('id="editAdjustmentModal"');
  var editEnd = html.indexOf('id="removeAdjustmentModal"', editStart);
  var editModal = html.slice(editStart, editEnd);
  assert.ok(editModal.indexOf('id="reconcileCloseBtn"') < 0, page + " does not put reconcile close on edit adjustment");
});

assert.ok(app.indexOf('getElementById("reconcileCloseBtn")') >= 0, "app binds reconcileCloseBtn");
assert.ok(
  /reconcileCloseBtn[\s\S]*?addEventListener\("click",\s*\(\)\s*=>\s*closeReconcileModal\(\)\)/.test(app),
  "X close reuses closeReconcileModal"
);
assert.ok(
  app.indexOf('if (e.key === "Escape" && reconcileModal?.classList.contains("modal-overlay--open")) closeReconcileModal()') >= 0,
  "Escape still dismisses"
);
assert.ok(
  /reconcileModal\.addEventListener\("click",\s*\(e\)\s*=>\s*\{\s*if \(e\.target === reconcileModal\) closeReconcileModal\(\);/.test(app),
  "click-outside still dismisses"
);

assert.ok(
  css.indexOf(".modal.modal--balance-check-in h3.balance-check-in__title:not(.sr-only)") >= 0,
  "CSS overrides green modal h3 banner for balance check-in"
);
assert.ok(css.indexOf(".balance-check-in__close") >= 0, "CSS styles close control");
assert.ok(css.indexOf("padding: 24px") >= 0, "desktop padding ~24px");

var mobileCss = fs.readFileSync(path.join(__dirname, "balance-check-in-mobile.css"), "utf8");
assert.ok(mobileCss.indexOf("::-webkit-datetime-edit") >= 0, "date parts can shrink inside the modal");
assert.ok(mobileCss.indexOf("min-width: 0") >= 0, "date input minimum width is cleared");
assert.ok(mobileCss.indexOf("text-align: left") >= 0, "date text stays left aligned");
pages.forEach(function (page) {
  var html = fs.readFileSync(path.join(__dirname, page, "index.html"), "utf8");
  assert.ok(html.indexOf("balance-check-in-mobile.css?v=1") >= 0, page + " loads the mobile check-in styles");
});

console.log("balance-check-in-modal.test.js: ok");
