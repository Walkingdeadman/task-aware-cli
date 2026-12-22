"""Unknown, accepted, and verified are distinct across process restarts."""
import tempfile
import unittest

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name
        self.writes = []
        self.confirmed = False
        e = self.engine()
        e.create("submit", task_id="t")
        with self.assertRaises(TimeoutError):
            e.act("t", "send")

    def engine(self, compact=True):
        def send(task, params):
            self.writes.append(task.pending_action["id"])
            raise TimeoutError("lost ack")

        def diag(task, params):
            task.pending_action = task.accepted_action = None
            task.scenario["bad"] = True
            return TransitionResult("changed", facts={"receipt": 1}, goal_verified=True)

        def specs(t):
            return [ActionSpec("send", "", send),
                    ActionSpec("diag", "", diag, side_effect="read", safe_auto=True)]

        return TaskEngine(TaskStore(self.root), "ready", specs,
                          lambda t: (self.confirmed, "checked", {}), compact_output=compact)

    def test_pending_read_cannot_consume_or_complete_write(self):
        for v in (self.engine().resume("t"), self.engine().actions("t"), self.engine().act("t", "diag")):
            self.assertEqual((v["acts"], v["pending"], v["pin"]), (["diag"], "send", self.writes[0]))
            self.assertFalse(v["gv"] or v["ed"])
        self.assertEqual(v["facts"], {"receipt": 1})
        snapshot = self.engine().store.load("t")
        self.assertEqual((snapshot.state, snapshot.scenario, snapshot.attempts), ("ready", {}, 0))
        self.assertEqual(self.engine().act("t", "send")["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(len(self.writes), 1)
        self.confirmed = True
        self.assertTrue(self.engine().verify("t")["ok"])

    def test_accepted_is_durable_read_only_until_independent_verification(self):
        e = self.engine()
        pin = self.writes[0]
        for bad_id, note in (("other", "receipt"), (pin, " ")):
            self.assertEqual(e.resolve_pending("t", bad_id, delivered=True, evidence=note)["pin"], pin)
        with self.assertRaises(TypeError):
            e.resolve_pending("t", pin, delivered="false", evidence="receipt")
        accepted = e.resolve_pending("t", pin, delivered=True, evidence="receipt")
        self.assertEqual(accepted["outcome"], "accepted_unverified")
        for v in (accepted, self.engine().resume("t"), e.act("t", "diag"), e.verify("t")):
            self.assertEqual((v["accepted"], v["ed"], v["gv"], v["ok"]), ("send", True, False, False))
            self.assertNotIn("pending", v)
            self.assertEqual(v["acts"], ["diag"])
        self.assertEqual(self.engine(False).status("t")["accepted_action"]["id"], pin)
        self.assertEqual(e.resolve_pending("t", pin, delivered=False, evidence="late")["err"], "NO_PENDING_ACTION")
        self.assertEqual(e.act("t", "send")["err"], "ACCEPTED_UNVERIFIED")
        self.confirmed = True
        self.assertTrue(self.engine().verify("t")["gv"])
        self.assertNotIn("accepted", e.resume("t"))
        self.assertEqual(self.writes, [pin])

    def test_authoritative_nonacceptance_reopens_write(self):
        v = self.engine().resolve_pending("t", self.writes[0], delivered=False, evidence="never received")
        self.assertEqual(v["acts"], ["send", "diag"])
        self.assertFalse(v["gv"] or v["ed"])
