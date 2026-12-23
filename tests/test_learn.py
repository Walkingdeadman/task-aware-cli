import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from task_aware import TaskStore, analyze_trace


class LearnTests(unittest.TestCase):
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
