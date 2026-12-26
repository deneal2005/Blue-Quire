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
const script = name => fs.readFileSync(path.join(__dirname, "../static", name), "utf8");
// Staff pages load workspace.js before app.js. Customer pages load only app.js.
assert.doesNotMatch(script("index.html"), /workspace\.js|account\.js/);
assert.match(script("workspace.html"), /account\.js[\s\S]*workspace\.js[\s\S]*app\.js/);
assert.match(script("platform.html"), /account\.js[\s\S]*workspace\.js[\s\S]*app\.js/);
const app = script("workspace.js") + script("app.js");
assert.match(app, /startApplication\(\);\s*$/);
vm.runInContext(app.replace(/startApplication\(\);\s*$/, ""), context);
const evaluate = (source) => vm.runInContext(source, context);
assert.equal(JSON.stringify(evaluate('withBinding(["stapling"],true)')),'["binding","stapling"]');
assert.equal(JSON.stringify(evaluate('withBinding(["binding","stapling"],false)')),'["stapling"]');
assert.equal(evaluate('finishingLabel({copies:2,add_ons:["binding"]})'),'Binding × 2');
assert.match(evaluate('renderBindingChoice({id:"demo",settings:{copies:2,add_ons:[]}},null,{add_ons:["binding"],add_on_prices_paise:{binding:1500}})'), /No binding[\s\S]*Binding[\s\S]*₹15\.00 per copy/);
assert.equal(evaluate('renderBindingChoice({id:"demo",settings:{copies:1,add_ons:[]}},null,{add_ons:[]})'),'');
assert.match(evaluate('renderBindingChoice({id:"demo",settings:{copies:2,add_ons:["binding"]}},null,{add_ons:[]})'), /Not currently offered/);
assert.match(evaluate('bindingConfirmation(true)'), /every copy.*binding is complete/);

// Navigation animations only run on meaningful changes. A repricing or poll
// never replays a view transition; backward movement is distinct.
assert.equal(evaluate('stageTransition("", "upload")'),"enter");
assert.equal(evaluate('stageTransition("upload", "configure")'),"forward");
assert.equal(evaluate('stageTransition("configure", "configure")'),"");
assert.equal(evaluate('stageTransition("checkout", "configure")'),"back");
assert.equal(evaluate('stageTransition("checkout", "ticket")'),"forward");

// Brand surfaces share the new product name and one canonical icon. Preserve
// the legacy session key tested below so saved customer tickets survive the rebrand.
assert.match(evaluate('wordmark("Shop workspace")'), /Blue Quire/);
assert.match(evaluate('wordmark("Shop workspace")'), /\/static\/brand-192\.png/);
for (const name of ['index.html','workspace.html','legal.html']) {
  const html=fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
  assert.match(html, /Blue Quire/);
  assert.doesNotMatch(html, /Copera|Smart Xerox/);
}
const manifest=JSON.parse(fs.readFileSync(path.join(__dirname,'../static/manifest.webmanifest'),'utf8'));
assert.equal(manifest.short_name,'Blue Quire');
assert.deepEqual(manifest.icons.map(icon=>icon.sizes),['192x192','512x512']);
for (const size of [64,192,512]) {
 const img=fs.readFileSync(path.join(__dirname,`../static/brand-${size}.png`));
 assert.deepEqual([...img.subarray(0,8)],[137,80,78,71,13,10,26,10]);
 assert.equal(img.readUInt32BE(16),size);
 assert.equal(img.readUInt32BE(20),size);
}
assert.doesNotMatch(app, /Copera|Smart Xerox/);
// Blue Quire's brand colors must preserve readable action and status contrast.
const css=fs.readFileSync(path.join(__dirname,'../static/styles.css'),'utf8');
const token=name=>css.match(new RegExp(`--${name}:\\s*(#[0-9a-f]{6})`,'i'))[1];
function relativeLuminance(hex) {
  const channels=[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255)
    .map(c=>c<=.04045 ? c/12.92 : ((c+.055)/1.055)**2.4);
  return .2126*channels[0]+.7152*channels[1]+.0722*channels[2];
}
const contrast=(fg,bg)=>{
 const a=relativeLuminance(fg),b=relativeLuminance(bg);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
};
for(const [fg,bg] of [['ink','paper'],['muted','surface'],['surface','accent'],['sidebar-text','ink'],['success','success-soft'],['warning','warning-soft'],['danger','danger-soft']])
 assert(contrast(token(fg),token(bg))>=4.5,`palette contrast: ${fg}/${bg}`);
assert(contrast(token('focus'),token('surface'))>=3);
assert(contrast(token('line-strong'),token('surface'))>=3);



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

// Shop-shift totals must be grounded in the whole-shop snapshot, never in
// the newest five tickets or an assumed zero when the field is unavailable.
evaluate(`state.owner = {user:{id:"op",global_role:"shop_user"},shop:{slug:"demo",role:"owner"},shops:[]};
 var d={today:"2026-12-22",total_orders:20,today_orders:2,pending_orders:3,printing_orders:1,completed_orders:7,
 today_revenue_paise:25000,order_status_counts:{confirmed:7,failed:1,payment_verification:3,awaiting_payment:4},print_agents_online:0,
 printed:{printed_sides:13,physical_sheets:8}};`);
