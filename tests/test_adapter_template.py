import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from examples import adapter_template as adapter
from task_aware import TaskStore


class AdapterTemplateTests(unittest.TestCase):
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
