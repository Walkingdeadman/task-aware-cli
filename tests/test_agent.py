import tempfile
import unittest

from examples.deploy_guard.interactions import measure
from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult
from task_aware.agent import agent_response


class AgentResponseTests(unittest.TestCase):
    def test_equal_checks_fewer_responses(self):
        a, b = measure(False), measure(True)
        self.assertEqual(a["engine_calls"], b["engine_calls"])
        self.assertEqual(a["results"], b["results"])
        self.assertTrue(all(b["results"].values()))
        self.assertEqual((a["responses"], b["responses"]), (16, 8))
        self.assertLess(b["output_bytes"], a["output_bytes"])

    def test_disagreement_takes_precedence(self):
        with tempfile.TemporaryDirectory() as root:
            e = TaskEngine(TaskStore(root), "s", lambda t: [
                ActionSpec("send", "", lambda t, p: TransitionResult("sent", goal_verified=True))],
                lambda t: (False, "not found", {}))
            tid = e.create("x")["id"]
            v = agent_response(e, e.act(tid, "send"))
            self.assertTrue(v["step"]["gv"])
            self.assertFalse(v["ok"] or v["gv"] or v["acts"])
            self.assertEqual(v["err"], "REVERIFY_FAILED")

    def test_no_verification_or_execution_during_planning(self):
        with tempfile.TemporaryDirectory() as root:
            e = TaskEngine(TaskStore(root), "s", lambda t: [ActionSpec("send", "", self.fail)], self.fail)
            plan = e.create("x", dry_run=True)
            self.assertEqual(agent_response(e, plan), plan)
            self.assertEqual(agent_response(e, e.create("x"))["acts"][0]["side_effect"], "write")

    def test_project_observations_on_all_views(self):
        with tempfile.TemporaryDirectory() as root:
            for compact in (True, False):
                e = TaskEngine(TaskStore(root), "s", lambda t: [], lambda t: (False, "", {}),
                               discoverer=lambda t: {"a": "raw", "hidden": "private"},
                               fact_projector=lambda t: {"a": "public"}, compact_output=compact)
                tid = str(compact)
                e.create("x", task_id=tid)
                for view in (e.discover(tid, replace_obs=True), e.status(tid), e.resume(tid), e.verify(tid)):
                    self.assertEqual(view["obs"], {"a": "public"})
                    self.assertNotIn("private", str(view))
                self.assertEqual(e.store.load(tid).obs["hidden"], "private")
