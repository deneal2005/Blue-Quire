"use strict";

const root = document.getElementById("app");
const state = {
  shop: null,
  shopSlug: "",
  draftToken: "",
  draftId: "",
  documents: [],
  quote: null,
  uploadXhr: null,
  customerStage: "upload",
  placedOrder: null,
  trackingToken: "",
  owner: null,
  csrf: "",
  ownerView: "overview",
  platformView: "overview",
  ownerOrders: [],
  ownerFilters: { search: "", status: "", payment_status: "", from: "", to: "", offset: 0 },
  orderFiltersExpanded: false,
  queueFilter: "work",
  selectedOrder: null,
  settings: null,
  agents: [],
  settingsTab: "profile",
  settingError: "",
  notifications: [],
  checkout: { name: "", phone: "", method: "" },
  customerBusy: false,
  redirectingToTicket: false,
  placingOrder: false,
  payPending: false,
  paymentUnknown: false,
  viewEpoch: 0,
  viewLoads: {},
  adminMutation: false,
};

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[char]));
const money = (paise) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 }).format((Number(paise) || 0) / 100);
const dateTime = (value) => value && !Number.isNaN(Date.parse(value)) ? new Date(value).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" }) : "—";
const pretty = (value) => {
  const text = String(value || "—").replaceAll("_", " ").replaceAll(".", " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1).replace(/\bbw\b/g, "B&W");
};
const sizeLabel = (bytes) => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;

// Animate meaningful navigation only, never polling, repricing, or repainting
// an unchanged view. Motion is an enhancement; the DOM and state update first.
const CUSTOMER_STAGES = ["upload", "configure", "checkout", "ticket"];
function stageTransition(previous, next) {
  if (previous === next) return "";
  if (!CUSTOMER_STAGES.includes(previous)) return "enter";
  return CUSTOMER_STAGES.indexOf(next) < CUSTOMER_STAGES.indexOf(previous) ? "back" : "forward";
}
function reduceMotion() {
  return typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}
function revealHeading(element) {
  if (!element || state.modal) return;
  element.tabIndex = -1;
  element.focus({preventScroll:true});
  element.scrollIntoView({block:"start",behavior:reduceMotion() ? "auto" : "smooth"});
}
function displayQuoteKey() {
  return state.quote?.needs_review ? "review" : state.quote ? String(state.quote.total_paise) : "";
}

function toast(message, kind = "") {
  let region = document.querySelector(".toast-region");
  if (!region) {
    region = document.createElement("div");
    region.className = "toast-region";
    region.setAttribute("role", "status");
    region.setAttribute("aria-live", "polite");
    document.body.append(region);
  }
  const item = document.createElement("div");
  item.className = `toast ${kind}`;
  if (kind === "error") item.setAttribute("role", "alert");
  item.textContent = message;
  region.append(item);
  // Give error messages longer to read; fade out without shifting the page.
  setTimeout(() => {
    if (!item.isConnected) return;
    if (reduceMotion()) item.remove();
    else { item.classList.add("toast-exit"); setTimeout(() => item.remove(), 180); }
  }, kind === "error" ? 6500 : 4200);
}

async function copyText(text, message) {
  try { await navigator.clipboard.writeText(text); toast(message, "success"); }
  catch { toast("Could not copy. Select the text and copy it.", "error"); }
}

async function api(path, options = {}) {
  const method = options.method || "GET";
  const headers = new Headers(options.headers || {});
  if (options.body !== undefined && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (state.owner?.shop && path.startsWith("/api/admin/")) headers.set("X-Shop-Slug", state.owner.shop.slug);
  if (state.csrf && ["POST", "PUT", "PATCH", "DELETE"].includes(method)
      && (path.startsWith("/api/admin/") || path.startsWith("/api/super-admin/") || path.startsWith("/api/auth/"))) {
    headers.set("X-CSRF-Token", state.csrf);
  }
  const response = await fetch(path, {
    method, headers, credentials: "same-origin",
    body: options.body === undefined ? undefined : options.body instanceof FormData ? options.body : JSON.stringify(options.body),
    cache: "no-store", signal: options.signal,
  });
  const isJson = response.headers.get("content-type")?.includes("application/json");
  const result = isJson ? await response.json() : await response.text();
  if (!response.ok) {
    const error = new Error(result?.error?.message || `Request failed (${response.status}).`);
    error.status = response.status;
    error.code = result?.error?.code;
    throw error;
  }
  return result;
}

const paths = {
  upload: "M7 18H6a5 5 0 0 1-.6-10A7 7 0 0 1 19 9a4.5 4.5 0 0 1-1 9h-1M12 21V10m-4 4 4-4 4 4",
  file: "M14 2H5v20h14V7l-5-5v5h5M9 12h6m-6 4h4",
  billing: "M4 20V10m5 10V4m5 16v-7m5 7V8",
  receipt: "M5 3l3 2 4-2 4 2 3-2v18l-3-2-4 2-4-2-3 2zM9 10h6m-6 4h4",
  shop: "M3 10l2-7h14l2 7a3 3 0 0 1-6 0 3 3 0 0 1-6 0 3 3 0 0 1-6 0M5 14v7h14v-7M10 21v-5h4v5",
  pin: "M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",
  shield: "M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
  arrow: "M4 12h16m-7-7 7 7-7 7",
  track: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
  overview: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  queue: "M3 5h18M3 12h18M3 19h12",
  payments: "M2 5h20v14H2zM2 10h20M6 15h3",
  settings: "M3 7h5m4 0h9M3 17h9m4 0h5M8 4h4v6H8zM12 14h4v6h-4z",
  agent: "M6 8V3h12v5M6 17H2V8h20v9h-4M6 14h12v7H6z",
  staff: "M3 21v-2a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v2M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M17 4a4 4 0 0 1 0 7m1 4q4 0 4 6",
  bell: "M4 17h16l-2-4V9a6 6 0 0 0-12 0v4zM10 21h4",
  check: "m5 12 5 5L20 7",
  copy: "M8 8h13v13H8zM16 3H3v13",
  help: "M12 22a10 10 0 1 1 0-20 10 10 0 0 1 0 20M9 9a3 3 0 0 1 6 0c0 2-3 2-3 4m0 4h.01",
  platform: "M3 21h18M5 21V9l7-6 7 6v12M9 12h6m-6 4h6",
  refresh: "M20 7v5h-5M4 17v-5h5M5 8a8 8 0 0 1 13-3l2 3M19 16a8 8 0 0 1-13 3l-2-3",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3",
};

function icon(name) {
  return `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name] || paths.receipt}"/></svg>`;
}

function brandMark() {
  return '<picture><source srcset="/static/brand-mark.webp" type="image/webp"><img class="wordmark-mark" src="/static/brand-192.png" alt="" width="48" height="48"></picture>';
}

function printerArt() {
  return `<svg class="printer-art" aria-hidden="true" viewBox="0 0 420 260" fill="none">
    <circle cx="263" cy="126" r="116" fill="#244b79"/>
    <circle cx="263" cy="126" r="95" stroke="#79a9e2" stroke-opacity=".5" stroke-width="1" stroke-dasharray="3 6"/>
    <g class="hero-sheet" transform="rotate(-9 211 85)">
      <rect x="157" y="16" width="107" height="132" rx="8" fill="#102946" opacity=".3" transform="translate(6 8)"/>
      <path d="M159 20h78l27 28v99H159a9 9 0 0 1-9-9V29a9 9 0 0 1 9-9Z" fill="#fff"/>
      <path d="M237 20v19a9 9 0 0 0 9 9h18" fill="#d9e9ff"/>
      <path d="M173 57h59M173 69h75M173 81h52" stroke="#a4beda" stroke-width="5" stroke-linecap="round"/>
      <rect x="173" y="95" width="29" height="23" rx="4" fill="#a5c7f5"/>
      <path d="M211 103h30m-30 9h20" stroke="#789ac4" stroke-width="3" stroke-linecap="round"/>
    </g>
    <g class="hero-device">
      <rect x="119" y="98" width="218" height="105" rx="17" fill="#102946" opacity=".35" transform="translate(3 8)"/>
      <rect x="121" y="96" width="214" height="104" rx="17" fill="#d9e6f7"/>
      <rect x="127" y="102" width="202" height="40" rx="11" fill="#f4f7fb"/>
      <path d="M145 126h28" stroke="#8eaed1" stroke-width="5" stroke-linecap="round"/>
      <circle cx="310" cy="121" r="5" fill="#087f6b"/>
      <path d="M142 151h172v19H142z" fill="#173550"/>
      <path d="M164 158h129v78a9 9 0 0 1-9 9H155a7 7 0 0 1-7-8l16-79Z" fill="#fff"/>
      <path d="M174 177h86m-88 12h67m-69 12h85m-87 12h43" stroke="#b3c8e3" stroke-width="4" stroke-linecap="round"/>
      <rect x="253" y="211" width="25" height="20" rx="3" fill="#d7f5e8"/>
      <path d="m259 221 5 5 9-10" stroke="#087f6b" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
    </g>
    <g transform="translate(315 38) rotate(9)"><rect width="68" height="68" rx="13" fill="#a9ceff"/><path d="M16 16h14v14H16zm22 0h14v14H38zM16 38h14v14H16zM39 39h6v6h-6zm10 8h4v6h-4zm-11 4h7" stroke="#173550" stroke-width="4" stroke-linecap="round"/></g>
    <g opacity=".85" stroke="#a5c7f5" stroke-width="2" stroke-linecap="round"><path d="M98 41v14m-7-7h14M373 131v12m-6-6h12"/><path d="M82 177c1 6 5 10 11 11-6 1-10 5-11 11-1-6-5-10-11-11 6-1 10-5 11-11Z" fill="#a5c7f5" stroke="none"/></g>
  </svg>`;
}

function wordmark(subtitle = "", extraClass = "") {
  return `<div class="wordmark ${extraClass}">${brandMark()}<div class="wordmark-text"><strong>Blue Quire</strong>${subtitle ? `<small>${esc(subtitle)}</small>` : ""}</div></div>`;
}

function renderNotice(text, kind = "") {
  return text ? `<div class="notice ${kind}" role="${kind === "error" ? "alert" : "status"}"><span>${esc(text)}</span></div>` : "";
}

function renderSteps(active) {
  const steps = [["upload", "Upload"], ["configure", "Print setup"], ["checkout", "Review"], ["ticket", "Ticket"]];
  const current = steps.findIndex(([key]) => key === active);
  return `<nav class="steps" aria-label="Order progress">${steps.map(([key, label], index) =>
    `${index ? '<span class="step-line" aria-hidden="true"></span>' : ""}<span ${index === current ? 'aria-current="step"' : ""} class="step ${index === current ? "active" : index < current ? "done" : ""}"><span class="step-num">${index < current ? "✓" : index + 1}</span><span class="step-label">${esc(label)}</span></span>`).join("")}</nav>`;
}

function customerHeader() {
  const shop = state.shop;
  return `<header class="customer-topbar">${wordmark(shop?.name || "Local printing")}<div class="shop-tools">${typeof shop?.available === "boolean" ? `<span class="shop-status ${shop.available ? "" : "closed"}">${shop.available ? "Accepting orders" : "Orders paused"}</span>` : ""}<a class="track-link" href="/track">${icon("track")} Track order</a></div></header>`;
}

function renderCustomerShell(content, stage = state.customerStage) {
  const titles = { upload: "Send files. Collect prints.", configure: "Set up your prints", checkout: "Review your order" };
  const title = titles[stage];
  const instructions = {
    upload: "Choose your documents and print options, then collect your order from the shop. No customer account required.",
    configure: "Choose paper, pages per sheet, color and copies. Preview the exact layout before checkout.",
    checkout: "Check your files and total before placing your order.",
  };
  document.title = `${title || "Print ticket"} · ${state.shop.name} | Blue Quire`;
  const previousStage = root.dataset.renderedCustomerStage || "";
  const previousQuote = root.dataset.renderedQuoteDisplay;
  const transition = stageTransition(previousStage, stage);
  root.dataset.renderedCustomerStage = stage;
  root.dataset.renderedQuoteDisplay = displayQuoteKey();
  root.innerHTML = `<main data-customer-stage="${stage}" class="customer-page ${["upload", "configure", "checkout"].includes(stage) ? "with-mobile-order" : ""}"><div class="customer-wrap">${customerHeader()}
    ${title ? `<section class="customer-hero ${stage === "upload" ? "" : "compact"}">
      <div class="hero-copy"><span class="hero-label">${stage === "upload" ? "ONLINE PRINT ORDERS" : stage === "configure" ? "DOCUMENT OPTIONS" : "ORDER CHECKOUT"}</span><h1>${title}</h1><p>${instructions[stage]}</p></div>
      ${stage === "upload" ? printerArt() : ""}
    </section>` : ""}
    ${location.pathname === "/track" ? "" : renderSteps(stage)}${content}</div>${["upload", "configure", "checkout"].includes(stage) ? mobileOrderBar(stage) : ""}</main>`;
  const page = root.querySelector("[data-customer-stage]");
  if (transition) page.dataset.transition = transition;
  if (previousStage === stage && previousQuote !== undefined && previousQuote !== displayQuoteKey() && state.quote) {
    page.querySelectorAll(".summary-total, .mobile-total").forEach(element => element.classList.add("quote-updated"));
  }
}

function customerAside(checkoutAction = "") {
  const shop = state.shop || {};
  const profile = shop.profile || {};
  const breakdown = state.quote;
  const total = breakdown?.needs_review ? `<div class="notice">A document page count needs shop review. You will see the final price before payment.</div>` : breakdown ? `<div class="summary-line"><span>Printing</span><strong>${money(breakdown.items.reduce((sum, item) => sum + item.print_paise, 0))}</strong></div>
    <div class="summary-line"><span>Additional services</span><strong>${money(breakdown.items.reduce((sum, item) => sum + item.add_ons_paise, 0))}</strong></div>
    ${breakdown.minimum_adjustment_paise ? `<div class="summary-line"><span>Minimum order adjustment</span><strong>${money(breakdown.minimum_adjustment_paise)}</strong></div>` : ""}
    ${breakdown.discount_paise ? `<div class="summary-line"><span>Shop discount</span><strong>−${money(breakdown.discount_paise)}</strong></div>` : ""}
    ${breakdown.service_fee_paise ? `<div class="summary-line"><span>Service fee</span><strong>${money(breakdown.service_fee_paise)}</strong></div>` : ""}
    <div class="summary-line"><span>Tax</span><strong>${money(breakdown.tax_paise)}</strong></div><div class="summary-total"><span>Order total</span><span>${money(breakdown.total_paise)}</span></div>`
    : `<div class="summary-line"><span>Documents</span><strong>${state.documents.length}</strong></div>
      <div class="summary-total"><span>Estimated total</span><span>—</span></div>
      <p class="micro">${state.documents.length ? "Price unavailable" : "Upload a file to see your price."}</p>`;
  const action = checkoutAction || `<button class="btn accent full desktop-order-action" type="button" data-go-checkout ${customerActionDisabled() ? "disabled" : ""}>Review order ${icon("arrow")}</button>`;
  return `<aside class="customer-aside"><section class="surface sticky-summary"><h2 class="summary-title">${icon("receipt")}Order summary</h2>${breakdown && !breakdown.needs_review ? `<div class="summary-line"><span>Physical sheets</span><strong>${breakdown.items.reduce((sum, item) => sum + Number(item.physical_sheets ?? item.print_units ?? 0), 0)}</strong></div>` : ""}${total}${action}</section>
    <section class="surface panel shop-details"><h2 class="summary-title">${icon("shop")}Collection point</h2><strong class="collection-name">${esc(shop.name || "Print shop")}</strong>
      ${profile.address ? `<div class="info-line">${icon("pin")}${esc(profile.address)}</div>` : ""}
      ${profile.phone ? `<div class="info-line"><a href="tel:${esc(profile.phone)}">${esc(profile.phone)}</a></div>` : ""}
      ${profile.estimated_minutes ? `<div class="info-line">${icon("clock")}About ${esc(profile.estimated_minutes)} minutes</div>` : ""}
      <div class="info-line">${icon("agent")}Paper sizes: ${(shop.paper_sizes || []).map(esc).join(", ") || "Ask at the counter"}</div>
      ${profile.instructions ? `<p class="shop-instructions">${esc(profile.instructions)}</p>` : ""}
      <a class="small-link" href="/legal#support">${icon("help")} Need help with an order?</a>
    </section></aside>`;
}

function renderShopQueueBanner(queue) {
  if (!queue) return "";
  if (!queue.active_orders && queue.printer_state === "manual") return "";
  const isBusy = queue.printer_state === "printing" || queue.active_orders > 0;
  const label = isBusy
    ? `Printer busy · ${queue.active_orders} order${queue.active_orders === 1 ? "" : "s"} in queue${queue.currently_printing_ticket ? ` (printing ${esc(queue.currently_printing_ticket)})` : ""}`
    : queue.printer_state === "busy_issue"
      ? "Printer requires shop attention — orders stay queued"
      : "Printer free & ready — no wait in line";
  const badge = isBusy ? `<span class="status-badge awaiting_payment">In queue: ${queue.active_orders}</span>` : `<span class="status-badge queued">Ready</span>`;
  return `<div class="queue-banner" role="status"><span>${icon("clock")} <strong>${label}</strong></span>${badge}</div>`;
}

function renderGeofenceNotice() {
  const geo = state.shop?.geofence;
  if (!geo?.enabled || !geo?.configured) return "";
  const lc = state.locationCheck;
  if (!lc || lc.pending) {
    return `<div class="notice" role="status"><div><strong>Counter-only mode active:</strong> ${esc(state.shop.name)} currently accepts requests only within ${esc(geo.radius_meters)}m of the shop counter. Checking your GPS location… <div class="detail-actions"><button type="button" class="btn secondary small" data-check-location>Allow / check location</button></div></div></div>`;
  }
  if (lc.allowed) {
    return `<div class="notice success" role="status"><div><strong>Counter location verified</strong> (${esc(lc.distance_meters)}m from counter — limit ${esc(lc.radius_meters)}m). Ready to send request.</div></div>`;
  }
  const msg = lc.error || `You are ${lc.distance_meters}m away from ${state.shop.name} (counter limit ${lc.radius_meters}m). Step within range to submit.`;
  return `<div class="notice error" role="alert"><div>${esc(msg)} <div class="detail-actions"><button type="button" class="btn secondary small" data-check-location>Re-check GPS location</button></div></div></div>`;
}

async function checkCustomerLocation(showErrors = false) {
  const geo = state.shop?.geofence;
  if (!geo?.enabled || !geo?.configured) return;
  if (typeof navigator === "undefined" || !navigator.geolocation) {
    state.locationCheck = { checked: true, allowed: false, error: "Location access is not supported in this browser. Ask the shop counter to disable counter radius or open from a phone browser." };
    rerenderCurrentStage();
    return;
  }
  state.locationCheck = { ...(state.locationCheck || {}), pending: true };
  rerenderCurrentStage();
  try {
    const pos = await new Promise((resolve, reject) => navigator.geolocation.getCurrentPosition(resolve, reject, { enableHighAccuracy: true, timeout: 10000, maximumAge: 15000 }));
    const lat = Number(pos.coords.latitude), lng = Number(pos.coords.longitude), accuracy_m = Number(pos.coords.accuracy || 0);
    const res = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/location-check`, { method: "POST", body: { lat, lng, accuracy_m } });
    state.locationCheck = { checked: true, pending: false, allowed: Boolean(res.allowed), distance_meters: res.distance_meters, radius_meters: res.radius_meters, lat, lng, accuracy_m, error: "" };
  } catch (error) {
    const msg = error?.code === 1
      ? `Location permission was denied. Enable location access to confirm you are within ${geo.radius_meters}m of the counter.`
      : (error?.message || "Could not determine your GPS location. Retry at the shop counter.");
    state.locationCheck = { checked: true, pending: false, allowed: false, error: msg };
    if (showErrors) toast(msg, "error");
  }
  rerenderCurrentStage();
}

function rerenderCurrentStage() {
  if (state.placedOrder) return renderCustomerTicket();
  if (state.customerStage === "checkout") return void renderCheckout();
  return renderCustomerOrder();
}

function customerActionDisabled(stage = state.customerStage) {
  if (state.redirectingToTicket || state.customerBusy || state.placingOrder || state.uploadXhr || state.restoreError || !state.documents.length ||
      !state.quote || !state.shop?.available || !state.shop?.pricing_ready) return true;
  if (stage === "checkout" && state.shop?.geofence?.enabled && state.shop?.geofence?.configured && !state.locationCheck?.allowed) return true;
  return stage === "checkout" && !state.quote.needs_review && !state.shop.cash_allowed && !state.shop.upi_available && !state.shop.online_payment_available;
}

function mobileOrderBar(stage) {
  const checkout = stage === "checkout";
  return `<div class="mobile-order-bar"><div class="mobile-total"><span>${state.quote?.needs_review ? "Final price after shop review" : state.documents.length ? "Order total" : "No files selected"}</span><strong>${state.quote?.needs_review ? "To confirm" : state.quote ? money(state.quote.total_paise) : "—"}</strong></div><button class="btn accent" type="button" ${checkout ? "data-place-order" : "data-go-checkout"} ${customerActionDisabled(stage) ? "disabled" : ""}>${checkout ? state.quote?.needs_review ? "Request review" : "Place order" : "Review order"}${checkout ? "" : icon("arrow")}</button></div>`;
}

function renderShopPicker(shops) {
  document.title = "Choose a print shop | Blue Quire";
  root.innerHTML = `<main class="customer-page"><div class="customer-wrap"><header class="customer-topbar">${wordmark("Local printing")}<a class="track-link" href="/track">${icon("track")} Track order</a></header><section class="surface picker-card"><span class="eyebrow">PRINT ORDER</span><h1>Where would you like to print?</h1><p>Select the shop shown on your QR code or shared order link.</p><div class="shop-grid">${shops.map((shop) => `<button class="shop-option" data-shop-select="${esc(shop.slug)}"><span class="shop-option-icon">${icon("shop")}</span><span><strong>${esc(shop.name)}</strong><small>Open order page</small></span>${icon("arrow")}</button>`).join("")}</div></section></div></main>`;
  root.querySelectorAll("[data-shop-select]").forEach((button) => button.addEventListener("click", () => {
    location.href = `/?shop=${encodeURIComponent(button.dataset.shopSelect)}`;
  }));
}

async function loadCustomerShop() {
  const params = new URLSearchParams(location.search);
  const slug = params.get("shop") || "";
  if (slug) {
    state.shopSlug = slug; // Keep the requested slug even if new ordering is unavailable.
    const result = await api(`/api/public/shops/${encodeURIComponent(slug)}`);
    state.shop = result.shop;
    state.shopSlug = result.shop.slug;
    return;
  }
  const result = await api("/api/public/default-shop");
  if (result.shop) {
    location.replace(`/?shop=${encodeURIComponent(result.shop.slug)}`);
    return;
  }
  if (result.shops?.length) return renderShopPicker(result.shops);
  throw new Error("No shop has been initialized yet.");
}

async function startCustomer() {
  try {
    await loadCustomerShop();
    if (!state.shop) return; // A shop picker has already been rendered.
    if (await restoreDraft()) return;
    renderCustomerOrder();
    if (state.shop.geofence?.enabled && state.shop.geofence?.configured) void checkCustomerLocation(false);
  } catch (error) {
    if (state.redirectingToTicket || (state.shopSlug && await restoreDraft({ recoveryOnly: true }))) return;
    document.title = "Shop unavailable | Blue Quire";
    root.innerHTML = `<main class="customer-page"><div class="customer-wrap"><header class="customer-topbar">${wordmark("Local printing")}<a class="track-link" href="/track">${icon("track")} Track order</a></header><section class="surface picker-card"><span class="empty-icon">${icon("shop")}</span><h1>Shop unavailable</h1><p>Check the QR code or ask the shop for its current order link.</p>${renderNotice(error.message, "error")}${recentTicket() ? `<a class="btn accent" href="${esc(recentTicket())}">Open latest ticket</a> ` : ""}<a class="btn" href="/">Choose a shop</a></section></div></main>`;
  }
}

// Session storage is only a convenience. Orders and upload drafts remain
// server-authoritative, and a blocked browser storage policy must not break them.
function sessionRead(key) { try { return sessionStorage.getItem(key); } catch { return null; } }
function sessionWrite(key, value) { try { sessionStorage.setItem(key, value); } catch {} }
function sessionRemove(key) { try { sessionStorage.removeItem(key); } catch {} }
function clearDraft() {
  sessionRemove(`smx-draft:${state.shopSlug}`);
  state.documents.forEach((doc) => { if (doc.localPreviewUrl) URL.revokeObjectURL(doc.localPreviewUrl); });
  state.draftToken = ""; state.draftId = ""; state.documents = []; state.quote = null;
}

function trackingHref(shop, ticket, token) {
  return `/track?shop=${encodeURIComponent(shop)}&ticket=${encodeURIComponent(ticket)}#${encodeURIComponent(token)}`;
}
function recentTicket() {
  try {
    const entry = JSON.parse(sessionRead(`copera-ticket:${state.shopSlug}`) || "null");
    if (entry && typeof entry.token === "string" && typeof entry.ticket === "string" && entry.token && entry.ticket) return trackingHref(state.shopSlug, entry.ticket, entry.token);
  } catch {}
  return "";
}

// The host may limit one request to about 4.5 MB, so larger files travel in pieces.
const CHUNK_BYTES = 4000000;
// Sends one request with progress. `track.xhr` always holds the live request, so Cancel works.
function sendUpload(url, body, headers, track, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = track.xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.timeout = 120000;
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = event => { if (event.lengthComputable) onProgress?.(event.loaded); };
    xhr.onload = () => {
      let response;
      try { response = JSON.parse(xhr.responseText); } catch { response = {}; }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(response);
      const error = new Error(response?.error?.message || "Upload failed.");
      error.code = response?.error?.code; error.status = xhr.status;
      reject(error);
    };
    xhr.onerror = () => reject(new Error("Upload interrupted. Check your connection and try again."));
    xhr.onabort = () => reject(new Error("Upload cancelled."));
    xhr.ontimeout = () => reject(new Error("Upload timed out. We need to check which files reached the shop before trying again."));
    xhr.send(body);
  });
}
async function uploadDocument(file, path, track = {}, onProgress = () => {}) {
  const base = `/api/public/shops/${encodeURIComponent(state.shopSlug)}/documents`, headers = { "X-Order-Draft": state.draftToken };
  if (file.size <= CHUNK_BYTES) {
    const form = new FormData();
    form.append("files", file, file.name);
    return sendUpload(base + path, form, headers, track, sent => onProgress(Math.min(1, sent / file.size)));
  }
  const upload = crypto.randomUUID(), parts = Math.ceil(file.size / CHUNK_BYTES);
  for (let part = 0; part < parts; part += 1) {
    const start = part * CHUNK_BYTES;
    await sendUpload(`${base}/parts?upload=${upload}&part=${part}`, file.slice(start, start + CHUNK_BYTES), { ...headers, "Content-Type": "application/octet-stream" },
      track, sent => onProgress(Math.min(1, (start + sent) / file.size)));
  }
  return sendUpload(base + path, JSON.stringify({ upload_id: upload, parts, name: file.name }), { ...headers, "Content-Type": "application/json" }, track);
}
// Reads a private file, asking for the rest when the first answer is only a piece of it.
async function fetchFile(url, options, fallback) {
  const pieces = [];
  let size = 0, total = 1, type = "";
  while (size < total) {
    const response = await fetch(url, { ...options, headers: { ...options.headers, Range: `bytes=${size}-${size + CHUNK_BYTES - 1}` } });
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error?.error?.message || fallback); }
    const piece = await response.blob();
    type = response.headers.get("content-type") || piece.type;
    total = response.status === 206 ? Number(response.headers.get("content-range")?.split("/")[1]) : piece.size;
    if (!piece.size || !Number.isSafeInteger(total)) throw new Error(fallback);
    pieces.push(piece); size += piece.size;
  }
  return new Blob(pieces, { type });
}

