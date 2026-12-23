import tempfile
import unittest
from pathlib import Path

from examples.minimal import routing


class RoutingReplayTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(routing.__file__).with_name("routing.csv")
        self.groups = routing.load_rows(self.path)

    def test_heldout_tradeoff_and_paired_changes(self):
        report = routing.replay(self.groups, 90, details=True)
        self.assertEqual((report["selection_cases"], report["heldout_cases"]), (144, 72))
        rows = report["heldout"]
        self.assertEqual([rows[name]["correct"] for name in routing.CONFIGS], [50, 54, 68])
        self.assertEqual(rows["3B"]["input_tokens"], 5021)
        self.assertEqual(rows["3B"]["request_seconds"], 48.395)
        self.assertEqual(rows["by_domain"]["calls_3B"], 48)
        chosen = rows["by_domain_and_format"]
        self.assertEqual(chosen["policy"], {"desk": "2B", "shop": "2B_code", "media": "3B"})
        self.assertEqual(chosen["below_target_on_selection"], ["desk", "media"])
        self.assertEqual((chosen["correct"], chosen["calls_3B"], chosen["input_tokens"],
                          chosen["request_seconds"]), (67, 24, 5280, 35.555))
        self.assertTrue(chosen["meets_target_overall"])
        self.assertEqual(chosen["lost_vs_3B"], ["x048"])
        self.assertEqual(chosen["gained_vs_3B"], [])
        strict = routing.replay(self.groups, 95)["heldout"]["by_domain_and_format"]
        self.assertFalse(strict["meets_target_overall"])
        self.assertEqual(strict["lost_vs_3B"], 1)

    def test_equal_scores_can_hide_a_regression(self):
        self.assertNotIn("format_pairs", routing.replay(self.groups, 90))
        desk = routing.replay(self.groups, 90, details=True)["format_pairs"]["desk"]
        self.assertEqual(desk, {"cases": 24, "baseline_correct": 21, "candidate_correct": 21,
                                "retained": 20, "lost": ["x041"], "gained": ["x048"]})

    def test_new_labels_and_times_cannot_change_model_choice(self):
        before = routing.replay(self.groups, 90)["heldout"]["by_domain_and_format"]
        for row in self.groups["heldout"]:
            row["gold"] = row["3B_pred"]
            row["3B_us"] = 1
        after = routing.replay(self.groups, 90)["heldout"]["by_domain_and_format"]
        self.assertEqual(after["policy"], before["policy"])
        self.assertNotEqual(after["request_seconds"], before["request_seconds"])

    def test_accuracy_constraint_precedes_speed(self):
        cases = [dict(domain=domain, gold="1", slow_pred="1", fast_pred="0",
                      slow_us=200, fast_us=10) for domain in routing.DOMAINS for _ in range(10)]
        for i, row in enumerate(cases):
            if i % 10:
                row["fast_pred"] = "1"
        for target, winner in [(90, "fast"), (95, "slow")]:
            chosen, unmet = routing.select(cases, ["slow", "fast"], target)
            self.assertEqual(set(chosen.values()), {winner})
            self.assertEqual(unmet, [])

    def test_duplicate_id_across_splits_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.csv"
            bad.write_text(self.path.read_text().replace("heldout,x001", "heldout,t001"))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                routing.load_rows(bad)
