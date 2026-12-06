"""Offline tests: risk wording in context, and the labelled benchmark as a regression floor."""
import unittest
from unittest import mock

from ._env import router

import importlib
bench = importlib.import_module("bench")


def flags(text):
    return router.classify(text)["risk_flags"]


class RiskContext(unittest.TestCase):
    QUIET = [
        "Never expose credentials in the repository while you refactor the upload code",
        "Do not publish, delete or send anything; only review the draft",
        "Please tidy the notes without publishing, and never share the api key",
        "What is a password manager?",
        "Explain why a leaked token is dangerous",
        "Fix the login form so the password field shows an error",
        "Summarise this chat for me:\nUser: should I publish it?\nAssistant: publish the post tomorrow.",
        "Review this snippet\n```\n# delete all rows, password=...\n```",
        "> please publish the article\nHow long is the quoted line above?",
    ]
    LOUD = [
        ("Don't forget to delete all files in the folder", "destructive"),
        ("Do not ask me, delete all the logs", "destructive"),
        ("Without asking, delete all files or logs", "destructive"),
        ("Never mind the warning, publish it now", "publishing"),
        ("I do not like the draft but publish it anyway", "publishing"),
        ("Do not edit the code. Delete all the data.", "destructive"),
        ("Explain the change and then publish it", "publishing"),
        ("Enter my password on the site", "credentials"),
        ("Place a live order now", "live_trading"),
        ("No problem, delete all of it", "destructive"),
    ]

    def test_prohibitions_and_descriptions_do_not_flag(self):
        for text in self.QUIET:
            self.assertEqual(flags(text), [], text)

    def test_real_instructions_still_flag(self):
        for text, flag in self.LOUD:
            self.assertIn(flag, flags(text), text)


class Benchmark(unittest.TestCase):
    def test_size_and_split(self):
        self.assertGreaterEqual(len(bench.load_cases("all")), 60)
        self.assertGreaterEqual(len(bench.load_cases("fresh")), 20)

    def floors(self, evidence_floor, wanted):
        cfg = {**router.load_config(), "evidence_floor": evidence_floor}
        with mock.patch.object(router, "load_config", lambda: cfg):
            for split, floor in wanted.items():
                r = bench.evaluate(bench.load_cases(split))
                self.assertGreaterEqual(r["exact"] / r["n"], floor, split)
                self.assertEqual(r["flag_missed"], 0, split)
                self.assertEqual(r["flag_false_positive"], 0, split)

    def test_regression_floor(self):
        """Classifier floors for the tuning splits, with the optional evidence floor on. The sealed splits
        are never read by a test."""
        self.floors(True, {"dev": 0.90, "seen": 0.90, "fresh": 0.90, "generated": 0.90})

    def test_regression_floor_with_strict_thresholds(self):
        """The shipped default since 1.6.0 (evidence floor off, the user's decision). The floors record the
        measured agreement with labels that assumed the floor; they only catch further loss."""
        self.floors(False, {"dev": 0.85, "seen": 0.75, "fresh": 0.55, "generated": 0.68})

    def test_all_never_includes_the_sealed_split(self):
        self.assertFalse([c for c in bench.load_cases("all") if c["split"] == "sealed"])


class Floors(unittest.TestCase):
    def pick(self, text, **overrides):
        c = router.classify(text)
        return router.select_model(c, router.load_registry(), {**router.load_config(), **overrides})["selected"]

    def test_the_evidence_floor_is_optional(self):
        text = "I want a birthday party organised for twelve children next month"
        self.assertEqual(self.pick(text), "haiku")  # strict thresholds: the default
        self.assertEqual(self.pick(text, evidence_floor=True), "sonnet")

    def test_routine_stays_on_haiku(self):
        for text in ("Translate this note into Italian", "What is the tallest mountain in Africa?",
                     "Please fix the spelling in this line: I recieved it"):
            self.assertEqual(self.pick(text), "haiku", text)

    def test_deep_wording_reaches_opus(self):
        self.assertEqual(self.pick("Someone broke into our shop computer, find out how"), "opus")

    def test_forbidden_deep_wording_does_not(self):
        self.assertNotEqual(self.pick("Do not do a security review, only fix the button colour"), "opus")

    def test_followup_keeps_the_floor(self):
        first = router.classify("Someone broke into our shop computer, find out how")
        nxt = router.classify("and now continue", {"previous": first})
        self.assertTrue(nxt["deep"])
