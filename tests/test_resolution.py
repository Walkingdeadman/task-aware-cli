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

    def test_diagnostic_failures_report_the_request_and_preserve_the_write(self):
        e = self.engine()
        pin = self.writes[0]
        e.resolve_pending("t", pin, delivered=True, evidence="receipt")
        before = e.store.load("t").to_dict()
        for compact in (True, False):
            engine = self.engine(compact)
            ed, err = ("ed", "err") if compact else ("effect_delivered", "error_code")
            for flags, code in ((dict(error_code="DIAG_TIMEOUT"), "DIAG_TIMEOUT"),
                                (dict(failed=True), "DIAGNOSTIC_FAILED"),
                                (dict(outcome_unknown=True), "DIAGNOSTIC_OUTCOME_UNKNOWN"),
                                (dict(effect_delivered=False), "DIAGNOSTIC_NOT_DELIVERED")):
                with self.subTest(compact=compact, code=code):
                    def read(task, params):
                        return TransitionResult("ignored", facts={"partial": True}, **flags)

                    engine.actions_for_state = lambda task: [ActionSpec("probe", "", read, side_effect="read")]
                    view = engine.act("t", "probe")
                    self.assertFalse(view[ed])
                    self.assertEqual(view[err], code)
                    self.assertTrue(engine.status("t")[ed] and engine.resume("t")[ed])
                    self.assertEqual(engine.store.load("t").to_dict(), before)

    def test_locked_vision_errors_are_learned_per_action_without_double_counting(self):
        def over_budget(task, params):
            params["capture"](lambda: None)
            params["capture"](lambda: None)
            self.fail("second capture must be refused")

        e = self.engine()
        e.actions_for_state = lambda t: [
            ActionSpec(name, "", over_budget, side_effect="read", cost_class="vision", vision_budget=1)
            for name in ("left", "right")]
        for name in ("left", "right"):
            self.assertFalse(e.act("t", name)["ed"])
        self.assertFalse([p for p in e.learn()["proposals"] if p["kind"] == "new_recovery_rule"])
        e.resolve_pending("t", self.writes[0], delivered=True, evidence="receipt")
        view = e.act("t", "left")
        self.assertFalse(view["ed"])
        self.assertEqual(view["err"], "VISION_BUDGET_EXHAUSTED")
        events = e.store.read_trace()
        self.assertEqual((events[-1]["action"], events[-1]["error_code"]), ("left", view["err"]))
        report = e.learn()
        self.assertEqual(report["vision_frames"], 3)
        self.assertEqual(report["total_bytes"], sum(ev.get("bytes", 0) for ev in events))
        rules = [p for p in report["proposals"] if p["kind"] == "new_recovery_rule"]
        self.assertEqual([(p["state"], p["action"], p["error_code"]) for p in rules],
                         [("ready", "left", "VISION_BUDGET_EXHAUSTED")])

    def test_preview_error_does_not_count_as_an_executed_diagnostic(self):
        def specs(t):
            return [ActionSpec("write", "", lambda s, p: TransitionResult("ready", goal_verified=True)),
                    ActionSpec("check", "", lambda s, p: TransitionResult("ready", error_code="NO_DATA"),
                               side_effect="read")]

        e = TaskEngine(TaskStore(self.root), "ready", specs, self.fail, evidence_ttl=30)
        e.create("task", task_id="verify")
        self.assertTrue(e.act("verify", "write")["verify_required"])
        self.assertTrue(e.act("verify", "check", {"dry_run": True})["dry"])
        self.assertFalse(e.act("verify", "check")["ed"])
        self.assertTrue(e.resume("verify")["ed"])
        self.assertFalse([p for p in e.learn()["proposals"] if p["kind"] == "new_recovery_rule"])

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


class StageResolutionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name
        self.sent = []

    def engine(self, **kwargs):
        def perform(task, params):
            action = task.pending_action["action"]
            self.sent.append(action)
            if action == "deploy":
                return TransitionResult("ready", effect_delivered=False, outcome_unknown=True)
            return TransitionResult("finished", goal_verified=True)

        def specs(task):
            deploy = ActionSpec("deploy", "", perform)
            if task.state in ("ready", "retry"):
                return [deploy]
            if task.state == "check":
                return [ActionSpec("publish", "", perform, safe_auto=True, idempotent=True)]
            if task.state == "unhealthy":
                return [deploy, ActionSpec("rollback", "", perform, side_effect="destructive")]
            return []

        return TaskEngine(TaskStore(self.root), "ready", specs,
                          lambda t: (self.sent == ["deploy", "publish"], "checked", {}),
                          **kwargs)

    def start(self):
        engine = self.engine()
        engine.create("release", task_id="t")
        return engine.act("t", "deploy")["pin"]

    def test_settle_intermediate_write_and_verify_goal_separately(self):
        pin = self.start()
        e = self.engine(history_limit=1)
        result = e.resolve_pending("t", pin, delivered=True, evidence="receipt", next_state="check")
        self.assertEqual((result["outcome"], result["st"], result["acts"]), ("step_settled", "check", ["publish"]))
        self.assertTrue(result["ed"])
        self.assertFalse(result["ok"] or result["gv"])
        self.assertEqual(self.sent, ["deploy"])
        log = e.store.load("t").history
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0]["from"], log[0]["to"], log[0]["intent_id"]), ("ready", "check", pin))
        self.assertNotIn("receipt", str(e.store.read_trace()))
        self.assertEqual(self.engine().resume("t")["acts"], ["publish"])
        self.assertIn("err", e.act("t", "deploy"))
        self.assertTrue(self.engine().act("t", "publish")["verify_required"])
        self.assertFalse(self.engine().status("t")["gv"])
        self.assertTrue(self.engine().verify("t")["ok"])
        self.assertEqual(self.sent, ["deploy", "publish"])

    def test_accepted_step_can_be_settled_for_explicit_rollback(self):
        pin = self.start()
        e = self.engine()
        e.resolve_pending("t", pin, delivered=True, evidence="receipt")
        self.assertFalse(e.verify("t")["gv"])
        self.assertEqual(e.act("t", "rollback")["err"], "ACCEPTED_UNVERIFIED")
        before = e.store.load("t").to_dict()
        for key, ref in ((pin, " "), ("stale", "snapshot")):
            refusal = e.resolve_pending("t", key, delivered=True, evidence=ref, next_state="unhealthy")
            self.assertIn("err", refusal)
            self.assertEqual(e.store.load("t").to_dict(), before)
        result = self.engine(compact_output=False).resolve_pending(
            "t", pin, delivered=True, evidence="unhealthy snapshot", next_state="unhealthy")
        self.assertEqual(result["available_actions"], ["rollback"])
        self.assertEqual(self.sent, ["deploy"])
        self.assertIn("err", e.act("t", "deploy"))
        self.assertEqual(e.resume("t")["acts"], ["rollback"])
        e.act("t", "rollback")
        self.assertFalse(e.verify("t")["gv"])
        self.assertEqual(self.sent, ["deploy", "rollback"])

    def test_invalid_settlement_never_unlocks_or_changes_snapshot(self):
        pin = self.start()
        e = self.engine()
        before = e.store.load("t").to_dict()
        for target, delivered in (("ready", True), (" ", True), (1, True), ("missing", True),
                                  ("retry", True), ("check", False)):
            with self.subTest(target=target):
                view = e.resolve_pending("t", pin, delivered=delivered, evidence="receipt", next_state=target)
                self.assertEqual(view["err"], "INVALID_NEXT_STATE")
                self.assertEqual(e.store.load("t").to_dict(), before)
        self.assertEqual(self.sent, ["deploy"])
