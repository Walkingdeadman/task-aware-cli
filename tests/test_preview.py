"""Preview contracts for live tasks and disposable plans."""
import tempfile
import unittest

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)
        self.calls = []

    def write(self, task, params):
        self.calls.append("write")
        return TransitionResult("sent")

    def verify(self, task):
        self.calls.append("verify")
        return True, "ok", {}

    def test_preview_marker_survives_restart_until_execution(self):
        for compact in (True, False):
            tid = str(compact)
            def engine():
                return TaskEngine(TaskStore(self.store.root), "ready",
                                  lambda t: [ActionSpec("send", "", self.write,
                                                        preview=lambda t, p: TransitionResult("preview"))],
                                  self.verify, compact_output=compact)
            dry, gv, err = ("dry", "gv", "err") if compact else ("dry_run", "goal_verified", "error_code")
            self.calls.clear()
            e = engine()
            e.create("send", task_id=tid)
            self.assertTrue(e.act(tid, "send", {"dry_run": True})[dry])
            for view in (engine().resume(tid), engine().status(tid), engine().verify(tid)):
                self.assertTrue(view[dry])
                self.assertFalse(view[gv])
            self.assertEqual(view[err], "DRY_RUN_NOT_EXECUTED")
            self.assertEqual(self.store.load(tid).attempts, 0)
            self.assertEqual(self.calls, [])
            engine().act(tid, "send")
            self.assertNotIn(dry, engine().resume(tid))
            self.assertTrue(engine().verify(tid)[gv])
            self.assertEqual(self.calls, ["write", "verify"])

    def test_disposable_plan_stops_before_idempotent_write(self):
        def actions(t):
            if t.state == "scan":
                return [ActionSpec("scan", "", lambda s, p: TransitionResult("ready", facts={"count": 4}),
                                   safe_auto=True, side_effect="read")]
            if t.state != "ready":
                return []
            return [ActionSpec("send", "", self.write, safe_auto=True, idempotent=True, preview=self.write)]

        engine = TaskEngine(self.store, "scan", actions, self.verify)
        result = engine.create("demo", task_id="test", dry_run=True)
        self.assertEqual((result["plan"], result["acts"], result["facts"]), (["scan"], ["send"], {"count": 4}))
        self.assertTrue(result["dry"])
        self.assertFalse(result["ed"] or result["gv"] or self.calls)
        self.assertEqual(list(self.store.root.iterdir()), [])
        with self.assertRaises(TypeError):
            engine.create("demo", dry_run="false")
        engine.create("demo", task_id="test")
        self.assertEqual(engine.create("demo", task_id="test", dry_run=True)["err"], "TASK_ID_CONFLICT")
        self.assertEqual(self.calls, ["write"])

    def test_auto_preview_never_runs_execution_or_marks_success(self):
        e = TaskEngine(self.store, "start", lambda t: [
            ActionSpec("preview", "", lambda t, p: TransitionResult("end", dry_run=True), safe_auto=True,
                       side_effect="read")], self.verify)
        e.create("test", task_id="auto")
        self.assertTrue(e.status("auto")["dry"])
        self.assertFalse(e.verify("auto")["gv"])
        self.assertEqual(self.calls, [])
