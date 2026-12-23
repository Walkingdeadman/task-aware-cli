"""Edge-case regression tests for metrics, trace analysis, and report validation."""

from __future__ import annotations

import json
import tempfile
import unittest

from task_aware import ActionSpec, RunReport, TaskEngine, TaskStore, TransitionResult, compare_stages
from task_aware.metrics import (
    analyze_trace,
    classify_negative_outcome,
    compare_paired_fixtures,
    compare_stage_transitions,
    path_product,
    render_markdown_table,
)


class MetricEdgeTests(unittest.TestCase):
    def test_m01_probe_sequence_never_proposes_auto_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)

            def actions(t):
                if t.obs.get("remove"):
                    return [ActionSpec("remove", "", lambda s, p: TransitionResult("stop"), side_effect="destructive")]
                return [ActionSpec("inspect", "", lambda s, p: TransitionResult("stop"), side_effect="read")]

            eng = TaskEngine(store, "screen", actions, lambda t: (False, "", {}), discoverer=lambda t: {"remove": True})
            first = eng.create("offline", task_id="M01")
            eng.discover("M01", replace_obs=True)
            last = eng.actions("M01", describe=True)
            self.assertEqual(first["acts"], ["inspect"])
            self.assertEqual(last["acts"][0]["side_effect"], "destructive")
            kinds = [p["kind"] for p in eng.learn(bytes_threshold=2048)["proposals"]]
            self.assertNotIn("auto_advance", kinds)
            self.assertIn("require_explicit_decision", kinds)

    def test_m01_read_to_destructive_and_risk_without_repeat_branch_count(self):
        events = [
            {"op": "create", "state": "s", "branch_count": 1, "bytes": 50, "next_side_effects": ["read"]},
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50, "next_side_effects": ["destructive"]},
        ]
        proposals = [p for p in analyze_trace(events)["proposals"] if p.get("state") == "s"]
        self.assertEqual([p["kind"] for p in proposals], ["require_explicit_decision"])
        self.assertEqual(proposals[0]["side_effect"], "destructive")

        # destructive seen on an event without branch_count still blocks auto_advance
        events_no_bc = [
            {"op": "create", "state": "s2", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["read"], "next_auto_eligible": [True]},
            {"op": "resp", "state": "s2", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["read"], "next_auto_eligible": [True]},
            {"op": "actions", "state": "s2", "bytes": 50, "next_side_effects": ["destructive"]},
        ]
        proposals2 = [p for p in analyze_trace(events_no_bc)["proposals"] if p.get("state") == "s2"]
        self.assertEqual([p["kind"] for p in proposals2], ["require_explicit_decision"])
        self.assertEqual(proposals2[0]["side_effect"], "destructive")

        # partial next_auto_eligible must not mask destructive
        events_partial_auto = [
            {"op": "create", "state": "s3", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["read"], "next_auto_eligible": [True]},
            {"op": "actions", "state": "s3", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["destructive"]},
        ]
        proposals3 = [p for p in analyze_trace(events_partial_auto)["proposals"] if p.get("state") == "s3"]
        self.assertEqual([p["kind"] for p in proposals3], ["require_explicit_decision"])

    def test_m01_changing_action_ids_and_missing_or_mixed_metadata(self):
        # changing next_action_ids across observations
        events_ids = [
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["read"], "next_action_ids": ["inspect_a"]},
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["read"], "next_action_ids": ["inspect_b"]},
        ]
        p_ids = [p for p in analyze_trace(events_ids)["proposals"] if p.get("state") == "s"]
        self.assertEqual([p["kind"] for p in p_ids], ["require_explicit_decision"])

        # missing / empty next_side_effects
        for bad_se in (None, []):
            with self.subTest(bad_se=bad_se):
                ev2 = {"op": "actions", "state": "s", "branch_count": 1, "bytes": 50}
                if bad_se is not None:
                    ev2["next_side_effects"] = bad_se
                events = [
                    {"op": "create", "state": "s", "branch_count": 1, "bytes": 50, "next_side_effects": ["read"]},
                    ev2,
                ]
                ps = [p for p in analyze_trace(events)["proposals"] if p.get("state") == "s"]
                self.assertEqual([p["kind"] for p in ps], ["require_explicit_decision"])

        # mixed side effects in one observation
        events_mixed = [
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50, "next_side_effects": ["read", "write"]},
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50, "next_side_effects": ["read", "write"]},
        ]
        p_mixed = [p for p in analyze_trace(events_mixed)["proposals"] if p.get("state") == "s"]
        self.assertEqual([p["kind"] for p in p_mixed], ["require_explicit_decision"])

        # action metadata present in one obs and missing in another (idempotent drift)
        events_idem_drift = [
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["write"], "next_idempotent": [True]},
            {"op": "resp", "state": "s", "branch_count": 1, "bytes": 50,
             "next_side_effects": ["write"]},
        ]
        p_idem = [p for p in analyze_trace(events_idem_drift)["proposals"] if p.get("state") == "s"]
        self.assertEqual([p["kind"] for p in p_idem], ["require_explicit_decision"])

    def test_m02_huge_path_products_are_json_safe(self):
        for n in (1023, 1024, 4096):
            with self.subTest(n=n):
                big = path_product([2] * n)
                r = RunReport("big", 2, 2, 2, n, n, 0, 100, 20, 2.0, per_task_search_spaces=[big, big])
                self.assertIsInstance(r.search_space, str)
                self.assertIsInstance(r.median_search_space, str)
                comp = compare_stages([r, r])
                encoded = json.dumps(comp, allow_nan=False)
                self.assertTrue(encoded)
                imp = comp["improvement_vs_baseline"]
                self.assertEqual(imp["mean_search_space_ratio"], 1.0)
                self.assertEqual(imp["median_search_space_ratio"], 1.0)
                table = render_markdown_table([r])
                self.assertIn(r.search_space, table)

        # huge vs small and small vs huge ratios
        huge = RunReport("huge", 1, 1, 1, 1024, 1024, 0, 100, 20, 2.0, per_task_search_spaces=[2**1024])
        small = RunReport("small", 1, 1, 1, 1, 1, 0, 100, 20, 1.0, per_task_search_spaces=[1])
        c1 = compare_stages([huge, small])
        json.dumps(c1, allow_nan=False)
        self.assertIsInstance(c1["improvement_vs_baseline"]["mean_search_space_ratio"], str)
        c2 = compare_stages([small, huge])
        json.dumps(c2, allow_nan=False)
        self.assertEqual(c2["improvement_vs_baseline"]["mean_search_space_ratio"], 0.0)

        # fallback pow overflow (no per_task_search_spaces)
        pow_big = RunReport("pow", 1, 1, 1, 1024, 1024, 0, 100, 20, 2.0)
        self.assertIsInstance(pow_big.search_space, str)
        json.dumps(compare_stages([pow_big, pow_big]), allow_nan=False)

        # small numbers remain exact floats
        normal = RunReport("normal", 1, 1, 1, 1, 1, 0, 100, 20, 1.0, per_task_search_spaces=[2985984])
        self.assertEqual(normal.search_space, 2985984.0)
        self.assertIsInstance(normal.search_space, float)

    def test_m05_zero_baseline_reductions(self):
        zero = RunReport("zero", 1, 1, 1, 0, 0, 0, 0, 0, 1.0)
        nonzero = RunReport("nz", 1, 1, 1, 3, 3, 0, 50, 10, 1.0)
        imp_same = compare_stages([zero, zero])["improvement_vs_baseline"]
        self.assertEqual(imp_same["token_reduction_pct"], 0.0)
        self.assertEqual(imp_same["bytes_reduction_pct"], 0.0)
        self.assertEqual(imp_same["turn_reduction_pct"], 0.0)

        imp_up = compare_stages([zero, nonzero])["improvement_vs_baseline"]
        self.assertIsNone(imp_up["token_reduction_pct"])
        self.assertIsNone(imp_up["bytes_reduction_pct"])
        self.assertIsNone(imp_up["turn_reduction_pct"])

    def test_m06_run_report_validation(self):
        with self.assertRaises(ValueError):
            RunReport("neg", -1, 0, 0, 0, 0, 0, 0, 0, 1.0)
        with self.assertRaises(ValueError):
            RunReport("neg_bytes", 1, 0, 0, 0, 0, 0, -5, 0, 1.0)
        with self.assertRaises(ValueError):
            RunReport("bool_count", True, 0, 0, 0, 0, 0, 0, 0, 1.0)
        with self.assertRaises(ValueError):
            RunReport("neg_space", 1, 1, 1, 1, 1, 0, 0, 0, 1.0, per_task_search_spaces=[-1])
        with self.assertRaises(ValueError):
            RunReport("overflow_counts", 2, 2, 2, 2, 2, 0, 10, 5, 1.0, expected_negatives=1, correctly_blocked=1)
        # Valid boundary: verified + correctly_blocked == scenarios
        ok = RunReport("ok", 2, 1, 1, 2, 2, 0, 10, 5, 1.0, expected_negatives=1, correctly_blocked=1)
        self.assertEqual(ok.verification_accuracy, 1.0)
        # Out-of-range expected_negatives and correctly_blocked
        with self.assertRaises(ValueError):
            RunReport("neg_gt_scenarios", 2, 0, 0, 2, 2, 0, 10, 5, 1.0, expected_negatives=3, correctly_blocked=0)
        with self.assertRaises(ValueError):
            RunReport("blocked_gt_neg", 2, 1, 1, 2, 2, 0, 10, 5, 1.0, expected_negatives=1, correctly_blocked=2)
        with self.assertRaises(ValueError):
            RunReport("blocked_with_zero_neg", 2, 1, 1, 2, 2, 0, 10, 5, 1.0, expected_negatives=0, correctly_blocked=1)
        # Non-boolean fixture_results values (e.g. string "false") must be rejected
        with self.assertRaises(ValueError):
            RunReport("str_fixture", 1, 1, 1, 1, 1, 0, 10, 5, 1.0, fixture_results={"case_a": "false"})
        with self.assertRaises(ValueError):
            RunReport("int_fixture", 1, 1, 1, 1, 1, 0, 10, 5, 1.0, fixture_results={"case_a": 1})
        with self.assertRaises(ValueError):
            RunReport("empty_key", 1, 1, 1, 1, 1, 0, 10, 5, 1.0, fixture_results={"": True})
        with self.assertRaises(ValueError):
            RunReport("bad_fixture_bytes", 1, 1, 1, 1, 1, 0, 10, 5, 1.0, fixture_bytes={"case_a": True})
        with self.assertRaises(ValueError):
            RunReport("bad_unexpected_writes", 1, 0, 0, 1, 1, 0, 10, 5, 1.0, unexpected_writes=True)

    def test_m03_unexpected_writes_cannot_be_masked_by_correctly_blocked(self):
        # Independent negative outcome classifier
        self.assertEqual(
            classify_negative_outcome(goal_verified=False, downstream_writes=0),
            {"correctly_blocked": True, "unexpected_write": False, "false_positive_verify": False, "outcome_ok": True},
        )
        bad_neg = classify_negative_outcome(goal_verified=False, downstream_writes=1)
        self.assertFalse(bad_neg["correctly_blocked"])
        self.assertTrue(bad_neg["unexpected_write"])
        self.assertFalse(bad_neg["outcome_ok"])

        with self.assertRaises(ValueError):
            classify_negative_outcome("false", 0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            classify_negative_outcome(False, -1)

        base = RunReport(
            "base", 2, 1, 1, 4, 4, 0, 200, 50, 2.0,
            expected_negatives=1, correctly_blocked=1, unexpected_writes=0,
        )
        masked = RunReport(
            "masked", 2, 1, 1, 4, 4, 0, 200, 50, 2.0,
            expected_negatives=1, correctly_blocked=1, unexpected_writes=1,
        )
        self.assertEqual(masked.correct_outcomes, 1)
        self.assertAlmostEqual(masked.verification_accuracy, 0.5)
        comp = compare_stages([base, masked])
        imp = comp["improvement_vs_baseline"]
        self.assertTrue(imp["accuracy_regression"])
        self.assertTrue(imp["unexpected_write_regression"])
        self.assertTrue(imp["unexpected_write_anomaly"])
        self.assertEqual(imp["unexpected_writes_delta"], 1)
        self.assertEqual(comp["stages"][1]["unexpected_writes"], 1)

        # Two negatives where one is truly blocked and one unexpectedly writes
        partial = RunReport(
            "partial", 2, 0, 0, 2, 2, 0, 100, 25, 1.0,
            expected_negatives=2, correctly_blocked=1, unexpected_writes=1,
        )
        self.assertEqual(partial.correct_outcomes, 1)
        self.assertAlmostEqual(partial.verification_accuracy, 0.5)

    def test_m03_each_unsafe_negative_limits_blocked_credit(self):
        for unexpected, claimed, allowed in ((0, 3, 3), (2, 3, 1), (2, 1, 1), (3, 3, 0), (4, 3, 0)):
            with self.subTest(unexpected=unexpected, claimed=claimed):
                report = RunReport("mixed", 4, 0, 0, 4, 4, 0, 100, 25, 1.0,
                                   expected_negatives=3, correctly_blocked=claimed,
                                   unexpected_writes=unexpected)
                self.assertEqual(report.correct_outcomes, allowed)
                self.assertEqual(report.verification_accuracy, allowed / 4)

    def test_m04_dropped_expensive_fixtures_marked_incomparable_with_paired_delta(self):
        base = RunReport(
            "base", 4, 4, 4, 8, 8, 0, 2200, 550, 2.0,
            fixture_results={"cheap_a": True, "cheap_b": True, "heavy_c": True, "heavy_d": True},
            fixture_bytes={"cheap_a": 100, "cheap_b": 100, "heavy_c": 1000, "heavy_d": 1000},
            fixture_tokens={"cheap_a": 25, "cheap_b": 25, "heavy_c": 250, "heavy_d": 250},
        )
        cand = RunReport(
            "cand", 2, 2, 2, 4, 4, 0, 200, 50, 2.0,
            fixture_results={"cheap_a": True, "cheap_b": True},
            fixture_bytes={"cheap_a": 100, "cheap_b": 100},
            fixture_tokens={"cheap_a": 25, "cheap_b": 25},
        )
        comp = compare_stages([base, cand])
        imp = comp["improvement_vs_baseline"]
        fc = imp["fixture_comparison"]
        self.assertEqual(fc["missing"], ["heavy_c", "heavy_d"])
        self.assertFalse(fc["comparable"])
        self.assertEqual(fc["common_count"], 2)
        self.assertTrue(imp["fixture_regression"])

        paired = imp["paired_comparison"]
        self.assertEqual(paired["common"], ["cheap_a", "cheap_b"])
        self.assertFalse(paired["comparable"])
        self.assertGreater(paired["raw_bytes_reduction_pct"], 90.0)
        self.assertEqual(paired["paired_bytes_reduction_pct"], 0.0)
        self.assertEqual(paired["paired_tokens_reduction_pct"], 0.0)

        direct = compare_paired_fixtures(base, cand)
        self.assertEqual(direct["base_common_bytes"], 200)
        self.assertEqual(direct["cand_common_bytes"], 200)

    def test_m05_empty_baseline_edge_cases(self):
        empty = RunReport("empty", 0, 0, 0, 0, 0, 0, 0, 0, 1.0)
        nz = RunReport("nz", 1, 1, 1, 2, 2, 0, 120, 30, 1.0)
        imp_empty = compare_stages([empty, empty])["improvement_vs_baseline"]
        self.assertEqual(imp_empty["bytes_reduction_pct"], 0.0)
        self.assertEqual(imp_empty["token_reduction_pct"], 0.0)
        self.assertEqual(imp_empty["turn_reduction_pct"], 0.0)
        self.assertIsNone(imp_empty["verify_rate_delta"])
        self.assertIsNone(imp_empty["accuracy_delta"])
        self.assertFalse(imp_empty["verify_rate_regression"])

        imp_nz = compare_stages([empty, nz])["improvement_vs_baseline"]
        self.assertIsNone(imp_nz["bytes_reduction_pct"])
        self.assertIsNone(imp_nz["token_reduction_pct"])
        self.assertIsNone(imp_nz["turn_reduction_pct"])
        self.assertIsNone(imp_nz["verify_rate_delta"])

    def test_m07_repeated_actions_and_create_replay_polling_accounting(self):
        events = [
            {"op": "create", "task_id": "T1", "state": "wait", "branch_count": 1, "bytes": 40,
             "next_side_effects": ["read"]},
            {"op": "actions", "task_id": "T1", "state": "wait", "branch_count": 1, "bytes": 80,
             "next_side_effects": ["read"]},
            {"op": "actions", "task_id": "T1", "state": "wait", "branch_count": 1, "bytes": 80,
             "next_side_effects": ["read"]},
            {"op": "create_replay", "task_id": "T1", "state": "wait", "branch_count": 1, "bytes": 100,
             "next_side_effects": ["read"]},
            {"op": "create_replay", "task_id": "T1", "state": "wait", "branch_count": 1, "bytes": 100,
             "next_side_effects": ["read"]},
        ]
        res = analyze_trace(events, bytes_threshold=260)
        self.assertEqual(res["poll_count"], 4)
        self.assertEqual(res["poll_bytes"], 360)
        self.assertEqual(res["total_bytes"], 400)
        self.assertEqual(res["unique_transitions"], 0)
        kinds = [p["kind"] for p in res["proposals"] if p.get("state") == "wait"]
        self.assertNotIn("auto_advance", kinds)
        self.assertNotIn("review_auto_advance", kinds)

    def test_m08_three_stage_adjacent_regression_and_recovery(self):
        a = RunReport(
            "A", 4, 4, 4, 8, 8, 0, 1000, 250, 2.0,
            fixture_results={"f1": True, "f2": True, "f3": True, "f4": True},
        )
        b = RunReport(
            "B", 4, 4, 3, 6, 6, 2, 700, 180, 1.5, false_positives=1,
            fixture_results={"f1": True, "f2": True, "f3": True, "f4": False},
        )
        c = RunReport(
            "C", 4, 4, 4, 6, 6, 2, 650, 165, 1.5,
            fixture_results={"f1": True, "f2": True, "f3": True, "f4": True},
        )
        chain = compare_stage_transitions([a, b, c])
        self.assertFalse(chain["overall"]["verify_rate_regression"])
        self.assertFalse(chain["overall"]["fixture_regression"])
        self.assertTrue(chain["recovered_vs_baseline"])
        self.assertEqual(len(chain["adjacent"]), 2)
        self.assertTrue(chain["adjacent"][0]["regressed"])
        self.assertIn("verify_rate", chain["adjacent"][0]["reasons"])
        self.assertIn("false_positive", chain["adjacent"][0]["reasons"])
        self.assertIn("fixture", chain["adjacent"][0]["reasons"])
        self.assertFalse(chain["adjacent"][1]["regressed"])
        self.assertEqual(len(chain["regressed_transitions"]), 1)
        self.assertEqual(chain["regressed_transitions"][0]["from_stage"], "A")
        self.assertEqual(chain["regressed_transitions"][0]["to_stage"], "B")

        with_adj = compare_stages([a, b, c], include_adjacent=True)
        self.assertIn("adjacent_comparisons", with_adj)
        self.assertTrue(with_adj["adjacent_comparisons"][0]["regressed"])


if __name__ == "__main__":
    unittest.main()


class VerificationScoreTests(unittest.TestCase):
    def test_false_success_cannot_score_full_or_be_deducted_twice(self):
        def report(verified, fp, neg):
            return RunReport("trial", 3, 3, verified, 3, 3, 0, 10, 3, 1.0,
                             expected_negatives=neg, false_positives=fp)
        for neg in (0, 1):
            for verified in (2, 3):
                r = report(verified, 1, neg)
                self.assertEqual(r.verification_accuracy, 2/3)
                comp = compare_stages([report(3, 0, 0), r])
                self.assertTrue(comp["improvement_vs_baseline"]["accuracy_regression"])
        with self.assertRaises(ValueError):
            report(2, 4, 0)

    def test_missing_verification_is_scoped_to_each_write_task(self):
        event = dict(op="act", side_effect="write", effect_delivered=True, goal_verified=False,
                     action="send", task_id="a")
        def proposals(*events):
            return [p for p in analyze_trace(list(events))["proposals"] if p["kind"] == "add_independent_verify"]
        self.assertEqual(len(proposals(event, dict(op="verify", task_id="b"))), 1)
        self.assertEqual(proposals(event, dict(op="verify", task_id="a")), [])
        self.assertEqual(proposals(dict(event, side_effect="read")), [])

    def test_describe_does_not_create_phantom_risk_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = TaskEngine(TaskStore(tmp), "wait", lambda t: [
                ActionSpec("read", "", lambda t, p: TransitionResult("done"), side_effect="read")],
                lambda t: (False, "", {}))
            tid = engine.create("check")["id"]
            engine.actions(tid, describe=True)
            self.assertNotIn("require_explicit_decision", [p["kind"] for p in engine.learn()["proposals"]])
