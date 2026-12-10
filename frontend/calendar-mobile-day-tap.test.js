// Phone day cards: the date header and balances without their own action used to swallow taps, so most of a
// card did nothing. Runs the real calendar tap routing against small phone and desktop day-card trees.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const app = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");

function sliceFn(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `found ${name}`);
  return app.slice(start, app.indexOf("\n}\n", start) + 3);
}

class El {
  constructor(cls, parent, opts = {}) {
    this.classes = new Set(cls.split(".").filter(Boolean));
    this.parent = parent || null;
    this.id = opts.id || "";
    this.dataset = opts.dataset || {};
    this.classList = { contains: (c) => this.classes.has(c) };
  }
  matchesCompound(compound) {
    const id = compound.match(/^#([\w-]+)/);
    if (id) return this.id === id[1];
    return compound
      .split(".")
      .filter(Boolean)
      .every((c) => this.classes.has(c));
  }
  matches(selector) {
    const parts = selector.trim().split(/\s+/);
    if (!this.matchesCompound(parts[parts.length - 1])) return false;
    let node = this.parent;
    for (let i = parts.length - 2; i >= 0; i--) {
      while (node && !node.matchesCompound(parts[i])) node = node.parent;
      if (!node) return false;
      node = node.parent;
    }
    return true;
  }
  closest(selectorList) {
    const sels = selectorList.split(",");
    for (let node = this; node; node = node.parent) {
      if (sels.some((s) => node.matches(s))) return node;
    }
    return null;
  }
  contains(other) {
    for (let node = other; node; node = node.parent) if (node === this) return true;
    return false;
  }
}

const TODAY = "2026-12-09";
const grid = new El("", null, { id: "calendarGrid" });

function dayCard({ iso, phone = true, hit = false, empty = true, beforeStart = false }) {
  const wrapper = new El(phone ? ".calendar.calendar--mobile" : ".calendar", grid);
  const cell = new El(
    `.cal-cell${empty ? ".cal-cell--no-tx" : ""}${beforeStart ? ".cal-cell--before-start" : ""}`,
    wrapper,
    { dataset: { iso } }
  );
  const daynum = new El(".cal-daynum", cell);
  const add = phone ? new El(".cal-day-add", daynum) : null;
  const stack = new El(".cal-cell-stack", cell);
  const txns = new El(".cal-day-txns", stack);
  const line = empty ? null : new El(".cal-day-tx-line.cal-tx-part", txns, { dataset: { txId: "41" } });
  const label = line ? new El(".cal-tx-label", line) : null;
  const metrics = new El(`.cal-ledger-metrics${hit ? ".cal-day-balance-hit" : ""}`, stack);
  const balance = new El(".cal-stat.cal-balance", metrics);
  return {
    cell,
    daynum,
    add: add && new El(".cal-day-add__icon", add),
    txns,
    label,
    balance,
  };
}

function harness({ reconciled = [] } = {}) {
  const calls = [];
  const env = {
    grid,
    calls,
    reconciled: new Set(reconciled),
    state: { monthDailyBalances: new Map(), viewOnly: false, activeFamilyAccessMode: "edit" },
  };
  const route = new Function(
    "env",
    `const { calls, state } = env;
     const txAddModal = { classList: { contains: () => false } };
     const document = {
       getElementById: (id) => (id === "calendarGrid" ? env.grid : null),
       querySelector: () => null,
     };
     const requestAnimationFrame = () => {};
     function toISODate() { return "${TODAY}"; }
     function existingVerifiedBalanceOnDate() { return false; }
     function isReconciledOnDate(iso) { return env.reconciled.has(iso); }
     function buildAdjustedBalanceTipHtml() { return "<p>adjusted</p>"; }
     function buildReconciledBalanceTipHtml() { return "<p>reconciled</p>"; }
     function buildReconcileThisDateTipHtml() { return "<p>reconcile</p>"; }
     function showPinnedBalanceRecordTip(_el, html) { calls.push(["tip", html]); }
     function openCalendarDayAddTransaction(iso) { calls.push(["add", iso]); }
     function openCalendarTxnAction(action) { calls.push(["txn", action.type]); return true; }
     function openAccountEditModalForAccountId() { calls.push(["account"]); return true; }
     let calendarPressedTxn = null;
     ${sliceFn("calendarTxnActionFromTarget")}
     ${sliceFn("shouldOpenReconcileFromCalendarClick")}
     ${sliceFn("shouldShowBalanceRecordTipFromCalendarClick")}
     ${sliceFn("activateCalendarBalanceHit")}
     ${sliceFn("shouldOpenAddTxFromCalendarClick")}
     ${sliceFn("handleCalendarPanelClick")}
     return handleCalendarPanelClick;`
  )(env);
  return {
    tap(target) {
      calls.length = 0;
      route({ target, preventDefault() {}, stopPropagation() {} });
      return calls.slice();
    },
  };
}

const h = harness({ reconciled: ["2026-12-03"] });

// Future empty day: every part of the card adds, including the balance, which has no action of its own.
const future = dayCard({ iso: "2026-12-20" });
for (const [what, target] of [
  ["date header", future.daynum],
  ["plus button", future.add],
  ["card padding", future.cell],
  ["balance", future.balance],
]) {
  assert.deepStrictEqual(h.tap(target), [["add", "2026-12-20"]], `future empty day: ${what} adds`);
}

// Today and past days: the date header and plus add; the balance keeps Reconcile this date.
for (const iso of [TODAY, "2026-12-02"]) {
  const day = dayCard({ iso, hit: true });
  assert.deepStrictEqual(h.tap(day.daynum), [["add", iso]], `${iso}: date header adds`);
  assert.deepStrictEqual(h.tap(day.add), [["add", iso]], `${iso}: plus adds`);
  assert.deepStrictEqual(h.tap(day.balance), [["tip", "<p>reconcile</p>"]], `${iso}: balance still opens Reconcile`);
}

// Reconciled day: the balance keeps its details tip; adding is still available from the date.
const rec = dayCard({ iso: "2026-12-03", hit: true });
assert.deepStrictEqual(h.tap(rec.balance), [["tip", "<p>reconciled</p>"]], "reconciled balance shows its details");
assert.deepStrictEqual(h.tap(rec.daynum), [["add", "2026-12-03"]], "reconciled day: date header adds");

// Populated day: a transaction keeps opening that transaction; the space around it adds.
const busy = dayCard({ iso: "2026-12-21", empty: false });
assert.deepStrictEqual(h.tap(busy.label), [["txn", "actual"]], "tapping a transaction opens it");
assert.deepStrictEqual(h.tap(busy.txns), [["add", "2026-12-21"]], "space beside transactions adds");
assert.deepStrictEqual(h.tap(busy.daynum), [["add", "2026-12-21"]], "populated day: date header adds");

// Before the starting balance nothing adds.
const early = dayCard({ iso: "2026-11-01", beforeStart: true });
assert.deepStrictEqual(h.tap(early.daynum), [], "before-start date header does not add");
assert.deepStrictEqual(h.tap(early.cell), [], "before-start card does not add");

// Desktop keeps its existing behavior: the day number and balance row do not add.
const desk = dayCard({ iso: "2026-12-20", phone: false });
assert.deepStrictEqual(h.tap(desk.daynum), [], "desktop day number unchanged");
assert.deepStrictEqual(h.tap(desk.balance), [], "desktop balance row unchanged");
assert.deepStrictEqual(h.tap(desk.cell), [["add", "2026-12-20"]], "desktop empty space still adds");

// A touch that turns into a scroll cannot leave a pending transaction press behind.
const bind = sliceFn("bindCalendarPanelClickRouting");
assert.match(bind, /"pointercancel",\s*\(\) => \{\s*calendarPressedTxn = null;/);
assert.ok(bind.indexOf('addEventListener("click", handler, true)') >= 0, "taps still route through click only");

// The plus button is rendered only on phone cards that can add.
const renderStart = app.indexOf("const dayAddBtn =");
assert.ok(renderStart >= 0, "day plus button is built in renderCalendar");
const render = app.slice(renderStart, app.indexOf("cell.innerHTML", renderStart));
assert.match(render, /isMobileCalendarLayout && !isOutOfMonth && !isBeforeStart && !state\.viewOnly && state\.activeFamilyAccessMode !== "view"/);
assert.match(render, /class="cal-day-add" aria-label="Add transaction on /);

// The add form is sized to the visible iOS viewport like Edit.
assert.match(sliceFn("syncBwTxEditVisualViewport"), /txAddModal\?\.classList\.contains\("modal-overlay--open"\)/);
assert.match(sliceFn("closeTxAddModal"), /syncBwTxEditVisualViewport\(\);/);
const openStart = app.indexOf("async function openTxAddModalAsync(");
const open = app.slice(openStart, app.indexOf("\n}\n", openStart));
assert.ok(
  open.indexOf("syncBwTxEditVisualViewport();") > open.indexOf('modalEl.classList.add("modal-overlay--open")'),
  "viewport height is set once the add form is open"
);

const block = css.slice(css.indexOf("Phone Forecast day cards: tap to add"), css.indexOf("Plans and checkout header on phones"));
assert.ok(block.length > 0, "phone day card block exists");
assert.match(block, /^\.cal-day-add\{\s*display: none;/m, "no plus button outside phone cards");
assert.match(block, /\.calendar--mobile \.cal-cell\{\s*touch-action: manipulation;/, "quick taps are not double-tap zoom");
assert.match(
  block,
  /\.calendar--mobile \.cal-day-add\{[^}]*position: absolute;[^}]*width: 1px;[^}]*height: 1px;[^}]*clip-path: inset\(50%\);/,
  "phone plus is not drawn but stays focusable"
);
assert.match(block, /\.calendar--mobile \.cal-cell:has\(\.cal-day-add:focus-visible\)\{\s*outline: 2px/, "keyboard focus rings the day card");
assert.match(block, /\.calendar--mobile \.cal-cell\.cal-cell--no-tx \.cal-ledger-metrics\{\s*justify-content: center;/, "empty days centre date and balance");
assert.match(block, /^\.top-nav__add\{\s*display: none;/m, "no header Add outside the phone Forecast");
assert.match(
  block,
  /@media \(max-width: 768px\)\{\s*body\[data-bw-view="calendar"\] \.top-nav__actions \.top-nav__add\{[^}]*min-width: 44px;[^}]*min-height: 44px;/,
  "phone header Add is a 44px target on Forecast only"
);

// The header Add reuses the toolbar's date choice and the existing add flow.
const headerAdd = sliceFn("ensureTopNavAddTransactionButton");
assert.match(headerAdd, /openCalendarDayAddTransaction\(calendarAddTransactionDate\(\), e\)/);
assert.match(headerAdd, /btn\.type = "button"/);
assert.match(headerAdd, /setAttribute\("aria-label", "Add transaction"\)/);
assert.match(block, /#txAddModal \.modal\.modal--tx-add\{\s*max-height: calc\(var\(--bw-vv-height, 100dvh\) - 20px\);/);

console.log("calendar-mobile-day-tap.test.js ok");
