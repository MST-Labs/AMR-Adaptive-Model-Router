"""AMR installer / uninstaller (idempotent, with dry run, backup and rollback).

python install.py [--dry-run]            install or update
python install.py --uninstall [--dry-run] [--purge-data]
python install.py --rollback <backup-folder-name>   restore settings.json and CLAUDE.md from a backup
"""
from __future__ import annotations

import argparse
import datetime
import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE", str(Path.home())))
SRC = Path(__file__).resolve().parent.parent          # ...\src when run from the project
if not (SRC / "claude-md").is_dir():                   # run from the installed copy: use the recorded source
    _rec = Path(__file__).resolve().parent / "source.json"
    if _rec.exists():
        SRC = Path(json.loads(_rec.read_text(encoding="utf-8"))["src"])
CLAUDE = HOME / ".claude"
TARGET = CLAUDE / "model-router"
SKILL_T = CLAUDE / "skills" / "adaptive-model-router"
AGENTS_T = CLAUDE / "agents"
SHIM = HOME / ".local" / "bin" / "amr.cmd"
# optional extra master copies; written only when AMR_MASTER_ROOT is set
# optional: set AMR_MASTER_ROOT to keep extra master copies of the skill, agents and mod (off by default)
MASTER_ROOT = Path(os.environ["AMR_MASTER_ROOT"]) if os.environ.get("AMR_MASTER_ROOT") else HOME / ".amr-no-master-root"
MASTER_SKILL = MASTER_ROOT / "SKILLS" / "custom" / "adaptive-model-router"
MASTER_AGENTS = MASTER_ROOT / "AGENTS" / "specialists"
MASTER_MARKET = MASTER_ROOT / "PLUGINS" / "amr-local"
AGENTS = ["haiku-worker", "sonnet-worker", "opus-worker", "task-classifier", "task-decomposer",
          "quality-controller", "usage-optimizer", "learning-manager"]
EXCLUDE = {"state", "performance.db", "__pycache__", ".hallmark", "logs", "backups"}
MARK_START, MARK_END = "<!-- AMR-001 START", "<!-- AMR-001 END -->"
PY = sys.executable
DRY = False
LOG: list[str] = []


def read_raw(p: Path) -> str:
    with open(p, encoding="utf-8", newline="") as f:   # keep the file's own line endings
        return f.read()


def write_raw(p: Path, text: str):
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def say(msg):
    LOG.append(msg)
    print(("[dry-run] " if DRY else "") + msg)


def hook_command() -> str:
    py, rt = Path(PY).as_posix(), (TARGET / "router.py").as_posix()
    if " " in py or " " in rt:  # quoting is shell-specific; only needed when a path has spaces
        return f'"{py}" "{rt}" hook'
    return f"{py} {rt} hook"  # parses the same in cmd, PowerShell and bash


def copy_tree(src: Path, dst: Path, keep_existing: set[str] = frozenset()):
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if any(part in EXCLUDE for part in rel.parts) or p.suffix == ".pyc":
            continue
        d = dst / rel
        if p.is_dir():
            continue
        if d.exists() and filecmp.cmp(p, d, shallow=False):
            continue
        if rel.as_posix() in keep_existing and d.exists():
            say(f"keep existing {d} (differs from the source; your edits are kept)")
            continue
        say(f"copy {rel.as_posix()} -> {d}")
        if not DRY:
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, d)


_BACKED_UP = False


def backup():
    """Back up settings.json and CLAUDE.md once per run, and only when one of them is about to change.
    The very first backup taken before AMR was ever installed is also kept as backups\\original-before-amr."""
    global _BACKED_UP
    if _BACKED_UP:
        return
    _BACKED_UP = True
    b = TARGET / "backups" / f"install-{time.strftime('%Y%m%d-%H%M%S')}"
    say(f"backup settings.json and CLAUDE.md -> {b}")
    if DRY:
        return
    b.mkdir(parents=True, exist_ok=True)
    for f in ("settings.json", "CLAUDE.md"):
        if (CLAUDE / f).exists():
            shutil.copy2(CLAUDE / f, b / f)
    orig = TARGET / "backups" / "original-before-amr"
    md = (CLAUDE / "CLAUDE.md")
    if not orig.exists() and not (md.exists() and MARK_START in read_raw(md)):
        shutil.copytree(b, orig)
        say(f"kept a permanent copy of the pre-AMR files in {orig}")


