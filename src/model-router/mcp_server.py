#!/usr/bin/env python3
"""AMR MCP server (stdio, standard library only).

Brings AMR into surfaces that read MCP servers, such as Claude Desktop Chat, by reusing the same
router.py engine, config.json, model-registry.json, scoring rules and performance.db. Nothing
here is a separate system.

Tools
  amr_route     score a request (0-100) and recommend a model. A RECOMMENDATION: it cannot
                switch the model of the conversation that calls it.
  amr_delegate  run a self-contained work unit on the selected model through the Claude Code
                CLI on the Pro subscription (claude -p --model ...). GENUINE delegation: the
                model is verified from Claude Code's own metadata, with retry/escalation.
  amr_record    record the outcome of a routed task (feedback for learning)
  amr_status    health, eligible models, paused state

Protocol: supports the modern stateless era (server/discover, 2026-07-28) and the legacy
initialize handshake (2024-11-05 ... 2025-11-25). Logs go to stderr only; stdout carries
JSON-RPC.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import router  # noqa: E402
import jobs  # noqa: E402

SERVER_INFO = {"name": "amr", "title": "AMR - Adaptive Model Router", "version": router.VERSION}
MODERN = ["2026-07-28"]
LEGACY = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
SURFACES = ["chat", "cowork", "code", "project", "other"]

INSTRUCTIONS = (
    "AMR (Adaptive Model Router) rule AMR-001. Before substantively answering any non-trivial request, call "
    "amr_route with the user's own words (not pasted material), a one-line summary of relevant earlier context for "
    "follow-ups, and your own model name as current_model. Show the returned indicator line at the top of your "
    "answer, then follow its next_step exactly: 'answer_yourself' means answer normally; 'delegate_up' means the "
    "request needs a stronger model than yours, so if it is a self-contained text task (analysis, drafting, code, "
    "translation, reasoning) call amr_delegate; if it returns status running, call amr_result with its task_id until it is done (never start it again); present the result with the verified model it reports, and if it "
    "needs your own tools (web search, files, connectors) answer yourself and say a stronger model is recommended. "
    "A delegate_down result is handled exactly like delegate_up: call amr_delegate with model set to recommended_alias. Do not redo the worker's work. "
    "amr_route never changes this conversation's model; never say the conversation switched model. If the result "
    "contains everyday_model_tip, mention it once per conversation in one line. Skip AMR for greetings and trivial "
    "replies. Never delegate tasks that need the user's accounts, files, payments, publishing or other external actions."
)

TOOLS = [
    {
        "name": "amr_route",
        "title": "AMR: score and route a request",
        "description": ("Score the user's request on AMR's 8 weighted dimensions (0-100), identify reasoning, "
                        "technical and creative requirements, and recommend the least resource-intensive eligible "
                        "model (Haiku 5.5, Sonnet 5.5, Opus 5.5; Fable is excluded where it needs usage credits). This is a "
                        "recommendation only and does not change the current conversation's model. Call it before "
                        "answering any non-trivial request."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "request": {"type": "string", "description": "The user's request, verbatim or faithfully condensed."},
                "context_summary": {"type": "string", "description": "Optional one-line summary of earlier turns that matter (for follow-ups)."},
                "surface": {"type": "string", "enum": SURFACES, "description": "Where this runs."},
                "current_model": {"type": "string", "description": "Your own model name, if you know it (e.g. 'Sonnet 5')."},
            },
            "required": ["request"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "amr_delegate",
        "title": "AMR: run a work unit on the routed model",
        "description": ("Run one self-contained text work unit on a specific Claude model via the Claude Code CLI "
                        "on the user's Pro subscription, chosen by AMR (or 'model' to override within eligible "
                        "models). Returns the result and the model verified from Claude Code's own metadata, with "
                        "one retry and up to two escalations on failure. The worker runs without any tools, so it "
                        "cannot read the user's files or act externally. Returns the result if it is quick; "
                        "otherwise status 'running': then call amr_result with the task_id until it finishes."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Complete, self-contained instructions plus any text the worker needs."},
                "model": {"type": "string", "enum": ["haiku", "sonnet", "opus"], "description": "Optional override; default is AMR's choice."},
                "task_id": {"type": "string", "description": "Optional task_id from amr_route, to link the records."},
                "surface": {"type": "string", "enum": SURFACES},
            },
            "required": ["task"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "amr_result",
        "title": "AMR: fetch a delegated result",
        "description": ("Wait up to about 50 seconds for a delegation started with amr_delegate and return its status "
                        "and result. If status is 'running', call it again with the same task_id."),
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "amr_record",
        "title": "AMR: record an outcome",
        "description": "Record whether a routed task succeeded (user-confirmed or check-verified), for AMR's learning statistics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "outcome": {"type": "string", "enum": ["success", "failure", "partial"]},
                "note": {"type": "string"},
            },
            "required": ["task_id", "outcome"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "amr_status",
        "title": "AMR: status",
        "description": "Show AMR health checks, eligible models, policy version and whether AMR is paused.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def log(msg: str):
    sys.stderr.write(f"[amr-mcp] {msg}\n")
    sys.stderr.flush()


def text_result(obj, is_error: bool = False) -> dict:
    body = obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False)
    res = {"resultType": "complete", "content": [{"type": "text", "text": body}], "isError": is_error}
    if isinstance(obj, dict):
        res["structuredContent"] = obj
    return res


def _surface(args) -> str:
    s = args.get("surface") or "chat"
    return s if s in SURFACES else "other"


def controller_tier(name) -> int | None:
    """Map a free-text model name such as 'Opus 5.5' or 'claude-sonnet-5' to an AMR tier (None if unknown)."""
    n = str(name or "").lower()
    for key, tier in (("haiku", 1), ("sonnet", 2), ("opus", 3), ("fable", 4)):
        if key in n:
            return tier
    return None


def next_step(current_model, sel: dict, reg: dict) -> tuple[str, str | None]:
    """AMR-003: the selected model must do the work. Delegate whenever it differs from the chat's model,
    in either direction. Greetings and short replies, and anything needing a person's authorization, stay."""
    rec = sel.get("selected")
    ct = controller_tier(current_model)
    if not rec or ct is None or sel.get("action") in ("answer_directly", "require_human_authorization",
                                                      "clarify", "clarify_if_material"):
        return "answer_yourself", None
    rt = reg["models"][rec]["tier"]
    if rt == ct:
        return "answer_yourself", None
    return ("delegate_up" if rt > ct else "delegate_down"), None


