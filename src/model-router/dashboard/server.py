"""AMR local dashboard server: standard library only, bound to 127.0.0.1.

Security: loopback bind, Host-header check (blocks DNS rebinding), Origin check, and every POST must
carry the custom header `X-AMR: 1`, which a cross-site page cannot send without a CORS preflight
that this server never approves. The simulator endpoints never call a model and never write
to the database. Only the console's run endpoint starts a model, and only with explicit confirmation;
that worker has no tools, so it cannot read files or act outside this computer.
"""
from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import router  # noqa: E402
import jobs  # noqa: E402

STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8")}
PRESETS = [
    {"name": "Translation", "text": "Translate this paragraph into Dutch and keep the tone formal"},
    {"name": "Logo design", "text": "Design a distinctive logo and visual identity for my cycling club"},
    {"name": "Video production", "text": "Produce a video production pipeline with ffmpeg for short social videos and a storyboard"},
    {"name": "Website", "text": "Build a website with a landing page in HTML and CSS, then add tests"},
    {"name": "Difficult debugging", "text": "Debug this intermittent race condition in our multi-service pipeline; find the root cause across the codebase and add tests"},
    {"name": "Data analysis", "text": "Analyse the sales statistics in this public retail dataset and validate the forecasting model"},
    {"name": "Paper-trading research", "text": "Research paper-trading strategies for a demo broker account, compare sources and backtest a momentum strategy"},
    {"name": "Security audit", "text": "Do a security audit of the repository for vulnerabilities with an independent review"},
]
SETTABLE = {"confidence_threshold": (float, 0.3, 0.95), "hysteresis_points": (int, 0, 15),
            "retention_days": (int, 1, 365), "indicator": (bool, None, None), "hook_enabled": (bool, None, None)}


# ---------------------------------------------------------------- API functions (also unit-tested)

def api_simulate(body: dict) -> dict:
    lv = body.get("levels") or {}
    try:
        levels = {d: int(lv.get(d, 0)) for d in router.DIMENSIONS}
        if any(not 0 <= v <= 4 for v in levels.values()):
            raise ValueError("levels must be 0-4")
        risk_flags = [f for f in body.get("risk_flags", []) if isinstance(f, str)][:5]
        score = router.score_from_levels(levels, router.get_rules().weights)
    except (ValueError, TypeError) as e:
        return {"error": str(e)}
    c = {"valid": True, "category": str(body.get("category") or "simulated")[:30], "levels": levels, "score": score,
         "confidence": float(body.get("confidence", 0.9)), "risk_flags": risk_flags,
         "human_authorization_required": bool(risk_flags) and levels["risk"] >= 3, "fast_path": False,
         "followup": False, "deliverables": [], "required_context": {"words": 50}}
    sel = router.select_model(c, router.load_registry(), router.load_config())
    w = router.get_rules().weights
    return {"simulated": True, "score": score, "levels": levels,
            "contributions": {d: w[d] * levels[d] / 4 for d in router.DIMENSIONS},
            "band": router.tier_for_score(score, router.load_config()), "selection": sel}


def api_classify(body: dict) -> dict:
    text = body.get("text")
    if not isinstance(text, str) or len(text) > 20000:
        return {"error": "text must be a string under 20,000 characters"}
    c = router.classify(text)
    sel = router.select_model(c, router.load_registry(), router.load_config())
    return {"simulated": True, "classification": c, "selection": sel}


