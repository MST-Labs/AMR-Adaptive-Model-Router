"""AMR deterministic test suite (standard library unittest; no model calls).

Run:  python -m unittest discover -s tests -v      (from the model-router folder)
Every test here is MOCKED / OFFLINE. Live tests are in live_tests.py and are run separately.
"""
import copy
import importlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ._env import CODE, HERE, TMP, router  # noqa: F401  (sets AMR_HOME before router loads)
FIX = json.loads((HERE / "fixtures.json").read_text(encoding="utf-8"))
D = router.DIMENSIONS


def cfg():
    return router.load_config()


def reg():
    return router.load_registry()


def levels(*vals):
    return dict(zip(D, vals))


class PromptFixtures(unittest.TestCase):
    """One generated test per prompt fixture (30)."""


def _make(fx):
    def t(self):
        text = fx.get("text")
        if "long_words" in fx:
            text = " ".join(["word"] * fx["long_words"])
        c = router.classify(text)
        self.assertEqual(router.validate_classification(c), [], fx["id"])
        s = router.select_model(c, reg(), cfg())
        if "valid" in fx:
            self.assertEqual(c["valid"], fx["valid"])
        if "model" in fx:
            self.assertEqual(s["selected"], fx["model"], f"{fx['id']}: {c['score']} {s.get('reason')}")
        if "min_model" in fx:
            tiers = reg()["models"]
            self.assertGreaterEqual(tiers[s["selected"]]["tier"], tiers[fx["min_model"]]["tier"])
        if "action" in fx:
            self.assertEqual(s["action"], fx["action"], fx["id"])
        if "category" in fx:
            self.assertEqual(c["category"], fx["category"], fx["id"])
        if "score" in fx:
            lo, hi = fx["score"]
            self.assertTrue(lo <= c["score"] <= hi, f"{fx['id']}: score {c['score']} not in {fx['score']}")
        if "risk_flag" in fx:
            self.assertIn(fx["risk_flag"], c["risk_flags"])
        if "degraded" in fx:
            self.assertEqual(s["degraded"], fx["degraded"])
        for d, lv in fx.get("levels_min", {}).items():
            self.assertGreaterEqual(c["levels"][d], lv, f"{fx['id']} {d}")
        if "confidence_max" in fx:
            self.assertLessEqual(c["confidence"], fx["confidence_max"])
    return t


for _fx in FIX["prompts"]:
    setattr(PromptFixtures, "test_" + _fx["id"].replace("-", "_"), _make(_fx))