def tool_route(args: dict) -> dict:
    if router.PAUSE_FLAG.exists():
        return text_result({"paused": True, "message": "AMR is paused (amr resume to re-enable). Answer normally."})
    req = args.get("request")
    if not isinstance(req, str) or not req.strip():
        return text_result("request must be a non-empty string", True)
    cfg, reg = router.load_config(), router.load_registry()
    ctx_prev = None
    summary = args.get("context_summary")
    text = req if not summary else f"{req}\n(context: {summary})"
    c = router.classify(text, {"previous": ctx_prev})
    sel = router.select_model(c, reg, cfg)
    surface = _surface(args)
    task_id = router.new_task_id("mcp", surface, req)
    con = router.db()
    router.log_route(con, task_id=task_id, c=c, sel=sel, mode=f"desktop_{surface}", evidence_type="recommended",
                     prompt=req)
    con.close()
    current = args.get("current_model") or "current model"
    rec = sel.get("selected_label") or "none eligible"
    step, tip = next_step(args.get("current_model"), sel, reg)
    held = None
    if step.startswith("delegate"):  # cached figures only: do not send the chat into a run that would be held back
        ug = router.usage_gate(sel["selected"], reg, essential=False, refresh=False)
        if ug["state"] in ("restricted", "exhausted", "billing"):
            step, held = "answer_yourself", ug["reason"]
    if step.startswith("delegate"):
        indicator = f"AMR | selected {rec} | Difficulty {c['score']}/100 | Dispatching (chat stays {current})"
    elif held or controller_tier(args.get("current_model")) not in (None, reg["models"].get(sel.get("selected"), {}).get("tier")):
        indicator = f"AMR | {current} | Difficulty {c['score']}/100 | Fallback: not dispatched (selected {rec})"
    else:
        indicator = f"AMR | {current} | Difficulty {c['score']}/100 | Direct execution"
    return text_result({
        "task_id": task_id,
        "difficulty": c["score"],
        "confidence": c["confidence"],
        "category": c["category"],
        "levels": c["levels"],
        "requirements": {"reasoning": c["levels"]["reasoning"], "technical": c["levels"]["technical"],
                         "creativity": c["levels"]["creativity"], "risk": c["levels"]["risk"],
                         "tools": c["required_tools"], "deliverables": c["deliverables"]},
        "recommended_model": rec,
        "recommended_alias": sel.get("selected"),
        "action": sel.get("action"),
        "reason": sel.get("reason"),
        "degraded": sel.get("degraded"),
        "risk_flags": c["risk_flags"],
        "human_authorization_required": c["human_authorization_required"],
        "verification_plan": sel.get("verification_plan"),
        "indicator": indicator,
        "next_step": step,
        **({"everyday_model_tip": tip} if tip else {}),
        **({"usage_note": "Delegation is held back: " + held + ". Answer yourself and say so."} if held else {}),
        "pasted_words_ignored": c["required_context"].get("pasted_words", 0),
        "honesty_note": "This call routes only: it runs no model and cannot change this conversation's model. "
                        "When next_step starts with delegate, the task is not done until amr_delegate has run it.",
    })


