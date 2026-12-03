const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

function extract(name) {
  const start = app.indexOf(`async function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  const end = app.indexOf("\n}\n", start);
  return app.slice(start, end + 3);
}

function loader(name, uncachedName, ctxSource) {
  const calls = { n: 0 };
  const factory = new Function(
    "calls",
    `let state = { activeFamilyId: 7 };
     ${ctxSource}
     async function ${uncachedName}() { calls.n += 1; await Promise.resolve(); return calls.n; }
     ${extract(name)}
     return ${name};`
  );
  return { fn: factory(calls), calls };
}

const cases = [
  ["loadTransactionLedger", "loadTransactionLedgerUncached", "let ledgerInflight = null, ledgerInflightKey = ''; function tmLedgerQueryKey(f) { return 'k' + f; }"],
  ["loadUpcomingTransactionsPanel", "loadUpcomingTransactionsPanelUncached", "let upcomingInflight = null, upcomingInflightKey = ''; function upcomingListRequestKey(f) { return 'u' + f; }"],
  ["loadExpectedTransactions", "loadExpectedTransactionsUncached", "let expectedTxInflight = null, expectedTxInflightFid = 0;"],
];

(async () => {
  for (const [name, uncached, ctx] of cases) {
    const { fn, calls } = loader(name, uncached, ctx);
    await Promise.all([fn(), fn(), fn()]);
    assert.strictEqual(calls.n, 1, `${name}: overlapping calls share one request`);
    await fn();
    assert.strictEqual(calls.n, 2, `${name}: a later call after completion refetches`);
    await fn();
    assert.strictEqual(calls.n, 3, `${name}: every later call refetches`);
  }
  console.log("inflight-dedupe.test.js: ok");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
