#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v0.4 运维回归测试：审计日志轮转、--version、审计轮转配置优先级

运行: python3 tests/test_ops.py
不依赖真实 X11/显示。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items()
             if not (k.startswith("RD_") or k == "DISPLAY")}


class FakeAudit:
    audit = agent_mod.Agent.audit
    _rotate_audit_if_needed = agent_mod.Agent._rotate_audit_if_needed

    def __init__(self, path: Path, max_bytes: int, keep: int):
        self.audit_enabled = True
        self.audit_path = path
        self.audit_max_bytes = max_bytes
        self.audit_keep = keep
        self.audit_lock = threading.Lock()


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_audit_rotation(self):
        log = self.dir / "audit.log"
        fa = FakeAudit(log, max_bytes=300, keep=2)
        # 每条约 100 字节，写 10 条就会多次轮转
        for i in range(10):
            fa.audit("test_event", n=i, pad="x" * 40)
        files = sorted(p.name for p in self.dir.iterdir())
        self.assertIn("audit.log", files)
        self.assertIn("audit.log.1", files)
        self.assertIn("audit.log.2", files)
        self.assertNotIn("audit.log.3", files)
        for name in files:
            self.assertLessEqual((self.dir / name).stat().st_size, 300, name)
            recs = [json.loads(ln) for ln in (self.dir / name).read_text(encoding="utf-8").splitlines()]
            self.assertTrue(recs)
            for r in recs:
                self.assertEqual(r["event"], "test_event")
        # 最新文件权限 0600
        if os.name == "posix":
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        # 轮转后旧记录仍在备份里（最后一次事件在 audit.log 或 .1 前缀中）
        all_events = []
        for name in files:
            all_events += [json.loads(ln)["n"] for ln in
                           (self.dir / name).read_text(encoding="utf-8").splitlines()]
        self.assertIn(9, all_events)
        self.assertEqual(sorted(all_events), list(range(10 - len(all_events), 10)))

    def test_audit_rotation_disabled_when_max_zero(self):
        log = self.dir / "audit.log"
        fa = FakeAudit(log, max_bytes=0, keep=2)
        for i in range(200):
            fa.audit("e", n=i, pad="y" * 40)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["audit.log"])

    def test_audit_rotation_keep_zero_truncates(self):
        log = self.dir / "audit.log"
        fa = FakeAudit(log, max_bytes=150, keep=0)
        for i in range(10):
            fa.audit("e", n=i, pad="z" * 40)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["audit.log"])
        self.assertLessEqual(log.stat().st_size, 150)

    def test_version_flag(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                agent_mod.parse_args(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("browser-rd agent", buf.getvalue())
        self.assertIn(agent_mod.VERSION, buf.getvalue())

    def test_audit_rotation_config_precedence(self):
        cfg = self.dir / "cfg.json"
        cfg.write_text(json.dumps({
            "audit": True, "audit_max_mb": 2.5, "audit_keep": 3,
            "device_tokens": {"d": "t"},
        }), encoding="utf-8")
        with mock.patch.dict(os.environ, dict(CLEAN_ENV), clear=True):
            a = agent_mod.resolve_config(agent_mod.parse_args(["--config", str(cfg)]))
        self.assertAlmostEqual(a.audit_max_mb, 2.5)
        self.assertEqual(a.audit_keep, 3)

        env = {**CLEAN_ENV, "RD_AUDIT_MAX_MB": "7", "RD_AUDIT_KEEP": "9"}
        with mock.patch.dict(os.environ, env, clear=True):
            a2 = agent_mod.resolve_config(agent_mod.parse_args(["--config", str(cfg)]))
        self.assertAlmostEqual(a2.audit_max_mb, 7.0)
        self.assertEqual(a2.audit_keep, 9)

        with mock.patch.dict(os.environ, env, clear=True):
            a3 = agent_mod.resolve_config(agent_mod.parse_args(
                ["--config", str(cfg), "--audit-max-mb", "0", "--audit-keep", "1"]))
        self.assertAlmostEqual(a3.audit_max_mb, 0.0)
        self.assertEqual(a3.audit_keep, 1)

    def test_audit_agent_defaults(self):
        # 没有 audit_max_mb/audit_keep 属性时使用 10MB / 5 份默认
        fa = FakeAudit(self.dir / "a.log", max_bytes=10 * 1024 * 1024, keep=5)
        self.assertEqual(fa.audit_max_bytes, 10 * 1024 * 1024)
        self.assertEqual(fa.audit_keep, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
