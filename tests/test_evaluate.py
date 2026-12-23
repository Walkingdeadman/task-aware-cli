import json
from pathlib import Path
import subprocess
import sys
import unittest

from task_aware.evaluate import evaluate


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.cases = [{"id": "sample", "steps": [{"input": {}, "expect": {"gv": True}}]}]

    def test_examples_across_processes(self):
        for suite, module in (("read", "inspect_job"), ("recovery", "export_job")):
            path = Path(__file__).resolve().parents[1] / "examples" / "minimal" / (suite + ".json")
            p = subprocess.run([sys.executable, "-B", "-m", "task_aware.evaluate", str(path),
                                "--", sys.executable, "-B", "-m", "examples.minimal." + module],
                               timeout=30, check=True, capture_output=True)
            results = json.loads(p.stdout)
            expected = 4 if suite == "read" else 3
            self.assertEqual((results["passed"], results["total"]), (expected, expected))
            if suite == "recovery":
                steps = results["cases"]["lost_ack"]["steps"]
                self.assertEqual([s["exit"] for s in steps], [7, 0, 0, 0])

    def test_malformed_suite_rejected_before_launch(self):
        for bad in ([], self.cases*2, [{"id": "bad", "steps": [{"input": {}}]}],
                    [{"id": "p", "steps": [{"input": {}, "files": {"../file": None}}]}],
                    [{"id": "bad_flag", "steps": [{"input": {}, "expect": {"closed": 1}}]}]):
            with self.assertRaises(ValueError):
                evaluate(bad, ["never_called"])
        for timeout in (float("inf"), -1, 0):
            with self.assertRaises(ValueError):
                evaluate(self.cases, ["never_called"], timeout)

    def test_faults_are_counted_without_returning_process_output(self):
        probes = [
            ('print(\'{"gv": 1}\')', "MISMATCH"),
            ('print("private")', "INVALID_JSON"),
            ('raise SystemExit(3)', "EXIT"),
            ('import time; time.sleep(1)', "TIMEOUT"),
        ]
        for code, reason in probes:
            report = evaluate(self.cases, [sys.executable, "-B", "-c", code],
                              timeout=0.05 if reason == "TIMEOUT" else 5)
            self.assertEqual(report["cases"]["sample"]["steps"][0]["error"], reason)
            self.assertNotIn("private", json.dumps(report))
            self.assertEqual(report["passed"], 0)

    def test_self_report_cannot_replace_files_and_failure_exits_nonzero(self):
        step = self.cases[0]["steps"][0]
        step["files"] = {"accepted.log": "single\n"}
        command = [sys.executable, "-B", "-c", 'print(\'{"gv": true}\')']
        r = evaluate(self.cases, command)
        self.assertEqual(r["cases"]["sample"]["steps"][0]["error"], "EVIDENCE_MISMATCH")
        p = subprocess.run([sys.executable, "-B", "-m", "task_aware.evaluate",
                            "examples/minimal/read.json", "--", *command], timeout=20, capture_output=True)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["passed"], 0)
