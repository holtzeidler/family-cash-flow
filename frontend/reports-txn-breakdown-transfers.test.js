// Transaction Breakdown: bill and debt keywords match whole words, so "parent" or "current account" is not rent.
// Card, loan, mortgage and rent payments still count as cash outflows, even when named as transfers.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  return app.slice(start, end + 3);
}

const api = new Function(
  `${["normalizeNameForCompare", "isTxnBreakdownCashMovement", "isTxnBreakdownTransfer", "txnBreakdownMatchesFlow"]
    .map(sliceFn)
    .join("\n")}
  return { isTxnBreakdownCashMovement, isTxnBreakdownTransfer, txnBreakdownMatchesFlow };`
)();

const tx = (category, description, groupName = "Savings & Transfers", kind = "expense") => ({
  category,
  description,
  groupName,
  kind,
  amount: 100,
});

const transfers = [
  tx("Other Transfer", "Transfer to parent"),
  tx("Other Transfer", "Transfer to parents"),
  tx("Savings Transfer", "Current account transfer"),
  tx("Savings Transfer", "Transfer to different account"),
  tx("Savings Transfer", "Recurrent savings transfer"),
  tx("Other Transfer", "Transfer for Oscar loan fund"),
  tx("Transfer", "Monthly xfer", "Parent support"),
  tx("Other Transfer", "Transfer from parent", "Savings & Transfers", "income"),
];
for (const t of transfers) {
  const label = `${t.category} / ${t.description} / ${t.groupName}`;
  assert.strictEqual(api.isTxnBreakdownCashMovement(t), false, `${label}: not a bill or debt payment`);
  assert.strictEqual(api.isTxnBreakdownTransfer(t), true, `${label}: transfer`);
  assert.strictEqual(api.txnBreakdownMatchesFlow(t, "transfer"), true, `${label}: on the Transfers tab`);
  assert.strictEqual(api.txnBreakdownMatchesFlow(t, t.kind), false, `${label}: kept out of ${t.kind}`);
}

const outflows = [
  tx("Credit Card Payment", "Transfer to Chase card"),
  tx("Credit cards", "Transfer"),
  tx("Rent", "Rent transfer to landlord"),
  tx("Mortgage / Rent", "Transfer"),
  tx("Mortgage/Rent", "Transfer"),
  tx("Mortgages", "Transfer"),
  tx("Other Transfer", "Student loans transfer"),
  tx("Other Transfer", "Car loan transfer"),
  tx("Other Transfer", "Auto loan transfer"),
  tx("Loan Payment", "Transfer to lender"),
  tx("Transfer", "Payoff transfer", "Debt"),
  tx("Transfer", "Payoff transfer", "Student Loans"),
];
for (const t of outflows) {
  const label = `${t.category} / ${t.description} / ${t.groupName}`;
  assert.strictEqual(api.isTxnBreakdownCashMovement(t), true, `${label}: bill or debt payment`);
  assert.strictEqual(api.isTxnBreakdownTransfer(t), false, `${label}: not a transfer`);
  assert.strictEqual(api.txnBreakdownMatchesFlow(t, "expense"), true, `${label}: counted in Expenses`);
}

const cash = tx("Cash & ATM", "ATM withdrawal", "Other");
assert.strictEqual(api.isTxnBreakdownTransfer(cash), false, "Cash & ATM is not a transfer");
assert.strictEqual(api.txnBreakdownMatchesFlow(cash, "expense"), true, "ATM withdrawal counted in Expenses");

console.log("reports-txn-breakdown-transfers.test.js ok");
