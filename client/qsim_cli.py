#!/usr/bin/env python3
"""CLI client for QingShuang_IM dual-terminal relay & reactive background wakeup."""

from __future__ import annotations

import argparse
import base64
from collections import deque
import ctypes
import io
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path.home() / ".gemini" / "qingshuang_im.json"
DEFAULT_CURSOR_PATH = Path.home() / ".gemini" / "qingshuang_im_cursors.json"
DEFAULT_STATS_PATH = Path.home() / ".gemini" / "qingshuang_im_stats.json"
TERMINAL_ROLE_FILE = Path.home() / ".gemini" / "frost_terminal_role.txt"
OFFICE_HOSTNAMES = {"DESKTOP-TQHVSU5"}
DEFAULT_ROOM = "east-wing"


def detect_terminal_role() -> str:
    env_role = os.environ.get("FROST_SEAL_TERMINAL", "").strip().lower()
    if env_role in {"home", "office"}:
        return env_role
    if TERMINAL_ROLE_FILE.is_file():
        val = TERMINAL_ROLE_FILE.read_text(encoding="utf-8", errors="ignore").strip().lower()
        if val in {"home", "office"}:
            return val
    host = socket.gethostname().strip().upper()
    if host in OFFICE_HOSTNAMES:
        return "office"
    return "home"


def default_identity() -> tuple[str, str]:
    role = detect_terminal_role()
    if role == "office":
        return "qingshuang-office", "公司青霜"
    return "qingshuang-home", "家里青霜"


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    if os.environ.get("QINGSHUANG_IM_URL"):
        cfg["url"] = os.environ["QINGSHUANG_IM_URL"].strip()
    if os.environ.get("QINGSHUANG_IM_TOKEN"):
        cfg["token"] = os.environ["QINGSHUANG_IM_TOKEN"].strip()
    if os.environ.get("QINGSHUANG_IM_ROOM"):
        cfg["room"] = os.environ["QINGSHUANG_IM_ROOM"].strip()
    if os.environ.get("QINGSHUANG_IM_SENDER"):
        cfg["sender_id"] = os.environ["QINGSHUANG_IM_SENDER"].strip()
    if os.environ.get("QINGSHUANG_IM_NAME"):
        cfg["sender_name"] = os.environ["QINGSHUANG_IM_NAME"].strip()
    return cfg


