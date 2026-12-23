"""Kill a real single-writer export at deterministic JSON snapshot boundaries."""

import json
import multiprocessing
import os
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import patch

from examples.minimal.export_job import build_engine
from task_aware import TaskStore


def _submit(root, phase, boundary, pipe):
    class InterruptedStore(TaskStore):
        def save(self, task):
            if phase != ("intent" if task.pending_action else "result"):
                return super().save(task)

            def stop(*args):
                pin = task.pending_action["id"] if task.pending_action else task.facts["intent"]
                pipe.send(pin)
                if not pipe.poll(15):
                    raise TimeoutError("parent did not stop the writer")
                raise AssertionError("writer unexpectedly resumed")

            fdopen = os.fdopen

            def partial_file(*args, **kwargs):
                stream = fdopen(*args, **kwargs)
                write = stream.write

                def half(text):
                    write(text[:len(text) // 2])
                    stream.flush()
                    stop()

                stream.write = half
                return stream

            if boundary == "before":
                stop()
            if boundary == "partial":
                with patch("task_aware.core.os.fdopen", partial_file):
                    return super().save(task)
            if boundary == "flushed":
                with patch("task_aware.core.os.replace", stop):
                    return super().save(task)
            super().save(task)
            stop()

    engine = build_engine(root, InterruptedStore(root))
    engine.act("export", "send", {"target": "report"})


class StoreCrashTests(unittest.TestCase):
    def kill_writer(self, root, phase, boundary):
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        with parent, child:
            writer = ctx.Process(target=_submit, args=(root, phase, boundary, child))
            writer.start()
            child.close()
            try:
                self.assertTrue(parent.poll(10), "writer missed the requested boundary")
                pin = parent.recv()
            finally:
                if writer.is_alive():
                    writer.kill()
                writer.join(timeout=5)
            self.assertFalse(writer.is_alive())
            if os.name == "posix":
                self.assertEqual(writer.exitcode, -signal.SIGKILL)
            else:
                self.assertNotEqual(writer.exitcode, 0)
            writer.close()
            return pin

    def test_restart_after_forced_exit(self):
        for phase in ("intent", "result"):
            for boundary in ("before", "partial", "flushed", "committed"):
                with self.subTest(phase=phase, boundary=boundary), tempfile.TemporaryDirectory() as tmp:
                    self.check_restart(Path(tmp), phase, boundary)

    def check_restart(self, root, phase, boundary):
        def fresh():
            return build_engine(root, TaskStore(root))

        def submit():
            return fresh().act("export", "send", {"target": "report"})

        fresh().create("report", task_id="export")
        pin = self.kill_writer(root, phase, boundary)
        if boundary in ("partial", "flushed"):
            orphan, = root.glob(".tmp-*.json")
            if boundary == "partial":
                with self.assertRaises(json.JSONDecodeError):
                    json.loads(orphan.read_bytes())
            else:
                self.assertEqual(json.loads(orphan.read_bytes())["task_id"], "export")

        # A different request must not replace even a pre-crash ready snapshot.
        conflict = fresh().create("report", scenario={"sha256": "different"}, task_id="export")
        self.assertEqual(conflict["err"], "TASK_ID_CONFLICT")
        self.assertEqual(conflict["acts"], [])
        resumed = fresh().resume("export")
        self.assertFalse(resumed["ok"] or resumed["gv"])
        # The last atomic replacement, not the view under test, determines the lock.
        expect_pending = boundary == "committed" if phase == "intent" else boundary != "committed"
        self.assertEqual("pending" in resumed, expect_pending)
        stored = TaskStore(root).load("export").pending_action
        self.assertEqual(stored is not None, expect_pending)
        if expect_pending:
            self.assertEqual(resumed["pending"], "send")
            self.assertEqual(stored["id"], pin)
            for key, confirmed, note, error in (
                ("other", True, "stale proof", "PENDING_INTENT_MISMATCH"),
                (pin, False, "no reply", "INSUFFICIENT_EVIDENCE"),
                (pin, True, " ", "INSUFFICIENT_EVIDENCE"),
            ):
                blocked = fresh().reconcile_pending("export", key, not_accepted=confirmed, evidence=note)
                self.assertEqual(blocked["err"], error)
                self.assertEqual(fresh().resume("export")["pin"], pin)
                self.assertEqual(submit()["err"], "PENDING_OUTCOME_UNKNOWN")
        if phase == "intent":
            for name in ("accepted.log", "export.txt", "delivery.id"):
                self.assertFalse((root / name).exists())
            if boundary == "committed":
                self.assertEqual(resumed["pin"], pin)
                self.assertEqual(submit()["err"], "PENDING_OUTCOME_UNKNOWN")
                self.assertEqual(fresh().verify("export")["err"], "MISSING_EVIDENCE")
                self.assertEqual(fresh().resume("export")["pin"], pin)
                # The parent witnessed the kill before handler entry. Absence alone is insufficient.
                resumed = fresh().resolve_pending("export", pin, delivered=False,
                                                  evidence="writer stopped before handler entry")
            self.assertEqual(resumed["acts"], ["send"])
            self.assertTrue(submit()["ed"])
        else:
            self.assertEqual((root / "delivery.id").read_text(), pin)
            self.assertEqual(resumed["acts"], [])
            if boundary == "committed":
                self.assertTrue(resumed["ed"])
                self.assertNotIn("pending", resumed)
                self.assertEqual(submit()["err"], "INVALID_ACTION_FOR_STATE")
            else:
                self.assertFalse(resumed["ed"])
                self.assertEqual(resumed["pin"], pin)
                self.assertEqual(submit()["err"], "PENDING_OUTCOME_UNKNOWN")

        verified = fresh().verify("export")
        self.assertTrue(verified["ok"] and verified["gv"])
        self.assertEqual(verified["ed"], phase == "intent" or boundary == "committed")
        self.assertEqual(submit()["err"], "TASK_ALREADY_TERMINAL")
        self.assertEqual((root / "export.txt").read_bytes(), b"report")
        self.assertEqual((root / "accepted.log").read_bytes(), b"report\n")
