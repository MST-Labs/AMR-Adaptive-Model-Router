"""Offline tests: the activation plugin package and installer helpers."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ._env import CODE, TMP, router  # noqa: F401

import importlib

install = importlib.import_module("install")
HOOK = CODE.parent / "plugin" / "hooks" / "amr_hook.py"


def engine_copy() -> Path:
    home = Path(tempfile.mkdtemp())
    for f in CODE.glob("*.py"):
        shutil.copy(f, home / f.name)
    for f in ("config.json", "model-registry.json"):
        shutil.copy(CODE / f, home / f)
    return home


def run(home, payload):
    env = {**os.environ, "AMR_HOME": str(home)}
    return subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, env=env, timeout=60)


@unittest.skipUnless(HOOK.is_file(), "plugin source is only in the project folder")
class Plugin(unittest.TestCase):
    def test_package_layout_and_command(self):
        f = install.plugin_files()
        self.assertEqual(sorted(f), [".claude-plugin/plugin.json", "hooks/amr_hook.py", "hooks/hooks.json"])
        cmd = json.loads(f["hooks/hooks.json"])["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/amr_hook.py", cmd)

    def test_silent_and_exit_zero_without_amr(self):
        p = run(Path(tempfile.mkdtemp()), '{"prompt":"hello there"}')
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def test_broken_input_never_blocks(self):
        self.assertEqual(run(engine_copy(), "not json {{").returncode, 0)

    def test_scores_through_installed_engine(self):
        p = run(engine_copy(), json.dumps({"session_id": "plug", "prompt": "Explain how DNS resolution works"}))
        self.assertEqual(p.returncode, 0)
        self.assertIn("AMR", json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"])


class Installer(unittest.TestCase):
    def test_version_order(self):
        self.assertGreater(install.version_tuple("1.1.0"), install.version_tuple("1.0.9"))
