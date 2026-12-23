import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from examples import adapter_template as adapter
from task_aware import TaskEngine, TaskStore


class AdapterTemplateTests(unittest.TestCase):
    def test_wrong_scope_cannot_create_a_task_or_inherit_previous_success(self):
        submit = {"op": "submit", "params": {"slot": "morning"}}
        wrong = {"op": "submit", "params": {"slot": "evening"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(adapter.run(root, wrong)["err"], "WRONG_SLOT")
            self.assertFalse(TaskStore(root).exists("booking"))
            self.assertTrue(adapter.run(root, submit)["ed"])
            self.assertTrue(adapter.run(root, {"op": "verify"})["gv"])
            before = TaskStore(root).load("booking").to_dict()
            for request in (wrong, dict(submit, params={}), dict(submit, drop_ack="false"),
                            dict(wrong, op="resume"), dict(wrong, op="verify")):
                with self.subTest(request=request):
                    rejected = adapter.run(root, request)
                    self.assertFalse(rejected["ok"] or rejected["ed"] or rejected["gv"])
                    self.assertEqual(rejected["acts"], [])
            self.assertEqual(TaskStore(root).load("booking").to_dict(), before)
            self.assertEqual((root / "slot").read_bytes(), b"morning")

    def test_bad_drop_ack_cannot_write(self):
        with tempfile.TemporaryDirectory() as root:
            result = adapter.run(Path(root), {"op": "submit", "params": {"slot": "morning"}, "drop_ack": 1})
            self.assertFalse(result["ed"])
            self.assertFalse((Path(root) / "slot").exists())

    def test_observers_cannot_reuse_an_unrelated_booking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(adapter.run(root, {"op": "resume"})["err"], "TASK_NOT_FOUND")
            engine = TaskEngine(TaskStore(root), "ready", lambda _: [], self.fail)
            engine.create("evening", task_id="booking")
            for op in ("resume", "verify"):
                self.assertEqual(adapter.run(root, {"op": op})["err"], "TASK_ID_CONFLICT")

    def test_quickstart_command(self):
        result = subprocess.run(
            [sys.executable, "-m", "task_aware.evaluate", "examples/adapter_template.json",
             "--", sys.executable, "-m", "examples.adapter_template"],
            cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, timeout=20)
        report = json.loads(result.stdout)
        self.assertEqual((report["passed"], report["total"]), (3, 3))
        steps = report["cases"]["lost_reply"]["steps"]
        self.assertEqual([step["exit"] for step in steps], [7, 0, 0, 0])

    def test_check_the_receiver_and_never_retry_an_unknown_write(self):
        def timed_out(root, pin, slot):
            self.assertEqual(TaskStore(root).load("booking").pending_action["id"], pin)
            (root / "slot").write_bytes(slot.encode())
            raise subprocess.TimeoutExpired("book", 5)

        submit = {"op": "submit", "params": {"slot": "morning"}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(adapter, "book", side_effect=timed_out) as book:
            root = Path(tmp)
            pin = adapter.run(root, submit)["pin"]
            for receipt, slot in ((None, b"morning"), (b"wrong", b"morning"), (pin.encode(), b"evening")):
                if receipt:
                    (root / "receipt").write_bytes(receipt)
                (root / "slot").write_bytes(slot)
                view = adapter.run(root, {"op": "verify"})
                self.assertFalse(view["gv"])
                self.assertEqual(view["pin"], pin)
                self.assertEqual(adapter.run(root, submit)["err"], "PENDING_OUTCOME_UNKNOWN")
            (root / "slot").write_bytes(b"morning")
            verified = adapter.run(root, {"op": "verify"})
            self.assertTrue(verified["gv"])
            self.assertFalse(verified["ed"])
            book.assert_called_once()