def merge_hook(remove=False):
    p = CLAUDE / "settings.json"
    original = read_raw(p) if p.exists() else ""
    s = json.loads(original) if original else {}
    hooks = s.setdefault("hooks", {})
    ups = hooks.setdefault("UserPromptSubmit", [])
    ours = lambda g: any("model-router" in h.get("command", "") and "router.py" in h.get("command", "") for h in g.get("hooks", []))
    before = len(ups)
    ups[:] = [g for g in ups if not ours(g)]
    if not remove:
        ups.append({"hooks": [{"type": "command", "command": hook_command(), "timeout": 10}]})
    if not ups:
        hooks.pop("UserPromptSubmit")
    if not hooks:
        s.pop("hooks")
    text = json.dumps(s, indent=2, ensure_ascii=False)
    if original.endswith("\n") or not original:
        text += "\n"
    if "\r\n" in original:
        text = text.replace("\n", "\r\n")
    json.loads(text)  # validate
    if text == original:
        return
    backup()
    say(("remove" if remove else "merge") + f" UserPromptSubmit hook in settings.json ({before} existing group(s) before)")
    if not DRY:
        write_raw(p, text)


def claude_md(remove=False):
    p = CLAUDE / "CLAUDE.md"
    text = read_raw(p) if p.exists() else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    original = text
    sep = nl + nl  # inserted before the block; removed again exactly, so uninstall restores the file byte for byte
    if MARK_START in text:
        a = text.index(MARK_START)
        z = text.index(MARK_END) + len(MARK_END)
        if text[max(0, a - len(sep)):a] == sep:
            a -= len(sep)
        if text[z:z + len(nl)] == nl:
            z += len(nl)
        new = text[:a] + text[z:]
        if remove:
            backup()
            say("remove AMR-001 block from CLAUDE.md")
            if not DRY:
                write_raw(p, new)
            return
        text = new
    elif remove:
        say("AMR-001 not present in CLAUDE.md")
        return
    block = read_raw(SRC / "claude-md" / "AMR-001.md").replace("\r\n", "\n").strip("\n").replace("\n", nl)
    result = text + sep + block + nl
    if result == original:
        return
    backup()
    say("append AMR-001 to CLAUDE.md (existing text preserved)")
    if not DRY:
        write_raw(p, result)


def install():
    if not (SRC / "claude-md").is_dir():
        raise SystemExit(f"AMR source folder not found ({SRC}). Run install.ps1 from the project folder.")
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 or newer is needed.")
    if not shutil.which("claude"):
        say("WARNING: 'claude' is not on PATH; the launcher commands will not work until it is.")
    copy_tree(SRC / "model-router", TARGET, keep_existing={"config.json"})
    upgrade_rules()
    copy_tree(SRC / "skills" / "adaptive-model-router", SKILL_T, keep_existing={"scoring-rules.json"})
    for a in AGENTS:
        copy_tree_file(SRC / "agents" / f"{a}.md", AGENTS_T / f"{a}.md")
    if (AGENTS_T / "fable-worker.md").exists():
        say("remove fable-worker.md from active agents (Fable needs usage credits)")
        if not DRY:
            (AGENTS_T / "fable-worker.md").unlink()
    # optional master copies (AMR_MASTER_ROOT)
    if MASTER_ROOT.is_dir():
        copy_tree(SRC / "skills" / "adaptive-model-router", MASTER_SKILL)
        for a in AGENTS:
            copy_tree_file(SRC / "agents" / f"{a}.md", MASTER_AGENTS / f"{a}.md")
    merge_hook()
    claude_md()
    desktop_mcp()
    if (SRC / "chat-skill").is_dir():
        build_chat_skill()
    if (SRC / "plugin").is_dir():
        build_plugin()
    if (SRC / "mod").is_dir():
        build_mod()
    if not DRY:
        TARGET.mkdir(parents=True, exist_ok=True)
        rec = json.dumps({"src": str(SRC)})
        if not (TARGET / "source.json").exists() or read_raw(TARGET / "source.json") != rec:
            write_raw(TARGET / "source.json", rec)
    shim = f'@echo off\r\n"{PY}" "%USERPROFILE%\\.claude\\model-router\\router.py" %*\r\n'
    if not SHIM.exists() or read_raw(SHIM) != shim:
        say(f"write command shim {SHIM}")
        if not DRY:
            SHIM.parent.mkdir(parents=True, exist_ok=True)
            write_raw(SHIM, shim)
    if not DRY:
        r = subprocess.run([PY, str(TARGET / "router.py"), "status"], capture_output=True, text=True, encoding="utf-8")
        print(r.stdout)