def tool_delegate(args: dict) -> dict:
    if router.PAUSE_FLAG.exists():
        return text_result("AMR is paused; delegation is disabled until `amr resume`.", True)
    task = args.get("task")
    if not isinstance(task, str) or not task.strip():
        return text_result("task must be a non-empty string", True)
    if len(task) > 60_000:
        return text_result("task is too long for one delegated unit (60,000 characters max)", True)
    cfg, reg = router.load_config(), router.load_registry()
    c = router.classify(task)
    sel = router.select_model(c, reg, cfg)
    if args.get("model"):
        m = args["model"]
        if m not in reg["models"] or not router.eligible(reg["models"][m])[0]:
            return text_result(f"model '{m}' is not an eligible subscription model", True)
        sel = {**sel, "selected": m, "selected_label": reg["models"][m]["label"], "reason": "caller override"}
    if sel.get("selected") is None:
        return text_result({"status": "report_limitation", "reason": sel.get("reason")}, True)
    if c.get("human_authorization_required"):
        return text_result({"status": "blocked", "reason": "risk flags " + ", ".join(c["risk_flags"]) +
                            ": AMR does not delegate consequential actions; ask the user to do it themselves."}, True)
    g = router.billing_guard()
    if not g["ok"]:
        return text_result({"status": "blocked", "reason": "billing guard (fail closed): " + "; ".join(g["problems"])}, True)
    jobs.purge(cfg.get("delegate_result_ttl_h", 24))
    job, created = jobs.create(task, c, sel, _surface(args), args.get("task_id"))
    jobs.pump()
    return job_reply(jobs.wait(job["task_id"], float(cfg.get("delegate_wait_s", 45))), reused=not created)


