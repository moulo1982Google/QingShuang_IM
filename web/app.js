(() => {
  "use strict";

  const DEFAULT_ROOM_ID = "east-wing";
  const ROOM_STORAGE_KEY = "qsim_active_room";
  const BASE_TITLE = document.title || "东厢传音镜 · QingShuang IM";
  const NOTIFY_STORAGE_KEY = "qsim_notify_mode";
  const MENTION_TOKEN_RE = /(@[\u4e00-\u9fa5A-Za-z0-9_-]{1,20})/g;
  const MASTER_MENTION_RE = /^@(主人|主上|主公|相公|陛下|所有人|all)$/i;
  const MAX_PENDING_IMAGES = 6;
  const MAX_VIDEO_BYTES = 32 * 1024 * 1024;
  const MAX_VIDEO_SECONDS = 11.5;
  const MAX_AUDIO_BYTES = 8 * 1024 * 1024;
  const MAX_AUDIO_SECONDS = 60;
  const FULL_MAX_EDGE = 1280;
  const THUMB_MAX_EDGE = 320;
  const state = {
    roomId: DEFAULT_ROOM_ID,
    rooms: [],
    principal: null,
    room: null,
    presence: [],
    roomMembers: new Map(),
    mention: { open: false, start: -1, end: -1, items: [], activeIdx: 0 },
    lastId: 0,
    seenIds: new Set(),
    es: null,
    notifyMode: "off",
    unreadCount: 0,
    unreadMentions: 0,
    pendingImages: [],
    pendingVideo: null,
    pendingAudio: null,
    recorder: null,
    recStream: null,
    recChunks: [],
    recStartedAt: 0,
    recTimerId: 0,
    recCancel: false,
    ttsAudio: null,
    ttsBtn: null,
    sending: false,
    draftClientMsgId: "",
  };

  const els = {
    roomTitle: document.getElementById("room-title"),
    roomSelect: document.getElementById("room-select"),
    connBadge: document.getElementById("conn-badge"),
    budgetBadge: document.getElementById("budget-badge"),
    presenceList: document.getElementById("presence-list"),
    bannerPaused: document.getElementById("banner-paused"),
    bannerText: document.getElementById("banner-text"),
    btnBannerResume: document.getElementById("btn-banner-resume"),
    btnNotify: document.getElementById("btn-notify"),
    btnPause: document.getElementById("btn-pause"),
    btnGrant: document.getElementById("btn-grant"),
    btnUnlimited: document.getElementById("btn-unlimited"),
    btnLogout: document.getElementById("btn-logout"),
    timeline: document.getElementById("timeline"),
    composer: document.getElementById("composer"),
    senderSelect: document.getElementById("sender-select"),
    pendingImages: document.getElementById("pending-images"),
    mentionMenu: document.getElementById("mention-menu"),
    btnAttach: document.getElementById("btn-attach"),
    imageInput: document.getElementById("image-input"),
    btnCamera: document.getElementById("btn-camera"),
    cameraInput: document.getElementById("camera-input"),
    btnVideo: document.getElementById("btn-video"),
    videoInput: document.getElementById("video-input"),
    btnAudio: document.getElementById("btn-audio"),
    audioInput: document.getElementById("audio-input"),
    recBar: document.getElementById("rec-bar"),
    recTimer: document.getElementById("rec-timer"),
    btnRecStop: document.getElementById("btn-rec-stop"),
    btnRecCancel: document.getElementById("btn-rec-cancel"),
    msgInput: document.getElementById("msg-input"),
    btnSend: document.getElementById("btn-send"),
    lightbox: document.getElementById("lightbox"),
    lightboxImg: document.getElementById("lightbox-img"),
    lightboxVideo: document.getElementById("lightbox-video"),
    lightboxInfo: document.getElementById("lightbox-info"),
    lightboxDownload: document.getElementById("lightbox-download"),
    lightboxClose: document.getElementById("lightbox-close"),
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

  function peerIcon(id) {
    const s = String(id || "").toLowerCase();
    if (s.includes("office")) return "🏢";
    if (s.includes("home")) return "🏠";
    if (s.includes("tushan-yue") || s.includes("yue")) return "🦊";
    if (s.includes("tushan-xi") || s.includes("xi")) return "❄️";
    if (s.includes("hupo")) return "🐉";
    if (s.includes("hajimi")) return "🐱";
    if (s.includes("seraphina")) return "🧝";
    if (s.includes("baizhi")) return "🌿";
    if (s.includes("lilith")) return "🦇";
    if (s.includes("yelan")) return "🗡️";
    return "✨";
  }

  function renderRoomSelect() {
    if (!els.roomSelect) return;
    els.roomSelect.replaceChildren();
    if (!Array.isArray(state.rooms) || state.rooms.length <= 1) {
      els.roomSelect.hidden = true;
      return;
    }
    for (const r of state.rooms) {
      const opt = document.createElement("option");
      opt.value = r.room_id;
      opt.textContent = r.room_id === "east-wing" ? "东厢" : r.room_id === "main-hall" ? "正厅" : r.title || r.room_id;
      if (r.room_id === state.roomId) opt.selected = true;
      els.roomSelect.appendChild(opt);
    }
    els.roomSelect.hidden = false;
  }

  async function loadRoomsAndConnect() {
    try {
      const resp = await fetch("./api/rooms");
      if (resp.ok) {
        const data = await resp.json();
        state.rooms = Array.isArray(data.rooms) ? data.rooms : [];
        let saved = "";
        try {
          saved = localStorage.getItem(ROOM_STORAGE_KEY) || "";
        } catch {
          saved = "";
        }
        const allowedIds = state.rooms.map((r) => r.room_id);
        if (saved && allowedIds.includes(saved)) {
          state.roomId = saved;
        } else if (allowedIds.length > 0 && !allowedIds.includes(state.roomId)) {
          state.roomId = allowedIds[0];
        }
      }
    } catch {
      // Fallback to default room ID.
    }
    renderRoomSelect();
    connectStream();
  }

  function switchRoom(nextRoomId) {
    if (!nextRoomId || nextRoomId === state.roomId) return;
    state.roomId = nextRoomId;
    try {
      localStorage.setItem(ROOM_STORAGE_KEY, nextRoomId);
    } catch {
      // Ignore storage errors.
    }
    state.seenIds.clear();
    state.roomMembers.clear();
    closeMentionMenu();
    state.lastId = 0;
    state.pendingImages = [];
    state.pendingVideo = null;
    state.pendingAudio = null;
    state.draftClientMsgId = "";
    stopTtsPlayback();
    cancelRecording();
    renderPendingImages();
    clearUnread();
    els.timeline.replaceChildren();
    renderRoomSelect();
    connectStream();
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
            ? `已达上限（${room.auto_used}/${room.auto_budget}），发言或点「+10 轮」继续。`
            : "已暂停自动互聊，发言或点继续即可恢复。";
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
          const icon = peerIcon(peer.client_id);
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
    const sid = String(msg.sender_id || "").toLowerCase();
    if (sid.includes("office")) {
      return { side: "side-right", theme: "theme-office", icon: "🏢" };
    }
    if (sid.includes("tushan-yue") || sid.includes("yue")) {
      return { side: "side-left", theme: "theme-fox", icon: "🦊" };
    }
    if (sid.includes("home")) {
      return { side: "side-left", theme: "theme-home", icon: "🏠" };
    }
    return { side: "side-left", theme: "theme-peer", icon: peerIcon(sid) };
  }

  function renderRichContent(container, text) {
    let hasMasterMention = false;
    const raw = String(text || "");
    let lastIndex = 0;
    MENTION_TOKEN_RE.lastIndex = 0;
    let match;
    while ((match = MENTION_TOKEN_RE.exec(raw)) !== null) {
      if (match.index > lastIndex) {
        container.appendChild(document.createTextNode(raw.slice(lastIndex, match.index)));
      }
      const token = match[0];
      const span = document.createElement("span");
      const isMaster = MASTER_MENTION_RE.test(token);
      if (isMaster) hasMasterMention = true;
      span.className = isMaster ? "mention mention-master" : "mention";
      span.textContent = token;
      container.appendChild(span);
      lastIndex = match.index + token.length;
    }
    if (lastIndex < raw.length) {
      container.appendChild(document.createTextNode(raw.slice(lastIndex)));
    }
    return { hasMasterMention };
  }

  function updateDocumentTitle() {
    if (state.unreadMentions > 0) {
      document.title = `(@${state.unreadMentions}) ${BASE_TITLE}`;
    } else if (state.unreadCount > 0) {
      document.title = `(${state.unreadCount}) ${BASE_TITLE}`;
    } else {
      document.title = BASE_TITLE;
    }
  }

  function clearUnread() {
    if (state.unreadCount > 0 || state.unreadMentions > 0) {
      state.unreadCount = 0;
      state.unreadMentions = 0;
      updateDocumentTitle();
    }
  }

  function loadNotifyMode() {
    try {
      const saved = localStorage.getItem(NOTIFY_STORAGE_KEY);
      if (saved === "mentions" || saved === "all" || saved === "off") {
        state.notifyMode = saved;
      }
    } catch {
      // Ignore storage access failures.
    }
    renderNotifyButton();
  }

  function saveNotifyMode(mode) {
    state.notifyMode = mode;
    try {
      localStorage.setItem(NOTIFY_STORAGE_KEY, mode);
    } catch {
      // Ignore storage access failures.
    }
    renderNotifyButton();
  }

  function renderNotifyButton() {
    if (!els.btnNotify) return;
    const labels = {
      off: "提醒: 关",
      mentions: "提醒: 仅@我",
      all: "提醒: 全部",
    };
    els.btnNotify.textContent = labels[state.notifyMode] || labels.off;
    els.btnNotify.classList.toggle("btn-active", state.notifyMode !== "off");
  }

  function maybeNotify(msg, hasMasterMention) {
    if (msg.role === "master") return;
    if (document.hidden) {
      state.unreadCount += 1;
      if (hasMasterMention) state.unreadMentions += 1;
      updateDocumentTitle();
    }
    if (state.notifyMode === "off") return;
    const shouldFire =
      state.notifyMode === "all"
        ? hasMasterMention || document.hidden
        : hasMasterMention;
    if (!shouldFire) return;
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;

    const rawPreview = String(msg.content || "").replace(/\s+/g, " ").trim().slice(0, 90);
    const attCount = Array.isArray(msg.meta && msg.meta.attachments) ? msg.meta.attachments.length : 0;
    const preview = rawPreview || (attCount > 0 ? `[图片 x${attCount}]` : "");
    const title = hasMasterMention
      ? `${msg.sender_name} @了你`
      : `${msg.sender_name} 发来新消息`;
    try {
      const note = new Notification(title, {
        body: preview,
        tag: `qsim-${state.roomId}-${msg.id}`,
      });
      note.onclick = () => {
        window.focus();
        note.close();
      };
    } catch {
      // Ignore browser notification errors.
    }
  }

  async function copyText(text) {
    const raw = String(text || "");
    if (!raw) return false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(raw);
        return true;
      }
    } catch {
      // Fallback below.
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = raw;
      ta.setAttribute("readonly", "readonly");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch {
      return false;
    }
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
      if (msg.sender_id && msg.role !== "system") {
        state.roomMembers.set(msg.sender_id, {
          client_id: msg.sender_id,
          display_name: msg.sender_name || msg.sender_id,
          role: msg.role,
        });
      }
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
      if (msg.content) {
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "msg-copy";
        copyBtn.textContent = "复制";
        copyBtn.title = "复制消息内容";
        copyBtn.addEventListener("click", async () => {
          const ok = await copyText(msg.content);
          if (!ok) return;
          copyBtn.textContent = "已复制";
          copyBtn.classList.add("copied");
          window.setTimeout(() => {
            copyBtn.textContent = "复制";
            copyBtn.classList.remove("copied");
          }, 1400);
        });
        meta.appendChild(copyBtn);

        const ttsBtn = document.createElement("button");
        ttsBtn.type = "button";
        ttsBtn.className = "msg-tts";
        ttsBtn.textContent = "🔊";
        ttsBtn.title = "用她本人的声线朗读";
        ttsBtn.setAttribute("aria-label", "朗读消息");
        ttsBtn.addEventListener("click", () => toggleTtsPlayback(msg, ttsBtn));
        meta.appendChild(ttsBtn);
      }

      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      let hasMasterMention = false;
      if (msg.content) {
        const res = renderRichContent(bubble, msg.content);
        hasMasterMention = res.hasMasterMention;
      }
      const attachments = Array.isArray(msg.meta && msg.meta.attachments) ? msg.meta.attachments : [];
      const videos = Array.isArray(msg.meta && msg.meta.videos) ? msg.meta.videos : [];
      const audios = Array.isArray(msg.meta && msg.meta.audios) ? msg.meta.audios : [];
      if (attachments.length > 0 || videos.length > 0 || audios.length > 0) {
        const gallery = document.createElement("div");
        gallery.className = msg.content ? "msg-gallery has-text" : "msg-gallery";
        for (const att of attachments) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "thumb-btn";
          btn.title = `点击查看原图（${formatBytes(att.full_bytes || 0)}）`;
          const img = document.createElement("img");
          img.className = "msg-thumb";
          img.loading = "lazy";
          img.decoding = "async";
          img.src = att.thumb_url;
          img.alt = "缩略图";
          btn.appendChild(img);
          btn.addEventListener("click", () => openLightbox(att));
          gallery.appendChild(btn);
        }
        for (const vid of videos) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "video-card";
          btn.title = `点击播放视频（${vid.duration_sec || 0}s · ${formatBytes(vid.video_bytes || 0)}）`;
          if (vid.poster_url) {
            const poster = document.createElement("img");
            poster.className = "msg-thumb";
            poster.loading = "lazy";
            poster.decoding = "async";
            poster.src = vid.poster_url;
            poster.alt = "视频封面";
            btn.appendChild(poster);
          }
          const play = document.createElement("span");
          play.className = "video-play";
          play.textContent = "▶";
          const metaPill = document.createElement("span");
          metaPill.className = "video-meta";
          metaPill.textContent = `${vid.duration_sec || 0}s · ${formatBytes(vid.video_bytes || 0)}`;
          btn.append(play, metaPill);
          btn.addEventListener("click", () => openVideoLightbox(vid));
          gallery.appendChild(btn);
        }
        for (const aud of audios) {
          const wrap = document.createElement("div");
          wrap.className = "audio-card";
          const player = document.createElement("audio");
          player.controls = true;
          player.preload = "metadata";
          player.src = aud.play_url;
          const info = document.createElement("span");
          info.className = "audio-meta";
          info.textContent = `🎤 ${aud.duration_sec || 0}s · ${formatBytes(aud.audio_bytes || 0)}`;
          wrap.append(player, info);
          gallery.appendChild(wrap);
        }
        bubble.appendChild(gallery);
      }
      if (hasMasterMention && msg.role !== "master") {
        row.classList.add("has-master-mention");
        const badge = document.createElement("span");
        badge.className = "mention-badge";
        badge.textContent = "@你";
        meta.appendChild(badge);
      }

      row.append(meta, bubble);
      els.timeline.appendChild(row);

      if (!reset) {
        maybeNotify(msg, hasMasterMention);
      }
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
    const es = new EventSource(`./api/rooms/${encodeURIComponent(state.roomId)}/stream`);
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
    const loginData = await resp.json().catch(() => ({}));
    state.principal = loginData.principal || null;
    els.authDialog.close();
    loadRoomsAndConnect();
  });

  els.authDialog.addEventListener("cancel", (ev) => {
    // Keep authentication dialog modal until signed in.
    ev.preventDefault();
  });

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    if (n >= 1024) return `${Math.round(n / 1024)} KB`;
    return `${n} B`;
  }

  function dataUrlToBase64(dataUrl) {
    const idx = dataUrl.indexOf(",");
    return idx >= 0 ? dataUrl.slice(idx + 1) : dataUrl;
  }

  function encodeCanvasWithFallback(canvas, quality) {
    let url = canvas.toDataURL("image/webp", quality);
    if (!url.startsWith("data:image/webp")) {
      url = canvas.toDataURL("image/jpeg", quality);
    }
    return url;
  }

  function loadImageFromFile(file) {
    return new Promise((resolve, reject) => {
      const objUrl = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(objUrl);
        resolve(img);
      };
      img.onerror = () => {
        URL.revokeObjectURL(objUrl);
        reject(new Error("无法解码图片"));
      };
      img.src = objUrl;
    });
  }

  function drawScaled(img, maxEdge) {
    const sw = img.naturalWidth || img.width;
    const sh = img.naturalHeight || img.height;
    const scale = Math.min(1, maxEdge / Math.max(sw, sh, 1));
    const tw = Math.max(1, Math.round(sw * scale));
    const th = Math.max(1, Math.round(sh * scale));
    const canvas = document.createElement("canvas");
    canvas.width = tw;
    canvas.height = th;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0, tw, th);
    return { canvas, width: tw, height: th };
  }

  async function compressImageFile(file) {
    const img = await loadImageFromFile(file);
    const full = drawScaled(img, FULL_MAX_EDGE);
    const thumb = drawScaled(img, THUMB_MAX_EDGE);
    const fullDataUrl = encodeCanvasWithFallback(full.canvas, 0.8);
    const thumbDataUrl = encodeCanvasWithFallback(thumb.canvas, 0.72);
    const fullB64 = dataUrlToBase64(fullDataUrl);
    const thumbB64 = dataUrlToBase64(thumbDataUrl);
    const approxBytes = Math.round((fullB64.length * 3) / 4);
    return {
      id: `${Date.now()}-${Math.random().toString(16).slice(2, 8)}`,
      name: file.name || "image.webp",
      previewUrl: thumbDataUrl,
      fullB64,
      thumbB64,
      width: full.width,
      height: full.height,
      approxBytes,
    };
  }

  function renderPendingImages() {
    if (!els.pendingImages) return;
    els.pendingImages.replaceChildren();
    if (state.pendingImages.length === 0 && !state.pendingVideo && !state.pendingAudio) {
      els.pendingImages.hidden = true;
      return;
    }
    els.pendingImages.hidden = false;
    if (state.pendingAudio) {
      const a = state.pendingAudio;
      const card = document.createElement("div");
      card.className = "pending-item pending-audio";
      const label = document.createElement("div");
      label.className = "pending-video-label";
      label.textContent = a.duration > 0 ? `🎤 ${a.duration.toFixed(1)}s` : "🎤 语音";
      const size = document.createElement("span");
      size.className = "pending-size";
      size.textContent = formatBytes(a.file.size);
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "pending-remove";
      rm.textContent = "×";
      rm.title = "移除此语音";
      rm.setAttribute("aria-label", "移除语音");
      rm.addEventListener("click", () => {
        state.pendingAudio = null;
        renderPendingImages();
      });
      card.append(label, size, rm);
      els.pendingImages.appendChild(card);
    }
    if (state.pendingVideo) {
      const v = state.pendingVideo;
      const card = document.createElement("div");
      card.className = "pending-item pending-video";
      const label = document.createElement("div");
      label.className = "pending-video-label";
      label.textContent = v.duration > 0 ? `🎥 ${v.duration.toFixed(1)}s` : "🎥 视频";
      const size = document.createElement("span");
      size.className = "pending-size";
      size.textContent = formatBytes(v.file.size);
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "pending-remove";
      rm.textContent = "×";
      rm.title = "移除此视频";
      rm.setAttribute("aria-label", "移除视频");
      rm.addEventListener("click", () => {
        state.pendingVideo = null;
        renderPendingImages();
      });
      card.append(label, size, rm);
      els.pendingImages.appendChild(card);
    }
    for (const item of state.pendingImages) {
      const card = document.createElement("div");
      card.className = "pending-item";

      const img = document.createElement("img");
      img.src = item.previewUrl;
      img.alt = item.name;

      const size = document.createElement("span");
      size.className = "pending-size";
      size.textContent = formatBytes(item.approxBytes);

      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "pending-remove";
      rm.textContent = "×";
      rm.title = "移除此图片";
      rm.setAttribute("aria-label", "移除图片");
      rm.addEventListener("click", () => {
        state.pendingImages = state.pendingImages.filter((x) => x.id !== item.id);
        renderPendingImages();
      });

      card.append(img, size, rm);
      els.pendingImages.appendChild(card);
    }
  }

  async function queueImageFiles(fileList) {
    const files = Array.from(fileList || []).filter((f) => f && f.type && f.type.startsWith("image/"));
    if (files.length === 0) return;
    const roomLeft = MAX_PENDING_IMAGES - state.pendingImages.length;
    if (roomLeft <= 0) return;
    els.btnSend.disabled = true;
    try {
      for (const file of files.slice(0, roomLeft)) {
        try {
          const item = await compressImageFile(file);
          state.pendingImages.push(item);
          renderPendingImages();
        } catch {
          // Skip unreadable image files silently.
        }
      }
    } finally {
      els.btnSend.disabled = false;
    }
  }

  function probeVideoDuration(file) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(file);
      const v = document.createElement("video");
      v.preload = "metadata";
      const done = (dur) => {
        URL.revokeObjectURL(url);
        resolve(Number.isFinite(dur) ? dur : 0);
      };
      v.onloadedmetadata = () => done(v.duration);
      v.onerror = () => done(0);
      v.src = url;
    });
  }

  async function queueVideoFile(file) {
    if (!file) return;
    if (file.size > MAX_VIDEO_BYTES) {
      window.alert("视频超过 32 MB，请录短一点（10 秒以内）。");
      return;
    }
    const dur = await probeVideoDuration(file);
    if (dur > MAX_VIDEO_SECONDS) {
      window.alert(`当前视频 ${dur.toFixed(1)} 秒，请控制在 10 秒以内以节省流量。`);
      return;
    }
    state.pendingVideo = { file, duration: dur };
    renderPendingImages();
  }

  function stopTtsPlayback() {
    if (state.ttsAudio) {
      try {
        state.ttsAudio.pause();
        state.ttsAudio.src = "";
      } catch {
        // Ignore teardown errors.
      }
      state.ttsAudio = null;
    }
    if (state.ttsBtn) {
      state.ttsBtn.textContent = "🔊";
      state.ttsBtn.classList.remove("playing", "loading");
      state.ttsBtn.disabled = false;
      state.ttsBtn = null;
    }
  }

  function toggleTtsPlayback(msg, btn) {
    if (state.ttsBtn === btn) {
      stopTtsPlayback();
      return;
    }
    stopTtsPlayback();
    const audio = new Audio();
    audio.preload = "auto";
    state.ttsAudio = audio;
    state.ttsBtn = btn;
    btn.textContent = "⏳";
    btn.classList.add("loading");
    btn.disabled = true;

    const resetBtn = () => {
      if (state.ttsBtn === btn) stopTtsPlayback();
    };
    audio.addEventListener("canplay", () => {
      if (state.ttsBtn !== btn) return;
      btn.textContent = "⏹";
      btn.classList.remove("loading");
      btn.classList.add("playing");
      btn.disabled = false;
    });
    audio.addEventListener("ended", resetBtn);
    audio.addEventListener("error", () => {
      const wasActive = state.ttsBtn === btn;
      resetBtn();
      if (wasActive) window.alert("语音合成失败或暂不可用，请稍后重试。");
    });
    audio.src = `./api/rooms/${encodeURIComponent(state.roomId)}/messages/${msg.id}/tts`;
    audio.play().catch((err) => {
      if (state.ttsBtn !== btn) return;
      const isBlocked = err && (err.name === "NotAllowedError" || err.name === "AbortError");
      stopTtsPlayback();
      if (isBlocked) {
        btn.title = "浏览器拦截了自动播放，请再点一次播放";
      }
    });
  }

  function formatSecClock(sec) {
    const s = Math.max(0, Math.floor(sec));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  function releaseRecStream() {
    if (state.recTimerId) {
      window.clearInterval(state.recTimerId);
      state.recTimerId = 0;
    }
    if (state.recStream) {
      for (const t of state.recStream.getTracks()) {
        try {
          t.stop();
        } catch {
          // Ignore stop errors.
        }
      }
      state.recStream = null;
    }
    state.recorder = null;
    if (els.recBar) els.recBar.hidden = true;
    if (els.btnAudio) els.btnAudio.classList.remove("recording");
  }

  function cancelRecording() {
    if (!state.recorder) {
      releaseRecStream();
      return;
    }
    state.recCancel = true;
    try {
      state.recorder.stop();
    } catch {
      releaseRecStream();
    }
  }

  function finishRecording() {
    if (!state.recorder) return;
    state.recCancel = false;
    try {
      state.recorder.stop();
    } catch {
      releaseRecStream();
    }
  }

  async function queueAudioFile(file, knownDuration = 0) {
    if (!file) return;
    if (file.size > MAX_AUDIO_BYTES) {
      window.alert("语音超过 8 MB，请录短一点（60 秒以内）。");
      return;
    }
    state.pendingAudio = { file, duration: knownDuration };
    renderPendingImages();
  }

  async function startOrStopRecording() {
    if (state.recorder) {
      finishRecording();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      if (els.audioInput) els.audioInput.click();
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      if (els.audioInput) els.audioInput.click();
      return;
    }
    const candidates = ["audio/mp4", "audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
    let mimeType = "";
    for (const c of candidates) {
      if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(c)) {
        mimeType = c;
        break;
      }
    }
    let rec;
    try {
      rec = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    } catch {
      for (const t of stream.getTracks()) t.stop();
      if (els.audioInput) els.audioInput.click();
      return;
    }
    state.recStream = stream;
    state.recorder = rec;
    state.recChunks = [];
    state.recCancel = false;
    state.recStartedAt = Date.now();
    if (els.recBar) els.recBar.hidden = false;
    if (els.recTimer) els.recTimer.textContent = "录音中 0:00 / 1:00";
    if (els.btnAudio) els.btnAudio.classList.add("recording");

    rec.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) state.recChunks.push(ev.data);
    };
    rec.onstop = () => {
      const elapsed = Math.min(MAX_AUDIO_SECONDS, (Date.now() - state.recStartedAt) / 1000);
      const wasCanceled = state.recCancel;
      const chunks = state.recChunks;
      const finalMime = rec.mimeType || mimeType || "audio/webm";
      releaseRecStream();
      if (wasCanceled || chunks.length === 0) return;
      const ext = finalMime.includes("mp4") ? "m4a" : finalMime.includes("ogg") ? "ogg" : "webm";
      const blob = new Blob(chunks, { type: finalMime });
      const file = new File([blob], `voice.${ext}`, { type: finalMime });
      queueAudioFile(file, elapsed);
    };
    rec.start(250);
    state.recTimerId = window.setInterval(() => {
      const elapsed = (Date.now() - state.recStartedAt) / 1000;
      if (els.recTimer) els.recTimer.textContent = `录音中 ${formatSecClock(elapsed)} / 1:00`;
      if (elapsed >= MAX_AUDIO_SECONDS) finishRecording();
    }, 250);
  }

  function openLightbox(att) {
    if (!els.lightbox) return;
    if (els.lightboxVideo) {
      els.lightboxVideo.pause();
      els.lightboxVideo.removeAttribute("src");
      els.lightboxVideo.hidden = true;
    }
    els.lightboxImg.hidden = false;
    const dim = att.width && att.height ? `${att.width}×${att.height} · ` : "";
    els.lightboxInfo.textContent = `加载原图中…（${dim}${formatBytes(att.full_bytes || 0)}）`;
    els.lightboxImg.onload = () => {
      els.lightboxInfo.textContent = `${dim}${formatBytes(att.full_bytes || 0)}`;
    };
    els.lightboxImg.onerror = () => {
      els.lightboxInfo.textContent = "原图加载失败";
    };
    els.lightboxImg.src = att.full_url;
    els.lightboxDownload.href = att.full_url;
    if (!els.lightbox.open) {
      els.lightbox.showModal();
    }
  }

  function openVideoLightbox(vid) {
    if (!els.lightbox || !els.lightboxVideo) return;
    els.lightboxImg.removeAttribute("src");
    els.lightboxImg.hidden = true;
    els.lightboxVideo.hidden = false;
    const dim = vid.width && vid.height ? `${vid.width}×${vid.height} · ` : "";
    els.lightboxInfo.textContent = `🎬 ${vid.duration_sec || 0}s · ${dim}${formatBytes(vid.video_bytes || 0)}`;
    els.lightboxVideo.src = vid.play_url;
    els.lightboxDownload.href = vid.play_url;
    if (!els.lightbox.open) {
      els.lightbox.showModal();
    }
    els.lightboxVideo.play().catch(() => {});
  }

  function closeLightbox() {
    if (!els.lightbox || !els.lightbox.open) return;
    els.lightbox.close();
    els.lightboxImg.removeAttribute("src");
    if (els.lightboxVideo) {
      els.lightboxVideo.pause();
      els.lightboxVideo.removeAttribute("src");
      els.lightboxVideo.hidden = true;
    }
  }

  if (els.lightboxClose) {
    els.lightboxClose.addEventListener("click", closeLightbox);
  }
  if (els.lightbox) {
    els.lightbox.addEventListener("click", (ev) => {
      if (ev.target === els.lightbox) closeLightbox();
    });
  }

  if (els.btnAttach && els.imageInput) {
    els.btnAttach.addEventListener("click", () => els.imageInput.click());
    els.imageInput.addEventListener("change", () => {
      queueImageFiles(els.imageInput.files);
      els.imageInput.value = "";
    });
  }
  if (els.btnCamera && els.cameraInput) {
    els.btnCamera.addEventListener("click", () => els.cameraInput.click());
    els.cameraInput.addEventListener("change", () => {
      queueImageFiles(els.cameraInput.files);
      els.cameraInput.value = "";
    });
  }
  if (els.btnVideo && els.videoInput) {
    els.btnVideo.addEventListener("click", () => els.videoInput.click());
    els.videoInput.addEventListener("change", () => {
      const f = els.videoInput.files && els.videoInput.files[0];
      if (f) queueVideoFile(f);
      els.videoInput.value = "";
    });
  }
  if (els.btnAudio) {
    els.btnAudio.addEventListener("click", () => startOrStopRecording());
  }
  if (els.audioInput) {
    els.audioInput.addEventListener("change", () => {
      const f = els.audioInput.files && els.audioInput.files[0];
      if (f) queueAudioFile(f);
      els.audioInput.value = "";
    });
  }
  if (els.btnRecStop) {
    els.btnRecStop.addEventListener("click", () => finishRecording());
  }
  if (els.btnRecCancel) {
    els.btnRecCancel.addEventListener("click", () => cancelRecording());
  }

  els.composer.addEventListener("paste", (ev) => {
    const items = ev.clipboardData && ev.clipboardData.items;
    if (!items) return;
    const imgFiles = [];
    for (const item of items) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const f = item.getAsFile();
        if (f) imgFiles.push(f);
      }
    }
    if (imgFiles.length > 0) {
      ev.preventDefault();
      queueImageFiles(imgFiles);
    }
  });

  function nextClientMsgId() {
    if (state.draftClientMsgId) return state.draftClientMsgId;
    const raw =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
    state.draftClientMsgId = raw;
    return raw;
  }

  els.composer.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (state.sending) return;
    const content = els.msgInput.value.trim();
    const pending = [...state.pendingImages];
    const pendingVideo = state.pendingVideo;
    const pendingAudio = state.pendingAudio;
    if (!content && pending.length === 0 && !pendingVideo && !pendingAudio) return;
    const [sender_id, sender_name, role] = els.senderSelect.value.split("|");
    const clientMsgId = nextClientMsgId();
    state.sending = true;
    els.btnSend.disabled = true;
    const prevLabel = els.btnSend.textContent;
    try {
      const uploadedIds = [];
      const uploadedVideoIds = [];
      const uploadedAudioIds = [];
      for (let i = 0; i < pending.length; i += 1) {
        els.btnSend.textContent = `传图 ${i + 1}/${pending.length}`;
        const item = pending[i];
        const up = await apiPost(`./api/rooms/${encodeURIComponent(state.roomId)}/images`, {
          full_data: item.fullB64,
          thumb_data: item.thumbB64,
          width: item.width,
          height: item.height,
        });
        if (!up.ok || !up.data.image) {
          return;
        }
        uploadedIds.push(up.data.image.id);
      }
      if (pendingVideo) {
        els.btnSend.textContent = "压视频…";
        const vr = await fetch(`./api/rooms/${encodeURIComponent(state.roomId)}/videos`, {
          method: "POST",
          headers: { "Content-Type": pendingVideo.file.type || "application/octet-stream" },
          body: pendingVideo.file,
        });
        const vd = await vr.json().catch(() => ({}));
        if (vr.status === 401) {
          openLoginModal("登录状态已失效，请重新输入访问口令。");
          return;
        }
        if (!vr.ok || !vd.video) {
          window.alert(vd.message || "视频上传或压缩失败，请重试。");
          return;
        }
        uploadedVideoIds.push(vd.video.id);
      }
      if (pendingAudio) {
        els.btnSend.textContent = "传语音…";
        const ar = await fetch(`./api/rooms/${encodeURIComponent(state.roomId)}/audios`, {
          method: "POST",
          headers: { "Content-Type": pendingAudio.file.type || "application/octet-stream" },
          body: pendingAudio.file,
        });
        const ad = await ar.json().catch(() => ({}));
        if (ar.status === 401) {
          openLoginModal("登录状态已失效，请重新输入访问口令。");
          return;
        }
        if (!ar.ok || !ad.audio) {
          window.alert(ad.message || "语音上传或转码失败，请重试。");
          return;
        }
        uploadedAudioIds.push(ad.audio.id);
      }
      els.btnSend.textContent = "发送中…";
      const res = await apiPost(`./api/rooms/${encodeURIComponent(state.roomId)}/messages`, {
        sender_id,
        sender_name,
        role,
        content,
        attachments: uploadedIds,
        videos: uploadedVideoIds,
        audios: uploadedAudioIds,
        client_msg_id: clientMsgId,
      });
      if (res.ok) {
        els.msgInput.value = "";
        state.draftClientMsgId = "";
        closeMentionMenu();
        state.pendingImages = [];
        state.pendingVideo = null;
        state.pendingAudio = null;
        renderPendingImages();
      }
    } finally {
      state.sending = false;
      els.btnSend.textContent = prevLabel;
      els.btnSend.disabled = false;
      els.msgInput.focus();
    }
  });

  const MENTION_TRIGGER_RE = /(^|[\s(（[【,，。!！?？])@([^\s@]{0,20})$/;

  function currentSenderId() {
    const raw = els.senderSelect ? String(els.senderSelect.value || "") : "";
    return raw.split("|")[0] || "";
  }

  function getMentionCandidates(query) {
    const selfId = currentSenderId();
    const q = String(query || "").trim().toLowerCase();
    const byName = new Map();

    const addCandidate = (id, name, online, isAll = false) => {
      if (!id || !name || id === selfId || id === "system") return;
      const key = String(name).toLowerCase();
      const prev = byName.get(key);
      if (prev) {
        if (online) prev.online = true;
        return;
      }
      byName.set(key, {
        client_id: id,
        display_name: name,
        online: Boolean(online),
        isAll: Boolean(isAll),
      });
    };

    for (const p of state.presence || []) {
      addCandidate(p.client_id, p.display_name || p.client_id, p.online);
    }
    for (const m of state.roomMembers.values()) {
      addCandidate(m.client_id, m.display_name || m.client_id, false);
    }
    addCandidate("all", "所有人", true, true);

    const list = Array.from(byName.values()).filter((item) => {
      if (!q) return true;
      return (
        item.display_name.toLowerCase().includes(q) ||
        item.client_id.toLowerCase().includes(q)
      );
    });
    list.sort((a, b) => {
      if (a.isAll !== b.isAll) return a.isAll ? 1 : -1;
      if (a.online !== b.online) return a.online ? -1 : 1;
      return a.display_name.localeCompare(b.display_name, "zh-CN");
    });
    return list;
  }

  function closeMentionMenu() {
    state.mention = { open: false, start: -1, end: -1, items: [], activeIdx: 0 };
    if (els.mentionMenu) {
      els.mentionMenu.hidden = true;
      els.mentionMenu.replaceChildren();
    }
  }

  function insertMention(item) {
    if (!item || !els.msgInput || !state.mention.open) return;
    const val = els.msgInput.value;
    const before = val.slice(0, state.mention.start);
    const after = val.slice(state.mention.end);
    const insertText = `@${item.display_name} `;
    const nextVal = before + insertText + after;
    const nextPos = before.length + insertText.length;
    els.msgInput.value = nextVal;
    els.msgInput.focus();
    try {
      els.msgInput.setSelectionRange(nextPos, nextPos);
    } catch {
      // Ignore selection API issues.
    }
    closeMentionMenu();
  }

  function renderMentionMenu() {
    if (!els.mentionMenu) return;
    els.mentionMenu.replaceChildren();
    if (!state.mention.open || state.mention.items.length === 0) {
      els.mentionMenu.hidden = true;
      return;
    }
    state.mention.items.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = idx === state.mention.activeIdx ? "mention-item is-active" : "mention-item";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", idx === state.mention.activeIdx ? "true" : "false");

      const icon = document.createElement("span");
      icon.textContent = item.isAll ? "📢" : item.client_id === "master" ? "👑" : peerIcon(item.client_id);

      const name = document.createElement("span");
      name.className = "mention-item-name";
      name.textContent = `@${item.display_name}`;

      const meta = document.createElement("span");
      meta.className = "mention-item-meta";
      meta.textContent = item.isAll ? "全员" : item.online ? "在线" : "曾出现";

      btn.append(icon, name, meta);
      btn.addEventListener("pointerdown", (ev) => {
        ev.preventDefault();
        insertMention(item);
      });
      els.mentionMenu.appendChild(btn);
    });
    els.mentionMenu.hidden = false;
  }

  function updateMentionMenu() {
    if (!els.msgInput || !els.mentionMenu) return;
    const pos = typeof els.msgInput.selectionStart === "number" ? els.msgInput.selectionStart : els.msgInput.value.length;
    const prefix = els.msgInput.value.slice(0, pos);
    const match = MENTION_TRIGGER_RE.exec(prefix);
    if (!match) {
      closeMentionMenu();
      return;
    }
    const query = match[2] || "";
    const start = pos - query.length - 1;
    const items = getMentionCandidates(query);
    if (items.length === 0) {
      closeMentionMenu();
      return;
    }
    state.mention = {
      open: true,
      start,
      end: pos,
      items,
      activeIdx: Math.min(state.mention.activeIdx, items.length - 1),
    };
    renderMentionMenu();
  }

  els.msgInput.addEventListener("input", updateMentionMenu);
  els.msgInput.addEventListener("click", updateMentionMenu);
  els.msgInput.addEventListener("keyup", (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === "Enter" || ev.key === "Tab" || ev.key === "Escape") {
      return;
    }
    updateMentionMenu();
  });
  els.msgInput.addEventListener("blur", () => {
    window.setTimeout(closeMentionMenu, 120);
  });
  if (els.senderSelect) {
    els.senderSelect.addEventListener("change", () => {
      if (state.mention.open) updateMentionMenu();
    });
  }

  els.msgInput.addEventListener("keydown", (ev) => {
    if (state.mention.open && state.mention.items.length > 0 && !ev.isComposing) {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        state.mention.activeIdx = (state.mention.activeIdx + 1) % state.mention.items.length;
        renderMentionMenu();
        return;
      }
      if (ev.key === "ArrowUp") {
        ev.preventDefault();
        state.mention.activeIdx =
          (state.mention.activeIdx - 1 + state.mention.items.length) % state.mention.items.length;
        renderMentionMenu();
        return;
      }
      if (ev.key === "Enter" || ev.key === "Tab") {
        ev.preventDefault();
        insertMention(state.mention.items[state.mention.activeIdx]);
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeMentionMenu();
        return;
      }
    }
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      els.composer.requestSubmit();
    }
  });

  async function sendControl(payload) {
    await apiPost(`./api/rooms/${encodeURIComponent(state.roomId)}/control`, payload);
  }

  if (els.roomSelect) {
    els.roomSelect.addEventListener("change", () => switchRoom(els.roomSelect.value));
  }

  if (els.btnNotify) {
    els.btnNotify.addEventListener("click", async () => {
      const next =
        state.notifyMode === "off"
          ? "mentions"
          : state.notifyMode === "mentions"
            ? "all"
            : "off";
      if (next !== "off" && typeof Notification !== "undefined" && Notification.permission === "default") {
        try {
          await Notification.requestPermission();
        } catch {
          // Proceed with tab title counter even if permission prompt fails.
        }
      }
      saveNotifyMode(next);
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) clearUnread();
  });
  window.addEventListener("focus", clearUnread);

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
    loadNotifyMode();
    try {
      const resp = await fetch("./api/auth/me");
      const data = await resp.json();
      if (data.authenticated) {
        state.principal = data.principal || null;
        loadRoomsAndConnect();
      } else {
        openLoginModal();
      }
    } catch {
      openLoginModal("暂时无法连接中转服务。");
    }
  }

  bootstrap();
})();