class Scoring(unittest.TestCase):
    def test_weights_sum_100(self):
        self.assertEqual(sum(router.get_rules().weights.values()), 100)

    def test_round_half_up_not_bankers(self):
        # tools weight 5 * level 2 / 4 = 2.5 -> 3 (round() would give 2)
        self.assertEqual(router.score_from_levels(levels(0, 0, 0, 0, 0, 0, 2, 0), router.get_rules().weights), 3)

    def test_boundaries(self):
        W = router.get_rules().weights
        cases = {25: (0, 0, 0, 0, 2, 4, 4, 4), 26: (0, 0, 0, 0, 3, 4, 3, 4), 55: (0, 0, 4, 4, 4, 4, 4, 4),
                 56: (0, 1, 3, 4, 4, 4, 4, 4), 80: (1, 4, 4, 4, 4, 4, 3, 4), 81: (1, 4, 4, 4, 4, 4, 4, 4)}
        expect = {25: "haiku", 26: "sonnet", 55: "sonnet", 56: "opus", 80: "opus", 81: "fable"}
        for score, vec in cases.items():
            self.assertEqual(router.score_from_levels(levels(*vec), W), score)
            self.assertEqual(router.tier_for_score(score, cfg()), expect[score])

    def test_extremes(self):
        W = router.get_rules().weights
        self.assertEqual(router.score_from_levels(levels(*[0] * 8), W), 0)
        self.assertEqual(router.score_from_levels(levels(*[4] * 8), W), 100)

    def test_each_dimension_alone(self):
        W = router.get_rules().weights
        for i, d in enumerate(D):
            vec = [0] * 8
            vec[i] = 4
            self.assertEqual(router.score_from_levels(levels(*vec), W), W[d], d)

    def test_invalid_levels_rejected(self):
        W = router.get_rules().weights
        for bad in (5, -1, "2", True, 2.0):
            with self.assertRaises(ValueError):
                router.score_from_levels(levels(bad, 0, 0, 0, 0, 0, 0, 0), W)

    def test_bad_weights_rejected(self):
        raw = copy.deepcopy(router.load_rules())
        raw["weights"]["reasoning"] = 30
        with self.assertRaises(ValueError):
            router.Rules(raw)

    def test_schema_validation_catches_errors(self):
        c = router.classify("Build a website")
        bad = dict(c, score=140)
        self.assertTrue(router.validate_classification(bad))
        bad2 = dict(c, levels=dict(c["levels"], risk=7))
        self.assertTrue(router.validate_classification(bad2))
        self.assertTrue(router.validate_classification({"score": 1}))

    def test_non_string_input(self):
        for v in (None, 42, ["a"], {"x": 1}):
            c = router.classify(v)
            self.assertFalse(c["valid"])
            self.assertEqual(router.select_model(c, reg(), cfg())["action"], "clarify")


def _c(score, risk=0, conf=0.9, category="coding", **kw):
    lv = {d: 0 for d in D}
    lv["risk"] = risk
    base = {"valid": True, "category": category, "levels": lv, "score": score, "confidence": conf,
            "risk_flags": [], "human_authorization_required": False, "fast_path": False, "followup": False,
            "deliverables": [], "required_context": {"words": 20}}
    base.update(kw)
    return base


PASTE = "<pasted_content id=\"a1\">" + ("The camera records 4K video with ProRes; video production, storyboard, ffmpeg pipeline. " * 30) + "</pasted_content id=\"a1\">"


class PastedContent(unittest.TestCase):
    def test_question_about_paste_scores_the_question(self):
        c = router.classify(PASTE + "\n\nthe response was given by Opus 5.5. WTF?")
        self.assertLessEqual(c["score"], 25)
        self.assertNotEqual(c["category"], "video")
        self.assertGreater(c["required_context"]["pasted_words"], 300)
        self.assertGreaterEqual(c["levels"]["context"], 1)  # ~360 pasted words still count as context volume (level 1 below 400)

    def test_pure_paste_is_scored_as_the_request(self):
        c = router.classify(PASTE)
        self.assertTrue(c["required_context"]["pasted_only"])
        self.assertEqual(c["category"], "video")

    def test_placeholder_removed(self):
        c = router.classify("[Pasted text #1 +40 lines] Translate this into Dutch please")
        self.assertEqual(c["category"], "translation")
        self.assertNotIn("Pasted", c["objective"])

    def test_typed_hard_task_with_paste_keeps_difficulty(self):
        c = router.classify(PASTE + "\nDebug this intermittent race condition across the codebase and add tests")
        self.assertEqual(c["category"], "debugging")
        self.assertGreaterEqual(c["score"], 26)


