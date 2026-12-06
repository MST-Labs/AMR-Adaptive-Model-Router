"""Offline tests for the job life cycle. Runners are real processes; the Claude CLI is the stand-in."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from ._env import CODE, TMP, router, fresh_usage

import jobs


def make(text, **kw):
    c = router.classify(text)
    sel = router.select_model(c, router.load_registry(), router.load_config())
    return jobs.create(text, c, sel, "console", None, essential=True, **kw)[0]["task_id"]


def clear():
    for f in jobs.jobs_dir().glob("*"):
        f.unlink()


def inline(path):
    jobs.run_job(path)


class Life(unittest.TestCase):
    def setUp(self):
        clear()
        fresh_usage()
        self.started = []

    tearDown = setUp

    def test_concurrency_limit_and_queue(self):
        a, b = make("Explain how DNS works"), make("Explain how email works")
        with mock.patch.object(jobs, "spawn", self.started.append):
            self.assertEqual(jobs.pump(), [a])
            self.assertEqual(jobs.pump(), [])
        self.assertEqual((jobs.current(a)["status"], jobs.current(b)["status"]), ("running", "queued"))

    def test_finishing_starts_the_next(self):
        a, b = make("Explain how DNS works"), make("Explain how email works")
        with mock.patch.object(jobs, "spawn", inline):
            jobs.pump()
        self.assertEqual((jobs.current(a)["status"], jobs.current(b)["status"]), ("done", "done"))
        self.assertNotIn("task", jobs.current(a))

    def test_cancel_queued(self):
        a = make("Explain how DNS works")
        self.assertEqual(jobs.cancel(a)["status"], "cancelled")
        self.assertNotIn("task", jobs.current(a))

    def test_limit_keeps_job_with_reset_time_then_resumes(self):
        a = make("Explain how DNS works")
        with mock.patch.object(jobs, "spawn", inline), mock.patch.dict(os.environ, {"FAKE_MODE": "rate_limited"}):
            jobs.pump()
        job = jobs.current(a)
        self.assertEqual(job["status"], "waiting_for_reset")
        self.assertGreater(job["resume_at"], time.time())
        self.assertIn("task", job)
        with mock.patch.object(jobs, "spawn", inline):
            self.assertEqual(jobs.pump(), [])  # no auto resume unless chosen
            fresh_usage()
            self.assertEqual(jobs.resume(a)["status"], "done")

    def test_auto_resume_when_due(self):
        a = make("Explain how DNS works", auto_resume=True)
        job = jobs.current(a)
        job.update(status="waiting_for_reset", resume_at=time.time() - 1)
        jobs.write(jobs.path_for(a), job)
        with mock.patch.object(jobs, "spawn", inline):
            self.assertEqual(jobs.pump(), [a])
        self.assertEqual(jobs.current(a)["status"], "done")

    def test_usage_block_before_run(self):
        fresh_usage(session=99)
        a = make("Explain how DNS works")
        with mock.patch.object(jobs, "spawn", inline):
            jobs.pump()
        job = jobs.current(a)
        self.assertEqual(job["status"], "waiting_for_reset")
        self.assertEqual(job["attempts"], [])

    def test_waiting_job_survives_purge(self):
        a = make("Explain how DNS works")
        job = jobs.current(a)
        job.update(status="waiting_for_reset", resume_at=time.time() + 100000)
        jobs.write(jobs.path_for(a), job)
        os.utime(jobs.path_for(a), (0, 0))
        jobs.purge(24)
        self.assertTrue(jobs.path_for(a).exists())

    def test_public_view_has_no_request_text(self):
        make("Explain how the secretword works")
        self.assertNotIn("secretword", json.dumps(jobs.listing()))

    def test_job_paths_must_stay_in_jobs_directory(self):
        outside = jobs.jobs_dir().parent / "outside.json"
        with self.assertRaises(ValueError):
            jobs.read(outside)
        with self.assertRaises(ValueError):
            jobs.write(outside, {"status": "queued"})


class RealProcesses(unittest.TestCase):
    """A detached runner outlives the process that started it, and can be cancelled."""

    def setUp(self):
        clear()
        fresh_usage()

    tearDown = setUp

    def launch(self, text, mode):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import router, jobs\n"
                  "c = router.classify(sys.argv[2]); s = router.select_model(c, router.load_registry(), router.load_config())\n"
                  "print(jobs.create(sys.argv[2], c, s, 'console', None, essential=True)[0]['task_id']); jobs.pump()")
        p = subprocess.run([sys.executable, "-c", script, str(CODE), text], capture_output=True, text=True,
                           env={**os.environ, "FAKE_MODE": mode}, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()  # the parent process has exited here

    def until(self, tid, states, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            job = jobs.current(tid)
            if job["status"] in states:
                return job
            time.sleep(0.25)
        self.fail(f"job stayed {job['status']}")

    def test_survives_parent_exit(self):
        job = self.until(self.launch("Explain how tides work", "ok"), ("done", "failed"))
        self.assertEqual(job["status"], "done", job.get("reason"))

    def test_cancel_running(self):
        tid = self.launch("Explain how clouds form", "sleep")
        self.until(tid, ("running",))
        time.sleep(1.5)
        self.assertEqual(jobs.cancel(tid)["status"], "cancelling")
        self.assertEqual(self.until(tid, ("cancelled", "failed", "done"), 40)["status"], "cancelled")
