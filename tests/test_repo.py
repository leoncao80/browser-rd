#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""仓库一致性检查：文档链接、版本号、测试清单、配置示例、脚本语法

运行: python3 tests/test_repo.py
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402


class RepoTests(unittest.TestCase):
    def test_markdown_relative_links(self):
        files = list(ROOT.glob("*.md")) + list((ROOT / "docs").glob("*.md")) \
            + list((ROOT / ".github").rglob("*.md"))
        self.assertTrue(files)
        broken = []
        for p in files:
            txt = p.read_text(encoding="utf-8")
            for m in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", txt):
                link = m.group(1).split("#")[0].strip()
                if not link or link.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                if not (p.parent / link).resolve().exists():
                    broken.append(f"{p.relative_to(ROOT)} -> {link}")
        self.assertEqual(broken, [])

    def test_version_consistency(self):
        ver = agent_mod.VERSION
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$")
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), ver, "pyproject.toml version mismatch")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        heads = re.findall(r"(?m)^## (\d+\.\d+\.\d+)", changelog)
        self.assertTrue(heads)
        self.assertEqual(heads[0], ver, "CHANGELOG latest version mismatch")
        proto = (ROOT / "docs/PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn(f'"ver": "{ver}"', proto)
        self.assertIn(f"(v{ver.rsplit('.', 1)[0]})", proto)
        sec = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        mm = re.search(r"Supported version:.*?(\d+\.\d+)\.x", sec)
        self.assertIsNotNone(mm, "SECURITY.md supported version missing")
        self.assertEqual(mm.group(1), ".".join(ver.split(".")[:2]))
        # 测试里硬编码的最新型号断言一致
        ts = (ROOT / "tests/test_security.py").read_text(encoding="utf-8")
        self.assertIn(f'"{ver}"', ts)

    def test_ci_and_docs_list_all_tests(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        contrib = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        readmes = {rm: (ROOT / rm).read_text(encoding="utf-8")
                   for rm in ("README.md", "README.zh-CN.md")}
        compile_lines = [ln for ln in ci.splitlines() if "py_compile" in ln]
        self.assertTrue(compile_lines)
        compile_line = compile_lines[0]
        for p in sorted((ROOT / "tests").glob("test_*.py")):
            self.assertIn(p.name, ci, f"{p.name} missing from CI")
            self.assertIn(p.name, contrib, f"{p.name} missing from CONTRIBUTING")
            for rm, txt in readmes.items():
                self.assertIn(p.name, txt, f"{p.name} missing from {rm}")
        for p in sorted((ROOT / "tests").glob("*.py")):
            if p.name == "__init__.py":
                continue
            self.assertIn(p.name, compile_line, f"{p.name} missing from CI py_compile")

    def test_roadmap_all_planned_items_done(self):
        txt = (ROOT / "docs/ROADMAP.md").read_text(encoding="utf-8")
        self.assertNotIn("- [ ]", txt)
        for ln in txt.splitlines():
            # 编号项若尚未划线（~~）则视为未完成
            if re.match(r"^\s*\d+\.\s+", ln):
                self.assertIn("~~", ln, f"unfinished roadmap item: {ln}")
        ver = agent_mod.VERSION
        self.assertIn(f"v{ver.rsplit('.', 1)[0]}", txt)

    def test_config_example_documented(self):
        cfg = json.loads((ROOT / "config/config.example.json").read_text(encoding="utf-8"))
        doc = (ROOT / "docs/CONFIG.md").read_text(encoding="utf-8")
        for k in cfg:
            self.assertIn(f"`{k}`", doc, f"config key {k} missing from docs/CONFIG.md")
        example_doc = re.search(r"```json\n(.*?)```", doc, re.S)
        self.assertIsNotNone(example_doc)
        doc_cfg = json.loads(example_doc.group(1))
        self.assertEqual(set(doc_cfg), set(cfg), "config example and docs/CONFIG.md example differ")

    def test_shell_scripts_syntax(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available")
        for rel in ("deploy/install.sh", "deploy/tls/gen-selfsigned.sh", "run.sh"):
            r = subprocess.run([bash, "-n", str(ROOT / rel)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{rel}: {r.stderr}")

    def test_deploy_templates_present(self):
        for rel in ("deploy/install.sh", "deploy/systemd/rd-agent.service",
                    "deploy/nginx.example.conf", "deploy/frpc.example.toml",
                    "deploy/Caddyfile.example", "deploy/docker/Dockerfile",
                    "deploy/docker/docker-compose.yml", "deploy/tls/gen-selfsigned.sh",
                    "deploy/windows/install.ps1", "pyproject.toml"):
            self.assertTrue((ROOT / rel).is_file(), rel)


if __name__ == "__main__":
    unittest.main(verbosity=2)
