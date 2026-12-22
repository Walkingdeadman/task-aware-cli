"""Unknown, accepted, and verified are distinct across process restarts."""
import tempfile
import unittest
from unittest.mock import Mock

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult
from task_aware.core import utf8_bytes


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

    def test_close_is_explicit_and_survives_restart_without_success(self):
        e = self.engine()
        pin = self.writes[0]
        e.resolve_pending("t", pin, delivered=True, evidence="receipt")
        for v in (e.verify("t"), e.resume("t"), e.status("t"), e.actions("t")):
            self.assertTrue(v["can_close"])
            self.assertEqual(v["acts"], ["diag"])
        self.assertEqual(e.act("t", "close")["err"], "ACCEPTED_UNVERIFIED")
        e.history_limit = 1
        v = e.close("t", reason=" 无查询接口 ", evidence=" case-42 ")
        trace = e.store.read_trace()
        self.assertEqual((trace[-1]["op"], trace[-1]["bytes"]), ("close", utf8_bytes(v)))
        self.assertNotIn("case-42", str(trace))
        self.assertEqual(e.learn()["total_bytes"], sum(ev.get("bytes", 0) for ev in trace))
        for view in (v, self.engine().status("t"), self.engine().resume("t"),
                     self.engine().create("submit", task_id="t")):
            self.assertTrue(view["closed"])
            self.assertNotIn("can_close", view)
            self.assertEqual((view["outcome"], view["closed_reason"]), ("closed_unverified", "无查询接口"))
            self.assertEqual((view["accepted"], view["pin"], view["acts"]), ("send", pin, []))
            self.assertEqual((view["ed"], view["gv"], view["ok"]), (True, False, False))
            self.assertNotIn("case-42", str(view))
        full = self.engine(False).resume("t")
        self.assertEqual(full["accepted_action"]["id"], pin)
        self.assertTrue(full["closed"] and full["effect_delivered"])
        self.assertFalse(full["done"] or full["goal_verified"] or full["failed"])
        self.assertEqual(full["available_actions"], [])
        task = e.store.load("t")
        self.assertTrue(task.terminal and task.write_locked)
        self.assertEqual((len(task.history), task.history[-1]["summary"]), (1, "case-42"))
        self.assertEqual(task.history[-1]["intent_id"], pin)
        self.assertEqual(self.writes, [pin])

    def test_close_requires_acceptance_and_nonempty_reason_and_evidence(self):
        e = self.engine()

        def rejected(code, reason="end", evidence="ref"):
            before = e.store.load("t").to_dict()
            self.assertEqual(e.close("t", reason=reason, evidence=evidence)["err"], code)
            self.assertEqual(e.store.load("t").to_dict(), before)

        rejected("NO_ACCEPTED_ACTION")
        self.assertNotIn("can_close", e.status("t"))
        e.resolve_pending("t", self.writes[0], delivered=True, evidence="receipt")
        for bad in (None, True, 0, "", "  "):
            rejected("INVALID_CLOSE_REASON", reason=bad)
            rejected("INSUFFICIENT_EVIDENCE", evidence=bad)
        self.confirmed = True
        self.assertTrue(e.verify("t")["ok"])
        rejected("TASK_ALREADY_TERMINAL")
        self.assertTrue(e.resume("t")["gv"])

    def test_close_is_durable_if_trace_append_fails(self):
        e = self.engine()
        e.resolve_pending("t", self.writes[0], delivered=True, evidence="receipt")
        e.store.log_trace = Mock(side_effect=OSError("trace unavailable"))
        with self.assertRaises(OSError):
            e.close("t", reason="no query API", evidence="ref")
        recovered = self.engine(False).resume("t")
        self.assertTrue(recovered["closed"])
        self.assertEqual(recovered["last_step"]["summary"], "ref")
        self.assertEqual(self.engine().act("t", "send")["err"], "TASK_ALREADY_TERMINAL")
        self.assertEqual(len(self.writes), 1)

    def test_closed_intent_cannot_be_rewritten_or_revived_by_late_probes(self):
        e = self.engine(False)
        pin = self.writes[0]
        e.resolve_pending("t", pin, delivered=True, evidence="receipt")
        self.assertTrue(e.close("t", reason="final", evidence="ref")["closed"])
        e = self.engine()
        before = e.store.load("t").to_dict()
        e.verifier = Mock(return_value=(True, "late", {}))
        e.discoverer = Mock(return_value={"late": True})
        for v in (e.act("t", "send"), e.act("t", "diag"), e.verify("t"), e.discover("t"),
                  e.close("t", reason="replace", evidence="other"),
                  e.resolve_pending("t", pin, delivered=False, evidence="late")):
            self.assertEqual(v["err"], "TASK_ALREADY_TERMINAL")
            self.assertFalse(v["ok"] or v["gv"] or v["acts"])
        self.assertEqual(e.actions("t", describe=True)["acts"], [])
        e.verifier.assert_not_called()
        e.discoverer.assert_not_called()
        self.assertEqual(e.store.load("t").to_dict(), before)
        self.assertEqual(self.writes, [pin])