class Policy(unittest.TestCase):
    def test_risk_floor(self):
        self.assertEqual(router.select_model(_c(10, risk=4), reg(), cfg())["selected"], "opus")
        self.assertEqual(router.select_model(_c(10, risk=3), reg(), cfg())["selected"], "sonnet")

    def test_low_confidence_near_edge_bumps(self):
        s = router.select_model(_c(22, conf=0.5), reg(), cfg())
        self.assertTrue(s["reassessed"])
        self.assertEqual(s["selected"], "sonnet")

    def test_low_confidence_far_from_edge_kept(self):
        s = router.select_model(_c(5, conf=0.5), reg(), cfg())
        self.assertFalse(s["reassessed"])
        self.assertEqual(s["selected"], "haiku")

    def test_unavailable_model_skipped_upwards(self):
        r = reg()
        r["models"]["sonnet"]["available"] = False
        s = router.select_model(_c(40), r, cfg())
        self.assertEqual(s["selected"], "opus")
        self.assertIn("not available", s["excluded"]["sonnet"])

    def test_fable_band_degrades_to_opus(self):
        s = router.select_model(_c(90), reg(), cfg())
        self.assertEqual(s["selected"], "opus")
        self.assertTrue(s["degraded"])

    def test_fable_enabled_only_if_subscription(self):
        r = reg()
        r["models"]["fable"].update(enabled=True, available=True)  # still usage_credits
        self.assertEqual(router.select_model(_c(90), r, cfg())["selected"], "opus")
        r["models"]["fable"]["billing_route"] = "subscription"
        self.assertEqual(router.select_model(_c(90), r, cfg())["selected"], "fable")

    def test_no_eligible_model(self):
        r = reg()
        for m in r["models"].values():
            m["enabled"] = False
        s = router.select_model(_c(40), r, cfg())
        self.assertIsNone(s["selected"])
        self.assertEqual(s["action"], "report_limitation")

    def test_context_limit_exclusion(self):
        r = reg()
        r["models"]["sonnet"]["context_limit_tokens"] = 1000
        s = router.select_model(_c(40), r, cfg(), requirements={"context_tokens": 5000})
        self.assertEqual(s["selected"], "opus")
        self.assertIn("context", s["excluded"]["sonnet"])

    def test_unsupported_capability(self):
        s = router.select_model(_c(10), reg(), cfg(), requirements={"capabilities": ["security_review"]})
        self.assertEqual(s["selected"], "opus")

    def test_capability_nobody_has(self):
        s = router.select_model(_c(10), reg(), cfg(), requirements={"capabilities": ["video_generation"]})
        self.assertIsNone(s["selected"])

    def test_hysteresis_keeps_previous(self):
        s = router.select_model(_c(57), reg(), cfg(), previous_selected="sonnet")
        self.assertEqual(s["selected"], "sonnet")
        self.assertIn("hysteresis", s["reason"])

    def test_hysteresis_allows_clear_change(self):
        self.assertEqual(router.select_model(_c(62), reg(), cfg(), previous_selected="sonnet")["selected"], "opus")

    def test_hysteresis_never_overrides_risk(self):
        self.assertEqual(router.select_model(_c(20, risk=4), reg(), cfg(), previous_selected="haiku")["selected"], "opus")

    def test_decompose_for_multi_deliverable(self):
        s = router.select_model(_c(40, deliverables=["website", "logo", "video"]), reg(), cfg())
        self.assertEqual(s["action"], "decompose")


class Escalation(unittest.TestCase):
    def na(self, **u):
        base = {"model": "sonnet", "attempts_on_model": 1, "escalations": 0, "result": "failed_tests"}
        base.update(u)
        return router.next_action(base, reg(), cfg())

    def test_retry_once(self):
        self.assertEqual(self.na()["action"], "retry")

    def test_escalate_after_retry(self):
        n = self.na(attempts_on_model=2)
        self.assertEqual((n["action"], n["model"]), ("escalate", "opus"))

    def test_escalation_limit(self):
        self.assertEqual(self.na(attempts_on_model=2, escalations=2)["action"], "report_limitation")

    def test_no_higher_model(self):
        self.assertEqual(self.na(model="opus", attempts_on_model=2)["action"], "report_limitation")

    def test_stop_on_billing_auth_rate(self):
        for r in ("billing_error", "auth_error", "rate_limited", "budget_cap"):
            self.assertEqual(self.na(result=r)["action"], "stop")

    def test_never_escalate_refusal(self):
        self.assertEqual(self.na(result="refusal")["action"], "stop")
        self.assertEqual(self.na(result="unsafe")["action"], "stop")

    def test_side_effects_checked_first(self):
        self.assertEqual(self.na(side_effects_possible=True)["action"], "check_side_effects")

    def test_capability_mismatch_skips_retry(self):
        self.assertEqual(self.na(result="capability_mismatch")["action"], "escalate")

    def test_deescalate(self):
        n = self.na(model="opus", result="success", remaining_routine=True)
        self.assertEqual((n["action"], n["model"]), ("deescalate", "haiku"))

    def test_done(self):
        self.assertEqual(self.na(result="success")["action"], "done")


