const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const signup = fs.readFileSync(path.join(__dirname, "signup", "signup.js"), "utf8");

const KEY_PATTERN = /^[A-Za-z0-9_-]{16,64}$/;

function region(source, from, to) {
  const start = source.indexOf(from);
  const end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `found ${from}`);
  return source.slice(start, end);
}

function makeApiCreate(apiImpl) {
  const sent = [];
  const factory = new Function(
    "sent",
    "apiImpl",
    `async function api(path, method, body) { sent.push({ path, method, body }); return apiImpl(path, method, body, sent); }
     ${region(app, "const createRequestIds = new Map();", "async function apiRequest(")}
     return apiCreate;`
  );
  return { apiCreate: factory(sent, apiImpl), sent };
}

function makeSignupCreate(requestImpl) {
  const sent = [];
  const factory = new Function(
    "sent",
    "requestImpl",
    `async function requestWithRetry(path, method, body, options) { sent.push({ path, method, body, options }); return requestImpl(sent); }
     ${region(signup, "const createRequestIds = new Map();", "/** FastAPI may return")}
     return requestCreateWithRetry;`
  );
  return { create: factory(sent, requestImpl), sent };
}

(async () => {
  const acct = "/api/families/1/accounts";
  const tx = "/api/families/1/transactions";
  const body = { name: "Checking", starting_balance: 10 };

  // app.js apiCreate
  {
    let fail = true;
    const { apiCreate, sent } = makeApiCreate(() => {
      if (fail) throw new Error("network");
      return { id: 9, name: "Checking", type: "checking", starting_balance: "10.00", starting_balance_date: "2026-10-01" };
    });

    await assert.rejects(() => apiCreate(acct, body));
    await assert.rejects(() => apiCreate(acct, { ...body }));
    assert.strictEqual(sent[0].method, "POST");
    assert.ok(KEY_PATTERN.test(sent[0].body.client_request_id), "valid key");
    assert.strictEqual(sent[0].body.client_request_id, sent[1].body.client_request_id, "identical resubmission after a failure keeps the id");
    assert.strictEqual(sent[0].body.name, "Checking", "payload fields are preserved");
    assert.ok(!("client_request_id" in body), "caller's object is not mutated");

    await assert.rejects(() => apiCreate(acct, { ...body, starting_balance: 11 }));
    assert.notStrictEqual(sent[2].body.client_request_id, sent[1].body.client_request_id, "an edited resubmission gets a new id");

    fail = false;
    const ok = await apiCreate(acct, { ...body, starting_balance: 11 });
    assert.strictEqual(sent[3].body.client_request_id, sent[2].body.client_request_id, "retry of the same content keeps the id until success");
    assert.deepStrictEqual(Object.keys(ok), ["id", "name", "type", "starting_balance", "starting_balance_date"], "response is returned unchanged");

    await apiCreate(acct, { ...body, starting_balance: 11 });
    assert.notStrictEqual(sent[4].body.client_request_id, sent[3].body.client_request_id, "after success, identical content is a new submission");

    await apiCreate(tx, { amount: 4.5 });
    await apiCreate(tx, { amount: 4.5 });
    assert.notStrictEqual(sent[5].body.client_request_id, sent[6].body.client_request_id, "two identical coffees get different ids");

    const lines = new Set(sent.map((s) => s.body.client_request_id));
    assert.ok(lines.size >= 4);
  }

  // old-shaped / empty responses still pass through
  {
    const { apiCreate } = makeApiCreate(() => null);
    assert.strictEqual(await apiCreate(acct, body), null);
  }

  // signup.js requestCreateWithRetry
  {
    let ok = false;
    const { create, sent } = makeSignupCreate(() => (ok ? { ok: true, data: { id: 1 } } : { ok: false, status: null, networkError: "x" }));
    const opts = { maxMs: 12000 };
    await create(acct, body, opts);
    await create(acct, { ...body }, opts);
    assert.strictEqual(sent[0].body.client_request_id, sent[1].body.client_request_id);
    assert.ok(KEY_PATTERN.test(sent[0].body.client_request_id));
    assert.strictEqual(sent[0].method, "POST");
    assert.strictEqual(sent[0].options, opts);
    ok = true;
    await create(acct, { ...body }, opts);
    await create(acct, { ...body }, opts);
    assert.strictEqual(sent[2].body.client_request_id, sent[0].body.client_request_id, "kept until the call succeeds");
    assert.notStrictEqual(sent[3].body.client_request_id, sent[2].body.client_request_id, "new id after success");
  }

  // wiring: every create call goes through the helper; the Add Account guard stays
  {
    for (const endpoint of ["accounts", "transactions", "expected-transactions"]) {
      const direct = new RegExp("api\\(`/api/families/\\$\\{state\\.activeFamilyId\\}/" + endpoint + "`, \"POST\"", "g");
      assert.strictEqual((app.match(direct) || []).length, 0, `app.js ${endpoint}: no un-keyed POST`);
    }
    assert.strictEqual((app.match(/apiCreate\(`\/api\/families/g) || []).length, 4, "app.js: four keyed create calls");
    assert.strictEqual(
      (app.match(/createDraftItemWithRequestId\(\s*`\/api\/families/g) || []).length,
      3,
      "app.js: three recovery creates use the draft's stored key"
    );
    assert.ok(!/requestWithRetry\(\s*`[^`]*\/(accounts|transactions|expected-transactions)`,\s*"POST"/.test(signup), "signup.js: no un-keyed POST");
    assert.strictEqual((signup.match(/requestCreateWithRetry\(\s*`/g) || []).length, 3, "signup.js: three keyed create calls");
    assert.ok(app.includes("if (addAccountInFlight) return;"), "Add Account in-flight guard still present");
  }

  console.log("create-request-id.test.js: ok");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