async function ensureDraft() {
  if (state.draftToken) return;
  const response = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/drafts`, {
    method: "POST", headers: { "Idempotency-Key": `draft-${crypto.randomUUID()}` }, body: {},
  });
  state.draftToken = response.token;
  state.draftId = response.draft.id;
  sessionWrite(`smx-draft:${state.shopSlug}`, JSON.stringify({ token: state.draftToken, id: state.draftId }));
}

function redirectRecoveredOrder(order, originalToken) {
  if (!order || typeof order.ticket !== "string" || !order.ticket ||
      typeof originalToken !== "string" || !originalToken || !state.shopSlug) return false;
  const target = trackingHref(state.shopSlug, order.ticket, originalToken);
  state.redirectingToTicket = true;
  state.customerBusy = true;
  state.placedOrder = order;
  state.trackingToken = originalToken;
  sessionWrite(`copera-ticket:${state.shopSlug}`, JSON.stringify({ ticket: order.ticket, token: originalToken }));
  clearDraft();
  root.inert = true;
  // The server has already created the order. Only navigate to its private
  // tracking page; do not place an order or start an online payment again.
  location.replace(target);
  return true;
}

async function restoreDraft({ recoveryOnly = false } = {}) {
  if (state.redirectingToTicket) return true;
  if (!recoveryOnly) state.restoreError = "";
  try {
    const value = JSON.parse(sessionRead(`smx-draft:${state.shopSlug}`) || "null") ||
      { token: state.draftToken, id: state.draftId };
    if (typeof value.token === "string" && value.token && typeof value.id === "string" && value.id) {
      state.draftToken = value.token; state.draftId = value.id;
      const result = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/documents`, {
        headers: { "X-Order-Draft": value.token },
      });
      if (result.recovered_order && redirectRecoveredOrder(result.recovered_order, value.token)) return true;
      if (!recoveryOnly) {
        const previews = new Map(state.documents.map(doc => [doc.id, doc.localPreviewUrl]));
        state.documents = (result.documents || []).map(doc => previews.get(doc.id) ? { ...doc, localPreviewUrl: previews.get(doc.id) } : doc);
        await refreshQuote();
      }
    }
  } catch (error) {
    if (!state.redirectingToTicket) {
      if (!recoveryOnly && (error.code === "draft_not_found" || error.code === "draft_expired" || error instanceof SyntaxError)) clearDraft();
      else if (!recoveryOnly) state.restoreError = "Your earlier upload could not be restored. Retry before adding files so you do not create duplicate documents.";
    }
  }
  return state.redirectingToTicket;
}

