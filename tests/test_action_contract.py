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
        self.assertEqual([r.get("state") for r in rows], ["A", "B"])
        self.assertEqual(self.store.last_skipped_trace_lines, 1)
        summary = TaskEngine(self.store, "screen", lambda t: [], self._no_verify).learn()
        self.assertEqual(summary["events_analyzed"], 2)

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

    def test_same_key_is_projected_separately_for_facts_and_live_observations(self):
        for compact in (True, False):
            for merge in (True, False):
                def project(t):
                    values = {**t.facts, **t.obs} if merge else t.facts
                    return {"price": values["price"] * 2} if "price" in values else {}

                tid = f"projection-{compact}-{merge}"
                found = {"price": 100, "private": "hidden"}
                e = TaskEngine(self.store, "s", lambda t: [], self._no_verify,
                               discoverer=lambda t: found, fact_projector=project, compact_output=compact)
                e.create("job", task_id=tid)
                e.discover(tid)
                found = {"price": 85, "raw": "hidden"}
                d = e.discover(tid, replace_obs=True)
                self.assertEqual(d["facts"], {"price": 200})
                self.assertEqual(d["discovered"], {"price": 170})
                self.assertEqual(d["obs"], d["discovered"])
                self.assertNotIn("hidden", str(d))
                found = {"price": 101}
                later = e.discover(tid)
                self.assertEqual(later["discovered"], {"price": 202})
                for view in (later, e.status(tid), e.resume(tid), e.verify(tid)):
                    self.assertEqual(view["facts"], {"price": 202})
                    self.assertEqual(view["obs"], {"price": 170})
                    self.assertNotIn("hidden", str(view))
                saved = self.store.load(tid)
                self.assertEqual((saved.facts["price"], saved.obs["price"]), (101, 85))

    def test_observation_projector_can_use_a_separate_allowlist(self):
        e = TaskEngine(self.store, "s", lambda t: [], self._no_verify,
                       discoverer=lambda t: {"frame": "raw", "private": "hidden"},
                       fact_projector=lambda t: {}, obs_projector=lambda t: {"frame": len(t.obs["frame"])})
        e.create("job", task_id="screen")
        view = e.discover("screen", replace_obs=True)
        self.assertEqual(view["obs"], {"frame": 3})
        self.assertEqual(view["discovered"], view["obs"])
        self.assertNotIn("hidden", str(view))
        self.assertEqual(self.store.read_trace()[-1]["discovered_keys"], ["frame"])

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

    # ── C03: Risk drift across resume ──────────────────────────────────────

    def test_c03_action_risk_drift_from_read_to_destructive_rechecked(self) -> None:
        phase = ["read"]
        calls = []

        def op(t, p):
            calls.append((phase[0], t.pending_action["side_effect"] if t.pending_action else None))
            return TransitionResult("after", effect_delivered=True)

        def actions(t):
            if phase[0] == "read":
                return [ActionSpec("check", "read check", op, side_effect="read", safe_auto=True)]
            return [ActionSpec("check", "now destructive", op, side_effect="destructive", safe_auto=True)]

        e = TaskEngine(self.store, "screen", actions, self._no_verify, auto_advance=False)
        e.create("drift", task_id="c03")
        before = e.actions("c03", describe=True)["acts"][0]
        self.assertEqual(before["side_effect"], "read")
        self.assertTrue(before["auto_eligible"])
        self.assertTrue(before["can_preview"])

        # Same action ID becomes destructive before cold resume.
        phase[0] = "destructive"
        fresh = TaskEngine(TaskStore(self.store.root), "screen", actions, self._no_verify, auto_advance=True)
        resumed = fresh.resume("c03")
        self.assertEqual(resumed["acts"], ["check"])
        after = fresh.actions("c03", describe=True)["acts"][0]
        self.assertEqual(after["side_effect"], "destructive")
        self.assertFalse(after["auto_eligible"])
        self.assertFalse(after["can_preview"])

        # Dry run must refuse to invoke the now-destructive handler.
        preview = fresh.act("c03", "check", {"dry_run": True})
        self.assertTrue(preview["dry"])
        self.assertEqual(preview["err"], "DRY_RUN_UNSUPPORTED")
        self.assertEqual(calls, [])

        # Auto chain on create/next must also refuse auto-execution of destructive action.
        auto_e = TaskEngine(TaskStore(self.store.root), "screen", actions, self._no_verify, auto_advance=True)
        v = auto_e.create("drift-auto", task_id="c03-auto")
        self.assertEqual(v["acts"], ["check"])
        self.assertEqual(calls, [])

        # Explicit execution persists write-ahead intent with the updated destructive side effect.
        out = fresh.act("c03", "check")
        self.assertTrue(out["ed"])
        self.assertEqual(calls, [("destructive", "destructive")])

    # ── C04: create() auto write A ok, auto read B fails ───────────────────

    def test_c04_create_auto_write_ok_then_auto_read_fail_no_replay(self) -> None:
        writes = []
        reads = []

        def actions(t):
            if t.state == "start":
                def write_a(s, p):
                    writes.append(s.pending_action["id"])
                    return TransitionResult("after_a", effect_delivered=True, summary="A committed")
                return [ActionSpec("write_a", "idempotent write", write_a, side_effect="write", idempotent=True, safe_auto=True)]
            if t.state == "after_a":
                def read_b(s, p):
                    reads.append(1)
                    return TransitionResult(
                        "after_a",
                        effect_delivered=False,
                        error_code="PROBE_FAILED",
                        summary="B probe failed",
                    )
                return [ActionSpec("read_b", "probe", read_b, side_effect="read", safe_auto=True)]
            return []

        e = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=True)
        v = e.create("c04", task_id="c04")
        self.assertEqual(v["auto"], ["write_a", "read_b"])
        self.assertEqual(v["st"], "after_a")
        self.assertEqual(v["err"], "PROBE_FAILED")
        self.assertEqual(len(writes), 1)
        self.assertEqual(len(reads), 1)

        # Cold restart must not replay write_a; failure stays visible.
        fresh = TaskEngine(TaskStore(self.store.root), "start", actions, self._no_verify, auto_advance=True)
        rs = fresh.resume("c04")
        self.assertEqual(rs["st"], "after_a")
        self.assertEqual(rs["err"], "PROBE_FAILED")
        self.assertEqual(rs["acts"], ["read_b"])
        self.assertEqual(len(writes), 1)

        create_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "create"][-1]
        self.assertEqual(create_ev["auto_stop_reason"], "error")

    def test_c04_create_auto_write_ok_then_read_raises_does_not_replay_write(self) -> None:
        writes = []

        def actions(t):
            if t.state == "start":
                return [ActionSpec(
                    "write_a", "write",
                    lambda s, p: (writes.append(1), TransitionResult("after_a", effect_delivered=True))[1],
                    side_effect="write", idempotent=True, safe_auto=True,
                )]
            if t.state == "after_a":
                def boom(s, p):
                    raise RuntimeError("probe exploded")
                return [ActionSpec("read_b", "probe", boom, side_effect="read", safe_auto=True)]
            return []

        e = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=True)
        with self.assertRaises(RuntimeError):
            e.create("c04-exc", task_id="c04-exc")
        self.assertEqual(len(writes), 1)

        fresh = TaskEngine(TaskStore(self.store.root), "start", actions, self._no_verify, auto_advance=False)
        rs = fresh.resume("c04-exc")
        self.assertEqual(rs["st"], "after_a")
        self.assertTrue(rs["ed"])
        self.assertEqual(len(writes), 1)

    # ── C05: Explicit request + auto dry_run stop + resume ─────────────────

    def test_c05_explicit_act_then_auto_dry_run_preserves_both_and_resume(self) -> None:
        def actions(t):
            if t.state == "start":
                return [ActionSpec(
                    "submit", "write",
                    lambda s, p: TransitionResult("probe", effect_delivered=True, summary="submitted"),
                    side_effect="write",
                )]
            if t.state == "probe":
                return [ActionSpec(
                    "check", "auto probe",
                    lambda s, p: (
                        s.facts.__setitem__("leaked", True),
                        TransitionResult("advanced", dry_run=True, summary="preview only", error_code="DRY_STOP"),
                    )[1],
                    side_effect="read", safe_auto=True,
                )]
            return []

        e = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=True)
        e.create("c05", task_id="c05")
        out = e.act("c05", "submit")

        # Explicit result and auto stop reason are both preserved.
        self.assertTrue(out["ed"])
        self.assertFalse(out["gv"])
        self.assertNotIn("err", out)
        self.assertEqual(out["auto_stop"], "dry_run")
        self.assertEqual(out["st"], "probe")
        self.assertNotIn("leaked", self.store.load("c05").facts)

        rs = e.resume("c05")
        self.assertEqual(rs["st"], "probe")
        self.assertTrue(rs["ed"])
        self.assertEqual(rs["acts"], ["check"])
        self.assertNotIn("leaked", rs.get("facts", {}))

        resp_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "resp"][-1]
        self.assertEqual(resp_ev["auto_stop_reason"], "dry_run")

        # Verbose mode preserves the same semantics.
        ve = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=True, compact_output=False)
        ve.create("c05-v", task_id="c05-v")
        vout = ve.act("c05-v", "submit")
        self.assertTrue(vout["effect_delivered"])
        self.assertNotIn("error_code", vout)
        self.assertEqual(vout["auto_stop_reason"], "dry_run")
        self.assertEqual(vout["state"], "probe")

    def test_c05_create_auto_write_then_dry_run_keeps_committed_ed(self) -> None:
        def actions(t):
            if t.state == "start":
                return [ActionSpec(
                    "write_a", "write",
                    lambda s, p: TransitionResult("probe", effect_delivered=True),
                    side_effect="write", idempotent=True, safe_auto=True,
                )]
            return [ActionSpec(
                "check", "preview",
                lambda s, p: TransitionResult("advanced", dry_run=True),
                side_effect="read", safe_auto=True,
            )]

        e = TaskEngine(self.store, "start", actions, self._no_verify, auto_advance=True)
        v = e.create("c05-create", task_id="c05-create")
        self.assertEqual(v["auto"], ["write_a"])
        self.assertTrue(v["ed"])
        self.assertEqual(v["auto_stop"], "dry_run")
        self.assertEqual(v["st"], "probe")

    # ── C06: Empty state name & invalid action declarations ────────────────

    def test_c06_empty_state_and_invalid_action_declarations_rejected_before_calls(self) -> None:
        calls = []

        for bad_state in ("", "   ", "\n"):
            with self.assertRaises(ValueError):
                TaskEngine(self.store, bad_state, lambda t: [], self._no_verify)

        for idx, bad_id in enumerate((" go", "go ", "go\n", "a\x00b", "   ")):
            with self.subTest(bad_id=bad_id):
                tid = f"c06-id-{idx}"
                e = TaskEngine(
                    self.store,
                    "screen",
                    lambda t, aid=bad_id: [ActionSpec(aid, "bad", lambda s, p: (calls.append(1), TransitionResult("end"))[1], safe_auto=True)],
                    self._no_verify,
                    auto_advance=True,
                )
                v = e.create("bad", task_id=tid)
                self.assertEqual(v["acts"], [])
                self.assertEqual(v["err"], "INVALID_ACTION_SPEC")
                a = e.act(tid, bad_id)
                self.assertEqual(a["err"], "INVALID_ACTION_SPEC")

        # Non-ActionSpec entry in list rejected cleanly.
        e_ns = TaskEngine(self.store, "screen", lambda t: ["not-a-spec"], self._no_verify, auto_advance=True)  # type: ignore[list-item]
        v_ns = e_ns.create("bad-spec", task_id="c06-nonspec")
        self.assertEqual(v_ns["err"], "INVALID_ACTION_SPEC")
        self.assertEqual(v_ns["acts"], [])

        # Blank target state from a handler never corrupts task.state and locks writes.
        e_st = TaskEngine(
            self.store,
            "screen",
            lambda t: [ActionSpec("go", "write", lambda s, p: (calls.append("w"), TransitionResult("   ", effect_delivered=True, goal_verified=True))[1], side_effect="write")],
            self._no_verify,
            auto_advance=False,
        )
        e_st.create("bad-target", task_id="c06-target")
        out = e_st.act("c06-target", "go")
        self.assertEqual(out["err"], "INVALID_STATE")
        self.assertEqual(out["st"], "screen")
        self.assertFalse(out["ok"])
        self.assertFalse(out["gv"])
        self.assertFalse(out["ed"])
        self.assertIsNotNone(self.store.load("c06-target").pending_action)
        self.assertEqual(calls, ["w"])

    def test_state_names_follow_one_rule_for_creation_guards_transitions_and_settlement(self):
        for bad in (" padded", "padded ", "a\tb", "a\x00b"):
            with self.subTest(state=bad):
                def actions(t):
                    return [ActionSpec("send", "", lambda s, p: TransitionResult(bad)),
                            ActionSpec("check", "", self.fail, side_effect="read")]

                with self.assertRaises(ValueError):
                    TaskEngine(self.store, bad, actions, self._no_verify)
                e = TaskEngine(self.store, "stage one", actions, self._no_verify)
                tid = e.create("job")["id"]
                self.assertEqual(e.act(tid, "send", expected_state=bad)["err"], "INVALID_GUARD")
                rejected = e.act(tid, "send", expected_state="stage one")
                self.assertEqual(rejected["err"], "INVALID_STATE")
                view = e.resolve_pending(tid, rejected["pin"], delivered=True, evidence="receipt", next_state=bad)
                self.assertEqual(view["err"], "INVALID_NEXT_STATE")
                self.assertEqual(e.resume(tid)["pin"], rejected["pin"])

    # ── C07: Volatile actions_for_state consistency ────────────────────────

    def test_c07_volatile_actions_view_matches_trace_and_revalidates_on_act(self) -> None:
        seq = [["first"], ["second"], ["third"]]
        idx = [0]

        def actions(t):
            cur = seq[min(idx[0], len(seq) - 1)]
            idx[0] += 1
            return [ActionSpec(a, a, lambda s, p, aid=a: TransitionResult("done", goal_verified=True), side_effect="read") for a in cur]

        e = TaskEngine(self.store, "screen", actions, self._no_verify, auto_advance=False)
        created = e.create("c07", task_id="c07")
        create_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "create"][-1]
        self.assertEqual(created["acts"], ["first"])
        self.assertEqual(create_ev["next_action_ids"], ["first"])
        self.assertEqual(create_ev["branch_count"], 1)

        # On act(), engine re-evaluates actions_for_state and rejects stale "first".
        rej = e.act("c07", "first")
        self.assertEqual(rej["err"], "INVALID_ACTION_FOR_STATE")
        self.assertEqual(rej["acts"], ["second"])

        # Succeeds when using the current candidate; trace matches the response view.
        ok = e.act("c07", "third")
        self.assertTrue(ok["ok"])
        resp_ev = [ev for ev in self.store.read_trace() if ev.get("op") == "resp"][-1]
        self.assertEqual(resp_ev["next_action_ids"], ok["acts"])

    # ── C08: Compact vs verbose semantic parity ────────────────────────────

    def test_c08_compact_and_verbose_semantic_parity(self) -> None:
        def run_flow(compact: bool):
            with tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(tmp)
                verified = [False]
                mode = ["normal"]

                def actions(t):
                    if mode[0] == "dup":
                        return [
                            ActionSpec("go", "a", lambda s, p: TransitionResult("end"), side_effect="read"),
                            ActionSpec("go", "b", lambda s, p: TransitionResult("end"), side_effect="write"),
                        ]
                    if t.state == "start":
                        def submit(s, p):
                            if mode[0] == "unknown":
                                return TransitionResult("end", effect_delivered=True, outcome_unknown=True, error_code="ACK_TIMEOUT")
                            if mode[0] == "contra":
                                return TransitionResult("end", goal_verified=True, failed=True)
                            return TransitionResult("mid", effect_delivered=True)
                        return [ActionSpec("submit", "send", submit, side_effect="write")]
                    return []

                e = TaskEngine(
                    store,
                    "start",
                    actions,
                    lambda t: (verified[0], "ok" if verified[0] else "wait", {}),
                    auto_advance=False,
                    compact_output=compact,
                )

                def norm(v):
                    if compact:
                        return {
                            "st": v.get("st"),
                            "ok": v.get("ok"),
                            "ed": v.get("ed"),
                            "gv": v.get("gv"),
                            "err": v.get("err"),
                            "acts": v.get("acts", v.get("acts")),
                            "pending": bool(v.get("pending")),
                            "dry": bool(v.get("dry")),
                        }
                    return {
                        "st": v.get("state"),
                        "ok": v.get("done"),
                        "ed": v.get("effect_delivered"),
                        "gv": v.get("goal_verified"),
                        "err": v.get("error_code"),
                        "acts": v.get("available_actions", v.get("actions")),
                        "pending": bool(v.get("pending_action")),
                        "dry": bool(v.get("dry_run")),
                    }

                snaps = {}
                snaps["create"] = norm(e.create("p", task_id="T"))
                snaps["replay"] = norm(e.create("p", task_id="T"))
                snaps["conflict"] = norm(e.create("other", task_id="T"))
                snaps["status"] = norm(e.status("T"))
                snaps["actions"] = norm(e.actions("T"))
                snaps["invalid"] = norm(e.act("T", "nope"))
                snaps["dry_unsupported"] = norm(e.act("T", "submit", {"dry_run": True}))

                mode[0] = "dup"
                snaps["dup_actions"] = norm(e.actions("T"))
                snaps["dup_act"] = norm(e.act("T", "go"))

                mode[0] = "unknown"
                snaps["unknown_act"] = norm(e.act("T", "submit"))
                snaps["pending_resume"] = norm(e.resume("T"))
                snaps["pending_reject"] = norm(e.act("T", "submit"))

                verified[0] = True
                snaps["verify_ok"] = norm(e.verify("T"))
                snaps["terminal"] = norm(e.act("T", "submit"))
                return snaps

        compact_snaps = run_flow(True)
        verbose_snaps = run_flow(False)
        for step in compact_snaps:
            with self.subTest(step=step):
                self.assertEqual(compact_snaps[step], verbose_snaps[step])

    def test_verify_cannot_resurrect_terminal_failed_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(tmp)
            engine = TaskEngine(
                store=store,
                initial_state="start",
                actions_for_state=lambda _t: [
                    ActionSpec(
                        id="abort",
                        desc="abort task",
                        side_effect="read",
                        handler=lambda _t, _p: TransitionResult(
                            "cancelled", goal_verified=False, failed=True, error_code="CANCELLED"
                        ),
                    )
                ],
                verifier=lambda _t: (True, "late external signal", {}),
            )
            engine.create("job", task_id="F1")
            aborted = engine.act("F1", "abort")
            self.assertTrue(aborted["fail"])
            verified = engine.verify("F1")
            self.assertFalse(verified["ok"])
            self.assertFalse(verified["gv"])
            self.assertEqual(verified["err"], "TASK_ALREADY_TERMINAL")
            loaded = store.load("F1")
            self.assertTrue(loaded.failed)
            self.assertFalse(loaded.done)
            self.assertFalse(loaded.goal_verified)


if __name__ == "__main__":
    unittest.main()
