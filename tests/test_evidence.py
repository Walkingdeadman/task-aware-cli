import tempfile
import time
import unittest

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)
        self.stamp = None
        self.writes = []

    def engine(self, ttl=30, error=None):
        def write(t, params):
            self.writes.append(t.generation)
            return TransitionResult("s", goal_verified=not error, error_code=error)

        def verify(t):
            return {"ok": True, "stamp": self.stamp, "facts": {"result": "ok"}}

        return TaskEngine(self.store, "s", lambda t: [ActionSpec("send", "", write)],
                          verify, evidence_ttl=ttl)

    def test_handler_success_requires_independent_fresh_evidence_across_restart(self):
        e = self.engine()
        tid = e.create("test")["id"]
        v = e.act(tid, "send")
        self.assertTrue(v["verify_required"])
        self.assertFalse(v["ok"] or v["gv"] or v["acts"])
        self.assertNotIn("can_close", v)
        self.assertEqual(e.close(tid, reason="no query", evidence="ref")["err"], "NO_ACCEPTED_ACTION")
        self.assertEqual(self.writes, [1])
        e = self.engine(ttl=None)
        self.assertEqual(e.act(tid, "send")["err"], "VERIFY_REQUIRED")
        for generation, at in ((1, 0), (1, time.time()+60), (0, time.time()),
                               (2, time.time()), (True, time.time()), (1, None)):
            self.stamp = dict(generation=generation, at=at)
            self.assertEqual(e.verify(tid)["err"], "STATUS_MISSING")
            self.assertFalse(self.store.load(tid).facts)
        self.stamp = dict(generation=1, at=time.time())
        self.assertTrue(e.verify(tid)["gv"])
        self.assertEqual(self.writes, [1])

    def test_expired_and_missing_stamps_and_ambiguous_errors(self):
        e = self.engine(error="ACK_TIMEOUT")
        tid = e.create("write")["id"]
        self.assertEqual(e.act(tid, "send")["pending"], "send")
        self.assertEqual(e.verify(tid)["err"], "STATUS_MISSING")
        self.assertFalse(e.resume(tid)["acts"])
        tid = e.create("read")["id"]
        self.stamp = dict(generation=0, at=time.time()-60)
        self.assertEqual(e.verify(tid)["err"], "STATUS_MISSING")
        for ttl in (True, 0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.engine(ttl)