function uploadFiles(files) {
  const chosen = Array.from(files || []);
  const firstUpload = !state.documents.length;
  if (!chosen.length || state.redirectingToTicket || state.uploadXhr || state.customerBusy || state.restoreError) return;
  if (!state.shop?.available || !state.shop?.pricing_ready) {
    toast("This shop is not accepting online print orders right now.", "error");
    return;
  }
  if (chosen.some(file => !state.shop.formats.some(format => file.name.toLowerCase().endsWith(`.${format.toLowerCase()}`)))) {
    toast(`Choose supported files: ${state.shop.formats.map(format => format.toUpperCase()).join(", ")}.`, "error");
    return;
  }
  if (chosen.some(file => !file.size)) {
    toast("One or more selected files are empty. Choose a document that contains pages.", "error");
    return;
  }
  if (chosen.some((file) => file.size > state.shop.max_file_bytes)) {
    toast(`Each file must be at most ${sizeLabel(state.shop.max_file_bytes)}.`, "error");
    return;
  }
  if (state.documents.length + chosen.length > state.shop.max_files) {
    toast(`This shop accepts up to ${state.shop.max_files} documents per order.`, "error");
    return;
  }
  document.querySelectorAll("[data-go-checkout]").forEach(button => { button.disabled = true; });
  const browse = document.querySelector("[data-browse]");
  if (browse) { browse.disabled = true; browse.textContent = "Preparing upload…"; }
  document.querySelectorAll(".file-card").forEach(card => { card.inert = true; });
  state.uploadXhr = new XMLHttpRequest();
  void ensureDraft().then(async () => {
    for (const [index, file] of chosen.entries()) {
      const uploadZone = document.querySelector(".upload-zone");
      if (uploadZone) {
        uploadZone.setAttribute("aria-busy", "true");
        uploadZone.innerHTML = `<span class="upload-icon upload-working">${icon("upload")}</span><h3>Uploading ${index + 1} of ${chosen.length}</h3><p>${esc(file.name)} · Keep this page open while it is checked.</p><progress class="upload-progress" max="100" aria-label="Upload progress"></progress><p class="micro" data-upload-meter role="status">Uploading…</p><button class="btn secondary small" type="button" data-cancel-upload>Cancel upload</button>`;
      }
      const track = { get xhr() { return state.uploadXhr; }, set xhr(value) { state.uploadXhr = value; } };
      document.querySelector("[data-cancel-upload]")?.addEventListener("click", () => track.xhr?.abort());
      const result = await uploadDocument(file, "", track, share => {
        const progress = document.querySelector(".upload-progress"), meter = document.querySelector("[data-upload-meter]");
        if (progress) progress.value = Math.round(share * 100);
        if (meter) meter.textContent = share >= 1 ? "Checking documents…" : `${Math.round(share * 100)}% uploaded`;
      });
      state.documents.push(...result.documents.map(doc => ({...doc, localPreviewUrl: URL.createObjectURL(file)})));
    }
  }).then(async () => {
    await refreshQuote();
    state.uploadXhr = null;
    renderCustomerOrder();
    if (firstUpload && state.documents.length && !state.redirectingToTicket) {
      revealHeading(document.querySelector("[data-document-heading]"));
    }
  }).catch((error) => {
    state.uploadXhr = null;
    if (error.code === "draft_expired" || error.code === "draft_not_found") clearDraft();
    else if (!error.status && state.draftToken) {
      // A cancelled/disconnected upload may have reached the server. Restore it
      // before allowing another upload so neither a document nor a duplicate is lost.
      const previous = new Map(state.documents.map(doc => [doc.id, doc.localPreviewUrl]));
      state.customerBusy = true;
      void restoreDraft().then(() => {
        state.documents.forEach(doc => { if (previous.get(doc.id)) doc.localPreviewUrl = previous.get(doc.id); });
      }).finally(() => { if (!state.redirectingToTicket) { state.customerBusy = false; renderCustomerOrder(); } });
    }
    if (error.status && state.draftToken && !state.customerBusy) {
      state.customerBusy = true;
      void refreshQuote().finally(() => { state.customerBusy = false; renderCustomerOrder(); });
    }
    if (error.message !== "Upload cancelled.") toast(error.message, "error");
    renderCustomerOrder();
  });
}

