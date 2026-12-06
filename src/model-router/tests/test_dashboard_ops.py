"""Offline tests for the dashboard's usage, console and job endpoints, including real HTTP checks."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from ._env import CODE, TMP, router, fresh_usage
import sys

sys.path.insert(0, str(CODE / "dashboard"))
import server  # noqa: E402
import jobs  # noqa: E402

TEXT = "Explain how DNS resolution works"


def clear():
    for f in jobs.jobs_dir().glob("*"):
        f.unlink()


class Console(unittest.TestCase):
    def setUp(self):
        clear()
        fresh_usage()
        self.g = mock.patch.object(router, "billing_guard", return_value={"ok": True, "problems": [], "notes": []})
        self.g.start()
        self.addCleanup(self.g.stop)

    def tearDown(self):
        clear()

    def test_preview_runs_nothing(self):
        with mock.patch.object(jobs, "spawn") as sp:
            p = server.api_preview({"text": TEXT})
        sp.assert_not_called()
        self.assertTrue(p["can_run"])
        self.assertEqual(jobs.listing(), [])

    def test_run_needs_confirmation(self):
        self.assertIn("error", server.api_run({"text": TEXT}))
        self.assertEqual(jobs.listing(), [])

    def test_run_executes_on_chosen_model_and_delivers(self):
        with mock.patch.object(jobs, "spawn", jobs.run_job):
            r = server.api_run({"text": TEXT, "model": "haiku", "confirm": True})
        job = server.api_job(r["task_id"])
        self.assertEqual((job["status"], job["verified_model"]), ("done", "claude-haiku-5-5"))
        self.assertNotIn("task", job)
        self.assertNotIn("result", server.api_jobs()["jobs"][0])

    def test_risky_request_needs_acknowledgement(self):
        body = {"text": "Delete all records in the production database", "confirm": True}
        self.assertIn("risk", server.api_run(body)["error"])
        with mock.patch.object(jobs, "spawn", lambda p: None):
            self.assertTrue(server.api_run({**body, "authorized": True})["ok"])

    def test_usage_limit_queues_until_reset(self):
        fresh_usage(session=99)
        p = server.api_preview({"text": TEXT})
        self.assertFalse(p["usage"]["allowed"])
        self.assertTrue(p["can_run"])
        with mock.patch.object(jobs, "spawn", jobs.run_job):
            r = server.api_run({"text": TEXT, "confirm": True})
        self.assertEqual(server.api_job(r["task_id"])["status"], "waiting_for_reset")

    def test_unknown_usage_blocks_opus(self):
        (router.STATE_DIR / "usage.json").unlink()
        p = server.api_preview({"text": TEXT, "model": "opus"})
        self.assertFalse(p["can_run"])
        self.assertIn("error", server.api_run({"text": TEXT, "model": "opus", "confirm": True}))

    def test_ineligible_model_refused(self):
        self.assertIn("error", server.api_preview({"text": TEXT, "model": "fable"}))

    def test_bad_task_id(self):
        self.assertIn("error", server.api_job("../../x"))
        self.assertIn("error", server.api_cancel({"task_id": "../x"}))

    def test_coverage_statuses_are_from_the_fixed_list(self):
        for row in server.api_coverage()["surfaces"]:
            self.assertIn(row["status"], ("PASS", "VERIFIED", "PARTIAL", "FAIL", "UNSUPPORTED", "UNTESTED"))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def status(self, path, headers=None, data=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_run_rejects_cross_site_requests(self):
        body = json.dumps({"text": TEXT, "confirm": True}).encode()
        self.assertEqual(self.status("/api/console/run", {}, body), 403)
        self.assertEqual(self.status("/api/console/run", {"X-AMR": "1", "Origin": "https://evil.example"}, body), 403)

    def test_foreign_host_rejected(self):
        self.assertEqual(self.status("/api/jobs", {"Host": "evil.example"}), 403)

    def test_pages_and_apis(self):
        for path in ("/", "/app.js", "/api/jobs", "/api/usage", "/api/coverage"):
            self.assertEqual(self.status(path), 200, path)
