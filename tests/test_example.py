"""Regression suite & token-budget gate for task-aware-cli."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_aware import TaskStore
from examples.deploy_guard.benchmark import _drive_task_cli, run_v0_stateless
from examples.deploy_guard.scenarios import SCENARIOS, get_scenario
from examples.deploy_guard.task_cli import build_engine


class DeployGuardTests(unittest.TestCase):
    def test_false_positive_start_is_caught_in_v1(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = build_engine(TaskStore(tmp), profile="v1")
            r = engine.create("deploy", scenario=get_scenario("false_positive_start"))
            tid = r["task_id"]
            r = engine.act(tid, "preflight")
            self.assertEqual(r["state"], "ready_to_deploy")
            r = engine.act(tid, "deploy")
            # Crucial invariant: exit 0 delivered != goal verified
            self.assertTrue(r["effect_delivered"])
            self.assertFalse(r["goal_verified"])
            self.assertEqual(r["state"], "unhealthy_schema")
            # Migrate resolves and verifies
            r = engine.act(tid, "migrate")
            self.assertTrue(r["goal_verified"])
            self.assertTrue(r["done"])

    def test_invalid_action_rejected_and_logged_for_learn(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = build_engine(store, profile="v1")
            r = engine.create("deploy", scenario=get_scenario("clean_deploy"))
            tid = r["task_id"]
            bad = engine.act(tid, "rollback")
            self.assertEqual(bad["error_code"], "INVALID_ACTION_FOR_STATE")
            learned = engine.learn()
            kinds = [p["kind"] for p in learned["proposals"]]
            self.assertIn("guard_invalid_action", kinds)

    def test_resume_across_fresh_store_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            e1 = build_engine(TaskStore(tmp), profile="v2")
            r1 = e1.create("deploy", scenario=get_scenario("port_conflict"), task_id="T-RESUME")
            self.assertEqual(r1["st"], "port_conflict")
            self.assertEqual(r1["acts"], ["stop_stale", "abort"])  # Destructive op NOT auto-run

            # Simulate brand-new process / new agent with zero chat history
            e2 = build_engine(TaskStore(tmp), profile="v2")
            resumed = e2.resume("T-RESUME")
            self.assertEqual(resumed["st"], "port_conflict")
            self.assertFalse(resumed["ok"])
            r2 = e2.act("T-RESUME", "stop_stale")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["st"], "verified")

    def test_discover_and_verify_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = build_engine(TaskStore(tmp), profile="v2")
            r = engine.create("deploy", scenario=get_scenario("port_conflict"), task_id="T-DISC")
            d = engine.discover(r["id"])
            self.assertTrue(d["discovered"]["port_busy"])
            v = engine.verify(r["id"])
            self.assertFalse(v["verified"])

    def test_all_scenarios_verify_and_v2_meets_token_budget_gate(self):
        r0 = run_v0_stateless()
        r1, learn_v1 = _drive_task_cli("v1", "v1")
        r2, _ = _drive_task_cli("v2", "v2")

        self.assertEqual(r1.verified, len(SCENARIOS))
        self.assertEqual(r2.verified, len(SCENARIOS))

        # v1 trace analyzer must discover auto_advance & compact_output opportunities
        kinds = {p["kind"] for p in learn_v1["proposals"]}
        self.assertIn("auto_advance", kinds)
        self.assertIn("compact_output", kinds)
        self.assertIn("new_recovery_rule", kinds)

        # Regression gate: v2 must beat v0 substantially on tokens AND turns
        self.assertLessEqual(r2.total_output_tokens, r0.total_output_tokens * 0.30)
        self.assertLessEqual(r2.agent_turns, r0.agent_turns * 0.30)
        self.assertGreater(r2.auto_steps, 0)
        self.assertLess(r2.search_space, r0.search_space)


if __name__ == "__main__":
    unittest.main()
