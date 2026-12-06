"""Live subscription usage: read it, cache it, label its age, and gate model runs on it.

Two supported sources, both from Claude Code itself:
  usage_command     `/usage` sent on standard input to `claude -p`. A local command: no model turn and
                    no model usage (verified 2026-12-05: num_turns 0, empty modelUsage). Claude Code
                    attaches a structured `usage_report` (documented as experimental); the printed text
                    is the fallback.
  rate_limit_event  emitted in the stream-json output of every real run; free by-product.

Nothing here estimates a figure. A window that was not read recently, or whose reset time has passed,
is "unknown".
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import time
from pathlib import Path

from modelwatch import family

DEFAULTS = {"ttl_s": 300, "probe_timeout_s": 45,
            "session": {"restrict_at": 80, "stop_at": 95},
            "weekly": {"restrict_at": 85, "stop_at": 97}}
EVENT_KINDS = {"five_hour": "session", "seven_day": "weekly_all"}


def settings(cfg: dict) -> dict:
    u = cfg.get("usage") or {}
    return {k: ({**v, **u.get(k, {})} if isinstance(v, dict) else u.get(k, v)) for k, v in DEFAULTS.items()}


def _epoch(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------- parsing

def parse_probe(stdout: str, now: float | None = None) -> tuple[dict | None, str]:
    """Turn the stream-json output of a `/usage` run into a reading. Returns (reading, problem)."""
    now = now or time.time()
    report, text, result = None, "", None
    for line in stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "assistant":
            report = e.get("usage_report") or report
            for block in (e.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    text += block.get("text", "")
        elif e.get("type") == "result":
            result = e
    if result is None:
        return None, "no result from Claude Code"
    if result.get("num_turns") or result.get("modelUsage"):
        return None, "COSTLY: /usage reached a model; probing is switched off"
    windows, extra, source = [], None, "usage_command"
    limits = ((report or {}).get("rate_limits") or {}).get("limits")
    for row in limits or []:
        if not isinstance(row, dict) or not isinstance(row.get("percent"), (int, float)):
            continue
        model = (((row.get("scope") or {}).get("model") or {}).get("display_name"))
        windows.append({"kind": row.get("kind"), "model": model, "percent": row["percent"],
                        "resets_at": _epoch(row.get("resets_at")), "fetched_at": now})
    eu = ((report or {}).get("rate_limits") or {}).get("extra_usage")
    if isinstance(eu, dict):
        extra = bool(eu.get("is_enabled"))
    if not windows:  # text fallback: reset times are not parsed from prose
        source = "usage_text"
        for label, pct in re.findall(r"Current (session|week \([^)]*\)): (\d+)% used", text):
            if label == "session":
                kind, model = "session", None
            elif "all models" in label:
                kind, model = "weekly_all", None
            else:
                kind, model = "weekly_scoped", label[label.index("(") + 1:-1]
            windows.append({"kind": kind, "model": model, "percent": int(pct), "resets_at": None, "fetched_at": now})
    if not windows:
        return None, "Claude Code returned no plan usage figures"
    return {"source": source, "fetched_at": now, "windows": windows, "extra_usage_enabled": extra}, ""


def merge_event(reading: dict | None, info: dict, now: float | None = None) -> dict | None:
    """Fold a rate_limit_event into the cached reading."""
    now = now or time.time()
    reading = reading or {"source": None, "fetched_at": 0, "windows": [], "extra_usage_enabled": None}
    fresh = []
    for name, w in (info.get("unifiedWindows") or {}).items():
        if name in EVENT_KINDS and isinstance(w.get("utilization"), (int, float)):
            fresh.append({"kind": EVENT_KINDS[name], "model": None, "percent": round(w["utilization"] * 100, 1),
                          "resets_at": _epoch(w.get("resetsAt")), "fetched_at": now})
    if info.get("status") == "rejected":
        kind = EVENT_KINDS.get(info.get("rateLimitType"), "session")
        fresh = [w for w in fresh if w["kind"] != kind] + [
            {"kind": kind, "model": None, "percent": 100, "resets_at": _epoch(info.get("resetsAt")), "fetched_at": now}]
    if not fresh and "isUsingOverage" not in info:
        return reading if reading["windows"] else None
    kinds = {w["kind"] for w in fresh}
    reading["windows"] = fresh + [w for w in reading["windows"] if w["kind"] not in kinds]
    if fresh:
        reading.update(source="rate_limit_event", fetched_at=now)
    if info.get("isUsingOverage"):
        reading["extra_usage_enabled"] = True
    return reading


# --------------------------------------------------------------------------- cache

def _path(state: Path) -> Path:
    return state / "usage.json"


def load(state: Path) -> dict | None:
    try:
        return json.loads(_path(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(state: Path, reading: dict):
    state.mkdir(parents=True, exist_ok=True)
    tmp = _path(state).with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(reading), encoding="utf-8")
    os.replace(tmp, _path(state))


def record_event(state: Path, info: dict):
    reading = merge_event(load(state), info)
    if reading:
        save(state, reading)


def disabled_flag(state: Path) -> Path:
    return state / "usage-probe-disabled"


def probe(state: Path, cmd: list, env: dict, cwd: str, cfg: dict) -> tuple[dict | None, str]:
    """Run `/usage` once. The command text goes through standard input, never argv: a shell such as
    Git Bash rewrites an argument that starts with '/' into a file path, which becomes a real prompt."""
    if disabled_flag(state).exists():
        return None, "usage probe switched off: " + disabled_flag(state).read_text(encoding="utf-8")
    if os.environ.get("AMR_USAGE_PROBE") == "0":
        return None, "usage probe disabled by AMR_USAGE_PROBE=0"
    try:
        p = subprocess.run(cmd, input="/usage", capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, cwd=cwd, timeout=settings(cfg)["probe_timeout_s"],
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"usage probe failed: {type(e).__name__}"
    reading, problem = parse_probe(p.stdout)
    if problem.startswith("COSTLY"):
        state.mkdir(parents=True, exist_ok=True)
        disabled_flag(state).write_text(problem, encoding="utf-8")
    if reading:
        save(state, reading)
    return reading, problem


# --------------------------------------------------------------------------- view and gate

def view(reading: dict | None, cfg: dict, now: float | None = None) -> dict:
    """The reading with each window's age and freshness. `known` needs fresh session and weekly figures."""
    now = now or time.time()
    ttl = settings(cfg)["ttl_s"]
    windows = []
    for w in (reading or {}).get("windows", []):
        age = now - w.get("fetched_at", 0)
        expired = w.get("resets_at") is not None and w["resets_at"] <= now
        windows.append({**w, "age_s": int(age), "fresh": age <= ttl and not expired, "expired": expired})
    have = {w["kind"] for w in windows if w["fresh"]}
    return {"known": {"session", "weekly_all"} <= have, "windows": windows,
            "source": (reading or {}).get("source"), "fetched_at": (reading or {}).get("fetched_at"),
            "age_s": int(now - reading["fetched_at"]) if reading and reading.get("fetched_at") else None,
            "extra_usage_enabled": (reading or {}).get("extra_usage_enabled"), "ttl_s": ttl}


