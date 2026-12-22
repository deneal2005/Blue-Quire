"use strict";

// Small dependency-free behavioral checks for the browser-side helpers.
// The DOM/browser harness is deliberately minimal: the integration browser
// suite should still exercise real rendering, events, files and navigation.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const context = vm.createContext({
  document: {
    getElementById: () => ({}),
    querySelector: () => null,
    querySelectorAll: () => [],
  },
  Intl,
  Date,
  URLSearchParams,
  location: { pathname: "/", origin: "http://127.0.0.1:8080" },
});
const app = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
assert.match(app, /startApplication\(\);\s*$/);
vm.runInContext(app.replace(/startApplication\(\);\s*$/, ""), context);
const evaluate = (source) => vm.runInContext(source, context);

assert.equal(evaluate("esc(" + JSON.stringify('<script>"&') + ")"), "&lt;script&gt;&quot;&amp;");
assert.equal(evaluate("customerActionDisabled()"), true);
evaluate(`state.documents = [{id:"1"}];
  state.quote = {total_paise:200, quote_revision:"revision"};
  state.shop = {available:true, pricing_ready:true, cash_allowed:true};`);
assert.equal(evaluate('customerActionDisabled("checkout")'), false);
evaluate("state.customerBusy = true");
assert.equal(evaluate('customerActionDisabled("checkout")'), true);
evaluate("state.customerBusy = false; state.shop.cash_allowed = false");
assert.equal(evaluate('customerActionDisabled("checkout")'), true);
evaluate("state.quote.needs_review=true");
assert.equal(evaluate('customerActionDisabled("checkout")'), false);
evaluate("state.shop.available=false");
assert.equal(evaluate('customerActionDisabled("checkout")'), true);
evaluate(`state.owner = {user:{id:"staff", global_role:"user"},
  shop:{slug:"test", role:"staff", permissions:{"prices.manage":true}}, shops:[]};`);
assert.equal(evaluate('availableOwnerNav().map(x=>x[0]).join(",")'), "settings");
assert.equal(evaluate('ownerCan("settings.manage")'), false);
evaluate('state.owner.shop.permissions = {"orders.view":true}');
assert.equal(evaluate('availableOwnerNav().map(x=>x[0]).join(",")'), "overview,orders,queue");
evaluate('state.owner.shop.role = "owner"');
assert.equal(evaluate('ownerCan("staff.manage")'), true);
evaluate('state.owner.user.global_role = "super_admin"; state.owner.shop = null');
assert.equal(evaluate('availableOwnerNav().map(x=>x[0]).join(",")'), "platform");
const tracking = evaluate('trackingTimeline("completed")');
assert(tracking.includes("Printed / ready for pickup"));
assert(!tracking.includes("Collected"));
assert(!evaluate('trackingTimeline("failed")').includes('aria-current="step"'));
evaluate('state.ownerView="platform"; var capture=viewContext("platform");');
assert(evaluate("viewCurrent(capture)"));
evaluate("state.viewEpoch++");
assert(!evaluate("viewCurrent(capture)"));
evaluate('var earlier=viewContext("platform"); var latest=viewContext("platform");');
assert(!evaluate("viewCurrent(earlier)"));
assert(evaluate("viewCurrent(latest)"));
console.log("Frontend helper checks passed: safe escaping, checkout gates, role-aware tools, truthful tracking, and stale response protection.");

// A lost response must recover the committed order, not submit another
// order or start a gateway payment. This includes a now-suspended shop.
(async () => {
  const session = new Map();
  const calls = [];
  const redirects = [];
  context.sessionStorage = {
    getItem: key => session.get(key) || null,
    setItem: (key, value) => session.set(key, value),
    removeItem: key => session.delete(key),
  };
  context.location.search = "?shop=test";
  context.location.replace = target => redirects.push(target);
  context.fakeApi = async (url, options = {}) => {
    calls.push({ url, options });
    if (url.endsWith("/documents")) {
      assert.equal(options.headers["X-Order-Draft"], "original-secret");
      return { documents: [], recovered_order: { ticket: "CP-2026-1", status: "awaiting_payment", payment_method: "razorpay" } };
    }
    throw Object.assign(new Error("Shop unavailable"), { code: "shop_not_found", status: 404 });
  };
  evaluate("api = fakeApi; state.shopSlug = 'test'; state.documents = []; state.shop = null; state.redirectingToTicket = false");
  session.set("smx-draft:test", JSON.stringify({ token: "original-secret", id: "draft-1" }));
  await evaluate("startCustomer()");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url, "/api/public/shops/test");
  assert.equal(calls[1].url, "/api/public/shops/test/documents");
  assert(calls.every(call => !call.options.method || call.options.method === "GET"));
  assert.equal(redirects[0], "/track?shop=test&ticket=CP-2026-1#original-secret");
  assert.deepEqual(JSON.parse(session.get("copera-ticket:test")), { ticket: "CP-2026-1", token: "original-secret" });
  assert.equal(session.has("smx-draft:test"), false);
  assert(evaluate("state.redirectingToTicket && state.customerBusy"));
  assert(evaluate("customerActionDisabled()"));
  assert.equal(await evaluate("restoreDraft()"), true);
  assert.equal(calls.length, 2);
  console.log("Lost-response recovery: suspended shop, original token, canonical tracking URL, no duplicate POST/payment, disabled ordering PASS.");
})().catch(error => { console.error(error); process.exitCode = 1; });
