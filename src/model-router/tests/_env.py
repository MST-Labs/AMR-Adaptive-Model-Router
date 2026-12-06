"""Shared test isolation: point AMR at a temporary home BEFORE router is imported by any test module."""
import importlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
TMP = Path(tempfile.mkdtemp(prefix="amr-test-"))
os.environ["AMR_HOME"] = str(TMP)
os.environ.pop("AMR_INTERNAL", None)
for f in ("config.json", "model-registry.json"):
    shutil.copy(CODE / f, TMP / f)
# the tests check the shipped defaults, so the user's own floor choices must not leak in when run from the install
import json as _json  # noqa: E402
_cfg = _json.loads((TMP / "config.json").read_text(encoding="utf-8"))
for _k in ("evidence_floor", "flag_floor"):
    _cfg[_k] = False
(TMP / "config.json").write_text(_json.dumps(_cfg, indent=2), encoding="utf-8")
# isolate the scoring rules too, so policy rollback tests never touch the real skill folder
(TMP / "skill").mkdir()
shutil.copy(CODE.parent / "skills" / "adaptive-model-router" / "scoring-rules.json", TMP / "skill" / "scoring-rules.json")
os.environ["AMR_SKILL_DIR"] = str(TMP / "skill")
sys.path.insert(0, str(CODE))
router = importlib.import_module("router")

# usage: offline tests never probe; they start from a fresh, low reading that individual tests override
os.environ["AMR_USAGE_PROBE"] = "0"
# safety net: no test may ever reach the real CLI
os.environ["AMR_CLAUDE_BIN"] = str(HERE / "fake_claude.py")
os.environ.pop("FAKE_MODE", None)
import time  # noqa: E402


def fresh_usage(session=1, weekly=1, extra=None, resets_in=3600):
    now = time.time()
    router.usage.save(router.STATE_DIR, {"source": "test", "fetched_at": now, "extra_usage_enabled": extra, "windows": [
        {"kind": k, "model": None, "percent": p, "resets_at": now + resets_in, "fetched_at": now}
        for k, p in (("session", session), ("weekly_all", weekly))]})


fresh_usage()
