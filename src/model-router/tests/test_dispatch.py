"""Offline tests for AMR-003 dispatch decisions and evidence."""
import json
import time
import unittest

from ._env import router, fresh_usage

import dispatch

HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"


def decide(text, session="d1", **kw):
    return dispatch.decide({"session": session, "text": text, **kw})


def clear():
    for d in ("sessions", "mod", "claims", "turns"):
        for f in (router.STATE_DIR / d).glob("*"):
            f.unlink()


class Decide(unittest.TestCase):
    def setUp(self):
        clear()
        router.PAUSE_FLAG.unlink(missing_ok=True)

    tearDown = setUp

    def test_trivial_requests_run_on_haiku(self):
        for i, text in enumerate(("Not now", "no thanks", "What is 17 * 23?", "calculate 450 / 9",
                                  "Translate 'good morning' into Dutch")):
            self.assertEqual(decide(text, session=f"t{i}")["model"], HAIKU, text)

    def test_work_goes_up(self):
        self.assertEqual(decide("Write a Python function that merges two sorted lists and test it")["model"], SONNET)
        self.assertEqual(decide("Someone broke into our shop computer, find out how", session="d2")["model"], OPUS)

    def test_simple_after_complex_goes_down_in_a_short_conversation(self):
        decide("Someone broke into our shop computer, find out how")
        d = decide("What is 2 + 2?", previous_model=OPUS, context_tokens=20000)
        self.assertEqual((d["model"], d["guarded"]), (HAIKU, False))

    def test_long_conversation_is_not_switched_down(self):
        d = decide("What is 2 + 2?", previous_model=OPUS, context_tokens=400000)
        self.assertEqual((d["model"], d["guarded"]), (OPUS, True))

    def test_long_conversation_may_switch_up(self):
        d = decide("Someone broke into our shop computer, find out how", previous_model=HAIKU, context_tokens=400000)
        self.assertEqual((d["model"], d["guarded"]), (OPUS, False))

    def test_named_model_wins_but_fable_stays_out(self):
        self.assertEqual(decide("use opus: translate this line into French")["model"], OPUS)
        self.assertNotIn("fable", decide("use fable for this", session="d3").get("model", ""))

    def test_amr_own_runs_and_pause_are_left_alone(self):
        self.assertFalse(decide(router.INTERNAL_MARKER + "\nhello")["active"])
        router.PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
        router.PAUSE_FLAG.write_text("x", encoding="utf-8")
        self.assertFalse(decide("hello")["active"])

    def test_hook_stays_silent_while_the_mod_is_alive(self):
        payload = json.dumps({"session_id": "m1", "prompt": "Explain how DNS resolution works"})
        dispatch.alive({"session": "m1"})
        self.assertEqual(router.hook_main(payload), "")

    def test_hook_without_mod_orders_dispatch(self):
        out = router.hook_main(json.dumps({"session_id": "m2", "prompt": "Debug why the export job fails"}))
        self.assertIn("AMR-003", out)

    def test_system_started_turns_keep_the_last_model(self):
        decide("Someone broke into our shop computer, find out how", session="s9")
        self.assertEqual(decide("<task-notification><status>done</status>", session="s9")["model"], OPUS)

    def test_hysteresis_never_holds_an_upgrade_back(self):
        decide("Translate 'good morning' into Dutch", session="h")
        d = decide("Write a Python function that returns the n-th Fibonacci number with unit tests", session="h")
        self.assertEqual(d["model"], SONNET, d["reason"])

    def test_the_session_model_is_protected_like_any_other(self):
        e = decide("Write a Python function that merges two lists and test it", session="r2", previous_model=OPUS,
                   session_model=SONNET, context_tokens=400000)
        self.assertEqual((e["model"], e["guarded"]), (OPUS, True))

    def stored(self, session, model, age_s=0, seen=None):
        t = time.time() - age_s
        dispatch.save_turn_state(session, {"model": model, "tokens": 400000, "t": t, "seen": seen or {}})

    def test_after_the_cache_has_expired_the_cheaper_model_is_free_to_run(self):
        self.stored("r3", OPUS, age_s=4 * 3600)
        d = decide("Write a Python function that merges two lists and test it", session="r3", session_model=SONNET)
        self.assertEqual((d["model"], d["guarded"]), (SONNET, False))

    def test_returning_to_a_recently_used_model_with_little_added_is_allowed(self):
        self.stored("r4", OPUS, seen={"sonnet": {"tokens": 390000, "t": time.time() - 60}})
        d = decide("Write a Python function that merges two lists and test it", session="r4", session_model=SONNET)
        self.assertEqual((d["model"], d["guarded"]), (SONNET, False))
        self.stored("r5", OPUS, seen={"sonnet": {"tokens": 100000, "t": time.time() - 60}})
        e = decide("Write a Python function that merges two lists and test it", session="r5", session_model=SONNET)
        self.assertEqual((e["model"], e["guarded"]), (OPUS, True))

    def test_approval_keeps_the_model_and_a_new_simple_task_does_not(self):
        decide("Someone broke into our shop computer, find out how", session="ok")
        for word in ("ok", "sounds good", "yes please"):
            self.assertEqual(decide(word, session="ok")["model"], OPUS, word)
        self.assertEqual(decide("What is 2+2?", session="ok")["model"], HAIKU)
        decide("Someone broke into our shop computer, find out how", session="no")
        self.assertEqual(decide("not now", session="no")["model"], HAIKU)

    def test_slash_commands_are_left_alone(self):
        self.assertFalse(decide("/usage")["active"])

    def test_bad_input_never_raises(self):
        self.assertFalse(json.loads(dispatch.run("decide", "{{"))["active"])


