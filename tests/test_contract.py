"""Cold restarts, lost acknowledgements, and the response contract."""
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from examples.deploy_guard.scenarios import get_scenario
from examples.deploy_guard.task_cli import build_engine
from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class ContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)

    def test_lost_ack_locks_first_and_followup_writes(self):
        for mode in ("first", "after_read", "after_explicit", "explicit"):
            with self.subTest(mode=mode):
                effects = []

                def write(t, params):
                    intent = self.store.load(t.task_id).pending_action
                    self.assertEqual(intent["id"], t.pending_action["id"])
                    effects.append(intent["action"])
                    raise TimeoutError("lost acknowledgement")

                def actions(t):
                    if t.state == "scan":
                        return [ActionSpec("read", "", lambda s, p: TransitionResult("write"),
                                           side_effect="read", safe_auto=mode == "after_read")]
                    return [ActionSpec("apply", "", write, safe_auto=mode != "explicit", idempotent=True)]

                def engine():
                    start = "scan" if mode.startswith("after") else "write"
                    return TaskEngine(self.store, start, actions, lambda t: (bool(effects), "", {}))

                e = engine()
                with self.assertRaises(TimeoutError):
                    e.create("submit", task_id=mode)
                    e.act(mode, "read" if mode == "after_explicit" else "apply")
                fresh = engine()
                for v in (fresh.resume(mode), fresh.actions(mode), fresh.act(mode, "apply"),
                          fresh.create("submit", task_id=mode)):
                    self.assertEqual(v["err"], "PENDING_OUTCOME_UNKNOWN")
                    self.assertEqual(v["acts"], [])
                    self.assertFalse(v["ed"])
                    self.assertFalse(v["gv"])
                self.assertTrue(fresh.verify(mode)["gv"])
                self.assertFalse(fresh.status(mode)["ed"])
                self.assertIsNone(self.store.load(mode).pending_action)
                self.assertEqual(effects, ["apply"])

    def test_snapshot_reads_and_rejections_report_delivery(self):
        for compact in (True, False):
            e = build_engine(self.store, auto_advance=False)
            e.compact_output = compact
            ed, gv = ("ed", "gv") if compact else ("effect_delivered", "goal_verified")
            tid = str(compact)
            c = e.create("deploy", get_scenario("clean_deploy"), tid)
            for r in (c, e.status(tid), e.actions(tid), e.resume(tid), e.discover(tid), e.verify(tid)):
                self.assertIs(r[ed], False)
                self.assertIs(r[gv], False)
            e.act(tid, "preflight")
            e.act(tid, "deploy")
            v = e.act(tid, "deploy")
            self.assertFalse(v[ed])
            self.assertTrue(v[gv])
            self.assertTrue(e.status(tid)[ed])

    def test_replay_compares_original_input_not_mutated_scenario(self):
        e = build_engine(self.store)
        sc = get_scenario("clean_deploy")
        self.assertTrue(e.create("deploy", sc, "same")["ok"])
        replay = e.create("deploy", dict(reversed(list(sc.items()))), "same")
        self.assertTrue(replay["replayed"])
        for other in (e.create("different", sc, "same"), e.create("deploy", dict(sc, port_busy=True), "same")):
            self.assertEqual(other["err"], "TASK_ID_CONFLICT")
            self.assertEqual(other["acts"], [])
            self.assertFalse(other["gv"])
        self.assertTrue(e.resume("same")["ok"])

    def test_generated_id_collision_never_replaces_previous_task(self):
        e = build_engine(self.store, auto_advance=False)
        e.create("original", task_id="T-00000000")
        with patch("task_aware.core.uuid.uuid4", side_effect=[UUID(int=0), UUID(int=1 << 127)]):
            self.assertEqual(e.create("second")["id"], "T-80000000")
        self.assertEqual(self.store.load("T-00000000").goal, "original")
        with self.assertRaises(ValueError):
            e.create("second", task_id="")

    def test_unexpected_preview_does_not_persist_handler_changes(self):
        def preview(t, params):
            t.scenario["changed"] = t.facts["leak"] = t.obs["leak"] = True
            return TransitionResult("done", dry_run=True)

        for auto in (True, False):
            e = TaskEngine(self.store, "start", lambda t: [ActionSpec(
                "write", "", preview, safe_auto=auto, idempotent=True)], lambda t: (False, "", {}))
            v = e.create("preview")
            if not auto:
                v = e.act(v["id"], "write")
            self.assertTrue(v["dry"])
            task = self.store.load(v["id"])
            self.assertFalse(task.scenario or task.obs or task.facts or task.history or task.pending_action)

    def test_failed_verifier_invalidates_success_and_preserves_state(self):
        def verify(t):
            t.facts["invalid"] = True
            raise TimeoutError("sensitive diagnostic")

        e = TaskEngine(self.store, "s", lambda t: [ActionSpec(
            "write", "", lambda s, p: TransitionResult("ok", goal_verified=True))], verify)
        tid = e.create("write")["id"]
        e.act(tid, "write")
        view = e.verify(tid)
        self.assertEqual(view["err"], "VERIFY_TIMEOUTERROR")
        self.assertNotIn("sensitive diagnostic", str(view))
        self.assertFalse(e.resume(tid)["gv"])
        self.assertNotIn("invalid", self.store.load(tid).facts)
        self.assertEqual(e.actions(tid)["acts"], [])
        self.assertEqual([r["error_code"] for r in self.store.read_trace() if r["op"] == "verify"],
                         ["VERIFY_TIMEOUTERROR"])

    def test_failed_refresh_discards_old_button(self):
        frames = iter([{"submit": True}])
        e = TaskEngine(self.store, "s", lambda t: [ActionSpec("submit", "", lambda s, p: self.fail())] if t.obs else [],
                       lambda t: (False, "", {}), discoverer=lambda t: next(frames))
        tid = e.create("submit")["id"]
        self.assertEqual(e.discover(tid, replace_obs=True)["acts"], ["submit"])
        self.assertEqual(e.discover(tid, replace_obs=True)["acts"], [])
        self.assertEqual(e.resume(tid)["acts"], [])

    def test_auto_rejection_without_error_stops_before_write(self):
        def actions(t):
            if t.state == "probe":
                return [ActionSpec("probe", "", lambda s, p: TransitionResult("ready", effect_delivered=False),
                                   safe_auto=True, side_effect="read")]
            return [ActionSpec("write", "", lambda s, p: self.fail("unconfirmed probe"),
                               safe_auto=True, idempotent=True)]

        view = TaskEngine(self.store, "probe", actions, lambda t: (False, "", {})).create("gate")
        self.assertFalse(view["ed"])
        self.assertEqual(view["auto"], ["probe"])

    def test_bounded_history_keeps_attempt_count_and_trace(self):
        e = TaskEngine(self.store, "s", lambda t: [ActionSpec(
            "page", "", lambda s, p: TransitionResult("s"), side_effect="read")],
            lambda t: (False, "", {}), auto_advance=False, history_limit=3)
        tid = e.create("paginate")["id"]
        for _ in range(10):
            e.act(tid, "page")
        t = self.store.load(tid)
        self.assertEqual([s["step"] for s in t.history], [8, 9, 10])
        self.assertEqual(t.attempts, 10)
        self.assertEqual(sum(r["op"] == "act" for r in self.store.read_trace()), 10)
        with self.assertRaises(ValueError):
            TaskEngine(self.store, "s", e.actions_for_state, e.verifier, history_limit=0)

    def test_deploy_preview_and_healthy_wrong_version(self):
        e = build_engine(self.store, auto_advance=False)
        sc = dict(get_scenario("clean_deploy"), running_ver="other")
        tid = e.create("deploy", sc)["id"]
        bad = e.verify(tid)
        self.assertEqual(bad["err"], "VERSION_MISMATCH")
        self.assertFalse(bad["gv"])
        e.act(tid, "preflight")
        preview = e.act(tid, "deploy", {"dry_run": True})
        self.assertTrue(preview["dry"])
        self.assertNotIn("err", preview)
        self.assertFalse(preview["ed"] or preview["gv"])
        self.assertEqual(self.store.load(tid).scenario, sc)
        e.act(tid, "deploy")
        self.assertTrue(e.verify(tid)["gv"])
        rb = build_engine(self.store)
        other = rb.create("deploy", get_scenario("bad_release_rollback"))["id"]
        self.assertEqual(rb.act(other, "rollback")["st"], "rolled_back_verified")
        self.assertTrue(rb.verify(other)["gv"])

    def test_malformed_boolean_cannot_submit_or_fake_verify(self):
        never = lambda t, p: self.fail("unexpected write")
        for kw in ({"safe_auto": "false"}, {"idempotent": "false"}, {"requires_explicit_gate": 0}):
            with self.assertRaises(TypeError):
                ActionSpec("submit", "", never, **kw)
        with self.assertRaises(ValueError):
            ActionSpec("submit", "", never, cost_class="vison")
        with self.assertRaises(TypeError):
            TransitionResult("end", goal_verified="false")
        e = TaskEngine(self.store, "s", lambda t: [ActionSpec("submit", "", never)],
                       lambda t: {"ok": "false"})
        tid = e.create("submit")["id"]
        for bad in ("true", "false", 1, None):
            self.assertEqual(e.act(tid, "submit", {"dry_run": bad})["err"], "INVALID_DRY_RUN")
        for invalid in ({"ok": "false"}, (True, "ok", {}, "ERROR"), None, (1, "ok", {})):
            e.verifier = lambda t: invalid
            v = e.verify(tid)
            self.assertEqual(v["err"], "INVALID_VERIFIER_RESULT")
            self.assertFalse(v["gv"])

    def test_action_risks_are_available_on_demand(self):
        e = build_engine(self.store)
        tid = e.create("deploy", get_scenario("port_conflict"))["id"]
        self.assertEqual(e.actions(tid)["acts"], ["stop_stale", "abort"])
        stop, abort = e.actions(tid, describe=True)["acts"]
        self.assertEqual(stop["side_effect"], "destructive")
        self.assertFalse(stop["auto_eligible"] or stop["can_preview"])
        self.assertEqual(abort["side_effect"], "read")
        self.assertTrue(abort["can_preview"])
