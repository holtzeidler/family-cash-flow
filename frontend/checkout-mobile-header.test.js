// On phones the checkout header is the logo and one compact action, and the plans/checkout logo shrinks to fit
// beside the actions instead of running under them. Presentation only: billing and Stripe code is untouched.
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const css = fs.readFileSync(path.join(__dirname, "styles.css"), "utf8");
const checkout = fs.readFileSync(path.join(__dirname, "checkout", "index.html"), "utf8");

const blockStart = css.indexOf("Plans and checkout header on phones (presentation only).");
assert.ok(blockStart >= 0, "phone header block exists");
const block = css.slice(blockStart, css.indexOf("/* ==========", blockStart));

function rule(selector) {
  const at = block.indexOf(selector);
  assert.ok(at >= 0, `rule for ${selector}`);
  return block.slice(at, block.indexOf("}", at) + 1);
}

assert.match(block, /^\.checkout-nav-cta__short\{\s*display: none;/m, "the short label is hidden on desktop");
const phone = block.slice(block.indexOf("@media (max-width: 860px){"));
assert.ok(phone.length < block.length, "phone rules are inside the 860px header breakpoint");

assert.match(
  rule("body.plans-page .top-nav .top-nav__inner.top-nav__inner--simple{"),
  /grid-template-columns: minmax\(0, 1fr\) auto;/,
  "the logo column can shrink"
);
assert.match(rule("body.plans-page .top-nav .app-title--logo{"), /min-width: 0;/);
assert.match(rule("body.plans-page .top-nav .app-title--logo .app-logo{"), /width: 100%;\s*min-width: 0;/);
assert.doesNotMatch(
  rule("body.plans-page .top-nav .app-title--logo .app-logo{"),
  /max-width|height/,
  "existing logo size caps still apply"
);
assert.match(rule("body.plans-page .top-nav .top-nav__actions{"), /flex-shrink: 0;/);

const hidden = rule("body.checkout-page .top-nav .top-nav__actions > .public-nav,");
assert.ok(hidden.includes("body.checkout-page .top-nav #homeLogoutBtn"), "Log Out is hidden on phone checkout");
assert.ok(hidden.includes("body.checkout-page .top-nav #homeLoginLink"), "the duplicate Log in is hidden on phone checkout");
assert.match(hidden, /display: none !important;/);
assert.match(rule("body.checkout-page #checkoutNavCta .checkout-nav-cta__full{"), /clip: rect\(0, 0, 0, 0\);/);
assert.match(rule("body.checkout-page #checkoutNavCta .checkout-nav-cta__short{"), /display: inline;/);

const labels =
  '<span class="checkout-nav-cta__full">Back to Forecast</span>' +
  '<span class="checkout-nav-cta__short" aria-hidden="true">← Forecast</span>';
assert.ok(
  checkout.includes(`<a href="/calendar/" class="top-nav__logout" id="checkoutNavCta">${labels}</a>`),
  "static CTA keeps the forecast destination and has both labels"
);
assert.ok(checkout.includes('class="public-nav__toggle"'), "desktop markup still has the site menu");
assert.ok(checkout.includes('id="homeLogoutBtn"'), "desktop markup still has Log Out");

const ctaStart = checkout.indexOf("        if (cta) {\n          if (accessToken()) {");
assert.ok(ctaStart >= 0, "CTA labelling block");
const cta = checkout.slice(ctaStart, checkout.indexOf("\n        }\n", ctaStart));
assert.ok(cta.includes(`'<span class="checkout-nav-cta__full">Back to Forecast</span>' +`), "signed-in label keeps both spans");
assert.ok(cta.includes("cta.href = forecastUrl();"), "signed-in destination is unchanged");
assert.ok(cta.includes('cta.textContent = "Log in";') && cta.includes("cta.href = loginUrl();"), "guest CTA is unchanged");

for (const page of ["success", "cancel"]) {
  const html = fs.readFileSync(path.join(__dirname, "checkout", page, "index.html"), "utf8");
  assert.match(html, /<body class="checkout-page [^"]*plans-page/, `${page} page uses the checkout phone header`);
}

console.log("checkout-mobile-header.test.js ok");
