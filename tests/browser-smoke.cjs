"use strict";

// Actual Chromium CDP smoke test. No npm/browser download is needed on the
// hosted CI runner, which provides Chrome. The browser only visits a throwaway
// loopback Blue Quire shop populated with synthetic data, never a real payment/print.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const base = process.env.COPERA_SMOKE_URL || "http://127.0.0.1:18080";
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
const browser = process.env.COPERA_CHROME;
assert(browser, "Set COPERA_CHROME to an installed Chromium/Chrome executable");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "copera-browser-"));

function makeStudyPdf(file, pages=16) {
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    `<< /Type /Pages /Count ${pages} /Kids [${Array.from({length:pages},(_,i)=>`${4+i*2} 0 R`).join(" ")}] >>`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  for (let i=0;i<pages;i++) {
    const page=4+i*2, content=`BT /F1 20 Tf 45 740 Td (Synthetic study page ${i+1}) Tj ET\n`;
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents ${page+1} 0 R >>`);
    objects.push(`<< /Length ${Buffer.byteLength(content)} >>\nstream\n${content}endstream`);
  }
  let data="%PDF-1.4\n", offsets=[0];
  for(let i=0;i<objects.length;i++){offsets.push(Buffer.byteLength(data));data+=`${i+1} 0 obj\n${objects[i]}\nendobj\n`;}
  const xref=Buffer.byteLength(data);
  data+=`xref\n0 ${offsets.length}\n0000000000 65535 f \n`+offsets.slice(1).map(n=>String(n).padStart(10,"0")+" 00000 n \n").join("")+`trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  fs.writeFileSync(file,data);
}
const file=path.join(tmp,"study.pdf");
makeStudyPdf(file);
const child=spawn(browser,["--headless=new","--no-sandbox","--disable-dev-shm-usage","--disable-gpu",
  "--disable-background-networking","--no-first-run","--no-default-browser-check",
  "--remote-debugging-pipe",`--user-data-dir=${path.join(tmp,"profile")}`],{stdio:["ignore","ignore","pipe","pipe","pipe"]});
let errors="", sequence=0, buffer="", session;
const pending=new Map(), exceptions=[];
child.stderr.on("data",b=>{errors=(errors+b).slice(-4000);});
child.stdio[4].setEncoding("utf8");
child.stdio[4].on("data",chunk=>{
  buffer+=chunk;
  let end;
  while((end=buffer.indexOf("\0"))!==-1){
    const raw=buffer.slice(0,end);buffer=buffer.slice(end+1);
    if(!raw)continue;
    const msg=JSON.parse(raw);
    if(msg.id&&pending.has(msg.id)){
      const p=pending.get(msg.id);pending.delete(msg.id);clearTimeout(p.timer);
      msg.error?p.reject(new Error(JSON.stringify(msg.error))):p.resolve(msg.result||{});
    } else if(msg.method==="Runtime.exceptionThrown") { const d=msg.params?.exceptionDetails; exceptions.push(d?.exception?.description || `${d?.text || "JavaScript exception"} (${d?.url || ""}:${d?.lineNumber || 0})`); }
  }
});
child.on("error",err=>{for(const p of pending.values())p.reject(err);pending.clear();});
child.on("exit",(code,signal)=>{for(const p of pending.values())p.reject(new Error(`Chrome exited (${code}/${signal}): ${errors}`));pending.clear();});
function cdp(method,params={},sid=session) {
  return new Promise((resolve,reject)=>{
    const id=++sequence;
    const timer=setTimeout(()=>{pending.delete(id);reject(new Error(`CDP timeout: ${method}: ${errors}`));},method === "Target.createTarget" ? 60000 : 15000);
    pending.set(id,{resolve,reject,timer});
    child.stdio[3].write(JSON.stringify({id,method,params,...(sid?{sessionId:sid}:{})})+"\0");
  });
}
async function evaluate(expression) {
  const r=await cdp("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true});
  if(r.exceptionDetails)throw new Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);
  return r.result?.value;
}
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(expression,name,ms=30000) {
  const stop=Date.now()+ms;
  while(Date.now()<stop){
    try{if(await evaluate(expression))return;}catch{}
    await pause(200);
  }
  const body=await evaluate("document.body?.innerText?.slice(0,1500)").catch(()=>"(unavailable)");
  const layout=await evaluate("JSON.stringify({viewport:innerWidth,doc:document.documentElement.scrollWidth,wide:[...document.querySelectorAll('main, .admin-content, .pf-card, .table-wrap, .pf-mobile nav')].map(el=>({cls:el.className,client:el.clientWidth,scroll:el.scrollWidth,right:Math.round(el.getBoundingClientRect().right)}))})").catch(()=>"unknown");
  throw new Error(`Timed out: ${name}. Page: ${body}. Layout: ${layout}. Browser: ${errors}`);
}
const click=selector=>evaluate(`(()=>{const all=[...document.querySelectorAll(${JSON.stringify(selector)})];(all.find(el=>el.getClientRects().length)||all[0]).click()})()`);
async function select(selector,value) {
  const target=JSON.stringify(selector);
  await until(`document.querySelector(${target}) && !document.querySelector(${target}).disabled && !document.querySelector(${target}).closest('[inert]')`,`enabled control ${selector}`);
  return evaluate(`(()=>{const el=document.querySelector(${target});if(el.disabled||el.closest('[inert]')) throw new Error('Control is not ready');el.value=${JSON.stringify(value)};el.dispatchEvent(new Event("change",{bubbles:true}));return true})()`);
}

(async()=>{
  const {targetId}=await cdp("Target.createTarget",{url:"about:blank"},null);
  ({sessionId:session}=await cdp("Target.attachToTarget",{targetId,flatten:true},null));
  await cdp("Page.enable");
  await cdp("Runtime.enable");
  await cdp("Emulation.setDeviceMetricsOverride",{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await cdp("Page.navigate",{url:base+"/?shop=browser-ci"});
  await until("document.querySelector('#file-picker') && !document.querySelector('#file-picker').disabled","customer upload");
  await until("document.title.includes('Blue Quire') && document.querySelector('.wordmark-text strong')?.textContent==='Blue Quire' && document.querySelector('.wordmark-mark')?.naturalWidth===144","customer brand and icon");
  assert(await evaluate("fetch('/static/brand-512.png').then(r=>r.ok&&r.headers.get('Content-Type')==='image/png')"),"install icon is served with its declared MIME type");
  const {root}=await cdp("DOM.getDocument");
  const {nodeId}=await cdp("DOM.querySelector",{nodeId:root.nodeId,selector:"#file-picker"});
  await cdp("DOM.setFileInputFiles",{nodeId,files:[file]});
  await until("document.querySelector('[data-document]') && state.quote?.items?.[0]?.pages===16","16-page PDF upload and quote");
  assert.equal(await evaluate("document.querySelector('main[data-customer-stage]').dataset.transition"),"forward","first upload transitions forward");
  assert(await evaluate("Boolean(document.querySelector('[data-document]').compareDocumentPosition(document.querySelector('.upload-zone')) & Node.DOCUMENT_POSITION_FOLLOWING)"),"print settings immediately precede add more files");
  assert(await evaluate("document.activeElement.matches('[data-document-heading]')"),"first upload moves focus to the print settings");
  await select('[data-doc-setting="pages_per_sheet"]',"4");
  await until("state.quote?.items?.[0]?.physical_sheets===4 && !state.customerBusy","four pages per printed side");
  assert(await evaluate("!document.querySelector('main[data-customer-stage]').hasAttribute('data-transition')"),"repricing never replays the step entrance");
  await select('[data-doc-setting="sides"]',"double");
  await until("state.quote?.items?.[0]?.physical_sheets===2 && state.quote.total_paise===250 && !state.customerBusy","duplex sheet count and rupee quote");
  await click("[data-preview-upload]");
  await until("document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('[data-preview-position]')?.textContent==='Side 1 of 4' && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","real composed PNG preview");
  assert(await evaluate("document.querySelector('.preview-stage').classList.contains('preview-fit') && document.querySelector('[data-preview-status]').hidden"),"fit mode and loading state");
  // Delay only the next genuine preview fetch so we can verify the old image
  // remains mounted and covered by an explicit loading state, without racing.
  await evaluate("window.savedFetch=window.fetch;window.fetch=(...args)=>String(args[0]).includes('/preview?')?new Promise(resolve=>setTimeout(()=>resolve(window.savedFetch(...args)),400)):window.savedFetch(...args)");
  await click("[data-next]");
  await until("document.querySelector('.preview-stage[aria-busy=true] img')?.naturalWidth>0 && !document.querySelector('[data-preview-status]').hidden","retains previous image behind clear busy overlay");
  await until("document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('[data-preview-position]')?.textContent==='Side 2 of 4' && document.querySelector('[data-preview-status]').hidden","preview pagination");
  await evaluate("window.fetch=window.savedFetch");
  await select("[data-zoom]","150");
  assert.equal(await evaluate("document.querySelector('.preview-stage img').style.width"),"150%");
  assert(await evaluate("!document.querySelector('.preview-stage').classList.contains('preview-fit')"),"zoom leaves fit mode");
  await select('[data-preview-setting="pages_per_sheet"]',"2");
  await until("state.quote.items[0].physical_sheets===4 && document.querySelector('[data-preview-position]')?.textContent==='Side 1 of 8' && document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","live modal layout recomposes and reprices");
  assert.equal(await evaluate("document.querySelector('[data-zoom]').value"),"150");
  await select('[data-preview-setting="pages_per_sheet"]',"4");
  await until("state.quote.items[0].physical_sheets===2 && document.querySelector('[data-preview-position]')?.textContent==='Side 1 of 4' && document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","live modal 4-up restored");
  await select('[data-preview-setting="orientation"]',"portrait");
  await until("document.querySelector('.preview-stage img')?.naturalHeight>document.querySelector('.preview-stage img')?.naturalWidth && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","portrait preview changes actual composed image");
  await select('[data-preview-setting="color"]',"color");
  await until("state.quote.total_paise===1000 && document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","live color quote and rendering");
  await select('[data-preview-setting="color"]',"bw");
  await until("state.quote.total_paise===250 && document.querySelector('.preview-stage img')?.naturalWidth>0 && document.querySelector('.preview-stage')?.getAttribute('aria-busy')==='false' && document.querySelector('[data-preview-status]')?.hidden","live grayscale returns original quote");
  await cdp("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:2,mobile:true});
  await select('[data-zoom]',"100");
  await until("document.querySelector('.preview-stage.preview-fit img')?.naturalWidth>0 && document.querySelector('.preview-modal').getBoundingClientRect().width<=window.innerWidth+1","mobile preview fits screen");
  assert(await evaluate("document.querySelector('.preview-stage img').getBoundingClientRect().height<=document.querySelector('.preview-stage').clientHeight+1"),"entire fit-mode printed side is visible");
  assert(await evaluate("getComputedStyle(document.querySelector('.preview-tools select')).fontSize==='16px'"),"mobile preview controls avoid iOS text zoom");
  await click(".modal [data-modal-close]");
  await until("document.documentElement.scrollWidth<=window.innerWidth+2","mobile customer no horizontal overflow");
  assert(await evaluate("document.querySelector('[data-binding-choice][value=no]').checked"),"binding is opt-in and defaults off");
  await click('[data-binding-choice][value=yes]');
  await until("state.quote.total_paise===1750 && document.querySelector('[data-binding-choice][value=yes]').checked && !state.customerBusy","binding priced once per copy, after 4-up duplex");
  await click('[data-binding-choice][value=no]');
  await until("state.quote.total_paise===250 && !state.customerBusy","removing binding restores print-only total");
  await click('[data-binding-choice][value=yes]');
  await until("state.quote.total_paise===1750 && !state.customerBusy","reselect binding for checkout");
  await click("[data-go-checkout]");
  await until("document.querySelector('[data-place-order]:not([disabled])')","checkout review");
  assert(await evaluate("document.querySelector('.finishing-summary').textContent.includes('Binding')"),"checkout explicitly identifies finishing");
  await evaluate("document.querySelector('#customer-name').value='Browser QA';document.querySelector('#customer-name').dispatchEvent(new Event('input',{bubbles:true}))");
  await click("[data-place-order]");
  await until("state.placedOrder?.ticket && state.placedOrder.payment_status==='pending'","synthetic counter order only");
  const boundOrderId=await evaluate("state.placedOrder.id");
  assert(await evaluate("state.placedOrder.items[0].add_ons.includes('binding')"),"order retains binding preference");
  await cdp("Page.navigate",{url:base+"/admin?shop=browser-ci"});
  await until("document.querySelector('#login-email') && document.title.includes('Blue Quire') && document.body.innerText.includes('Blue Quire')","branded owner sign-in");
  await evaluate("document.querySelector('#login-email').value='browser-owner@example.test';document.querySelector('#login-password').value='browser-ci-synthetic-passphrase-123';document.querySelector('[data-owner-login]').requestSubmit()");
  await until("state.owner?.shop?.slug==='browser-ci' && document.body.innerText.includes('Browser CI Print Studio')","authenticated shop workspace");
  await until("document.querySelector('.counter-board') && document.querySelector('.shift-brief') && document.querySelector('.work-lane')","shop counter brief and work lanes");
  assert(await evaluate("document.querySelector('#owner-content').classList.contains('workspace-enter')"),"workspace entrance animates once");
  await evaluate("loadOwnerView()");
  assert(await evaluate("!document.querySelector('#owner-content').classList.contains('workspace-enter')"),"background data refresh does not replay workspace animation");
  await cdp("Emulation.setDeviceMetricsOverride",{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await until("document.querySelector('.admin-sidebar').getBoundingClientRect().width>0 && document.documentElement.scrollWidth<=window.innerWidth+2","desktop shop workspace and sidebar");
  await cdp("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:2,mobile:true});
  await cdp("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"reduce"}]});
  assert(await evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"),"reduced motion preference active");
  await until("document.documentElement.scrollWidth<=window.innerWidth+2","mobile admin no horizontal overflow");
  await evaluate("window.originalSidebar=document.querySelector('.admin-sidebar')");
  await click('[data-order-lane="payment_verification"]');
  await until("document.querySelector('[data-filter=status]')?.value==='payment_verification'","price review lane routes to filtered tickets");
  assert.equal(await evaluate("getComputedStyle(document.querySelector('#owner-content')).animationName"),"none","reduced-motion preference suppresses route animation");
  assert(await evaluate("window.originalSidebar===document.querySelector('.admin-sidebar')"),"workspace navigation preserves the sidebar DOM");
  await click("[data-clear-filters]");
  await until("document.querySelector('[data-ticket-open]')","clear filters reveals real synthetic ticket");
  await evaluate("const inp=document.querySelector('[data-filter=search]');inp.value='Browser';inp.dispatchEvent(new Event('input',{bubbles:true}));");
  await until(`state.ownerFilters.search==='Browser' && document.querySelector('[data-ticket-open="${boundOrderId}"]')`,"debounced order search returns matching ticket");
  await click("[data-clear-filters]");
  await until("state.ownerFilters.search==='' && document.querySelector('[data-ticket-open]')","clearing debounced search restores list");
  await click(`[data-ticket-open="${boundOrderId}"]`);
  await until("document.querySelector('.binding-required')?.textContent.includes('Binding')","owner sees the per-copy finishing requirement");
  await click("[data-back-orders]");
  await until("document.querySelector('[data-ticket-open]')","return to order list after reviewing finishing");
  await click("[data-change-password]");
  await until("document.querySelector('.session-panel .session-list li')","active session manager loads inside account security dialog");
  await click(".modal [data-modal-close]");
  await until("!document.querySelector('[role=dialog]')","close account security dialog");
  await click("[data-more-tools]");
  await until("document.querySelector('[role=dialog] [data-menu-view=payments]')","mobile workspace menu contains finance tools for owner");
  await cdp("Input.dispatchKeyEvent",{type:"keyDown",key:"Escape",code:"Escape",windowsVirtualKeyCode:27});
  await cdp("Input.dispatchKeyEvent",{type:"keyUp",key:"Escape",code:"Escape",windowsVirtualKeyCode:27});
  await until("!document.querySelector('[role=dialog]')","Escape closes menu");
  await click('.admin-mobilebar [data-owner-view="queue"]');
  await until("document.querySelector('[data-job-group=history]')","queue work/history controls");
  await click('[data-job-group="history"]');
  await until("document.querySelector('[data-job-group=history]')?.getAttribute('aria-pressed')==='true'","queue history selection");
  await cdp("Emulation.setDeviceMetricsOverride",{width:320,height:700,deviceScaleFactor:2,mobile:true});
  await until("document.documentElement.scrollWidth<=window.innerWidth+2","320px admin no horizontal overflow");
  assert(await evaluate("document.title.includes('Blue Quire') && document.body.innerText.includes('Blue Quire')"),"branded admin workspace");
  await evaluate("setOwnerView('billing')");
  await until("document.querySelectorAll('.plan-list li').length===4 && document.querySelectorAll('.usage-meters .usage-meter').length===2 && document.documentElement.scrollWidth<=window.innerWidth+2","owner plan and usage");
  await cdp("Emulation.setDeviceMetricsOverride",{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await evaluate("setOwnerView('agent')");
  await until("document.querySelector('.routing-preview-grid') && document.querySelector('[data-add-printer]') && document.querySelector('[data-detect-printers]') && document.documentElement.scrollWidth<=window.innerWidth+2","Printers & Automation view with Detect button loads on desktop");
  await click("[data-detect-printers]");
  await until("document.querySelector('[data-detection-banner]')","Detect printers scan banner displays result");
  await click("[data-add-printer]");
  await until("document.querySelector('[data-printer-form]')","add printer modal opens");
  await evaluate("(()=>{const f=document.querySelector('[data-printer-form]');f.elements.name.value='Canon L3110';f.elements.display_name.value='Counter B&W';f.querySelector('input[name=role][value=bw]').checked=true;f.elements.color.checked=false;f.elements.is_default.checked=true;f.requestSubmit();})()");
  await until("!document.querySelector('.modal') && state.printerData?.printers?.length===1 && document.querySelector('.routing-preview-grid')?.innerText.includes('Canon L3110')","Canon L3110 added as B&W and preview updates");
  await click("[data-add-printer]");
  await until("document.querySelector('[data-printer-form]')","add second printer modal opens");
  await evaluate("(()=>{const f=document.querySelector('[data-printer-form]');f.elements.name.value='HP 540';f.elements.display_name.value='Color Ink Tank';f.querySelector('input[name=role][value=color]').checked=true;f.elements.color.checked=true;f.elements.duplex.checked=true;f.requestSubmit();})()");
  await until("!document.querySelector('.modal') && state.printerData?.printers?.length===2 && document.querySelector('.routing-preview-grid')?.innerText.includes('HP 540')","HP 540 added as Color and auto-routing matrix maps B&W and Color separately");
  await evaluate("(()=>{const f=document.querySelector('[data-workflow-quick]');f.querySelector('input[value=agent_approve]').checked=true;f.requestSubmit();})()");
  await until("state.settings?.printing?.automatic_enabled===true","owner enables Agent + approval automation mode");
  await evaluate("document.querySelector('[data-edit-printer]')?.click()");
  await until("document.querySelector('[data-printer-form]')","edit printer modal opens");
  await evaluate("(()=>{const f=document.querySelector('[data-printer-form]');f.elements.display_name.value='Main Desk B&W';f.requestSubmit();})()");
  await until("!document.querySelector('.modal') && document.body.innerText.includes('Main Desk B&W')","printer edit persists in UI");
  await click("[data-add-printer]");
  await until("document.querySelector('[data-printer-form]')","add temporary printer for remove test");
  await evaluate("(()=>{const f=document.querySelector('[data-printer-form]');f.elements.name.value='Temp Remove Printer';f.requestSubmit();})()");
  await until("!document.querySelector('.modal') && state.printerData?.printers?.length===3","temporary printer created");
  await evaluate("(()=>{window.__origConfirm=window.confirm;window.confirm=()=>true;const cards=[...document.querySelectorAll('[data-printer-card]')];const c=cards.find(x=>x.innerText.includes('Temp Remove Printer'));c.querySelector('[data-delete-printer]').click();})()");
  await until("state.printerData?.printers?.length===2 && !document.body.innerText.includes('Temp Remove Printer')","printer deleted cleanly");
  await evaluate("if(window.__origConfirm){window.confirm=window.__origConfirm;delete window.__origConfirm;}");
  await evaluate(`openOrder(${JSON.stringify(boundOrderId)})`);
  await until("document.querySelector('.printer-route-note')?.textContent.includes('Canon L3110')","order detail shows auto-matched B&W Canon L3110 printer");
  await evaluate("setOwnerView('settings'); state.settingsTab='printing'; loadOwnerView();");
  await until("document.querySelector('.printer-summary-banner')?.innerText.includes('Main Desk B&W') && document.querySelector('[data-detect-printers]')","printing settings displays configured printers, Detect button, and simplified mode cards");
  await cdp("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:2,mobile:true});
  await evaluate("setOwnerView('agent')");
  await until("document.querySelector('.printer-cards-grid') && document.documentElement.scrollWidth<=window.innerWidth+2","Printers Studio has zero horizontal overflow on mobile");
  await cdp("Page.navigate",{url:base+"/platform"});
  await until("document.body.innerText.includes('Platform access restricted')","shop owner cannot access platform console");
  await click("[data-platform-logout]");
  await until("document.querySelector('#login-email')","platform sign-in");
  await evaluate("document.querySelector('#login-email').value='browser-admin@example.test';document.querySelector('#login-password').value='browser-platform-synthetic-123';document.querySelector('[data-owner-login]').requestSubmit()");
  await until("document.querySelector('.pf-hero-number') && state.platformData?.analytics.shops===2","platform admin sees both isolated shops");
  await cdp("Emulation.setDeviceMetricsOverride",{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await until("document.documentElement.scrollWidth<=window.innerWidth+2 && document.querySelector('.platform-sidebar').getBoundingClientRect().width>0","desktop platform console");
  assert(await evaluate("state.platformData.analytics.today_orders===1 && document.querySelectorAll('[data-chart] svg').length===2 && state.platformData.billing.totals.trial_shops===2 && document.querySelector('.pf-start')"),"real cross-shop metrics, charts and an honest no-revenue state");
  await click('[data-platform-view="shops"]');
  await until("document.querySelector('[data-create-shop-open]') && document.body.innerText.includes('Second CI Shop')","tenant directory");
  await click('[data-create-shop-open]');
  await until("document.querySelector('[data-create-shop]')","onboarding form");
  await click(".modal [data-modal-close]");
  await click('[data-shop-open]');
  await until("document.querySelector('.pf-drawer [data-pay]')","shop details drawer");
  await click('.pf-drawer [data-pay]');
  await until("document.querySelector('[data-pay-form]')?.elements.amount.value==='499'","payment form fills the plan price");
  await click('[data-pay-form] [type=submit]');
  await until("!document.querySelector('.modal') && state.platformData.billing.totals.mrr_paise===49900","recorded plan payment becomes recurring revenue");
  await click('[data-platform-view="billing"]');
  await until("document.querySelectorAll('.pf-plans li').length===4 && document.querySelector('[data-void]')","editable plans and payment ledger");
  await click('[data-platform-view="finance"]');
  await until("document.body.innerText.includes('It is not Blue Quire income')","truthful financial labels");
  await click('[data-platform-view="operations"]');
  await until("document.body.innerText.includes('Manual / no agent')","manual shops not labelled offline");
  await click('[data-platform-view="activity"]');
  await until("document.querySelector('.pf-table') && document.body.innerText.includes('Auth login')","audit log available");
  await cdp("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:2,mobile:true});
  await until("document.documentElement.scrollWidth<=window.innerWidth+2","mobile platform no horizontal overflow");
  await cdp("Page.navigate",{url:base+"/pricing"});
  await until("document.querySelectorAll('.plan').length===4 && document.body.innerText.includes('2,500 pages') && document.documentElement.scrollWidth<=window.innerWidth+2","public pricing page follows the saved plans");
  await cdp("Page.navigate",{url:base+"/signup"});
  await until("document.querySelector('[data-signup-form]') && document.documentElement.scrollWidth<=window.innerWidth+2","shop sign-up form");
  await evaluate("Object.entries({shop_name:'Third CI Shop',address:'Synthetic address',owner_name:'CI Owner',phone:'9876543210',email:'third@example.test',password:'synthetic-signup-123'}).forEach(([k,v])=>{document.querySelector(`[name=${k}]`).value=v});document.querySelector('[name=accept_terms]').checked=true;document.querySelector('[data-signup-form]').requestSubmit()");
  await until("document.querySelector('.setup-card')?.textContent.includes('Wait for our call') && document.querySelector('[data-setup=printers]')","new owner lands on setup checklist including printer setup step");
  await click('[data-setup="printers"]');
  await until("document.querySelector('[data-add-printer]') && document.documentElement.scrollWidth<=window.innerWidth+2","setup checklist printer button opens guided Printers Studio cleanly");
  await evaluate("setOwnerView('overview')");
  await until("document.querySelector('.setup-card')","overview setup checklist restored before opening poster");
  await evaluate("window.AccountPages.showPoster()");
  await until("document.querySelector('.poster img')?.naturalWidth>0 && document.documentElement.scrollWidth<=window.innerWidth+2","counter poster with its QR");
  await cdp("Page.navigate",{url:base+"/?shop=third-ci-shop"});
  await until("document.body.innerText.includes('getting ready')","an unapproved shop takes no customer files");
  await cdp("Page.navigate",{url:base+"/reset"});
  await until("document.body.innerText.includes('Link not complete')","reset page needs a full link");
  await cdp("Page.navigate",{url:base+"/legal"});
  await until("document.title.includes('Blue Quire') && document.body.innerText.includes('Blue Quire')","branded legal and trust centre");
  assert.deepEqual(exceptions,[],"uncaught browser exceptions");
  console.log("Actual Chrome smoke passed: upload → 4-up → duplex quote → live preview → mobile checkout → authenticated mobile admin.");
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>{
  child.kill("SIGTERM");
  setTimeout(()=>{try{fs.rmSync(tmp,{recursive:true,force:true});}catch{}},500).unref();
});