class Evidence(unittest.TestCase):
    def setUp(self):
        clear()

    def rec(self, answered, session_model=SONNET, text="What is 3 + 4?", **kw):
        d = decide(text, session="e1")
        return dispatch.record({"session": "e1", "decision": d, "session_model": session_model,
                                "steps": [{"model": a, "output": 3} for a in answered], **kw})

    def test_statuses_follow_the_api_report(self):
        self.assertEqual(self.rec([HAIKU])["status"], "executed")
        self.assertEqual(self.rec([HAIKU], session_model=HAIKU)["status"], "direct")
        self.assertEqual(self.rec([SONNET])["status"], "fallback")
        self.assertEqual(self.rec([])["status"], "unverified")
        self.assertEqual(self.rec([HAIKU], aborted=True)["status"], "failed")

    def test_indicator_and_database(self):
        text = self.rec([HAIKU])["text"]
        self.assertRegex(text, r"^AMR | Haiku 5.5 | Difficulty d+/100 | Executed and verified$")
        con = router.db()
        row = con.execute("SELECT mode, evidence_type, actual_model FROM routing ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        self.assertEqual(tuple(row), ("code_dispatch", "verified_turn", HAIKU))

    def test_fallback_indicator_names_the_model_that_really_answered(self):
        self.assertIn("AMR | Sonnet 5.5", self.rec([SONNET])["text"])


class AuditFixes(unittest.TestCase):
    """v1.5.0: fixes for the P0 findings of the 5 December audit."""
    def setUp(self):
        clear()
        router.PAUSE_FLAG.unlink(missing_ok=True)

    tearDown = setUp

    def rec(self, d, model, tokens, session="g1"):
        return dispatch.record({"session": session, "decision": d, "session_model": SONNET,
                                "steps": [{"model": model, "input": 2, "output": 100, "cache_read": tokens, "cache_creation": 0}]})

    def test_guard_survives_a_restart(self):
        d = decide("Someone broke into our shop computer, find out how", session="g1")
        self.rec(d, OPUS, 300000)
        # after a restart the mod knows nothing: no previous model, no token count
        after = decide("What is 2 + 2?", session="g1")
        self.assertEqual((after["model"], after["guarded"]), (OPUS, True))

    def test_long_unknown_conversation_keeps_the_session_model(self):
        d = decide("thanks, what is 2 + 2?", session="g2", estimated_tokens=200000)
        self.assertTrue(d["keep"])
        self.assertIsNone(d["model"])
        out = dispatch.record({"session": "g2", "decision": d, "session_model": SONNET,
                               "steps": [{"model": SONNET, "input": 1, "output": 5}]})
        self.assertEqual(out["status"], "kept")
        self.assertIn("Sonnet 5.5", out["text"])

    def test_short_unknown_conversation_is_routed(self):
        d = decide("What is 2 + 2?", session="g3", estimated_tokens=5000)
        self.assertEqual((d["model"], d["keep"]), (HAIKU, False))

    def test_identity_note_names_the_real_model(self):
        d = decide("What is 2 + 2?", session="g4")
        self.assertIn("Haiku 5.5 (claude-haiku-5-5)", d["context"])
        self.assertIn("AMR | Haiku 5.5 | Difficulty", d["line"])
        self.assertIn("not by the user", d["context"])

    def test_hand_back_keeps_the_previous_model(self):
        decide("Write a Python function that merges two sorted lists and test it", session="g5")
        d = decide('Another Claude session sent a message:\n<agent-message from="a1">\n  Done.\n</agent-message>', session="g5")
        self.assertEqual((d["model"], d["reason"]), (SONNET, "continuation keeps the previous model"))

    def test_desktop_reminder_before_the_first_message_is_ignored(self):
        text = ("<system-reminder>\nThe user started this session without choosing a project folder, so your working "
                "directory is a scratch workspace.\n</system-reminder>\nWhat is the capital of France?")
        d = decide(text, session="g7")
        self.assertEqual((d["active"], d["model"]), (True, HAIKU))
        self.assertEqual(dispatch.user_words("<system-reminder>x</system-reminder>"), "")

    def test_efficiency_counts_switches_and_their_cache(self):
        d = decide("What is 2 + 2?", session="g6")
        self.rec(d, HAIKU, 1000, session="g6")
        d2 = decide("Write a Python function that merges two sorted lists and test it", session="g6")
        dispatch.record({"session": "g6", "decision": d2, "session_model": SONNET,
                         "steps": [{"model": SONNET, "input": 2, "output": 10, "cache_read": 0, "cache_creation": 50000}]})
        e = dispatch.efficiency({"since": router.now_iso()[:10]})
        self.assertGreaterEqual(e["switches"], 1)
        self.assertGreaterEqual(e["cache_written_on_switch_turns"], 50000)
