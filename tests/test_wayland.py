#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wayland 支持回归测试：后端检测、portal streams 解析、GStreamer 管道、dotool/wl-clipboard 输入

运行: python3 tests/test_wayland.py
不依赖真实 Wayland / PipeWire / X11。
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402


class FakeX11Input:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()
        self.calls = []

    def move_to(self, x, y):
        self.calls.append(("move", x, y))

    def move_rel(self, dx, dy):
        self.calls.append(("move_rel", dx, dy))

    def button(self, btn, down):
        self.calls.append(("button", btn, down))

    def scroll(self, dy):
        self.calls.append(("scroll", dy))

    def key_down(self, k):
        self.calls.append(("key_down", k))

    def key_up(self, k):
        self.calls.append(("key_up", k))

    def tap(self, k):
        self.calls.append(("tap", k))

    def combo(self, mods, k):
        self.calls.append(("combo", tuple(mods), k))

    def type_text(self, t):
        self.calls.append(("type", t))

    def poll_cursor(self):
        return (1, 2, None)

    def get_clip(self):
        return "fb-clip"

    def set_clip(self, t):
        self.calls.append(("set_clip", t))
        return True

    def release_all(self):
        self.calls.append(("release",))


class WaylandTests(unittest.TestCase):
    def test_detect_backend(self):
        with mock.patch.object(agent_mod, "IS_WIN", False):
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0",
                                              "XDG_SESSION_TYPE": "wayland"}, clear=True):
                self.assertEqual(agent_mod.detect_backend(""), "wayland")
                self.assertEqual(agent_mod.detect_backend("auto"), "wayland")
                self.assertEqual(agent_mod.detect_backend("x11"), "x11")
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0",
                                              "XDG_SESSION_TYPE": "x11",
                                              "DISPLAY": ":0"}, clear=True):
                self.assertEqual(agent_mod.detect_backend("auto"), "x11")
            with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
                self.assertEqual(agent_mod.detect_backend("auto"), "x11")
                self.assertEqual(agent_mod.detect_backend("wayland"), "wayland")
        with mock.patch.object(agent_mod, "IS_WIN", True):
            self.assertEqual(agent_mod.detect_backend("wayland"), "win")

    def test_parse_portal_streams(self):
        self.assertEqual(
            agent_mod.parse_portal_streams([(42, {"size": (2560, 1440)})]),
            (42, 2560, 1440))
        # 无 size 属性
        self.assertEqual(agent_mod.parse_portal_streams([[7, {}]]), (7, 0, 0))
        self.assertEqual(agent_mod.parse_portal_streams([]), (0, 0, 0))
        self.assertEqual(agent_mod.parse_portal_streams(None), (0, 0, 0))

    def test_build_pipewire_pipeline(self):
        with mock.patch.object(agent_mod.shutil, "which",
                               side_effect=lambda c: "/usr/bin/gst-launch-1.0"
                               if c == "gst-launch-1.0" else None):
            argv = agent_mod.build_pipewire_pipeline(42, 7, 45, 1920, 1080)
        self.assertEqual(argv[0], "/usr/bin/gst-launch-1.0")
        src = argv[argv.index("pipewiresrc path=42 fd=7")]
        self.assertTrue(src.startswith("pipewiresrc path=42"))
        caps = [a for a in argv if a.startswith("video/x-raw")][0]
        self.assertIn("format=BGRx", caps)
        self.assertIn("width=1920", caps)
        self.assertIn("height=1080", caps)
        self.assertIn("framerate=45/1", caps)
        self.assertEqual(argv[-2:], ["fdsink", "fd=1"])
        with mock.patch.object(agent_mod.shutil, "which",
                               side_effect=lambda c: "/usr/bin/gst-launch-1.0"
                               if c == "gst-launch-1.0" else None):
            argv2 = agent_mod.build_pipewire_pipeline(5, None, 30, 0, 0)
        src2 = [a for a in argv2 if a.startswith("pipewiresrc")][0]
        self.assertEqual(src2, "pipewiresrc path=5")
        caps2 = [a for a in argv2 if a.startswith("video/x-raw")][0]
        self.assertNotIn("width=", caps2)
        self.assertIn("framerate=30/1", caps2)

    def test_wayland_key_name(self):
        self.assertEqual(agent_mod.wayland_key_name("Control_L"), "ctrl")
        self.assertEqual(agent_mod.wayland_key_name("Return"), "enter")
        self.assertEqual(agent_mod.wayland_key_name("BackSpace"), "backspace")
        self.assertEqual(agent_mod.wayland_key_name("F5"), "f5")
        self.assertEqual(agent_mod.wayland_key_name("a"), "a")
        self.assertEqual(agent_mod.wayland_key_name(""), "")

    def _dotool_input(self):
        def which(c):
            return "/usr/bin/dotool" if c == "dotool" else None
        with mock.patch.object(agent_mod.shutil, "which", side_effect=which):
            inp = agent_mod.WaylandInput(":0")
        recorded = []

        def fake_run(argv, data=None):
            recorded.append((list(argv), (data or b"").decode()))
            return True

        inp._run = fake_run
        return inp, recorded

    def test_wayland_input_dotool_commands(self):
        inp, rec = self._dotool_input()
        inp.move_to(10, 20)
        inp.move_rel(5, -5)
        self.assertEqual((inp.x, inp.y), (15, 15))
        inp.button(1, True)
        inp.button(3, False)
        inp.scroll(-4)
        inp.scroll(100)   # 被 clamp 到 15
        inp.tap("Return")
        inp.key_down("Shift_L")
        inp.key_up("Shift_L")
        inp.combo(["ctrl"], "a")
        inp.type_text("ab\ncd")
        cmds = [d for _a, d in rec]
        self.assertEqual(rec[0][0], ["/usr/bin/dotool"])
        self.assertEqual(cmds, [
            "mouseto 10 20\n",
            "mousemove 5 -5\n",
            "buttondown left\n",
            "buttonup right\n",
            "wheel -4\n",
            "wheel 15\n",
            "key enter\n",
            "keydown shift\n",
            "keyup shift\n",
            "key ctrl+a\n",
            "type ab\n",
            "key enter\n",
            "type cd\n",
        ])

    def test_wayland_input_wtype_text(self):
        def which(c):
            return {"dotool": "/usr/bin/dotool", "wtype": "/usr/bin/wtype"}.get(c)
        with mock.patch.object(agent_mod.shutil, "which", side_effect=which):
            inp = agent_mod.WaylandInput(":0")
        recorded = []

        def fake_run(argv, data=None):
            recorded.append(list(argv))
            return True

        inp._run = fake_run
        inp.type_text("你好\nworld")
        self.assertEqual(recorded, [
            ["/usr/bin/wtype", "--", "你好"],
            ["/usr/bin/wtype", "-k", "Return"],
            ["/usr/bin/wtype", "--", "world"],
        ])

    def test_wayland_input_fallback_x11(self):
        with mock.patch.object(agent_mod, "X11Input", FakeX11Input):
            with mock.patch.object(agent_mod.shutil, "which", return_value=None):
                inp = agent_mod.WaylandInput(":0")
        self.assertIsInstance(inp.fallback, FakeX11Input)
        inp.move_to(3, 4)
        inp.button(1, True)
        inp.tap("Return")
        self.assertEqual(inp.fallback.calls,
                         [("move", 3, 4), ("button", 1, True), ("tap", "Return")])
        self.assertEqual(inp.get_clip(), "fb-clip")
        self.assertEqual(inp.poll_cursor(), (1, 2, None))

    def test_restore_token_helpers(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "token"
            self.assertEqual(agent_mod.load_wayland_restore_token(p), "")
            self.assertFalse(agent_mod.save_wayland_restore_token("", p))
            self.assertTrue(agent_mod.save_wayland_restore_token("tok-abc-123", p))
            self.assertEqual(agent_mod.load_wayland_restore_token(p), "tok-abc-123")
            if os.name == "posix":
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            with mock.patch.dict(os.environ, {"RD_WAYLAND_RESTORE_TOKEN": str(p)}):
                self.assertEqual(agent_mod.wayland_restore_token_path(), p)
                self.assertEqual(agent_mod.load_wayland_restore_token(), "tok-abc-123")

    def test_wayland_clipboard_wl(self):
        def which(c):
            return {"dotool": "/usr/bin/dotool", "wl-copy": "/usr/bin/wl-copy",
                    "wl-paste": "/usr/bin/wl-paste"}.get(c)
        with mock.patch.object(agent_mod.shutil, "which", side_effect=which):
            inp = agent_mod.WaylandInput(":0")
        calls = []

        class R:
            def __init__(self, rc=0, out=b""):
                self.returncode = rc
                self.stdout = out

        def fake_run(argv, **kw):
            calls.append((list(argv), kw.get("input")))
            if argv[0].endswith("wl-paste"):
                return R(0, "来自wayland的剪贴板".encode())
            return R(0)

        with mock.patch.object(agent_mod.subprocess, "run", side_effect=fake_run):
            self.assertEqual(inp.get_clip(), "来自wayland的剪贴板")
            self.assertTrue(inp.set_clip("写入剪贴板"))
        self.assertEqual(calls[0][0], ["/usr/bin/wl-paste", "--no-newline"])
        self.assertEqual(calls[1], (["/usr/bin/wl-copy"], "写入剪贴板".encode()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
