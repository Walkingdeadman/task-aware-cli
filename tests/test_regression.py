import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from examples.minimal.export_job import run
from task_aware import TaskStore
from task_aware.evaluate import check_step, evaluate
from task_aware.regression import export_recipes, read_events, select


class RegressionTests(unittest.TestCase):
    def test_crash_trace_to_case_and_detect_second_write(self):
        command = [sys.executable, "-m", "examples.minimal.export_job"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for step in export_recipes()[0]["case"]["steps"]:
                self.assertNotIn("error", check_step(command, step, root, 5))
            trace = root / "trace.jsonl"
            cases = root / "cases.json"
            with trace.open("ab") as stream:
                stream.write(b'{"op":"reject","error_code":"PENDING_OUTCOME_UNKNOWN","task_id":"private"}\n')
            invoke = [sys.executable, "-m", "task_aware.regression", str(trace),
                      "--export-example", "--output", str(cases)]
            result = subprocess.run(invoke, capture_output=True, check=True, timeout=5)
            self.assertEqual(json.loads(result.stdout)["matches"], {"lost_ack": 2})
            original = cases.read_bytes()
            self.assertNotIn(b"private", original + result.stdout)
            self.assertEqual(subprocess.run(invoke, capture_output=True, timeout=5).returncode, 2)
            self.assertEqual(cases.read_bytes(), original)
            generated = json.loads(original)
            self.assertEqual(evaluate(generated, command)["passed"], 1)
            broken = [sys.executable, "-c", """
import os
from pathlib import Path
Path(os.environ['TASK_CASE_DIR'], 'accepted.log').write_bytes(b'report\\nreport\\n')
raise SystemExit(7)
"""]
            error = evaluate(generated, broken)["cases"]["lost_ack"]["steps"][0]["error"]
            self.assertEqual(error, "EVIDENCE_MISMATCH")

    def test_unsupported_preview_becomes_zero_write_case(self):
        with tempfile.TemporaryDirectory() as folder:
            run(Path(folder), {"op": "submit", "params": {"target": "report", "dry_run": True}})
            selected, report = select(TaskStore(folder).read_trace(), export_recipes())
            self.assertEqual(report["matches"], {"preview": 1})
            self.assertEqual(selected[0]["steps"][0]["files"], {"accepted.log": None, "export.txt": None})
            self.assertFalse((Path(folder) / "accepted.log").exists())

    def test_unknown_events_and_torn_utf8_never_supply_expected_values(self):
        events = read_events([b'{"op":"act","error_code":"private"}', b'\xe4', b'{}',
                              b'{"op":"act","error_code":[]}', b'{"op":"verify","goal_verified":false}'])
        selected, report = select(events, export_recipes())
        self.assertEqual(selected, [])
        self.assertEqual((report["unmapped"], report["skipped"]), (2, 3))
        self.assertTrue(report["review_required"])
        self.assertNotIn("private", str(report))

    def test_custom_recipe_is_required_for_new_oracles(self):
        case = {"id": "negative", "steps": [{"input": {"op": "inspect"}, "expect": {"gv": False}}]}
        recipe = {"op": "verify", "error_code": "VERIFY_FAILED", "case": case}
        selected, _ = select([{"op": "verify", "goal_verified": False}], [recipe])
        self.assertEqual(selected, [case])
        for invalid in ([recipe, recipe], [dict(recipe, case={})], []):
            with self.assertRaises(ValueError):
                select([], invalid)
