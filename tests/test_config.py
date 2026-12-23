#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""配置优先级（CLI > 环境变量 > config.json）与剪贴板隐私开关测试

运行: python3 tests/test_config.py
不依赖真实 X11/显示。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402

ENV_KEYS = [k for k in os.environ if k.startswith("RD_") or k in ("DISPLAY",)]
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}


class DummyInput:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()
        self.clip = "host-clipboard"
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


class FakeClient:
    def __init__(self, cid=1):
        self.cid = cid
        self.messages = []
        self.closed = False
        self.audio = False

    def offer_text(self, obj):
        self.messages.append(obj)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "config.json"
        self.cfg.write_text(json.dumps({
            "port": 9100,
            "bind": "0.0.0.0",
            "lan": True,
            "display": ":1",
            "name": "cfg-host",
            "id": "cfg-id",
            "token_file": str(Path(self.tmp.name) / "token"),
            "devices": str(Path(self.tmp.name) / "devices.json"),
            "confirm": False,
            "files": True,
            "files_dirs": [str(Path(self.tmp.name) / "f1"), str(Path(self.tmp.name) / "f2")],
            "files_max_mb": 12.5,
            "clipboard": False,
            "clipboard_read": False,
            "clipboard_write": False,
        }), encoding="utf-8")

    def _resolve(self, argv, env=None):
        e = dict(CLEAN_ENV)
        if env:
            e.update(env)
        with mock.patch.dict(os.environ, e, clear=True):
            args = agent_mod.parse_args(argv)
            return agent_mod.resolve_config(args)

    def test_defaults_without_config(self):
        a = self._resolve(["--config", str(Path(self.tmp.name) / "missing.json")])
        self.assertEqual(a.port, agent_mod.DEFAULT_PORT)
        self.assertEqual(a.bind, agent_mod.DEFAULT_BIND_BASE)
        self.assertFalse(a.lan)
        self.assertEqual(a.display, "")
        self.assertTrue(a.confirm)
        self.assertFalse(a.files)
        self.assertIsNone(a.files_dir)
        self.assertIsNone(a.files_max_mb)
        self.assertTrue(a.clipboard)
        self.assertTrue(a.clipboard_read)
        self.assertTrue(a.clipboard_write)
        self.assertFalse(a._config_loaded)

    def test_config_file_values(self):
        a = self._resolve(["--config", str(self.cfg)])
        self.assertEqual(a.port, 9100)
        self.assertEqual(a.bind, "0.0.0.0")
        self.assertTrue(a.lan)
        self.assertEqual(a.display, ":1")
        self.assertEqual(a.name, "cfg-host")
        self.assertEqual(a.id, "cfg-id")
        self.assertEqual(a.token_file, str(Path(self.tmp.name) / "token"))
        self.assertFalse(a.confirm)
        self.assertTrue(a.files)
        self.assertEqual(a.files_dir, [str(Path(self.tmp.name) / "f1"),
                                       str(Path(self.tmp.name) / "f2")])
        self.assertAlmostEqual(a.files_max_mb, 12.5)
        self.assertFalse(a.clipboard)
        self.assertFalse(a.clipboard_read)
        self.assertFalse(a.clipboard_write)
        self.assertTrue(a._config_loaded)

    def test_env_overrides_config(self):
        env = {
            "RD_PORT": "9200",
            "RD_BIND": "127.0.0.1",
            "RD_LAN": "0",
            "RD_NAME": "env-host",
            "RD_CONFIRM": "1",
            "RD_FILES": "0",
            "RD_FILES_DIRS": os.pathsep.join(["/tmp/a", "/tmp/b"]),
            "RD_FILES_MAX_MB": "7.5",
            "RD_CLIPBOARD": "1",
            "RD_CLIPBOARD_READ": "0",
            "RD_CLIPBOARD_WRITE": "1",
        }
        a = self._resolve(["--config", str(self.cfg)], env=env)
        self.assertEqual(a.port, 9200)
        self.assertEqual(a.bind, "127.0.0.1")
        self.assertFalse(a.lan)
        self.assertEqual(a.name, "env-host")
        self.assertTrue(a.confirm)
        self.assertFalse(a.files)
        self.assertEqual(a.files_dir, ["/tmp/a", "/tmp/b"])
        self.assertAlmostEqual(a.files_max_mb, 7.5)
        self.assertTrue(a.clipboard)
        self.assertFalse(a.clipboard_read)
        self.assertTrue(a.clipboard_write)
        # 环境变量未覆盖的项仍来自 config
        self.assertEqual(a.id, "cfg-id")

    def test_cli_overrides_env_and_config(self):
        env = {"RD_PORT": "9200", "RD_CLIPBOARD": "0", "RD_FILES": "1",
               "RD_NAME": "env-host", "RD_LAN": "1"}
        argv = ["--config", str(self.cfg), "--port", "9300", "--clipboard",
                "--no-files", "--no-lan", "--name", "cli-host",
                "--files-dir", "/cli/dir", "--clipboard-write",
                "--no-clipboard-read"]
        a = self._resolve(argv, env=env)
        self.assertEqual(a.port, 9300)
        self.assertEqual(a.name, "cli-host")
        self.assertTrue(a.clipboard)
        self.assertFalse(a.clipboard_read)
        self.assertTrue(a.clipboard_write)
        self.assertFalse(a.files)
        self.assertFalse(a.lan)
        self.assertEqual(a.files_dir, ["/cli/dir"])

    def test_invalid_config_ignored(self):
        bad = Path(self.tmp.name) / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        a = self._resolve(["--config", str(bad)])
        self.assertEqual(a.port, agent_mod.DEFAULT_PORT)
        self.assertTrue(a.confirm)
        self.assertFalse(a._config_loaded)

        arr = Path(self.tmp.name) / "arr.json"
        arr.write_text("[1,2,3]", encoding="utf-8")
        a = self._resolve(["--config", str(arr)])
        self.assertEqual(a.port, agent_mod.DEFAULT_PORT)

    def test_config_path_via_env(self):
        with mock.patch.dict(os.environ, {**CLEAN_ENV, "RD_CONFIG": str(self.cfg)}, clear=True):
            args = agent_mod.parse_args([])
            a = agent_mod.resolve_config(args)
        self.assertEqual(a.port, 9100)
        self.assertEqual(a.name, "cfg-host")

    def test_config_string_list_and_numeric_coercion(self):
        c = Path(self.tmp.name) / "c2.json"
        c.write_text(json.dumps({
            "files": "yes", "files_max_mb": "3.5",
            "files_dirs": os.pathsep.join(["~/x", "~/y"]),
            "clipboard_read": "false", "confirm": 0,
        }), encoding="utf-8")
        a = self._resolve(["--config", str(c)])
        self.assertTrue(a.files)
        self.assertAlmostEqual(a.files_max_mb, 3.5)
        self.assertEqual(a.files_dir, ["~/x", "~/y"])
        self.assertFalse(a.clipboard_read)
        self.assertTrue(a.clipboard_write)
        self.assertFalse(a.confirm)