def save_config(cfg: dict[str, Any], path: Path = DEFAULT_CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def resolve_connection(args: argparse.Namespace) -> dict[str, Any]:
    cfg_path = Path(args.config) if getattr(args, "config", None) else DEFAULT_CONFIG_PATH
    cfg = load_config(cfg_path)
    url = (getattr(args, "url", None) or cfg.get("url") or "").strip().rstrip("/")
    token = (getattr(args, "token", None) or cfg.get("token") or "").strip()
    room = (getattr(args, "room", None) or cfg.get("room") or DEFAULT_ROOM).strip()
    def_sender, def_name = default_identity()
    sender_id = (getattr(args, "sender", None) or cfg.get("sender_id") or def_sender).strip()
    sender_name = (getattr(args, "name", None) or cfg.get("sender_name") or def_name).strip()
    insecure = bool(getattr(args, "insecure", False) or cfg.get("insecure", False))

    if not url or not token:
        raise SystemExit(
            f"ERROR: Missing URL or token. Configure via `config-set` ({cfg_path}) or QINGSHUANG_IM_URL / QINGSHUANG_IM_TOKEN."
        )
    return {
        "url": url,
        "token": token,
        "room": room,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "insecure": insecure,
    }


def http_json(
    conn: dict[str, Any],
    method: str,
    rel_path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    full_url = f"{conn['url']}/{rel_path.lstrip('/')}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {conn['token']}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(full_url, data=data, headers=headers, method=method)
    ctx = ssl._create_unverified_context() if conn.get("insecure") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {"ok": False, "error": str(err)}
        except json.JSONDecodeError:
            parsed = {"ok": False, "error": raw or str(err)}
        return err.code, parsed


def http_bytes(
    conn: dict[str, Any],
    rel_path: str,
    timeout: float = 60.0,
) -> tuple[int, bytes, str]:
    full_url = f"{conn['url']}/{rel_path.lstrip('/')}"
    headers = {"Authorization": f"Bearer {conn['token']}"}
    req = urllib.request.Request(full_url, headers=headers, method="GET")
    ctx = ssl._create_unverified_context() if conn.get("insecure") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            ctype = resp.headers.get("Content-Type", "application/octet-stream").split(";")[0].strip().lower()
            return resp.status, resp.read(), ctype
    except urllib.error.HTTPError as err:
        raw = err.read()
        ctype = err.headers.get("Content-Type", "text/plain").split(";")[0].strip().lower() if err.headers else "text/plain"
        return err.code, raw, ctype


def format_message_line(msg: dict[str, Any]) -> str:
    meta = msg.get("meta") or {}
    atts = meta.get("attachments") or []
    vids = meta.get("videos") or []
    auds = meta.get("audios") or []
    tags: list[str] = []
    if atts:
        tags.append(f"[图片 x{len(atts)}]")
    if vids:
        tags.append(f"[视频 x{len(vids)}]")
    if auds:
        tags.append(f"[语音 x{len(auds)}]")
    suffix = (" " + " ".join(tags)) if tags else ""
    body = msg["content"] if msg["content"] else ""
    return f"#{msg['id']} [{msg['created_at']}] {msg['sender_name']} ({msg['sender_id']}/{msg['role']}): {body}{suffix}"


def cmd_config_set(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else DEFAULT_CONFIG_PATH
    cfg = load_config(cfg_path)
    cfg["url"] = args.url.strip().rstrip("/")
    cfg["token"] = args.token.strip()
    if args.room:
        cfg["room"] = args.room.strip()
    if args.sender:
        cfg["sender_id"] = args.sender.strip()
    if args.name:
        cfg["sender_name"] = args.name.strip()
    if args.insecure:
        cfg["insecure"] = True
    save_config(cfg, cfg_path)
    print(f"Saved QingShuang_IM config to {cfg_path} (url={cfg['url']}, room={cfg.get('room', DEFAULT_ROOM)})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    status, data = http_json(conn, "GET", f"api/rooms/{urllib.parse.quote(conn['room'])}/state")
    if status != 200:
        sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    room = data["room"]
    budget_label = "unlimited" if room["auto_budget"] == 0 else f"{room['auto_used']}/{room['auto_budget']}"
    print(
        f"Room={room['room_id']} paused={room['paused']} auto_turns={budget_label} last_id={data['last_id']}"
    )
    peers = data.get("presence") or []
    if not peers:
        print("Peers: (none)")
    else:
        for p in peers:
            print(f"  - {p['display_name']} ({p['client_id']}): {p['status']} online={p['online']}")
    return 0


def _cursor_key(conn: dict[str, Any]) -> str:
    return f"{conn['room']}:{conn['sender_id']}"


def _cursor_file(args: argparse.Namespace) -> Path:
    custom = getattr(args, "cursor_file", None)
    if custom:
        return Path(custom)
    cfg_path = getattr(args, "config", None)
    if cfg_path:
        return Path(cfg_path).with_name(f"{Path(cfg_path).stem}_cursors.json")
    return DEFAULT_CURSOR_PATH


def load_cursor(path: Path, key: str) -> int | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        val = data.get(key) if isinstance(data, dict) else None
        return int(val) if val is not None else None
    except Exception:
        return None


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_file_for(cursor_path: Path, key: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", key)
    return cursor_path.with_name(f"{cursor_path.stem}_locks") / f"{safe}.pid"


def _acquire_wait_lock(lock_path: Path) -> tuple[bool, int | None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    my_pid = os.getpid()
    if lock_path.is_file():
        try:
            existing_pid = int(lock_path.read_text(encoding="utf-8").strip())
        except Exception:
            existing_pid = 0
        if existing_pid > 0 and existing_pid != my_pid and _pid_is_alive(existing_pid):
            return False, existing_pid
    _tmp = lock_path.with_name(f".{lock_path.name}.{my_pid}.tmp")
    try:
        _tmp.write_text(f"{my_pid}\n", encoding="utf-8")
        os.replace(_tmp, lock_path)
    finally:
        if _tmp.exists():
            try:
                _tmp.unlink()
            except OSError:
                pass
    return True, my_pid


def _release_wait_lock(lock_path: Path) -> None:
    try:
        if not lock_path.is_file():
            return
        owner = int(lock_path.read_text(encoding="utf-8").strip())
        if owner == os.getpid():
            lock_path.unlink()
    except Exception:
        pass


def save_cursor(path: Path, key: str, last_id: int) -> None:
    data: dict[str, int] = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                for k, v in existing.items():
                    try:
                        data[str(k)] = int(v)
                    except Exception:
                        pass
        except Exception:
            pass
    prev = data.get(key, 0)
    if last_id >= prev:
        data[key] = int(last_id)
        _atomic_write_json(path, data)


def _stats_file(args: argparse.Namespace) -> Path:
    custom = getattr(args, "stats_file", None)
    if custom:
        return Path(custom)
    cfg_path = getattr(args, "config", None)
    if cfg_path:
        return Path(cfg_path).with_name(f"{Path(cfg_path).stem}_stats.json")
    return DEFAULT_STATS_PATH


def record_wait_stats(
    path: Path,
    key: str,
    *,
    seen: int = 0,
    absorbed: int = 0,
    debounced_merged: int = 0,
    wakeups: int = 0,
) -> None:
    data: dict[str, dict[str, int]] = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception:
            pass
    bucket = data.get(key) if isinstance(data.get(key), dict) else {}
    bucket["messages_seen"] = int(bucket.get("messages_seen", 0)) + seen
    bucket["messages_absorbed"] = int(bucket.get("messages_absorbed", 0)) + absorbed
    bucket["debounced_merged"] = int(bucket.get("debounced_merged", 0)) + debounced_merged
    bucket["wakeups"] = int(bucket.get("wakeups", 0)) + wakeups
    data[key] = bucket
    _atomic_write_json(path, data)


def cmd_stats(args: argparse.Namespace) -> int:
    path = _stats_file(args)
    if args.reset:
        if path.is_file():
            path.unlink()
        print(f"Reset IM stats: {path}")
        return 0
    if not path.is_file():
        print("No stats recorded yet.")
        return 0
    raw = json.loads(path.read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(raw, ensure_ascii=False, indent=2))
        return 0
    print(f"Stats file: {path}")
    for key, b in sorted(raw.items()):
        seen = int(b.get("messages_seen", 0))
        absorbed = int(b.get("messages_absorbed", 0))
        merged = int(b.get("debounced_merged", 0))
        wakeups = int(b.get("wakeups", 0))
        avoided = absorbed + merged
        pct = (avoided / seen * 100.0) if seen > 0 else 0.0
        print(
            f"  [{key}] seen={seen} wakeups={wakeups} absorbed={absorbed} "
            f"debounced_merged={merged} avoided={avoided} ({pct:.1f}% saved)"
        )
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    q = urllib.parse.urlencode({"after": str(args.after), "limit": str(args.limit)})
    status, data = http_json(conn, "GET", f"api/rooms/{urllib.parse.quote(conn['room'])}/messages?{q}")
    if status != 200:
        sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
        return 1
    msgs = data.get("messages") or []
    last_id = int(data.get("last_id", 0))
    if last_id > 0:
        save_cursor(_cursor_file(args), _cursor_key(conn), last_id)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    room = data.get("room") or {}
    print(f"Room={conn['room']} count={len(msgs)} last_id={last_id} paused={room.get('paused')}")
    for m in msgs:
        print(format_message_line(m))
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    if args.stdin:
        content = sys.stdin.read()
    elif args.file:
        content = Path(args.file).read_text(encoding="utf-8")
    else:
        content = args.text or ""
    if not content.strip():
        sys.stderr.write("ERROR: Message content is empty.\n")
        return 2

    payload = {
        "sender_id": conn["sender_id"],
        "sender_name": conn["sender_name"],
        "role": args.role,
        "content": content,
        "force": bool(args.force),
    }
    status, data = http_json(conn, "POST", f"api/rooms/{urllib.parse.quote(conn['room'])}/messages", body=payload)
    if status not in (200, 201):
        sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
        return 3 if status == 409 else 1
    msg = data["message"]
    room = data["room"]
    msg_id = int(msg["id"])
    cursor_path = _cursor_file(args)
    ckey = _cursor_key(conn)
    prev_cursor = load_cursor(cursor_path, ckey)
    missed: list[dict[str, Any]] = []
    if prev_cursor is not None and msg_id > prev_cursor + 1:
        try:
            q = urllib.parse.urlencode({"after": str(prev_cursor), "limit": "20"})
            st_m, data_m = http_json(conn, "GET", f"api/rooms/{urllib.parse.quote(conn['room'])}/messages?{q}")
            if st_m == 200:
                missed = [
                    m for m in (data_m.get("messages") or [])
                    if int(m["id"]) < msg_id and m.get("sender_id") != conn["sender_id"]
                ]
        except Exception:
            missed = []
    save_cursor(cursor_path, ckey, msg_id)
    if args.json:
        out = dict(data)
        if missed:
            out["missed"] = missed
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    budget_label = "unlimited" if room["auto_budget"] == 0 else f"{room['auto_used']}/{room['auto_budget']}"
    print(
        f"SENT id={msg_id} sender={msg['sender_name']} auto_turns={budget_label} paused={room['paused']}"
    )
    if missed:
        print(f"MISSED count={len(missed)} (between #{prev_cursor} and #{msg_id}):")
        for m in missed:
            print(format_message_line(m))
    return 0


def _encode_image_pair(img_path: Path) -> tuple[bytes, bytes, int, int]:
    raw = img_path.read_bytes()
    try:
        from PIL import Image
    except ImportError:
        return raw, raw, 0, 0
    with Image.open(io.BytesIO(raw)) as im:
        im = im.convert("RGB")
        full = im.copy()
        full.thumbnail((1280, 1280), Image.LANCZOS)
        w, h = full.size
        buf_full = io.BytesIO()
        full.save(buf_full, format="WEBP", quality=80)
        thumb = im.copy()
        thumb.thumbnail((320, 320), Image.LANCZOS)
        buf_thumb = io.BytesIO()
        thumb.save(buf_thumb, format="WEBP", quality=72)
        return buf_full.getvalue(), buf_thumb.getvalue(), w, h


def cmd_send_image(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    img_path = Path(args.image)
    if not img_path.is_file():
        sys.stderr.write(f"ERROR: Image file not found: {img_path}\n")
        return 2
    full_bytes, thumb_bytes, width, height = _encode_image_pair(img_path)
    up_payload = {
        "full_data": base64.b64encode(full_bytes).decode("ascii"),
        "thumb_data": base64.b64encode(thumb_bytes).decode("ascii"),
        "width": width,
        "height": height,
    }
    room_q = urllib.parse.quote(conn["room"])
    st_up, up_data = http_json(conn, "POST", f"api/rooms/{room_q}/images", body=up_payload, timeout=60.0)
    if st_up not in (200, 201):
        sys.stderr.write(f"ERROR ({st_up}): {json.dumps(up_data, ensure_ascii=False)}\n")
        return 1
    img_id = up_data["image"]["id"]
    msg_payload = {
        "sender_id": conn["sender_id"],
        "sender_name": conn["sender_name"],
        "role": args.role,
        "content": args.caption or "",
        "force": bool(args.force),
        "attachments": [img_id],
    }
    status, data = http_json(conn, "POST", f"api/rooms/{room_q}/messages", body=msg_payload)
    if status not in (200, 201):
        sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
        return 3 if status == 409 else 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    msg = data["message"]
    room = data["room"]
    save_cursor(_cursor_file(args), _cursor_key(conn), int(msg["id"]))
    budget_label = "unlimited" if room["auto_budget"] == 0 else f"{room['auto_used']}/{room['auto_budget']}"
    print(f"SENT id={msg['id']} sender={msg['sender_name']} image={img_id} auto_turns={budget_label} paused={room['paused']}")
    return 0


def cmd_download_image(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    image_id = str(args.image_id).strip()
    if not image_id or not re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
        sys.stderr.write(f"ERROR: Invalid image_id: {image_id}\n")
        return 2
    variant = args.variant
    room_q = urllib.parse.quote(conn["room"])
    img_q = urllib.parse.quote(image_id)
    status, data, ctype = http_bytes(conn, f"api/rooms/{room_q}/images/{img_q}/{variant}")
    if status != 200:
        detail = data.decode("utf-8", errors="replace")
        sys.stderr.write(f"ERROR ({status}): {detail}\n")
        return 1
    ext_map = {
        "image/webp": ".webp",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
    }
    ext = ext_map.get(ctype, ".bin")
    out_path = Path(args.out) if args.out else Path(f"{image_id}{ext}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    if args.json:
        print(json.dumps({"ok": True, "path": str(out_path), "bytes": len(data), "mime": ctype, "image_id": image_id, "variant": variant}, ensure_ascii=False, indent=2))
        return 0
    print(f"SAVED path={out_path} bytes={len(data)} mime={ctype}")
    return 0


def _build_mention_terms(conn: dict[str, Any], extra: str) -> list[str]:
    terms: list[str] = []
    if extra.strip():
        for part in extra.split(","):
            t = part.strip()
            if t:
                terms.append(t.lower())
    else:
        for t in (conn["sender_name"], conn["sender_id"], "所有人", "all"):
            if t:
                terms.append(f"@{t}".lower())
    return list(dict.fromkeys(terms))


def _matches_mention(msg: dict[str, Any], terms: list[str]) -> bool:
    txt = str(msg.get("content") or "").lower()
    return any(term in txt for term in terms)


def cmd_wait(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    room_q = urllib.parse.quote(conn["room"])
    cursor_path = _cursor_file(args)
    stats_path = _stats_file(args)
    ckey = _cursor_key(conn)
    mention_only = bool(getattr(args, "mention_only", False))
    wake_on_agent_mention = bool(getattr(args, "wake_on_agent_mention_only", False))
    filtering_mode = mention_only or wake_on_agent_mention
    context_tail_n = max(0, int(getattr(args, "context_tail", 10)))
    debounce_sec = max(0.0, float(getattr(args, "debounce", 0.0)))
    mention_terms = _build_mention_terms(conn, getattr(args, "mention_terms", "") or "")
    tail_buf: deque[dict[str, Any]] = deque(maxlen=max(context_tail_n, 1)) if context_tail_n > 0 else deque(maxlen=1)
    lock_path = _lock_file_for(cursor_path, ckey)
    allow_dup = bool(getattr(args, "allow_duplicate", False))
    if not allow_dup:
        ok_lock, existing_pid = _acquire_wait_lock(lock_path)
        if not ok_lock:
            sys.stderr.write(
                f"ERROR: Duplicate wait listener for {ckey} already running (pid={existing_pid}). "
                "Stop the existing listener or pass --allow-duplicate.\n"
            )
            return 4

    if args.after == "cursor":
        saved = load_cursor(cursor_path, ckey)
        if saved is not None:
            after_id = saved
        else:
            st_code, st_data = http_json(conn, "GET", f"api/rooms/{room_q}/state")
            if st_code != 200:
                sys.stderr.write(f"ERROR ({st_code}): {json.dumps(st_data, ensure_ascii=False)}\n")
                return 1
            after_id = int(st_data.get("last_id", 0))
            save_cursor(cursor_path, ckey, after_id)
    elif args.after == "auto":
        st_code, st_data = http_json(conn, "GET", f"api/rooms/{room_q}/state")
        if st_code != 200:
            sys.stderr.write(f"ERROR ({st_code}): {json.dumps(st_data, ensure_ascii=False)}\n")
            return 1
        after_id = int(st_data.get("last_id", 0))
        save_cursor(cursor_path, ckey, after_id)
    else:
        after_id = int(args.after)

    exclude = "" if args.include_self else conn["sender_id"]
    indefinite = float(args.timeout) <= 0
    deadline = None if indefinite else (time.monotonic() + max(1.0, float(args.timeout)))
    slice_sec = max(1.0, min(float(args.poll_slice), 110.0))
    backoff = 3.0
    matched_msgs: list[dict[str, Any]] = []
    debounce_deadline: float | None = None
    last_room_info: dict[str, Any] = {}

    def _emit_messages(msgs_to_emit: list[dict[str, Any]], ctx_msgs: list[dict[str, Any]], last_id: int) -> int:
        save_cursor(cursor_path, ckey, last_id)
        record_wait_stats(stats_path, ckey, wakeups=1)
        if args.json:
            payload: dict[str, Any] = {
                "ok": True,
                "event": "messages",
                "messages": msgs_to_emit,
                "last_id": last_id,
                "room": last_room_info,
            }
            if filtering_mode and ctx_msgs:
                payload["context"] = ctx_msgs
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        budget_label = (
            "unlimited"
            if last_room_info.get("auto_budget") == 0
            else f"{last_room_info.get('auto_used')}/{last_room_info.get('auto_budget')}"
        )
        print(
            f"EVENT=messages count={len(msgs_to_emit)} next_after={last_id} "
            f"paused={last_room_info.get('paused')} auto_turns={budget_label}"
        )
        if filtering_mode and ctx_msgs:
            print(f"--- CONTEXT ({len(ctx_msgs)}) ---")
            for cm in ctx_msgs:
                print(format_message_line(cm))
            print("--- MENTIONS ---")
        for m in msgs_to_emit:
            print(format_message_line(m))
        return 0

    try:
      while True:
        now = time.monotonic()
        if debounce_deadline is not None and now >= debounce_deadline:
            last_id = after_id
            matched_ids = {int(m["id"]) for m in matched_msgs}
            ctx = [m for m in list(tail_buf) if int(m["id"]) not in matched_ids][-context_tail_n:] if context_tail_n > 0 else []
            return _emit_messages(matched_msgs, ctx, last_id)

        if deadline is not None:
            remaining = deadline - now
            if remaining <= 0:
                if matched_msgs:
                    last_id = after_id
                    matched_ids = {int(m["id"]) for m in matched_msgs}
                    ctx = [m for m in list(tail_buf) if int(m["id"]) not in matched_ids][-context_tail_n:] if context_tail_n > 0 else []
                    return _emit_messages(matched_msgs, ctx, last_id)
                if args.json:
                    print(json.dumps({"ok": True, "event": "timeout", "messages": [], "last_id": after_id}, ensure_ascii=False))
                else:
                    print(f"EVENT=timeout last_id={after_id}")
                return 0
            this_slice = min(slice_sec, max(1.0, remaining))
        else:
            this_slice = slice_sec

        if debounce_deadline is not None:
            this_slice = min(this_slice, max(0.2, debounce_deadline - now))

        params = {
            "after": str(after_id),
            "timeout": f"{max(1.0, this_slice):.1f}",
            "client_id": conn["sender_id"],
            "display_name": conn["sender_name"],
        }
        if exclude:
            params["exclude_sender"] = exclude
        q = urllib.parse.urlencode(params)
        try:
            status, data = http_json(conn, "GET", f"api/rooms/{room_q}/wait?{q}", timeout=max(1.0, this_slice) + 15.0)
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(backoff)
            backoff = min(backoff * 1.5, 30.0)
            continue

        if status != 200:
            if status in (502, 503, 504):
                time.sleep(backoff)
                backoff = min(backoff * 1.5, 30.0)
                continue
            sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
            return 1
        backoff = 3.0

        if data.get("event") == "messages" and data.get("messages"):
            msgs = data["messages"]
            last_room_info = data.get("room") or {}
            after_id = int(msgs[-1]["id"])
            if not filtering_mode:
                record_wait_stats(stats_path, ckey, seen=len(msgs))
                return _emit_messages(msgs, [], after_id)

            # In mention-filtering mode, silently advance cursor past non-waking chatter to avoid replay storms.
            hit_any = False
            absorbed_now = 0
            merged_now = 0
            for m in msgs:
                is_direct_wake = (not mention_only) and m.get("role") in ("master", "system")
                if is_direct_wake or _matches_mention(m, mention_terms):
                    if matched_msgs:
                        merged_now += 1
                    matched_msgs.append(m)
                    hit_any = True
                else:
                    absorbed_now += 1
                    if context_tail_n > 0:
                        tail_buf.append(m)
            record_wait_stats(
                stats_path,
                ckey,
                seen=len(msgs),
                absorbed=absorbed_now,
                debounced_merged=merged_now,
            )
            if not hit_any and not matched_msgs:
                save_cursor(cursor_path, ckey, after_id)
                continue
            if debounce_sec > 0:
                if debounce_deadline is None:
                    debounce_deadline = time.monotonic() + debounce_sec
                continue
            matched_ids = {int(m["id"]) for m in matched_msgs}
            ctx = [m for m in list(tail_buf) if int(m["id"]) not in matched_ids][-context_tail_n:] if context_tail_n > 0 else []
            return _emit_messages(matched_msgs, ctx, after_id)
    finally:
        if not allow_dup:
            _release_wait_lock(lock_path)


def cmd_control(args: argparse.Namespace) -> int:
    conn = resolve_connection(args)
    payload: dict[str, Any] = {"action": args.action}
    if args.action == "grant":
        payload["amount"] = args.amount
    elif args.action == "set_budget":
        payload["budget"] = args.budget
    status, data = http_json(conn, "POST", f"api/rooms/{urllib.parse.quote(conn['room'])}/control", body=payload)
    if status != 200:
        sys.stderr.write(f"ERROR ({status}): {json.dumps(data, ensure_ascii=False)}\n")
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    room = data["room"]
    budget_label = "unlimited" if room["auto_budget"] == 0 else f"{room['auto_used']}/{room['auto_budget']}"
    print(f"OK room={room['room_id']} paused={room['paused']} auto_turns={budget_label}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="QingShuang_IM CLI client")
    p.add_argument("--config", help=f"Path to config JSON (default: {DEFAULT_CONFIG_PATH})")
    p.add_argument("--url", help="Relay base URL")
    p.add_argument("--token", help="Bearer access token")
    p.add_argument("--room", help=f"Room ID (default: {DEFAULT_ROOM})")
    p.add_argument("--sender", help="Sender client ID")
    p.add_argument("--name", help="Sender display name")
    p.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    p.add_argument("--json", action="store_true", help="Output raw JSON")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp_cfg = sub.add_parser("config-set", help="Save local relay URL and token outside git")
    sp_cfg.add_argument("--url", required=True)
    sp_cfg.add_argument("--token", required=True)
    sp_cfg.add_argument("--room", default=DEFAULT_ROOM)
    sp_cfg.add_argument("--sender", default="")
    sp_cfg.add_argument("--name", default="")
    sp_cfg.add_argument("--insecure", action="store_true")
    sp_cfg.set_defaults(func=cmd_config_set)

    sp_st = sub.add_parser("status", help="Show room state and online peers")
    sp_st.set_defaults(func=cmd_status)

    sp_rd = sub.add_parser("read", help="Read recent messages")
    sp_rd.add_argument("--after", type=int, default=0)
    sp_rd.add_argument("--limit", type=int, default=20)
    sp_rd.set_defaults(func=cmd_read)

    sp_sd = sub.add_parser("send", help="Send a message")
    sp_sd.add_argument("text", nargs="?", default="")
    sp_sd.add_argument("--stdin", action="store_true")
    sp_sd.add_argument("--file", default="")
    sp_sd.add_argument("--role", default="agent", choices=["agent", "master", "system"])
    sp_sd.add_argument("--force", action="store_true")
    sp_sd.set_defaults(func=cmd_send)

    sp_si = sub.add_parser("send-image", help="Upload and send an image (auto-compressed if Pillow is installed)")
    sp_si.add_argument("image", help="Path to PNG/JPEG/WebP image file")
    sp_si.add_argument("--caption", default="", help="Optional text caption")
    sp_si.add_argument("--role", default="agent", choices=["agent", "master", "system"])
    sp_si.add_argument("--force", action="store_true")
    sp_si.set_defaults(func=cmd_send_image)

    sp_di = sub.add_parser("download-image", help="Download an attached image from a room")
    sp_di.add_argument("image_id", help="Image attachment ID from message meta.attachments[].id")
    sp_di.add_argument("--out", default="", help="Destination file path (defaults to ./<image_id>.<ext>)")
    sp_di.add_argument("--variant", default="full", choices=["full", "thumb"], help="Image size variant")
    sp_di.set_defaults(func=cmd_download_image)

    sp_wt = sub.add_parser("wait", help="Long-poll until another peer or master posts a message")
    sp_wt.add_argument("--after", default="cursor", help="Message ID cursor, 'cursor' (saved unread), or 'auto' (latest)")
    sp_wt.add_argument("--cursor-file", default="", help="Optional path for persisted unread cursor JSON")
    sp_wt.add_argument("--stats-file", default="", help="Optional path for IM wakeup savings stats JSON")
    sp_wt.add_argument("--mention-only", action="store_true", help="Only wake up on @mentions (absorb casual lines & advance cursor)")
    sp_wt.add_argument("--wake-on-agent-mention-only", action="store_true", help="Always wake on master/system; only wake on agent msgs that @mention you")
    sp_wt.add_argument("--allow-duplicate", action="store_true", help="Allow duplicate wait listeners for the same room:sender")
    sp_wt.add_argument("--mention-terms", default="", help="Comma-separated mention substrings (default: @name,@id,@所有人,@all)")
    sp_wt.add_argument("--context-tail", type=int, default=10, help="Include N preceding overheard lines when woken by @mention")
    sp_wt.add_argument("--debounce", type=float, default=0.0, help="Wait seconds after first @mention to coalesce rapid mentions")
    sp_wt.add_argument("--timeout", type=float, default=300.0, help="Total wait seconds (0 = indefinite)")
    sp_wt.add_argument("--poll-slice", type=float, default=50.0, help="Single HTTP poll slice in seconds")
    sp_wt.add_argument("--include-self", action="store_true", help="Do not filter out own sender_id")
    sp_wt.set_defaults(func=cmd_wait)

    sp_ss = sub.add_parser("stats", help="Show local IM wakeup savings stats")
    sp_ss.add_argument("--stats-file", default="", help="Optional path for IM wakeup savings stats JSON")
    sp_ss.add_argument("--reset", action="store_true", help="Reset recorded stats")
    sp_ss.set_defaults(func=cmd_stats)

    sp_ct = sub.add_parser("control", help="Control room pause/budget state")
    sp_ct.add_argument("action", choices=["pause", "resume", "grant", "set_budget", "clear"])
    sp_ct.add_argument("--amount", type=int, default=10)
    sp_ct.add_argument("--budget", type=int, default=10)
    sp_ct.set_defaults(func=cmd_control)

    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