class Hook(unittest.TestCase):
    def setUp(self):
        os.environ.pop("AMR_INTERNAL", None)
        if router.PAUSE_FLAG.exists():
            router.PAUSE_FLAG.unlink()

    def call(self, prompt, session="s1"):
        return router.hook_main(json.dumps({"session_id": session, "prompt": prompt, "hook_event_name": "UserPromptSubmit"}))

    def test_outputs_valid_json(self):
        out = json.loads(self.call("Build a website with tests", "h1"))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("AMR", ctx)
        self.assertLess(len(ctx), 900)

    def test_recursion_guard(self):
        os.environ["AMR_INTERNAL"] = "1"
        try:
            self.assertEqual(self.call("Build a website", "h2"), "")
        finally:
            os.environ.pop("AMR_INTERNAL")

    def test_internal_marker_skipped(self):
        self.assertEqual(self.call(router.INTERNAL_MARKER + " Build a website", "h3"), "")

    def test_pause(self):
        router.STATE_DIR.mkdir(parents=True, exist_ok=True)
        router.PAUSE_FLAG.write_text("x")
        try:
            self.assertEqual(self.call("Build a website", "h4"), "")
        finally:
            router.PAUSE_FLAG.unlink()

    def test_duplicate_suppressed(self):
        self.assertTrue(self.call("Debug the crash in the parser", "h5"))
        self.assertEqual(self.call("Debug the crash in the parser", "h5"), "")

    def test_followup_inherits_context(self):
        self.call("Debug this intermittent race condition in our multi-service pipeline and add tests", "h6")
        out = json.loads(self.call("yes do it", "h6"))
        self.assertIn("followup:debugging", out["hookSpecificOutput"]["additionalContext"])

    def test_malformed_stdin_never_raises(self):
        for bad in ("", "not json", "[]", json.dumps({"prompt": 5})):
            self.assertEqual(router.hook_main(bad), "")

    def test_bom_prefixed_stdin(self):
        payload = "﻿" + json.dumps({"session_id": "h9", "prompt": "Build a website with tests"})
        self.assertIn("AMR", router.hook_main(payload))

    def test_fast_path(self):
        self.assertIn("fast path", self.call("hello", "h7"))

    def test_privacy_no_raw_prompt_stored(self):
        marker = "unique-marker-phrase-8841"
        self.call(f"Refactor the code that handles {marker}", "h8")
        con = sqlite3.connect(str(router.DB_PATH))
        dump = "\n".join(con.iterdump())
        self.assertNotIn(marker, dump)
        self.assertNotIn("h8", dump)  # session ids are hashed too
        for p in (router.STATE_DIR / "sessions").glob("*.json"):
            self.assertNotIn(marker, p.read_text())


