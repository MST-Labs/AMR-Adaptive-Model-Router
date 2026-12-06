"""v1.6.1: deletion log, flag-floor option, Opus signals. All offline."""
import json
import unittest

from ._env import router, fresh_usage  # noqa: F401


class DeletionLog(unittest.TestCase):
    def setUp(self):
        router.DELETION_LOG.unlink(missing_ok=True)
        self.con = router.db()
        self.con.execute("DELETE FROM routing")
        self.con.execute("DELETE FROM events")
        self.con.commit()
        self.addCleanup(self.con.close)

    def _row(self, ts):
        self.con.execute("INSERT INTO routing(ts,task_id,evidence_type,mode) VALUES(?,?,?,?)", (ts, "t-" + ts, "test", "test"))
        self.con.commit()

    def lines(self):
        return [json.loads(x) for x in router.DELETION_LOG.read_text(encoding="utf-8").splitlines()]

    def test_delete_all_is_logged_with_source_and_count(self):
        self._row("2026-01-01T00:00:00+00:00"); self._row("2026-01-02T00:00:00+00:00")
        self.assertEqual(router.delete_all(self.con, "dashboard:reset"), 2)
        rec = self.lines()[-1]
        self.assertEqual((rec["source"], rec["rows"]), ("dashboard:reset", 2))
        self.assertIn("pid", rec)

    def test_purge_logs_only_when_it_deletes(self):
        self.assertEqual(router.purge(self.con, 30, "cli:purge"), 0)
        self.assertFalse(router.DELETION_LOG.exists())
        self._row("2020-01-01T00:00:00+00:00")
        self.assertEqual(router.purge(self.con, 30, "cli:purge"), 1)
        self.assertEqual(self.lines()[-1]["source"], "cli:purge")

    def test_log_failure_never_blocks_the_delete(self):
        from pathlib import Path
        router.log_deletion("x", 1, path=Path(router.STATE_DIR) / "salt" / "nope")  # a file used as a folder
        self._row("2026-01-01T00:00:00+00:00")
        self.assertEqual(router.delete_all(self.con, "cli:delete-all"), 1)


class FlagFloor(unittest.TestCase):
    def sel(self, flags, **cfg):
        c = router.classify("Rename the variable foo to count in this file")
        c = {**c, "risk_flags": flags, "fast_path": False, "routine": True, "deep": False, "score": 10}
        config = {**router.load_config(), "evidence_floor": False, **cfg}
        return router.select_model(c, router.load_registry(), config)

    def test_off_by_default(self):
        self.assertEqual(self.sel(["destructive"])["selected"], "haiku")

    def test_on_lifts_flagged_request_to_sonnet(self):
        s = self.sel(["destructive"], flag_floor=True)
        self.assertEqual(s["selected"], "sonnet"); self.assertIn("warning flag", s["reason"])

    def test_on_leaves_unflagged_request_alone(self):
        self.assertEqual(self.sel([], flag_floor=True)["selected"], "haiku")


class OpusSignals(unittest.TestCase):
    def test_hard_distributed_requests_reach_opus(self):
        cfg = {**router.load_config(), "evidence_floor": True}
        for t in ("Audit this smart contract for reentrancy and rank the problems by exploitability.",
                  "Our payment service double-charges when two webhooks arrive together; propose a provably safe fix."):
            self.assertEqual(router.select_model(router.classify(t), router.load_registry(), cfg)["selected"], "opus", t)

    def test_plain_debugging_stays_sonnet(self):
        cfg = {**router.load_config(), "evidence_floor": True}
        t = "Debug this intermittent race condition in our multi-service pipeline; find the root cause across the codebase and add tests"
        self.assertEqual(router.select_model(router.classify(t), router.load_registry(), cfg)["selected"], "sonnet")


class ShortRoutine(unittest.TestCase):
    def pick(self, t):
        cfg = {**router.load_config(), "evidence_floor": True}
        return router.select_model(router.classify(t), router.load_registry(), cfg)["selected"]

    def test_short_trivial_requests_stay_on_haiku_with_the_floor_on(self):
        for t in ("Say hello in one word.", "Give me three synonyms for happy"):
            self.assertEqual(self.pick(t), "haiku", t)

    def test_a_short_request_with_a_warning_flag_is_not_made_routine(self):
        c = router.classify("Delete all files in my Downloads folder")
        self.assertTrue(c["risk_flags"])
        self.assertFalse(c["routine"])
        self.assertNotEqual(self.pick("Delete all files in my Downloads folder"), "haiku")

    def test_a_short_security_request_is_not_made_routine(self):
        self.assertNotEqual(self.pick("Review the security of our login"), "haiku")



class CourtesyAndQuotedMaterial(unittest.TestCase):
    """Found live on 6 Dec: 'Thanks. Translate ...' after an Opus turn went to Sonnet, not Haiku."""

    def pick(self, t):
        cfg = {**router.load_config(), "evidence_floor": True}
        return router.select_model(router.classify(t), router.load_registry(), cfg)["selected"]

    def test_courtesy_opening_does_not_hide_a_routine_request(self):
        for t in ("Thanks. Translate 'good luck with the migration' into French",
                  "OK, now rewrite this more formally: we gonna be late"):
            self.assertEqual(self.pick(t), "haiku", t)

    def test_quoted_material_is_not_scored_as_the_task(self):
        c = router.classify("Translate 'good luck with the migration' into French")
        self.assertEqual(c["score"], 0)

    def test_a_word_that_starts_like_now_is_not_stripped(self):
        self.assertNotEqual(self.pick("Nowhere in the docs does it say how to deploy; design a deployment pipeline for 3 regions"), "haiku")

    def test_courtesy_does_not_lower_hard_or_risky_work(self):
        self.assertEqual(self.pick("Thanks. Now design the architecture for a distributed scheduler with exactly-once execution"), "opus")
        self.assertNotEqual(self.pick("And then delete all my files"), "haiku")


if __name__ == "__main__":
    unittest.main()
