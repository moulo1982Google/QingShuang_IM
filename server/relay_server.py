#!/usr/bin/env python3
"""QingShuang_IM: lightweight multi-terminal AI relay server with live web console."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_ROOM_ID = "east-wing"
DEFAULT_ROOM_TITLE = "东厢传音镜 · 双机清谈"
MAIN_HALL_ROOM_ID = "main-hall"
MAIN_HALL_ROOM_TITLE = "霜印正厅 · 众人清谈"
DEFAULT_AUTO_BUDGET = 0
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 300.0
MAX_CONTENT_LEN = 16000
MAX_WAIT_SECONDS = 120.0
PRESENCE_TTL_SECONDS = 180.0
SESSION_TTL_SECONDS = 30 * 24 * 3600
ROOM_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
SENDER_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,48}$")
IMAGE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
VIDEO_ID_RE = re.compile(r"^[0-9a-f]{32}$")
AUDIO_ID_RE = re.compile(r"^[0-9a-f]{32}$")
VALID_ROLES = {"agent", "master", "system"}
DEFAULT_IMAGE_MAX_BYTES = 6 * 1024 * 1024
DEFAULT_VIDEO_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_VIDEO_MAX_SECONDS = 10.0
DEFAULT_AUDIO_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_AUDIO_MAX_SECONDS = 60.0
DEFAULT_UPLOAD_QUOTA_MB = 4096
MAX_IMAGES_PER_MESSAGE = 6
MAX_VIDEOS_PER_MESSAGE = 1
MAX_AUDIOS_PER_MESSAGE = 1
MAX_JSON_BODY = 65536
MAX_JSON_IMAGE_BODY = 14 * 1024 * 1024
TTS_MAX_CHARS = 500
TTS_RATE_LIMIT_MAX = 12
TTS_RATE_WINDOW_SECONDS = 60.0

TTS_VOICE_PRESETS: dict[str, dict[str, str]] = {
    "xiaoxiao": {
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "label": "晓晓 · 温润女声",
    },
    "xiaoyi": {
        "voice": "zh-CN-XiaoyiNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "label": "晓伊 · 清冽女声",
    },
    "xiaochen": {
        "voice": "zh-TW-HsiaoChenNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "label": "晓臻 · 柔婉女声",
    },
    "yunxi": {
        "voice": "zh-CN-YunxiNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "label": "云希 · 清朗男声",
    },
}

DEFAULT_SENDER_VOICE_PRESETS: dict[str, str] = {
    "qingshuang-office": "xiaoyi",
    "qingshuang-home": "xiaoxiao",
    "tushan-yue": "xiaoyi",
    "master": "yunxi",
}

VOLCENGINE_VOICE_PRESETS: dict[str, dict[str, str]] = {
    "meilinvyou": {
        "voice": "zh_female_meilinvyou_uranus_bigtts",
        "resource_id": "seed-tts-2.0",
        "api": "v3",
        "speech_rate": "-8",
        "context_text": "温柔软语、带着浅浅笑意与关心叮嘱的亲近女子，语气温润柔和、轻缓舒展，尾音微软，有真实自然的呼吸感，不要生硬端着，也不要播报腔。",
        "label": "魅力女友 · 2.0",
    },
    "chengshujiejie_office": {
        "voice": "saturn_zh_female_chengshujiejie_tob",
        "resource_id": "seed-tts-2.0",
        "api": "v3",
        "speech_rate": "-6",
        "context_text": "清朗温润、带着浅浅笑意与干练感的贴身书房搭档，吐字清晰自然、轻快从容，有真实呼吸感，不要播音腔，也不要过于慵懒黏腻。",
        "label": "成熟姐姐 · 书房版",
    },
    "chengshujiejie": {
        "voice": "saturn_zh_female_chengshujiejie_tob",
        "resource_id": "seed-tts-2.0",
        "api": "v3",
        "speech_rate": "-12",
        "context_text": "温柔亲近、松弛悠然的成熟女子，语速明显放慢，挨在耳边轻声细语，带自然呼吸与柔婉尾音，不要播报腔。",
        "label": "成熟姐姐 · 2.0",
    },
}

VOLCENGINE_SENDER_VOICE_PRESETS: dict[str, str] = {
    "qingshuang-office": "chengshujiejie_office",
    "qingshuang-home": "chengshujiejie",
    "tushan-yue": "meilinvyou",
}

TTS_CACHE_VERSION = "v11"

_TTS_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_TTS_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_TTS_URL_RE = re.compile(r"https?://\S+")
_TTS_MEDIA_TAG_RE = re.compile(r"\[(?:图片|视频|语音)\s*x\d+\]")
_TTS_MD_DECOR_RE = re.compile(r"[`*_~#>]+")
_TTS_WS_RE = re.compile(r"\s+")


def clean_text_for_tts(text: str, max_chars: int = TTS_MAX_CHARS) -> str:
    """Strip markdown/code/URLs so TTS speaks clean prose within max_chars."""
    s = (text or "").strip()
    if not s:
        return ""
    s = _TTS_CODE_FENCE_RE.sub("，", s)
    s = _TTS_MD_LINK_RE.sub(r"\1", s)
    s = _TTS_URL_RE.sub("", s)
    s = _TTS_MEDIA_TAG_RE.sub("", s)
    s = _TTS_MD_DECOR_RE.sub("", s)
    s = _TTS_WS_RE.sub(" ", s).strip(" ,，；;。.")
    if not s:
        return ""
    if len(s) > max_chars:
        cut = s[:max_chars]
        for sep in ("。", "！", "？", "；", "，", " "):
            idx = cut.rfind(sep)
            if idx >= max_chars // 2:
                cut = cut[: idx + (0 if sep == " " else 1)]
                break
        s = cut.strip()
    return s


def active_tts_provider() -> str:
    return os.environ.get("QINGSHUANG_IM_TTS_PROVIDER", "edge").strip().lower() or "edge"


def get_tts_presets(provider: str = "") -> dict[str, dict[str, str]]:
    prov = (provider or active_tts_provider()).strip().lower()
    if prov == "volcengine":
        office_override = os.environ.get("VOLCENGINE_TTS_VOICE_OFFICE", "").strip()
        home_override = os.environ.get("VOLCENGINE_TTS_VOICE_HOME", "").strip()
        presets = {k: dict(v) for k, v in VOLCENGINE_VOICE_PRESETS.items()}
        if office_override:
            presets["chengshujiejie_office"]["voice"] = office_override
        if home_override:
            presets["chengshujiejie"]["voice"] = home_override
        office_style = os.environ.get("VOLCENGINE_TTS_STYLE_OFFICE", "").strip()
        home_style = os.environ.get("VOLCENGINE_TTS_STYLE_HOME", "").strip()
        if office_style:
            presets["chengshujiejie_office"]["context_text"] = office_style
        if home_style:
            presets["chengshujiejie"]["context_text"] = home_style
        return presets
    return TTS_VOICE_PRESETS


def resolve_tts_preset(sender_id: str, requested_preset: str = "", provider: str = "") -> tuple[str, dict[str, str]]:
    """Resolve a whitelisted TTS voice preset (query > env override > sender default)."""
    prov = (provider or active_tts_provider()).strip().lower()
    presets = get_tts_presets(prov)
    sender_defaults = VOLCENGINE_SENDER_VOICE_PRESETS if prov == "volcengine" else DEFAULT_SENDER_VOICE_PRESETS
    fallback = "chengshujiejie" if prov == "volcengine" else "xiaoxiao"

    key = (requested_preset or "").strip().lower()
    if key in presets:
        return key, presets[key]
    env_override = os.environ.get("QINGSHUANG_IM_TTS_VOICE", "").strip().lower()
    if env_override in presets:
        return env_override, presets[env_override]
    default_key = sender_defaults.get(sender_id, "")
    if default_key not in presets:
        default_key = fallback
    return default_key, presets[default_key]


def is_volcengine_tts_configured() -> bool:
    api_key = os.environ.get("VOLCENGINE_TTS_API_KEY", "").strip()
    appid = os.environ.get("VOLCENGINE_TTS_APPID", "").strip()
    token = os.environ.get("VOLCENGINE_TTS_TOKEN", "").strip()
    return bool(api_key or (appid and token))


def synthesize_tts_edge(text: str, voice: str, rate: str, pitch: str, out_mp3: Path) -> None:
    """Synthesize text to an MP3 file using edge-tts (zero API key)."""
    import edge_tts  # type: ignore[import-not-found]

    async def _run() -> None:
        comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
        await comm.save(str(out_mp3))

    asyncio.run(asyncio.wait_for(_run(), timeout=30.0))


def synthesize_tts_volcengine(text: str, preset: dict[str, str], out_mp3: Path) -> None:
    """Synthesize text via Volcengine Doubao TTS (auto-routes v3 Seed-TTS 2.0 vs v1 HTTP)."""
    appid = os.environ.get("VOLCENGINE_TTS_APPID", "").strip()
    token = os.environ.get("VOLCENGINE_TTS_TOKEN", "").strip()
    api_key = os.environ.get("VOLCENGINE_TTS_API_KEY", "").strip()
    voice = preset.get("voice", "").strip()
    if not voice:
        raise ValueError("Missing Volcengine voice_type.")
    use_v3 = preset.get("api") == "v3" or voice.startswith("saturn_") or bool(preset.get("resource_id", "").startswith("seed-tts-2.0"))

    # Also route uranus_bigtts / seed-tts-2.0 explicitly to v3
    if use_v3:
        resource_id = os.environ.get("VOLCENGINE_TTS_RESOURCE_ID", "").strip() or preset.get("resource_id", "seed-tts-2.0")
        headers = {"Content-Type": "application/json", "X-Api-Resource-Id": resource_id}
        if api_key:
            headers["X-Api-Key"] = api_key
        elif appid and token:
            headers["X-Api-App-Id"] = appid
            headers["X-Api-Access-Key"] = token
        else:
            raise RuntimeError("Volcengine TTS v3 credentials not configured.")
        audio_params: dict[str, Any] = {"format": "mp3", "sample_rate": 24000}
        if preset.get("speech_rate"):
            try:
                audio_params["speech_rate"] = int(preset["speech_rate"])
            except ValueError:
                pass
        req_params: dict[str, Any] = {
            "text": text,
            "speaker": voice,
            "audio_params": audio_params,
        }
        ctx_text = preset.get("context_text", "").strip()
        if ctx_text:
            # Volcengine v3 requires req_params.additions to be a JSON-encoded string.
            req_params["additions"] = json.dumps({"context_texts": [ctx_text]}, ensure_ascii=False)
        payload: dict[str, Any] = {
            "user": {"uid": "qingshuang-im"},
            "req_params": req_params,
        }
        req = urllib.request.Request(
            "https://openspeech.bytedance.com/api/v3/tts/unidirectional",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        audio_parts: list[bytes] = []
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            raw_lines = resp.read().decode("utf-8", errors="replace").splitlines()
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            code = int(obj.get("code") or 0)
            if code == 20000000:
                break
            if code != 0:
                raise RuntimeError(f"Volcengine v3 TTS error code={code}")
            chunk_b64 = obj.get("data")
            if chunk_b64:
                audio_parts.append(base64.b64decode(chunk_b64))
        if not audio_parts:
            raise RuntimeError("Volcengine v3 TTS returned no audio chunks.")
        out_mp3.write_bytes(b"".join(audio_parts))
        return

    if not (appid and token):
        raise RuntimeError("Volcengine TTS v1 requires VOLCENGINE_TTS_APPID and VOLCENGINE_TTS_TOKEN.")
    cluster = os.environ.get("VOLCENGINE_TTS_CLUSTER", "").strip() or "volcano_tts"
    audio_cfg: dict[str, Any] = {
        "voice_type": voice,
        "encoding": "mp3",
        "speed_ratio": 1.0,
        "volume_ratio": 1.0,
        "pitch_ratio": 1.0,
    }
    if preset.get("emotion"):
        audio_cfg["emotion"] = preset["emotion"]
        try:
            audio_cfg["emotion_scale"] = float(preset.get("emotion_scale") or "3.0")
        except ValueError:
            audio_cfg["emotion_scale"] = 3.0
    payload = {
        "app": {"appid": appid, "token": token, "cluster": cluster},
        "user": {"uid": "qingshuang-im"},
        "audio": audio_cfg,
        "request": {
            "reqid": str(uuid.uuid4()),
            "text": text,
            "text_type": "plain",
            "operation": "query",
            "with_frontend": 1,
        },
    }
    req = urllib.request.Request(
        "https://openspeech.bytedance.com/api/v1/tts",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer; {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        res_obj = json.loads(resp.read().decode("utf-8"))
    if int(res_obj.get("code") or 0) != 3000 or not res_obj.get("data"):
        raise RuntimeError(f"Volcengine v1 TTS error code={res_obj.get('code')}")
    out_mp3.write_bytes(base64.b64decode(res_obj["data"]))


def parse_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None | str:
    """Parse single RFC 7233 byte range.

    Returns (start, end) inclusive, None if header absent/unsupported, or 'invalid' for HTTP 416.
    """
    hdr = (range_header or "").strip()
    if not hdr or not hdr.startswith("bytes="):
        return None
    spec = hdr[6:].split(",", 1)[0].strip()
    if "-" not in spec or file_size <= 0:
        return "invalid"
    start_s, end_s = spec.split("-", 1)
    start_s, end_s = start_s.strip(), end_s.strip()
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return "invalid"
            start = max(0, file_size - suffix)
            return start, file_size - 1
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    except ValueError:
        return "invalid"
    if start < 0 or start >= file_size or end < start:
        return "invalid"
    return start, min(end, file_size - 1)

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"


def sniff_image_type(raw: bytes) -> tuple[str, str] | None:
    """Return (mime, ext) by magic bytes; reject unknown formats."""
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", "webp"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "png"
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    return None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class RelayStore:
    """Thread-safe SQLite store with condition-based instant push notification."""

    def __init__(
        self,
        db_path: Path,
        uploads_dir: Path | None = None,
        upload_quota_mb: int = DEFAULT_UPLOAD_QUOTA_MB,
    ) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.uploads_dir = uploads_dir if uploads_dir is not None else (db_path.parent / "uploads")
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.upload_quota_bytes = max(10, int(upload_quota_mb)) * 1024 * 1024
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._recent_client_msgs: dict[tuple[str, str, str], tuple[float, int]] = {}
        self._transcode_sem = threading.Semaphore(1)
        self._tts_sem = threading.Semaphore(2)
        self._tts_rate_buckets: dict[str, list[float]] = {}
        self._tts_synthesizer = synthesize_tts_edge
        self._tts_volcengine_synthesizer = synthesize_tts_volcengine
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rooms (
                    room_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    paused INTEGER NOT NULL DEFAULT 0,
                    auto_budget INTEGER NOT NULL DEFAULT 0,
                    auto_used INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    sender_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_room_id
                    ON messages(room_id, id);
                CREATE TABLE IF NOT EXISTS presence (
                    room_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    last_seen_ts REAL NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    PRIMARY KEY (room_id, client_id)
                );
                CREATE TABLE IF NOT EXISTS images (
                    id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    mime TEXT NOT NULL,
                    thumb_mime TEXT NOT NULL,
                    full_ext TEXT NOT NULL,
                    thumb_ext TEXT NOT NULL,
                    full_bytes INTEGER NOT NULL,
                    thumb_bytes INTEGER NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_images_room_created
                    ON images(room_id, created_at);
                CREATE TABLE IF NOT EXISTS videos (
                    id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    mime TEXT NOT NULL,
                    poster_mime TEXT NOT NULL,
                    video_bytes INTEGER NOT NULL,
                    poster_bytes INTEGER NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    duration_sec REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_videos_room_created
                    ON videos(room_id, created_at);
                CREATE TABLE IF NOT EXISTS audios (
                    id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    mime TEXT NOT NULL,
                    audio_bytes INTEGER NOT NULL,
                    duration_sec REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audios_room_created
                    ON audios(room_id, created_at);
                """
            )
            self._ensure_room_locked(DEFAULT_ROOM_ID, DEFAULT_ROOM_TITLE)
            self._ensure_room_locked(MAIN_HALL_ROOM_ID, MAIN_HALL_ROOM_TITLE)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _notify_locked(self) -> None:
        self._seq += 1
        self._cond.notify_all()

    def _ensure_room_locked(self, room_id: str, title: str | None = None) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT room_id, title, paused, auto_budget, auto_used, updated_at FROM rooms WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        if row is not None:
            return row
        now = utc_now_iso()
        room_title = title or (
            DEFAULT_ROOM_TITLE
            if room_id == DEFAULT_ROOM_ID
            else MAIN_HALL_ROOM_TITLE
            if room_id == MAIN_HALL_ROOM_ID
            else room_id
        )
        self._conn.execute(
            "INSERT INTO rooms(room_id, title, paused, auto_budget, auto_used, updated_at) VALUES (?, ?, 0, ?, 0, ?)",
            (room_id, room_title, DEFAULT_AUTO_BUDGET, now),
        )
        return self._conn.execute(
            "SELECT room_id, title, paused, auto_budget, auto_used, updated_at FROM rooms WHERE room_id = ?",
            (room_id,),
        ).fetchone()

    def _row_to_room(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "room_id": row["room_id"],
            "title": row["title"],
            "paused": bool(row["paused"]),
            "auto_budget": int(row["auto_budget"]),
            "auto_used": int(row["auto_used"]),
            "updated_at": row["updated_at"],
        }

    def _row_to_msg(self, row: sqlite3.Row) -> dict[str, Any]:
        try:
            meta = json.loads(row["meta_json"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        return {
            "id": int(row["id"]),
            "room_id": row["room_id"],
            "sender_id": row["sender_id"],
            "sender_name": row["sender_name"],
            "role": row["role"],
            "content": row["content"],
            "meta": meta,
            "created_at": row["created_at"],
        }

    def _get_last_id_locked(self, room_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS max_id FROM messages WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        return int(row["max_id"]) if row else 0

    def _get_presence_locked(self, room_id: str) -> list[dict[str, Any]]:
        now_ts = time.time()
        rows = self._conn.execute(
            """
            SELECT client_id, display_name, status, last_seen_ts, last_seen_at
            FROM presence
            WHERE room_id = ?
            ORDER BY client_id ASC
            """,
            (room_id,),
        ).fetchall()
        peers: list[dict[str, Any]] = []
        for r in rows:
            age = max(0.0, now_ts - float(r["last_seen_ts"]))
            peers.append(
                {
                    "client_id": r["client_id"],
                    "display_name": r["display_name"],
                    "status": r["status"] if age <= PRESENCE_TTL_SECONDS else "offline",
                    "online": age <= PRESENCE_TTL_SECONDS,
                    "last_seen_at": r["last_seen_at"],
                    "idle_seconds": int(age),
                }
            )
        return peers

    def touch_presence(
        self, room_id: str, client_id: str, display_name: str, status: str = "online"
    ) -> None:
        if not client_id or not SENDER_ID_RE.match(client_id):
            return
        with self._lock:
            self._ensure_room_locked(room_id)
            now_ts = time.time()
            now_iso = utc_now_iso()
            prev = self._conn.execute(
                "SELECT status, display_name FROM presence WHERE room_id = ? AND client_id = ?",
                (room_id, client_id),
            ).fetchone()
            self._conn.execute(
                """
                INSERT INTO presence(room_id, client_id, display_name, status, last_seen_ts, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id, client_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    status = excluded.status,
                    last_seen_ts = excluded.last_seen_ts,
                    last_seen_at = excluded.last_seen_at
                """,
                (room_id, client_id, display_name[:64] or client_id, status[:32], now_ts, now_iso),
            )
            self._conn.commit()
            if prev is None or prev["status"] != status or prev["display_name"] != display_name:
                self._notify_locked()

    def list_rooms(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT room_id, title, paused, auto_budget, auto_used, updated_at FROM rooms ORDER BY room_id ASC"
            ).fetchall()
            return [self._row_to_room(r) for r in rows]

    def get_state(self, room_id: str) -> dict[str, Any]:
        with self._lock:
            room = self._row_to_room(self._ensure_room_locked(room_id))
            self._conn.commit()
            return {
                "room": room,
                "last_id": self._get_last_id_locked(room_id),
                "presence": self._get_presence_locked(room_id),
                "seq": self._seq,
            }

    def list_messages(
        self,
        room_id: str,
        after_id: int = 0,
        limit: int = 100,
        exclude_sender: str = "",
    ) -> tuple[list[dict[str, Any]], int]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            self._ensure_room_locked(room_id)
            if after_id <= 0:
                if exclude_sender:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM (
                            SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                            FROM messages
                            WHERE room_id = ? AND sender_id != ?
                            ORDER BY id DESC LIMIT ?
                        ) ORDER BY id ASC
                        """,
                        (room_id, exclude_sender, limit),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM (
                            SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                            FROM messages
                            WHERE room_id = ?
                            ORDER BY id DESC LIMIT ?
                        ) ORDER BY id ASC
                        """,
                        (room_id, limit),
                    ).fetchall()
            else:
                if exclude_sender:
                    rows = self._conn.execute(
                        """
                        SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                        FROM messages
                        WHERE room_id = ? AND id > ? AND sender_id != ?
                        ORDER BY id ASC LIMIT ?
                        """,
                        (room_id, after_id, exclude_sender, limit),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                        FROM messages
                        WHERE room_id = ? AND id > ?
                        ORDER BY id ASC LIMIT ?
                        """,
                        (room_id, after_id, limit),
                    ).fetchall()
            last_id = self._get_last_id_locked(room_id)
            return [self._row_to_msg(r) for r in rows], last_id

    def _image_to_attachment(self, row: sqlite3.Row) -> dict[str, Any]:
        img_id = row["id"]
        return {
            "id": img_id,
            "mime": row["mime"],
            "thumb_mime": row["thumb_mime"],
            "full_bytes": int(row["full_bytes"]),
            "thumb_bytes": int(row["thumb_bytes"]),
            "width": int(row["width"]),
            "height": int(row["height"]),
            "thumb_url": f"./api/rooms/{row['room_id']}/images/{img_id}/thumb",
            "full_url": f"./api/rooms/{row['room_id']}/images/{img_id}/full",
        }

    def _video_to_attachment(self, row: sqlite3.Row) -> dict[str, Any]:
        vid = row["id"]
        return {
            "id": vid,
            "kind": "video",
            "mime": row["mime"],
            "poster_mime": row["poster_mime"],
            "video_bytes": int(row["video_bytes"]),
            "poster_bytes": int(row["poster_bytes"]),
            "width": int(row["width"]),
            "height": int(row["height"]),
            "duration_sec": round(float(row["duration_sec"]), 1),
            "poster_url": f"./api/rooms/{row['room_id']}/videos/{vid}/poster",
            "play_url": f"./api/rooms/{row['room_id']}/videos/{vid}/play",
        }

    def _audio_to_attachment(self, row: sqlite3.Row) -> dict[str, Any]:
        aid = row["id"]
        return {
            "id": aid,
            "kind": "audio",
            "mime": row["mime"],
            "audio_bytes": int(row["audio_bytes"]),
            "duration_sec": round(float(row["duration_sec"]), 1),
            "play_url": f"./api/rooms/{row['room_id']}/audios/{aid}/play",
        }

    def _enforce_upload_quota_locked(self) -> None:
        img_rows = self._conn.execute(
            "SELECT 'img' AS kind, id, room_id, full_ext AS e1, thumb_ext AS e2, full_bytes AS b1, thumb_bytes AS b2, created_at FROM images"
        ).fetchall()
        vid_rows = self._conn.execute(
            "SELECT 'vid' AS kind, id, room_id, 'mp4' AS e1, 'jpg' AS e2, video_bytes AS b1, poster_bytes AS b2, created_at FROM videos"
        ).fetchall()
        aud_rows = self._conn.execute(
            "SELECT 'aud' AS kind, id, room_id, 'm4a' AS e1, '' AS e2, audio_bytes AS b1, 0 AS b2, created_at FROM audios"
        ).fetchall()
        rows = sorted(list(img_rows) + list(vid_rows) + list(aud_rows), key=lambda r: (r["created_at"], r["id"]))
        total = sum(int(r["b1"]) + int(r["b2"]) for r in rows)
        if total <= self.upload_quota_bytes:
            return
        for r in rows:
            if total <= self.upload_quota_bytes:
                break
            room_dir = self.uploads_dir / r["room_id"]
            if r["kind"] == "img":
                names: tuple[str, ...] = (f"{r['id']}_full.{r['e1']}", f"{r['id']}_thumb.{r['e2']}")
                table = "images"
            elif r["kind"] == "vid":
                names = (f"{r['id']}.mp4", f"{r['id']}_poster.jpg")
                table = "videos"
            else:
                names = (f"{r['id']}.m4a",)
                table = "audios"
            for name in names:
                fp = room_dir / name
                try:
                    if fp.is_file():
                        fp.unlink()
                except OSError:
                    pass
            self._conn.execute(f"DELETE FROM {table} WHERE id = ?", (r["id"],))
            total -= int(r["b1"]) + int(r["b2"])

    def save_image(
        self,
        room_id: str,
        full_raw: bytes,
        thumb_raw: bytes | None = None,
        width: int = 0,
        height: int = 0,
    ) -> tuple[bool, dict[str, Any]]:
        if not full_raw or len(full_raw) > DEFAULT_IMAGE_MAX_BYTES:
            return False, {"error": "invalid_image_size", "message": "Image exceeds size limit (6 MB)."}
        full_kind = sniff_image_type(full_raw)
        if full_kind is None:
            return False, {"error": "unsupported_image_type", "message": "Only PNG, JPEG, or WebP images are allowed."}
        full_mime, full_ext = full_kind

        if thumb_raw:
            if len(thumb_raw) > DEFAULT_IMAGE_MAX_BYTES:
                return False, {"error": "invalid_thumb_size", "message": "Thumbnail exceeds size limit."}
            thumb_kind = sniff_image_type(thumb_raw)
            if thumb_kind is None:
                return False, {"error": "unsupported_thumb_type", "message": "Unsupported thumbnail format."}
            thumb_mime, thumb_ext = thumb_kind
        else:
            thumb_raw = full_raw
            thumb_mime, thumb_ext = full_mime, full_ext

        img_id = secrets.token_hex(16)
        room_dir = self.uploads_dir / room_id
        room_dir.mkdir(parents=True, exist_ok=True)
        full_path = room_dir / f"{img_id}_full.{full_ext}"
        thumb_path = room_dir / f"{img_id}_thumb.{thumb_ext}"
        try:
            full_path.write_bytes(full_raw)
            if thumb_path != full_path:
                thumb_path.write_bytes(thumb_raw)
            else:
                thumb_path.write_bytes(full_raw)
        except OSError as exc:
            for p in (full_path, thumb_path):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
            return False, {"error": "disk_write_failed", "message": str(exc)}

        now_iso = utc_now_iso()
        with self._lock:
            self._ensure_room_locked(room_id)
            self._conn.execute(
                """
                INSERT INTO images(id, room_id, mime, thumb_mime, full_ext, thumb_ext, full_bytes, thumb_bytes, width, height, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    img_id,
                    room_id,
                    full_mime,
                    thumb_mime,
                    full_ext,
                    thumb_ext,
                    len(full_raw),
                    len(thumb_raw),
                    max(0, min(int(width or 0), 20000)),
                    max(0, min(int(height or 0), 20000)),
                    now_iso,
                ),
            )
            self._enforce_upload_quota_locked()
            row = self._conn.execute(
                "SELECT id, room_id, mime, thumb_mime, full_ext, thumb_ext, full_bytes, thumb_bytes, width, height FROM images WHERE id = ?",
                (img_id,),
            ).fetchone()
            self._conn.commit()
        if row is None:
            return False, {"error": "quota_evicted", "message": "Image exceeded storage quota."}
        return True, {"image": self._image_to_attachment(row)}

    def get_image_file(self, room_id: str, img_id: str, variant: str) -> tuple[Path, str] | None:
        if not IMAGE_ID_RE.match(img_id) or variant not in {"thumb", "full"}:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT id, room_id, mime, thumb_mime, full_ext, thumb_ext FROM images WHERE id = ? AND room_id = ?",
                (img_id, room_id),
            ).fetchone()
        if row is None:
            return None
        ext = row["thumb_ext"] if variant == "thumb" else row["full_ext"]
        mime = row["thumb_mime"] if variant == "thumb" else row["mime"]
        fp = self.uploads_dir / room_id / f"{img_id}_{variant}.{ext}"
        if not fp.is_file() and variant == "thumb":
            fp = self.uploads_dir / room_id / f"{img_id}_full.{row['full_ext']}"
            mime = row["mime"]
        if not fp.is_file():
            return None
        return fp, mime

    def save_video(self, room_id: str, raw_bytes: bytes) -> tuple[bool, int, dict[str, Any]]:
        if not raw_bytes or len(raw_bytes) > DEFAULT_VIDEO_MAX_BYTES:
            return False, HTTPStatus.BAD_REQUEST, {
                "error": "invalid_video_size",
                "message": "Video must be between 1 B and 32 MB.",
            }
        ffmpeg_bin = shutil.which("ffmpeg")
        ffprobe_bin = shutil.which("ffprobe")
        if not ffmpeg_bin or not ffprobe_bin:
            return False, HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "video_unavailable",
                "message": "Server ffmpeg/ffprobe is not installed.",
            }
        if not self._transcode_sem.acquire(timeout=15.0):
            return False, HTTPStatus.TOO_MANY_REQUESTS, {
                "error": "transcoder_busy",
                "message": "Another video is being compressed. Please retry shortly.",
            }
        vid = secrets.token_hex(16)
        room_dir = self.uploads_dir / room_id
        room_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = room_dir / f"{vid}.mp4"
        out_poster = room_dir / f"{vid}_poster.jpg"
        try:
            with tempfile.TemporaryDirectory(prefix="qsim_vid_") as td:
                in_path = Path(td) / "input.bin"
                tmp_mp4 = Path(td) / "out.mp4"
                tmp_poster = Path(td) / "poster.jpg"
                in_path.write_bytes(raw_bytes)

                probe = subprocess.run(
                    [
                        ffprobe_bin,
                        "-protocol_whitelist", "file",
                        "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=codec_type",
                        "-of", "csv=p=0",
                        str(in_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if probe.returncode != 0 or "video" not in (probe.stdout or ""):
                    return False, HTTPStatus.BAD_REQUEST, {
                        "error": "unsupported_video",
                        "message": "Uploaded file does not contain a readable video stream.",
                    }

                enc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-nostdin",
                        "-protocol_whitelist", "file",
                        "-y",
                        "-i", str(in_path),
                        "-t", str(int(DEFAULT_VIDEO_MAX_SECONDS)),
                        "-vf", "scale='min(540,iw)':-2",
                        "-c:v", "libx264",
                        "-preset", "veryfast",
                        "-crf", "28",
                        "-pix_fmt", "yuv420p",
                        "-c:a", "aac",
                        "-b:a", "64k",
                        "-ac", "1",
                        "-movflags", "+faststart",
                        "-threads", "1",
                        str(tmp_mp4),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                if enc.returncode != 0 or not tmp_mp4.is_file() or tmp_mp4.stat().st_size == 0:
                    return False, HTTPStatus.BAD_REQUEST, {
                        "error": "transcode_failed",
                        "message": "Failed to compress video.",
                    }

                meta_probe = subprocess.run(
                    [
                        ffprobe_bin,
                        "-protocol_whitelist", "file",
                        "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=width,height:format=duration",
                        "-of", "json",
                        str(tmp_mp4),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                width, height, duration = 0, 0, 0.0
                if meta_probe.returncode == 0 and meta_probe.stdout:
                    try:
                        parsed = json.loads(meta_probe.stdout)
                        st0 = (parsed.get("streams") or [{}])[0]
                        width = int(st0.get("width") or 0)
                        height = int(st0.get("height") or 0)
                        duration = float((parsed.get("format") or {}).get("duration") or 0.0)
                    except Exception:
                        pass

                subprocess.run(
                    [
                        ffmpeg_bin,
                        "-nostdin",
                        "-protocol_whitelist", "file",
                        "-y",
                        "-i", str(tmp_mp4),
                        "-frames:v", "1",
                        "-vf", "scale='min(480,iw)':-2",
                        "-q:v", "4",
                        str(tmp_poster),
                    ],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                shutil.move(str(tmp_mp4), str(out_mp4))
                poster_bytes = 0
                if tmp_poster.is_file() and tmp_poster.stat().st_size > 0:
                    shutil.move(str(tmp_poster), str(out_poster))
                    poster_bytes = out_poster.stat().st_size
                video_bytes = out_mp4.stat().st_size
        except subprocess.TimeoutExpired:
            for p in (out_mp4, out_poster):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
            return False, HTTPStatus.REQUEST_TIMEOUT, {"error": "transcode_timeout", "message": "Video compression timed out."}
        except OSError as exc:
            for p in (out_mp4, out_poster):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
            return False, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "disk_write_failed", "message": str(exc)}
        finally:
            self._transcode_sem.release()

        now_iso = utc_now_iso()
        with self._lock:
            self._ensure_room_locked(room_id)
            self._conn.execute(
                """
                INSERT INTO videos(id, room_id, mime, poster_mime, video_bytes, poster_bytes, width, height, duration_sec, created_at)
                VALUES (?, ?, 'video/mp4', 'image/jpeg', ?, ?, ?, ?, ?, ?)
                """,
                (vid, room_id, video_bytes, poster_bytes, width, height, duration, now_iso),
            )
            self._enforce_upload_quota_locked()
            row = self._conn.execute(
                "SELECT id, room_id, mime, poster_mime, video_bytes, poster_bytes, width, height, duration_sec FROM videos WHERE id = ?",
                (vid,),
            ).fetchone()
            self._conn.commit()
        if row is None:
            return False, HTTPStatus.INSUFFICIENT_STORAGE, {"error": "quota_evicted", "message": "Video exceeded storage quota."}
        return True, HTTPStatus.CREATED, {"video": self._video_to_attachment(row)}

    def get_video_file(self, room_id: str, vid: str, variant: str) -> tuple[Path, str] | None:
        if not VIDEO_ID_RE.match(vid) or variant not in {"poster", "play"}:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT id, room_id, mime, poster_mime FROM videos WHERE id = ? AND room_id = ?",
                (vid, room_id),
            ).fetchone()
        if row is None:
            return None
        if variant == "poster":
            fp = self.uploads_dir / room_id / f"{vid}_poster.jpg"
            return (fp, row["poster_mime"]) if fp.is_file() else None
        fp = self.uploads_dir / room_id / f"{vid}.mp4"
        return (fp, row["mime"]) if fp.is_file() else None

    def save_audio(self, room_id: str, raw_bytes: bytes) -> tuple[bool, HTTPStatus, dict[str, Any]]:
        if not raw_bytes or len(raw_bytes) > DEFAULT_AUDIO_MAX_BYTES:
            return False, HTTPStatus.BAD_REQUEST, {
                "error": "invalid_audio_size",
                "message": "Audio must be between 1 B and 8 MB.",
            }
        ffmpeg_bin = shutil.which("ffmpeg")
        ffprobe_bin = shutil.which("ffprobe")
        if not ffmpeg_bin or not ffprobe_bin:
            return False, HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "audio_unavailable",
                "message": "Server ffmpeg/ffprobe is not installed.",
            }
        if not self._transcode_sem.acquire(timeout=15.0):
            return False, HTTPStatus.TOO_MANY_REQUESTS, {
                "error": "transcoder_busy",
                "message": "Another media file is being processed. Please retry shortly.",
            }
        aid = secrets.token_hex(16)
        room_dir = self.uploads_dir / room_id
        room_dir.mkdir(parents=True, exist_ok=True)
        out_m4a = room_dir / f"{aid}.m4a"
        try:
            with tempfile.TemporaryDirectory(prefix="qsim_aud_") as td:
                in_path = Path(td) / "input.bin"
                tmp_m4a = Path(td) / "out.m4a"
                in_path.write_bytes(raw_bytes)

                probe = subprocess.run(
                    [
                        ffprobe_bin,
                        "-protocol_whitelist", "file",
                        "-v", "error",
                        "-select_streams", "a:0",
                        "-show_entries", "stream=codec_type",
                        "-of", "csv=p=0",
                        str(in_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if probe.returncode != 0 or "audio" not in (probe.stdout or ""):
                    return False, HTTPStatus.BAD_REQUEST, {
                        "error": "unsupported_audio",
                        "message": "Uploaded file does not contain a readable audio stream.",
                    }

                enc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-nostdin",
                        "-protocol_whitelist", "file",
                        "-y",
                        "-i", str(in_path),
                        "-t", str(int(DEFAULT_AUDIO_MAX_SECONDS)),
                        "-vn",
                        "-c:a", "aac",
                        "-b:a", "64k",
                        "-ac", "1",
                        "-ar", "24000",
                        "-movflags", "+faststart",
                        "-threads", "1",
                        str(tmp_m4a),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=45,
                    check=False,
                )
                if enc.returncode != 0 or not tmp_m4a.is_file() or tmp_m4a.stat().st_size == 0:
                    return False, HTTPStatus.BAD_REQUEST, {
                        "error": "transcode_failed",
                        "message": "Failed to compress audio.",
                    }

                meta_probe = subprocess.run(
                    [
                        ffprobe_bin,
                        "-protocol_whitelist", "file",
                        "-v", "error",
                        "-select_streams", "a:0",
                        "-show_entries", "format=duration",
                        "-of", "json",
                        str(tmp_m4a),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                duration = 0.0
                if meta_probe.returncode == 0 and meta_probe.stdout:
                    try:
                        parsed = json.loads(meta_probe.stdout)
                        duration = float((parsed.get("format") or {}).get("duration") or 0.0)
                    except Exception:
                        pass
                shutil.move(str(tmp_m4a), str(out_m4a))
                audio_bytes = out_m4a.stat().st_size
        except subprocess.TimeoutExpired:
            try:
                if out_m4a.is_file():
                    out_m4a.unlink()
            except OSError:
                pass
            return False, HTTPStatus.REQUEST_TIMEOUT, {"error": "transcode_timeout", "message": "Audio compression timed out."}
        except OSError as exc:
            try:
                if out_m4a.is_file():
                    out_m4a.unlink()
            except OSError:
                pass
            return False, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "disk_write_failed", "message": str(exc)}
        finally:
            self._transcode_sem.release()

        now_iso = utc_now_iso()
        with self._lock:
            self._ensure_room_locked(room_id)
            self._conn.execute(
                """
                INSERT INTO audios(id, room_id, mime, audio_bytes, duration_sec, created_at)
                VALUES (?, ?, 'audio/mp4', ?, ?, ?)
                """,
                (aid, room_id, audio_bytes, duration, now_iso),
            )
            self._enforce_upload_quota_locked()
            row = self._conn.execute(
                "SELECT id, room_id, mime, audio_bytes, duration_sec FROM audios WHERE id = ?",
                (aid,),
            ).fetchone()
            self._conn.commit()
        if row is None:
            return False, HTTPStatus.INSUFFICIENT_STORAGE, {"error": "quota_evicted", "message": "Audio exceeded storage quota."}
        return True, HTTPStatus.CREATED, {"audio": self._audio_to_attachment(row)}

    def get_audio_file(self, room_id: str, aid: str) -> tuple[Path, str] | None:
        if not AUDIO_ID_RE.match(aid):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT id, room_id, mime FROM audios WHERE id = ? AND room_id = ?",
                (aid, room_id),
            ).fetchone()
        if row is None:
            return None
        fp = self.uploads_dir / room_id / f"{aid}.m4a"
        return (fp, row["mime"]) if fp.is_file() else None

    def check_tts_rate_limit(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - TTS_RATE_WINDOW_SECONDS
        with self._lock:
            if len(self._tts_rate_buckets) > 256:
                stale = [k for k, ts_list in self._tts_rate_buckets.items() if not ts_list or ts_list[-1] < cutoff]
                for k in stale:
                    self._tts_rate_buckets.pop(k, None)
            bucket = [t for t in self._tts_rate_buckets.get(key, []) if t >= cutoff]
            if len(bucket) >= TTS_RATE_LIMIT_MAX:
                self._tts_rate_buckets[key] = bucket
                return False
            bucket.append(now)
            self._tts_rate_buckets[key] = bucket
            return True

    def get_or_create_message_tts(
        self,
        room_id: str,
        msg_id: int,
        requested_preset: str = "",
        rate_key: str = "default",
    ) -> tuple[bool, HTTPStatus, Path | dict[str, Any], str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, sender_id, content FROM messages WHERE id = ? AND room_id = ?",
                (msg_id, room_id),
            ).fetchone()
        if row is None:
            return False, HTTPStatus.NOT_FOUND, {"error": "message_not_found", "message": "Message not found."}, ""
        spoken = clean_text_for_tts(str(row["content"] or ""))
        if not spoken:
            return False, HTTPStatus.BAD_REQUEST, {"error": "empty_tts_text", "message": "Message has no speakable text."}, ""
        provider = active_tts_provider()
        if provider not in {"edge", "volcengine"}:
            return False, HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "tts_provider_not_configured",
                "message": "Configured TTS provider is not supported.",
            }, ""
        if provider == "volcengine" and not is_volcengine_tts_configured():
            return False, HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "tts_provider_not_configured",
                "message": "Volcengine TTS credentials are not configured in relay.env.",
            }, ""
        preset_key, preset = resolve_tts_preset(str(row["sender_id"] or ""), requested_preset, provider=provider)
        tts_dir = self.uploads_dir / room_id / "tts"
        out_mp3 = tts_dir / f"{msg_id}_{provider}_{preset_key}_{TTS_CACHE_VERSION}.mp3"
        if out_mp3.is_file() and out_mp3.stat().st_size > 0:
            return True, HTTPStatus.OK, out_mp3, "audio/mpeg"

        if not self.check_tts_rate_limit(rate_key):
            return False, HTTPStatus.TOO_MANY_REQUESTS, {
                "error": "tts_rate_limited",
                "message": "Too many TTS requests. Please wait a minute.",
            }, ""
        if not self._tts_sem.acquire(timeout=15.0):
            return False, HTTPStatus.TOO_MANY_REQUESTS, {
                "error": "tts_busy",
                "message": "TTS synthesizer is busy. Please retry shortly.",
            }, ""
        try:
            if out_mp3.is_file() and out_mp3.stat().st_size > 0:
                return True, HTTPStatus.OK, out_mp3, "audio/mpeg"
            tts_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="qsim_tts_") as td:
                tmp_mp3 = Path(td) / "speech.mp3"
                if provider == "volcengine":
                    self._tts_volcengine_synthesizer(spoken, preset, tmp_mp3)
                else:
                    self._tts_synthesizer(
                        spoken,
                        preset["voice"],
                        preset["rate"],
                        preset["pitch"],
                        tmp_mp3,
                    )
                if not tmp_mp3.is_file() or tmp_mp3.stat().st_size == 0:
                    return False, HTTPStatus.BAD_GATEWAY, {
                        "error": "tts_empty_output",
                        "message": "TTS backend returned empty audio.",
                    }, ""
                shutil.move(str(tmp_mp3), str(out_mp3))
            return True, HTTPStatus.OK, out_mp3, "audio/mpeg"
        except Exception as exc:
            print(f"[tts] synthesis failed provider={provider} msg={msg_id}: {exc}", file=sys.stderr)
            return False, HTTPStatus.BAD_GATEWAY, {
                "error": "tts_failed",
                "message": "TTS synthesis failed. Please retry shortly.",
            }, ""
        finally:
            self._tts_sem.release()

    def post_message(
        self,
        room_id: str,
        sender_id: str,
        sender_name: str,
        role: str,
        content: str,
        meta: dict[str, Any] | None = None,
        force: bool = False,
        attachment_ids: list[str] | None = None,
        video_ids: list[str] | None = None,
        audio_ids: list[str] | None = None,
        client_msg_id: str = "",
    ) -> tuple[bool, dict[str, Any]]:
        content_clean = content.strip()
        clean_att_ids = [str(a).strip() for a in (attachment_ids or []) if str(a).strip()]
        clean_vid_ids = [str(v).strip() for v in (video_ids or []) if str(v).strip()]
        clean_aud_ids = [str(a).strip() for a in (audio_ids or []) if str(a).strip()]
        if len(clean_att_ids) > MAX_IMAGES_PER_MESSAGE:
            return False, {"error": "too_many_images", "message": f"At most {MAX_IMAGES_PER_MESSAGE} images per message."}
        if len(clean_vid_ids) > MAX_VIDEOS_PER_MESSAGE:
            return False, {"error": "too_many_videos", "message": f"At most {MAX_VIDEOS_PER_MESSAGE} video per message."}
        if len(clean_aud_ids) > MAX_AUDIOS_PER_MESSAGE:
            return False, {"error": "too_many_audios", "message": f"At most {MAX_AUDIOS_PER_MESSAGE} audio per message."}
        if not content_clean and not clean_att_ids and not clean_vid_ids and not clean_aud_ids:
            return False, {"error": "empty_content", "message": "Message content cannot be empty."}
        if len(content_clean) > MAX_CONTENT_LEN:
            return False, {
                "error": "content_too_long",
                "message": f"Message exceeds {MAX_CONTENT_LEN} characters.",
            }
        if not SENDER_ID_RE.match(sender_id):
            return False, {"error": "invalid_sender", "message": "Invalid sender_id format."}
        if role not in VALID_ROLES:
            return False, {"error": "invalid_role", "message": "Role must be agent, master, or system."}

        with self._lock:
            room_row = self._ensure_room_locked(room_id)
            now_ts = time.time()
            cid = client_msg_id.strip()[:64]
            if cid:
                cutoff = now_ts - 120.0
                if len(self._recent_client_msgs) > 1000:
                    stale = [k for k, (ts, _) in self._recent_client_msgs.items() if ts < cutoff]
                    for k in stale:
                        self._recent_client_msgs.pop(k, None)
                dedup_key = (room_id, sender_id, cid)
                prev = self._recent_client_msgs.get(dedup_key)
                if prev is not None and prev[0] >= cutoff:
                    existing = self._conn.execute(
                        "SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at FROM messages WHERE id = ? AND room_id = ?",
                        (prev[1], room_id),
                    ).fetchone()
                    if existing is not None:
                        return True, {
                            "message": self._row_to_msg(existing),
                            "room": self._row_to_room(room_row),
                            "budget_reached": False,
                            "deduped": True,
                            "last_id": self._get_last_id_locked(room_id),
                        }
            paused = bool(room_row["paused"])
            budget = int(room_row["auto_budget"])
            used = int(room_row["auto_used"])
            now_iso = utc_now_iso()

            if role == "agent" and paused and not force:
                return False, {
                    "error": "room_paused",
                    "message": "Room is paused (budget reached or paused by master).",
                    "room": self._row_to_room(room_row),
                }

            verified_attachments: list[dict[str, Any]] = []
            for img_id in clean_att_ids:
                if not IMAGE_ID_RE.match(img_id):
                    return False, {"error": "invalid_image_id", "message": f"Invalid image ID: {img_id}"}
                img_row = self._conn.execute(
                    "SELECT id, room_id, mime, thumb_mime, full_ext, thumb_ext, full_bytes, thumb_bytes, width, height FROM images WHERE id = ? AND room_id = ?",
                    (img_id, room_id),
                ).fetchone()
                if img_row is None:
                    return False, {"error": "image_not_found", "message": f"Image not found in room: {img_id}"}
                verified_attachments.append(self._image_to_attachment(img_row))

            verified_videos: list[dict[str, Any]] = []
            for vid in clean_vid_ids:
                if not VIDEO_ID_RE.match(vid):
                    return False, {"error": "invalid_video_id", "message": f"Invalid video ID: {vid}"}
                vid_row = self._conn.execute(
                    "SELECT id, room_id, mime, poster_mime, video_bytes, poster_bytes, width, height, duration_sec FROM videos WHERE id = ? AND room_id = ?",
                    (vid, room_id),
                ).fetchone()
                if vid_row is None:
                    return False, {"error": "video_not_found", "message": f"Video not found in room: {vid}"}
                verified_videos.append(self._video_to_attachment(vid_row))

            verified_audios: list[dict[str, Any]] = []
            for aid in clean_aud_ids:
                if not AUDIO_ID_RE.match(aid):
                    return False, {"error": "invalid_audio_id", "message": f"Invalid audio ID: {aid}"}
                aud_row = self._conn.execute(
                    "SELECT id, room_id, mime, audio_bytes, duration_sec FROM audios WHERE id = ? AND room_id = ?",
                    (aid, room_id),
                ).fetchone()
                if aud_row is None:
                    return False, {"error": "audio_not_found", "message": f"Audio not found in room: {aid}"}
                verified_audios.append(self._audio_to_attachment(aud_row))

            merged_meta = dict(meta or {})
            if verified_attachments:
                merged_meta["attachments"] = verified_attachments
            if verified_videos:
                merged_meta["videos"] = verified_videos
            if verified_audios:
                merged_meta["audios"] = verified_audios
            meta_str = json.dumps(merged_meta, ensure_ascii=False)
            cur = self._conn.execute(
                """
                INSERT INTO messages(room_id, sender_id, sender_name, role, content, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (room_id, sender_id, sender_name[:64] or sender_id, role, content_clean, meta_str, now_iso),
            )
            msg_id = int(cur.lastrowid)
            if cid:
                self._recent_client_msgs[(room_id, sender_id, cid)] = (now_ts, msg_id)

            budget_reached = False
            if role == "master":
                # Master speaking automatically resumes and refreshes auto turn budget.
                paused = False
                used = 0
            elif role == "agent":
                used += 1
                if budget > 0 and used >= budget:
                    paused = True
                    budget_reached = True

            self._conn.execute(
                "UPDATE rooms SET paused = ?, auto_used = ?, updated_at = ? WHERE room_id = ?",
                (1 if paused else 0, used, now_iso, room_id),
            )

            if role == "agent":
                self._conn.execute(
                    """
                    INSERT INTO presence(room_id, client_id, display_name, status, last_seen_ts, last_seen_at)
                    VALUES (?, ?, ?, 'online', ?, ?)
                    ON CONFLICT(room_id, client_id) DO UPDATE SET
                        display_name = excluded.display_name,
                        status = 'online',
                        last_seen_ts = excluded.last_seen_ts,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (room_id, sender_id, sender_name[:64] or sender_id, now_ts, now_iso),
                )

            msg_row = self._conn.execute(
                "SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at FROM messages WHERE id = ?",
                (msg_id,),
            ).fetchone()
            updated_room = self._row_to_room(self._ensure_room_locked(room_id))
            self._conn.commit()
            self._notify_locked()
            return True, {
                "message": self._row_to_msg(msg_row),
                "room": updated_room,
                "budget_reached": budget_reached,
                "last_id": msg_id,
            }

    def control_room(
        self, room_id: str, action: str, amount: int | None = None, budget: int | None = None
    ) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            row = self._ensure_room_locked(room_id)
            paused = bool(row["paused"])
            cur_budget = int(row["auto_budget"])
            cur_used = int(row["auto_used"])
            now_iso = utc_now_iso()

            if action == "pause":
                paused = True
            elif action == "resume":
                paused = False
                if cur_budget > 0 and cur_used >= cur_budget:
                    cur_used = 0
            elif action == "grant":
                delta = max(1, min(int(amount or 10), 200))
                if cur_budget == 0:
                    paused = False
                else:
                    cur_budget = max(cur_used, cur_budget) + delta
                    paused = False
            elif action == "set_budget":
                if budget is None or int(budget) < 0:
                    return False, {"error": "invalid_budget", "message": "budget must be >= 0 (0 = unlimited)."}
                cur_budget = min(int(budget), 500)
                cur_used = 0
                paused = False
            elif action == "clear":
                self._conn.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
                img_rows = self._conn.execute(
                    "SELECT id, full_ext, thumb_ext FROM images WHERE room_id = ?", (room_id,)
                ).fetchall()
                room_dir = self.uploads_dir / room_id
                for r in img_rows:
                    for name in (f"{r['id']}_full.{r['full_ext']}", f"{r['id']}_thumb.{r['thumb_ext']}"):
                        fp = room_dir / name
                        try:
                            if fp.is_file():
                                fp.unlink()
                        except OSError:
                            pass
                self._conn.execute("DELETE FROM images WHERE room_id = ?", (room_id,))
                vid_rows = self._conn.execute("SELECT id FROM videos WHERE room_id = ?", (room_id,)).fetchall()
                for vr in vid_rows:
                    for name in (f"{vr['id']}.mp4", f"{vr['id']}_poster.jpg"):
                        fp = room_dir / name
                        try:
                            if fp.is_file():
                                fp.unlink()
                        except OSError:
                            pass
                self._conn.execute("DELETE FROM videos WHERE room_id = ?", (room_id,))
                aud_rows = self._conn.execute("SELECT id FROM audios WHERE room_id = ?", (room_id,)).fetchall()
                for ar in aud_rows:
                    fp = room_dir / f"{ar['id']}.m4a"
                    try:
                        if fp.is_file():
                            fp.unlink()
                    except OSError:
                        pass
                self._conn.execute("DELETE FROM audios WHERE room_id = ?", (room_id,))
                tts_dir = room_dir / "tts"
                if tts_dir.is_dir():
                    shutil.rmtree(tts_dir, ignore_errors=True)
                cur_used = 0
                paused = False
            else:
                return False, {"error": "invalid_action", "message": f"Unsupported action: {action}"}

            self._conn.execute(
                "UPDATE rooms SET paused = ?, auto_budget = ?, auto_used = ?, updated_at = ? WHERE room_id = ?",
                (1 if paused else 0, cur_budget, cur_used, now_iso, room_id),
            )
            updated_room = self._row_to_room(self._ensure_room_locked(room_id))
            self._conn.commit()
            self._notify_locked()
            return True, {
                "room": updated_room,
                "last_id": self._get_last_id_locked(room_id),
                "presence": self._get_presence_locked(room_id),
            }

    def wait_for_messages(
        self,
        room_id: str,
        after_id: int,
        exclude_sender: str = "",
        timeout: float = 50.0,
        client_id: str = "",
        display_name: str = "",
    ) -> dict[str, Any]:
        timeout = max(1.0, min(float(timeout), MAX_WAIT_SECONDS))
        deadline = time.monotonic() + timeout

        if client_id:
            self.touch_presence(room_id, client_id, display_name or client_id, "listening")

        with self._lock:
            self._ensure_room_locked(room_id)
            while True:
                if exclude_sender:
                    rows = self._conn.execute(
                        """
                        SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                        FROM messages
                        WHERE room_id = ? AND id > ? AND sender_id != ?
                        ORDER BY id ASC LIMIT 50
                        """,
                        (room_id, after_id, exclude_sender),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT id, room_id, sender_id, sender_name, role, content, meta_json, created_at
                        FROM messages
                        WHERE room_id = ? AND id > ?
                        ORDER BY id ASC LIMIT 50
                        """,
                        (room_id, after_id),
                    ).fetchall()

                if rows:
                    room = self._row_to_room(self._ensure_room_locked(room_id))
                    last_id = self._get_last_id_locked(room_id)
                    return {
                        "ok": True,
                        "event": "messages",
                        "messages": [self._row_to_msg(r) for r in rows],
                        "last_id": last_id,
                        "room": room,
                        "presence": self._get_presence_locked(room_id),
                    }

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    room = self._row_to_room(self._ensure_room_locked(room_id))
                    last_id = self._get_last_id_locked(room_id)
                    return {
                        "ok": True,
                        "event": "timeout",
                        "messages": [],
                        "last_id": last_id,
                        "room": room,
                        "presence": self._get_presence_locked(room_id),
                    }

                self._cond.wait(timeout=remaining)

    def wait_seq_change(self, last_seq: int, timeout: float = 20.0) -> int:
        with self._lock:
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._seq


class SessionSigner:
    """Stateless HMAC-SHA256 cookie signer with optional per-token room/sender scopes."""

    def __init__(self, secret_token: str, token_policies: dict[str, dict[str, Any]] | None = None) -> None:
        self._secret = secret_token.encode("utf-8")
        self._policies: dict[str, dict[str, Any]] = {}
        self._by_id: dict[str, dict[str, Any]] = {}

        # Primary token is always full admin for seamless backward compatibility.
        self._register_policy(
            secret_token,
            {
                "name": "admin",
                "allowed_rooms": ["*"],
                "allowed_senders": ["*"],
                "can_control": True,
                "is_admin": True,
            },
        )
        for tok, spec in (token_policies or {}).items():
            tok_clean = str(tok).strip()
            if len(tok_clean) < 12 or not isinstance(spec, dict):
                continue
            self._register_policy(tok_clean, spec)

    def _register_policy(self, token: str, spec: dict[str, Any]) -> None:
        pid = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        allowed_rooms = [str(r).strip() for r in (spec.get("allowed_rooms") or ["*"]) if str(r).strip()]
        allowed_senders = [str(s).strip() for s in (spec.get("allowed_senders") or ["*"]) if str(s).strip()]
        entry = {
            "id": pid,
            "name": str(spec.get("name") or pid)[:48],
            "allowed_rooms": allowed_rooms or [],
            "allowed_senders": allowed_senders or [],
            "can_control": bool(spec.get("can_control", False)),
            "is_admin": bool(spec.get("is_admin", False)),
            "_token_bytes": token.encode("utf-8"),
        }
        self._policies[pid] = entry
        self._by_id[pid] = entry

    @staticmethod
    def public_principal(principal: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": principal["name"],
            "allowed_rooms": list(principal["allowed_rooms"]),
            "allowed_senders": list(principal["allowed_senders"]),
            "can_control": bool(principal["can_control"]),
            "is_admin": bool(principal["is_admin"]),
        }

    @staticmethod
    def can_access_room(principal: dict[str, Any], room_id: str) -> bool:
        allowed = principal.get("allowed_rooms") or []
        return "*" in allowed or room_id in allowed

    @staticmethod
    def can_send_as(principal: dict[str, Any], sender_id: str) -> bool:
        allowed = principal.get("allowed_senders") or []
        return "*" in allowed or sender_id in allowed

    def authenticate_token(self, candidate: str) -> dict[str, Any] | None:
        if not candidate:
            return None
        cand_bytes = candidate.encode("utf-8")
        matched: dict[str, Any] | None = None
        for entry in self._policies.values():
            if hmac.compare_digest(cand_bytes, entry["_token_bytes"]):
                matched = entry
        return matched

    def verify_token(self, candidate: str) -> bool:
        return self.authenticate_token(candidate) is not None

    def make_cookie_value(self, principal: dict[str, Any] | None = None) -> str:
        pid = principal["id"] if principal else next(iter(self._policies))
        exp = int(time.time()) + SESSION_TTL_SECONDS
        nonce = secrets.token_urlsafe(12)
        payload = f"{exp}.{nonce}.{pid}"
        sig = hmac.new(self._secret, f"qsim-session:{payload}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def authenticate_cookie_value(self, raw: str) -> dict[str, Any] | None:
        parts = raw.split(".")
        if len(parts) == 3:
            # Legacy cookie signed before scoped tokens -> treat as primary admin.
            exp_str, nonce, sig = parts
            pid = hashlib.sha256(self._secret).hexdigest()[:16]
            payload = f"{exp_str}.{nonce}"
        elif len(parts) == 4:
            exp_str, nonce, pid, sig = parts
            payload = f"{exp_str}.{nonce}.{pid}"
        else:
            return None
        try:
            exp = int(exp_str)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(self._secret, f"qsim-session:{payload}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        return self._by_id.get(pid)

    def verify_cookie_value(self, raw: str) -> bool:
        return self.authenticate_cookie_value(raw) is not None


class LoginRateLimiter:
    """In-memory sliding-window limiter for failed /api/auth/login attempts."""

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES, window_seconds: float = LOGIN_WINDOW_SECONDS) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def _prune_locked(self, ip: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        entries = [ts for ts in self._failures.get(ip, []) if ts > cutoff]
        if entries:
            self._failures[ip] = entries
        else:
            self._failures.pop(ip, None)
        return entries

    def retry_after(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            entries = self._prune_locked(ip, now)
            if len(entries) < self.max_failures:
                return 0
            wait = self.window_seconds - (now - entries[0])
            return max(1, int(wait) + 1)

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._failures) > 500:
                cutoff = now - self.window_seconds
                stale = [k for k, v in self._failures.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._failures.pop(k, None)
            entries = self._prune_locked(ip, now)
            entries.append(now)
            self._failures[ip] = entries

    def reset(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


class RelayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        store: RelayStore,
        signer: SessionSigner,
        web_dir: Path,
    ) -> None:
        super().__init__(server_address, RelayRequestHandler)
        self.store = store
        self.signer = signer
        self.web_dir = web_dir
        self.login_limiter = LoginRateLimiter()


class RelayRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[{utc_now_iso()}] {self.address_string()} {fmt % args}\n")

    @property
    def relay(self) -> RelayHTTPServer:
        return self.server  # type: ignore[return-value]

    def _is_https(self) -> bool:
        return self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _client_ip(self) -> str:
        real_ip = self.headers.get("X-Real-IP", "").strip()
        if real_ip:
            return real_ip[:64]
        xff = self.headers.get("X-Forwarded-For", "").strip()
        if xff:
            return xff.split(",", 1)[0].strip()[:64]
        return str(self.client_address[0])[:64]

    def _cookie_name(self) -> str:
        return "__Secure-qsim_session" if self._is_https() else "qsim_session"

    def _check_fetch_metadata(self) -> bool:
        site = self.headers.get("Sec-Fetch-Site")
        if not site:
            return True
        if site in {"same-origin", "same-site", "none"}:
            return True
        mode = self.headers.get("Sec-Fetch-Mode", "")
        dest = self.headers.get("Sec-Fetch-Dest", "")
        if site == "cross-site" and mode == "navigate" and self.command == "GET" and dest not in {"object", "embed"}:
            return True
        return False

    def _get_principal(self) -> dict[str, Any] | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            principal = self.relay.signer.authenticate_token(auth[7:].strip())
            if principal is not None:
                return principal
        raw_cookie = self.headers.get("Cookie", "")
        if raw_cookie:
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
            except Exception:
                return None
            for name in ("__Secure-qsim_session", "qsim_session"):
                morsel = jar.get(name)
                if morsel:
                    principal = self.relay.signer.authenticate_cookie_value(morsel.value)
                    if principal is not None:
                        return principal
        return None

    def _is_authenticated(self) -> bool:
        return self._get_principal() is not None

    def _send_common_security_headers(self, csp: str | None = None) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Vary", "Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")
        if csp:
            self.send_header("Content-Security-Policy", csp)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_common_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, max_bytes: int = MAX_JSON_BODY) -> tuple[bool, dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return False, {"error": "invalid_content_length"}
        if length <= 0 or length > max_bytes:
            return False, {"error": "invalid_body_size"}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return False, {"error": "invalid_json"}
        if not isinstance(data, dict):
            return False, {"error": "expected_json_object"}
        return True, data

    def _serve_index(self) -> None:
        index_path = self.relay.web_dir / "index.html"
        if not index_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "web_ui_missing"})
            return
        nonce = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        html = index_path.read_text(encoding="utf-8").replace("__CSP_NONCE__", nonce)
        body = html.encode("utf-8")
        csp = (
            f"default-src 'self'; "
            f"script-src 'nonce-{nonce}' 'strict-dynamic' 'self' 'report-sample'; "
            f"style-src 'self'; "
            f"img-src 'self' data: blob:; "
            f"media-src 'self' blob:; "
            f"connect-src 'self'; "
            f"object-src 'none'; "
            f"base-uri 'none'; "
            f"frame-ancestors 'none'; "
            f"form-action 'self'"
        )
        self.send_response(HTTPStatus.OK)
        self._send_common_security_headers(csp=csp)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_asset(self, rel_name: str) -> None:
        if "/" in rel_name or "\\" in rel_name or ".." in rel_name:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_asset"})
            return
        asset_path = self.relay.web_dir / rel_name
        if not asset_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "asset_not_found"})
            return
        body = asset_path.read_bytes()
        if rel_name.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif rel_name.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif rel_name.endswith(".webmanifest"):
            ctype = "application/manifest+json; charset=utf-8"
        elif rel_name.endswith(".svg"):
            ctype = "image/svg+xml"
        else:
            ctype = mimetypes.guess_type(rel_name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self._send_common_security_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_sse(self, room_id: str, after_id: int) -> None:
        self.send_response(HTTPStatus.OK)
        self._send_common_security_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def write_event(event_name: str, data: dict[str, Any]) -> bool:
            chunk = f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
            try:
                self.wfile.write(chunk)
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return False

        init_state = self.relay.store.get_state(room_id)
        msgs, last_id = self.relay.store.list_messages(room_id, after_id=after_id, limit=150)
        cursor_id = max(after_id, last_id)
        last_seq = init_state["seq"]

        if not write_event(
            "init",
            {
                "room": init_state["room"],
                "presence": init_state["presence"],
                "messages": msgs,
                "last_id": cursor_id,
            },
        ):
            return

        while True:
            new_seq = self.relay.store.wait_seq_change(last_seq, timeout=20.0)
            if new_seq == last_seq:
                try:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
                continue

            last_seq = new_seq
            new_msgs, latest_id = self.relay.store.list_messages(room_id, after_id=cursor_id, limit=100)
            state = self.relay.store.get_state(room_id)
            if latest_id < cursor_id:
                # Room was cleared.
                cursor_id = latest_id
                if not write_event(
                    "init",
                    {
                        "room": state["room"],
                        "presence": state["presence"],
                        "messages": [],
                        "last_id": cursor_id,
                    },
                ):
                    return
                continue

            if new_msgs:
                cursor_id = max(cursor_id, int(new_msgs[-1]["id"]))
                if not write_event("messages", {"messages": new_msgs, "last_id": cursor_id}):
                    return
            if not write_event(
                "state",
                {"room": state["room"], "presence": state["presence"], "last_id": cursor_id},
            ):
                return

    def _serve_ranged_file(
        self,
        fp: Path,
        mime: str,
        cache_control: str = "private, max-age=2592000, immutable",
    ) -> None:
        file_size = fp.stat().st_size
        parsed_range = parse_byte_range(self.headers.get("Range", ""), file_size)
        if parsed_range == "invalid":
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self._send_common_security_headers()
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed_range is not None:
            start, end = parsed_range
            length = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self._send_common_security_headers()
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(length))
            self.end_headers()
        else:
            start, length = 0, file_size
            self.send_response(HTTPStatus.OK)
            self._send_common_security_headers()
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(length))
            self.end_headers()
        with fp.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
                left -= len(chunk)

    def do_GET(self) -> None:
        if not self._check_fetch_metadata():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "cross_site_forbidden"})
            return

        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "qingshuang-im", "time": utc_now_iso()})
            return
        if path in {"/", "/index.html"}:
            self._serve_index()
            return
        if path.startswith("/assets/"):
            self._serve_asset(path[len("/assets/"):])
            return
        if path == "/api/auth/me":
            principal = self._get_principal()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "authenticated": principal is not None,
                    "principal": SessionSigner.public_principal(principal) if principal else None,
                },
            )
            return

        principal = self._get_principal()
        if principal is None:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return

        if path == "/api/rooms":
            rooms = [r for r in self.relay.store.list_rooms() if SessionSigner.can_access_room(principal, r["room_id"])]
            self._send_json(HTTPStatus.OK, {"ok": True, "rooms": rooms})
            return

        parts = [p for p in path.split("/") if p]
        # /api/rooms/<room_id>/images/<img_id>/<variant>
        if len(parts) == 6 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "images":
            room_id, img_id, variant = parts[2], parts[4], parts[5]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return
            found = self.relay.store.get_image_file(room_id, img_id, variant)
            if found is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "image_not_found"})
                return
            fp, mime = found
            body = fp.read_bytes()
            self.send_response(HTTPStatus.OK)
            self._send_common_security_headers()
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "private, max-age=2592000, immutable")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # /api/rooms/<room_id>/videos/<vid>/<variant>
        if len(parts) == 6 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "videos":
            room_id, vid, variant = parts[2], parts[4], parts[5]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return
            found = self.relay.store.get_video_file(room_id, vid, variant)
            if found is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "video_not_found"})
                return
            fp, mime = found
            file_size = fp.stat().st_size
            if variant == "poster":
                body = fp.read_bytes()
                self.send_response(HTTPStatus.OK)
                self._send_common_security_headers()
                self.send_header("Content-Type", mime)
                self.send_header("Cache-Control", "private, max-age=2592000, immutable")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self._serve_ranged_file(fp, mime)
            return

        # /api/tts/voices
        if path == "/api/tts/voices":
            provider = active_tts_provider()
            presets = get_tts_presets(provider)
            voices = [
                {"key": k, "label": v["label"], "voice": v["voice"]}
                for k, v in presets.items()
            ]
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "provider": provider,
                    "configured": True if provider == "edge" else is_volcengine_tts_configured(),
                    "voices": voices,
                },
            )
            return

        # /api/rooms/<room_id>/audios/<aid>/play
        if len(parts) == 6 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "audios" and parts[5] == "play":
            room_id, aid = parts[2], parts[4]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return
            found = self.relay.store.get_audio_file(room_id, aid)
            if found is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "audio_not_found"})
                return
            fp, mime = found
            self._serve_ranged_file(fp, mime)
            return

        # /api/rooms/<room_id>/messages/<msg_id>/tts
        if len(parts) == 6 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "messages" and parts[5] == "tts":
            room_id, msg_id_s = parts[2], parts[4]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return
            try:
                msg_id = int(msg_id_s)
                if msg_id <= 0:
                    raise ValueError
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_message_id"})
                return
            voice_key = qs.get("voice", [""])[0]
            rate_key = str(principal.get("label") or self._client_ip())
            ok_tts, status_code, payload, mime = self.relay.store.get_or_create_message_tts(
                room_id=room_id,
                msg_id=msg_id,
                requested_preset=voice_key,
                rate_key=rate_key,
            )
            if not ok_tts:
                self._send_json(status_code, {"ok": False, **payload})  # type: ignore[arg-type]
                return
            self._serve_ranged_file(payload, mime, cache_control="private, max-age=3600")  # type: ignore[arg-type]
            return

        # /api/rooms/<room_id>/<action>
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "rooms":
            room_id, action = parts[2], parts[3]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return

            if action == "state":
                state = self.relay.store.get_state(room_id)
                self._send_json(HTTPStatus.OK, {"ok": True, **state})
                return

            if action == "messages":
                after_id = int(qs.get("after", ["0"])[0] or "0")
                limit = int(qs.get("limit", ["100"])[0] or "100")
                exclude_sender = qs.get("exclude_sender", [""])[0]
                msgs, last_id = self.relay.store.list_messages(
                    room_id, after_id=after_id, limit=limit, exclude_sender=exclude_sender
                )
                state = self.relay.store.get_state(room_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "messages": msgs,
                        "last_id": last_id,
                        "room": state["room"],
                        "presence": state["presence"],
                    },
                )
                return

            if action == "wait":
                after_id = int(qs.get("after", ["0"])[0] or "0")
                timeout = float(qs.get("timeout", ["50"])[0] or "50")
                exclude_sender = qs.get("exclude_sender", [""])[0]
                client_id = qs.get("client_id", [""])[0]
                display_name = qs.get("display_name", [""])[0]
                result = self.relay.store.wait_for_messages(
                    room_id=room_id,
                    after_id=after_id,
                    exclude_sender=exclude_sender,
                    timeout=timeout,
                    client_id=client_id,
                    display_name=display_name,
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if action == "stream":
                after_id = int(qs.get("after", ["0"])[0] or "0")
                self._serve_sse(room_id, after_id)
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if not self._check_fetch_metadata():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "cross_site_forbidden"})
            return

        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/auth/login":
            client_ip = self._client_ip()
            retry_after = self.relay.login_limiter.retry_after(client_ip)
            if retry_after > 0:
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    clen = 0
                if 0 < clen <= 8192:
                    self.rfile.read(clen)
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"ok": False, "error": "rate_limited", "message": "Too many failed attempts. Try again later."},
                    extra_headers=[("Retry-After", str(retry_after)), ("Connection", "close")],
                )
                return
            ok, data = self._read_json_body()
            if not ok:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, **data})
                return
            token = str(data.get("token", "")).strip()
            principal = self.relay.signer.authenticate_token(token)
            if principal is None:
                self.relay.login_limiter.record_failure(client_ip)
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "invalid_token"})
                return
            self.relay.login_limiter.reset(client_ip)
            cookie_val = self.relay.signer.make_cookie_value(principal)
            cname = self._cookie_name()
            flags = f"{cname}={cookie_val}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}"
            if self._is_https():
                flags += "; Secure"
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "authenticated": True, "principal": SessionSigner.public_principal(principal)},
                extra_headers=[("Set-Cookie", flags)],
            )
            return

        if path == "/api/auth/logout":
            cname = self._cookie_name()
            flags = f"{cname}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            if self._is_https():
                flags += "; Secure"
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "authenticated": False},
                extra_headers=[
                    ("Set-Cookie", flags),
                    ("Clear-Site-Data", '"cookies", "storage", "cache"'),
                ],
            )
            return

        principal = self._get_principal()
        if principal is None:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return

        parts = [p for p in path.split("/") if p]
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "rooms":
            room_id, action = parts[2], parts[3]
            if not ROOM_ID_RE.match(room_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_room_id"})
                return
            if not SessionSigner.can_access_room(principal, room_id):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "room_forbidden"})
                return

            if action == "images":
                ok, data = self._read_json_body(max_bytes=MAX_JSON_IMAGE_BODY)
                if not ok:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, **data})
                    return
                full_b64 = str(data.get("full_data", "")).strip()
                thumb_b64 = str(data.get("thumb_data", "")).strip()
                try:
                    full_raw = base64.b64decode(full_b64, validate=True)
                    thumb_raw = base64.b64decode(thumb_b64, validate=True) if thumb_b64 else None
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_base64"})
                    return
                ok_img, res = self.relay.store.save_image(
                    room_id=room_id,
                    full_raw=full_raw,
                    thumb_raw=thumb_raw,
                    width=int(data.get("width") or 0),
                    height=int(data.get("height") or 0),
                )
                if not ok_img:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, **res})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, **res})
                return

            if action == "videos":
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_content_length"})
                    return
                if clen <= 0 or clen > DEFAULT_VIDEO_MAX_BYTES:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "invalid_video_size", "message": "Video must be between 1 B and 32 MB."},
                        extra_headers=[("Connection", "close")],
                    )
                    return
                raw_video = self.rfile.read(clen)
                ok_vid, status_code, res = self.relay.store.save_video(room_id=room_id, raw_bytes=raw_video)
                if not ok_vid:
                    self._send_json(status_code, {"ok": False, **res})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, **res})
                return

            if action == "audios":
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_content_length"})
                    return
                if clen <= 0 or clen > DEFAULT_AUDIO_MAX_BYTES:
                    if clen > 0:
                        self.rfile.read(min(clen, 8192))
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "invalid_audio_size", "message": "Audio must be between 1 B and 8 MB."},
                        extra_headers=[("Connection", "close")],
                    )
                    return
                raw_audio = self.rfile.read(clen)
                ok_aud, status_code, res = self.relay.store.save_audio(room_id=room_id, raw_bytes=raw_audio)
                if not ok_aud:
                    self._send_json(status_code, {"ok": False, **res})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, **res})
                return

            ok, data = self._read_json_body()
            if not ok:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, **data})
                return

            if action == "messages":
                sender_id = str(data.get("sender_id", "master")).strip()
                if not SessionSigner.can_send_as(principal, sender_id):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "sender_forbidden"})
                    return
                sender_name = str(data.get("sender_name", sender_id)).strip()
                role = str(data.get("role", "master")).strip()
                content = str(data.get("content", ""))
                meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                force = bool(data.get("force", False))
                att_ids = data.get("attachments") if isinstance(data.get("attachments"), list) else []
                vid_ids = data.get("videos") if isinstance(data.get("videos"), list) else []
                aud_ids = data.get("audios") if isinstance(data.get("audios"), list) else []
                client_msg_id = str(data.get("client_msg_id", "")).strip()
                ok_post, res = self.relay.store.post_message(
                    room_id=room_id,
                    sender_id=sender_id,
                    sender_name=sender_name,
                    role=role,
                    content=content,
                    meta=meta,
                    force=force,
                    attachment_ids=att_ids,
                    video_ids=vid_ids,
                    audio_ids=aud_ids,
                    client_msg_id=client_msg_id,
                )
                if not ok_post:
                    status = HTTPStatus.CONFLICT if res.get("error") == "room_paused" else HTTPStatus.BAD_REQUEST
                    self._send_json(status, {"ok": False, **res})
                    return
                resp_status = HTTPStatus.OK if res.get("deduped") else HTTPStatus.CREATED
                self._send_json(resp_status, {"ok": True, **res})
                return

            if action == "control":
                if not principal.get("can_control"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "control_forbidden"})
                    return
                ctrl_action = str(data.get("action", "")).strip()
                amount = data.get("amount")
                budget = data.get("budget")
                ok_ctrl, res = self.relay.store.control_room(
                    room_id=room_id, action=ctrl_action, amount=amount, budget=budget
                )
                if not ok_ctrl:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, **res})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, **res})
                return

            if action == "presence":
                client_id = str(data.get("client_id", "")).strip()
                display_name = str(data.get("display_name", client_id)).strip()
                status_val = str(data.get("status", "online")).strip()
                self.relay.store.touch_presence(room_id, client_id, display_name, status_val)
                self._send_json(HTTPStatus.OK, {"ok": True, **self.relay.store.get_state(room_id)})
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not_found"})


def load_token_policies(tokens_file: Path | None) -> dict[str, dict[str, Any]]:
    if tokens_file is None or not tokens_file.is_file():
        return {}
    raw = json.loads(tokens_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("tokens file must contain a JSON object mapping token -> policy")
    return raw


def create_server(
    host: str,
    port: int,
    db_path: Path,
    token: str,
    web_dir: Path = WEB_DIR,
    uploads_dir: Path | None = None,
    upload_quota_mb: int = DEFAULT_UPLOAD_QUOTA_MB,
    token_policies: dict[str, dict[str, Any]] | None = None,
) -> RelayHTTPServer:
    store = RelayStore(db_path, uploads_dir=uploads_dir, upload_quota_mb=upload_quota_mb)
    signer = SessionSigner(token, token_policies=token_policies)
    return RelayHTTPServer((host, port), store=store, signer=signer, web_dir=web_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description="QingShuang_IM relay server")
    parser.add_argument("--host", default=os.environ.get("QINGSHUANG_IM_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("QINGSHUANG_IM_PORT", "18765")))
    parser.add_argument(
        "--db",
        default=os.environ.get("QINGSHUANG_IM_DB", str(REPO_ROOT / "data" / "relay.db")),
    )
    parser.add_argument(
        "--uploads-dir",
        default=os.environ.get("QINGSHUANG_IM_UPLOADS", ""),
    )
    parser.add_argument(
        "--upload-quota-mb",
        type=int,
        default=int(os.environ.get("QINGSHUANG_IM_UPLOAD_QUOTA_MB", str(DEFAULT_UPLOAD_QUOTA_MB))),
    )
    parser.add_argument(
        "--tokens-file",
        default=os.environ.get("QINGSHUANG_IM_TOKENS_FILE", ""),
    )
    parser.add_argument("--token", default=os.environ.get("QINGSHUANG_IM_TOKEN", ""))
    args = parser.parse_args()

    token = args.token.strip()
    if len(token) < 12:
        sys.stderr.write("ERROR: QINGSHUANG_IM_TOKEN (or --token) must be at least 12 characters.\n")
        return 2

    uploads_path = Path(args.uploads_dir) if args.uploads_dir.strip() else None
    tokens_path = Path(args.tokens_file) if args.tokens_file.strip() else None
    token_policies = load_token_policies(tokens_path)
    httpd = create_server(
        args.host,
        args.port,
        Path(args.db),
        token,
        uploads_dir=uploads_path,
        upload_quota_mb=args.upload_quota_mb,
        token_policies=token_policies,
    )
    sys.stderr.write(
        f"QingShuang_IM listening on http://{args.host}:{args.port} "
        f"(db={args.db}, uploads={httpd.store.uploads_dir}, quota_mb={args.upload_quota_mb}, scoped_tokens={len(token_policies)})\n"
    )

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        httpd.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
