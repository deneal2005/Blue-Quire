"use strict";

// The shop workspace: orders, queue, payments, settings, staff and alerts.
// Loaded before app.js on staff pages only, so customers never download it.
// It uses app.js's shared helpers at run time.
const OWNER_NAV = [
  ["overview", "Overview"], ["orders", "Orders"], ["queue", "Print queue"],
  ["payments", "Payments & reports"], ["settings", "Shop settings"],
  ["agent", "Printers & Agents"], ["staff", "Staff access"], ["billing", "Plan & usage"],
];
const ORDER_STATUSES = ["payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents", "ready_for_printing",
  "printing", "partially_completed", "ready_for_collection", "completed", "cancelled", "failed"];
const STAFF_PERMISSIONS = ["orders.view", "orders.download", "orders.manage", "printing.approve",
  "payments.manage", "reports.view", "prices.manage", "settings.manage", "staff.manage"];
const VIEW_PERMISSIONS = { overview: ["orders.view"], orders: ["orders.view"], queue: ["orders.view"],
  payments: ["reports.view"], settings: ["settings.manage", "prices.manage"], agent: ["printing.approve", "settings.manage"], staff: ["staff.manage"], billing: ["settings.manage"] };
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
    agent: ["Printers & Automation", "Auto-detect connected B&W and color drivers, set routing rules, and manage Print Agents."],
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
  const mobileLabels = { overview: "Overview", orders: "Orders", queue: "Queue", payments: "Payments", settings: "Settings", agent: "Printers", staff: "Staff", billing: "Plan", platform: "Platform" };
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
    state.ownerFilters = cleanOrderFilters(); state.paymentOffset = 0;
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
    const payNote = o.payment_claimed
      ? (o.payment_reference ? `Verify UPI · ${o.payment_reference}` : "Check UPI payment")
      : (o.payment_method === "counter" && o.status === "awaiting_payment" ? "Cash pending" : pretty(o.payment_status));
    return `<li><button type="button" data-ticket-open="${esc(o.id)}" class="counter-ticket" aria-label="Open order ${esc(o.ticket)}">
      <span class="ticket-ident"><strong>${esc(o.ticket)}</strong><small>${esc(o.customer_name || "Walk-in customer")}${!summary && o.customer_phone ? " · " + esc(o.customer_phone) : ""}</small></span>
      <span class="ticket-timing"><small>${esc(dateTime(o.created_at))} IST</small>${count ? `<small>${esc(count)}</small>` : ""}</span>
      <span class="ticket-state"><span class="status-badge ${esc(o.status)}">${esc(orderStateLabel(o.status))}</span></span>
      <span class="ticket-value"><strong>${esc(amount)}</strong><small>${esc(payNote)}</small></span><span class="ticket-chevron" aria-hidden="true">›</span>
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
  if (!s || (s.profile && s.prices && s.payments && s.printers && s.approved && d.total_orders)) return "";
  const steps = [
    [s.profile, "Add your address and phone", "Customers see these on your order page.", "profile", "Add details"],
    [s.prices, "Set your prices", "Every quote is worked out from these.", "pricing", "Set prices"],
    [s.upi, "Add your UPI ID", "Get paid before customers arrive. Skip this if you only take cash.", "general", "Add UPI"],
    [s.printers, "Set up your printers", "Auto-detect connected B&W and color drivers or add printers manually.", "printers", "Configure printers"],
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
  const printerRoutingNote = ownerCan("printing.approve")
    ? (d.printer_summary ? `<small class="floor-printer-summary">${esc(d.printer_summary)}${d.automatic_enabled ? " · Auto-route on" : ""}</small>` : (d.printers_configured === 0 ? `<small class="floor-printer-summary">No B&amp;W or color printers configured yet.</small>` : ""))
    : "";
  const recentSection = recent === null ? `<div class="inline-fetch-error" role="status"><strong>Tickets couldn’t load</strong><span>Other overview totals are still available.</span><button class="btn secondary small" type="button" data-retry-overview>Try again</button></div>`
    : recent.length ? counterTicketRows(recent, true) : emptyState("No tickets yet", "Customer tickets will appear here as orders arrive.");
  const geofenceStrip = (d.geofence && ownerCan("settings.manage"))
    ? `<section class="geofence-strip" aria-label="Counter radius ordering control"><div><strong>${d.geofence.enabled ? `Counter-only lock ON · ${periodCount(d.geofence.radius_meters)}m radius` : d.geofence.configured ? "Away orders OPEN · any distance" : "Geofence not configured yet"}</strong><small>${d.geofence.enabled ? "Only customers physically near the shop counter can submit requests." : d.geofence.configured ? "Customers can submit orders from anywhere right now. Enable lock during counter rush." : "Set your shop GPS coordinates in Customer orders to lock ordering to your counter radius."}</small></div>${d.geofence.configured ? `<button type="button" class="btn ${d.geofence.enabled ? "secondary" : "accent"} small" data-toggle-geofence="${d.geofence.enabled ? "false" : "true"}">${d.geofence.enabled ? "Accept away orders (Unlock)" : `Limit to ${d.geofence.radius_meters}m counter`}</button>` : `<button type="button" class="btn secondary small" data-setup="general">Set shop GPS</button>`}</section>`
    : "";
  const queuePill = d.queue ? `<small class="floor-printer-summary">Queue line: ${periodCount(d.queue.active_orders)} active · ${d.queue.printer_state === "printing" ? `Printing ${esc(d.queue.currently_printing_ticket || "now")}` : esc(pretty(d.queue.printer_state))}</small>` : "";
  return `<div class="counter-board">${setupChecklist(d)}<section class="shift-brief" aria-labelledby="shift-title"><div class="brief-meta"><span>${icon("shop")} Counter brief</span><span>${esc(date)}</span></div><div class="brief-main"><div><h2 id="shift-title">${esc(focus.copy[0])}</h2><p>${esc(focus.copy[1])}</p></div>${a}</div></section>
    ${geofenceStrip}
    <dl class="counter-metrics" aria-label="Key shop measures">${metrics.map(m => counterMetric(...m)).join("")}</dl>${d.plan_usage ? planUsageStrip(d.plan_usage) : ""}
    <div class="counter-columns"><section class="surface counter-panel" aria-labelledby="lane-title"><div class="counter-panel-head"><div><span class="counter-kicker">Work by stage</span><h2 id="lane-title">Action inbox</h2><p>Open a stage to see its tickets across all dates.</p></div></div><div class="lane-stack">${actionList}</div></section>
    <section class="surface counter-panel" aria-labelledby="recent-title"><div class="counter-panel-head"><div><span class="counter-kicker">Ticket register</span><h2 id="recent-title">Recent orders</h2><p>Newest submissions first.</p></div><button type="button" class="counter-link" data-order-lane="">All orders ${icon("arrow")}</button></div>${recentSection}</section></div>
    <section aria-labelledby="floor-title" class="surface counter-panel counter-floor"><div class="counter-panel-head"><div><span class="counter-kicker">On the floor</span><h2 id="floor-title">Print production</h2></div><button type="button" class="counter-link" data-counter-view="queue">Print queue ${icon("arrow")}</button></div><dl class="floor-facts">
    <div><dt>Printed sides</dt><dd>${periodCount(d.printed?.printed_sides)}</dd><small>Confirmed jobs · all dates</small></div><div><dt>Physical sheets</dt><dd>${periodCount(d.printed?.physical_sheets)}</dd><small>Includes copies and duplex · all dates</small></div><div><dt>Printer connections</dt><dd class="printer-pulse">${esc(printerDetail)}</dd>${printerRoutingNote}${queuePill}${ownerCan("printing.approve") ? '<button class="counter-link" type="button" data-counter-view="agent">View Print Agents</button>' : '<small>Manual printing does not require an agent.</small>'}</div></dl></section>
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
  document.querySelectorAll("[data-toggle-geofence]").forEach(b => b.addEventListener("click", async () => {
    const nextEnabled = b.dataset.toggleGeofence === "true";
    b.disabled = true;
    try {
      await api("/api/admin/geofence", { method: "POST", body: { enabled: nextEnabled } });
      toast(nextEnabled ? "Counter-only radius lock enabled." : "Away orders enabled — customers can order from anywhere.", "success");
      await loadOverview();
    } catch (error) { b.disabled = false; toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-order-lane]").forEach(b => b.addEventListener("click", () => openOrderLane(b.dataset.orderLane)));
  document.querySelectorAll("[data-counter-view]").forEach(b => b.addEventListener("click", () => setOwnerView(b.dataset.counterView)));
  document.querySelectorAll("[data-setup]").forEach(b => b.addEventListener("click", () => {
    if (b.dataset.setup === "poster") return void window.AccountPages.showPoster();
    if (b.dataset.setup === "printers") return void setOwnerView("agent");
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
  // Only the newest search matters. An older one still on its way is dropped.
  state.orderLoad?.abort();
  const load = state.orderLoad = new AbortController();
  let result;
  try { result = await api(`/api/admin/orders?${params}`, { signal: load.signal }); }
  catch (error) { if (load.signal.aborted) return; throw error; }
  if (!viewCurrent(ctx) || state.selectedOrder || JSON.stringify(filters) !== JSON.stringify(state.ownerFilters)) return;
  const typing = document.activeElement?.matches('[data-filter="search"]') ? document.activeElement : null;
  const typed = typing && { text: typing.value, caret: typing.selectionStart };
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
  if (typed) {
    form.elements.search.value = typed.text;
    form.elements.search.focus({ preventScroll: true });
    form.elements.search.setSelectionRange(typed.caret, typed.caret);
  }
  const details = document.querySelector("[data-filter-details]");
  details.addEventListener("toggle", () => { state.orderFiltersExpanded = details.open; });
  const refresh = async (button, focusResults = true) => {
    if (button) button.disabled = true;
    const currentEpoch = state.viewEpoch, expectedFilters = JSON.stringify(state.ownerFilters);
    await loadOwnerView();
    if (state.viewEpoch === currentEpoch && state.ownerView === "orders" && !state.selectedOrder && JSON.stringify(state.ownerFilters) === expectedFilters && focusResults) document.querySelector("[data-register-result]")?.focus({ preventScroll: true });
  };
  const applyForm = (button, preferredStatus, focusResults = true) => {
    clearTimeout(state.orderSearchTimer);
    const fields = new FormData(form);
    const from = fields.get("from") || "", to = fields.get("to") || "";
    if (from && to && from > to) {
      details.open = true; form.elements.to.setCustomValidity("Choose an end date on or after the start date."); form.elements.to.reportValidity(); return;
    }
    state.ownerFilters = { search: String(fields.get("search") || "").trim(), status: preferredStatus ?? fields.get("status") ?? "",
      payment_status: fields.get("payment_status") || "", from, to, offset: 0 };
    void refresh(button, focusResults);
  };
  // Search as you type, once typing pauses. The timer outlives a repaint, so it reads the form on screen.
  form.elements.search.addEventListener("input", () => {
    clearTimeout(state.orderSearchTimer);
    state.orderSearchTimer = setTimeout(() => { if (form.isConnected) applyForm(null, undefined, false); else document.querySelector('[data-filter="search"]')?.dispatchEvent(new Event("input")); }, 350);
  });
  ["from", "to"].forEach(k => form.elements[k].addEventListener("input", () => form.elements.to.setCustomValidity("")));
  form.addEventListener("submit", event => { event.preventDefault(); applyForm(event.submitter); });
  document.querySelectorAll("[data-quick-stage]").forEach(b => b.addEventListener("click", () => applyForm(b, b.dataset.quickStage)));
  document.querySelector("[data-clear-filters]")?.addEventListener("click", e => { state.ownerFilters = cleanOrderFilters(); void refresh(e.currentTarget); });
  document.querySelectorAll("[data-page]").forEach(b => b.addEventListener("click", () => { state.ownerFilters.offset = Math.max(0, result.offset + (b.dataset.page === "next" ? 25 : -25)); void refresh(b); }));
}

function openOrder(orderId) {
  clearTimeout(state.orderSearchTimer);
  if (state.ownerView !== "orders") { state.ownerView = "orders"; updateOwnerViewChrome(); }
  state.orderPrinterOverrides = {};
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
  const printerChoices = order.available_printers || order.configured_printers || [];
  const roleTag = (role) => role === "bw" ? "B&W" : role === "color" ? "Color" : "Color + B&W";
  const printable = order.payment_status === "paid" && order.status !== "cancelled" && order.documents.length > 0 && !order.documents.some(d => d.file_available === false) && !order.print_jobs.some(j => !["completed","failed","cancelled"].includes(j.status));
  const overridesMap = (state.orderPrinterOverrides ||= {});
  const docs = order.documents.map((doc) => {
    const settings = doc.settings || {};
    const opts = `${esc(pretty(settings.color))}, ${esc(pretty(settings.sides))}, ${esc(settings.paper_size)}, ${esc(settings.copies)} ${settings.copies === 1 ? "copy" : "copies"}, ${esc(settings.page_selection || "all pages")}, ${perSheetLabel(settings)}`;
    const hasCompleted = order.print_jobs.some(j => j.document_id === doc.id && j.status === "completed");
    const picked = overridesMap[doc.id] || "";
    const routeText = doc.recommended_printer
      ? `Auto printer: ${doc.recommended_printer}${doc.routing_reason ? ` (${doc.routing_reason})` : ""}`
      : (doc.routing_reason || "");
    const picker = printable && order.automatic_printing_enabled === true && !hasCompleted && printerChoices.length
      ? `<label class="inline-printer-pick"><span>Printer</span><select data-doc-printer="${esc(doc.id)}" aria-label="Select printer for ${esc(doc.original_name)}"><option value="">Auto (${esc(doc.recommended_printer || "Match at print")})</option>${printerChoices.map(p => `<option value="${esc(p.name)}" ${picked === p.name ? "selected" : ""}>${esc(p.display_name || p.name)} (${roleTag(p.role)})</option>`).join("")}</select></label>`
      : "";
    return `<div class="doc-row"><span class="file-type">${esc(doc.mime_type.split("/").pop().toUpperCase())}</span><div class="doc-row-main"><strong title="${esc(doc.original_name)}">${esc(doc.original_name)}</strong><small>${doc.page_count ?? "?"} pages, ${sizeLabel(doc.size_bytes)}, ${opts}</small><small class="${bindingRequired(settings) ? "binding-required" : "finishing-summary"}">${esc(finishingLabel(settings))}</small>${routeText ? `<small class="printer-route-note ${doc.routing_warning ? "warning" : ""}">${esc(routeText)}</small>` : ""}${picker}</div>
      ${doc.file_available === false ? '<small class="micro">File expired under shop retention.</small>' : `<button class="btn secondary small" data-doc-preview="${esc(doc.id)}">Preview</button><button class="btn secondary small" data-doc-download="${esc(doc.id)}">${settings.pages_per_sheet ? "Print PDF" : "Download"}</button><button class="btn subtle small" data-doc-original="${esc(doc.id)}">Original</button>`}</div>`;
  }).join("");
  const payable = Object.values(order.available_payment_methods || {}).some(Boolean);
  const pageReview = order.status === "payment_verification" ? `<section class="surface detail-section"><h2>Verify pages and confirm the price</h2><p class="micro">Enter the page count you checked. The server will recalculate the order total and notify the customer before payment.</p>
    <form class="settings-form" data-page-review>${order.documents.filter((doc) => doc.needs_review).map((doc) => `<label class="field"><span>${esc(doc.original_name)}, verify page count</span><input data-review-pages="${esc(doc.id)}" type="number" min="1" max="${state.settings?.general?.max_pages || 5000}" required></label>`).join("")}
    <label class="field"><span>Customer payment method</span><select name="payment_method" required>${order.available_payment_methods?.counter ? `<option value="counter">Pay at the counter</option>` : ""}${order.available_payment_methods?.upi ? `<option value="upi">Pay by UPI</option>` : ""}${order.available_payment_methods?.razorpay ? `<option value="razorpay">Pay online using Razorpay</option>` : ""}</select></label>
    <button class="btn" type="submit" ${payable ? "" : "disabled"}>Confirm count and final price</button></form>
    ${payable ? "" : ownerNotice("Turn on counter or UPI payment in Customer orders settings before confirming a price.", "error")}</section>` : "";
  const needsBinding = job => bindingRequired(order.documents.find(doc => doc.id === job.document_id)?.settings);
  const jobs = order.print_jobs.length ? order.print_jobs.map((job) => {
    const jobPrinter = job.target_printer || job.predicted_printer || "";
    const jobPrinterControl = job.method === "automatic" && ["queued", "paused"].includes(job.status) && ownerCan("printing.approve") && printerChoices.length
      ? `<select class="job-printer-select" data-job-printer-change="${esc(job.id)}" aria-label="Change printer for ${esc(job.original_name)}"><option value="" ${!job.target_printer ? "selected" : ""}>Auto (${esc(job.predicted_printer || "Match on claim")})</option>${printerChoices.map(p => `<option value="${esc(p.name)}" ${job.target_printer === p.name ? "selected" : ""}>${esc(p.display_name || p.name)} (${roleTag(p.role)})</option>`).join("")}</select>`
      : "";
    return `<div class="job-row"><span class="file-type">${job.method === "manual" ? "MAN" : "AUTO"}</span><div class="job-row-main"><strong>${esc(job.original_name)}</strong><small>${esc(job.method)}${jobPrinter ? ` · Printer: ${esc(jobPrinter)}` : ""}, ${esc(job.error_message || job.status)}, attempt ${job.attempts + 1}</small>${job.routing_reason ? `<small class="micro">${esc(job.routing_reason)}</small>` : ""}${needsBinding(job) ? '<small class="binding-required">Binding required before completion</small>' : ""}</div>${jobPrinterControl}${statusBadge(job.status)}
    ${job.status === "queued" && job.method === "manual" ? `<button class="btn secondary small" data-manual-start="${job.id}">Mark printing</button>` : ""}
    ${["printing", "queued"].includes(job.status) && job.method === "manual" ? `<button class="btn secondary small" data-manual-done="${job.id}" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Mark printed"}</button>` : ""}
    ${job.status === "failed" ? `<button class="btn secondary small" data-retry-method="${job.method}" data-retry-job="${job.id}">Retry ${job.method}</button>` : ""}
    ${job.method === "automatic" && job.status === "submitting" ? `<button class="btn secondary small" data-resolve-job="${job.id}" data-resolve-result="printed" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Confirm printed"}</button><button class="btn secondary small" data-resolve-job="${job.id}" data-resolve-result="not_printed">Confirm not printed</button>` : ""}
    ${job.method === "automatic" && ["submitted", "spooler_reported"].includes(job.status) ? `<button class="btn secondary small" data-confirm-job="${job.id}" data-binding-required="${needsBinding(job)}">${needsBinding(job) ? "Confirm printed &amp; bound" : "Confirm physical print"}</button>` : ""}</div>`;
  }).join("") : emptyState("No print jobs", "Create manual jobs now or approve this order for the paired Print Agent.");
  const statuses = permittedTicketStages(order).map(status => `<option value="${status}">${esc(orderStateLabel(status))}</option>`).join("");
  const jobsStarted = order.print_jobs.some((job) => ["claimed", "downloading", "submitting", "submitted", "spooler_reported", "printing", "completed"].includes(job.status));
  const canCancel = ["payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents", "ready_for_printing", "failed"].includes(order.status) && !jobsStarted;
  const pendingPay = order.status === "awaiting_payment" && order.payments.find(payment => payment.status === "pending" && payment.provider === "counter");
  const claim = pendingPay?.claimed_at ? pendingPay : null;
  const awaitingCounterOrUpi = ["counter", "upi"].includes(order.payment_method) && order.status === "awaiting_payment" && order.payment_status === "pending";
  const canAcceptCounter = awaitingCounterOrUpi && ownerCan("payments.manage");
  const chat = window.AccountPages.whatsappUrl(order.customer_phone, `${state.owner.shop.name}: ${{ completed: "your prints are ready to collect.", ready_for_collection: "your prints are ready to collect.", awaiting_payment: `your order total is ${money(order.total_paise)}. Please pay so we can start printing.`, cancelled: "your print order was cancelled." }[order.status] || "we have a question about your print order."} Ticket ${order.ticket}.`);
  ownerContent(`<div class="detail-actions"><button class="btn subtle small" data-back-orders>Back to results</button><button class="btn secondary small" data-refresh-order>Refresh ticket</button></div>
    <div class="order-detail"><div><section class="surface detail-section"><div class="admin-panel-head"><div><h2>${esc(order.ticket)}</h2></div>${statusBadge(order.status)}</div>
      <dl class="detail-kv"><dt>Customer</dt><dd>${esc(order.customer_name || "Walk-in customer")}</dd><dt>Phone</dt><dd>${esc(order.customer_phone || "Not provided")}</dd><dt>Created</dt><dd>${esc(dateTime(order.created_at))}</dd><dt>Payment</dt><dd>${statusBadge(order.payment_status)}, ${esc(order.payment_method === "upi" ? "UPI" : pretty(order.payment_method))}</dd><dt>Order total</dt><dd>${order.status === "payment_verification" ? "Awaiting page review" : periodMoney(order.total_paise)}</dd>${order.plan_usage ? `<dt>Counts in your plan as</dt><dd>1 order, ${countOf(order.plan_usage.pages, "page")}</dd>` : ""}</dl>
      ${pendingPay?.verification_note ? `<div class="notice error" role="status"><span><strong>Verification note:</strong> ${esc(pendingPay.verification_note)}</span></div>` : ""}
      ${claim ? `<div class="notice" role="status"><span><strong>UPI payment submitted:</strong> Customer says they paid <strong>${money(claim.amount_paise)}</strong> by UPI${claim.customer_reference ? `, UTR <code>${esc(claim.customer_reference)}</code>` : " (no UTR provided)"}. Check your UPI app before accepting.</span></div>` : (awaitingCounterOrUpi && order.payment_method === "counter" ? `<div class="notice" role="status"><span><strong>Cash at counter (Pending):</strong> Keep on hold until the customer pays full <strong>${money(order.total_paise)}</strong> cash, then accept to start printing.</span></div>` : "")}
      ${canAcceptCounter && order.payment_method === "upi" ? `<div class="action-row"><label class="field"><span>Verified UPI UTR / Reference <span class="micro">(optional if already visible)</span></span><input id="owner-utr-input" maxlength="40" autocomplete="off" spellcheck="false" value="${esc(claim?.customer_reference || "")}" placeholder="Enter or confirm 6–40 char UTR"></label></div>` : ""}
      <div class="detail-actions">${canAcceptCounter ? (order.payment_method === "upi"
        ? `<button class="btn accent" data-counter-verify="upi">Verify UPI &amp; Send Print</button><button class="btn secondary" data-counter-paid="upi">Verify UPI Only</button><button class="btn secondary" data-counter-verify="cash">Paid Cash &amp; Print</button>${claim ? `<button class="btn danger small" data-reject-claim>Reject Claim</button>` : ""}`
        : `<button class="btn accent" data-counter-verify="cash">Full Cash Received — Accept &amp; Print</button><button class="btn secondary" data-counter-paid="cash">Mark Cash Paid Only</button><button class="btn secondary" data-counter-verify="upi">Paid UPI &amp; Print</button>`) : ""}
        ${chat ? `<a class="btn secondary" href="${esc(chat)}" target="_blank" rel="noopener">Message on WhatsApp</a>` : ""}
        ${printable && order.documents.some(d => !order.print_jobs.some(j => j.document_id === d.id && j.status === "completed")) ? `<button class="btn" data-create-print="manual" data-confirm-reprint="false" data-confirm-retry="${order.print_jobs.some(job => job.status === "failed")}">Create manual print jobs</button>${order.automatic_printing_enabled === true ? `<button class="btn secondary" data-create-print="automatic" data-confirm-reprint="false" data-confirm-retry="${order.print_jobs.some(job => job.status === "failed")}">Approve automatic jobs</button>` : ""}` : ""}
        ${printable && order.print_jobs.some(job => job.status === "completed") ? `<button class="btn secondary small" data-create-print="manual" data-confirm-reprint="true">Request intentional reprint</button>` : ""}
        ${canCancel ? `<button class="btn danger small" data-cancel-order>Cancel order</button>` : ""}</div>
      <div class="detail-section"><h2>Uploaded documents</h2>${docs || emptyState("Documents unavailable", "No documents are attached to this order.")}</div>
      </section>${pageReview}<section class="surface detail-section"><h2>Print jobs</h2>${jobs}</section>
      <section class="surface detail-section"><h2>Order progress</h2>${statuses && ownerCan("orders.manage") ? `<form class="action-row" data-order-status><label class="field"><span class="sr-only">Status</span><select name="status" required><option value="">Choose next stage</option>${statuses}</select></label><button class="btn secondary" type="submit">Update status</button></form>` : '<p class="micro">No manual stage change is available for this ticket and account.</p>'}</section></div>
      <aside><section class="surface detail-section"><h2>Payment history</h2>${order.payments.length ? order.payments.map((payment) => `<div class="job-row"><div class="job-row-main"><strong>${esc(receivedBy(payment))}, ${money(payment.amount_paise)}</strong><small>${esc(payment.provider_payment_id || payment.provider_order_id || payment.customer_reference || "Confirmed by staff")}${payment.verified_by ? ` · ${esc(payment.verified_by)}` : ""}, ${esc(dateTime(payment.created_at))}</small></div>${statusBadge(payment.status)}</div>`).join("") : `<p class="micro">No payment event is recorded yet.</p>`}
      ${order.payment_status === "paid" ? `<button class="btn secondary small" data-refund-order>Issue or record refund</button>` : ""}</section>
      <section class="surface detail-section"><h2>Ticket price breakdown</h2>${priceReceipt(order.pricing_snapshot)}</section></aside></div>`);
  document.querySelector("[data-back-orders]")?.addEventListener("click", () => { state.selectedOrder = null; void loadOwnerView(); });
  document.querySelector("[data-refresh-order]")?.addEventListener("click", () => void loadOwnerView());
  document.querySelectorAll("[data-doc-printer]").forEach((select) => select.addEventListener("change", () => {
    const map = (state.orderPrinterOverrides ||= {});
    if (select.value) map[select.dataset.docPrinter] = select.value;
    else delete map[select.dataset.docPrinter];
  }));
  document.querySelectorAll("[data-job-printer-change]").forEach((select) => select.addEventListener("change", () => {
    void mutateOrder(`/api/admin/print-jobs/${select.dataset.jobPrinterChange}/printer`, "POST", { printer: select.value || null }, select.value ? `Printer set to ${select.value}.` : "Printer returned to automatic routing.");
  }));
  const readOwnerUtr = () => (document.getElementById("owner-utr-input")?.value || "").trim() || undefined;
  document.querySelectorAll("[data-counter-verify]").forEach(button => button.addEventListener("click", () => {
    const method = button.dataset.counterVerify;
    const msg = method === "upi"
      ? `Verify ${money(order.total_paise)} arrived in your UPI app? This confirms payment and sends the print request.`
      : `Confirm you received full cash (${money(order.total_paise)}) from the customer? This accepts the request and sends it to print.`;
    if (!confirm(msg)) return;
    void mutateOrder(`/api/admin/orders/${orderId}/counter-payment`, "POST",
      { method, reference: readOwnerUtr(), accept_and_print: true },
      method === "upi" ? "UPI verified & print request sent." : "Cash accepted & print request sent.");
  }));
  document.querySelectorAll("[data-counter-paid]").forEach(button => button.addEventListener("click", () => {
    if (button.dataset.counterPaid === "upi" && !confirm(`Is ${money(order.total_paise)} in your UPI account? Only confirm after you have seen it in your own UPI app.`)) return;
    void mutateOrder(`/api/admin/orders/${orderId}/counter-payment`, "POST", { method: button.dataset.counterPaid, reference: readOwnerUtr() }, "Payment recorded.");
  }));
  document.querySelector("[data-reject-claim]")?.addEventListener("click", () => {
    const reason = prompt("Reject UPI claim and ask customer to check UTR or pay cash? Reason (optional):", "Payment could not be found in shop UPI app. Check your UTR or pay cash.");
    if (reason === null) return;
    void mutateOrder(`/api/admin/orders/${orderId}/payment-reject`, "POST", { reason }, "UPI claim rejected.");
  });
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
    const overrides = method === "automatic" && Object.keys(state.orderPrinterOverrides || {}).length ? state.orderPrinterOverrides : undefined;
    const result = await api(`/api/admin/orders/${orderId}/print-jobs`, { method: "POST", body: { method, confirm_risk: method === "automatic", confirm_reprint: reprintConfirmed, confirm_retry: retryConfirmed, printer_overrides: overrides } });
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
  state.queueInventory = result.jobs || [];
  renderJobWorklist(state.queueInventory);
}
function renderJobWorklist(inventory) {
  const selected = state.queueFilter;
  const jobs = inventory.filter(job => jobInGroup(job, selected));
  const body = jobs.length ? jobs.map(job => {
    const printerLabel = job.target_printer || job.effective_printer || "";
    return `<tr><td data-cell="Ticket"><button class="table-link" data-open-order="${esc(job.order_id)}">${esc(job.ticket)}</button><div class="table-secondary">${esc(dateTime(job.created_at))} IST</div></td>
    <td data-cell="Document"><span class="table-primary">${esc(job.original_name)}</span><div class="table-secondary">${esc(job.page_count ?? "?")} source pages · ${esc(pretty(job.settings.color))} · ${esc(pretty(job.settings.sides))} · ${esc(job.settings.paper_size)} · ${esc(job.settings.copies)} copies</div><div class="${bindingRequired(job.settings) ? "binding-required" : "table-secondary"}">${esc(finishingLabel(job.settings))}</div></td>
    <td data-cell="Payment">${statusBadge(job.payment_status)}</td><td data-cell="Job state">${statusBadge(job.status)}<div class="table-secondary">${esc(job.method)}${printerLabel ? ` · ${esc(printerLabel)}` : job.method === "automatic" ? " · Auto-match" : ""}${job.status === "queued" ? ` · Priority ${esc(job.priority ?? 0)}` : ""}</div>${job.routing_reason ? `<div class="table-secondary" title="${esc(job.routing_reason)}">${esc(job.routing_reason)}</div>` : ""}</td>
    <td data-cell="Actions"><div class="detail-actions">${job.status === "queued" ? `<button class="btn secondary small" data-queue-action="pause" data-job="${job.id}">Pause</button>` : ""}${job.status === "paused" ? `<button class="btn secondary small" data-queue-action="resume" data-job="${job.id}">Resume</button>` : ""}
      ${["queued", "paused"].includes(job.status) ? `<button class="btn subtle small" data-priority="-1" data-job="${job.id}" aria-label="Lower priority">↓</button><button class="btn subtle small" data-priority="1" data-job="${job.id}" aria-label="Raise priority">↑</button><button class="btn danger small" data-queue-action="cancel" data-job="${job.id}">Cancel job</button>` : ""}
      ${job.method === "automatic" && job.status === "failed" ? `<button class="btn secondary small" data-fallback="${job.order_id}">Move to manual</button>` : ""}
      ${job.method === "manual" && job.status === "queued" ? `<button class="btn secondary small" data-manual-start="${job.id}">Start manual</button>` : ""}
      ${job.method === "manual" && ["queued", "printing"].includes(job.status) ? `<button class="btn secondary small" data-manual-done="${job.id}" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Confirm printed &amp; bound" : "Confirm printed"}</button>` : ""}
      ${job.method === "automatic" && job.status === "submitting" ? `<button class="btn secondary small" data-resolve-queue="${job.id}" data-result="printed" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Printed &amp; bound" : "Printed"}</button><button class="btn secondary small" data-resolve-queue="${job.id}" data-result="not_printed">Not printed</button>` : ""}
    </div></td></tr>`;
  }).join("") : "";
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
  const size = 50, offset = state.paymentOffset || 0;
  const result = await api(`/api/admin/payments?limit=${size}&offset=${offset}`);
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
  const canVerify = ownerCan("payments.manage");
  const pendingOrders = result.pending_orders || [];
  const pendingRows = pendingOrders.map((po) => {
    const modeNote = po.payment_method === "upi"
      ? (po.claimed_at
        ? `UPI claimed${po.customer_reference ? ` · UTR ${esc(po.customer_reference)}` : ""} (${esc(dateTime(po.claimed_at))})`
        : "Waiting for customer UPI payment")
      : "Cash at counter — stays Pending until full cash received";
    const verifyMethod = po.payment_method === "upi" ? "upi" : "cash";
    const actionBtn = canVerify
      ? (verifyMethod === "upi"
        ? `<div class="detail-actions"><button class="btn accent small" data-verify-pending="${esc(po.order_id)}" data-verify-method="upi" data-verify-amount="${po.amount_paise}" data-verify-ticket="${esc(po.ticket)}">Verify UPI &amp; Print</button>${po.claimed_at ? `<button class="btn danger small" data-reject-pending="${esc(po.order_id)}" data-reject-ticket="${esc(po.ticket)}">Reject</button>` : ""}</div>`
        : `<button class="btn accent small" data-verify-pending="${esc(po.order_id)}" data-verify-method="cash" data-verify-amount="${po.amount_paise}" data-verify-ticket="${esc(po.ticket)}">Accept Cash &amp; Print</button>`)
      : statusBadge("awaiting_payment");
    return `<tr><td><button class="table-link" data-open-order="${esc(po.order_id)}">${esc(po.ticket)}</button><div class="table-secondary">${esc(po.customer_name || "Walk-in customer")}${po.customer_phone ? ` · ${esc(po.customer_phone)}` : ""}</div></td>
      <td>${esc(modeNote)}${po.verification_note ? `<div class="table-secondary">${esc(po.verification_note)}</div>` : ""}</td><td>${money(po.amount_paise)}</td><td>${actionBtn}</td></tr>`;
  }).join("");
  const paymentRows = result.payments.map((payment) => `<tr><td><button class="table-link" data-open-order="${esc(payment.order_id)}">${esc(payment.ticket)}</button><div class="table-secondary">${esc(payment.customer_name || "Customer")}</div></td>
    <td>${esc(receivedBy(payment))}</td><td>${esc(payment.provider_payment_id || payment.provider_order_id || payment.customer_reference || "—")}${payment.verified_by ? `<div class="table-secondary">Verified: ${esc(payment.verified_by)}</div>` : ""}</td><td>${money(payment.amount_paise)}</td><td>${statusBadge(payment.status)}</td><td>${esc(payment.paid_at ? dateTime(payment.paid_at) : ["paid", "captured"].includes(payment.status) ? "Date unavailable" : "—")}</td>
    <td>${payment.status === "captured" || payment.status === "paid" ? `<button class="btn secondary small" data-refund-payment="${payment.order_id}">Refund</button>` : ""}</td></tr>`).join("");
  const refundRows = result.refunds.map((refund) => `<tr><td><button class="table-link" data-open-order="${esc(refund.order_id)}">${esc(refund.ticket)}</button></td><td>${money(refund.amount_paise)}</td><td>${esc(refund.reason || "—")}</td><td>${esc(refund.provider_refund_id || "Counter refund")}</td><td>${statusBadge(refund.status)}</td><td>${esc(dateTime(refund.created_at))}</td></tr>`).join("");
  ownerContent(`<div class="stats-grid payment-stats">${cards.map(([label, value]) => `<article class="surface stat-card"><div class="stat-top">${esc(label)}</div><div class="stat-value">${esc(value)}</div></article>`).join("")}</div>${financeNotices}
    <section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Pending payment verifications (${pendingOrders.length})</h2><p>UPI claims wait for app verification; cash orders wait until you collect full payment and accept printing.</p></div></div>
    ${pendingOrders.length ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Verification detail</th><th>Amount</th><th>Action</th></tr></thead><tbody>${pendingRows}</tbody></table></div>` : emptyState("No pending verifications", "All submitted UPI claims and counter cash requests are resolved.")}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Payment history</h2><p>Verified gateway captures and staff recorded counter payments.</p></div><div class="detail-actions"><button class="btn secondary small" data-download-report>Orders CSV</button><button class="btn secondary small" data-download-payment-report>Payments CSV</button></div></div>
    ${result.payments.length ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Method</th><th>Transaction reference</th><th>Amount</th><th>State</th><th>Confirmed at</th><th></th></tr></thead><tbody>${paymentRows}</tbody></table></div>` : emptyState("No payments yet", "Verified online and counter collections will appear here.")}
    ${result.total > size || offset ? `<div class="pagination"><span>Showing ${periodCount(offset + (result.payments.length ? 1 : 0))}–${periodCount(offset + result.payments.length)} of ${periodCount(result.total)}</span><div class="detail-actions"><button class="btn secondary small" type="button" data-payment-page="-1" ${offset ? "" : "disabled"}>Newer</button><button class="btn secondary small" type="button" data-payment-page="1" ${offset + size < result.total ? "" : "disabled"}>Older</button></div></div>` : ""}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Refund records</h2><p>Counter refunds are recorded by staff; Razorpay refunds are sent securely from the backend.</p></div></div>${refundRows ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Amount</th><th>Reason</th><th>Provider ref.</th><th>State</th><th>Created</th></tr></thead><tbody>${refundRows}</tbody></table></div>` : emptyState("No refunds", "Refunds and counter adjustments will be recorded here.")}</section>`);
  document.querySelectorAll("[data-open-order]").forEach((button) => button.addEventListener("click", () => { state.ownerView = "orders"; state.selectedOrder = button.dataset.openOrder; updateOwnerViewChrome(); void loadOwnerView(); }));
  document.querySelectorAll("[data-verify-pending]").forEach((button) => button.addEventListener("click", () => {
    const method = button.dataset.verifyMethod, amount = money(Number(button.dataset.verifyAmount || 0)), ticket = button.dataset.verifyTicket || "this ticket";
    const promptMsg = method === "upi"
      ? `Verify ${amount} for ${ticket} arrived in your shop UPI app? This marks it paid and sends the print request.`
      : `Confirm you received full cash (${amount}) for ${ticket}? This accepts the order and sends the print request.`;
    if (!confirm(promptMsg)) return;
    void mutateOrder(`/api/admin/orders/${button.dataset.verifyPending}/counter-payment`, "POST", { method, accept_and_print: true },
      method === "upi" ? `${ticket} UPI verified & print request sent.` : `${ticket} cash accepted & print request sent.`);
  }));
  document.querySelectorAll("[data-reject-pending]").forEach((button) => button.addEventListener("click", () => {
    const ticket = button.dataset.rejectTicket || "this ticket";
    const reason = prompt(`Reject unverified UPI claim for ${ticket}? Reason for customer (optional):`, "Payment could not be matched in the shop UPI app. Check your UTR or pay cash.");
    if (reason === null) return;
    void mutateOrder(`/api/admin/orders/${button.dataset.rejectPending}/payment-reject`, "POST", { reason }, `Payment claim rejected for ${ticket}.`);
  }));
  document.querySelectorAll("[data-refund-payment]").forEach((button) => button.addEventListener("click", async () => {
    const ctx = viewContext("refund-details");
    try {
      const { order } = await api(`/api/admin/orders/${button.dataset.refundPayment}`);
      if (viewCurrent(ctx)) await startRefund(order);
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-payment-page]").forEach(button => button.addEventListener("click", () => {
    button.disabled = true;
    state.paymentOffset = Math.max(0, offset + size * Number(button.dataset.paymentPage));
    void loadOwnerView();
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
  const [response, agents, printers] = await Promise.all([
    api("/api/admin/settings"),
    api("/api/admin/agents").catch(() => ({ agents: [] })),
    api("/api/admin/printers").catch(() => null),
  ]);
  if (!viewCurrent(ctx)) return;
  state.settings = response.settings;
  state.paymentsMeta = response.payments || {};
  state.agents = agents.agents || [];
  if (printers) state.printerData = printers;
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
  const webhookUrl = `${location.origin}/api/public/shops/${encodeURIComponent(state.owner.shop.slug)}/upi-webhook`;
  return `<h2>Customer orders</h2><p>Control uploads and customer checkout for this shop.</p>
    <form class="settings-form" data-save-setting="general"><div class="field-row three"><label class="field"><span>Maximum file size (MB)</span><input name="max_file_mb" type="number" min="1" max="30" value="${(g.max_file_bytes / (1024 * 1024)).toFixed(0)}" required></label>
    <label class="field"><span>Maximum files per order</span><input name="max_files" type="number" min="1" max="30" value="${g.max_files}" required></label><label class="field"><span>Maximum pages per file</span><input name="max_pages" type="number" min="1" max="5000" value="${g.max_pages}" required></label></div>
    <div class="field-row"><label class="field"><span>File retention (days)</span><input name="retention_days" type="number" min="1" max="90" value="${g.retention_days}" required></label><label class="checkbox-line"><input name="cash_allowed" type="checkbox" ${g.cash_allowed ? "checked" : ""}> Allow cash payment at counter (stays pending until accepted)</label></div>
    <label class="field"><span>Your UPI ID</span><input name="upi_id" maxlength="50" autocomplete="off" spellcheck="false" value="${esc(g.upi_id || "")}" placeholder="shopname@okaxis" ${isShopOwner() ? "" : "disabled"}><small class="micro">${isShopOwner() ? "Customers pay this ID directly and Blue Quire takes no share. Print requests start only after UPI verification." : "Only the shop owner can change this."}</small></label>
    <label class="checkbox-line"><input name="require_upi_reference" type="checkbox" ${g.require_upi_reference ? "checked" : ""}> Require customers to enter a 6–40 char UPI transaction / UTR ID before requesting verification</label>
    <label class="field"><span>Automatic UPI verification webhook secret <span class="micro">(optional, owner only)</span></span><input name="upi_webhook_secret" type="password" maxlength="128" autocomplete="new-password" spellcheck="false" value="${esc(g.upi_webhook_secret || "")}" placeholder="${state.paymentsMeta?.upi_webhook_configured && !isShopOwner() ? "Configured by shop owner" : "Optional 16+ char HMAC-SHA256 secret"}" ${isShopOwner() ? "" : "disabled"}><small class="micro">${isShopOwner() ? `Optional: connect your UPI/bank alert forwarder to <code>POST ${esc(webhookUrl)}</code> with header <code>X-UPI-Signature</code> to auto-verify UPI payments and dispatch print jobs immediately.` : "Only the shop owner can view or edit the UPI webhook secret."}</small></label>
    <fieldset class="option-box"><legend>Counter location lock (Geofence)</legend>
      <label class="checkbox-line"><input name="geofence_enabled" type="checkbox" ${g.geofence_enabled ? "checked" : ""}> Limit requests to customers inside the shop counter radius (turn off anytime to accept away orders when the shop is free)</label>
      <div class="field-row three"><label class="field"><span>Allowed radius (meters)</span><input name="geofence_radius_meters" type="number" min="25" max="5000" step="5" value="${Number(g.geofence_radius_meters || 100)}" required></label>
      <label class="field"><span>Shop latitude</span><input name="shop_latitude" type="number" min="-90" max="90" step="any" value="${g.shop_latitude ?? ""}" placeholder="e.g. 28.613900"></label>
      <label class="field"><span>Shop longitude</span><input name="shop_longitude" type="number" min="-180" max="180" step="any" value="${g.shop_longitude ?? ""}" placeholder="e.g. 77.209000"></label></div>
      <div class="detail-actions"><button type="button" class="btn secondary small" data-detect-shop-gps>${icon("pin")} Use current shop GPS</button><span class="micro">Set coordinates while at the counter, or paste decimal latitude/longitude from Google Maps.</span></div>
    </fieldset>
    <fieldset class="option-box"><legend>Supported customer file types</legend><div class="option-grid">${formats.map((format) => `<label class="checkbox-line"><input type="checkbox" name="format" value="${format}" ${g.formats.includes(format) ? "checked" : ""} ${["doc", "docx"].includes(format) && !g.formats.includes(format) ? "disabled title=\"Word uploads are disabled unless explicitly enabled in a non-production environment\"" : ""}> ${format.toUpperCase()}${["doc", "docx"].includes(format) ? ", development only" : ""}</label>`).join("")}</div><p class="micro">Word uploads are disabled in production until an isolated document converter is available. Export Word files to PDF before submitting.</p></fieldset>
    <fieldset class="option-box"><legend>Paper sizes customers can select</legend><div class="option-grid">${sizes.map((size) => `<label class="checkbox-line"><input type="checkbox" name="paper" value="${size}" ${g.enabled_paper_sizes.includes(size) ? "checked" : ""}> ${esc(size)}</label>`).join("")}</div></fieldset>
    <fieldset class="option-box"><legend>Finishing services</legend><p class="micro">Enable binding if your shop can bind each printed copy. Set its per-copy charge under Print prices. Staff must confirm binding is complete before closing those jobs.</p><div class="option-grid">${["binding", "stapling"].map((addon) => `<label class="checkbox-line"><input type="checkbox" name="addon" value="${addon}" ${g.enabled_add_ons.includes(addon) ? "checked" : ""}> ${esc(pretty(addon))}</label>`).join("")}</div></fieldset>
    <div class="action-row"><span class="micro">Currency is INR, time zone is Asia/Kolkata</span><button class="btn" type="submit">Save order settings</button></div></form>`;
}

function printerRoleLabel(role) {
  return role === "bw" ? "B&W only" : role === "color" ? "Color only" : "Color + B&W";
}

function printerRoleBadgeClass(role) {
  return role === "bw" ? "role-bw" : role === "color" ? "role-color" : "role-both";
}

function automationPresetKey(printing) {
  if (!printing?.automatic_enabled) return "manual";
  return printing.manual_approval ? "agent_approve" : "agent_auto";
}

function presetToPrintingFlags(preset) {
  if (preset === "agent_auto") return { mode: "automatic", automatic_enabled: true, manual_approval: false };
  if (preset === "agent_approve") return { mode: "automatic", automatic_enabled: true, manual_approval: true };
  return { mode: "manual", automatic_enabled: false, manual_approval: true };
}

function renderRoutingPreviewStrip(rows) {
  if (!rows || !rows.length) return "";
  return `<div class="routing-preview-grid" aria-label="Auto-routing preview">${rows.map((row) => {
    const ok = row.status === "ready" || row.status === "configured";
    const sub = row.reason || (row.status === "ready" ? "Ready to print" : row.status === "configured" ? "Saved profile (agent offline)" : "Add or configure a matching printer");
    return `<div class="routing-chip ${ok ? "ready" : "missing"}"><span class="routing-chip-label">${esc(row.label)}</span><strong>${esc(row.printer || "Not configured")}</strong><small>${esc(sub)}</small></div>`;
  }).join("")}</div>`;
}

function renderAutomationPresetCards(printing, radioName = "workflow_preset") {
  const current = automationPresetKey(printing);
  const modes = [
    ["manual", "Manual at counter", "Staff print prepared PDFs directly from the order page."],
    ["agent_approve", "Agent + approval", "Owner clicks Approve once; Print Agent auto-picks B&W vs Color."],
    ["agent_auto", "Full auto-route", "Paid orders route immediately to the matching B&W or Color printer."],
  ];
  return `<div class="automation-mode-grid" role="radiogroup" aria-label="Automation workflow mode">${modes.map(([value, title, desc]) =>
    `<label class="mode-card ${current === value ? "selected" : ""}"><input type="radio" name="${esc(radioName)}" value="${value}" ${current === value ? "checked" : ""}><span><strong>${esc(title)}</strong><small>${esc(desc)}</small></span></label>`
  ).join("")}</div>`;
}

function bindModeCards(form, onAdvancedChange = null) {
  if (!form) return;
  const syncCards = () => {
    const picked = form.querySelector('input[type="radio"]:checked')?.value;
    form.querySelectorAll(".mode-card, .role-option").forEach((card) => {
      const input = card.querySelector('input[type="radio"]');
      card.classList.toggle("selected", Boolean(input && input.value === picked));
    });
  };
  form.querySelectorAll(".mode-card input[type='radio'], .role-option input[type='radio']").forEach((radio) => {
    radio.addEventListener("change", () => {
      syncCards();
      if (radio.name === "workflow_preset" && form.elements.automatic_enabled) {
        const flags = presetToPrintingFlags(radio.value);
        if (form.elements.mode) form.elements.mode.value = flags.mode;
        form.elements.automatic_enabled.checked = flags.automatic_enabled;
        if (form.elements.manual_approval) form.elements.manual_approval.checked = flags.manual_approval;
      }
      if (onAdvancedChange) onAdvancedChange("preset");
    });
  });
  ["mode", "automatic_enabled", "manual_approval"].forEach((name) => {
    form.elements[name]?.addEventListener("change", () => {
      if (form.elements.workflow_preset) {
        const derived = automationPresetKey({
          automatic_enabled: form.elements.automatic_enabled?.checked,
          manual_approval: form.elements.manual_approval?.checked,
        });
        const targetRadio = form.querySelector(`input[name="workflow_preset"][value="${derived}"]`);
        if (targetRadio) targetRadio.checked = true;
        syncCards();
      }
      if (onAdvancedChange) onAdvancedChange("advanced");
    });
  });
}

function renderPrinterIssuesBanner(printerData) {
  const issues = printerData?.issue_printers || [];
  if (!issues.length) return "";
  const items = issues.map((item) => `<li><strong>${esc(item.name)}</strong>: ${esc(item.detail)}</li>`).join("");
  return `<div class="notice warning detail-section" role="status"><div><strong>Printer attention needed (automation paused safely for affected trays)</strong><ul class="plain-list">${items}</ul><p class="micro">Unaffected printers keep running. Waiting jobs will failover to healthy backups (if enabled) or resume automatically once paper/hardware is fixed.</p></div></div>`;
}

function renderDetectionBanner() {
  const d = state.lastDetection;
  if (!d) return "";
  return `<div class="notice ${d.detected_count ? "success" : ""} detail-section" data-detection-banner><div><strong>Printer scan result (${esc(d.host_os || "Host")} · ${d.online_agents || 0} online Print Agent${d.online_agents === 1 ? "" : "s"})</strong><p>${esc(d.message)}</p>${d.unconfigured_count && ownerCan("settings.manage") ? `<div class="detail-actions"><button class="btn small" type="button" data-auto-configure>Auto-add ${d.unconfigured_count} detected printer${d.unconfigured_count === 1 ? "" : "s"}</button></div>` : ""}</div></div>`;
}

function renderUnattendedOptions(p) {
  return `<div class="detail-section"><strong>Auto-routing &amp; unattended recovery</strong>
    <label class="checkbox-line"><input name="auto_select_by_driver" type="checkbox" ${p.auto_select_by_driver !== false ? "checked" : ""}> Auto-route each document by B&amp;W vs Color and connected drivers</label>
    <label class="checkbox-line"><input name="auto_retry_on_error" type="checkbox" ${p.auto_retry_on_error !== false ? "checked" : ""}> Auto-retry &amp; recover safely if a printer runs out of paper, disconnects, or restarts before spooling</label>
    <label class="checkbox-line"><input name="fallback_to_color_on_bw_outage" type="checkbox" ${p.fallback_to_color_on_bw_outage ? "checked" : ""}> Failover B&amp;W jobs to Color printer (grayscale) if all B&amp;W printers are out of paper or offline</label>
    <label class="checkbox-line"><input name="auto_complete_unattended" type="checkbox" ${p.auto_complete_unattended ? "checked" : ""}> Unattended completion: automatically mark non-binding orders Ready for Pickup after clean spooler submission</label>
  </div>`;
}

async function runDetectPrinters(button, reloadFn) {
  if (button) button.disabled = true;
  try {
    const res = await api("/api/admin/printers/detect", { method: "POST", body: {} });
    state.printerData = res;
    state.lastDetection = res.detection || null;
    if (res.printing) state.settings = { ...(state.settings || {}), printing: res.printing };
    toast(res.detection?.message || "Printer scan finished.", res.detection?.detected_count ? "success" : "info");
    await reloadFn();
  } catch (error) {
    if (button) button.disabled = false;
    toast(error.message, "error");
  }
}

async function runAutoConfigurePrinters(button, reloadFn) {
  if (button) button.disabled = true;
  try {
    const res = await api("/api/admin/printers/auto-configure", { method: "POST", body: {} });
    const count = Number(res.added || 0);
    toast(count ? `Auto-configured ${count} new printer${count === 1 ? "" : "s"}.` : "Synced connected printer profiles.", "success");
    await reloadFn();
  } catch (error) {
    if (button) button.disabled = false;
    toast(error.message, "error");
  }
}

function renderPrintingSettings() {
  const p = state.settings.printing;
  const configured = state.printerData?.printers || [];
  const printers = [...new Set([...configured.map((item) => item.name), ...state.agents.flatMap((agent) => (agent.printers || []).map((printer) => printer.name))])];
  const printerSelect = (name, label, current) => `<label class="field"><span>${esc(label)}</span><select name="${name}"><option value="">Auto-match by driver</option>${printers.map((printer) => `<option value="${esc(printer)}" ${current === printer ? "selected" : ""}>${esc(printer)}</option>`).join("")}</select></label>`;
  const summaryNames = configured.length ? configured.map((item) => `${item.display_name || item.name} (${printerRoleLabel(item.role)})`).join(" · ") : "";
  return `<h2>Printing and automation</h2><p>Set up your B&amp;W and Color printers once, pick your workflow, and let Blue Quire route and recover jobs automatically.</p>
    <div class="printer-summary-banner"><div class="admin-panel-head"><div><h3>${configured.length ? `Configured printers (${configured.length})` : "No printers configured yet"}</h3>
      <p class="micro">${configured.length ? esc(summaryNames) : "Detect connected CUPS/Windows printers in one click or add B&amp;W and Color printers manually."}</p></div>
      <div class="detail-actions"><button class="btn secondary small" type="button" data-detect-printers>Detect printers</button><button class="btn ${configured.length ? "secondary" : ""} small" type="button" data-agent-open>Manage printers &amp; routing</button></div></div></div>
    ${renderPrinterIssuesBanner(state.printerData)}
    ${renderDetectionBanner()}
    ${renderRoutingPreviewStrip(state.printerData?.routing_preview)}
    <form class="settings-form detail-section" data-save-setting="printing">
      <div><strong>1. Choose printing workflow</strong>${renderAutomationPresetCards(p)}</div>
      ${renderUnattendedOptions(p)}
      <details class="agent-install-fold"><summary>Advanced approval, fallback printers &amp; limits</summary>
        <div class="field-row"><label class="field"><span>Preferred workflow engine</span><select name="mode"><option value="manual" ${p.mode === "manual" ? "selected" : ""}>Manual dashboard printing</option><option value="automatic" ${p.mode === "automatic" ? "selected" : ""}>Local Print Agent</option></select></label>
        <label class="checkbox-line"><input name="automatic_enabled" type="checkbox" ${p.automatic_enabled ? "checked" : ""}> Allow automatic Print Agent jobs</label></div>
        <label class="checkbox-line"><input name="manual_approval" type="checkbox" ${p.manual_approval ? "checked" : ""}> Require owner approval before a job is sent</label>
        <div class="field-row"><label class="checkbox-line"><input name="approve_color" type="checkbox" ${p.approve_color ? "checked" : ""}> Require extra approval for color jobs</label><label class="checkbox-line"><input name="approve_large_jobs" type="checkbox" ${p.approve_large_jobs ? "checked" : ""}> Require extra approval for large jobs</label></div>
        <div class="field-row">${printerSelect("default_printer", "Fallback B&W / default printer", p.default_printer)}${printerSelect("color_printer", "Fallback Color printer", p.color_printer)}</div>
        <div class="field-row three"><label class="field"><span>Large job threshold (pages)</span><input name="large_job_pages" type="number" min="1" max="5000" value="${p.large_job_pages}" required></label><label class="field"><span>Max pages per job</span><input name="max_pages_per_job" type="number" min="1" max="5000" value="${p.max_pages_per_job}" required></label><label class="field"><span>Max copies per file</span><input name="max_copies" type="number" min="1" max="99" value="${p.max_copies}" required></label></div>
        <label class="field"><span>Automatic retry limit</span><input name="retry_limit" type="number" min="0" max="5" value="${p.retry_limit}" required></label>
      </details>
      <div class="action-row"><span class="micro">Enable unattended completion only after checking real output on a sample job.</span><button class="btn" type="submit">Save print settings</button></div></form>`;
}

function bindSettingsForm() {
  let printingEditSource = "preset";
  bindModeCards(document.querySelector('[data-save-setting="printing"]'), (source) => { printingEditSource = source; });
  document.querySelector("[data-detect-shop-gps]")?.addEventListener("click", (event) => {
    const btn = event.currentTarget;
    if (!navigator.geolocation) { toast("Browser geolocation is unavailable on this device.", "error"); return; }
    btn.disabled = true;
    const prev = btn.textContent;
    btn.textContent = "Reading GPS…";
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const form = btn.closest("form");
        const latInput = form?.querySelector('[name="shop_latitude"]');
        const lngInput = form?.querySelector('[name="shop_longitude"]');
        if (latInput) latInput.value = String(Number(pos.coords.latitude.toFixed(6)));
        if (lngInput) lngInput.value = String(Number(pos.coords.longitude.toFixed(6)));
        btn.disabled = false; btn.textContent = prev;
        toast(`Detected shop coordinates (±${Math.round(pos.coords.accuracy || 0)}m). Click Save order settings to apply.`, "success");
      },
      (err) => {
        btn.disabled = false; btn.textContent = prev;
        toast(err?.message || "Could not read GPS location. Check browser location permission or enter coordinates manually.", "error");
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 },
    );
  });
  document.querySelectorAll("[data-detect-printers]").forEach((btn) => btn.addEventListener("click", () => void runDetectPrinters(btn, loadSettings)));
  document.querySelectorAll("[data-auto-configure]").forEach((btn) => btn.addEventListener("click", () => void runAutoConfigurePrinters(btn, loadSettings)));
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
        const rawLat = String(data.get("shop_latitude") ?? "").trim();
        const rawLng = String(data.get("shop_longitude") ?? "").trim();
        value = { ...state.settings.general, max_file_bytes: Number(data.get("max_file_mb")) * 1024 * 1024,
          max_files: Number(data.get("max_files")), max_pages: Number(data.get("max_pages")), retention_days: Number(data.get("retention_days")),
          cash_allowed: data.has("cash_allowed"),
          require_upi_reference: data.has("require_upi_reference"),
          geofence_enabled: data.has("geofence_enabled"),
          geofence_radius_meters: Number(data.get("geofence_radius_meters") || 100),
          shop_latitude: rawLat ? Number(rawLat) : null,
          shop_longitude: rawLng ? Number(rawLng) : null,
          upi_id: (data.get("upi_id") ?? state.settings.general.upi_id ?? "").trim(),
          formats: [...new Set(data.getAll("format"))],
          enabled_paper_sizes: data.getAll("paper"), enabled_add_ons: data.getAll("addon") };
        if (isShopOwner()) value.upi_webhook_secret = (data.get("upi_webhook_secret") ?? "").trim();
        else delete value.upi_webhook_secret;
      } else if (key === "printing") {
        const data = new FormData(form);
        const { printers: _keepPrinters, ...basePrinting } = state.settings.printing;
        const workflowFlags = printingEditSource === "advanced"
          ? { mode: data.get("mode"), automatic_enabled: data.has("automatic_enabled"), manual_approval: data.has("manual_approval") }
          : presetToPrintingFlags(data.get("workflow_preset"));
        value = { ...basePrinting, ...workflowFlags,
          auto_select_by_driver: data.has("auto_select_by_driver"),
          auto_retry_on_error: data.has("auto_retry_on_error"),
          fallback_to_color_on_bw_outage: data.has("fallback_to_color_on_bw_outage"),
          auto_complete_unattended: data.has("auto_complete_unattended"),
          approve_color: data.has("approve_color"), approve_large_jobs: data.has("approve_large_jobs"),
          default_printer: data.get("default_printer") || "", color_printer: data.get("color_printer") || "",
          large_job_pages: Number(data.get("large_job_pages")), max_pages_per_job: Number(data.get("max_pages_per_job")),
          max_copies: Number(data.get("max_copies")), retry_limit: Number(data.get("retry_limit")) };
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

function showPrinterModal(existing = null, detected = null) {
  const isEdit = Boolean(existing?.id);
  const initial = existing || detected || {};
  const role = initial.role || initial.recommended_role || (initial.color === true ? "color" : "bw");
  const colorChecked = typeof initial.color === "boolean" ? initial.color : role !== "bw";
  const duplexChecked = Boolean(initial.duplex);
  const papers = Array.isArray(initial.paper_sizes) && initial.paper_sizes.length ? initial.paper_sizes.map((s) => String(s).toUpperCase()) : ["A4"];
  const roles = [
    ["bw", "B&W only", "Routes monochrome jobs here (e.g. Canon L3110). Color jobs never waste black-only trays."],
    ["color", "Color only", "Dedicated to color jobs & photos (e.g. HP 540)."],
    ["both", "Color + B&W", "Handles both color and B&W (B&W still prefers a dedicated B&W printer if available)."],
  ];
  showModal(
    isEdit ? `Edit ${existing.display_name || existing.name}` : (detected ? `Configure driver: ${detected.name}` : "Add printer"),
    `<form class="settings-form" data-printer-form>
      <div class="field-row">
        <label class="field"><span>System / spooler printer name</span><input name="name" maxlength="120" required value="${esc(initial.name || "")}" placeholder="e.g. Canon L3110 or HP 540"></label>
        <label class="field"><span>Friendly label (optional)</span><input name="display_name" maxlength="120" value="${esc(initial.display_name || "")}" placeholder="e.g. Counter B&W"></label>
      </div>
      <div><strong>Routing role</strong>
        <div class="role-radio-grid" role="radiogroup" aria-label="Printer routing role">${roles.map(([val, title, desc]) =>
          `<label class="role-option ${role === val ? "selected" : ""}"><input type="radio" name="role" value="${val}" ${role === val ? "checked" : ""}><span><strong>${esc(title)}</strong><small>${esc(desc)}</small></span></label>`
        ).join("")}</div>
      </div>
      <div class="field-row">
        <label class="checkbox-line"><input type="checkbox" name="color" ${colorChecked ? "checked" : ""}> Printer driver supports color</label>
        <label class="checkbox-line"><input type="checkbox" name="duplex" ${duplexChecked ? "checked" : ""}> Supports double-sided (duplex)</label>
      </div>
      <div class="field-row">
        <label class="checkbox-line"><input type="checkbox" name="is_default" ${initial.is_default ? "checked" : ""}> Preferred default for this role</label>
        <label class="checkbox-line"><input type="checkbox" name="enabled" ${initial.enabled !== false ? "checked" : ""}> Active in auto-routing</label>
      </div>
      <div class="paper-check-row"><strong>Supported paper sizes</strong>
        <div class="option-grid">${["A4", "A3", "LEGAL", "LETTER"].map((size) => `<label class="checkbox-line"><input type="checkbox" name="paper_sizes" value="${size}" ${papers.includes(size) ? "checked" : ""}> ${size}</label>`).join("")}</div>
      </div>
      <label class="field"><span>Notes (optional)</span><input name="notes" maxlength="200" value="${esc(initial.notes || "")}" placeholder="e.g. A4 Tray 1 loaded with 75gsm"></label>
      <div class="action-row"><button class="btn secondary" type="button" data-modal-close>Cancel</button><button class="btn" type="submit">${isEdit ? "Save changes" : "Save printer"}</button></div>
    </form>`,
  );
  const form = document.querySelector("[data-printer-form]");
  if (!form) return;
  bindModeCards(form);
  form.querySelectorAll('input[name="role"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.value === "bw") form.elements.color.checked = false;
      else if (radio.value === "color") form.elements.color.checked = true;
    });
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const chosenPapers = data.getAll("paper_sizes");
    const payload = {
      name: String(data.get("name") || "").trim(),
      display_name: String(data.get("display_name") || "").trim(),
      role: String(data.get("role") || "bw"),
      color: data.has("color"),
      duplex: data.has("duplex"),
      is_default: data.has("is_default"),
      enabled: data.has("enabled"),
      paper_sizes: chosenPapers.length ? chosenPapers : ["A4"],
      notes: String(data.get("notes") || "").trim(),
    };
    if (!isEdit) {
      payload.driver_name = initial.driver_name || "";
      payload.source = detected ? "driver" : "manual";
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    try {
      if (isEdit) {
        await api(`/api/admin/printers/${encodeURIComponent(existing.id)}`, { method: "PATCH", body: payload });
        toast("Printer updated.", "success");
      } else {
        await api("/api/admin/printers", { method: "POST", body: payload });
        toast("Printer added.", "success");
      }
      closeModal();
      await loadAgents();
    } catch (error) {
      if (submitBtn) submitBtn.disabled = false;
      toast(error.message, "error");
    }
  });
}

async function loadAgents() {
  const ctx = viewContext("agents");
  const [result, printerData] = await Promise.all([api("/api/admin/agents"), api("/api/admin/printers")]);
  if (!viewCurrent(ctx)) return;
  state.agents = result.agents || [];
  state.printerData = printerData;
  if (printerData?.printing) state.settings = { ...(state.settings || {}), printing: printerData.printing };
  const canManage = ownerCan("settings.manage");
  const configured = printerData?.printers || [];
  const discovered = printerData?.discovered || [];
  const unconfigured = printerData?.unconfigured || [];
  const printing = printerData?.printing || state.settings?.printing || { automatic_enabled: false, manual_approval: true, auto_select_by_driver: true, auto_retry_on_error: true };
  const command = `python3 print_agent/agent.py pair --url ${location.origin} --name "Shop printer"`;
  const cards = state.agents.map(renderAgentCard).join("");
  const hardwareFaults = new Set(["out_of_paper", "paper_jam", "door_open", "toner_empty", "bin_full"]);
  const printerCards = configured.map((p) => {
    const status = p.enabled === false ? "paused" : (p.driver_status === "ready" ? "completed" : hardwareFaults.has(p.driver_status) ? "failed" : "offline");
    const statusLabel = p.enabled === false ? "Paused" : (p.driver_status === "ready" ? "Ready" : pretty(p.driver_status));
    const capText = `${p.color ? "Color" : "B&W"} · ${p.duplex ? "Duplex" : "Single-sided"} · ${(p.paper_sizes || ["A4"]).join(", ")}${p.agent_name ? ` · ${p.agent_name}` : ""}`;
    return `<article class="printer-config-card ${p.enabled === false ? "is-paused" : ""}" data-printer-card="${esc(p.id)}">
      <div class="printer-card-top">
        <div>
          <div class="printer-title-row"><strong>${esc(p.display_name || p.name)}</strong><span class="printer-tag ${printerRoleBadgeClass(p.role)}">${esc(printerRoleLabel(p.role))}</span>${p.is_default ? `<span class="printer-tag default-tag">Default</span>` : ""}</div>
          ${p.display_name && p.display_name !== p.name ? `<div class="table-secondary">Queue: ${esc(p.name)}</div>` : ""}
        </div>
        <div class="printer-card-badges"><span class="status-badge ${esc(status)}">${esc(statusLabel)}</span></div>
      </div>
      <div class="printer-capabilities micro">${esc(capText)}</div>
      ${p.driver_detail && p.driver_status !== "ready" ? `<div class="printer-route-note warning micro">${esc(p.driver_detail)}</div>` : ""}
      ${p.driver_name ? `<div class="micro">Driver: ${esc(p.driver_name)}</div>` : ""}
      ${p.notes ? `<div class="micro">${esc(p.notes)}</div>` : ""}
      ${canManage ? `<div class="detail-actions">
        <button class="btn secondary small" type="button" data-edit-printer="${esc(p.id)}">Edit</button>
        <button class="btn subtle small" type="button" data-toggle-printer="${esc(p.id)}" data-next-enabled="${p.enabled === false ? "1" : "0"}">${p.enabled === false ? "Enable" : "Pause"}</button>
        <button class="btn danger small" type="button" data-delete-printer="${esc(p.id)}">Remove</button>
      </div>` : ""}
    </article>`;
  }).join("");
  const unconfiguredRows = unconfigured.map((d, idx) => `<div class="discovered-driver-row">
    <div><strong>${esc(d.name)}${d.is_default ? " (OS default)" : ""} <span class="status-badge ${d.status === "ready" ? "completed" : "offline"}">${esc(pretty(d.status))}</span></strong><span class="micro">${d.color === true ? "Color capable" : d.color === false ? "B&W driver" : "Color unknown"} · ${d.duplex ? "Duplex" : "Single-sided"} · Suggested: ${esc(printerRoleLabel(d.recommended_role || (d.color ? "color" : "bw")))}${d.driver_name ? ` · ${esc(d.driver_name)}` : ""}${d.status_detail && d.status !== "ready" ? ` · ${esc(d.status_detail)}` : ""}</span></div>
    ${canManage ? `<button class="btn secondary small" type="button" data-import-driver="${idx}">Configure &amp; add</button>` : ""}
  </div>`).join("");
  ownerContent(`
    <section class="surface admin-panel">
      <div class="admin-panel-head">
        <div><h2>Printers &amp; Automation</h2><p>Detect connected printers, assign B&amp;W vs Color, and keep unattended orders running even when a tray runs out of paper.</p></div>
        <div class="detail-actions">
          ${canManage ? `<button class="btn secondary small" type="button" data-detect-printers>Detect printers</button>` : `<button class="btn secondary small" type="button" data-refresh-printers>${icon("refresh")} Refresh</button>`}
          ${canManage && discovered.length ? `<button class="btn secondary small" type="button" data-auto-configure>Auto-configure drivers (${discovered.length})</button>` : ""}
          ${canManage ? `<button class="btn small" type="button" data-add-printer>Add printer</button>` : ""}
        </div>
      </div>
      ${renderPrinterIssuesBanner(printerData)}
      ${renderDetectionBanner()}
      ${renderRoutingPreviewStrip(printerData?.routing_preview)}
      ${canManage ? `<form class="workflow-bar" data-workflow-quick>
        <div><strong>Quick automation mode</strong>${renderAutomationPresetCards(printing, "workflow_preset")}</div>
        ${renderUnattendedOptions(printing)}
        <div class="action-row"><span class="micro">Live B&amp;W / Color routing updates automatically when you add, edit, or refill a printer.</span><button class="btn secondary small" type="submit">Apply workflow</button></div>
      </form>` : ""}
    </section>
    <section class="surface admin-panel detail-section">
      <div class="admin-panel-head">
        <div><h2>Configured shop printers</h2><p>${configured.length ? `${configured.length} printer${configured.length === 1 ? "" : "s"} saved for automatic routing.` : "Click Detect printers or Add printer above so every job picks the right tray."}</p></div>
      </div>
      ${printerCards ? `<div class="printer-cards-grid">${printerCards}</div>` : emptyState("No printers added yet", "Click Detect printers above to scan OS/agent drivers, or Add printer manually.")}
    </section>
    <section class="surface admin-panel detail-section">
      <div class="admin-panel-head">
        <div><h2>Connected drivers discovered</h2><p>${discovered.length ? `${discovered.length} OS printer driver${discovered.length === 1 ? "" : "s"} detected from paired agent or host spooler.` : "No live OS printer driver is visible right now."}</p></div>
        <div class="detail-actions">
          ${canManage ? `<button class="btn secondary small" type="button" data-detect-printers>Detect printers</button>` : ""}
          ${canManage && unconfigured.length ? `<button class="btn small" type="button" data-auto-configure>Auto-configure all (${unconfigured.length})</button>` : ""}
        </div>
      </div>
      ${unconfiguredRows ? `<div class="discovered-driver-list">${unconfiguredRows}</div>` : `<p class="micro">${discovered.length ? "Every detected driver is already configured above." : "Connect your printer via USB/network and click Detect printers above, or run the Print Agent on a separate shop PC."}</p>`}
    </section>
    <section class="surface admin-panel detail-section">
      <div class="admin-panel-head"><div><h2>Paired shop computers</h2><p>The agent uses outbound HTTPS polling; no public printer port is opened.</p></div>${canManage ? `<button class="btn secondary small" data-new-pairing>Generate pairing code</button>` : ""}</div>
      ${state.pairing && canManage ? `<div class="notice detail-section"><div><strong>Pairing code expires ${esc(dateTime(state.pairing.expires_at))}</strong><div class="code-box">${esc(state.pairing.code)}</div><p>Run this on the shop computer, then enter the code when prompted:</p><div class="code-box">${esc(command)}</div><button class="btn secondary small" data-copy-pair>Copy command</button></div></div>` : ""}
      ${cards || emptyState("No Print Agent paired", "Generate a one-time code, then pair the agent from the shop computer.")}
      <details class="agent-install-fold detail-section"><summary>How to connect your Windows or Linux shop PC</summary>
        <div class="content-grid equal detail-section"><div class="surface panel"><h2>Install and pair</h2><ol class="plain-list"><li>Copy this project to the Windows or Linux computer connected to the printer.</li><li>Inspect detected drivers anytime with <code>python3 print_agent/agent.py discover</code>.</li><li>Run <code>python3 print_agent/agent.py pair --url ${esc(location.origin)} --name "Shop printer"</code>.</li><li>Run <code>python3 print_agent/agent.py test</code> and check the paper output.</li></ol><p class="micro">Windows uses Get-Printer + SumatraPDF (<code>SMX_SUMATRA_PATH</code>). Linux uses CUPS (<code>lpstat</code>/<code>lpoptions</code>). Set <code>SMX_AUTO_ENABLE_CUPS=1</code> on Linux if CUPS pauses USB queues on sleep.</p></div>
        <div class="surface panel"><h2>Run the worker</h2><p>After pairing, start the worker with <code>python3 print_agent/agent.py run</code>. It detects out-of-paper/jams before spooling, auto-fails over to backup printers, and recovers safely.</p><p class="micro">Revoke any device that is lost or retired.</p><button class="btn secondary small" data-go-print-settings>Open full Print Settings</button></div></div>
      </details>
    </section>`);
  const quickForm = document.querySelector("[data-workflow-quick]");
  bindModeCards(quickForm);
  quickForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(quickForm);
    const flags = presetToPrintingFlags(data.get("workflow_preset"));
    const { printers: _keepPrinters, ...basePrinting } = state.settings?.printing || {};
    const value = {
      ...basePrinting,
      ...flags,
      auto_select_by_driver: data.has("auto_select_by_driver"),
      auto_retry_on_error: data.has("auto_retry_on_error"),
      fallback_to_color_on_bw_outage: data.has("fallback_to_color_on_bw_outage"),
      auto_complete_unattended: data.has("auto_complete_unattended"),
    };
    try {
      await api("/api/admin/settings", { method: "PUT", body: { key: "printing", value } });
      state.settings = { ...(state.settings || {}), printing: { ...(state.settings?.printing || {}), ...value } };
      toast("Printing workflow updated.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  });
  document.querySelector("[data-refresh-printers]")?.addEventListener("click", (e) => { e.currentTarget.disabled = true; void loadAgents(); });
  document.querySelectorAll("[data-detect-printers]").forEach((btn) => btn.addEventListener("click", () => void runDetectPrinters(btn, loadAgents)));
  document.querySelector("[data-add-printer]")?.addEventListener("click", () => showPrinterModal());
  document.querySelectorAll("[data-edit-printer]").forEach((btn) => btn.addEventListener("click", () => {
    const existing = configured.find((p) => p.id === btn.dataset.editPrinter);
    if (existing) showPrinterModal(existing);
  }));
  document.querySelectorAll("[data-toggle-printer]").forEach((btn) => btn.addEventListener("click", async () => {
    const enabled = btn.dataset.nextEnabled === "1";
    try {
      await api(`/api/admin/printers/${encodeURIComponent(btn.dataset.togglePrinter)}`, { method: "PATCH", body: { enabled } });
      toast(enabled ? "Printer enabled." : "Printer paused.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-delete-printer]").forEach((btn) => btn.addEventListener("click", async () => {
    const existing = configured.find((p) => p.id === btn.dataset.deletePrinter);
    if (!confirm(`Remove printer '${existing?.display_name || existing?.name || "this printer"}' from shop routing?`)) return;
    try {
      await api(`/api/admin/printers/${encodeURIComponent(btn.dataset.deletePrinter)}`, { method: "DELETE" });
      toast("Printer removed.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-import-driver]").forEach((btn) => btn.addEventListener("click", () => {
    const driver = unconfigured[Number(btn.dataset.importDriver)];
    if (driver) showPrinterModal(null, driver);
  }));
  document.querySelectorAll("[data-auto-configure]").forEach((btn) => btn.addEventListener("click", () => void runAutoConfigurePrinters(btn, loadAgents)));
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
  const printers = (agent.printers || []).length ? agent.printers.map((printer) => `<div class="printer-line"><span class="status-badge ${printer.status === "ready" ? "completed" : "offline"}">${esc(pretty(printer.status))}</span><span>${esc(printer.name)}${printer.is_default ? ", default" : ""}</span><small>${printer.color === null ? "color unknown" : printer.color ? "color" : "B&W"}, ${printer.duplex === null ? "duplex unknown" : printer.duplex ? "duplex" : "simplex"}${printer.recommended_role ? ` · ${esc(printerRoleLabel(printer.recommended_role))}` : ""}${printer.status_detail && printer.status !== "ready" ? ` · ${esc(printer.status_detail)}` : ""}</small></div>`).join("") : `<p class="micro">No printer has reported yet. Start the local agent to discover printers.</p>`;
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
  showModal("Account security", `${window.AccountPages.twoStepRow()}<h3>Active sessions</h3>
    <div class="session-panel"><div data-sessions-list><p class="micro">Loading active sessions…</p></div>
    <div class="detail-actions"><button type="button" class="btn secondary small" data-logout-all>Sign out all devices</button></div></div>
    <h3>Change password</h3><p class="micro">Changing your password signs you out of all sessions, including this one.</p>
    <form class="settings-form" data-password-form><label class="field"><span>Current password</span><input name="current_password" type="password" autocomplete="current-password" maxlength="256" required></label>
    <label class="field"><span>New password (at least 12 characters)</span><input name="new_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>
    <label class="field"><span>Confirm new password</span><input name="confirm_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>
    <div data-password-error role="alert"></div><div class="detail-actions"><button type="button" class="btn secondary" data-modal-close>Cancel</button><button type="submit" class="btn accent">Change password</button></div></form>`);
  window.AccountPages.bindTwoStep();
  void api("/api/auth/sessions").then((res) => {
    const target = document.querySelector("[data-sessions-list]");
    if (!target) return;
    const rows = res.sessions || [];
    target.innerHTML = rows.length ? `<ul class="session-list">${rows.map((s) => `<li><strong>${s.current ? "This session" : `Session ${esc(s.id)}`}</strong><span class="micro">Active ${esc(dateTime(s.last_seen_at))} · Expires ${esc(dateTime(s.expires_at))}</span></li>`).join("")}</ul>` : '<p class="micro">No active sessions found.</p>';
  }).catch(() => {
    const target = document.querySelector("[data-sessions-list]");
    if (target) target.innerHTML = '<p class="micro">Could not load active sessions.</p>';
  });
  document.querySelector("[data-logout-all]")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try {
      await api("/api/auth/logout-all", { method: "POST", body: {} });
      closeModal();
      state.selectedOrder = null;
      renderOwnerLogin("Signed out of all devices.", true);
    } catch (error) {
      btn.disabled = false;
      toast(error.message, "error");
    }
  });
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
      // Show it as read at once, and undo that if the server disagrees.
      const marks = [button, button.closest("article").querySelector(".status-badge")].filter(Boolean);
      marks.forEach(mark => { mark.hidden = true; });
      try { await api(`/api/admin/notifications/${button.dataset.readNotification}/read`, { method: "POST", body: {} }); }
      catch (error) { marks.forEach(mark => { mark.hidden = false; }); toast(error.message, "error"); }
      await refreshNotifications();
    }));
  } catch (error) { toast(error.message, "error"); }
}
