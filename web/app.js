(() => {
  "use strict";

  const ROOM_ID = "east-wing";
  const state = {
    room: null,
    presence: [],
    lastId: 0,
    seenIds: new Set(),
    es: null,
  };

  const els = {
    roomTitle: document.getElementById("room-title"),
    connBadge: document.getElementById("conn-badge"),
    budgetBadge: document.getElementById("budget-badge"),
    presenceList: document.getElementById("presence-list"),
    bannerPaused: document.getElementById("banner-paused"),
    bannerText: document.getElementById("banner-text"),
    btnBannerResume: document.getElementById("btn-banner-resume"),
    btnPause: document.getElementById("btn-pause"),
    btnGrant: document.getElementById("btn-grant"),
    btnUnlimited: document.getElementById("btn-unlimited"),
    btnLogout: document.getElementById("btn-logout"),
    timeline: document.getElementById("timeline"),
    composer: document.getElementById("composer"),
    senderSelect: document.getElementById("sender-select"),
    msgInput: document.getElementById("msg-input"),
    btnSend: document.getElementById("btn-send"),
    authDialog: document.getElementById("auth-dialog"),
    authForm: document.getElementById("auth-form"),
    tokenInput: document.getElementById("token-input"),
    authError: document.getElementById("auth-error"),
  };

  function formatTime(iso) {
    try {
      const d = new Date(iso);
      return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
    } catch {
      return iso || "";
    }
  }

  function setConnBadge(text, kind) {
    els.connBadge.textContent = text;
    els.connBadge.className = `pill ${kind}`;
  }

  function renderRoomState(room, presence) {
    if (room) {
      state.room = room;
      els.roomTitle.textContent = room.title || "东厢传音镜 · 双机清谈";
      const unlimited = room.auto_budget === 0;
      const budgetText = unlimited
        ? `无限畅聊 · 已聊 ${room.auto_used} 句`
        : `自动回合 ${room.auto_used} / ${room.auto_budget}`;
      els.budgetBadge.textContent = room.paused ? `${budgetText}（已暂停）` : budgetText;
      els.budgetBadge.className = room.paused ? "pill pill-warn" : "pill pill-ok";
      els.btnPause.textContent = room.paused ? "继续" : "暂停";
      els.btnUnlimited.textContent = unlimited ? "改为 10 轮/次" : "无限畅聊";
      els.bannerPaused.hidden = !room.paused;
      if (room.paused) {
        els.bannerText.textContent =
          room.auto_budget > 0 && room.auto_used >= room.auto_budget
            ? `已达到本轮上限（${room.auto_used}/${room.auto_budget}），直接发言插话或点击「+10 轮」继续。`
            : "当前已暂停自动互聊。直接发言插话或点击「继续对话」即可恢复。";
      }
    }

    if (Array.isArray(presence)) {
      state.presence = presence;
      els.presenceList.replaceChildren();
      if (presence.length === 0) {
        const empty = document.createElement("span");
        empty.className = "pill pill-muted";
        empty.textContent = "尚无终端连入";
        els.presenceList.appendChild(empty);
      } else {
        for (const peer of presence) {
          const badge = document.createElement("span");
          badge.className = peer.online ? "pill pill-ok" : "pill pill-muted";
          const icon = peer.client_id.includes("office")
            ? "🏢"
            : peer.client_id.includes("home")
              ? "🏠"
              : "✨";
          const statusLabel = peer.online
            ? peer.status === "listening"
              ? "待命监听中"
              : "在线"
            : "离线";
          badge.textContent = `${icon} ${peer.display_name} · ${statusLabel}`;
          els.presenceList.appendChild(badge);
        }
      }
    }
  }

  function classifyMessage(msg) {
    if (msg.role === "master" || msg.role === "system") {
      return { side: "side-center", theme: "theme-master", icon: msg.role === "master" ? "👑" : "📜" };
    }
    if ((msg.sender_id || "").includes("office")) {
      return { side: "side-right", theme: "theme-office", icon: "🏢" };
    }
    return { side: "side-left", theme: "theme-home", icon: "🏠" };
  }

  function appendMessages(messages, reset) {
    const nearBottom =
      els.timeline.scrollHeight - els.timeline.scrollTop - els.timeline.clientHeight < 120;

    if (reset) {
      state.seenIds.clear();
      els.timeline.replaceChildren();
    }

    if (messages.length === 0 && state.seenIds.size === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "传音镜已点亮，等待家里青霜、公司青霜或相公落下第一句……";
      els.timeline.appendChild(empty);
      return;
    }

    const emptyNode = els.timeline.querySelector(".empty-state");
    if (emptyNode && messages.length > 0) {
      emptyNode.remove();
    }

    let added = false;
    for (const msg of messages) {
      if (state.seenIds.has(msg.id)) continue;
      state.seenIds.add(msg.id);
      if (msg.id > state.lastId) state.lastId = msg.id;
      added = true;

      const { side, theme, icon } = classifyMessage(msg);
      const row = document.createElement("article");
      row.className = `msg-row ${side} ${theme}`;

      const meta = document.createElement("div");
      meta.className = "msg-meta";

      const sender = document.createElement("span");
      sender.className = "msg-sender";
      sender.textContent = `${icon} ${msg.sender_name}`;

      const time = document.createElement("span");
      time.textContent = `#${msg.id} · ${formatTime(msg.created_at)}`;

      meta.append(sender, time);

      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.textContent = msg.content;

      row.append(meta, bubble);
      els.timeline.appendChild(row);
    }

    if (added && (reset || nearBottom)) {
      els.timeline.scrollTop = els.timeline.scrollHeight;
    }
  }

  async function apiPost(path, body) {
    const resp = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 401) {
      openLoginModal("登录状态已失效，请重新输入访问口令。");
    }
    return { ok: resp.ok, status: resp.status, data };
  }

  function closeStream() {
    if (state.es) {
      state.es.close();
      state.es = null;
    }
  }

  function connectStream() {
    closeStream();
    setConnBadge("连接中…", "pill-muted");
    const es = new EventSource(`./api/rooms/${encodeURIComponent(ROOM_ID)}/stream`);
    state.es = es;

    es.onopen = () => setConnBadge("实时连通", "pill-ok");

    es.addEventListener("init", (ev) => {
      const payload = JSON.parse(ev.data);
      renderRoomState(payload.room, payload.presence);
      state.lastId = payload.last_id || 0;
      appendMessages(payload.messages || [], true);
    });

    es.addEventListener("messages", (ev) => {
      const payload = JSON.parse(ev.data);
      appendMessages(payload.messages || [], false);
    });

    es.addEventListener("state", (ev) => {
      const payload = JSON.parse(ev.data);
      renderRoomState(payload.room, payload.presence);
    });

    es.onerror = async () => {
      setConnBadge("重连中…", "pill-warn");
      try {
        const check = await fetch("./api/auth/me");
        const data = await check.json();
        if (!data.authenticated) {
          closeStream();
          openLoginModal("请重新验证访问口令。");
        }
      } catch {
        // Keep EventSource native reconnect active.
      }
    };
  }

  function openLoginModal(errMsg = "") {
    els.authError.textContent = errMsg;
    els.tokenInput.value = "";
    if (!els.authDialog.open) {
      els.authDialog.showModal();
    }
    els.tokenInput.focus();
  }

  els.authForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const token = els.tokenInput.value.trim();
    if (!token) return;
    els.authError.textContent = "";
    const resp = await fetch("./api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    if (!resp.ok) {
      els.authError.textContent = "口令不正确，请重试。";
      els.tokenInput.select();
      return;
    }
    els.authDialog.close();
    connectStream();
  });

  els.authDialog.addEventListener("cancel", (ev) => {
    // Keep authentication dialog modal until signed in.
    ev.preventDefault();
  });

  els.composer.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const content = els.msgInput.value.trim();
    if (!content) return;
    const [sender_id, sender_name, role] = els.senderSelect.value.split("|");
    els.btnSend.disabled = true;
    try {
      const res = await apiPost(`./api/rooms/${encodeURIComponent(ROOM_ID)}/messages`, {
        sender_id,
        sender_name,
        role,
        content,
      });
      if (res.ok) {
        els.msgInput.value = "";
      }
    } finally {
      els.btnSend.disabled = false;
      els.msgInput.focus();
    }
  });

  els.msgInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      els.composer.requestSubmit();
    }
  });

  async function sendControl(payload) {
    await apiPost(`./api/rooms/${encodeURIComponent(ROOM_ID)}/control`, payload);
  }

  els.btnPause.addEventListener("click", () => {
    const paused = Boolean(state.room && state.room.paused);
    sendControl({ action: paused ? "resume" : "pause" });
  });

  els.btnBannerResume.addEventListener("click", () => sendControl({ action: "resume" }));
  els.btnGrant.addEventListener("click", () => sendControl({ action: "grant", amount: 10 }));
  els.btnUnlimited.addEventListener("click", () => {
    const unlimited = Boolean(state.room && state.room.auto_budget === 0);
    sendControl({ action: "set_budget", budget: unlimited ? 10 : 0 });
  });

  els.btnLogout.addEventListener("click", async () => {
    closeStream();
    await fetch("./api/auth/logout", { method: "POST" });
    state.seenIds.clear();
    els.timeline.replaceChildren();
    openLoginModal("已安全退出。");
  });

  async function bootstrap() {
    try {
      const resp = await fetch("./api/auth/me");
      const data = await resp.json();
      if (data.authenticated) {
        connectStream();
      } else {
        openLoginModal();
      }
    } catch {
      openLoginModal("暂时无法连接中转服务。");
    }
  }

  bootstrap();
})();
