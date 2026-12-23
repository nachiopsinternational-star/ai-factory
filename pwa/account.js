/* nach-ai accounts UI: owner user management, user login, token usage,
 * and personal GitHub / Render / Supabase connections. */
(function () {
  "use strict";

  const CFG = window.AI_FACTORY_CONFIG || {};
  const RELAY_URL = String(CFG.relayUrl || "").replace(/\/+$/, "");
  const STORE = { secret: "relay_secret", token: "af_user_token", name: "af_user_name" };
  const $ = (id) => document.getElementById(id);
  const els = {
    card: $("accountCard"), status: $("accountStatus"), login: $("accountLogin"),
    loginName: $("loginName"), loginPassword: $("loginPassword"), loginBtn: $("loginBtn"),
    user: $("accountUser"), name: $("accountName"), role: $("accountRole"),
    usageWrap: $("usageWrap"), usageText: $("usageText"), usageBar: $("usageBar"),
    logout: $("logoutBtn"), connectionsCard: $("connectionsCard"), connectionsList: $("connectionsList"),
    adminCard: $("adminCard"), usersList: $("usersList"),
    adminLock: $("adminLock"), adminUsers: $("adminUsers"), adminCode: $("adminCode"),
    adminUnlockBtn: $("adminUnlockBtn"), adminLockMsg: $("adminLockMsg"),
    newUserName: $("newUserName"), newUserPass: $("newUserPass"), newUserLimit: $("newUserLimit"),
    createUserBtn: $("createUserBtn"),
  };
  if (!els.card) return;

  function ownerSecret() { return (localStorage.getItem(STORE.secret) || "").trim(); }
  function userToken() { return (localStorage.getItem(STORE.token) || "").trim(); }
  function authToken() { return ownerSecret() || userToken(); }

  function detail(data, fallback) {
    const d = data && data.detail;
    if (Array.isArray(d)) return d.map((x) => (x && x.msg) || String(x)).join("; ");
    if (typeof d === "string" && d) return d;
    return fallback || "request failed";
  }

  async function api(path, opts) {
    const o = opts || {};
    const headers = Object.assign({}, o.headers || {});
    if (o.auth !== false) headers["Authorization"] = "Bearer " + authToken();
    if (o.body) headers["Content-Type"] = "application/json";
    try {
      const res = await fetch(RELAY_URL + path, { method: o.method || "GET", headers, body: o.body, cache: "no-store" });
      let body = "";
      try { body = await res.text(); } catch (_) {}
      let data = {};
      try { data = body ? JSON.parse(body) : {}; } catch (_) {}
      return { ok: res.ok, status: res.status, data, body };
    } catch (err) {
      return { ok: false, status: 0, data: {}, body: String(err && err.message ? err.message : err) };
    }
  }

  function setStatus(text, isError) {
    els.status.textContent = text || "";
    els.status.style.color = isError ? "#fda4af" : "";
  }

  // ---------------------------------------------------------------- session

  function showLogin() {
    els.login.hidden = false;
    els.user.hidden = true;
    els.adminCard.hidden = true;
    els.connectionsCard.hidden = true;
    setStatus("Not logged in.");
  }

  function showOwner() {
    els.login.hidden = true;
    els.user.hidden = true;
    els.adminCard.hidden = false;
    els.connectionsCard.hidden = true;
    setStatus("Owner mode: relay secret is saved in this browser.");
    if (!document.getElementById("ownerExitBtn")) {
      const btn = document.createElement("button");
      btn.id = "ownerExitBtn";
      btn.type = "button";
      btn.className = "secondary small";
      btn.textContent = "Leave owner mode";
      btn.style.marginLeft = "8px";
      btn.onclick = () => {
        localStorage.removeItem(STORE.secret);
        localStorage.removeItem(STORE.token);
        localStorage.removeItem(STORE.name);
        sessionStorage.removeItem("af_admin_unlocked");
        location.reload();
      };
      els.status.appendChild(btn);
    }
    if (sessionStorage.getItem("af_admin_unlocked") === "1") {
      if (els.adminLock) els.adminLock.hidden = true;
      if (els.adminUsers) els.adminUsers.hidden = false;
      loadUsers();
    } else {
      if (els.adminLock) els.adminLock.hidden = false;
      if (els.adminUsers) els.adminUsers.hidden = true;
    }
  }

  function tryUnlockAdmin() {
    const code = (els.adminCode && els.adminCode.value || "").trim();
    if (code === "NACHIKET") {
      sessionStorage.setItem("af_admin_unlocked", "1");
      if (els.adminLock) els.adminLock.hidden = true;
      if (els.adminUsers) els.adminUsers.hidden = false;
      if (els.adminLockMsg) els.adminLockMsg.textContent = "";
      loadUsers();
    } else {
      if (els.adminLockMsg) els.adminLockMsg.textContent = "Wrong code.";
      if (els.adminLockMsg) els.adminLockMsg.style.color = "#fda4af";
    }
  }

  if (els.adminUnlockBtn) {
    els.adminUnlockBtn.addEventListener("click", tryUnlockAdmin);
  }
  if (els.adminCode) {
    els.adminCode.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); tryUnlockAdmin(); }
    });
  }

  function showUser() {
    els.login.hidden = true;
    els.user.hidden = false;
    els.adminCard.hidden = true;
    els.connectionsCard.hidden = false;
    els.role.textContent = "user";
    els.name.textContent = localStorage.getItem(STORE.name) || "User";
    setStatus("Signed in as a user.");
  }

  async function login() {
    const name = els.loginName.value.trim();
    const password = els.loginPassword.value;
    if (!name || !password) { setStatus("Enter your name and password.", true); return; }
    setStatus("Logging in...");
    const r = await api("/auth/login", {
      method: "POST",
      auth: false,
      body: JSON.stringify({ name, password }),
    });
    if (!r.ok) { setStatus("Login failed: " + detail(r.data, r.body || r.status), true); return; }
    localStorage.setItem(STORE.token, r.data.token);
    localStorage.setItem(STORE.name, (r.data.user && r.data.user.name) || name);
    localStorage.removeItem(STORE.secret);
    location.reload();
  }

  function logout() {
    localStorage.removeItem(STORE.token);
    localStorage.removeItem(STORE.name);
    location.reload();
  }

  function renderUsage(user) {
    const used = Number(user.tokens_used || 0);
    const limit = Number(user.token_limit || 0);
    els.usageText.textContent = limit > 0
      ? used.toLocaleString() + " / " + limit.toLocaleString() + " tokens"
      : used.toLocaleString() + " tokens (no limit)";
    const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
    els.usageBar.style.width = pct + "%";
    els.usageBar.classList.toggle("warn", pct >= 80);
  }

  async function loadMe() {
    const r = await api("/me");
    if (!r.ok) {
      if (r.status === 401) setStatus("Session expired. Log in again.", true);
      else setStatus("Could not load account: " + detail(r.data, r.body || r.status), true);
      return;
    }
    if (r.data.role === "user" && r.data.user) {
      els.name.textContent = r.data.user.name || localStorage.getItem(STORE.name) || "User";
      renderUsage(r.data.user);
    }
  }

  // ---------------------------------------------------------------- admin

  function userItem(u) {
    const item = document.createElement("div");
    item.className = "item";
    const head = document.createElement("div");
    head.className = "head";
    const left = document.createElement("span");
    const strong = document.createElement("strong");
    strong.textContent = u.name || u.login || "User";
    left.appendChild(strong);
    const small = document.createElement("span");
    small.className = "muted small";
    small.textContent = " " + (u.login || "");
    left.appendChild(small);
    head.appendChild(left);
    const badge = document.createElement("span");
    badge.className = "badge " + (u.disabled ? "needs-approval" : "done");
    badge.textContent = u.disabled ? "disabled" : "active";
    head.appendChild(badge);
    item.appendChild(head);
    const meta = document.createElement("div");
    meta.className = "small muted";
    const used = Number(u.tokens_used || 0);
    const limit = Number(u.token_limit || 0);
    meta.textContent = "Tokens: " + used.toLocaleString() + (limit > 0 ? " / " + limit.toLocaleString() : " (no limit)");
    item.appendChild(meta);
    const actions = document.createElement("div");
    actions.className = "row";
    actions.style.marginTop = "8px";
    const mk = (label, fn) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "secondary small";
      b.textContent = label;
      b.onclick = fn;
      actions.appendChild(b);
    };
    mk("Set limit", async () => {
      const raw = window.prompt("Token limit for " + u.name + " (0 = no limit):", String(limit));
      if (raw === null) return;
      const value = parseInt(raw, 10);
      if (Number.isNaN(value) || value < 0) { window.alert("Enter 0 or a positive number."); return; }
      const r = await api("/admin/users/" + encodeURIComponent(u.id), { method: "PATCH", body: JSON.stringify({ token_limit: value }) });
      if (!r.ok) window.alert("Update failed: " + detail(r.data, r.body || r.status));
      loadUsers();
    });
    mk("Set password", async () => {
      const pw = window.prompt("New password for " + u.name + " (6+ characters):");
      if (pw === null) return;
      const r = await api("/admin/users/" + encodeURIComponent(u.id), { method: "PATCH", body: JSON.stringify({ password: pw }) });
      if (!r.ok) window.alert("Update failed: " + detail(r.data, r.body || r.status));
      loadUsers();
    });
    mk("Reset usage", async () => {
      const r = await api("/admin/users/" + encodeURIComponent(u.id), { method: "PATCH", body: JSON.stringify({ reset_usage: true }) });
      if (!r.ok) window.alert("Update failed: " + detail(r.data, r.body || r.status));
      loadUsers();
    });
    mk(u.disabled ? "Enable" : "Disable", async () => {
      const r = await api("/admin/users/" + encodeURIComponent(u.id), { method: "PATCH", body: JSON.stringify({ disabled: !u.disabled }) });
      if (!r.ok) window.alert("Update failed: " + detail(r.data, r.body || r.status));
      loadUsers();
    });
    mk("Delete", async () => {
      if (!window.confirm("Delete user " + u.name + "?")) return;
      const r = await api("/admin/users/" + encodeURIComponent(u.id), { method: "DELETE" });
      if (!r.ok) window.alert("Delete failed: " + detail(r.data, r.body || r.status));
      loadUsers();
    });
    item.appendChild(actions);
    return item;
  }

  async function loadUsers() {
    const r = await api("/admin/users");
    els.usersList.textContent = "";
    if (!r.ok) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "Could not load users: " + detail(r.data, r.body || r.status);
      els.usersList.appendChild(empty);
      return;
    }
    const users = Array.isArray(r.data.users) ? r.data.users : [];
    if (!users.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "No users yet. Add one below.";
      els.usersList.appendChild(empty);
      return;
    }
    for (const u of users) els.usersList.appendChild(userItem(u));
  }

  async function createUser() {
    const name = els.newUserName.value.trim();
    const password = els.newUserPass.value;
    const rawLimit = els.newUserLimit.value.trim();
    const limit = rawLimit === "" ? 0 : parseInt(rawLimit, 10);
    if (!name || !password) { setStatus("Enter a name and a password.", true); return; }
    if (Number.isNaN(limit) || limit < 0) { setStatus("Token limit must be 0 or a positive number.", true); return; }
    setStatus("Creating user...");
    const r = await api("/admin/users", {
      method: "POST",
      body: JSON.stringify({ name, password, token_limit: limit }),
    });
    if (!r.ok) { setStatus("Create failed: " + detail(r.data, r.body || r.status), true); return; }
    els.newUserName.value = "";
    els.newUserPass.value = "";
    setStatus("User created: " + ((r.data.user && r.data.user.name) || name));
    loadUsers();
  }

  // ---------------------------------------------------------------- connections

  function connItem(provider, title, status, fields, hint, help) {
    const item = document.createElement("div");
    item.className = "item conn";
    const head = document.createElement("div");
    head.className = "head";
    const strong = document.createElement("strong");
    strong.textContent = title;
    head.appendChild(strong);
    const badge = document.createElement("span");
    badge.className = "badge " + (status && status.connected ? "done" : "queued");
    badge.textContent = status && status.connected ? "connected" : "not connected";
    head.appendChild(badge);
    item.appendChild(head);

    if (status && status.connected) {
      const info = document.createElement("div");
      info.className = "small muted";
      info.textContent = provider === "github"
        ? "GitHub account: " + (status.login || "(unknown)")
        : provider === "render"
          ? "Render service: " + (status.service_id || "(not set)")
          : "Supabase project: " + (status.project_ref || "(not set)");
      item.appendChild(info);
    }
    if (hint) {
      const h = document.createElement("div");
      h.className = "small muted";
      h.textContent = hint;
      item.appendChild(h);
    }

    if (help) {
      const box = document.createElement("details");
      box.className = "conn-help";
      box.open = !(status && status.connected);
      const sum = document.createElement("summary");
      sum.textContent = "How to get your " + title + " token";
      box.appendChild(sum);
      const links = [];
      if (help.link) links.push({ href: help.link, text: help.linkText || ("Open the " + title + " token page") });
      for (const extra of (help.links || [])) links.push(extra);
      for (const l of links) {
        const linkRow = document.createElement("div");
        linkRow.style.margin = "6px 0";
        const a = document.createElement("a");
        a.href = l.href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.className = "small";
        a.textContent = l.text;
        linkRow.appendChild(a);
        box.appendChild(linkRow);
      }
      const ol = document.createElement("ol");
      ol.className = "small muted conn-steps";
      for (const step of (help.steps || [])) {
        const li = document.createElement("li");
        li.textContent = step;
        ol.appendChild(li);
      }
      box.appendChild(ol);
      item.appendChild(box);
    }

    const row = document.createElement("div");
    row.className = "row";
    const inputs = [];
    for (const f of fields) {
      const input = document.createElement("input");
      input.type = f.secret ? "password" : "text";
      input.placeholder = f.placeholder;
      input.value = f.value || "";
      input.autocomplete = "off";
      row.appendChild(input);
      inputs.push(input);
    }
    const connect = document.createElement("button");
    connect.type = "button";
    connect.className = "small";
    connect.textContent = status && status.connected ? "Update" : "Connect";
    connect.onclick = async () => {
      const payload = {};
      fields.forEach((f, i) => { payload[f.key] = inputs[i].value.trim(); });
      if (fields.some((f, i) => f.required && !inputs[i].value.trim())) {
        setStatus("Fill in the " + title + " field first.", true);
        return;
      }
      setStatus("Connecting " + title + "...");
      const r = await api("/me/connections/" + provider, { method: "POST", body: JSON.stringify(payload) });
      if (!r.ok) { setStatus(title + " connect failed: " + detail(r.data, r.body || r.status), true); return; }
      setStatus(title + " connected.");
      loadConnections();
    };
    row.appendChild(connect);

    if (status && status.connected) {
      const off = document.createElement("button");
      off.type = "button";
      off.className = "secondary small";
      off.textContent = "Disconnect";
      off.onclick = async () => {
        const r = await api("/me/connections/" + provider, { method: "DELETE" });
        if (!r.ok) { setStatus(title + " disconnect failed: " + detail(r.data, r.body || r.status), true); return; }
        setStatus(title + " disconnected.");
        loadConnections();
      };
      row.appendChild(off);
    }
    item.appendChild(row);
    return item;
  }

  async function loadConnections() {
    const r = await api("/me/connections");
    els.connectionsList.textContent = "";
    if (!r.ok) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "Could not load connections: " + detail(r.data, r.body || r.status);
      els.connectionsList.appendChild(empty);
      return;
    }
    const conns = r.data.connections || {};
    els.connectionsList.appendChild(connItem(
      "github", "GitHub",
      conns.github,
      [{ key: "token", placeholder: "GitHub personal access token (repo scope)", secret: true, required: true }],
      "Used for repository storage of apps built for you.",
      {
        link: "https://github.com/settings/tokens/new?scopes=repo&description=AI%20Factory",
        linkText: "Create a GitHub token (repo scope pre-selected)",
        steps: [
          "Sign in to GitHub, then click the link above. It opens the token page directly.",
          "Check that the 'repo' scope is ticked. It is already ticked by the link.",
          "Click 'Generate token' at the bottom of the page.",
          "Copy the token that starts with ghp_. GitHub shows it only once.",
          "Paste it into the field below and click Connect.",
        ],
      }
    ));
    els.connectionsList.appendChild(connItem(
      "render", "Render",
      conns.render,
      [
        { key: "api_key", placeholder: "Render API key", secret: true, required: true },
        { key: "service_id", placeholder: "Render service id (optional)", secret: false, required: false, value: (conns.render && conns.render.service_id) || "" },
      ],
      "Used to deploy your app on your own Render account.",
      {
        link: "https://dashboard.render.com/u/settings?add-api-key",
        linkText: "Create a Render API key (opens the create form)",
        links: [
          { href: "https://github.com/apps/render/installations/new", text: "Connect your GitHub account to Render (for private repos, one-time)" },
        ],
        steps: [
          "Sign in to Render, then click the first link above. It opens the API key form.",
          "Give the key a name, pick your workspace, and give it access to your services.",
          "Click 'Generate API key'. Render shows the key only once.",
          "Copy the key, paste it into the field below, and click Connect.",
          "Optional: click the second link above to let Render read your private GitHub repos. GitHub asks you to approve it once. New app repos are public, so they do not need this.",
          "Service id is optional. Leave it empty, or paste it from your Render service page URL.",
        ],
      }
    ));
    els.connectionsList.appendChild(connItem(
      "supabase", "Supabase",
      conns.supabase,
      [
        { key: "access_token", placeholder: "Supabase access token (sbp_...)", secret: true, required: true },
        { key: "project_ref", placeholder: "Project ref (optional)", secret: false, required: false, value: (conns.supabase && conns.supabase.project_ref) || "" },
      ],
      "Used for your own Supabase database.",
      {
        link: "https://supabase.com/dashboard/account/tokens",
        linkText: "Create a Supabase access token (opens the tokens page)",
        steps: [
          "Sign in to Supabase, then click the link above. It opens your Access Tokens page.",
          "Click 'Generate new token', enter a name, and pick an expiry date.",
          "Click to create the token. Supabase shows it only once.",
          "Copy the token that starts with sbp_, paste it into the field below, and click Connect.",
          "Project ref is optional. Leave it empty, or paste it from your Supabase project URL.",
        ],
      }
    ));
  }

  // ---------------------------------------------------------------- boot

  els.loginBtn.onclick = login;
  els.loginPassword.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); login(); }
  });
  els.logout.onclick = logout;
  els.createUserBtn.onclick = createUser;

  function start() {
    if (ownerSecret()) {
      showOwner();
    } else if (userToken()) {
      showUser();
      loadMe();
      loadConnections();
      if (!window.__afUsageTimer) {
        window.__afUsageTimer = setInterval(() => { if (userToken() && !ownerSecret()) loadMe(); }, 10000);
      }
    } else {
      showLogin();
    }
  }

  window.addEventListener("af-auth", start);
  start();
})();