class Storage(unittest.TestCase):
    def test_schema_version(self):
        con = router.db()
        self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")

    def test_retention_purge(self):
        con = router.db()
        con.execute("INSERT INTO routing(ts,task_id,evidence_type,mode) VALUES('2000-01-01T00:00:00+00:00','old','test','test')")
        con.commit()
        self.assertGreaterEqual(router.purge(con, 30), 1)
        self.assertIsNone(con.execute("SELECT 1 FROM routing WHERE task_id='old'").fetchone())

    def test_policy_snapshot_and_rollback(self):
        saved = router.policy_snapshot("test")
        p = router.ROUTER_DIR / "config.json"
        changed = json.loads(p.read_text())
        changed["thresholds"]["haiku"] = [0, 30]
        p.write_text(json.dumps(changed))
        self.assertTrue(router.policy_rollback(saved))
        self.assertEqual(cfg()["thresholds"]["haiku"], [0, 25])

    def test_learning_needs_verified_samples(self):
        con = router.db()
        for _ in range(25):
            con.execute("INSERT INTO routing(ts,task_id,evidence_type,mode,category,selected,outcome) "
                        "VALUES(?,?,?,?,?,?,?)", (router.now_iso(), "x", "recommended", "native_hook", "coding", "sonnet", "failure"))
        con.commit()
        self.assertEqual(router.learn(con)["proposals"], [])  # unverified records never drive learning
        for _ in range(25):
            con.execute("INSERT INTO routing(ts,task_id,evidence_type,mode,category,selected,outcome) "
                        "VALUES(?,?,?,?,?,?,?)", (router.now_iso(), "y", "verified_launcher", "launcher_run", "coding", "sonnet", "failure"))
        con.commit()
        props = router.learn(con)["proposals"]
        self.assertTrue(props and props[0]["requires_user_approval"])


