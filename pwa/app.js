/* AI Factory PWA client.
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
  };
  const QUEUE_LIMIT = 60;
  const STATES = ["queued", "dispatched", "running", "needs-approval", "done"];

  const state = {
    relayReady: false,
    status: null,
    queue: loadJson(STORE.queue, []),
    threadId: localStorage.getItem(STORE.thread) || newThreadId(),
    sending: false,
    statusErrors: [],
  };
  if (!Array.isArray(state.queue)) state.queue = [];
  localStorage.setItem(STORE.thread, state.threadId);

  const $ = (id) => document.getElementById(id);
  const els = {
    status: $("status"), statusText: $("statusText"), secret: $("secret"), saveSecret: $("saveSecret"),
    enablePush: $("enablePush"), tabProjects: $("tabProjects"), tabChat: $("tabChat"),
    viewProjects: $("viewProjects"), viewChat: $("viewChat"), activeRun: $("activeRun"),
    checkpointStep: $("checkpointStep"), briefs: $("briefs"), queueList: $("queueList"),
    clearDone: $("clearDone"), refreshStatus: $("refreshStatus"), projectInput: $("projectInput"),
    sendProject: $("sendProject"), threadLabel: $("threadLabel"), chatLog: $("chatLog"),
    chatInput: $("chatInput"), sendChat: $("sendChat"), chatQueue: $("chatQueue"),
    pushBox: $("pushBox"), log: $("log"), toast: $("toast"),
  };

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

  function newClientMsgId() {
    const rand = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(16).slice(2)).replace(/[^a-zA-Z0-9]/g, "").slice(0, 10);
    return ("c-" + Date.now().toString(36) + "-" + rand).slice(0, 60);
  }

  function getSecret() { return (localStorage.getItem(STORE.secret) || "").trim(); }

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

  // ---------------------------------------------------------------- queue

  function enqueue(mode, message) {
    const text = String(message || "").trim();
    if (!text) return;
    if (!getSecret()) {
      log("No relay secret saved. Open the secret box and save it first.");
      toast("Save the relay secret first.");
    }
    const item = {
      id: newClientMsgId(),
      mode,
      thread_id: state.threadId,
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
          body: JSON.stringify({
            mode: next.mode,
            thread_id: next.thread_id,
            message: next.message,
            client_msg_id: next.id,
          }),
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
    for (const item of state.queue) {
      if (item.state === "queued") continue;
      if (item.mode === "chat") {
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
          const mapped = cp.status === "done" ? "done" : cp.status === "blocked" ? "needs-approval" : "running";
          if (item.state !== mapped) { item.state = mapped; changed = true; }
          item.phase = cp.phase || "";
          item.current_step = cp.current_step || "";
          item.checkpoint_summary = cp.summary || "";
          if (cp.last_failure && cp.last_failure.message && mapped === "needs-approval") item.error = ofMessage(cp.last_failure);
          continue;
        }
        if (item.state === "done" || item.state === "needs-approval") continue;
        const run = findRunForDispatch(item.dispatched_at, runs);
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
    if (run.url) {
      const link = el("a", "small", "Open run");
      link.href = run.url; link.target = "_blank"; link.rel = "noopener noreferrer";
      link.style.display = "inline-block"; link.style.marginTop = "6px";
      box.appendChild(link);
    }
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
      if (b.url) {
        const link = el("a", "small", "Open");
        link.href = b.url; link.target = "_blank"; link.rel = "noopener noreferrer";
        item.appendChild(link);
      }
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
    if (item.error) meta.push(item.error);
    if (meta.length) node.appendChild(el("div", "small muted", short(meta.join(" · "), 180)));
    return node;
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
      bubble.appendChild(el("div", "", n.text));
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

  function renderAll() {
    renderActiveRun();
    renderCheckpoint();
    renderBriefs();
    renderQueue();
    renderChat();
    els.saveSecret.textContent = getSecret() ? "Saved" : "Save";
  }

  // ---------------------------------------------------------------- tabs

  function selectTab(name) {
    const showChat = name === "chat";
    els.tabChat.classList.toggle("active", showChat);
    els.tabProjects.classList.toggle("active", !showChat);
    els.tabChat.setAttribute("aria-selected", String(showChat));
    els.tabProjects.setAttribute("aria-selected", String(!showChat));
    els.viewChat.classList.toggle("active", showChat);
    els.viewProjects.classList.toggle("active", !showChat);
    if (showChat) renderChat();
  }

  // ---------------------------------------------------------------- events

  els.secret.value = "";
  if (getSecret()) els.secret.placeholder = "Relay secret saved in this browser";

  els.saveSecret.onclick = () => {
    const value = els.secret.value.trim();
    if (!value) return toast("Enter the relay secret first.");
    localStorage.setItem(STORE.secret, value);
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
    enqueue("project", input.value);
    input.value = "";
  };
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
    if (e.key === "Enter" && !e.shiftKey) {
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

  renderAll();
  wakeRelay();
  schedulePoll();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      if (state.relayReady) refreshStatus();
      else wakeRelay();
    }
  });
})();
