"""Storage fault injection and write-recovery tests: S02-S05, S07-S08."""

from __future__ import annotations

import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class StoreFaultTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TaskStore(self.root)

    def test_busy_result_swap_retries_only_same_snapshot(self):
        for code in (errno.EACCES, errno.EPERM, errno.EBUSY, errno.EIO):
            for transient in (False, True):
                with self.subTest(code=code, transient=transient):
                    attempts, writes = [], []
                    original = os.replace

                    def swap(src, dst):
                        if writes:
                            attempts.append((src, dst))
                            if not transient or len(attempts) == 1:
                                raise OSError(code, "simulated lock")
                        original(src, dst)

                    def send(task, params):
                        writes.append(task.pending_action["id"])
                        return TransitionResult("done", goal_verified=True)

                    engine = TaskEngine(self.store, "start", lambda t: [ActionSpec("send", "", send)],
                                        self._no_verify)
                    tid = engine.create("send")["id"]
                    with patch("task_aware.core.os.replace", swap), patch("task_aware.core.time.sleep") as sleep:
                        if transient and code != errno.EIO:
                            self.assertTrue(engine.act(tid, "send")["gv"])
                            self.assertEqual(len(attempts), 2)
                        else:
                            with self.assertRaises(OSError):
                                engine.act(tid, "send")
                            self.assertEqual(engine.resume(tid)["pending"], "send")
                            self.assertEqual(len(attempts), 1 if code == errno.EIO else 4)
                        self.assertEqual(sleep.call_count, len(attempts) - 1)
                        self.assertEqual(len(set(attempts)), 1)
                        self.assertEqual(len(writes), 1)
                        self.assertFalse(list(self.root.glob(".tmp-*")))

    def _no_verify(self, task):
        return False, "", {}

    def test_contradictory_or_untyped_verdicts_cannot_be_resumed(self):
        engine = TaskEngine(self.store, "ready", lambda t: [ActionSpec("send", "", self.fail)],
                            self._no_verify)
        engine.create("export", task_id="t")
        path = self.store._task_path("t")
        data = json.loads(path.read_bytes())
        success = dict(done=True, goal_verified=True)
        for bad in (dict(done="false"), dict(failed=0), dict(goal_verified="false"),
                    dict(verify_required=0), dict(last_effect_delivered="false"),
                    dict(done=True), dict(done=True, goal_verified=False), dict(goal_verified=True),
                    dict(success, pending_action={"action": "send", "id": "p"}),
                    dict(success, accepted_action={"action": "send", "id": "p"}),
                    dict(success, verify_required=True), dict(success, failed=True),
                    dict(success, last_dry_run=True), dict(success, reverify_failed=True),
                    dict(history=[{"goal_verified": "false"}])):
            with self.subTest(bad=bad):
                original = json.dumps(dict(data, **bad)).encode()
                path.write_bytes(original)
                with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
                    engine.resume("t")
                with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
                    engine.act("t", "send")
                self.assertEqual(path.read_bytes(), original)
        # Older snapshots may only carry the verification flag in the last event.
        path.write_text(json.dumps(dict(data, done=True, history=[{"goal_verified": True}])))
        view = engine.resume("t")
        self.assertTrue(view["ok"] and view["gv"])
        self.assertFalse(view["ed"])

    # ── S02: ENOSPC while persisting pre-write intent ──────────────────────

    def test_s02_enospc_on_pending_intent_zero_handler_calls_old_snapshot_intact(self) -> None:
        calls = []

        def submit(t, p):
            calls.append(1)
            return TransitionResult("done", goal_verified=True)

        actions = lambda t: [ActionSpec("submit", "send", submit, side_effect="write")]
        e = TaskEngine(self.store, "ready", actions, self._no_verify, auto_advance=False)
        e.create("s02", task_id="s02")

        # 1) Disk full during os.fsync
        with patch("task_aware.core.os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError) as ctx:
                e.act("s02", "submit")
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertEqual(calls, [])

        # No leftover temp files, original snapshot intact and readable.
        self.assertEqual(list(self.root.glob(".tmp-*.json")), [])
        loaded = self.store.load("s02")
        self.assertEqual(loaded.state, "ready")
        self.assertIsNone(loaded.pending_action)
        self.assertEqual(loaded.attempts, 0)

        # 2) Disk full during tempfile.mkstemp
        with patch("task_aware.core.tempfile.mkstemp", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError) as ctx2:
                e.act("s02", "submit")
        self.assertEqual(ctx2.exception.errno, errno.ENOSPC)
        self.assertEqual(calls, [])
        self.assertEqual(self.store.load("s02").state, "ready")

    # ── S03: Downstream succeeds, os.replace fails committing result ───────

    def test_s03_replace_failure_after_write_keeps_pending_and_writes_once(self) -> None:
        effects = []
        fail_replace = [False]
        real_replace = os.replace

        def flaky_replace(src, dst):
            if fail_replace[0]:
                raise OSError(errno.EIO, "replace failed")
            return real_replace(src, dst)

        def submit(t, p):
            effects.append(t.pending_action["id"])
            fail_replace[0] = True
            return TransitionResult("done", effect_delivered=True, goal_verified=True)

        actions = lambda t: [ActionSpec("submit", "send", submit, side_effect="write")]
        verifier = lambda t: (bool(effects), "confirmed" if effects else "missing", {})
        e = TaskEngine(self.store, "ready", actions, verifier, auto_advance=False)
        e.create("s03", task_id="s03")

        with patch("task_aware.core.os.replace", side_effect=flaky_replace):
            with self.assertRaises(OSError):
                e.act("s03", "submit")

        self.assertEqual(len(effects), 1)
        self.assertEqual(list(self.root.glob(".tmp-*.json")), [])
        # No phantom committed act trace when snapshot replace failed.
        self.assertEqual([ev for ev in self.store.read_trace() if ev.get("op") == "act"], [])

        # Cold restart still sees original pending intent and blocks replay.
        fresh = TaskEngine(TaskStore(self.root), "ready", actions, verifier, auto_advance=False)
        rs = fresh.resume("s03")
        self.assertEqual(rs["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(rs["pending"], "submit")
        self.assertEqual(rs["acts"], [])
        self.assertEqual(self.store.load("s03").pending_action["id"], effects[0])

        blocked = fresh.act("s03", "submit")
        self.assertEqual(blocked["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(len(effects), 1)

        # Reconcile via verify clears lock without rewriting.
        v = fresh.verify("s03")
        self.assertTrue(v["gv"])
        self.assertTrue(v["ok"])
        self.assertEqual(len(effects), 1)
        self.assertIsNone(self.store.load("s03").pending_action)

    def test_read_only_storage_blocks_before_handler(self):
        engine = TaskEngine(self.store, "ready", lambda t: [ActionSpec("send", "", self.fail)],
                            self._no_verify)
        engine.create("export", task_id="ro")
        before = self.store._task_path("ro").read_bytes()
        with patch("task_aware.core.tempfile.mkstemp", side_effect=OSError(errno.EROFS, "read-only")):
            with self.assertRaises(OSError) as error:
                engine.act("ro", "send")
        self.assertEqual(error.exception.errno, errno.EROFS)
        self.assertEqual(before, self.store._task_path("ro").read_bytes())
        self.assertEqual(engine.resume("ro")["acts"], ["send"])

    # ── S04: Delayed redelivery of stale queued submit command ─────────────

    def test_s04_stale_queued_command_rejected_by_state_and_attempt_guard(self) -> None:
        processed = []

        def actions(t):
            def submit(s, p):
                processed.append(s.facts.get("item", "item-1"))
                s.facts["item"] = "item-2"
                return TransitionResult("queue", effect_delivered=True)
            return [ActionSpec("submit", "send current item", submit, side_effect="write")]

        e = TaskEngine(self.store, "queue", actions, self._no_verify, auto_advance=False)
        e.create("s04", task_id="s04")

        # Item 1 executes at (state='queue', attempts=0).
        r1 = e.act("s04", "submit", expected_state="queue", expected_attempts=0)
        self.assertTrue(r1["ed"])
        self.assertEqual(processed, ["item-1"])

        # Delayed redelivery of item 1's command arrives after item 2 is queued.
        stale = e.act("s04", "submit", expected_state="queue", expected_attempts=0)
        self.assertEqual(stale["err"], "STALE_COMMAND")
        self.assertFalse(stale["ed"])
        self.assertEqual(processed, ["item-1"])

        # Wrong expected_state also rejected with zero execution.
        wrong_st = e.act("s04", "submit", expected_state="other", expected_attempts=1)
        self.assertEqual(wrong_st["err"], "STALE_COMMAND")
        self.assertEqual(processed, ["item-1"])

        # Invalid guard values rejected cleanly.
        for bad_attempts in (-1, True, "1"):
            bad = e.act("s04", "submit", expected_attempts=bad_attempts)  # type: ignore[arg-type]
            self.assertEqual(bad["err"], "INVALID_GUARD")
        self.assertEqual(e.act("s04", "submit", expected_state="")["err"], "INVALID_GUARD")
        self.assertEqual(processed, ["item-1"])

        # Current item 2 command succeeds cleanly.
        r2 = e.act("s04", "submit", expected_state="queue", expected_attempts=1)
        self.assertTrue(r2["ed"])
        self.assertEqual(processed, ["item-1", "item-2"])

    # ── S05: Corrupt primary snapshot with legacy snapshot present ─────────

    def test_s05_corrupt_primary_snapshot_does_not_fall_back_to_legacy(self) -> None:
        calls = []
        tid = "S05"
        # Legacy snapshot still has an executable submit action.
        legacy = self.root / f"{tid}.json"
        legacy.write_text(json.dumps({
            "task_id": tid,
            "goal": "legacy",
            "state": "ready",
            "done": False,
            "failed": False,
            "attempts": 0,
        }), encoding="utf-8")

        primary = self.store._task_path(tid)
        for idx, payload in enumerate((b"{corrupt", b"\xff\xfe", b"[]", b'{"task_id":"S05","goal":"g","state":""}')):
            with self.subTest(case=idx):
                primary.write_bytes(payload)
                e = TaskEngine(
                    TaskStore(self.root),
                    "ready",
                    lambda t: [ActionSpec("submit", "", lambda s, p: (calls.append(1), TransitionResult("done"))[1])],
                    self._no_verify,
                    auto_advance=True,
                )
                with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
                    e.resume(tid)
                with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
                    e.create("new", task_id=tid)
                with self.assertRaisesRegex(ValueError, "corrupt snapshot"):
                    e.act(tid, "submit")
                # Primary corrupt file remains isolated in place so retries still refuse fallback.
                self.assertTrue(primary.exists())
                self.assertTrue(legacy.exists())
                self.assertEqual(calls, [])

    # ── S07: Snapshot committed, log_trace fails before response ───────────

    def test_s07_trace_failure_after_snapshot_commit_persisted_result_wins(self) -> None:
        for fail_op in ("act", "resp"):
            with self.subTest(fail_op=fail_op):
                calls = []
                tid = f"s07-{fail_op}"
                store = TaskStore(self.root)
                real_log = store.log_trace

                def flaky_log(ev, target_op=fail_op, orig=real_log):
                    if ev.get("op") == target_op:
                        raise OSError(errno.ENOSPC, "trace append failed")
                    return orig(ev)

                def submit(t, p):
                    calls.append(1)
                    return TransitionResult("done", effect_delivered=True, goal_verified=True)

                actions = lambda t: [ActionSpec("submit", "send", submit, side_effect="write")]
                e = TaskEngine(store, "ready", actions, self._no_verify, auto_advance=False)
                e.create("s07", task_id=tid)

                store.log_trace = flaky_log  # type: ignore[method-assign]
                with self.assertRaises(OSError):
                    e.act(tid, "submit")
                self.assertEqual(len(calls), 1)

                # Retry with healthy store sees committed terminal result and performs zero duplicate writes.
                fresh = TaskEngine(TaskStore(self.root), "ready", actions, self._no_verify, auto_advance=False)
                rs = fresh.resume(tid)
                self.assertTrue(rs["ok"])
                self.assertTrue(rs["gv"])
                self.assertTrue(rs["ed"])
                self.assertEqual(rs["acts"], [])

                retry = fresh.act(tid, "submit")
                self.assertEqual(retry["err"], "TASK_ALREADY_TERMINAL")
                self.assertEqual(len(calls), 1)

    # ── S08: Controlled pending unlock with explicit not-accepted evidence ─

    def test_s08_reconcile_pending_requires_matching_intent_and_evidence(self) -> None:
        calls = []

        def submit(t, p):
            calls.append(t.pending_action["id"])
            if len(calls) == 1:
                raise TimeoutError("crashed before downstream accept")
            return TransitionResult("done", effect_delivered=True, goal_verified=True)

        actions = lambda t: [ActionSpec("submit", "send", submit, side_effect="write")]
        e = TaskEngine(self.store, "ready", actions, self._no_verify, auto_advance=False)
        e.create("s08", task_id="s08")

        with self.assertRaises(TimeoutError):
            e.act("s08", "submit")
        intent_id = self.store.load("s08").pending_action["id"]

        # Insufficient or mismatched evidence keeps task locked.
        with self.assertRaises(TypeError):
            e.reconcile_pending("s08", intent_id, not_accepted="yes", evidence="checked")  # type: ignore[arg-type]

        for kwargs in (
            dict(intent_id="wrong-id", not_accepted=True, evidence="query returned 404"),
            dict(intent_id=intent_id, not_accepted=False, evidence="uncertain"),
            dict(intent_id=intent_id, not_accepted=True, evidence="   "),
        ):
            r = e.reconcile_pending("s08", **kwargs)
            self.assertEqual(r["acts"], [])
            self.assertEqual(r["pending"], "submit")
            self.assertIn(r["err"], ("PENDING_INTENT_MISMATCH", "INSUFFICIENT_EVIDENCE"))
            self.assertIsNotNone(self.store.load("s08").pending_action)

        # Authoritative not-accepted evidence clears lock and allows clean retry.
        unlocked = e.reconcile_pending(
            "s08",
            intent_id,
            not_accepted=True,
            evidence="gateway ledger confirmed intent absent",
        )
        self.assertEqual(unlocked["acts"], ["submit"])
        self.assertNotIn("pending", unlocked)
        self.assertFalse(unlocked["ed"])
        self.assertFalse(unlocked["gv"])
        self.assertIsNone(self.store.load("s08").pending_action)

        # Reconciling again when no pending exists rejects cleanly.
        self.assertEqual(
            e.reconcile_pending("s08", intent_id, not_accepted=True, evidence="repeat")["err"],
            "NO_PENDING_ACTION",
        )

        # Retry now runs once and completes cleanly.
        done = e.act("s08", "submit")
        self.assertTrue(done["ok"])
        self.assertTrue(done["gv"])
        self.assertEqual(len(calls), 2)

    def test_rejects_non_finite_json_floats(self):
        from task_aware.core import TaskState

        # Also ensure a torn trace file without a trailing newline is not modified on rejection.
        self.store.trace_path.write_bytes(b'{"ok":true}')
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.store.save(TaskState("nan-task", "g", "init", facts={"score": bad}))
                self.assertFalse(self.store.exists("nan-task"))
                self.assertEqual(list(self.store.root.glob(".tmp-*")), [])

                with self.assertRaises(ValueError):
                    self.store.log_trace({"op": "probe", "score": bad})
                self.assertEqual(self.store.trace_path.read_bytes(), b'{"ok":true}')

        e = TaskEngine(self.store, "init", lambda t: [], self._no_verify)
        with self.assertRaises(ValueError):
            e.create("g", task_id="nan-create", scenario={"x": float("nan")})
        self.assertFalse(self.store.exists("nan-create"))


if __name__ == "__main__":
    unittest.main()