def api_state() -> dict:
    cfg, reg = router.load_config(), router.load_registry()
    rules = router.get_rules()
    ts = router.STATE_DIR / "test-status.json"
    models = []
    for key, m in sorted(reg["models"].items(), key=lambda kv: kv[1]["tier"]):
        ok, why = router.eligible(m)
        models.append({"key": key, "label": m["label"], "id": m["resolved_id"], "tier": m["tier"],
                       "worker": m["worker_agent"], "eligible": ok, "why": why, "billing": m["billing_route"],
                       "profile": m["profile"], "evidence": m.get("evidence"), "disabled_reason": m.get("disabled_reason")})
    return {"version": router.VERSION, "policy_version": cfg["policy_version"], "rules_version": rules.version,
            "weights": rules.weights, "thresholds": cfg["thresholds"], "dimensions": router.DIMENSIONS,
            "settings": {"confidence_threshold": cfg["confidence_threshold"], "hysteresis_points": cfg["hysteresis_points"],
                         "retention_days": cfg["retention_days"], "indicator": cfg.get("indicator", True),
                         "hook_enabled": cfg["hook"]["enabled"], "max_same_model_retries": cfg["max_same_model_retries"],
                         "max_escalations": cfg["max_escalations"]},
            "paused": router.PAUSE_FLAG.exists(), "models": models, "pinned": reg.get("pinned_alternates", {}),
            "registry_verified_on": reg.get("verified_on"), "presets": PRESETS,
            "tests": json.loads(ts.read_text(encoding="utf-8")) if ts.exists() else None,
            "doctor": router.doctor()["checks"]}


def api_history(limit: int) -> dict:
    con = router.db()
    rows = [dict(r) for r in con.execute(
        "SELECT ts, task_id, mode, evidence_type, category, score, confidence, selected, actual_model, action, outcome, "
        "latency_ms, input_tokens, output_tokens, retries, escalations FROM routing ORDER BY id DESC LIMIT ?",
        (max(1, min(limit, 500)),))]
    events = [dict(r) for r in con.execute(
        "SELECT ts, task_id, kind, detail FROM events WHERE kind IN ('retry','escalate','deescalate','stop',"
        "'report_limitation','check','policy_rollback') ORDER BY id DESC LIMIT 25")]
    return {"rows": rows, "events": events}


def api_stats() -> dict:
    con = router.db()
    by_mode = [dict(r) for r in con.execute(
        "SELECT evidence_type, COUNT(*) n FROM routing GROUP BY evidence_type ORDER BY n DESC")]
    verified = [dict(r) for r in con.execute(
        """SELECT selected, actual_model, COUNT(*) n,
           SUM(CASE WHEN outcome='success' THEN 1 ELSE 0 END) ok,
           SUM(CASE WHEN outcome IS NOT NULL AND outcome<>'success' THEN 1 ELSE 0 END) failed,
           ROUND(AVG(latency_ms)) avg_ms, SUM(input_tokens) in_tok, SUM(output_tokens) out_tok,
           SUM(COALESCE(json_extract(verification,'$.cache_read'),0)) cache_read_tok,
           SUM(COALESCE(json_extract(verification,'$.cache_creation'),0)) cache_write_tok
           FROM routing WHERE evidence_type IN ('verified_launcher','verified_turn') GROUP BY selected, actual_model""")]
    recommended = [dict(r) for r in con.execute(
        "SELECT selected, COUNT(*) n, ROUND(AVG(score),1) avg_score FROM routing "
        "WHERE evidence_type='recommended' GROUP BY selected")]
    return {"by_evidence": by_mode, "verified": verified, "recommended": recommended,
            "total": con.execute("SELECT COUNT(*) FROM routing").fetchone()[0]}


def api_settings(body: dict) -> dict:
    p = router.ROUTER_DIR / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    changed = {}
    for k, v in body.items():
        if k not in SETTABLE:
            return {"error": f"'{k}' cannot be changed here"}
        typ, lo, hi = SETTABLE[k]
        if typ is bool:
            if not isinstance(v, bool):
                return {"error": f"{k} must be true or false"}
        else:
            try:
                v = typ(v)
            except (TypeError, ValueError):
                return {"error": f"{k} has the wrong type"}
            if not lo <= v <= hi:
                return {"error": f"{k} must be between {lo} and {hi}"}
        changed[k] = v
    router.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy(p, router.BACKUP_DIR / f"config-{int(time.time())}.json")
    for k, v in changed.items():
        if k == "hook_enabled":
            cfg["hook"]["enabled"] = v
        else:
            cfg[k] = v
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    router.log_event(router.db(), None, "settings", json.dumps(changed))
    return {"ok": True, "changed": changed}


