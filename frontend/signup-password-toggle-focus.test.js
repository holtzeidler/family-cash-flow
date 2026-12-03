// Run: node frontend/signup-password-toggle-focus.test.js
// The signup eye buttons must keep focus in the password field (mousedown prevented), like login.js.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "signup", "signup.js"), "utf8");
const start = src.indexOf("function initPasswordVisibilityToggles()");
const end = src.indexOf("initPasswordVisibilityToggles();", start);
assert.ok(start >= 0 && end > start, "initPasswordVisibilityToggles found in signup.js");
const fnSrc = src.slice(start, end);

function makeButton(controls) {
  const handlers = {};
  const attrs = { "aria-controls": controls };
  return {
    dataset: {},
    tabIndex: 0,
    title: "",
    attrs,
    handlers,
    getAttribute: (k) => attrs[k],
    setAttribute: (k, v) => {
      attrs[k] = v;
    },
    addEventListener: (type, fn) => {
      handlers[type] = fn;
    },
  };
}

const inputs = { password: { type: "password" }, password2: { type: "password" } };
const buttons = [makeButton("password"), makeButton("password2")];
const document = {
  querySelectorAll: (sel) => (sel === "[data-password-toggle]" ? buttons : []),
  getElementById: (id) => inputs[id] || null,
};
new Function("document", `${fnSrc}\ninitPasswordVisibilityToggles();`)(document);

buttons.forEach((btn, i) => {
  const input = Object.values(inputs)[i];
  assert.strictEqual(typeof btn.handlers.mousedown, "function", "mousedown handler bound on eye button " + i);
  let prevented = 0;
  btn.handlers.mousedown({ preventDefault: () => prevented++ });
  assert.strictEqual(prevented, 1, "mousedown default prevented so focus stays in the password field");
  assert.strictEqual(btn.tabIndex, -1, "eye button stays out of tab order");
  btn.handlers.click();
  assert.strictEqual(input.type, "text", "first click reveals");
  assert.strictEqual(btn.attrs["aria-pressed"], "true");
  btn.handlers.click();
  assert.strictEqual(input.type, "password", "second click hides");
  assert.strictEqual(btn.attrs["aria-pressed"], "false");
});

console.log("signup-password-toggle-focus tests passed");