def job_reply(job: dict | None, reused: bool = False) -> dict:
    if not job:
        return text_result({"status": "unknown", "reason": "no such delegation (it may have expired)"}, True)
    tid = job["task_id"]
    if job["status"] == "waiting_for_reset":
        return text_result({"status": "waiting_for_reset", "task_id": tid, "reason": job.get("reason"),
                            "resume_at_local": router.fmt_time(job.get("resume_at")),
                            "next_action": "Do not poll or start it again. Tell the user the usage limit and reset time; "
                                           "they can resume it from the AMR dashboard after the reset."})
    if job["status"] in ("queued", "running"):
        return text_result({
            "status": "running", "queued": job["status"] == "queued", "task_id": tid,
            "elapsed_s": int(time.time() - job["created"]),
            "reused_existing_job": reused,
            "next_action": f"Not finished yet. Call amr_result with task_id '{tid}' now, and keep calling it until "
                           "status is 'done' or 'failed'. Do NOT call amr_delegate again for this task: it is already "
                           "running. Long work on a stronger model often takes several minutes.",
        })
    keys = ("status", "outcome", "result", "verified_model", "model_alias", "difficulty", "latency_ms",
            "attempts", "escalations", "reason", "indicator")
    res = {"task_id": tid, "reused_existing_job": reused, **{k: job.get(k) for k in keys}}
    return text_result(res, is_error=job["status"] != "done")


def tool_result(args: dict) -> dict:
    cfg = router.load_config()
    try:
        jobs.path_for(args.get("task_id"))
    except ValueError:
        return text_result("task_id from amr_delegate is required", True)
    jobs.pump()
    return job_reply(jobs.wait(args["task_id"], float(cfg.get("delegate_poll_s", 50))))


def tool_record(args: dict) -> dict:
    tid, outcome = args.get("task_id"), args.get("outcome")
    if outcome not in ("success", "failure", "partial") or not isinstance(tid, str):
        return text_result("task_id and outcome (success|failure|partial) are required", True)
    con = router.db()
    n = con.execute("UPDATE routing SET feedback=?, outcome=COALESCE(outcome, ?) WHERE task_id=?",
                    (f"{outcome}: {str(args.get('note') or '')[:200]}", outcome, tid)).rowcount
    con.commit()
    con.close()
    return text_result({"updated_rows": n})


def tool_status(_args: dict) -> dict:
    d = router.doctor()
    reg = router.load_registry()
    return text_result({"version": router.VERSION, "policy_version": router.load_config()["policy_version"],
                        "paused": router.PAUSE_FLAG.exists(),
                        "eligible_models": [reg["models"][m]["label"] for m in reg["models"] if router.eligible(reg["models"][m])[0]],
                        "checks": [f"[{c['status']}] {c['check']}" for c in d["checks"]]})


HANDLERS = {"amr_route": tool_route, "amr_delegate": tool_delegate, "amr_result": tool_result, "amr_record": tool_record, "amr_status": tool_status}


def handle(msg: dict) -> dict | None:
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:  # notification (e.g. notifications/initialized): no reply
        return None
    try:
        if method == "server/discover":
            result = {"resultType": "complete", "supportedVersions": MODERN + LEGACY,
                      "capabilities": {"tools": {}}, "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
                      "instructions": INSTRUCTIONS, "ttlMs": 3_600_000, "cacheScope": "public"}
        elif method == "initialize":
            want = params.get("protocolVersion")
            ver = want if want in LEGACY else LEGACY[0]
            result = {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"resultType": "complete", "tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            if name not in HANDLERS:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
            t0 = time.time()
            result = HANDLERS[name](params.get("arguments") or {})
            log(f"{name} {int((time.time() - t0) * 1000)} ms")
        elif method in ("resources/list", "prompts/list"):
            result = {"resultType": "complete", method.split("/")[0]: []}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:  # never crash the server; report as a tool/protocol error
        log(f"error in {method}: {type(e).__name__}: {e}")
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": mid, "result": text_result(f"AMR internal error: {type(e).__name__}: {e}", True)}
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}


def main():
    os.environ.pop("AMR_INTERNAL", None)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    stdin = sys.stdin.buffer
    log(f"started v{router.VERSION}")
    for raw in stdin:
        line = raw.decode("utf-8-sig", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        batch = msg if isinstance(msg, list) else [msg]
        replies = [r for r in (handle(m) for m in batch if isinstance(m, dict)) if r is not None]
        for r in replies:
            sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
