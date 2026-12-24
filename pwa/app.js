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
    voice: "af_voice_on",
    live: "af_live_on",
    targetRepo: "af_target_repo",
    uploadKey: "af_upload_key",
    uploadNames: "af_upload_names",
  };
  const QUEUE_LIMIT = 60;
  const STATES = ["queued", "dispatched", "running", "needs-approval", "done"];

  const state = {
    relayReady: false,
    status: null,
    queue: loadJson(STORE.queue, []),
    threadId: localStorage.getItem(STORE.thread) || newThreadId(),
    planId: localStorage.getItem(STORE.planId) || newPlanId(),
    sending: false,
    statusErrors: [],
    uploadKey: localStorage.getItem(STORE.uploadKey) || "",
    uploadNames: loadJson(STORE.uploadNames, []),
  };
  if (!Array.isArray(state.queue)) state.queue = [];
  if (!Array.isArray(state.uploadNames)) state.uploadNames = [];
  localStorage.setItem(STORE.thread, state.threadId);
  localStorage.setItem(STORE.planId, state.planId);

  const $ = (id) => document.getElementById(id);
  const els = {
    status: $("status"), statusText: $("statusText"), secret: $("secret"), saveSecret: $("saveSecret"),
    enablePush: $("enablePush"), tabProjects: $("tabProjects"), tabChat: $("tabChat"), tabPlan: $("tabPlan"),
    viewProjects: $("viewProjects"), viewChat: $("viewChat"), viewPlan: $("viewPlan"), activeRun: $("activeRun"),
    checkpointStep: $("checkpointStep"), briefs: $("briefs"), queueList: $("queueList"),
    clearDone: $("clearDone"), refreshStatus: $("refreshStatus"), projectInput: $("projectInput"),
    sendProject: $("sendProject"), threadLabel: $("threadLabel"), chatLog: $("chatLog"),
    chatInput: $("chatInput"), sendChat: $("sendChat"), chatQueue: $("chatQueue"),
    planLabel: $("planLabel"), planLog: $("planLog"), planInput: $("planInput"),
    sendPlan: $("sendPlan"), newPlan: $("newPlan"), exportPlan: $("exportPlan"),
    planList: $("planList"), planQueue: $("planQueue"), voiceStatus: $("voiceStatus"),
    planUpload: $("planUpload"), planUploads: $("planUploads"),
    micBtn: $("micBtn"), liveBtn: $("liveBtn"), voiceBtn: $("voiceBtn"),
    pushBox: $("pushBox"), log: $("log"), toast: $("toast"), targetRepo: $("targetRepo"),
    themeToggle: $("themeToggle"),
    projectUpload: $("projectUpload"), projectUploads: $("projectUploads"),
    clearProjectUploads: $("clearProjectUploads"), newRepoName: $("newRepoName"),
  };
  function updateNewRepoField() {
    if (!els.newRepoName || !els.targetRepo) return;
    els.newRepoName.style.display = els.targetRepo.value === "new" ? "" : "none";
  }
  function applyTheme(theme) {
    const isLight = theme === "light";
    document.documentElement.setAttribute("data-theme", isLight ? "light" : "dark");
    try { localStorage.setItem("af_theme", isLight ? "light" : "dark"); } catch (_) {}
    if (els.themeToggle) els.themeToggle.textContent = isLight ? "Dark mode" : "Light mode";
  }
  applyTheme(localStorage.getItem("af_theme") || "dark");
  if (els.themeToggle) {
    els.themeToggle.addEventListener("click", () => {
      const now = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
      applyTheme(now);
    });
  }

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

  function appendReplyBubble(bubble, text, mode) {
    const parsed = parseReplyOptions(text);
    bubble.appendChild(el("div", "", parsed.body));
    if (!parsed.options.length) return;
    bubble.appendChild(quizNode(parsed.options, (choice) => {
      if (mode === "plan") sendPlanText(choice);
      else enqueue("chat", choice);
    }));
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
    const item = {
      id: newClientMsgId(),
      mode,
      thread_id: thread,
      plan_id: planId,
      upload_key: opts.upload_key || (mode === "project" ? state.uploadKey : ""),
      target_repo: opts.target_repo || (els.targetRepo ? els.targetRepo.value : ""),
      repo_name: opts.repo_name || (mode === "project" && els.targetRepo && els.targetRepo.value === "new" && els.newRepoName ? els.newRepoName.value.trim() : ""),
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
            next.upload_key ? { upload_key: next.upload_key } : {},
            next.target_repo ? { target_repo: next.target_repo } : {},
            next.repo_name ? { new_repo: next.repo_name } : {}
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
    const replies = Array.isArray(status.replies) ? status.replies : [];
    const checkpoints = Array.isArray(status.checkpoints) ? status.checkpoints : [];
    const runs = Array.isArray(status.runs) ? status.runs : [];
    let changed = false;
    const activityMap = (status && status.activity) || {};
    // Show the user's projects saved on the server, even on a new browser or device.
    for (const cp of checkpoints.slice().reverse()) {
      if (!cp || !cp.task_id) continue;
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
      const empty = el("div", "empty", state.status ? "No workflow runs yet." : "Loading status...");
      box.appendChild(empty);
      return;
    }
    const row = el("div", "row between");
    row.appendChild(el("strong", "", run.name || "Workflow"));
    const st = run.status === "completed" ? (run.conclusion || "completed") : (run.status || "unknown");
    row.appendChild(el("span", "badge " + (st === "success" ? "done" : st === "failure" ? "needs-approval" : "running"), st));
    box.appendChild(row);
    if (run.display_title) box.appendChild(el("div", "small muted", short(run.display_title, 100)));
    const meta = el("div", "small muted", [run.event, run.branch, fmtTime(run.updated_at || run.created_at)].filter(Boolean).join(" · "));
    meta.style.marginTop = "4px";
    box.appendChild(meta);
    const viewBtn = el("button", "secondary small", "View run details");
    viewBtn.type = "button";
    viewBtn.style.marginTop = "6px";
    viewBtn.onclick = () => openLocalViewer({
      title: run.name || "Workflow run",
      subtitle: [st, run.event, run.branch, fmtTime(run.updated_at || run.created_at)].filter(Boolean).join(" · "),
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
    box.appendChild(viewBtn);
  }

  function renderCheckpoint() {
    const box = els.checkpointStep;
    box.textContent = "";
    const cp = (state.status && (state.status.active_checkpoint || state.status.latest_checkpoint)) || null;
    if (!cp) {
      box.appendChild(el("div", "empty", "No checkpoint yet."));
      return;
    }
    const row = el("div", "row between");
    row.appendChild(el("strong", "mono", cp.task_id));
    row.appendChild(badge(cp.status === "blocked" ? "needs-approval" : cp.status === "done" ? "done" : "running"));
    box.appendChild(row);
    const kv = el("div", "kv");
    kv.style.marginTop = "8px";
    const pairs = [
      ["Phase", cp.phase || "-"],
      ["Step", cp.current_step || (cp.remaining_steps ? cp.remaining_steps + " remaining" : "all steps completed")],
      ["Progress", String(cp.completed_steps || 0) + " done · " + String(cp.remaining_steps || 0) + " left"],
      ["Updated", fmtTime(cp.updated_at) || "-"],
    ];
    if (cp.last_failure && cp.last_failure.message) pairs.push(["Note", ofMessage(cp.last_failure)]);
    for (const [k, v] of pairs) {
      kv.appendChild(el("div", "", k));
      kv.appendChild(el("div", "", String(v)));
    }
    box.appendChild(kv);
    if (Array.isArray(cp.subagents) && cp.subagents.length) {
      const sub = el("div", "small muted", "Subagents: " + cp.subagents.map((s) =>
        (s.name || "agent") + " (" + (s.done || 0) + "/" + (s.total || 0) + ", " + (s.status || "pending") + ")"
      ).join(" · "));
      sub.style.marginTop = "8px";
      box.appendChild(sub);
    }
    const doneList = Array.isArray(cp.completed_steps_list) ? cp.completed_steps_list : [];
    if (doneList.length) {
      const dl = el("div", "small muted");
      dl.style.marginTop = "8px";
      dl.style.whiteSpace = "pre-line";
      dl.textContent = "Done steps:\n" + doneList.map((s, i) => (i + 1) + ". " + s).join("\n");
      box.appendChild(dl);
    }
    const cpActs = Array.isArray((state.status.activity || {})[cp.task_id]) ? state.status.activity[cp.task_id] : [];
    if (cpActs.length) {
      const feed = el("div", "small muted");
      feed.style.marginTop = "8px";
      feed.style.paddingLeft = "8px";
      feed.style.borderLeft = "2px solid rgba(120,160,255,0.35)";
      feed.style.whiteSpace = "pre-line";
      feed.textContent = cpActs.slice(-12).map((a) =>
        (fmtTime(a.at) || "") + " · " + (a.event || "update") + (a.detail ? " — " + a.detail : "")
      ).join("\n");
      box.appendChild(feed);
    }
    const monLink = document.createElement("a");
    monLink.href = "./monitor.html?task=" + encodeURIComponent(cp.task_id);
    monLink.target = "_blank";
    monLink.rel = "noopener";
    monLink.className = "small";
    monLink.textContent = "Open full project monitor";
    monLink.style.display = "inline-block";
    monLink.style.marginTop = "8px";
    box.appendChild(monLink);
    if (cp.command) box.appendChild(el("div", "small muted", short(cp.command, 160)));
  }

  function renderBriefs() {
    const box = els.briefs;
    box.textContent = "";
    const briefs = (state.status && state.status.briefs) || [];
    if (!briefs.length) {
      box.appendChild(el("div", "empty", "No briefs yet."));
      return;
    }
    for (const b of briefs.slice(0, 10)) {
      const item = el("div", "item");
      const head = el("div", "head");
      head.appendChild(el("strong", "", short(b.title || "Update", 70)));
      head.appendChild(el("span", "small muted", fmtTime(b.at)));
      item.appendChild(head);
      if (b.body) item.appendChild(el("div", "body small muted", short(b.body, 240)));
      const liveUrl = typeof b.live_url === "string" && /^https:\/\//.test(b.live_url) ? b.live_url : "";
      if (liveUrl) {
        const link = document.createElement("a");
        link.href = liveUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.className = "small";
        link.textContent = "Open website: " + liveUrl;
        link.style.display = "inline-block";
        link.style.marginTop = "6px";
        link.style.marginRight = "10px";
        item.appendChild(link);
      }
      const view = el("button", "secondary small", "View");
      view.type = "button";
      view.style.marginTop = "6px";
      view.onclick = () => openLocalViewer({
        title: b.title || "Update",
        subtitle: [b.kind || "", fmtTime(b.at)].filter(Boolean).join(" · "),
        text: String(b.body || ""),
      });
      item.appendChild(view);
      box.appendChild(item);
    }
  }

  function queueItemNode(item) {
    const node = el("div", "item");
    const head = el("div", "head");
    const left = el("span", "small");
    left.appendChild(badge(item.mode));
    const text = el("span", "muted", " " + fmtTime(item.created_at));
    left.appendChild(text);
    head.appendChild(left);
    head.appendChild(badge(item.state));
    node.appendChild(head);
    node.appendChild(el("div", "body", short(item.message, 220)));
    const meta = [];
    if (item.task_id) meta.push("task " + item.task_id);
    if (item.phase) meta.push("phase " + item.phase);
    if (item.checkpoint_summary) meta.push(short(item.checkpoint_summary, 140));
    if (item.error) meta.push(item.error);
    if (meta.length) node.appendChild(el("div", "small muted", short(meta.join(" · "), 260)));
    const detail = [];
    if (item.workflow_status) detail.push("GitHub runner: " + item.workflow_status);
    if (item.current_step) detail.push("Now: " + short(item.current_step, 140));
    if (item.phase && (item.completed_steps || item.remaining_steps)) {
      detail.push("Steps: " + String(item.completed_steps || 0) + " done, " + String(item.remaining_steps || 0) + " left");
    }
    if (detail.length) {
      const d = el("div", "small", detail.join("\n"));
      d.style.whiteSpace = "pre-line";
      d.style.marginTop = "4px";
      node.appendChild(d);
    }
    const acts = Array.isArray(item.activity) ? item.activity : [];
    if (acts.length) {
      const show = item.state === "done" ? acts.slice(-6) : acts.slice(-14);
      const feed = el("div", "small muted");
      feed.style.marginTop = "6px";
      feed.style.paddingLeft = "8px";
      feed.style.borderLeft = "2px solid rgba(120,160,255,0.35)";
      feed.style.whiteSpace = "pre-line";
      feed.textContent = show.map((a) =>
        (fmtTime(a.at) || "") + " · " + (a.event || "update") + (a.detail ? " — " + a.detail : "")
      ).join("\n");
      node.appendChild(feed);
    }
    if (item.state === "needs-approval" && item.mode === "project" && item.task_id) {
      const btn = el("button", "secondary small", "Approve task");
      btn.type = "button";
      btn.style.marginTop = "6px";
      btn.onclick = () => approveTask(item);
      node.appendChild(btn);
    }
    if (item.task_id) {
      const mon = el("button", "secondary small", "Monitor");
      mon.type = "button";
      mon.style.marginTop = "6px";
      mon.style.marginRight = "8px";
      mon.onclick = () => window.open("./monitor.html?task=" + encodeURIComponent(item.task_id), "_blank", "noopener");
      node.appendChild(mon);
    }
    if (item.state !== "done") {
      const del = el("button", "secondary small", item.task_id ? "Delete task" : "Remove from queue");
      del.type = "button";
      del.style.marginTop = "6px";
      if (item.task_id) del.style.marginLeft = "8px";
      del.onclick = () => cancelTask(item);
      node.appendChild(del);
    }
    return node;
  }

  async function cancelTask(item) {
    if (!item) return;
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
      box.appendChild(el("div", "empty", "Queue is empty. Send a task below."));
    } else {
      for (const item of items) box.appendChild(queueItemNode(item));
    }
    if (state.statusErrors && state.statusErrors.length) {
      box.appendChild(el("div", "small muted", state.statusErrors.join(" · ")));
    }
  }

  function chatItems() {
    return state.queue.filter((it) => it.mode === "chat" && it.thread_id === state.threadId);
  }

  function renderChat() {
    els.threadLabel.textContent = state.threadId;
    const logBox = els.chatLog;
    logBox.textContent = "";
    const replies = ((state.status && state.status.replies) || []).filter((r) => r.thread_id === state.threadId);
    const items = chatItems();
    const nodes = [];
    for (const item of items) {
      nodes.push({
        at: item.created_at,
        role: "user",
        text: item.message,
        state: item.state,
        error: item.error || "",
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
    nodes.sort((a, b) => new Date(a.at || 0) - new Date(b.at || 0));
    if (!nodes.length) {
      logBox.appendChild(el("div", "empty", "Ask a quick question. Chat does not chain jobs."));
    }
    for (const n of nodes) {
      const bubble = el("div", "bubble " + n.role);
      if (n.role === "assistant") appendReplyBubble(bubble, n.text, "chat");
      else bubble.appendChild(el("div", "", n.text));
      const meta = el("div", "meta");
      if (n.role === "user") {
        meta.appendChild(badge(n.state || "queued"));
        if (n.error) meta.appendChild(el("span", "", short(n.error, 80)));
      } else {
        if (!n.ok) meta.appendChild(el("span", "badge needs-approval", "unavailable"));
        if (n.model) meta.appendChild(el("span", "mono", short(n.model, 40)));
      }
      meta.appendChild(el("span", "", fmtTime(n.at)));
      bubble.appendChild(meta);
      logBox.appendChild(bubble);
    }
    // If a reply is matched by client id, make sure the matching user bubble is marked done.
    logBox.scrollTop = logBox.scrollHeight;

    const qbox = els.chatQueue;
    qbox.textContent = "";
    const chatQueue = items.slice().reverse();
    if (!chatQueue.length) {
      qbox.appendChild(el("div", "empty", "No chat messages queued."));
    } else {
      for (const item of chatQueue) qbox.appendChild(queueItemNode(item));
    }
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

  function renderSavedPlans() {
    const box = els.planList;
    box.textContent = "";
    const plans = savedPlans();
    if (!plans.length) {
      box.appendChild(el("div", "empty", "No saved plans yet. Send a plan message to save it."));
      return;
    }
    for (const p of plans) {
      const item = el("div", "item plan-item" + (p.plan_id === state.planId ? " active" : ""));
      const head = el("div", "head");
      head.appendChild(el("strong", "", short(p.goal || p.plan_id, 70)));
      const right = el("span", "row");
      right.appendChild(el("span", "badge done", "rev " + (p.rev || 1)));
      right.appendChild(el("span", "small muted", fmtTime(p.updated_at)));
      head.appendChild(right);
      item.appendChild(head);
      if (p.summary) item.appendChild(el("div", "body small muted", short(p.summary, 220)));
      if (Array.isArray(p.uploads) && p.uploads.length) {
        item.appendChild(el("div", "small muted", "Files: " + p.uploads.join(", ")));
      }
      const actions = el("div", "row");
      actions.style.marginTop = "8px";
      const open = el("button", "secondary small", p.plan_id === state.planId ? "Open (current)" : "Open");
      open.type = "button";
      open.onclick = () => setActivePlan(p.plan_id);
      actions.appendChild(open);
      const code = el("button", "small", "Start coding");
      code.type = "button";
      code.onclick = () => exportPlan(p.plan_id);
      actions.appendChild(code);
      const viewFile = el("button", "secondary small", "View file");
      viewFile.type = "button";
      viewFile.onclick = () => openPlanViewer(p.plan_id);
      actions.appendChild(viewFile);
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
    const payload = { plan_id: toWellFormedString(state.planId), files: [] };
    for (const f of files) {
      if (f.size > 10000000) {
        toast("File too large (max 10 MB): " + f.name);
        continue;
      }
      try {
        const text = await f.text();
        payload.files.push({ name: toWellFormedString(f.name), content: toWellFormedString(text.slice(0, 10000000)) });
      } catch (_) {
        toast("Could not read file: " + f.name);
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
    renderPlanUploads();
    const logBox = els.planLog;
    logBox.textContent = "";
    const nodes = planNodeList();
    if (!nodes.length) {
      logBox.appendChild(el("div", "empty", "Describe your project idea or the next change. The architect plans with you. Talk or type."));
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
      qbox.appendChild(el("div", "empty", "No plan messages queued."));
    } else {
      for (const item of items) qbox.appendChild(queueItemNode(item));
    }
    renderSavedPlans();
    updateVoiceButtons();
  }

  function setActivePlan(planId) {
    if (!planId) return;
    state.planId = planId;
    localStorage.setItem(STORE.planId, state.planId);
    voice.waitingReply = false;
    renderPlan();
    toast("Plan: " + planId);
  }

  function startNewPlan() {
    state.planId = newPlanId();
    localStorage.setItem(STORE.planId, state.planId);
    els.planInput.value = "";
    voice.waitingReply = false;
    renderPlan();
    toast("New plan started.");
    if (voice.live) startListening(true);
  }

  function exportPlan(planId) {
    const pid = planId || state.planId;
    const plan = savedPlans().find((p) => p.plan_id === pid);
    if (!plan) {
      toast("Send one plan message first so the plan is saved.");
      log("Export skipped: plan " + pid + " is not saved yet.");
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
    enqueue("plan", t, { thread_id: state.planId, plan_id: state.planId });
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
      if (f.size > 10000000) {
        toast("File too large (max 10 MB): " + f.name);
        continue;
      }
      try {
        const text = await f.text();
        payload.files.push({ name: toWellFormedString(f.name), content: toWellFormedString(text.slice(0, 10000000)) });
      } catch (_) {
        toast("Could not read file: " + f.name);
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
    els.saveSecret.textContent = localStorage.getItem(STORE.secret) ? "Saved" : "Save";
  }

  // ---------------------------------------------------------------- tabs

  function selectTab(name) {
    const tab = name === "chat" || name === "plan" ? name : "projects";
    els.tabChat.classList.toggle("active", tab === "chat");
    els.tabPlan.classList.toggle("active", tab === "plan");
    els.tabProjects.classList.toggle("active", tab === "projects");
    els.tabChat.setAttribute("aria-selected", String(tab === "chat"));
    els.tabPlan.setAttribute("aria-selected", String(tab === "plan"));
    els.tabProjects.setAttribute("aria-selected", String(tab === "projects"));
    els.viewChat.classList.toggle("active", tab === "chat");
    els.viewPlan.classList.toggle("active", tab === "plan");
    els.viewProjects.classList.toggle("active", tab === "projects");
    if (tab === "chat") renderChat();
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
    renderAll();
    refreshStatus();
    flushQueue();
  };

  els.sendProject.onclick = () => {
    const input = els.projectInput;
    if (!input.value.trim()) return;
    const target = els.targetRepo ? els.targetRepo.value : "";
    const repoName = els.newRepoName ? els.newRepoName.value.trim() : "";
    if (target === "new" && !repoName) {
      toast("Enter a name for the new repository.");
      return;
    }
    enqueue("project", input.value, { upload_key: state.uploadKey, target_repo: target, repo_name: target === "new" ? repoName : "" });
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

  els.sendChat.onclick = () => {
    const input = els.chatInput;
    if (!input.value.trim()) return;
    enqueue("chat", input.value);
    input.value = "";
  };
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

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("./sw.js").catch(() => {});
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
        state.planId = id;
        localStorage.setItem(STORE.planId, id);
      }
      selectTab("plan");
    } else if (hash.startsWith("chat")) {
      selectTab("chat");
    }
  }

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