def version_tuple(v) -> tuple:
    return tuple(int(x) for x in str(v).split(".") if x.isdigit())


def upgrade_rules():
    """Replace installed scoring rules only when the shipped ones are a newer version; the old file is backed up."""
    new, old = SRC / "skills" / "adaptive-model-router" / "scoring-rules.json", SKILL_T / "scoring-rules.json"
    if not old.exists():
        return
    have = json.loads(old.read_text(encoding="utf-8")).get("version")
    ship = json.loads(new.read_text(encoding="utf-8")).get("version")
    if version_tuple(ship) <= version_tuple(have):
        return
    b = TARGET / "backups" / f"rules-{have}-{time.strftime('%Y%m%d-%H%M%S')}"
    say(f"upgrade scoring rules {have} -> {ship} (old file kept in {b})")
    if not DRY:
        b.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old, b / old.name)
        shutil.copy2(new, old)


def zip_files(z: Path, files: dict, label: str):
    import zipfile
    if z.exists():
        with zipfile.ZipFile(z) as old:
            if {n: old.read(n) for n in old.namelist()} == files:
                return
    say(f"build {label} {z}")
    if not DRY:
        z.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(zipfile.ZipInfo(name, date_time=(2026, 12, 5, 0, 0, 0)), data)


def plugin_files() -> dict:
    """The AMR activation plugin. Its hook runs this PC's Python; elsewhere the command simply fails to start."""
    cmd = f'"{Path(PY).as_posix()}" "${{CLAUDE_PLUGIN_ROOT}}/hooks/amr_hook.py"'
    hooks = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}]}}
    return {".claude-plugin/plugin.json": (SRC / "plugin" / ".claude-plugin" / "plugin.json").read_bytes(),
            "hooks/hooks.json": json.dumps(hooks, indent=2).encode("utf-8"),
            "hooks/amr_hook.py": (SRC / "plugin" / "hooks" / "amr_hook.py").read_bytes()}


def build_plugin():
    """Package for upload on claude.ai (Customize > Plugins). AMR never uploads or installs it by itself."""
    zip_files(SRC.parent / "dist" / "amr-activation-plugin.zip", plugin_files(), "activation plugin package")


def mod_files() -> dict:
    """A local marketplace holding the amr-dispatch mod, with this PC's paths filled in."""
    src = SRC / "mod" / "amr-dispatch"
    files = {".claude-plugin/marketplace.json": json.dumps(
        {"name": "amr-local", "owner": {"name": "AMR"},
         "plugins": [{"name": "amr-dispatch", "source": "./amr-dispatch",
                      "description": "AMR-003 model dispatch"}]}, indent=2).encode("utf-8")}
    for p in sorted(src.rglob("*")):
        if not p.is_file() or "types" in p.parts or p.name == "tsconfig.json":
            continue
        data = p.read_bytes()
        if p.name == "register.ts":
            data = data.replace(b"__PYTHON__", Path(PY).as_posix().encode()).replace(
                b"__ROUTER__", (TARGET / "router.py").as_posix().encode())
        files["amr-dispatch/" + p.relative_to(src).as_posix()] = data
    return files


def build_mod():
    """Write the marketplace folder and its identical master copy. Installing or updating the mod is a
    separate step: AMR never enables it by itself."""
    files = mod_files()
    for root in [TARGET / "marketplace"] + ([MASTER_MARKET] if MASTER_ROOT.is_dir() else []):
        for rel, data in files.items():
            d = root / rel
            if d.exists() and d.read_bytes() == data:
                continue
            say(f"write {d}")
            if not DRY:
                d.parent.mkdir(parents=True, exist_ok=True)
                d.write_bytes(data)


def desktop_config_paths() -> list[Path]:
    """Claude Desktop's config file. The Microsoft Store (MSIX) build keeps it in
    %LOCALAPPDATA%\\Claude-Data\\claude_<id>; the classic installer uses %APPDATA%\\Claude."""
    local = Path(os.environ.get("LOCALAPPDATA", str(HOME / "AppData" / "Local")))
    roaming = Path(os.environ.get("APPDATA", str(HOME / "AppData" / "Roaming")))
    cands = sorted(local.glob("Claude-Data/claude_*/claude_desktop_config.json")) + [roaming / "Claude" / "claude_desktop_config.json"]
    return [p for p in cands if p.exists()]


