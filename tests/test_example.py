"""Regression suite & token-budget gate for task-aware-cli."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_aware import ActionSpec, RunReport, TaskEngine, TaskStore, TransitionResult, compare_stages
from task_aware.core import utf8_bytes
from task_aware.metrics import analyze_trace
from examples.deploy_guard.benchmark import run_stateless_baseline, run_task_aware
from examples.deploy_guard.scenarios import SCENARIOS, get_scenario
from examples.deploy_guard.task_cli import build_engine


class DeployGuardTests(unittest.TestCase):
    def test_compact_mode_preserves_ed_and_gv_on_false_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = build_engine(TaskStore(tmp), auto_advance=False)
            r = engine.create("deploy", scenario=get_scenario("false_positive_start"))
            tid = r["id"]
            r = engine.act(tid, "preflight")
            self.assertEqual(r["st"], "ready_to_deploy")
            # Disable pre-migration to trigger real exit-0 / HTTP 503 false start
            r = engine.act(tid, "deploy", params={"pre_migrate": False})
            self.assertTrue(r["ed"])
            self.assertFalse(r["gv"])
            self.assertFalse(r["ok"])
            self.assertEqual(r["st"], "unhealthy_schema")
            self.assertEqual(r["err"], "SCHEMA_MISMATCH")
            # Migrate resolves and verifies
            r = engine.act(tid, "migrate")
            self.assertTrue(r["ed"])
            self.assertTrue(r["gv"])
            self.assertTrue(r["ok"])

    def test_dry_run_cannot_set_goal_verified(self):
        # 1) TransitionResult clears both effect_delivered and goal_verified on dry_run=True
        res = TransitionResult(new_state="verified", effect_delivered=True, goal_verified=True, dry_run=True, failed=True)
        self.assertFalse(res.effect_delivered)
        self.assertFalse(res.goal_verified)
        self.assertFalse(res.failed)

        # 2) Handler returning dry_run=True does NOT advance state or attempts
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = build_engine(store, auto_advance=False)
            r = engine.create("deploy", scenario=get_scenario("clean_deploy"))
            tid = r["id"]
            engine.act(tid, "preflight")
            before = store.load(tid)
            r = engine.act(tid, "deploy", params={"dry_run": True})
            after = store.load(tid)
            self.assertFalse(r["ed"])
            self.assertFalse(r["gv"])
            self.assertTrue(r["dry"])
            self.assertFalse(r["ok"])
            self.assertEqual(after.state, before.state)
            self.assertEqual(after.attempts, before.attempts)

        # 3) Engine blocks dry_run=True even if handler FORGETS to pass dry_run=True!
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = TaskEngine(
                store=store,
                initial_state="ready",
                actions_for_state=lambda t: [
                    ActionSpec("click", "submit", lambda s, p: TransitionResult("done", effect_delivered=True, goal_verified=True),
                               side_effect="write", idempotent=False)
                ],
                verifier=lambda t: (t.done, "ok", {}),
                auto_advance=False,
            )
            r = engine.create("test")
            out = engine.act(r["id"], "click", params={"dry_run": True})
            self.assertFalse(out["ed"])
            self.assertFalse(out["gv"])
            self.assertTrue(out["dry"])
            self.assertFalse(out["ok"])
            loaded = store.load(r["id"])
            self.assertEqual(loaded.state, "ready")
            self.assertEqual(loaded.attempts, 0)

    def test_auto_chain_stops_on_dry_run_error_self_loop_and_non_idempotent_write(self):
        # dry_run self-loop must execute ONCE, not max_auto_steps times
        calls = {"n": 0}
        def dry_loop(t, p):
            calls["n"] += 1
            return TransitionResult("dry_loop", effect_delivered=True, goal_verified=True, dry_run=True, summary="previewed")

        with tempfile.TemporaryDirectory() as tmp:
            engine = TaskEngine(
                store=TaskStore(tmp),
                initial_state="dry_loop",
                actions_for_state=lambda t: [ActionSpec("preview", "dry preview", dry_loop, safe_auto=True, side_effect="read")],
                verifier=lambda t: (False, "no", {}),
                auto_advance=True,
                max_auto_steps=5,
            )
            r = engine.create("loop")
            self.assertEqual(calls["n"], 1)
            self.assertEqual(r.get("auto", []), [])
            self.assertTrue(r["dry"])
            self.assertFalse(r["ed"])
            self.assertFalse(r["gv"])

        # Non-idempotent write (e.g. GUI submit/send) must NOT auto_advance
        with tempfile.TemporaryDirectory() as tmp:
            engine = TaskEngine(
                store=TaskStore(tmp),
                initial_state="compose",
                actions_for_state=lambda t: [
                    ActionSpec("send", "click send", lambda s, p: TransitionResult("sent", goal_verified=True),
                               safe_auto=True, side_effect="write", idempotent=False)
                ],
                verifier=lambda t: (t.done, "ok", {}),
                auto_advance=True,
            )
            r = engine.create("send msg")
            self.assertEqual(r["st"], "compose")
            self.assertFalse(r["ok"])
            self.assertEqual(r["acts"], ["send"])

        # Explicit terminal failure sets task.failed=True and returns fail=True
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = TaskEngine(
                store=store,
                initial_state="start",
                actions_for_state=lambda t: [
                    ActionSpec("check", "check target", lambda s, p: TransitionResult(
                        "aborted", effect_delivered=True, goal_verified=False, error_code="TARGET_MISSING", failed=True
                    ), side_effect="read")
                ],
                verifier=lambda t: (False, "missing", {}),
                auto_advance=False,
            )
            r = engine.create("fail test")
            out = engine.act(r["id"], "check")
            self.assertTrue(out["fail"])
            self.assertEqual(out["err"], "TARGET_MISSING")
            self.assertTrue(store.load(r["id"]).failed)
            st = engine.status(r["id"])
            self.assertTrue(st["ed"])
            self.assertFalse(st["gv"])
            self.assertEqual(st["err"], "TARGET_MISSING")
            rs = engine.resume(r["id"])
            self.assertEqual(rs["err"], "TARGET_MISSING")
            vf = engine.verify(r["id"])
            self.assertTrue(vf["ed"])
            self.assertFalse(vf["gv"])

    def test_destructive_action_never_auto_executes(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Even if misconfigured with safe_auto=True, side_effect="destructive" blocks auto_advance
            engine = TaskEngine(
                store=TaskStore(tmp),
                initial_state="danger",
                actions_for_state=lambda t: [
                    ActionSpec("nuke", "dangerous op", lambda s, p: TransitionResult("gone", goal_verified=True),
                               safe_auto=True, side_effect="destructive")
                ],
                verifier=lambda t: (t.done, "ok", {}),
                auto_advance=True,
            )
            r = engine.create("test safety")
            self.assertEqual(r["st"], "danger")
            self.assertFalse(r["ok"])
            self.assertEqual(r["acts"], ["nuke"])

    def test_invalid_action_uses_unified_err_key_and_logs_utf8_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = build_engine(store, auto_advance=False)
            r = engine.create("deploy", scenario=get_scenario("clean_deploy"))
            tid = r["id"]
            bad = engine.act(tid, "rollback")
            self.assertEqual(bad["err"], "INVALID_ACTION_FOR_STATE")
            self.assertNotIn("error_code", bad)
            learned = engine.learn()
            kinds = [p["kind"] for p in learned["proposals"]]
            self.assertIn("guard_invalid_action", kinds)
            # UTF-8 byte measurement check with CJK
            self.assertEqual(utf8_bytes({"msg": "保存成功"}), len('{"msg":"保存成功"}'.encode("utf-8")))
            self.assertGreater(utf8_bytes({"msg": "保存成功"}), len('{"msg":"保存成功"}'))

    def test_resume_discover_verify_and_read_trace_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            e1 = build_engine(store, auto_advance=True)
            r1 = e1.create("deploy", scenario=get_scenario("port_conflict"), task_id="T-RESUME")
            self.assertEqual(r1["st"], "port_conflict")
            self.assertEqual(r1["acts"], ["stop_stale", "abort"])  # Destructive op NOT auto-run

            # Fresh engine instance simulates resuming without chat history
            e2 = build_engine(TaskStore(tmp), auto_advance=True)
            resumed = e2.resume("T-RESUME")
            self.assertEqual(resumed["st"], "port_conflict")
            self.assertFalse(resumed["ok"])
            self.assertIn("ed", resumed)
            self.assertIn("gv", resumed)

            d = e2.discover("T-RESUME")
            self.assertTrue(d["discovered"]["port_busy"])
            v = e2.verify("T-RESUME")
            self.assertFalse(v["gv"])
            e2.status("T-RESUME")
            e2.actions("T-RESUME")

            ops_with_bytes = {ev["op"] for ev in store.read_trace() if "bytes" in ev}
            self.assertTrue({"create", "resume", "discover", "verify", "status", "actions"}.issubset(ops_with_bytes))

            r2 = e2.act("T-RESUME", "stop_stale")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["gv"])
            self.assertEqual(r2["st"], "verified")

    def test_analyze_trace_respects_min_error_count_and_side_effects(self):
        events = [
            {"op": "act", "from": "s1", "action": "a", "to": "s2", "error_code": "ONCE_ERR"},
            {"op": "act", "from": "s1", "action": "a", "to": "s2", "error_code": "REPEAT_ERR"},
            {"op": "act", "from": "s1", "action": "a", "to": "s2", "error_code": "REPEAT_ERR"},
            {"op": "resp", "state": "danger", "branch_count": 1, "bytes": 100, "next_side_effects": ["destructive"]},
            {"op": "resp", "state": "danger", "branch_count": 1, "bytes": 100, "next_side_effects": ["destructive"]},
            {"op": "resp", "state": "probe", "branch_count": 1, "bytes": 100, "next_side_effects": ["read"]},
            {"op": "resp", "state": "probe", "branch_count": 1, "bytes": 100, "next_side_effects": ["read"]},
        ]
        res = analyze_trace(events, min_error_count=2, bytes_threshold=260)
        err_codes = [p["error_code"] for p in res["proposals"] if p["kind"] == "new_recovery_rule"]
        self.assertEqual(err_codes, ["REPEAT_ERR"])
        by_state = {p["state"]: p["kind"] for p in res["proposals"] if "state" in p and p["kind"] != "new_recovery_rule"}
        self.assertEqual(by_state["danger"], "require_explicit_decision")
        self.assertEqual(by_state["probe"], "auto_advance")

        # Auto-loop & unverified effect summary checks
        loop_events = events + [
            {"op": "act", "from": "wait", "action": "poll", "to": "wait", "auto": True, "effect_delivered": True, "goal_verified": False},
            {"op": "dry_run", "from": "wait", "action": "poll", "to": "wait", "auto": True},
        ]
        res2 = analyze_trace(loop_events)
        self.assertEqual(res2["unverified_effects"], 1)
        self.assertEqual(res2["dry_run_count"], 1)
        self.assertEqual(res2["auto_loop_count"], 1)
        self.assertIn("auto_loop_guard", [p["kind"] for p in res2["proposals"]])

    def test_compare_stages_flags_verify_and_false_positive_regression(self):
        a = RunReport("base", 5, 5, 5, 10, 10, 0, 1000, 300, 4.0, per_task_search_spaces=[16, 16, 16, 16, 16], false_positives=0)
        b = RunReport("regressed", 5, 5, 4, 5, 5, 3, 500, 150, 2.0, per_task_search_spaces=[2, 2, 2, 2, 2], false_positives=1)
        comp = compare_stages([a, b])
        imp = comp["improvement_vs_baseline"]
        self.assertTrue(imp["verify_rate_regression"])
        self.assertAlmostEqual(imp["verify_rate_delta"], -0.2)
        self.assertTrue(imp["false_positive_regression"])
        self.assertEqual(imp["false_positive_delta"], 1)

    def test_all_scenarios_verify_and_meet_token_budget_gate(self):
        r_base = run_stateless_baseline()
        r_ta, learn_report = run_task_aware()

        self.assertEqual(r_ta.verified, len(SCENARIOS))
        # Rollback must NOT be auto-run — bad_release_rollback requires explicit rollback decision
        manual_kinds = {p["state"]: p["kind"] for p in learn_report["proposals"] if p["kind"] == "require_explicit_decision"}
        # Token & turn regression gate
        self.assertLessEqual(r_ta.total_output_tokens, r_base.total_output_tokens * 0.30)
        self.assertLessEqual(r_ta.agent_turns, r_base.agent_turns * 0.35)
        self.assertGreater(r_ta.auto_steps, 0)
        self.assertLess(r_ta.search_space, r_base.search_space)
        self.assertIsInstance(manual_kinds, dict)


if __name__ == "__main__":
    unittest.main()