async function refreshQuote() {
  if (!state.documents.length || !state.draftToken) { state.quote = null; return; }
  try {
    const result = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/quote`, {
      method: "POST", headers: { "X-Order-Draft": state.draftToken }, body: {},
    });
    state.quoteError = "";
    state.quote = result.quote;
    return result.quote;
  } catch (error) {
    state.quote = null;
    state.quoteError = error.message;
    return null;
  }
}

function formatRateDisplay(paise) { return (Number(paise || 0) / 100).toFixed(2); }

function bindingRequired(settings) {
  return Array.isArray(settings?.add_ons) && settings.add_ons.includes("binding");
}
function finishingLabel(settings) {
  const copies = Number(settings?.copies || 1);
  const selected = Array.isArray(settings?.add_ons) ? settings.add_ons : [];
  return [bindingRequired(settings) ? `Binding × ${copies}` : "No binding", selected.includes("stapling") ? "Stapling" : ""].filter(Boolean).join(" · ");
}
function withBinding(addOns, selected) {
  const next = new Set(Array.isArray(addOns) ? addOns : []);
  if (selected) next.add("binding"); else next.delete("binding");
  return [...next].sort();
}
function renderBindingChoice(doc, line, shop = state.shop) {
  const selected = bindingRequired(doc.settings), enabled = (shop?.add_ons || []).includes("binding");
  if (!enabled && !selected) return "";
  const amount = line?.add_on_lines?.find(item => item.service === "binding");
  const rate = shop?.add_on_prices_paise?.binding;
  const label = Number.isSafeInteger(rate) ? `${money(rate)} per copy` : "Price included in quote after selection";
  const id = esc(doc.id);
  return `<fieldset class="binding-choice" aria-describedby="binding-help-${id}"><legend>Binding</legend>
    <div class="binding-choices">
      <label class="binding-option"><input id="binding-no-${id}" type="radio" name="binding-${id}" value="no" data-binding-choice data-doc-id="${id}" ${!selected ? "checked" : ""}><span><strong>No binding</strong><small>Loose printed sheets</small></span></label>
      <label class="binding-option"><input id="binding-yes-${id}" type="radio" name="binding-${id}" value="yes" data-binding-choice data-doc-id="${id}" ${selected ? "checked" : ""} ${!enabled ? "disabled" : ""}><span><strong>Binding</strong><small>${enabled ? esc(label) : "Not currently offered"}</small></span></label>
    </div><p class="micro" id="binding-help-${id}">${!enabled ? "Binding is no longer available. Select no binding to continue." : amount ? `Binding: ${money(amount.total_paise)} for ${amount.copies} cop${amount.copies === 1 ? "y" : "ies"} (before order discounts or tax).` : "Binding is completed by the shop after printing, separately for each copy."}</p>
  </fieldset>`;
}
function bindingConfirmation(required) {
  return required ? "Confirm that every copy has physically printed and all requested binding is complete?" : "Confirm that this document has physically printed?";
}
function renderDocumentCard(doc) {
  const settings = doc.settings || {};
  const paperOptions = (state.shop.paper_sizes || []).map((size) => `<option value="${esc(size)}" ${settings.paper_size === size ? "selected" : ""}>${esc(size)}</option>`).join("");
  const addOns = (state.shop.add_ons || []).filter(service => service !== "binding").map((service) => `<label class="checkbox-line"><input type="checkbox" data-doc-addon="${esc(service)}" data-doc-id="${esc(doc.id)}" ${settings.add_ons?.includes(service) ? "checked" : ""}> ${esc(pretty(service))}</label>`).join("");
  const pages = doc.page_count ? `${doc.page_count} page${doc.page_count === 1 ? "" : "s"}` : "Page count needs shop review";
  const line = state.quote?.items.find((item) => item.document_id === doc.id);
  return `<article class="file-card" data-document="${esc(doc.id)}"><div class="file-head"><span class="file-type">${esc(doc.mime_type?.split("/").pop()?.toUpperCase() || "FILE")}</span><div class="file-head-main"><div class="file-name" title="${esc(doc.original_name)}">${esc(doc.original_name)}</div><div class="file-size">${sizeLabel(doc.size_bytes)}, ${esc(pages)}</div></div><button class="icon-btn" type="button" data-remove-doc="${esc(doc.id)}" aria-label="Remove ${esc(doc.original_name)}">×</button></div>
    ${doc.needs_review ? renderNotice("Page count could not be verified. The shop must check this document before pricing.", "error") : ""}
    <div class="file-settings">
      <div class="field"><label for="color-${esc(doc.id)}">Color</label><select id="color-${esc(doc.id)}" data-doc-setting="color" data-doc-id="${esc(doc.id)}"><option value="bw" ${settings.color === "bw" ? "selected" : ""}>Black & white</option><option value="color" ${settings.color === "color" ? "selected" : ""}>Color</option></select></div>
      <div class="field"><label for="sides-${esc(doc.id)}">Sides</label><select id="sides-${esc(doc.id)}" data-doc-setting="sides" data-doc-id="${esc(doc.id)}"><option value="single" ${settings.sides === "single" ? "selected" : ""}>Single side</option><option value="double" ${settings.sides === "double" ? "selected" : ""}>Double side</option></select></div>
      <div class="field"><label for="paper-${esc(doc.id)}">Paper</label><select id="paper-${esc(doc.id)}" data-doc-setting="paper_size" data-doc-id="${esc(doc.id)}">${paperOptions}</select></div>
      <div class="field"><label for="nup-${esc(doc.id)}">Pages per sheet</label><select id="nup-${esc(doc.id)}" data-doc-setting="pages_per_sheet" data-doc-id="${esc(doc.id)}">${[1, 2, 4].map(n => `<option value="${n}" ${(settings.pages_per_sheet || 1) === n ? "selected" : ""}>${n} page${n === 1 ? "" : "s"} per sheet</option>`).join("")}</select></div>
      <div class="field"><label for="copies-${esc(doc.id)}">Copies</label><input id="copies-${esc(doc.id)}" data-doc-setting="copies" data-doc-id="${esc(doc.id)}" type="number" min="1" max="20" value="${esc(settings.copies || 1)}"></div>
      <div class="field"><label for="pages-${esc(doc.id)}">Pages</label><input id="pages-${esc(doc.id)}" data-doc-setting="page_selection" data-doc-id="${esc(doc.id)}" value="${esc(settings.page_selection || "all")}" placeholder="all or 1-5, 8" ${doc.page_count ? `maxlength="${doc.page_count * 8}"` : ""}></div>
      <div class="field"><label for="orientation-${esc(doc.id)}">Orientation</label><select id="orientation-${esc(doc.id)}" data-doc-setting="orientation" data-doc-id="${esc(doc.id)}"><option value="auto" ${settings.orientation === "auto" ? "selected" : ""}>Auto</option><option value="portrait" ${settings.orientation === "portrait" ? "selected" : ""}>Portrait</option><option value="landscape" ${settings.orientation === "landscape" ? "selected" : ""}>Landscape</option></select></div>
    </div>
    ${renderBindingChoice(doc, line)}
    ${addOns ? `<div class="file-extras">${addOns}</div>` : ""}
    <div class="file-footer"><span class="micro">${line?.needs_review ? "Price after shop review" : line ? `${line.physical_sheets ?? line.print_units} sheet${(line.physical_sheets ?? line.print_units) === 1 ? "" : "s"} · ${settings.copies || 1} cop${(settings.copies || 1) === 1 ? "y" : "ies"}` : "Set options for this file"}</span><div class="detail-actions"><button class="btn subtle small" type="button" data-replace-doc="${esc(doc.id)}">Replace</button><button class="btn secondary small" type="button" data-preview-upload="${esc(doc.id)}" ${doc.needs_review ? "disabled" : ""}>Print preview</button><span class="file-line-price">${line?.needs_review ? "To confirm" : line ? money(line.total_paise) : "—"}</span></div></div></article>`;
}

function renderCustomerOrder() {
  if (!state.shop || state.redirectingToTicket) return;
  if (state.placedOrder) return renderCustomerTicket();
  state.customerStage = state.documents.length ? "configure" : "upload";
  const last = recentTicket();
  const blocked = !state.shop.available || !state.shop.pricing_ready || state.restoreError || state.customerBusy;
  const hasFiles = state.documents.length > 0;
  const upload = `<section class="surface panel"><div class="panel-head"><div><h2 data-document-heading>${icon("file")}${hasFiles ? "Your print settings" : "Your documents"}</h2><p>${hasFiles ? "Check each file’s layout and price before you review your order." : "Choose the documents you want the shop to print."}</p></div>${state.documents.length ? `<span class="status-badge">${state.documents.length} / ${state.shop.max_files} files</span>` : ""}</div>
    ${renderShopQueueBanner(state.shop.queue)}${renderGeofenceNotice()}
    ${state.shop.trial ? renderNotice("This is a trial website. Please upload test files only, not private documents.") : ""}${state.shop.available ? "" : state.shop.approved === false ? renderNotice("This shop is getting ready and cannot take orders yet. Please check back soon.") : renderNotice("The shop has temporarily paused new orders. Please try again later.", "error")}
    ${state.shop.pricing_ready ? "" : renderNotice("This shop has not finished configuring print prices yet. Please ask at the counter.", "error")}
    ${state.restoreError ? `<div class="notice error" role="alert"><div>${esc(state.restoreError)}<div class="detail-actions"><button class="btn secondary small" type="button" data-retry-restore>Retry recovery</button></div></div></div>` : ""}
    ${hasFiles ? `<div class="file-list document-list">${state.documents.map(renderDocumentCard).join("")}</div>` : ""}
    <div class="upload-zone ${hasFiles ? "upload-zone-compact" : ""} ${blocked ? "unavailable" : ""}" role="group" aria-label="Upload print documents">
      <span class="upload-icon">${icon("upload")}</span>
      <h3>${state.documents.length ? "Add more files" : '<span class="drop-label">Drag and drop files here</span><span class="tap-label">Choose files to print</span>'}</h3>
      <p>${state.shop.formats.map(format => esc(format.toUpperCase())).join(", ")} · Up to ${sizeLabel(state.shop.max_file_bytes)} per file</p>
      <button class="btn ${hasFiles ? "secondary" : "accent"}" type="button" data-browse ${blocked ? "disabled" : ""}>${icon("upload")} ${hasFiles ? "Add files" : "Browse files"}</button>
      <input id="file-picker" hidden type="file" accept="${state.shop.formats.map(format => `.${esc(format)}`).join(",")}" multiple ${blocked ? "disabled" : ""}>
      <span class="micro upload-limit">Up to ${esc(state.shop.max_files)} documents per order</span>
    </div>
    ${state.quoteError && state.documents.length ? `<div class="notice error" role="alert"><div>${esc(state.quoteError)} <div class="detail-actions"><button class="btn secondary small" type="button" data-retry-quote>Retry price calculation</button></div></div></div>` : ""}
    <div class="privacy micro">${icon("shield")}<span>Only upload files you are permitted to share. Authorised shop staff may access them to process and print. Avoid unnecessary sensitive information. <a href="/legal#privacy">Privacy</a> · <a href="/legal#acceptable-use">Acceptable use</a></span></div>
  </section>`;
  const recent = last && !state.documents.length ? `<div class="recent-ticket"><span class="recent-icon">${icon("track")}</span><div><strong>Already placed an order?</strong><p>Open your latest ticket in this browser session.</p></div><a class="btn secondary small" href="${esc(last)}">Open ticket</a></div>` : "";
  renderCustomerShell(`<div class="customer-main"><div class="customer-content">${recent}${upload}</div>${customerAside()}</div>`);
  bindCustomerUpload();
}

function bindCustomerUpload() {
  document.querySelectorAll("[data-check-location]").forEach(btn => btn.addEventListener("click", () => void checkCustomerLocation(true)));
  const zone = document.querySelector(".upload-zone");
  if (!zone) return;
  const picker = zone.querySelector("#file-picker");
  zone.addEventListener("click", (event) => {
    if (!state.uploadXhr && !picker.disabled && event.target !== picker && picker.isConnected) picker.click();
  });
  picker.addEventListener("change", () => { uploadFiles(picker.files); picker.value = ""; });
  zone.addEventListener("dragover", (event) => { event.preventDefault(); if (!picker.disabled) zone.classList.add("dragging"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragging"));
  zone.addEventListener("drop", (event) => { event.preventDefault(); zone.classList.remove("dragging"); uploadFiles(event.dataTransfer.files); });
  document.querySelectorAll("[data-doc-setting]").forEach((input) => {
    input.addEventListener("change", () => saveDocumentSetting(input.dataset.docId, input.dataset.docSetting, ["copies", "pages_per_sheet"].includes(input.dataset.docSetting) ? Number(input.value) : input.value));
  });
  document.querySelectorAll("[data-binding-choice]").forEach(input => input.addEventListener("change", () => {
    if (!input.checked || state.customerBusy) return;
    const doc = state.documents.find(entry => entry.id === input.dataset.docId);
    if (doc) void saveDocumentSetting(doc.id, "add_ons", withBinding(doc.settings?.add_ons, input.value === "yes"));
  }));
  document.querySelectorAll("[data-doc-addon]").forEach((input) => input.addEventListener("change", () => {
    const doc = state.documents.find((entry) => entry.id === input.dataset.docId);
    const addOns = new Set(doc.settings.add_ons || []);
    input.checked ? addOns.add(input.dataset.docAddon) : addOns.delete(input.dataset.docAddon);
    void saveDocumentSetting(doc.id, "add_ons", [...addOns]);
  }));
  document.querySelectorAll("[data-replace-doc]").forEach(button => button.addEventListener("click", () => chooseReplacement(button.dataset.replaceDoc)));
  document.querySelectorAll("[data-remove-doc]").forEach((button) => button.addEventListener("click", () => void removeDocument(button.dataset.removeDoc)));
  document.querySelectorAll("[data-preview-upload]").forEach((button) => button.addEventListener("click", () => openUploadedPreview(button.dataset.previewUpload)));
  document.querySelectorAll("[data-go-checkout]").forEach(button => button.addEventListener("click", () => {
    if (customerActionDisabled()) return;
    state.customerStage = "checkout";
    void renderCheckout().then(() => revealHeading(document.querySelector('[data-customer-stage="checkout"] h1')));
  }));
  document.querySelector("[data-retry-restore]")?.addEventListener("click", async (event) => {
    event.currentTarget.disabled = true; if (!await restoreDraft()) renderCustomerOrder();
  });
  document.querySelector("[data-retry-quote]")?.addEventListener("click", async (event) => {
    event.currentTarget.disabled = true; await refreshQuote(); renderCustomerOrder();
  });
}

async function saveDocumentSetting(id, key, value) {
  if (state.customerBusy || state.uploadXhr || state.restoreError) return;
  const doc = state.documents.find((entry) => entry.id === id);
  if (!doc) return;
  const focusId = document.activeElement.id;
  const settings = { ...doc.settings, [key]: value };
  let saved = false;
  const main = document.querySelector(".customer-main");
  state.customerBusy = true;
  main.inert = true;
  main.setAttribute("aria-busy", "true");
  document.querySelectorAll("[data-go-checkout]").forEach(button => { button.disabled = true; button.textContent = "Updating price…"; button.classList.add("action-pending"); });
  try {
    const result = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/documents/${encodeURIComponent(id)}/settings`, {
      method: "PATCH", headers: { "X-Order-Draft": state.draftToken }, body: { settings },
    });
    doc.settings = result.settings;
    state.quote = result.quote;
    state.quoteError = "";
    saved = true;
  } catch (error) {
    state.quoteError = error.message;
    if (!error.status || error.status >= 500) { state.quote = null; await restoreDraft(); }
    toast(error.message, "error");
  } finally {
    if (!state.redirectingToTicket) {
      state.customerBusy = false;
      renderCustomerOrder();
      document.getElementById(focusId)?.focus({ preventScroll: true });
    }
  }
  return saved;
}

