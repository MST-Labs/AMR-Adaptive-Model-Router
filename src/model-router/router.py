#!/usr/bin/env python3
"""AMR - Adaptive Model Router (standard library only).

Deterministic classifier, policy engine, escalation logic, SQLite audit log,
Claude Code UserPromptSubmit hook, subscription-only pre-dispatch launcher,
and maintenance commands. Run `python router.py --help`.

Honesty rules built in:
* A hook cannot change the model that is already processing a turn. The hook
  only recommends and logs ("recommended" evidence).
* Real pre-dispatch selection happens only through the launcher (`run` /
  `start`), which passes --model to a new Claude Code process. `run` records
  the model reported by Claude Code itself (init event + modelUsage).
* Launches fail closed when the subscription billing route cannot be
  confirmed.
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = "1.6.1"
SCHEMA_VERSION = 1

ROUTER_DIR = Path(os.environ.get("AMR_HOME") or Path(__file__).resolve().parent)
SKILL_DIR = Path(os.environ.get("AMR_SKILL_DIR") or (Path(__file__).resolve().parent.parent / "skills" / "adaptive-model-router"))
STATE_DIR = ROUTER_DIR / "state"
LOG_DIR = ROUTER_DIR / "logs"
BACKUP_DIR = ROUTER_DIR / "backups"
DB_PATH = ROUTER_DIR / "performance.db"
PAUSE_FLAG = STATE_DIR / "PAUSED"
from amr_core import *  # noqa: F401,F403  (scoring + policy, shared with the cloud skill)
from amr_core import _RULES_CACHE, Rules, set_rules_loader  # noqa: F401
import modelwatch  # noqa: E402
import usage  # noqa: E402


# --------------------------------------------------------------------------- files

def _code_dir() -> Path:
    return Path(__file__).resolve().parent


def load_json(name: str, *dirs: Path) -> dict:
    for d in dirs:
        p = d / name
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"{name} not found in {[str(d) for d in dirs]}")


def load_config() -> dict:
    return load_json("config.json", ROUTER_DIR, _code_dir())


def load_registry() -> dict:
    """The reviewed baseline plus what each alias was last observed to resolve to."""
    return modelwatch.apply(STATE_DIR, load_json("model-registry.json", ROUTER_DIR, _code_dir()))


def load_rules() -> dict:
    return load_json("scoring-rules.json", SKILL_DIR, ROUTER_DIR, _code_dir())


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _salt() -> str:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = STATE_DIR / "salt"
    if not p.exists():
        p.write_text(secrets.token_hex(16), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip()


def private_hash(value: str) -> str:
    """Salted one-way hash so raw prompts and paths are never stored."""
    return hashlib.sha256((_salt() + "|" + (value or "")).encode("utf-8")).hexdigest()[:16]


set_rules_loader(load_rules)

# --------------------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS routing (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, task_id TEXT NOT NULL, session_hash TEXT, prompt_hash TEXT,
  category TEXT, levels TEXT, score INTEGER, confidence REAL,
  candidates TEXT, selected TEXT, actual_model TEXT,
  evidence_type TEXT NOT NULL,   -- recommended | configured_worker | launcher_flag | verified_launcher | simulated | test
  mode TEXT NOT NULL,            -- native_hook | launcher_run | launcher_start | cli | simulator | test
  policy_version TEXT, rules_version TEXT, action TEXT, reason TEXT,
  latency_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER, notional_cost_usd REAL,
  verification TEXT, retries INTEGER DEFAULT 0, escalations INTEGER DEFAULT 0,
  outcome TEXT, feedback TEXT, risk_flags TEXT
);
CREATE INDEX IF NOT EXISTS ix_routing_ts ON routing(ts);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, task_id TEXT, kind TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS policy_versions (
  version TEXT PRIMARY KEY, ts TEXT, snapshot TEXT, note TEXT
);
"""


