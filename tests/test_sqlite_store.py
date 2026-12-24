import json
import multiprocessing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from examples.minimal.export_job import build_engine
from task_aware import TaskState
from task_aware.conformance import cases
from task_aware.evaluate import evaluate
from task_aware.sqlite_store import SQLiteStore, SnapshotConflict


def contender(root, barrier, name):
    class ContendedStore(SQLiteStore):
        def load(self, task_id):
            task = super().load(task_id)
            barrier.wait(timeout=8)  # Both engines now hold the same revision.
            return task

    engine = build_engine(root, ContendedStore(root / "db"))
    try:
        view = engine.act("export", "send", {"target": "report"})
        result = "sent" if view["ed"] else "unexpected"
    except SnapshotConflict:
        result = "conflict"
    (root / name).write_text(result, encoding="utf-8")


class SQLiteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = SQLiteStore(self.root / "db")
        self.engine = build_engine(self.root, self.store)
        self.engine.create("report", task_id="export")

    def test_two_processes_one_delivery(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        workers = [ctx.Process(target=contender, args=(self.root, barrier, name)) for name in ("a", "b")]
        try:
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=14)
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.kill()
                    worker.join(timeout=3)
        self.assertCountEqual([(self.root / name).read_text() for name in ("a", "b")], ["sent", "conflict"])
        self.assertEqual((self.root / "accepted.log").read_bytes(), b"report\n")
        self.assertTrue(self.engine.verify("export")["gv"])

    def test_no_blind_insert_replace_or_token_transfer(self):
        stale = self.store.load("export")
        current = self.store.load("export")
        current.facts["item"] = 1
        self.store.save(current)
        self.store.save(current)
        for obj in (stale, TaskState.from_dict(current.to_dict())):
            with self.assertRaises(SnapshotConflict):
                self.store.save(obj)
        with self.assertRaises(SnapshotConflict):
            SQLiteStore(self.root / "other").save(current)
        current.task_id = "new"
        with self.assertRaises(SnapshotConflict):
            self.store.save(current)
        self.assertFalse(self.store.exists("new"))
        self.assertEqual(self.store.load("export").facts, {"item": 1})
        self.assertNotIn("sqlite", str(current.to_dict()))
        with self.assertRaises(FileNotFoundError):
            self.store.load("unknown")

    def test_independent_trace_and_corruption(self):
        self.store.log_trace({"task_id": "x", "op": "sample"})
        self.engine.resume("export")
        self.assertEqual([x["op"] for x in self.store.read_trace(task_id="export")], ["create", "resume"])
        self.assertEqual(self.store.read_trace(limit=1)[0]["op"], "resume")
        self.assertEqual(self.store.read_trace(limit=0), [])
        self.assertIsInstance(self.engine.learn(), dict)
        with self.assertRaises(ValueError):
            self.store.read_trace(limit=-1)
        with self.assertRaises(ValueError):
            SQLiteStore(self.root / "db", timeout=0)
        db = sqlite3.connect(self.store.path)
        try:
            db.execute("UPDATE snapshots SET body='{}'")
            db.commit()
        finally:
            db.close()
        with self.assertRaises(ValueError):
            self.engine.create("report", task_id="export")

    def test_conflict_after_delivery_keeps_the_persisted_intent(self):
        original = self.store

        class RaceAfterWrite(SQLiteStore):
            def save(self, task):
                if task.state == "submitted":
                    pending = original.load("export")
                    pending.facts["observed"] = True
                    original.save(pending)
                super().save(task)

        engine = build_engine(self.root, RaceAfterWrite(self.store.path))
        with self.assertRaises(SnapshotConflict):
            engine.act("export", "send", {"target": "report"})
        self.assertEqual(self.engine.resume("export")["pending"], "send")
        retry = self.engine.act("export", "send", {"target": "report"})
        self.assertEqual(retry["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertTrue(self.engine.verify("export")["gv"])
        self.assertEqual((self.root / "accepted.log").read_bytes(), b"report\n")

    def test_invalid_success_in_pending_snapshot_never_reaches_handler(self):
        data = self.store.load("export").to_dict()
        data.update(done=True, goal_verified=True, pending_action={"action": "send", "id": "p"})
        with sqlite3.connect(self.store.path) as db:
            db.execute("UPDATE snapshots SET body=? WHERE task_id='export'", (json.dumps(data),))
        db.close()
        with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
            self.engine.resume("export")
        with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
            self.engine.act("export", "send", {"target": "report"})
        self.assertFalse((self.root / "accepted.log").exists())

    def test_busy_database_cannot_reach_handler(self):
        engine = build_engine(self.root, SQLiteStore(self.store.path, timeout=0.05))
        db = sqlite3.connect(self.store.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                engine.act("export", "send", {"target": "report"})
        finally:
            db.close()
        self.assertFalse((self.root / "accepted.log").exists())
        self.assertIsNone(self.store.load("export").pending_action)

    def test_sqlite_crash_and_resume_across_processes(self):
        result = evaluate(cases("recovery"), [sys.executable, "-m", "examples.minimal.export_job", "--sqlite"],
                          profile="recovery")
        self.assertEqual(result["passed"], 5, result)

    def test_sqlite_rejects_non_finite_json_floats(self):
        from task_aware.core import TaskState

        trace_before = self.store.read_trace()
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.store.save(TaskState("nan-task", "g", "init", facts={"score": bad}))
                self.assertFalse(self.store.exists("nan-task"))
                with self.assertRaises(ValueError):
                    self.store.log_trace({"op": "probe", "score": bad})
                self.assertEqual(self.store.read_trace(), trace_before)
