"""Offline tests: live usage reading, gating, one-run streaming, model watch, hook claim."""
import json
import os
import time
import unittest
from unittest import mock

from ._env import router, fresh_usage

usage, modelwatch = router.usage, router.modelwatch


def cfg():
    return router.load_config()


def state():
    return router.STATE_DIR


class Base(unittest.TestCase):
    def setUp(self):
        for f in ("usage.json", "usage-probe-disabled", "observed-models.json"):
            (state() / f).unlink(missing_ok=True)

    def tearDown(self):
        self.setUp()
        fresh_usage()


def probing(mode="ok"):
    return mock.patch.dict(os.environ, {"AMR_USAGE_PROBE": "1", "FAKE_MODE": mode})


class Probe(Base):
    def test_structured_report(self):
        with probing():
            v = router.usage_view(force=True)
        self.assertTrue(v["known"])
        self.assertEqual(v["source"], "usage_command")
        self.assertEqual([w["percent"] for w in v["windows"]], [12, 34, 99])
        self.assertIs(v["extra_usage_enabled"], False)

    def test_text_fallback(self):
        with probing("usage_text"):
            v = router.usage_view(force=True)
        self.assertEqual((v["source"], [w["percent"] for w in v["windows"]]), ("usage_text", [5, 6]))
        self.assertIsNone(v["extra_usage_enabled"])

    def test_unreadable_stays_unknown(self):
        with probing("usage_broken"):
            v = router.usage_view(force=True)
        self.assertFalse(v["known"])
        self.assertEqual(v["windows"], [])

    def test_costly_probe_switches_probing_off(self):
        with probing("costly_usage"):
            v = router.usage_view(force=True)
            self.assertFalse(v["known"])
            self.assertTrue(usage.disabled_flag(state()).exists())
            self.assertIn("switched off", router.usage_view(force=True)["problem"])

    def test_fresh_reading_is_not_probed_again(self):
        fresh_usage()
        with probing(), mock.patch.object(usage, "probe") as p:
            router.usage_view(refresh=True)
        p.assert_not_called()

    def test_stale_and_expired_are_not_known(self):
        fresh_usage()
        self.assertTrue(usage.view(usage.load(state()), cfg())["known"])
        self.assertFalse(usage.view(usage.load(state()), cfg(), now=time.time() + 301)["known"])
        fresh_usage(resets_in=-5)
        self.assertFalse(router.usage_view()["known"])

    def test_event_updates_cache(self):
        usage.record_event(state(), {"status": "allowed", "unifiedWindows": {
            "five_hour": {"utilization": 0.04, "resetsAt": time.time() + 9},
            "seven_day": {"utilization": 0.68, "resetsAt": time.time() + 9}}})
        v = router.usage_view()
        self.assertTrue(v["known"])
        self.assertEqual(sorted(w["percent"] for w in v["windows"]), [4.0, 68.0])


class Gate(Base):
    def g(self, alias="sonnet", essential=True):
        return router.usage_gate(alias, router.load_registry(), essential, refresh=False)

    def test_low_usage_allows_all(self):
        fresh_usage()
        self.assertTrue(self.g("opus", False)["allowed"])

    def test_unknown_blocks_opus_and_nonessential_only(self):
        self.assertFalse(self.g("opus")["allowed"])
        self.assertFalse(self.g("haiku", essential=False)["allowed"])
        self.assertTrue(self.g("sonnet")["allowed"])
        self.assertEqual(self.g("sonnet")["state"], "unknown")

    def test_restricted_band(self):
        fresh_usage(session=85)
        self.assertFalse(self.g("opus")["allowed"])
        self.assertFalse(self.g("sonnet", False)["allowed"])
        self.assertTrue(self.g("sonnet")["allowed"])

    def test_exhausted_blocks_everything_and_gives_reset(self):
        fresh_usage(session=96)
        g = self.g("haiku")
        self.assertEqual((g["allowed"], g["state"]), (False, "exhausted"))
        self.assertGreater(g["resume_at"], time.time())

    def test_scoped_model_window_only_hits_that_model(self):
        with probing():
            router.usage_view(force=True)
        self.assertFalse(self.g("opus")["allowed"])
        self.assertTrue(self.g("sonnet", False)["allowed"])

    def test_scoped_window_matches_by_family(self):
        fresh_usage()
        r = usage.load(state())
        r["windows"].append({"kind": "weekly_scoped", "model": "Claude Opus models", "percent": 99,
                             "resets_at": time.time() + 99, "fetched_at": time.time()})
        usage.save(state(), r)
        self.assertFalse(self.g("opus")["allowed"])
        self.assertTrue(self.g("sonnet", False)["allowed"])

    def test_chat_is_not_told_to_delegate_when_restricted(self):
        import mcp_server
        fresh_usage(session=90)
        res = mcp_server.tool_route({"request": "Do a security audit of the repository for vulnerabilities with an independent review",
                                     "current_model": "Sonnet 5.5"})["structuredContent"]
        self.assertEqual(res["next_step"], "answer_yourself")
        self.assertIn("held back", res["usage_note"])

    def test_extra_usage_on_blocks_and_fails_billing_guard(self):
        fresh_usage(extra=True)
        self.assertEqual(self.g("haiku")["state"], "billing")
        self.assertFalse(router.billing_guard()["ok"])

    def test_older_high_figure_still_blocks_until_reset(self):
        fresh_usage(session=90)
        v = usage.view(usage.load(state()), cfg(), now=time.time() + 900)
        self.assertEqual(usage.gate(v, "Opus 5.5", 3, True, cfg())["state"], "restricted")

    def test_hook_warns_against_delegating_when_restricted(self):
        fresh_usage(session=96)
        out = router.hook_main(json.dumps({"session_id": "s-warn", "prompt": "Debug why the export job fails and fix the code"}))
        self.assertIn("Usage protection", out)

    def test_execute_blocks_before_any_run(self):
        fresh_usage(session=99)
        c = router.classify("Rename this variable in my python script")
        sel = router.select_model(c, router.load_registry(), cfg())
        with mock.patch.object(router, "run_once") as ro:
            out = router.execute("x", c, sel, cfg(), router.load_registry(), ".")
        ro.assert_not_called()
        self.assertEqual(out["status"], "blocked_usage")
        self.assertIsNotNone(out["resume_at"])