def gate(v: dict, model_label: str, tier: int, essential: bool, cfg: dict) -> dict:
    """May AMR start a run on this model now?

    essential = a run the user started directly. Delegations, retries and escalations are nonessential.
    At stop_at nothing runs. At restrict_at, or when usage is unknown, Opus-tier and nonessential runs
    are blocked."""
    s = settings(cfg)
    if v.get("extra_usage_enabled"):
        return {"allowed": False, "state": "billing", "resume_at": None,
                "reason": "usage credits (extra usage) are switched on: turn them off at claude.ai/settings/usage"}
    stop, restrict = [], []
    for w in v["windows"]:
        scoped = family(w.get("model"))  # match by family: the server's display name wording is not fixed
        if scoped and scoped != family(model_label):
            continue
        group = s["session"] if w["kind"] == "session" else s["weekly"]
        # use within a window only rises, so an older high figure still counts until the window resets
        if w["expired"] or (not w["fresh"] and w["percent"] < group["restrict_at"]):
            continue
        name = "5-hour" if w["kind"] == "session" else ("weekly " + (w.get("model") or "all models"))
        item = (f"{name} window at {w['percent']:g}%", w.get("resets_at"))
        if w["percent"] >= group["stop_at"]:
            stop.append(item)
        elif w["percent"] >= group["restrict_at"]:
            restrict.append(item)

    def blocked(state, why, items):
        resets = [r for _, r in items if r]
        return {"allowed": False, "state": state, "reason": why,
                "resume_at": max(resets) if resets and len(resets) == len(items) else None}

    if stop:
        return blocked("exhausted", "; ".join(t for t, _ in stop) + ": nothing is started this close to the limit", stop)
    costly = tier >= 3 or not essential
    kind = "an Opus-tier" if tier >= 3 else "a nonessential"
    if restrict and costly:
        return blocked("restricted", "; ".join(t for t, _ in restrict) + f": {kind} run is held back", restrict)
    if not v["known"]:
        if costly:
            return blocked("unknown", f"current usage is unknown (no fresh reading): {kind} run is held back", [])
        return {"allowed": True, "state": "unknown", "resume_at": None,
                "reason": "current usage is unknown; allowed because you started this run yourself"}
    return {"allowed": True, "state": "restricted" if restrict else "ok", "resume_at": None,
            "reason": "; ".join(t for t, _ in restrict) or "usage below the limits"}
