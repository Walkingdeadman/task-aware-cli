"""Tests for action/result contracts: C01, C02, S01, S06, L01, and next_action_ids trace hook."""

from __future__ import annotations

import tempfile
import unittest

from examples.deploy_guard.scenarios import get_scenario
from examples.deploy_guard.task_cli import build_engine
from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class ActionContractTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)

    def _no_verify(self, task):
        return False, "", {}

    # ── C01: Contradictory TransitionResult ────────────────────────────────

    def test_c01_contradictory_results_rejected_and_lock_writes(self) -> None:
        cases = [
            ("gv_failed_err", dict(goal_verified=True, failed=True, error_code="NO_GO")),
            ("gv_failed_only", dict(goal_verified=True, failed=True)),
            ("gv_err_only", dict(goal_verified=True, error_code="PARTIAL")),
            ("gv_unknown", dict(goal_verified=True, outcome_unknown=True)),
        ]
        for tid, kwargs in cases:
            with self.subTest(case=tid):
                calls = []

                def handler(t, p, kw=kwargs):
                    calls.append(t.pending_action["id"])
                    t.facts["mutated"] = True
                    return TransitionResult("end", facts={"from_res": True}, **kw)

                actions = lambda t, h=handler: [ActionSpec("try", "write op", h, side_effect="write")]
                e = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=False)
                e.create("c01", task_id=tid)
                r = e.act(tid, "try")

                self.assertFalse(r["ok"])
                self.assertFalse(r["gv"])
                self.assertFalse(r["ed"])
                self.assertEqual(r["err"], "CONTRADICTORY_RESULT")
                self.assertEqual(r["st"], "start")
                self.assertEqual(r["acts"], [])
                self.assertEqual(r["pending"], "try")

                saved = self.store.load(tid)
                self.assertFalse(saved.done)
                self.assertFalse(saved.failed)
                self.assertFalse(saved.goal_verified)
                self.assertNotIn("mutated", saved.facts)
                self.assertNotIn("from_res", saved.facts)
                self.assertIsNotNone(saved.pending_action)
                self.assertEqual(saved.pending_action["id"], calls[0])

                # Cold restart must remain locked and block replay.
                fresh = TaskEngine(TaskStore(self.store.root), "start", actions, self._no_verify, auto_advance=False)
                rs = fresh.resume(tid)
                self.assertEqual(rs["acts"], [])
                self.assertEqual(rs["err"], "PENDING_OUTCOME_UNKNOWN")
                self.assertFalse(rs["ed"])
                self.assertFalse(rs["gv"])
                replay = fresh.act(tid, "try")
                self.assertEqual(replay["err"], "PENDING_OUTCOME_UNKNOWN")
                self.assertEqual(len(calls), 1)

    def test_c01_read_contradictory_and_auto_stop(self) -> None:
        def bad_read(t, p):
            return TransitionResult("end", goal_verified=True, failed=True, error_code="BAD_READ")

        e = TaskEngine(
            self.store,
            "start",
            lambda t: [ActionSpec("check", "read op", bad_read, safe_auto=True, side_effect="read")],
            self._no_verify,
            auto_advance=True,
        )
        v = e.create("c01-auto", task_id="c01-auto")
        self.assertFalse(v["ok"])
        self.assertFalse(v["gv"])
        self.assertFalse(v["ed"])
        self.assertEqual(v["err"], "CONTRADICTORY_RESULT")
        self.assertEqual(v["st"], "start")
        self.assertIsNone(self.store.load("c01-auto").pending_action)
        create_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "create"][-1]
        self.assertEqual(create_ev.get("auto_stop_reason"), "error")

    def test_c01_non_contradictory_schema_mismatch_and_dry_run_still_work(self) -> None:
        dry = TransitionResult("end", goal_verified=True, failed=True, outcome_unknown=True, error_code="PREVIEW_NOTE", dry_run=True)
        self.assertFalse(dry.goal_verified)
        self.assertFalse(dry.failed)
        self.assertFalse(dry.outcome_unknown)

        e = build_engine(self.store, auto_advance=False)
        r = e.create("deploy", scenario=get_scenario("false_positive_start"))
        tid = r["id"]
        e.act(tid, "preflight")
        out = e.act(tid, "deploy", params={"pre_migrate": False})
        self.assertTrue(out["ed"])
        self.assertFalse(out["gv"])
        self.assertEqual(out["st"], "unhealthy_schema")
        self.assertEqual(out["err"], "SCHEMA_MISMATCH")

    # ── C02: Duplicate & Blank Action IDs ──────────────────────────────────

    def test_c02_duplicate_action_ids_rejected_both_orders_zero_calls(self) -> None:
        for order in ("destructive_first", "read_first"):
            with self.subTest(order=order):
                calls = []

                def destructive(t, p):
                    calls.append("destructive")
                    return TransitionResult("end")

                def read_op(t, p):
                    calls.append("read")
                    return TransitionResult("end")

                specs = [
                    ActionSpec("go", "first", destructive, side_effect="destructive", safe_auto=True),
                    ActionSpec("go", "second", read_op, side_effect="read", safe_auto=True),
                ]
                if order == "read_first":
                    specs.reverse()

                tid = f"c02-{order}"
                e = TaskEngine(self.store, "screen", lambda t, s=specs: list(s), self._no_verify, auto_advance=True)
                first = e.create("dup", task_id=tid)
                queried = e.actions(tid)
                described = e.actions(tid, describe=True)
                status = e.status(tid)
                resumed = e.resume(tid)
                acted = e.act(tid, "go")

                for view in (first, queried, described, status, resumed, acted):
                    self.assertEqual(view["acts"], [])
                    self.assertEqual(view["err"], "AMBIGUOUS_ACTION_ID")
                self.assertFalse(acted["ed"])
                self.assertEqual(calls, [])

    def test_c02_blank_and_whitespace_action_ids_rejected_zero_calls(self) -> None:
        for idx, bad_id in enumerate(("", "   ", "\t\n")):
            with self.subTest(bad_id=bad_id):
                calls = []

                def op(t, p):
                    calls.append("called")
                    return TransitionResult("end")

                tid = f"c02-blank-{idx}"
                e = TaskEngine(
                    self.store,
                    "screen",
                    lambda t, aid=bad_id: [ActionSpec(aid, "blank", op, side_effect="write", safe_auto=True)],
                    self._no_verify,
                    auto_advance=True,
                )
                first = e.create("blank", task_id=tid)
                queried = e.actions(tid)
                acted = e.act(tid, bad_id)

                for view in (first, queried, acted):
                    self.assertEqual(view["acts"], [])
                    self.assertEqual(view["err"], "INVALID_ACTION_SPEC")
                self.assertEqual(calls, [])

    def test_c02_verbose_mode_reports_error_code(self) -> None:
        e = TaskEngine(
            self.store,
            "screen",
            lambda t: [
                ActionSpec("go", "a", lambda s, p: TransitionResult("end"), side_effect="read"),
                ActionSpec("go", "b", lambda s, p: TransitionResult("end"), side_effect="write"),
            ],
            self._no_verify,
            compact_output=False,
            auto_advance=False,
        )
        e.create("verbose-dup", task_id="c02-verbose")
        q = e.actions("c02-verbose")
        self.assertEqual(q["actions"], [])
        self.assertEqual(q["error_code"], "AMBIGUOUS_ACTION_ID")
        r = e.act("c02-verbose", "go")
        self.assertEqual(r["available_actions"], [])
        self.assertEqual(r["error_code"], "AMBIGUOUS_ACTION_ID")

    # ── S01: Explicit outcome_unknown ──────────────────────────────────────

    def test_s01_outcome_unknown_preserves_intent_and_blocks_cold_restart(self) -> None:
        intents = []
        confirmed = [False]

        def submit(t, p):
            intents.append(t.pending_action["id"])
            t.facts["partial"] = True
            return TransitionResult(
                "done",
                effect_delivered=True,
                goal_verified=False,
                error_code="ACK_TIMEOUT",
                outcome_unknown=True,
                facts={"from_res": True},
            )

        actions = lambda t: [ActionSpec("submit", "send", submit, side_effect="write")]
        verifier = lambda t: (confirmed[0], "confirmed" if confirmed[0] else "pending", {})

        e = TaskEngine(self.store, "screen", actions, verifier, auto_advance=True)
        e.create("s01", task_id="s01")
        r = e.act("s01", "submit")

        self.assertTrue(r["ed"])
        self.assertFalse(r["gv"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["acts"], [])
        self.assertEqual(r["err"], "ACK_TIMEOUT")
        self.assertEqual(r["pending"], "submit")
        self.assertEqual(r["st"], "screen")

        saved = self.store.load("s01")
        self.assertIsNotNone(saved.pending_action)
        self.assertEqual(saved.pending_action["id"], intents[0])
        self.assertNotIn("partial", saved.facts)
        self.assertNotIn("from_res", saved.facts)

        # Cold restart blocks replay and preserves original intent ID.
        fresh = TaskEngine(TaskStore(self.store.root), "screen", actions, verifier, auto_advance=True)
        resumed = fresh.resume("s01")
        self.assertEqual(resumed["acts"], [])
        self.assertEqual(resumed["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertFalse(resumed["ed"])
        self.assertFalse(resumed["gv"])
        self.assertEqual(resumed["pending"], "submit")
        blocked = fresh.act("s01", "submit")
        self.assertEqual(blocked["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(len(intents), 1)
        self.assertEqual(self.store.load("s01").pending_action["id"], intents[0])

        # Reconciliation via verify() clears the pending lock.
        confirmed[0] = True
        verified = fresh.verify("s01")
        self.assertTrue(verified["gv"])
        self.assertTrue(verified["ok"])
        self.assertFalse(verified["ed"])
        self.assertIsNone(self.store.load("s01").pending_action)

    def test_s01_default_err_and_ed_false_and_no_error_code_guessing(self) -> None:
        with self.assertRaises(TypeError):
            TransitionResult("x", outcome_unknown="yes")  # type: ignore[arg-type]

        def unknown_no_code(t, p):
            return TransitionResult("next", effect_delivered=False, outcome_unknown=True)

        e = TaskEngine(
            self.store,
            "screen",
            lambda t: [ActionSpec("send", "s", unknown_no_code, side_effect="write")],
            self._no_verify,
            compact_output=False,
        )
        e.create("no-code", task_id="s01-nocode")
        r = e.act("s01-nocode", "send")
        self.assertFalse(r["effect_delivered"])
        self.assertFalse(r["goal_verified"])
        self.assertEqual(r["error_code"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(r["available_actions"], [])

        # Error code alone without outcome_unknown=True must NOT trigger pending lock guessing.
        def known_err_no_flag(t, p):
            return TransitionResult("after", effect_delivered=True, error_code="ACK_TIMEOUT")

        e2 = TaskEngine(
            self.store,
            "screen",
            lambda t: [ActionSpec("send", "s", known_err_no_flag, side_effect="write")],
            self._no_verify,
            auto_advance=False,
        )
        e2.create("no-guess", task_id="s01-noguess")
        r2 = e2.act("s01-noguess", "send")
        self.assertEqual(r2["st"], "after")
        self.assertEqual(r2["err"], "ACK_TIMEOUT")
        self.assertIsNone(self.store.load("s01-noguess").pending_action)

    # ── S06: Resilient trace UTF-8 decoding ────────────────────────────────

    def test_s06_truncated_utf8_trace_line_skipped_preserving_a_and_b(self) -> None:
        self.store.log_trace({"op": "status", "state": "A"})
        with self.store.trace_path.open("ab") as f:
            f.write(b'{"op":"status","state":"' + "测".encode("utf-8")[:1] + b"\n")
            f.write(b'not-json\n')
            f.write(b"[1,2,3]\n")
        self.store.log_trace({"op": "status", "state": "B"})

        rows = self.store.read_trace()
        self.assertEqual([r.get("state") for r in rows], ["A", "B"])
        self.assertEqual(self.store.last_skipped_trace_lines, 3)

        summary = TaskEngine(self.store, "screen", lambda t: [], self._no_verify).learn()
        self.assertEqual(summary["events_analyzed"], 2)

    def test_s06_truncated_utf8_without_trailing_newline_does_not_crash(self) -> None:
        self.store.log_trace({"op": "status", "state": "A"})
        with self.store.trace_path.open("ab") as f:
            f.write(b'{"op":"status","state":"' + "测".encode("utf-8")[:1])
        self.store.log_trace({"op": "status", "state": "B"})

        rows = self.store.read_trace()
        self.assertEqual([r.get("state") for r in rows], ["A"])
        self.assertEqual(self.store.last_skipped_trace_lines, 1)
        summary = TaskEngine(self.store, "screen", lambda t: [], self._no_verify).learn()
        self.assertEqual(summary["events_analyzed"], 1)

    # ── L01: Projected discover() ──────────────────────────────────────────

    def test_l01_discover_projects_response_without_losing_disk_facts(self) -> None:
        e = TaskEngine(
            self.store,
            "screen",
            lambda t: [],
            self._no_verify,
            discoverer=lambda t: {"public": 3, "big": "DEMO_HIDDEN"},
            fact_projector=lambda t: {"public": t.facts.get("public")},
        )
        e.create("l01", task_id="l01")
        r = e.discover("l01")
        self.assertEqual(r["facts"], {"public": 3})
        self.assertEqual(r["discovered"], {"public": 3})
        self.assertNotIn("DEMO_HIDDEN", str(r))

        saved = self.store.load("l01")
        self.assertEqual(saved.facts, {"public": 3, "big": "DEMO_HIDDEN"})

    def test_l01_discover_replace_obs_and_unprojected_mode(self) -> None:
        e_proj = TaskEngine(
            self.store,
            "screen",
            lambda t: [],
            self._no_verify,
            discoverer=lambda t: {"public": "raw", "secret": "TOP_SECRET"},
            fact_projector=lambda t: {"public": "masked"},
        )
        e_proj.create("l01-obs", task_id="l01-obs")
        r = e_proj.discover("l01-obs", replace_obs=True)
        self.assertEqual(r["discovered"], {"public": "masked"})
        self.assertEqual(self.store.load("l01-obs").obs, {"public": "raw", "secret": "TOP_SECRET"})

        e_raw = TaskEngine(
            self.store,
            "screen",
            lambda t: [],
            self._no_verify,
            discoverer=lambda t: {"public": 3, "big": "RAW_OK"},
        )
        e_raw.create("l01-raw", task_id="l01-raw")
        raw_r = e_raw.discover("l01-raw")
        self.assertEqual(raw_r["discovered"], {"public": 3, "big": "RAW_OK"})

    # ── M01 bonus hook: next_action_ids in trace ───────────────────────────

    def test_next_trace_meta_includes_next_action_ids(self) -> None:
        e = TaskEngine(
            self.store,
            "start",
            lambda t: [
                ActionSpec("inspect", "read", lambda s, p: TransitionResult("end"), side_effect="read"),
                ActionSpec("remove", "rm", lambda s, p: TransitionResult("end"), side_effect="destructive"),
            ],
            self._no_verify,
            auto_advance=False,
        )
        e.create("meta", task_id="m01-hook")
        create_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "create"][-1]
        self.assertEqual(create_ev["next_action_ids"], ["inspect", "remove"])


if __name__ == "__main__":
    unittest.main()
