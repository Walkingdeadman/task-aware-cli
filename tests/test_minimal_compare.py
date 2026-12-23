import json
from pathlib import Path
import subprocess
import sys
import unittest

from examples.minimal.compare import compare_reads, stepwise


class MinimalComparisonTests(unittest.TestCase):
    def test_one_command_includes_real_restart(self):
        result = subprocess.run([sys.executable, "-B", "-m", "examples.minimal.compare"],
                                cwd=Path(__file__).resolve().parents[1],
                                timeout=30, check=True, capture_output=True)
        report = json.loads(result.stdout)
        reads = report["simulated_reads"]
        self.assertEqual((reads["passed"], reads["checks"], reads["false_positive_checks"]),
                         (6, 6, 0))
        self.assertEqual(reads["calls"], {"stepwise": 8, "aggregate": 6})
        self.assertEqual(reads["response_bytes"],
                         {"stepwise": 248, "aggregate": 276, "verdict_only": 71})
        self.assertEqual(report["subprocess_recovery"],
                         {"passed": 3, "cases": 3, "lost_ack_exits": [7, 0, 0, 0], "failures": []})

    def test_control_does_not_fetch_unusable_artifacts(self):
        for phase, key in (("queued", "ok"), ("complete", " "), ("complete", None)):
            self.assertEqual(len(stepwise({"phase": phase, "requested": key})), 1)

    def test_matching_outputs_can_both_be_wrong(self):
        job = {"phase": "complete", "requested": "报告", "artifact": "报告"}
        report = compare_reads([{"id": "probe", "steps": [
            {"input": job, "expect": {"gv": True}},
            {"input": job, "expect": {"gv": False}},
        ]}])
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["false_positive_checks"], 1)
        self.assertEqual(report["failures"], [{"id": "probe", "step": 2}])
        expected = '{"phase":"complete","requested":"报告"}{"artifact":"报告"}'
        self.assertEqual(report["response_bytes"]["stepwise"], 2 * len(expected.encode()))
