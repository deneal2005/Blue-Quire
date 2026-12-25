"use strict";
// Code-split secondary workspace bundle (queue, payments, billing, settings, agents, staff, notifications, security).
// Loaded lazily for authenticated shop workspaces and platform account settings.

const queueGroups = [
  ["work", "Worklist"],
  ["check", "Needs a check"],
  ["history", "History"],
  ["all", "All jobs"],
];

async function loadQueue() {
  const ctx = viewContext("queue");
  const result = await api("/api/admin/print-jobs");
  if (!viewCurrent(ctx)) return;
  state.queueInventory = result.jobs || [];
  renderJobWorklist(state.queueInventory);
}

function renderJobWorklist(inventory) {
  const selected = state.queueFilter;
  const jobs = inventory.filter((job) => jobInGroup(job, selected));
  const body = jobs.length ? jobs.map((job) => {
    const printerLabel = job.method === "automatic" ? (job.target_printer || job.effective_printer || "") : "";
    return `<tr><td data-cell="Ticket"><button class="table-link" data-open-order="${esc(job.order_id)}">${esc(job.ticket)}</button><div class="table-secondary">${esc(dateTime(job.created_at))} IST</div></td>
    <td data-cell="Document"><span class="table-primary">${esc(job.original_name)}</span><div class="table-secondary">${esc(job.page_count ?? "?")} source pages · ${esc(pretty(job.settings.color))} · ${esc(pretty(job.settings.sides))} · ${esc(job.settings.paper_size)} · ${esc(job.settings.copies)} copies</div><div class="${bindingRequired(job.settings) ? "binding-required" : "table-secondary"}">${esc(finishingLabel(job.settings))}</div></td>
    <td data-cell="Payment">${statusBadge(job.payment_status)}</td><td data-cell="Job state">${statusBadge(job.status)}<div class="table-secondary">${esc(job.method)}${printerLabel ? ` · Printer: <strong>${esc(printerLabel)}</strong>` : ""}${job.status === "queued" ? ` · Priority ${esc(job.priority ?? 0)}` : ""}</div>${job.routing_reason ? `<div class="table-secondary">${esc(job.routing_reason)}</div>` : ""}</td>
    <td data-cell="Actions"><div class="detail-actions">${job.status === "queued" ? `<button class="btn secondary small" data-queue-action="pause" data-job="${job.id}">Pause</button>` : ""}${job.status === "paused" ? `<button class="btn secondary small" data-queue-action="resume" data-job="${job.id}">Resume</button>` : ""}
      ${["queued", "paused"].includes(job.status) ? `<button class="btn subtle small" data-priority="-1" data-job="${job.id}" aria-label="Lower priority">↓</button><button class="btn subtle small" data-priority="1" data-job="${job.id}" aria-label="Raise priority">↑</button><button class="btn danger small" data-queue-action="cancel" data-job="${job.id}">Cancel job</button>` : ""}
      ${job.method === "automatic" && job.status === "failed" ? `<button class="btn secondary small" data-fallback="${job.order_id}">Move to manual</button>` : ""}
      ${job.method === "manual" && job.status === "queued" ? `<button class="btn secondary small" data-manual-start="${job.id}">Start manual</button>` : ""}
      ${job.method === "manual" && ["queued", "printing"].includes(job.status) ? `<button class="btn secondary small" data-manual-done="${job.id}" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Confirm printed &amp; bound" : "Confirm printed"}</button>` : ""}
      ${job.method === "automatic" && job.status === "submitting" ? `<button class="btn secondary small" data-resolve-queue="${job.id}" data-result="printed" data-binding-required="${bindingRequired(job.settings)}">${bindingRequired(job.settings) ? "Printed &amp; bound" : "Printed"}</button><button class="btn secondary small" data-resolve-queue="${job.id}" data-result="not_printed">Not printed</button>` : ""}
    </div></td></tr>`;
  }).join("") : "";
  const tabs = queueGroups.map(([id, label]) => `<button type="button" data-job-group="${id}" aria-pressed="${selected === id}">${esc(label)} <span>${periodCount(inventory.filter((j) => jobInGroup(j, id)).length)}</span></button>`).join("");
  ownerContent(`<section class="surface counter-panel job-worklist"><div class="counter-panel-head"><div><span class="counter-kicker">Print floor</span><h2>Job worklist</h2><p>Separate work in progress from finished jobs.</p></div><button class="counter-link" type="button" data-refresh-queue>${icon("refresh")} Refresh</button></div>
    <div class="stage-shortcuts" role="group" aria-label="Filter print jobs">${tabs}</div><p class="micro worklist-caption">${selected === "check" ? "Failed, paused, submitting or submitted jobs. Check the local printer before resolving an uncertain submission." : selected === "history" ? "Finished and cancelled print jobs. Print completion does not confirm customer pickup." : "Queued jobs are listed first. Higher priority runs first among queued jobs."}</p>
    ${jobs.length ? `<div class="table-wrap"><table class="job-table"><thead><tr><th>Ticket</th><th>Document / settings</th><th>Payment</th><th>Job state</th><th>Actions</th></tr></thead><tbody>${body}</tbody></table></div>` : emptyState(inventory.length ? "No jobs in this view" : "No print jobs yet", inventory.length ? "Choose another view to see other print jobs." : "Once a paid ticket is approved for printing, its document jobs appear here.")}</section>`);
  document.querySelectorAll("[data-job-group]").forEach((b) => b.addEventListener("click", () => {
    state.queueFilter = b.dataset.jobGroup;
    renderJobWorklist(inventory);
    document.querySelector('[data-job-group][aria-pressed="true"]')?.focus({ preventScroll: true });
  }));
  document.querySelector("[data-refresh-queue]")?.addEventListener("click", (e) => { e.currentTarget.disabled = true; void loadOwnerView(); });
  document.querySelectorAll("[data-open-order]").forEach((button) => button.addEventListener("click", () => {
    state.ownerView = "orders";
    state.selectedOrder = button.dataset.openOrder;
    updateOwnerViewChrome();
    void loadOwnerView();
  }));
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
    if (confirm(bindingConfirmation(required))) void api(`/api/admin/print-jobs/${button.dataset.manualDone}/confirm`, { method: "POST", body: { binding_confirmed: required } }).then(() => loadQueue()).catch((error) => toast(error.message, "error"));
  }));
  document.querySelectorAll("[data-resolve-queue]").forEach((button) => button.addEventListener("click", () => {
    const required = button.dataset.bindingRequired === "true";
    if (confirm(button.dataset.result === "printed" ? bindingConfirmation(required) : "Confirm the spooler has no matching job?")) {
      void api(`/api/admin/print-jobs/${button.dataset.resolveQueue}/resolve`, { method: "POST", body: { result: button.dataset.result, binding_confirmed: button.dataset.result === "printed" && required } }).then(() => loadQueue()).catch((error) => toast(error.message, "error"));
    }
  }));
}

async function queueMutation(jobId, body) {
  const prev = state.queueInventory ? structuredClone(state.queueInventory) : null;
  if (prev) {
    const idx = prev.findIndex((item) => item.id === jobId);
    if (idx !== -1 && body.action !== "cancel") {
      const optimistic = structuredClone(prev);
      if (body.action === "pause") optimistic[idx].status = "paused";
      else if (body.action === "resume") optimistic[idx].status = "queued";
      else if (body.action === "priority" && Number.isFinite(body.priority)) optimistic[idx].priority = body.priority;
      state.queueInventory = optimistic;
      renderJobWorklist(optimistic);
    }
  }
  try {
    await api(`/api/admin/print-jobs/${jobId}/queue`, { method: "POST", body });
    await loadQueue();
  } catch (error) {
    if (prev) {
      state.queueInventory = prev;
      renderJobWorklist(prev);
    }
    toast(error.message, "error");
  }
}

async function queueState(jobId, body) {
  try { await api(`/api/admin/print-jobs/${jobId}/state`, { method: "POST", body }); await loadQueue(); }
  catch (error) { toast(error.message, "error"); }
}

async function loadBilling() {
  const ctx = viewContext("billing"), b = await api("/api/admin/billing");
  if (!viewCurrent(ctx)) return;
  const u = b.usage, r = b.rules, message = usageMessage(u);
  const current = u.status === "trial" ? null : u.plan_id, name = (id) => b.plans.find((plan) => plan.id === id)?.name;
  const next = u.next_plan_id ? `${name(u.next_plan_id)} is paid and starts on ${planDate(u.next_starts_at)}.`
    : u.status === "trial" ? `Your free month has ${u.plan_name} limits and ends on ${planDate(u.ends_at)}. You then move to Free unless you choose a plan.`
    : u.status === "active" ? `Paid until ${planDate(u.ends_at)}.` : u.status === "due" ? "" : u.lapsed_plan_id ? `Your ${name(u.lapsed_plan_id)} plan was not renewed.` : "";
  const requested = u.requested_plan_id;
  const planAction = (plan) => plan.id === current && u.status !== "due" ? '<span class="plan-current">Your plan</span>' : plan.id === u.next_plan_id ? '<span class="plan-current">Starts next</span>'
    : plan.id === requested ? '<span class="plan-current">Requested</span>' : !plan.price_paise ? "" : `<button type="button" class="btn ${plan.id === "growth" && !requested ? "accent" : "secondary"} small" data-request-plan="${esc(plan.id)}" aria-label="${plan.id === current ? "Renew" : "Choose"} ${esc(plan.name)}">${plan.id === current ? "Renew" : "Choose"}</button>`;
  ownerContent(`<div class="billing-page"><section class="surface admin-panel usage-card" aria-labelledby="usage-title"><div class="usage-top"><div><h2 id="usage-title">${esc(u.status === "trial" ? "Free month" : `${u.plan_name} plan`)}</h2>${next ? `<p>${esc(next)}</p>` : ""}</div><p class="usage-reset">Resets on<strong>${planDate(u.resets_at)}</strong></p></div><div class="usage-meters">${usageMeter(u, "order")}${usageMeter(u, "page")}</div>
      ${u.extra_orders ? `<p>Includes ${countOf(u.extra_orders, "extra order")} and ${countOf(u.extra_pages, "extra page")}.</p>` : ""}${message ? ownerNotice(message[1], message[0]) : ""}</section>
    <section class="surface admin-panel" aria-labelledby="plans-title"><h2 id="plans-title">Plans</h2>${requested ? ownerNotice(`You asked for ${requested === "extra" ? "an extra pack" : name(requested)}. It starts when Blue Quire records your payment.`, "info") : ""}
      <ul class="plan-list">${b.plans.map((plan) => `<li class="${plan.id === current ? "current" : ""}"><div><strong>${esc(plan.name)}</strong><span>${countOf(plan.monthly_orders, "order")} and ${countOf(plan.monthly_pages, "page")}</span></div><p><strong>${planPrice(plan.price_paise)}</strong> a month</p><div class="plan-action">${planAction(plan)}</div></li>`).join("")}</ul>
      <h3>Just need a few more this month?</h3><div class="extra-pack"><p>An extra pack adds ${countOf(r.extra_orders, "order")} and ${countOf(r.extra_pages, "page")} until ${planDate(u.resets_at, false)} for <strong>${planPrice(r.extra_price_paise)}</strong>.</p>${requested === "extra" ? '<span class="plan-current">Requested</span>' : '<button type="button" class="btn secondary small" data-request-plan="extra">Get extra pack</button>'}</div>
      <h3>How to pay</h3><p class="payment-instructions">${esc(r.payment_instructions || "Choose a plan and Blue Quire will contact you with payment details.")}</p>${b.pay ? `<div class="plan-pay"><img class="pay-qr" src="${esc(b.pay.qr)}" alt="UPI QR code to pay Blue Quire" width="170" height="170"><div><p>Pay <strong>${money(b.pay.amount_paise)}</strong> to <strong>${esc(b.pay.upi_id)}</strong>.</p><a class="btn accent upi-open" href="${esc(b.pay.uri)}">Open UPI app</a><p class="micro">Your ${requested === "extra" ? "extra pack" : "plan"} starts when Blue Quire confirms the payment.</p></div></div>` : ""}</section>
    <section class="surface admin-panel" aria-labelledby="count-title"><h2 id="count-title">How your limits work</h2><ul class="count-rules"><li>Use them any day you like, even all in one day.</li><li>You have an order limit and a page limit. Whichever you reach first applies.</li><li>A page is one printed side, and copies count. 10 pages with 3 copies is 30 pages.</li><li>Only paid orders count. Cancelled orders are free.</li><li>New orders pause at ${r.pause_percent}% of either limit. Orders already placed always go through.</li></ul></section>
    <section class="surface admin-panel" aria-labelledby="paid-title"><h2 id="paid-title">Your payments to Blue Quire</h2>${b.payments.length ? `<div class="table-wrap"><table><thead><tr><th>Date</th><th>For</th><th>Period</th><th>Amount</th></tr></thead><tbody>${b.payments.map((p) => `<tr><td>${planDate(p.received_on)}</td><td>${p.kind === "plan" ? `${esc(name(p.plan_id))}, ${countOf(p.months, "month")}` : countOf(p.orders, "extra order")}</td><td>${planDate(p.period_start, false)} to ${planDate(p.period_end)}</td><td>${planPrice(p.amount_paise)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="micro">No payments yet.</p>'}</section></div>`);
  document.querySelectorAll("[data-request-plan]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try { await api("/api/admin/billing/request", { method: "POST", body: { plan_id: button.dataset.requestPlan } }); toast("Request sent to Blue Quire.", "success"); await loadOwnerView(); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }));
}

function renderPaymentRows(payments) {
  return payments.map((payment) => `<tr><td><button class="table-link" data-open-order="${esc(payment.order_id)}">${esc(payment.ticket)}</button><div class="table-secondary">${esc(payment.customer_name || "Customer")}</div></td>
    <td>${esc(receivedBy(payment))}</td><td>${esc(payment.provider_payment_id || payment.provider_order_id || payment.customer_reference || "—")}</td><td>${money(payment.amount_paise)}</td><td>${statusBadge(payment.status)}</td><td>${esc(payment.paid_at ? dateTime(payment.paid_at) : ["paid", "captured"].includes(payment.status) ? "Date unavailable" : "—")}</td>
    <td>${payment.status === "captured" || payment.status === "paid" ? `<button class="btn secondary small" data-refund-payment="${payment.order_id}">Refund</button>` : ""}</td></tr>`).join("");
}

async function loadPayments() {
  const ctx = viewContext("payments");
  const result = await api("/api/admin/payments?limit=100");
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
  ].filter(Boolean).map((message) => ownerNotice(message)).join("");
  const refundRows = result.refunds.map((refund) => `<tr><td><button class="table-link" data-open-order="${esc(refund.order_id)}">${esc(refund.ticket)}</button></td><td>${money(refund.amount_paise)}</td><td>${esc(refund.reason || "—")}</td><td>${esc(refund.provider_refund_id || "Counter refund")}</td><td>${statusBadge(refund.status)}</td><td>${esc(dateTime(refund.created_at))}</td></tr>`).join("");
  ownerContent(`<div class="stats-grid payment-stats">${cards.map(([label, value]) => `<article class="surface stat-card"><div class="stat-top">${esc(label)}</div><div class="stat-value">${esc(value)}</div></article>`).join("")}</div>${financeNotices}
    <section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Payment history</h2><p>Verified gateway captures and staff recorded counter payments.</p></div><div class="detail-actions"><button class="btn secondary small" data-download-report>Orders CSV</button><button class="btn secondary small" data-download-payment-report>Payments CSV</button></div></div>
    ${result.payments.length ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Method</th><th>Transaction reference</th><th>Amount</th><th>State</th><th>Confirmed at</th><th></th></tr></thead><tbody data-payments-body>${renderPaymentRows(result.payments)}</tbody></table></div>${result.has_more && result.next_cursor ? `<div class="pagination"><span></span><button class="btn secondary small" type="button" data-more-payments="${esc(result.next_cursor)}">Load older payments</button></div>` : ""}` : emptyState("No payments yet", "Verified online and counter collections will appear here.")}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Refund records</h2><p>Counter refunds are recorded by staff; Razorpay refunds are sent securely from the backend.</p></div></div>${refundRows ? `<div class="table-wrap"><table><thead><tr><th>Order</th><th>Amount</th><th>Reason</th><th>Provider ref.</th><th>State</th><th>Created</th></tr></thead><tbody>${refundRows}</tbody></table></div>` : emptyState("No refunds", "Refunds and counter adjustments will be recorded here.")}</section>`);
  const bindPaymentRowButtons = (scope = document) => {
    scope.querySelectorAll("[data-open-order]").forEach((button) => button.addEventListener("click", () => {
      state.ownerView = "orders"; state.selectedOrder = button.dataset.openOrder; updateOwnerViewChrome(); void loadOwnerView();
    }));
    scope.querySelectorAll("[data-refund-payment]").forEach((button) => button.addEventListener("click", async () => {
      const innerCtx = viewContext("refund-details");
      try {
        const { order } = await api(`/api/admin/orders/${button.dataset.refundPayment}`);
        if (viewCurrent(innerCtx)) await startRefund(order);
      } catch (error) { toast(error.message, "error"); }
    }));
  };
  bindPaymentRowButtons();
  document.querySelector("[data-more-payments]")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try {
      const next = await api(`/api/admin/payments?limit=100&cursor=${encodeURIComponent(btn.dataset.morePayments)}`);
      if (!viewCurrent(ctx)) return;
      const tbody = document.querySelector("[data-payments-body]");
      if (tbody && next.payments.length) {
        tbody.insertAdjacentHTML("beforeend", renderPaymentRows(next.payments));
        bindPaymentRowButtons(tbody);
      }
      if (next.has_more && next.next_cursor) { btn.dataset.morePayments = next.next_cursor; btn.disabled = false; }
      else btn.parentElement?.remove();
    } catch (error) { btn.disabled = false; toast(error.message, "error"); }
  });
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
  const [response, agents, printerInfo] = await Promise.all([
    api("/api/admin/settings"),
    api("/api/admin/agents").catch(() => ({ agents: [] })),
    api("/api/admin/printers").catch(() => null),
  ]);
  if (!viewCurrent(ctx)) return;
  state.settings = response.settings;
  state.agents = agents.agents || [];
  if (printerInfo) state.printerData = printerInfo;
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

function printerRoleLabel(role) {
  return role === "bw" ? "B&W only" : role === "color" ? "Color only" : "Color + B&W";
}

function automationPresetKey(p) {
  if (p?.mode === "automatic" && p?.automatic_enabled && !p?.manual_approval) return "handsfree";
  if (p?.mode === "automatic" && p?.automatic_enabled) return "agent_approve";
  return "manual";
}

function presetToPrintingFlags(preset) {
  if (preset === "handsfree") return { mode: "automatic", automatic_enabled: true, manual_approval: false };
  if (preset === "agent_approve") return { mode: "automatic", automatic_enabled: true, manual_approval: true };
  return { mode: "manual", automatic_enabled: false, manual_approval: true };
}

function renderRoutingPreviewStrip(preview) {
  if (!Array.isArray(preview) || !preview.length) return "";
  return `<div class="routing-preview-grid">${preview.map((item) => `<div class="routing-chip ${item.printer ? "ready" : "missing"}"><span class="routing-chip-label">${esc(item.label)}</span><strong>${esc(item.printer || "No printer matched")}</strong><small>${esc(item.reason)}</small></div>`).join("")}</div>`;
}

function renderAutomationPresetCards(p) {
  const current = automationPresetKey(p);
  const options = [
    ["manual", "Manual desk", "Staff open each document and print manually without a Print Agent."],
    ["agent_approve", "Agent + staff approve", "Auto-selects B&W or Color printer, waits for staff click to send."],
    ["handsfree", "Hands-free auto-print", "Automatically routes and prints as soon as customer payment is confirmed."],
  ];
  return `<div class="automation-mode-grid" role="radiogroup" aria-label="Printing workflow mode">${options.map(([value, title, desc]) =>
    `<label class="mode-card ${current === value ? "selected" : ""}"><input type="radio" name="automation_preset" value="${value}" ${current === value ? "checked" : ""}><div><strong>${esc(title)}</strong><small>${esc(desc)}</small></div></label>`
  ).join("")}</div>`;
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
      <div class="detail-section"><h2>Shop QR code</h2><div class="qr-row"><img data-shop-qr alt="Shop order QR code" width="180" height="180" loading="lazy" hidden><div><strong>${esc(state.owner.shop.name)} order link</strong><p>Print and place this code at your counter. It opens the public ordering page for this shop.</p><div class="detail-actions"><button class="btn small" type="button" data-poster>Print counter poster</button><button class="btn secondary small" type="button" data-download-qr>Download QR only</button></div></div></div></div>`;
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
  const configured = state.printerData?.printers || p.printers || [];
  const discoveredNames = (state.printerData?.discovered || []).map((item) => item.name);
  const agentNames = state.agents.flatMap((agent) => (agent.printers || []).map((printer) => printer.name));
  const printers = [...new Set([...configured.map((item) => item.name), ...discoveredNames, ...agentNames])];
  const printerSelect = (name, label, current) => `<label class="field"><span>${esc(label)}</span><select name="${name}"><option value="">Auto-select from printers / drivers</option>${printers.map((printer) => `<option value="${esc(printer)}" ${current === printer ? "selected" : ""}>${esc(printer)}</option>`).join("")}</select></label>`;
  return `<h2>Printing and automation</h2><p>Choose whether staff print manually or let the local Print Agent automatically route B&amp;W and Color jobs to the right printer.</p>
    <div class="surface panel printer-summary-banner"><div class="admin-panel-head"><div><h3>Configured printers (${configured.length})</h3><p class="micro">${configured.length ? configured.map((item) => `${esc(item.display_name || item.name)} (${esc(printerRoleLabel(item.role))})`).join(" · ") : "No printers configured yet. Open Printers & Agents to detect connected drivers or add your B&W and Color printers."}</p></div><div class="detail-actions"><button type="button" class="btn secondary small" data-quick-add-printer>Add printer</button><button type="button" class="btn small" data-agent-open>Printers &amp; drivers</button></div></div>${renderRoutingPreviewStrip(state.printerData?.routing_preview)}</div>
    <form class="settings-form detail-section" data-save-setting="printing"><h3>Automation mode</h3>${renderAutomationPresetCards(p)}
    <label class="checkbox-line"><input name="auto_select_by_driver" type="checkbox" ${p.auto_select_by_driver !== false ? "checked" : ""}> Auto-select B&amp;W vs Color printer from connected drivers when no manual rule matches</label>
    <div class="field-row">${printerSelect("default_printer", "Fallback B&W / default printer", p.default_printer)}${printerSelect("color_printer", "Fallback Color printer", p.color_printer)}</div>
    <fieldset class="option-box"><legend>Approval &amp; job limits</legend><div class="option-grid"><label class="checkbox-line"><input name="approve_color" type="checkbox" ${p.approve_color ? "checked" : ""}> Extra warning on manual approval for color jobs</label><label class="checkbox-line"><input name="approve_large_jobs" type="checkbox" ${p.approve_large_jobs ? "checked" : ""}> Extra warning for large jobs</label></div>
    <div class="field-row three"><label class="field"><span>Large job threshold (pages)</span><input name="large_job_pages" type="number" min="1" max="5000" value="${p.large_job_pages}" required></label><label class="field"><span>Max pages per job</span><input name="max_pages_per_job" type="number" min="1" max="5000" value="${p.max_pages_per_job}" required></label><label class="field"><span>Max copies per file</span><input name="max_copies" type="number" min="1" max="99" value="${p.max_copies}" required></label></div>
    <label class="field"><span>Automatic retry limit</span><input name="retry_limit" type="number" min="0" max="5" value="${p.retry_limit}" required></label></fieldset>
    <div class="action-row"><span class="micro">A spooler submission remains unverified until a staff member checks the paper output.</span><button class="btn" type="submit">Save print rules</button></div></form>`;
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
        const flags = presetToPrintingFlags(data.get("automation_preset"));
        value = { ...state.settings.printing, ...flags, auto_select_by_driver: data.has("auto_select_by_driver"),
          approve_color: data.has("approve_color"), approve_large_jobs: data.has("approve_large_jobs"),
          default_printer: data.get("default_printer") || "", color_printer: data.get("color_printer") || "",
          large_job_pages: Number(data.get("large_job_pages")),
          max_pages_per_job: Number(data.get("max_pages_per_job")), max_copies: Number(data.get("max_copies")), retry_limit: Number(data.get("retry_limit")) };
      }
      await saveSetting(key, value);
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll('.mode-card input[name="automation_preset"]').forEach((radio) => radio.addEventListener("change", () => {
    document.querySelectorAll(".mode-card").forEach((card) => card.classList.toggle("selected", card.querySelector("input")?.checked));
  }));
  document.querySelector("[data-quick-add-printer]")?.addEventListener("click", () => showPrinterModal(null, null, () => loadSettings()));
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

function showPrinterModal(existing = null, prefill = null, onSaved = null) {
  const isEdit = !!existing;
  const source = existing || prefill || {};
  const discovered = state.printerData?.discovered || [];
  const initRole = source.role || (prefill?.recommended_role) || (prefill?.color === false ? "bw" : prefill?.color === true ? "color" : "both");
  const initColor = source.color !== undefined && source.color !== null ? source.color : initRole !== "bw";
  const initDuplex = source.duplex === true;
  const sizes = new Set(Array.isArray(source.paper_sizes) && source.paper_sizes.length ? source.paper_sizes : ["A4"]);
  const driverPicker = !isEdit && discovered.length
    ? `<label class="field"><span>Choose connected driver printer (optional)</span><select data-driver-pick><option value="">Enter queue name manually…</option>${discovered.map((drv) => `<option value="${esc(drv.name)}" ${source.name === drv.name ? "selected" : ""}>${esc(drv.name)}${drv.color === false ? " · B&W driver" : drv.color === true ? " · Color driver" : ""}${drv.status === "ready" ? " · Ready" : ""}</option>`).join("")}</select></label>`
    : "";
  const roles = [["bw", "B&W prints only", "Best for mono tanks/lasers like Canon L3110 or HP LaserJet."],
    ["color", "Color prints only", "Best for saving color ink by sending only color jobs here (e.g. HP 540)."],
    ["both", "Both B&W & Color", "Use this printer as fallback for any print type."]];
  showModal(isEdit ? `Edit printer · ${existing.display_name || existing.name}` : "Add printer", `<form class="settings-form" data-printer-form>
    ${driverPicker}
    <div class="field-row"><label class="field"><span>Printer queue / driver name</span><input name="name" maxlength="160" value="${esc(source.name || "")}" placeholder="e.g. Canon_L3110_Series or HP_540" required></label>
    <label class="field"><span>Friendly label for shop</span><input name="display_name" maxlength="80" value="${esc(source.display_name || source.name || "")}" placeholder="e.g. Counter B&amp;W (Canon L3110)"></label></div>
    <fieldset class="option-box"><legend>Auto-selection role</legend><div class="role-radio-grid">${roles.map(([val, title, hint]) =>
      `<label class="role-option ${initRole === val ? "selected" : ""}"><input type="radio" name="role" value="${val}" ${initRole === val ? "checked" : ""}><span><strong>${esc(title)}</strong><small>${esc(hint)}</small></span></label>`
    ).join("")}</div></fieldset>
    <fieldset class="option-box"><legend>Capabilities &amp; paper sizes</legend><div class="option-grid">
      <label class="checkbox-line"><input name="color" type="checkbox" ${initColor ? "checked" : ""}> Printer hardware supports color</label>
      <label class="checkbox-line"><input name="duplex" type="checkbox" ${initDuplex ? "checked" : ""}> Supports double-sided (duplex)</label>
      <label class="checkbox-line"><input name="is_default" type="checkbox" ${source.is_default ? "checked" : ""}> Default printer for this role</label>
      <label class="checkbox-line"><input name="enabled" type="checkbox" ${source.enabled !== false ? "checked" : ""}> Enabled for automatic routing</label>
    </div><div class="option-grid paper-check-row">${["A4", "A3", "LEGAL", "LETTER"].map((sz) =>
      `<label class="checkbox-line"><input name="paper_sizes" type="checkbox" value="${sz}" ${sizes.has(sz) ? "checked" : ""}> ${sz}</label>`
    ).join("")}</div></fieldset>
    <p class="form-error" role="alert" data-printer-error></p>
    <div class="detail-actions"><button class="btn accent" type="submit">${isEdit ? "Save printer changes" : "Save printer"}</button><button type="button" class="btn secondary" data-modal-close>Cancel</button></div>
  </form>`);
  const form = state.modal?.querySelector("[data-printer-form]");
  if (!form) return;
  form.querySelector("[data-driver-pick]")?.addEventListener("change", (event) => {
    const selected = discovered.find((d) => d.name === event.target.value);
    if (!selected) return;
    form.elements.name.value = selected.name;
    if (!form.elements.display_name.value.trim() || discovered.some((d) => d.name === form.elements.display_name.value.trim())) {
      form.elements.display_name.value = selected.name;
    }
    const role = selected.recommended_role || (selected.color === false ? "bw" : selected.color === true ? "color" : "both");
    const radio = form.querySelector(`input[name="role"][value="${role}"]`);
    if (radio) {
      radio.checked = true;
      form.querySelectorAll(".role-option").forEach((el) => el.classList.toggle("selected", el.querySelector("input")?.checked));
    }
    form.elements.color.checked = selected.color === null ? role !== "bw" : Boolean(selected.color);
    form.elements.duplex.checked = Boolean(selected.duplex);
    const drvSizes = new Set(Array.isArray(selected.paper_sizes) && selected.paper_sizes.length ? selected.paper_sizes : ["A4"]);
    form.querySelectorAll('input[name="paper_sizes"]').forEach((cb) => { cb.checked = drvSizes.has(cb.value); });
  });
  form.querySelectorAll('input[name="role"]').forEach((radio) => radio.addEventListener("change", () => {
    form.querySelectorAll(".role-option").forEach((el) => el.classList.toggle("selected", el.querySelector("input")?.checked));
    if (radio.value === "bw") form.elements.color.checked = false;
    else if (radio.value === "color") form.elements.color.checked = true;
  }));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errBox = form.querySelector("[data-printer-error]");
    const btn = form.querySelector('[type="submit"]');
    const data = new FormData(form);
    const paperSizes = data.getAll("paper_sizes");
    const payload = {
      name: String(data.get("name") || "").trim(),
      display_name: String(data.get("display_name") || "").trim() || String(data.get("name") || "").trim(),
      role: data.get("role") || "both",
      color: data.has("color"),
      duplex: data.has("duplex"),
      paper_sizes: paperSizes.length ? paperSizes : ["A4"],
      is_default: data.has("is_default"),
      enabled: data.has("enabled"),
      driver_name: source.driver_name || "",
      source: source.source || (prefill ? "driver" : "manual"),
    };
    errBox.textContent = "";
    btn.disabled = true;
    try {
      if (isEdit) await api(`/api/admin/printers/${encodeURIComponent(existing.id)}`, { method: "PATCH", body: payload });
      else await api("/api/admin/printers", { method: "POST", body: payload });
      closeModal();
      toast(isEdit ? "Printer updated." : "Printer added.", "success");
      if (typeof onSaved === "function") await onSaved();
      else await loadAgents();
    } catch (error) {
      btn.disabled = false;
      errBox.textContent = error.message;
    }
  });
}

async function loadAgents() {
  const ctx = viewContext("agents");
  const canManage = ownerCan("settings.manage");
  const [agentRes, printerRes, settingsRes] = await Promise.all([
    api("/api/admin/agents").catch(() => ({ agents: [] })),
    api("/api/admin/printers"),
    canManage ? api("/api/admin/settings").catch(() => null) : Promise.resolve(null),
  ]);
  if (!viewCurrent(ctx)) return;
  state.agents = agentRes.agents || [];
  state.printerData = printerRes;
  if (settingsRes?.settings) state.settings = settingsRes.settings;
  const printing = state.settings?.printing || printerRes.printing || {};
  const preset = automationPresetKey(printing);
  const presetLabel = { manual: "Manual desk", agent_approve: "Agent + approval", handsfree: "Hands-free auto-print" }[preset];
  const configured = printerRes.printers || [];
  const discovered = printerRes.discovered || [];
  const unconfigured = printerRes.unconfigured || [];
  const previewStrip = renderRoutingPreviewStrip(printerRes.routing_preview || []);
  const cards = state.agents.map(renderAgentCard).join("");
  const command = `python3 print_agent/agent.py pair --url ${location.origin} --name "Shop printer"`;

  const configuredCards = configured.length
    ? `<div class="printer-cards-grid">${configured.map((printer) => {
        const driverBadge = printer.driver_status === "ready" ? '<span class="status-badge completed">Driver ready</span>'
          : printer.driver_status === "not_connected" ? '<span class="status-badge awaiting_payment">Not detected</span>'
          : `<span class="status-badge offline">${esc(pretty(printer.driver_status))}</span>`;
        return `<article class="printer-config-card ${printer.enabled ? "" : "is-paused"}" data-printer-card="${esc(printer.id)}">
          <div class="printer-card-top"><div><div class="printer-title-row"><strong>${esc(printer.display_name || printer.name)}</strong>${printer.is_default ? '<span class="printer-tag default-tag">Default</span>' : ""}<span class="printer-tag role-${esc(printer.role)}">${esc(printerRoleLabel(printer.role))}</span></div>
          <small class="micro">Queue: <code>${esc(printer.name)}</code>${printer.driver_name ? ` · ${esc(printer.driver_name)}` : ""}</small></div>
          <div class="printer-card-badges">${driverBadge}${printer.enabled ? "" : '<span class="status-badge paused">Paused</span>'}</div></div>
          <div class="printer-capabilities micro">${printer.color === false ? "B&amp;W hardware" : "Color capable"} · ${printer.duplex ? "Duplex" : "Simplex only"} · ${esc((printer.paper_sizes || ["A4"]).join(", "))}${printer.agent_name ? ` · via ${esc(printer.agent_name)}` : ""}</div>
          ${canManage ? `<div class="detail-actions"><button type="button" class="btn secondary small" data-edit-printer="${esc(printer.id)}">Edit</button><button type="button" class="btn subtle small" data-toggle-printer="${esc(printer.id)}" data-enabled="${printer.enabled ? "1" : "0"}">${printer.enabled ? "Pause" : "Enable"}</button><button type="button" class="btn danger small" data-delete-printer="${esc(printer.id)}">Remove</button></div>` : ""}
        </article>`;
      }).join("")}</div>`
    : emptyState("No printers configured yet", discovered.length ? "Click Auto-configure from drivers above to import your connected B&W and Color printers in one step." : "Click Add printer to set up your B&W and Color printers, or pair a shop computer to auto-detect connected drivers.");

  const discoveredBlock = discovered.length
    ? `<section class="surface admin-panel detail-section"><div class="admin-panel-head"><div><h2>Connected printer drivers (${discovered.length})</h2><p>${unconfigured.length ? `${unconfigured.length} unconfigured driver${unconfigured.length === 1 ? "" : "s"} found on OS / paired Print Agents.` : "All detected printer drivers match a configured printer profile."}</p></div>
      ${canManage && unconfigured.length ? `<div class="detail-actions"><button type="button" class="btn accent small" data-auto-configure="0">Auto-configure ${unconfigured.length} driver${unconfigured.length === 1 ? "" : "s"}</button></div>` : ""}</div>
      ${unconfigured.length ? `<div class="discovered-driver-list">${unconfigured.map((drv, idx) => `<div class="discovered-driver-row"><div><strong>${esc(drv.name)}</strong><small class="micro">${drv.color === false ? "B&amp;W driver" : drv.color === true ? "Color driver" : "Color unknown"} · ${drv.duplex ? "Duplex" : "Simplex"}${drv.recommended_role ? ` · Suggested: ${esc(printerRoleLabel(drv.recommended_role))}` : ""}${drv.driver_name ? ` · ${esc(drv.driver_name)}` : ""}</small></div>${canManage ? `<button type="button" class="btn secondary small" data-import-driver="${idx}">Add &amp; configure</button>` : ""}</div>`).join("")}</div>` : ""}</section>`
    : "";

  ownerContent(`<section class="surface admin-panel"><div class="admin-panel-head"><div><span class="counter-kicker">Auto-routing · ${esc(presetLabel)}</span><h2>Shop printers &amp; automation</h2><p>Blue Quire sends B&amp;W jobs to your B&amp;W printer and color jobs to your Color printer automatically.</p></div>
    <div class="detail-actions"><button type="button" class="btn secondary small" data-refresh-agents>${icon("refresh")} Scan drivers</button>${canManage && discovered.length ? `<button type="button" class="btn secondary small" data-auto-configure="1">Auto-configure &amp; enable</button>` : ""}${canManage ? `<button type="button" class="btn accent small" data-add-printer>+ Add printer</button>` : ""}</div></div>
    ${previewStrip}
    ${canManage ? `<form class="workflow-bar" data-workflow-quick><div class="automation-mode-compact">${renderAutomationPresetCards(printing)}</div><div class="action-row"><label class="checkbox-line"><input type="checkbox" name="auto_select_by_driver" ${printing.auto_select_by_driver !== false ? "checked" : ""}> Auto-match unconfigured drivers by color capability</label><button type="submit" class="btn secondary small">Save automation mode</button></div></form>` : ""}</section>
    ${discoveredBlock}
    <section class="surface admin-panel detail-section"><div class="admin-panel-head"><div><h2>Configured printers (${configured.length})</h2><p>Add, edit, pause, or remove B&amp;W and Color printers. Setting dedicated B&amp;W rules avoids using costly color ink on B&amp;W orders.</p></div>${canManage ? `<button type="button" class="btn secondary small" data-add-printer>+ Add printer</button>` : ""}</div>
    ${configuredCards}</section>
    <section class="surface admin-panel detail-section"><div class="admin-panel-head"><div><h2>Shop computer Print Agents</h2><p>Runs locally via outbound HTTPS polling so Blue Quire can send jobs to USB or LAN printers.</p></div>${canManage ? `<button class="btn secondary small" data-new-pairing>Connect shop computer</button>` : ""}</div>
    ${state.pairing && canManage ? `<div class="notice detail-section"><div><strong>Pairing code expires ${esc(dateTime(state.pairing.expires_at))}</strong><div class="code-box">${esc(state.pairing.code)}</div><p>Run this on the shop computer, then enter the code when prompted:</p><div class="code-box">${esc(command)}</div><button class="btn secondary small" data-copy-pair>Copy command</button></div></div>` : ""}
    ${cards || emptyState("No Print Agent paired", "Click Connect shop computer to generate a one-time pairing code.")}
    <details class="agent-install-fold detail-section"><summary>First-time setup &amp; test page commands</summary><div class="content-grid equal detail-section"><div class="surface panel"><h3>1. Pair &amp; detect drivers</h3><ol class="plain-list"><li>Run <code>python3 print_agent/agent.py discover</code> to check local drivers.</li><li>Run <code>python3 print_agent/agent.py pair --url ${esc(location.origin)} --name "Shop printer"</code>.</li><li>Run <code>python3 print_agent/agent.py test --printer "Your Printer Name"</code>.</li></ol><p class="micro">Windows uses PowerShell + SumatraPDF (<code>SMX_SUMATRA_PATH</code>). Linux/macOS uses CUPS (<code>lpoptions</code> / <code>lp</code>).</p></div>
      <div class="surface panel"><h3>2. Keep the print worker running</h3><p>Start the agent loop with <code>python3 print_agent/agent.py run</code> on the computer plugged into your printers.</p><button class="btn secondary small" data-go-print-settings>Advanced print limits</button></div></div></details></section>`);

  document.querySelector("[data-refresh-agents]")?.addEventListener("click", () => void loadAgents());
  document.querySelectorAll("[data-add-printer]").forEach((btn) => btn.addEventListener("click", () => showPrinterModal(null, null, () => loadAgents())));
  document.querySelectorAll("[data-import-driver]").forEach((btn) => btn.addEventListener("click", () => {
    const drv = unconfigured[Number(btn.dataset.importDriver)];
    if (drv) showPrinterModal(null, drv, () => loadAgents());
  }));
  document.querySelectorAll("[data-edit-printer]").forEach((btn) => btn.addEventListener("click", () => {
    const found = configured.find((item) => item.id === btn.dataset.editPrinter);
    if (found) showPrinterModal(found, null, () => loadAgents());
  }));
  document.querySelectorAll("[data-toggle-printer]").forEach((btn) => btn.addEventListener("click", async () => {
    const enableNext = btn.dataset.enabled !== "1";
    try {
      await api(`/api/admin/printers/${encodeURIComponent(btn.dataset.togglePrinter)}`, { method: "PATCH", body: { enabled: enableNext } });
      toast(enableNext ? "Printer enabled." : "Printer paused.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-delete-printer]").forEach((btn) => btn.addEventListener("click", async () => {
    const found = configured.find((item) => item.id === btn.dataset.deletePrinter);
    if (!confirm(`Remove printer "${found?.display_name || found?.name || "this printer"}" from shop configuration?`)) return;
    try {
      await api(`/api/admin/printers/${encodeURIComponent(btn.dataset.deletePrinter)}`, { method: "DELETE" });
      toast("Printer removed.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  }));
  document.querySelectorAll("[data-auto-configure]").forEach((btn) => btn.addEventListener("click", async () => {
    const enableAuto = btn.dataset.autoConfigure === "1";
    btn.disabled = true;
    try {
      const res = await api("/api/admin/printers/auto-configure", { method: "POST", body: enableAuto ? { enable_automatic: true, manual_approval: true } : {} });
      toast(res.added ? `Configured ${res.added} connected printer${res.added === 1 ? "" : "s"}.` : "Refreshed printer driver profiles.", "success");
      await loadAgents();
    } catch (error) { btn.disabled = false; toast(error.message, "error"); }
  }));
  document.querySelector("[data-workflow-quick]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const flags = presetToPrintingFlags(data.get("automation_preset"));
    const nextPrinting = { ...printing, ...flags, auto_select_by_driver: data.has("auto_select_by_driver") };
    try {
      await api("/api/admin/settings", { method: "PUT", body: { key: "printing", value: nextPrinting } });
      toast("Printing automation mode saved.", "success");
      await loadAgents();
    } catch (error) { toast(error.message, "error"); }
  });
  document.querySelectorAll('.workflow-bar input[name="automation_preset"]').forEach((radio) => radio.addEventListener("change", () => {
    document.querySelectorAll(".workflow-bar .mode-card").forEach((card) => card.classList.toggle("selected", card.querySelector("input")?.checked));
  }));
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
  const printers = (agent.printers || []).length ? agent.printers.map((printer) => `<div class="printer-line"><span class="status-badge ${printer.status === "ready" ? "completed" : "offline"}">${esc(pretty(printer.status))}</span><span>${esc(printer.name)}${printer.is_default ? ", default" : ""}</span><small>${printer.color === null ? "color unknown" : printer.color ? "color" : "B&W"}, ${printer.duplex === null ? "duplex unknown" : printer.duplex ? "duplex" : "simplex"}${printer.recommended_role ? ` · ${esc(printerRoleLabel(printer.recommended_role))}` : ""}</small></div>`).join("") : `<p class="micro">No printer has reported yet. Start the local agent to discover printers.</p>`;
  return `<article class="agent-card"><div class="agent-card-head"><div><strong>${esc(agent.name)}</strong><div class="table-secondary">${esc(agent.version || "Agent version unknown")}, last heartbeat ${esc(dateTime(agent.last_heartbeat_at))}</div></div>${statusBadge(agent.revoked_at ? "revoked" : agent.status)}</div>
    <div class="printer-list">${printers}</div>${agent.active_job_id ? `<p class="micro">Active job: ${esc(agent.active_job_id)}</p>` : ""}${agent.last_error ? ownerNotice(agent.last_error, "error") : ""}
    ${!agent.revoked_at ? `<div class="detail-actions"><button class="btn danger small" data-revoke-agent="${esc(agent.id)}">Revoke device</button></div>` : ""}</article>`;
}

function renderActivityRows(activity) {
  return activity.map((item) => {
    const details = Object.entries(item.details || {}).slice(0, 4).map(([key, value]) => `${pretty(key)}: ${String(value)}`).join(", ");
    return `<tr><td><span class="table-primary">${esc(pretty(item.action))}</span><div class="table-secondary">${esc(pretty(item.entity_type))}${item.entity_id ? `, ${esc(item.entity_id.slice(0, 8))}` : ""}</div></td><td>${esc(item.actor_name || "System")}${details ? `<div class="table-secondary">${esc(details)}</div>` : ""}</td><td>${esc(dateTime(item.created_at))}</td></tr>`;
  }).join("");
}

async function loadStaff() {
  const ctx = viewContext("staff");
  const [result, activityResult] = await Promise.all([api("/api/admin/staff"), api("/api/admin/audit")]);
  if (!viewCurrent(ctx)) return;
  const staff = result.staff || [];
  const activity = activityResult.activity || [];
  const permissionInputs = (selected = {}) => STAFF_PERMISSIONS.filter(ownerCan).map((permission) => `<label class="checkbox-line"><input type="checkbox" name="permission" value="${permission}" ${selected[permission] ? "checked" : ""}> ${esc(pretty(permission))}</label>`).join("");
  const canEdit = (member) => member.id !== state.owner.user.id && Object.entries(member.permissions || {}).every(([permission, granted]) => !granted || ownerCan(permission));
  const cards = staff.map((member) => `<article class="agent-card"><div class="agent-card-head"><div><strong>${esc(member.name)}</strong><div class="table-secondary">${esc(member.email)}, added ${esc(dateTime(member.created_at))}</div></div>${statusBadge(member.is_active ? "active" : "offline")}</div>
    ${canEdit(member) ? `<form class="settings-form staff-permissions" data-staff-permissions="${esc(member.id)}"><div class="option-grid">${permissionInputs(member.permissions)}</div><div class="detail-actions"><button class="btn secondary small" type="submit">Save permissions</button><button class="btn subtle small" type="button" data-staff-toggle="${esc(member.id)}" data-enabled="${member.is_active ? "1" : "0"}">${member.is_active ? "Disable access" : "Re-enable access"}</button><button class="btn subtle small" type="button" data-staff-reset="${esc(member.id)}" data-name="${esc(member.name)}">Password link</button></div></form>` : `<p class="micro">Access is managed by another authorised administrator.</p>`}</article>`).join("");
  ownerContent(`<section class="surface admin-panel"><div class="admin-panel-head"><div><h2>Add staff login</h2><p>Staff can only use the permissions you select for this shop.</p></div></div>
    <form class="settings-form" data-create-staff><div class="field-row three"><label class="field"><span>Full name</span><input name="name" maxlength="120" required></label><label class="field"><span>Email address</span><input name="email" type="email" required></label><label class="field"><span>Temporary password</span><input name="password" type="password" minlength="12" autocomplete="new-password" required></label></div><fieldset class="option-box"><legend>Permissions</legend><div class="option-grid">${permissionInputs({ "orders.view": true })}</div></fieldset><div class="action-row"><span class="micro">Share the temporary password securely and ask staff to change it.</span><button class="btn" type="submit">Create staff login</button></div></form></section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Current staff</h2><p>${staff.length} staff account${staff.length === 1 ? "" : "s"} assigned to this shop.</p></div><button class="btn secondary small" data-refresh-staff>Refresh</button></div>${cards || emptyState("No staff logins", "Add a team member when someone else needs to handle orders.")}</section>
    <section class="surface admin-panel detail-section spaced"><div class="admin-panel-head"><div><h2>Recent activity</h2><p>Recent changes to orders, staff access, payments, and shop settings.</p></div></div>${activity.length ? `<div class="table-wrap"><table><thead><tr><th>Change</th><th>By</th><th>When</th></tr></thead><tbody data-audit-body>${renderActivityRows(activity)}</tbody></table></div>${activityResult.has_more && activityResult.next_cursor ? `<div class="pagination"><span></span><button class="btn secondary small" type="button" data-more-audit="${esc(activityResult.next_cursor)}">Load older activity</button></div>` : ""}` : emptyState("No activity yet", "Shop changes will appear here.")}</section>`);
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
  document.querySelectorAll("[data-staff-reset]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try { window.AccountPages.showResetLink(await api(`/api/admin/staff/${button.dataset.staffReset}/reset-link`, { method: "POST", body: {} }), button.dataset.name); }
    catch (error) { toast(error.message, "error"); }
    finally { button.disabled = false; }
  }));
  document.querySelector("[data-refresh-staff]")?.addEventListener("click", () => void loadStaff());
  document.querySelector("[data-more-audit]")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try {
      const next = await api(`/api/admin/audit?limit=100&cursor=${encodeURIComponent(btn.dataset.moreAudit)}`);
      if (!viewCurrent(ctx)) return;
      document.querySelector("[data-audit-body]")?.insertAdjacentHTML("beforeend", renderActivityRows(next.activity || []));
      if (next.has_more && next.next_cursor) { btn.dataset.moreAudit = next.next_cursor; btn.disabled = false; }
      else btn.parentElement?.remove();
    } catch (error) { btn.disabled = false; toast(error.message, "error"); }
  });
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
  document.querySelector("[data-password-form]")?.addEventListener("submit", async (event) => {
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

function updateUnreadBadge() {
  const unread = (state.notifications || []).filter((item) => !item.read_at).length;
  const badge = document.querySelector("[data-unread-count]");
  if (badge) badge.textContent = unread ? String(unread) : "";
}

async function refreshNotifications() {
  if (!state.owner?.shop || !ownerCan("orders.view")) return;
  const ctx = viewContext("notifications");
  try {
    const result = await api("/api/admin/notifications");
    if (!viewCurrent(ctx)) return;
    state.notifications = result.notifications || [];
    updateUnreadBadge();
    window.AccountPages.announce(window.AccountPages.freshAlerts(state.notifications, state.owner.shop.slug));
  } catch {}
}

function renderNotificationModalContent() {
  const list = state.notifications || [];
  const content = list.length ? list.map((item) => `<article class="agent-card"><div class="agent-card-head"><strong>${esc(item.title)}</strong>${item.read_at ? "" : `<span class="status-badge pending">New</span>`}</div><p>${esc(item.message)}</p><small class="micro">${esc(dateTime(item.created_at))}</small>${!item.read_at ? `<button class="btn subtle small" data-read-notification="${esc(item.id)}">Mark read</button>` : ""}</article>`).join("") : emptyState("No notifications", "Shop updates will appear here.");
  const unread = list.some((item) => !item.read_at);
  return `<div class="alert-tools"><label class="checkbox-line"><input type="checkbox" data-sound ${window.AccountPages.soundOn() ? "checked" : ""}> Play a sound for new orders</label>${unread ? '<button type="button" class="btn subtle small" data-read-all>Mark all read</button>' : ""}</div>${content}`;
}

async function showNotifications() {
  const ctx = viewContext("notification-dialog");
  if (!state.owner?.shop) { toast("Select a shop to view its notifications."); return; }
  const bindDialogActions = () => {
    document.querySelector("[data-sound]")?.addEventListener("change", (event) => window.AccountPages.setSound(event.target.checked));
    document.querySelector("[data-read-all]")?.addEventListener("click", async () => {
      const prev = structuredClone(state.notifications || []);
      const stamp = new Date().toISOString();
      state.notifications = prev.map((item) => (item.read_at ? item : { ...item, read_at: stamp }));
      updateUnreadBadge();
      const modalBody = state.modal?.querySelector(".modal-notifications-body");
      if (modalBody) { modalBody.innerHTML = renderNotificationModalContent(); bindDialogActions(); }
      try { await api("/api/admin/notifications/read-all", { method: "POST", body: {} }); }
      catch (error) {
        state.notifications = prev; updateUnreadBadge();
        if (modalBody) { modalBody.innerHTML = renderNotificationModalContent(); bindDialogActions(); }
        toast(error.message, "error");
      }
    });
    document.querySelectorAll("[data-read-notification]").forEach((button) => button.addEventListener("click", async () => {
      const targetId = button.dataset.readNotification;
      const prev = structuredClone(state.notifications || []);
      state.notifications = prev.map((item) => (item.id === targetId ? { ...item, read_at: new Date().toISOString() } : item));
      updateUnreadBadge();
      const modalBody = state.modal?.querySelector(".modal-notifications-body");
      if (modalBody) { modalBody.innerHTML = renderNotificationModalContent(); bindDialogActions(); }
      try { await api(`/api/admin/notifications/${targetId}/read`, { method: "POST", body: {} }); }
      catch (error) {
        state.notifications = prev; updateUnreadBadge();
        if (modalBody) { modalBody.innerHTML = renderNotificationModalContent(); bindDialogActions(); }
        toast(error.message, "error");
      }
    }));
  };
  try {
    const result = await api("/api/admin/notifications");
    if (!viewCurrent(ctx)) return;
    state.notifications = result.notifications || [];
    updateUnreadBadge();
    showModal("Shop notifications", `<div class="modal-notifications-body">${renderNotificationModalContent()}</div>`);
    bindDialogActions();
  } catch (error) { toast(error.message, "error"); }
}
