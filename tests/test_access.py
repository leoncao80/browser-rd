#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v0.3 回归测试：每设备独立 token、本地审计日志、IPv6/TLS 配置、新配置项优先级

运行: python3 tests/test_access.py
不依赖真实 X11/显示。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import secrets
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items()
             if not (k.startswith("RD_") or k == "DISPLAY")}


class DummyInput:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()
        self.clip = ""
        self.set_calls = []

    def get_clip(self):
        return self.clip

    def set_clip(self, text):
        self.set_calls.append(text)
        self.clip = text
        return True

    def poll_cursor(self):
        return None

    def release_all(self):
        pass


class AccessTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "master-token-1234567890"
    PHONE = "phone-token-aaaa1111"
    TABLET = "tablet-token-bbbb2222"

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.share = self.tmp_path / "share"
        self.share.mkdir()
        self.token_file = self.tmp_path / "token"
        self.token_file.write_text(self.TOKEN, encoding="utf-8")
        self.audit_log = self.tmp_path / "audit.log"
        args = argparse.Namespace(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(self.token_file), name="test-host", id="test-id",
            devices=str(self.tmp_path / "devices.json"), confirm=False, print_url=False,
            files=True, files_dir=[str(self.share)], files_max_mb=None,
            clipboard=True, clipboard_read=True, clipboard_write=True,
            backend="x11", ipv6=False, tls_cert="", tls_key="",
            device_tokens={"phone": self.PHONE, "tablet": self.TABLET},
            audit=True, audit_log=str(self.audit_log),
        )
        self.args = args
        self._orig_inp = agent_mod.X11Input
        self._orig_win_inp = getattr(agent_mod, "WinInput", None)
        self._orig_geo = agent_mod.x11_geometry
        self._orig_mons = agent_mod.enumerate_monitors
        agent_mod.X11Input = DummyInput
        if hasattr(agent_mod, "WinInput"):
            agent_mod.WinInput = DummyInput
        agent_mod.x11_geometry = lambda _d: (640, 480)
        agent_mod.enumerate_monitors = lambda _d: [
            {"i": 0, "name": "s", "x": 0, "y": 0, "w": 640, "h": 480, "primary": True}]
        self.agent = agent_mod.Agent(args)
        self.server = await asyncio.start_server(self.agent.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.serve_task = asyncio.create_task(self.server.serve_forever())

    async def asyncTearDown(self):
        self.server.close()
        try:
            await asyncio.wait_for(self.server.wait_closed(), 2)
        except Exception:
            pass
        self.serve_task.cancel()
        try:
            await self.serve_task
        except BaseException:
            pass
        agent_mod.X11Input = self._orig_inp
        if self._orig_win_inp is not None:
            agent_mod.WinInput = self._orig_win_inp
        agent_mod.x11_geometry = self._orig_geo
        agent_mod.enumerate_monitors = self._orig_mons
        self.tmp.cleanup()

    async def _http(self, method: str, path: str, headers: dict | None = None,
                    body: bytes = b""):
        headers = headers or {}
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
                 "Connection: close"]
        for k, v in headers.items():
            lines.append(f"{k}: {v}")
        if body or method == "POST":
            lines.append(f"Content-Length: {len(body)}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        await writer.drain()
        data = await reader.read()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        head, _, rbody = data.partition(b"\r\n\r\n")
        head_txt = head.decode("latin1", "ignore")
        status_line = head_txt.split("\r\n")[0] if head_txt else ""
        status = int(status_line.split()[1]) if len(status_line.split()) >= 2 else 0
        hdrs = {}
        for ln in head_txt.split("\r\n")[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return status, hdrs, rbody

    async def _ws_connect(self, bearer: str):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        req = (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               f"Origin: http://127.0.0.1:{self.port}\r\n"
               f"Authorization: Bearer {bearer}\r\n\r\n")
        writer.write(req.encode())
        await writer.drain()
        head = await reader.readuntil(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 101"), head[:80])
        # 读第一帧（hello，未掩码）
        hdr = await reader.readexactly(2)
        ln = hdr[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", await reader.readexactly(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", await reader.readexactly(8))[0]
        payload = await reader.readexactly(ln)
        return reader, writer, json.loads(payload.decode("utf-8"))

    def _audit_records(self) -> list:
        if not self.audit_log.exists():
            return []
        return [json.loads(ln) for ln in self.audit_log.read_text(encoding="utf-8").splitlines()
                if ln.strip()]

    async def test_device_tokens_and_cookies(self):
        # 设备 token 可打开页面并拿到独立 cookie
        st, hdrs, _ = await self._http("GET", f"/?token={quote(self.PHONE)}")
        self.assertEqual(st, 200)
        sc = hdrs.get("set-cookie", "")
        self.assertIn("rd_token=", sc)
        self.assertNotIn(self.PHONE, sc)
        phone_cookie = sc.split("rd_token=", 1)[1].split(";", 1)[0]
        self.assertNotEqual(phone_cookie, self.agent.cookie_value)

        # cookie 可用
        st, _, _ = await self._http("GET", "/api/info", {"Cookie": f"rd_token={phone_cookie}"})
        self.assertEqual(st, 200)
        # Bearer 设备 token 可用
        st, _, body = await self._http("GET", "/api/info",
                                       {"Authorization": f"Bearer {self.TABLET}"})
        self.assertEqual(st, 200)
        expected_backend = "win" if agent_mod.IS_WIN else "x11"
        self.assertEqual(json.loads(body)["backend"], expected_backend)
        # 主 token 仍可用
        st, _, _ = await self._http("GET", "/api/info",
                                    {"Authorization": f"Bearer {self.TOKEN}"})
        self.assertEqual(st, 200)
        # 错误 token 拒绝
        st, _, _ = await self._http("GET", "/api/info", {"Authorization": "Bearer wrong"})
        self.assertEqual(st, 401)

        # 身份标签
        self.assertEqual(self.agent.match_auth({"token": [self.PHONE]}, {}), "phone")
        self.assertEqual(self.agent.match_auth({"token": [self.TABLET]}, {}), "tablet")
        self.assertEqual(self.agent.match_auth({"token": [self.TOKEN]}, {}), "master")
        self.assertIsNone(self.agent.match_auth({"token": ["nope"]}, {}))
        self.assertIsNone(self.agent.match_auth({}, {"cookie": "rd_token=bad"}))

    async def test_tls_cookie_secure(self):
        self.agent.tls_enabled = True
        st, hdrs, _ = await self._http("GET", f"/?token={quote(self.PHONE)}")
        self.assertEqual(st, 200)
        self.assertIn("Secure", hdrs.get("set-cookie", ""))

    async def test_ws_hello_client_label_and_audit(self):
        reader, writer, hello = await self._ws_connect(self.PHONE)
        self.assertEqual(hello["t"], "hello")
        self.assertEqual(hello["client"], "phone")
        self.assertEqual(hello["input"], "win" if agent_mod.IS_WIN else "x11")
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        await asyncio.sleep(0.1)
        recs = self._audit_records()
        events = [r["event"] for r in recs]
        self.assertIn("ws_connect", events)
        conn = [r for r in recs if r["event"] == "ws_connect"][0]
        self.assertEqual(conn["actor"], "phone")
        self.assertEqual(conn["ip"], "127.0.0.1")
        # 审计文件不包含任何 token
        raw = self.audit_log.read_text(encoding="utf-8")
        for tok in (self.TOKEN, self.PHONE, self.TABLET):
            self.assertNotIn(tok, raw)
        # 权限 0600
        if os.name == "posix":
            self.assertEqual(self.audit_log.stat().st_mode & 0o777, 0o600)

    async def test_audit_file_events_and_no_content(self):
        st, _, body = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=secret.txt",
            {"Authorization": f"Bearer {self.TABLET}"}, body=b"TOP-SECRET-CONTENT")
        self.assertEqual(st, 200, body)
        st, _, body = await self._http(
            "GET", "/api/files/download?root=0&path=secret.txt",
            {"Authorization": f"Bearer {self.TABLET}"})
        self.assertEqual(st, 200)
        self.assertEqual(body, b"TOP-SECRET-CONTENT")
        # 未授权访问产生 auth_fail
        st, _, _ = await self._http("GET", "/api/info", {"Authorization": "Bearer bad"})
        self.assertEqual(st, 401)
        recs = self._audit_records()
        up = [r for r in recs if r["event"] == "file_upload"]
        dl = [r for r in recs if r["event"] == "file_download"]
        af = [r for r in recs if r["event"] == "auth_fail"]
        self.assertEqual(up[-1]["actor"], "tablet")
        self.assertEqual(up[-1]["size"], len(b"TOP-SECRET-CONTENT"))
        self.assertEqual(up[-1]["path"], "secret.txt")
        self.assertEqual(dl[-1]["actor"], "tablet")
        self.assertEqual(dl[-1]["size"], len(b"TOP-SECRET-CONTENT"))
        self.assertTrue(af)
        raw = self.audit_log.read_text(encoding="utf-8")
        self.assertNotIn("TOP-SECRET-CONTENT", raw)

    async def test_audit_disabled_writes_nothing(self):
        self.agent.audit_enabled = False
        self.audit_log.unlink(missing_ok=True)
        self.agent.audit("should_not_exist", foo=1)
        self.assertFalse(self.audit_log.exists())

    async def test_audit_clipboard_write_and_denied(self):
        class FakeCl:
            cid = 9
            peer = "127.0.0.1"
            token_label = "phone"

            def __init__(self):
                self.messages = []

            def offer_text(self, obj):
                self.messages.append(obj)

        cl = FakeCl()
        self.agent.handle_msg(cl, {"t": "setclip", "text": "hello-clip"})
        recs = self._audit_records()
        w = [r for r in recs if r["event"] == "clipboard_write"]
        self.assertTrue(w)
        self.assertEqual(w[-1]["actor"], "phone")
        self.assertEqual(w[-1]["chars"], len("hello-clip"))
        raw = self.audit_log.read_text(encoding="utf-8")
        self.assertNotIn("hello-clip", raw)

        self.agent.clipboard_write = False
        self.agent.handle_msg(cl, {"t": "setclip", "text": "blocked"})
        recs = self._audit_records()
        self.assertTrue([r for r in recs if r["event"] == "clipboard_write_denied"])
        self.assertEqual(self.agent.inp.set_calls, ["hello-clip"])

    def test_ipv6_bind(self):
        a = argparse.Namespace(**{
            "port": 0, "bind": "127.0.0.1", "lan": False, "display": ":0",
            "token": "t", "token_file": "", "name": "h", "id": "", "devices": "",
            "confirm": False, "files": False, "files_dir": None, "files_max_mb": None,
            "clipboard": True, "clipboard_read": True, "clipboard_write": True,
            "backend": "x11", "ipv6": True, "tls_cert": "", "tls_key": "",
            "device_tokens": {}, "audit": False, "audit_log": "",
        })
        orig_inp = agent_mod.X11Input
        orig_win_inp = getattr(agent_mod, "WinInput", None)
        orig_geo = agent_mod.x11_geometry
        orig_mons = agent_mod.enumerate_monitors
        agent_mod.X11Input = DummyInput
        if hasattr(agent_mod, "WinInput"):
            agent_mod.WinInput = DummyInput
        agent_mod.x11_geometry = lambda _d: (640, 480)
        agent_mod.enumerate_monitors = lambda _d: [
            {"i": 0, "name": "s", "x": 0, "y": 0, "w": 640, "h": 480, "primary": True}]
        try:
            ag = agent_mod.Agent(a)
            self.assertEqual(ag.bind, "::")
        finally:
            agent_mod.X11Input = orig_inp
            if orig_win_inp is not None:
                agent_mod.WinInput = orig_win_inp
            agent_mod.x11_geometry = orig_geo
            agent_mod.enumerate_monitors = orig_mons

    def test_new_config_keys_precedence(self):
        cfg = self.tmp_path / "cfg.json"
        cfg.write_text(json.dumps({
            "backend": "wayland", "ipv6": True,
            "tls_cert": "/cfg/cert.pem", "tls_key": "/cfg/key.pem",
            "tls_selfsigned": True,
            "device_tokens": {"cfg-dev": "tok-cfg-1"},
            "audit": True, "audit_log": "/cfg/audit.log",
        }), encoding="utf-8")
        with mock.patch.dict(os.environ, dict(CLEAN_ENV), clear=True):
            a = agent_mod.resolve_config(agent_mod.parse_args(["--config", str(cfg)]))
        self.assertEqual(a.backend, "wayland")
        self.assertTrue(a.ipv6)
        self.assertEqual(a.tls_cert, "/cfg/cert.pem")
        self.assertEqual(a.tls_key, "/cfg/key.pem")
        self.assertTrue(a.tls_selfsigned)
        self.assertEqual(a.device_tokens, {"cfg-dev": "tok-cfg-1"})
        self.assertTrue(a.audit)
        self.assertEqual(a.audit_log, "/cfg/audit.log")

        env = {**CLEAN_ENV, "RD_BACKEND": "x11", "RD_AUDIT": "0",
               "RD_DEVICE_TOKENS": "env-phone=tok-env-1,env-tab=tok-env-2",
               "RD_IPV6": "0", "RD_TLS_CERT": "/env/cert.pem",
               "RD_AUDIT_LOG": "/env/audit.log"}
        with mock.patch.dict(os.environ, env, clear=True):
            a2 = agent_mod.resolve_config(agent_mod.parse_args(["--config", str(cfg)]))
        self.assertEqual(a2.backend, "x11")
        self.assertFalse(a2.audit)
        self.assertFalse(a2.ipv6)
        self.assertEqual(a2.device_tokens, {"env-phone": "tok-env-1",
                                            "env-tab": "tok-env-2"})
        self.assertEqual(a2.tls_cert, "/env/cert.pem")
        self.assertEqual(a2.audit_log, "/env/audit.log")
        # 未覆盖的仍来自 config
        self.assertEqual(a2.tls_key, "/cfg/key.pem")

        argv = ["--config", str(cfg), "--backend", "x11", "--no-audit",
                "--device-token", "cli-dev=tok-cli-1", "--ipv6", "--no-ipv6",
                "--tls-cert", "/cli/cert.pem"]
        with mock.patch.dict(os.environ, env, clear=True):
            a3 = agent_mod.resolve_config(agent_mod.parse_args(argv))
        self.assertEqual(a3.backend, "x11")
        self.assertFalse(a3.audit)
        self.assertFalse(a3.ipv6)
        self.assertEqual(a3.device_tokens, {"cli-dev": "tok-cli-1"})
        self.assertEqual(a3.tls_cert, "/cli/cert.pem")

    def test_ssl_context(self):
        with self.assertRaises(Exception):
            agent_mod.make_ssl_context("/nonexistent/cert.pem", "/nonexistent/key.pem")
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("openssl not available")
        cert = self.tmp_path / "cert.pem"
        key = self.tmp_path / "key.pem"
        r = subprocess.run([
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=localhost",
        ], capture_output=True)
        if r.returncode != 0:
            self.skipTest("openssl self-signed generation failed")
        ctx = agent_mod.make_ssl_context(str(cert), str(key))
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

        # --tls-selfsigned helper: generate, reuse, permissions
        tls_dir = self.tmp_path / "auto-tls"
        c2, k2 = agent_mod.ensure_selfsigned_cert(tls_dir, "testhost", ["192.168.1.20"])
        self.assertTrue(Path(c2).exists() and Path(k2).exists())
        self.assertIsInstance(agent_mod.make_ssl_context(c2, k2), ssl.SSLContext)
        first = Path(c2).read_bytes()
        c3, k3 = agent_mod.ensure_selfsigned_cert(tls_dir, "testhost", ["192.168.1.20"])
        self.assertEqual((c2, k2), (c3, k3))
        self.assertEqual(Path(c3).read_bytes(), first)  # reused, not regenerated
        if os.name == "posix":
            self.assertEqual(Path(k2).stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main(verbosity=2)
