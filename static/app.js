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
    cache: "no-store",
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
  return '<img class="wordmark-mark" src="/static/brand-192.png" alt="">';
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

function customerActionDisabled(stage = state.customerStage) {
  if (state.redirectingToTicket || state.customerBusy || state.placingOrder || state.uploadXhr || state.restoreError || !state.documents.length ||
      !state.quote || !state.shop?.available || !state.shop?.pricing_ready) return true;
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
    canUpi ? `<label class="payment-choice"><input type="radio" name="payment-method" value="upi" ${state.checkout.method === "upi" ? "checked" : ""}><span><strong>Pay now by UPI</strong><small>Pay the shop directly from any UPI app. Printing can start before you arrive.</small></span></label>` : "",
    canCounter ? `<label class="payment-choice"><input type="radio" name="payment-method" value="counter" ${state.checkout.method === "counter" ? "checked" : ""}><span><strong>Pay at the counter</strong><small>Shop staff will verify payment when you arrive.</small></span></label>` : "",
    canOnline ? `<label class="payment-choice"><input type="radio" name="payment-method" value="razorpay" ${state.checkout.method === "razorpay" ? "checked" : ""}><span><strong>Pay online</strong><small>UPI, cards, and other methods enabled for the shop.</small></span></label>` : "",
  ].filter(Boolean).join("");
  const placeButton = `<button class="btn accent full desktop-order-action" type="button" data-place-order ${customerActionDisabled("checkout") ? "disabled" : ""}>${quote.needs_review ? "Request price review" : "Place order"}</button>`;
  const content = `<div class="customer-main"><div class="customer-content">${renderNotice(reviewNotice)}<section class="surface panel"><div class="panel-head"><div><h2>${icon("file")}Order details</h2><p>Double-check each file before submitting.</p></div></div>
      <div class="file-list">${quote.items.map((item) => `<div class="file-card"><div class="file-head"><span class="file-type">${icon("file")}</span><div class="file-head-main"><div class="file-name">${esc(item.name)}</div><div class="file-size">${item.pages == null ? "Page count to confirm" : `${item.pages} ${item.pages === 1 ? "page" : "pages"}`}, ${item.copies} ${item.copies === 1 ? "copy" : "copies"}, ${esc(item.paper_size)}, ${esc(item.color === "bw" ? "Black & white" : "Color")}, ${esc(item.sides)}-side · ${perSheetLabel(item)} · ${item.physical_sheets ?? "—"} sheets</div><div class="file-size finishing-summary">${esc(finishingLabel(item))}${item.add_ons_paise ? ` · Finishing ${money(item.add_ons_paise)}` : ""}</div></div><strong>${item.needs_review ? "To confirm" : money(item.total_paise)}</strong></div></div>`).join("")}</div>
    </section><section class="surface panel"><div class="panel-head"><div><h2>Contact for collection</h2><p>Optional details that can help the shop identify your order.</p></div></div><div class="field-row"><div class="field"><label for="customer-name">Name <span class="micro">(optional)</span></label><input id="customer-name" autocomplete="name" maxlength="120" placeholder="Name for your ticket" value="${esc(state.checkout.name)}"></div><div class="field"><label for="customer-phone">Mobile <span class="micro">(optional)</span></label><input id="customer-phone" type="tel" autocomplete="tel" maxlength="32" placeholder="Contact number" value="${esc(state.checkout.phone)}"></div></div></section>
      <section class="surface panel"><div class="panel-head"><div><h2>${icon("payments")}${quote.needs_review ? "Before payment" : "Payment method"}</h2><p>${quote.needs_review ? "Your price must be confirmed first." : "Select the method offered by your shop."}</p></div></div><fieldset class="payment-methods"><legend class="sr-only">Payment method</legend>${paymentMethods || renderNotice("No payment method is currently enabled for this shop.", "error")}</fieldset>
      <p class="checkout-legal micro">Review the <a href="/legal#terms">terms of service</a> and <a href="/legal#refunds">cancellation and refund policy</a> before placing your order.</p><div class="action-row"><button class="btn secondary" type="button" data-back-upload>Edit documents</button></div></section></div>${customerAside(placeButton)}</div>`;
  renderCustomerShell(content, "checkout");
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
    const response = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders`, {
      method: "POST", headers: { "X-Order-Draft": state.draftToken, "Idempotency-Key": `order-${state.draftId}` },
      body: { customer_name: state.checkout.name || "", customer_phone: state.checkout.phone || "", payment_method: paymentMethod, quote_revision: state.quote.quote_revision, accepted_total_paise: state.quote.total_paise },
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
  awaiting_payment: "Your price is confirmed. Complete payment before the shop starts printing.", payment_verification: "The shop is checking page counts and will confirm your price before payment.",
  confirmed: "Your order is confirmed and waiting for the shop.", queued: "Your documents are in the print queue.",
  preparing_documents: "The shop is preparing your documents.", ready_for_printing: "Your order is ready to print.",
  printing: "Your documents are being printed.", partially_completed: "Some documents are printed; the shop is finishing the rest.",
  ready_for_collection: "Your order is ready for collection.", completed: "Your documents have finished printing. Confirm pickup with your shop.",
  cancelled: "This order was cancelled.", failed: "The shop hit a printing problem and is reviewing the order.",
};

function upiPanel(order) {
  if (order.payment_claimed_at && order.payment_status === "pending" && order.status === "awaiting_payment") return renderNotice("Thanks. The shop is checking its UPI app and will confirm your payment here.");
  const upi = order.upi;
  if (!upi) return order.payment_method === "upi" && order.status === "awaiting_payment" ? renderNotice("UPI is not available right now. Please pay at the counter.") : "";
  return `<section class="upi-panel" aria-labelledby="upi-title"><h2 id="upi-title">Pay ${money(upi.amount_paise)} by UPI</h2>
    <a class="btn accent full upi-open" href="${esc(upi.uri)}">Open UPI app</a>${upi.qr ? `<img class="pay-qr" src="${esc(upi.qr)}" alt="UPI payment QR code" width="190" height="190">` : ""}
    <p class="upi-id">To <strong>${esc(upi.upi_id)}</strong> <button type="button" class="btn subtle small" data-copy-upi>Copy</button></p>
    <form data-upi-paid><label class="field"><span>UPI transaction ID <span class="micro">(optional, helps the shop find it)</span></span><input name="reference" autocomplete="off" maxlength="40" pattern="[A-Za-z0-9]{6,40}" title="Letters and numbers only"></label><button class="btn secondary full" type="submit">I have paid</button></form></section>`;
}
async function customerOrderAction(order, action, body = {}) {
  const { order: latest } = await api(`/api/public/shops/${encodeURIComponent(state.shopSlug)}/orders/${encodeURIComponent(order.ticket)}/${action}`, { method: "POST", headers: { "X-Tracking-Token": state.trackingToken }, body });
  if (location.pathname === "/track") return renderTrackingPage();
  state.placedOrder = { ...state.placedOrder, ...latest };
  renderCustomerTicket();
}
function bindCustomerOrderActions(order) {
  document.querySelector("[data-copy-upi]")?.addEventListener("click", () => void window.AccountPages.copy(order.upi.upi_id, "UPI ID copied."));
  document.querySelector("[data-upi-paid]")?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = event.currentTarget.querySelector("[type=submit]"), reference = new FormData(event.currentTarget).get("reference").trim();
    button.disabled = true;
    try { await customerOrderAction(order, "upi-paid", { reference }); toast("The shop has been told to check your payment.", "success"); }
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

function renderCustomerTicket(note = "") {
  const order = state.placedOrder;
  if (!order) return;
  const trackingUrl = `${location.origin}${trackingHref(state.shopSlug, order.ticket, state.trackingToken)}`;
  const message = STATUS_COPY[order.status] || "The shop is updating your order.";
  const summaryItems = (order.items || []).map((item) => `<div class="summary-line"><span>${esc(item.name)}, ${item.pages ?? "Pages to confirm"}${item.pages == null ? "" : ` pages × ${item.copies}`}<small class="finishing-summary">${esc(finishingLabel(item))}</small></span><strong>${item.needs_review ? "To confirm" : money(item.total_paise)}</strong></div>`).join("");
  const canPay = !state.paymentUnknown && !state.payPending && order.payment_method === "razorpay" && order.status === "awaiting_payment" && order.payment_status !== "paid";
  const content = `<section class="surface ticket-card"><div class="ticket-top"><span class="empty-icon">${icon("receipt")}</span><div><span class="eyebrow">ORDER TICKET</span><h1 class="ticket-heading">Your print ticket</h1></div></div><div class="ticket-code"><span class="micro">Show this ticket at the shop</span><p class="ticket-number">${esc(order.ticket)}</p>${statusBadge(order.status)}</div><p>${esc(message)}</p>${renderNotice(note)}${upiPanel(order)}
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
    state.paymentUnknown = false;
    const payButton = !!shop?.shop?.online_payment_available && order.status === "awaiting_payment" && order.payment_method === "razorpay" && order.payment_status !== "paid"
      ? `<button class="btn accent" data-track-pay>Pay online</button>` : "";
    const price = order.status === "payment_verification" ? `<div class="notice">The shop has not collected payment. The final total will appear here after page-count review.</div>`
      : `<div class="summary-total"><span>Order total</span><span>${money(order.total_paise)}</span></div>`;
    const content = `<section class="surface ticket-card"><div class="ticket-top"><span class="empty-icon">${icon("track")}</span><div><span class="eyebrow">ORDER TRACKING</span><h1 class="ticket-heading">Track your prints</h1></div></div><div class="ticket-code"><span class="micro">Your ticket number</span><p class="ticket-number">${esc(order.ticket)}</p>${statusBadge(order.status)}</div><p role="status">${esc(STATUS_COPY[order.status] || "The shop is updating your order.")}</p>${renderNotice(note)}${order.customer_notice ? renderNotice(order.customer_notice) : ""}${!shop ? renderNotice("The shop ordering page is currently unavailable. Your tracking ticket remains accessible.") : ""}${upiPanel(order)}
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

const OWNER_NAV = [
  ["overview", "Overview"], ["orders", "Orders"], ["queue", "Print queue"],
  ["payments", "Payments & reports"], ["settings", "Shop settings"],
  ["agent", "Print Agent"], ["staff", "Staff access"], ["billing", "Plan & usage"],
];
const ORDER_STATUSES = ["payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents", "ready_for_printing",
  "printing", "partially_completed", "ready_for_collection", "completed", "cancelled", "failed"];
const STAFF_PERMISSIONS = ["orders.view", "orders.download", "orders.manage", "printing.approve",
  "payments.manage", "reports.view", "prices.manage", "settings.manage", "staff.manage"];
const VIEW_PERMISSIONS = { overview: ["orders.view"], orders: ["orders.view"], queue: ["orders.view"],
  payments: ["reports.view"], settings: ["settings.manage", "prices.manage"], agent: ["printing.approve"], staff: ["staff.manage"], billing: ["settings.manage"] };
function ownerCan(permission) {
  return !!(state.owner?.user?.global_role === "super_admin" || (state.owner?.shop?.role === "owner") ||
    state.owner?.shop?.permissions?.[permission] === true);
}
function availableOwnerNav() {
  const owner = state.owner;
  if (!owner) return [];
  return [
    ...(owner.user.global_role === "super_admin" ? [["platform", "Platform"]] : []),
    ...(owner.shop ? OWNER_NAV.filter(([view]) => VIEW_PERMISSIONS[view]?.some(ownerCan)) : []),
  ];
}
const WORKSPACE_GROUPS = [["Counter", ["overview", "orders", "queue", "payments"]], ["Shop management", ["settings", "agent", "staff", "billing"]], ["Administration", ["platform"]]];
function groupedWorkspaceNav(nav, render) {
  return WORKSPACE_GROUPS.map(([name, ids]) => {
    const links = nav.filter(([id]) => ids.includes(id));
    return links.length ? `<div class="workspace-nav-group"><span class="workspace-group-title">${esc(name)}</span>${links.map(render).join("")}</div>` : "";
  }).join("");
}
function moreWorkspaceTools() {
  const nav = availableOwnerNav();
  showModal("Workspace menu", `<nav class="workspace-menu" aria-label="All workspace tools">${groupedWorkspaceNav(nav, ([id, name]) =>
    `<button type="button" data-menu-view="${esc(id)}" ${state.ownerView === id ? 'aria-current="page"' : ""}>${icon(id)}${esc(name)}</button>`)}</nav>
    <div class="menu-utilities">${state.owner?.shop ? `<a href="/?shop=${encodeURIComponent(state.owner.shop.slug)}">Customer order page ${icon("arrow")}</a>` : ""}<a href="/legal#support">Help & support</a><button type="button" data-menu-password>Account security</button><button type="button" data-menu-logout>Sign out</button></div>`);
  state.modal.querySelectorAll("[data-menu-view]").forEach(b => b.addEventListener("click", () => { const view = b.dataset.menuView; closeModal(); setOwnerView(view); }));
  state.modal.querySelector("[data-menu-password]").addEventListener("click", () => { closeModal(); showChangePassword(); });
  state.modal.querySelector("[data-menu-logout]").addEventListener("click", () => { closeModal(); document.querySelector("[data-owner-logout]")?.click(); });
}
function viewContext(key) {
  const id = (state.viewLoads[key] || 0) + 1;
  state.viewLoads[key] = id;
  return { key, id, epoch: state.viewEpoch, view: state.ownerView, shop: state.owner?.shop?.slug };
}
function viewCurrent(ctx) {
  return !!state.owner && ctx.epoch === state.viewEpoch && ctx.view === state.ownerView &&
    ctx.shop === state.owner?.shop?.slug && state.viewLoads[ctx.key] === ctx.id;
}

function statusBadge(status) {
  return `<span class="status-badge ${esc(status)}">${esc(pretty(status))}</span>`;
}

function ownerNotice(text, kind = "") {
  return text ? `<div class="notice ${kind}" role="status">${esc(text)}</div>` : "";
}

function renderOwnerLogin(message = "", success = false, email = "") {
  const platformLogin = location.pathname === "/platform";
  document.title = (platformLogin ? "Platform sign in" : "Shop sign in") + " | Blue Quire";
  state.owner = null;
  state.csrf = "";
  state.notifications = [];
  root.innerHTML = `<main class="customer-page login-page"><div class="login-layout"><div class="login-intro"><div class="login-brand">${wordmark(platformLogin ? "Platform console" : "Shop workspace")}</div><span class="hero-label">${platformLogin ? "PLATFORM OPERATIONS" : "THE PRINT WORKSPACE"}</span><h1>${platformLogin ? "Your entire print network, in focus." : "Keep every print order in focus."}</h1><p>${platformLogin ? "Secure access to your network, shop operations and financial reporting." : "Manage customer requests, payments and your print queue from one organised workspace."}</p>
    <ul class="login-benefits"><li>${icon("queue")} See and manage print orders</li><li>${icon("payments")} Review payment records</li><li>${icon("agent")} Coordinate printer jobs</li></ul>${printerArt()}</div><section class="surface admin-login"><div class="login-mobile-brand">${wordmark(platformLogin ? "Platform console" : "Shop workspace")}</div><span class="eyebrow">WELCOME</span>
    <h1>${platformLogin ? "Sign in to the platform" : "Sign in to your shop"}</h1><p>${platformLogin ? "Platform administrator accounts only." : "Use your owner or staff account."}</p>${ownerNotice(message, success ? "success" : "error")}
    <form data-owner-login><div class="field"><label for="login-email">Email address</label><input id="login-email" name="email" type="email" autocomplete="username" value="${esc(email)}" placeholder="you@example.com" required></div>
    <div class="field"><label for="login-password">Password</label><input id="login-password" name="password" type="password" autocomplete="current-password" required></div>
    <div class="field" data-login-code hidden><label for="login-code">Code from your authenticator app</label><input id="login-code" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="20"><small class="micro">Lost your phone? Enter a recovery code instead.</small></div><p class="form-error" role="alert" data-login-error></p>
    <button class="btn full accent" type="submit">Sign in ${icon("arrow")}</button></form>
    ${platformLogin ? "" : `<details class="login-help"><summary>Forgot your password?</summary><p>Staff: ask your shop owner. Shop owners: <a href="/legal#support">contact Blue Quire</a>. You will get a link to choose a new one.</p></details><p class="micro">New to Blue Quire? <a href="/signup">Set up your shop</a>.</p>`}
    <p class="micro">Looking to print? <a href="/">Open the customer order page</a>.</p></section></div></main>`;
  document.querySelector("[data-owner-login]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.currentTarget.querySelector("button[type=submit]");
    button.disabled = true;
    button.textContent = "Signing in…";
    const form = new FormData(event.currentTarget);
    try {
      const result = await api("/api/auth/login", { method: "POST", body: Object.fromEntries(form) });
      state.csrf = result.csrf_token;
      await startOwner();
    } catch (error) {
      button.disabled = false;
      if (error.code?.startsWith("two_step")) {
        // Keep the password that was just accepted and ask only for the code.
        const field = document.querySelector("[data-login-code]"), input = document.getElementById("login-code");
        document.querySelector("[data-login-error]").textContent = error.code === "two_step_invalid" ? error.message : "";
        button.textContent = "Sign in"; field.hidden = false; input.required = true; input.value = ""; input.focus();
        return;
      }
      renderOwnerLogin(error.message, false, form.get("email"));
      document.getElementById("login-password")?.focus();
    }
  });
}

async function startOwner() {
  try {
    const result = await api("/api/auth/me");
    state.csrf = result.csrf_token;
    const user = result.user;
    if (location.pathname === "/platform") {
      if (user.global_role !== "super_admin") {
        state.owner = {user, shop:null, shops:[]};
        root.innerHTML = `<main class="customer-page"><section class="surface empty-state"><h1>Platform access restricted</h1><p>Your account is assigned to a shop, not the platform console.</p><a class="btn" href="/admin">Return to shop workspace</a><button class="btn secondary" data-platform-logout>Sign out</button></section></main>`;
        document.querySelector("[data-platform-logout]").onclick = async () => {try {await api("/api/auth/logout",{method:"POST",body:{}});renderOwnerLogin();} catch(error){toast(error.message,"error");}};
        return;
      }
      state.owner = {user, shop:null, shops:[]};
      state.ownerView = "platform";
      window.PlatformConsole.renderShell();
      await window.PlatformConsole.load();
      return;
    }
    let shops = result.shops || [];
    if (user.global_role === "super_admin") {
      if (!new URLSearchParams(location.search).get("shop")) { location.replace("/platform"); return; }
      const platform = await api("/api/super-admin/shops");
      shops = platform.shops || [];
    }
    const previousOwner = state.owner;
    let selectedShop;
    if (previousOwner?.user?.id === user.id && previousOwner.shop) {
      const slug = previousOwner.shop.slug;
      selectedShop = shops.find((shop) => shop.slug === slug) || shops.find(shop => shop.status === "active") || null;
    } else {
      const preferred = new URLSearchParams(location.search).get("shop");
      selectedShop = shops.find((shop) => shop.slug === preferred) || shops.find(shop => shop.status === "active") || shops[0] || null;
    }
    state.owner = { ...(previousOwner || {}), user, shops, shop: selectedShop || shops[0] || null };
    if (previousOwner?.user?.id !== user.id || previousOwner?.shop?.slug !== state.owner.shop?.slug) state.notifications = [];
    if (user.global_role === "super_admin" && !state.owner.shop) state.ownerView = "platform";
    if (state.owner.shop && state.ownerView === "platform") state.ownerView = "overview";
    if (!availableOwnerNav().some(([id]) => id === state.ownerView)) state.ownerView = availableOwnerNav()[0]?.[0] || "no-access";
    renderOwnerShell();
    await loadOwnerView();
    await refreshNotifications();
  } catch (error) {
    if (error.status === 401) renderOwnerLogin();
    else if (state.owner) {
      ownerContent(`<section class="surface admin-panel">${ownerNotice(error.message, "error")}<button type="button" class="btn secondary" data-retry-owner>Retry workspace</button></section>`);
      document.querySelector("[data-retry-owner]")?.addEventListener("click", () => void startOwner());
    } else renderOwnerLogin(error.message);
  }
}

const OWNER_VIEW_COPY = {
    overview: ["Counter overview", "Your next task, recent tickets and shop totals."],
    orders: ["Orders", "Search and manage customer print orders."],
    queue: ["Print queue", "Review jobs waiting for a printer or staff action."],
    payments: ["Payments & reports", "Review receipts, pending amounts, and refunds."],
    settings: ["Shop settings", "Manage your public profile, prices, and print rules."],
    agent: ["Local Print Agent", "Connect this shop computer to the secure print queue."],
    billing: ["Plan & usage", "Your Blue Quire plan and how much of it you have used."],
    staff: ["Staff & activity", "Manage team access and review recent changes in this shop."],
    platform: ["Platform", "Manage registered shops and platform activity."],
};
function ownerViewCopy(view) {
  return OWNER_VIEW_COPY[view] || ["Your workspace", "Your shop administrator controls which tools you can access."];
}

function renderOwnerShell() {
  const owner = state.owner;
  if (!owner) return renderOwnerLogin();
  const isPlatformAdmin = owner.user.global_role === "super_admin";
  const nav = availableOwnerNav();
  const showShopSelect = isPlatformAdmin && owner.shops.length || owner.shops.length > 1;
  const shopOptions = `${isPlatformAdmin ? '<option value="">Platform view</option>' : ""}${owner.shops.map((shop) => `<option value="${esc(shop.slug)}" ${owner.shop?.slug === shop.slug ? "selected" : ""}>${esc(shop.name)}${shop.status === "suspended" ? ", suspended" : ""}</option>`).join("")}`;
  const shopSelect = showShopSelect ? `<label class="sidebar-shop-select"><span>WORKSPACE</span><select data-shop-select aria-label="Choose shop workspace">${shopOptions}</select></label>` :
    `<div class="sidebar-shop"><span>WORKSPACE</span><strong>${esc(owner.shop?.name || "Platform administration")}</strong><small>${esc(owner.shop ? `/${owner.shop.slug}` : "All registered shops")}</small></div>`;
  const navButtons = groupedWorkspaceNav(nav, ([id, label]) => `<button type="button" data-owner-view="${id}" ${state.ownerView === id ? 'aria-current="page"' : ""} class="${state.ownerView === id ? "active" : ""}">${icon(id)}${esc(label)}</button>`);
  const mobileLabels = { overview: "Overview", orders: "Orders", queue: "Queue", payments: "Payments", settings: "Settings", agent: "Printer", staff: "Staff", billing: "Plan", platform: "Platform" };
  const primaryMobile = nav.filter(([id]) => ["overview", "orders", "queue"].includes(id));
  const shortcuts = primaryMobile.length ? primaryMobile : nav.slice(0, 3);
  const mobileNav = shortcuts.map(([id, label]) => `<button type="button" data-owner-view="${id}" aria-label="${esc(label)}" ${state.ownerView === id ? 'aria-current="page"' : ""} class="${state.ownerView === id ? "active" : ""}">${icon(id)}<span>${mobileLabels[id] || esc(label)}</span></button>`).join("");
  const [title, subtitle] = ownerViewCopy(state.ownerView);
  document.title = `${title} | Blue Quire`;
  state.viewEpoch++;
  const initials = (owner.user.name || owner.user.email || "S").slice(0, 1).toUpperCase();
  const unread = state.notifications.filter(item => !item.read_at).length;
  root.innerHTML = `<div class="admin-app"><aside class="admin-sidebar">${wordmark("Shop workspace")}${shopSelect}
      <nav class="side-nav" aria-label="Shop navigation">${navButtons}</nav>
      <div class="sidebar-footer"><a class="sidebar-link" href="/?shop=${encodeURIComponent(owner.shop?.slug || "")}">${icon("arrow")} Customer order page</a><a class="sidebar-link" href="/legal#support">${icon("help")} Help & support</a><button type="button" data-change-password>${icon("lock")} Account security</button><button type="button" data-owner-logout>Sign out</button></div></aside>
    <main class="admin-main"><div class="mobile-workspace">${wordmark(owner.shop?.name || "Platform")}${showShopSelect ? `<label class="mobile-shop-select"><span class="sr-only">Choose shop workspace</span><select data-shop-select>${shopOptions}</select></label>` : ""}</div><header class="admin-topbar"><div class="admin-heading"><span class="eyebrow workspace-breadcrumb">${esc(owner.shop?.name || "Platform administration")}</span><h1>${esc(title)}</h1><p>${esc(subtitle)}</p></div><div class="top-actions">
      ${ownerCan("orders.view") && owner.shop ? `<button class="btn secondary notification-button" type="button" data-notifications aria-label="Notifications">${icon("bell")}<span class="notification-label">Updates</span><span data-unread-count>${unread || ""}</span></button>` : ""}
      <button type="button" class="user-chip" data-change-password aria-label="Account security"><span class="avatar" aria-hidden="true">${esc(initials)}</span><span class="user-details"><strong>${esc(owner.user.name || owner.user.email)}</strong><small>${esc(isPlatformAdmin ? "Platform admin" : pretty(owner.shop?.role || "Staff"))}</small></span></button></div></header>
      <div class="admin-content" id="owner-content"><div class="loading-block" role="status"><span class="loading-spinner" aria-hidden="true"></span>Loading shop data…</div></div></main>
    <nav class="admin-mobilebar counter-mobilebar" aria-label="Mobile navigation">${mobileNav}<button type="button" data-more-tools aria-haspopup="dialog" class="${shortcuts.some(([id]) => id === state.ownerView) ? "" : "active"}">${icon("settings")}<span>Menu</span></button></nav></div>`;
  document.querySelector("[data-more-tools]")?.addEventListener("click", moreWorkspaceTools);
  document.querySelectorAll("[data-owner-view]").forEach((button) => button.addEventListener("click", () => {
    setOwnerView(button.dataset.ownerView);
  }));
  document.querySelectorAll("[data-shop-select]").forEach(select => select.addEventListener("change", (event) => {
    clearTimeout(state.orderSearchTimer);
    state.owner.shop = state.owner.shops.find((shop) => shop.slug === event.target.value) || null;
    state.notifications = [];
    if (!state.owner.shop && isPlatformAdmin) { location.assign("/platform"); return; }
    state.ownerView = state.owner.shop ? "overview" : "platform";
    if (!availableOwnerNav().some(([id]) => id === state.ownerView)) state.ownerView = availableOwnerNav()[0]?.[0] || "no-access";
    state.selectedOrder = null;
    state.ownerFilters = { search: "", status: "", payment_status: "", from: "", to: "", offset: 0 };
    state.orderFiltersExpanded = false;
    state.queueFilter = "work";
    state.pairing = null;
    state.settings = null;
    renderOwnerShell();
    void loadOwnerView();
    void refreshNotifications();
  }));
  document.querySelectorAll("[data-owner-logout]").forEach(button => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await api("/api/auth/logout", { method: "POST", body: {} });
      state.owner = null; state.csrf = ""; state.selectedOrder = null;
      renderOwnerLogin("You have signed out.", true);
    } catch (error) {
      if (error.status === 401) { state.selectedOrder = null; renderOwnerLogin("Your session has ended.", true); }
      else { toast(`Sign out could not be confirmed. ${error.message}`, "error"); button.disabled = false; }
    }
  }));
  document.querySelector("[data-notifications]")?.addEventListener("click", () => void showNotifications());
  document.querySelectorAll("[data-change-password]").forEach(button => button.addEventListener("click", showChangePassword));
}

function ownerContent(html) {
  const content = document.getElementById("owner-content");
  if (!content) return;
  if (state.qrUrl) { URL.revokeObjectURL(state.qrUrl); state.qrUrl = null; }
  const motionKey = `${state.ownerView}:${state.ownerView === "platform" ? state.platformView : ""}:${state.selectedOrder || ""}:${state.ownerView === "settings" ? state.settingsTab : ""}`;
  const changed = content.dataset.motionKey !== motionKey;
  content.dataset.motionKey = motionKey;
  content.removeAttribute("aria-busy");
  content.innerHTML = html;
  content.classList.remove("workspace-enter");
  if (changed) content.classList.add("workspace-enter");
  const requirements = {
    "orders.view": "[data-go-orders], [data-open-order], [data-ticket-open], [data-order-lane]",
    "orders.download": "[data-doc-preview], [data-doc-download], [data-doc-original]",
    "orders.manage": "[data-page-review], [data-cancel-order], [data-order-status]",
    "printing.approve": "[data-go-agent], [data-agent-open], [data-create-print], [data-manual-start], [data-manual-done], [data-confirm-job], [data-resolve-job], [data-retry-job], [data-queue-action], [data-priority], [data-fallback], [data-resolve-queue]",
    "payments.manage": "[data-counter-paid], [data-refund-order], [data-refund-payment]",
    "settings.manage": "[data-new-pairing], [data-copy-pair], [data-revoke-agent], [data-go-print-settings]",
  };
  for (const [permission, selector] of Object.entries(requirements)) {
    if (!ownerCan(permission)) content.querySelectorAll(selector).forEach(element => {
      if (element.matches("[data-open-order]") && element.tagName === "BUTTON") {
        const label = document.createElement("span"); label.className = "table-primary"; label.textContent = element.textContent; element.replaceWith(label);
      } else element.hidden = true;
    });
  }
  content.querySelectorAll(".table-wrap").forEach(wrapper => {
    wrapper.tabIndex = 0;
    wrapper.setAttribute("role", "region");
    wrapper.setAttribute("aria-label", "Scrollable data table");
  });
}

async function loadOwnerView() {
  if (!state.owner) return;
  const ctx = viewContext("workspace");
  if (state.ownerView === "no-access") {
    ownerContent(`<section class="surface admin-panel">${emptyState("No workspace tools assigned", "Ask your shop administrator to grant the access you need. You can safely sign out or switch to another shop.")}</section>`);
    return;
  }
  if (!state.owner.shop && state.ownerView !== "platform") {
    ownerContent(`<section class="surface empty-state"><h3>No shop is connected</h3><p>Create a shop from the platform view to start receiving print orders.</p><button class="btn" data-platform-open>Open platform</button></section>`);
    document.querySelector("[data-platform-open]")?.addEventListener("click", () => { state.ownerView = "platform"; renderOwnerShell(); void loadOwnerView(); });
    return;
  }
  try {
    // The platform console has its own page and script.
    if (state.ownerView === "platform") { location.assign("/platform"); return; }
    if (state.ownerView === "overview") return await loadOverview();
    if (state.ownerView === "orders") return await loadOrders();
    if (state.ownerView === "queue") return await loadQueue();
    if (state.ownerView === "payments") return await loadPayments();
    if (state.ownerView === "settings") return await loadSettings();
    if (state.ownerView === "agent") return await loadAgents();
    if (state.ownerView === "staff") return await loadStaff();
    if (state.ownerView === "billing") return await loadBilling();
  } catch (error) {
    if (!viewCurrent(ctx)) return;
    if (error.status === 401) { renderOwnerLogin("Your session has expired. Please sign in again."); return; }
    ownerContent(`<section class="surface admin-panel"><div class="empty-state"><span class="empty-icon">${icon(error.status === 403 ? "lock" : "refresh")}</span><h3>${error.status === 403 ? "Access restricted" : "Workspace could not load"}</h3>${ownerNotice(error.message, "error")}<button class="btn secondary" data-reload-view>Retry</button></div></section>`);
    document.querySelector("[data-reload-view]")?.addEventListener("click", () => void loadOwnerView());
  }
}

const ORDER_LANES = [
  { status: "failed", title: "Failed orders", description: "Check what stopped before retrying.", glyph: "help", tone: "clay" },
  { status: "payment_verification", title: "Price review", description: "Page counts need a shop check.", glyph: "file", tone: "honey" },
  { status: "confirmed", title: "Paid & confirmed", description: "Review tickets for print preparation.", glyph: "receipt", tone: "fern" },
  { status: "awaiting_payment", title: "Awaiting payment", description: "Check tickets waiting for payment.", glyph: "payments", tone: "slate" },
];
const orderStateLabel = status => ({ payment_verification: "Price review", confirmed: "Paid & confirmed", completed: "Print complete" }[status] || pretty(status));
const periodCount = n => Number.isSafeInteger(n) && n >= 0 ? new Intl.NumberFormat("en-IN").format(n) : "—";
const periodMoney = n => Number.isSafeInteger(n) ? money(n) : "—";
function laneCount(stats, status) {
  const counts = stats.order_status_counts;
  if (!counts || typeof counts !== "object" || Array.isArray(counts)) return null;
  if (!Object.hasOwn(counts, status)) return 0;
  return Number.isSafeInteger(counts[status]) && counts[status] >= 0 ? counts[status] : null;
}
function counterFocus(d) {
  if (d.upi_claims) return { copy: [`${periodCount(d.upi_claims)} ${d.upi_claims === 1 ? "customer says they" : "customers say they"} paid by UPI.`, "Check your UPI app, then confirm the payment so you can start printing.", "Check payments"], status: "awaiting_payment" };
  const lane = ORDER_LANES.find(item => laneCount(d, item.status) > 0);
  if (lane) {
    const n = laneCount(d, lane.status), singular = n === 1, quantity = periodCount(n);
    const copy = {
      failed: [quantity + (singular ? " order needs a second look." : " orders need a second look."), "Check the failure details and previous print attempts before choosing a next step.", "Review failed orders"],
      payment_verification: [quantity + (singular ? " ticket needs a price review." : " tickets need a price review."), "Open the ticket to check its document pages before a final price is confirmed.", "View price reviews"],
      confirmed: [quantity + (singular ? " paid ticket to prepare." : " paid tickets to prepare."), "Review the documents and requested settings before sending anything to print.", "View confirmed orders"],
      awaiting_payment: [quantity + (singular ? " ticket is awaiting payment." : " tickets are awaiting payment."), "Check the payment method and current receipt before starting print work.", "View unpaid tickets"],
    };
    return { copy: copy[lane.status], status: lane.status };
  }
  if (!d.total_orders && d.total_orders === 0) return { copy: ["Ready for your first ticket.", "Open the customer order page to check your shop details before sharing it.", "Open customer page"], link: true };
  return { copy: ["Check the print queue.", "Review work already in progress and see which jobs need confirmation.", "Open print queue"], view: "queue" };
}
function counterMetric(name, value, detail, glyph) {
  return `<div class="counter-metric"><dt class="metric-heading">${icon(glyph)} ${esc(name)}</dt><dd>${esc(value)}</dd><dd class="metric-note">${esc(detail)}</dd></div>`;
}
function counterTicketRows(orders, summary = false) {
  if (!orders.length) return "";
  return `<ol class="counter-ticket-list ${summary ? "compact" : ""}" aria-label="${summary ? "Newest tickets" : "Matching tickets"}">${orders.map(o => {
    const amount = o.status === "payment_verification" ? "Price in review" : periodMoney(o.total_paise);
    const count = Number.isSafeInteger(o.document_count) ? periodCount(o.document_count) + (o.document_count === 1 ? " file" : " files") : "";
    return `<li><button type="button" data-ticket-open="${esc(o.id)}" class="counter-ticket" aria-label="Open order ${esc(o.ticket)}">
      <span class="ticket-ident"><strong>${esc(o.ticket)}</strong><small>${esc(o.customer_name || "Walk-in customer")}${!summary && o.customer_phone ? " · " + esc(o.customer_phone) : ""}</small></span>
      <span class="ticket-timing"><small>${esc(dateTime(o.created_at))} IST</small>${count ? `<small>${esc(count)}</small>` : ""}</span>
      <span class="ticket-state"><span class="status-badge ${esc(o.status)}">${esc(orderStateLabel(o.status))}</span></span>
      <span class="ticket-value"><strong>${esc(amount)}</strong><small>${o.payment_claimed ? "Check UPI payment" : esc(pretty(o.payment_status))}</small></span><span class="ticket-chevron" aria-hidden="true">›</span>
    </button></li>`;
  }).join("")}</ol>`;
}
function cleanOrderFilters() { return { search: "", status: "", payment_status: "", from: "", to: "", offset: 0 }; }
function openOrderLane(status) {
  if (!ownerCan("orders.view") || (status && !ORDER_STATUSES.includes(status))) return;
  state.ownerFilters = { ...cleanOrderFilters(), status: status || "" };
  state.orderFiltersExpanded = false;
  setOwnerView("orders");
}
function setupChecklist(d) {
  const s = d.setup;
  if (!s || (s.profile && s.prices && s.payments && s.approved && d.total_orders)) return "";
  const steps = [
    [s.profile, "Add your address and phone", "Customers see these on your order page.", "profile", "Add details"],
    [s.prices, "Set your prices", "Every quote is worked out from these.", "pricing", "Set prices"],
    [s.upi, "Add your UPI ID", "Get paid before customers arrive. Skip this if you only take cash.", "general", "Add UPI"],
    [s.approved, "Wait for our call", "We check every new shop before customers can send files.", "", ""],
    [d.total_orders > 0, "Put your QR on the counter", s.approved ? "Print the poster and place your first test order." : "Print the poster now. It works as soon as you are approved.", "poster", "Print poster"],
  ];
  const left = steps.filter(step => !step[0]).length;
  return `<section class="surface counter-panel setup-card" aria-labelledby="setup-title"><h2 id="setup-title">Get your shop ready</h2><p>${left} ${left === 1 ? "step" : "steps"} left.</p><ol>${steps.map(([done, title, detail, target, label]) => `<li class="${done ? "done" : ""}"><span class="setup-mark" aria-hidden="true">${done ? icon("check") : ""}</span><div><strong>${title}</strong>${done ? '<span class="sr-only">, done</span>' : `<small>${detail}</small>`}</div>${done || !target ? "" : `<button type="button" class="btn secondary small" data-setup="${target}">${label}</button>`}</li>`).join("")}</ol></section>`;
}
function renderCounterBrief(d, recent) {
  const focus = counterFocus(d);
  const a = focus.link ? `<a class="brief-action" href="/?shop=${encodeURIComponent(state.owner.shop.slug)}">${esc(focus.copy[2])} ${icon("arrow")}</a>`
    : `<button type="button" class="brief-action" ${focus.status ? `data-order-lane="${esc(focus.status)}"` : 'data-counter-view="queue"'}>${esc(focus.copy[2])} ${icon("arrow")}</button>`;
  const date = /^\d{4}-\d{2}-\d{2}$/.test(d.today || "") ? new Intl.DateTimeFormat("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" }).format(new Date(d.today + "T12:00:00+05:30")) + " · IST" : "Shop time · IST";
  const actionList = ORDER_LANES.map(lane => `<button class="work-lane" type="button" data-order-lane="${esc(lane.status)}"><span class="lane-icon ${lane.tone}" aria-hidden="true">${icon(lane.glyph)}</span><span class="lane-text"><strong>${esc(lane.title)}</strong><small>${esc(lane.description)}</small></span><span class="lane-count">${periodCount(laneCount(d, lane.status))}</span><span class="lane-arrow" aria-hidden="true">›</span></button>`).join("");
  const metrics = [
    ["New orders", periodCount(d.today_orders), "Received today · IST", "receipt"],
    ["Waiting", periodCount(d.pending_orders), "Pre-print stages · all dates", "clock"],
    ["In production", periodCount(d.printing_orders), "Printing or partly printed · all dates", "queue"],
    ownerCan("reports.view") ? ["Gross collected", periodMoney(d.today_revenue_paise), "Verified today · before refunds", "payments"] :
      ["Print complete", periodCount(d.completed_orders), "Completed tickets · all dates", "check"],
  ];
  const printerDetail = Number.isSafeInteger(d.print_agents_online) ? (d.print_agents_online === 0 ? "No recent agent heartbeat" : periodCount(d.print_agents_online) + " reporting online") : "Connection count unavailable";
  const recentSection = recent === null ? `<div class="inline-fetch-error" role="status"><strong>Tickets couldn’t load</strong><span>Other overview totals are still available.</span><button class="btn secondary small" type="button" data-retry-overview>Try again</button></div>`
    : recent.length ? counterTicketRows(recent, true) : emptyState("No tickets yet", "Customer tickets will appear here as orders arrive.");
  return `<div class="counter-board">${setupChecklist(d)}<section class="shift-brief" aria-labelledby="shift-title"><div class="brief-meta"><span>${icon("shop")} Counter brief</span><span>${esc(date)}</span></div><div class="brief-main"><div><h2 id="shift-title">${esc(focus.copy[0])}</h2><p>${esc(focus.copy[1])}</p></div>${a}</div></section>
    <dl class="counter-metrics" aria-label="Key shop measures">${metrics.map(m => counterMetric(...m)).join("")}</dl>${d.plan_usage ? planUsageStrip(d.plan_usage) : ""}
    <div class="counter-columns"><section class="surface counter-panel" aria-labelledby="lane-title"><div class="counter-panel-head"><div><span class="counter-kicker">Work by stage</span><h2 id="lane-title">Action inbox</h2><p>Open a stage to see its tickets across all dates.</p></div></div><div class="lane-stack">${actionList}</div></section>
    <section class="surface counter-panel" aria-labelledby="recent-title"><div class="counter-panel-head"><div><span class="counter-kicker">Ticket register</span><h2 id="recent-title">Recent orders</h2><p>Newest submissions first.</p></div><button type="button" class="counter-link" data-order-lane="">All orders ${icon("arrow")}</button></div>${recentSection}</section></div>
    <section aria-labelledby="floor-title" class="surface counter-panel counter-floor"><div class="counter-panel-head"><div><span class="counter-kicker">On the floor</span><h2 id="floor-title">Print production</h2></div><button type="button" class="counter-link" data-counter-view="queue">Print queue ${icon("arrow")}</button></div><dl class="floor-facts">
    <div><dt>Printed sides</dt><dd>${periodCount(d.printed?.printed_sides)}</dd><small>Confirmed jobs · all dates</small></div><div><dt>Physical sheets</dt><dd>${periodCount(d.printed?.physical_sheets)}</dd><small>Includes copies and duplex · all dates</small></div><div><dt>Printer connections</dt><dd class="printer-pulse">${esc(printerDetail)}</dd>${ownerCan("printing.approve") ? '<button class="counter-link" type="button" data-counter-view="agent">View Print Agents</button>' : '<small>Manual printing does not require an agent.</small>'}</div></dl></section>
    ${ownerCan("reports.view") ? `<details class="surface counter-panel finance-fold"><summary><span class="counter-kicker">Cashbook</span><strong>Collection breakdown</strong></summary><dl class="floor-facts"><div><dt>Net collected today</dt><dd>${periodMoney(d.today_net_collected_paise)}</dd><small>Verified receipts less processed refunds · IST</small></div><div><dt>Refunds today</dt><dd>${periodMoney(d.today_refunds_paise)}</dd><small>Processed refunds · IST</small></div><div><dt>Pending collection</dt><dd>${periodMoney(d.pending_amount_paise)}</dd><small>Open unpaid tickets · all dates</small></div></dl><button type="button" class="counter-link" data-counter-view="payments">Payments & reports ${icon("arrow")}</button></details>` : ""}
    <div class="counter-refresh"><span>Snapshot checked ${esc(new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }))} IST. Refresh for changes.</span><button type="button" class="counter-link" data-retry-overview>${icon("refresh")} Refresh overview</button></div>
    ${ownerCan("reports.view") && d.unknown_paid_time_paise ? ownerNotice("Older receipts totalling " + money(d.unknown_paid_time_paise) + " have no verified payment date and are excluded from today’s collections.") : ""}</div>`;
}
function bindTicketButtons() {
  document.querySelectorAll("[data-ticket-open]").forEach(b => b.addEventListener("click", () => {
    if (ownerCan("orders.view")) openOrder(b.dataset.ticketOpen);
  }));
}
async function loadOverview() {
  const ctx = viewContext("overview");
  const [dashboard, recent] = await Promise.allSettled([api("/api/admin/dashboard"), api("/api/admin/orders?limit=5&offset=0")]);
  if (!viewCurrent(ctx)) return;
  if (dashboard.status === "rejected") throw dashboard.reason;
  if (recent.status === "rejected" && [401, 403].includes(recent.reason?.status)) throw recent.reason;
  ownerContent(renderCounterBrief(dashboard.value.dashboard, recent.status === "fulfilled" ? recent.value.orders : null));
  bindTicketButtons();
  document.querySelectorAll("[data-order-lane]").forEach(b => b.addEventListener("click", () => openOrderLane(b.dataset.orderLane)));
  document.querySelectorAll("[data-counter-view]").forEach(b => b.addEventListener("click", () => setOwnerView(b.dataset.counterView)));
  document.querySelectorAll("[data-setup]").forEach(b => b.addEventListener("click", () => {
    if (b.dataset.setup === "poster") return void window.AccountPages.showPoster();
    state.settingsTab = b.dataset.setup; setOwnerView("settings");
  }));
  document.querySelectorAll("[data-retry-overview]").forEach(b => b.addEventListener("click", () => { b.disabled = true; b.textContent = "Refreshing…"; void loadOwnerView(); }));
}

function emptyState(title, message) {
  return `<div class="empty-state"><span class="empty-icon">${icon("file")}</span><h3>${esc(title)}</h3><p>${esc(message)}</p></div>`;
}

// Switch workspace sections without rebuilding the persistent navigation or
// losing unread badges, sidebar scroll, shop context, or keyboard targets.
function updateOwnerViewChrome() {
  const content = document.getElementById("owner-content");
  const heading = document.querySelector(".admin-heading h1");
  const description = document.querySelector(".admin-heading p");
  if (!content || !heading || !description) { renderOwnerShell(); return; }
  const [title, subtitle] = ownerViewCopy(state.ownerView);
  state.viewEpoch++;
  document.title = `${title} | Blue Quire`;
  heading.textContent = title;
  description.textContent = subtitle;
  document.querySelectorAll("[data-owner-view]").forEach(button => {
    const active = button.dataset.ownerView === state.ownerView;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const mobilePrimary = [...document.querySelectorAll(".admin-mobilebar [data-owner-view]")];
  document.querySelector("[data-more-tools]")?.classList.toggle("active", !mobilePrimary.some(button => button.dataset.ownerView === state.ownerView));
  if (state.qrUrl) { URL.revokeObjectURL(state.qrUrl); state.qrUrl = null; }
  delete content.dataset.motionKey;
  content.classList.remove("workspace-enter");
  content.setAttribute("aria-busy", "true");
  content.innerHTML = `<div class="workspace-loading" role="status"><span class="sr-only">Loading ${esc(title)}…</span>
    <div class="skeleton-card" aria-hidden="true"><span></span><span></span><span></span></div>
    <div class="skeleton-grid" aria-hidden="true"><div class="skeleton-card"><span></span><span></span><span></span></div><div class="skeleton-card"><span></span><span></span><span></span></div></div></div>`;
}
function setOwnerView(view) {
  if (!availableOwnerNav().some(([key]) => key === view)) { toast("Your account does not have access to this tool.", "error"); return; }
  if (view === "platform") { location.assign("/platform"); return; }
  clearTimeout(state.orderSearchTimer);
  state.ownerView = view;
  state.selectedOrder = null;
  updateOwnerViewChrome();
  revealHeading(document.querySelector(".admin-heading h1"));
  void loadOwnerView();
}

function activeOrderFilterCount(filters) { return ["search", "status", "payment_status", "from", "to"].filter(k => !!filters[k]).length; }
function orderFilterCaption(filters) {
  return [...(filters.search ? ["Search: " + filters.search] : []), ...(filters.status ? [orderStateLabel(filters.status)] : []),
    ...(filters.payment_status ? ["Payment: " + pretty(filters.payment_status)] : []), ...(filters.from ? ["From " + filters.from] : []), ...(filters.to ? ["To " + filters.to] : [])];
}
async function loadOrders() {
  const ctx = viewContext("orders");
  if (state.selectedOrder) return loadOrderDetail(state.selectedOrder);
  const filters = { ...state.ownerFilters };
  const params = new URLSearchParams({ limit: "25", offset: String(filters.offset || 0) });
  for (const key of ["search", "status", "payment_status", "from", "to"]) if (filters[key]) params.set(key, filters[key]);
  const result = await api(`/api/admin/orders?${params}`);
  if (!viewCurrent(ctx) || state.selectedOrder || JSON.stringify(filters) !== JSON.stringify(state.ownerFilters)) return;
  const captions = orderFilterCaption(filters), active = activeOrderFilterCount(filters);
  const quick = [["", "All"], ["payment_verification", "Price review"], ["awaiting_payment", "Awaiting payment"], ["confirmed", "Confirmed"], ["failed", "Failed"]];
  const nextOffset = result.offset + result.orders.length;
  const page = result.total ? `${periodCount(result.offset + (result.orders.length ? 1 : 0))}–${periodCount(nextOffset)} of ${periodCount(result.total)}` : "No tickets";
  ownerContent(`<section class="surface counter-panel register"><div class="counter-panel-head"><div><span class="counter-kicker">Ticket register</span><h2>Find an order</h2><p>Search by ticket, customer, phone or filename.</p></div></div>
    <form class="register-filters" data-order-filters><div class="register-search"><label class="register-searchbox">${icon("file")}<span class="sr-only">Search orders</span><input data-filter="search" name="search" type="search" maxlength="120" value="${esc(filters.search)}" placeholder="Ticket, customer, phone or file"></label><button class="btn secondary" type="submit">Search</button></div>
    <details class="register-detail" ${state.orderFiltersExpanded ? "open" : ""} data-filter-details><summary>Filters <span class="micro">Status, payment & dates</span></summary><div class="register-grid">
    <label class="field"><span>Order stage</span><select data-filter="status" name="status"><option value="">All stages</option>${ORDER_STATUSES.map(status => `<option value="${status}" ${filters.status === status ? "selected" : ""}>${esc(orderStateLabel(status))}</option>`).join("")}</select></label>
    <label class="field"><span>Payment</span><select data-filter="payment_status" name="payment_status"><option value="">Any payment</option>${["pending", "paid", "failed", "refunded"].map(status => `<option value="${status}" ${filters.payment_status === status ? "selected" : ""}>${esc(pretty(status))}</option>`).join("")}</select></label>
    <label class="field"><span>From date · IST</span><input name="from" type="date" data-filter="from" value="${esc(filters.from)}"></label><label class="field"><span>To date · IST</span><input name="to" data-filter="to" type="date" value="${esc(filters.to)}"></label><button type="submit" class="btn accent">Apply filters</button></div></details></form>
    <div class="stage-shortcuts" role="group" aria-label="Order stage shortcuts">${quick.map(([id,label]) => `<button type="button" data-quick-stage="${id}" aria-pressed="${id === filters.status}">${esc(label)}</button>`).join("")}</div>
    <div class="register-results" ${active ? 'data-filtered="true"' : ""}><div><strong tabindex="-1" data-register-result>${periodCount(result.total)} ${result.total === 1 ? "ticket" : "tickets"}</strong><span>Newest first${active ? " · " + esc(captions.join(" · ")) : ""}</span></div>${active ? '<button type="button" class="counter-link" data-clear-filters>Clear all filters</button>' : ""}</div>
    ${result.orders.length ? counterTicketRows(result.orders) : emptyState(active ? "No matching tickets" : "No orders yet", active ? "Try a different search or clear your filters." : "Customer print orders will appear here.")}
    ${result.total > 25 || result.offset ? `<div class="pagination"><span>Showing ${esc(page)}</span><div class="detail-actions"><button class="btn secondary small" type="button" data-page="prev" ${result.offset <= 0 ? "disabled" : ""}>Previous</button><button class="btn secondary small" type="button" data-page="next" ${nextOffset >= result.total ? "disabled" : ""}>Next</button></div></div>` : ""}</section>`);
  bindTicketButtons();
  const form = document.querySelector("[data-order-filters]");
  const details = document.querySelector("[data-filter-details]");
  details.addEventListener("toggle", () => { state.orderFiltersExpanded = details.open; });
  const refresh = async (button, focusResults = true) => {
    if (button) button.disabled = true;
    const currentEpoch = state.viewEpoch, expectedFilters = JSON.stringify(state.ownerFilters);
    await loadOwnerView();
    if (state.viewEpoch === currentEpoch && state.ownerView === "orders" && !state.selectedOrder && JSON.stringify(state.ownerFilters) === expectedFilters && focusResults) document.querySelector("[data-register-result]")?.focus({ preventScroll: true });
  };
  const applyForm = (button, preferredStatus) => {
    const fields = new FormData(form);
    const from = fields.get("from") || "", to = fields.get("to") || "";
    if (from && to && from > to) {
      details.open = true; form.elements.to.setCustomValidity("Choose an end date on or after the start date."); form.elements.to.reportValidity(); return;
    }
    state.ownerFilters = { search: String(fields.get("search") || "").trim(), status: preferredStatus ?? fields.get("status") ?? "",
      payment_status: fields.get("payment_status") || "", from, to, offset: 0 };
    void refresh(button);
  };
  ["from", "to"].forEach(k => form.elements[k].addEventListener("input", () => form.elements.to.setCustomValidity("")));
  form.addEventListener("submit", event => { event.preventDefault(); applyForm(event.submitter); });
  document.querySelectorAll("[data-quick-stage]").forEach(b => b.addEventListener("click", () => applyForm(b, b.dataset.quickStage)));
  document.querySelector("[data-clear-filters]")?.addEventListener("click", e => { state.ownerFilters = cleanOrderFilters(); void refresh(e.currentTarget); });
  document.querySelectorAll("[data-page]").forEach(b => b.addEventListener("click", () => { state.ownerFilters.offset = Math.max(0, result.offset + (b.dataset.page === "next" ? 25 : -25)); void refresh(b); }));
}

function openOrder(orderId) {
  clearTimeout(state.orderSearchTimer);
  if (state.ownerView !== "orders") { state.ownerView = "orders"; updateOwnerViewChrome(); }
  state.selectedOrder = orderId;
  void loadOwnerView();
}
const receivedBy = payment => payment.provider === "razorpay" ? "Razorpay" : payment.method === "upi" ? "UPI" : payment.method === "cash" ? "Cash" : "To be received";
function priceReceipt(snapshot) {
  if (!snapshot || !Array.isArray(snapshot.items)) return '<p class="micro">No itemised price record is available for this ticket.</p>';
  const line = (label, value) => `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`;
  const lines = snapshot.items.map(item => line(item.name || "Document", item.needs_review ? "Price in review" : periodMoney(item.total_paise)) +
    (item.add_on_lines || []).map(extra => line(`Included: ${pretty(extra.service)} · ${extra.copies} cop${extra.copies === 1 ? "y" : "ies"}`, periodMoney(extra.total_paise))).join("")).join("");
  return `<dl class="price-receipt">${lines}${snapshot.minimum_adjustment_paise ? line("Minimum charge adjustment",periodMoney(snapshot.minimum_adjustment_paise)) : ""}${snapshot.discount_paise ? line("Discount","−"+periodMoney(snapshot.discount_paise)) : ""}${snapshot.service_fee_paise ? line("Service fee",periodMoney(snapshot.service_fee_paise)) : ""}${snapshot.tax_paise ? line("Tax",periodMoney(snapshot.tax_paise)) : ""}${snapshot.needs_review ? line("Final total","Awaiting review") : line("Ticket total",periodMoney(snapshot.total_paise))}</dl>
    <details class="price-details"><summary>Technical price record</summary><pre class="code-box">${esc(JSON.stringify(snapshot, null, 2))}</pre></details>`;
}
function permittedTicketStages(order) {
  // Server remains authoritative. Avoid offering impossible paths or letting
  // the status menu bypass the separate refund-aware cancellation prompt.
  const transitions = { confirmed:["queued","failed"], queued:["preparing_documents","ready_for_printing","printing","failed"], preparing_documents:["ready_for_printing","failed"],
    ready_for_printing:["printing","failed"], printing:["partially_completed","ready_for_collection","completed","failed"], partially_completed:["ready_for_collection","completed","failed"],
    ready_for_collection:["completed"], failed:["queued"] };
  const allDone = order.documents.length > 0 && order.documents.every(d => order.print_jobs.some(j => j.document_id === d.id && j.status === "completed"))
    && !order.print_jobs.some(j => !["completed","failed","cancelled"].includes(j.status));
  return (transitions[order.status] || []).filter(s => (order.payment_status === "paid" || s === "failed") && (!["completed","ready_for_collection"].includes(s) || allDone));
}

async function loadOrderDetail(orderId) {
  const ctx = viewContext("detail");
  const result = await api(`/api/admin/orders/${encodeURIComponent(orderId)}`);
  if (!viewCurrent(ctx) || state.selectedOrder !== orderId) return;
  const order = result.order;
  const docs = order.documents.map((doc) => {
    const settings = doc.settings || {};
    const opts = `${esc(pretty(settings.color))}, ${esc(pretty(settings.sides))}, ${esc(settings.paper_size)}, ${esc(settings.copies)} ${settings.copies === 1 ? "copy" : "copies"}, ${esc(settings.page_selection || "all pages")}, ${perSheetLabel(settings)}`;
    return `<div class="doc-row"><span class="file-type">${esc(doc.mime_type.split("/").pop().toUpperCase())}</span><div class="doc-row-main"><strong title="${esc(doc.original_name)}">${esc(doc.original_name)}</strong><small>${doc.page_count ?? "?"} pages, ${sizeLabel(doc.size_bytes)}, ${opts}</small><small class="${bindingRequired(settings) ? "binding-required" : "finishing-summary"}">${esc(finishingLabel(settings))}</small></div>
      ${doc.file_available === false ? '<small class="micro">File expired under shop retention.</small>' : `<button class="btn secondary small" data-doc-preview="${esc(doc.id)}">Preview</button><button class="btn secondary small" data-doc-download="${esc(doc.id)}">${settings.pages_per_sheet ? "Print PDF" : "Download"}</button><button class="btn subtle small" data-doc-original="${esc(doc.id)}">Original</button>`}</div>`;
  }).join("");
  const payable = Object.values(order.available_payment_methods || {}).some(Boolean);
  const pageReview = order.status === "payment_verification" ? `<section class="surface detail-section"><h2>Verify pages and confirm the price</h2><p class="micro">Enter the page count you checked. The server will recalculate the order total and notify the customer before payment.</p>
    <form class="settings-form" data-page-review>${order.documents.filter((doc) => doc.needs_review).map((doc) => `<label class="field"><span>${esc(doc.original_name)}, verify page count</span><input data-review-pages="${esc(doc.id)}" type="number" min="1" max="${state.settings?.general?.max_pages || 5000}" required></label>`).join("")}
    <label class="field"><span>Customer payment method</span><select name="payment_method" required>${order.available_payment_methods?.counter ? `<option value="counter">Pay at the counter</option>` : ""}${order.available_payment_methods?.upi ? `<option value="upi">Pay by UPI</option>` : ""}${order.available_payment_methods?.razorpay ? `<option value="razorpay">Pay online using Razorpay</option>` : ""}</select></label>
    <button class="btn" type="submit" ${payable ? "" : "disabled"}>Confirm count and final price</button></form>
    ${payable ? "" : ownerNotice("Turn on counter or UPI payment in Customer orders settings before confirming a price.", "error")}</section>` : "";
  const needsBinding = job => bindingRequired(order.documents.find(doc => doc.id === job.document_id)?.settings);
  const jobs = order.print_jobs.length ? order.print_jobs.map((job) => `<div class="job-row"><span class="file-type">${job.method === "manual" ? "MAN" : "AUTO"}</span><div class="job-row-main"><strong>${esc(job.original_name)}</strong><small>${esc(job.method)}, ${esc(job.error_message || job.status)}, attempt ${job.attempts + 1}</small>${needsBinding(job) ? '<small class="binding-required">Binding required before completion</small>' : ""}</div>${statusBadge(job.status)}
    ${job.status === "queued" && job.method === "manual" ? `<button class="btn secondary small" data-manual-start="${job.id}">Mark printing</button>` : ""}
    ${["printing", "queued"].includes(job.status) && job.method === "manual" ? `<button class="btn secondary small" data-manual-done="${job.id}" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Mark printed"}</button>` : ""}
    ${job.status === "failed" ? `<button class="btn secondary small" data-retry-method="${job.method}" data-retry-job="${job.id}">Retry ${job.method}</button>` : ""}
    ${job.method === "automatic" && job.status === "submitting" ? `<button class="btn secondary small" data-resolve-job="${job.id}" data-resolve-result="printed" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Confirm printed"}</button><button class="btn secondary small" data-resolve-job="${job.id}" data-resolve-result="not_printed">Confirm not printed</button>` : ""}
    ${job.method === "automatic" && ["submitted", "spooler_reported"].includes(job.status) ? `<button class="btn secondary small" data-confirm-job="${job.id}" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Confirm physical print"}</button>` : ""}</div>`).join("") : emptyState("No print jobs", "Create manual jobs now or approve this order for the paired Print Agent.");
  const statuses = permittedTicketStages(order).map(status => `<option value="${status}">${esc(orderStateLabel(status))}</option>`).join("");
  const printable = order.payment_status === "paid" && order.status !== "cancelled" && order.documents.length > 0 && !order.documents.some(d => d.file_available === false) && !order.print_jobs.some(j => !["completed","failed","cancelled"].includes(j.status));
  const jobsStarted = order.print_jobs.some((job) => ["claimed", "downloading", "submitting", "submitted", "spooler_reported", "printing", "completed"].includes(job.status));
  const canCancel = ["payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents", "ready_for_printing", "failed"].includes(order.status) && !jobsStarted;
  const claim = order.status === "awaiting_payment" && order.payments.find(payment => payment.claimed_at && payment.status === "pending");
  const chat = window.AccountPages.whatsappUrl(order.customer_phone, `${state.owner.shop.name}: ${{ completed: "your prints are ready to collect.", ready_for_collection: "your prints are ready to collect.", awaiting_payment: `your order total is ${money(order.total_paise)}. Please pay so we can start printing.`, cancelled: "your print order was cancelled." }[order.status] || "we have a question about your print order."} Ticket ${order.ticket}.`);
  ownerContent(`<div class="detail-actions"><button class="btn subtle small" data-back-orders>Back to results</button><button class="btn secondary small" data-refresh-order>Refresh ticket</button></div>
    <div class="order-detail"><div><section class="surface detail-section"><div class="admin-panel-head"><div><h2>${esc(order.ticket)}</h2></div>${statusBadge(order.status)}</div>
      <dl class="detail-kv"><dt>Customer</dt><dd>${esc(order.customer_name || "Walk-in customer")}</dd><dt>Phone</dt><dd>${esc(order.customer_phone || "Not provided")}</dd><dt>Created</dt><dd>${esc(dateTime(order.created_at))}</dd><dt>Payment</dt><dd>${statusBadge(order.payment_status)}, ${esc(order.payment_method === "upi" ? "UPI" : pretty(order.payment_method))}</dd><dt>Order total</dt><dd>${order.status === "payment_verification" ? "Awaiting page review" : periodMoney(order.total_paise)}</dd>${order.plan_usage ? `<dt>Counts in your plan as</dt><dd>1 order, ${countOf(order.plan_usage.pages, "page")}</dd>` : ""}</dl>
      ${claim ? `<div class="notice" role="status"><span><strong>The customer says they paid ${money(claim.amount_paise)} by UPI${claim.customer_reference ? `, transaction ${esc(claim.customer_reference)}` : ""}.</strong> Check that it arrived in your UPI app before you confirm.</span></div>` : ""}
      <div class="detail-actions">${["counter", "upi"].includes(order.payment_method) && order.status === "awaiting_payment" && order.payment_status === "pending" ? (order.payment_method === "upi" ? ["upi", "cash"] : ["cash", "upi"]).map((method, index) => `<button class="btn ${index ? "secondary" : "accent"}" data-counter-paid="${method}">${method === "upi" ? "UPI received" : "Cash received"}</button>`).join("") : ""}
        ${chat ? `<a class="btn secondary" href="${esc(chat)}" target="_blank" rel="noopener">Message on WhatsApp</a>` : ""}
        ${printable && order.documents.some(d => !order.print_jobs.some(j => j.document_id === d.id && j.status === "completed")) ? `<button class="btn" data-create-print="manual" data-confirm-reprint="false" data-confirm-retry="${order.print_jobs.some(job => job.status === "failed")}">Create manual print jobs</button>${order.automatic_printing_enabled === true ? `<button class="btn secondary" data-create-print="automatic" data-confirm-reprint="false" data-confirm-retry="${order.print_jobs.some(job => job.status === "failed")}">Approve automatic jobs</button>` : ""}` : ""}
        ${printable && order.print_jobs.some(job => job.status === "completed") ? `<button class="btn secondary small" data-create-print="manual" data-confirm-reprint="true">Request intentional reprint</button>` : ""}
        ${canCancel ? `<button class="btn danger small" data-cancel-order>Cancel order</button>` : ""}</div>
      <div class="detail-section"><h2>Uploaded documents</h2>${docs || emptyState("Documents unavailable", "No documents are attached to this order.")}</div>
      </section>${pageReview}<section class="surface detail-section"><h2>Print jobs</h2>${jobs}</section>
      <section class="surface detail-section"><h2>Order progress</h2>${statuses && ownerCan("orders.manage") ? `<form class="action-row" data-order-status><label class="field"><span class="sr-only">Status</span><select name="status" required><option value="">Choose next stage</option>${statuses}</select></label><button class="btn secondary" type="submit">Update status</button></form>` : '<p class="micro">No manual stage change is available for this ticket and account.</p>'}</section></div>
      <aside><section class="surface detail-section"><h2>Payment history</h2>${order.payments.length ? order.payments.map((payment) => `<div class="job-row"><div class="job-row-main"><strong>${esc(receivedBy(payment))}, ${money(payment.amount_paise)}</strong><small>${esc(payment.provider_payment_id || payment.provider_order_id || payment.customer_reference || "Confirmed by staff")}, ${esc(dateTime(payment.created_at))}</small></div>${statusBadge(payment.status)}</div>`).join("") : `<p class="micro">No payment event is recorded yet.</p>`}
      ${order.payment_status === "paid" ? `<button class="btn secondary small" data-refund-order>Issue or record refund</button>` : ""}</section>
      <section class="surface detail-section"><h2>Ticket price breakdown</h2>${priceReceipt(order.pricing_snapshot)}</section></aside></div>`);
  document.querySelector("[data-back-orders]")?.addEventListener("click", () => { state.selectedOrder = null; void loadOwnerView(); });
  document.querySelector("[data-refresh-order]")?.addEventListener("click", () => void loadOwnerView());
  document.querySelectorAll("[data-counter-paid]").forEach(button => button.addEventListener("click", () => {
    if (button.dataset.counterPaid === "upi" && !confirm(`Is ${money(order.total_paise)} in your UPI account? Only confirm after you have seen it in your own UPI app.`)) return;
    void mutateOrder(`/api/admin/orders/${orderId}/counter-payment`, "POST", { method: button.dataset.counterPaid }, "Payment recorded.");
  }));
  document.querySelectorAll("[data-doc-preview]").forEach((button) => button.addEventListener("click", () => void openAdminDocument(orderId, button.dataset.docPreview, true)));
  document.querySelectorAll("[data-doc-original]").forEach(button => button.addEventListener("click", () => void openAdminDocument(orderId, button.dataset.docOriginal, false, true)));
  document.querySelectorAll("[data-doc-download]").forEach((button) => button.addEventListener("click", () => void openAdminDocument(orderId, button.dataset.docDownload, false)));
  document.querySelectorAll("[data-create-print]").forEach((button) => button.addEventListener("click", () => void createPrintJobs(orderId, button.dataset.createPrint, button.dataset.confirmReprint === "true", button.dataset.confirmRetry === "true")));
  document.querySelectorAll("[data-manual-start]").forEach((button) => button.addEventListener("click", () => void mutateOrder(`/api/admin/print-jobs/${button.dataset.manualStart}/state`, "POST", { status: "printing" }, "Print marked as started.")));
  document.querySelectorAll("[data-manual-done]").forEach((button) => button.addEventListener("click", () => {
    const required = button.dataset.bindingRequired === "true";
    if (confirm(bindingConfirmation(required))) void mutateOrder(`/api/admin/print-jobs/${button.dataset.manualDone}/confirm`, "POST", {binding_confirmed: required}, required ? "Print and binding confirmed." : "Physical print confirmed.");
  }));
  document.querySelectorAll("[data-confirm-job]").forEach((button) => button.addEventListener("click", () => {
    const required = button.dataset.bindingRequired === "true";
    if (confirm(bindingConfirmation(required))) void mutateOrder(`/api/admin/print-jobs/${button.dataset.confirmJob}/confirm`, "POST", {binding_confirmed: required}, required ? "Print and binding confirmed." : "Physical print confirmed.");
  }));
  document.querySelectorAll("[data-resolve-job]").forEach((button) => button.addEventListener("click", () => void resolvePrintJob(button.dataset.resolveJob, button.dataset.resolveResult, button.dataset.bindingRequired === "true")));
  document.querySelectorAll("[data-retry-method]").forEach((button) => button.addEventListener("click", () => {
    if (confirm(`Create a new ${button.dataset.retryMethod} attempt? Check first that the earlier attempt did not print.`)) {
      void createPrintJobs(orderId, button.dataset.retryMethod, false, true);
    }
  }));
  document.querySelector("[data-cancel-order]")?.addEventListener("click", () => {
    const text = order.payment_status === "paid"
      ? "Cancel this order? Its payment will remain collected; record a refund separately. Queued, unstarted jobs will be stopped."
      : "Cancel this order? The ticket will remain available for the customer.";
    if (confirm(text)) {
      void mutateOrder(`/api/admin/orders/${orderId}`, "PATCH", { status: "cancelled" }, "Order cancelled.");
    }
  });
  document.querySelector("[data-order-status]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void mutateOrder(`/api/admin/orders/${orderId}`, "PATCH", { status: new FormData(event.currentTarget).get("status") }, "Order status updated.");
  });
  document.querySelector("[data-refund-order]")?.addEventListener("click", () => void startRefund(order));
  document.querySelector("[data-page-review]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget, values = Object.fromEntries([...form.querySelectorAll("[data-review-pages]")].map((input) => [input.dataset.reviewPages, Number(input.value)]));
    const paymentMethod = new FormData(form).get("payment_method");
    try {
      await api(`/api/admin/orders/${orderId}/review`, { method: "POST", body: { page_counts: values, payment_method: paymentMethod } });
      toast("Page count and final price confirmed. The customer has been notified.", "success");
      await loadOrderDetail(orderId);
    } catch (error) { toast(error.message, "error"); }
  });
}

async function mutateOrder(path, method, body, message) {
  if (state.adminMutation) return;
  const ctx = viewContext("mutation"), orderId = state.selectedOrder;
  state.adminMutation = true;
  try {
    await api(path, { method, body }); toast(message, "success");
    if (viewCurrent(ctx) && state.selectedOrder === orderId) await loadOwnerView();
  } catch (error) { toast(error.message, "error"); }
  finally { state.adminMutation = false; }
}

async function createPrintJobs(orderId, method, reprintConfirmed = false, retryConfirmed = false) {
  if (state.adminMutation) return;
  const ctx = viewContext("create-jobs");
  const text = `${reprintConfirmed ? "Only proceed if an intentional additional copy is required. " : retryConfirmed ? "Confirm all previous attempts are accounted for and incomplete documents have not already printed. Completed documents will be skipped. " : "Already completed documents will be skipped. "}${method === "automatic"
    ? "Approve the Print Agent to send these paid documents to the selected printer. Review any color or large-job warning and confirm the correct printer and print settings."
    : "Create manual print jobs. You will still need to open each document and confirm when it physically prints."}`;
  if (!confirm(text)) return;
  state.adminMutation = true;
  try {
    const result = await api(`/api/admin/orders/${orderId}/print-jobs`, { method: "POST", body: { method, confirm_risk: method === "automatic", confirm_reprint: reprintConfirmed, confirm_retry: retryConfirmed } });
    toast(`${result.jobs.length} print job${result.jobs.length === 1 ? "" : "s"} queued.`, "success");
    if (viewCurrent(ctx)) await loadOwnerView();
  } catch (error) { toast(error.message, "error"); }
  finally { state.adminMutation = false; }
}

async function resolvePrintJob(jobId, result, required = false) {
  const message = result === "printed"
    ? bindingConfirmation(required)
    : "Confirm that the spooler has no matching job. This will allow a safe retry.";
  if (!confirm(message)) return;
  try { await api(`/api/admin/print-jobs/${jobId}/resolve`, { method: "POST", body: { result, binding_confirmed: result === "printed" && required } }); await loadOrderDetail(state.selectedOrder); }
  catch (error) { toast(error.message, "error"); }
}

async function openAdminDocument(orderId, documentId, preview, original = false) {
  const ctx = viewContext("preview");
  try {
    const blob = await fetchFile(`/api/admin/orders/${encodeURIComponent(orderId)}/documents/${encodeURIComponent(documentId)}/${original ? "original" : "print"}`, {
      credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store",
    }, "Document could not be opened.");
    if (!viewCurrent(ctx) || state.selectedOrder !== orderId) return;
    const url = URL.createObjectURL(blob);
    if (!preview) {
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = "print-document" + (blob.type === "application/pdf" ? ".pdf" : blob.type === "image/png" ? ".png" : blob.type === "image/jpeg" ? ".jpg" : ""); anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      return;
    }
    showModal("Document preview", `<p class="micro">For a prepared print PDF, set Pages per sheet to 1 in your print dialog. Match the order’s copies, paper and single/double-sided options; for landscape duplex use short-edge binding.</p><iframe class="document-preview" title="Private document preview" src="${url}"></iframe><div class="detail-actions"><button class="btn secondary" data-modal-print>Open print dialog</button><button class="btn" data-modal-close>Done</button></div>`, () => URL.revokeObjectURL(url));
    document.querySelector("[data-modal-print]")?.addEventListener("click", () => {
      const frame = document.querySelector(".document-preview");
      try { frame.contentWindow.focus(); frame.contentWindow.print(); } catch { toast("Use the browser preview's print command.", "error"); }
    });

  } catch (error) { toast(error.message, "error"); }
}

const queueGroups = [
  ["work", "Worklist"], ["check", "Needs a check"], ["history", "History"], ["all", "All jobs"],
];
function jobInGroup(job, group) {
  if (group === "history") return ["completed", "cancelled"].includes(job.status);
  if (group === "check") return ["failed", "paused", "submitting", "submitted", "spooler_reported"].includes(job.status);
  return group === "all" || !["completed", "cancelled"].includes(job.status);
}
async function loadQueue() {
  const ctx = viewContext("queue");
  const result = await api("/api/admin/print-jobs");
  if (!viewCurrent(ctx)) return;
  renderJobWorklist(result.jobs || []);
}
function renderJobWorklist(inventory) {
  const selected = state.queueFilter;
  const jobs = inventory.filter(job => jobInGroup(job, selected));
  const body = jobs.length ? jobs.map(job => `<tr><td data-cell="Ticket"><button class="table-link" data-open-order="${esc(job.order_id)}">${esc(job.ticket)}</button><div class="table-secondary">${esc(dateTime(job.created_at))} IST</div></td>
    <td data-cell="Document"><span class="table-primary">${esc(job.original_name)}</span><div class="table-secondary">${esc(job.page_count ?? "?")} source pages · ${esc(pretty(job.settings.color))} · ${esc(pretty(job.settings.sides))} · ${esc(job.settings.paper_size)} · ${esc(job.settings.copies)} copies</div><div class="${bindingRequired(job.settings) ? "binding-required" : "table-secondary"}">${esc(finishingLabel(job.settings))}</div></td>
    <td data-cell="Payment">${statusBadge(job.payment_status)}</td><td data-cell="Job state">${statusBadge(job.status)}<div class="table-secondary">${esc(job.method)}${job.status === "queued" ? ` · Priority ${esc(job.priority ?? 0)}` : ""}</div></td>
    <td data-cell="Actions"><div class="detail-actions">${job.status === "queued" ? `<button class="btn secondary small" data-queue-action="pause" data-job="${job.id}">Pause</button>` : ""}${job.status === "paused" ? `<button class="btn secondary small" data-queue-action="resume" data-job="${job.id}">Resume</button>` : ""}
      ${["queued", "paused"].includes(job.status) ? `<button class="btn subtle small" data-priority="-1" data-job="${job.id}" aria-label="Lower priority">↓</button><button class="btn subtle small" data-priority="1" data-job="${job.id}" aria-label="Raise priority">↑</button><button class="btn danger small" data-queue-action="cancel" data-job="${job.id}">Cancel job</button>` : ""}
      ${job.method === "automatic" && job.status === "failed" ? `<button class="btn secondary small" data-fallback="${job.order_id}">Move to manual</button>` : ""}
      ${job.method === "manual" && job.status === "queued" ? `<button class="btn secondary small" data-manual-start="${job.id}">Start manual</button>` : ""}
      ${job.method === "manual" && ["queued", "printing"].includes(job.status) ? `<button class="btn secondary small" data-manual-done="${job.id}" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Confirm printed &amp; bound" : "Confirm printed"}</button>` : ""}
      ${job.method === "automatic" && job.status === "submitting" ? `<button class="btn secondary small" data-resolve-queue="${job.id}" data-result="printed" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Printed &amp; bound" : "Printed"}</button><button class="btn secondary small" data-resolve-queue="${job.id}" data-result="not_printed">Not printed</button>` : ""}
    </div></td></tr>`).join("") : "";
  const tabs = queueGroups.map(([id, label]) => `<button type="button" data-job-group="${id}" aria-pressed="${selected === id}">${esc(label)} <span>${periodCount(inventory.filter(j => jobInGroup(j, id)).length)}</span></button>`).join("");
  ownerContent(`<section class="surface counter-panel job-worklist"><div class="counter-panel-head"><div><span class="counter-kicker">Print floor</span><h2>Job worklist</h2><p>Separate work in progress from finished jobs.</p></div><button class="counter-link" type="button" data-refresh-queue>${icon("refresh")} Refresh</button></div>
    <div class="stage-shortcuts" role="group" aria-label="Filter print jobs">${tabs}</div><p class="micro worklist-caption">${selected === "check" ? "Failed, paused, submitting or submitted jobs. Check the local printer before resolving an uncertain submission." : selected === "history" ? "Finished and cancelled print jobs. Print completion does not confirm customer pickup." : "Queued jobs are listed first. Higher priority runs first among queued jobs."}</p>
    ${jobs.length ? `<div class="table-wrap"><table class="job-table"><thead><tr><th>Ticket</th><th>Document / settings</th><th>Payment</th><th>Job state</th><th>Actions</th></tr></thead><tbody>${body}</tbody></table></div>` : emptyState(inventory.length ? "No jobs in this view" : "No print jobs yet", inventory.length ? "Choose another view to see other print jobs." : "Once a paid ticket is approved for printing, its document jobs appear here.")}</section>`);
  document.querySelectorAll("[data-job-group]").forEach(b => b.addEventListener("click", () => {
    state.queueFilter = b.dataset.jobGroup; renderJobWorklist(inventory);
    document.querySelector('[data-job-group][aria-pressed="true"]')?.focus({ preventScroll: true });
  }));
  document.querySelector("[data-refresh-queue]")?.addEventListener("click", e => { e.currentTarget.disabled = true; void loadOwnerView(); });
  document.querySelectorAll("[data-open-order]").forEach((button) => button.addEventListener("click", () => { state.ownerView = "orders"; state.selectedOrder = button.dataset.openOrder; updateOwnerViewChrome(); void loadOwnerView(); }));
  document.querySelectorAll("[data-queue-action]").forEach((button) => button.addEventListener("click", () => void queueMutation(button.dataset.job, { action: button.dataset.queueAction })));
  document.querySelectorAll("[data-priority]").forEach((button) => button.addEventListener("click", () => {
    const job = jobs.find((item) => item.id === button.dataset.job);
    void queueMutation(button.dataset.job, { action: "priority", priority: Math.max(-100, Math.min(100, (job?.priority || 0) + Number(button.dataset.priority))) });
  }));
  document.querySelectorAll("[data-fallback]").forEach((button) => button.addEventListener("click", () => {
    if (confirm("Create manual print jobs for this paid order? Check that the automatic spooler did not print it before trying again.")) void createPrintJobs(button.dataset.fallback, "manual", false, true);
  }));
  document.querySelectorAll("[data-manual-start]").forEach((button) => button.addEventListener("click", () => void queueState(button.dataset.manualStart, { status: "printing" })));
  document.querySelectorAll("[data-manual-done]").forEach((button) => button.addEventListener("click", () => {
    const required = button.dataset.bindingRequired === "true";
    if (confirm(bindingConfirmation(required))) void api(`/api/admin/print-jobs/${button.dataset.manualDone}/confirm`, { method: "POST", body: {binding_confirmed: required} }).then(() => loadQueue()).catch((error) => toast(error.message, "error"));
  }));
  document.querySelectorAll("[data-resolve-queue]").forEach((button) => button.addEventListener("click", () => {
    const required = button.dataset.bindingRequired === "true";
    if (confirm(button.dataset.result === "printed" ? bindingConfirmation(required) : "Confirm the spooler has no matching job?")) {
      void api(`/api/admin/print-jobs/${button.dataset.resolveQueue}/resolve`, { method: "POST", body: { result: button.dataset.result, binding_confirmed: button.dataset.result === "printed" && required } }).then(() => loadQueue()).catch((error) => toast(error.message, "error"));
    }
  }));
}

async function queueMutation(jobId, body) {
  try { await api(`/api/admin/print-jobs/${jobId}/queue`, { method: "POST", body }); await loadQueue(); }
  catch (error) { toast(error.message, "error"); }
}

async function queueState(jobId, body) {
  try { await api(`/api/admin/print-jobs/${jobId}/state`, { method: "POST", body }); await loadQueue(); }
  catch (error) { toast(error.message, "error"); }
}

const planPrice = paise => paise % 100 ? money(paise) : `₹${periodCount(paise / 100)}`;
const planDate = (iso, year = true) => iso ? new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", ...(year ? { year: "numeric" } : {}), timeZone: "Asia/Kolkata" }).format(new Date(iso.length === 10 ? iso + "T12:00:00+05:30" : iso)) : "—";
const countOf = (n, word) => `${periodCount(n)} ${word}${n === 1 ? "" : "s"}`;
function usageMeter(u, kind) {
  const percent = u[`${kind}_percent`], used = u[`${kind}s`], limit = u[`${kind}_limit`], near = percent >= Math.max(u.order_percent, u.page_percent);
  return `<div class="usage-meter"><p><strong>${periodCount(used)}</strong> of ${countOf(limit, kind)}</p><svg class="usage-bar ${near ? esc(u.level) : ""}" aria-hidden="true"><rect width="100%" height="8" rx="4"/><rect class="usage-fill" width="${Math.min(100, percent)}%" height="8" rx="4"/></svg></div>`;
}
function usageMessage(u) {
  if (u.level === "paused") return ["error", "New customer orders are paused. Orders already placed are not affected. Upgrade or add extra orders to open again."];
  if (u.level === "full") return ["warning", `You have reached your ${u.page_percent > u.order_percent ? "page" : "order"} limit. New orders will pause soon.`];
  if (u.status === "due") return ["warning", `Your ${u.plan_name} plan has ended. Pay by ${planDate(u.ends_at)} to keep it; after that you move to the Free plan.`];
  if (u.level === "warning") return ["warning", `You have used ${Math.max(u.order_percent, u.page_percent)}% of your ${u.page_percent > u.order_percent ? "pages" : "orders"} for this month.`];
  return null;
}
function planUsageStrip(u) {
  const message = usageMessage(u);
  return `<section class="surface usage-strip ${message ? "attention" : ""}" aria-label="Plan and usage"><div><strong>${esc(u.status === "trial" ? "Free month" : `${u.plan_name} plan`)}</strong><p>${esc(message ? message[1] : `Resets on ${planDate(u.resets_at, false)}.`)}</p></div>${usageMeter(u, "order")}${usageMeter(u, "page")}<button type="button" class="${message ? "btn accent small" : "counter-link"}" data-counter-view="billing">${message ? "See plans" : "Plan & usage"}</button></section>`;
}
async function loadBilling() {
  const ctx = viewContext("billing"), b = await api("/api/admin/billing");
  if (!viewCurrent(ctx)) return;
  const u = b.usage, r = b.rules, message = usageMessage(u);
  const current = u.status === "trial" ? null : u.plan_id, name = id => b.plans.find(plan => plan.id === id)?.name;
  const next = u.next_plan_id ? `${name(u.next_plan_id)} is paid and starts on ${planDate(u.next_starts_at)}.`
    : u.status === "trial" ? `Your free month has ${u.plan_name} limits and ends on ${planDate(u.ends_at)}. You then move to Free unless you choose a plan.`
    : u.status === "active" ? `Paid until ${planDate(u.ends_at)}.` : u.status === "due" ? "" : u.lapsed_plan_id ? `Your ${name(u.lapsed_plan_id)} plan was not renewed.` : "";
  const requested = u.requested_plan_id;
  const planAction = plan => plan.id === current && u.status !== "due" ? '<span class="plan-current">Your plan</span>' : plan.id === u.next_plan_id ? '<span class="plan-current">Starts next</span>'
    : plan.id === requested ? '<span class="plan-current">Requested</span>' : !plan.price_paise ? "" : `<button type="button" class="btn ${plan.id === "growth" && !requested ? "accent" : "secondary"} small" data-request-plan="${esc(plan.id)}" aria-label="${plan.id === current ? "Renew" : "Choose"} ${esc(plan.name)}">${plan.id === current ? "Renew" : "Choose"}</button>`;
  ownerContent(`<div class="billing-page"><section class="surface admin-panel usage-card" aria-labelledby="usage-title"><div class="usage-top"><div><h2 id="usage-title">${esc(u.status === "trial" ? "Free month" : `${u.plan_name} plan`)}</h2>${next ? `<p>${esc(next)}</p>` : ""}</div><p class="usage-reset">Resets on<strong>${planDate(u.resets_at)}</strong></p></div><div class="usage-meters">${usageMeter(u, "order")}${usageMeter(u, "page")}</div>
      ${u.extra_orders ? `<p>Includes ${countOf(u.extra_orders, "extra order")} and ${countOf(u.extra_pages, "extra page")}.</p>` : ""}${message ? ownerNotice(message[1], message[0]) : ""}</section>
    <section class="surface admin-panel" aria-labelledby="plans-title"><h2 id="plans-title">Plans</h2>${requested ? ownerNotice(`You asked for ${requested === "extra" ? "an extra pack" : name(requested)}. It starts when Blue Quire records your payment.`, "info") : ""}
      <ul class="plan-list">${b.plans.map(plan => `<li class="${plan.id === current ? "current" : ""}"><div><strong>${esc(plan.name)}</strong><span>${countOf(plan.monthly_orders, "order")} and ${countOf(plan.monthly_pages, "page")}</span></div><p><strong>${planPrice(plan.price_paise)}</strong> a month</p><div class="plan-action">${planAction(plan)}</div></li>`).join("")}</ul>
      <h3>Just need a few more this month?</h3><div class="extra-pack"><p>An extra pack adds ${countOf(r.extra_orders, "order")} and ${countOf(r.extra_pages, "page")} until ${planDate(u.resets_at, false)} for <strong>${planPrice(r.extra_price_paise)}</strong>.</p>${requested === "extra" ? '<span class="plan-current">Requested</span>' : '<button type="button" class="btn secondary small" data-request-plan="extra">Get extra pack</button>'}</div>
      <h3>How to pay</h3><p class="payment-instructions">${esc(r.payment_instructions || "Choose a plan and Blue Quire will contact you with payment details.")}</p>${b.pay ? `<div class="plan-pay"><img class="pay-qr" src="${esc(b.pay.qr)}" alt="UPI QR code to pay Blue Quire" width="170" height="170"><div><p>Pay <strong>${money(b.pay.amount_paise)}</strong> to <strong>${esc(b.pay.upi_id)}</strong>.</p><a class="btn accent upi-open" href="${esc(b.pay.uri)}">Open UPI app</a><p class="micro">Your ${requested === "extra" ? "extra pack" : "plan"} starts when Blue Quire confirms the payment.</p></div></div>` : ""}</section>
    <section class="surface admin-panel" aria-labelledby="count-title"><h2 id="count-title">How your limits work</h2><ul class="count-rules"><li>Use them any day you like, even all in one day.</li><li>You have an order limit and a page limit. Whichever you reach first applies.</li><li>A page is one printed side, and copies count. 10 pages with 3 copies is 30 pages.</li><li>Only paid orders count. Cancelled orders are free.</li><li>New orders pause at ${r.pause_percent}% of either limit. Orders already placed always go through.</li></ul></section>
    <section class="surface admin-panel" aria-labelledby="paid-title"><h2 id="paid-title">Your payments to Blue Quire</h2>${b.payments.length ? `<div class="table-wrap"><table><thead><tr><th>Date</th><th>For</th><th>Period</th><th>Amount</th></tr></thead><tbody>${b.payments.map(p => `<tr><td>${planDate(p.received_on)}</td><td>${p.kind === "plan" ? `${esc(name(p.plan_id))}, ${countOf(p.months, "month")}` : countOf(p.orders, "extra order")}</td><td>${planDate(p.period_start, false)} to ${planDate(p.period_end)}</td><td>${planPrice(p.amount_paise)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="micro">No payments yet.</p>'}</section></div>`);
  document.querySelectorAll("[data-request-plan]").forEach(button => button.addEventListener("click", async () => {
    button.disabled = true;
    try { await api("/api/admin/billing/request", { method: "POST", body: { plan_id: button.dataset.requestPlan } }); toast("Request sent to Blue Quire.", "success"); await loadOwnerView(); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }));
}

async function loadPayments() {
  const ctx = viewContext("payments");
  const result = await api("/api/admin/payments");
  if (!viewCurrent(ctx)) return;
  const t = result.totals;
  const cards = [["Gross collected", money(t.revenue_paise)], ["Today gross", money(t.today_revenue_paise)], ["This week gross", money(t.week_revenue_paise)],
    ["This month gross", money(t.month_revenue_paise)], ["Online gross", money(t.online_paise)], ["UPI to your shop", money(t.upi_paise)], ["Cash gross", money(t.counter_paise)],
    ["Pending payments", money(t.pending_paise)], ["Processed refunds", money(t.refunds_paise)], ["Failed / exceptional", t.failed_count]];
  if (Number.isFinite(t.net_collected_paise)) cards.push(["Net collected", money(t.net_collected_paise)]);
  if (Number.isFinite(t.pending_refunds_paise)) cards.push(["Pending refunds", money(t.pending_refunds_paise)]);
  const financeNotices = [
    t.unknown_paid_time_paise ? "Older receipts totalling " + money(t.unknown_paid_time_paise) + " have no verified payment date and are excluded from period totals." : "",
    t.payment_exception_paise ? money(t.payment_exception_paise) + " in duplicate captured payments requires reconciliation." : "",
  ].filter(Boolean).map(message => ownerNotice(message)).join("");
  const paymentRows = result.payments.map((payment) => `<tr><td><button class="table-link" data-open-order="${esc(payment.order_id)}">${esc(payment.ticket)}</button><div class="table-secondary">${esc(payment.customer_name || "Customer")}</div></td>
    <td>${esc(receivedBy(payment))}</td><td>${esc(payment.provider_payment_id || payment.provider_order_id || payment.customer_reference || "—")}</td><td>${money(payment.amount_paise)}</td><td>${statusBadge(payment.status)}</td><td>${esc(payment.paid_at ? dateTime(payment.paid_at) : ["paid", "captured"].includes(payment.status) ? "Date unavailable" : "—")}</td>
    <td>${payment.status === "captured" || payment.status === "paid" ? `<button class="btn secondary small" data-refund-payment="${payment.order_id}">Refund</button>` : ""}</td></tr>`).join("");
  const refundRows = result.refunds.map((refund) => `<tr><td><button class="table-link" data-open-order="${esc(refund.order_id)}">${esc(refund.ticket)}</button></td><td>${money(refund.amount_paise)}</td><td>${esc(refund.reason || "—")}</td><td>${esc(refund.provider_refund_id || "Counter refund")}</td><td>${statusBadge(refund.status)}</td><td>${esc(dateTime(refund.created_at))}</td></tr>`).join("");
  ownerContent(`<div class="stats-grid payment-stats">${cards.map(([label, value]) => `<article class="surface stat-card"><div class="stat-top">${esc(label)}</div><div class="stat-value">${esc(value)}</div></article>`).join("")}</div>${financeNotices}
    <section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Payment history</h2><p>Verified gateway captures and staff recorded counter payments.</p></div><div class="detail-actions"><button class="btn secondary small" data-download-report>Orders CSV</button><button class="btn secondary small" data-download-payment-report>Payments CSV</button></div></div>
    ${result.payments.length ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Method</th><th>Transaction reference</th><th>Amount</th><th>State</th><th>Confirmed at</th><th></th></tr></thead><tbody>${paymentRows}</tbody></table></div>` : emptyState("No payments yet", "Verified online and counter collections will appear here.")}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Refund records</h2><p>Counter refunds are recorded by staff; Razorpay refunds are sent securely from the backend.</p></div></div>${refundRows ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Amount</th><th>Reason</th><th>Provider ref.</th><th>State</th><th>Created</th></tr></thead><tbody>${refundRows}</tbody></table></div>` : emptyState("No refunds", "Refunds and counter adjustments will be recorded here.")}</section>`);
  document.querySelectorAll("[data-open-order]").forEach((button) => button.addEventListener("click", () => { state.ownerView = "orders"; state.selectedOrder = button.dataset.openOrder; updateOwnerViewChrome(); void loadOwnerView(); }));
  document.querySelectorAll("[data-refund-payment]").forEach((button) => button.addEventListener("click", async () => {
    const ctx = viewContext("refund-details");
    try {
      const { order } = await api(`/api/admin/orders/${button.dataset.refundPayment}`);
      if (viewCurrent(ctx)) await startRefund(order);
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelector("[data-download-report]")?.addEventListener("click", () => void downloadReport());
  document.querySelector("[data-download-payment-report]")?.addEventListener("click", () => void downloadPaymentReport());
}

async function downloadReport() {
  try {
    const response = await fetch("/api/admin/reports.csv", { credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store" });
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error?.error?.message || "Report could not be downloaded."); }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = "shop-orders.csv"; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (error) { toast(error.message, "error"); }
}

async function downloadPaymentReport() {
  try {
    const response = await fetch("/api/admin/payments.csv", { credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store" });
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error?.error?.message || "Payment report could not be downloaded."); }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = "shop-payments.csv"; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (error) { toast(error.message, "error"); }
}

function startRefund(order) {
  if (state.adminMutation) return;
  const ctx = viewContext("refund");
  const requestStorage = `copera-refund:${state.owner.shop.slug}:${order.id}`;
  let prior = null;
  try { prior = JSON.parse(sessionRead(requestStorage) || "null"); } catch {}
  const paid = (order.payments || []).filter((payment) => ["captured", "paid"].includes(payment.status));
  const remaining = Math.max(0, paid.reduce((sum, payment) => sum + payment.amount_paise, 0) -
    (order.refunds || []).filter((refund) => !["failed", "rejected"].includes(refund.status)).reduce((sum, refund) => sum + refund.amount_paise, 0));
  if (!remaining && !prior) { toast("No refundable balance remains for this payment.", "error"); return; }
  showModal(`Refund ${order.ticket}`, `${prior ? ownerNotice("A previous refund request was not confirmed in this browser. Retry that exact request to retrieve the result without issuing a duplicate.") : ""}<p class="micro">Remaining recorded balance: ${money(remaining)}. A Razorpay refund is sent to the original payment method. A counter refund records the amount you have paid back.</p>
    <form class="settings-form" data-refund-form><label class="field"><span>Amount (₹)</span><input name="amount" type="number" min="0.01" max="${(Math.max(remaining, prior?.amount_paise || 0) / 100).toFixed(2)}" step="0.01" value="${((prior?.amount_paise || remaining) / 100).toFixed(2)}" ${prior ? "readonly" : ""} required></label>
    <label class="field"><span>Reason</span><input name="reason" maxlength="240" placeholder="Duplicate print, cancelled order, adjustment" value="${esc(prior?.reason || "")}" ${prior ? "readonly" : ""}></label>
    <div class="detail-actions"><button class="btn secondary" type="button" data-modal-close>Keep payment</button><button class="btn danger" type="submit">Submit refund</button></div></form>`);
  document.querySelector("[data-refund-form]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const amountPaise = Math.round(Number(values.get("amount")) * 100);
    if (state.adminMutation || !viewCurrent(ctx)) return;
    if (!Number.isSafeInteger(amountPaise) || amountPaise <= 0 || (!prior && amountPaise > remaining)) { toast("Enter a refund amount within the remaining balance.", "error"); return; }
    const request = prior || { amount_paise: amountPaise, reason: String(values.get("reason") || ""), idempotency_key: crypto.randomUUID().replaceAll("-", "").slice(0, 24) };
    const form = event.currentTarget;
    const submit = form.querySelector("[type=submit]");
    state.adminMutation = true;
    submit.disabled = true;
    sessionWrite(requestStorage, JSON.stringify(request));
    try {
      const response = await api(`/api/admin/orders/${order.id}/refunds`, { method: "POST", body: request });
      sessionRemove(requestStorage);
      if (form.isConnected) closeModal();
      toast(`Refund ${pretty(response.refund.status).toLowerCase()}.`, "success");
      if (viewCurrent(ctx)) await loadOwnerView();
    } catch (error) {
      // A transport or gateway failure may follow a successful reservation.
      // Keep the exact idempotency key and payload for a safe retry.
      if (!error.status || error.status >= 500) {
        prior = request;
        form.elements.amount.readOnly = true;
        form.elements.reason.readOnly = true;
        toast("Refund result is uncertain. Retry this exact request to check its status.", "error");
      } else {
        sessionRemove(requestStorage); prior = null;
        form.elements.amount.readOnly = false; form.elements.reason.readOnly = false;
        toast(error.message, "error");
      }
      submit.disabled = false;
    } finally { state.adminMutation = false; }
  });
}

async function loadSettings() {
  const ctx = viewContext("settings");
  const [response, agents] = await Promise.all([api("/api/admin/settings"), api("/api/admin/agents").catch(() => ({ agents: [] }))]);
  if (!viewCurrent(ctx)) return;
  state.settings = response.settings;
  state.agents = agents.agents || [];
  const tabs = [
    ...(ownerCan("settings.manage") ? [["profile", "Shop profile"], ["general", "Customer orders"], ["printing", "Printing"]] : []),
    ...(ownerCan("prices.manage") ? [["pricing", "Pricing"]] : []),
  ];
  if (!tabs.some(([key]) => key === state.settingsTab)) state.settingsTab = tabs[0]?.[0] || "pricing";
  const tabButtons = tabs.map(([key, label]) => `<button type="button" data-settings-tab="${key}" class="${state.settingsTab === key ? "active" : ""}">${label}</button>`).join("");
  ownerContent(`<div class="settings-layout"><nav class="surface settings-tabs" aria-label="Settings sections">${tabButtons}</nav><div class="surface settings-section">${renderSettingsSection()}</div></div>`);
  document.querySelectorAll("[data-settings-tab]").forEach((button) => button.addEventListener("click", () => { state.settingsTab = button.dataset.settingsTab; void loadOwnerView(); }));
  bindSettingsForm();
}

function renderSettingsSection() {
  const s = state.settings;
  if (state.settingsTab === "profile") {
    const p = s.profile;
    return `<h2>Shop profile</h2><p>This information appears on your QR order page and customer receipts.</p>
      <form class="settings-form" data-save-setting="profile"><div class="field-row"><label class="field"><span>Shop name</span><input name="name" maxlength="120" value="${esc(state.owner.shop.name)}" required></label>
      <label class="field"><span>Contact email</span><input name="email" type="email" maxlength="500" value="${esc(p.email || "")}"></label></div>
      <div class="field-row"><label class="field"><span>Phone</span><input name="phone" type="tel" maxlength="500" value="${esc(p.phone || "")}"></label><label class="field"><span>Availability</span><select name="availability">${["open", "busy", "closed"].map((v) => `<option value="${v}" ${p.availability === v ? "selected" : ""}>${esc(pretty(v))}</option>`).join("")}</select></label></div>
      <label class="field"><span>Address</span><textarea name="address" maxlength="500">${esc(p.address || "")}</textarea></label>
      <label class="field"><span>Customer instructions</span><textarea name="instructions" maxlength="500" placeholder="Collection details, counter location, or other helpful notes">${esc(p.instructions || "")}</textarea></label>
      <div class="field-row"><label class="field"><span>Estimated processing (minutes)</span><input name="estimated_minutes" type="number" min="1" max="10080" value="${esc(p.estimated_minutes || "")}" placeholder="Optional"></label>
      <label class="checkbox-line"><input name="service_available" type="checkbox" ${p.service_available ? "checked" : ""}> Accept new online orders</label></div>
      <div class="action-row"><span class="micro">Shop URL: /?shop=${esc(state.owner.shop.slug)}</span><button class="btn" type="submit">Save profile</button></div></form>
      <div class="detail-section"><h2>Shop QR code</h2><div class="qr-row"><img data-shop-qr alt="Shop order QR code" hidden><div><strong>${esc(state.owner.shop.name)} order link</strong><p>Print and place this code at your counter. It opens the public ordering page for this shop.</p><div class="detail-actions"><button class="btn small" type="button" data-poster>Print counter poster</button><button class="btn secondary small" type="button" data-download-qr>Download QR only</button></div></div></div></div>`;
  }
  if (state.settingsTab === "pricing") return renderPricingSettings();
  if (state.settingsTab === "general") return renderGeneralSettings();
  return renderPrintingSettings();
}

function renderPricingSettings() {
  const pricing = state.settings.pricing;
  const sizes = state.settings.general.enabled_paper_sizes;
  const rateKeys = [["bw_simplex_per_side", "B&W single side"], ["bw_duplex_per_sheet", "B&W double side / sheet"],
    ["color_simplex_per_side", "Color single side"], ["color_duplex_per_sheet", "Color double side / sheet"]];
  const header = rateKeys.map(([, label]) => `<th>${esc(label)}</th>`).join("");
  const body = sizes.map((size) => `<tr><th>${esc(size)}</th>${rateKeys.map(([key]) => `<td><label class="sr-only">${esc(size)} ${esc(key)}</label><input data-rate-size="${esc(size)}" data-rate-key="${key}" type="number" min="0" step="0.01" required value="${pricing.rates?.[size]?.[key] === undefined ? "" : (pricing.rates[size][key] / 100).toFixed(2)}" aria-label="${esc(size)} ${esc(key)} rate in rupees"></td>`).join("")}</tr>`).join("");
  return `<h2>Print prices</h2><p>Set each billed unit separately. Duplex rates are per physical sheet; simplex rates are per printed side. The server calculates every customer quote.</p>
    <form class="settings-form" data-pricing-form><p class="rate-caption">Prices in Indian rupees</p><div class="table-wrap"><table class="rate-table"><thead><tr><th>Paper</th>${header}</tr></thead><tbody>${body}</tbody></table></div>
      <div class="field-row"><label class="field"><span>Minimum order (₹)</span><input name="minimum_order" type="number" min="0" step="0.01" required value="${(pricing.minimum_order_paise / 100).toFixed(2)}"></label>
      <label class="field"><span>Service fee (₹)</span><input name="service_fee" type="number" min="0" step="0.01" required value="${(pricing.service_fee_paise / 100).toFixed(2)}"></label></div>
      <div class="field-row"><label class="field"><span>Tax (%)</span><input name="tax_rate" type="number" min="0" max="100" step="0.01" required value="${(pricing.tax_rate_bps / 100).toFixed(2)}"></label>
      <label class="field"><span>Discount (%)</span><input name="discount_rate" type="number" min="0" max="100" step="0.01" required value="${((pricing.discount_rate_bps || 0) / 100).toFixed(2)}"></label></div>
      <div class="field-row"><label class="field"><span>Binding (₹ per copy)</span><input name="binding" type="number" min="0" step="0.01" required value="${(pricing.binding_per_copy_paise / 100).toFixed(2)}"></label>
      <label class="field"><span>Stapling (₹ per copy)</span><input name="stapling" type="number" min="0" step="0.01" required value="${(pricing.stapling_per_copy_paise / 100).toFixed(2)}"></label></div>
      ${state.settings.general.enabled_add_ons.length ? `<p class="micro">Enabled add-ons: ${state.settings.general.enabled_add_ons.map(esc).join(", ")}. Their configured per-copy prices apply to orders.</p>` : `<p class="micro">Enable binding or stapling in Customer orders to offer those services.</p>`}
      <div class="surface panel"><div class="admin-panel-head"><div><h2>Pricing preview</h2><p>Try an example using the values in this form before saving.</p></div></div><div class="toolbar"><label class="field"><span>Paper size</span><select data-preview-paper>${sizes.map((size) => `<option>${esc(size)}</option>`).join("")}</select></label><label class="field"><span>Pages</span><input type="number" min="1" value="10" data-preview-pages></label><label class="field"><span>Copies</span><input type="number" min="1" value="1" data-preview-copies></label><label class="field"><span>Pages per sheet</span><select data-admin-preview-layout><option value="1">1</option><option value="2">2</option><option value="4">4</option></select></label><label class="field"><span>Mode</span><select data-preview-kind><option value="bw_simplex_per_side">B&W single side</option><option value="bw_duplex_per_sheet">B&W double side</option><option value="color_simplex_per_side">Color single side</option><option value="color_duplex_per_sheet">Color double side</option></select></label></div><label class="checkbox-line"><input type="checkbox" data-admin-preview-binding ${state.settings.general.enabled_add_ons.includes("binding") ? "" : "disabled"}> Include binding for each copy</label><p data-pricing-preview class="rate-caption">Enter the rate values to calculate an example.</p></div>
      <div class="action-row"><span class="micro">New rates apply to new orders. Existing order prices are preserved.</span><button class="btn" type="submit">Save prices</button></div></form>`;
}

const isShopOwner = () => state.owner.shop.role === "owner" && state.owner.user.global_role !== "super_admin";
function renderGeneralSettings() {
  const g = state.settings.general;
  const formats = ["pdf", "jpg", "jpeg", "png", "doc", "docx"];
  const sizes = ["A4", "A3", "LEGAL", "LETTER"];
  return `<h2>Customer orders</h2><p>Control uploads and customer checkout for this shop.</p>
    <form class="settings-form" data-save-setting="general"><div class="field-row three"><label class="field"><span>Maximum file size (MB)</span><input name="max_file_mb" type="number" min="1" max="30" value="${(g.max_file_bytes / (1024 * 1024)).toFixed(0)}" required></label>
    <label class="field"><span>Maximum files per order</span><input name="max_files" type="number" min="1" max="30" value="${g.max_files}" required></label><label class="field"><span>Maximum pages per file</span><input name="max_pages" type="number" min="1" max="5000" value="${g.max_pages}" required></label></div>
    <div class="field-row"><label class="field"><span>File retention (days)</span><input name="retention_days" type="number" min="1" max="90" value="${g.retention_days}" required></label><label class="checkbox-line"><input name="cash_allowed" type="checkbox" ${g.cash_allowed ? "checked" : ""}> Allow payment at the shop counter</label></div>
    <label class="field"><span>Your UPI ID</span><input name="upi_id" maxlength="50" autocomplete="off" spellcheck="false" value="${esc(g.upi_id || "")}" placeholder="shopname@okaxis" ${isShopOwner() ? "" : "disabled"}><small class="micro">${isShopOwner() ? "Customers pay this ID directly and Blue Quire takes no share. You confirm each payment after checking your UPI app. Leave it empty to turn UPI off." : "Only the shop owner can change this."}</small></label>
    <fieldset class="option-box"><legend>Supported customer file types</legend><div class="option-grid">${formats.map((format) => `<label class="checkbox-line"><input type="checkbox" name="format" value="${format}" ${g.formats.includes(format) ? "checked" : ""} ${["doc", "docx"].includes(format) && !g.formats.includes(format) ? "disabled title=\"Word uploads are disabled unless explicitly enabled in a non-production environment\"" : ""}> ${format.toUpperCase()}${["doc", "docx"].includes(format) ? ", development only" : ""}</label>`).join("")}</div><p class="micro">Word uploads are disabled in production until an isolated document converter is available. Export Word files to PDF before submitting.</p></fieldset>
    <fieldset class="option-box"><legend>Paper sizes customers can select</legend><div class="option-grid">${sizes.map((size) => `<label class="checkbox-line"><input type="checkbox" name="paper" value="${size}" ${g.enabled_paper_sizes.includes(size) ? "checked" : ""}> ${esc(size)}</label>`).join("")}</div></fieldset>
    <fieldset class="option-box"><legend>Finishing services</legend><p class="micro">Enable binding if your shop can bind each printed copy. Set its per-copy charge under Print prices. Staff must confirm binding is complete before closing those jobs.</p><div class="option-grid">${["binding", "stapling"].map((addon) => `<label class="checkbox-line"><input type="checkbox" name="addon" value="${addon}" ${g.enabled_add_ons.includes(addon) ? "checked" : ""}> ${esc(pretty(addon))}</label>`).join("")}</div></fieldset>
    <div class="action-row"><span class="micro">Currency is INR, time zone is Asia/Kolkata</span><button class="btn" type="submit">Save order settings</button></div></form>`;
}

function renderPrintingSettings() {
  const p = state.settings.printing;
  const printers = [...new Set(state.agents.flatMap((agent) => (agent.printers || []).map((printer) => printer.name)))];
  const printerSelect = (name, label, current) => `<label class="field"><span>${esc(label)}</span><select name="${name}"><option value="">Use agent default printer</option>${printers.map((printer) => `<option value="${esc(printer)}" ${current === printer ? "selected" : ""}>${esc(printer)}</option>`).join("")}</select></label>`;
  return `<h2>Printing and approval</h2><p>Manual printing is available without a local agent. Keep automatic jobs disabled until the shop computer has passed a test print.</p>
    <form class="settings-form" data-save-setting="printing"><div class="field-row"><label class="field"><span>Preferred workflow</span><select name="mode"><option value="manual" ${p.mode === "manual" ? "selected" : ""}>Manual dashboard printing</option><option value="automatic" ${p.mode === "automatic" ? "selected" : ""}>Local Print Agent</option></select></label>
    <label class="checkbox-line"><input name="automatic_enabled" type="checkbox" ${p.automatic_enabled ? "checked" : ""}> Allow automatic Print Agent jobs</label></div>
    <label class="checkbox-line"><input name="manual_approval" type="checkbox" ${p.manual_approval ? "checked" : ""}> Require owner approval before a job is sent</label>
    <div class="field-row"><label class="checkbox-line"><input name="approve_color" type="checkbox" ${p.approve_color ? "checked" : ""}> Require extra approval for color jobs</label><label class="checkbox-line"><input name="approve_large_jobs" type="checkbox" ${p.approve_large_jobs ? "checked" : ""}> Require extra approval for large jobs</label></div>
    <div class="field-row">${printerSelect("default_printer", "Black & white / default printer", p.default_printer)}${printerSelect("color_printer", "Color printer", p.color_printer)}</div>
    <div class="field-row three"><label class="field"><span>Large job threshold (pages)</span><input name="large_job_pages" type="number" min="1" max="5000" value="${p.large_job_pages}" required></label><label class="field"><span>Max pages per job</span><input name="max_pages_per_job" type="number" min="1" max="5000" value="${p.max_pages_per_job}" required></label><label class="field"><span>Max copies per file</span><input name="max_copies" type="number" min="1" max="99" value="${p.max_copies}" required></label></div>
    <label class="field"><span>Automatic retry limit</span><input name="retry_limit" type="number" min="0" max="5" value="${p.retry_limit}" required></label>
    <div class="action-row"><span class="micro">A spooler submission remains unverified until a staff member checks the paper output.</span><button class="btn" type="submit">Save print settings</button></div></form>
    <div class="detail-section"><h2>Test the local printer</h2><p class="micro">On the shop computer, run <code>python3 print_agent/agent.py test</code>. The agent discovers the installed printer and sends a clearly labeled test page. Hardware output must be checked at the shop.</p><button class="btn secondary small" data-agent-open>Agent status and pairing</button></div>`;
}

function bindSettingsForm() {
  document.querySelectorAll("[data-save-setting]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const key = form.dataset.saveSetting;
    try {
      let value;
      if (key === "profile") {
        const data = new FormData(form);
        value = { name: data.get("name").trim(), email: data.get("email").trim(), phone: data.get("phone").trim(),
          address: data.get("address").trim(), instructions: data.get("instructions").trim(), availability: data.get("availability"),
          service_available: data.has("service_available"), estimated_minutes: data.get("estimated_minutes") ? Number(data.get("estimated_minutes")) : null };
      } else if (key === "general") {
        const data = new FormData(form);
        value = { ...state.settings.general, max_file_bytes: Number(data.get("max_file_mb")) * 1024 * 1024,
          max_files: Number(data.get("max_files")), max_pages: Number(data.get("max_pages")), retention_days: Number(data.get("retention_days")),
          cash_allowed: data.has("cash_allowed"), upi_id: (data.get("upi_id") ?? state.settings.general.upi_id ?? "").trim(), formats: [...new Set(data.getAll("format"))],
          enabled_paper_sizes: data.getAll("paper"), enabled_add_ons: data.getAll("addon") };
      } else if (key === "printing") {
        const data = new FormData(form);
        value = { ...state.settings.printing, mode: data.get("mode"), automatic_enabled: data.has("automatic_enabled"),
          manual_approval: data.has("manual_approval"), approve_color: data.has("approve_color"), approve_large_jobs: data.has("approve_large_jobs"),
          default_printer: data.get("default_printer"), color_printer: data.get("color_printer"), large_job_pages: Number(data.get("large_job_pages")),
          max_pages_per_job: Number(data.get("max_pages_per_job")), max_copies: Number(data.get("max_copies")), retry_limit: Number(data.get("retry_limit")) };
      }
      await saveSetting(key, value);

    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelector("[data-pricing-form]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const rates = structuredClone(state.settings.pricing.rates || {});
    for (const size of state.settings.general.enabled_paper_sizes) {
      rates[size] ||= {};
      for (const key of ["bw_simplex_per_side", "bw_duplex_per_sheet", "color_simplex_per_side", "color_duplex_per_sheet"]) {
        const raw = form.querySelector(`[data-rate-size="${size}"][data-rate-key="${key}"]`).value;
        const amount = Number(raw);
        if (raw === "" || !Number.isFinite(amount) || amount < 0 || Math.abs(Math.round(amount * 100) - amount * 100) > 1e-7) {
          toast("Enter each print price in rupees with up to two decimal places.", "error"); return;
        }
        rates[size][key] = Math.round(amount * 100);
      }
    }
    const value = { ...state.settings.pricing, rates,
      minimum_order_paise: Math.round(Number(data.get("minimum_order")) * 100),
      service_fee_paise: Math.round(Number(data.get("service_fee")) * 100),
      tax_rate_bps: Math.round(Number(data.get("tax_rate")) * 100),
      discount_rate_bps: Math.round(Number(data.get("discount_rate")) * 100),
      binding_per_copy_paise: Math.round(Number(data.get("binding")) * 100),
      stapling_per_copy_paise: Math.round(Number(data.get("stapling")) * 100) };
    try { await saveSetting("pricing", value); }
    catch (error) { toast(error.message, "error"); }
  });
  document.querySelectorAll("[data-preview-pages], [data-preview-copies], [data-preview-paper], [data-preview-kind], [data-admin-preview-layout], [data-admin-preview-binding], [name='binding'], [data-rate-size]").forEach((input) => input.addEventListener("input", renderPricingPreview));
  document.querySelectorAll("[data-preview-paper], [data-preview-kind], [data-admin-preview-layout], [data-admin-preview-binding]").forEach((input) => input.addEventListener("change", renderPricingPreview));
  renderPricingPreview();
  document.querySelector("[data-poster]")?.addEventListener("click", () => void window.AccountPages.showPoster());
  document.querySelector("[data-download-qr]")?.addEventListener("click", () => void downloadShopQr());
  document.querySelector("[data-shop-qr]")?.addEventListener("error", (event) => { event.currentTarget.hidden = true; });
  void loadShopQr();
  document.querySelector("[data-agent-open]")?.addEventListener("click", () => setOwnerView("agent"));
}

async function saveSetting(key, value) {
  const ctx = viewContext("setting-save");
  await api("/api/admin/settings", { method: "PUT", body: { key, value } });
  toast("Settings saved.", "success");
  if (viewCurrent(ctx)) {
    if (key === "profile") { state.owner.shop.name = value.name; renderOwnerShell(); }
    await loadOwnerView();
  }
}

function renderPricingPreview() {
  const output = document.querySelector("[data-pricing-preview]");
  const form = document.querySelector("[data-pricing-form]");
  if (!output || !form) return;
  const size = form.querySelector("[data-preview-paper]").value;
  const pages = Math.max(1, Number(form.querySelector("[data-preview-pages]").value) || 1);
  const copies = Math.max(1, Number(form.querySelector("[data-preview-copies]").value) || 1);
  const kind = form.querySelector("[data-preview-kind]").value;
  const rateInput = form.querySelector(`[data-rate-size="${size}"][data-rate-key="${kind}"]`);
  if (!rateInput || !rateInput.value) { output.textContent = "Enter the rate values to calculate an example."; return; }
  const duplex = kind.endsWith("duplex_per_sheet");
  const n = Number(form.querySelector("[data-admin-preview-layout]")?.value || 1);
  const sides = Math.ceil(pages / n);
  const units = duplex ? Math.ceil(sides / 2) : sides;
  const rawRate = Number(rateInput.value);
  if (!Number.isFinite(rawRate) || rawRate < 0) { output.textContent = "Enter a valid non-negative rate."; return; }
  const pricing = state.settings.pricing;
  const minimum = Number(form.querySelector('[name="minimum_order"]').value || 0);
  const fee = Number(form.querySelector('[name="service_fee"]').value || 0);
  const binding = form.querySelector("[data-admin-preview-binding]")?.checked ? Number(form.querySelector('[name="binding"]').value || 0) * copies : 0;
  if (!Number.isFinite(binding) || binding < 0) { output.textContent = "Enter a valid binding price."; return; }
  const beforeDiscount = Math.max(minimum, units * copies * rawRate + binding);
  const discountRate = Number(form.querySelector('[name="discount_rate"]').value || 0);
  const discount = beforeDiscount * discountRate / 100;
  const taxable = beforeDiscount - discount + fee;
  const tax = taxable * Number(form.querySelector('[name="tax_rate"]').value || 0) / 100;
  output.textContent = `${pages} pages · ${n} per sheet${duplex ? " on each side" : ""} × ${copies} copies, ${units} billable ${duplex ? "sheets" : "sides"} per copy${form.querySelector("[data-admin-preview-binding]")?.checked ? `, binding ${money(Math.round(binding * 100))}` : ""}, ${money(Math.round(beforeDiscount * 100))} before discount, ${money(Math.round(discount * 100))} discount, ${money(Math.round((taxable + tax) * 100))} total (sample)`;
}

async function loadShopQr() {
  const image = document.querySelector("[data-shop-qr]");
  if (!image) return;
  const ctx = viewContext("qr");
  try {
    const response = await fetch("/api/admin/qr.svg", { credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store" });
    if (!response.ok) throw new Error("QR code unavailable.");
    const blob = await response.blob();
    if (!viewCurrent(ctx) || !image.isConnected) return;
    const url = URL.createObjectURL(blob);
    if (state.qrUrl) URL.revokeObjectURL(state.qrUrl);
    image.src = url;
    image.hidden = false;
    state.qrUrl = url;
  } catch { if (viewCurrent(ctx)) image.insertAdjacentHTML("afterend", "<span class=\"micro\">QR preview unavailable. Use the download button to retry.</span>"); }
}

async function downloadShopQr() {
  try {
    const response = await fetch("/api/admin/qr.svg", { credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store" });
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error?.error?.message || "QR code could not be downloaded."); }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${state.owner.shop.slug}-qr.svg`; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (error) { toast(error.message, "error"); }
}

async function loadAgents() {
  const ctx = viewContext("agents");
  const result = await api("/api/admin/agents");
  if (!viewCurrent(ctx)) return;
  state.agents = result.agents || [];
  const cards = state.agents.map(renderAgentCard).join("");
  const command = `python3 print_agent/agent.py pair --url ${location.origin} --name "Shop printer"`;
  ownerContent(`<section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Paired shop computers</h2><p>The agent uses outbound HTTPS polling; no public printer port is opened.</p></div><button class="btn" data-new-pairing>Generate pairing code</button></div>
    ${state.pairing && ownerCan("settings.manage") ? `<div class="notice detail-section"><div><strong>Pairing code expires ${esc(dateTime(state.pairing.expires_at))}</strong><div class="code-box">${esc(state.pairing.code)}</div><p>Run this on the shop computer, then enter the code when prompted:</p><div class="code-box">${esc(command)}</div><button class="btn secondary small" data-copy-pair>Copy command</button></div></div>` : ""}
    ${cards || emptyState("No Print Agent paired", "Generate a one-time code, then pair the agent from the shop computer.")}
    <div class="content-grid equal detail-section"><div class="surface panel"><h2>Install and pair</h2><ol class="plain-list"><li>Copy this project to the Windows or Linux computer connected to the printer.</li><li>Run <code>python3 print_agent/agent.py pair --url ${esc(location.origin)} --name "Shop printer"</code>.</li><li>Run <code>python3 print_agent/agent.py test</code> and check the paper output.</li><li>Enable automatic printing only after the test and a paid sample order are verified.</li></ol><p class="micro">Windows needs Python and SumatraPDF configured through <code>SMX_SUMATRA_PATH</code>. Linux uses CUPS.</p></div>
      <div class="surface panel"><h2>Run the worker</h2><p>After pairing, start the worker with <code>python3 print_agent/agent.py run</code>. It sends a heartbeat and checks for work every few seconds.</p><p class="micro">The worker stores its private device token locally with restrictive file permissions. Revoke any device that is lost or retired.</p><button class="btn secondary small" data-go-print-settings>Review print rules</button></div></div></section>`);
  document.querySelector("[data-new-pairing]")?.addEventListener("click", async () => {
    try { state.pairing = { ...(await api("/api/admin/agents/pairing-code", { method: "POST", body: {} })), code: "" }; state.pairing.code = state.pairing.pairing_code; await loadAgents(); }
    catch (error) { toast(error.message, "error"); }
  });
  document.querySelector("[data-copy-pair]")?.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(command); toast("Pairing command copied.", "success"); }
    catch { toast("Could not copy the command. Select and copy it from the box.", "error"); }
  });
  document.querySelectorAll("[data-revoke-agent]").forEach((button) => button.addEventListener("click", async () => {
    if (!confirm("Revoke this Print Agent? The device token will stop working.")) return;
    try { await api(`/api/admin/agents/${button.dataset.revokeAgent}`, { method: "DELETE" }); await loadAgents(); }
    catch (error) { toast(error.message, "error"); }
  }));
  document.querySelector("[data-go-print-settings]")?.addEventListener("click", () => { state.settingsTab = "printing"; setOwnerView("settings"); });
}

function renderAgentCard(agent) {
  const printers = (agent.printers || []).length ? agent.printers.map((printer) => `<div class="printer-line"><span class="status-badge ${printer.status === "ready" ? "completed" : "offline"}">${esc(pretty(printer.status))}</span><span>${esc(printer.name)}${printer.is_default ? ", default" : ""}</span><small>${printer.color === null ? "color unknown" : printer.color ? "color" : "B&W"}, ${printer.duplex === null ? "duplex unknown" : printer.duplex ? "duplex" : "simplex"}</small></div>`).join("") : `<p class="micro">No printer has reported yet. Start the local agent to discover printers.</p>`;
  return `<article class="agent-card"><div class="agent-card-head"><div><strong>${esc(agent.name)}</strong><div class="table-secondary">${esc(agent.version || "Agent version unknown")}, last heartbeat ${esc(dateTime(agent.last_heartbeat_at))}</div></div>${statusBadge(agent.revoked_at ? "revoked" : agent.status)}</div>
    <div class="printer-list">${printers}</div>${agent.active_job_id ? `<p class="micro">Active job: ${esc(agent.active_job_id)}</p>` : ""}${agent.last_error ? ownerNotice(agent.last_error, "error") : ""}
    ${!agent.revoked_at ? `<div class="detail-actions"><button class="btn danger small" data-revoke-agent="${esc(agent.id)}">Revoke device</button></div>` : ""}</article>`;
}

async function loadStaff() {
  const ctx = viewContext("staff");
  const [result, activityResult] = await Promise.all([api("/api/admin/staff"), api("/api/admin/audit")]);
  if (!viewCurrent(ctx)) return;
  const staff = result.staff || [];
  const activity = activityResult.activity || [];
  const permissionInputs = (selected = {}) => STAFF_PERMISSIONS.filter(ownerCan).map((permission) => `<label class="checkbox-line"><input type="checkbox" name="permission" value="${permission}" ${selected[permission] ? "checked" : ""}> ${esc(pretty(permission))}</label>`).join("");
  const canEdit = member => member.id !== state.owner.user.id && Object.entries(member.permissions || {}).every(([permission, granted]) => !granted || ownerCan(permission));
  const cards = staff.map((member) => `<article class="agent-card"><div class="agent-card-head"><div><strong>${esc(member.name)}</strong><div class="table-secondary">${esc(member.email)}, added ${esc(dateTime(member.created_at))}</div></div>${statusBadge(member.is_active ? "active" : "offline")}</div>
    ${canEdit(member) ? `<form class="settings-form staff-permissions" data-staff-permissions="${esc(member.id)}"><div class="option-grid">${permissionInputs(member.permissions)}</div><div class="detail-actions"><button class="btn secondary small" type="submit">Save permissions</button><button class="btn subtle small" type="button" data-staff-toggle="${esc(member.id)}" data-enabled="${member.is_active ? "1" : "0"}">${member.is_active ? "Disable access" : "Re-enable access"}</button><button class="btn subtle small" type="button" data-staff-reset="${esc(member.id)}" data-name="${esc(member.name)}">Password link</button></div></form>` : `<p class="micro">Access is managed by another authorised administrator.</p>`}</article>`).join("");
  const activityRows = activity.map((item) => {
    const details = Object.entries(item.details || {}).slice(0, 4).map(([key, value]) => `${pretty(key)}: ${String(value)}`).join(", ");
    return `<tr><td><span class="table-primary">${esc(pretty(item.action))}</span><div class="table-secondary">${esc(pretty(item.entity_type))}${item.entity_id ? `, ${esc(item.entity_id.slice(0, 8))}` : ""}</div></td><td>${esc(item.actor_name || "System")}${details ? `<div class="table-secondary">${esc(details)}</div>` : ""}</td><td>${esc(dateTime(item.created_at))}</td></tr>`;
  }).join("");
  ownerContent(`<section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Add staff login</h2><p>Staff can only use the permissions you select for this shop.</p></div></div>
    <form class="settings-form" data-create-staff><div class="field-row three"><label class="field"><span>Full name</span><input name="name" maxlength="120" required></label><label class="field"><span>Email address</span><input name="email" type="email" required></label><label class="field"><span>Temporary password</span><input name="password" type="password" minlength="12" autocomplete="new-password" required></label></div><fieldset class="option-box"><legend>Permissions</legend><div class="option-grid">${permissionInputs({ "orders.view": true })}</div></fieldset><div class="action-row"><span class="micro">Share the temporary password securely and ask staff to change it.</span><button class="btn" type="submit">Create staff login</button></div></form></section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Current staff</h2><p>${staff.length} staff account${staff.length === 1 ? "" : "s"} assigned to this shop.</p></div><button class="btn secondary small" data-refresh-staff>Refresh</button></div>${cards || emptyState("No staff logins", "Add a team member when someone else needs to handle orders.")}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Recent activity</h2><p>Last ${activity.length} changes to orders, staff access, payments, and shop settings.</p></div></div>${activityRows ? `<div class="table-wrap"><table><thead><tr><th>Change</th><th>By</th><th>When</th></tr></thead><tbody>${activityRows}</tbody></table></div>` : emptyState("No activity yet", "Shop changes will appear here.")}</section>`);
  document.querySelector("[data-create-staff]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    const permissions = Object.fromEntries(STAFF_PERMISSIONS.map((key) => [key, data.getAll("permission").includes(key)]));
    try {
      await api("/api/admin/staff", { method: "POST", body: { name: data.get("name"), email: data.get("email"), password: data.get("password"), permissions } });
      toast("Staff login created.", "success"); await loadStaff();
    } catch (error) { toast(error.message, "error"); }
  });
  document.querySelectorAll("[data-staff-permissions]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form), permissions = Object.fromEntries(STAFF_PERMISSIONS.map((key) => [key, data.getAll("permission").includes(key)]));
    try { await api(`/api/admin/staff/${form.dataset.staffPermissions}`, { method: "PATCH", body: { permissions } }); toast("Staff permissions saved.", "success"); }
    catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-staff-toggle]").forEach((button) => button.addEventListener("click", async () => {
    try { await api(`/api/admin/staff/${button.dataset.staffToggle}`, { method: "PATCH", body: { enabled: button.dataset.enabled !== "1" } }); await loadStaff(); }
    catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-staff-reset]").forEach(button => button.addEventListener("click", async () => {
    button.disabled = true;
    try { window.AccountPages.showResetLink(await api(`/api/admin/staff/${button.dataset.staffReset}/reset-link`, { method: "POST", body: {} }), button.dataset.name); }
    catch (error) { toast(error.message, "error"); }
    finally { button.disabled = false; }
  }));
  document.querySelector("[data-refresh-staff]")?.addEventListener("click", () => void loadStaff());
}

function showChangePassword() {
  if (!state.owner) return;
  showModal("Account security", `${window.AccountPages.twoStepRow()}<h3>Change password</h3><p class="micro">Changing your password signs you out of all sessions, including this one.</p>
    <form class="settings-form" data-password-form><label class="field"><span>Current password</span><input name="current_password" type="password" autocomplete="current-password" maxlength="256" required></label>
    <label class="field"><span>New password (at least 12 characters)</span><input name="new_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>
    <label class="field"><span>Confirm new password</span><input name="confirm_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>
    <div data-password-error role="alert"></div><div class="detail-actions"><button type="button" class="btn secondary" data-modal-close>Cancel</button><button type="submit" class="btn accent">Change password</button></div></form>`);
  window.AccountPages.bindTwoStep();
  document.querySelector("[data-password-form]")?.addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    const submit = form.querySelector("[type=submit]"), errorArea = form.querySelector("[data-password-error]");
    if (data.get("new_password") !== data.get("confirm_password")) {
      errorArea.textContent = "The new passwords do not match.";
      form.elements.confirm_password.focus();
      return;
    }
    errorArea.textContent = "";
    submit.disabled = true;
    try {
      const result = await api("/api/auth/change-password", { method: "POST", body: {
        current_password: data.get("current_password"), new_password: data.get("new_password"),
      } });
      if (!result.password_changed || !result.signed_out) throw new Error("Password change could not be confirmed.");
      closeModal();
      state.selectedOrder = null;
      renderOwnerLogin("Password changed. Sign in with your new password.", true);
    } catch (error) {
      submit.disabled = false;
      errorArea.textContent = error.message;
    }
  });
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

async function refreshNotifications() {
  if (!state.owner?.shop || !ownerCan("orders.view")) return;
  const ctx = viewContext("notifications");
  try {
    const result = await api("/api/admin/notifications");
    if (!viewCurrent(ctx)) return;
    state.notifications = result.notifications || [];
    const unread = state.notifications.filter((item) => !item.read_at).length;
    const badge = document.querySelector("[data-unread-count]");
    if (badge) badge.textContent = unread ? String(unread) : "";
    window.AccountPages.announce(window.AccountPages.freshAlerts(state.notifications, state.owner.shop.slug));
  } catch {}
}

async function showNotifications() {
  const ctx = viewContext("notification-dialog");
  if (!state.owner?.shop) { toast("Select a shop to view its notifications."); return; }
  try {
    const result = await api("/api/admin/notifications"); if (!viewCurrent(ctx)) return; state.notifications = result.notifications || [];
    const content = result.notifications.length ? result.notifications.map((item) => `<article class="agent-card"><div class="agent-card-head"><strong>${esc(item.title)}</strong>${item.read_at ? "" : `<span class="status-badge pending">New</span>`}</div><p>${esc(item.message)}</p><small class="micro">${esc(dateTime(item.created_at))}</small>${!item.read_at ? `<button class="btn subtle small" data-read-notification="${esc(item.id)}">Mark read</button>` : ""}</article>`).join("") : emptyState("No notifications", "Shop updates will appear here.");
    const unread = state.notifications.some(item => !item.read_at);
    showModal("Shop notifications", `<div class="alert-tools"><label class="checkbox-line"><input type="checkbox" data-sound ${window.AccountPages.soundOn() ? "checked" : ""}> Play a sound for new orders</label>${unread ? '<button type="button" class="btn subtle small" data-read-all>Mark all read</button>' : ""}</div>${content}`);
    document.querySelector("[data-sound]").addEventListener("change", event => window.AccountPages.setSound(event.target.checked));
    document.querySelector("[data-read-all]")?.addEventListener("click", async () => {
      try { await api("/api/admin/notifications/read-all", { method: "POST", body: {} }); await showNotifications(); await refreshNotifications(); }
      catch (error) { toast(error.message, "error"); }
    });
    document.querySelectorAll("[data-read-notification]").forEach((button) => button.addEventListener("click", async () => {
      try { await api(`/api/admin/notifications/${button.dataset.readNotification}/read`, { method: "POST", body: {} }); await showNotifications(); await refreshNotifications(); }
      catch (error) { toast(error.message, "error"); }
    }));
  } catch (error) { toast(error.message, "error"); }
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
    void renderTrackingPage();
    clearInterval(state.trackPoll);
    state.trackPoll = setInterval(() => { if (!document.hidden && !state.trackBusy && !state.payPending && !state.paymentUnknown && !document.querySelector("[data-upi-paid] input")?.value && !document.activeElement?.closest("input,button,a,textarea,select") && !document.querySelector("[data-open-track]")) void renderTrackingPage(); }, 15000);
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
