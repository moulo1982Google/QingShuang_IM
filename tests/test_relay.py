#!/usr/bin/env python3
"""Automated tests for QingShuang_IM relay server and CLI client."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

import relay_server  # noqa: E402

TEST_TOKEN = "unit-test-secret-token-2026-qsim"


class RelayServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test_relay.db"
        self.httpd = relay_server.create_server("127.0.0.1", 0, self.db_path, TEST_TOKEN)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd.store.close()
        self.thread.join(timeout=3)
        self._tmpdir.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
        auth: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = dict(headers or {})
        if auth and "Authorization" not in hdrs and "Cookie" not in hdrs:
            hdrs["Authorization"] = f"Bearer {TEST_TOKEN}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers.items()), err.read()

    def test_health_and_csp_index(self) -> None:
        status, _, raw = self._req("GET", "/health", auth=False)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])

        status, hdrs, raw = self._req("GET", "/", auth=False)
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        self.assertNotIn("__CSP_NONCE__", html)
        self.assertIn("nonce-", hdrs.get("Content-Security-Policy", ""))
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")

    def test_auth_and_fetch_metadata_guard(self) -> None:
        status, _, _ = self._req("GET", "/api/rooms/east-wing/state", auth=False)
        self.assertEqual(status, 401)

        status, _, _ = self._req(
            "GET",
            "/api/rooms/east-wing/state",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"},
        )
        self.assertEqual(status, 403)

        # Cookie login -> authenticated -> logout with Clear-Site-Data
        status, hdrs, _ = self._req("POST", "/api/auth/login", body={"token": "wrong"}, auth=False)
        self.assertEqual(status, 401)

        status, hdrs, _ = self._req("POST", "/api/auth/login", body={"token": TEST_TOKEN}, auth=False)
        self.assertEqual(status, 200)
        set_cookie = hdrs.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        cookie_pair = set_cookie.split(";", 1)[0]

        status, _, raw = self._req("GET", "/api/auth/me", headers={"Cookie": cookie_pair}, auth=False)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["authenticated"])

        status, hdrs, _ = self._req("POST", "/api/auth/logout", headers={"Cookie": cookie_pair}, auth=False)
        self.assertEqual(status, 200)
        self.assertIn('"cookies"', hdrs.get("Clear-Site-Data", ""))

    def test_budget_gate_and_master_resume(self) -> None:
        status, _, _ = self._req(
            "POST", "/api/rooms/east-wing/control", body={"action": "set_budget", "budget": 2}
        )
        self.assertEqual(status, 200)

        for idx in range(2):
            status, _, raw = self._req(
                "POST",
                "/api/rooms/east-wing/messages",
                body={
                    "sender_id": "qingshuang-home",
                    "sender_name": "家里青霜",
                    "role": "agent",
                    "content": f"msg {idx}",
                },
            )
            self.assertEqual(status, 201)
            payload = json.loads(raw)
            self.assertEqual(payload["budget_reached"], idx == 1)

        # Third agent message must be blocked while paused
        status, _, raw = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "qingshuang-office",
                "sender_name": "公司青霜",
                "role": "agent",
                "content": "should be paused",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)["error"], "room_paused")

        # Master speaking resets auto_used and unpauses
        status, _, raw = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "master",
                "sender_name": "相公",
                "role": "master",
                "content": "继续聊吧",
            },
        )
        self.assertEqual(status, 201)
        room = json.loads(raw)["room"]
        self.assertFalse(room["paused"])
        self.assertEqual(room["auto_used"], 0)

    def test_concurrent_long_poll_instant_wakeup(self) -> None:
        result_box: dict = {}

        def waiter() -> None:
            t0 = time.monotonic()
            status, _, raw = self._req(
                "GET",
                "/api/rooms/east-wing/wait?after=0&exclude_sender=qingshuang-home&timeout=10&client_id=qingshuang-home&display_name=Home",
            )
            result_box["elapsed"] = time.monotonic() - t0
            result_box["status"] = status
            result_box["data"] = json.loads(raw)

        wt = threading.Thread(target=waiter, daemon=True)
        wt.start()
        time.sleep(0.15)

        # Own message should NOT wake up home waiter
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "qingshuang-home",
                "sender_name": "家里青霜",
                "role": "agent",
                "content": "self message",
            },
        )
        time.sleep(0.15)
        self.assertTrue(wt.is_alive())

        # Peer message MUST wake up home waiter immediately
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "qingshuang-office",
                "sender_name": "公司青霜",
                "role": "agent",
                "content": "劳逸不均，大驳！",
            },
        )
        wt.join(timeout=3)
        self.assertFalse(wt.is_alive())
        self.assertEqual(result_box["status"], 200)
        self.assertEqual(result_box["data"]["event"], "messages")
        self.assertEqual(result_box["data"]["messages"][0]["content"], "劳逸不均，大驳！")
        self.assertLess(result_box["elapsed"], 2.0)

    def test_cli_end_to_end(self) -> None:
        cli = str(REPO_ROOT / "client" / "qsim_cli.py")
        cfg_file = str(Path(self._tmpdir.name) / "cli_cfg.json")

        cp = subprocess.run(
            [
                sys.executable,
                cli,
                "--config",
                cfg_file,
                "config-set",
                "--url",
                self.base_url,
                "--token",
                TEST_TOKEN,
                "--sender",
                "qingshuang-home",
                "--name",
                "家里青霜",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("Saved QingShuang_IM config", cp.stdout)

        cp_send = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "send", "午安，公司那头还好吗？"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("SENT id=1", cp_send.stdout)

        cp_read = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "read"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("午安，公司那头还好吗？", cp_read.stdout)

        # Offline peer message posted after cursor=1 MUST be immediately delivered by `wait --after cursor`
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "master",
                "sender_name": "相公",
                "role": "master",
                "content": "你睡着的时候我说的话",
            },
        )
        cp_wait = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "wait", "--after", "cursor", "--timeout", "3"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("EVENT=messages count=1 next_after=2", cp_wait.stdout)
        self.assertIn("你睡着的时候我说的话", cp_wait.stdout)

    def test_scoped_tokens_room_and_sender_isolation(self) -> None:
        fox_token = "tushan-yue-scoped-token-2026-test"
        tmp_dir = Path(self._tmpdir.name)
        scoped_db = tmp_dir / "scoped.db"
        srv = relay_server.create_server(
            "127.0.0.1",
            0,
            scoped_db,
            TEST_TOKEN,
            token_policies={
                fox_token: {
                    "name": "tushan-yue",
                    "allowed_rooms": ["main-hall"],
                    "allowed_senders": ["tushan-yue"],
                    "can_control": False,
                }
            },
        )
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        def call(method: str, path: str, tok: str, body: dict | None = None) -> tuple[int, dict]:
            hdrs = {"Authorization": f"Bearer {tok}"}
            raw = None
            if body is not None:
                raw = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            req = urllib.request.Request(f"{base}{path}", data=raw, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            # Admin sees both east-wing and main-hall
            st, data = call("GET", "/api/rooms", TEST_TOKEN)
            self.assertEqual(st, 200)
            self.assertEqual({r["room_id"] for r in data["rooms"]}, {"east-wing", "main-hall"})

            # Tushan Yue only sees main-hall
            st, data = call("GET", "/api/rooms", fox_token)
            self.assertEqual(st, 200)
            self.assertEqual([r["room_id"] for r in data["rooms"]], ["main-hall"])

            # Tushan Yue blocked from east-wing (403)
            st, err = call("GET", "/api/rooms/east-wing/messages", fox_token)
            self.assertEqual(st, 403)
            self.assertEqual(err["error"], "room_forbidden")
            st, err = call(
                "POST",
                "/api/rooms/east-wing/messages",
                fox_token,
                {"sender_id": "tushan-yue", "sender_name": "涂山月", "role": "agent", "content": "sneak"},
            )
            self.assertEqual(st, 403)

            # Tushan Yue blocked from spoofing another sender in main-hall (403)
            st, err = call(
                "POST",
                "/api/rooms/main-hall/messages",
                fox_token,
                {"sender_id": "qingshuang-home", "sender_name": "家里青霜", "role": "agent", "content": "spoof"},
            )
            self.assertEqual(st, 403)
            self.assertEqual(err["error"], "sender_forbidden")

            # Tushan Yue blocked from control (403)
            st, err = call("POST", "/api/rooms/main-hall/control", fox_token, {"action": "pause"})
            self.assertEqual(st, 403)
            self.assertEqual(err["error"], "control_forbidden")

            # Tushan Yue allowed to post as herself in main-hall
            st, ok = call(
                "POST",
                "/api/rooms/main-hall/messages",
                fox_token,
                {"sender_id": "tushan-yue", "sender_name": "涂山月", "role": "agent", "content": "哼，椅子挺稳。"},
            )
            self.assertEqual(st, 201)
            self.assertEqual(ok["message"]["room_id"], "main-hall")
        finally:
            srv.shutdown()
            srv.server_close()
            srv.store.close()
            th.join(timeout=3)

        # Mention-only boundary tests: absorb 4 casual lines (advance cursor), ignore self @, coalesce 2 rapid @s, print context tail
        cli = str(REPO_ROOT / "client" / "qsim_cli.py")
        cfg_file = str(Path(self._tmpdir.name) / "cli_mention_cfg.json")
        subprocess.run(
            [
                sys.executable,
                cli,
                "--config",
                cfg_file,
                "config-set",
                "--url",
                self.base_url,
                "--token",
                TEST_TOKEN,
                "--room",
                "main-hall",
                "--sender",
                "qingshuang-office",
                "--name",
                "公司青霜",
            ],
            capture_output=True,
            check=True,
        )
        # Seed cursor at 0 via explicit --after 0; post self-mention first (must NOT wake!)
        self._req(
            "POST",
            "/api/rooms/main-hall/messages",
            body={"sender_id": "qingshuang-office", "sender_name": "公司青霜", "role": "agent", "content": "@公司青霜 self ping"},
        )
        for i in range(4):
            self._req(
                "POST",
                "/api/rooms/main-hall/messages",
                body={"sender_id": "tushan-yue", "sender_name": "涂山月", "role": "agent", "content": f"闲聊第{i+1}句"},
            )
        # Start waiter in mention-only mode with debounce=1.5s
        def send_two_mentions() -> None:
            time.sleep(0.35)
            self._req(
                "POST",
                "/api/rooms/main-hall/messages",
                body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "@公司青霜 第一句"},
            )
            time.sleep(0.25)
            self._req(
                "POST",
                "/api/rooms/main-hall/messages",
                body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "@公司青霜 第二句"},
            )
            time.sleep(0.2)
            # Trailing casual message inside debounce window must still advance next_after/cursor
            self._req(
                "POST",
                "/api/rooms/main-hall/messages",
                body={"sender_id": "tushan-yue", "sender_name": "涂山月", "role": "agent", "content": "防抖窗口里的尾随闲聊"},
            )

        sender_th = threading.Thread(target=send_two_mentions, daemon=True)
        sender_th.start()
        cp_m = subprocess.run(
            [
                sys.executable,
                cli,
                "--config",
                cfg_file,
                "wait",
                "--after",
                "0",
                "--mention-only",
                "--context-tail",
                "3",
                "--debounce",
                "1.5",
                "--timeout",
                "6",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        sender_th.join(timeout=3)
        self.assertIn("EVENT=messages count=2", cp_m.stdout)
        self.assertIn("--- CONTEXT (3) ---", cp_m.stdout)
        self.assertIn("闲聊第4句", cp_m.stdout)
        self.assertNotIn("self ping", cp_m.stdout)
        self.assertIn("@公司青霜 第一句", cp_m.stdout)
        self.assertIn("@公司青霜 第二句", cp_m.stdout)
        # Confirm cursor advanced past the 2 mentions AND the trailing casual line (no replay)
        cursor_path = Path(self._tmpdir.name) / "cli_mention_cfg_cursors.json"
        saved = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["main-hall:qingshuang-office"], 8)
        # Confirm wakeup savings stats probe recorded absorbed + merged + single wakeup
        cp_stats = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "stats"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("wakeups=1", cp_stats.stdout)
        self.assertIn("absorbed=5", cp_stats.stdout)
        self.assertIn("debounced_merged=1", cp_stats.stdout)

    def test_web_assets_mentions_and_no_innerhtml(self) -> None:
        status, _, raw_js = self._req("GET", "/assets/app.js", auth=False)
        self.assertEqual(status, 200)
        js_text = raw_js.decode("utf-8")
        self.assertNotIn("innerHTML", js_text)
        self.assertIn("renderRichContent", js_text)
        self.assertIn("MASTER_MENTION_RE", js_text)
        self.assertIn("openLightbox", js_text)

        status, _, raw_css = self._req("GET", "/assets/style.css", auth=False)
        self.assertEqual(status, 200)
        css_text = raw_css.decode("utf-8")
        self.assertIn(".mention-master", css_text)
        self.assertIn(".pending-remove", css_text)

    def test_image_upload_serve_and_message_attachment(self) -> None:
        # 1x1 valid PNG
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        )
        b64 = base64.b64encode(png_bytes).decode("ascii")

        # Reject non-image magic bytes
        st_bad, _, raw_bad = self._req(
            "POST",
            "/api/rooms/east-wing/images",
            body={"full_data": base64.b64encode(b"not an image").decode("ascii")},
        )
        self.assertEqual(st_bad, 400)
        self.assertEqual(json.loads(raw_bad)["error"], "unsupported_image_type")

        # Valid upload
        st_up, _, raw_up = self._req(
            "POST",
            "/api/rooms/east-wing/images",
            body={"full_data": b64, "thumb_data": b64, "width": 1, "height": 1},
        )
        self.assertEqual(st_up, 201)
        img_meta = json.loads(raw_up)["image"]
        img_id = img_meta["id"]

        # Unauthenticated GET must be blocked
        st_unauth, _, _ = self._req("GET", f"/api/rooms/east-wing/images/{img_id}/thumb", auth=False)
        self.assertEqual(st_unauth, 401)

        # Authenticated thumb + full return immutable + nosniff
        for variant in ("thumb", "full"):
            st_get, hdrs, body = self._req("GET", f"/api/rooms/east-wing/images/{img_id}/{variant}")
            self.assertEqual(st_get, 200)
            self.assertEqual(hdrs.get("Content-Type"), "image/png")
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertIn("immutable", hdrs.get("Cache-Control", ""))
            self.assertEqual(body, png_bytes)

        # Image-only message is accepted
        st_msg, _, raw_msg = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={
                "sender_id": "master",
                "sender_name": "相公",
                "role": "master",
                "content": "",
                "attachments": [img_id],
            },
        )
        self.assertEqual(st_msg, 201)
        atts = json.loads(raw_msg)["message"]["meta"]["attachments"]
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0]["id"], img_id)

        # CLI send-image end-to-end
        img_file = Path(self._tmpdir.name) / "tiny.png"
        img_file.write_bytes(png_bytes)
        cli = str(REPO_ROOT / "client" / "qsim_cli.py")
        cfg_file = str(Path(self._tmpdir.name) / "cli_img_cfg.json")
        subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "config-set", "--url", self.base_url, "--token", TEST_TOKEN],
            capture_output=True,
            check=True,
        )
        cp = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "send-image", str(img_file), "--caption", "试发一张"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("SENT id=2", cp.stdout)

    def test_default_auto_budget_unlimited(self) -> None:
        st, _, raw = self._req("GET", "/api/rooms/east-wing/state")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["room"]["auto_budget"], 0)

    def test_login_rate_limit_429(self) -> None:
        hdrs = {"X-Real-IP": "203.0.113.9"}
        for _ in range(relay_server.LOGIN_MAX_FAILURES):
            st, _, _ = self._req("POST", "/api/auth/login", body={"token": "bad"}, headers=hdrs, auth=False)
            self.assertEqual(st, 401)
        st, resp_hdrs, raw = self._req("POST", "/api/auth/login", body={"token": "bad"}, headers=hdrs, auth=False)
        self.assertEqual(st, 429)
        self.assertEqual(json.loads(raw)["error"], "rate_limited")
        self.assertIn("Retry-After", resp_hdrs)
        # Different client IP must not be blocked
        st_other, _, _ = self._req(
            "POST",
            "/api/auth/login",
            body={"token": TEST_TOKEN},
            headers={"X-Real-IP": "203.0.113.10"},
            auth=False,
        )
        self.assertEqual(st_other, 200)

    def test_pwa_assets_and_copy_button(self) -> None:
        st_idx, _, raw_idx = self._req("GET", "/", auth=False)
        self.assertEqual(st_idx, 200)
        idx_html = raw_idx.decode("utf-8")
        self.assertIn("manifest.webmanifest", idx_html)
        self.assertIn("viewport-fit=cover", idx_html)
        self.assertIn('id="mention-menu"', idx_html)
        self.assertIn('id="camera-input"', idx_html)
        self.assertIn('capture="environment"', idx_html)

        st_man, hdrs_man, raw_man = self._req("GET", "/assets/manifest.webmanifest", auth=False)
        self.assertEqual(st_man, 200)
        self.assertIn("manifest+json", hdrs_man.get("Content-Type", ""))
        self.assertEqual(hdrs_man.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(json.loads(raw_man)["display"], "standalone")

        st_ico, hdrs_ico, raw_ico = self._req("GET", "/assets/icon.svg", auth=False)
        self.assertEqual(st_ico, 200)
        self.assertIn("image/svg+xml", hdrs_ico.get("Content-Type", ""))
        self.assertIn("霜", raw_ico.decode("utf-8"))

        st_js, _, raw_js = self._req("GET", "/assets/app.js", auth=False)
        self.assertEqual(st_js, 200)
        js_text = raw_js.decode("utf-8")
        self.assertNotIn("innerHTML", js_text)
        self.assertIn("copyText", js_text)
        self.assertIn("updateMentionMenu", js_text)
        self.assertIn("insertMention", js_text)
        self.assertIn("btnCamera", js_text)
        self.assertIn("client_msg_id", js_text)
        self.assertIn("state.sending", js_text)

        st_css, _, raw_css = self._req("GET", "/assets/style.css", auth=False)
        self.assertEqual(st_css, 200)
        css_text = raw_css.decode("utf-8")
        self.assertIn(".msg-copy", css_text)
        self.assertIn("safe-area-inset-bottom", css_text)
        self.assertIn(".mention-menu", css_text)
        self.assertIn(".composer-tools", css_text)
        self.assertIn("min-height: 0;", css_text)
        self.assertIn(".mention-menu[hidden]", css_text)

    def test_cli_agent_mention_filter_gap_check_and_singleton_lock(self) -> None:
        cli = str(REPO_ROOT / "client" / "qsim_cli.py")
        tmp_dir = Path(self._tmpdir.name)
        cfg_file = str(tmp_dir / "cli_b2_cfg.json")
        subprocess.run(
            [
                sys.executable,
                cli,
                "--config",
                cfg_file,
                "config-set",
                "--url",
                self.base_url,
                "--token",
                TEST_TOKEN,
                "--room",
                "east-wing",
                "--sender",
                "qingshuang-office",
                "--name",
                "公司青霜",
            ],
            capture_output=True,
            check=True,
        )
        # Seed cursor at 1 via initial send
        cp1 = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "send", "开场"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("SENT id=1", cp1.stdout)

        # Peer posts #2 before our send #3 -> gap check must report MISSED #2
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "qingshuang-home", "sender_name": "家里青霜", "role": "agent", "content": "抢答一条"},
        )
        cp3 = subprocess.run(
            [sys.executable, cli, "--config", cfg_file, "send", "补报"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("SENT id=3", cp3.stdout)
        self.assertIn("MISSED count=1", cp3.stdout)
        self.assertIn("抢答一条", cp3.stdout)

        # --wake-on-agent-mention-only absorbs unmentioned agent line #4, wakes on master #5 with context tail
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "qingshuang-home", "sender_name": "家里青霜", "role": "agent", "content": "纯陪聊不艾特"},
        )
        self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "主上开口"},
        )
        cp_w = subprocess.run(
            [
                sys.executable,
                cli,
                "--config",
                cfg_file,
                "wait",
                "--after",
                "cursor",
                "--wake-on-agent-mention-only",
                "--context-tail",
                "5",
                "--timeout",
                "3",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("EVENT=messages count=1 next_after=5", cp_w.stdout)
        self.assertIn("--- CONTEXT (1) ---", cp_w.stdout)
        self.assertIn("纯陪聊不艾特", cp_w.stdout)
        self.assertIn("主上开口", cp_w.stdout)

        # Singleton lock rejects concurrent duplicate wait on same room:sender (exit code 4)
        p_first = subprocess.Popen(
            [sys.executable, cli, "--config", cfg_file, "wait", "--after", "cursor", "--timeout", "10"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            time.sleep(0.35)
            p_dup = subprocess.run(
                [sys.executable, cli, "--config", cfg_file, "wait", "--after", "cursor", "--timeout", "3"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(p_dup.returncode, 4)
            self.assertIn("Duplicate wait listener", p_dup.stderr)
        finally:
            p_first.terminate()
            p_first.wait(timeout=5)

        # No leftover atomic write temp files
        self.assertEqual(list(tmp_dir.glob("*.tmp")), [])

    def test_client_msg_id_dedup(self) -> None:
        body = {
            "sender_id": "master",
            "sender_name": "相公",
            "role": "master",
            "content": "弱网连点测试",
            "client_msg_id": "cid-abc-123",
        }
        st1, _, raw1 = self._req("POST", "/api/rooms/east-wing/messages", body=body)
        self.assertEqual(st1, 201)
        m1 = json.loads(raw1)["message"]

        st2, _, raw2 = self._req("POST", "/api/rooms/east-wing/messages", body=body)
        self.assertEqual(st2, 200)
        d2 = json.loads(raw2)
        self.assertTrue(d2.get("deduped"))
        self.assertEqual(d2["message"]["id"], m1["id"])

        st_l, _, raw_l = self._req("GET", "/api/rooms/east-wing/messages?after=0")
        self.assertEqual(st_l, 200)
        self.assertEqual(len(json.loads(raw_l)["messages"]), 1)

    def test_byte_range_parser_and_video_assets(self) -> None:
        self.assertIsNone(relay_server.parse_byte_range("", 100))
        self.assertEqual(relay_server.parse_byte_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(relay_server.parse_byte_range("bytes=90-", 100), (90, 99))
        self.assertEqual(relay_server.parse_byte_range("bytes=-10", 100), (90, 99))
        self.assertEqual(relay_server.parse_byte_range("bytes=0-999", 100), (0, 99))
        self.assertEqual(relay_server.parse_byte_range("bytes=100-110", 100), "invalid")
        self.assertEqual(relay_server.parse_byte_range("bytes=20-10", 100), "invalid")
        self.assertEqual(relay_server.parse_byte_range("bytes=-0", 100), "invalid")

        st_idx, hdrs_idx, raw_idx = self._req("GET", "/", auth=False)
        self.assertEqual(st_idx, 200)
        self.assertIn("media-src 'self'", hdrs_idx.get("Content-Security-Policy", ""))
        self.assertIn('id="video-input"', raw_idx.decode("utf-8"))
        st_js, _, raw_js = self._req("GET", "/assets/app.js", auth=False)
        self.assertEqual(st_js, 200)
        js_text = raw_js.decode("utf-8")
        self.assertIn("btnVideo", js_text)
        self.assertIn("openVideoLightbox", js_text)
        self.assertNotIn("innerHTML", js_text)

    def test_video_upload_transcode_range_206(self) -> None:
        import shutil
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed in this environment")
        src_mp4 = Path(self._tmpdir.name) / "src.mp4"
        subprocess.run(
            [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=1",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                str(src_mp4),
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        raw_bytes = src_mp4.read_bytes()
        req = urllib.request.Request(
            f"{self.base_url}/api/rooms/east-wing/videos",
            data=raw_bytes,
            headers={"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "video/mp4"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual(resp.status, 201)
            vid_meta = json.loads(resp.read().decode("utf-8"))["video"]
        vid_id = vid_meta["id"]
        self.assertGreater(vid_meta["video_bytes"], 0)
        self.assertGreater(vid_meta["poster_bytes"], 0)

        # Poster loads cleanly
        st_p, hdrs_p, body_p = self._req("GET", f"/api/rooms/east-wing/videos/{vid_id}/poster")
        self.assertEqual(st_p, 200)
        self.assertEqual(hdrs_p.get("Content-Type"), "image/jpeg")
        self.assertGreater(len(body_p), 0)

        # Range request returns 206 Partial Content (required by iPhone Safari)
        st_r, hdrs_r, body_r = self._req(
            "GET",
            f"/api/rooms/east-wing/videos/{vid_id}/play",
            headers={"Range": "bytes=0-15"},
        )
        self.assertEqual(st_r, 206)
        self.assertEqual(len(body_r), 16)
        self.assertTrue(hdrs_r.get("Content-Range", "").startswith("bytes 0-15/"))
        self.assertEqual(hdrs_r.get("Accept-Ranges"), "bytes")

        # Out-of-range returns 416
        st_416, _, _ = self._req(
            "GET",
            f"/api/rooms/east-wing/videos/{vid_id}/play",
            headers={"Range": "bytes=99999999-"},
        )
        self.assertEqual(st_416, 416)

        # Video-only message accepted
        st_m, _, raw_m = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "", "videos": [vid_id]},
        )
        self.assertEqual(st_m, 201)
        self.assertEqual(json.loads(raw_m)["message"]["meta"]["videos"][0]["id"], vid_id)

    def test_clean_text_for_tts_and_voice_assets(self) -> None:
        cleaned = relay_server.clean_text_for_tts(
            "**主人**看这里 [详情](https://example.com/a) ```python\nprint(1)\n``` https://foo.bar [图片 x1] `ok`"
        )
        self.assertIn("主人看这里 详情", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("print(1)", cleaned)
        self.assertNotIn("[图片 x1]", cleaned)
        self.assertNotIn("`", cleaned)

        long_txt = "今天天气真好。" * 100
        truncated = relay_server.clean_text_for_tts(long_txt, max_chars=50)
        self.assertLessEqual(len(truncated), 50)
        self.assertTrue(truncated.endswith("。"))

        self.assertEqual(relay_server.clean_text_for_tts("[图片 x2] https://a.b"), "")

        st_idx, _, raw_idx = self._req("GET", "/", auth=False)
        self.assertEqual(st_idx, 200)
        idx_html = raw_idx.decode("utf-8")
        self.assertIn('id="btn-audio"', idx_html)
        self.assertIn('id="audio-input"', idx_html)
        self.assertIn('id="rec-bar"', idx_html)

        st_js, _, raw_js = self._req("GET", "/assets/app.js", auth=False)
        self.assertEqual(st_js, 200)
        js_text = raw_js.decode("utf-8")
        self.assertIn("toggleTtsPlayback", js_text)
        self.assertIn("startOrStopRecording", js_text)
        self.assertNotIn("innerHTML", js_text)

        st_css, _, raw_css = self._req("GET", "/assets/style.css", auth=False)
        self.assertEqual(st_css, 200)
        css_text = raw_css.decode("utf-8")
        self.assertIn(".rec-bar[hidden]", css_text)
        self.assertIn(".msg-tts", css_text)
        self.assertIn(".audio-card", css_text)

    def test_tts_endpoint_cache_auth_and_rate_limit(self) -> None:
        st_v, _, raw_v = self._req("GET", "/api/tts/voices")
        self.assertEqual(st_v, 200)
        v_data = json.loads(raw_v)
        self.assertTrue(v_data["ok"])
        self.assertGreaterEqual(len(v_data["voices"]), 3)

        st_m, _, raw_m = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "qingshuang-office", "sender_name": "公司青霜", "role": "agent", "content": "冬至安康，主人记得趁热吃饺子。"},
        )
        self.assertEqual(st_m, 201)
        msg_id = json.loads(raw_m)["message"]["id"]

        st_empty_m, _, raw_empty_m = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "https://only-url.example"},
        )
        self.assertEqual(st_empty_m, 201)
        empty_msg_id = json.loads(raw_empty_m)["message"]["id"]

        calls: list[tuple[str, str]] = []
        fake_mp3 = b"ID3fake-mp3-payload-0123456789"

        def fake_synth(text: str, voice: str, rate: str, pitch: str, out_mp3: Path) -> None:
            calls.append((text, voice))
            out_mp3.write_bytes(fake_mp3)

        orig_synth = self.httpd.store._tts_synthesizer
        self.httpd.store._tts_synthesizer = fake_synth
        try:
            # Empty speakable text -> 400
            st_e, _, _ = self._req("GET", f"/api/rooms/east-wing/messages/{empty_msg_id}/tts")
            self.assertEqual(st_e, 400)

            # First synthesis -> 200, called once
            st1, hdrs1, body1 = self._req("GET", f"/api/rooms/east-wing/messages/{msg_id}/tts")
            self.assertEqual(st1, 200)
            self.assertEqual(hdrs1.get("Content-Type"), "audio/mpeg")
            self.assertEqual(body1, fake_mp3)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], "zh-CN-XiaoyiNeural")

            # Second request hits disk cache -> no extra synthesis
            st2, _, body2 = self._req(
                "GET",
                f"/api/rooms/east-wing/messages/{msg_id}/tts",
                headers={"Range": "bytes=0-9"},
            )
            self.assertEqual(st2, 206)
            self.assertEqual(body2, fake_mp3[:10])
            self.assertEqual(len(calls), 1)

            # Non-whitelisted voice falls back to sender default (no injection)
            st3, _, _ = self._req("GET", f"/api/rooms/east-wing/messages/{msg_id}/tts?voice=../../bad")
            self.assertEqual(st3, 200)
            self.assertEqual(len(calls), 1)

            # Wrong room cannot fetch east-wing message TTS
            st_404, _, _ = self._req("GET", f"/api/rooms/main-hall/messages/{msg_id}/tts")
            self.assertEqual(st_404, 404)

            # Rate limit kicks in after TTS_RATE_LIMIT_MAX misses
            orig_max = relay_server.TTS_RATE_LIMIT_MAX
            try:
                for i in range(orig_max + 2):
                    allowed = self.httpd.store.check_tts_rate_limit("unit-rate-key")
                    if i < orig_max:
                        self.assertTrue(allowed)
                    else:
                        self.assertFalse(allowed)
            finally:
                relay_server.TTS_RATE_LIMIT_MAX = orig_max
        finally:
            self.httpd.store._tts_synthesizer = orig_synth

        # Env override precedence and Volcengine routing / unconfigured 503
        import os
        saved_env = {k: os.environ.get(k) for k in ("QINGSHUANG_IM_TTS_PROVIDER", "QINGSHUANG_IM_TTS_VOICE", "VOLCENGINE_TTS_APPID", "VOLCENGINE_TTS_TOKEN", "VOLCENGINE_TTS_API_KEY")}
        orig_volc = self.httpd.store._tts_volcengine_synthesizer
        volc_calls: list[tuple[str, str]] = []

        def fake_volc(text: str, preset: dict[str, str], out_mp3: Path) -> None:
            volc_calls.append((text, preset["voice"]))
            out_mp3.write_bytes(fake_mp3)

        try:
            os.environ["QINGSHUANG_IM_TTS_VOICE"] = "xiaochen"
            pk, _ = relay_server.resolve_tts_preset("qingshuang-office", "", provider="edge")
            self.assertEqual(pk, "xiaochen")
            os.environ.pop("QINGSHUANG_IM_TTS_VOICE", None)

            os.environ["QINGSHUANG_IM_TTS_PROVIDER"] = "volcengine"
            for k in ("VOLCENGINE_TTS_APPID", "VOLCENGINE_TTS_TOKEN", "VOLCENGINE_TTS_API_KEY"):
                os.environ.pop(k, None)
            st_503, _, _ = self._req("GET", f"/api/rooms/east-wing/messages/{msg_id}/tts")
            self.assertEqual(st_503, 503)

            os.environ["VOLCENGINE_TTS_APPID"] = "test-app"
            os.environ["VOLCENGINE_TTS_TOKEN"] = "test-tok"
            self.httpd.store._tts_volcengine_synthesizer = fake_volc
            st_vo, _, body_vo = self._req("GET", f"/api/rooms/east-wing/messages/{msg_id}/tts")
            self.assertEqual(st_vo, 200)
            self.assertEqual(body_vo, fake_mp3)
            self.assertEqual(volc_calls[0][1], "zh_female_meilinvyou_emo_v2_mars_bigtts")

            st_h, _, raw_h = self._req(
                "POST",
                "/api/rooms/east-wing/messages",
                body={"sender_id": "qingshuang-home", "sender_name": "家里青霜", "role": "agent", "content": "相公早安。"},
            )
            self.assertEqual(st_h, 201)
            home_mid = json.loads(raw_h)["message"]["id"]
            st_vh, _, _ = self._req("GET", f"/api/rooms/east-wing/messages/{home_mid}/tts")
            self.assertEqual(st_vh, 200)
            self.assertEqual(volc_calls[1][1], "saturn_zh_female_chengshujiejie_tob")

            # Raw exception string must not leak to client
            def boom_volc(text: str, preset: dict[str, str], out_mp3: Path) -> None:
                raise RuntimeError("SECRET_INTERNAL_TOKEN_LEAK")

            self.httpd.store._tts_volcengine_synthesizer = boom_volc
            st_err, _, raw_err = self._req("GET", f"/api/rooms/east-wing/messages/{home_mid}/tts?voice=meilinvyou")
            self.assertEqual(st_err, 502)
            self.assertNotIn("SECRET_INTERNAL_TOKEN_LEAK", raw_err.decode("utf-8"))
        finally:
            self.httpd.store._tts_volcengine_synthesizer = orig_volc
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_audio_upload_transcode_range_206(self) -> None:
        import shutil
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed in this environment")
        src_wav = Path(self._tmpdir.name) / "src.wav"
        subprocess.run(
            [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-ar", "16000", "-ac", "1",
                str(src_wav),
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        raw_bytes = src_wav.read_bytes()
        req = urllib.request.Request(
            f"{self.base_url}/api/rooms/east-wing/audios",
            data=raw_bytes,
            headers={"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "audio/wav"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual(resp.status, 201)
            aud_meta = json.loads(resp.read().decode("utf-8"))["audio"]
        aid = aud_meta["id"]
        self.assertGreater(aud_meta["audio_bytes"], 0)
        self.assertGreater(aud_meta["duration_sec"], 0.5)

        st_r, hdrs_r, body_r = self._req(
            "GET",
            f"/api/rooms/east-wing/audios/{aid}/play",
            headers={"Range": "bytes=0-15"},
        )
        self.assertEqual(st_r, 206)
        self.assertEqual(len(body_r), 16)
        self.assertTrue(hdrs_r.get("Content-Range", "").startswith("bytes 0-15/"))

        st_416, _, _ = self._req(
            "GET",
            f"/api/rooms/east-wing/audios/{aid}/play",
            headers={"Range": "bytes=99999999-"},
        )
        self.assertEqual(st_416, 416)

        st_m, _, raw_m = self._req(
            "POST",
            "/api/rooms/east-wing/messages",
            body={"sender_id": "master", "sender_name": "相公", "role": "master", "content": "", "audios": [aid]},
        )
        self.assertEqual(st_m, 201)
        msg_obj = json.loads(raw_m)["message"]
        self.assertEqual(msg_obj["meta"]["audios"][0]["id"], aid)

        cli_line = Path(REPO_ROOT / "client" / "qsim_cli.py").read_text(encoding="utf-8")
        self.assertIn("[语音 x", cli_line)


if __name__ == "__main__":
    unittest.main()
