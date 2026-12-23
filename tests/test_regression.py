import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from examples.minimal.export_job import build_engine, run
from task_aware import TaskStore
from task_aware.evaluate import check_step, evaluate
from task_aware.regression import export_recipes, read_events, select


class RegressionTests(unittest.TestCase):
    def test_real_report_lost_reply_and_changed_output(self):
        command = [sys.executable, "-B", "-m", "examples.minimal.export_job"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            data = json.dumps({"result": "已核对", "rows": 7}, ensure_ascii=False).encode()
            source.write_bytes(data)

            def invoke(op, lose=False):
                args = command + (["--source", str(source)] if op == "submit" else [])
                request = {"op": op, "params": {"target": "report"}, "drop_ack": lose}
                result = subprocess.run(args, input=json.dumps(request).encode(), capture_output=True,
                                        timeout=5, env=dict(os.environ, TASK_CASE_DIR=directory))
                self.assertEqual(result.returncode, 7 if lose else 0, result.stderr)
                return None if lose else json.loads(result.stdout)

            invoke("submit", lose=True)
            pin = invoke("resume")["pin"]
            self.assertEqual(invoke("submit")["err"], "PENDING_OUTCOME_UNKNOWN")
            selected, report = select(TaskStore(root).read_trace(), export_recipes())
            self.assertEqual(report["matches"], {"lost_ack": 1})
            self.assertNotIn(pin, json.dumps(selected))
            self.assertEqual(evaluate(selected, command)["passed"], 1)
            source.write_bytes(b"changed")
            self.assertEqual(invoke("submit")["err"], "TASK_ID_CONFLICT")
            source.unlink()  # Recovery needs only the bound digest and receiver files.
            artifact = root / "export.txt"
            self.assertEqual(artifact.read_bytes(), data)
            artifact.write_bytes(data[:-1])
            self.assertEqual(invoke("verify")["err"], "CONTENT_MISMATCH")
            self.assertEqual(invoke("resume")["pin"], pin)
            artifact.write_bytes(data)
            self.assertTrue(invoke("verify")["gv"])
            self.assertTrue(invoke("verify")["gv"])
            self.assertEqual((root / "accepted.log").read_bytes(), b"report\n")

    def test_old_file_cannot_be_claimed_or_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = build_engine(root, TaskStore(root))
            engine.create("report", task_id="export")
            artifact = root / "export.txt"
            artifact.write_bytes(b"report")
            self.assertFalse(engine.verify("export")["gv"])
            artifact.write_bytes(b"keep this")
            self.assertEqual(engine.act("export", "send", {"target": "report"})["err"], "TARGET_EXISTS")
            self.assertEqual(artifact.read_bytes(), b"keep this")
            self.assertFalse((root / "accepted.log").exists())

    def test_partial_file_is_not_a_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            submit = {"op": "submit", "params": {"target": "report"}}
            original = Path.open

            def interrupted(path, *args, **kwargs):
                if path.name == "delivery.id":
                    raise OSError("disk full")
                return original(path, *args, **kwargs)

            with patch.object(Path, "open", interrupted):
                result = run(root, submit)
            self.assertEqual(result["err"], "PUBLICATION_UNCERTAIN")
            self.assertEqual(run(root, {"op": "verify"})["err"], "MISSING_EVIDENCE")
            (root / "delivery.id").write_bytes(b"another-intent")
            self.assertEqual(run(root, {"op": "verify"})["err"], "RECEIPT_MISMATCH")
            (root / "delivery.id").write_bytes(result["pin"].encode())
            (root / "accepted.log").write_bytes(b"report\nreport\n")
            self.assertEqual(run(root, {"op": "verify"})["err"], "RECEIPT_MISMATCH")
            self.assertEqual(run(root, submit)["err"], "PENDING_OUTCOME_UNKNOWN")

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