def api_pause(body: dict) -> dict:
    router.STATE_DIR.mkdir(parents=True, exist_ok=True)
    if body.get("paused"):
        router.PAUSE_FLAG.write_text(router.now_iso(), encoding="utf-8")
    elif router.PAUSE_FLAG.exists():
        router.PAUSE_FLAG.unlink()
    return {"paused": router.PAUSE_FLAG.exists()}


def api_reset(body: dict) -> dict:
    if body.get("confirm") != "DELETE":
        return {"error": "type DELETE to confirm"}
    n = router.delete_all(router.db(), "dashboard:reset")
    return {"ok": True, "deleted": n}


def api_purge() -> dict:
    return {"ok": True, "deleted": router.purge(router.db(), router.load_config()["retention_days"], "dashboard:purge")}


# ---------------------------------------------------------------- usage, console and jobs

def api_usage(refresh: bool = False) -> dict:
    v = router.usage_view(force=refresh)
    cfg = router.load_config()
    reg = router.load_registry()
    gates = {}
    for key, m in reg["models"].items():
        if router.eligible(m)[0]:
            gates[key] = {"label": m["label"], "direct": router.usage.gate(v, m["label"], m["tier"], True, cfg),
                          "delegated": router.usage.gate(v, m["label"], m["tier"], False, cfg)}
    return {**v, "limits": router.usage.settings(cfg), "gates": gates,
            "resets_local": [router.fmt_time(w.get("resets_at")) for w in v["windows"]]}


def _plan(body: dict, refresh: bool) -> tuple[dict | None, dict]:
    """Classify a console request on this PC and decide whether it may run. Never calls a model."""
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 60000:
        return None, {"error": "enter a request of up to 60,000 characters"}
    if router.PAUSE_FLAG.exists():
        return None, {"error": "AMR is paused. Press Resume at the top first."}
    cfg, reg = router.load_config(), router.load_registry()
    c = router.classify(text)
    sel = router.select_model(c, reg, cfg)
    wanted = body.get("model") or ""
    if wanted:
        if wanted not in reg["models"] or not router.eligible(reg["models"][wanted])[0]:
            return None, {"error": f"'{wanted}' is not an eligible subscription model"}
        sel = {**sel, "selected": wanted, "selected_label": reg["models"][wanted]["label"], "reason": "your choice"}
    if not sel.get("selected"):
        return None, {"error": sel.get("reason") or "no eligible model"}
    gate = router.usage_gate(sel["selected"], reg, essential=True, refresh=refresh)
    billing = router.billing_guard()
    plan = {"score": c["score"], "confidence": c["confidence"], "category": c["category"],
            "model": sel["selected"], "label": sel["selected_label"], "reason": sel["reason"],
            "risk_flags": c["risk_flags"], "needs_authorization": c["human_authorization_required"],
            "usage": gate, "resume_at_local": router.fmt_time(gate.get("resume_at")) if gate.get("resume_at") else None,
            "billing_ok": billing["ok"], "billing_problems": billing["problems"],
            "can_run": billing["ok"] and (gate["allowed"] or bool(gate.get("resume_at")))}
    return {"text": text, "c": c, "sel": sel}, plan


def api_preview(body: dict) -> dict:
    return _plan(body, refresh=True)[1]


def api_run(body: dict) -> dict:
    if body.get("confirm") is not True:
        return {"error": "confirm the run first"}
    ctx, plan = _plan(body, refresh=True)
    if ctx is None:
        return plan
    if not plan["billing_ok"]:
        return {"error": "billing guard: " + "; ".join(plan["billing_problems"])}
    if not plan["can_run"]:
        return {"error": plan["usage"]["reason"]}
    if plan["needs_authorization"] and body.get("authorized") is not True:
        return {"error": "tick the risk acknowledgement first"}
    job, created = jobs.create(ctx["text"], ctx["c"], ctx["sel"], "console", None, essential=True,
                               auto_resume=body.get("auto_resume") is True)
    jobs.pump()
    return {"ok": True, "task_id": job["task_id"], "created": created, "plan": plan}


