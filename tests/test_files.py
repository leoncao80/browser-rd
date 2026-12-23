#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""文件传输回归测试（白名单目录、越权防护、上传/下载、大小限制）

运行: python3 tests/test_files.py
不依赖真实 X11/显示。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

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


class FileTransferTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "test-token-files-1234567890"
    MAX_BYTES = 8192

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.root = self.tmp_path / "shared"
        self.root.mkdir()
        self.outside = self.tmp_path / "outside.txt"
        self.outside.write_text("SECRET", encoding="utf-8")
        token_file = self.tmp_path / "token"
        token_file.write_text(self.TOKEN, encoding="utf-8")
        args = argparse.Namespace(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(token_file), name="test-host", id="test-id",
            devices=str(self.tmp_path / "devices.json"), confirm=False, print_url=False,
            files=True, files_dir=[str(self.root)],
            files_max_mb=self.MAX_BYTES / (1024 * 1024),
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

    async def _http(self, method: str, path: str, headers: dict | None = None,
                    body: bytes = b""):
        headers = headers or {}
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
                 "Connection: close", f"Authorization: Bearer {self.TOKEN}"]
        for k, v in headers.items():
            lines.append(f"{k}: {v}")
        if body or method == "POST":
            lines.append(f"Content-Length: {len(body)}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        try:
            await writer.drain()
        except Exception:
            pass
        try:
            data = await reader.read()
        except Exception:
            data = b""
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

    async def test_auth_required(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write((f"GET /api/files HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                      "Connection: close\r\n\r\n").encode())
        await writer.drain()
        data = await reader.read()
        writer.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 401"))
        self.assertEqual(self.agent.files_dirs, [Path(self.root).resolve()])

    async def test_disabled_by_default(self):
        self.agent.files_enabled = False
        try:
            st, _, body = await self._http("GET", "/api/files")
            self.assertEqual(st, 403)
            self.assertFalse(json.loads(body)["ok"])
            st, _, _ = await self._http("POST", "/api/files/upload?root=0&dir=&name=a.txt",
                                        body=b"abc")
            self.assertEqual(st, 403)
        finally:
            self.agent.files_enabled = True

    async def test_list_and_download(self):
        (self.root / "sub").mkdir()
        (self.root / "hello.txt").write_text("hello world", encoding="utf-8")
        st, _, body = await self._http("GET", "/api/files")
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertTrue(d["ok"])
        names = {e["name"]: e for e in d["entries"]}
        self.assertTrue(names["hello.txt"]["dir"] is False)
        self.assertTrue(names["sub"]["dir"] is True)
        self.assertEqual(d["entries"][0]["name"], "sub")  # 目录排前

        st, _, body = await self._http("GET", "/api/files?root=0&path=" + quote("sub"))
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["path"], "sub")

        st, hdrs, body = await self._http(
            "GET", "/api/files/download?root=0&path=" + quote("hello.txt"))
        self.assertEqual(st, 200)
        self.assertEqual(body, b"hello world")
        self.assertEqual(hdrs.get("content-length"), "11")
        self.assertIn("attachment", hdrs.get("content-disposition", ""))

        st, hdrs, body = await self._http(
            "GET", "/api/files/download?root=0&path=" + quote("hello.txt"),
            headers={"Range": "bytes=1-4"})
        self.assertEqual(st, 206)
        self.assertEqual(body, b"ello")
        self.assertEqual(hdrs.get("content-range"), "bytes 1-4/11")

    async def test_traversal_and_symlink_escape_blocked(self):
        # 目录穿越
        for p in ("../outside.txt", "/etc/passwd", "..%2Foutside.txt", "a/../../outside.txt"):
            st, _, _ = await self._http("GET", "/api/files/download?root=0&path=" + p)
            self.assertEqual(st, 400, p)
            st, _, _ = await self._http("GET", "/api/files?root=0&path=" + p)
            self.assertEqual(st, 400, p)
        # 符号链接逃逸：列表不展示，下载被拒
        link = self.root / "escape.txt"
        try:
            link.symlink_to(self.outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        st, _, body = await self._http("GET", "/api/files")
        self.assertEqual(st, 200)
        self.assertNotIn("escape.txt", [e["name"] for e in json.loads(body)["entries"]])
        st, _, _ = await self._http(
            "GET", "/api/files/download?root=0&path=" + quote("escape.txt"))
        self.assertEqual(st, 400)
        # 越界 root
        st, _, _ = await self._http("GET", "/api/files?root=9&path=")
        self.assertEqual(st, 404)

    async def test_upload_download_roundtrip_and_sanitize(self):
        data = b"payload \x00\x01\x02 binary"
        st, _, body = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=" + quote("报告 2026.bin"), body=data)
        self.assertEqual(st, 200, body)
        self.assertTrue((self.root / "报告 2026.bin").exists())

        st, _, body = await self._http(
            "GET", "/api/files/download?root=0&path=" + quote("报告 2026.bin"))
        self.assertEqual(st, 200)
        self.assertEqual(body, data)

        # 目录穿越文件名被清洗为纯文件名，不逃出白名单目录
        st, _, body = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=" + quote("../../evil.txt"),
            body=b"evil")
        self.assertEqual(st, 200, body)
        self.assertEqual(json.loads(body)["name"], "evil.txt")
        self.assertTrue((self.root / "evil.txt").exists())
        self.assertFalse((self.tmp_path / "evil.txt").exists())

        # 上传到子目录
        (self.root / "sub").mkdir()
        st, _, body = await self._http(
            "POST", "/api/files/upload?root=0&dir=" + quote("sub") + "&name=a.txt",
            body=b"aaa")
        self.assertEqual(st, 200, body)
        self.assertTrue((self.root / "sub" / "a.txt").exists())

        # 目录不存在 → 404
        st, _, _ = await self._http(
            "POST", "/api/files/upload?root=0&dir=" + quote("nope") + "&name=a.txt",
            body=b"x")
        self.assertEqual(st, 404)

    async def test_upload_limit_and_overwrite(self):
        big = b"x" * (self.MAX_BYTES + 100)
        st, _, body = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=big.bin", body=big)
        self.assertEqual(st, 413)
        self.assertFalse((self.root / "big.bin").exists())

        st, _, _ = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=ok.txt", body=b"one")
        self.assertEqual(st, 200)
        st, _, _ = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=ok.txt", body=b"two")
        self.assertEqual(st, 409)
        self.assertEqual((self.root / "ok.txt").read_bytes(), b"one")
        st, _, _ = await self._http(
            "POST", "/api/files/upload?root=0&dir=&name=ok.txt&overwrite=1", body=b"two")
        self.assertEqual(st, 200)
        self.assertEqual((self.root / "ok.txt").read_bytes(), b"two")

        # 非 POST 拒绝
        st, _, _ = await self._http("GET", "/api/files/upload?root=0&dir=&name=ok.txt")
        self.assertEqual(st, 405)

        # 临时文件不残留
        left = [p.name for p in self.root.iterdir() if p.name.startswith(".rd-part-")]
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