def db(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=3)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cur = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if cur is None:
        con.execute("INSERT INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
        con.commit()
    return con


def log_route(con, *, task_id, c, sel, mode, evidence_type, session=None, prompt=None, actual_model=None,
              latency_ms=None, usage=None, outcome=None, retries=0, escalations=0, verification=None):
    cfg = load_config()
    usage = usage or {}
    con.execute(
        """INSERT INTO routing(ts,task_id,session_hash,prompt_hash,category,levels,score,confidence,candidates,
        selected,actual_model,evidence_type,mode,policy_version,rules_version,action,reason,latency_ms,input_tokens,
        output_tokens,notional_cost_usd,verification,retries,escalations,outcome,risk_flags)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (now_iso(), task_id, private_hash(session) if session else None, private_hash(prompt) if prompt else None,
         c.get("category"), json.dumps(c.get("levels")), c.get("score"), c.get("confidence"),
         json.dumps(sel.get("candidates")), sel.get("selected"), actual_model, evidence_type, mode,
         cfg["policy_version"], c.get("rules_version"), sel.get("action"), (sel.get("reason") or "")[:500],
         latency_ms, usage.get("input_tokens"), usage.get("output_tokens"), usage.get("notional_cost_usd"),
         json.dumps(verification) if verification else None, retries, escalations, outcome,
         json.dumps(c.get("risk_flags", []))))
    con.commit()


def log_event(con, task_id, kind, detail):
    con.execute("INSERT INTO events(ts,task_id,kind,detail) VALUES(?,?,?,?)", (now_iso(), task_id, kind, str(detail)[:1000]))
    con.commit()


DELETION_LOG = STATE_DIR / "deletions.jsonl"


def log_deletion(source: str, rows: int | None, detail: str = "", path: Path | None = None) -> None:
    """Append one line saying what deleted routing records, and who asked. The log is a plain file next to
    the database, never inside it, so a database wipe cannot remove its own trace."""
    try:
        path = path or DELETION_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": now_iso(), "source": source, "rows": rows, "detail": detail[:300], "pid": os.getpid(),
               "ppid": os.getppid(), "argv": " ".join(sys.argv)[:300], "cwd": os.getcwd()}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass  # logging must never stop the operation it describes


def delete_all(con, source: str) -> int:
    """Delete every routing record and event, and log it."""
    n = con.execute("DELETE FROM routing").rowcount
    e = con.execute("DELETE FROM events").rowcount
    con.commit()
    log_deletion(source, n, f"routing={n} events={e}")
    return n


def purge(con, days: int, source: str = "purge") -> int:
    cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).isoformat(timespec="seconds")
    n = con.execute("DELETE FROM routing WHERE ts < ?", (cutoff,)).rowcount
    e = con.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
    con.commit()
    if n or e:
        log_deletion(source, n, f"older than {days} days; routing={n} events={e}")
    try:
        import jobs
        jobs.purge(load_config().get("delegate_result_ttl_h", 24))
    except Exception:
        pass
    for f in (STATE_DIR / "claims").glob("*"):
        try:
            if time.time() - f.stat().st_mtime > 3600:
                f.unlink()
        except OSError:
            pass
    # follow-up memory files are only useful for a short time; remove stale ones
    try:
        ttl = load_config()["hook"]["followup_memory_minutes"] * 60
        for f in (STATE_DIR / "sessions").glob("*.json"):
            if time.time() - f.stat().st_mtime > ttl:
                f.unlink()
    except Exception:
        pass
    return n


def stats(con) -> dict:
    rows = con.execute("""SELECT evidence_type, selected, COUNT(*) n, AVG(score) avg_score, AVG(latency_ms) avg_ms,
        SUM(CASE WHEN outcome='success' THEN 1 ELSE 0 END) ok, SUM(CASE WHEN outcome IN ('failure','error') THEN 1 ELSE 0 END) bad
        FROM routing GROUP BY evidence_type, selected ORDER BY evidence_type, selected""").fetchall()
    return {"groups": [dict(r) for r in rows],
            "total": con.execute("SELECT COUNT(*) FROM routing").fetchone()[0],
            "escalation_events": con.execute("SELECT COUNT(*) FROM events WHERE kind IN ('escalate','retry','deescalate')").fetchone()[0]}


def new_task_id(*parts) -> str:
    return "t-" + hashlib.sha256(("|".join(map(str, parts)) + secrets.token_hex(4)).encode()).hexdigest()[:10]


# --------------------------------------------------------------------------- hook

def _session_state_path(session_id: str) -> Path:
    return STATE_DIR / "sessions" / (private_hash(session_id) + ".json")


def claim_prompt(session: str, phash: str, window_s: float) -> bool:
    """Atomically claim one prompt. False means another hook process already handles it."""
    d = STATE_DIR / "claims"
    d.mkdir(parents=True, exist_ok=True)
    p = d / private_hash(session + "|" + phash)
    for _ in range(2):
        try:
            os.close(os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime < window_s:
                    return False
                p.unlink()
            except OSError:
                return False
    return False


def indicator_text(c, sel, main_model: str | None) -> str:
    rec = sel.get("selected_label") or "none"
    ctrl = f"{main_model} (controller)" if main_model else "<your model> (controller)"
    return f"AMR | {ctrl} | Difficulty {c['score']}/100 | recommended {rec}"


def hook_main(stdin_text: str, source: str = "settings") -> str:
    """UserPromptSubmit handler. Returns the stdout text (possibly empty). Never raises."""
    try:
        if os.environ.get("AMR_INTERNAL") == "1" or PAUSE_FLAG.exists():
            return ""
        cfg = load_config()
        if not cfg.get("hook", {}).get("enabled", True):
            return ""
        data = json.loads((stdin_text or "{}").lstrip("﻿"))
        if not isinstance(data, dict):
            return ""
        prompt = data.get("prompt")
        if not isinstance(prompt, str) or INTERNAL_MARKER in prompt:
            return ""
        session = str(data.get("session_id") or "no-session")
        import dispatch
        if dispatch.mod_active(session, cfg):
            return ""  # the dispatch mod chooses the executing model and records it
        sp = _session_state_path(session)
        prev = None
        if sp.exists():
            try:
                prev = json.loads(sp.read_text(encoding="utf-8"))
                age_min = (time.time() - prev.get("t", 0)) / 60
                if age_min > cfg["hook"]["followup_memory_minutes"]:
                    prev = None
            except Exception:
                prev = None
        phash = private_hash(prompt)
        entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT") or "unknown"
        if prev and prev.get("prompt_hash") == phash and time.time() - prev.get("t", 0) < cfg["hook"]["duplicate_window_s"]:
            return ""  # duplicate submission
        if not claim_prompt(session, phash, cfg["hook"]["duplicate_window_s"]):
            return ""
        registry = load_registry()
        c = classify(prompt, {"previous": prev})
        sel = select_model(c, registry, cfg, previous_selected=(prev or {}).get("selected"))
        task_id = new_task_id(session, phash)
        main_model = os.environ.get("AMR_MAIN_MODEL")
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"t": time.time(), "prompt_hash": phash, "task_id": task_id, "levels": c["levels"],
                                  "category": c["category"], "confidence": c["confidence"], "score": c["score"],
                                  "risk_flags": c["risk_flags"], "routine": c.get("routine", True), "deep": c.get("deep", False),
                                  "selected": sel.get("selected")}), encoding="utf-8")
        try:
            con = db()
            log_route(con, task_id=task_id, c=c, sel=sel, mode=f"plugin_hook/{entry[:40]}" if source == "plugin" else "native_hook",
                      evidence_type="recommended",
                      session=session, prompt=prompt)
            con.close()
        except Exception as e:  # logging must never block the user
            _hook_error(e)
        if c.get("fast_path"):
            return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext":
                   f"[AMR {task_id}] fast path: answer directly, no delegation."}})
        worker = sel.get("worker_agent")
        msg = (f"[AMR {task_id}] {c['category']} | difficulty {c['score']}/100 | confidence {c['confidence']} | "
               f"recommended {sel.get('selected_label')} -> agent '{worker}' | action {sel['action']}. "
               "AMR-003: the selected model must do the work. If it is your own model, do it yourself and say "
               "'direct execution'. Otherwise start that worker with the Agent tool, hand it the full task and context, "
               "do not redo its work, and report the model only as far as evidence shows. If dispatch is impossible, "
               "say so as a fallback.")
        if sel.get("selected"):  # cached figures only: the hook never reads usage itself
            ug = usage_gate(sel["selected"], registry, essential=False, refresh=False)
            if ug["state"] in ("restricted", "exhausted", "billing"):
                msg += f" Usage protection: {ug['reason']}. Do not delegate to that worker; answer yourself and say so."
        if sel.get("degraded"):
            msg += " Note: no eligible model meets the required tier; disclose a possible quality limit."
        if c.get("human_authorization_required"):
            msg += " Risk flags " + ",".join(c["risk_flags"]) + ": get explicit user authorization before external actions."
        if cfg.get("indicator", True):
            msg += (f" Start the reply with one line: `AMR | selected {sel.get('selected_label')} | Difficulty "
                    f"{c['score']}/100 | direct execution / delegated / fallback / unverified` (keep only what is true).")
        return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}})
    except Exception as e:
        _hook_error(e)
        return ""


def _hook_error(e: Exception):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log = LOG_DIR / "hook-errors.log"
        if log.exists() and log.stat().st_size > 1_000_000:  # simple rotation: keep one old file
            log.replace(LOG_DIR / "hook-errors.log.1")
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{now_iso()} {type(e).__name__}: {e}\n")
    except Exception:
        pass


# --------------------------------------------------------------------------- launcher

BILLING_ERROR_RE = re.compile(r"out of usage credits|usage credits|extra usage|credit balance|purchase", re.I)
RATE_RE = re.compile(r"usage limit|rate limit|limit reached|try again (at|in)", re.I)
MODEL_GONE_RE = re.compile(r"issue with the selected model|model[_ ]not[_ ]found|model .{0,40}(does not exist|is not available)", re.I)
AUTH_RE = re.compile(r"not logged in|please run /login|authentication|invalid api key|oauth", re.I)


def billing_guard() -> dict:
    """Fail closed unless the subscription route is the only route available."""
    problems, notes = [], []
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
              "CLAUDE_CODE_USE_FOUNDRY"):
        if os.environ.get(k):
            problems.append(f"{k} is set: a paid API or cloud route could be used")
    base = os.environ.get("ANTHROPIC_BASE_URL")
    if base and base.rstrip("/") != "https://api.anthropic.com":
        problems.append("ANTHROPIC_BASE_URL points to a gateway")
    live = usage_view()
    live_off = live["known"] and live["extra_usage_enabled"] is False
    if live["extra_usage_enabled"]:
        problems.append("extra usage (usage credits) is enabled on the account; turn it off at claude.ai/settings/usage")
    elif live_off:
        notes.append(f"extra usage is off (live reading, {live['age_s']} s old)")
    cj = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".claude.json"
    try:
        j = json.loads(cj.read_text(encoding="utf-8"))
        util = (j.get("cachedUsageUtilization") or {})
        eu = ((util.get("utilization") or {}).get("extra_usage") or {})
        spend = ((util.get("utilization") or {}).get("spend") or {})
        age_h = (time.time() * 1000 - util.get("fetchedAtMs", 0)) / 3_600_000 if util.get("fetchedAtMs") else None
        if live_off:
            pass  # the live reading supersedes this older cache
        elif eu.get("is_enabled") or spend.get("enabled"):
            problems.append("extra usage (usage credits) is enabled on the account; turn it off at claude.ai/settings/usage")
        else:
            notes.append(f"extra usage not active (reason: {eu.get('disabled_reason')}; cache age "
                         f"{round(age_h, 1) if age_h is not None else '?'} h)")
        if (j.get("oauthAccount") or {}).get("hasExtraUsageEnabled"):
            notes.append("account flag hasExtraUsageEnabled=true, currently without credits; if credits are added, "
                         "work past plan limits could be billed. Turning it off at claude.ai/settings/usage is recommended")
    except Exception as e:
        problems.append(f"cannot read subscription state ({type(e).__name__}); billing unverified")
    return {"ok": not problems, "problems": problems, "notes": notes}


def child_env(main_alias: str | None = None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k.startswith("ANTHROPIC_"))}
    # keep the user's own subagent default (it does not override worker frontmatter)
    if os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL"):
        env["CLAUDE_CODE_SUBAGENT_MODEL"] = os.environ["CLAUDE_CODE_SUBAGENT_MODEL"]
    if main_alias:
        env["AMR_MAIN_MODEL"] = main_alias
    return env


def find_claude() -> str:
    """Locate the Claude Code CLI even when PATH is minimal (e.g. an MCP server started by the Desktop app)."""
    found = shutil.which("claude")
    if found:
        return found
    for cand in (Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".local" / "bin" / "claude.exe",
                 Path.home() / ".local" / "bin" / "claude"):
        if cand.exists():
            return str(cand)
    return "claude"


def claude_cmd() -> list:
    exe = os.environ.get("AMR_CLAUDE_BIN") or find_claude()  # AMR_CLAUDE_BIN: stand-in used by offline tests
    return [sys.executable, exe] if exe.endswith(".py") else [exe]


def worker_env() -> dict:
    env = child_env()
    env["AMR_INTERNAL"] = "1"
    # a configured advisorModel would silently add a second (often Opus) model to every AMR run
    env["CLAUDE_CODE_DISABLE_ADVISOR_TOOL"] = "1"
    return env


def workspace() -> Path:
    ws = ROUTER_DIR / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


# --------------------------------------------------------------------------- usage

def usage_view(refresh: bool = False, force: bool = False) -> dict:
    """The cached usage reading with its age. refresh=True probes (free, local command) if it is stale."""
    cfg = load_config()
    v = usage.view(usage.load(STATE_DIR), cfg)
    if force or (refresh and not v["known"]):
        cmd = claude_cmd() + ["-p", "--output-format", "stream-json", "--verbose", "--tools", "", "--strict-mcp-config",
                              "--no-session-persistence", "--max-budget-usd", "0.05"]
        _, problem = usage.probe(STATE_DIR, cmd, worker_env(), str(workspace()), cfg)
        v = usage.view(usage.load(STATE_DIR), cfg)
        v["problem"] = problem
    return v


def usage_gate(alias: str, reg: dict, essential: bool, refresh: bool = True) -> dict:
    m = reg["models"][alias]
    return usage.gate(usage_view(refresh=refresh), m["label"], m["tier"], essential, load_config())


def fmt_time(epoch) -> str:
    return _dt.datetime.fromtimestamp(epoch).strftime("%a %d %b %H:%M") if epoch else "unknown"


def usage_lines(v: dict) -> list[str]:
    if not v["windows"]:
        return ["usage: UNKNOWN (no reading yet)" + (f" - {v['problem']}" if v.get("problem") else "")]
    out = []
    for w in v["windows"]:
        label = {"session": "5-hour", "weekly_all": "weekly (all models)"}.get(w["kind"], f"weekly ({w.get('model') or w['kind']})")
        state = "live" if w["fresh"] else ("EXPIRED" if w["expired"] else "STALE")
        out.append(f"{label}: {w['percent']:g} % used, resets {fmt_time(w.get('resets_at'))} [{state}, {w['age_s']} s old]")
    eu = {True: "ON", False: "off", None: "unknown"}[v["extra_usage_enabled"]]
    out.append(f"usage credits (extra usage): {eu} | source: {v['source']}")
    return out


# --------------------------------------------------------------------------- one run

def kill_tree(p: subprocess.Popen):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        p.kill()
    except OSError:
        pass


def run_once(prompt: str, alias: str, cwd: str, cfg: dict, permission_mode: str | None = None, timeout: int = 1800,
             extra_args: list | None = None, should_cancel=None, on_progress=None) -> dict:
    cmd = claude_cmd() + ["-p", "--model", alias, "--output-format", "stream-json", "--verbose",
                          "--max-budget-usd", str(cfg["notional_budget_usd_per_launch"])]
    if permission_mode:
        if permission_mode in ("bypassPermissions",) or "dangerously" in permission_mode:
            raise ValueError("AMR never bypasses permissions")
        cmd += ["--permission-mode", permission_mode]
    cmd += list(extra_args or [])
    t0 = time.time()
    if INTERNAL_MARKER not in prompt:
        prompt = INTERNAL_MARKER + "\n" + prompt  # tells the hook and the dispatch mod to leave this run alone
    p = subprocess.Popen(cmd, cwd=cwd, env=worker_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines: queue.Queue = queue.Queue()
    err: list = []

    def feed():
        try:
            p.stdin.write(prompt)
            p.stdin.close()
        except (OSError, ValueError):
            pass

    def read_out():
        for line in p.stdout:
            lines.put(line)
        lines.put(None)

    threads = [threading.Thread(target=f, daemon=True) for f in (feed, read_out, lambda: err.append(p.stderr.read()))]
    for t in threads:
        t.start()
    out = {"rc": None, "latency_ms": 0, "init_model": None, "api_key_source": None, "model_usage": {}, "text": None,
           "is_error": True, "subtype": None, "stderr_tail": "", "rate_limit": None, "error_category": None}
    stopped = None
    while True:
        try:
            line = lines.get(timeout=0.25)
        except queue.Empty:
            line = ""
        if line is None:
            break
        if should_cancel and should_cancel():
            stopped = "cancelled"
        elif time.time() - t0 > timeout:
            stopped = "timeout"
        if line:
            try:
                e = json.loads(line)
            except ValueError:
                e = {}
            kind = e.get("type")
            if kind == "system" and e.get("subtype") == "init":
                out["init_model"], out["api_key_source"] = e.get("model"), e.get("apiKeySource")
                if on_progress:
                    on_progress({"phase": "model started", "model": e.get("model")})
            elif kind == "assistant":
                out["error_category"] = e.get("error") or out["error_category"]
                if on_progress:
                    on_progress({"phase": "model is answering", "model": out["init_model"]})
            elif kind == "rate_limit_event":
                out["rate_limit"] = e.get("rate_limit_info") or {}
                if out["rate_limit"].get("isUsingOverage"):
                    stopped = "overage"  # paid usage: stop at once
            elif kind == "result":
                out.update(text=e.get("result"), is_error=bool(e.get("is_error")), subtype=e.get("subtype"),
                           model_usage=e.get("modelUsage") or {}, notional_cost_usd=e.get("total_cost_usd"),
                           usage=e.get("usage") or {})
        if stopped:
            kill_tree(p)
            break
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        kill_tree(p)
    threads[2].join(timeout=2)
    for t, pipe in ((threads[1], p.stdout), (threads[2], p.stderr)):
        t.join(timeout=2)
        if not t.is_alive():
            pipe.close()
    out.update(rc=p.returncode, latency_ms=int((time.time() - t0) * 1000), stderr_tail="".join(err)[-300:])
    if stopped:
        reason = {"cancelled": "cancelled by you", "timeout": f"timed out after {timeout} s",
                  "overage": "stopped: Claude Code reported paid usage-credit consumption"}[stopped]
        out.update(rc=-1, text=reason, is_error=True, subtype=stopped)
    return out


def classify_result(r: dict) -> str:
    txt = (r.get("text") or "") + " " + (r.get("stderr_tail") or "")
    rl = r.get("rate_limit") or {}
    if r.get("subtype") == "cancelled":
        return "cancelled"
    if r.get("api_key_source") not in (None, "none") or r.get("subtype") == "overage" or rl.get("isUsingOverage") \
            or rl.get("errorCode") == "credits_required":
        return "billing_error"
    if r.get("is_error"):
        if BILLING_ERROR_RE.search(txt) or r.get("error_category") == "billing_error":
            return "billing_error"
        if rl.get("status") == "rejected" or r.get("error_category") == "rate_limit" or RATE_RE.search(txt):
            return "rate_limited"
        if AUTH_RE.search(txt) or r.get("error_category") == "authentication_failed":
            return "auth_error"
        if r.get("error_category") == "model_not_found" or MODEL_GONE_RE.search(txt):
            return "model_unavailable"
    if r.get("subtype") == "timeout":
        return "timeout"  # stop: a retry would double the wait and the usage
    if r.get("subtype") == "error_max_budget_usd":
        return "budget_cap"  # stop: escalating would only hit the same notional cap on a costlier model
    if r.get("is_error") or r.get("rc") != 0:
        return "error"
    if not (r.get("text") or "").strip():
        return "incomplete"
    return "success"


def actual_model_from(r: dict, requested_id: str) -> str | None:
    """The model that did the work, proven by Claude Code's own metadata."""
    keys = list((r.get("model_usage") or {}).keys())
    if r.get("init_model") and r["init_model"] in keys:
        return r["init_model"]
    if requested_id in keys:
        return requested_id
    return None


def cmd_run(args) -> int:
    cfg, reg = load_config(), load_registry()
    prompt = args.prompt
    c = classify(prompt)
    sel = select_model(c, reg, cfg)
    if args.model:
        if args.model not in reg["models"] or not eligible(reg["models"][args.model])[0]:
            print(f"Override '{args.model}' is not an eligible subscription model. Eligible: "
                  f"{[m for m in reg['models'] if eligible(reg['models'][m])[0]]}")
            return 2
        sel = {**sel, "selected": args.model, "selected_id": reg["models"][args.model]["resolved_id"],
               "selected_label": reg["models"][args.model]["label"], "reason": "explicit user override"}
    print(f"AMR | {sel.get('selected_label')} (launcher) | Difficulty {c['score']}/100 | confidence {c['confidence']} | {sel['action']}")
    print(f"     reason: {sel['reason']}")
    if sel["selected"] is None:
        return 2
    if sel["action"] == "require_human_authorization" and not args.authorized:
        print("     Risk flags " + ", ".join(c["risk_flags"]) + ". Re-run with --authorized only if you approve; "
              "AMR never performs consequential external actions on its own.")
        return 3
    g = billing_guard()
    for n in g["notes"]:
        print("     billing note: " + n)
    if not g["ok"]:
        print("     BLOCKED (fail closed): " + "; ".join(g["problems"]))
        return 4
    ug = usage_gate(sel["selected"], reg, essential=True)
    print(f"     usage: {ug['state']} - {ug['reason']}")
    if args.dry_run:
        print("     dry run: no model was called")
        return 0
    out = execute(prompt, c, sel, cfg, reg, args.cwd or os.getcwd(), check=args.check, essential=True,
                  permission_mode=args.permission_mode, mode="launcher_run", on_event=lambda m: print("     " + m))
    print(out["text"] or "")
    if out["status"] == "done":
        print(f"\nAMR | {out['label']} (verified launcher: {out['actual_model'] or 'unverified'}) | "
              f"Difficulty {c['score']}/100 | {out['latency_ms']} ms | task {out['task_id']}")
        return 0
    print(f"\nAMR stopped: {out['status']} - {out['reason']} (last result: {out['last_result']}; task {out['task_id']})")
    return 5


def execute(prompt: str, c: dict, sel: dict, cfg: dict, reg: dict, cwd: str, check: str | None = None,
            permission_mode: str | None = None, mode: str = "launcher_run", task_id: str | None = None,
            on_event=lambda m: None, timeout: int = 1800, extra_args: list | None = None, essential: bool = False,
            should_cancel=None, on_progress=None) -> dict:
    """Shared execution loop (CLI launcher and MCP delegation): run on the selected model, verify the model
    from Claude Code's own metadata, retry or escalate per next_action(), and log every attempt."""
    con = db()
    task_id = task_id or new_task_id(mode, prompt)
    model, attempts, escalations, retries = sel["selected"], 0, 0, 0
    trail, last = [], {"text": None, "actual_model": None, "latency_ms": 0, "last_result": None, "resume_at": None}

    def finish(status, reason, **extra):
        con.close()
        return {"task_id": task_id, "model": model, "label": reg["models"][model]["label"], "attempts": trail,
                "retries": retries, "escalations": escalations, "status": status, "reason": reason, **last, **extra}

    while True:
        if should_cancel and should_cancel():
            return finish("cancelled", "cancelled by you")
        ug = usage_gate(model, reg, essential and not trail)  # retries and escalations are never essential
        if not ug["allowed"]:
            log_event(con, task_id, "usage_block", f"{model}: {ug['state']}: {ug['reason']}")
            return finish("stop" if ug["state"] == "billing" else "blocked_usage", ug["reason"],
                          resume_at=ug["resume_at"])
        attempts += 1
        mid = reg["models"][model]["resolved_id"]
        r = run_once(prompt, model, cwd, cfg, permission_mode, timeout=timeout, extra_args=extra_args,
                     should_cancel=should_cancel, on_progress=on_progress)
        result = classify_result(r)
        if result == "success" and check:
            chk = subprocess.run(check, shell=True, cwd=cwd)
            result = "success" if chk.returncode == 0 else "failed_tests"
            log_event(con, task_id, "check", f"{check} -> rc {chk.returncode}")
        actual = actual_model_from(r, mid)
        if r.get("rate_limit"):
            usage.record_event(STATE_DIR, r["rate_limit"])
        for warning in modelwatch.observe(STATE_DIR, model, mid, r.get("init_model"), result):
            log_event(con, task_id, "model_drift", warning)
        others = [k for k in (r.get("model_usage") or {}) if k != actual]
        if others:
            log_event(con, task_id, "other_models", "also billed in this run: " + ", ".join(others))
        mu = (r.get("model_usage") or {}).get(actual or "", {})
        log_route(con, task_id=task_id, c=c, sel={**sel, "selected": model}, mode=mode,
                  evidence_type="verified_launcher" if actual else "launcher_flag", prompt=prompt,
                  actual_model=actual, latency_ms=r["latency_ms"],
                  usage={"input_tokens": mu.get("inputTokens"), "output_tokens": mu.get("outputTokens"),
                         "notional_cost_usd": r.get("notional_cost_usd")},
                  outcome="success" if result == "success" else result, retries=retries, escalations=escalations)
        trail.append({"model": model, "actual_model": actual, "result": result, "latency_ms": r["latency_ms"],
                      "other_models": others})
        resume = (r.get("rate_limit") or {}).get("resetsAt") if result == "rate_limited" else None
        last.update(text=r.get("text"), actual_model=actual, latency_ms=r["latency_ms"], last_result=result,
                    resume_at=resume)
        nxt = next_action({"model": model, "attempts_on_model": attempts, "escalations": escalations,
                           "result": result, "side_effects_possible": bool(permission_mode and permission_mode != "plan"),
                           "side_effects_checked": False}, reg, cfg)
        log_event(con, task_id, nxt["action"], f"{model}: {result}; {nxt.get('reason', '')}")
        if nxt["action"] == "done":
            return finish("done", "")
        if nxt["action"] == "retry":
            retries += 1
            on_event(f"retry on {model}: {result}")
            continue
        if nxt["action"] == "escalate":
            escalations += 1
            model, attempts = nxt["model"], 0
            on_event(f"escalate to {model}: {result}")
            continue
        return finish(nxt["action"], nxt.get("reason", ""))


def cmd_start(args) -> int:
    """Pre-dispatch routing for an interactive session: pick the model, then open Claude Code with --model."""
    cfg, reg = load_config(), load_registry()
    c = classify(args.prompt)
    sel = select_model(c, reg, cfg)
    if args.model:
        if args.model not in reg["models"] or not eligible(reg["models"][args.model])[0]:
            print(f"Override '{args.model}' is not an eligible subscription model.")
            return 2
        sel = {**sel, "selected": args.model, "selected_label": reg["models"][args.model]["label"],
               "reason": "explicit user override"}
    print(f"AMR | {sel.get('selected_label')} (launcher, chosen before dispatch) | Difficulty {c['score']}/100 | {sel['reason']}")
    if sel["selected"] is None:
        return 2
    g = billing_guard()
    if not g["ok"]:
        print("BLOCKED (fail closed): " + "; ".join(g["problems"]))
        return 4
    ug = usage_gate(sel["selected"], reg, essential=True)
    print(f"usage: {ug['state']} - {ug['reason']}")
    if not ug["allowed"]:
        return 4
    if args.dry_run:
        print("dry run: Claude Code was not started")
        return 0
    con = db()
    log_route(con, task_id=new_task_id("start", args.prompt), c=c, sel=sel, mode="launcher_start",
              evidence_type="launcher_flag", prompt=args.prompt)
    con.close()
    claude = shutil.which("claude") or "claude"
    return subprocess.call([claude, "--model", sel["selected"], args.prompt], env=child_env(sel["selected"]))


# --------------------------------------------------------------------------- policy versions & learning

def policy_snapshot(note: str) -> str:
    """Save the current config and scoring rules under a new id. An earlier snapshot is never overwritten
    (before 1.6.0 snapshots were keyed by config.policy_version alone, so each one replaced the last)."""
    cfg, rules = load_config(), load_rules()
    snap = json.dumps({"config": cfg, "rules": rules}, indent=2)
    base = f"{cfg['policy_version']}-rules{rules.get('version', '?')}-{_dt.datetime.now(_dt.timezone.utc):%Y%m%dT%H%M%SZ}"
    con = db()
    ver, n = base, 1
    while con.execute("SELECT 1 FROM policy_versions WHERE version=?", (ver,)).fetchone():
        n += 1
        ver = f"{base}-{n}"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    (BACKUP_DIR / f"policy-{ver}.json").write_text(snap, encoding="utf-8")
    con.execute("INSERT INTO policy_versions(version,ts,snapshot,note) VALUES(?,?,?,?)", (ver, now_iso(), snap, note))
    con.commit()
    con.close()
    return ver


def policy_list() -> list:
    con = db()
    rows = [dict(r) for r in con.execute("SELECT version, ts, note FROM policy_versions ORDER BY ts, rowid")]
    con.close()
    return rows


def _write_json(path: Path, data: dict):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def policy_rollback(version: str) -> bool:
    """Restore the config and scoring rules of a snapshot. The current ones are snapshotted first."""
    con = db()
    row = con.execute("SELECT snapshot FROM policy_versions WHERE version=?", (version,)).fetchone()
    if not row:
        con.close()
        return False
    snap = json.loads(row["snapshot"])
    Rules(snap["rules"])  # refuse a snapshot whose rules would not load
    safety = policy_snapshot(f"automatic: state before rollback to {version}")
    _write_json(ROUTER_DIR / "config.json", snap["config"])
    target = SKILL_DIR / "scoring-rules.json" if (SKILL_DIR / "scoring-rules.json").exists() else ROUTER_DIR / "scoring-rules.json"
    _write_json(target, snap["rules"])
    _RULES_CACHE.clear()
    log_event(con, None, "policy_rollback", f"{version} (previous state saved as {safety})")
    con.close()
    return True


def learn(con, min_samples: int = 20) -> dict:
    """Propose (never apply) policy changes from verified outcomes only."""
    rows = con.execute("""SELECT category, selected, COUNT(*) n,
        SUM(CASE WHEN outcome='success' THEN 1 ELSE 0 END) ok
        FROM routing WHERE evidence_type='verified_launcher' AND outcome IS NOT NULL
        GROUP BY category, selected""").fetchall()
    proposals = []
    for r in rows:
        rate = r["ok"] / r["n"] if r["n"] else 0
        if r["n"] >= min_samples and rate < 0.7:
            proposals.append({"category": r["category"], "model": r["selected"], "n": r["n"], "success_rate": round(rate, 2),
                              "proposal": "raise minimum tier for this category by one", "requires_user_approval": True})
        elif r["n"] >= min_samples and rate >= 0.95 and r["selected"] != "haiku":
            proposals.append({"category": r["category"], "model": r["selected"], "n": r["n"], "success_rate": round(rate, 2),
                              "proposal": "trial one tier lower on held-out fixtures before any change",
                              "requires_user_approval": True})
    out = {"generated": now_iso(), "basis": "verified launcher outcomes only", "min_samples": min_samples,
           "groups_seen": len(rows), "proposals": proposals}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "proposals.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- tests

def test_counts(output: str) -> dict:
    """Counts from unittest's summary. A skipped test did not run, so it is not counted as passed."""
    def num(pattern):
        found = re.findall(pattern, output)
        return int(found[-1]) if found else 0
    summary = output[output.rfind("\nRan "):]
    counts = {"total": num(r"Ran (\d+) tests? in "), "failures": 0, "errors": 0, "skipped": 0}
    for key in ("failures", "errors", "skipped"):
        found = re.search(rf"\b{key}=(\d+)", summary)
        counts[key] = int(found.group(1)) if found else 0
    counts["passed"] = max(0, counts["total"] - counts["failures"] - counts["errors"] - counts["skipped"])
    return counts


# --------------------------------------------------------------------------- doctor

def doctor() -> dict:
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "status": "PASS" if ok is True else ("WARN" if ok is None else "FAIL"), "detail": detail})

    try:
        r = get_rules()
        add("scoring rules load", True, f"version {r.version}")
    except Exception as e:
        add("scoring rules load", False, str(e))
    try:
        reg = load_registry()
        el = [m for m in reg["models"] if eligible(reg["models"][m])[0]]
        add("eligible subscription models", bool(el), ", ".join(el))
    except Exception as e:
        add("registry load", False, str(e))
    if os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL_FORCE"):
        add("CLAUDE_CODE_SUBAGENT_MODEL_FORCE", False, "set: every worker would be pinned to one model; unset it")
    else:
        add("CLAUDE_CODE_SUBAGENT_MODEL_FORCE not set", True)
    home = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".claude"
    try:
        s = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        hooks = json.dumps(s.get("hooks", {}).get("UserPromptSubmit", []))
        add("UserPromptSubmit hook installed", "model-router" in hooks and "router.py" in hooks)
        if s.get("env", {}).get("CLAUDE_CODE_SUBAGENT_MODEL_FORCE"):
            add("settings env SUBAGENT_MODEL_FORCE", False, "remove it, or worker frontmatter is ignored")
    except Exception as e:
        add("settings.json readable", False, str(e))
    for a in ("haiku-worker", "sonnet-worker", "opus-worker", "task-classifier", "quality-controller",
              "task-decomposer", "usage-optimizer", "learning-manager"):
        add(f"agent {a}", (home / "agents" / f"{a}.md").exists())
    add("fable-worker kept disabled", not (home / "agents" / "fable-worker.md").exists(),
        "Fable needs usage credits on this plan")
    add("skill adaptive-model-router", (home / "skills" / "adaptive-model-router" / "SKILL.md").exists())
    try:
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        roaming = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        cfgs = [p for p in list(local.glob("Claude-Data/claude_*/claude_desktop_config.json")) +
                [roaming / "Claude" / "claude_desktop_config.json"] if p.exists()]
        reg_ok = any("amr" in (json.loads(p.read_text(encoding="utf-8")).get("mcpServers") or {}) for p in cfgs)
        add("Claude Desktop MCP server 'amr' registered", reg_ok if cfgs else None,
            "takes effect after Claude Desktop is fully restarted" if reg_ok else "Claude Desktop config not found")
    except Exception as e:
        add("Claude Desktop MCP server 'amr' registered", None, str(e))
    try:
        add("AMR-001 in CLAUDE.md", "AMR-001" in (home / "CLAUDE.md").read_text(encoding="utf-8"))
    except Exception as e:
        add("AMR-001 in CLAUDE.md", False, str(e))
    try:
        enabled = json.loads((home / "settings.json").read_text(encoding="utf-8")).get("enabledPlugins") or {}
        on = enabled.get("amr-dispatch@amr-local")
        add("AMR-003 dispatch mod enabled", True if on else None,
            "turns are executed on the selected model" if on else
            "not enabled: Code sessions only get hook instructions; see README.md, installation step 5")
    except Exception as e:
        add("AMR-003 dispatch mod enabled", None, str(e))
    uv = usage_view()
    if usage.disabled_flag(STATE_DIR).exists():
        add("usage probe", False, f"switched off because /usage reached a model; after telling Claude, delete {usage.disabled_flag(STATE_DIR)}")
    add("usage reading (cached)", True if uv["known"] else None,
        " | ".join(usage_lines(uv)) if uv["known"] else "unknown or stale; run `amr usage` (Opus and delegations wait for a fresh figure)")
    try:
        adv = json.loads((home / "settings.json").read_text(encoding="utf-8")).get("advisorModel")
        if adv:
            add("advisor model", None, f"advisorModel '{adv}' is set: AMR-launched runs switch it off, but your own "
                                       "sessions and their worker agents also consume it")
    except Exception:
        pass
    odd = [f"{a}: {o.get('current')} (registry: {o.get('expected')})" for a, o in modelwatch.load(STATE_DIR).items()
           if o.get("drift") or o.get("wrong_family")]
    add("model registry drift", None if odd else True, "; ".join(odd) or "none observed")
    g = billing_guard()
    add("billing guard", g["ok"], "; ".join(g["problems"] + g["notes"]))
    add("paused", None if PAUSE_FLAG.exists() else True, "AMR is paused" if PAUSE_FLAG.exists() else "active")
    try:
        con = db()
        add("database", True, f"{con.execute('SELECT COUNT(*) FROM routing').fetchone()[0]} routing rows")
    except Exception as e:
        add("database", False, str(e))
    return {"version": VERSION, "checks": checks}