async function removeDocument(id) {
  if (state.customerBusy || state.uploadXhr || state.restoreError) return;
  state.customerBusy = true;
  const main = document.querySelector(".customer-main");
  if (main) main.inert = true;
  document.querySelectorAll("[data-go-checkout]").forEach(button => { button.disabled = true; });
  try {
    await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/documents/${encodeURIComponent(id)}`, {
      method: "DELETE", headers: { "X-Order-Draft": state.draftToken },
    });
    const removed = state.documents.find((document) => document.id === id);
    if (removed?.localPreviewUrl) URL.revokeObjectURL(removed.localPreviewUrl);
    state.documents = state.documents.filter((document) => document.id !== id);
    await refreshQuote();
  } catch (error) { toast(error.message, "error"); }
  finally { state.customerBusy = false; renderCustomerOrder(); }
}

function chooseReplacement(id) {
  if (state.customerBusy || state.uploadXhr || state.restoreError || state.redirectingToTicket) return;
  const input = document.createElement("input");
  input.type = "file"; input.accept = state.shop.formats.map(format => "." + format).join(",");
  input.onchange = async () => {
    const file = input.files[0];
    if (!file || state.customerBusy || state.uploadXhr || state.restoreError || state.redirectingToTicket) return;
    if (!file.size || file.size > state.shop.max_file_bytes) return toast(`Choose a nonempty file up to ${sizeLabel(state.shop.max_file_bytes)}.`, "error");
    state.customerBusy = true;
    const main = document.querySelector(".customer-main");
    if (main) { main.inert = true; main.setAttribute("aria-busy", "true"); }
    document.querySelectorAll("[data-go-checkout]").forEach(button => { button.disabled = true; });
    try {
      const result = await uploadDocument(file, `/${encodeURIComponent(id)}/replace`);
      const old = state.documents.find(doc => doc.id === id);
      if (old?.localPreviewUrl) URL.revokeObjectURL(old.localPreviewUrl);
      state.documents = state.documents.map(doc => doc.id === id ? {...result.document, localPreviewUrl: URL.createObjectURL(file)} : doc);
      await refreshQuote();
      toast("File replaced. Review the new print settings.", "success");
    } catch (error) {
      toast(error.message, "error");
      await restoreDraft();
    } finally {
      state.customerBusy = false;
      if (!state.redirectingToTicket) renderCustomerOrder();
    }
  };
  input.click();
}

function perSheetLabel(settings) {
  const n = Number(settings.pages_per_sheet) || 1;
  return `${n} page${n === 1 ? "" : "s"} per sheet${n > 1 && settings.sides === "double" ? ", on each side" : ""}`;
}
// Explains repeated or blank places when a file is too short to fill the sheet.
function emptyPlacesHint(doc) {
  const settings = doc?.settings || {}, n = Number(settings.pages_per_sheet) || 1, pages = doc?.page_count;
  const selection = String(settings.page_selection || "all").trim().toLowerCase();
  if (n > 1 && (/^\d+$/.test(selection) || (pages === 1 && ["", "all"].includes(selection)))) return `Your one page is repeated ${n} times to fill the sheet. `;
  if (!pages || pages >= n || !["", "all"].includes(selection)) return "";
  return `This file has only ${pages} pages, so ${n - pages} place${n - pages === 1 ? "" : "s"} on the sheet will stay empty. `;
}

async function openUploadedPreview(id) {
  const getDoc = () => state.documents.find(item => item.id === id);
  const doc = getDoc();
  if (!doc || doc.needs_review || state.customerBusy || state.uploadXhr || state.restoreError || state.redirectingToTicket || !state.draftToken) return;
  const controls = [
    ["pages_per_sheet", "Pages per sheet", [[1,"1"],[2,"2"],[4,"4"]]],
    ["color", "Color", [["bw","Black & white"],["color","Color"]]],
    ["orientation", "Orientation", [["auto","Auto"],["portrait","Portrait"],["landscape","Landscape"]]],
  ];
  let url = null, pendingUrl = null, controller, page = 1, total = 1, previewBusy = false;
  const currentValue = (key) => getDoc()?.settings?.[key] ?? (key === "pages_per_sheet" ? 1 : key === "color" ? "bw" : "auto");
  showModal(`Print preview · ${doc.original_name}`, `<p class="micro" data-preview-summary aria-live="polite"></p>
    <div class="preview-tools">${controls.map(([key,label,options]) => `<label>${label} <select data-preview-setting="${key}">${options.map(([value,text]) => `<option value="${value}" ${String(currentValue(key)) === String(value) ? "selected" : ""}>${text}</option>`).join("")}</select></label>`).join("")}</div>
    <div class="preview-tools"><button class="btn secondary small" type="button" data-prev>Previous</button><span role="status" data-preview-position></span><button class="btn secondary small" type="button" data-next>Next</button><label>Zoom <select data-zoom aria-label="Preview zoom"><option value="100">Fit</option><option value="125">125%</option><option value="150">150%</option><option value="200">200%</option></select></label></div>
    <div class="preview-frame"><div class="preview-stage" aria-busy="true"></div><div class="preview-status" data-preview-status role="status" aria-live="polite"><span class="loading-spinner" aria-hidden="true"></span><span data-preview-message>Preparing your print layout…</span></div></div>
    <p class="micro" data-preview-count></p>`, () => { controller?.abort(); if (url) URL.revokeObjectURL(url); if (pendingUrl) { URL.revokeObjectURL(pendingUrl); pendingUrl = null; } });
  const modal = state.modal;
  modal.querySelector('.modal').classList.add('preview-modal');
  const stage = modal.querySelector('.preview-stage'), prev = modal.querySelector('[data-prev]'), next = modal.querySelector('[data-next]');
  const selects = [...modal.querySelectorAll('[data-preview-setting]')];
  function syncSummary() {
    const settings = getDoc()?.settings || {}, line = state.quote?.items.find(item => item.document_id === id);
    total = line?.printed_sides || 1;
    modal.querySelector('[data-preview-summary]').textContent = `${settings.color === "bw" ? "Black & white" : "Color"} · ${settings.paper_size || "A4"} · ${perSheetLabel(settings)} · ${settings.copies || 1} ${settings.copies === 1 ? "copy" : "copies"} · ${settings.sides === "double" ? "Double-sided" : "Single-sided"} · ${bindingRequired(settings) ? "Binding requested" : "No binding"}`;
    modal.querySelector('[data-preview-count]').textContent = `${emptyPlacesHint(getDoc())}${line?.physical_sheets ?? "—"} ${line?.physical_sheets === 1 ? "sheet" : "sheets"} of paper including copies${settings.sides === "double" && total % 2 === 1 ? "; the last sheet has a blank back" : ""}. The preview uses the same layout as the prepared print PDF. Actual printer margins and color may vary.`;
    selects.forEach(select => { select.value = String(currentValue(select.dataset.previewSetting)); });
  }
  function setBusy(busy, message = "Preparing your print layout…") {
    previewBusy = busy;
    stage.setAttribute("aria-busy", String(busy));
    modal.querySelector("[data-preview-status]").hidden = !busy;
    if (busy) modal.querySelector("[data-preview-message]").textContent = message;
    modal.querySelector("[data-zoom]").disabled = busy;
    selects.forEach(select => { select.disabled = busy; });
    prev.disabled = busy || page <= 1;
    next.disabled = busy || page >= total;
  }
  const render = async () => {
    controller?.abort(); controller = new AbortController();
    const requestController = controller;
    setBusy(true);
    try {
      const response = await fetch(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/documents/${encodeURIComponent(id)}/preview?page=${page}`, {
        headers: {"X-Order-Draft": state.draftToken}, signal: controller.signal, cache: "no-store",
      });
      if (!response.ok) { const result = await response.json().catch(() => ({})); throw new Error(result.error?.message || "Preview unavailable."); }
      const count = Number(response.headers.get("X-Preview-Pages"));
      if (!Number.isInteger(count) || count < page || response.headers.get("Content-Type")?.split(";")[0] !== "image/png") throw new Error("Invalid print preview response.");
      const blob = await response.blob();
      if (!modal.isConnected || controller !== requestController) return;
      pendingUrl = URL.createObjectURL(blob);
      const image = document.createElement("img");
      image.alt = `Printed side ${page} of ${count}`;
      image.decoding = "async";
      image.src = pendingUrl;
      // Decode before replacing the visible page so the preview does not flash.
      if (typeof image.decode === "function") await image.decode();
      if (!modal.isConnected || controller !== requestController) return;
      image.style.width = `${modal.querySelector('[data-zoom]').value}%`;
      stage.replaceChildren(image);
      stage.classList.toggle("preview-fit", modal.querySelector("[data-zoom]").value === "100");
      stage.scrollTop = 0; stage.scrollLeft = 0;
      if (url) URL.revokeObjectURL(url);
      url = pendingUrl; pendingUrl = null; total = count;
    } catch(error) {
      if (pendingUrl) { URL.revokeObjectURL(pendingUrl); pendingUrl = null; }
      if (error.name === "AbortError" || !modal.isConnected || controller !== requestController) return;
      stage.innerHTML = `<div role="alert">${esc(error.message)} <button class="btn secondary small" type="button" data-retry-preview>Retry</button></div>`;
      stage.querySelector("[data-retry-preview]").onclick = render;
    } finally {
      if (!modal.isConnected || controller !== requestController) return;
      modal.querySelector("[data-preview-position]").textContent = `Side ${page} of ${total}`;
      setBusy(false);
    }
  };
  selects.forEach(select => select.onchange = async () => {
    const key = select.dataset.previewSetting;
    // Native controls are disabled while rendering. Guard synthetic events or
    // rapid accessibility input as well, keeping exactly one render in flight.
    if (previewBusy) { select.value = String(currentValue(key)); return; }
    const value = key === "pages_per_sheet" ? Number(select.value) : select.value;
    setBusy(true, "Updating print layout and price…");
    await saveDocumentSetting(id, key, value);
    if (!modal.isConnected) return;
    if (state.restoreError || state.redirectingToTicket || !getDoc()) { closeModal(); return; }
    page = 1;
    state.previousFocus = [...document.querySelectorAll("[data-preview-upload]")].find(button => button.dataset.previewUpload === id) || state.previousFocus;
    syncSummary();
    await render();
    if (modal.isConnected) select.focus({preventScroll:true});
  });
  prev.onclick = () => { if (!previewBusy && page>1) {page--;void render();} };
  next.onclick = () => { if (!previewBusy && page<total) {page++;void render();} };
  modal.querySelector("[data-zoom]").onchange = event => {
    if (previewBusy) return;
    const img = stage.querySelector("img");
    stage.classList.toggle("preview-fit", event.target.value === "100");
    if (img) img.style.width = `${event.target.value}%`;
    if (event.target.value === "100") { stage.scrollTop = 0; stage.scrollLeft = 0; }
  };
  syncSummary();
  await render();
}

