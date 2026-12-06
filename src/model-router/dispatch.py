"""AMR-003 dispatch: decide which model executes a Claude Code turn, and record what really ran.

Used by the amr-dispatch mod (src/mod). The mod sends each request of a turn to the chosen model
(`turn.step`), so the choice is executed, not recommended. This module holds all the logic so that it
can be tested offline; the mod only carries messages.

Verbs (JSON on stdin, JSON on stdout): alive, decide, record, efficiency.

v1.6.0: only typed words can name a model; a failed routed request is recorded as a fallback or failure;
`efficiency` leaves out stored test windows, counts failures, fallbacks and advisor calls, and can write
a dated report.

v1.5.0 (audit P0 fixes):
- the model and context size of each session are kept on disk, so the long-conversation guard
  survives an app restart; a long conversation whose earlier model is unknown keeps its own model;
- `decide` returns a context note the mod attaches to the prompt: it tells the answering model which
  model it really is and gives it the opening line to print, so models stop naming the session model;
- hand-back messages from sub-agents and other sessions keep the previous model instead of being
  scored as a new request;
- `efficiency` measures model switches and their cache cost from the log (no estimate of savings).
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import time
from pathlib import Path

import modelwatch
import router
from amr_core import split_pasted

DEFAULTS = {"enabled": True, "max_context_for_downswitch": 120_000, "alive_hours": 24, "identity_note": True,
            "cache_ttl_s": 3600}  # prompt cache lifetime observed on this subscription (1-hour cache writes)
# turns Claude Code starts by itself carry a tag, not a request typed by the user; hand-backs from a
# sub-agent or another session are reports, not new requests
SYSTEM_TURN_RE = re.compile(r"^\s*(?:<(?:task-notification|side-sessions-event|ci-monitor-event|agent-message)\b"
                            r"|Another Claude session sent a message:)", re.I)
# Claude Desktop puts <system-reminder> blocks inside the user's own message (for example the "No folder" note on
# the first message of a session); they are removed before scoring, and the user's words after them are kept
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S | re.I)


def user_words(text: str) -> str:
    """The part of a prompt the user typed: '' for a turn Claude Code started itself."""
    if SYSTEM_TURN_RE.match(text or ""):
        return ""
    return REMINDER_RE.sub(" ", text or "").strip()
def request_words(text: str) -> str:
    """The words that can instruct AMR: what was typed outside paste blocks, or the paste itself
    when nothing was typed (it is then the request). The same rule as the classifier."""
    return split_pasted(text)[0]


# "carry on" replies continue whatever was running; declines and thanks do not
APPROVAL_RE = re.compile(r"^\W*(?:ok(?:ay)?|yes|yep|sure|sounds good|fine(?: by me)?|go(?: ahead)?|do it|continue|proceed|"
                         r"ja|doe maar|prima|akkoord)(?:[\s,.!]+(?:please|thanks|go ahead|do it|graag))?\W*$", re.I)
ASKED_RE = re.compile(r"\b(?:use|with|gebruik|run (?:this )?on)\s+(?:claude\s+)?(haiku|sonnet|opus)\b", re.I)
EXPLAIN = {"executed": "Executed and verified", "direct": "Direct execution, verified",
           "fallback": "Fallback activated", "unverified": "Execution unverified", "failed": "Failed",
           "kept": "Session model kept (long conversation), verified"}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("dispatch") or {})}


def alive_path(session: str):
    return router.STATE_DIR / "mod" / router.private_hash(session)


def turn_state_path(session: str):
    return router.STATE_DIR / "turns" / (router.private_hash(session) + ".json")


def load_turn_state(session: str) -> dict:
    try:
        return json.loads(turn_state_path(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_turn_state(session: str, state: dict):
    p = turn_state_path(session)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(p)


def mod_active(session: str, cfg: dict) -> bool:
    """True while the dispatch mod runs in this session (the settings hook then stays silent)."""
    s = settings(cfg)
    p = alive_path(session)
    return bool(s["enabled"] and p.exists() and time.time() - p.stat().st_mtime < s["alive_hours"] * 3600)


def alive(payload: dict) -> dict:
    p = alive_path(str(payload.get("session") or "no-session"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(router.now_iso(), encoding="utf-8")
    return {"ok": True}


def _off(reason: str) -> dict:
    return {"active": False, "reason": reason}


def identity_note(label: str | None, model: str | None, score: int, keep: bool) -> tuple[str, str]:
    """The opening line the answering model prints, and the note that tells it who it really is."""
    if keep:
        line = f"AMR | session model kept | Difficulty {score}/100 | Executing"
        who = ("AMR kept this session's own model for this turn (long conversation; switching would re-read it "
               "in full).")
    else:
        line = f"AMR | {label} | Difficulty {score}/100 | Executing"
        who = (f"This reply is being generated by {label} ({model}), selected by AMR. Any statement elsewhere that "
               f"you are a different model describes the session's default model, not you in this turn; if you "
               f"mention which model you are, say {label}.")
    note = (f"[AMR dispatch note, written by the AMR mod, not by the user] {who} Start your reply with exactly this "
            f"line: `{line}` and do not write any other AMR line; AMR adds a verified line after your reply. Do not "
            f"hand this turn to another model or worker agent merely to change model.")
    return line, note


def decide(payload: dict) -> dict:
    cfg = router.load_config()
    s = settings(cfg)
    if router.PAUSE_FLAG.exists():
        return _off("AMR is paused")
    if not s["enabled"]:
        return _off("dispatch is switched off in config.json")
    text = payload.get("text") or ""
    if text.lstrip().startswith("/"):
        return _off("a slash command: Claude Code handles it")
    if router.INTERNAL_MARKER in text:
        return _off("a run AMR itself started; its model is already chosen")
    session = str(payload.get("session") or "no-session")
    alive(payload)
    registry = router.load_registry()
    stored = load_turn_state(session)
    sp = router._session_state_path(session)
    prev = None
    try:
        prev = json.loads(sp.read_text(encoding="utf-8"))
        if time.time() - prev.get("t", 0) > cfg["hook"]["followup_memory_minutes"] * 60:
            prev = None
    except (OSError, ValueError):
        pass
    text = user_words(text)
    # what the conversation already holds: the mod's own count, the count stored on disk by earlier
    # turns (it survives a restart), or the mod's estimate from the transcript
    tokens = max(int(payload.get("context_tokens") or 0), int(stored.get("tokens") or 0),
                 int(payload.get("estimated_tokens") or 0))
    current = modelwatch.family(payload.get("previous_model") or stored.get("model"))
    carry_on = bool(prev and prev.get("selected") and APPROVAL_RE.match(text))
    if not text.strip() or carry_on:  # a continuation turn or an approval without a typed prompt keeps the last model
        last = (prev or {}).get("selected") or (current if current in registry["models"] else None)
        if not last:
            return _off("nothing to classify")
        c = {"score": (prev or {}).get("score", 0), "category": (prev or {}).get("category", "general"),
             "confidence": (prev or {}).get("confidence", 0.5)}
        sel = {"selected": last, "candidates": [],
               "reason": "approval keeps the previous model" if carry_on else "continuation keeps the previous model"}
    else:
        c = router.classify(text, {"previous": prev})
        need = {"context_tokens": tokens}
        sel = router.select_model(c, registry, cfg, requirements=need)
        before = (prev or {}).get("selected")
        if before in registry["models"] and sel.get("selected"):
            steadied = router.select_model(c, registry, cfg, previous_selected=before, requirements=need)
            # when AMR executes, hysteresis may only keep a stronger model, never hold an upgrade back
            if registry["models"][steadied["selected"]]["tier"] > registry["models"][sel["selected"]]["tier"]:
                sel = steadied
        asked = ASKED_RE.search(request_words(text))
        if asked and router.eligible(registry["models"][asked.group(1).lower()])[0]:
            sel = {**sel, "selected": asked.group(1).lower(), "reason": "you named the model in your request"}
    alias = sel.get("selected")
    if not alias:
        return _off(sel.get("reason") or "no eligible model")
    reason = sel.get("reason") or ""
    asked_model = bool(text and ASKED_RE.search(request_words(text)))
    # Switching model re-reads the whole conversation without cache. Moving down in a long
    # conversation therefore costs more than it saves; moving up for quality is always allowed.
    guarded = keep = False
    limit = s["max_context_for_downswitch"]
    now = time.time()
    # after a longer pause no cache is left on any model: staying costs a full re-read too, so no guard
    cold = bool(stored.get("t")) and now - stored["t"] > s["cache_ttl_s"]
    if tokens > limit and not asked_model:
        if current in registry["models"] and router.eligible(registry["models"][current])[0]:
            # a lower model is cheap to return to only if it answered recently and little was added since
            seen = (stored.get("seen") or {}).get(alias)
            still_cached = bool(seen) and now - seen["t"] <= s["cache_ttl_s"] and tokens - seen["tokens"] <= limit
            if not cold and not still_cached and registry["models"][alias]["tier"] < registry["models"][current]["tier"]:
                reason += f"; kept {current}: conversation of {tokens} tokens is too large to re-read on a lower model"
                alias, guarded = current, True
        else:
            # long conversation, earlier model unknown (first AMR turn in it): never switch blindly
            reason += f"; kept the session model: conversation of about {tokens} tokens, earlier model unknown"
            keep = True
    m = registry["models"][alias]
    task_id = router.new_task_id("turn", session, router.private_hash(text))
    if text.strip() and not carry_on:
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"t": time.time(), "prompt_hash": router.private_hash(text), "task_id": task_id,
                                  "levels": c["levels"], "category": c["category"], "confidence": c["confidence"],
                                  "score": c["score"], "risk_flags": c["risk_flags"], "routine": c.get("routine", True),
                                  "deep": c.get("deep", False), "selected": alias}), encoding="utf-8")
    out = {"active": True, "alias": None if keep else alias, "model": None if keep else m["resolved_id"],
           "label": "session model" if keep else m["label"], "score": c["score"], "confidence": c["confidence"],
           "category": c["category"], "reason": reason[:300], "guarded": guarded, "keep": keep, "task_id": task_id}
    if s["identity_note"]:
        out["line"], out["context"] = identity_note(out["label"], out["model"], c["score"], keep)
    return out


def record(payload: dict) -> dict:
    """Compare what was asked for with the model the API says answered, log it, and word the indicator."""
    d = payload.get("decision") or {}
    if not d.get("active"):
        return {"text": ""}
    steps = [x for x in (payload.get("steps") or []) if isinstance(x, dict)]
    answered = [x.get("model") for x in steps if x.get("model")]
    started_on = payload.get("session_model")
    keep = bool(d.get("keep"))
    target = modelwatch.family(started_on) if keep else d.get("alias")
    same = bool(answered) and all(modelwatch.family(a) == target for a in answered)
    why = str(payload.get("fallback_reason") or "")[:200]  # the mod retried on the session's model
    if payload.get("aborted") or payload.get("retry_failed") or (why and not answered):
        status = "failed"
    elif not answered:
        status = "unverified"
    elif why or not same:
        status = "fallback"
    elif keep:
        status = "kept"
    elif modelwatch.family(started_on) == d["alias"]:
        status = "direct"
    else:
        status = "executed"
    actual = ", ".join(dict.fromkeys(answered)) or None
    reg = router.load_registry()
    shown = d.get("label") or "?"
    if answered and (status in ("fallback", "kept")):
        fam = modelwatch.family(answered[-1])
        shown = reg["models"].get(fam, {}).get("label", answered[-1])
    agent = bool(payload.get("agent"))
    advisor = sum(int(x.get("advisor") or 0) for x in steps)
    text = f"AMR | {shown} | Difficulty {d['score']}/100 | {EXPLAIN[status]}"
    if status == "fallback":
        text += f" (chosen: {d.get('label')}{'; its request failed' if why else ''})"
    elif status == "failed" and why:
        text += " (the selected model's request failed, and so did the retry on the session model)"
    if d.get("guarded"):
        text += " (kept to avoid re-reading a long conversation)"
    if advisor:
        text += " + advisor model also consulted"
    total = {k: sum(int(x.get(k) or 0) for x in steps) for k in ("input", "output", "cache_read", "cache_creation")}
    if answered and not agent:
        last = steps[-1]
        size = sum(int(last.get(k) or 0) for k in ("input", "output", "cache_read", "cache_creation"))
        session = str(payload.get("session") or "no-session")
        seen = load_turn_state(session).get("seen") or {}
        now = time.time()
        seen[modelwatch.family(answered[-1])] = {"tokens": size, "t": now}
        save_turn_state(session, {"model": answered[-1], "tokens": size, "t": now, "seen": seen})
    con = router.db()
    router.log_route(con, task_id=d["task_id"], mode="code_dispatch_agent" if agent else "code_dispatch",
                     evidence_type="verified_turn" if answered else "unverified_turn",
                     c={"category": d.get("category"), "levels": None, "score": d["score"],
                        "confidence": d.get("confidence"), "rules_version": router.get_rules().version, "risk_flags": []},
                     sel={"selected": target or d.get("alias"), "reason": d.get("reason"), "action": "dispatch", "candidates": []},
                     session=payload.get("session"), actual_model=actual, latency_ms=payload.get("duration_ms"),
                     usage={"input_tokens": total["input"], "output_tokens": total["output"]},
                     outcome="success" if status in ("executed", "direct", "kept") else status,
                     verification={"advisor_calls": advisor, "status": status, "session_model": started_on,
                                   "steps": len(steps), **({"fallback_reason": why} if why else {}),
                                   **({"fallback_note_sent": int(payload.get("fallback_notes") or 0)} if why else {}), **total})
    con.close()
    return {"text": "" if agent else text, "status": status}


# --------------------------------------------------------------------------- efficiency

def windows_path():
    return router.STATE_DIR / "test-windows.json"


def utc(stamp: str) -> str:
    """A window bound in the database's own format, because rows are compared as text."""
    t = _dt.datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    t = t.replace(tzinfo=_dt.timezone.utc) if t.tzinfo is None else t.astimezone(_dt.timezone.utc)
    return t.isoformat(timespec="seconds")


