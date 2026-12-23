#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""多显示器回归测试：枚举、切换、输入坐标映射、光标坐标回传

运行: python3 tests/test_display.py
不依赖真实 X11/显示。
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402

MONITORS = [
    {"i": 0, "name": "HDMI-1", "x": 0, "y": 0, "w": 800, "h": 600, "primary": True},
    {"i": 1, "name": "DP-1", "x": 800, "y": 100, "w": 1280, "h": 720, "primary": False},
]


class DummyInput:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()
        self.calls = []

    def move_to(self, x, y):
        self.calls.append(("move", int(x), int(y)))

    def move_rel(self, dx, dy):
        self.calls.append(("move_rel", int(dx), int(dy)))

    def button(self, btn, down):
        self.calls.append(("button", int(btn), bool(down)))

    def scroll(self, dy):
        self.calls.append(("scroll", int(dy)))

    def get_clip(self):
        return ""

    def set_clip(self, text):
        return True

    def poll_cursor(self):
        return None

    def release_all(self):
        pass


class FakeClient:
    def __init__(self, cid=1):
        self.cid = cid
        self.messages = []
        self.closed = False
        self.audio = False

    def offer_text(self, obj):
        self.messages.append(obj)


class DisplayTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "test-token-display-1234567890"

    def _make_agent(self, monitors):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        token_file = Path(tmp.name) / "token"
        token_file.write_text(self.TOKEN, encoding="utf-8")
        args = argparse.Namespace(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(token_file), name="test-host", id="test-id",
            devices=str(Path(tmp.name) / "devices.json"), confirm=False, print_url=False,
            files=False, files_dir=None, files_max_mb=None,
        )
        self._orig_inp = agent_mod.X11Input
        self._orig_win_inp = getattr(agent_mod, "WinInput", None)
        self._orig_geo = agent_mod.x11_geometry
        self._orig_mons = agent_mod.enumerate_monitors
        agent_mod.X11Input = DummyInput
        if hasattr(agent_mod, "WinInput"):
            agent_mod.WinInput = DummyInput
        agent_mod.x11_geometry = lambda _d: (640, 480)
        agent_mod.enumerate_monitors = lambda _d: [dict(m) for m in monitors]
        self.addCleanup(self._restore)
        return agent_mod.Agent(args)

    def _restore(self):
        agent_mod.X11Input = self._orig_inp
        if self._orig_win_inp is not None:
            agent_mod.WinInput = self._orig_win_inp
        agent_mod.x11_geometry = self._orig_geo
        agent_mod.enumerate_monitors = self._orig_mons

    async def test_initial_monitor_primary(self):
        agent = self._make_agent(MONITORS)
        self.assertEqual(len(agent.monitors), 2)
        self.assertEqual(agent.monitor_i, 0)
        self.assertEqual((agent.w, agent.h), (800, 600))
        self.assertEqual(agent.cur_monitor()["name"], "HDMI-1")

    async def test_fallback_single_monitor(self):
        agent = self._make_agent([])
        self.assertEqual(len(agent.monitors), 1)
        self.assertEqual((agent.w, agent.h), (640, 480))
        self.assertTrue(agent.monitors[0]["primary"])

    async def test_monitor_switch_broadcast_and_mapping(self):
        agent = self._make_agent(MONITORS)
        cl = FakeClient(1)
        agent.clients = {1: cl}
        self.assertTrue(agent.set_monitor(1))
        self.assertEqual(agent.monitor_i, 1)
        self.assertEqual((agent.w, agent.h), (1280, 720))
        # 广播 screen 消息，带显示器列表与当前索引
        screen_msgs = [m for m in cl.messages if m.get("t") == "screen"]
        self.assertTrue(screen_msgs)
        self.assertEqual(screen_msgs[-1]["i"], 1)
        self.assertEqual((screen_msgs[-1]["w"], screen_msgs[-1]["h"]), (1280, 720))
        self.assertEqual(len(screen_msgs[-1]["monitors"]), 2)
        # 非法索引被忽略
        self.assertFalse(agent.set_monitor(9))
        self.assertFalse(agent.set_monitor("bad"))
        self.assertEqual(agent.monitor_i, 1)

        # 输入坐标：客户端 (10,20) → 虚拟桌面 (810,120)
        agent.handle_msg(cl, {"t": "m", "x": 10, "y": 20})
        self.assertEqual(agent.inp.calls[-1], ("move", 810, 120))
        # 点击带坐标同样映射，按钮事件独立
        agent.inp.calls.clear()
        agent.handle_msg(cl, {"t": "c", "btn": 1, "x": 5, "y": 6})
        self.assertEqual(agent.inp.calls[0], ("move", 805, 106))
        self.assertEqual(agent.inp.calls[1], ("button", 1, True))
        self.assertEqual(agent.inp.calls[2], ("button", 1, False))
        # 滚轮带坐标
        agent.inp.calls.clear()
        agent.handle_msg(cl, {"t": "s", "dy": -3, "x": 0, "y": 0})
        self.assertEqual(agent.inp.calls[0], ("move", 800, 100))
        self.assertEqual(agent.inp.calls[1], ("scroll", -3))
        # 相对移动不叠加偏移
        agent.inp.calls.clear()
        agent.handle_msg(cl, {"t": "mm", "dx": 7, "dy": -2})
        self.assertEqual(agent.inp.calls[0], ("move_rel", 7, -2))

        # 光标回传：虚拟桌面 (810,120) → 客户端坐标 (10,20)
        self.assertEqual(agent.global_to_screen(810, 120), (10, 20))

        # 切回显示器 0 后偏移归零
        agent.set_monitor(0)
        agent.inp.calls.clear()
        agent.handle_msg(cl, {"t": "m", "x": 10, "y": 20})
        self.assertEqual(agent.inp.calls[-1], ("move", 10, 20))


if __name__ == "__main__":
    unittest.main(verbosity=2)