# --------------------------------------------------------------------------- CLI

def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="amr", description="AMR - Adaptive Model Router " + VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("classify", help="classify text and show the routing decision (no model call)")
    p.add_argument("prompt")
    p.add_argument("--log", action="store_true", help="record it as a simulated entry")
    p = sub.add_parser("hook", help="UserPromptSubmit hook entry point (reads JSON on stdin)")
    p.add_argument("--source", choices=["settings", "plugin"], default="settings")
    p = sub.add_parser("dispatch", help="used by the dispatch mod (JSON on stdin)")
    p.add_argument("verb", choices=["alive", "decide", "record", "efficiency"])
    p = sub.add_parser("efficiency", help="measured model switches and their cache cost (no savings estimate)")
    p.add_argument("--since", default="1970", help="ISO date, e.g. 2026-12-05")
    p.add_argument("--exclude", action="append", default=[], help="extra START/END ISO window to leave out")
    p.add_argument("--include-tests", action="store_true", help="do not apply the stored test windows")
    p.add_argument("--report", action="store_true", help="write a dated markdown report into measurements\\")
    p = sub.add_parser("usage", help="show subscription usage read live from Claude Code (free local command)")
    p.add_argument("--cached", action="store_true", help="do not refresh")
    sub.add_parser("jobs", help="list background jobs and start any that are due")
    p = sub.add_parser("cancel", help="cancel a background job")
    p.add_argument("task_id")
    p = sub.add_parser("run", help="headless launcher: choose model before dispatch, run claude -p, verify model")
    p.add_argument("prompt")
    p.add_argument("--model", choices=["haiku", "sonnet", "opus", "fable"])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--cwd")
    p.add_argument("--check", help="deterministic acceptance command, e.g. \"python -m pytest -q\"")
    p.add_argument("--permission-mode", choices=["default", "acceptEdits", "plan"])
    p.add_argument("--authorized", action="store_true", help="you approve a risk-flagged task")
    p = sub.add_parser("start", help="open interactive Claude Code on the routed model")
    p.add_argument("prompt")
    p.add_argument("--model", choices=["haiku", "sonnet", "opus", "fable"])
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("test", help="run the offline test suite in a separate process and record the result")
    sub.add_parser("status", help="health checks")
    sub.add_parser("doctor", help="same as status")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("stats")
    p = sub.add_parser("history")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("export")
    p.add_argument("--format", choices=["json", "csv"], default="json")
    p.add_argument("--out")
    p = sub.add_parser("purge", help="delete records older than the retention period")
    p.add_argument("--days", type=int)
    sub.add_parser("deletions", help="show the log of every deletion of routing records")
    p = sub.add_parser("delete-all", help="delete every routing record")
    p.add_argument("--yes", action="store_true")
    p = sub.add_parser("feedback")
    p.add_argument("task_id")
    p.add_argument("outcome", choices=["success", "failure", "partial"])
    p.add_argument("--note", default="")
    sub.add_parser("learn", help="propose (not apply) policy changes from verified outcomes")
    p = sub.add_parser("lab", help="prototypes, off unless switched on in config.json; they change nothing")
    p.add_argument("tool", choices=["decompose", "learn"])
    p.add_argument("text", nargs="?", default="")
    p = sub.add_parser("policy")
    p.add_argument("action", choices=["snapshot", "rollback", "list"])
    p.add_argument("version", nargs="?")
    p = sub.add_parser("dashboard", help="serve the local dashboard on 127.0.0.1")
    p.add_argument("--port", type=int)
    p.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "hook":
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode("utf-8")
        out = hook_main(raw.decode("utf-8-sig", errors="replace"), a.source)  # tolerate a BOM (Windows PowerShell 5.1 pipes add one)
        if out:
            sys.stdout.write(out)
        return 0
    if a.cmd == "dispatch":
        import dispatch
        sys.stdout.write(dispatch.run(a.verb, sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")))
        return 0
    if a.cmd == "classify":
        cfg, reg = load_config(), load_registry()
        c = classify(a.prompt)
        sel = select_model(c, reg, cfg)
        if a.log:
            log_route(db(), task_id=new_task_id("sim", a.prompt), c=c, sel=sel, mode="simulator",
                      evidence_type="simulated", prompt=a.prompt)
        print(json.dumps({"classification": c, "selection": sel}, indent=2, ensure_ascii=False))
        return 0
    if a.cmd == "efficiency":
        import dispatch
        e = dispatch.efficiency({"since": a.since, "exclude": [w.split("/", 1) for w in a.exclude],
                                 "include_tests": a.include_tests})
        print(json.dumps(e, indent=2))
        if a.report:
            print(f"report written: {dispatch.write_report(e)}")
        return 0
    if a.cmd == "usage":
        v = usage_view(force=not a.cached)
        print("\n".join(usage_lines(v)))
        if v.get("problem"):
            print("refresh problem: " + v["problem"])
        return 0 if v["known"] else 1
    if a.cmd in ("jobs", "cancel"):
        import jobs
        if a.cmd == "cancel":
            try:
                job = jobs.cancel(a.task_id)
            except ValueError:
                job = None
            print(f"{a.task_id}: {job['status']}" if job else "no such job")
            return 0 if job else 1
        jobs.pump()
        for j in jobs.listing():
            print(f"{j['task_id']} | {j['status']} | {j.get('surface')} | {j.get('model')} | {j.get('reason') or ''}")
        return 0
    if a.cmd == "run":
        return cmd_run(a)
    if a.cmd == "start":
        return cmd_start(a)
    if a.cmd == "test":
        env = {k: v for k, v in os.environ.items() if k not in ("AMR_HOME", "AMR_SKILL_DIR", "AMR_INTERNAL")}
        p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=str(_code_dir()),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        tail = p.stderr.strip().splitlines()
        status = {"ran_at": now_iso(), **test_counts(p.stderr),
                  "ok": p.returncode == 0, "kind": "offline (mocked; no model calls)"}
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "test-status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
        print("\n".join(tail[-15:]))
        print(json.dumps(status))
        return p.returncode
    if a.cmd in ("status", "doctor"):
        d = doctor()
        for ch in d["checks"]:
            print(f"[{ch['status']}] {ch['check']}" + (f" - {ch['detail']}" if ch["detail"] else ""))
        return 0 if all(ch["status"] != "FAIL" for ch in d["checks"]) else 1
    if a.cmd == "pause":
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        PAUSE_FLAG.write_text(now_iso(), encoding="utf-8")
        print("AMR paused: the hook adds nothing and logs nothing until `amr resume`.")
        return 0
    if a.cmd == "resume":
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
        print("AMR active.")
        return 0
    if a.cmd == "lab":
        import amr_lab
        if a.tool == "decompose":
            out = amr_lab.decompose(a.text, load_config(), load_registry())
        else:
            con = db()
            out = amr_lab.learn_dry_run(con, load_config())
            con.close()
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    con = db()
    if a.cmd == "stats":
        print(json.dumps(stats(con), indent=2))
    elif a.cmd == "history":
        for r in con.execute("SELECT ts,task_id,mode,evidence_type,category,score,selected,actual_model,outcome FROM routing ORDER BY id DESC LIMIT ?", (a.limit,)):
            print(" | ".join(str(r[k]) for k in r.keys()))
    elif a.cmd == "export":
        rows = [dict(r) for r in con.execute("SELECT * FROM routing ORDER BY id")]
        if a.format == "json":
            text = json.dumps(rows, indent=2)
        else:
            buf = io.StringIO()
            if rows:
                w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            text = buf.getvalue()
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"exported {len(rows)} rows to {a.out}")
        else:
            print(text)
    elif a.cmd == "purge":
        print(f"deleted {purge(con, a.days or load_config()['retention_days'], 'cli:purge')} rows")
    elif a.cmd == "deletions":
        print(DELETION_LOG.read_text(encoding="utf-8") if DELETION_LOG.exists() else "no deletions logged")
    elif a.cmd == "delete-all":
        if not a.yes:
            print("This deletes every AMR routing record. Re-run with --yes to confirm.")
            return 1
        n = delete_all(con, "cli:delete-all")
        print(f"deleted {n} rows (logged in {DELETION_LOG})")
    elif a.cmd == "feedback":
        n = con.execute("UPDATE routing SET feedback=?, outcome=COALESCE(outcome, ?) WHERE task_id=?",
                        (f"{a.outcome}: {a.note}"[:300], a.outcome, a.task_id)).rowcount
        con.commit()
        print(f"updated {n} rows")
    elif a.cmd == "learn":
        print(json.dumps(learn(con), indent=2))
    elif a.cmd == "policy":
        if a.action == "snapshot":
            print("saved policy " + policy_snapshot("manual snapshot"))
        elif a.action == "list":
            rows = policy_list()
            for r in rows:
                print(f"{r['version']} | {r['ts']} | {r['note']}")
            if not rows:
                print("no snapshots yet; create one with `amr policy snapshot`")
        else:
            done = bool(a.version) and policy_rollback(a.version)
            print("rolled back" if done else "unknown version")
            if not done:
                con.close()
                return 1
    elif a.cmd == "dashboard":
        sys.path.insert(0, str(_code_dir() / "dashboard"))
        import server  # noqa: E402
        cfg = load_config()
        server.serve(cfg["dashboard"]["host"], a.port or cfg["dashboard"]["port"], open_browser=not a.no_browser)
    return 0


if __name__ == "__main__":
    sys.modules.setdefault("router", sys.modules[__name__])
    sys.exit(main())