async function renderCheckout(reviewNotice = "") {
  if (state.redirectingToTicket) return;
  const quote = state.quote || await refreshQuote();
  if (!quote) { state.customerStage = "configure"; renderCustomerOrder(); return; }
  state.customerStage = "checkout";
  const canCounter = state.shop.cash_allowed, canUpi = state.shop.upi_available, canOnline = state.shop.online_payment_available;
  const offered = [canUpi && "upi", canCounter && "counter", canOnline && "razorpay"].filter(Boolean);
  if (!offered.includes(state.checkout.method)) state.checkout.method = offered[0] || "";
  const paymentMethods = quote.needs_review ? renderNotice("The shop will check the page count and confirm your final price. No payment is collected yet.") : [
    canUpi ? `<label class="payment-choice"><input type="radio" name="payment-method" value="upi" ${state.checkout.method === "upi" ? "checked" : ""}><span><strong>Pay now by UPI</strong><small>Pay via QR or UPI app and enter your UTR. Your print request is sent as soon as payment is verified.</small></span></label>` : "",
    canCounter ? `<label class="payment-choice"><input type="radio" name="payment-method" value="counter" ${state.checkout.method === "counter" ? "checked" : ""}><span><strong>Pay cash at the counter</strong><small>Your order stays Pending until you pay full cash and the shop owner manually accepts &amp; starts printing.</small></span></label>` : "",
    canOnline ? `<label class="payment-choice"><input type="radio" name="payment-method" value="razorpay" ${state.checkout.method === "razorpay" ? "checked" : ""}><span><strong>Pay online</strong><small>UPI, cards, and netbanking — instant verification sends your print request right away.</small></span></label>` : "",
  ].filter(Boolean).join("");
  const placeButton = `<button class="btn accent full desktop-order-action" type="button" data-place-order ${customerActionDisabled("checkout") ? "disabled" : ""}>${quote.needs_review ? "Request price review" : "Place order"}</button>`;
  const content = `<div class="customer-main"><div class="customer-content">${renderNotice(reviewNotice)}${renderGeofenceNotice()}<section class="surface panel"><div class="panel-head"><div><h2>${icon("file")}Order details</h2><p>Double-check each file before submitting.</p></div></div>
      <div class="file-list">${quote.items.map((item) => `<div class="file-card"><div class="file-head"><span class="file-type">${icon("file")}</span><div class="file-head-main"><div class="file-name">${esc(item.name)}</div><div class="file-size">${item.pages == null ? "Page count to confirm" : `${item.pages} ${item.pages === 1 ? "page" : "pages"}`}, ${item.copies} ${item.copies === 1 ? "copy" : "copies"}, ${esc(item.paper_size)}, ${esc(item.color === "bw" ? "Black & white" : "Color")}, ${esc(item.sides)}-side · ${perSheetLabel(item)} · ${item.physical_sheets ?? "—"} sheets</div><div class="file-size finishing-summary">${esc(finishingLabel(item))}${item.add_ons_paise ? ` · Finishing ${money(item.add_ons_paise)}` : ""}</div></div><strong>${item.needs_review ? "To confirm" : money(item.total_paise)}</strong></div></div>`).join("")}</div>
    </section><section class="surface panel"><div class="panel-head"><div><h2>Contact for collection</h2><p>Optional details that can help the shop identify your order.</p></div></div><div class="field-row"><div class="field"><label for="customer-name">Name <span class="micro">(optional)</span></label><input id="customer-name" autocomplete="name" maxlength="120" placeholder="Name for your ticket" value="${esc(state.checkout.name)}"></div><div class="field"><label for="customer-phone">Mobile <span class="micro">(optional)</span></label><input id="customer-phone" type="tel" autocomplete="tel" maxlength="32" placeholder="Contact number" value="${esc(state.checkout.phone)}"></div></div></section>
      <section class="surface panel"><div class="panel-head"><div><h2>${icon("payments")}${quote.needs_review ? "Before payment" : "Payment method"}</h2><p>${quote.needs_review ? "Your price must be confirmed first." : "Select the method offered by your shop."}</p></div></div><fieldset class="payment-methods"><legend class="sr-only">Payment method</legend>${paymentMethods || renderNotice("No payment method is currently enabled for this shop.", "error")}</fieldset>
      <p class="checkout-legal micro">Review the <a href="/legal#terms">terms of service</a> and <a href="/legal#refunds">cancellation and refund policy</a> before placing your order.</p><div class="action-row"><button class="btn secondary" type="button" data-back-upload>Edit documents</button></div></section></div>${customerAside(placeButton)}</div>`;
  renderCustomerShell(content, "checkout");
  document.querySelectorAll("[data-check-location]").forEach(btn => btn.addEventListener("click", () => void checkCustomerLocation(true)));
  document.getElementById("customer-name")?.addEventListener("input", (event) => { state.checkout.name = event.target.value; });
  document.getElementById("customer-phone")?.addEventListener("input", (event) => { state.checkout.phone = event.target.value; });
  document.querySelectorAll("[name=payment-method]").forEach(input => input.addEventListener("change", () => { if (input.checked) state.checkout.method = input.value; }));
  document.querySelector("[data-back-upload]")?.addEventListener("click", () => { if (!state.placingOrder) { state.customerStage = "configure"; renderCustomerOrder(); revealHeading(document.querySelector("[data-document-heading]")); } });
  document.querySelectorAll("[data-place-order]").forEach(button => button.addEventListener("click", () => void placeOrder()));
}

async function placeOrder() {
  const buttons = [...document.querySelectorAll("[data-place-order]")];
  if (!buttons.length || customerActionDisabled("checkout")) return;
  state.placingOrder = true;
  const labels = buttons.map(button => button.textContent);
  buttons.forEach(button => { button.disabled = true; button.textContent = "Placing order…"; button.classList.add("action-pending"); });
  const paymentMethod = state.quote?.needs_review ? "review" : document.querySelector("[name=payment-method]:checked")?.value;
  const customerMain = document.querySelector(".customer-main");
  if (customerMain) { customerMain.inert = true; customerMain.setAttribute("aria-busy", "true"); }
  try {
    const locBody = state.locationCheck?.lat != null
      ? { customer_location: { lat: state.locationCheck.lat, lng: state.locationCheck.lng, accuracy_m: state.locationCheck.accuracy_m ?? null } }
      : {};
    const response = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders`, {
      method: "POST", headers: { "X-Order-Draft": state.draftToken, "Idempotency-Key": `order-${state.draftId}` },
      body: { customer_name: state.checkout.name || "", customer_phone: state.checkout.phone || "", payment_method: paymentMethod, quote_revision: state.quote.quote_revision, accepted_total_paise: state.quote.total_paise, ...locBody },
    });
    state.placedOrder = response.order;
    state.trackingToken = response.tracking_token;
    state.customerStage = "ticket";
    state.paymentUnknown = false;
    sessionWrite(`copera-ticket:${state.shopSlug}`, JSON.stringify({ ticket: response.order.ticket, token: response.tracking_token }));
    state.documents.forEach(doc => { if (doc.localPreviewUrl) URL.revokeObjectURL(doc.localPreviewUrl); });
    window.scrollTo(0, 0);
    sessionRemove(`smx-draft:${state.shopSlug}`);
    if (paymentMethod === "razorpay") {
      renderCustomerTicket("Preparing secure payment…");
      await launchRazorpay(response.order);
    } else renderCustomerTicket();
  } catch (error) {
    if ((!error.status || error.status >= 500 || error.code === "draft_expired") && await restoreDraft({ recoveryOnly: true })) return;
    if (error.code === "location_required" || error.code === "outside_shop_radius") {
      state.placingOrder = false;
      state.locationCheck = { ...(state.locationCheck || {}), checked: true, allowed: false, error: error.message };
      if (customerMain) { customerMain.inert = false; customerMain.removeAttribute("aria-busy"); }
      await renderCheckout(error.message);
      toast(error.message, "error");
      return;
    }
    if (error.code === "quote_changed" || /your quote (changed|total changed)/i.test(error.message)) {
      state.placingOrder = false;
      await refreshQuote();
      if (state.quote) await renderCheckout("Your quote could not be accepted. Review the latest total and options before placing the order again.");
      else { state.customerStage = "configure"; renderCustomerOrder(); }
      toast("Order not submitted. Please review the latest quote.", "error");
      return;
    }
    toast(error.message, "error");
    buttons.forEach((button, index) => { button.disabled = false; button.textContent = labels[index]; button.classList.remove("action-pending"); });
    if (customerMain) { customerMain.inert = false; customerMain.removeAttribute("aria-busy"); }
  } finally {
    if (!state.redirectingToTicket) state.placingOrder = false;
  }
}

async function loadRazorpayScript() {
  if (window.Razorpay) return;
  if (!state.razorpayLoading) state.razorpayLoading = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.onload = () => { if (window.Razorpay) resolve(); else { script.remove(); reject(new Error("The payment checkout could not load. Please try again.")); } };
    script.onerror = () => { script.remove(); reject(new Error("The payment checkout could not load. Your ticket is still available.")); };
    document.head.append(script);
  }).catch(error => { state.razorpayLoading = null; throw error; });
  await state.razorpayLoading;
}

async function refreshTicketAfterPayment(order, notice, requireRecheck = false) {
  try {
    const { order: latest } = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders/${encodeURIComponent(order.ticket)}`, { headers: { "X-Tracking-Token": state.trackingToken } });
    state.placedOrder = { ...state.placedOrder, ...latest };
    state.paymentUnknown = requireRecheck && latest.payment_status !== "paid";
  } catch {
    state.paymentUnknown = true;
    notice = "The latest payment status could not be checked. Open or refresh the tracking link before trying payment again.";
  }
  if (location.pathname === "/track" && !state.paymentUnknown) await renderTrackingPage(notice);
  else renderCustomerTicket(notice);
}

