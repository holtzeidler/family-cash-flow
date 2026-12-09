// Reports navigation: choosing a report never scrolls the page to the card or the menu item. The page moves only
// when the content area's top is hidden under the sticky header, and then just enough to show it, instantly.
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

// activateReport (inside the menu builder) shows the report and resets the content top; no scrollIntoView.
{
  const start = app.indexOf("  function activateReport(requestedId) {");
  assert.ok(start > 0);
  const body = app.slice(start, app.indexOf("\n  }\n", start));
  assert.ok(!/scrollIntoView/.test(body), "no scrollIntoView on report selection");
  assert.ok(!/\.focus\(/.test(body), "no focus moves on report selection");
  assert.ok(/revealReportsContentTop\(hub \|\| el\)/.test(body), "content area top is revealed");
  assert.ok(body.indexOf("showOnlyReport(targetId)") < body.indexOf("revealReportsContentTop"), "measured after the new report is shown");
  const builder = app.slice(app.lastIndexOf("\nfunction ", start), start);
  assert.ok(!/scrollIntoView/.test(builder), "menu setup never scrolls the page");
}

function run({ headerBottom, contentTop, scrollY }) {
  const calls = [];
  const window = { scrollY, scrollTo: (o) => calls.push(o) };
  const document = {
    querySelector: (sel) => (sel === ".top-nav" ? { getBoundingClientRect: () => ({ bottom: headerBottom }) } : null),
  };
  const fn = new Function("window", "document", `${sliceFn("revealReportsContentTop")}; return revealReportsContentTop;`)(window, document);
  fn({ getBoundingClientRect: () => ({ top: contentTop }) });
  return calls;
}

// Not scrolled (content already below the header): nothing moves.
assert.deepStrictEqual(run({ headerBottom: 76, contentTop: 92, scrollY: 0 }), []);
assert.deepStrictEqual(run({ headerBottom: 76, contentTop: 76, scrollY: 16 }), [], "exactly at the header edge stays put");
// Scrolled through a long report: return just far enough for the next report's title, instantly.
assert.deepStrictEqual(run({ headerBottom: 76, contentTop: -1400, scrollY: 1492 }), [{ top: 16, behavior: "auto" }]);
// Content partly under the header (e.g. Risk Calendar after a small scroll).
assert.deepStrictEqual(run({ headerBottom: 76, contentTop: 40, scrollY: 52 }), [{ top: 16, behavior: "auto" }]);
// Never a negative target; mobile header heights work the same way.
assert.deepStrictEqual(run({ headerBottom: 116, contentTop: -10, scrollY: 20 }), [{ top: 0, behavior: "auto" }]);
assert.ok(!/smooth/.test(sliceFn("revealReportsContentTop")), "no smooth scrolling animation");

// Desktop: the report menu is anchored under the header; it only scrolls itself when taller than the window.
{
  const at = css.indexOf("Desktop: the report menu stays anchored under the header");
  assert.ok(at > 0);
  const block = css.slice(at, css.indexOf("\n}\n", at) + 3);
  assert.ok(/@media \(min-width: 901px\)\{/.test(block), "desktop only (the mobile picker takes over at 900px and below)");
  const rule = /body\[data-bw-view="reports"\] \.app-layout > \.sidebar\{([^}]*)\}/.exec(block);
  assert.ok(rule, "rail rule");
  assert.ok(/position:\s*sticky/.test(rule[1]) && /top:\s*var\(--app-top-nav-offset\)/.test(rule[1]), "sticky under the header");
  assert.ok(/align-self:\s*start/.test(rule[1]), "does not stretch to the report height");
  assert.ok(/max-height:\s*calc\(100vh - var\(--app-top-nav-offset\) - 12px\)/.test(rule[1]) && /overflow-y:\s*auto/.test(rule[1]), "reachable on short windows, no scrollbar otherwise");
  assert.ok(!/overflow-y:\s*scroll|overscroll-behavior:\s*(contain|none)/.test(rule[1]), "no forced scrollbar or scroll trap");
  // Mobile picker and phone layout unchanged.
  assert.ok(/body\[data-bw-view="reports"\] #reportsLeftNav\{\s*display: none !important;/.test(css), "menu hidden on mobile");
  assert.ok(/body\[data-bw-view="reports"\] \.reports-mobile-nav\{\s*display: block;\s*position: sticky;/.test(css), "mobile picker unchanged");
  assert.ok(/body\[data-bw-view="reports"\] \.sidebar\{\s*position: static;/.test(css), "phone sidebar stays static");
}

console.log("reports-nav-scroll.test.js ok");
