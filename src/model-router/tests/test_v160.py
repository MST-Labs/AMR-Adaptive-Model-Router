"""v1.6.0: pasted material, security floor, de-escalation, strict thresholds. All offline."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ._env import CODE, router, fresh_usage  # noqa: F401

import amr_lab
import dispatch
import install

HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"


def paste(body: str) -> str:
    return f'<pasted_content id="a1b2">\n{body}\n</pasted_content id="a1b2">'


# Written for these tests: they reproduce the wording pattern that was wrongly floored to Opus by v1.5.0.
NEXT_STEPS = ("What should we do next, and which part would you put first?\n\n"
              "Please keep the agreed rules active without my having to repeat them. Before you go on, review where "
              "we stand, say what is unfinished and recommend an order of work.\n\n"
              "I want steady progress without compromising quality, reliability, security or privacy.")
LONG_PLAN = ("I agree with your order of work.\n\n" +
             "Keep notes on progress and verify each result before moving on. Respect all privacy requirements.\n"
             "Prevent unnecessary security-related routing overrides.\n"
             "Do not pick the strongest model simply because words such as security, privacy, audit or "
             "verification appear in pasted text.\n"
             "Maintain the audit reports and changelogs.\n"
             "Every improvement should consider portability, documentation, security and privacy.\n" +
             "Continue until each achievable item is finished and checked. " * 3)


def clear():
    for d in ("sessions", "mod", "claims", "turns"):
        for f in (router.STATE_DIR / d).glob("*"):
            f.unlink()


def decide(text, session="v1", **kw):
    return dispatch.decide({"session": session, "text": text, **kw})


def route(text):
    c = router.classify(text)
    return c, router.select_model(c, router.load_registry(), router.load_config())


class Base(unittest.TestCase):
    def setUp(self):
        clear()
        router.PAUSE_FLAG.unlink(missing_ok=True)

    tearDown = setUp


class PastedMaterial(Base):
    def test_a_pasted_text_that_only_mentions_security_is_not_forced_to_opus(self):
        for body in (NEXT_STEPS, LONG_PLAN):
            c, sel = route(paste(body))
            self.assertNotEqual(c["category"], "security")
            self.assertNotIn("category security", sel["reason"])
            self.assertFalse(c["deep"], body[:40])
            self.assertNotEqual(sel["selected"], "opus", sel["reason"])
            self.assertNotEqual(decide(paste(body), session=body[:8])["model"], OPUS)

    def test_security_work_on_a_system_still_goes_to_opus(self):
        for text in ("Audit the whole codebase for security weaknesses",
                     "Do a security review of our web app",
                     "Check my server for security holes",
                     "Find the vulnerabilities in this login function",
                     "Run a penetration test plan against our network",
                     "Harden our server against attacks",
                     paste("Audit the whole codebase for security weaknesses and list every finding.")):
            c, sel = route(text)
            self.assertEqual((c["category"], sel["selected"]), ("security", "opus"), text)

    def test_mentions_are_not_security_work(self):
        for text in ("Audit our progress so far and list what is left",
                     "Please verify the totals and keep privacy in mind",
                     "Finish the report without compromising security or privacy",
                     "Do not audit the code for security weaknesses, only fix the typo"):
            self.assertNotEqual(route(text)[1]["selected"], "opus", text)

    def test_typed_words_are_scored_and_the_paste_is_context(self):
        c, sel = route("What does this mean in one sentence?\n" + paste("Audit the whole codebase for security weaknesses."))
        self.assertNotEqual(sel["selected"], "opus", sel["reason"])
        self.assertGreater(c["required_context"]["pasted_words"], 0)

    def test_one_or_two_typed_words_are_read_with_the_paste(self):
        c, sel = route("security audit\n" + paste("def login(user): return query(user)"))
        self.assertEqual(sel["selected"], "opus")
        self.assertFalse(c["required_context"]["pasted_only"])

    def test_a_model_named_inside_a_paste_is_not_an_instruction(self):
        d = decide("What is 2 + 2 and nothing more?\n" + paste("Please use opus for everything."))
        self.assertNotEqual(d["model"], OPUS, d["reason"])
        self.assertEqual(decide("use opus for this\n" + paste("some notes"), session="v2")["model"], OPUS)

    def test_low_confidence_uplift_never_stacks_on_a_floor(self):
        cfg, reg = router.load_config(), router.load_registry()
        c = router.classify(paste(NEXT_STEPS))
        c.update(score=21, confidence=0.5)
        c["levels"]["risk"] = 3
        self.assertEqual(router.select_model(c, reg, cfg)["selected"], "sonnet")
        c.update(score=5)
        c["levels"]["risk"] = 0
        self.assertEqual(router.select_model(c, reg, cfg)["selected"], "haiku")


class StrictThresholds(Base):
    def test_evidence_floor_is_off_by_default(self):
        self.assertIs(router.load_config()["evidence_floor"], False)
        cfg = {k: v for k, v in router.load_config().items() if k != "evidence_floor"}
        c = router.classify("Tidy the notes from the meeting")
        self.assertEqual(router.select_model(c, router.load_registry(), cfg)["selected"], "haiku")

    def test_justified_overrides_remain(self):
        self.assertEqual(route("Prove that the square root of 2 is irrational")[1]["selected"], "opus")
        self.assertEqual(decide("use sonnet: say hi to the team")["model"], SONNET)


class Deescalation(Base):
    HARD = "Prove that the square root of 2 is irrational"

    def test_simple_follow_up_after_a_hard_turn_goes_down(self):
        for i, follow in enumerate(("And what is 9 + 3?", "also 12*4", "now translate 'house' into Dutch",
                                    "and what is the capital of Japan?")):
            self.assertEqual(decide(self.HARD, session=f"h{i}")["model"], OPUS)
            d = decide(follow, session=f"h{i}", previous_model=OPUS, context_tokens=20000)
            self.assertEqual((d["model"], d["guarded"]), (HAIKU, False), f"{follow}: {d['reason']}")

    def test_a_real_follow_up_stays_with_the_previous_task(self):
        for follow in ("and now add tests to it", "and what is the complexity?", "also why is that?",
                       "and what about the second case?", "now do the same for 3", "and in French?"):
            prev = router.classify(self.HARD)
            c = router.classify(follow, {"previous": prev})
            self.assertTrue(c["followup"], follow)

    def test_long_conversation_guard_still_holds(self):
        decide(self.HARD, session="long")
        d = decide("And what is 9 + 3?", session="long", previous_model=OPUS, context_tokens=400000)
        self.assertEqual((d["model"], d["guarded"]), (OPUS, True))


class Policy(unittest.TestCase):
    """Runs only against the temporary AMR home that _env sets up."""

    def setUp(self):
        self.cfg = router.ROUTER_DIR / "config.json"
        self.rules = router.SKILL_DIR / "scoring-rules.json"
        self.assertIn("amr-test-", str(self.cfg))
        self.assertIn("amr-test-", str(self.rules))
        self.before = (self.cfg.read_bytes(), self.rules.read_bytes())

    def tearDown(self):
        self.cfg.write_bytes(self.before[0])
        self.rules.write_bytes(self.before[1])
        router._RULES_CACHE.clear()

    def read(self):
        return json.loads(self.cfg.read_text(encoding="utf-8")), json.loads(self.rules.read_text(encoding="utf-8"))

    def test_each_snapshot_is_kept_and_rollback_restores_both_files(self):
        original = self.read()
        first = router.policy_snapshot("first")
        cfg, rules = self.read()
        cfg["hysteresis_points"], rules["version"] = 11, "9.9.9"
        self.cfg.write_text(json.dumps(cfg), encoding="utf-8")
        self.rules.write_text(json.dumps(rules), encoding="utf-8")
        second = router.policy_snapshot("second")
        self.assertNotEqual(first, second)
        listed = [r["version"] for r in router.policy_list()]
        self.assertTrue({first, second} <= set(listed))
        self.assertTrue(router.policy_rollback(first))
        self.assertEqual(self.read(), original)
        self.assertGreater(len(router.policy_list()), len(listed))  # the state before rollback was saved
        self.assertTrue(router.policy_rollback(second))
        self.assertEqual(self.read()[1]["version"], "9.9.9")

    def test_unknown_version_changes_nothing(self):
        self.assertFalse(router.policy_rollback("no-such-snapshot"))
        self.assertEqual((self.cfg.read_bytes(), self.rules.read_bytes()), self.before)


class Counts(unittest.TestCase):
    def test_skipped_tests_are_not_passed(self):
        c = router.test_counts("....\n----\nRan 214 tests in 3.0s\n\nOK (skipped=4)\n")
        self.assertEqual((c["total"], c["skipped"], c["passed"]), (214, 4, 210))
        c = router.test_counts("noise errors=9\n----\nRan 10 tests in 1s\n\nFAILED (failures=1, errors=2, skipped=3)\n")
        self.assertEqual((c["failures"], c["errors"], c["skipped"], c["passed"]), (1, 2, 3, 4))


class Fallbacks(Base):
    def record(self, **kw):
        d = decide("What is 2 + 2?", session="f1")
        out = dispatch.record({"session": "f1", "decision": d, "session_model": SONNET, **kw})
        con = router.db()
        row = con.execute("SELECT outcome, verification FROM routing ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        return out, row[0], json.loads(row[1])

    def test_a_retried_turn_is_a_fallback_with_its_reason(self):
        out, outcome, v = self.record(steps=[{"model": SONNET}], fallback_reason="claude-haiku-5-5: no response arrived")
        self.assertEqual((out["status"], outcome), ("fallback", "fallback"))
        self.assertIn("no response", v["fallback_reason"])
        self.assertIn("its request failed", out["text"])

    def test_a_failed_retry_is_a_failure(self):
        out, outcome, _ = self.record(steps=[], fallback_reason="x: no response arrived", retry_failed=True, aborted=True)
        self.assertEqual((out["status"], outcome), ("failed", "failed"))


class Efficiency(Base):
    def setUp(self):
        super().setUp()
        con = router.db()
        con.execute("DELETE FROM routing")
        for ts, actual, status, cache, advisor in (
                ("2026-12-05T00:10:00+00:00", HAIKU, "executed", 999, 0),
                ("2026-12-06T10:00:00+00:00", HAIKU, "executed", 500, 0),
                ("2026-12-06T10:01:00+00:00", HAIKU, "executed", 20, 1),
                ("2026-12-06T10:02:00+00:00", SONNET, "fallback", 700, 0),
                ("2026-12-06T10:03:00+00:00", None, "failed", 0, 0)):
            con.execute("INSERT INTO routing(ts,task_id,session_hash,evidence_type,mode,actual_model,verification) "
                        "VALUES(?,?,?,?,?,?,?)", (ts, "e", "s", "verified_turn", "code_dispatch", actual, json.dumps(
                            {"status": status, "cache_creation": cache, "advisor_calls": advisor, "session_model": SONNET})))
        con.commit()
        con.close()
        dispatch.windows_path().unlink(missing_ok=True)

    def test_stored_test_windows_are_left_out_by_default(self):
        e = dispatch.efficiency({})
        seeded = (CODE / "test-windows.seed.json").is_file()
        self.assertTrue(dispatch.windows_path().exists())
        self.assertEqual((e["excluded_rows"], e["turns"]), (1, 3) if seeded else (0, 4))
        self.assertEqual((e["failures"], e["fallbacks"], e["advisor_calls"]), (1, 1, 1))
        self.assertEqual(dispatch.efficiency({"include_tests": True})["turns"], 4)

    def test_windows_are_persistent_and_editable(self):
        dispatch.windows_path().parent.mkdir(parents=True, exist_ok=True)
        dispatch.windows_path().write_text(json.dumps({"windows": [
            {"start": "2026-12-06T10:02:00Z", "end": "2026-12-06T11:00:00Z"}]}), encoding="utf-8")
        self.assertEqual(dispatch.efficiency({})["excluded_rows"], 2)
        e = dispatch.efficiency({"exclude": [["2026-12-06T10:00", "2026-12-06T10:01"]]})
        self.assertEqual(e["excluded_rows"], 3)
        dispatch.windows_path().unlink()

    def test_report_holds_measured_figures_only(self):
        folder = Path(tempfile.mkdtemp())
        first = dispatch.write_report(dispatch.efficiency({}), folder)
        second = dispatch.write_report(dispatch.efficiency({}), folder)
        self.assertNotEqual(first, second)
        text = first.read_text(encoding="utf-8")
        for words in ("Turns per answering model", "Model switches", "Fallbacks", "Advisor calls", "no saving is estimated"):
            self.assertIn(words, text)


class Lab(Base):
    TEXT = "1. Translate the title into Dutch\n2. Audit the whole codebase for security weaknesses"

    def test_prototypes_are_off_by_default(self):
        cfg = router.load_config()
        con = router.db()
        self.assertEqual(amr_lab.decompose(self.TEXT, cfg, router.load_registry()), {"enabled": False, "stages": []})
        self.assertEqual(amr_lab.learn_dry_run(con, cfg), {"enabled": False, "proposals": []})
        self.assertFalse(amr_lab.learn_dry_run(con, {})["enabled"])
        con.close()

    def test_enabled_decomposition_proposes_a_model_per_stage(self):
        cfg = {**router.load_config(), "decompose": {"enabled": True}}
        stages = amr_lab.decompose(self.TEXT, cfg, router.load_registry())["stages"]
        self.assertEqual([s["model"] for s in stages], ["haiku", "opus"])

    def test_learning_ignores_unjudged_turns_and_writes_nothing(self):
        cfg = {**router.load_config(), "learning": {"use_verified_turns": True}}
        con = router.db()
        con.execute("DELETE FROM routing")
        add = lambda fb: con.execute(
            "INSERT INTO routing(ts,task_id,evidence_type,mode,category,selected,outcome,feedback) VALUES(?,?,?,?,?,?,?,?)",
            (router.now_iso(), "l", "verified_turn", "code_dispatch", "coding", "haiku", "success", fb))
        for _ in range(30):
            add(None)
        self.assertEqual(amr_lab.learn_dry_run(con, cfg)["proposals"], [])
        for _ in range(25):
            add("failure: wrong")
        before = con.total_changes
        out = amr_lab.learn_dry_run(con, cfg)
        self.assertEqual((out["proposals"][0]["category"], out["proposals"][0]["requires_user_approval"]), ("coding", True))
        self.assertEqual(con.total_changes, before)
        con.rollback()
        con.close()


MOD_SOURCE = CODE.parent / "mod" / "amr-dispatch"


@unittest.skipUnless(MOD_SOURCE.is_dir(), "mod source is only in the project folder")
class MasterCopy(unittest.TestCase):
    def test_marketplace_and_master_copy_are_identical(self):
        root = Path(tempfile.mkdtemp())
        with mock.patch.multiple(install, TARGET=root / "target", MASTER_ROOT=root, SRC=CODE.parent,
                                 MASTER_MARKET=root / "PLUGINS" / "amr-local", DRY=False):
            install.build_mod()
        def digest(base):
            return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()}
        a, b = digest(root / "target" / "marketplace"), digest(root / "PLUGINS" / "amr-local")
        self.assertTrue(a)
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
