"""Cross-layout behavior, independent outcome checks and paired regression metrics."""
from dataclasses import replace
import unittest

from examples.deploy_guard.benchmark import expected_outcome, run_task_aware
from examples.deploy_guard.scenarios import get_scenario
from examples.player import run_case
from task_aware import compare_stages


class TransferTests(unittest.TestCase):
    def test_three_layouts_use_the_same_semantic_actions(self):
        for name in ("bar", "corner", "float"):
            with self.subTest(layout=name):
                r = run_case(name)
                self.assertTrue(r["gv"])
                self.assertEqual(r["actions"], ["open_player", "next_track"])
                self.assertEqual((r["opens"], r["skips"], r["track"]), (1, 1, 2))

    def test_unknown_ambiguous_or_expired_windows_never_tapped(self):
        for name in ("unknown", "ambiguous", "stale"):
            with self.subTest(layout=name):
                r = run_case(name)
                self.assertFalse(r["gv"])
                self.assertEqual((r["opens"], r["skips"], r["track"]), (0, 0, 1))
                self.assertEqual(r["reason"], "STALE_UI" if name == "stale" else "NO_UNIQUE_ENTRY")

    def test_lost_ack_verifies_without_replaying(self):
        r = run_case("lost_ack")
        self.assertTrue(r["recovered"] and r["gv"])
        self.assertEqual((r["skips"], r["track"]), (1, 2))

    def test_delivered_tap_does_not_prove_changed_track(self):
        r = run_case("no_effect")
        self.assertFalse(r["gv"])
        self.assertEqual((r["skips"], r["track"], r["reason"]), (1, 1, "TRACK_MISMATCH"))

    def test_paired_regressions_cannot_cancel_each_other(self):
        report, _ = run_task_aware()
        baseline = replace(report, scenarios=3, verified=2, fixture_results={"a": True, "b": False, "c": True})
        after = replace(baseline, fixture_results={"a": False, "b": True, "d": True})
        summary = compare_stages([baseline, after])["improvement_vs_baseline"]
        self.assertFalse(summary["verify_rate_regression"])
        self.assertTrue(summary["fixture_regression"])
        pairs = summary["fixture_comparison"]
        self.assertEqual((pairs["lost"], pairs["gained"], pairs["missing"], pairs["added"]),
                         (["a"], ["b"], ["c"], ["d"]))

    def test_deploy_oracle_rejects_healthy_unexpected_release(self):
        sc = get_scenario("clean_deploy")
        self.assertFalse(expected_outcome(sc, dict(sc, running_ver=sc["prev_version"])))
        sc = get_scenario("bad_release_rollback")
        self.assertFalse(expected_outcome(sc, dict(sc, running_ver=sc["prev_version"])))
        self.assertTrue(expected_outcome(sc, dict(sc, running_ver=sc["prev_version"], rolled_back=True)))

    def test_all_sixteen_condition_combinations_ignore_name_and_order(self):
        from itertools import product
        cases = []
        for ix, (busy, missing, migration, broken) in enumerate(product((False, True), repeat=4)):
            cases.append(dict(get_scenario("clean_deploy"), name=f"variant-{ix}",
                              port_busy=busy, stale_pid=44 if busy else None,
                              config_valid=not missing, missing_key="CONFIG" if missing else None,
                              needs_migration=migration, new_version_broken=broken))
        for order in (cases, cases[::-1]):
            result, _ = run_task_aware(scenarios=order)
            self.assertEqual(result.fixture_results, {s["name"]: True for s in cases})

    def test_healthy_rollback_does_not_meet_deploy_only_target(self):
        sc = get_scenario("bad_release_rollback")
        env = dict(sc, running_ver=sc["prev_version"], rolled_back=True)
        self.assertFalse(expected_outcome(sc, env, expected="deploy"))
        self.assertTrue(expected_outcome(sc, env, expected="rollback"))

    def test_controlled_benchmark(self):
        full, _ = run_task_aware(auto=False, compact=False)
        compact, _ = run_task_aware(auto=False, compact=True)
        fast, _ = run_task_aware(auto=True, compact=True)
        detailed, _ = run_task_aware(auto=True, compact=False)
        for result in (full, compact, fast, detailed):
            self.assertTrue(result.fixture_results and all(result.fixture_results.values()))
            self.assertEqual(result.false_positives, 0)
        self.assertEqual(compact.agent_turns, full.agent_turns)
        self.assertEqual(detailed.agent_turns, fast.agent_turns)
        self.assertLess(fast.agent_turns, compact.agent_turns)
        self.assertLess(compact.total_output_bytes, full.total_output_bytes)
        self.assertLess(fast.total_output_bytes, detailed.total_output_bytes)
