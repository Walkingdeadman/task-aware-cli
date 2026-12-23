import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from task_aware import TaskEngine, TaskStore, analyze_trace
from task_aware.regression import export_recipes, read_events, select


class LearnTests(unittest.TestCase):
    def test_malformed_events_cannot_supply_regression_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            store.log_trace({"op": "act", "error_code": ["WRONG_TARGET"]})
            store.log_trace({"op": "act", "error_code": "WRONG_TARGET", "bytes": "unknown"})
            store.log_trace({"op": "status", "state": {"bad": True}})
            report = TaskEngine(store, "s", self.fail, self.fail).learn(recipes=export_recipes())
            self.assertEqual(report["events_analyzed"], 0)
            self.assertEqual(report["selection"]["skipped"], 3)
            self.assertTrue(report["selection"]["review_required"])
            self.assertEqual(report["regression_candidates"], [])
            with store.trace_path.open("rb") as stream:
                self.assertEqual(select(read_events(stream), export_recipes()), ([], report["selection"]))

    def test_torn_trace_still_requires_review_when_known_failures_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            store.log_trace({"op": "act", "error_code": "WRONG_TARGET"})
            with store.trace_path.open("ab") as stream:
                stream.write(b'{"op":"verify","error_code":"truncated')
            engine = TaskEngine(store, "s", self.fail, self.fail)
            report = engine.learn(recipes=export_recipes())
            self.assertTrue(report["selection"]["review_required"])
            self.assertEqual(report["selection"]["skipped"], 1)
            self.assertEqual(report["selection"]["matches"], {"wrong_target": 1})
            self.assertEqual(engine.learn()["skipped_trace_lines"], 1)
            self.assertNotIn("truncated", str(report))

    def test_automation_and_new_recovery_rules_always_need_review(self):
        for effect, kind in (("read", "auto_advance"), ("write", "review_auto_advance")):
            event = dict(op="verify", state="s", branch_count=1, next_side_effects=[effect],
                         next_idempotent=[True], error_code="CHECK_FAILED", bytes=300)
            result = analyze_trace([event, event])
            flags = {item["kind"]: item["requires_review"] for item in result["proposals"]}
            self.assertEqual(flags, {kind: True, "new_recovery_rule": True, "compact_output": False})

    def test_cli_groups_without_applying_and_selects_only_approved_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TaskStore(root)
            store.log_trace(dict(op="verify", state="s", goal_verified=False, error_code="CHECK_FAILED",
                                 bytes=300, task_id="private-id", expect={"gv": True}))
            case = {"id": "negative", "steps": [{"input": {}, "expect": {"gv": False}}]}
            path = root / "approved.json"
            path.write_text(json.dumps([{"op": "verify", "error_code": "CHECK_FAILED", "case": case}]))
            before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
            command = [sys.executable, "-m", "examples.deploy_guard.task_cli", "--state-dir", tmp,
                       "learn", "--min-errors", "1"]
            for args in ([], ["--recipes", str(path)]):
                out = subprocess.run(command + args, capture_output=True, timeout=5, check=True)
                result = json.loads(out.stdout)
                self.assertNotIn(b"private-id", out.stdout)
                self.assertEqual(result["regression_candidates"], [case] if args else [])
                self.assertEqual(result["diagnostics"][0]["kind"], "compact_output")
                self.assertTrue(result["policy_drafts"][0]["requires_review"])
                self.assertEqual(result["policy_drafts"][0]["kind"], "new_recovery_rule")
                self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})