assert.equal(evaluate('counterFocus(d).status'), "failed");
assert.equal(evaluate('counterFocus({...d,order_status_counts:{confirmed:4,payment_verification:1}}).status'), "payment_verification");
assert.equal(evaluate('laneCount(d,"cancelled")'), 0);
assert.equal(evaluate('laneCount({},"cancelled")'), null);
assert.equal(evaluate('counterFocus({total_orders:0}).link'), true);
assert.equal(evaluate('counterFocus({total_orders:6}).view'), "queue");
let brief = evaluate('renderCounterBrief(d,null)');
assert.match(brief,/Tickets couldn’t load/);
assert.doesNotMatch(brief,/No tickets yet/);
assert.match(brief,/No recent agent heartbeat/);
assert.match(brief,/Gross collected/);
assert.match(brief,/Printed sides/);
assert.match(brief,/Physical sheets/);
evaluate('state.owner.shop.role="staff"; state.owner.shop.permissions={"orders.view":true}');
brief = evaluate('renderCounterBrief(d,[])');
assert.match(brief,/No tickets yet/);
assert.doesNotMatch(brief,/Gross collected|View Print Agents/);
assert.doesNotMatch(brief,/Net collected today|Collection breakdown/);
assert.equal(evaluate('permittedTicketStages({status:"completed",payment_status:"paid",documents:[],print_jobs:[]}).length'),0);
assert.equal(evaluate('permittedTicketStages({status:"printing",payment_status:"paid",documents:[{id:"d"}],print_jobs:[{document_id:"d",status:"printing"}]}).includes("completed")'),false);
assert.equal(evaluate('permittedTicketStages({status:"printing",payment_status:"paid",documents:[{id:"d"}],print_jobs:[{document_id:"d",status:"completed"}]}).includes("ready_for_collection")'),true);
assert.match(evaluate('priceReceipt({items:[{name:"<file>",needs_review:true,total_paise:0}],needs_review:true})'),/Awaiting review/);
const ticket = evaluate(`counterTicketRows([{id:"a",ticket:"TEST",customer_name:"<svg>",document_count:1,status:"payment_verification",payment_status:"pending",total_paise:0}])`);
assert.match(ticket,/&lt;svg&gt;/);
assert.match(ticket,/Price in review/);
assert.doesNotMatch(ticket,/₹0/);
const pendingTickets = evaluate(`counterTicketRows([
  {id:"b",ticket:"CASH-1",customer_name:"Asha",document_count:1,status:"awaiting_payment",payment_status:"pending",payment_method:"counter",payment_claimed:0,total_paise:400},
  {id:"c",ticket:"UPI-1",customer_name:"Ravi",document_count:1,status:"awaiting_payment",payment_status:"pending",payment_method:"upi",payment_claimed:1,payment_reference:"412345678901",total_paise:1000}
])`);
assert.match(pendingTickets, /Cash pending/);
assert.match(pendingTickets, /Verify UPI · 412345678901/);
assert.match(evaluate('renderShopQueueBanner({active_orders:3,printer_state:"printing",currently_printing_ticket:"CP-01"})'), /Printer busy · 3 orders in queue.*CP-01/s);
assert.match(evaluate(`renderOrderQueueCard({ticket:"CP-03",status:"queued",queue:{in_queue:true,position:3,ahead_count:2,total_in_line:3,ahead_tickets:["CP-01","CP-02"],printer_state:"printing",printing_now:1,wait_reason:"Waiting in queue",assigned_printer:"Canon L3110"}})`), /Token CP-03.*#3 of 3.*Printing: CP-01.*You \(#3\): CP-03/s);
evaluate('state.shop = {available:true, pricing_ready:true, cash_allowed:true, geofence:{enabled:true, configured:true, radius_meters:100}}; state.locationCheck = null;');
assert.equal(evaluate('customerActionDisabled("checkout")'), true);
evaluate('state.locationCheck = {allowed:true, distance_meters:24, radius_meters:100};');
assert.equal(evaluate('customerActionDisabled("checkout")'), false);
assert.equal(evaluate('jobInGroup({status:"failed"},"work") && jobInGroup({status:"submitted"},"check") && !jobInGroup({status:"completed"},"work") && jobInGroup({status:"cancelled"},"history")'),true);
assert.equal(evaluate('activeOrderFilterCount({...cleanOrderFilters(),status:"confirmed",offset:25})'),1);
const grouped = evaluate('groupedWorkspaceNav(availableOwnerNav(),([id])=>id)');
assert.match(grouped,/Counter/);
assert.doesNotMatch(grouped,/Shop management|Administration/);
console.log("Counter workspace checks passed: actionable priorities, truthful metrics, role-scoped navigation, ticket dates, review prices, filter and queue groups.");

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
