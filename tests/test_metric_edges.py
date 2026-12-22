"""Edge-case regression tests for metrics, trace analysis, and report validation."""

from __future__ import annotations

import json
import tempfile
import unittest

from task_aware import ActionSpec, RunReport, TaskEngine, TaskStore, TransitionResult, compare_stages
from task_aware.metrics import analyze_trace, path_product, render_markdown_table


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


if __name__ == "__main__":
    unittest.main()
