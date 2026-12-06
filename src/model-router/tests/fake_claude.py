"""Stand-in for the Claude Code CLI in offline tests. It never contacts anything.

Behaviour is chosen by FAKE_MODE: ok | sleep | rate_limited | overage | costly_usage | usage_text | usage_broken.
"""
import json
import os
import sys
import time


def out(obj):
    print(json.dumps(obj), flush=True)


def main():
    args = sys.argv[1:]
    text = sys.stdin.buffer.read().decode("utf-8")
    mode = os.environ.get("FAKE_MODE", "ok")
    alias = args[args.index("--model") + 1] if "--model" in args else "sonnet"
    model = f"claude-{alias}-5-5"
    reset = time.time() + 3600
    out({"type": "system", "subtype": "init", "model": model, "apiKeySource": "none"})
    if text == "/usage":
        report = {"rate_limits": {"limits": [
            {"kind": "session", "percent": 12, "resets_at": "2099-01-01T00:00:00+00:00", "scope": None},
            {"kind": "weekly_all", "percent": 34, "resets_at": "2099-01-02T00:00:00Z", "scope": None},
            {"kind": "weekly_scoped", "percent": 99, "resets_at": None, "scope": {"model": {"display_name": "Opus"}}}],
            "extra_usage": {"is_enabled": False}}}
        msg = {"type": "assistant", "message": {"content": [{"type": "text", "text":
               "Current session: 5% used\nCurrent week (all models): 6% used\n"}]}}
        if mode == "usage_broken":
            msg["message"]["content"][0]["text"] = "nothing useful"
        if mode not in ("usage_text", "usage_broken"):
            msg["usage_report"] = report
        out(msg)
        costly = mode == "costly_usage"
        out({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1 if costly else 0,
             "modelUsage": {model: {}} if costly else {}})
        return 0
    info = {"status": "allowed", "isUsingOverage": mode == "overage", "unifiedWindows": {
        "five_hour": {"utilization": 0.2, "resetsAt": reset}, "seven_day": {"utilization": 0.3, "resetsAt": reset}}}
    if mode == "rate_limited":
        info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": reset}
    out({"type": "rate_limit_event", "rate_limit_info": info})
    if mode in ("sleep", "overage"):
        time.sleep(60)
    failed = mode == "rate_limited"
    out({"type": "assistant", "message": {"content": []}, **({"error": "rate_limit"} if failed else {})})
    answer = "limit reached" if failed else json.dumps({"stdin_chars": len(text), "argv_chars": sum(map(len, args)),
                                                       "advisor_off": os.environ.get("CLAUDE_CODE_DISABLE_ADVISOR_TOOL"),
                                                       "internal": os.environ.get("AMR_INTERNAL"), "args": args})
    out({"type": "result", "subtype": "success", "is_error": failed, "result": answer,
         "modelUsage": {model: {"inputTokens": 1, "outputTokens": 1}}})
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
