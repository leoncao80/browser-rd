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
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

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
        self.peer = "127.0.0.1"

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

    async def test_refresh_monitors_resolution_change(self):
        agent = self._make_agent(MONITORS)
        cl = FakeClient(1)
        agent.clients = {1: cl}
        agent.pop_resync()   # 清空初始状态
        new_mon = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                    "w": 1280, "h": 720, "primary": True}]
        with mock.patch.object(agent_mod, "enumerate_monitors",
                               lambda _d: [dict(m) for m in new_mon]):
            self.assertTrue(agent.refresh_monitors())
        self.assertEqual((agent.w, agent.h), (1280, 720))
        self.assertEqual(len(agent.monitors), 1)
        screen = [m for m in cl.messages if m.get("t") == "screen"]
        self.assertTrue(screen)
        self.assertEqual((screen[-1]["w"], screen[-1]["h"]), (1280, 720))
        self.assertEqual(screen[-1]["i"], 0)
        self.assertEqual(len(screen[-1]["monitors"]), 1)
        self.assertEqual(agent.pop_resync(), {1})
        # 无变化时不重复广播
        n_before = len(cl.messages)
        with mock.patch.object(agent_mod, "enumerate_monitors",
                               lambda _d: [dict(m) for m in new_mon]):
            self.assertFalse(agent.refresh_monitors())
        self.assertEqual(len(cl.messages), n_before)

    async def test_refresh_monitors_keeps_selected_by_name(self):
        agent = self._make_agent(MONITORS)
        cl = FakeClient(1)
        agent.clients = {1: cl}
        self.assertTrue(agent.set_monitor(1))   # DP-1 1280x720
        # DP-1 换到索引 0 并改分辨率，HDMI-1 为主屏：应仍选 DP-1
        new_mon = [
            {"i": 0, "name": "DP-1", "x": 0, "y": 0,
             "w": 1600, "h": 900, "primary": False},
            {"i": 1, "name": "HDMI-1", "x": 1600, "y": 0,
             "w": 1920, "h": 1080, "primary": True},
        ]
        with mock.patch.object(agent_mod, "enumerate_monitors",
                               lambda _d: [dict(m) for m in new_mon]):
            self.assertTrue(agent.refresh_monitors())
        self.assertEqual(agent.monitor_i, 0)
        self.assertEqual(agent.cur_monitor()["name"], "DP-1")
        self.assertEqual((agent.w, agent.h), (1600, 900))
        # 当前显示器拔掉：回退到主屏
        only_hdmi = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                      "w": 1920, "h": 1080, "primary": True}]
        with mock.patch.object(agent_mod, "enumerate_monitors",
                               lambda _d: [dict(m) for m in only_hdmi]):
            self.assertTrue(agent.refresh_monitors())
        self.assertEqual(agent.monitor_i, 0)
        self.assertEqual(agent.cur_monitor()["name"], "HDMI-1")
        self.assertEqual((agent.w, agent.h), (1920, 1080))

    async def test_cycle_geometry_helper_and_wayland_refresh(self):
        agent = self._make_agent(MONITORS)
        agent.backend = "wayland"
        with mock.patch.object(agent_mod, "wayland_screen_size_opt",
                               return_value=(1366, 768)):
            mons = agent.enumerate_monitors_now()
        self.assertEqual(mons, [{"i": 0, "name": "wayland", "x": 0, "y": 0,
                                 "w": 1366, "h": 768, "primary": True}])
        with mock.patch.object(agent_mod, "wayland_screen_size_opt", return_value=None):
            self.assertIsNone(agent.enumerate_monitors_now())
        with mock.patch.object(agent_mod, "wayland_screen_size_opt", return_value=None):
            self.assertEqual(agent_mod.wayland_screen_size(), (1920, 1080))


class FakeCapture(agent_mod.CaptureBase):
    def __init__(self, monitor, registry, fail=False):
        self.monitor = dict(monitor)
        self.w, self.h = int(monitor["w"]), int(monitor["h"])
        self.registry = registry
        self.fail = fail
        self.closed = False
        registry.append(self)

    def grab(self):
        if self.fail:
            raise EOFError("fake grab failed")
        return np.zeros((self.h, self.w), dtype=np.uint32)

    def close(self):
        self.closed = True


class MonitorRefreshWorkerTests(unittest.TestCase):
    TOKEN = "test-token-display-1234567890"

    def _make_agent(self, monitors, holder):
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
        patches = [
            mock.patch.object(agent_mod, "X11Input", DummyInput),
            mock.patch.object(agent_mod, "x11_geometry", lambda _d: (640, 480)),
            mock.patch.object(agent_mod, "enumerate_monitors",
                              lambda _d: [dict(m) for m in holder]),
        ]
        if hasattr(agent_mod, "WinInput"):
            patches.append(mock.patch.object(agent_mod, "WinInput", DummyInput))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return agent_mod.Agent(args)

    def _wait(self, cond, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_worker_rebuilds_capture_after_resolution_change(self):
        holder = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                   "w": 320, "h": 240, "primary": True}]
        agent = self._make_agent(holder, holder)
        cl = FakeClient(1)
        agent.clients = {1: cl}
        made = []
        with mock.patch.object(agent_mod, "make_capture",
                               side_effect=lambda d, m=None, b=None: FakeCapture(m, made)):
            agent.stream.start()
            self.addCleanup(lambda: (agent.stream.stop_ev.set(), agent.stream.wake.set(),
                                     agent.stream.join(timeout=3.0)))
            self.assertTrue(self._wait(lambda: len(made) >= 1))
            self.assertEqual((made[0].w, made[0].h), (320, 240))
            # 模拟 NEC7 改分辨率：枚举结果变为 640x360
            holder[:] = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                          "w": 640, "h": 360, "primary": True}]
            self.assertTrue(self._wait(lambda: len(made) >= 2))
            self.assertTrue(self._wait(lambda: (agent.w, agent.h) == (640, 360)))
            self.assertEqual((made[1].w, made[1].h), (640, 360))
            self.assertTrue(made[0].closed)
            screens = [m for m in cl.messages if m.get("t") == "screen"]
            self.assertTrue(screens)
            self.assertEqual((screens[-1]["w"], screens[-1]["h"]), (640, 360))

    def test_worker_eoferror_triggers_immediate_monitor_refresh(self):
        holder = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                   "w": 1920, "h": 1080, "primary": True}]
        agent = self._make_agent(holder, holder)
        cl = FakeClient(1)
        agent.clients = {1: cl}
        made = []
        # 首次抓屏一直失败（旧尺寸变小后的典型症状）；同时分辨率已变成 1280x800
        holder[:] = [{"i": 0, "name": "HDMI-1", "x": 0, "y": 0,
                      "w": 1280, "h": 800, "primary": True}]
        with mock.patch.object(agent_mod, "MONITOR_CHECK_INTERVAL", 60.0), \
                mock.patch.object(agent_mod, "make_capture",
                                  side_effect=lambda d, m=None, b=None:
                                  FakeCapture(m, made, fail=(m["w"] == 1920))):
            agent.stream.start()
            self.addCleanup(lambda: (agent.stream.stop_ev.set(), agent.stream.wake.set(),
                                     agent.stream.join(timeout=3.0)))
            # 即使轮询间隔 60s，EOFError 后也会立即重查并刷新到 1280x800
            self.assertTrue(self._wait(lambda: (agent.w, agent.h) == (1280, 800)))
            self.assertTrue(self._wait(lambda: any((c.w, c.h) == (1280, 800) for c in made)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