def api_jobs() -> dict:
    jobs.pump()
    out = jobs.listing()
    for j in out:
        j.pop("result", None)
        j["resume_at_local"] = router.fmt_time(j["resume_at"]) if j.get("resume_at") else None
    return {"jobs": out[:50]}


def api_job(task_id: str) -> dict:
    try:
        job = jobs.current(task_id)
    except ValueError:
        return {"error": "invalid task id"}
    return jobs.public(job) if job else {"error": "no such job (results are deleted after 24 hours)"}


def _job_action(fn, body: dict) -> dict:
    try:
        job = fn(str(body.get("task_id")))
    except ValueError:
        return {"error": "invalid task id"}
    return {"ok": True, "status": job["status"]} if job else {"error": "no such job"}


def api_cancel(body: dict) -> dict:
    return _job_action(jobs.cancel, body)


def api_resume(body: dict) -> dict:
    return _job_action(jobs.resume, body)


def api_coverage() -> dict:
    return json.loads((HERE / "coverage.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "AMR-dashboard"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).hostname in ("127.0.0.1", "localhost")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, default=str).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden host", "text/plain")
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in STATIC:
                name, ctype = STATIC[u.path]
                return self._send(200, (HERE / name).read_bytes(), ctype)
            if u.path == "/api/state":
                return self._json(api_state())
            if u.path == "/api/history":
                return self._json(api_history(int(q.get("limit", ["100"])[0])))
            if u.path == "/api/stats":
                return self._json(api_stats())
            if u.path == "/api/usage":
                return self._json(api_usage())
            if u.path == "/api/jobs":
                return self._json(api_jobs())
            if u.path == "/api/job":
                res = api_job(q.get("id", [""])[0])
                return self._json(res, 404 if "error" in res and "status" not in res else 200)
            if u.path == "/api/coverage":
                return self._json(api_coverage())
            if u.path == "/api/export":
                fmt = q.get("format", ["json"])[0]
                rows = [dict(r) for r in router.db().execute("SELECT * FROM routing ORDER BY id")]
                if fmt == "csv":
                    import csv, io
                    buf = io.StringIO()
                    if rows:
                        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                        w.writeheader()
                        w.writerows(rows)
                    return self._send(200, buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8",
                                      {"Content-Disposition": "attachment; filename=amr-routing.csv"})
                return self._send(200, json.dumps(rows, indent=2).encode("utf-8"), "application/json",
                                  {"Content-Disposition": "attachment; filename=amr-routing.json"})
            return self._send(404, b"not found", "text/plain")
        except Exception as e:
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        n = max(0, int(self.headers.get("Content-Length") or 0))
        allowed = self._host_ok() and self._origin_ok() and self.headers.get("X-AMR") == "1"
        # always read a reasonably sized body first: closing with unread data resets the connection on Windows
        raw = self.rfile.read(min(n, 1_000_000))
        if not allowed:
            return self._send(403, b"forbidden", "text/plain")
        if n > 400_000:
            return self._send(413, b"too large", "text/plain")
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except ValueError:
            return self._json({"error": "invalid JSON"}, 400)
        routes = {"/api/simulate": api_simulate, "/api/classify": api_classify, "/api/settings": api_settings,
                  "/api/pause": api_pause, "/api/console/preview": api_preview, "/api/console/run": api_run,
                  "/api/jobs/cancel": api_cancel, "/api/jobs/resume": api_resume,
                  "/api/usage/refresh": lambda b: api_usage(refresh=True), "/api/reset": api_reset, "/api/purge": lambda b: api_purge()}
        fn = routes.get(urlparse(self.path).path)
        if not fn:
            return self._send(404, b"not found", "text/plain")
        try:
            res = fn(body)
            return self._json(res, 400 if "error" in res else 200)
        except Exception as e:
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("AMR dashboard only binds to loopback.")
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"AMR dashboard running at {url}  (press Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    def keep_queue_moving():
        while True:
            time.sleep(20)
            try:
                jobs.pump()
            except Exception:
                pass

    threading.Thread(target=keep_queue_moving, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    serve()
