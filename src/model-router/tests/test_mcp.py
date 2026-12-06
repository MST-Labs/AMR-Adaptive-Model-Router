"""Offline tests for the AMR MCP server (no model calls; run_once is mocked)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ._env import CODE, TMP, router  # noqa: F401

sys.path.insert(0, str(CODE))
import mcp_server  # noqa: E402
import jobs  # noqa: E402


def inline_spawn(path):
    """Tests run the background job in-process so that run_once can be mocked."""
    jobs.run_job(path)


def clear_jobs():
    for f in jobs.jobs_dir().glob("*"):
        f.unlink()


def call(method, params=None, mid=1):
    return mcp_server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def tool(name, args):
    return call("tools/call", {"name": name, "arguments": args})["result"]


OK_RUN = {"rc": 0, "latency_ms": 7, "init_model": "claude-sonnet-5-5", "api_key_source": "none",
          "model_usage": {"claude-haiku-5-5": {}, "claude-sonnet-5-5": {"inputTokens": 5, "outputTokens": 3}},
          "text": "delegated answer", "is_error": False, "subtype": "success"}


def clean_billing_env():
    d = Path(tempfile.mkdtemp())
    (d / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {"utilization": {
        "extra_usage": {"is_enabled": False, "disabled_reason": "out_of_credits"}, "spend": {"enabled": False}}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    env["USERPROFILE"] = str(d)
    return env


class Protocol(unittest.TestCase):
    def test_discover_modern(self):
        r = call("server/discover")["result"]
        self.assertIn("2026-07-28", r["supportedVersions"])
        self.assertIn("AMR-001", r["instructions"])

    def test_initialize_legacy_echoes_supported_version(self):
        r = call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertEqual(r["serverInfo"]["name"], "amr")
        self.assertTrue(r["instructions"])

    def test_initialize_unknown_version_falls_back(self):
        r = call("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertIn(r["protocolVersion"], mcp_server.LEGACY)

    def test_notification_gets_no_reply(self):
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_tools_list(self):
        names = [t["name"] for t in call("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["amr_route", "amr_delegate", "amr_result", "amr_record", "amr_status"])

    def test_unknown_tool_and_method(self):
        self.assertEqual(call("tools/call", {"name": "nope", "arguments": {}})["error"]["code"], -32602)
        self.assertEqual(call("bogus/method")["error"]["code"], -32601)

    def test_stdio_roundtrip_subprocess(self):
        env = dict(os.environ)
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "amr_status", "arguments": {}}}]
        p = subprocess.run([sys.executable, str(CODE / "mcp_server.py")], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=env, timeout=60)
        lines = [json.loads(x) for x in p.stdout.splitlines() if x.strip()]
        self.assertEqual([x["id"] for x in lines], [1, 2])  # no reply to the notification, nothing else on stdout
        self.assertFalse(lines[1]["result"]["isError"])


class Tools(unittest.TestCase):
    def setUp(self):
        clear_jobs()
        p = mock.patch.object(jobs, "spawn", side_effect=inline_spawn)
        p.start()
        self.addCleanup(p.stop)
        if router.PAUSE_FLAG.exists():
            router.PAUSE_FLAG.unlink()

    def test_route_recommends_and_logs_without_switching(self):
        r = tool("amr_route", {"request": "Debug the crash in the parser and add tests", "surface": "chat",
                               "current_model": "Sonnet 5"})
        sc = r["structuredContent"]
        self.assertEqual(sc["recommended_alias"], "sonnet")
        self.assertIn("Direct execution", sc["indicator"])
        self.assertIn("routes only", sc["honesty_note"])
        row = router.db().execute("SELECT mode, evidence_type, actual_model FROM routing WHERE task_id=?", (sc["task_id"],)).fetchone()
        self.assertEqual((row["mode"], row["evidence_type"], row["actual_model"]), ("desktop_chat", "recommended", None))

    def test_next_step_opus_controller_easy_request(self):
        sc = tool("amr_route", {"request": "Translate into Dutch: good morning", "current_model": "Opus 5.5"})["structuredContent"]
        self.assertEqual(sc["next_step"], "delegate_down")  # AMR-003: the selected model does the work
        self.assertIn("Dispatching", sc["indicator"])

    def test_next_step_sonnet_controller_hard_request(self):
        req = ("Design the architecture for a new distributed system for real-time data ingestion across all my "
               "projects with rigorous validation")
        sc = tool("amr_route", {"request": req, "current_model": "Sonnet 5.5"})["structuredContent"]
        self.assertEqual(sc["recommended_alias"], "opus")
        self.assertEqual(sc["next_step"], "delegate_up")
        self.assertIn("Dispatching", sc["indicator"])
        self.assertNotIn("everyday_model_tip", sc)

    def test_next_step_unknown_controller(self):
        sc = tool("amr_route", {"request": "Build a website with tests"})["structuredContent"]
        self.assertEqual(sc["next_step"], "answer_yourself")

    def test_route_ignores_pasted_material(self):
        paste = "<pasted_content id=\"z\">" + ("video production storyboard ffmpeg 4K ProRes camera. " * 40) + "</pasted_content id=\"z\">"
        sc = tool("amr_route", {"request": paste + " why did Opus answer this?", "current_model": "Sonnet 5.5"})["structuredContent"]
        self.assertGreater(sc["pasted_words_ignored"], 100)
        self.assertNotEqual(sc["category"], "video")

    def test_route_rejects_empty(self):
        self.assertTrue(tool("amr_route", {"request": "  "})["isError"])

    def test_route_paused(self):
        router.STATE_DIR.mkdir(parents=True, exist_ok=True)
        router.PAUSE_FLAG.write_text("x")
        try:
            self.assertTrue(tool("amr_route", {"request": "Build a website"})["structuredContent"]["paused"])
        finally:
            router.PAUSE_FLAG.unlink()

    def test_delegate_verified_model(self):
        with mock.patch.dict(os.environ, clean_billing_env(), clear=True), \
                mock.patch.object(router, "run_once", return_value=OK_RUN) as ro:
            r = tool("amr_delegate", {"task": "Write a Python function that parses ISO dates and add unit tests", "surface": "cowork"})
        sc = r["structuredContent"]
        self.assertFalse(r["isError"])
        self.assertEqual(sc["verified_model"], "claude-sonnet-5-5")
        self.assertIn("Delegated execution verified", sc["indicator"])
        self.assertTrue(ro.call_args.args[0].startswith(router.INTERNAL_MARKER))  # child is marked internal
        row = router.db().execute("SELECT mode, evidence_type FROM routing WHERE task_id=?", (sc["task_id"],)).fetchone()
        self.assertEqual((row["mode"], row["evidence_type"]), ("mcp_delegate_cowork", "verified_launcher"))

    def test_delegate_blocks_risky_tasks(self):
        with mock.patch.object(router, "run_once") as ro:
            r = tool("amr_delegate", {"task": "Place a live order on my broker account for 10 shares"})
        self.assertTrue(r["isError"])
        ro.assert_not_called()

    def test_delegate_rejects_fable(self):
        with mock.patch.object(router, "run_once") as ro:
            self.assertTrue(tool("amr_delegate", {"task": "hello", "model": "fable"})["isError"])
            ro.assert_not_called()

    def test_delegate_billing_guard_blocks(self):
        env = clean_billing_env()
        env["ANTHROPIC_API_KEY"] = "sk-test"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(router, "run_once") as ro:
            r = tool("amr_delegate", {"task": "Translate hello into Dutch"})
        self.assertTrue(r["isError"])
        ro.assert_not_called()

    def test_delegate_stops_on_billing_error(self):
        bill = dict(OK_RUN, is_error=True, text="You're out of usage credits.", rc=1)
        with mock.patch.dict(os.environ, clean_billing_env(), clear=True), \
                mock.patch.object(router, "run_once", return_value=bill) as ro:
            r = tool("amr_delegate", {"task": "Translate hello into Dutch"})
        self.assertTrue(r["isError"])
        self.assertEqual(r["structuredContent"]["outcome"], "stop")
        self.assertEqual(ro.call_count, 1)

    def test_delegate_timeout_stops_without_retry(self):
        to = {"rc": -1, "latency_ms": 300000, "init_model": None, "api_key_source": None, "model_usage": {},
              "text": "timed out after 300 s", "is_error": True, "subtype": "timeout"}
        with mock.patch.dict(os.environ, clean_billing_env(), clear=True),                 mock.patch.object(router, "run_once", return_value=to) as ro:
            r = tool("amr_delegate", {"task": "Write a long essay about rivers"})
        self.assertTrue(r["isError"])
        self.assertEqual(r["structuredContent"]["outcome"], "stop")
        self.assertEqual(ro.call_count, 1)
        self.assertEqual(ro.call_args.kwargs["timeout"], 600)

    def test_record_and_status(self):
        r = tool("amr_route", {"request": "Summarise this paragraph"})
        tid = r["structuredContent"]["task_id"]
        self.assertEqual(tool("amr_record", {"task_id": tid, "outcome": "success"})["structuredContent"]["updated_rows"], 1)
        st = tool("amr_status", {})["structuredContent"]
        self.assertIn("Opus 5.5", st["eligible_models"])
        self.assertNotIn("Fable 5.2", st["eligible_models"])


TASK = "Write a Python function that parses ISO dates and add unit tests"


class BackgroundJobs(unittest.TestCase):
    def setUp(self):
        clear_jobs()
        if router.PAUSE_FLAG.exists():
            router.PAUSE_FLAG.unlink()
        self.started = []
        for p in (mock.patch.object(jobs, "spawn", side_effect=self.started.append),
                  mock.patch.dict(os.environ, clean_billing_env(), clear=True),
                  mock.patch.object(router, "load_config", side_effect=self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def cfg(self):
        c = router.load_json("config.json", router.ROUTER_DIR)
        c.update(delegate_wait_s=0.1, delegate_poll_s=0.1)
        return c

    def test_long_job_returns_running_then_result(self):
        first = tool("amr_delegate", {"task": TASK})["structuredContent"]
        self.assertEqual(first["status"], "running")
        self.assertIn("amr_result", first["next_action"])
        self.assertEqual(tool("amr_result", {"task_id": first["task_id"]})["structuredContent"]["status"], "running")
        with mock.patch.object(router, "run_once", return_value=OK_RUN) as ro:
            jobs.run_job(self.started[0])
        self.assertEqual(ro.call_args.kwargs["extra_args"], jobs.WORKER_ARGS)
        done = tool("amr_result", {"task_id": first["task_id"]})["structuredContent"]
        self.assertEqual((done["status"], done["verified_model"]), ("done", "claude-sonnet-5-5"))
        self.assertEqual(done["result"], "delegated answer")
        self.assertNotIn(TASK, self.started[0].read_text(encoding="utf-8"))  # task text dropped when finished

    def test_identical_task_is_not_run_twice(self):
        a = tool("amr_delegate", {"task": TASK})["structuredContent"]
        b = tool("amr_delegate", {"task": TASK})["structuredContent"]
        self.assertEqual(a["task_id"], b["task_id"])
        self.assertTrue(b["reused_existing_job"])
        self.assertEqual(len(self.started), 1)

    def test_dead_runner_is_reported(self):
        a = tool("amr_delegate", {"task": TASK})["structuredContent"]
        job = jobs.read(self.started[0])
        job["heartbeat"] = 0
        jobs.write(self.started[0], job)
        r = tool("amr_result", {"task_id": a["task_id"]})
        self.assertTrue(r["isError"])
        self.assertEqual(r["structuredContent"]["status"], "failed")

    def test_result_from_another_process(self):
        a = tool("amr_delegate", {"task": TASK})["structuredContent"]
        with mock.patch.object(router, "run_once", return_value=OK_RUN):
            jobs.run_job(self.started[0])
        msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "amr_result", "arguments": {"task_id": a["task_id"]}}})
        env = dict(os.environ, AMR_HOME=str(router.ROUTER_DIR))
        p = subprocess.run([sys.executable, str(CODE / "mcp_server.py")], input=msg + "\n", capture_output=True,
                           text=True, env=env, timeout=60)
        self.assertEqual(json.loads(p.stdout.splitlines()[0])["result"]["structuredContent"]["status"], "done")

    def test_bad_or_unknown_task_id(self):
        self.assertTrue(tool("amr_result", {"task_id": "../../x"})["isError"])
        self.assertTrue(tool("amr_result", {"task_id": "t-0123456789"})["isError"])

    def test_old_results_are_purged(self):
        tool("amr_delegate", {"task": TASK})
        os.utime(self.started[0], (0, 0))
        self.assertEqual(jobs.purge(24), 1)


class Runner(unittest.TestCase):
    def test_runner_never_shares_server_pipes(self):
        with mock.patch.object(subprocess, "Popen") as po:
            jobs.spawn(Path("x.json"))
        kw = po.call_args.kwargs
        self.assertEqual((kw["stdin"], kw["stdout"], kw["stderr"]), (subprocess.DEVNULL,) * 3)

    def test_prompt_goes_through_stdin(self):
        r = router.run_once("x" * 50000, "haiku", ".", router.load_config(), extra_args=jobs.WORKER_ARGS)
        seen = json.loads(r["text"])
        self.assertEqual(seen["stdin_chars"], 50000 + len(router.INTERNAL_MARKER) + len(os.linesep))
        self.assertLess(seen["argv_chars"], 1000)
        self.assertEqual(seen["args"][seen["args"].index("--tools") + 1], "")


if __name__ == "__main__":
    unittest.main()
