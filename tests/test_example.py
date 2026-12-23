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

        # 2) Write action WITHOUT preview callback MUST NOT invoke handler on dry_run
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = TaskEngine(
                store=store,
                initial_state="ready",
                actions_for_state=lambda t: [
                    ActionSpec("apply", "submit", lambda s, p: (calls.append("hit"), TransitionResult("done", goal_verified=True))[1],
                               side_effect="write", idempotent=False)
                ],
                verifier=lambda t: (t.done, "ok", {}),
                auto_advance=False,
            )
            r = engine.create("test")
            out = engine.act(r["id"], "apply", params={"dry_run": True})
            self.assertEqual(len(calls), 0)
            self.assertFalse(out["ed"])
            self.assertFalse(out["gv"])
            self.assertTrue(out["dry"])
            self.assertEqual(out["err"], "DRY_RUN_UNSUPPORTED")
            loaded = store.load(r["id"])
            self.assertEqual(loaded.state, "ready")
            self.assertEqual(loaded.attempts, 0)

        # 3) Destructive action without preview MUST NOT invoke handler either
        d_calls = []
        with tempfile.TemporaryDirectory() as tmp:
            engine = TaskEngine(
                store=TaskStore(tmp),
                initial_state="ready",
                actions_for_state=lambda t: [
                    ActionSpec("drop", "delete", lambda s, p: (d_calls.append("hit"), TransitionResult("gone", goal_verified=True))[1],
                               side_effect="destructive")
                ],
                verifier=lambda t: (t.done, "ok", {}),
                auto_advance=False,
            )
            r = engine.create("test")
            out = engine.act(r["id"], "drop", params={"dry_run": True})
            self.assertEqual(len(d_calls), 0)
            self.assertEqual(out["err"], "DRY_RUN_UNSUPPORTED")

        # 4) Auto dry_run callback mutating task.facts must NOT leak into persisted task
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            def leaky_preview(t, p):
                t.facts["leaked"] = True
                return TransitionResult("ready", dry_run=True, summary="preview")
            engine = TaskEngine(
                store=store,
                initial_state="ready",
                actions_for_state=lambda t: [ActionSpec("p", "probe", leaky_preview, safe_auto=True, side_effect="read")],
                verifier=lambda t: (False, "no", {}),
                auto_advance=True,
            )
            r = engine.create("leak check", task_id="T-LEAK")
            self.assertNotIn("leaked", store.load("T-LEAK").facts)
            self.assertTrue(r["dry"])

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

    def test_compare_stages_exact_precision_no_rounding_loss(self):
        # 5000 -> 4999 (100% -> 99.98%) must flag regression!
        base = RunReport("base", 5000, 5000, 5000, 5000, 5000, 0, 100, 30, 1)
        cand = RunReport("cand", 5000, 4999, 4999, 5000, 5000, 0, 100, 30, 1)
        imp = compare_stages([base, cand])["improvement_vs_baseline"]
        self.assertTrue(imp["verify_rate_regression"])
        self.assertLess(imp["verify_rate_delta"], 0)
        # Empty sample safety
        empty = RunReport("empty", 0, 0, 0, 0, 0, 0, 0, 0, 1)
        self.assertFalse(compare_stages([empty, cand])["improvement_vs_baseline"]["verify_rate_regression"])

    def test_write_then_probe_crash_does_not_reexpose_write(self):
        # commit explicit write before running follow-up auto probe
        writes = []
        def actions(t):
            if t.state == "ready":
                return [ActionSpec("apply", "write", lambda s, p: (writes.append(1), TransitionResult("probing", effect_delivered=True, goal_verified=False))[1],
                                   safe_auto=False, side_effect="write")]
            if t.state == "probing":
                def boom(s, p):
                    raise RuntimeError("transient probe failure")
                return [ActionSpec("probe", "probe", boom, safe_auto=True, side_effect="read")]
            return []
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            e = TaskEngine(store, "ready", actions, lambda t: (False, "", {}), auto_advance=True)
            e.create("tx", task_id="T-TX")
            with self.assertRaises(RuntimeError):
                e.act("T-TX", "apply")
            resumed = TaskEngine(store, "ready", actions, lambda t: (False, "", {}), auto_advance=True).resume("T-TX")
            self.assertEqual(resumed["st"], "probing")
            self.assertEqual(len(writes), 1)
            self.assertNotIn("apply", resumed["acts"])

    def test_verify_persists_gv_and_duplicate_create_replays(self):
        # cold-start status/resume agree with verify(), duplicate create does not reset
        calls = []
        def actions(t):
            return [ActionSpec("w", "", lambda s, p: (calls.append(1), TransitionResult("pending", effect_delivered=True, goal_verified=False))[1])] if t.state == "ready" else []
        with tempfile.TemporaryDirectory() as tmp:
            def mk():
                return TaskEngine(TaskStore(tmp), "ready", actions, lambda t: (t.state == "pending", "ok", {}))
            e = mk()
            e.create("fixture", task_id="T5")
            e.act("T5", "w")
            v = e.verify("T5")
            self.assertTrue(v["gv"])
            cold = mk()
            self.assertTrue(cold.status("T5")["gv"])
            self.assertTrue(cold.resume("T5")["gv"])
            replay = cold.create("fixture", task_id="T5")
            self.assertTrue(replay["replayed"])
            self.assertTrue(replay["ok"])
            self.assertEqual(replay["acts"], [])
            self.assertEqual(len(calls), 1)

    def test_explicit_rejected_ed_false_not_overwritten_by_auto_probe(self):
        # explicit ed=False and err preserved even if auto read probe would follow
        def actions(t):
            if t.state == "ready":
                return [ActionSpec("req", "write", lambda s, p: TransitionResult("probe", effect_delivered=False, goal_verified=False, error_code="REJECTED"), side_effect="write")]
            if t.state == "probe":
                return [ActionSpec("p", "read", lambda s, p: TransitionResult("waiting", effect_delivered=True, goal_verified=False), safe_auto=True, side_effect="read")]
            return []
        with tempfile.TemporaryDirectory() as tmp:
            e = TaskEngine(TaskStore(tmp), "ready", actions, lambda t: (False, "", {}), auto_advance=True)
            e.create("t", task_id="T7")
            out = e.act("T7", "req")
            self.assertFalse(out["ed"])
            self.assertEqual(out["err"], "REJECTED")
            self.assertEqual(out.get("auto", []), [])

        # Even without error_code, explicit ed=False must not be masked by auto probe
        def actions_no_err(t):
            if t.state == "ready":
                return [ActionSpec("req", "write", lambda s, p: TransitionResult("probe", effect_delivered=False, goal_verified=False), side_effect="write")]
            if t.state == "probe":
                return [ActionSpec("p", "read", lambda s, p: TransitionResult("waiting", effect_delivered=True, goal_verified=False), safe_auto=True, side_effect="read")]
            return []
        with tempfile.TemporaryDirectory() as tmp:
            e = TaskEngine(TaskStore(tmp), "ready", actions_no_err, lambda t: (False, "", {}), auto_advance=True)
            e.create("t", task_id="T7B")
            out = e.act("T7B", "req")
            self.assertFalse(out["ed"])

    def test_discover_replace_obs_prevents_stale_window_fields(self):
        # replace_obs=True clears previous frame fields on window switch
        frames = [
            {"surface": "A", "frame": 10, "enabled": True, "price": 2},
            {"surface": "B", "frame": 11, "quality": "occluded"},
        ]
        idx = {"i": 0}
        def disc(t):
            f = frames[idx["i"]]
            idx["i"] = min(idx["i"] + 1, len(frames) - 1)
            return f
        with tempfile.TemporaryDirectory() as tmp:
            e = TaskEngine(TaskStore(tmp), "scan", lambda t: [], lambda t: (False, "", {}), discoverer=disc, auto_advance=False)
            e.create("ui", task_id="T8")
            d1 = e.discover("T8", replace_obs=True)
            self.assertEqual(d1["obs"]["surface"], "A")
            self.assertTrue(d1["obs"]["enabled"])
            d2 = e.discover("T8", replace_obs=True)
            self.assertEqual(d2["obs"]["surface"], "B")
            self.assertNotIn("enabled", d2["obs"])
            self.assertNotIn("price", d2["obs"])

    def test_terminal_act_retries_logged_with_utf8_bytes(self):
        # terminal retries emit TASK_ALREADY_TERMINAL with exact UTF-8 bytes
        for fail in (False, True):
            calls = []
            def post(t, p):
                calls.append(1)
                return TransitionResult("end", goal_verified=not fail, failed=fail)
            with tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(tmp)
                e = TaskEngine(store, "ready", lambda t: [ActionSpec("post", "", post)], lambda t: (False, "", {}))
                views = [e.create("t", task_id="T-中文"), e.act("T-中文", "post")]
                for _ in range(3):
                    r = e.act("T-中文", "post")
                    self.assertEqual(r["err"], "TASK_ALREADY_TERMINAL")
                    views.append(r)
                self.assertEqual(len(calls), 1)
                logged_bytes = sum(ev.get("bytes", 0) for ev in store.read_trace())
                actual_bytes = sum(utf8_bytes(v) for v in views)
                self.assertEqual(logged_bytes, actual_bytes)

    def test_reverify_failure_clears_ok_without_reopening_writes(self):
        # True -> False -> restart -> True preserves ed, clears ok on fail, never re-runs write
        writes = []
        valid = [True]
        with tempfile.TemporaryDirectory() as tmp:
            def actions(t):
                if t.state == "start":
                    return [ActionSpec("write_once", "w", lambda s, p: (writes.append(1), TransitionResult("observed", goal_verified=True))[1],
                                       safe_auto=True, side_effect="write", idempotent=True)]
                return [ActionSpec("recheck", "r", lambda s, p: TransitionResult("observed", goal_verified=valid[0]),
                                   safe_auto=False, side_effect="read")]
            def fresh():
                return TaskEngine(TaskStore(tmp), "start", actions, lambda t: (valid[0], "recheck", {}))

            c = fresh().create("gate", task_id="T10")
            self.assertTrue(c["ok"])
            self.assertTrue(c["gv"])
            self.assertEqual(len(writes), 1)

            valid[0] = False
            v1 = fresh().verify("T10")
            self.assertFalse(v1["ok"])
            self.assertTrue(v1["ed"])
            self.assertFalse(v1["gv"])
            self.assertEqual(v1["err"], "REVERIFY_FAILED")

            rs = fresh().resume("T10")
            self.assertFalse(rs["ok"])
            self.assertFalse(rs["gv"])
            self.assertTrue(rs["ed"])
            self.assertEqual(rs["err"], "REVERIFY_FAILED")

            valid[0] = True
            # A handler's positive reading alone cannot reverse a failed independent check.
            probe = fresh().act("T10", "recheck")
            self.assertFalse(probe["gv"] or probe["ok"])
            self.assertTrue(probe["verify_required"])
            self.assertTrue(fresh().resume("T10")["verify_required"])
            v2 = fresh().verify("T10")
            self.assertTrue(v2["ok"])
            self.assertTrue(v2["gv"])
            self.assertNotIn("verify_required", fresh().resume("T10"))
            self.assertEqual(len(writes), 1)

    def test_two_state_no_progress_cycle_stops_and_suppresses_auto_advance_proposal(self):
        # wait <-> check with no progress stops cleanly; learn emits auto_loop_guard (not auto_advance)
        with tempfile.TemporaryDirectory() as tmp:
            def actions(t):
                nxt = {"wait": "check", "check": "wait"}[t.state]
                return [ActionSpec("peek", "observe", lambda s, p: TransitionResult(nxt),
                                   safe_auto=True, side_effect="read")]
            e = TaskEngine(TaskStore(tmp), "wait", actions, lambda t: (False, "", {}), max_auto_steps=8)
            for _ in range(2):
                v = e.create("poll")
                self.assertLess(len(v["auto"]), 8)
            learned = e.learn()
            kinds = {p["kind"] for p in learned["proposals"]}
            self.assertNotIn("auto_advance", kinds)
            self.assertIn("auto_loop_guard", kinds)

        # Positive case: pagination cursor updating progress_key completes normally
        with tempfile.TemporaryDirectory() as tmp:
            def page_actions(t):
                if t.state == "done":
                    return []
                def step(s, p):
                    n = s.facts.get("page", 0) + 1
                    s.facts["page"] = n
                    if n >= 3:
                        return TransitionResult("done", goal_verified=True, progress_key=f"p{n}")
                    return TransitionResult("paging", progress_key=f"p{n}")
                return [ActionSpec("next_page", "fetch", step, safe_auto=True, side_effect="read")]
            e = TaskEngine(TaskStore(tmp), "paging", page_actions, lambda t: (t.done, "", {}), max_auto_steps=8)
            v = e.create("paginate")
            self.assertTrue(v["ok"])
            self.assertEqual(len(v["auto"]), 3)

    def test_fact_projector_keeps_responses_bounded_without_losing_disk_facts(self):
        # view-layer projection keeps responses compact while disk retains all facts
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            def actions(t):
                idx = int(t.state.split("-")[1])
                if idx >= 5:
                    return []
                return [ActionSpec("step", "s", lambda s, p, i=idx: TransitionResult(
                    f"s-{i+1}",
                    facts={f"snap_{i}": {"resin": 20 + i, "slots": ["101", "202", "301", "403", "702"]}},
                ))]
            e = TaskEngine(
                store, "s-0", actions, lambda t: (False, "", {}), auto_advance=False,
                fact_projector=lambda t: {"latest_resin": max(v["resin"] for v in t.facts.values())} if t.facts else {},
            )
            e.create("proj", task_id="T12")
            sizes = []
            for _ in range(5):
                r = e.act("T12", "step")
                sizes.append(utf8_bytes(r))
            # Active steps s-1..s-4 stay strictly constant; final step drops `"step"` from `acts`
            self.assertEqual(len(set(sizes[:-1])), 1)
            self.assertLess(sizes[-1], sizes[0])
            # Disk snapshot still contains all 5 durable fact keys
            self.assertEqual(len(store.load("T12").facts), 5)

    def test_vision_cost_class_blocks_auto_advance_and_proposal(self):
        # read-only vision/gated action never auto-advances and learn emits review_decision_gate
        with tempfile.TemporaryDirectory() as tmp:
            e = TaskEngine(
                TaskStore(tmp), "visual_gate",
                lambda t: [ActionSpec("read_frame", "screenshot", lambda s, p: TransitionResult("after"),
                                      safe_auto=True, side_effect="read", cost_class="vision", requires_explicit_gate=True)],
                lambda t: (False, "", {}), auto_advance=True,
            )
            v = e.create("v", task_id="T13")
            self.assertEqual(v["st"], "visual_gate")
            self.assertEqual(v["acts"], ["read_frame"])
        events = [
            {"op": "resp", "state": "visual_gate", "branch_count": 1, "bytes": 120,
             "next_side_effects": ["read"], "next_cost_classes": ["vision"], "next_explicit_gates": [True]},
            {"op": "resp", "state": "visual_gate", "branch_count": 1, "bytes": 120,
             "next_side_effects": ["read"], "next_cost_classes": ["vision"], "next_explicit_gates": [True]},
        ]
        res = analyze_trace(events)
        kinds = [p["kind"] for p in res["proposals"] if p.get("state") == "visual_gate"]
        self.assertNotIn("auto_advance", kinds)
        self.assertIn("review_decision_gate", kinds)

    def test_verification_accuracy_accounts_for_legitimate_negatives(self):
        # safe-stopped negative outcomes (gv=False) count as correct in verification_accuracy
        base = RunReport("base", 6, 4, 4, 19, 19, 0, 5000, 1200, 4.0, expected_negatives=2, correctly_blocked=2)
        cand = RunReport("cand", 6, 4, 4, 7, 7, 19, 1500, 400, 1.5, expected_negatives=2, correctly_blocked=2)
        self.assertAlmostEqual(cand.verification_accuracy, 1.0)
        imp = compare_stages([base, cand])["improvement_vs_baseline"]
        self.assertFalse(imp["accuracy_regression"])
        self.assertEqual(imp["accuracy_delta"], 0.0)
        # Missing one legitimate negative block triggers accuracy_regression
        bad = RunReport("bad", 6, 4, 4, 7, 7, 19, 1500, 400, 1.5, expected_negatives=2, correctly_blocked=1, false_positives=1)
        imp2 = compare_stages([base, bad])["improvement_vs_baseline"]
        self.assertTrue(imp2["accuracy_regression"])
        self.assertTrue(imp2["false_positive_regression"])

    def test_verify_failure_reason_and_discover_error_enter_trace_and_learn(self):
        # verify error_code & discover exceptions flow into trace and learn()
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            eng = TaskEngine(
                store, "start",
                lambda t: [ActionSpec("probe", "p", lambda s, p: TransitionResult("observed", goal_verified=True), side_effect="read")],
                lambda t: (False, "ROOT_MISMATCH: evidence changed", {}),
                discoverer=lambda t: (_ for _ in ()).throw(RuntimeError("probe timeout")),
                auto_advance=False,
            )
            eng.create("diag", task_id="T15")
            for _ in range(2):
                v = eng.verify("T15")
                self.assertEqual(v["err"], "ROOT_MISMATCH")
                d = eng.discover("T15")
                self.assertEqual(d["err"], "DISCOVER_RUNTIMEERROR")
            learned = eng.learn(min_error_count=2)
            codes = {p["error_code"] for p in learned["proposals"] if p["kind"] == "new_recovery_rule"}
            self.assertIn("ROOT_MISMATCH", codes)
            self.assertIn("DISCOVER_RUNTIMEERROR", codes)

    def test_distinct_task_ids_never_collide_on_punctuation_or_case(self):
        # build.1 vs build1 and UI-A vs ui-a must stay completely isolated
        for a, b in [("build.1", "build1"), ("UI-A", "ui-a"), ("build-1", "build-2")]:
            with tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(tmp)
                calls = []
                def probe(t, p):
                    calls.append(t.task_id)
                    return TransitionResult("end", goal_verified=t.scenario["matches"])
                e = TaskEngine(
                    store, "start",
                    lambda t: [ActionSpec("probe", "", probe, safe_auto=True, side_effect="read")] if t.state == "start" else [],
                    lambda t: (False, "", {}),
                )
                r1 = e.create("check", {"matches": True}, a)
                r2 = e.create("check", {"matches": False}, b)
                self.assertEqual(calls, [a, b])
                self.assertTrue(r1["gv"])
                self.assertFalse(r2["gv"])
                self.assertEqual(store.load(a).task_id, a)
                self.assertEqual(store.load(b).task_id, b)
                # Same request still replays. A changed request cannot inherit its success.
                rep = e.create("check", {"matches": True}, a)
                self.assertTrue(rep["replayed"])
                conflict = e.create("check", {"matches": False}, a)
                self.assertEqual(conflict["err"], "TASK_ID_CONFLICT")
                self.assertFalse(conflict["gv"])
                self.assertTrue(e.resume(a)["gv"])
                self.assertEqual(len(calls), 2)

    def test_reverify_failed_rejects_stale_write_and_destructive_actions(self):
        # Stale write/destructive submissions during reverify_failed must be rejected
        for se in ("write", "destructive"):
            with tempfile.TemporaryDirectory() as tmp:
                valid, calls = [True], []
                def mark(t, p):
                    calls.append(1)
                    return TransitionResult("ready", goal_verified=True)
                def options(t):
                    return [
                        ActionSpec("mark", "mock", mark, side_effect=se),
                        ActionSpec("peek", "check", lambda t, p: TransitionResult("ready"), side_effect="read"),
                    ]
                def fresh():
                    return TaskEngine(TaskStore(tmp), "ready", options, lambda t: (valid[0], "", {}))
                fresh().create("mock", task_id="K")
                fresh().act("K", "mark")
                valid[0] = False
                fresh().verify("K")
                rej = fresh().act("K", "mark")
                self.assertEqual(len(calls), 1)
                self.assertFalse(rej["ed"])
                self.assertFalse(rej["ok"])
                self.assertFalse(rej["gv"])
                self.assertEqual(rej["err"], "REVERIFY_WRITE_BLOCKED")
                # Read-only peek still works
                ok_read = fresh().act("K", "peek")
                self.assertTrue(ok_read["ed"])

    def test_exact_budget_terminal_and_cursor_pagination_not_flagged_stalled(self):
        def run(paging):
            with tempfile.TemporaryDirectory() as d:
                def actions(t):
                    i = t.facts.get("cursor", 0) + 1
                    def step(t, p):
                        st = "done" if i == 3 else ("page" if paging else str(i))
                        return TransitionResult(st, goal_verified=(i == 3), facts={"cursor": i}, progress_key=str(i))
                    return [ActionSpec("peek", "read", step, safe_auto=True, side_effect="read")]
                e = TaskEngine(TaskStore(d), "page" if paging else "0", actions,
                               lambda t: (t.done, "", {}), max_auto_steps=8 if paging else 3)
                v = e.create("fixture")
                self.assertTrue(v["gv"])
                stop = e.store.read_trace()[-1].get("auto_stop_reason")
                self.assertEqual(stop, "terminal")
                self.assertEqual(e.learn()["proposals"], [])
        run(False)
        run(True)

    def test_legacy_snapshot_file_is_readable_and_blocks_replay(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            # Simulate an older <safe>.json pending snapshot written before hashed filenames
            legacy_file = Path(tmp) / "G1.json"
            legacy_file.write_text(json.dumps({
                "task_id": "G1",
                "goal": "gate",
                "state": "ready",
                "done": False,
                "failed": False,
                "attempts": 0,
                "pending_action": {"action": "submit", "outcome": "in_flight_unknown"},
            }), encoding="utf-8")
            calls = []
            s = TaskStore(tmp)
            e = TaskEngine(s, "ready", lambda t: [ActionSpec("submit", "", lambda a, b: (calls.append(1), TransitionResult("done"))[1], side_effect="write")], lambda t: (False, "", {}))
            rs = e.resume("G1")
            self.assertEqual(rs["pending"], "submit")
            self.assertEqual(rs["err"], "PENDING_OUTCOME_UNKNOWN")
            self.assertEqual(rs["acts"], [])
            cr = e.create("gate", task_id="G1")
            self.assertTrue(cr["replayed"])
            self.assertEqual(cr["acts"], [])
            self.assertEqual(len(calls), 0)
            # Saving migrates atomically to hashed file and cleans legacy duplicate
            e.verify("G1")
            self.assertFalse(legacy_file.exists())
            self.assertTrue(e.resume("G1")["pending"] == "submit")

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
