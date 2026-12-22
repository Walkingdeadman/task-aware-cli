import tempfile
import unittest

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class AutomaticReads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(temp.name)
        self.calls = []
        self.abort = ActionSpec("abort", "", self.fail, side_effect="read", safe_auto=True, escape=True)

    def run_case(self, actions, budget=8):
        return TaskEngine(self.store, "s", actions, self.fail, max_auto_steps=budget).create("demo")

    def lag(self, task, params):
        self.calls.append("read")
        return TransitionResult("s", error_code="INDEX_LAG", effect_delivered=False, retryable=True)

    def test_retry_then_success_with_manual_escape(self):
        def probe(t, p):
            return self.lag(t, p) if not self.calls else TransitionResult("done", goal_verified=True)
        read = ActionSpec("inspect", "", probe, side_effect="read", safe_auto=True)
        v = self.run_case(lambda t: [self.abort, read])
        self.assertEqual(v["auto"], ["inspect", "inspect"])
        self.assertTrue(v["gv"])
        trace = [e for e in self.store.read_trace() if e["op"] == "act"]
        self.assertEqual((trace[0]["error_code"], trace[1]["retry"]), ("INDEX_LAG", 1))

    def test_hard_bounds_and_no_write_replay(self):
        for kind, budget, cost, count in (("read", 8, "control", 2), ("read", 1, "control", 1),
                                          ("read", 8, "external", 1), ("write", 8, "control", 1)):
            self.calls.clear()
            spec = ActionSpec("poll", "", self.lag, side_effect=kind, safe_auto=True,
                              idempotent=True, cost_class=cost)
            v = self.run_case(lambda t: [spec], budget)
            self.assertEqual(len(self.calls), count)
            self.assertEqual(v["err"], "INDEX_LAG")

    def test_branch_and_risk_changes_stop_retry(self):
        read = ActionSpec("inspect", "", self.lag, side_effect="read", safe_auto=True)
        write = ActionSpec("inspect", "", self.fail, safe_auto=True, idempotent=True)
        self.assertEqual(self.run_case(lambda t: [write if self.calls else read])["auto"], ["inspect"])
        self.assertEqual(self.run_case(lambda t: [self.abort])["auto_stop"], "escape_only")
        self.assertEqual(self.run_case(lambda t: [read, ActionSpec("wait", "", self.fail)])["auto_stop"],
                         "await_decision")
        with self.assertRaises(ValueError):
            ActionSpec("danger", "", self.fail, escape=True)
        with self.assertRaises(TypeError):
            TransitionResult("s", retryable=1)

    def test_budget_stops_before_extra_capture_and_reports_each_call(self):
        def capture():
            self.calls.append("frame")
        def vision(t, params):
            for _ in range(3):
                params["capture"](capture)
            return TransitionResult("end", goal_verified=True)
        def spec(n, gated=False):
            return ActionSpec("inspect", "", vision, side_effect="read", cost_class="vision",
                              vision_budget=n, safe_auto=True, requires_explicit_gate=gated)
        for action in (spec(0), spec(2, True)):
            self.assertNotIn("auto", self.run_case(lambda t: [action]))
        self.assertFalse(self.calls)
        v = self.run_case(lambda t: [spec(2)])
        self.assertEqual(v["err"], "VISION_BUDGET_EXHAUSTED")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(v["vision"], [{"action": "inspect", "frames": 2, "vision_budget": 2}])
        self.assertTrue(self.run_case(lambda t: [spec(3)])["gv"])
        e = TaskEngine(self.store, "s", lambda t: [spec(2)], self.fail, auto_advance=False)
        tid = e.create("check")["id"]
        self.assertEqual(e.act(tid, "inspect")["vision"][0]["frames"], 2)
        self.assertEqual(e.learn()["vision_frames"], 7)
        with self.assertRaises(ValueError):
            ActionSpec("write", "", vision, cost_class="vision", vision_budget=1)
        with self.assertRaises(ValueError):
            spec(True)