async function launchRazorpay(order) {
  if (state.payPending || state.paymentUnknown || order.payment_status === "paid") return;
  state.payPending = true;
  document.querySelectorAll("[data-track-pay], [data-ticket-pay]").forEach(button => { button.disabled = true; });
  let processing = false;
  let settled = false;
  const settle = async (note) => {
    if (settled || processing) return;
    settled = true;
    // Re-read server status even when checkout closes: gateway webhooks can
    // finish the payment independently of the browser callback.
    state.payPending = false;
    await refreshTicketAfterPayment(order, note);
  };
  try {
    await loadRazorpayScript();
    const response = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders/payment`, {
      method: "POST", headers: { "X-Tracking-Token": state.trackingToken, "Idempotency-Key": `payment-${crypto.randomUUID()}` },
      body: { order_id: order.id },
    });
    const payment = response.payment;
    const checkout = new window.Razorpay({
      key: payment.key_id, amount: payment.amount, currency: payment.currency, name: payment.shop_name,
      description: `Print order ${payment.ticket}`, order_id: payment.razorpay_order_id,
      handler: async (result) => {
        if (settled || processing) return;
        processing = true;
        let note = "", requireRecheck = false;
        try {
          const response = await api("/api/payments/razorpay/verify", {
            method: "POST", headers: { "X-Tracking-Token": state.trackingToken },
            body: { order_id: order.id, shop: state.shopSlug, razorpay_order_id: result.razorpay_order_id,
                    razorpay_payment_id: result.razorpay_payment_id, razorpay_signature: result.razorpay_signature },
          });
          if (response.payment?.payment_status === "paid") {
            toast("Payment verified by the server.", "success");
          } else {
            requireRecheck = true;
            note = "The shop needs to review this payment. Check your tracking ticket and contact the shop before paying again.";
          }
        } catch (error) {
          toast(error.message, "error");
          requireRecheck = true;
          note = "Payment confirmation could not be completed in your browser. Do not pay twice; check the latest tracking status or contact the shop.";
        } finally {
          processing = false;
          settled = true;
          state.payPending = false;
          await refreshTicketAfterPayment(order, note, requireRecheck);
        }
      },
      modal: { ondismiss: () => { void settle("Checkout was closed. Check your ticket for the current payment status."); } },
      prefill: { name: state.checkout.name || "", contact: state.checkout.phone || "" },
      theme: { color: "#173550" },
    });
    checkout.on("payment.failed", () => { toast("Payment did not complete. Follow the checkout instructions or close it to check your ticket.", "error"); });
    checkout.open();
  } catch (error) {
    toast(error.message, "error");
    state.payPending = false;
    await refreshTicketAfterPayment(order, error.message);
  }
}

const STATUS_COPY = {
  awaiting_payment: "Your order is awaiting payment. Print starts only after payment is verified or accepted at the counter.",
  payment_verification: "The shop is checking page counts and will confirm your price before payment.",
  confirmed: "Payment verified! Your order is confirmed and waiting for print dispatch.",
  queued: "Payment verified — your print request has been sent to the queue.",
  preparing_documents: "Payment verified — the shop is preparing your documents for printing.",
  ready_for_printing: "Payment verified — your order is ready to print.",
  printing: "Your documents are being printed.",
  partially_completed: "Some documents are printed; the shop is finishing the rest.",
  ready_for_collection: "Your order is ready for collection.",
  completed: "Your documents have finished printing. Confirm pickup with your shop.",
  cancelled: "This order was cancelled.",
  failed: "The shop hit a printing problem and is reviewing the order.",
};

function upiPanel(order) {
  const rejectionNotice = order.payment_verification_note
    ? renderNotice(`Payment not verified: ${order.payment_verification_note}`, "error")
    : "";
  if (order.payment_status === "pending" && order.status === "awaiting_payment" && order.payment_method === "counter") {
    return `${rejectionNotice}${renderNotice(`Cash at counter selected — order stays Pending. Pay ${money(order.total_paise)} in cash at the shop counter; the owner will accept your request and start printing.`)}`;
  }
  if (order.payment_claimed_at && order.payment_status === "pending" && order.status === "awaiting_payment") {
    const submittedRef = order.payment_reference ? ` (UTR ${esc(order.payment_reference)})` : "";
    const editUtr = order.upi
      ? `<details class="agent-install-fold"><summary>Update UPI transaction / UTR ID</summary><form data-upi-paid><label class="field"><span>Corrected 6–40 character UTR ID</span><input name="reference" autocomplete="off" maxlength="40" pattern="[A-Za-z0-9]{6,40}" title="6 to 40 letters and numbers" required placeholder="e.g. 412345678901"></label><button class="btn secondary full" type="submit">Update UTR &amp; re-submit</button></form></details>`
      : "";
    return `<section class="upi-panel" aria-labelledby="upi-verify-title"><h2 id="upi-verify-title">Waiting for payment verification</h2>${renderNotice(`Payment details submitted${submittedRef}. Your print request will start as soon as payment is verified.`)}${editUtr}</section>`;
  }
  const upi = order.upi;
  if (!upi) return order.payment_method === "upi" && order.status === "awaiting_payment" ? `${rejectionNotice}${renderNotice("UPI is not available right now. Please pay cash at the counter.")}` : rejectionNotice;
  const reqRef = Boolean(state.shop?.require_upi_reference);
  return `${rejectionNotice}<section class="upi-panel" aria-labelledby="upi-title"><h2 id="upi-title">Pay ${money(upi.amount_paise)} by UPI</h2>
    <a class="btn accent full upi-open" href="${esc(upi.uri)}">Open UPI app</a>${upi.qr ? `<img class="pay-qr" src="${esc(upi.qr)}" alt="UPI payment QR code" width="190" height="190">` : ""}
    <p class="upi-id">To <strong>${esc(upi.upi_id)}</strong> <button type="button" class="btn subtle small" data-copy-upi>Copy</button></p>
    <p class="micro">Order ref: <strong>${esc(upi.txn_ref || order.ticket)}</strong> · After paying, enter your UTR so the shop can verify and send your print job.</p>
    <form data-upi-paid><label class="field"><span>UPI transaction / UTR ID ${reqRef ? "" : '<span class="micro">(recommended, 6–40 chars)</span>'}</span><input name="reference" autocomplete="off" maxlength="40" pattern="[A-Za-z0-9]{6,40}" title="6 to 40 letters and numbers" ${reqRef ? "required" : ""} placeholder="e.g. 412345678901"></label><button class="btn secondary full" type="submit">I have paid — verify payment</button></form></section>`;
}
async function customerOrderAction(order, action, body = {}) {
  const { order: latest } = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders/${encodeURIComponent(order.ticket)}/${action}`, { method: "POST", headers: { "X-Tracking-Token": state.trackingToken }, body });
  if (location.pathname === "/track") return renderTrackingPage();
  state.placedOrder = { ...state.placedOrder, ...latest };
  renderCustomerTicket();
}
function bindCustomerOrderActions(order) {
  document.querySelector("[data-copy-upi]")?.addEventListener("click", () => void copyText(order.upi.upi_id, "UPI ID copied."));
  document.querySelector("[data-upi-paid]")?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = event.currentTarget.querySelector("[type=submit]"), reference = new FormData(event.currentTarget).get("reference").trim();
    button.disabled = true;
    try { await customerOrderAction(order, "upi-paid", { reference }); toast("Payment submitted for verification. Printing begins once verified.", "success"); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  });
  document.querySelector("[data-customer-cancel]")?.addEventListener("click", async event => {
    const button = event.currentTarget;
    if (!confirm("Cancel this order? The shop will not print it.")) return;
    button.disabled = true;
    try { await customerOrderAction(order, "cancel"); toast("Order cancelled.", "success"); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  });
}