class ClipboardPrivacyTests(unittest.TestCase):
    TOKEN = "test-token-clip-1234567890"

    def _make_agent(self, **clip_flags):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        token_file = Path(tmp.name) / "token"
        token_file.write_text(self.TOKEN, encoding="utf-8")
        ns = dict(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(token_file), name="test-host", id="test-id",
            devices=str(Path(tmp.name) / "devices.json"), confirm=False, print_url=False,
            files=False, files_dir=None, files_max_mb=None,
            clipboard=True, clipboard_read=True, clipboard_write=True,
        )
        ns.update(clip_flags)
        args = argparse.Namespace(**ns)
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

        def restore():
            agent_mod.X11Input = orig_inp
            if orig_win_inp is not None:
                agent_mod.WinInput = orig_win_inp
            agent_mod.x11_geometry = orig_geo
            agent_mod.enumerate_monitors = orig_mons
        self.addCleanup(restore)
        return agent_mod.Agent(args)

    def test_all_disabled(self):
        a = self._make_agent(clipboard=False)
        self.assertFalse(a.clipboard)
        self.assertFalse(a.clipboard_read)
        self.assertFalse(a.clipboard_write)
        cl = FakeClient(1)
        a.handle_msg(cl, {"t": "setclip", "text": "hello"})
        self.assertEqual(a.inp.set_calls, [])
        self.assertIn("err", cl.messages[-1])
        cl.messages.clear()
        a.handle_msg(cl, {"t": "getclip"})
        self.assertEqual(cl.messages[-1]["text"], "")
        self.assertIn("err", cl.messages[-1])

    def test_write_disabled_read_enabled(self):
        a = self._make_agent(clipboard_write=False)
        self.assertTrue(a.clipboard)
        self.assertTrue(a.clipboard_read)
        self.assertFalse(a.clipboard_write)
        cl = FakeClient(1)
        a.handle_msg(cl, {"t": "setclip", "text": "hello"})
        self.assertEqual(a.inp.set_calls, [])
        self.assertIn("写入", cl.messages[-1]["err"])
        a.handle_msg(cl, {"t": "getclip"})
        self.assertEqual(cl.messages[-1]["text"], "host-clipboard")
        self.assertNotIn("err", cl.messages[-1])

    def test_read_disabled_write_enabled(self):
        a = self._make_agent(clipboard_read=False)
        self.assertTrue(a.clipboard)
        self.assertFalse(a.clipboard_read)
        self.assertTrue(a.clipboard_write)
        cl = FakeClient(1)
        a.handle_msg(cl, {"t": "getclip"})
        self.assertEqual(cl.messages[-1]["text"], "")
        self.assertIn("读取", cl.messages[-1]["err"])
        a.handle_msg(cl, {"t": "setclip", "text": "from-client"})
        self.assertEqual(a.inp.set_calls, ["from-client"])
        self.assertEqual(a.last_clip, "from-client")

    def test_defaults_enabled(self):
        a = self._make_agent()
        self.assertTrue(a.clipboard and a.clipboard_read and a.clipboard_write)
        cl = FakeClient(1)
        a.handle_msg(cl, {"t": "setclip", "text": "ok"})
        self.assertEqual(a.inp.set_calls, ["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
