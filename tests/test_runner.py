import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from examples.minimal.runner import bind
from task_aware import ActionSpec
from task_aware.runner import InvalidRequest, Runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runner = bind(self.root)
        self.send = {"op": "act", "action": "send", "params": {"target": "report"}}

    def cli(self, request, exit_code=0):
        result = subprocess.run([sys.executable, "-m", "examples.minimal.runner", "--root", str(self.root)],
                                input=request if isinstance(request, bytes) else json.dumps(request).encode(),
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, exit_code, result)
        return json.loads(result.stdout)

    def test_multi_process_flow_and_preview(self):
        self.assertEqual(self.cli({"op": "create"})["acts"], ["send"])
        action = self.cli({"op": "actions", "describe": True})["acts"][0]
        self.assertEqual(action["side_effect"], "write")
        self.assertEqual(action["scope"], ["target"])
        self.assertFalse(action["auto_eligible"])
        preview = self.cli(dict(self.send, params={"target": "report", "dry_run": True}))
        self.assertTrue(preview["dry"])
        self.assertEqual(self.cli(dict(self.send, expected_state="other"))["err"], "STALE_COMMAND")
        self.assertFalse((self.root / "accepted.log").exists())
        self.assertTrue(self.cli(self.send)["ed"])
        self.assertFalse(self.cli({"op": "resume"})["gv"])
        self.assertTrue(self.cli({"op": "verify"})["gv"])
        self.assertEqual(self.cli(self.send)["err"], "TASK_ALREADY_TERMINAL")
        self.assertEqual((self.root / "accepted.log").read_bytes(), b"report\n")

    def test_no_client_control_over_binding_or_privileged_operations(self):
        r = self.runner
        self.assertTrue(r.dispatch({"op": "create", "dry_run": True})["dry"])
        self.assertFalse(r.engine.store.exists("export"))
        r.dispatch({"op": "create"})
        for bad in ([], {"op": []}, {"op": "resolve_pending"}, {"op": "close"}, {"op": "learn"},
                    {"op": "create", "goal": "other"}, {"op": "status", "task_id": "other"},
                    {"op": "actions", "describe": 1}, dict(self.send, dry_run=True),
                    dict(self.send, params={"target": "report", "dry_run": "false"}),
                    dict(self.send, action="other"), dict(self.send, expected_attempts=None),
                    dict(self.send, expected_state=False), dict(self.send, drop_ack=True)):
            with self.assertRaises(InvalidRequest):
                r.dispatch(bad)
        for payload in (b'{"op":"status","op":"act"}', b'{"op":NaN}', b"x" * 65537):
            self.assertEqual(self.cli(payload, 2)["err"], "INVALID_REQUEST")
        restricted = Runner(r.engine, task_id="export", goal="report")
        self.assertEqual(restricted.dispatch({"op": "status"})["acts"], [])
        with self.assertRaises(InvalidRequest):
            restricted.dispatch(self.send)
        with self.assertRaises(InvalidRequest):
            Runner(r.engine, task_id="export", goal="other").dispatch({"op": "resume"})
        r.engine.auto_advance = True
        with self.assertRaises(ValueError):
            Runner(r.engine, task_id="export", goal="report")
        self.assertFalse((self.root / "accepted.log").exists())

    def test_preview_does_not_visit_hidden_auto_reads(self):
        self.runner.engine.actions_for_state = lambda t: [
            ActionSpec("hidden", "", self.fail, safe_auto=True, side_effect="read")]
        preview = self.runner.dispatch({"op": "create", "dry_run": True})
        self.assertEqual((preview["plan"], preview["acts"]), ([], []))

    def test_orphan_evidence_does_not_start_new_job(self):
        self.assertEqual(self.cli({"op": "resume"}, 1)["err"], "RELOAD_AND_RECONCILE")
        (self.root / "export.txt").write_text("report")
        self.assertEqual(self.cli({"op": "create"}, 1)["err"], "CHECK_STORE")