def desktop_mcp(remove=False):
    """Register (or remove) the AMR MCP server for Claude Desktop Chat and local Cowork sessions."""
    paths = desktop_config_paths()
    if not paths:
        say("Claude Desktop config not found; skipped Desktop registration")
        return
    entry = {"command": Path(PY).as_posix(), "args": [(TARGET / "mcp_server.py").as_posix()],
             "env": {"PYTHONUTF8": "1"}}
    for p in paths:
        original = read_raw(p)
        s = json.loads(original) if original.strip() else {}
        servers = s.get("mcpServers") or {}
        if remove:
            if "amr" not in servers:
                continue
            servers.pop("amr")
        else:
            if servers.get("amr") == entry:
                continue
            servers["amr"] = entry
        if servers:
            s["mcpServers"] = servers
        else:
            s.pop("mcpServers", None)
        text = json.dumps(s, indent=2, ensure_ascii=False)
        if original.endswith("\n"):
            text += "\n"
        if "\r\n" in original:
            text = text.replace("\n", "\r\n")
        json.loads(text)
        bdir = TARGET / "backups" / f"desktop-{time.strftime('%Y%m%d-%H%M%S')}"
        say(("remove" if remove else "register") + f" AMR MCP server in {p} (backup in {bdir})")
        if not DRY:
            bdir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, bdir / p.name)
            write_raw(p, text)


def build_chat_skill():
    """Package the account-level skill (claude.ai Chat, Cowork, mobile) from the SAME engine and policy files,
    so it stays in sync with the central configuration. Upload the zip once per policy change."""
    import zipfile
    out_dir = SRC.parent / "dist"
    z = out_dir / "amr-router-skill.zip"
    files = {
        "amr-router/SKILL.md": (SRC / "chat-skill" / "SKILL.md").read_bytes(),
        "amr-router/amr_core.py": (SRC / "model-router" / "amr_core.py").read_bytes(),
        "amr-router/config.json": (TARGET / "config.json" if (TARGET / "config.json").exists() else SRC / "model-router" / "config.json").read_bytes(),
        "amr-router/model-registry.json": (SRC / "model-router" / "model-registry.json").read_bytes(),
        "amr-router/scoring-rules.json": (SKILL_T / "scoring-rules.json" if (SKILL_T / "scoring-rules.json").exists() else SRC / "skills" / "adaptive-model-router" / "scoring-rules.json").read_bytes(),
        "amr-router/amr_score.py": (SRC / "chat-skill" / "amr_score.py").read_bytes(),
    }
    if z.exists():
        with zipfile.ZipFile(z) as old:
            if {n: old.read(n) for n in old.namelist()} == files:
                return
    say(f"build account skill package {z}")
    if not DRY:
        out_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(zipfile.ZipInfo(name, date_time=(2026, 12, 4, 0, 0, 0)), data)


def copy_tree_file(src: Path, dst: Path):
    if dst.exists() and filecmp.cmp(src, dst, shallow=False):
        return
    say(f"copy {src.name} -> {dst}")
    if not DRY:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def uninstall(purge_data: bool):
    merge_hook(remove=True)
    claude_md(remove=True)
    desktop_mcp(remove=True)
    for a in AGENTS:
        f = AGENTS_T / f"{a}.md"
        if f.exists():
            say(f"remove {f}")
            if not DRY:
                f.unlink()
    for path in (SKILL_T, SHIM):
        if path.exists():
            say(f"remove {path}")
            if not DRY:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
    if purge_data and TARGET.exists():
        say(f"remove {TARGET} including the database and backups")
        if not DRY:
            try:
                with open(TARGET.parent / "model-router-deletions.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                                        "source": "install:--purge-data", "detail": str(TARGET),
                                        "argv": " ".join(sys.argv)[:300]}) + "\n")
            except OSError:
                pass
            shutil.rmtree(TARGET)
    else:
        say(f"kept {TARGET} (code, database, backups). Use --purge-data to delete it.")
    if os.environ.get("AMR_MASTER_ROOT"):
        say(f"master copies in {MASTER_ROOT} were left in place.")


def rollback(name: str):
    b = TARGET / "backups" / name
    if not b.is_dir():
        raise SystemExit(f"no backup named {name}; see {TARGET / 'backups'}")
    for f in ("settings.json", "CLAUDE.md"):
        if (b / f).exists():
            say(f"restore {f} from {b}")
            if not DRY:
                shutil.copy2(b / f, CLAUDE / f)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--purge-data", action="store_true")
    ap.add_argument("--rollback")
    a = ap.parse_args()
    DRY = a.dry_run
    if a.rollback:
        rollback(a.rollback)
    elif a.uninstall:
        uninstall(a.purge_data)
    else:
        install()
