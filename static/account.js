"use strict";

// Sign-up, password links, two-step sign-in, the counter poster and new-order
// alerts. Loaded before app.js, whose shared helpers it uses at run time.
window.AccountPages = (() => {
  const page = (title, intro, body) => {
    document.title = `${title} | Blue Quire`;
    root.innerHTML = `<main class="customer-page"><div class="customer-wrap"><header class="customer-topbar">${wordmark("For print shops")}<a class="track-link" href="/admin">${icon("lock")} Sign in</a></header>
      <section class="surface account-card"><h1>${esc(title)}</h1><p>${esc(intro)}</p>${body}</section></div></main>`;
  };
  const formError = '<p class="form-error" role="alert" data-form-error></p>';
  function onSubmit(form, busyLabel, send) {
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = form.querySelector("[type=submit]"), error = form.querySelector("[data-form-error]"), label = button.textContent;
      button.disabled = true; button.textContent = busyLabel; error.textContent = "";
      try { await send(new FormData(form)); }
      catch (problem) { error.textContent = problem.message; }
      finally { if (button.isConnected) { button.disabled = false; button.textContent = label; } }
    });
  }
  const newPasswordFields = `<label class="field"><span>New password</span><input name="new_password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required><small class="micro">At least 12 characters. A short sentence is easy to remember.</small></label>
    <label class="field"><span>Type it again</span><input name="confirm" type="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>`;

  /* ---------- Pages ---------- */

  function renderSignup() {
    page("Set up your shop", "It takes about two minutes. Your first month is free and no card is needed.", `<form class="settings-form" data-signup-form>
      <label class="field"><span>Shop name</span><input name="shop_name" autocomplete="organization" maxlength="120" required></label>
      <label class="field"><span>Shop address</span><textarea name="address" autocomplete="street-address" maxlength="500" rows="2" required></textarea></label>
      <div class="field-row"><label class="field"><span>Your name</span><input name="owner_name" autocomplete="name" maxlength="120" required></label>
      <label class="field"><span>Mobile number</span><input name="phone" type="tel" inputmode="tel" autocomplete="tel" maxlength="20" required></label></div>
      <label class="field"><span>Email address</span><input name="email" type="email" autocomplete="username" maxlength="254" required><small class="micro">You sign in with this.</small></label>
      <label class="field"><span>Password</span><input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="256" required><small class="micro">At least 12 characters. A short sentence is easy to remember.</small></label>
      <label class="checkbox-line"><input name="accept_terms" type="checkbox" required><span>I accept the <a href="/legal#terms" target="_blank" rel="noopener">terms</a> and <a href="/legal#privacy" target="_blank" rel="noopener">privacy notice</a></span></label>
      ${formError}<button class="btn accent full" type="submit">Create my shop</button></form>
      <p class="micro">We call every new shop before customers can use it. You can set your prices while you wait.</p>`);
    onSubmit(document.querySelector("[data-signup-form]"), "Creating your shop…", async values => {
      const result = await api("/api/auth/signup", { method: "POST", body: { ...Object.fromEntries(values), accept_terms: values.has("accept_terms") } });
      state.csrf = result.csrf_token;
      location.replace("/admin");
    });
  }

  function renderReset() {
    const token = location.hash.slice(1);
    if (!token) return page("Link not complete", "Open the full link you were sent, or ask for a new one.", '<a class="btn" href="/admin">Go to sign in</a>');
    page("Choose a new password", "This link works once. You will be signed out everywhere else.", `<form class="settings-form" data-reset-form>${newPasswordFields}${formError}<button class="btn accent full" type="submit">Save password</button></form>`);
    onSubmit(document.querySelector("[data-reset-form]"), "Saving…", async values => {
      if (values.get("new_password") !== values.get("confirm")) throw new Error("The two passwords do not match.");
      await api("/api/auth/reset", { method: "POST", body: { token, new_password: values.get("new_password") } });
      history.replaceState(null, "", "/reset");
      page("Password saved", "Sign in with your new password.", '<a class="btn accent" href="/admin">Sign in</a>');
    });
  }

  /* ---------- Two-step sign-in ---------- */

  const twoStepRow = () => state.owner.user.two_step
    ? '<section class="security-row"><div><h3>Two-step sign-in is on</h3><p class="micro">Signing in needs your password and a code from your phone.</p></div><button type="button" class="btn secondary small" data-two-step="off">Turn off</button></section>'
    : '<section class="security-row"><div><h3>Two-step sign-in is off</h3><p class="micro">Add a code from your phone, so a stolen password is not enough to get in.</p></div><button type="button" class="btn secondary small" data-two-step="on">Turn on</button></section>';
  const bindTwoStep = () => document.querySelector(".modal [data-two-step]")?.addEventListener("click", event => event.currentTarget.dataset.twoStep === "on" ? turnOn() : turnOff());
  const passwordField = '<label class="field"><span>Your password</span><input name="password" type="password" autocomplete="current-password" maxlength="256" required></label>';
  const codeField = label => `<label class="field"><span>${label}</span><input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="20" required></label>`;

  function turnOn() {
    showModal("Turn on two-step sign-in", `<form class="settings-form" data-step-form><p>You need an authenticator app such as Google Authenticator. Confirm your password first.</p>${passwordField}${formError}<button class="btn accent" type="submit">Continue</button></form>`);
    onSubmit(document.querySelector("[data-step-form]"), "Checking…", async values => {
      const setup = await api("/api/auth/two-step/start", { method: "POST", body: { password: values.get("password") } });
      showModal("Scan with your authenticator app", `<form class="settings-form" data-step-form><img class="pay-qr" src="${esc(setup.qr)}" alt="QR code for your authenticator app" width="190" height="190">
        <p class="micro">Cannot scan? Enter this key in the app:</p><div class="code-box">${esc(setup.secret.match(/.{1,4}/g).join(" "))}</div>${codeField("6-digit code from the app")}${formError}<button class="btn accent" type="submit">Turn on</button></form>`);
      onSubmit(document.querySelector("[data-step-form]"), "Checking…", async codes => {
        const result = await api("/api/auth/two-step/enable", { method: "POST", body: { code: codes.get("code") } });
        if (result.csrf_token) state.csrf = result.csrf_token;
        state.owner.user.two_step = true;
        showModal("Save your recovery codes", `<p>Two-step sign-in is on. If you lose your phone, each of these codes signs you in once. Write them down now, because they are not shown again.</p><div class="code-box recovery-codes">${result.recovery_codes.map(code => `<span>${esc(code)}</span>`).join("")}</div>
          <div class="detail-actions"><button type="button" class="btn secondary" data-copy-codes>Copy codes</button><button type="button" class="btn accent" data-modal-close>I have saved them</button></div>`);
        document.querySelector("[data-copy-codes]").addEventListener("click", () => void copy(result.recovery_codes.join("\n"), "Codes copied."));
        window.PlatformConsole?.refreshView?.();
      });
    });
  }
  function turnOff() {
    showModal("Turn off two-step sign-in", `<form class="settings-form" data-step-form><p>Your account will need only a password.</p>${passwordField}${codeField("6-digit code or a recovery code")}${formError}<button class="btn danger" type="submit">Turn off</button></form>`);
    onSubmit(document.querySelector("[data-step-form]"), "Checking…", async values => {
      const result = await api("/api/auth/two-step/disable", { method: "POST", body: Object.fromEntries(values) });
      if (result.csrf_token) state.csrf = result.csrf_token;
      state.owner.user.two_step = false;
      closeModal(); toast("Two-step sign-in is off.", "success");
    });
  }

  /* ---------- Links to share ---------- */

  async function copy(text, message) {
    try { await navigator.clipboard.writeText(text); toast(message, "success"); }
    catch { toast("Could not copy. Select the text and copy it.", "error"); }
  }
  // India only, like the rest of the product. Anything unusual gets no link.
  function whatsappUrl(phone, text) {
    const digits = String(phone || "").replace(/\D/g, "").replace(/^(?:0|91)(?=\d{10}$)/, "");
    return /^[6-9]\d{9}$/.test(digits) ? `https://wa.me/91${digits}?text=${encodeURIComponent(text)}` : "";
  }
  function showResetLink(link, name, phone = "") {
    const chat = whatsappUrl(phone, `Use this link to choose a new Blue Quire password. It works once, for 24 hours: ${link.url}`);
    showModal("Password link ready", `<p>Send this only to ${esc(name)}. Anyone who opens it can choose the password for that account. It works once and ends on ${esc(dateTime(link.expires_at))}.</p><p class="micro">Using it also turns off two-step sign-in, in case the phone was lost.</p>
      <div class="code-box" data-reset-url>${esc(link.url)}</div><div class="detail-actions"><button type="button" class="btn accent" data-copy-link>Copy link</button>${chat ? `<a class="btn secondary" href="${esc(chat)}" target="_blank" rel="noopener">Send on WhatsApp</a>` : ""}</div>`);
    document.querySelector("[data-copy-link]").addEventListener("click", () => void copy(link.url, "Link copied."));
  }

  /* ---------- Counter poster ---------- */

  async function showPoster() {
    try {
      const response = await fetch("/api/admin/qr.svg", { credentials: "same-origin", headers: { "X-Shop-Slug": state.owner.shop.slug }, cache: "no-store" });
      if (!response.ok) throw new Error("The poster could not be prepared. Try again.");
      const url = URL.createObjectURL(await response.blob());
      showModal("Counter poster", `<div class="poster"><p class="poster-shop">${esc(state.owner.shop.name)}</p><h3>Scan to print</h3><img src="${url}" alt="QR code for ${esc(state.owner.shop.name)}">
        <ol><li>Scan with your phone camera</li><li>Add your files and choose your print options</li><li>Pay, then show your ticket to collect</li></ol><p class="poster-link">${esc(`${location.host}/?shop=${state.owner.shop.slug}`)}</p><p class="poster-brand">Powered by Blue Quire</p></div>
        <div class="detail-actions"><button type="button" class="btn secondary" data-modal-close>Close</button><button type="button" class="btn accent" data-print-poster>Print poster</button></div>`, () => { document.body.classList.remove("printing-poster"); URL.revokeObjectURL(url); });
      document.body.classList.add("printing-poster");
      document.querySelector("[data-print-poster]").addEventListener("click", () => window.print());
    } catch (error) { toast(error.message, "error"); }
  }

  /* ---------- New-order alerts ---------- */

  const ALERTS = ["New print order", "Check a UPI payment"];
  let seen = null, seenShop = "", audio = null;
  const soundOn = () => { try { return localStorage.getItem("bq-sound") !== "off"; } catch { return true; } };
  const setSound = on => { try { localStorage.setItem("bq-sound", on ? "on" : "off"); } catch {} if (on) chime(); };
  function chime() {
    try {
      audio ||= new AudioContext();
      void audio.resume();
      [[880, 0], [1175, .16]].forEach(([pitch, delay]) => {
        const tone = audio.createOscillator(), volume = audio.createGain(), at = audio.currentTime + delay;
        tone.frequency.value = pitch;
        volume.gain.setValueAtTime(.0001, at);
        volume.gain.exponentialRampToValueAtTime(.25, at + .02);
        volume.gain.exponentialRampToValueAtTime(.0001, at + .45);
        tone.connect(volume).connect(audio.destination);
        tone.start(at); tone.stop(at + .5);
      });
    } catch { /* Sound is optional; the on-screen alert still shows. */ }
  }
  // Returns the alerts that arrived since the last check. The first check only
  // records what is already there, so opening the page is always quiet.
  function freshAlerts(notifications, shop) {
    const ids = new Set(notifications.map(item => item.id));
    const fresh = seen && seenShop === shop ? notifications.filter(item => !item.read_at && !seen.has(item.id) && ALERTS.includes(item.title)) : [];
    seen = ids; seenShop = shop;
    return fresh;
  }
  function announce(fresh) {
    if (!fresh.length) return;
    if (soundOn()) chime();
    toast(fresh.length === 1 ? `${fresh[0].title}: ${fresh[0].message}` : `${fresh.length} new orders or payments to check.`, "success");
    if (document.hidden) document.title = `(${fresh.length}) ${document.title.replace(/^\(\d+\) /, "")}`;
  }
  document.addEventListener?.("visibilitychange", () => { if (!document.hidden) document.title = document.title.replace(/^\(\d+\) /, ""); });

  return { renderSignup, renderReset, twoStepRow, bindTwoStep, copy, whatsappUrl, showResetLink, showPoster, soundOn, setSound, freshAlerts, announce };
})();