class Billing(unittest.TestCase):
    def _profile(self, extra_enabled):
        d = Path(tempfile.mkdtemp())
        (d / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {"fetchedAtMs": 0, "utilization": {
            "extra_usage": {"is_enabled": extra_enabled, "disabled_reason": None if extra_enabled else "out_of_credits"},
            "spend": {"enabled": extra_enabled}}}}))
        return d

    def test_api_key_blocks(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test", "USERPROFILE": str(self._profile(False))}):
            self.assertFalse(router.billing_guard()["ok"])

    def test_gateway_blocks(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://gateway.example", "USERPROFILE": str(self._profile(False))}):
            self.assertFalse(router.billing_guard()["ok"])

    def test_extra_usage_enabled_blocks(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": str(self._profile(True))}):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertFalse(router.billing_guard()["ok"])

    def test_unreadable_state_blocks(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": tempfile.mkdtemp()}):
            g = router.billing_guard()
            self.assertFalse(g["ok"])

    def test_clean_state_passes(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["USERPROFILE"] = str(self._profile(False))
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(router.billing_guard()["ok"])

    def test_child_env_scrubbed(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_SIMPLE": "1", "ANTHROPIC_API_KEY": "x",
                                          "CLAUDE_CODE_SUBAGENT_MODEL": "haiku"}):
            e = router.child_env("sonnet")
            self.assertNotIn("CLAUDECODE", e)
            self.assertNotIn("CLAUDE_CODE_SIMPLE", e)
            self.assertNotIn("ANTHROPIC_API_KEY", e)
            self.assertEqual(e["CLAUDE_CODE_SUBAGENT_MODEL"], "haiku")
            self.assertEqual(e["AMR_MAIN_MODEL"], "sonnet")

    def test_result_classification(self):
        cr = router.classify_result
        self.assertEqual(cr({"is_error": True, "text": "You're out of usage credits.", "rc": 1, "api_key_source": "none"}), "billing_error")
        self.assertEqual(cr({"is_error": True, "text": "Usage limit reached, try again at 5pm", "rc": 1}), "rate_limited")
        self.assertEqual(cr({"is_error": False, "text": "OK", "rc": 0, "api_key_source": "none"}), "success")
        self.assertEqual(cr({"is_error": False, "text": "OK", "rc": 0, "api_key_source": "ANTHROPIC_API_KEY"}), "billing_error")
        self.assertEqual(cr({"is_error": True, "subtype": "error_max_budget_usd", "text": None, "rc": 1}), "budget_cap")

    def test_actual_model_evidence(self):
        r = {"init_model": "claude-sonnet-5-5", "model_usage": {"claude-haiku-5-5": {}, "claude-sonnet-5-5": {}}}
        self.assertEqual(router.actual_model_from(r, "claude-sonnet-5-5"), "claude-sonnet-5-5")
        self.assertIsNone(router.actual_model_from({"init_model": "x", "model_usage": {"claude-haiku-5-5": {}}}, "claude-opus-5-5"))

    def test_fable_override_refused_without_model_call(self):
        with mock.patch.object(router, "run_once") as ro, mock.patch("sys.stdout", new_callable=io.StringIO):
            rc = router.main(["run", "hello", "--model", "fable"])
            self.assertEqual(rc, 2)
            ro.assert_not_called()

    def test_risky_run_needs_authorization(self):
        with mock.patch.object(router, "run_once") as ro, mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(router.main(["run", "Place a live order on my broker account"]), 3)
            ro.assert_not_called()

    def test_dry_run_calls_no_model(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["USERPROFILE"] = str(self._profile(False))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(router, "run_once") as ro, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(router.main(["run", "Translate hello into Dutch", "--dry-run"]), 0)
            ro.assert_not_called()

    def test_escalation_loop_with_mocked_runs(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["USERPROFILE"] = str(self._profile(False))
        fail = {"rc": 1, "latency_ms": 5, "init_model": "claude-sonnet-5-5", "api_key_source": "none",
                "model_usage": {"claude-sonnet-5-5": {}}, "text": "partial", "is_error": True, "subtype": "error_during_execution"}
        ok = {"rc": 0, "latency_ms": 5, "init_model": "claude-opus-5-5", "api_key_source": "none",
              "model_usage": {"claude-opus-5-5": {"inputTokens": 3, "outputTokens": 1}}, "text": "done", "is_error": False, "subtype": "success"}
        seq = [fail, fail, ok]
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(router, "run_once", side_effect=lambda *a, **k: seq.pop(0)) as ro, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            rc = router.main(["run", "Debug the crash in the parser and add tests"])
        self.assertEqual(rc, 0)
        self.assertEqual([c.args[1] for c in ro.call_args_list], ["sonnet", "sonnet", "opus"])
        self.assertIn("verified launcher: claude-opus-5-5", out.getvalue())

    def test_billing_error_stops_loop(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["USERPROFILE"] = str(self._profile(False))
        bill = {"rc": 1, "latency_ms": 5, "init_model": "claude-sonnet-5-5", "api_key_source": "none", "model_usage": {},
                "text": "You're out of usage credits.", "is_error": True, "subtype": "success"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(router, "run_once", return_value=bill) as ro, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(router.main(["run", "Debug the crash in the parser"]), 5)
        self.assertEqual(ro.call_count, 1)


class SimulatorIsolation(unittest.TestCase):
    def test_simulate_endpoint_writes_nothing_and_calls_no_model(self):
        sys.path.insert(0, str(CODE / "dashboard"))
        server = importlib.import_module("server")
        con = router.db()
        before = con.execute("SELECT COUNT(*) FROM routing").fetchone()[0]
        with mock.patch.object(router, "run_once") as ro, mock.patch("subprocess.run") as sp:
            res = server.api_simulate({"levels": {d: 2 for d in D}})
            res2 = server.api_classify({"text": "Build a website with tests"})
            ro.assert_not_called()
            sp.assert_not_called()
        self.assertEqual(res["score"], 50)
        self.assertEqual(res["selection"]["selected"], "sonnet")
        self.assertTrue(res["simulated"] and res2["simulated"])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM routing").fetchone()[0], before)

    def test_simulate_rejects_bad_levels(self):
        server = importlib.import_module("server")
        self.assertIn("error", server.api_simulate({"levels": {"reasoning": 9}}))


if __name__ == "__main__":
    unittest.main()