function renderOrderQueueCard(order) {
  const q = order.queue;
  if (!q) return "";
  if (["completed", "ready_for_collection", "cancelled", "failed"].includes(order.status) && !q.in_queue) return "";
  const stateLabel = order.status === "printing" || (q.in_queue && q.ahead_count === 0 && q.printer_state === "printing" && q.printing_now > 0)
    ? "Printing now"
    : q.printer_state === "printing" || q.ahead_count > 0
      ? "Printer busy — waiting in queue"
      : q.printer_state === "busy_issue"
        ? "Printer needs shop attention"
        : "Printer ready";
  const badgeClass = stateLabel === "Printing now" ? "queued" : q.printer_state === "busy_issue" ? "failed" : "awaiting_payment";
  const ahead = q.ahead_tickets || [];
  const chips = [
    ...ahead.map((t, i) => `<li class="queue-chip ${i === 0 && q.printer_state === "printing" ? "is-printing" : ""}">${i === 0 && q.printer_state === "printing" ? "Printing: " : `#${i + 1}: `}${esc(t)}</li>`),
    `<li class="queue-chip is-you">${q.in_queue ? `You (#${q.position}): ` : "Next after pay: "}${esc(order.ticket)}</li>`,
  ].join("");
  const detailLine = q.in_queue
    ? `${q.ahead_count === 0 ? "You are #1 in line" : `Token position #${q.position} of ${q.total_in_line} (${q.ahead_count} ahead)`}${q.assigned_printer ? ` · ${esc(q.assigned_printer)}` : ""}`
    : `${q.active_orders} order${q.active_orders === 1 ? "" : "s"} currently in print line · enters queue position #${q.active_orders + 1} after verification`;
  return `<section class="queue-card" aria-label="Live print queue">
    <div class="queue-card-head"><strong>Token ${esc(order.ticket)} · ${esc(detailLine)}</strong><span class="status-badge ${badgeClass}">${esc(stateLabel)}</span></div>
    ${q.wait_reason ? `<p class="micro">${esc(q.wait_reason)}</p>` : ""}
    <ol class="queue-line" aria-label="Active queue order">${chips}</ol>
  </section>`;
}

function renderCustomerTicket(note = "") {
  const order = state.placedOrder;
  if (!order) return;
  const trackingUrl = `${location.origin}${trackingHref(state.shopSlug, order.ticket, state.trackingToken)}`;
  const message = STATUS_COPY[order.status] || "The shop is updating your order.";
  const summaryItems = (order.items || []).map((item) => `<div class="summary-line"><span>${esc(item.name)}, ${item.pages ?? "Pages to confirm"}${item.pages == null ? "" : ` pages × ${item.copies}`}<small class="finishing-summary">${esc(finishingLabel(item))}</small></span><strong>${item.needs_review ? "To confirm" : money(item.total_paise)}</strong></div>`).join("");
  const canPay = !state.paymentUnknown && !state.payPending && order.payment_method === "razorpay" && order.status === "awaiting_payment" && order.payment_status !== "paid";
  const content = `<section class="surface ticket-card"><div class="ticket-top"><span class="empty-icon">${icon("receipt")}</span><div><span class="eyebrow">ORDER TICKET</span><h1 class="ticket-heading">Your print ticket</h1></div></div><div class="ticket-code"><span class="micro">Your token number</span><p class="ticket-number">${esc(order.ticket)}</p>${statusBadge(order.status)}</div><p>${esc(message)}</p>${renderNotice(note)}${renderOrderQueueCard(order)}${upiPanel(order)}
    <div class="ticket-divider"></div><div class="summary-line"><span>Payment</span><strong>${esc(pretty(order.payment_status))}${{ counter: " at counter", upi: " by UPI" }[order.payment_method] || ""}</strong></div>
    ${summaryItems}${order.status === "payment_verification" ? `<div class="notice">No payment has been collected. The shop will confirm the page count and final price first.</div>` : `<div class="summary-total"><span>Order total</span><span>${money(order.total_paise)}</span></div>`}<p class="micro">Keep this ticket and show it at ${esc(state.shop.name)}.</p>
    <p class="micro private-link-note">${icon("lock")} Your tracking link is private. Only share it with someone who should see this order.</p>
    <div class="ticket-actions">${canPay ? `<button class="btn accent" type="button" data-ticket-pay>${icon("payments")} Pay online</button>` : ""}<a class="btn" href="${esc(trackingUrl)}">Track order</a><button class="btn secondary" type="button" data-share-ticket>${icon("copy")} Share ticket</button><button class="btn secondary" type="button" data-print-ticket>Save / print ticket</button></div>
    <a class="small-link spaced" href="/?shop=${encodeURIComponent(state.shopSlug)}">Start another print order</a>
  </section>`;
  renderCustomerShell(content, "ticket");
  bindCustomerOrderActions(order);
  document.querySelector("[data-ticket-pay]")?.addEventListener("click", () => void launchRazorpay(order));
  document.querySelector("[data-share-ticket]")?.addEventListener("click", async () => {
    try {
      if (navigator.share) await navigator.share({ title: `Print ticket ${order.ticket}`, text: `${state.shop.name}, ${order.ticket}`, url: trackingUrl });
      else { await navigator.clipboard.writeText(trackingUrl); toast("Tracking link copied.", "success"); }
    } catch (error) { if (error.name !== "AbortError") toast("Could not share the tracking link.", "error"); }
  });
  document.querySelector("[data-print-ticket]")?.addEventListener("click", () => window.print());
}

async function renderTrackingPage(note = "") {
  const params = new URLSearchParams(location.search);
  const slug = params.get("shop") || "";
  const ticket = params.get("ticket") || "";
  let token;
  try { token = decodeURIComponent(location.hash.slice(1)); } catch { token = ""; }
  document.title = "Track your order | Blue Quire";
  if (!slug || !ticket || !token) {
    root.innerHTML = `<main class="customer-page"><div class="customer-wrap"><header class="customer-topbar">${wordmark("Order tracking")}<a class="track-link" href="/">New order</a></header><section class="surface ticket-card"><span class="empty-icon">${icon("track")}</span><span class="eyebrow">TRACK YOUR ORDER</span><h1>Open your private tracking link</h1><p>Paste the link from your print ticket to see the latest status and collection details.</p><form class="settings-form" data-track-form><div class="field"><label for="ticket-link">Tracking link</label><input id="ticket-link" type="url" required autocomplete="off" placeholder="Paste your tracking link here"></div><button class="btn accent full" type="submit" data-open-track>Open tracking</button></form><p class="micro">Your ticket includes a private access token. Ask the shop for help if you no longer have your link.</p></section></div></main>`;
    document.querySelector("[data-track-form]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      try { const target = new URL(document.getElementById("ticket-link").value); if (target.origin !== location.origin || target.pathname !== "/track" || !target.searchParams.get("ticket") || !target.searchParams.get("shop") || !target.hash) throw new Error(); location.href = target.href; }
      catch { toast("Paste a valid tracking link for this shop.", "error"); }
    });
    return;
  }
  if (state.trackBusy || state.payPending) return;
  state.trackBusy = true;
  try {
    const [track, shop] = await Promise.all([
      api(`/api/public/shops/${encodeURIComponent(slug)}/orders/${encodeURIComponent(ticket)}`, { headers: { "X-Tracking-Token": token } }),
      api(`/api/public/shops/${encodeURIComponent(slug)}`).catch(() => null),
    ]);
    state.shop = shop?.shop || { name: "Print shop", slug };
    state.shopSlug = slug;
    state.trackingToken = token;
    const order = track.order;
    state.trackStatus = order.status;
    state.paymentUnknown = false;
    const payButton = !!shop?.shop?.online_payment_available && order.status === "awaiting_payment" && order.payment_method === "razorpay" && order.payment_status !== "paid"
      ? `<button class="btn accent" data-track-pay>Pay online</button>` : "";
    const price = order.status === "payment_verification" ? `<div class="notice">The shop has not collected payment. The final total will appear here after page-count review.</div>`
      : `<div class="summary-total"><span>Order total</span><span>${money(order.total_paise)}</span></div>`;
    const content = `<section class="surface ticket-card"><div class="ticket-top"><span class="empty-icon">${icon("track")}</span><div><span class="eyebrow">ORDER TRACKING</span><h1 class="ticket-heading">Track your prints</h1></div></div><div class="ticket-code"><span class="micro">Your token number</span><p class="ticket-number">${esc(order.ticket)}</p>${statusBadge(order.status)}</div><p role="status">${esc(STATUS_COPY[order.status] || "The shop is updating your order.")}</p>${renderNotice(note)}${order.customer_notice ? renderNotice(order.customer_notice) : ""}${!shop ? renderNotice("The shop ordering page is currently unavailable. Your tracking ticket remains accessible.") : ""}${renderOrderQueueCard(order)}${upiPanel(order)}
      ${order.binding_copies ? `<div class="notice finishing-notice">Binding requested for ${esc(order.binding_copies)} cop${order.binding_copies === 1 ? "y" : "ies"}. The shop confirms finishing before marking the order complete.</div>` : ""}${trackingTimeline(order.status)}<div class="ticket-divider"></div><div class="summary-line"><span>Payment</span><strong>${esc(pretty(order.payment_status))}${{ counter: " at counter", upi: " by UPI" }[order.payment_method] || ""}</strong></div>${price}<div class="ticket-actions">${payButton}<button type="button" class="btn secondary" data-refresh-ticket>${icon("refresh")} Refresh status</button><a class="btn secondary" href="/?shop=${encodeURIComponent(slug)}">New order</a>${order.can_cancel ? '<button type="button" class="btn subtle" data-customer-cancel>Cancel order</button>' : ""}</div><p class="micro">Last shop update ${esc(dateTime(order.updated_at))} (IST). This page refreshes automatically.</p></section>`;
    renderCustomerShell(content, "ticket");
    bindCustomerOrderActions(order);
    document.querySelector("[data-track-pay]")?.addEventListener("click", async () => {
      state.placedOrder = { ...order, items: [] };
      await launchRazorpay(state.placedOrder);
    });
    document.querySelector("[data-refresh-ticket]")?.addEventListener("click", () => void renderTrackingPage());
  } catch (error) {
    root.innerHTML = `<main class="customer-page"><div class="customer-wrap"><header class="customer-topbar">${wordmark("Order tracking")}</header><section class="surface ticket-card"><h1>Ticket unavailable</h1>${renderNotice("This ticket could not be verified right now. Check the private link from your order.", "error")}<p>${esc(error.message)}</p><div class="ticket-actions"><button type="button" class="btn secondary" data-refresh-ticket>Try again</button><a class="btn" href="/track">Enter a tracking link</a></div></section></div></main>`;
    document.querySelector("[data-refresh-ticket]")?.addEventListener("click", () => void renderTrackingPage());
  } finally { state.trackBusy = false; }
}

function trackingTimeline(status) {
  // Derive coarse progress only from the current server state, not imagined
  // transition timestamps. Cancelled/failed orders don't imply completion.
  const buckets = [
    ["Order received", ["payment_verification", "awaiting_payment"]],
    ["Confirmed", ["confirmed", "queued", "preparing_documents", "ready_for_printing"]],
    ["Printing", ["printing", "partially_completed"]],
    ["Printed / ready for pickup", ["ready_for_collection", "completed"]],
  ];
  const current = buckets.findIndex(([, values]) => values.includes(status));
  if (current < 0) return `<div class="tracking-terminal">${statusBadge(status)}<p class="micro">Contact the shop if you need help with this ticket.</p></div>`;
  return `<ol class="timeline" aria-label="Order progress">${buckets.map(([label], index) => `<li class="timeline-row ${index === current ? "current" : index < current ? "done" : ""}" ${index === current ? 'aria-current="step"' : ""}><span class="timeline-dot" aria-hidden="true">${index < current ? icon("check") : ""}</span><span>${esc(label)}</span>${index === current ? `<small class="micro">Current</small>` : ""}</li>`).join("")}</ol>`;
}

function statusBadge(status) {
  return `<span class="status-badge ${esc(status)}">${esc(pretty(status))}</span>`;
}

function showModal(title, content, cleanup = null) {
  closeModal();
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop"; backdrop.setAttribute("role", "presentation");
  backdrop.innerHTML = `<section class="modal" role="dialog" aria-modal="true" aria-label="${esc(title)}"><div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="icon-btn" aria-label="Close dialog" data-modal-close>×</button></div>${content}</section>`;
  document.body.append(backdrop); state.modal = backdrop; state.modalCleanup = cleanup;
  backdrop.addEventListener("click", (event) => { if (event.target === backdrop) closeModal(); });
  state.previousFocus = document.activeElement;
  root.inert = true;
  document.body.classList.add("modal-open");
  document.querySelectorAll(".site-footer, .skip-link").forEach(element => { element.inert = true; });
  backdrop.querySelectorAll("[data-modal-close]").forEach(button => button.addEventListener("click", closeModal));
  (backdrop.querySelector("input:not([type=hidden]), select, textarea") || backdrop.querySelector("[data-modal-close]"))?.focus({preventScroll:true});
}

function closeModal() {
  if (!state.modal) return;
  state.modal.remove();
  state.modal = null;
  root.inert = false;
  document.body.classList.remove("modal-open");
  document.querySelectorAll(".site-footer, .skip-link").forEach(element => { element.inert = false; });
  state.modalCleanup?.(); state.modalCleanup = null;
  if (state.previousFocus?.isConnected) state.previousFocus.focus({preventScroll:true});
  state.previousFocus = null;
}

function startApplication() {
  if (location.pathname.startsWith("/admin") || location.pathname === "/platform") {
    void startOwner();
    clearInterval(state.ownerPoll);
    // Alerts keep running on every screen and in a background tab.
    clearInterval(state.alertPoll);
    if (location.pathname !== "/platform") state.alertPoll = setInterval(() => void refreshNotifications(), 15000);
    state.ownerPoll = setInterval(() => {
      if(location.pathname==="/platform"){
        if(state.owner?.user?.global_role==="super_admin"&&!state.modal&&!document.hidden&&!document.activeElement?.closest("input,select,textarea,button,a,[tabindex='0']"))void window.PlatformConsole.load();
        return;
      }
      if (!state.owner || !["overview", "orders", "queue", "payments"].includes(state.ownerView) || state.modal || state.selectedOrder || state.pollBusy || state.adminMutation || document.hidden || document.activeElement?.closest("#owner-content :is(input,select,textarea,button,a,[tabindex='0'])")) return;
      state.pollBusy = true;
      void loadOwnerView().finally(() => { state.pollBusy = false; });
    }, location.pathname === "/platform" ? 30000 : 15000);
  } else if (location.pathname === "/signup") {
    window.AccountPages.renderSignup();
  } else if (location.pathname === "/reset") {
    window.AccountPages.renderReset();
  } else if (location.pathname.startsWith("/track")) {
    const scheduleTrackPoll = () => {
      clearTimeout(state.trackPoll);
      const liveStages = ["awaiting_payment", "payment_verification", "confirmed", "queued", "preparing_documents", "ready_for_printing", "printing", "partially_completed"];
      const delay = liveStages.includes(state.trackStatus) ? 4000 : 15000;
      state.trackPoll = setTimeout(async () => {
        if (!location.pathname.startsWith("/track")) return;
        if (!document.hidden && !state.trackBusy && !state.payPending && !state.paymentUnknown && !document.querySelector("[data-upi-paid] input")?.value && !document.activeElement?.closest("input,button,a,textarea,select") && !document.querySelector("[data-open-track]")) {
          await renderTrackingPage();
        }
        scheduleTrackPoll();
      }, delay);
    };
    void renderTrackingPage().finally(scheduleTrackPoll);
  } else {
    void startCustomer();
  }
  document.querySelector("[data-skip-content]")?.addEventListener("click", () => {
    const main = root.querySelector("main") || root;
    main.tabIndex = -1;
    main.focus();
  });
  document.addEventListener("keydown", event => {
    if (!state.modal) return;
    if (event.key === "Escape") { event.preventDefault(); closeModal(); return; }
    if (event.key !== "Tab") return;
    const items = [...state.modal.querySelectorAll("button:not(:disabled), a[href], input:not(:disabled):not([type=hidden]), select:not(:disabled), textarea:not(:disabled), iframe, [tabindex='0']")].filter(item => !item.hidden && item.getClientRects().length);
    if (!items.length) return;
    if (event.shiftKey && document.activeElement === items[0]) { event.preventDefault(); items.at(-1).focus(); }
    else if (!event.shiftKey && document.activeElement === items.at(-1)) { event.preventDefault(); items[0].focus(); }
  });
}

startApplication();