def load_windows() -> list:
    """Periods of test traffic that efficiency figures leave out. The list is kept in state\\ so that it
    persists and can be edited; when missing it is created from test-windows.seed.json, if there is one."""
    p = windows_path()
    if not p.exists():
        seed = Path(__file__).resolve().parent / "test-windows.seed.json"
        text = seed.read_text(encoding="utf-8") if seed.is_file() else '{"windows": []}'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return json.loads(p.read_text(encoding="utf-8")).get("windows", [])


def efficiency(payload: dict) -> dict:
    """Measured figures from the log: turns per model, model switches and the cache they wrote, failures,
    fallbacks and advisor calls.

    No saving is estimated: the plan reports usage only in whole percent, so a saving per turn cannot be
    observed. A switch is a turn whose answering model differs from the previous turn of the same session, or for a
    session's first routed turn, from the model the session started on."""
    since = payload.get("since") or "1970"
    stored = [] if payload.get("include_tests") else load_windows()
    windows = [(utc(w["start"]), utc(w["end"])) for w in stored]
    windows += [(utc(a), utc(b)) for a, b in (payload.get("exclude") or [])]
    con = router.db()
    rows = con.execute("SELECT ts, mode, session_hash, actual_model, verification FROM routing "
                       "WHERE mode IN ('code_dispatch','code_dispatch_agent') AND ts >= ? ORDER BY id", (since,)).fetchall()
    con.close()
    per_model, last_by_session = {}, {}
    statuses = {"failed": 0, "fallback": 0, "unverified": 0}
    switches = switch_cache = same_cache = same_turns = advisor = excluded = subagents = 0
    for ts, mode, sess, actual, ver in rows:
        if any(a <= ts < b for a, b in windows):
            excluded += 1
            continue
        v = json.loads(ver or "{}")
        advisor += int(v.get("advisor_calls") or 0)
        if v.get("status") in statuses:
            statuses[v["status"]] += 1
        if mode != "code_dispatch":
            subagents += 1
            continue
        if not actual:
            continue
        fam = modelwatch.family(actual.split(",")[-1].strip())
        m = per_model.setdefault(fam, {"turns": 0, "output": 0, "cache_creation": 0, "cache_read": 0})
        m["turns"] += 1
        for k in ("output", "cache_creation", "cache_read"):
            m[k] += int(v.get(k) or 0)
        # the first routed turn of a session is compared with the model the session started on
        before = last_by_session.get(sess) or modelwatch.family(v.get("session_model")) or None
        if before is not None and before != fam:
            switches += 1
            switch_cache += int(v.get("cache_creation") or 0)
        elif before is not None:
            same_turns += 1
            same_cache += int(v.get("cache_creation") or 0)
        last_by_session[sess] = fam
    return {"since": since, "turns": sum(m["turns"] for m in per_model.values()), "sessions": len(last_by_session),
            "subagent_runs": subagents, "per_model": per_model, "switches": switches,
            "cache_written_on_switch_turns": switch_cache, "same_model_turns": same_turns,
            "cache_written_on_same_model_turns": same_cache,
            "mean_cache_written_per_switch": round(switch_cache / switches) if switches else None,
            "mean_cache_written_per_same_model_turn": round(same_cache / same_turns) if same_turns else None,
            "failures": statuses["failed"], "fallbacks": statuses["fallback"], "unverified": statuses["unverified"],
            "advisor_calls": advisor, "excluded_rows": excluded, "windows": [list(w) for w in windows],
            "note": "measured from the log; savings are not estimated"}


