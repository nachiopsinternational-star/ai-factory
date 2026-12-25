/* nach-ai PWA client.
 * Talks only to the Render relay with a user-supplied bearer secret kept in
 * localStorage. No provider keys, GitHub tokens, or VAPID private keys exist
 * in the browser. Render stays cold-start-on-open: the page pings /health once
 * on load and retries until the relay wakes.
 */
(function () {
  "use strict";

  const CFG = window.AI_FACTORY_CONFIG || {};
  const RELAY_URL = String(CFG.relayUrl || "").replace(/\/+$/, "");
  const VAPID_PUBLIC_KEY = String(CFG.vapidPublicKey || "");

  const STORE = {
    secret: "relay_secret",
    thread: "af_thread_id",
    queue: "af_queue_v1",
    planId: "af_plan_id",
    planIds: "af_plan_ids_v1",
    planKind: "af_plan_kind",
    voice: "af_voice_on",
    live: "af_live_on",
    targetRepo: "af_target_repo",
    uploadKey: "af_upload_key",
    uploadNames: "af_upload_names",
    threads: "af_threads_v1",
    removed: "af_removed_v1",
  };
  const QUEUE_LIMIT = 60;
  const STATES = ["queued", "dispatched", "running", "needs-approval", "done"];

  const state = {
    relayReady: false,
    status: null,
    queue: loadJson(STORE.queue, []),
    threadId: localStorage.getItem(STORE.thread) || newThreadId(),
    planId: localStorage.getItem(STORE.planId) || "",
    planKind: localStorage.getItem(STORE.planKind) === "general" ? "general" : "development",
    planIds: loadJson(STORE.planIds, {}),
    sending: false,
    statusErrors: [],
    uploadKey: localStorage.getItem(STORE.uploadKey) || "",
    uploadNames: loadJson(STORE.uploadNames, []),
    threads: loadJson(STORE.threads, []),
    removed: loadJson(STORE.removed, []),
    chatImage: null,
    chatFile: null,
    memory: null,
    latestReply: "",
  };
  if (!Array.isArray(state.queue)) state.queue = [];
  if (!Array.isArray(state.uploadNames)) state.uploadNames = [];
  if (!Array.isArray(state.threads)) state.threads = [];
  if (!Array.isArray(state.removed)) state.removed = [];
  if (!state.threads.some((t) => t && t.id === state.threadId)) {
    state.threads.unshift({ id: state.threadId, title: "New chat", updated_at: new Date().toISOString() });
  }
  localStorage.setItem(STORE.thread, state.threadId);
  const legacyPlanId = state.planId;
  if (!state.planIds || typeof state.planIds !== "object" || Array.isArray(state.planIds)) state.planIds = {};
  for (const kindName of ["development", "general"]) {
    if (typeof state.planIds[kindName] !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$/.test(state.planIds[kindName])) state.planIds[kindName] = "";
  }
  if (!state.planIds.development) {
    state.planIds.development = /^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$/.test(legacyPlanId || "") ? legacyPlanId : newPlanId();
  }
  if (!state.planIds.general) state.planIds.general = newPlanId();
  state.planId = state.planIds[state.planKind];
  savePlanIds();

  const $ = (id) => document.getElementById(id);
  const els = {
    status: $("status"), statusText: $("statusText"), secret: $("secret"), saveSecret: $("saveSecret"),
    enablePush: $("enablePush"), tabProjects: $("tabProjects"), tabChat: $("tabChat"), tabPlan: $("tabPlan"),
    viewProjects: $("viewProjects"), viewChat: $("viewChat"), viewPlan: $("viewPlan"), activeRun: $("activeRun"),
    checkpointStep: $("checkpointStep"), briefs: $("briefs"), queueList: $("queueList"),
    clearDone: $("clearDone"), refreshStatus: $("refreshStatus"), projectInput: $("projectInput"),
    sendProject: $("sendProject"), threadLabel: $("threadLabel"), chatLog: $("chatLog"),
    chatInput: $("chatInput"), sendChat: $("sendChat"), chatQueue: $("chatQueue"), newChat: $("newChat"),
    deleteChat: $("deleteChat"), chatThreadSelect: $("chatThreadSelect"), chatJumpBtn: $("chatJumpBtn"),
    chatImage: $("chatImage"), chatImagePrev: $("chatImagePrev"), chatFile: $("chatFile"),
    memoryList: $("memoryList"), memoryInput: $("memoryInput"), addMemory: $("addMemory"),
    clearMemory: $("clearMemory"), refreshMemory: $("refreshMemory"),
    planLabel: $("planLabel"), planLog: $("planLog"), planInput: $("planInput"),
    planKindBadge: $("planKindBadge"), planModeDev: $("planModeDev"), planModeGeneral: $("planModeGeneral"),
    planModeDevLast: $("planModeDevLast"), planModeGeneralLast: $("planModeGeneralLast"),
    sendPlan: $("sendPlan"), newPlan: $("newPlan"), exportPlan: $("exportPlan"), exportPlanPdf: $("exportPlanPdf"),
    planList: $("planList"), planQueue: $("planQueue"), voiceStatus: $("voiceStatus"),
    planUpload: $("planUpload"), planUploads: $("planUploads"),
    micBtn: $("micBtn"), liveBtn: $("liveBtn"), voiceBtn: $("voiceBtn"),
    pushBox: $("pushBox"), log: $("log"), toast: $("toast"), targetRepo: $("targetRepo"),
    themeToggle: $("themeToggle"),
    projectUpload: $("projectUpload"), projectUploads: $("projectUploads"),
    clearProjectUploads: $("clearProjectUploads"), newRepoName: $("newRepoName"), extraRepos: $("extraRepos"),
    pageTitle: $("pageTitle"), pageSubtitle: $("pageSubtitle"), navProjectCount: $("navProjectCount"),
    settingsDrawer: $("settingsDrawer"), settingsBackdrop: $("settingsBackdrop"), closeSettings: $("closeSettings"),
    settingsAppearance: $("settingsAppearance"), settingsConnection: $("settingsConnection"), settingsAccount: $("settingsAccount"), settingsNotifications: $("settingsNotifications"),
    paletteBackdrop: $("paletteBackdrop"), paletteInput: $("paletteInput"), paletteList: $("paletteList"),
    shortcutsBackdrop: $("shortcutsBackdrop"), closeShortcuts: $("closeShortcuts"), closeShortcutsBtn: $("closeShortcutsBtn"),
    sideAccountName: $("sideAccountName"), sideAccountMeta: $("sideAccountMeta"), sideAccountAvatar: $("sideAccountAvatar"),
  };
  function updateNewRepoField() {
    if (!els.newRepoName || !els.targetRepo) return;
    const isNew = els.targetRepo.value === "new";
    els.newRepoName.style.display = isNew ? "" : "none";
    const wrap = document.getElementById("newRepoField");
    if (wrap) wrap.style.display = isNew ? "" : "none";
  }
  const THEME_PREFS = ["dark", "light", "system"];
  const THEME_META = { dark: "#060913", light: "#f3f5fb" };
  function themePref() {
    const saved = localStorage.getItem("af_theme");
    return THEME_PREFS.includes(saved) ? saved : "dark";
  }
  function prefersLightScheme() {
    try { return !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches); } catch (_) { return false; }
  }
  function resolveTheme(pref) {
    if (pref === "system") return prefersLightScheme() ? "light" : "dark";
    return pref === "light" ? "light" : "dark";
  }
  function applyTheme(pref) {
    const choice = THEME_PREFS.includes(pref) ? pref : "dark";
    const resolved = resolveTheme(choice);
    const isLight = resolved === "light";
    try { localStorage.setItem("af_theme", choice); } catch (_) {}
    document.documentElement.setAttribute("data-theme", resolved);
    document.documentElement.setAttribute("data-theme-pref", choice);
    if (els.themeToggle) {
      const label = els.themeToggle.querySelector(".btn-label");
      const text = isLight ? "Dark mode" : "Light mode";
      if (label) label.textContent = text;
      else els.themeToggle.textContent = text;
      els.themeToggle.setAttribute("title", isLight ? "Switch to dark mode" : "Switch to light mode");
      els.themeToggle.setAttribute("aria-label", isLight ? "Switch to dark mode" : "Switch to light mode");
      els.themeToggle.setAttribute("aria-pressed", String(isLight));
    }
    document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
      const active = btn.getAttribute("data-theme-choice") === choice;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", String(active));
    });
    const hint = document.getElementById("themeHint");
    if (hint) {
      hint.textContent = choice === "system"
        ? "Matching this device \u2014 currently " + resolved + "."
        : "Using the " + choice + " workspace.";
    }
    const meta = document.getElementById("metaThemeColor");
    if (meta) meta.setAttribute("content", THEME_META[resolved] || THEME_META.dark);
  }
  applyTheme(themePref());
  if (els.themeToggle) {
    els.themeToggle.addEventListener("click", () => {
      const now = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
      applyTheme(now);
    });
  }
  document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pref = btn.getAttribute("data-theme-choice") || "dark";
      applyTheme(pref);
      toast(pref === "system" ? "Theme follows your device." : "Theme set to " + pref + ".");
    });
  });
  try {
    const schemeQuery = window.matchMedia("(prefers-color-scheme: light)");
    const onSchemeChange = () => { if (themePref() === "system") applyTheme("system"); };
    if (schemeQuery.addEventListener) schemeQuery.addEventListener("change", onSchemeChange);
    else if (schemeQuery.addListener) schemeQuery.addListener(onSchemeChange);
  } catch (_) {}

  if (els.targetRepo) {
    let savedRepo = localStorage.getItem(STORE.targetRepo);
    // Old default was the factory repo. New apps must use their own repo.
    if (savedRepo === "ai-factory") {
      savedRepo = "new";
      localStorage.setItem(STORE.targetRepo, savedRepo);
    }
    if (savedRepo && Array.from(els.targetRepo.options).some((o) => o.value === savedRepo)) {
      els.targetRepo.value = savedRepo;
    }
    updateNewRepoField();
    els.targetRepo.addEventListener("change", () => {
      localStorage.setItem(STORE.targetRepo, els.targetRepo.value);
      updateNewRepoField();
      log("Target repository: " + els.targetRepo.value);
    });
  }

  function loadJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return fallback;
      return JSON.parse(raw);
    } catch (_) {
      return fallback;
    }
  }

  function saveRemoved() {
    try { localStorage.setItem(STORE.removed, JSON.stringify(state.removed)); } catch (_) {}
  }
  function threadTombstone(threadId) {
    return "thread:" + String(threadId || "");
  }
  function isThreadRemoved(threadId) {
    return !!threadId && state.removed.includes(threadTombstone(threadId));
  }
  function saveQueue() {
    if (state.queue.length > QUEUE_LIMIT) {
      const active = state.queue.filter((it) => it.state !== "done");
      const done = state.queue.filter((it) => it.state === "done").slice(-Math.max(0, QUEUE_LIMIT - active.length));
      state.queue = state.queue.filter((it) => active.includes(it) || done.includes(it));
    }
    try { localStorage.setItem(STORE.queue, JSON.stringify(state.queue)); } catch (_) {}
  }

  function newThreadId() {
    const rand = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(16).slice(2) + Date.now().toString(16)).replace(/[^a-zA-Z0-9]/g, "").slice(0, 12);
    return ("web-" + rand).slice(0, 40);
  }

  function newPlanId() {
    const rand = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(16).slice(2) + Date.now().toString(16)).replace(/[^a-zA-Z0-9]/g, "").slice(0, 10);
    return ("plan-" + rand).slice(0, 60);
  }

  function newClientMsgId() {
    const rand = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(16).slice(2)).replace(/[^a-zA-Z0-9]/g, "").slice(0, 10);
    return ("c-" + Date.now().toString(36) + "-" + rand).slice(0, 60);
  }

  function getSecret() {
    return (localStorage.getItem(STORE.secret) || localStorage.getItem("af_user_token") || "").trim();
  }

  function log(msg) {
    const line = new Date().toLocaleTimeString() + "  " + msg;
    els.log.textContent = (line + "\n" + els.log.textContent).split("\n").slice(0, 60).join("\n");
  }

  let toastTimer = null;
  function toast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.remove("show"), 2200);
  }

  function setRelayStatus(kind, text) {
    els.status.className = "pill " + kind;
    els.statusText.textContent = text;
  }

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    return sameDay ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function badge(text) {
    const cls = String(text || "").replace("_", "-");
    return el("span", "badge " + cls, text);
  }

  function iconEl(icon) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#" + icon);
    svg.appendChild(use);
    return svg;
  }

  function iconTile(icon, extra) {
    const span = el("span", "icon-tile small-tile" + (extra ? " " + extra : ""));
    span.appendChild(iconEl(icon));
    return span;
  }

  function emptyState(icon, title, hint, compact) {
    const node = el("div", "empty empty-rich" + (compact ? " compact-empty" : ""));
    const iconWrap = el("span", "empty-icon");
    iconWrap.appendChild(iconEl(icon));
    node.appendChild(iconWrap);
    if (title) node.appendChild(el("strong", "", title));
    if (hint) node.appendChild(el("span", "", hint));
    return node;
  }

  function autoGrow(node) {
    if (!node) return;
    const max = node.id === "chatInput" ? 200 : 240;
    node.style.height = "auto";
    const next = Math.min(node.scrollHeight + 2, max);
    node.style.height = next + "px";
    node.style.overflowY = node.scrollHeight > max ? "auto" : "hidden";
  }

  function short(text, n) {
    const s = String(text || "").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  // Replies can end with an OPTIONS block. The app shows those choices as
  // quiz-style bars and adds a custom answer box. The markers are hidden.
  function parseReplyOptions(text) {
    const raw = String(text || "");
    const re = /<!--\s*OPTIONS:START\s*-->([\s\S]*?)<!--\s*OPTIONS:END\s*-->/i;
    const match = raw.match(re);
    if (!match) return { body: raw, options: [] };
    const options = match[1]
      .split(/\r?\n/)
      .map((line) => line.replace(/^\s*(?:[-*+]|\d+[.)]|[A-Za-z][.)])\s*/, "").trim())
      .filter(Boolean)
      .slice(0, 6);
    const body = (raw.slice(0, match.index) + raw.slice(match.index + match[0].length))
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    return { body, options };
  }

  function quizNode(options, onPick) {
    const wrap = el("div", "quiz");
    let locked = false;
    const pick = (value) => {
      if (locked) return;
      locked = true;
      wrap.classList.add("answered");
      onPick(value);
    };
    options.forEach((opt, i) => {
      const bar = el("button", "quiz-option");
      bar.type = "button";
      bar.appendChild(el("span", "quiz-letter", String.fromCharCode(65 + i)));
      bar.appendChild(el("span", "quiz-text", opt));
      bar.appendChild(el("span", "quiz-bar"));
      bar.onclick = () => pick(opt);
      wrap.appendChild(bar);
    });
    const custom = el("div", "quiz-custom");
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "Or type your own answer...";
    input.setAttribute("aria-label", "Custom answer");
    const send = el("button", "small", "Send");
    send.type = "button";
    const submit = () => {
      const value = input.value.trim();
      if (value) pick(value);
    };
    send.onclick = submit;
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        submit();
      }
    });
    custom.appendChild(input);
    custom.appendChild(send);
    wrap.appendChild(custom);
    return wrap;
  }

  function openLocalViewer(payload) {
    try { localStorage.setItem("af_view_payload", JSON.stringify(payload || {})); } catch (_) {}
    window.open("./viewer.html?kind=text", "_blank", "noopener");
  }

  function openPlanViewer(planId) {
    if (!planId) return;
    window.open("./viewer.html?kind=plan&id=" + encodeURIComponent(planId), "_blank", "noopener");
  }

  // ---------------------------------------------------------------- rich chat rendering

  const RICH = { pyodide: null, mermaidPromise: null, seq: 0, frames: new Map(), videoCache: new Map(), chatSig: "", chatThread: "" };
  const scriptCache = {};
  const ANIM_BRIDGE = `(function(){
    try {
      if (window.__afBridge) return;
      window.__afBridge = true;
      var paused = false, waiting = [], nativeRaf = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : null;
      if (nativeRaf) {
        window.requestAnimationFrame = function(cb) {
          return nativeRaf(function(ts) {
            if (paused) { waiting.push(cb); return; }
            cb(ts);
          });
        };
      }
      function send(msg) { try { parent.postMessage(msg, "*"); } catch (e) {} }
      var rec = null, chunks = [], timer = null;
      function stopRec() { if (rec && rec.state !== "inactive") { try { rec.stop(); } catch (e) {} } }
      window.addEventListener("message", function(ev) {
        var d = ev.data || {};
        if (!d || typeof d !== "object" || !d.type) return;
        if (d.type === "af-anim-toggle") {
          paused = !paused;
          if (!paused) { var q = waiting.splice(0); q.forEach(function(cb) { window.requestAnimationFrame(cb); }); }
          send({ type: "af-anim-state", frameId: d.frameId, paused: paused });
        } else if (d.type === "af-record-start") {
          var canvas = document.querySelector("canvas");
          if (!canvas || typeof canvas.captureStream !== "function" || !window.MediaRecorder) {
            send({ type: "af-record-error", frameId: d.frameId, error: "This preview needs a <canvas> animation to record as video." });
            return;
          }
          try {
            var mime = "";
            ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"].some(function(m) {
              if (MediaRecorder.isTypeSupported(m)) { mime = m; return true; }
              return false;
            });
            var stream = canvas.captureStream(30);
            rec = new MediaRecorder(stream, mime ? { mimeType: mime, videoBitsPerSecond: 4000000 } : { videoBitsPerSecond: 4000000 });
            chunks = [];
            rec.ondataavailable = function(e) { if (e.data && e.data.size) chunks.push(e.data); };
            rec.onstop = function() {
              var blob = new Blob(chunks, { type: "video/webm" });
              rec = null; chunks = [];
              if (timer) { clearTimeout(timer); timer = null; }
              send({ type: "af-record-done", frameId: d.frameId, blob: blob });
            };
            rec.start();
            var secs = Math.max(1, Math.min(30, Number(d.seconds) || 6));
            timer = setTimeout(stopRec, secs * 1000);
            send({ type: "af-record-started", frameId: d.frameId, seconds: secs });
          } catch (err) {
            rec = null;
            send({ type: "af-record-error", frameId: d.frameId, error: String(err && err.message || err).slice(0, 140) });
          }
        } else if (d.type === "af-record-stop") {
          stopRec();
        }
      });
    } catch (e) {}
  })();`;

  window.addEventListener("message", (ev) => {
    const d = ev.data;
    if (!d || typeof d !== "object" || !d.frameId) return;
    const entry = RICH.frames.get(String(d.frameId));
    if (!entry) return;
    if (d.type === "af-anim-state" && entry.onAnimState) entry.onAnimState(!!d.paused);
    else if (d.type === "af-record-done" && entry.onRecordDone) entry.onRecordDone(d.blob);
    else if (d.type === "af-record-error" && entry.onRecordError) entry.onRecordError(String(d.error || "Recording failed"));
  });

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = String(filename || "download").replace(/[\\/:*?"<>|]+/g, "_");
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
    ));
  }

  function escapeAttr(value) {
    return escapeHtml(value).replace(/\n/g, "&#10;");
  }

  function safeUrl(url, allowMail) {
    const raw = String(url || "").trim();
    if (/^https?:\/\//i.test(raw)) return raw;
    if (allowMail && /^mailto:/i.test(raw)) return raw;
    return "";
  }

  function inlineMd(raw) {
    const hold = [];
    const keep = (html) => { hold.push(html); return "\u0000I" + (hold.length - 1) + "\u0000"; };
    let s = String(raw == null ? "" : raw);
    s = s.replace(/`([^`]+)`/g, (_, code) => keep("<code>" + escapeHtml(code) + "</code>"));
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (_, alt, url) => {
      const safe = safeUrl(url, false);
      if (!safe) return escapeHtml(alt || "");
      return keep('<img class="md-img" loading="lazy" src="' + escapeAttr(safe) + '" alt="' + escapeAttr(alt || "") + '">');
    });
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (_, label, url) => {
      const safe = safeUrl(url, true);
      if (!safe) return escapeHtml(label);
      return keep('<a href="' + escapeAttr(safe) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(label) + '</a>');
    });
    s = s.replace(/(^|[\s(])((?:https?:\/\/)[^\s<)]+)/g, (m, pre, url) => (
      pre + keep('<a href="' + escapeAttr(url) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(url) + '</a>')
    ));
    s = escapeHtml(s);
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w])_([^_\n]+)_/g, "$1<em>$2</em>");
    s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
    s = s.replace(/\u0000I(\d+)\u0000/g, (_, idx) => hold[Number(idx)] || "");
    return s;
  }

  function markdownToHtml(source) {
    const raw = String(source == null ? "" : source).replace(/\r\n?/g, "\n");
    const blocks = [];
    const holdBlock = (html) => { blocks.push(html); return "\u0000B" + (blocks.length - 1) + "\u0000"; };
    let text = raw.replace(/```([A-Za-z0-9_+#.-]*)[ \t]*\n?([\s\S]*?)```/g, (_, langRaw, code) => {
      const lang = String(langRaw || "").toLowerCase();
      if (lang === "mermaid") {
        return "\n\n" + holdBlock('<div class="mermaid-block" data-src="' + escapeAttr(code) + '"></div>') + "\n\n";
      }
      const isPy = lang === "python" || lang === "py";
      const label = lang ? '<span class="code-lang">' + escapeHtml(lang) + '</span>' : "";
      const buttons = '<button type="button" class="code-btn copy-btn">Copy</button>' +
        (isPy ? '<button type="button" class="code-btn py-run">Run</button>' : "");
      return "\n\n" + holdBlock(
        '<div class="code-wrap"><div class="code-head">' + label +
        '<span class="code-actions">' + buttons + '</span></div>' +
        '<pre><code>' + escapeHtml(String(code).replace(/\n$/, "")) + '</code></pre>' +
        '<div class="py-out" hidden></div></div>'
      ) + "\n\n";
    });
    const lines = text.split("\n");
    const out = [];
    let para = [];
    let list = null;
    const flushPara = () => {
      if (para.length) { out.push("<p>" + para.map(inlineMd).join("<br>") + "</p>"); para = []; }
    };
    const flushList = () => {
      if (list) {
        out.push("<" + list.type + ">" + list.items.map((it) => "<li>" + inlineMd(it) + "</li>").join("") + "</" + list.type + ">");
        list = null;
      }
    };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const trimmed = line.trim();
      const tokenMatch = trimmed.match(/^\u0000B(\d+)\u0000$/);
      if (tokenMatch) { flushPara(); flushList(); out.push(blocks[Number(tokenMatch[1])] || ""); continue; }
      if (!trimmed) { flushPara(); flushList(); continue; }
      if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[i + 1])) {
        flushPara(); flushList();
        const splitRow = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
        const head = splitRow(line);
        const rows = [];
        let j = i + 2;
        while (j < lines.length && lines[j].trim() && lines[j].includes("|")) { rows.push(splitRow(lines[j])); j++; }
        let html = '<div class="table-wrap"><table><thead><tr>' +
          head.map((c) => "<th>" + inlineMd(c) + "</th>").join("") + "</tr></thead><tbody>";
        for (const row of rows) {
          html += "<tr>" + head.map((_, k) => "<td>" + inlineMd(row[k] || "") + "</td>").join("") + "</tr>";
        }
        html += "</tbody></table></div>";
        out.push(html);
        i = j - 1;
        continue;
      }
      const heading = line.match(/^ {0,3}(#{1,4})\s+(.+?)\s*#*\s*$/);
      if (heading) {
        flushPara(); flushList();
        const lvl = Math.min(heading[1].length + 2, 6);
        out.push("<h" + lvl + ">" + inlineMd(heading[2]) + "</h" + lvl + ">");
        continue;
      }
      if (/^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { flushPara(); flushList(); out.push("<hr>"); continue; }
      if (/^ {0,3}>\s?/.test(line)) {
        flushPara(); flushList();
        const quoteLines = [];
        while (i < lines.length && /^ {0,3}>\s?/.test(lines[i])) {
          quoteLines.push(lines[i].replace(/^ {0,3}>\s?/, ""));
          i++;
        }
        i--;
        out.push("<blockquote><p>" + quoteLines.map(inlineMd).join("<br>") + "</p></blockquote>");
        continue;
      }
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ul || ol) {
        flushPara();
        const type = ul ? "ul" : "ol";
        if (!list || list.type !== type) { flushList(); list = { type, items: [] }; }
        list.items.push((ul || ol)[1]);
        continue;
      }
      if (list) flushList();
      para.push(trimmed);
    }
    flushPara(); flushList();
    return out.join("");
  }

  function loadScriptOnce(src) {
    if (scriptCache[src]) return scriptCache[src];
    scriptCache[src] = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => { delete scriptCache[src]; reject(new Error("Could not load " + src)); };
      document.head.appendChild(script);
    });
    return scriptCache[src];
  }

  function ensureMermaid() {
    if (window.mermaid) return Promise.resolve(window.mermaid);
    if (!RICH.mermaidPromise) {
      RICH.mermaidPromise = loadScriptOnce("https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js").then(() => {
        if (!window.mermaid) throw new Error("mermaid missing");
        window.mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: document.documentElement.getAttribute("data-theme") === "light" ? "default" : "dark",
        });
        return window.mermaid;
      }).catch((err) => { RICH.mermaidPromise = null; throw err; });
    }
    return RICH.mermaidPromise;
  }

  async function renderMermaidBlock(node) {
    const src = node.getAttribute("data-src") || "";
    if (!src) return;
    node.innerHTML = '<div class="rich-loading">Loading diagram...</div>';
    try {
      const mermaid = await ensureMermaid();
      const id = "mmd-" + (++RICH.seq);
      const rendered = await mermaid.render(id, src);
      node.innerHTML = rendered && rendered.svg ? rendered.svg : "";
    } catch (_) {
      node.textContent = "";
      node.appendChild(el("pre", "rich-fallback", src));
    }
  }

  function ensurePyodide() {
    if (RICH.pyodide) return Promise.resolve(RICH.pyodide);
    if (!RICH.pyodidePromise) {
      RICH.pyodidePromise = loadScriptOnce("https://cdn.jsdelivr.net/pyodide/v0.26.2/full/pyodide.js").then(async () => {
        if (!window.loadPyodide) throw new Error("Pyodide missing");
        RICH.pyodide = await window.loadPyodide({ indexURL: "https://cdn.jsdelivr.net/pyodide/v0.26.2/full/" });
        return RICH.pyodide;
      }).catch((err) => { RICH.pyodidePromise = null; throw err; });
    }
    return RICH.pyodidePromise;
  }

  async function runPython(code, outEl, btn) {
    outEl.hidden = false;
    outEl.textContent = "Loading Python in your browser (first run takes a few seconds)...";
    if (btn) { btn.disabled = true; btn.textContent = "Running..."; }
    try {
      const py = await ensurePyodide();
      outEl.textContent = "Running...";
      let stdout = "";
      py.setStdout({ batched: (line) => { stdout += line + "\n"; } });
      py.setStderr({ batched: (line) => { stdout += line + "\n"; } });
      try { await py.loadPackagesFromImports(code); } catch (_) {}
      let result;
      try {
        result = await py.runPythonAsync(code);
      } catch (err) {
        stdout += "\n" + String(err && err.message ? err.message : err);
      }
      let plotsProxy = null;
      try {
        plotsProxy = await py.runPython(
          'import sys\n' +
          '_plots = []\n' +
          'if "matplotlib" in sys.modules:\n' +
          '    _mp = sys.modules.get("matplotlib.pyplot")\n' +
          '    if _mp is not None:\n' +
          '        import io as _io, base64 as _b64\n' +
          '        for _n in _mp.get_fignums():\n' +
          '            _f = _mp.figure(_n)\n' +
          '            _buf = _io.BytesIO()\n' +
          '            _f.savefig(_buf, format="png", bbox_inches="tight")\n' +
          '            _plots.append(_b64.b64encode(_buf.getvalue()).decode())\n' +
          '            _mp.close(_f)\n' +
          '_plots\n'
        );
      } catch (_) { plotsProxy = null; }
      const plots = plotsProxy && plotsProxy.toJs ? plotsProxy.toJs() : (plotsProxy || []);
      outEl.textContent = "";
      if (stdout.trim()) outEl.appendChild(el("pre", "py-stdout", stdout.trim()));
      if (result !== undefined && result !== null && String(result).trim()) outEl.appendChild(el("pre", "py-stdout", String(result)));
      for (const b64 of plots) {
        const img = document.createElement("img");
        img.className = "py-plot";
        img.src = "data:image/png;base64," + b64;
        img.alt = "Python chart";
        outEl.appendChild(img);
      }
      if (!outEl.childNodes.length) outEl.appendChild(el("div", "small muted", "Ran with no output."));
    } catch (err) {
      outEl.textContent = "Python could not run: " + String(err && err.message ? err.message : err);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Run"; }
    }
  }

  function copyText(text, btn) {
    const done = () => {
      if (!btn) return;
      const old = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = old; }, 1200);
    };
    const fallback = () => {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); done(); } catch (_) {}
      ta.remove();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(fallback);
    } else {
      fallback();
    }
  }

  function hydrateRich(root) {
    root.querySelectorAll(".code-wrap").forEach((wrap) => {
      const codeEl = wrap.querySelector("code");
      const copyBtn = wrap.querySelector(".copy-btn");
      if (copyBtn && codeEl) copyBtn.onclick = () => copyText(codeEl.textContent || "", copyBtn);
      const runBtn = wrap.querySelector(".py-run");
      const outEl = wrap.querySelector(".py-out");
      if (runBtn && outEl && codeEl) runBtn.onclick = () => runPython(codeEl.textContent || "", outEl, runBtn);
    });
    root.querySelectorAll(".mermaid-block").forEach((node) => renderMermaidBlock(node));
  }

  function wrapHtmlDoc(content, extraCss, bridge) {
    const src = String(content || "");
    const bridgeTag = bridge ? ("<script>" + ANIM_BRIDGE + "</script>") : "";
    if (/<html[\s>]/i.test(src)) {
      if (!bridge) return src;
      if (/<head[\s>]/i.test(src)) return src.replace(/<head([^>]*)>/i, "<head$1>" + bridgeTag);
      return src.replace(/<html([^>]*)>/i, "<html$1><head>" + bridgeTag + "</head>");
    }
    const css = extraCss || "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:16px;line-height:1.55;color:#111;background:#fff}";
    return '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>' + css + '</style>' + bridgeTag + '</head><body>' + src + '</body></html>';
  }

  function extractAttrs(attrText) {
    const attrs = {};
    const re = /([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
    let m;
    while ((m = re.exec(attrText || ""))) attrs[m[1].toLowerCase()] = m[2] !== undefined ? m[2] : (m[3] || "");
    return attrs;
  }

  function openOverlay(title, html) {
    let overlay = document.getElementById("afOverlay");
    if (!overlay) {
      overlay = el("div", "overlay");
      overlay.id = "afOverlay";
      overlay.hidden = true;
      const head = el("div", "overlay-head");
      const titleEl = el("strong", "overlay-title");
      const close = el("button", "secondary small", "Close");
      close.type = "button";
      head.appendChild(titleEl);
      head.appendChild(close);
      const frame = document.createElement("iframe");
      frame.className = "overlay-frame";
      frame.setAttribute("sandbox", "allow-scripts allow-forms allow-modals");
      overlay.appendChild(head);
      overlay.appendChild(frame);
      document.body.appendChild(overlay);
      close.onclick = () => { overlay.hidden = true; frame.srcdoc = ""; };
      overlay.addEventListener("click", (e) => { if (e.target === overlay) close.click(); });
      document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !overlay.hidden) close.click(); });
    }
    overlay.querySelector(".overlay-title").textContent = title || "Preview";
    overlay.querySelector(".overlay-frame").srcdoc = wrapHtmlDoc(html);
    overlay.hidden = false;
  }

  function artifactNode(type, title, content) {
    const kind = String(type || "html").toLowerCase();
    const card = el("div", "artifact");
    const head = el("div", "artifact-head");
    const label = el("div", "artifact-title");
    label.appendChild(el("span", "artifact-badge", kind.toUpperCase()));
    label.appendChild(el("strong", "", title || "Preview"));
    head.appendChild(label);
    const actions = el("div", "artifact-actions");
    head.appendChild(actions);
    card.appendChild(head);
    if (kind === "markdown" || kind === "md" || kind === "text") {
      const body = el("div", "md artifact-md");
      body.style.padding = "10px 12px";
      body.innerHTML = markdownToHtml(content);
      card.appendChild(body);
      hydrateRich(body);
      const copy = el("button", "secondary small", "Copy");
      copy.type = "button";
      copy.onclick = () => copyText(content, copy);
      actions.appendChild(copy);
      return card;
    }
    if (kind === "video") {
      let info = {};
      try { info = JSON.parse(content || "{}"); } catch (_) { info = { key: String(content || "").trim() }; }
      const key = String((info && info.key) || "").trim();
      const video = document.createElement("video");
      video.className = "artifact-video";
      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";
      video.hidden = true;
      const status = el("div", "small muted", "Loading video...");
      status.style.padding = "10px 12px";
      card.appendChild(status);
      card.appendChild(video);
      const dl = el("button", "secondary small", "Download");
      dl.type = "button";
      dl.disabled = true;
      dl.onclick = () => {
        const cached = RICH.videoCache.get(key);
        if (!cached || !cached.url) return;
        const a = document.createElement("a");
        a.href = cached.url;
        a.download = String(title || "video").replace(/[\\/:*?"<>|]+/g, "_") + ".mp4";
        document.body.appendChild(a);
        a.click();
        a.remove();
      };
      const full = el("button", "secondary small", "Full screen");
      full.type = "button";
      full.onclick = () => { try { if (video.requestFullscreen) video.requestFullscreen(); } catch (_) {} };
      actions.appendChild(dl);
      actions.appendChild(full);
      const loadVideo = () => {
        if (!key) return Promise.reject(new Error("Missing video key"));
        const cached = RICH.videoCache.get(key);
        if (cached && cached.url) return Promise.resolve(cached.url);
        if (cached && cached.promise) return cached.promise;
        const secret = getSecret();
        if (!secret) return Promise.reject(new Error("Save the relay secret first"));
        const promise = fetchWithTimeout(RELAY_URL + "/chat/video/" + encodeURIComponent(key), {
          headers: { "Authorization": "Bearer " + secret },
        }, 90000).then(async (res) => {
          if (!res.ok) {
            let detail = res.statusText || "video failed";
            try { const d = await res.json(); detail = d.detail || detail; } catch (_) {}
            throw new Error(typeof detail === "string" ? detail : "video download failed");
          }
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          RICH.videoCache.set(key, { url: url, promise: null });
          return url;
        }).catch((err) => {
          const cur = RICH.videoCache.get(key);
          if (cur && !cur.url) RICH.videoCache.delete(key);
          throw err;
        });
        RICH.videoCache.set(key, { url: "", promise: promise });
        return promise;
      };
      loadVideo().then((url) => {
        video.src = url;
        video.hidden = false;
        status.hidden = true;
        dl.disabled = false;
      }).catch((err) => {
        status.textContent = "Could not load the video: " + String(err && err.message ? err.message : err);
      });
      return card;
    }
    const frame = document.createElement("iframe");
    frame.className = "artifact-frame";
    frame.setAttribute("sandbox", kind === "svg" ? "" : "allow-scripts allow-forms allow-modals");
    frame.setAttribute("title", title || "Artifact");
    const isAnimation = kind === "html" || kind === "animation";
    frame.srcdoc = wrapHtmlDoc(
      content,
      kind === "svg" ? "body{margin:0;display:flex;align-items:center;justify-content:center;min-height:92vh;background:transparent}" : "",
      isAnimation
    );
    if (isAnimation) {
      const frameId = "af-frame-" + (++RICH.seq);
      const post = (msg) => {
        try { frame.contentWindow.postMessage(Object.assign({ frameId: frameId }, msg), "*"); } catch (_) {}
      };
      const pauseBtn = el("button", "secondary small", "Pause");
      pauseBtn.type = "button";
      pauseBtn.onclick = () => post({ type: "af-anim-toggle" });
      const recordBtn = el("button", "secondary small", "Record video");
      recordBtn.type = "button";
      let recording = false;
      let safety = null;
      const stopRecordingUi = () => {
        recording = false;
        recordBtn.disabled = false;
        recordBtn.textContent = "Record video";
        if (safety) { clearTimeout(safety); safety = null; }
      };
      RICH.frames.set(frameId, {
        onAnimState: (paused) => { pauseBtn.textContent = paused ? "Play" : "Pause"; },
        onRecordDone: (blob) => {
          stopRecordingUi();
          if (!blob) { toast("Recording returned no data."); return; }
          downloadBlob(blob, (title || "animation") + ".webm");
          toast("Animation saved as a WebM video.");
        },
        onRecordError: (msg) => { stopRecordingUi(); toast(msg || "Recording failed."); },
      });
      if (RICH.frames.size > 80) RICH.frames.delete(RICH.frames.keys().next().value);
      recordBtn.onclick = () => {
        if (recording) { post({ type: "af-record-stop" }); return; }
        recording = true;
        recordBtn.disabled = true;
        recordBtn.textContent = "Recording…";
        post({ type: "af-record-start", seconds: 6 });
        safety = setTimeout(() => { if (recording) stopRecordingUi(); }, 12000);
      };
      actions.appendChild(pauseBtn);
      actions.appendChild(recordBtn);
    }
    const openBtn = el("button", "secondary small", "Open full screen");
    openBtn.type = "button";
    openBtn.onclick = () => openOverlay(title || "Preview", content);
    actions.appendChild(openBtn);
    card.appendChild(frame);
    return card;
  }

  function sanitizeForPrint(raw) {
    try {
      const doc = new DOMParser().parseFromString(wrapHtmlDoc(raw), "text/html");
      doc.querySelectorAll("script,iframe,object,embed,link,base,form").forEach((n) => n.remove());
      doc.querySelectorAll("*").forEach((n) => {
        for (const attr of Array.from(n.attributes)) {
          const name = attr.name.toLowerCase();
          if (name.startsWith("on")) { n.removeAttribute(attr.name); continue; }
          if (/^(href|src|xlink:href)$/.test(name) && /^\s*javascript:/i.test(attr.value)) n.removeAttribute(attr.name);
        }
      });
      return "<!doctype html>\n" + doc.documentElement.outerHTML;
    } catch (_) {
      return "<!doctype html><body>" + escapeHtml(String(raw || "")) + "</body>";
    }
  }

  function printColorCss() {
    return "@media print{html,body{height:auto !important;min-height:auto !important;overflow:visible !important;-webkit-print-color-adjust:exact !important;print-color-adjust:exact !important}*{-webkit-print-color-adjust:exact !important;print-color-adjust:exact !important} .card,.doc,.page{overflow:visible !important;height:auto !important}}";
  }

  function withPrintColorCss(htmlDoc) {
    const tag = "<style>" + printColorCss() + "</style>";
    if (/<\/head>/i.test(htmlDoc)) return htmlDoc.replace(/<\/head>/i, tag + "</head>");
    if (/<head[^>]*>/i.test(htmlDoc)) return htmlDoc.replace(/<head([^>]*)>/i, "<head$1>" + tag);
    return htmlDoc.replace(/<html([^>]*)>/i, '<html$1><head><meta charset="utf-8">' + tag + "</head>");
  }

  function printableDoc(title, content, autoPrint) {
    const safeTitle = escapeHtml(title || "document");
    let htmlDoc = sanitizeForPrint(content);
    htmlDoc = withPrintColorCss(htmlDoc);
    if (/<title>[\s\S]*?<\/title>/i.test(htmlDoc)) htmlDoc = htmlDoc.replace(/<title>[\s\S]*?<\/title>/i, '<title>' + safeTitle + '</title>');
    else if (/<\/head>/i.test(htmlDoc)) htmlDoc = htmlDoc.replace(/<\/head>/i, '<title>' + safeTitle + '</title></head>');
    else htmlDoc = htmlDoc.replace(/<html([^>]*)>/i, '<html$1><head><meta charset="utf-8"><title>' + safeTitle + '</title></head>');
    const bar = '<div class="nach-pdf-bar"><strong>' + safeTitle + '</strong>'
      + '<button type="button" onclick="window.print()">Print / Save as PDF</button>'
      + '<span>Choose "Save as PDF" and turn on background graphics for full color.</span></div>';
    const barCss = '<style>'
      + '@page{size:A4;margin:10mm}'
      + '@media print{.nach-pdf-bar{display:none !important}}'
      + '.nach-pdf-bar{position:sticky;top:0;z-index:99999;display:flex;align-items:center;gap:12px;flex-wrap:wrap;'
      + 'padding:10px 16px;background:#0f172a;color:#f8fafc;font:13px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;'
      + 'box-shadow:0 2px 12px rgba(0,0,0,.25)}'
      + '.nach-pdf-bar button{border:0;border-radius:8px;padding:8px 14px;background:#6366f1;color:#fff;font-weight:700;cursor:pointer}'
      + '.nach-pdf-bar span{opacity:.8;font-size:12px}'
      + '</style>';
    if (/<\/head>/i.test(htmlDoc)) htmlDoc = htmlDoc.replace(/<\/head>/i, barCss + '</head>');
    else if (/<html[^>]*>/i.test(htmlDoc)) htmlDoc = htmlDoc.replace(/<html([^>]*)>/i, '<html$1><head><meta charset="utf-8">' + barCss + '</head>');
    else htmlDoc = '<!doctype html><html><head><meta charset="utf-8"><title>' + safeTitle + '</title>' + barCss + '</head><body>' + htmlDoc + '</body></html>';
    if (/<body[^>]*>/i.test(htmlDoc)) htmlDoc = htmlDoc.replace(/<body([^>]*)>/i, '<body$1>' + bar);
    else htmlDoc += bar;
    if (autoPrint) {
      const script = '<script>(function(){var done=false;function go(){if(done)return;done=true;try{window.print()}catch(_){}}'
        + 'if(document.readyState==="complete")setTimeout(go,400);'
        + 'else{window.addEventListener("load",function(){setTimeout(go,400)},{once:true});setTimeout(go,2500)}})();<\/script>';
      htmlDoc = htmlDoc.replace(/<\/body>/i, script + '</body>');
    }
    return htmlDoc;
  }

  function openPrintableTab(title, content, autoPrint) {
    const htmlDoc = printableDoc(title, content, autoPrint);
    const url = URL.createObjectURL(new Blob([htmlDoc], { type: "text/html;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10 * 60 * 1000);
    return url;
  }

  function downloadPdf(title, content) {
    openPrintableTab(title, content, true);
    toast("New tab opened. Choose 'Save as PDF' in the print dialog (or click the button at the top).");
  }

  function openPdfTab(title, content) {
    openPrintableTab(title, content, false);
    toast("Document opened in a new tab. Click 'Print / Save as PDF' at the top to save it.");
  }

  async function publishPdfLink(title, content, btn) {
    const secret = getSecret();
    if (!secret) { toast("Save the relay secret first."); return; }
    btn.disabled = true;
    btn.textContent = "Publishing...";
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
        body: JSON.stringify({ title: title, html: printableDoc(title, content, true) }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.id) throw new Error(data.detail || "publish failed");
      // Always use the configured https relay origin; uvicorn behind Render may
      // report an http base_url from request.base_url.
      const url = RELAY_URL + "/pdf/" + encodeURIComponent(data.id);
      try { await navigator.clipboard.writeText(url); } catch (_) {}
      const a = document.createElement("a");
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener";
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast("Link copied and opened in a new tab: " + url);
    } catch (e) {
      toast("Could not create link: " + (e && e.message ? e.message : e));
    } finally {
      btn.disabled = false;
      btn.textContent = "Get link";
    }
  }

  function documentNode(title, content) {
    const card = el("div", "doc-card");
    const head = el("div", "artifact-head");
    const label = el("div", "artifact-title");
    label.appendChild(el("span", "artifact-badge", "PDF"));
    label.appendChild(el("strong", "", title || "Document"));
    head.appendChild(label);
    const actions = el("div", "artifact-actions");
    const pdfBtn = el("button", "small", "Download PDF");
    pdfBtn.type = "button";
    pdfBtn.onclick = () => downloadPdf(title || "document", content);
    const tabBtn = el("button", "secondary small", "Open in new tab");
    tabBtn.type = "button";
    tabBtn.onclick = () => openPdfTab(title || "document", content);
    const htmlBtn = el("button", "secondary small", "Open preview");
    htmlBtn.type = "button";
    htmlBtn.onclick = () => openOverlay(title || "Document", content);
    const linkBtn = el("button", "secondary small", "Get link");
    linkBtn.type = "button";
    linkBtn.onclick = () => publishPdfLink(title || "document", content, linkBtn);
    actions.appendChild(pdfBtn);
    actions.appendChild(tabBtn);
    actions.appendChild(htmlBtn);
    actions.appendChild(linkBtn);
    head.appendChild(actions);
    const frame = document.createElement("iframe");
    frame.className = "doc-frame";
    frame.setAttribute("sandbox", "");
    frame.setAttribute("title", title || "Document");
    frame.srcdoc = wrapHtmlDoc(content);
    card.appendChild(head);
    card.appendChild(frame);
    return card;
  }

  function renderGenUi(container, name, attrs, body) {
    const comp = String(name || "").toLowerCase();
    const node = el("div", "genui genui-" + comp);
    try {
      if (comp === "quickreplies" || comp === "quick-reply") {
        const items = (body || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const wrap = el("div", "followups");
        items.forEach((it) => {
          const b = el("button", "followup-chip", it);
          b.type = "button";
          b.onclick = () => { const inp = document.getElementById("chatInput"); if (inp) { inp.value = it; inp.focus(); } };
          wrap.appendChild(b);
        });
        node.appendChild(wrap);
      } else if (comp === "statgrid") {
        let data = [];
        try { data = JSON.parse(body || "[]"); } catch (_) { data = []; }
        const grid = el("div", "stat-grid");
        (Array.isArray(data) ? data : []).forEach((d) => {
          const card = el("div", "stat-card");
          card.appendChild(el("div", "stat-value", String(d.value ?? "")));
          card.appendChild(el("div", "stat-label", String(d.label ?? "")));
          if (d.delta) card.appendChild(el("div", "stat-delta", String(d.delta)));
          grid.appendChild(card);
        });
        node.appendChild(grid);
      } else if (comp === "datatable") {
        let data = { headers: [], rows: [] };
        try { data = JSON.parse(body || "{}"); } catch (_) { data = { headers: [], rows: [] }; }
        const wrap = el("div", "table-wrap");
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const trh = document.createElement("tr");
        (data.headers || []).forEach((h) => { const th = document.createElement("th"); th.textContent = String(h); trh.appendChild(th); });
        thead.appendChild(trh); table.appendChild(thead);
        const tbody = document.createElement("tbody");
        (data.rows || []).forEach((row) => {
          const tr = document.createElement("tr");
          (Array.isArray(row) ? row : []).forEach((c) => { const td = document.createElement("td"); td.textContent = String(c); tr.appendChild(td); });
          tbody.appendChild(tr);
        });
        table.appendChild(tbody); wrap.appendChild(table); node.appendChild(wrap);
      } else if (comp === "accordion") {
        let data = [];
        try { data = JSON.parse(body || "[]"); } catch (_) { data = []; }
        (Array.isArray(data) ? data : []).forEach((d) => {
          const det = document.createElement("details");
          det.className = "genui-accordion";
          const sum = document.createElement("summary");
          sum.textContent = String(d.title || "");
          det.appendChild(sum);
          const bodyEl = el("div", "md");
          bodyEl.innerHTML = markdownToHtml(String(d.content || ""));
          hydrateRich(bodyEl);
          det.appendChild(bodyEl);
          node.appendChild(det);
        });
      } else if (comp === "timeline") {
        let data = [];
        try { data = JSON.parse(body || "[]"); } catch (_) { data = []; }
        const wrap = el("div", "timeline");
        (Array.isArray(data) ? data : []).forEach((d) => {
          const item = el("div", "timeline-item");
          item.appendChild(el("div", "timeline-date", String(d.date || "")));
          item.appendChild(el("div", "timeline-title", String(d.title || "")));
          item.appendChild(el("div", "timeline-body", String(d.body || "")));
          wrap.appendChild(item);
        });
        node.appendChild(wrap);
      } else if (comp === "checklist") {
        let data = [];
        try { data = JSON.parse(body || "[]"); } catch (_) { data = []; }
        (Array.isArray(data) ? data : []).forEach((d) => {
          const label = document.createElement("label");
          label.className = "checklist-item";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.checked = !!d.done;
          label.appendChild(cb);
          label.appendChild(document.createTextNode(" " + String(d.text || "")));
          node.appendChild(label);
        });
      } else if (comp === "profilecard") {
        let data = {};
        try { data = JSON.parse(body || "{}"); } catch (_) { data = {}; }
        const card = el("div", "profile-card");
        if (data.name) card.appendChild(el("div", "profile-name", String(data.name)));
        if (data.role) card.appendChild(el("div", "profile-role", String(data.role)));
        if (data.meta) card.appendChild(el("div", "profile-meta", String(data.meta)));
        node.appendChild(card);
      } else if (comp === "tabs") {
        let data = [];
        try { data = JSON.parse(body || "[]"); } catch (_) { data = []; }
        const tabs = el("div", "genui-tabs");
        const bar = el("div", "tab-bar");
        const panels = el("div", "tab-panels");
        (Array.isArray(data) ? data : []).forEach((d, i) => {
          const btn = el("button", "tab-btn", String(d.title || ("Tab " + (i + 1))));
          const panel = el("div", "tab-panel md");
          panel.innerHTML = markdownToHtml(String(d.content || ""));
          hydrateRich(panel);
          if (i !== 0) panel.hidden = true;
          btn.onclick = () => {
            Array.from(panels.children).forEach((p) => (p.hidden = true));
            Array.from(bar.children).forEach((b) => b.classList.remove("active"));
            panel.hidden = false;
            btn.classList.add("active");
          };
          if (i === 0) btn.classList.add("active");
          bar.appendChild(btn);
          panels.appendChild(panel);
        });
        tabs.appendChild(bar); tabs.appendChild(panels); node.appendChild(tabs);
      } else {
        const pre = el("pre", "rich-fallback", String(body || ""));
        node.appendChild(pre);
      }
    } catch (e) {
      const pre = el("pre", "rich-fallback", String(body || ""));
      node.appendChild(pre);
    }
    container.appendChild(node);
  }

  function renderRichText(container, text) {
    const raw = String(text || "");
    const re = /<(artifact|document)\b([^>]*)>([\s\S]*?)<\/\1>|<(think|thinking)>([\s\S]*?)<\/\4>|<ui\s+component="([^"]+)"[^>]*>([\s\S]*?)<\/ui>/gi;
    let last = 0;
    let match;
    const addMarkdown = (segment) => {
      const trimmed = String(segment || "").trim();
      if (!trimmed) return;
      const div = el("div", "md");
      div.innerHTML = markdownToHtml(trimmed);
      hydrateRich(div);
      container.appendChild(div);
    };
    while ((match = re.exec(raw))) {
      addMarkdown(raw.slice(last, match.index));
      if (match[6]) {
        renderGenUi(container, match[6], {}, match[7]);
      } else if (match[1]) {
        const attrs = extractAttrs(match[2]);
        if (match[1].toLowerCase() === "artifact") {
          container.appendChild(artifactNode(attrs.type || "html", attrs.title || "", match[3]));
        } else {
          container.appendChild(documentNode(attrs.title || "", match[3]));
        }
      } else {
        const details = document.createElement("details");
        details.className = "think";
        const summary = document.createElement("summary");
        summary.textContent = "Thinking";
        const body = el("div", "md think-body");
        body.innerHTML = markdownToHtml(String(match[5] || "").trim());
        details.appendChild(summary);
        details.appendChild(body);
        container.appendChild(details);
        hydrateRich(body);
      }
      last = re.lastIndex;
    }
    addMarkdown(raw.slice(last));
    if (!container.childNodes.length) {
      const div = el("div", "md");
      div.innerHTML = markdownToHtml(raw);
      hydrateRich(div);
      container.appendChild(div);
    }
  }

  function parseReplyFollowups(text) {
    const raw = String(text || "");
    const re = /<!--\s*FOLLOWUPS:START\s*-->([\s\S]*?)<!--\s*FOLLOWUPS:END\s*-->/i;
    const match = raw.match(re);
    if (!match) return { body: raw, followups: [] };
    const followups = match[1]
      .split(/\r?\n/)
      .map((line) => line.replace(/^\s*(?:[-*+]|\d+[.)])\s*/, "").trim())
      .filter(Boolean)
      .slice(0, 4);
    const body = (raw.slice(0, match.index) + raw.slice(match.index + match[0].length))
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    return { body, followups };
  }

  function appendReplyBubble(bubble, text, mode) {
    const parsed = parseReplyOptions(text);
    const withFollowups = parseReplyFollowups(parsed.body);
    bubble.classList.add("rich");
    renderRichText(bubble, withFollowups.body);
    if (parsed.options.length) {
      bubble.appendChild(quizNode(parsed.options, (choice) => {
        if (mode === "plan") sendPlanText(choice);
        else enqueue("chat", choice);
      }));
      return;
    }
    if (!withFollowups.followups.length) return;
    const wrap = el("div", "followups");
    wrap.appendChild(el("span", "small muted", "Ask next"));
    withFollowups.followups.forEach((suggestion) => {
      const btn = el("button", "followup-chip", suggestion);
      btn.type = "button";
      btn.onclick = () => {
        if (mode === "plan") sendPlanText(suggestion);
        else enqueue("chat", suggestion);
      };
      wrap.appendChild(btn);
    });
    bubble.appendChild(wrap);
  }

  // ---------------------------------------------------------------- threads

  function saveThreads() {
    state.threads = state.threads.filter((t) => t && t.id).slice(0, 20);
    try { localStorage.setItem(STORE.threads, JSON.stringify(state.threads)); } catch (_) {}
  }

  function renderThreadOptions() {
    const sel = els.chatThreadSelect;
    if (!sel) return;
    sel.textContent = "";
    state.threads.forEach((t) => {
      if (!t || !t.id) return;
      const opt = document.createElement("option");
      opt.value = t.id;
      opt.textContent = (t.title || "Chat") + " · " + fmtTime(t.updated_at);
      sel.appendChild(opt);
    });
    sel.value = state.threadId;
  }

  async function deleteChat(threadId) {
    const id = String(threadId || state.threadId || "");
    if (!id) return;
    const entry = state.threads.find((t) => t && t.id === id);
    const label = (entry && entry.title) || id;
    if (!window.confirm('Delete chat "' + short(label, 70) + '"?\n\nThis removes its messages from this device and deletes the saved chat history. This cannot be undone.')) return;
    const btn = els.deleteChat;
    const btnLabel = btn ? btn.querySelector(".btn-label") : null;
    if (btn) btn.disabled = true;
    if (btnLabel) btnLabel.textContent = "Deleting...";
    let remoteNote = "";
    const secret = getSecret();
    if (secret) {
      try {
        const res = await fetchWithTimeout(RELAY_URL + "/thread/" + encodeURIComponent(id), {
          method: "DELETE",
          headers: { "Authorization": "Bearer " + secret },
        }, 30000);
        if (!res.ok && res.status !== 404) {
          let detail = "";
          try {
            const data = await res.json();
            detail = typeof data.detail === "string" ? data.detail : "";
          } catch (_) {}
          remoteNote = detail || ("HTTP " + res.status);
        }
      } catch (err) {
        remoteNote = String(err && err.message ? err.message : err);
      }
    }
    const tomb = threadTombstone(id);
    if (!state.removed.includes(tomb)) state.removed.push(tomb);
    state.queue = state.queue.filter((it) => !(it.mode === "chat" && it.thread_id === id));
    if (state.status) {
      if (Array.isArray(state.status.replies)) {
        state.status.replies = state.status.replies.filter((r) => !(r.thread_id === id && (r.kind || "chat") !== "plan"));
      }
      if (Array.isArray(state.status.chat_progress)) {
        state.status.chat_progress = state.status.chat_progress.filter((p) => p.thread_id !== id);
      }
    }
    state.threads = state.threads.filter((t) => !(t && t.id === id));
    if (state.threadId === id) {
      const next = state.threads.find((t) => t && t.id);
      if (next) {
        state.threadId = next.id;
      } else {
        state.threadId = newThreadId();
        state.threads.unshift({ id: state.threadId, title: "New chat", updated_at: new Date().toISOString() });
      }
      localStorage.setItem(STORE.thread, state.threadId);
      state.latestReply = "";
    }
    saveRemoved();
    saveQueue();
    saveThreads();
    renderThreadOptions();
    renderAll();
    if (btn) btn.disabled = false;
    if (btnLabel) btnLabel.textContent = "Delete";
    if (remoteNote) {
      toast("Chat deleted on this device. Relay cleanup failed: " + remoteNote);
      log("Chat delete relay cleanup failed for " + id + ": " + remoteNote);
    } else {
      toast("Chat deleted.");
      log("Chat deleted: " + id);
    }
    if (state.relayReady) refreshStatus();
  }

  function touchThread(threadId, message) {
    const id = String(threadId || "");
    if (!id) return;
    const title = short(String(message || "").replace(/^\/(?:think|deep|search|research)\s+/i, ""), 52) || "New chat";
    let entry = state.threads.find((t) => t && t.id === id);
    if (!entry) {
      entry = { id, title, updated_at: new Date().toISOString() };
      state.threads.unshift(entry);
    } else {
      if (!entry.title || entry.title === "New chat") entry.title = title;
      entry.updated_at = new Date().toISOString();
      state.threads = [entry].concat(state.threads.filter((t) => t && t.id !== id));
    }
    saveThreads();
    renderThreadOptions();
  }

  // ---------------------------------------------------------------- queue

  function enqueue(mode, message, extra) {
    const text = String(message || "").trim();
    if (!text) return;
    if (!getSecret()) {
      log("No relay secret saved. Open the secret box and save it first.");
      toast("Save the relay secret first.");
    }
    const opts = extra || {};
    const thread = opts.thread_id || state.threadId;
    const planId = opts.plan_id || (mode === "plan" ? thread : "");
    if (mode === "chat") touchThread(thread, text);
    const item = {
      id: newClientMsgId(),
      mode,
      thread_id: thread,
      plan_id: planId,
      plan_kind: mode === "plan" ? (opts.plan_kind || state.planKind || "development") : "",
      upload_key: opts.upload_key || (mode === "project" ? state.uploadKey : ""),
      has_image: !!opts.has_image,
      has_file: !!opts.has_file,
      file_name: opts.file_name || "",
      target_repo: mode === "project" ? (opts.target_repo || (els.targetRepo ? els.targetRepo.value : "")) : "",
      repo_name: mode === "project" ? (opts.repo_name || (els.targetRepo && els.targetRepo.value === "new" && els.newRepoName ? els.newRepoName.value.trim() : "")) : "",
      extra_repos: mode === "project" ? (opts.extra_repos || "") : "",
      message: text,
      state: "queued",
      created_at: new Date().toISOString(),
      dispatched_at: "",
      task_id: "",
      reply: "",
      model_id: "",
      error: "",
    };
    state.queue.push(item);
    saveQueue();
    renderAll();
    schedulePoll();
    if (state.relayReady) flushQueue();
    else {
      log("Queued while relay is waking: " + short(text, 40));
      wakeRelay();
    }
  }

  async function flushQueue() {
    if (state.sending || !state.relayReady) return;
    const secret = getSecret();
    if (!secret) return;
    state.sending = true;
    try {
      let next;
      while ((next = state.queue.find((it) => it.state === "queued"))) {
        next.error = "";
        const res = await fetchWithTimeout(RELAY_URL + "/command", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
          body: JSON.stringify(Object.assign(
            {
              mode: next.mode,
              thread_id: next.thread_id,
              message: next.message,
              client_msg_id: next.id,
            },
            next.plan_id ? { plan_id: next.plan_id } : {},
            next.plan_kind ? { plan_kind: next.plan_kind } : {},
            next.upload_key ? { upload_key: next.upload_key } : {},
            next.target_repo ? { target_repo: next.target_repo } : {},
            next.repo_name ? { new_repo: next.repo_name } : {},
            next.extra_repos ? { extra_repos: next.extra_repos } : {}
          )),
        }, 20000);
        let bodyText = "";
        try { bodyText = await res.text(); } catch (_) {}
        let data = {};
        try { data = bodyText ? JSON.parse(bodyText) : {}; } catch (_) {}
        if (res.status === 401) {
          next.error = "HTTP 401: " + (data.detail || bodyText || "Wrong relay secret");
          log("Relay rejected the secret (401): " + (data.detail || bodyText || ""));
          setRelayStatus("offline", "Auth needed");
          break;
        }
        if (!res.ok) {
          next.error = "HTTP " + res.status + ": " + (data.detail || bodyText || res.statusText || "request failed");
          log("Send failed: HTTP " + res.status + " " + (data.detail || bodyText || ""));
          break;
        }
        next.state = "dispatched";
        next.dispatched_at = data.at || new Date().toISOString();
        next.task_id = data.task_id || "";
        log((data.duplicate ? "Duplicate (already sent): " : "Dispatched: ") + short(next.message, 44));
        saveQueue();
        renderAll();
        refreshStatus();
      }
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      log("Relay request failed: " + msg);
      const queued = state.queue.find((it) => it.state === "queued");
      if (queued) queued.error = "Network error: " + msg;
      state.statusErrors = ["Network error: " + msg];
      renderAll();
    } finally {
      state.sending = false;
      saveQueue();
      renderAll();
      schedulePoll();
    }
  }

  // ---------------------------------------------------------------- relay

  async function fetchWithTimeout(url, options, ms) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), ms || 12000);
    try {
      return await fetch(url, Object.assign({ cache: "no-store" }, options, { signal: ctrl.signal }));
    } finally {
      clearTimeout(timer);
    }
  }

  function toWellFormedString(value) {
    const s = String(value == null ? "" : value);
    if (typeof s.toWellFormed === "function") return s.toWellFormed();
    return s.replace(/[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g, "\ufffd");
  }

  async function wakeRelay() {
    if (state.relayReady) return;
    setRelayStatus("waking", "Cold starting...");
    let attempt = 0;
    while (!state.relayReady) {
      try {
        const res = await fetchWithTimeout(RELAY_URL + "/health", {}, 10000);
        if (res.ok) {
          state.relayReady = true;
          setRelayStatus("online", "Online");
          log("Relay is online.");
          refreshStatus();
          flushQueue();
          return;
        }
      } catch (_) {}
      attempt += 1;
      setRelayStatus("waking", attempt < 3 ? "Waking relay..." : "Cold starting...");
      await new Promise((r) => setTimeout(r, 1500));
    }
  }

  function findRunForDispatch(dispatchAt, runs) {
    if (!dispatchAt) return null;
    const t = new Date(dispatchAt).getTime();
    if (Number.isNaN(t)) return null;
    const recent = (runs || []).filter((r) => {
      const created = new Date(r.created_at || 0).getTime();
      return created >= t - 120000;
    });
    recent.sort((a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0));
    return recent[0] || null;
  }

  function reconcileQueue(status) {
    if (!status) return;
    state.queue = state.queue.filter((it) =>
      !state.removed.includes(it.id)
      && !(it.task_id && state.removed.includes(it.task_id))
      && !(it.mode === "chat" && isThreadRemoved(it.thread_id))
    );
    const replies = Array.isArray(status.replies) ? status.replies : [];
    const checkpoints = Array.isArray(status.checkpoints) ? status.checkpoints : [];
    const runs = Array.isArray(status.runs) ? status.runs : [];
    let changed = false;
    const activityMap = (status && status.activity) || {};
    // Show the user's projects saved on the server, even on a new browser or device.
    for (const cp of checkpoints.slice().reverse()) {
      if (!cp || !cp.task_id) continue;
      if (state.removed.includes(cp.task_id)) continue;
      if (state.queue.some((it) => it.task_id === cp.task_id)) continue;
      const cancelled = cp.status === "blocked" && String((cp.last_failure || {}).type || "") === "cancelled";
      const mapped = cp.status === "done" || cancelled ? "done" : cp.status === "blocked" ? "needs-approval" : "running";
      state.queue.push({
        id: "remote-" + cp.task_id,
        mode: "project",
        thread_id: "",
        plan_id: cp.plan_id || "",
        upload_key: "",
        target_repo: cp.target_repo || "",
        repo_name: "",
        message: short(cp.command || cp.summary || cp.task_id, 400),
        state: mapped,
        created_at: cp.created_at || cp.updated_at || new Date().toISOString(),
        dispatched_at: cp.created_at || cp.updated_at || "",
        task_id: cp.task_id,
        phase: cp.phase || "",
        current_step: cp.current_step || "",
        checkpoint_summary: cp.summary || "",
        completed_steps: cp.completed_steps || 0,
        remaining_steps: cp.remaining_steps || 0,
        error: cancelled ? "Cancelled by you" : (cp.last_failure && cp.last_failure.message && mapped === "needs-approval" ? ofMessage(cp.last_failure) : ""),
        remote: true,
      });
      changed = true;
    }
    for (const item of state.queue) {
      if (item.task_id) {
        const acts = Array.isArray(activityMap[item.task_id]) ? activityMap[item.task_id] : [];
        if (acts.length !== ((item.activity && item.activity.length) || 0) || JSON.stringify(acts) !== JSON.stringify(item.activity || [])) {
          item.activity = acts.slice(-30);
          changed = true;
        }
      }
      if (item.state === "queued") continue;
      const anyCp = item.task_id ? checkpoints.find((c) => c.task_id === item.task_id) : null;
      const anyCancelled = anyCp && anyCp.status === "blocked" && String((anyCp.last_failure || {}).type || "") === "cancelled";
      if (anyCancelled && item.state !== "done") {
        item.state = "done";
        item.error = "Cancelled by you";
        changed = true;
        continue;
      }
      if (item.mode === "chat" || item.mode === "plan") {
        const reply = replies.find((r) => r.client_msg_id === item.id);
        if (reply) {
          if (item.state !== "done" || item.reply !== reply.message) changed = true;
          item.state = "done";
          item.reply = reply.message;
          item.model_id = reply.model_id || "";
          item.reply_at = reply.at || item.reply_at || new Date().toISOString();
          continue;
        }
        if (item.state === "done") continue;
        const run = findRunForDispatch(item.dispatched_at, runs);
        const runText = run ? [run.status || "", run.conclusion || ""].filter(Boolean).join(" / ") : "";
        if (runText !== (item.workflow_status || "")) { item.workflow_status = runText; changed = true; }
        if (run && ["in_progress", "queued", "waiting", "requested", "pending"].includes(run.status)) {
          if (item.state !== "running") { item.state = "running"; changed = true; }
        } else if (run && run.status === "completed") {
          const age = (Date.now() - new Date(item.dispatched_at).getTime()) / 1000;
          if (age > 20 && item.state !== "needs-approval") {
            item.state = "needs-approval";
            item.error = run.conclusion === "success" ? "No reply (schedule gate or provider issue)" : "Run ended: " + (run.conclusion || "unknown");
            changed = true;
          }
        }
      } else {
        const cp = checkpoints.find((c) => c.task_id && item.task_id && c.task_id === item.task_id);
        if (cp) {
          const cancelled = cp.status === "blocked" && String((cp.last_failure || {}).type || "") === "cancelled";
          const mapped = cp.status === "done" || cancelled ? "done" : cp.status === "blocked" ? "needs-approval" : "running";
          if (item.state !== mapped) { item.state = mapped; changed = true; }
          item.phase = cp.phase || "";
          item.current_step = cp.current_step || "";
          item.checkpoint_summary = cp.summary || "";
          if (cancelled) item.error = "Cancelled by you";
          else if (cp.last_failure && cp.last_failure.message && mapped === "needs-approval") item.error = ofMessage(cp.last_failure);
          continue;
        }
        if (item.state === "done" || item.state === "needs-approval") continue;
        const run = findRunForDispatch(item.dispatched_at, runs);
        const runText = run ? [run.status || "", run.conclusion || ""].filter(Boolean).join(" / ") : "";
        if (runText !== (item.workflow_status || "")) { item.workflow_status = runText; changed = true; }
        if (run && ["in_progress", "queued", "waiting", "requested", "pending"].includes(run.status)) {
          if (item.state !== "running") { item.state = "running"; changed = true; }
        } else if (run && run.status === "completed") {
          const age = (Date.now() - new Date(item.dispatched_at).getTime()) / 1000;
          if (age > 45 && item.state !== "needs-approval") {
            item.state = "needs-approval";
            item.error = run.conclusion === "success" ? "Gated: no checkpoint yet (schedule gate or approval needed)" : "Run ended: " + (run.conclusion || "unknown");
            changed = true;
          }
        }
      }
    }
    // Runs can also match by latest active checkpoint when the dispatch had no task_id.
    if (changed) saveQueue();
  }

  function ofMessage(lf) {
    const msg = String((lf && lf.message) || "").trim();
    const type = String((lf && lf.type) || "").trim();
    return short((type ? type + ": " : "") + msg, 140);
  }

  async function refreshStatus() {
    const secret = getSecret();
    if (!secret || !state.relayReady) return;
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/status", {
        headers: { "Authorization": "Bearer " + secret },
      }, 10000);
      let bodyText = "";
      try { bodyText = await res.text(); } catch (_) {}
      let data = {};
      try { data = bodyText ? JSON.parse(bodyText) : {}; } catch (_) {}
      if (res.status === 401) {
        state.statusErrors = ["HTTP 401: " + (data.detail || bodyText || "Wrong relay secret")];
        setRelayStatus("offline", "Auth needed");
        renderAll();
        return;
      }
      if (!res.ok) {
        state.statusErrors = ["HTTP " + res.status + ": " + (data.detail || bodyText || res.statusText || "request failed")];
        renderAll();
        return;
      }
      state.status = data;
      state.statusErrors = Array.isArray(data.errors) ? data.errors : [];
      reconcileQueue(data);
      renderAll();
      announceStatus(data);
      const latestReply = (Array.isArray(data.replies) && data.replies[0]) ? (data.replies[0].client_msg_id || data.replies[0].at || "") : "";
      if (latestReply && latestReply !== state.latestReply) {
        state.latestReply = latestReply;
        if (Array.isArray(state.memory) && els.viewChat.classList.contains("active")) loadMemory();
      }
    } catch (err) {
      state.statusErrors = ["Network error: " + String(err && err.message ? err.message : err)];
      renderAll();
    } finally {
      schedulePoll();
    }
  }

  // ---------------------------------------------------------------- render

  function renderActiveRun() {
    const box = els.activeRun;
    box.textContent = "";
    const run = state.status && state.status.latest_run;
    if (!run) {
      box.appendChild(state.status
        ? emptyState("i-rocket", "No workflow runs yet", "Queue a project task and its run will appear here.", true)
        : emptyState("i-rocket", "Loading status", "Workflow run details will appear here.", true));
      return;
    }
    const st = run.status === "completed" ? (run.conclusion || "completed") : (run.status || "unknown");
    const tone = st === "success" ? "done" : (st === "failure" || st === "cancelled" || st === "timed_out" || st === "startup_failure") ? "needs-approval" : "running";
    const card = el("div", "run-card state-" + tone);
    const top = el("div", "run-top");
    top.appendChild(iconTile("i-rocket", "grad"));
    const main = el("div", "run-main");
    const nameRow = el("div", "run-name-row");
    nameRow.appendChild(el("strong", "run-name", run.name || "Workflow"));
    nameRow.appendChild(el("span", "badge " + tone, st));
    main.appendChild(nameRow);
    if (run.display_title) main.appendChild(el("p", "run-sub", short(run.display_title, 110)));
    top.appendChild(main);
    card.appendChild(top);
    const meta = el("div", "run-meta");
    [["i-activity", run.event], ["i-code", run.branch], ["i-clock", fmtTime(run.updated_at || run.created_at)]].forEach(([icon, value]) => {
      if (!value) return;
      const chip = el("span", "meta-chip");
      chip.appendChild(iconEl(icon));
      chip.appendChild(document.createTextNode(String(value)));
      meta.appendChild(chip);
    });
    if (meta.childNodes.length) card.appendChild(meta);
    const viewBtn = el("button", "secondary small run-view-btn", "View run details");
    viewBtn.type = "button";
    viewBtn.appendChild(iconEl("i-arrow-right"));
    viewBtn.onclick = () => openLocalViewer({
      title: run.name || "Workflow run",
      subtitle: [st, run.event, run.branch, fmtTime(run.updated_at || run.created_at)].filter(Boolean).join(" \u00b7 "),
      text: [
        "Workflow: " + (run.name || "Workflow"),
        "Status: " + st,
        "Title: " + (run.display_title || "-"),
        "Event: " + (run.event || "-"),
        "Branch: " + (run.branch || "-"),
        "Created: " + (run.created_at || "-"),
        "Updated: " + (run.updated_at || "-"),
      ].join("\n"),
    });
    card.appendChild(viewBtn);
    box.appendChild(card);
  }

  function feedNode(acts) {
    const feed = el("div", "mini-feed");
    for (const a of acts || []) {
      const row = el("div", "feed-row");
      row.appendChild(el("span", "feed-time", fmtTime(a.at) || ""));
      const line = el("span", "feed-text");
      line.appendChild(el("strong", "", a.event || "update"));
      if (a.detail) line.appendChild(document.createTextNode(" \u2014 " + a.detail));
      row.appendChild(line);
      feed.appendChild(row);
    }
    return feed;
  }

  function renderCheckpoint() {
    const box = els.checkpointStep;
    box.textContent = "";
    const cp = (state.status && (state.status.active_checkpoint || state.status.latest_checkpoint)) || null;
    if (!cp) {
      box.appendChild(emptyState("i-activity", "No active checkpoint", "Step-by-step progress appears when a task starts.", true));
      return;
    }
    const card = el("div", "cp-card");
    const top = el("div", "cp-top");
    top.appendChild(el("code", "mono cp-task", cp.task_id));
    top.appendChild(badge(cp.status === "blocked" ? "needs-approval" : cp.status === "done" ? "done" : "running"));
    card.appendChild(top);

    const done = Number(cp.completed_steps || 0);
    const left = Number(cp.remaining_steps || 0);
    const total = Math.max(1, Number(cp.step_total || (done + left) || done || 1));
    const pct = cp.status === "done" ? 100 : Math.min(100, Math.round((100 * done) / total));
    const prog = el("div", "cp-progress");
    const pHint = el("div", "cp-progress-head");
    pHint.appendChild(el("span", "", done + " of " + total + " steps"));
    pHint.appendChild(el("span", "cp-pct", pct + "%"));
    prog.appendChild(pHint);
    const meter = el("div", "meter progress-thin");
    const fill = el("div", "meter-fill");
    fill.style.width = pct + "%";
    meter.appendChild(fill);
    prog.appendChild(meter);
    card.appendChild(prog);

    const kv = el("div", "kv cp-kv");
    const pairs = [
      ["Phase", cp.phase || "-"],
      ["Step", cp.current_step || (cp.remaining_steps ? cp.remaining_steps + " remaining" : "all steps completed")],
      ["Progress", String(done) + " done \u00b7 " + String(left) + " left"],
      ["Updated", fmtTime(cp.updated_at) || "-"],
    ];
    if (cp.last_failure && cp.last_failure.message) pairs.push(["Note", ofMessage(cp.last_failure)]);
    for (const [k, v] of pairs) {
      kv.appendChild(el("div", "", k));
      kv.appendChild(el("div", "", String(v)));
    }
    card.appendChild(kv);

    if (Array.isArray(cp.subagents) && cp.subagents.length) {
      card.appendChild(el("div", "cp-label", "Subagents"));
      const chips = el("div", "agent-chips");
      cp.subagents.forEach((s) => {
        const status = String(s.status || "pending").toLowerCase();
        const chip = el("span", "agent-chip" + (status === "done" || status === "completed" ? " done" : status === "running" ? " running" : ""));
        chip.title = (s.name || "agent") + ": " + String(s.done || 0) + "/" + String(s.total || 0) + " (" + status + ")";
        chip.appendChild(el("span", "agent-dot"));
        chip.appendChild(el("span", "agent-name", s.name || "agent"));
        chip.appendChild(el("span", "agent-count", String(s.done || 0) + "/" + String(s.total || 0)));
        chips.appendChild(chip);
      });
      card.appendChild(chips);
    }

    const doneList = Array.isArray(cp.completed_steps_list) ? cp.completed_steps_list : [];
    if (doneList.length) {
      card.appendChild(el("div", "cp-label", "Done steps"));
      const list = el("ol", "step-list");
      doneList.forEach((step) => list.appendChild(el("li", "", String(step))));
      card.appendChild(list);
    }

    const cpActs = Array.isArray((state.status.activity || {})[cp.task_id]) ? state.status.activity[cp.task_id] : [];
    if (cpActs.length) {
      card.appendChild(el("div", "cp-label", "Recent activity"));
      card.appendChild(feedNode(cpActs.slice(-8)));
    }

    const actions = el("div", "item-actions cp-actions");
    const monLink = document.createElement("a");
    monLink.href = "./monitor.html?task=" + encodeURIComponent(cp.task_id);
    monLink.target = "_blank";
    monLink.rel = "noopener";
    monLink.className = "secondary small link-btn";
    monLink.appendChild(iconEl("i-monitor"));
    monLink.appendChild(document.createTextNode("Open project monitor"));
    actions.appendChild(monLink);
    card.appendChild(actions);
    if (cp.command) card.appendChild(el("div", "small muted cp-command", short(cp.command, 160)));
    box.appendChild(card);
  }

  function renderBriefs() {
    const box = els.briefs;
    box.textContent = "";
    const briefs = (state.status && state.status.briefs) || [];
    if (!briefs.length) {
      box.appendChild(emptyState("i-sparkles", "No briefs yet", "Milestone summaries and live links land here.", true));
      return;
    }
    for (const b of briefs.slice(0, 10)) {
      const item = el("div", "item brief-item");
      const head = el("div", "head");
      const title = el("span", "brief-title");
      title.appendChild(iconEl("i-sparkles"));
      title.appendChild(el("strong", "", short(b.title || "Update", 70)));
      head.appendChild(title);
      head.appendChild(el("span", "small muted", fmtTime(b.at)));
      item.appendChild(head);
      if (b.body) item.appendChild(el("div", "body small muted brief-body", short(b.body, 240)));
      const liveUrl = typeof b.live_url === "string" && /^https:\/\//.test(b.live_url) ? b.live_url : "";
      const foot = el("div", "brief-foot");
      if (liveUrl) {
        const link = document.createElement("a");
        link.href = liveUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.className = "small live-link";
        link.title = "Open website: " + liveUrl;
        link.appendChild(iconEl("i-external"));
        link.appendChild(document.createTextNode(short(liveUrl.replace(/^https?:\/\//, ""), 36)));
        foot.appendChild(link);
      }
      const view = el("button", "secondary small", "View");
      view.type = "button";
      view.onclick = () => openLocalViewer({
        title: b.title || "Update",
        subtitle: [b.kind || "", fmtTime(b.at)].filter(Boolean).join(" \u00b7 "),
        text: String(b.body || ""),
      });
      foot.appendChild(view);
      item.appendChild(foot);
      box.appendChild(item);
    }
  }

  function queueItemNode(item) {
    const stateName = item.state || "queued";
    const node = el("div", "item queue-item state-" + stateName);
    const head = el("div", "head");
    const left = el("span", "small queue-meta");
    left.appendChild(badge(item.mode));
    const text = el("span", "muted", " " + fmtTime(item.created_at));
    left.appendChild(text);
    head.appendChild(left);
    head.appendChild(badge(stateName));
    node.appendChild(head);
    node.appendChild(el("div", "body queue-message", short(item.message, 220)));
    const meta = [];
    if (item.task_id) meta.push("task " + item.task_id);
    if (item.phase) meta.push("phase " + item.phase);
    if (item.checkpoint_summary) meta.push(short(item.checkpoint_summary, 140));
    if (item.error) meta.push(item.error);
    if (meta.length) node.appendChild(el("div", "small muted queue-note", short(meta.join(" \u00b7 "), 260)));
    const detail = [];
    if (item.workflow_status) detail.push("GitHub runner: " + item.workflow_status);
    if (item.current_step) detail.push("Now: " + short(item.current_step, 140));
    if (item.phase && (item.completed_steps || item.remaining_steps)) {
      detail.push("Steps: " + String(item.completed_steps || 0) + " done, " + String(item.remaining_steps || 0) + " left");
    }
    if (detail.length) {
      const d = el("div", "small queue-detail", detail.join("\n"));
      d.style.whiteSpace = "pre-line";
      node.appendChild(d);
    }
    if (item.phase && (item.completed_steps || item.remaining_steps)) {
      const doneN = Number(item.completed_steps || 0);
      const leftN = Number(item.remaining_steps || 0);
      const totalN = Math.max(1, doneN + leftN);
      const meter = el("div", "meter progress-thin");
      const fill = el("div", "meter-fill");
      fill.style.width = Math.min(100, Math.round((100 * doneN) / totalN)) + "%";
      meter.appendChild(fill);
      node.appendChild(meter);
    }
    const acts = Array.isArray(item.activity) ? item.activity : [];
    if (acts.length) {
      node.appendChild(feedNode(item.state === "done" ? acts.slice(-6) : acts.slice(-14)));
    }
    const actions = el("div", "item-actions");
    if (item.state === "needs-approval" && item.mode === "project" && item.task_id) {
      const btn = el("button", "primary-btn small approve-btn", "Approve task");
      btn.type = "button";
      btn.onclick = () => approveTask(item);
      actions.appendChild(btn);
    }
    if (item.task_id) {
      const mon = el("button", "secondary small", "Monitor");
      mon.type = "button";
      mon.appendChild(iconEl("i-monitor"));
      mon.onclick = () => window.open("./monitor.html?task=" + encodeURIComponent(item.task_id), "_blank", "noopener");
      actions.appendChild(mon);
    }
    const del = el("button", "secondary small danger-btn", item.state === "done" ? "Remove" : (item.task_id ? "Delete task" : "Remove from queue"));
    del.type = "button";
    del.onclick = () => cancelTask(item);
    actions.appendChild(del);
    node.appendChild(actions);
    return node;
  }

  async function cancelTask(item) {
    if (!item) return;
    if (item.state === "done") {
      if (item.id && !state.removed.includes(item.id)) state.removed.push(item.id);
      if (item.task_id && !state.removed.includes(item.task_id)) state.removed.push(item.task_id);
      state.queue = state.queue.filter((q) => q !== item);
      saveRemoved();
      saveQueue();
      renderAll();
      toast("Removed from list.");
      return;
    }
    if (!item.task_id) {
      item.state = "done";
      item.error = "Removed from queue";
      saveQueue();
      renderAll();
      return;
    }
    const ok = window.confirm("Stop and delete task " + item.task_id + "? It will not continue after this.");
    if (!ok) return;
    const secret = getSecret();
    if (!secret) {
      toast("Save the relay secret first.");
      return;
    }
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/task/" + encodeURIComponent(item.task_id) + "/cancel", {
        method: "POST",
        headers: { "Authorization": "Bearer " + secret },
      }, 30000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail;
        const msg = Array.isArray(detail) ? detail.map((d) => d.msg || d).join("; ") : (detail || res.statusText || "cancel failed");
        toast("Delete failed: " + msg);
        log("Delete failed: " + msg);
        return;
      }
      item.state = "done";
      item.error = "Cancelled by you";
      saveQueue();
      renderAll();
      toast("Task deleted. It will stop at the next step.");
      log("Cancelled task " + item.task_id);
      refreshStatus();
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Delete failed: " + msg);
      log("Delete failed: " + msg);
    }
  }

  async function approveTask(item) {
    if (!item || !item.task_id) return;
    const secret = getSecret();
    if (!secret) {
      toast("Save the relay secret first.");
      return;
    }
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/approve", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
        body: JSON.stringify({ task_id: item.task_id }),
      }, 30000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail;
        const msg = Array.isArray(detail) ? detail.map((d) => d.msg || d).join("; ") : (detail || res.statusText || "approve failed");
        if (res.status === 404 && /checkpoint/i.test(String(msg)) && item.mode === "project" && item.message) {
          const again = window.confirm(
            "This task has no checkpoint. It was deleted or never started.\n\nStart it again as a new task?"
          );
          if (again) {
            item.state = "done";
            item.error = "Replaced by a new task";
            saveQueue();
            renderAll();
            enqueue("project", item.message, {
              plan_id: item.plan_id || "",
              thread_id: item.thread_id || "",
              target_repo: item.target_repo || "",
              repo_name: item.repo_name || "",
              upload_key: item.upload_key || "",
            });
            toast("Starting it again as a new task.");
            log("Old task " + item.task_id + " had no checkpoint. Queued again.");
            return;
          }
        }
        toast("Approve failed: " + msg);
        log("Approve failed: " + msg);
        return;
      }
      item.state = "running";
      item.error = "";
      saveQueue();
      renderAll();
      toast("Task approved. Worker will continue.");
      log("Approved task " + item.task_id);
      refreshStatus();
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Approve failed: " + msg);
      log("Approve failed: " + msg);
    }
  }

  function renderQueue() {
    const box = els.queueList;
    box.textContent = "";
    const items = state.queue.slice().reverse();
    if (!items.length) {
      box.appendChild(emptyState("i-activity", "Queue is empty", "Send a task above and watch it move through the pipeline."));
    } else {
      for (const item of items) box.appendChild(queueItemNode(item));
    }
    if (state.statusErrors && state.statusErrors.length) {
      box.appendChild(el("div", "small muted", state.statusErrors.join(" · ")));
    }
    if (els.navProjectCount) {
      const activeCount = state.queue.filter((it) => it.mode === "project" && it.state !== "done").length;
      els.navProjectCount.textContent = String(activeCount);
      els.navProjectCount.hidden = activeCount === 0;
      els.navProjectCount.title = activeCount + " active project task" + (activeCount === 1 ? "" : "s");
    }
  }

  function chatItems() {
    return state.queue.filter((it) => it.mode === "chat" && it.thread_id === state.threadId);
  }

  function renderChat() {
    if (els.threadLabel) els.threadLabel.textContent = state.threadId;
    const logBox = els.chatLog;
    const replies = ((state.status && state.status.replies) || []).filter((r) => r.thread_id === state.threadId && !isThreadRemoved(r.thread_id));
    const items = chatItems();
    const progressList = ((state.status && state.status.chat_progress) || []).filter((p) => !isThreadRemoved(p.thread_id));
    const progressLabels = {};
    const nodes = [];
    for (const item of items) {
      nodes.push({
        at: item.created_at,
        role: "user",
        text: item.message,
        state: item.state,
        error: item.error || "",
        image: !!item.has_image,
        file: !!item.has_file,
        file_name: item.file_name || "",
        client_id: item.id,
      });
    }
    for (const r of replies) {
      nodes.push({
        at: r.at,
        role: "assistant",
        text: r.message,
        model: r.model_id || "",
        ok: r.ok !== false,
        client_msg_id: r.client_msg_id || "",
      });
    }
    const liveIds = new Set(replies.map((r) => r.client_msg_id).filter(Boolean));
    for (const item of items) {
      if (!item.reply || liveIds.has(item.id)) continue;
      nodes.push({
        at: item.reply_at || item.dispatched_at || item.created_at,
        role: "assistant",
        text: item.reply,
        model: item.model_id || "",
        ok: true,
        client_msg_id: item.id,
      });
    }
    nodes.sort((a, b) => new Date(a.at || 0) - new Date(b.at || 0));
    for (const n of nodes) {
      if (n.role !== "user") continue;
      const pending = n.state === "queued" || n.state === "dispatched" || n.state === "running";
      const matched = replies.some((r) => r.client_msg_id && r.client_msg_id === n.client_id);
      if (pending && !matched) {
        const prog = progressList.find((x) => x.client_msg_id === n.client_id);
        progressLabels[n.client_id] = prog && prog.text ? prog.text : (n.state === "queued" ? "Waiting in queue..." : "Working on your answer...");
      }
    }
    const sig = JSON.stringify([
      state.threadId,
      nodes.map((n) => [n.role, n.at || "", n.text || "", n.state || "", n.error || "", n.image ? 1 : 0, n.file ? (n.file_name || "1") : "", n.model || "", n.ok !== false ? 1 : 0, n.client_id || n.client_msg_id || ""]),
    ]);
    const changed = sig !== RICH.chatSig || !logBox.childNodes.length;
    if (changed) {
      const prevTop = logBox.scrollTop;
      const nearBottom = logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 140;
      const threadChanged = RICH.chatThread !== state.threadId;
      const tail = nodes.length ? nodes[nodes.length - 1] : null;
      const stick = nearBottom || threadChanged || (tail && tail.role === "user");
      RICH.chatSig = sig;
      RICH.chatThread = state.threadId;
      logBox.textContent = "";
      if (!nodes.length) {
        logBox.appendChild(emptyState("i-sparkles", "Start a conversation", "Ask a quick question. Chat does not chain jobs."));
      }
      for (const n of nodes) {
        const bubble = el("div", "bubble " + n.role);
        if (n.role === "assistant") appendReplyBubble(bubble, n.text, "chat");
        else {
          if (n.image) bubble.appendChild(el("div", "photo-chip", "Photo attached"));
          if (n.file) bubble.appendChild(el("div", "photo-chip", "📎 " + (n.file_name || "File attached")));
          bubble.appendChild(el("div", "", n.text));
          if (progressLabels[n.client_id]) {
            const line = el("div", "chat-progress");
            line.dataset.client = n.client_id;
            const dots = el("span", "typing");
            dots.appendChild(document.createElement("i"));
            dots.appendChild(document.createElement("i"));
            dots.appendChild(document.createElement("i"));
            line.appendChild(dots);
            line.appendChild(el("span", "prog-text", progressLabels[n.client_id]));
            bubble.appendChild(line);
          }
        }
        const meta = el("div", "meta");
        if (n.role === "user") {
          meta.appendChild(badge(n.state || "queued"));
          if (n.error) meta.appendChild(el("span", "", short(n.error, 80)));
        } else {
          if (!n.ok) meta.appendChild(el("span", "badge needs-approval", "unavailable"));
          if (n.model) meta.appendChild(el("span", "mono", short(n.model, 40)));
          if (n.text) {
            const copy = el("button", "reply-copy", "Copy");
            copy.type = "button";
            copy.onclick = () => copyText(n.text, copy);
            meta.appendChild(copy);
          }
        }
        meta.appendChild(el("span", "", fmtTime(n.at)));
        bubble.appendChild(meta);
        logBox.appendChild(bubble);
      }
      logBox.scrollTop = stick ? logBox.scrollHeight : prevTop;
      updateChatJump();
    } else {
      logBox.querySelectorAll(".chat-progress").forEach((line) => {
        const label = progressLabels[line.dataset.client || ""];
        if (!label) { line.remove(); return; }
        const span = line.querySelector(".prog-text");
        if (span) span.textContent = label;
      });
      updateChatJump();
    }

    const qbox = els.chatQueue;
    qbox.textContent = "";
    const chatQueue = items.slice().reverse();
    if (!chatQueue.length) {
      qbox.appendChild(emptyState("i-clock", "No chat messages queued", "Messages waiting for the relay will show up here.", true));
    } else {
      for (const item of chatQueue) qbox.appendChild(queueItemNode(item));
    }
  }

  function updateChatJump() {
    const btn = els.chatJumpBtn;
    const box = els.chatLog;
    if (!btn || !box) return;
    const gap = box.scrollHeight - box.scrollTop - box.clientHeight;
    btn.hidden = gap < 140;
  }

  // ---------------------------------------------------------------- plan chat + voice

  function planReplies() {
    const replies = (state.status && state.status.replies) || [];
    return replies.filter((r) => (r.plan_id || "") === state.planId);
  }

  function savedPlans() {
    const plans = state.status && state.status.plans;
    return Array.isArray(plans) ? plans : [];
  }

  function planQueueItems() {
    return state.queue.filter((it) => it.mode === "plan" && (it.plan_id || it.thread_id) === state.planId);
  }

  function planNodeList() {
    const nodes = [];
    for (const item of planQueueItems()) {
      nodes.push({
        at: item.created_at,
        role: "user",
        text: item.message,
        state: item.state,
        error: item.error || "",
      });
    }
    for (const r of planReplies()) {
      nodes.push({
        at: r.at,
        role: "assistant",
        text: r.message,
        model: r.model_id || "",
        ok: r.ok !== false,
        rev: r.plan_rev || 0,
      });
    }
    nodes.sort((a, b) => new Date(a.at || 0) - new Date(b.at || 0));
    return nodes;
  }

  function planKindOf(plan) {
    return plan && plan.kind === "general" ? "general" : "development";
  }

  function latestPlanOfKind(kind) {
    return savedPlans().find((p) => planKindOf(p) === kind) || null;
  }

  function savePlanIds() {
    try { localStorage.setItem(STORE.planIds, JSON.stringify(state.planIds)); } catch (_) {}
    localStorage.setItem(STORE.planId, state.planId);
    localStorage.setItem(STORE.planKind, state.planKind);
  }

  function renderPlanModeCards() {
    const dev = latestPlanOfKind("development");
    const gen = latestPlanOfKind("general");
    if (els.planModeDev) {
      els.planModeDev.classList.toggle("active", state.planKind === "development");
      els.planModeDev.setAttribute("aria-pressed", String(state.planKind === "development"));
    }
    if (els.planModeGeneral) {
      els.planModeGeneral.classList.toggle("active", state.planKind === "general");
      els.planModeGeneral.setAttribute("aria-pressed", String(state.planKind === "general"));
    }
    if (els.planModeDevLast) {
      els.planModeDevLast.textContent = dev ? ("Latest: " + short(dev.goal || dev.plan_id, 62)) : "No development plan yet.";
    }
    if (els.planModeGeneralLast) {
      els.planModeGeneralLast.textContent = gen ? ("Latest: " + short(gen.goal || gen.plan_id, 62)) : "No plan yet for travel, money, trade, real estate and more.";
    }
    if (els.planKindBadge) els.planKindBadge.textContent = state.planKind === "general" ? "Everything else" : "Development";
  }

  function switchPlanKind(kind) {
    const next = kind === "general" ? "general" : "development";
    if (state.planKind !== next) {
      state.planKind = next;
      let candidate = state.planIds[next];
      const hasQueued = state.queue.some((it) => it.mode === "plan" && it.plan_id === candidate && (it.state === "queued" || it.state === "dispatched" || it.state === "running"));
      const saved = latestPlanOfKind(next);
      if (candidate && !hasQueued && !savedPlans().some((p) => p.plan_id === candidate) && saved) {
        candidate = saved.plan_id;
      }
      if (!candidate) candidate = newPlanId();
      state.planIds[next] = candidate;
      state.planId = candidate;
      savePlanIds();
      voice.waitingReply = false;
    }
    renderPlan();
    if (voice.live) startListening(true);
  }

  async function deletePlan(planId) {
    const secret = getSecret();
    if (!secret) {
      toast("Save the relay secret first.");
      return;
    }
    const plan = savedPlans().find((p) => p.plan_id === planId);
    const label = plan ? (plan.goal || plan.plan_id) : planId;
    if (!window.confirm("Delete plan \"" + short(label, 70) + "\"?\n\nThis deletes the plan file and its uploaded files. This cannot be undone.")) return;
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/plan/" + encodeURIComponent(planId), {
        method: "DELETE",
        headers: { "Authorization": "Bearer " + secret },
      }, 60000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail || res.statusText || ("HTTP " + res.status);
        toast("Delete failed: " + (typeof detail === "string" ? detail : "request failed"));
        log("Plan delete failed: HTTP " + res.status + " " + (typeof detail === "string" ? detail : ""));
        return;
      }
      state.queue = state.queue.filter((it) => !(it.mode === "plan" && (it.plan_id || it.thread_id) === planId));
      saveQueue();
      if (state.status && Array.isArray(state.status.plans)) {
        state.status.plans = state.status.plans.filter((p) => p.plan_id !== planId);
      }
      if (state.status && Array.isArray(state.status.replies)) {
        state.status.replies = state.status.replies.filter((r) => (r.plan_id || "") !== planId);
      }
      if (state.planId === planId) {
        const nextPlan = savedPlans().find((p) => planKindOf(p) === state.planKind) || null;
        state.planId = nextPlan ? nextPlan.plan_id : newPlanId();
        state.planIds[state.planKind] = state.planId;
        voice.waitingReply = false;
      } else {
        for (const k of Object.keys(state.planIds)) {
          if (state.planIds[k] === planId) state.planIds[k] = "";
        }
      }
      savePlanIds();
      toast("Plan deleted.");
      log("Plan deleted: " + planId);
      renderPlan();
      await refreshStatus();
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Delete failed: " + msg);
      log("Plan delete failed: " + msg);
    }
  }

  function renderSavedPlans() {
    const box = els.planList;
    box.textContent = "";
    const plans = savedPlans();
    if (!plans.length) {
      box.appendChild(emptyState("i-folder", "No saved plans yet", "Send a plan message and it will be saved here.", true));
      return;
    }
    for (const p of plans) {
      const pKind = planKindOf(p);
      const current = p.plan_id === state.planId;
      const item = el("div", "item plan-item" + (current ? " active" : ""));
      const head = el("div", "head");
      head.appendChild(el("strong", "plan-item-title", short(p.goal || p.plan_id, 70)));
      item.appendChild(head);
      const tags = el("div", "plan-tags");
      tags.appendChild(el("span", "artifact-badge", pKind === "general" ? "EVERYTHING ELSE" : "DEVELOPMENT"));
      tags.appendChild(el("span", "badge done", "rev " + (p.rev || 1)));
      if (current) tags.appendChild(el("span", "badge current-badge", "current"));
      tags.appendChild(el("span", "small muted plan-time", fmtTime(p.updated_at)));
      item.appendChild(tags);
      if (p.summary) item.appendChild(el("div", "body small muted plan-summary", short(p.summary, 220)));
      if (Array.isArray(p.uploads) && p.uploads.length) {
        const files = el("div", "plan-files");
        p.uploads.slice(0, 4).forEach((f) => files.appendChild(el("span", "file-chip", String(f))));
        if (p.uploads.length > 4) files.appendChild(el("span", "small muted", "+" + (p.uploads.length - 4) + " more"));
        item.appendChild(files);
      }
      const actions = el("div", "item-actions plan-actions");
      const open = el("button", "secondary small", current ? "Open (current)" : "Open");
      open.type = "button";
      open.onclick = () => setActivePlan(p.plan_id);
      actions.appendChild(open);
      if (pKind === "development") {
        const code = el("button", "primary-btn small", "Start coding");
        code.type = "button";
        code.onclick = () => exportPlan(p.plan_id);
        actions.appendChild(code);
      }
      const viewFile = el("button", "secondary small", "View file");
      viewFile.type = "button";
      viewFile.onclick = () => openPlanViewer(p.plan_id);
      actions.appendChild(viewFile);
      const pdf = el("button", "secondary small", "PDF");
      pdf.type = "button";
      pdf.onclick = () => exportPlanPdf(p.plan_id);
      actions.appendChild(pdf);
      const del = el("button", "secondary small danger-btn", "Delete");
      del.type = "button";
      del.title = "Delete this plan and its uploaded files";
      del.onclick = () => deletePlan(p.plan_id);
      actions.appendChild(del);
      item.appendChild(actions);
      box.appendChild(item);
    }
  }

  function currentPlanUploads() {
    const plan = savedPlans().find((p) => p.plan_id === state.planId);
    return plan && Array.isArray(plan.uploads) ? plan.uploads : [];
  }

  async function uploadPlanFiles(fileList) {
    const files = Array.from(fileList || []).slice(0, 5);
    if (!files.length) return;
    const secret = getSecret();
    if (!secret) {
      toast("Save the relay secret first.");
      return;
    }
    const payload = { plan_id: toWellFormedString(state.planId), plan_kind: state.planKind, files: [] };
    for (const f of files) {
      try {
        payload.files.push(await uploadItemForFile(f));
      } catch (err) {
        toast(String(err && err.message ? err.message : ("Could not read file: " + f.name)));
      }
    }
    if (!payload.files.length) return;
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/plan/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
        body: toWellFormedString(JSON.stringify(payload)),
      }, 300000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail || res.statusText || "upload failed";
        toast("Upload failed: " + detail);
        log("Plan upload failed: HTTP " + res.status + " " + detail);
        return;
      }
      const names = Array.isArray(data.uploaded) ? data.uploaded : payload.files.map((f) => f.name);
      toast("Uploaded " + names.length + " file(s) to this plan.");
      log("Plan uploads: " + names.join(", "));
      refreshStatus();
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Upload failed: " + msg);
      log("Plan upload failed: " + msg);
    }
  }

  function renderPlanUploads() {
    if (!els.planUploads) return;
    const names = currentPlanUploads();
    els.planUploads.textContent = names.length
      ? "Uploaded files: " + names.join(", ") + " (they are sent to the plan architect and to the linked project task)"
      : "No uploaded files for this plan yet. Upload docs, notes, or code as reference.";
  }

  function renderPlan() {
    els.planLabel.textContent = state.planId;
    const activePlan = savedPlans().find((p) => p.plan_id === state.planId);
    if (activePlan && planKindOf(activePlan) !== state.planKind) {
      state.planKind = planKindOf(activePlan);
      state.planIds[state.planKind] = state.planId;
      savePlanIds();
    }
    const isGeneral = state.planKind === "general";
    if (els.planKindBadge) els.planKindBadge.textContent = isGeneral ? "Everything else" : "Development";
    if (els.exportPlan) els.exportPlan.style.display = isGeneral ? "none" : "";
    if (els.planInput) {
      els.planInput.placeholder = isGeneral
        ? "Describe what to plan: travel, money, trade, real estate, an event... (Ctrl+Enter sends)"
        : "Describe the app, website or feature to build... (Ctrl+Enter sends)";
    }
    renderPlanModeCards();
    renderPlanUploads();
    const logBox = els.planLog;
    logBox.textContent = "";
    const nodes = planNodeList();
    if (!nodes.length) {
      logBox.appendChild(emptyState("i-plan", isGeneral ? "Plan anything" : "Shape your next plan", isGeneral
        ? "Describe your travel, money, trade, real estate, event or any other plan. The planner plans with you. Talk or type."
        : "Describe your app, website or software feature. The architect plans with you. Talk or type."));
    }
    for (const n of nodes) {
      const bubble = el("div", "bubble " + n.role);
      if (n.role === "assistant") appendReplyBubble(bubble, n.text, "plan");
      else bubble.appendChild(el("div", "", n.text));
      const meta = el("div", "meta");
      if (n.role === "user") {
        meta.appendChild(badge(n.state || "queued"));
        if (n.error) meta.appendChild(el("span", "", short(n.error, 80)));
      } else {
        if (!n.ok) meta.appendChild(el("span", "badge needs-approval", "unavailable"));
        if (n.rev) meta.appendChild(el("span", "badge done", "rev " + n.rev));
        if (n.model) meta.appendChild(el("span", "mono", short(n.model, 40)));
      }
      meta.appendChild(el("span", "", fmtTime(n.at)));
      bubble.appendChild(meta);
      logBox.appendChild(bubble);
    }
    logBox.scrollTop = logBox.scrollHeight;

    const qbox = els.planQueue;
    qbox.textContent = "";
    const items = planQueueItems().slice().reverse();
    if (!items.length) {
      qbox.appendChild(emptyState("i-clock", "No plan messages queued", "Plan requests waiting for the relay will show up here.", true));
    } else {
      for (const item of items) qbox.appendChild(queueItemNode(item));
    }
    renderSavedPlans();
    updateVoiceButtons();
  }

  function setActivePlan(planId) {
    if (!planId) return;
    const saved = savedPlans().find((p) => p.plan_id === planId);
    if (saved) state.planKind = planKindOf(saved);
    state.planIds[state.planKind] = planId;
    state.planId = planId;
    savePlanIds();
    voice.waitingReply = false;
    renderPlan();
    toast("Plan: " + planId);
  }

  function startNewPlan() {
    state.planId = newPlanId();
    state.planIds[state.planKind] = state.planId;
    savePlanIds();
    els.planInput.value = "";
    voice.waitingReply = false;
    renderPlan();
    toast(state.planKind === "general" ? "New general plan started." : "New development plan started.");
    if (voice.live) startListening(true);
  }

  function planPrintable(title, text) {
    const raw = String(text || "");
    const field = (name) => {
      const m = raw.match(new RegExp("^- " + name + ":\\s*(.+)$", "m"));
      return m ? m[1].trim() : "";
    };
    const rev = field("Revision");
    const updated = field("Updated");
    const goal = field("Goal");
    const kind = field("Kind") === "general" ? "Everything else" : "Development";
    const startMarker = "<!-- PLAN:START -->";
    const endMarker = "<!-- PLAN:END -->";
    const start = raw.indexOf(startMarker);
    const end = raw.indexOf(endMarker);
    const body = (start !== -1 && end > start) ? raw.slice(start + startMarker.length, end).trim() : raw;
    const metaParts = [kind + " plan"];
    if (rev) metaParts.push("Revision " + rev);
    if (updated) metaParts.push("Updated " + updated);
    const planTitle = goal || title || "Plan";
    const planMeta = metaParts.join(" · ");
    return {
      title: planTitle,
      meta: planMeta,
      html: beautifyPlanHtml(markdownToHtml(body), planTitle, planMeta),
    };
  }

  const PLAN_BAR_COLORS = ["#6366f1", "#f97316", "#0ea5e9", "#ec4899", "#10b981", "#eab308", "#8b5cf6", "#ef4444"];

  function planTableChart(table) {
    const heads = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent.trim().toLowerCase());
    let col = -1;
    const hints = ["cost", "budget", "amount", "price", "spend", "total"];
    heads.forEach((h, i) => { if (col < 0 && hints.some((k) => h.indexOf(k) >= 0)) col = i; });
    if (col < 0) return null;
    const items = [];
    Array.from(table.querySelectorAll("tbody tr")).forEach((tr) => {
      const cells = tr.querySelectorAll("td");
      const cell = cells[col];
      if (!cell) return;
      const text = cell.textContent.trim();
      const nums = (text.match(/\d[\d,.]*\d|\d/g) || [])
        .map((n) => parseFloat(n.replace(/,/g, "")))
        .filter((n) => !isNaN(n));
      if (!nums.length) return;
      let value = Math.max.apply(null, nums);
      if (/k\b/i.test(text) && value < 100) value *= 1000;
      const label = cells[0] ? cells[0].textContent.trim() : "Item";
      if (!value || value <= 0 || /^total|grand total/i.test(label)) return;
      items.push({ label: label, value: value, text: text });
    });
    const rows = items.slice(0, 12);
    if (rows.length < 2) return null;
    const max = Math.max.apply(null, rows.map((r) => r.value)) || 1;
    let html = '<div class="plan-chart"><div class="plan-chart-title">' + escapeHtml(heads[col]) + " chart</div>";
    rows.forEach((r, i) => {
      const pct = Math.max(5, Math.round((r.value / max) * 100));
      const color = PLAN_BAR_COLORS[i % PLAN_BAR_COLORS.length];
      html += '<div class="plan-chart-row"><div class="plan-chart-label">' + escapeHtml(short(r.label, 34)) + '</div>' +
        '<div class="plan-chart-track"><div class="plan-chart-bar" style="width:' + pct + '%;background:' + color + '"></div></div>' +
        '<div class="plan-chart-value">' + escapeHtml(short(r.text, 22)) + '</div></div>';
    });
    return html + "</div>";
  }

  function beautifyPlanHtml(bodyHtml, title, meta) {
    const doc = new DOMParser().parseFromString('<div id="planRoot">' + bodyHtml + "</div>", "text/html");
    const root = doc.getElementById("planRoot");
    if (!root) return bodyHtml;
    const sections = [];
    const intro = [];
    let current = null;
    Array.from(root.childNodes).forEach((node) => {
      if (node.nodeType === 1 && /^H2$/i.test(node.tagName)) {
        current = { title: node.textContent.trim(), inner: node.innerHTML.trim(), nodes: [] };
        sections.push(current);
        return;
      }
      if (current) current.nodes.push(node);
      else intro.push(node);
    });
    const heroTitle = title || "Plan";
    let html = '<header class="plan-hero">' +
      '<svg class="hero-art" viewBox="0 0 800 260" preserveAspectRatio="none" aria-hidden="true">' +
      '<circle cx="690" cy="60" r="120" fill="rgba(255,255,255,.12)"/>' +
      '<circle cx="760" cy="210" r="90" fill="rgba(255,255,255,.08)"/>' +
      '<circle cx="60" cy="220" r="140" fill="rgba(255,255,255,.07)"/>' +
      '<path d="M0 220 C 140 150, 280 280, 430 210 C 560 150, 680 250, 800 190 L 800 260 L 0 260 Z" fill="rgba(255,255,255,.10)"/>' +
      '</svg><div class="hero-badge">PLAN DOCUMENT</div>' +
      '<h1>' + escapeHtml(heroTitle) + '</h1>' +
      (meta ? '<div class="hero-meta">' + escapeHtml(meta) + '</div>' : "") +
      '<div class="hero-date">' + escapeHtml(new Date().toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" })) + '</div>';
    if (sections.length) {
      html += '<div class="hero-toc">' + sections.map((s, i) => '<span class="toc-chip">' + (i + 1) + '. ' + escapeHtml(short(s.title, 38)) + '</span>').join("") + '</div>';
    }
    html += '</header><main class="plan-content">';
    if (intro.length) {
      html += '<div class="plan-intro">' + intro.map((n) => (n.nodeType === 1 ? n.outerHTML : escapeHtml((n.textContent || "").trim()))).join("") + '</div>';
    }
    sections.forEach((s, index) => {
      html += '<section class="plan-section"><h2><span class="h2-num">' + (index + 1) + '</span>' + s.inner + '</h2>';
      s.nodes.forEach((node) => {
        if (node.nodeType !== 1) {
          const text = (node.textContent || "").trim();
          if (text) html += '<p>' + escapeHtml(text) + '</p>';
          return;
        }
        html += node.outerHTML;
        if (/^TABLE$/i.test(node.tagName) || (node.classList && node.classList.contains("table-wrap"))) {
          const table = /^TABLE$/i.test(node.tagName) ? node : node.querySelector("table");
          const chart = table ? planTableChart(table) : "";
          if (chart) html += chart;
        }
      });
      html += '</section>';
    });
    html += '</main><footer class="plan-foot">Generated with Nach AI · ' + escapeHtml(heroTitle) + '</footer>';
    return html;
  }

  function openPrintWindow(title, meta, bodyHtml) {
    const safeTitle = escapeHtml(title || "Plan");
    let css = [
      "@page { size: A4; margin: 10mm 0; }",
      "* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }",
      "html, body { margin: 0; padding: 0; }",
      "body { font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; color: #1e1b3a; line-height: 1.55; background: #fff; font-size: 11.5px; }",
      ".plan-hero { position: relative; overflow: hidden; padding: 34px 30px 26px; color: #fff; background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 42%, #db2777 78%, #f97316 100%); page-break-after: avoid; }",
      ".plan-hero .hero-art { position: absolute; left: 0; top: 0; width: 100%; height: 100%; display: block; }",
      ".plan-hero > *:not(.hero-art) { position: relative; }",
      ".hero-badge { display: inline-block; font-size: 9px; font-weight: 800; letter-spacing: .18em; padding: 4px 10px; border-radius: 999px; background: rgba(255,255,255,.22); border: 1px solid rgba(255,255,255,.35); margin-bottom: 10px; }",
      ".plan-hero h1 { font-size: 27px; line-height: 1.18; margin: 0 0 8px; font-weight: 800; letter-spacing: -.01em; }",
      ".hero-meta { font-size: 11px; opacity: .93; margin-bottom: 5px; }",
      ".hero-date { font-size: 10px; opacity: .78; margin-bottom: 12px; }",
      ".hero-toc { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }",
      ".toc-chip { font-size: 9.5px; font-weight: 600; padding: 4px 9px; border-radius: 999px; background: rgba(255,255,255,.18); border: 1px solid rgba(255,255,255,.28); }",
      ".plan-content { padding: 18px 30px 6px; }",
      ".plan-intro { background: linear-gradient(135deg, #eef2ff, #fdf2f8); border: 1px solid #e0e7ff; border-radius: 14px; padding: 10px 16px; margin: 0 0 16px; }",
      ".plan-intro p, .plan-intro ul, .plan-intro ol { margin: 4px 0; }",
      ".plan-section { margin: 0 0 16px; page-break-inside: auto; }",
      ".plan-section h2 { display: flex; align-items: center; gap: 9px; font-size: 16px; margin: 0 0 9px; padding: 9px 14px; color: #312e81; background: linear-gradient(90deg, #e0e7ff 0%, #ede9fe 55%, #fce7f3 100%); border-left: 5px solid #6366f1; border-radius: 10px; page-break-after: avoid; }",
      ".h2-num { display: inline-flex; align-items: center; justify-content: center; min-width: 22px; height: 22px; padding: 0 5px; border-radius: 999px; background: linear-gradient(135deg, #6366f1, #db2777); color: #fff; font-size: 11px; font-weight: 800; flex: 0 0 auto; }",
      ".plan-section h3 { font-size: 13.5px; margin: 12px 0 5px; color: #7c3aed; page-break-after: avoid; }",
      ".plan-section h4 { font-size: 12px; margin: 10px 0 4px; color: #db2777; page-break-after: avoid; }",
      ".plan-section p { margin: 5px 0; }",
      ".plan-section ul, .plan-section ol { margin: 5px 0 9px 20px; padding: 0; }",
      ".plan-section li { margin: 3px 0; }",
      ".plan-section ul li::marker { color: #ec4899; }",
      ".plan-section ol li::marker { color: #6366f1; font-weight: 700; }",
      "a { color: #4338ca; text-decoration: none; border-bottom: 1px dotted #a5b4fc; word-break: break-word; }",
      "strong { color: #1e1b4b; }",
      "hr { border: 0; height: 2px; background: linear-gradient(90deg, #6366f1, #ec4899, #f97316); border-radius: 2px; margin: 12px 0; }",
      ".table-wrap { margin: 8px 0 10px; border-radius: 12px; overflow: hidden; border: 1px solid #e0e7ff; }",
      "table { border-collapse: collapse; width: 100%; margin: 0; }",
      "th, td { padding: 6px 8px; text-align: left; vertical-align: top; font-size: 10.5px; border-bottom: 1px solid #eef2ff; }",
      "th { background: linear-gradient(135deg, #4f46e5, #7c3aed); color: #fff; font-weight: 700; border-bottom: 0; }",
      "tbody tr:nth-child(even) { background: #f8faff; }",
      "tbody tr:last-child td { border-bottom: 0; }",
      "tr { page-break-inside: avoid; }",
      ".plan-chart { margin: 8px 0 14px; padding: 12px 14px; border: 1px solid #e0e7ff; border-radius: 12px; background: linear-gradient(135deg, #f8faff, #fdf2f8); page-break-inside: avoid; }",
      ".plan-chart-title { font-size: 10.5px; font-weight: 800; color: #4338ca; text-transform: uppercase; letter-spacing: .08em; margin-bottom: 8px; }",
      ".plan-chart-row { display: flex; align-items: center; gap: 8px; margin: 5px 0; }",
      ".plan-chart-label { flex: 0 0 34%; font-size: 10px; font-weight: 600; color: #312e81; }",
      ".plan-chart-track { flex: 1 1 auto; height: 11px; background: #e0e7ff; border-radius: 999px; overflow: hidden; }",
      ".plan-chart-bar { height: 100%; border-radius: 999px; min-width: 4px; }",
      ".plan-chart-value { flex: 0 0 20%; font-size: 9.5px; text-align: right; color: #475569; }",
      "code { background: #f1f5f9; padding: 1px 5px; border-radius: 5px; font-size: 10px; color: #be185d; }",
      "pre { background: #f8faff; border: 1px solid #e0e7ff; padding: 8px 10px; border-radius: 8px; white-space: pre-wrap; word-break: break-word; margin: 6px 0; }",
      "blockquote { margin: 8px 0; padding: 8px 12px; border-left: 4px solid #ec4899; border-radius: 0 10px 10px 0; background: #fdf2f8; color: #4c1d95; }",
      "img { max-width: 100%; border-radius: 10px; }",
      ".code-head, .code-btn, .py-out { display: none !important; }",
      ".plan-foot { margin-top: 10px; padding: 12px 30px 20px; font-size: 9.5px; color: #64748b; border-top: 2px solid #e0e7ff; }",
    ].join("\n");
    const planThemes = [
      ["#4f46e5", "#7c3aed", "#db2777", "#f97316", "#6366f1", "#ec4899", "#312e81", "#4338ca", "#e0e7ff", "#ede9fe", "#fce7f3", "#f8faff", "#fdf2f8"],
      ["#059669", "#0d9488", "#0891b2", "#f59e0b", "#10b981", "#14b8a6", "#064e3b", "#0f766e", "#d1fae5", "#ccfbf1", "#cffafe", "#f0fdfa", "#ecfeff"],
      ["#d97706", "#ea580c", "#dc2626", "#7c3aed", "#f59e0b", "#fb923c", "#78350f", "#9a3412", "#fef3c7", "#ffedd5", "#fee2e2", "#fffbeb", "#fff7ed"],
      ["#1e40af", "#2563eb", "#0891b2", "#059669", "#3b82f6", "#06b6d4", "#1e3a8a", "#1d4ed8", "#dbeafe", "#e0f2fe", "#ccfbf1", "#f0f9ff", "#ecfeff"],
    ];
    const basePalette = planThemes[0];
    let themeIdx = 0;
    const titleStr = String(title || "");
    for (let i = 0; i < titleStr.length; i++) themeIdx = (themeIdx * 31 + titleStr.charCodeAt(i)) >>> 0;
    themeIdx = themeIdx % planThemes.length;
    const themePalette = planThemes[themeIdx];
    for (let i = 0; i < basePalette.length; i++) {
      css = css.split(basePalette[i]).join(themePalette[i]);
    }
    const htmlDoc = '<!doctype html><html><head><meta charset="utf-8"><title>' + safeTitle + '</title><style>' + css + '</style><style>' + printColorCss() + '</style></head><body>' + bodyHtml + '</body></html>';
    openPrintableTab(title, htmlDoc, true);
    toast("New tab opened. Choose 'Save as PDF' in the print dialog (or click the button at the top).");
  }

  async function exportPlanPdf(planId) {
    const pid = planId || state.planId;
    const secret = getSecret();
    if (!secret) { toast("Save the relay secret first."); return; }
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/plan/" + encodeURIComponent(pid), {
        headers: { "Authorization": "Bearer " + secret },
        cache: "no-store",
      }, 20000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail || res.statusText || ("HTTP " + res.status);
        throw new Error(typeof detail === "string" ? detail : "plan load failed");
      }
      const plan = savedPlans().find((p) => p.plan_id === pid);
      const printable = planPrintable(plan ? (plan.goal || "Plan") : "Plan", data.text || "");
      openPrintWindow(printable.title, printable.meta, printable.html);
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Could not export the plan: " + (/not found/i.test(msg) ? "send one plan message first so it is saved." : msg));
      log("Plan PDF export failed: " + msg);
    }
  }

  function exportPlan(planId) {
    const pid = planId || state.planId;
    const plan = savedPlans().find((p) => p.plan_id === pid);
    if (!plan) {
      toast("Send one plan message first so the plan is saved.");
      log("Export skipped: plan " + pid + " is not saved yet.");
      return;
    }
    if (planKindOf(plan) === "general") {
      toast("This is a general plan. Coding export is for development plans only.");
      return;
    }
    const rev = plan.rev || 1;
    const goal = short(plan.goal || "project plan", 120);
    const message = ("TASK: Start coding plan " + pid + " (rev " + rev + "): " + goal).slice(0, 3800);
    const target = els.targetRepo ? els.targetRepo.value : "new";
    let targetRepo = target;
    let repoName = "";
    // Plan exports go to a new public repo for a new app. Only an explicit
    // existing repo choice uses that existing repo.
    if (target === "new" || target === "ai-factory") {
      const suggested = String(plan.goal || "new-app").toLowerCase()
        .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "new-app";
      const entered = window.prompt(
        "Name for the new GitHub repository. This app gets its own public repo, separate from nach-ai:",
        suggested
      );
      if (entered === null) return;
      repoName = entered.trim();
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{1,99}$/.test(repoName)) {
        toast("Use 2-100 letters, numbers, dots, dashes or underscores.");
        return;
      }
      targetRepo = "new";
    }
    enqueue("project", message, { plan_id: pid, thread_id: pid, target_repo: targetRepo, repo_name: repoName });
    log("Exported plan " + pid + " rev " + rev + " to Projects.");
    toast(repoName ? "Plan queued for a new repo: " + repoName : "Plan queued for coding in Projects.");
    speakNow("Starting coding for " + goal);
  }

  const voice = {
    enabled: localStorage.getItem(STORE.voice) === "1",
    live: localStorage.getItem(STORE.live) === "1",
    listening: false,
    speaking: false,
    recognition: null,
    waitingReply: false,
    intent: false,
    sendTimer: null,
    restartTimer: null,
    baseText: "",
    spokenReplies: new Set(),
    seenBriefs: new Set(),
    primed: false,
  };
  const speechQueue = [];

  function speechSupported() {
    return typeof window.speechSynthesis !== "undefined" && typeof window.SpeechSynthesisUtterance !== "undefined";
  }
  if (speechSupported() && window.speechSynthesis.getVoices) {
    try { window.speechSynthesis.getVoices(); } catch (_) {}
    window.speechSynthesis.onvoiceschanged = () => {
      try { window.speechSynthesis.getVoices(); } catch (_) {}
    };
  }

  function sttSupported() {
    return !!(window.SpeechRecognition || window.webkitSpeechRecognition);
  }

  function cleanForSpeech(text) {
    return String(text || "")
      .replace(/<!--\s*OPTIONS:START\s*-->[\s\S]*?<!--\s*OPTIONS:END\s*-->/gi, " ")
      .replace(/```[\s\S]*?```/g, " code block. ")
      .replace(/`([^`]+)`/g, "$1")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S+/g, " link ")
      .replace(/[#>*_~\-]{1,}/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function setVoiceStatus(text) {
    els.voiceStatus.textContent = text || "";
  }

  function updateVoiceButtons() {
    if (!els.liveBtn) return;
    els.liveBtn.classList.toggle("active", voice.live);
    els.liveBtn.textContent = "Live talk: " + (voice.live ? "on" : "off");
    els.voiceBtn.classList.toggle("active", voice.enabled);
    els.voiceBtn.textContent = "Voice replies: " + (voice.enabled ? "on" : "off");
    els.micBtn.classList.toggle("active", voice.listening);
    els.micBtn.textContent = voice.listening ? "⏹ Stop" : "🎤 Talk";
  }

  function speechChunks(text, maxLen) {
    const clean = cleanForSpeech(text);
    if (!clean) return [];
    const lines = clean.replace(/([.!?])\s+/g, "$1\n").split("\n");
    const chunks = [];
    let cur = "";
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) continue;
      if ((cur + " " + line).trim().length <= maxLen) {
        cur = (cur + " " + line).trim();
        continue;
      }
      if (cur) chunks.push(cur);
      if (line.length <= maxLen) {
        cur = line;
      } else {
        for (let i = 0; i < line.length; i += maxLen) chunks.push(line.slice(i, i + maxLen));
        cur = "";
      }
    }
    if (cur) chunks.push(cur);
    return chunks;
  }

  function chooseSpeechVoice(voices) {
    const prefs = [/en-IN/i, /en_GB/i, /en-GB/i, /en-US/i, /^en/i];
    for (const re of prefs) {
      const natural = voices.find((v) => re.test(v.lang || "") && /natural|google|online|neural/i.test(v.name || ""));
      if (natural) return natural;
      const any = voices.find((v) => re.test(v.lang || ""));
      if (any) return any;
    }
    return null;
  }

  function pumpSpeech() {
    if (voice.speaking || !speechQueue.length) return;
    const job = speechQueue[0];
    if (!job.chunks) job.chunks = speechChunks(String(job.text || "").slice(0, 1800), 220);
    if (!voice.enabled || !speechSupported() || !job.chunks.length) {
      speechQueue.shift();
      if (job.done) job.done();
      return pumpSpeech();
    }
    // Stop mic capture while speaking so the reply is not fed back to the mic.
    if (voice.sendTimer) { clearTimeout(voice.sendTimer); voice.sendTimer = null; }
    if (voice.listening && voice.recognition) {
      const rec = voice.recognition;
      voice.recognition = null;
      voice.listening = false;
      try { rec.onend = null; rec.abort(); } catch (_) {}
      updateVoiceButtons();
    }
    if (voice.restartTimer) { clearTimeout(voice.restartTimer); voice.restartTimer = null; }
    const chunk = job.chunks.shift();
    try {
      const u = new SpeechSynthesisUtterance(chunk);
      u.lang = "en-IN";
      u.rate = 0.95;
      u.pitch = 1;
      u.volume = 1;
      const voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : [];
      const pick = chooseSpeechVoice(voices);
      if (pick) u.voice = pick;
      voice.speaking = true;
      const finish = () => {
        if (!voice.speaking) return;
        voice.speaking = false;
        u.onend = null;
        u.onerror = null;
        if (!job.chunks.length) {
          speechQueue.shift();
          if (job.done) job.done();
          setTimeout(pumpSpeech, 250);
        } else {
          setTimeout(pumpSpeech, 180);
        }
      };
      u.onend = finish;
      u.onerror = finish;
      window.speechSynthesis.speak(u);
    } catch (_) {
      voice.speaking = false;
      speechQueue.shift();
      if (job.done) job.done();
      pumpSpeech();
    }
  }

  function enqueueSpeech(text, done) {
    speechQueue.push({ text: String(text || ""), done });
    pumpSpeech();
  }

  function stopSpeech() {
    speechQueue.length = 0;
    voice.speaking = false;
    if (speechSupported()) {
      try { window.speechSynthesis.cancel(); } catch (_) {}
    }
  }

  function speakNow(text) {
    stopSpeech();
    enqueueSpeech(text);
  }

  // Live talk waits for a real pause before it sends, so short words never
  // jump into the chat early. Typed text is never sent by the mic code.
  function scheduleLiveSend(delayMs) {
    if (!voice.live || !voice.intent) return;
    if (voice.sendTimer) clearTimeout(voice.sendTimer);
    voice.sendTimer = setTimeout(() => {
      voice.sendTimer = null;
      if (!voice.live || !voice.intent) return;
      if (voice.speaking) { scheduleLiveSend(800); return; }
      const text = els.planInput.value.trim();
      if (!text) return;
      voice.intent = false;
      const rec = voice.recognition;
      voice.recognition = null;
      voice.listening = false;
      if (rec) { try { rec.onend = null; rec.abort(); } catch (_) {} }
      updateVoiceButtons();
      els.planInput.value = "";
      voice.baseText = "";
      sendPlanText(text);
    }, delayMs || 2600);
  }

  function startListening(auto) {
    if (!sttSupported()) {
      setVoiceStatus("Voice input is not supported in this browser.");
      toast("Voice input needs Chrome, Edge, or Android Chrome.");
      return;
    }
    if (voice.listening) return;
    if (voice.speaking) {
      setVoiceStatus("Wait for the voice to finish.");
      return;
    }
    if (!auto) {
      voice.waitingReply = false;
      voice.baseText = els.planInput.value.trim();
    } else if (!voice.baseText) {
      voice.baseText = els.planInput.value.trim();
    }
    voice.intent = true;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    let rec;
    try {
      rec = new SR();
    } catch (_) {
      setVoiceStatus("Mic start failed.");
      return;
    }
    rec.lang = "en-IN";
    rec.continuous = !!voice.live;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    let finalText = "";
    voice.recognition = rec;
    rec.onstart = () => {
      voice.listening = true;
      updateVoiceButtons();
      setVoiceStatus(voice.live ? "Listening (live)... pause when done" : "Listening... tap Stop when done");
    };
    rec.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const part = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += part + " ";
        else interim += part;
      }
      const shown = [voice.baseText, finalText.trim(), interim.trim()].filter(Boolean).join(" ");
      els.planInput.value = shown;
    autoGrow(els.planInput);
      if (interim) setVoiceStatus("Heard: " + short(interim, 48));
      if (voice.live && voice.intent) scheduleLiveSend(2600);
    };
    rec.onerror = (event) => {
      const err = event && event.error ? event.error : "unknown";
      if (err === "no-speech" || err === "aborted") return;
      if (err === "not-allowed" || err === "service-not-allowed") {
        toast("Microphone permission is blocked.");
        voice.live = false;
        voice.intent = false;
        localStorage.setItem(STORE.live, "0");
      }
      setVoiceStatus("Mic error: " + err);
    };
    rec.onend = () => {
      voice.listening = false;
      updateVoiceButtons();
      if (!voice.intent) return;
      if (voice.live) {
        if (voice.sendTimer) return; // the pause timer sends it
        if (els.planInput.value.trim()) { scheduleLiveSend(1800); return; }
        if (!voice.waitingReply && !voice.speaking) {
          voice.restartTimer = setTimeout(() => {
            if (voice.live && voice.intent && !voice.listening && !voice.waitingReply && !voice.speaking) startListening(true);
          }, 600);
        }
      } else {
        voice.intent = false;
        setVoiceStatus(els.planInput.value.trim() ? "Ready to send. Press Send plan." : "");
      }
    };
    try {
      rec.start();
    } catch (_) {
      voice.listening = false;
      updateVoiceButtons();
      setVoiceStatus("Mic start failed.");
    }
  }

  function stopListening() {
    voice.intent = false;
    if (voice.sendTimer) { clearTimeout(voice.sendTimer); voice.sendTimer = null; }
    if (voice.restartTimer) { clearTimeout(voice.restartTimer); voice.restartTimer = null; }
    const rec = voice.recognition;
    voice.recognition = null;
    if (rec && voice.listening) { try { rec.onend = null; rec.stop(); } catch (_) {} }
    voice.listening = false;
    updateVoiceButtons();
  }

  function sendPlanText(text) {
    const t = String(text || "").trim();
    if (!t) return;
    voice.waitingReply = voice.live && voice.enabled;
    enqueue("plan", t, { thread_id: state.planId, plan_id: state.planId, plan_kind: state.planKind });
    if (voice.live && voice.enabled) setVoiceStatus("Thinking...");
  }

  function briefKey(b) {
    return [b.kind || "", b.at || "", b.title || "", String(b.body || "").slice(0, 40)].join("|");
  }

  function announceStatus(data) {
    const replies = Array.isArray(data.replies) ? data.replies : [];
    const briefs = Array.isArray(data.briefs) ? data.briefs : [];
    if (!voice.primed) {
      for (const r of replies) if (r.client_msg_id) voice.spokenReplies.add(r.client_msg_id);
      for (const b of briefs) voice.seenBriefs.add(briefKey(b));
      voice.primed = true;
      return;
    }
    for (const r of replies) {
      if ((r.plan_id || "") !== state.planId) continue;
      const key = r.client_msg_id || (r.at + "|" + String(r.message || "").slice(0, 24));
      if (voice.spokenReplies.has(key)) continue;
      voice.spokenReplies.add(key);
      if (!voice.enabled || !speechSupported()) {
        if (voice.live && voice.waitingReply) voice.waitingReply = false;
        continue;
      }
      const resume = voice.live && voice.waitingReply && r.ok !== false;
      const spoken = parseReplyOptions(r.message).body || r.message;
      enqueueSpeech(spoken, () => {
        if (resume) {
          voice.waitingReply = false;
          if (voice.live && !voice.listening) {
            voice.intent = true;
            voice.baseText = "";
            startListening(true);
          }
        }
      });
    }
    for (const b of briefs) {
      const key = briefKey(b);
      if (voice.seenBriefs.has(key)) continue;
      voice.seenBriefs.add(key);
      if (!(b.kind === "pipeline" || b.kind === "plan" || b.kind === "notice")) continue;
      const title = String(b.title || "Update");
      const body = String(b.body || "");
      toast(title);
      if (voice.enabled && !voice.live && !voice.listening) enqueueSpeech(title + ". " + body);
    }
  }

  function renderProjectUploads() {
    if (!els.projectUploads) return;
    const names = state.uploadNames || [];
    els.projectUploads.textContent = names.length
      ? "Uploaded files for project tasks: " + names.join(", ") + " (sent as reference to the planner and worker)"
      : "No uploaded files for project tasks yet. Upload docs, notes, or code as reference.";
  }

  async function uploadItemForFile(f) {
    const name = String((f && f.name) || "file");
    const isPdf = /\.pdf$/i.test(name) || String((f && f.type) || "").toLowerCase() === "application/pdf";
    if (f.size > 10000000) throw new Error("File too large (max 10 MB): " + name);
    if (isPdf) {
      const dataUrl = await readFileAsDataURL(f);
      const comma = dataUrl.indexOf(",");
      const base64 = comma >= 0 ? dataUrl.slice(comma + 1) : "";
      if (!base64) throw new Error("Could not read PDF: " + name);
      return { name: toWellFormedString(name), kind: "pdf", base64: toWellFormedString(base64) };
    }
    const text = await f.text();
    if (text.includes("\u0000")) throw new Error("Unsupported binary file: " + name + ". Upload a PDF or a text file.");
    return { name: toWellFormedString(name), kind: "text", content: toWellFormedString(text.slice(0, 10000000)) };
  }

  async function uploadProjectFiles(fileList) {
    const files = Array.from(fileList || []).slice(0, 5);
    if (!files.length) return;
    const secret = getSecret();
    if (!secret) {
      toast("Save the relay secret first.");
      return;
    }
    const payload = { upload_key: toWellFormedString(state.uploadKey || ""), files: [] };
    for (const f of files) {
      try {
        payload.files.push(await uploadItemForFile(f));
      } catch (err) {
        toast(String(err && err.message ? err.message : ("Could not read file: " + f.name)));
      }
    }
    if (!payload.files.length) return;
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/project/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
        body: toWellFormedString(JSON.stringify(payload)),
      }, 300000);
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) {
        const detail = data.detail || res.statusText || "upload failed";
        toast("Upload failed: " + detail);
        log("Project upload failed: HTTP " + res.status + " " + detail);
        return;
      }
      if (data.upload_key) {
        state.uploadKey = data.upload_key;
        localStorage.setItem(STORE.uploadKey, state.uploadKey);
      }
      const names = Array.isArray(data.uploaded) ? data.uploaded : payload.files.map((f) => f.name);
      state.uploadNames = Array.from(new Set((state.uploadNames || []).concat(names)));
      try { localStorage.setItem(STORE.uploadNames, JSON.stringify(state.uploadNames)); } catch (_) {}
      renderProjectUploads();
      toast("Uploaded " + names.length + " file(s) for project tasks.");
      log("Project uploads: " + names.join(", "));
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      toast("Upload failed: " + msg);
      log("Project upload failed: " + msg);
    }
  }

  function renderAll() {
    renderProjectUploads();
    renderActiveRun();
    renderCheckpoint();
    renderBriefs();
    renderQueue();
    renderChat();
    renderPlan();
    renderChatImagePreview();
    renderMemory();
    [els.projectInput, els.chatInput, els.planInput].forEach(autoGrow);
    els.saveSecret.textContent = localStorage.getItem(STORE.secret) ? "Saved" : "Save";
  }

  // ---------------------------------------------------------------- tabs

  const TAB_META = {
    projects: { title: "Projects", subtitle: "Queue tasks and watch your AI factory run." },
    chat: { title: "Quick chat", subtitle: "Think, search, create images, videos and PDFs." },
    plan: { title: "Plan", subtitle: "Shape the idea with your architect before building." },
  };

  function selectTab(name) {
    const tab = name === "chat" || name === "plan" ? name : "projects";
    const prevTab = els.viewChat.classList.contains("active") ? "chat" : els.viewPlan.classList.contains("active") ? "plan" : "projects";
    els.tabChat.classList.toggle("active", tab === "chat");
    els.tabPlan.classList.toggle("active", tab === "plan");
    els.tabProjects.classList.toggle("active", tab === "projects");
    els.tabChat.setAttribute("aria-selected", String(tab === "chat"));
    els.tabPlan.setAttribute("aria-selected", String(tab === "plan"));
    els.tabProjects.setAttribute("aria-selected", String(tab === "projects"));
    els.viewChat.classList.toggle("active", tab === "chat");
    els.viewPlan.classList.toggle("active", tab === "plan");
    els.viewProjects.classList.toggle("active", tab === "projects");
    const meta = TAB_META[tab];
    if (els.pageTitle) els.pageTitle.textContent = meta.title;
    if (els.pageSubtitle) els.pageSubtitle.textContent = meta.subtitle;
    document.title = meta.title + " · nach-ai";
    document.querySelectorAll(".mobile-nav-item[data-nav]").forEach((btn) => {
      const isActive = btn.getAttribute("data-nav") === tab;
      btn.classList.toggle("active", isActive);
      if (isActive) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    closeSettings(false);
    if (prevTab !== tab && typeof window.scrollTo === "function") {
      try { window.scrollTo({ top: 0, behavior: "smooth" }); } catch (_) {}
    }
    if (tab === "chat") {
      renderThreadOptions();
      renderChat();
      loadMemory();
      const box = els.chatLog;
      if (box) { box.scrollTop = box.scrollHeight; updateChatJump(); }
    }
    if (tab === "plan") renderPlan();
    if (tab !== "plan") {
      stopListening();
      if (voice.live) setVoiceStatus("Live talk pauses outside Plan.");
    }
  }

  // ---------------------------------------------------------------- events

  els.secret.value = "";
  if (localStorage.getItem(STORE.secret)) els.secret.placeholder = "Relay secret saved in this browser";

  els.saveSecret.onclick = () => {
    const value = els.secret.value.trim();
    if (!value) return toast("Enter the relay secret first.");
    localStorage.setItem(STORE.secret, value);
    localStorage.removeItem("af_user_token");
    localStorage.removeItem("af_user_name");
    try { window.dispatchEvent(new Event("af-auth")); } catch (_) {}
    els.secret.value = "";
    els.secret.placeholder = "Relay secret saved in this browser";
    log("Saved secret locally.");
    toast("Secret saved locally.");
    state.memory = null;
    renderAll();
    refreshStatus();
    flushQueue();
    if (els.viewChat && els.viewChat.classList.contains("active")) loadMemory();
  };

  els.sendProject.onclick = () => {
    const input = els.projectInput;
    if (!input.value.trim()) return;
    const target = els.targetRepo ? els.targetRepo.value : "";
    const repoName = els.newRepoName ? els.newRepoName.value.trim() : "";
    const extraRepos = els.extraRepos ? els.extraRepos.value.trim() : "";
    if (target === "new" && !repoName) {
      toast("Enter a name for the new repository.");
      return;
    }
    enqueue("project", input.value, { upload_key: state.uploadKey, target_repo: target, repo_name: target === "new" ? repoName : "", extra_repos: extraRepos });
    input.value = "";
    if (target === "new" && els.newRepoName) els.newRepoName.value = "";
  };
  if (els.projectUpload) {
    els.projectUpload.addEventListener("change", async () => {
      const chosen = els.projectUpload.files;
      await uploadProjectFiles(chosen);
      els.projectUpload.value = "";
    });
  }
  if (els.clearProjectUploads) {
    els.clearProjectUploads.onclick = () => {
      state.uploadKey = "";
      state.uploadNames = [];
      localStorage.removeItem(STORE.uploadKey);
      localStorage.removeItem(STORE.uploadNames);
      renderProjectUploads();
      toast("Project uploads cleared for the next task.");
    };
  }
  els.projectInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) els.sendProject.click();
  });

  // ---------------------------------------------------------------- chat photo + memory

  function compressImageFile(file) {
    return new Promise((resolve, reject) => {
      if (!file || !/^image\//i.test(file.type || "")) { reject(new Error("Not an image")); return; }
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        const maxDim = 1280;
        const scale = Math.min(1, maxDim / Math.max(w, h));
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        let quality = 0.78;
        const attempt = () => {
          const canvas = document.createElement("canvas");
          canvas.width = w;
          canvas.height = h;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0, w, h);
          let dataUrl = "";
          try { dataUrl = canvas.toDataURL("image/jpeg", quality); } catch (err) { reject(err); return; }
          if (dataUrl.length > 1400000 && quality > 0.45) { quality -= 0.12; attempt(); return; }
          if (dataUrl.length > 1400000 && Math.max(w, h) > 640) { w = Math.round(w * 0.75); h = Math.round(h * 0.75); quality = 0.7; attempt(); return; }
          resolve(dataUrl);
        };
        attempt();
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("Could not read image")); };
      img.src = url;
    });
  }

  function renderChatImagePreview() {
    const box = els.chatImagePrev;
    if (!box) return;
    box.textContent = "";
    if (state.chatImage && state.chatImage.dataUrl) {
      box.hidden = false;
      const img = document.createElement("img");
      img.src = state.chatImage.dataUrl;
      img.alt = "Attached photo";
      img.className = "chat-img-preview";
      const info = el("span", "small muted", "Photo ready. It sends with your next chat message.");
      const remove = el("button", "secondary small", "Remove");
      remove.type = "button";
      remove.onclick = () => { state.chatImage = null; renderChatImagePreview(); };
      box.appendChild(img);
      box.appendChild(info);
      box.appendChild(remove);
      return;
    }
    if (state.chatFile) {
      box.hidden = false;
      const f = state.chatFile;
      const info = el("span", "small muted", "File ready: ");
      info.appendChild(el("strong", "", "📎 " + (f.name || "file")));
      info.appendChild(document.createTextNode(
        " (" + (f.kind === "pdf" ? "PDF" : "text") + ", " + Math.max(1, Math.round((f.size || 0) / 1024)) +
        " KB). It sends with your next chat message."
      ));
      const remove = el("button", "secondary small", "Remove");
      remove.type = "button";
      remove.onclick = () => { state.chatFile = null; renderChatImagePreview(); };
      box.appendChild(info);
      box.appendChild(remove);
      return;
    }
    box.hidden = true;
  }

  const CHAT_TEXT_EXT = /\.(txt|md|markdown|csv|tsv|json|log|xml|ya?ml|html?|css|m?js|cjs|jsx|tsx?|py|java|c|h|cpp|hpp|cs|go|rs|rb|php|sh|bash|sql|ini|cfg|conf|toml|srt|vtt)$/i;

  function chatAttachmentKind(file) {
    const name = String((file && file.name) || "");
    const mime = String((file && file.type) || "").toLowerCase();
    if (mime.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp)$/i.test(name)) return "image";
    if (mime === "application/pdf" || /\.pdf$/i.test(name)) return "pdf";
    if (mime.startsWith("text/") || /^application\/(json|xml|x-yaml|javascript|x-sh)/.test(mime) || CHAT_TEXT_EXT.test(name)) return "text";
    return "";
  }

  function readFileAsDataURL(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Could not read file"));
      reader.readAsDataURL(file);
    });
  }

  async function handleChatImageFile(file) {
    if (!file) return;
    try {
      const dataUrl = await compressImageFile(file);
      state.chatFile = null;
      state.chatImage = { dataUrl };
      renderChatImagePreview();
      toast("Photo attached. Send it with your message.");
    } catch (err) {
      toast("Could not attach photo: " + String(err && err.message ? err.message : err));
    }
  }

  async function handleChatFile(file) {
    if (!file) return;
    const kind = chatAttachmentKind(file);
    if (kind === "image") { await handleChatImageFile(file); return; }
    try {
      if (kind === "pdf") {
        if (file.size > 4000000) throw new Error("PDF is larger than 4 MB");
        const dataUrl = await readFileAsDataURL(file);
        const comma = dataUrl.indexOf(",");
        const base64 = comma >= 0 ? dataUrl.slice(comma + 1) : "";
        if (!base64) throw new Error("Could not read the PDF");
        state.chatImage = null;
        state.chatFile = { kind: "pdf", name: file.name || "file.pdf", mime: "application/pdf", size: file.size || 0, base64: base64 };
      } else if (kind === "text") {
        if (file.size > 600000) throw new Error("Text file is too large (max 600 KB)");
        const text = await file.text();
        if (text.includes("\u0000")) throw new Error("This file looks like a binary file");
        if (text.length > 150000) throw new Error("Text file is too large (max 150,000 characters)");
        state.chatImage = null;
        state.chatFile = { kind: "text", name: file.name || "file.txt", mime: file.type || "text/plain", size: file.size || text.length, text: text };
      } else {
        throw new Error("This file type is not supported yet. Use text, CSV, JSON, code, PDF or an image.");
      }
      renderChatImagePreview();
      toast("File attached. Send it with your message.");
    } catch (err) {
      toast("Could not attach file: " + String(err && err.message ? err.message : err));
    }
  }

  async function uploadChatImage(dataUrl) {
    const secret = getSecret();
    if (!secret) throw new Error("Save the relay secret first.");
    const res = await fetchWithTimeout(RELAY_URL + "/chat/image", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
      body: JSON.stringify({ data: dataUrl }),
    }, 45000);
    let bodyText = "";
    try { bodyText = await res.text(); } catch (_) {}
    let data = {};
    try { data = bodyText ? JSON.parse(bodyText) : {}; } catch (_) {}
    if (!res.ok) throw new Error(data.detail || bodyText || ("HTTP " + res.status));
    if (!data.upload_key) throw new Error("No upload key returned");
    return data.upload_key;
  }

  async function uploadChatFile(file) {
    const secret = getSecret();
    if (!secret) throw new Error("Save the relay secret first.");
    const payload = {
      name: file.name || "file",
      mime: file.mime || "text/plain",
      kind: file.kind,
    };
    if (file.kind === "pdf") payload.base64 = file.base64 || "";
    else payload.text = file.text || "";
    const res = await fetchWithTimeout(RELAY_URL + "/chat/file", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
      body: JSON.stringify(payload),
    }, 60000);
    let bodyText = "";
    try { bodyText = await res.text(); } catch (_) {}
    let data = {};
    try { data = bodyText ? JSON.parse(bodyText) : {}; } catch (_) {}
    if (!res.ok) throw new Error(data.detail || bodyText || ("HTTP " + res.status));
    if (!data.upload_key) throw new Error("No upload key returned");
    return data.upload_key;
  }

  function renderMemory() {
    const box = els.memoryList;
    if (!box) return;
    box.textContent = "";
    const items = Array.isArray(state.memory) ? state.memory : null;
    if (!items) {
      const locked = !getSecret();
      box.appendChild(emptyState(locked ? "i-lock" : "i-shield", locked ? "Memory is locked" : "Loading memory",
        locked ? "Log in or save the relay secret to use memory." : "Saved facts appear here.", true));
      return;
    }
    if (!items.length) {
      box.appendChild(emptyState("i-sparkles", "Nothing saved yet", "The AI saves facts when you tell it something lasting.", true));
      return;
    }
    items.forEach((fact, index) => {
      const row = el("div", "item memory-item");
      row.appendChild(el("span", "memory-text", fact));
      const del = el("button", "secondary small memory-del", "\u00d7");
      del.type = "button";
      del.title = "Forget this";
      del.setAttribute("aria-label", "Forget memory: " + short(fact, 40));
      del.onclick = () => saveMemoryItems(items.filter((_, i) => i !== index), "Forgot one memory.");
      row.appendChild(del);
      box.appendChild(row);
    });
  }

  async function loadMemory() {
    const secret = getSecret();
    if (!secret) { state.memory = null; renderMemory(); return; }
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/memory", {
        headers: { "Authorization": "Bearer " + secret },
      }, 12000);
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      state.memory = Array.isArray(data.items) ? data.items : [];
      renderMemory();
    } catch (err) {
      state.memory = [];
      renderMemory();
      log("Memory load failed: " + String(err && err.message ? err.message : err));
    }
  }

  async function saveMemoryItems(items, note) {
    const secret = getSecret();
    if (!secret) { toast("Save the relay secret first."); return; }
    try {
      const res = await fetchWithTimeout(RELAY_URL + "/memory", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + secret },
        body: JSON.stringify({ items }),
      }, 15000);
      let bodyText = "";
      try { bodyText = await res.text(); } catch (_) {}
      let data = {};
      try { data = bodyText ? JSON.parse(bodyText) : {}; } catch (_) {}
      if (!res.ok) throw new Error(data.detail || bodyText || ("HTTP " + res.status));
      state.memory = Array.isArray(data.items) ? data.items : items;
      renderMemory();
      if (note) toast(note);
    } catch (err) {
      toast("Memory save failed: " + String(err && err.message ? err.message : err));
    }
  }

  let chatSendingPhoto = false;
  els.sendChat.onclick = async () => {
    if (chatSendingPhoto) return;
    const input = els.chatInput;
    const text = input.value.trim();
    const hasImage = !!(state.chatImage && state.chatImage.dataUrl);
    const hasFile = !!(state.chatFile && (state.chatFile.kind === "pdf" ? state.chatFile.base64 : state.chatFile.text));
    if (!text && !hasImage && !hasFile) return;
    let uploadKey = "";
    if (hasImage || hasFile) {
      chatSendingPhoto = true;
      const oldLabel = els.sendChat.textContent;
      els.sendChat.disabled = true;
      els.sendChat.textContent = hasImage ? "Uploading photo..." : "Uploading file...";
      try {
        uploadKey = hasImage ? await uploadChatImage(state.chatImage.dataUrl) : await uploadChatFile(state.chatFile);
      } catch (err) {
        toast((hasImage ? "Photo" : "File") + " upload failed: " + String(err && err.message ? err.message : err));
        chatSendingPhoto = false;
        els.sendChat.disabled = false;
        els.sendChat.textContent = oldLabel;
        return;
      }
      chatSendingPhoto = false;
      els.sendChat.disabled = false;
      els.sendChat.textContent = oldLabel;
    }
    const fileName = state.chatFile ? (state.chatFile.name || "file") : "";
    const message = text || (hasFile ? "Read this file and tell me about it." : "Look at this image and tell me what you see.");
    enqueue("chat", message, uploadKey ? { upload_key: uploadKey, has_image: hasImage, has_file: hasFile, file_name: fileName } : {});
    input.value = "";
    if (hasImage) { state.chatImage = null; renderChatImagePreview(); }
    if (hasFile) { state.chatFile = null; renderChatImagePreview(); }
  };
  if (els.chatImage) {
    els.chatImage.addEventListener("change", async () => {
      const file = els.chatImage.files && els.chatImage.files[0];
      els.chatImage.value = "";
      await handleChatImageFile(file);
    });
  }
  if (els.chatFile) {
    els.chatFile.addEventListener("change", async () => {
      const file = els.chatFile.files && els.chatFile.files[0];
      els.chatFile.value = "";
      await handleChatFile(file);
    });
  }
  if (els.chatInput) {
    els.chatInput.addEventListener("paste", (e) => {
      const cd = e.clipboardData;
      if (!cd) return;
      let file = null;
      if (cd.files && cd.files.length) {
        for (const f of cd.files) { if (/^image\//i.test(f.type || "")) { file = f; break; } }
      }
      if (!file && cd.items) {
        for (const it of cd.items) {
          if (it.kind === "file" && /^image\//i.test(it.type || "")) { file = it.getAsFile(); break; }
        }
      }
      if (file) { e.preventDefault(); handleChatImageFile(file); }
    });
    els.chatInput.addEventListener("dragover", (e) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) e.preventDefault();
    });
    els.chatInput.addEventListener("drop", (e) => {
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (!file) return;
      e.preventDefault();
      handleChatFile(file);
    });
  }
  if (els.addMemory) {
    els.addMemory.onclick = () => {
      const input = els.memoryInput;
      const text = (input.value || "").trim();
      if (!text) return;
      const items = Array.isArray(state.memory) ? state.memory.slice() : [];
      items.push(text);
      input.value = "";
      saveMemoryItems(items.slice(-60), "Memory added.");
    };
  }
  if (els.memoryInput) {
    els.memoryInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); if (els.addMemory) els.addMemory.click(); }
    });
  }
  if (els.clearMemory) {
    els.clearMemory.onclick = () => {
      if (!Array.isArray(state.memory) || !state.memory.length) return;
      if (!window.confirm("Clear all saved memory?")) return;
      saveMemoryItems([], "Memory cleared.");
    };
  }
  if (els.refreshMemory) els.refreshMemory.onclick = () => loadMemory();
  window.addEventListener("af-auth", () => { state.memory = null; renderMemory(); });
  if (els.newChat) {
    els.newChat.onclick = () => {
      state.threadId = newThreadId();
      localStorage.setItem(STORE.thread, state.threadId);
      state.threads.unshift({ id: state.threadId, title: "New chat", updated_at: new Date().toISOString() });
      saveThreads();
      state.latestReply = "";
      renderThreadOptions();
      renderChat();
      toast("New chat started.");
    };
  }
  if (els.deleteChat) els.deleteChat.onclick = () => { deleteChat(state.threadId); };
  if (els.chatThreadSelect) {
    els.chatThreadSelect.onchange = () => {
      const value = els.chatThreadSelect.value;
      if (!value) return;
      state.threadId = value;
      localStorage.setItem(STORE.thread, value);
      state.latestReply = "";
      renderChat();
    };
  }
  els.chatInput.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    // Plain Enter adds a new line; Ctrl/Cmd+Enter sends. No accidental sends.
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      els.sendChat.click();
    }
  });

  els.clearDone.onclick = () => {
    state.queue = state.queue.filter((it) => it.state !== "done");
    saveQueue();
    renderAll();
  };
  els.refreshStatus.onclick = () => { refreshStatus(); };

  els.tabProjects.onclick = () => selectTab("projects");
  els.tabChat.onclick = () => selectTab("chat");
  els.tabPlan.onclick = () => selectTab("plan");

  els.sendPlan.onclick = () => {
    const text = els.planInput.value.trim();
    if (!text) return;
    if (voice.sendTimer) { clearTimeout(voice.sendTimer); voice.sendTimer = null; }
    voice.baseText = "";
    els.planInput.value = "";
    sendPlanText(text);
    if (!voice.live) voice.waitingReply = false;
  };
  els.planInput.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    // Plain Enter adds a new line; Ctrl/Cmd+Enter sends. No accidental sends.
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      els.sendPlan.click();
    }
  });
  els.newPlan.onclick = startNewPlan;
  els.exportPlan.onclick = () => exportPlan(state.planId);
  if (els.exportPlanPdf) els.exportPlanPdf.onclick = () => exportPlanPdf(state.planId);
  if (els.planModeDev) els.planModeDev.onclick = () => switchPlanKind("development");
  if (els.planModeGeneral) els.planModeGeneral.onclick = () => switchPlanKind("general");
  if (els.planUpload) {
    els.planUpload.addEventListener("change", async () => {
      const chosen = els.planUpload.files;
      await uploadPlanFiles(chosen);
      els.planUpload.value = "";
    });
  }
  els.micBtn.onclick = () => {
    if (voice.listening) stopListening();
    else startListening(false);
  };
  els.liveBtn.onclick = () => {
    voice.live = !voice.live;
    localStorage.setItem(STORE.live, voice.live ? "1" : "0");
    if (voice.live) {
      if (!voice.enabled) {
        voice.enabled = true;
        localStorage.setItem(STORE.voice, "1");
      }
      if (!speechSupported()) toast("Speech output is not supported in this browser.");
      if (!voice.listening && !voice.waitingReply) startListening(true);
      setVoiceStatus("Live talk on. Speak now.");
    } else {
      stopListening();
      voice.waitingReply = false;
      setVoiceStatus("");
    }
    updateVoiceButtons();
  };
  els.voiceBtn.onclick = () => {
    voice.enabled = !voice.enabled;
    localStorage.setItem(STORE.voice, voice.enabled ? "1" : "0");
    if (!voice.enabled) {
      voice.live = false;
      localStorage.setItem(STORE.live, "0");
      stopListening();
      voice.waitingReply = false;
      stopSpeech();
      setVoiceStatus("");
    }
    updateVoiceButtons();
  };

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = atob(base64);
    return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
  }

  els.enablePush.onclick = async () => {
    if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
      els.pushBox.textContent = "Push is not supported in this browser.";
      return;
    }
    try {
      const reg = await navigator.serviceWorker.register("./sw.js");
      const ready = await navigator.serviceWorker.ready;
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        els.pushBox.textContent = "Push permission denied.";
        return;
      }
      let sub;
      try {
        sub = await (reg.pushManager || ready.pushManager).subscribe({
          userVisibleOnly: true,
          applicationServerKey: VAPID_PUBLIC_KEY,
        });
      } catch (_) {
        sub = await (reg.pushManager || ready.pushManager).subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(VAPID_PUBLIC_KEY),
        });
      }
      const text = JSON.stringify(sub);
      els.pushBox.textContent = "Copy this into Render env PUSH_SUB_JSON: " + text;
      log("Push subscription ready. Copy it from the Push box into Render env PUSH_SUB_JSON.");
    } catch (err) {
      els.pushBox.textContent = "Push setup failed: " + String(err.message || err);
    }
  };

  // ---------------------------------------------------------------- shell UI

  let drawerReturnFocus = null;
  let paletteReturnFocus = null;
  let shortcutsReturnFocus = null;
  let paletteIndex = 0;
  let paletteResults = [];

  function openSettings(section) {
    const drawer = els.settingsDrawer;
    if (!drawer) return;
    drawerReturnFocus = document.activeElement;
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    if (els.settingsBackdrop) els.settingsBackdrop.classList.add("open");
    document.body.classList.add("drawer-open");
    // Opening from the profile button shows the drawer from the top (Appearance first).
    // Named sections jump straight to their card.
    let target = section ? els.settingsConnection : null;
    if (section === "appearance") target = els.settingsAppearance;
    else if (section === "account") target = els.settingsAccount;
    else if (section === "notifications") target = els.settingsNotifications;
    else if (section === "log") {
      target = document.querySelector(".log-details");
      if (target) target.open = true;
    }
    const drawerBody = drawer.querySelector(".drawer-body");
    if (drawerBody) {
      if (!section || !target) {
        drawerBody.scrollTop = 0;
      } else {
        // Scroll only the drawer body; scrollIntoView also moves ancestors and
        // can tuck the card under the fixed drawer header.
        const bodyRect = drawerBody.getBoundingClientRect();
        const targetRect = target.getBoundingClientRect();
        drawerBody.scrollTop = Math.max(0, drawerBody.scrollTop + targetRect.top - bodyRect.top - 16);
      }
    }
    if (els.closeSettings) setTimeout(() => { try { els.closeSettings.focus(); } catch (_) {} }, 40);
  }

  function closeSettings(refocus) {
    const drawer = els.settingsDrawer;
    if (!drawer || !drawer.classList.contains("open")) return;
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    if (els.settingsBackdrop) els.settingsBackdrop.classList.remove("open");
    document.body.classList.remove("drawer-open");
    if (refocus !== false && drawerReturnFocus && typeof drawerReturnFocus.focus === "function") {
      try { drawerReturnFocus.focus(); } catch (_) {}
    }
    drawerReturnFocus = null;
  }

  function openShortcuts() {
    if (!els.shortcutsBackdrop) return;
    closePalette(false);
    shortcutsReturnFocus = document.activeElement;
    els.shortcutsBackdrop.hidden = false;
    setTimeout(() => { try { if (els.closeShortcuts) els.closeShortcuts.focus(); } catch (_) {} }, 30);
  }

  function closeShortcuts(refocus) {
    if (!els.shortcutsBackdrop || els.shortcutsBackdrop.hidden) return;
    els.shortcutsBackdrop.hidden = true;
    if (refocus !== false && shortcutsReturnFocus && typeof shortcutsReturnFocus.focus === "function") {
      try { shortcutsReturnFocus.focus(); } catch (_) {}
    }
    shortcutsReturnFocus = null;
  }

  function paletteCommands() {
    const light = document.documentElement.getAttribute("data-theme") === "light";
    const focusLater = (node) => { setTimeout(() => { try { if (node) node.focus(); } catch (_) {} }, 80); };
    return [
      { id: "go-projects", title: "Go to Projects", desc: "Task queue, active run and recent briefs", icon: "i-grid", hint: "Projects", keywords: "home dashboard queue tasks", run: () => selectTab("projects") },
      { id: "go-chat", title: "Go to Quick chat", desc: "Ask, search, create images, videos and documents", icon: "i-chat", hint: "Chat", keywords: "ask assistant messages", run: () => selectTab("chat") },
      { id: "go-plan", title: "Go to Plan", desc: "Shape an idea with your architect", icon: "i-plan", hint: "Plan", keywords: "architect blueprint project", run: () => selectTab("plan") },
      { id: "new-chat", title: "Start a new chat", desc: "Open a fresh thread ready for a question", icon: "i-plus", hint: "Action", keywords: "thread reset clear", run: () => { selectTab("chat"); if (els.newChat) els.newChat.click(); focusLater(els.chatInput); } },
      { id: "delete-chat", title: "Delete current chat", desc: "Remove this chat's messages and saved history", icon: "i-trash", hint: "Danger", keywords: "remove thread clear history conversation", run: () => { selectTab("chat"); deleteChat(state.threadId); } },
      { id: "new-plan", title: "Start a new plan", desc: "Begin a fresh plan with the current planner mode", icon: "i-sparkles", hint: "Action", keywords: "architect idea", run: () => { selectTab("plan"); startNewPlan(); focusLater(els.planInput); } },
      { id: "focus-project", title: "Focus project composer", desc: "Jump to the new project task box", icon: "i-rocket", hint: "Compose", keywords: "new task build app", run: () => { selectTab("projects"); focusLater(els.projectInput); } },
      { id: "focus-chat", title: "Focus chat composer", desc: "Start typing a message in Quick chat", icon: "i-paperclip", hint: "Compose", keywords: "message prompt input", run: () => { selectTab("chat"); focusLater(els.chatInput); } },
      { id: "focus-plan", title: "Focus plan composer", desc: "Describe your plan to the architect", icon: "i-mic", hint: "Compose", keywords: "voice talk planner input", run: () => { selectTab("plan"); focusLater(els.planInput); } },
      { id: "toggle-theme", title: light ? "Switch to dark mode" : "Switch to light mode", desc: "Toggle the workspace color theme", icon: light ? "i-moon" : "i-sun", hint: "Theme", keywords: "appearance dark light color", run: () => { if (els.themeToggle) els.themeToggle.click(); } },
      { id: "theme-dark", title: "Use dark theme", desc: "Set the workspace to its low-light palette", icon: "i-moon", hint: "Theme", keywords: "appearance night color", run: () => { applyTheme("dark"); toast("Theme set to dark."); } },
      { id: "theme-light", title: "Use light theme", desc: "Set the workspace to its bright palette", icon: "i-sun", hint: "Theme", keywords: "appearance day color", run: () => { applyTheme("light"); toast("Theme set to light."); } },
      { id: "theme-system", title: "Match system theme", desc: "Follow this device's light or dark preference", icon: "i-monitor", hint: "Theme", keywords: "appearance auto device", run: () => { applyTheme("system"); toast("Theme follows your device."); } },
      { id: "open-appearance", title: "Open appearance settings", desc: "Choose dark, light or system theme", icon: "i-sun", hint: "Settings", keywords: "theme color dark light system", run: () => openSettings("appearance") },
      { id: "shortcuts", title: "Keyboard shortcuts", desc: "See every shortcut for navigation and composing", icon: "i-keyboard", hint: "Help", keywords: "keys help hotkeys", run: () => openShortcuts() },
      { id: "open-account", title: "Open account settings", desc: "Sign in, log out or manage token usage", icon: "i-user", hint: "Settings", keywords: "login profile user", run: () => openSettings("account") },
      { id: "open-connection", title: "Open relay connection", desc: "Save or update your relay secret", icon: "i-lock", hint: "Settings", keywords: "secret token save", run: () => openSettings("connection") },
      { id: "open-notifications", title: "Open push notifications", desc: "Enable push alerts for milestones and approvals", icon: "i-bell", hint: "Settings", keywords: "alerts push", run: () => openSettings("notifications") },
      { id: "open-log", title: "Open activity log", desc: "View the latest 60 workspace events", icon: "i-terminal", hint: "Settings", keywords: "events debug history", run: () => openSettings("log") },
      { id: "refresh", title: "Refresh relay status", desc: "Re-check the connection and active workflow runs", icon: "i-refresh", hint: "Action", keywords: "reload sync poll", run: () => { if (els.refreshStatus) els.refreshStatus.click(); } },
      { id: "clear-done", title: "Clear completed tasks", desc: "Remove finished items from the task queue", icon: "i-trash", hint: "Queue", keywords: "clean remove done", run: () => { if (els.clearDone) els.clearDone.click(); } },
    ];
  }

  function highlightPalette() {
    if (!els.paletteList) return;
    const nodes = Array.from(els.paletteList.querySelectorAll(".palette-item"));
    nodes.forEach((node, i) => {
      const active = i === paletteIndex;
      node.classList.toggle("active", active);
      node.setAttribute("aria-selected", String(active));
      if (active && node.scrollIntoView) {
        try { node.scrollIntoView({ block: "nearest" }); } catch (_) {}
      }
    });
  }

  function renderPalette() {
    if (!els.paletteList) return;
    const query = String((els.paletteInput && els.paletteInput.value) || "").trim().toLowerCase();
    const all = paletteCommands();
    paletteResults = all.filter((c) => !query || (c.title + " " + c.desc + " " + (c.keywords || "")).toLowerCase().includes(query));
    if (paletteIndex >= paletteResults.length) paletteIndex = 0;
    els.paletteList.textContent = "";
    if (!paletteResults.length) {
      els.paletteList.appendChild(el("div", "palette-empty", "No commands match \"" + query + "\"."));
      return;
    }
    paletteResults.forEach((cmd, i) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "palette-item" + (i === paletteIndex ? " active" : "");
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(i === paletteIndex));
      btn.tabIndex = -1;
      const icon = el("span", "palette-item-icon");
      icon.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#' + cmd.icon + '"></use></svg>';
      const copy = el("span", "palette-item-copy");
      copy.appendChild(el("strong", "", cmd.title));
      copy.appendChild(el("small", "", cmd.desc));
      btn.appendChild(icon);
      btn.appendChild(copy);
      btn.appendChild(el("span", "palette-item-hint", cmd.hint || ""));
      btn.addEventListener("mouseenter", () => { paletteIndex = i; highlightPalette(); });
      btn.addEventListener("click", () => runPaletteCommand(cmd));
      els.paletteList.appendChild(btn);
    });
  }

  function openPalette() {
    if (!els.paletteBackdrop) return;
    closeShortcuts(false);
    paletteReturnFocus = document.activeElement;
    els.paletteBackdrop.hidden = false;
    if (els.paletteInput) els.paletteInput.value = "";
    paletteIndex = 0;
    renderPalette();
    setTimeout(() => {
      try { if (els.paletteInput) { els.paletteInput.focus(); els.paletteInput.select(); } } catch (_) {}
    }, 20);
  }

  function closePalette(refocus) {
    if (!els.paletteBackdrop || els.paletteBackdrop.hidden) return;
    els.paletteBackdrop.hidden = true;
    if (refocus !== false && paletteReturnFocus && typeof paletteReturnFocus.focus === "function") {
      try { paletteReturnFocus.focus(); } catch (_) {}
    }
    paletteReturnFocus = null;
  }

  function runPaletteCommand(cmd) {
    if (!cmd) return;
    closePalette(false);
    try { cmd.run(); } catch (_) {}
  }

  function updateSidebarAccount() {
    const secret = (localStorage.getItem("relay_secret") || "").trim();
    const token = (localStorage.getItem("af_user_token") || "").trim();
    const storedName = (localStorage.getItem("af_user_name") || "").trim();
    const drawnNode = document.getElementById("accountName");
    const drawnName = drawnNode ? String(drawnNode.textContent || "").trim() : "";
    let display = "Account";
    let meta = "Sign in & settings";
    if (secret) { display = "Owner"; meta = "Relay secret saved"; }
    else if (token) { display = storedName || (drawnName && drawnName !== "User" ? drawnName : "") || "User"; meta = "Signed in"; }
    if (els.sideAccountName) els.sideAccountName.textContent = display;
    if (els.sideAccountMeta) els.sideAccountMeta.textContent = meta;
    const initial = (display || "A").trim().charAt(0).toUpperCase() || "A";
    if (els.sideAccountAvatar) els.sideAccountAvatar.textContent = initial;
    const drawerAvatar = document.getElementById("accountUserAvatar");
    if (drawerAvatar && token && !secret) drawerAvatar.textContent = initial;
  }

  function initShellUI() {
    document.querySelectorAll("[data-open-settings]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        openSettings(btn.getAttribute("data-open-settings") || "connection");
      });
    });
    if (els.closeSettings) els.closeSettings.addEventListener("click", () => closeSettings(true));
    if (els.settingsBackdrop) els.settingsBackdrop.addEventListener("click", () => closeSettings(true));
    document.querySelectorAll("[data-jump-tab]").forEach((btn) => {
      btn.addEventListener("click", () => selectTab(btn.getAttribute("data-jump-tab") || "projects"));
    });
    document.querySelectorAll(".mobile-nav-item[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => selectTab(btn.getAttribute("data-nav") || "projects"));
    });
    document.querySelectorAll("[data-quick]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const action = btn.getAttribute("data-quick");
        if (action === "new-chat") {
          selectTab("chat");
          if (els.newChat) els.newChat.click();
          setTimeout(() => { try { els.chatInput.focus(); } catch (_) {} }, 70);
        } else if (action === "new-plan") {
          selectTab("plan");
          startNewPlan();
          setTimeout(() => { try { els.planInput.focus(); } catch (_) {} }, 70);
        }
      });
    });
    document.querySelectorAll("[data-open-palette]").forEach((btn) => {
      btn.addEventListener("click", openPalette);
    });
    document.querySelectorAll("[data-open-shortcuts]").forEach((btn) => {
      btn.addEventListener("click", openShortcuts);
    });
    if (els.shortcutsBackdrop) {
      els.shortcutsBackdrop.addEventListener("click", (e) => { if (e.target === els.shortcutsBackdrop) closeShortcuts(true); });
    }
    if (els.closeShortcuts) els.closeShortcuts.addEventListener("click", () => closeShortcuts(true));
    if (els.closeShortcutsBtn) els.closeShortcutsBtn.addEventListener("click", () => closeShortcuts(true));
    [els.projectInput, els.chatInput, els.planInput].forEach((node) => {
      if (!node) return;
      node.addEventListener("input", () => autoGrow(node));
      autoGrow(node);
    });
    if (els.chatLog) els.chatLog.addEventListener("scroll", updateChatJump, { passive: true });
    if (els.chatJumpBtn) {
      els.chatJumpBtn.addEventListener("click", () => {
        const box = els.chatLog;
        if (!box) return;
        try { box.scrollTo({ top: box.scrollHeight, behavior: "smooth" }); } catch (_) { box.scrollTop = box.scrollHeight; }
        updateChatJump();
      });
    }
    if (els.paletteBackdrop) {
      els.paletteBackdrop.addEventListener("click", (e) => { if (e.target === els.paletteBackdrop) closePalette(true); });
    }
    if (els.paletteInput) {
      els.paletteInput.addEventListener("input", () => { paletteIndex = 0; renderPalette(); });
      els.paletteInput.addEventListener("keydown", (e) => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === "ArrowDown") {
          e.preventDefault();
          if (paletteResults.length) { paletteIndex = (paletteIndex + 1) % paletteResults.length; highlightPalette(); }
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          if (paletteResults.length) { paletteIndex = (paletteIndex - 1 + paletteResults.length) % paletteResults.length; highlightPalette(); }
        } else if (e.key === "Enter") {
          e.preventDefault();
          runPaletteCommand(paletteResults[paletteIndex]);
        } else if (e.key === "Escape") {
          e.preventDefault();
          closePalette(true);
        } else if (e.key === "Tab") {
          e.preventDefault();
        }
      });
    }
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && String(e.key || "").toLowerCase() === "k") {
        e.preventDefault();
        if (els.paletteBackdrop && !els.paletteBackdrop.hidden) closePalette(true);
        else openPalette();
        return;
      }
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        const digit = e.code === "Digit1" || e.code === "Numpad1" ? "projects"
          : e.code === "Digit2" || e.code === "Numpad2" ? "chat"
          : e.code === "Digit3" || e.code === "Numpad3" ? "plan" : "";
        if (digit) {
          e.preventDefault();
          selectTab(digit);
          return;
        }
      }
      if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const target = e.target;
        const tag = target && target.tagName ? String(target.tagName).toLowerCase() : "";
        const typing = tag === "input" || tag === "textarea" || tag === "select" || (target && target.isContentEditable);
        if (!typing) {
          e.preventDefault();
          if (els.shortcutsBackdrop && !els.shortcutsBackdrop.hidden) closeShortcuts(true);
          else openShortcuts();
          return;
        }
      }
      if (e.key === "Escape") {
        if (els.paletteBackdrop && !els.paletteBackdrop.hidden) { closePalette(true); return; }
        if (els.shortcutsBackdrop && !els.shortcutsBackdrop.hidden) { closeShortcuts(true); return; }
        if (els.settingsDrawer && els.settingsDrawer.classList.contains("open")) closeSettings(true);
      }
    });
    window.addEventListener("af-auth", updateSidebarAccount);
    window.addEventListener("storage", updateSidebarAccount);
    const accNameEl = document.getElementById("accountName");
    if (accNameEl && window.MutationObserver) {
      try {
        new MutationObserver(updateSidebarAccount).observe(accNameEl, { childList: true, characterData: true, subtree: true });
      } catch (_) {}
    }
    updateSidebarAccount();
  }

  initShellUI();

  if ("serviceWorker" in navigator) {
    const hadController = !!navigator.serviceWorker.controller;
    let reloadedForUpdate = false;
    navigator.serviceWorker.register("./sw.js")
      .then((reg) => reg.update().catch(() => {}))
      .catch(() => {});
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!hadController || reloadedForUpdate) return;
      reloadedForUpdate = true;
      window.location.reload();
    });
  }

  // Adaptive poll: fast while work is active, slow when idle. Read-only; no
  // keep-alive for Render. schedulePoll() is safe to call from any handler.
  let pollTimer = null;
  function hasActiveWork() {
    return state.queue.some((it) => it.state === "queued" || it.state === "dispatched" || it.state === "running");
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    const delay = hasActiveWork() ? 2500 : 15000;
    pollTimer = setTimeout(() => {
      if (document.visibilityState !== "visible") {
        schedulePoll();
        return;
      }
      if (state.relayReady) {
        if (state.queue.some((it) => it.state === "queued")) flushQueue();
        // refreshStatus() calls schedulePoll() in its finally block, so polls
        // never overlap and the next delay uses the latest queue state.
        refreshStatus();
      } else {
        wakeRelay();
        schedulePoll();
      }
    }, delay);
  }

  function applyHashRoute() {
    const hash = (location.hash || "").replace(/^#/, "");
    if (hash.startsWith("plan-")) {
      const id = hash.slice(0, 60);
      if (/^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$/.test(id)) {
        const saved = savedPlans().find((p) => p.plan_id === id);
        if (saved) state.planKind = planKindOf(saved);
        state.planId = id;
        state.planIds[state.planKind] = id;
        savePlanIds();
      }
      selectTab("plan");
    } else if (hash.startsWith("chat")) {
      selectTab("chat");
    }
  }

  renderThreadOptions();
  renderAll();
  updateVoiceButtons();
  applyHashRoute();
  window.addEventListener("hashchange", applyHashRoute);
  wakeRelay();
  schedulePoll();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      if (state.relayReady) refreshStatus();
      else wakeRelay();
    }
  });
})();