class OneRun(Base):
    def run_mode(self, mode, **kw):
        fresh_usage()
        with mock.patch.dict(os.environ, {"FAKE_MODE": mode}):
            return router.run_once("hello", "haiku", ".", cfg(), **kw)

    def test_advisor_is_switched_off_for_workers(self):
        seen = json.loads(self.run_mode("ok")["text"])
        self.assertEqual((seen["advisor_off"], seen["internal"]), ("1", "1"))

    def test_rate_limit_stops_with_reset(self):
        r = self.run_mode("rate_limited")
        self.assertEqual(router.classify_result(r), "rate_limited")
        self.assertGreater(r["rate_limit"]["resetsAt"], time.time())

    def test_overage_is_killed_at_once(self):
        r = self.run_mode("overage")
        self.assertLess(r["latency_ms"], 20000)
        self.assertEqual(router.classify_result(r), "billing_error")

    def test_cancel_kills_the_process(self):
        t0 = time.time()
        r = self.run_mode("sleep", should_cancel=lambda: time.time() - t0 > 1)
        self.assertLess(time.time() - t0, 20)
        self.assertEqual(router.classify_result(r), "cancelled")

    def test_timeout(self):
        r = self.run_mode("sleep", timeout=1)
        self.assertEqual(router.classify_result(r), "timeout")


class ModelWatch(Base):
    def test_drift_is_flagged_and_overlaid(self):
        w = modelwatch.observe(state(), "sonnet", "claude-sonnet-5-5", "claude-sonnet-6", "success")
        self.assertTrue(w)
        self.assertEqual(router.load_registry()["models"]["sonnet"]["resolved_id"], "claude-sonnet-6")

    def test_wrong_family_never_overlays(self):
        w = modelwatch.observe(state(), "opus", "claude-opus-5-5", "claude-sonnet-5-5", "success")
        self.assertIn("different model family", w[0])
        self.assertEqual(router.load_registry()["models"]["opus"]["resolved_id"], "claude-opus-5-5")

    def test_unavailable_alias_is_skipped_then_returns(self):
        modelwatch.observe(state(), "haiku", "claude-haiku-5-5", None, "model_unavailable")
        self.assertFalse(router.eligible(router.load_registry()["models"]["haiku"])[0])
        later = modelwatch.apply(state(), router.load_json("model-registry.json", router.ROUTER_DIR),
                                 now=time.time() + modelwatch.UNAVAILABLE_S + 1)
        self.assertTrue(later["models"]["haiku"]["available"])

    def test_observation_never_enables_fable(self):
        modelwatch.observe(state(), "fable", "claude-fable-5-2", "claude-fable-5-2", "success")
        self.assertFalse(router.eligible(router.load_registry()["models"]["fable"])[0])

    def test_unavailable_model_falls_back_upward(self):
        n = router.next_action({"model": "haiku", "attempts_on_model": 1, "escalations": 0,
                                "result": "model_unavailable"}, router.load_registry(), cfg())
        self.assertEqual((n["action"], n["model"]), ("escalate", "sonnet"))


class HookClaim(Base):
    def test_parallel_registrations_produce_one_record(self):
        payload = json.dumps({"session_id": "s-claim", "prompt": "Explain why this build fails"})
        self.assertTrue(router.claim_prompt("s-claim", router.private_hash("Explain why this build fails"), 10))
        self.assertEqual(router.hook_main(payload, "plugin"), "")

    def test_plugin_source_is_recorded(self):
        router.hook_main(json.dumps({"session_id": "s-plug", "prompt": "Explain how DNS works"}), "plugin")
        con = router.db()
        self.assertTrue(con.execute("SELECT mode FROM routing ORDER BY id DESC LIMIT 1").fetchone()[0].startswith("plugin_hook/"))
        con.close()