def measurements_dir() -> Path:
    """The project's measurements folder: next to the source the installer recorded, else beside this code."""
    here = Path(__file__).resolve().parent
    try:
        return Path(json.loads((here / "source.json").read_text(encoding="utf-8"))["src"]).parent / "measurements"
    except (OSError, ValueError, KeyError):
        if (here.parent / "claude-md").is_dir():  # running from the source folder
            return here.parent.parent / "measurements"
    return router.ROUTER_DIR / "measurements"


def write_report(e: dict, folder: Path | None = None) -> Path:
    folder = folder or measurements_dir()
    folder.mkdir(parents=True, exist_ok=True)
    now = _dt.datetime.now(_dt.timezone.utc)
    path = folder / f"efficiency-{now:%Y-%m-%d}.md"
    if path.exists():
        path = folder / f"efficiency-{now:%Y-%m-%d-%H%M%S}.md"
    dash = lambda v: "no data" if v is None else v
    lines = [f"# AMR efficiency report, {now:%Y-%m-%d %H:%M} UTC", "",
             f"Rows counted from {e['since']}. Measured from the local log; no saving is estimated.", "",
             "## Turns per answering model", "", "| Model | Turns | Output tokens | Cache written | Cache read |",
             "|---|---|---|---|---|"]
    lines += [f"| {k} | {m['turns']} | {m['output']} | {m['cache_creation']} | {m['cache_read']} |"
              for k, m in sorted(e["per_model"].items())] or ["| no routed turns | 0 | 0 | 0 | 0 |"]
    lines += ["", "## Switches and cache", "", "| Measure | Value |", "|---|---|",
              f"| Main-conversation turns | {e['turns']} |", f"| Sessions | {e['sessions']} |",
              f"| Subagent runs | {e['subagent_runs']} |", f"| Model switches | {e['switches']} |",
              f"| Cache written on switch turns | {e['cache_written_on_switch_turns']} |",
              f"| Mean cache written per switch | {dash(e['mean_cache_written_per_switch'])} |",
              f"| Same-model turns | {e['same_model_turns']} |",
              f"| Cache written on same-model turns | {e['cache_written_on_same_model_turns']} |",
              f"| Mean cache written per same-model turn | {dash(e['mean_cache_written_per_same_model_turn'])} |",
              "", "## Reliability", "", "| Measure | Value |", "|---|---|",
              f"| Failed turns | {e['failures']} |", f"| Fallbacks | {e['fallbacks']} |",
              f"| Unverified turns | {e['unverified']} |", f"| Advisor calls | {e['advisor_calls']} |",
              "", "## Excluded test windows", "", f"Rows left out: {e['excluded_rows']}.", ""]
    lines += [f"- {a} to {b}" for a, b in e["windows"]] or ["- none"]
    lines += ["", "## Limits", "",
              "- A verified turn proves which model answered, not that the answer was correct.",
              "- Cache written on a switch turn is not the cost of switching alone: the turn also adds new content.",
              "- Without a comparable week without routing, these figures cannot show a saving.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


VERBS = {"alive": alive, "decide": decide, "record": record, "efficiency": efficiency}


def run(verb: str, raw: str) -> str:
    """Never raises: a router fault must leave the session working on its own model."""
    try:
        payload = json.loads(raw.lstrip("﻿") or "{}")
        return json.dumps(VERBS[verb](payload))
    except Exception as e:
        router._hook_error(e)
        return json.dumps({"active": False, "reason": f"AMR error: {type(e).__name__}", "text": ""})
