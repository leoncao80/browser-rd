#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""安全加固回归测试（对应 docs/OPEN_SOURCE_HARDENING.md §3.1–3.3）

运行: python3 tests/test_security.py
不依赖真实 X11/显示：用 DummyInput 替换输入/光标后端，直接起 HTTP/WS 服务测试。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import secrets
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402


class DummyInput:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()

    def get_clip(self):
        return ""

    def set_clip(self, text):
        return True

    def poll_cursor(self):
        return None


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "test-token-1234567890"

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        token_file = tmp / "token"
        token_file.write_text(self.TOKEN, encoding="utf-8")
        args = argparse.Namespace(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(token_file), name="test-host", id="test-id",
            devices=str(tmp / "devices.json"), confirm=False, print_url=False,
        )
        self._orig_inp = agent_mod.X11Input
        self._orig_win_inp = getattr(agent_mod, "WinInput", None)
        self._orig_geo = agent_mod.x11_geometry
        agent_mod.X11Input = DummyInput
        if hasattr(agent_mod, "WinInput"):
            agent_mod.WinInput = DummyInput
        agent_mod.x11_geometry = lambda _d: (640, 480)
        self.agent = agent_mod.Agent(args)
        self.server = await asyncio.start_server(self.agent.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.serve_task = asyncio.create_task(self.server.serve_forever())
        self.cookie = None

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
        self.tmp.cleanup()

    async def _request(self, path: str, headers: dict | None = None):
        headers = headers or {}
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", "Connection: close"]
        for k, v in headers.items():
            lines.append(f"{k}: {v}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await writer.drain()
        data = await reader.read()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        head, _, body = data.partition(b"\r\n\r\n")
        head_txt = head.decode("latin1", "ignore")
        status_line = head_txt.split("\r\n")[0] if head_txt else ""
        status = int(status_line.split()[1]) if len(status_line.split()) >= 2 else 0
        hdrs = {}
        for ln in head_txt.split("\r\n")[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return status, hdrs, body

    async def _ws_handshake(self, origin=None, cookie=None, bearer=None, path="/ws"):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: 127.0.0.1:{self.port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if origin is not None:
            lines.append(f"Origin: {origin}")
        if cookie:
            lines.append(f"Cookie: rd_token={cookie}")
        if bearer:
            lines.append(f"Authorization: Bearer {bearer}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        status_line = head.split(b"\r\n", 1)[0].decode("latin1")
        status = int(status_line.split()[1])
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return status

    # ---- §3.2 /api/ping ----
    async def test_api_ping_minimal(self):
        status, _h, body = await self._request("/api/ping")
        self.assertEqual(status, 200)
        data = json.loads(body.decode())
        self.assertEqual(set(data.keys()), {"ok", "ver"})
        self.assertTrue(data["ok"])
        self.assertEqual(data["ver"], agent_mod.VERSION)
        for leaked in ("name", "id", "lan", "port", "w", "h"):
            self.assertNotIn(leaked, data)

    # ---- §3.3 cookie 脱敏 ----
    async def test_cookie_derived_not_raw_token(self):
        status, hdrs, _b = await self._request(f"/?token={self.TOKEN}")
        self.assertEqual(status, 200)
        sc = hdrs.get("set-cookie", "")
        self.assertIn("rd_token=", sc)
        val = sc.split("rd_token=", 1)[1].split(";", 1)[0]
        self.assertNotEqual(val, self.TOKEN)
        self.assertNotIn(self.TOKEN, sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        self.assertNotIn("Secure", sc)
        # HTTPS 反代（X-Forwarded-Proto: https）时加 Secure
        status2, hdrs2, _ = await self._request(
            f"/?token={self.TOKEN}", {"X-Forwarded-Proto": "https"})
        self.assertEqual(status2, 200)
        self.assertIn("Secure", hdrs2.get("set-cookie", ""))
        # 旧式原始 token cookie 不再被接受
        st_raw, _h, _b = await self._request("/", {"Cookie": f"rd_token={self.TOKEN}"})
        self.assertEqual(st_raw, 401)
        # 派生 cookie 可用
        st_ok, _h, body = await self._request("/", {"Cookie": f"rd_token={val}"})
        self.assertEqual(st_ok, 200)
        self.assertIn(b"<canvas", body)

    # ---- §3.1 Origin + WS 鉴权 ----
    async def test_ws_origin_and_auth(self):
        _st, hdrs, _b = await self._request(f"/?token={self.TOKEN}")
        sc = hdrs.get("set-cookie", "")
        cookie = sc.split("rd_token=", 1)[1].split(";", 1)[0]
        origin_ok = f"http://127.0.0.1:{self.port}"

        # 外来 Origin（即使带合法 cookie）→ 403
        self.assertEqual(
            await self._ws_handshake(origin="https://evil.example", cookie=cookie), 403)
        # 缺失 Origin → 403
        self.assertEqual(await self._ws_handshake(origin=None, cookie=cookie), 403)
        # 同源 + cookie → 101
        self.assertEqual(await self._ws_handshake(origin=origin_ok, cookie=cookie), 101)
        # 同源 + Bearer → 101
        self.assertEqual(
            await self._ws_handshake(origin=origin_ok, bearer=self.TOKEN), 101)
        # WS 不接受 ?token= 查询参数（无 cookie）→ 401
        self.assertEqual(
            await self._ws_handshake(origin=origin_ok,
                                     path=f"/ws?token={self.TOKEN}"), 401)
        # 原始 token cookie → 401
        self.assertEqual(
            await self._ws_handshake(origin=origin_ok, cookie=self.TOKEN), 401)
        # RD_ALLOWED_ORIGINS 显式允许的外来域名可通过 Origin 校验
        self.agent.allowed_origins.add("https://allowed.example")
        self.assertEqual(
            await self._ws_handshake(origin="https://allowed.example", cookie=cookie), 101)

    # ---- 静态文件路径遍历 ----
    async def test_static_traversal_rejected(self):
        _st, hdrs, _b = await self._request(f"/?token={self.TOKEN}")
        cookie = hdrs.get("set-cookie", "").split("rd_token=", 1)[1].split(";", 1)[0]
        h = {"Cookie": f"rd_token={cookie}"}
        for p in ("/../agent.py", "/..%2fagent.py", "/%2e%2e/agent.py",
                  "/static/../../agent.py", "/foo.js", "/..\\\\agent.py"):
            st, _hd, _body = await self._request(p, h)
            self.assertIn(st, (401, 404), f"{p} -> {st}")
            self.assertNotEqual(st, 200)

    # ---- WS 消息/分片大小上限 ----
    async def test_ws_message_size_limit(self):
        # 单帧声明长度超过 MAX_WS_MSG：直接拒绝
        reader = asyncio.StreamReader()
        reader.feed_data(b"\x81\xff" + struct.pack(">Q", agent_mod.MAX_WS_MSG + 1))
        with self.assertRaises(Exception):
            await agent_mod.ws_read(reader)
        # 分片累计超过 MAX_WS_MSG：也必须拒绝
        reader = asyncio.StreamReader()
        chunk = b"A" * 600_000
        def frame(fin, opcode, payload):
            n = len(payload)
            hdr = bytes([(0x80 if fin else 0) | opcode, 127]) + struct.pack(">Q", n)
            return hdr + payload
        reader.feed_data(frame(False, 0x1, chunk))
        reader.feed_data(frame(True, 0x0, chunk))
        with self.assertRaises(Exception):
            await agent_mod.ws_read(reader)

    # ---- 失败限速 ----
    async def test_auth_rate_limit(self):
        last = 401
        for _ in range(40):
            last, _h, _b = await self._request("/?token=wrong-token")
            if last == 429:
                break
        self.assertEqual(last, 429)

    # ---- 版本号统一 ----
    async def test_version_unified(self):
        self.assertEqual(agent_mod.VERSION, "0.3.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
