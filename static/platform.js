"use strict";

// Platform console. Loaded only on /platform, before app.js, whose shared
// helpers (state, api, esc, money, showModal, ownerContent…) it uses at run time.
window.PlatformConsole = (() => {
  const NAV = [
    ["Business", [["overview", "Revenue", "overview"], ["shops", "Shops", "platform"], ["billing", "Plans & payments", "receipt"]]],
    ["Network", [["operations", "Operations", "queue"], ["finance", "Shop collections", "payments"]]],
    ["Security", [["activity", "Audit trail", "lock"]]],
  ];
  const VIEWS = NAV.flatMap(([, items]) => items);
  const COPY = {
    overview: ["Revenue", "What Blue Quire earns, and which shops need a follow-up."],
    shops: ["Shops", "Every shop, its plan and how much of it is used."],
    billing: ["Plans & payments", "Set prices and limits, and record what shops pay you."],
    operations: ["Operations", "Orders, print queues and printer connections in every shop."],
    finance: ["Shop collections", "Money shops collected from their customers. It is not Blue Quire income."],
    activity: ["Audit trail", "The latest 100 actions by platform administrators."],
  };
  const METHODS = { upi: "UPI", bank: "Bank transfer", cash: "Cash", other: "Other", complimentary: "Complimentary (free)" };
  const ui = { range: 12, query: "", filter: "all", allPayments: false, busy: false, observer: null };

  const count = value => new Intl.NumberFormat("en-IN").format(Number(value) || 0);
  const rupees = paise => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: paise % 100 ? 2 : 0, maximumFractionDigits: 2 }).format((Number(paise) || 0) / 100);
  const day = (iso, options = { day: "numeric", month: "short" }) => iso ? new Intl.DateTimeFormat("en-IN", { ...options, timeZone: "Asia/Kolkata" }).format(new Date(iso.length === 10 ? iso + "T12:00:00+05:30" : iso)) : "—";
  const fullDay = iso => day(iso, { day: "numeric", month: "short", year: "numeric" });
  const monthName = (key, long = false) => new Intl.DateTimeFormat("en-IN", { month: long ? "long" : "short", ...(long ? { year: "numeric" } : {}), timeZone: "Asia/Kolkata" }).format(new Date(key + "-15T12:00:00+05:30"));
  const plural = (n, word) => `${count(n)} ${word}${Number(n) === 1 ? "" : "s"}`;
  const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());

  const data = () => state.platformData;
  const billing = () => data().billing;
  const shopList = () => data().shops.map(shop => ({ ...shop, plan: billing().shops[shop.id] }));
  const planById = id => billing().plans.find(plan => plan.id === id);

  const STATUS = { active: ["Paid", "good"], trial: ["Free month", "info"], due: ["Payment due", "warn"], free: ["Free", "quiet"] };
  function planBadge(shop) {
    const [label, tone] = shop.status !== "active" ? ["Suspended", "bad"] : !shop.approved_at ? ["Waiting", "warn"] : STATUS[shop.plan.status];
    return `<span class="pf-badge ${tone}">${esc(label)}</span>`;
  }
  // The tone belongs to the limit that is actually close, not to both.
  function meter(usage, kind) {
    const used = usage[`${kind}s`], limit = usage[`${kind}_limit`], percent = usage[`${kind}_percent`], { warn_percent: warn, pause_percent: pause } = billing().rules;
    const tone = used * 100 >= limit * pause ? "paused" : used * 100 >= limit * warn ? "warning" : "";
    return `<span class="pf-meter ${tone}"><svg aria-hidden="true"><rect class="pf-meter-track" width="100%" height="6" rx="3"/><rect class="pf-meter-fill" width="${Math.min(100, percent)}%" height="6" rx="3"/></svg><span>${count(used)} of ${count(limit)}</span></span>`;
  }
  function closest(usage) {
    const kind = usage.page_percent > usage.order_percent ? "page" : "order";
    return { percent: usage[`${kind}_percent`], text: `${count(usage[`${kind}s`])} of ${count(usage[`${kind}_limit`])} ${kind}s used` };
  }

  const requestName = id => id === "extra" ? "an extra pack" : planById(id).name;
  const requestPay = p => p.requested_plan_id === "extra" ? { kind: "extra" } : { plan_id: p.requested_plan_id };
  // One row per shop: the most urgent reason to contact it.
  function followUps() {
    const soon = iso => iso && new Date(iso) - Date.now() < 7 * 864e5;
    return shopList().filter(shop => shop.status === "active").map(shop => {
      const p = shop.plan;
      if (!shop.approved_at) return { shop, rank: -1, tone: "info", text: `Signed up on ${day(shop.created_at)}. Call and approve.`, approve: true };
      if (p.status === "due") return { shop, rank: 0, tone: "bad", text: `${p.plan_name} payment is due. Drops to Free on ${day(p.ends_at)}.`, pay: { plan_id: p.plan_id } };
      if (p.level === "paused") return { shop, rank: 1, tone: "bad", text: `New orders are paused. ${closest(p).text}.`, pay: requestPay(p) };
      if (p.requested_plan_id) return { shop, rank: 2, tone: "info", text: `Asked for ${requestName(p.requested_plan_id)} on ${day(p.requested_at)}.`, pay: requestPay(p) };
      if (p.status === "active" && soon(p.ends_at) && !p.next_plan_id) return { shop, rank: 3, tone: "warn", text: `${p.plan_name} renews on ${day(p.ends_at)}.`, pay: { plan_id: p.plan_id } };
      if (["full", "warning"].includes(p.level)) return { shop, rank: 4, tone: "warn", text: `${closest(p).text}. Resets ${day(p.resets_at)}.`, pay: {} };
      if (p.status === "trial" && soon(p.ends_at) && !p.next_plan_id) return { shop, rank: 5, tone: "info", text: `Free month ends on ${day(p.ends_at)}.`, pay: {} };
      return null;
    }).filter(Boolean).sort((a, b) => a.rank - b.rank || closest(b.shop.plan).percent - closest(a.shop.plan).percent);
  }

  /* ---------- Charts ---------- */

  function ticks(max) {
    if (max <= 0) return [0, 50000, 100000];
    const raw = max / 3, power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map(n => n * power).find(n => n >= raw);
    return Array.from({ length: Math.ceil(max / step) + 1 }, (_, i) => i * step);
  }
  const shortRupees = paise => {
    const value = paise / 100;
    return value >= 1e5 ? `₹${+(value / 1e5).toFixed(1)}L` : value >= 1e4 ? `₹${+(value / 1e3).toFixed(1)}K` : `₹${count(Math.round(value))}`;
  };
  const CHARTS = {
    mrr: { label: "Monthly recurring revenue", series: [["mrr_paise", "Monthly recurring", "one"]], line: true },
    income: { label: "Income received", series: [["plans_paise", "Plans", "one"], ["extras_paise", "Extra orders", "two"]] },
  };
  function chart(name) {
    const { label, series } = CHARTS[name], months = billing().months.slice(-ui.range);
    return `<div class="pf-chart" data-chart="${name}" tabindex="0" role="img" aria-label="${label} by month. Use the left and right arrow keys to read values, or open the table below."></div>
      <details class="pf-table-view"><summary>Show as a table</summary><div class="table-wrap"><table><thead><tr><th>Month</th>${series.map(s => `<th class="num">${s[1]}</th>`).join("")}</tr></thead>
      <tbody>${months.map(m => `<tr><td>${monthName(m.month, true)}</td>${series.map(s => `<td class="num">${rupees(m[s[0]])}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
  }
  function drawChart(box, animate) {
    const { series, line } = CHARTS[box.dataset.chart], months = billing().months.slice(-ui.range);
    const width = box.clientWidth, height = box.clientHeight;
    if (!width || !height) return;
    const totals = months.map(m => series.reduce((sum, s) => sum + m[s[0]], 0));
    const marks = ticks(Math.max(...totals)), top = marks.at(-1);
    const left = 52, right = 14, up = 14, down = 28, plotW = width - left - right, plotH = height - up - down, slot = plotW / months.length;
    const x = i => left + slot * (i + .5), y = value => up + plotH * (1 - value / top);
    const every = Math.ceil(months.length / Math.max(1, Math.floor(plotW / 42)));
    let shapes = "";
    if (line) {
      const path = totals.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
      shapes = `<path class="pf-area" d="${path}L${x(totals.length - 1)} ${y(0)}L${x(0)} ${y(0)}Z"/><path class="pf-line" pathLength="1" d="${path}"/><circle class="pf-dot" cx="${x(totals.length - 1)}" cy="${y(totals.at(-1))}" r="5"/>`;
    } else {
      const w = Math.min(24, slot * .6);
      shapes = months.map((m, i) => {
        let base = 0;
        const parts = series.filter(s => m[s[0]] > 0);
        return `<g class="pf-column" data-i="${i}">${parts.map((s, n) => {
          const y0 = y(base) - (n ? 2 : 0), y1 = y(base += m[s[0]]), h = Math.max(1, y0 - y1), r = n === parts.length - 1 ? Math.min(4, h) : 0;
          return `<path class="pf-bar ${s[2]}" d="M${x(i) - w / 2} ${y0}v${-(h - r)}q0 ${-r} ${r} ${-r}h${w - 2 * r}q${r} 0 ${r} ${r}v${h - r}Z"/>`;
        }).join("")}</g>`;
      }).join("");
    }
    box.innerHTML = `<svg width="${width}" height="${height}" aria-hidden="true" class="${animate ? "pf-draw" : ""}">
      ${marks.map(v => `<line class="pf-grid" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="pf-tick" x="${left - 10}" y="${y(v) + 4}" text-anchor="end">${shortRupees(v)}</text>`).join("")}
      ${months.map((m, i) => (months.length - 1 - i) % every ? "" : `<text class="pf-tick" x="${x(i)}" y="${height - 6}" text-anchor="middle">${monthName(m.month)}</text>`).join("")}
      <line class="pf-cross" y1="${up}" y2="${up + plotH}"/>${shapes}<circle class="pf-dot pf-focus-dot" r="5"/></svg><div class="pf-tip" hidden></div>`;
    const tip = box.querySelector(".pf-tip"), cross = box.querySelector(".pf-cross"), focusDot = box.querySelector(".pf-focus-dot");
    let index = months.length - 1;
    const show = i => {
      index = Math.max(0, Math.min(months.length - 1, i));
      const m = months[index];
      tip.innerHTML = `<small>${monthName(m.month, true)}</small>${series.map(s => `<span><i class="${s[2]}"></i><strong>${rupees(m[s[0]])}</strong> ${s[1]}</span>`).join("")}`;
      tip.hidden = false;
      tip.style.left = `${Math.max(0, Math.min(width - tip.offsetWidth, x(index) - tip.offsetWidth / 2))}px`;
      tip.style.top = `${Math.max(0, y(totals[index]) - tip.offsetHeight - 14)}px`;
      box.classList.add("active");
      if (line) { cross.setAttribute("x1", x(index)); cross.setAttribute("x2", x(index)); focusDot.setAttribute("cx", x(index)); focusDot.setAttribute("cy", y(totals[index])); }
      box.querySelectorAll(".pf-column").forEach(g => g.classList.toggle("dim", Number(g.dataset.i) !== index));
    };
    const hide = () => { tip.hidden = true; box.classList.remove("active"); box.querySelectorAll(".dim").forEach(g => g.classList.remove("dim")); };
    box.onpointermove = event => show(Math.floor((event.clientX - box.getBoundingClientRect().left - left) / slot));
    box.onpointerleave = hide;
    box.onfocus = () => { if (box.matches(":focus-visible")) show(index); };
    box.onblur = hide;
    box.onkeydown = event => { const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key]; if (step) { event.preventDefault(); show(index + step); } };
  }
  function mountCharts(animate) {
    ui.observer?.disconnect();
    const boxes = [...document.querySelectorAll("[data-chart]")];
    boxes.forEach(box => { box.dataset.width = box.clientWidth; drawChart(box, animate); });
    ui.observer = new ResizeObserver(() => boxes.forEach(box => {
      if (box.isConnected && Number(box.dataset.width) !== box.clientWidth) { box.dataset.width = box.clientWidth; drawChart(box, false); }
    }));
    boxes.forEach(box => ui.observer.observe(box));
  }

  // Count headline numbers up once, when a view first opens.
  function countUp() {
    document.querySelectorAll("[data-count]").forEach(node => {
      const target = Number(node.dataset.count), format = node.dataset.format === "rupees" ? rupees : count, start = performance.now();
      if (!target) return;
      const step = now => {
        const t = Math.min(1, (now - start) / 650), eased = 1 - (1 - t) ** 4;
        node.textContent = format(t === 1 ? target : node.dataset.format === "rupees" ? Math.round(target * eased / 100) * 100 : Math.round(target * eased));
        if (t < 1 && node.isConnected) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    });
  }
  const figure = (value, format = "") => `<span data-count="${value}" data-format="${format}">${format === "rupees" ? rupees(value) : count(value)}</span>`;

  /* ---------- Views ---------- */

  function change(now, before, period) {
    const diff = now - before;
    if (!diff) return `<span class="pf-change">Same as ${period}</span>`;
    return `<span class="pf-change ${diff > 0 ? "up" : "down"}">${diff > 0 ? "▲" : "▼"} ${rupees(Math.abs(diff))} ${diff > 0 ? "more" : "less"} than ${period}</span>`;
  }
  const facts = items => `<dl class="pf-facts">${items.map(([label, value, note]) => `<div><dt>${label}</dt><dd>${value}</dd><small>${note}</small></div>`).join("")}</dl>`;
  const head = (title, note = "", action = "") => `<div class="pf-head"><div><h2>${title}</h2>${note ? `<p>${note}</p>` : ""}</div>${action}</div>`;

  function paymentRows(payments, withShop = true) {
    return payments.map(p => `<tr class="${p.voided_at ? "pf-void" : ""}"><td class="nowrap">${fullDay(p.received_on)}</td>${withShop ? `<td><strong>${esc(p.shop_name)}</strong></td>` : ""}
      <td>${p.kind === "plan" ? `${esc(planById(p.plan_id).name)}, ${plural(p.months, "month")}<small>${day(p.period_start)} to ${fullDay(p.period_end)}</small>` : `${count(p.orders)} extra orders<small>Until ${fullDay(p.period_end)}</small>`}</td>
      <td>${esc(METHODS[p.method])}${p.reference ? `<small>${esc(p.reference)}</small>` : ""}</td><td class="num"><strong>${rupees(p.amount_paise)}</strong>${p.voided_at ? "<small>Voided</small>" : ""}</td>
      <td class="pf-actions">${p.voided_at ? `<small>${esc(p.void_reason)}</small>` : `<button type="button" class="btn subtle small" data-void="${esc(p.id)}">Void</button>`}</td></tr>`).join("");
  }
  const paymentTable = (payments, withShop = true) => `<div class="table-wrap"><table class="pf-table"><thead><tr><th>Received</th>${withShop ? "<th>Shop</th>" : ""}<th>For</th><th>Method</th><th class="num">Amount</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>${paymentRows(payments, withShop)}</tbody></table></div>`;

  function overview() {
    const b = billing(), t = b.totals, a = data().analytics, last = b.months.at(-2), now = b.months.at(-1), items = followUps();
    const recent = b.payments.filter(p => !p.voided_at).slice(0, 4), biggest = Math.max(1, ...b.mix.map(m => m.shops));
    const secure = state.owner.user.two_step ? "" : `<section class="pf-card pf-secure"><div><strong>Protect this account</strong><p>It can open every shop. Add a code from your phone to the sign-in.</p></div><button type="button" class="btn secondary small" data-change-password>Set up two-step sign-in</button></section>`;
    return `${secure}<div class="pf-toolbar"><div class="pf-segment" role="group" aria-label="Chart period">${[6, 12].map(n => `<button type="button" data-range="${n}" aria-pressed="${ui.range === n}">${n} months</button>`).join("")}</div><span class="pf-asof">Updated ${esc(dateTime(data().as_of))}</span></div>
      <section class="pf-card pf-hero" aria-labelledby="mrr-title"><div class="pf-hero-main"><h2 id="mrr-title">Monthly recurring revenue</h2>
        <p class="pf-hero-number">${figure(t.mrr_paise, "rupees")}</p>${change(t.mrr_paise, last.mrr_paise, `the end of ${monthName(last.month, true)}`)}
        ${t.income_total_paise ? "" : `<p class="pf-start">No shop has paid yet. Record a shop’s first payment and your revenue starts here.</p>`}${chart("mrr")}</div>
        <div class="pf-hero-side">${facts([
          [`Received in ${monthName(now.month, true).split(" ")[0]}`, figure(t.income_month_paise, "rupees"), `${rupees(last.plans_paise + last.extras_paise)} in ${monthName(last.month, true).split(" ")[0]}`],
          ["Paying shops", figure(t.paying_shops), `of ${plural(a.shops, "shop")}`],
          ["In their free month", figure(t.trial_shops), "Not counted as revenue"],
          ["Average per paying shop", figure(t.paying_shops ? Math.round(t.mrr_paise / t.paying_shops / 100) * 100 : 0, "rupees"), "per month"],
        ])}</div></section>
      <div class="pf-columns"><section class="pf-card">${head("Follow up", items.length ? "New shops, payments and limits that need you." : "")}
        ${items.length ? `<ul class="pf-list">${items.slice(0, 6).map(item => `<li><button type="button" class="pf-row-main" data-shop-open="${esc(item.shop.id)}"><i class="pf-tone ${item.tone}"></i><span><strong>${esc(item.shop.name)}</strong><small>${esc(item.text)}</small></span></button>${item.approve ? `<button type="button" class="btn secondary small" data-shop-open="${esc(item.shop.id)}">Review</button>` : `<button type="button" class="btn secondary small" data-pay="${esc(item.shop.id)}" data-plan="${esc(item.pay.plan_id || "")}" data-kind="${item.pay.kind || "plan"}">Record payment</button>`}</li>`).join("")}</ul>${items.length > 6 ? `<button type="button" class="pf-link" data-go="shops">See all shops</button>` : ""}`
          : `<p class="pf-empty">Nobody needs a follow-up. Renewals, upgrade requests and shops near their limit appear here.</p>`}</section>
        <section class="pf-card">${head("Income received", "By the month you received it.", `<ul class="pf-legend"><li><i class="one"></i>Plans</li><li><i class="two"></i>Extra orders</li></ul>`)}${chart("income")}</section></div>
      <div class="pf-columns"><section class="pf-card">${head("Shops by plan", "Shops in their free month are not included.")}
        <ul class="pf-mix">${b.mix.map(m => `<li><span>${esc(m.name)}</span><svg aria-hidden="true"><rect width="${m.shops / biggest * 100}%" height="12" rx="4"/></svg><strong>${plural(m.shops, "shop")}</strong><small>${m.plan_id === "free" ? "No income" : `${rupees(m.mrr_paise)} a month`}</small></li>`).join("")}</ul></section>
        <section class="pf-card">${head("Latest payments", "", `<button type="button" class="pf-link" data-go="billing">All payments</button>`)}
        ${recent.length ? `<ul class="pf-list">${recent.map(p => `<li><button type="button" class="pf-row-main" data-shop-open="${esc(p.shop_id)}"><span><strong>${esc(p.shop_name)}</strong><small>${p.kind === "plan" ? `${esc(planById(p.plan_id).name)}, ${plural(p.months, "month")}` : `${count(p.orders)} extra orders`} · ${day(p.received_on)}</small></span></button><strong>${rupees(p.amount_paise)}</strong></li>`).join("")}</ul>` : `<p class="pf-empty">Payments you record appear here.</p>`}</section></div>
      <section class="pf-card pf-strip">${head("Network today", "", `<button type="button" class="pf-link" data-go="operations">Operations</button>`)}${facts([
        ["Active shops", count(a.active_shops), `${count(a.shops - a.active_shops)} suspended`],
        ["Customer orders", count(a.today_orders), `${count(a.open_orders)} still open`],
        ["Collected by shops", rupees(a.today_collected_paise), "Belongs to the shops"],
        ["Need a check", count(a.needs_attention), "Printer or payment problems"],
      ])}</section>`;
  }

  const FILTERS = [
    ["all", "All", () => true], ["waiting", "Waiting", s => !s.approved_at && s.status === "active"], ["paid", "Paid", s => s.plan.status === "active"], ["trial", "Free month", s => s.plan.status === "trial" && !!s.approved_at],
    ["free", "Free", s => s.plan.status === "free"], ["due", "Payment due", s => s.plan.status === "due"],
    ["limit", "Near limit", s => s.plan.level !== "ok"], ["suspended", "Suspended", s => s.status !== "active"],
  ];
  const matches = shop => !ui.query || [shop.name, shop.slug].some(text => text.toLowerCase().includes(ui.query.toLowerCase()));
  function shopRows() {
    const test = FILTERS.find(f => f[0] === ui.filter)[2];
    const rows = shopList().filter(shop => matches(shop) && test(shop)).sort((a, b) => b.plan.mrr_paise - a.plan.mrr_paise || closest(b.plan).percent - closest(a.plan).percent || a.name.localeCompare(b.name));
    return rows.length ? rows.map(shop => `<tr><td><button type="button" class="pf-shop" data-shop-open="${esc(shop.id)}"><span class="pf-mark" aria-hidden="true">${esc(shop.name.slice(0, 1).toUpperCase())}</span><span><strong>${esc(shop.name)}</strong><small>/${esc(shop.slug)}</small></span></button></td>
      <td>${planBadge(shop)}${shop.plan.ends_at && shop.approved_at ? `<small class="nowrap">${esc(shop.plan.plan_name)}, until ${day(shop.plan.ends_at)}</small>` : ""}</td><td>${meter(shop.plan, "order")}</td><td>${meter(shop.plan, "page")}</td><td class="num">${shop.plan.mrr_paise ? rupees(shop.plan.mrr_paise) : "—"}</td><td class="nowrap">${fullDay(shop.created_at)}</td></tr>`).join("")
      : `<tr><td colspan="6"><p class="pf-empty">No shops match. Try another filter or name.</p></td></tr>`;
  }
  function shops() {
    const all = shopList();
    return `<section class="pf-card"><div class="pf-toolbar"><div class="pf-chips" role="group" aria-label="Filter shops">${FILTERS.map(([id, label, test]) => [id, label, all.filter(test).length]).filter(([id, , n]) => n || id === "all" || id === ui.filter).map(([id, label, n]) => `<button type="button" data-filter="${id}" aria-pressed="${ui.filter === id}">${label} <span>${count(n)}</span></button>`).join("")}</div>
      <label class="pf-search">${icon("track")}<span class="sr-only">Search shops</span><input type="search" data-search placeholder="Search shops" value="${esc(ui.query)}"></label></div>
      <div class="table-wrap"><table class="pf-table"><thead><tr><th>Shop</th><th>Plan</th><th>Orders used</th><th>Pages used</th><th class="num">Monthly revenue</th><th>Joined</th></tr></thead><tbody data-shop-rows>${shopRows()}</tbody></table></div></section>`;
  }

  function plansView() {
    const b = billing(), r = b.rules;
    return `<section class="pf-card">${head("Plans", "Changes apply to every shop on the plan straight away, and to the public pricing page.", `<a class="pf-link" href="/pricing" target="_blank" rel="noopener">View pricing page</a>`)}
      <ul class="pf-plans">${b.plans.map(plan => { const mix = b.mix.find(m => m.plan_id === plan.id); return `<li><h3>${esc(plan.name)}</h3><p class="pf-plan-price">${rupees(plan.price_paise)}<small> a month</small></p><p>${count(plan.monthly_orders)} orders<br>${count(plan.monthly_pages)} pages</p><p class="pf-plan-shops">${plural(mix.shops, "shop")}${mix.mrr_paise ? `, ${rupees(mix.mrr_paise)} a month` : ""}</p><button type="button" class="btn secondary small" data-edit-plan="${esc(plan.id)}" aria-label="Edit ${esc(plan.name)}">Edit</button></li>`; }).join("")}</ul></section>
      <section class="pf-card">${head("Billing rules", "A page is one printed side, and copies count. Whichever limit a shop reaches first applies.", `<button type="button" class="btn secondary small" data-edit-rules>Edit rules</button>`)}
      <dl class="pf-rules"><div><dt>Free start for new shops</dt><dd>${plural(r.trial_days, "day")} on ${esc(planById(r.trial_plan_id).name)} limits</dd></div><div><dt>Extra pack</dt><dd>${count(r.extra_orders)} orders and ${count(r.extra_pages)} pages for ${rupees(r.extra_price_paise)}</dd></div><div><dt>Warn the owner at</dt><dd>${r.warn_percent}% used</dd></div><div><dt>Pause new orders at</dt><dd>${r.pause_percent}% used</dd></div><div><dt>New shops</dt><dd>${r.signups_open ? "Can sign up by themselves" : "Added only by you"}</dd></div><div><dt>Your UPI ID</dt><dd>${esc(r.upi_id || "Not set")}</dd></div><div><dt>Late payment</dt><dd>Keeps the plan for ${plural(r.grace_days, "day")}</dd></div></dl>
      ${r.upi_id && !r.payment_instructions ? "" : r.payment_instructions ? `<p class="pf-instructions"><strong>Shown to owners:</strong> ${esc(r.payment_instructions)}</p>` : `<p class="pf-instructions warn">Shops cannot see how to pay you yet. Add your UPI ID or bank details in the rules.</p>`}</section>
      <section class="pf-card">${head("Payments from shops", `${rupees(b.totals.income_total_paise)} received in total.${b.payments.length === 200 ? " Showing the latest 200; the CSV has all of them." : ""}`, b.payments.length ? `<a class="btn secondary small" href="/api/super-admin/payments.csv" download>Download CSV</a>` : "")}
      ${b.payments.length ? paymentTable(ui.allPayments ? b.payments : b.payments.slice(0, 20)) + (b.payments.length > 20 && !ui.allPayments ? `<button type="button" class="pf-link" data-all-payments="1">Show ${count(b.payments.length - 20)} more</button>` : "") : `<p class="pf-empty">No payments yet. When a shop pays you, choose Record payment.</p>`}</section>`;
  }

  function networkTable(columns, cells) {
    const rows = shopList().filter(matches).sort((a, b) => b.today_orders - a.today_orders || a.name.localeCompare(b.name));
    return `<section class="pf-card"><div class="table-wrap"><table class="pf-table"><thead><tr><th>Shop</th>${columns.map(([label, num]) => `<th class="${num ? "num" : ""}">${label}</th>`).join("")}</tr></thead><tbody>
      ${rows.map(shop => `<tr><td><button type="button" class="pf-shop" data-shop-open="${esc(shop.id)}"><span class="pf-mark" aria-hidden="true">${esc(shop.name.slice(0, 1).toUpperCase())}</span><span><strong>${esc(shop.name)}</strong><small>/${esc(shop.slug)}</small></span></button></td>${cells(shop)}</tr>`).join("") || `<tr><td colspan="6"><p class="pf-empty">No shops yet.</p></td></tr>`}</tbody></table></div></section>`;
  }
  const strip = items => `<section class="pf-card pf-strip">${facts(items)}</section>`;
  function operations() {
    const a = data().analytics;
    return strip([["Open orders", count(a.open_orders), "Not completed, cancelled or failed"], ["Jobs in print queues", count(a.pending_jobs), "Queued and in progress"], ["Print problems", count(a.exception_jobs), "Failed or uncertain jobs"], ["Printers online", `${count(a.agents_online)} of ${count(a.agent_count)}`, "Signal in the last minute"]])
      + networkTable([["Open orders", 1], ["Print queue", 1], ["Problems", 1], ["Printer connection"]], shop => `<td class="num">${count(shop.open_orders)}</td><td class="num">${count(shop.pending_jobs)}</td><td class="num">${shop.exception_jobs ? `<strong class="pf-problem">${count(shop.exception_jobs)}</strong>` : "0"}</td>
        <td>${shop.agent_count ? `${count(shop.agents_online)} of ${count(shop.agent_count)} online` : "Manual / no agent"}<small>${shop.last_agent_seen ? `Last signal ${esc(dateTime(shop.last_agent_seen))}` : ""}</small></td>`);
  }
  function finance() {
    const a = data().analytics;
    return strip([["Gross collections", rupees(a.gross_paise), a.undated_collected_paise ? `${rupees(a.undated_collected_paise)} has no receipt date` : "All time"], ["Refunds", rupees(a.refunded_paise), "All time"], ["Net collections", rupees(a.net_paise), "After refunds"], ["Payment problems", count(a.payment_exceptions), "Uncertain or mismatched records"]])
      + networkTable([["Gross", 1], ["Refunds", 1], ["Net", 1], ["Problems", 1]], shop => `<td class="num">${rupees(shop.gross_paise)}</td><td class="num">${rupees(shop.refunded_paise)}</td><td class="num"><strong>${rupees(shop.net_paise)}</strong></td><td class="num">${count(shop.payment_exceptions)}</td>`);
  }
  function activity() {
    const events = data().activity;
    return `<section class="pf-card">${events.length ? `<div class="table-wrap"><table class="pf-table"><thead><tr><th>Action</th><th>Shop</th><th>Administrator</th><th>Reason</th><th>Time (IST)</th></tr></thead><tbody>${events.map(e => `<tr><td><strong>${esc(pretty(e.action))}</strong></td><td>${esc(e.shop_name)}</td><td>${esc(e.actor_name)}</td><td class="pf-reason">${esc(e.reason || "—")}</td><td class="nowrap">${esc(dateTime(e.created_at))}</td></tr>`).join("")}</tbody></table></div>` : `<p class="pf-empty">Administrator actions appear here.</p>`}</section>`;
  }
  const RENDER = { overview, shops, billing: plansView, operations, finance, activity };

  function render() {
    if (!data() || state.owner?.user.global_role !== "super_admin") return;
    const view = state.platformView, content = document.getElementById("owner-content");
    const openTables = [...document.querySelectorAll(".pf-table-view")].map(d => d.open), sameView = content.dataset.motionKey?.includes(`:${view}:`);
    [document.getElementById("platform-title").textContent, document.getElementById("platform-subtitle").textContent] = COPY[view];
    document.title = `${COPY[view][0]} | Blue Quire platform`;
    document.querySelectorAll("[data-platform-view]").forEach(button => {
      const active = button.dataset.platformView === view;
      button.classList.toggle("active", active);
      if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
    });
    moveIndicator();
    ownerContent(RENDER[view]());
    if (sameView) document.querySelectorAll(".pf-table-view").forEach((d, i) => { d.open = !!openTables[i]; });
    const entering = content.classList.contains("workspace-enter") && !reduceMotion();
    mountCharts(entering);
    if (entering) countUp();
  }
  function moveIndicator() {
    const active = document.querySelector(".platform-sidebar .side-nav button.active"), mark = document.querySelector(".pf-indicator");
    if (!active?.offsetHeight || !mark) return;
    mark.style.transform = `translateY(${active.offsetTop}px)`;
    mark.style.height = `${active.offsetHeight}px`;
  }
  function go(view) {
    state.platformView = view; ui.allPayments = false; ui.query = ""; ui.filter = "all";
    render();
    window.scrollTo(0, 0);
  }

  /* ---------- Dialogs ---------- */

  function submitForm(form, send, message) {
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = form.querySelector("[type=submit]"), error = form.querySelector("[data-form-error]");
      button.disabled = true; error.textContent = "";
      try { await send(new FormData(form)); closeModal(); toast(message, "success"); await load(); }
      catch (problem) { button.disabled = false; error.textContent = problem.message; }
    });
  }
  const formEnd = label => `<p class="pf-form-error" role="alert" data-form-error></p><div class="detail-actions"><button class="btn secondary" type="button" data-modal-close>Cancel</button><button class="btn accent" type="submit">${label}</button></div>`;
  const send = (path, method, body) => api(`/api/super-admin/${path}`, { method, body });
  const toPaise = value => Math.round(Number(value) * 100);

  function openPayment(shopId = "", planId = "", kind = "plan") {
    const b = billing(), paid = b.plans.filter(plan => plan.price_paise), key = crypto.randomUUID();
    showModal("Record a payment", `<form class="settings-form" data-pay-form><label class="field"><span>Shop</span><select name="shop" required><option value="">Choose a shop</option>${shopList().sort((x, y) => x.name.localeCompare(y.name)).map(s => `<option value="${esc(s.id)}" ${s.id === shopId ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select></label>
      <fieldset class="pf-choice"><legend class="sr-only">Payment for</legend><label><input type="radio" name="kind" value="plan" ${kind === "plan" ? "checked" : ""}><span>Plan</span></label><label><input type="radio" name="kind" value="extra" ${kind === "extra" ? "checked" : ""}><span>Extra orders</span></label></fieldset>
      <div class="field-row" data-for="plan"><label class="field"><span>Plan</span><select name="plan_id">${paid.map(p => `<option value="${esc(p.id)}" ${p.id === planId ? "selected" : ""}>${esc(p.name)}, ${rupees(p.price_paise)} a month</option>`).join("")}</select></label><label class="field"><span>Paid for</span><select name="months">${[1, 3, 6, 12].map(n => `<option value="${n}">${plural(n, "month")}</option>`).join("")}</select></label></div>
      <label class="field" data-for="extra"><span>Packs of ${count(b.rules.extra_orders)} orders and ${count(b.rules.extra_pages)} pages</span><input name="quantity" type="number" min="1" max="100" step="1" value="1"></label>
      <div class="field-row"><label class="field"><span>Amount received (₹)</span><input name="amount" type="number" min="0" step="0.01" required></label><label class="field"><span>Method</span><select name="method">${Object.entries(METHODS).map(([id, label]) => `<option value="${id}">${label}</option>`).join("")}</select></label></div>
      <div class="field-row"><label class="field"><span>Received on</span><input name="received_on" type="date" value="${today()}" max="${today()}" required></label><label class="field"><span>Reference (optional)</span><input name="reference" maxlength="120" placeholder="UPI or bank reference"></label></div>
      <p class="micro" data-pay-note></p>${formEnd("Record payment")}</form>`);
    const form = document.querySelector("[data-pay-form]"), f = form.elements;
    const sync = event => {
      const isPlan = f.kind.value === "plan", free = f.method.value === "complimentary", shop = shopList().find(s => s.id === f.shop.value), plan = planById(f.plan_id.value);
      form.querySelectorAll("[data-for]").forEach(row => { row.hidden = row.dataset.for !== f.kind.value; });
      f.quantity.disabled = isPlan;
      if (!event || ["kind", "plan_id", "months", "quantity", "method"].includes(event.target.name)) f.amount.value = free ? 0 : (isPlan ? plan.price_paise * f.months.value : b.rules.extra_price_paise * (Number(f.quantity.value) || 1)) / 100;
      f.amount.readOnly = free;
      const u = shop?.plan, until = u && (u.next_plan_id ? null : u.ends_at), currentPrice = u ? planById(u.plan_id).price_paise : 0;
      form.querySelector("[data-pay-note]").textContent = !shop ? "" : !isPlan ? `Added to the current period, which ends ${fullDay(u.resets_at)}.`
        : u.status === "free" || plan.price_paise > currentPrice ? `${plan.name} starts now for ${shop.name}.`
        : u.status === "due" ? `${plan.name} continues from the period that just ended.`
        : until ? `${plan.name} starts on ${fullDay(until)}, when the ${u.status === "trial" ? "free month" : "current plan"} ends.` : `${plan.name} starts after the time already paid for.`;
    };
    form.addEventListener("input", sync); sync();
    submitForm(form, values => send(`shops/${encodeURIComponent(values.get("shop"))}/payments`, "POST", {
      kind: values.get("kind"), plan_id: values.get("plan_id"), months: Number(values.get("months")), quantity: Number(values.get("quantity")),
      amount_paise: toPaise(values.get("amount")), method: values.get("method"), received_on: values.get("received_on"), reference: values.get("reference"), idempotency_key: key,
    }), "Payment recorded.");
  }

  function openVoid(id) {
    const p = billing().payments.find(item => item.id === id);
    showModal("Void this payment?", `<form class="settings-form" data-void-form><p>${rupees(p.amount_paise)} from <strong>${esc(p.shop_name)}</strong> will be removed from your revenue, and the ${p.kind === "plan" ? "plan time" : "extra orders"} it paid for will end. The entry stays in your records as voided.</p><label class="field"><span>Reason</span><textarea name="reason" maxlength="300" required></textarea></label>${formEnd("Void payment")}</form>`);
    submitForm(document.querySelector("[data-void-form]"), values => send(`payments/${encodeURIComponent(id)}/void`, "POST", { reason: values.get("reason") }), "Payment voided.");
  }

  function openPlan(id) {
    const plan = planById(id);
    showModal(`Edit ${plan.name}`, `<form class="settings-form" data-plan-form><div class="field-row three"><label class="field"><span>Price a month (₹)</span><input name="price" type="number" min="${plan.price_paise ? 1 : 0}" step="0.01" value="${plan.price_paise / 100}" ${plan.price_paise ? "required" : "readonly"}></label><label class="field"><span>Orders a month</span><input name="orders" type="number" min="1" step="1" value="${plan.monthly_orders}" required></label><label class="field"><span>Pages a month</span><input name="pages" type="number" min="1" step="1" value="${plan.monthly_pages}" required></label></div><label class="field"><span>Description on the pricing page</span><textarea name="tagline" maxlength="160" rows="2">${esc(plan.tagline)}</textarea></label><p class="micro">New limits apply now to every shop on ${esc(plan.name)}. Payments you already recorded keep their amounts.</p>${formEnd("Save plan")}</form>`);
    submitForm(document.querySelector("[data-plan-form]"), values => send(`plans/${encodeURIComponent(id)}`, "PATCH", { price_paise: toPaise(values.get("price")), monthly_orders: Number(values.get("orders")), monthly_pages: Number(values.get("pages")), tagline: values.get("tagline") }), "Plan saved.");
  }

  function openRules() {
    const r = billing().rules, input = (name, label, min, max, value = r[name], step = 1) => `<label class="field"><span>${label}</span><input name="${name}" type="number" min="${min}" max="${max}" step="${step}" value="${value}" required></label>`;
    showModal("Billing rules", `<form class="settings-form" data-rules-form><div class="field-row three">${input("extra_orders", "Extra pack orders", 1, 100000)}${input("extra_pages", "Extra pack pages", 1, 10000000)}${input("extra_price", "Extra pack price (₹)", 0, 1000000, r.extra_price_paise / 100, .01)}</div>
      <div class="field-row">${input("trial_days", "Free days for new shops", 0, 365)}${input("grace_days", "Late payment days", 0, 60)}</div><div class="field-row">${input("warn_percent", "Warn owner at (% used)", 1, 100)}${input("pause_percent", "Pause new orders at (% used)", 100, 1000)}</div>
      <label class="field"><span>Your UPI ID</span><input name="upi_id" maxlength="50" autocomplete="off" spellcheck="false" value="${esc(r.upi_id)}" placeholder="yourname@okaxis"><small class="micro">Shops that ask for a plan see a UPI QR with the exact amount.</small></label>
      <label class="checkbox-line"><input name="signups_open" type="checkbox" ${r.signups_open ? "checked" : ""}> Let new shops sign up by themselves. You approve each one.</label>
      <label class="field"><span>Payment note for shops (optional)</span><textarea name="payment_instructions" maxlength="500" placeholder="For example: pay by UPI to your-id@bank, then send the reference on WhatsApp.">${esc(r.payment_instructions)}</textarea></label>${formEnd("Save rules")}</form>`);
    submitForm(document.querySelector("[data-rules-form]"), values => send("billing-rules", "PATCH", {
      ...Object.fromEntries(["trial_days", "extra_orders", "extra_pages", "warn_percent", "pause_percent", "grace_days"].map(name => [name, Number(values.get(name))])),
      extra_price_paise: toPaise(values.get("extra_price")), payment_instructions: values.get("payment_instructions"),
      upi_id: values.get("upi_id").trim(), signups_open: values.has("signups_open"),
    }), "Rules saved.");
  }

  function openShop(id) {
    const shop = shopList().find(item => item.id === id), p = shop.plan, payments = billing().payments.filter(item => item.shop_id === id);
    const line = p.status === "trial" ? `Free month on ${p.plan_name} limits until ${fullDay(p.ends_at)}` : p.status === "due" ? `${p.plan_name} is unpaid. It drops to Free on ${fullDay(p.ends_at)}` : p.status === "active" ? `${p.plan_name} is paid until ${fullDay(p.ends_at)}` : p.lapsed_plan_id ? `Free. ${planById(p.lapsed_plan_id).name} was not renewed` : "Free plan";
    const waiting = !shop.approved_at && shop.status === "active";
    const contact = `<dl class="pf-rules"><div><dt>Owner</dt><dd>${esc(shop.owner_name || "Not given")}</dd></div><div><dt>Phone</dt><dd>${shop.phone ? `<a href="tel:${esc(shop.phone)}">${esc(shop.phone)}</a>` : "Not given"}</dd></div><div><dt>Address</dt><dd>${esc(shop.address || "Not given")}</dd></div></dl>`;
    if (waiting) {
      showModal(shop.name, `<div class="pf-drawer-body"><p class="pf-drawer-plan">${planBadge(shop)} <span>Signed up on ${fullDay(shop.created_at)}.</span></p>
        <p>Call the owner and check that this is a real print shop. Customers will send it private documents.</p>${contact}
        <div class="detail-actions"><button type="button" class="btn accent" data-approve="${esc(id)}">Approve shop</button><button type="button" class="btn secondary" data-status="${esc(id)}">Reject</button></div>
        <p class="micro">Approving opens the order page and starts the ${plural(billing().rules.trial_days, "free day")}. Rejecting suspends the shop.</p></div>`);
      state.modal.classList.add("pf-drawer");
      return;
    }
    showModal(shop.name, `<div class="pf-drawer-body"><p class="pf-drawer-plan">${planBadge(shop)} <span>${esc(line)}.</span></p>${p.next_plan_id ? `<p class="micro">${esc(planById(p.next_plan_id).name)} is paid and starts on ${fullDay(p.next_starts_at)}.</p>` : ""}
      ${p.requested_plan_id ? `<p class="pf-instructions">The owner asked for ${esc(requestName(p.requested_plan_id))} on ${day(p.requested_at)}.</p>` : ""}
      <section><h3>Used this period</h3><div class="pf-usage"><div><span>Orders</span>${meter(p, "order")}</div><div><span>Pages</span>${meter(p, "page")}</div></div><p class="micro">${p.extra_orders ? `Includes ${count(p.extra_orders)} extra orders and ${count(p.extra_pages)} extra pages. ` : ""}New orders pause at ${billing().rules.pause_percent}% of either limit. Resets ${fullDay(p.resets_at)}.</p></section>
      <div class="detail-actions"><button type="button" class="btn accent" data-pay="${esc(id)}" data-plan="${esc(requestPay(p).plan_id || (p.plan_id === "free" ? "" : p.plan_id))}">Record payment</button><button type="button" class="btn secondary" data-pay="${esc(id)}" data-kind="extra">Add extra orders</button></div>
      <section><h3>Shop</h3><dl class="pf-rules"><div><dt>Joined</dt><dd>${fullDay(shop.created_at)}</dd></div><div><dt>Lifetime orders</dt><dd>${count(shop.order_count)}</dd></div><div><dt>Last order</dt><dd>${shop.last_order_at ? fullDay(shop.last_order_at) : "None yet"}</dd></div><div><dt>Collected from customers</dt><dd>${rupees(shop.net_paise)}</dd></div></dl></section>
      <section><h3>Contact</h3>${contact}</section>
      <section><h3>Payments</h3>${payments.length ? paymentTable(payments, false) : `<p class="pf-empty">No payments from this shop yet.</p>`}</section>
      <section class="pf-drawer-end"><button type="button" class="btn secondary" data-workspace="${esc(id)}">Open shop workspace</button><button type="button" class="btn secondary" data-owner-link="${esc(id)}">Owner password link</button><button type="button" class="btn ${shop.status === "active" ? "danger" : "secondary"}" data-status="${esc(id)}">${shop.status === "active" ? "Suspend shop" : "Activate shop"}</button><p class="micro">Opening the workspace is recorded in the audit trail.</p></section></div>`);
    state.modal.classList.add("pf-drawer");
  }
  function openStatus(id) {
    const shop = shopList().find(item => item.id === id), verb = shop.status === "active" ? "suspend" : "activate";
    showModal(`${pretty(verb)} ${shop.name}?`, `<form class="settings-form" data-status-form><p>${verb === "suspend" ? "New customer orders, owner access and printing will stop. Records are kept." : "Customer orders and shop access will start again."}</p><label class="field"><span>Reason</span><textarea name="reason" maxlength="300" required></textarea></label>${formEnd(`${pretty(verb)} shop`)}</form>`);
    submitForm(document.querySelector("[data-status-form]"), values => send(`shops/${encodeURIComponent(id)}/${verb}`, "POST", { reason: values.get("reason") }), verb === "suspend" ? "Shop suspended." : "Shop activated.");
  }
  function openCreateShop() {
    showModal("Add a shop", `<form class="settings-form" data-create-shop><p class="micro">The shop gets its own login, records and QR page, and starts its ${billing().rules.trial_days} free days today.</p>
      <label class="field"><span>Shop name</span><input name="name" maxlength="120" required></label><div class="field-row"><label class="field"><span>Web address name</span><input name="slug" pattern="[a-z0-9]+(-[a-z0-9]+)*" maxlength="60" placeholder="campus-copy" title="Lowercase letters, numbers and hyphens" required></label><label class="field"><span>Phone</span><input name="phone" maxlength="32"></label></div>
      <label class="field"><span>Address</span><input name="address" maxlength="500"></label><div class="field-row"><label class="field"><span>Owner name</span><input name="owner_name" maxlength="120" required></label><label class="field"><span>Owner email</span><input name="owner_email" type="email" required></label></div>
      <label class="field"><span>Temporary password (12 or more characters)</span><input name="owner_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>${formEnd("Add shop")}</form>`);
    const form = document.querySelector("[data-create-shop]"), slug = form.elements.slug;
    form.elements.name.addEventListener("input", event => { if (!slug.dataset.edited) slug.value = event.target.value.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60).replace(/-$/, ""); });
    slug.addEventListener("input", () => { slug.dataset.edited = "1"; });
    submitForm(form, values => send("shops", "POST", Object.fromEntries(values)), "Shop added.");
  }
  async function openWorkspace(id, button) {
    button.disabled = true;
    try { const result = await send(`shops/${encodeURIComponent(id)}/support-access`, "POST", {}); location.assign(`/admin?shop=${encodeURIComponent(result.slug)}`); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }
  async function signOut(button) {
    button.disabled = true;
    try { await api("/api/auth/logout", { method: "POST", body: {} }); state.platformData = null; renderOwnerLogin("Signed out.", true); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }

  async function approve(id, button) {
    button.disabled = true;
    try { await send(`shops/${encodeURIComponent(id)}/approve`, "POST", {}); closeModal(); toast("Shop approved. Customers can order now.", "success"); await load(); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }
  async function ownerLink(id, button) {
    const shop = shopList().find(item => item.id === id);
    button.disabled = true;
    try { window.AccountPages.showResetLink(await send(`shops/${encodeURIComponent(id)}/owner-reset-link`, "POST", {}), shop.owner_name || "the shop owner", shop.phone); }
    catch (error) { button.disabled = false; toast(error.message, "error"); }
  }

  // One delegated handler covers the page, the drawer and every re-render.
  const ACTIONS = {
    platformView: v => go(v), go: v => go(v), platformRefresh: () => void load(), platformLogout: (_, b) => void signOut(b), changePassword: () => showChangePassword(),
    range: v => { ui.range = Number(v); render(); document.querySelector(`[data-range="${v}"]`)?.focus({ preventScroll: true }); },
    filter: v => { ui.filter = v; render(); document.querySelector(`[data-filter="${v}"]`)?.focus({ preventScroll: true }); },
    allPayments: () => { ui.allPayments = true; render(); },
    shopOpen: v => openShop(v), pay: (v, b) => openPayment(v, b.dataset.plan, b.dataset.kind), void: v => openVoid(v), editPlan: v => openPlan(v), editRules: () => openRules(),
    workspace: (v, b) => void openWorkspace(v, b), status: v => openStatus(v), approve: (v, b) => void approve(v, b), ownerLink: (v, b) => void ownerLink(v, b), createShopOpen: () => openCreateShop(),
  };
  document.addEventListener("click", event => {
    const button = event.target.closest?.("button");
    if (!button || !state.platformData) return;
    const name = Object.keys(button.dataset).find(key => ACTIONS[key]);
    if (name) ACTIONS[name](button.dataset[name], button);
  });
  let searchTimer = null;
  document.addEventListener("input", event => {
    if (!event.target.matches?.("[data-search]")) return;
    const value = event.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      ui.query = value;
      const target = document.querySelector("[data-shop-rows]");
      if (target) target.innerHTML = shopRows();
    }, 200);
  });
  addEventListener("resize", moveIndicator);

  function renderShell() {
    const user = state.owner.user;
    root.innerHTML = `<div class="admin-app platform-app"><aside class="admin-sidebar platform-sidebar">${wordmark("Platform console")}
      <nav class="side-nav" aria-label="Platform navigation"><span class="pf-indicator" aria-hidden="true"></span>${NAV.map(([group, items]) => `<span class="workspace-group-title">${group}</span>${items.map(([id, label, glyph]) => `<button data-platform-view="${id}" type="button">${icon(glyph)}${label}</button>`).join("")}`).join("")}</nav>
      <div class="sidebar-footer"><a class="sidebar-link" href="/pricing">${icon("receipt")} Public pricing page</a><button data-change-password type="button">${icon("lock")} Account security</button><button data-platform-logout type="button">Sign out</button></div></aside>
      <main class="admin-main platform-main"><div class="pf-mobile"><div class="pf-mobile-top">${wordmark("Platform console")}<button data-platform-logout type="button" class="btn subtle small">Sign out</button></div><nav aria-label="Platform navigation">${VIEWS.map(([id, label]) => `<button type="button" data-platform-view="${id}">${label}</button>`).join("")}</nav></div>
      <header class="platform-topbar"><div><h1 id="platform-title">Revenue</h1><p id="platform-subtitle"></p></div><div class="pf-top-actions"><button class="icon-btn" data-platform-refresh type="button" aria-label="Refresh" title="Refresh">${icon("refresh")}</button><button class="btn secondary" data-create-shop-open type="button">Add shop</button><button class="btn accent" data-pay="" type="button">Record payment</button><button class="pf-user" data-change-password type="button" aria-label="Account security for ${esc(user.name)}">${esc((user.name || "A")[0].toUpperCase())}</button></div></header>
      <div class="admin-content" id="owner-content"><div class="workspace-loading" role="status"><span class="sr-only">Loading…</span><div class="skeleton-card" aria-hidden="true"><span></span><span></span><span></span></div><div class="skeleton-grid" aria-hidden="true"><div class="skeleton-card"><span></span><span></span></div><div class="skeleton-card"><span></span><span></span></div></div></div></div></main></div>`;
  }

  async function load() {
    if (state.owner?.user.global_role !== "super_admin" || ui.busy) return;
    ui.busy = true;
    const refresh = document.querySelector("[data-platform-refresh]");
    refresh?.classList.add("spinning");
    try {
      const [analytics, log] = await Promise.all([api("/api/super-admin/analytics"), api("/api/super-admin/activity")]);
      if (state.owner?.user.global_role !== "super_admin") return;
      state.platformData = { ...analytics, activity: log.activity || [] };
      render();
    } catch (error) {
      if (error.status === 401) { state.platformData = null; renderOwnerLogin("Session expired. Sign in again."); }
      else if (state.platformData) toast("Could not refresh. You are seeing the last loaded numbers.", "error");
      else {
        ownerContent(`<section class="pf-card">${ownerNotice(error.message, "error")}<button type="button" class="btn secondary" data-retry>Try again</button></section>`);
        document.querySelector("[data-retry]").onclick = () => void load();
      }
    } finally { ui.busy = false; refresh?.classList.remove("spinning"); }
  }

  return { renderShell, load, refreshView: render };
})();
