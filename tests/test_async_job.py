"""Offline tests for async job acceptance, callbacks, retries, and waits (W01-W08)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from examples.async_job import (
    CallbackInboxState,
    CancelReconcileState,
    HttpPollResult,
    JobEvent,
    SimulatedJobService,
    VirtualClock,
    apply_callback,
    bind_submit_response,
    build_job_engine,
    check_resume_wakeup,
    poll_paginated_events,
    poll_with_retry_budget,
    reconcile_cancel_race,
    verify_artifact_read_only,
)
from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class AsyncJobTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store_root = Path(tmp.name)
        self.clock = VirtualClock(start=100.0)
        self.service = SimulatedJobService(self.clock)

    # W01: HTTP 202 accepted only; background failure must never mark task done.
    def test_w01_202_is_accepted_only_and_background_failure_stays_not_done(self) -> None:
        engine = build_job_engine(TaskStore(self.store_root), self.service, clock=self.clock)
        scenario = {"operation_id": "op-w01", "resource_name": "export-job", "generation": 1}
        accepted = engine.create("Run async export", scenario, task_id="w01")
        self.assertEqual(accepted["acts"], ["submit"])

        sub = engine.act("w01", "submit")
        self.assertEqual(sub["st"], "accepted")
        self.assertFalse(sub["ok"])
        self.assertFalse(sub["gv"])
        self.assertTrue(sub["ed"])
        self.assertEqual(sub["facts"]["http_status"], 202)
        job_id = sub["facts"]["job_id"]

        # While still queued, verify() must not mark done.
        v_pending = engine.verify("w01")
        self.assertFalse(v_pending["ok"])
        self.assertFalse(v_pending["gv"])
        self.assertEqual(v_pending["err"], "JOB_NOT_TERMINAL")

        # Background job fails -> still not done.
        self.service.set_status(job_id, "failed")
        v_failed = engine.verify("w01")
        self.assertFalse(v_failed["ok"])
        self.assertFalse(v_failed["gv"])
        self.assertEqual(v_failed["err"], "JOB_FAILED")

        # A succeeding job without an artifact still cannot pass verification.
        self.service.set_status(job_id, "succeeded", artifact_id=None)
        v_no_art = engine.verify("w01")
        self.assertFalse(v_no_art["ok"])
        self.assertEqual(v_no_art["err"], "ARTIFACT_MISSING")

        # Only terminal success with readable artifact verifies.
        self.service.set_status(job_id, "succeeded", artifact_id="art-w01", artifact_data=b"ok")
        v_done = engine.verify("w01")
        self.assertTrue(v_done["ok"])
        self.assertTrue(v_done["gv"])

    # W02: Callback arrives before submit response and is redelivered 3x.
    def test_w02_callback_before_response_and_triple_redelivery(self) -> None:
        inbox = CallbackInboxState(
            operation_id="op-w02",
            resource_name="report",
            generation=3,
        )
        applied_events = []
        event = JobEvent(
            event_id="evt-100",
            operation_id="op-w02",
            job_id="job-w02",
            resource_name="report",
            generation=3,
            status="succeeded",
            artifact_id="art-w02",
        )

        # Callback beats the HTTP 202 response.
        self.assertEqual(apply_callback(inbox, event, on_terminal_write=applied_events.append), "APPLIED_TERMINAL")
        self.assertEqual(inbox.status, "succeeded")
        self.assertEqual(inbox.job_id, "job-w02")
        self.assertEqual(inbox.writes, 1)

        # Late HTTP 202 response binds cleanly without regressing terminal state.
        self.assertEqual(
            bind_submit_response(inbox, operation_id="op-w02", job_id="job-w02", generation=3),
            "BOUND",
        )
        self.assertEqual(inbox.status, "succeeded")

        # Three redeliveries (two identical event_ids, one distinct event_id for same terminal op).
        self.assertEqual(apply_callback(inbox, event, on_terminal_write=applied_events.append), "DUPLICATE_IGNORED")
        self.assertEqual(apply_callback(inbox, event, on_terminal_write=applied_events.append), "DUPLICATE_IGNORED")
        dup_new_id = JobEvent(
            event_id="evt-101",
            operation_id="op-w02",
            job_id="job-w02",
            resource_name="report",
            generation=3,
            status="succeeded",
            artifact_id="art-w02",
        )
        self.assertEqual(
            apply_callback(inbox, dup_new_id, on_terminal_write=applied_events.append),
            "DUPLICATE_TERMINAL_IGNORED",
        )
        self.assertEqual(inbox.writes, 1)
        self.assertEqual(len(applied_events), 1)

    # W03: Late success callback from previous run with same resource name is ignored.
    def test_w03_stale_callback_from_previous_run_ignored(self) -> None:
        inbox = CallbackInboxState(
            operation_id="op-run-2",
            resource_name="nightly-sync",
            generation=2,
            job_id="job-2",
            status="accepted",
        )
        writes = []
        stale_event = JobEvent(
            event_id="evt-old",
            operation_id="op-run-1",
            job_id="job-1",
            resource_name="nightly-sync",
            generation=1,
            status="succeeded",
            artifact_id="art-old",
        )
        self.assertEqual(apply_callback(inbox, stale_event, on_terminal_write=writes.append), "STALE_CALLBACK")
        self.assertEqual(inbox.status, "accepted")
        self.assertIsNone(inbox.artifact_id)
        self.assertEqual(writes, [])

        # Current generation callback completes the task.
        fresh_event = JobEvent(
            event_id="evt-new",
            operation_id="op-run-2",
            job_id="job-2",
            resource_name="nightly-sync",
            generation=2,
            status="succeeded",
            artifact_id="art-new",
        )
        self.assertEqual(apply_callback(inbox, fresh_event, on_terminal_write=writes.append), "APPLIED_TERMINAL")
        self.assertEqual(inbox.status, "succeeded")
        self.assertEqual(inbox.artifact_id, "art-new")
        self.assertEqual(len(writes), 1)

    # W04: Cancel races with completion after artifact creation -> distinguish & no double compensation.
    def test_w04_cancel_race_with_completion_preserves_artifact_and_zero_compensation(self) -> None:
        _, body = self.service.submit("op-w04-done", "build", 1)
        job_id = body["job_id"]
        self.service.cancel(job_id, complete_before_cancel=True)

        state = CancelReconcileState(job_id=job_id)
        compensated = []
        reconcile_cancel_race(self.service, state, compensate=compensated.append)
        reconcile_cancel_race(self.service, state, compensate=compensated.append)

        self.assertEqual(state.outcome, "completed_with_artifact")
        self.assertEqual(state.artifact_id, f"art-{job_id}")
        self.assertEqual(state.compensation_count, 0)
        self.assertEqual(compensated, [])

    def test_w04_clean_cancel_compensates_at_most_once(self) -> None:
        _, body = self.service.submit("op-w04-cancel", "build", 1)
        job_id = body["job_id"]
        self.service.cancel(job_id, complete_before_cancel=False)

        state = CancelReconcileState(job_id=job_id)
        compensated = []
        reconcile_cancel_race(self.service, state, compensate=compensated.append)
        reconcile_cancel_race(self.service, state, compensate=compensated.append)

        self.assertEqual(state.outcome, "cancelled_clean")
        self.assertEqual(state.compensation_count, 1)
        self.assertEqual(compensated, [job_id])

    # W05: Repeated 429/503 with Retry-After honors backoff, budget, and deadline via virtual clock.
    def test_w05_retry_after_honors_backoff_budget_and_deadline(self) -> None:
        responses = iter([
            HttpPollResult(status=429, retry_after=5.0),
            HttpPollResult(status=503, retry_after=10.0),
            HttpPollResult(status=200, payload={"state": "done"}),
        ])
        clock = VirtualClock(start=0.0)
        outcome = poll_with_retry_budget(
            lambda: next(responses),
            clock,
            deadline=20.0,
            max_attempts=4,
            base_backoff=1.0,
        )
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.attempts, 3)
        self.assertEqual(outcome.attempt_times, [0.0, 5.0, 15.0])
        self.assertEqual(clock.advances, [5.0, 10.0])

        # Deadline exceeded before next allowed Retry-After window.
        clock_dl = VirtualClock(start=0.0)
        dl_outcome = poll_with_retry_budget(
            lambda: HttpPollResult(status=429, retry_after=30.0),
            clock_dl,
            deadline=20.0,
            max_attempts=5,
        )
        self.assertFalse(dl_outcome.ok)
        self.assertEqual(dl_outcome.error_code, "DEADLINE_EXCEEDED")
        self.assertEqual(dl_outcome.attempts, 1)
        self.assertEqual(dl_outcome.next_wake_at, 30.0)
        self.assertEqual(clock_dl.now, 0.0)

        # Retry budget exhausted before deadline.
        clock_budget = VirtualClock(start=0.0)
        budget_outcome = poll_with_retry_budget(
            lambda: HttpPollResult(status=503, retry_after=2.0),
            clock_budget,
            deadline=100.0,
            max_attempts=3,
        )
        self.assertFalse(budget_outcome.ok)
        self.assertEqual(budget_outcome.error_code, "RETRY_BUDGET_EXHAUSTED")
        self.assertEqual(budget_outcome.attempts, 3)
        self.assertEqual(budget_outcome.attempt_times, [0.0, 2.0, 4.0])

        # Without Retry-After, exponential backoff still prevents busy polling.
        clock_exp = VirtualClock(start=0.0)
        exp_outcome = poll_with_retry_budget(
            lambda: HttpPollResult(status=503, retry_after=None),
            clock_exp,
            deadline=100.0,
            max_attempts=3,
            base_backoff=1.0,
        )
        self.assertFalse(exp_outcome.ok)
        self.assertEqual(exp_outcome.attempt_times, [0.0, 1.0, 3.0])

    # W06: Infinite pagination A -> B -> A with changing timestamps detected by business cursor.
    def test_w06_pagination_cycle_ignores_changing_timestamps(self) -> None:
        tick = {"n": 0}

        def fetch(cursor: str | None):
            tick["n"] += 1
            cur = "A" if cursor is None else cursor
            nxt = "B" if cur == "A" else "A"
            return {
                "cursor": cur,
                "next_cursor": nxt,
                "server_ts": f"2026-01-01T00:00:{tick['n']:02d}Z",
                "request_id": f"req-{tick['n']}",
                "items": [{"id": f"{cur}-{tick['n']}"}],
            }

        summary = poll_paginated_events(fetch, max_pages=20)
        self.assertFalse(summary.ok)
        self.assertEqual(summary.error_code, "CURSOR_CYCLE")
        self.assertEqual(summary.cycle_cursor, "A")
        self.assertEqual(summary.pages_read, 2)
        self.assertEqual(summary.visited_cursors, ["A", "B"])

    def test_w06_task_engine_auto_chain_stops_on_clean_business_progress_key(self) -> None:
        def page_step(task, params):
            cur = task.facts.get("cursor", "A")
            nxt = "B" if cur == "A" else "A"
            return TransitionResult(
                "paging",
                facts={"cursor": nxt},
                progress_key=nxt,
            )

        engine = TaskEngine(
            TaskStore(self.store_root / "engine-cycle"),
            "paging",
            lambda t: [ActionSpec("next_page", "Fetch page", page_step, safe_auto=True, side_effect="read")],
            lambda t: (False, "", {}),
            auto_advance=True,
            max_auto_steps=8,
        )
        engine.create("Follow pages", task_id="w06-engine")
        trace = engine.store.read_trace()
        create_ev = next(ev for ev in trace if ev["op"] == "create")
        self.assertEqual(create_ev["auto_stop_reason"], "no_progress_cycle")
        self.assertLess(create_ev["auto_steps"], 8)

    # W07: Cross-process resume while waiting with no new event -> no model wakeup; preserve deadline & ID.
    def test_w07_cross_process_resume_skips_wakeup_without_progress(self) -> None:
        scenario = {
            "operation_id": "op-w07",
            "resource_name": "long-job",
            "generation": 1,
            "deadline": 150.0,
        }
        engine = build_job_engine(TaskStore(self.store_root), self.service, clock=self.clock)
        engine.create("Wait for event", scenario, task_id="w07")
        sub = engine.act("w07", "submit")
        job_id = sub["facts"]["job_id"]
        self.service.set_status(job_id, "running")

        # Simulated process restart: fresh TaskStore instance, zero in-memory state.
        restarted_store = TaskStore(self.store_root)
        d1 = check_resume_wakeup(restarted_store, self.service, "w07", self.clock, poll_interval=10.0)
        self.assertTrue(d1.wake_model)  # Initial transition to running bumped event_seq 0 -> 1.
        self.assertEqual(d1.reason, "NEW_EVENT")

        # No new event occurs; advancing past next_poll_at still produces no model wakeup.
        self.clock.advance(10.0)
        d2 = check_resume_wakeup(restarted_store, self.service, "w07", self.clock, poll_interval=10.0)
        self.assertFalse(d2.wake_model)
        self.assertEqual(d2.reason, "NO_PROGRESS_WAIT")
        self.assertEqual(d2.task_id, "w07")
        self.assertEqual(d2.deadline, 150.0)
        self.assertEqual(d2.next_poll_at, 120.0)

        # Before next_poll_at, skip polling the backend entirely.
        polls_before = self.service.poll_count
        self.clock.advance(5.0)
        d3 = check_resume_wakeup(restarted_store, self.service, "w07", self.clock, poll_interval=10.0)
        self.assertFalse(d3.wake_model)
        self.assertEqual(self.service.poll_count, polls_before)
        self.assertEqual(d3.deadline, 150.0)

        # Original deadline wakes the model while preserving task ID and deadline.
        self.clock.advance(35.0)
        d4 = check_resume_wakeup(restarted_store, self.service, "w07", self.clock, poll_interval=10.0)
        self.assertTrue(d4.wake_model)
        self.assertEqual(d4.reason, "DEADLINE_EXCEEDED")
        self.assertEqual(d4.task_id, "w07")
        self.assertEqual(d4.deadline, 150.0)

    # W08: Artifact momentarily invisible -> retry read-only verify only, never resubmit.
    def test_w08_eventual_consistency_retries_verify_only_never_resubmits(self) -> None:
        engine = build_job_engine(TaskStore(self.store_root), self.service, clock=self.clock)
        engine.create(
            "Verify delayed artifact",
            {"operation_id": "op-w08", "resource_name": "report", "generation": 1},
            task_id="w08",
        )
        sub = engine.act("w08", "submit")
        job_id = sub["facts"]["job_id"]
        self.assertEqual(self.service.submit_count, 1)

        # Job succeeded, but artifact is invisible for the first 3 read attempts.
        self.service.set_status(
            job_id,
            "succeeded",
            artifact_id="art-w08",
            artifact_data=b"final-report",
            artifact_reads_before_visible=3,
        )

        # First window times out after 2 checks, leaving verifiable state without resubmitting.
        first = verify_artifact_read_only(
            engine,
            "w08",
            self.clock,
            deadline=self.clock.now + 3.0,
            retry_interval=2.0,
            max_checks=5,
        )
        self.assertFalse(first.verified)
        self.assertEqual(first.status, "VERIFY_PENDING")
        self.assertTrue(first.verifiable)
        self.assertEqual(first.checks, 2)
        self.assertEqual(self.service.submit_count, 1)
        self.assertFalse(engine.status("w08")["ok"])

        # Follow-up read-only pass observes the artifact becoming visible and completes.
        second = verify_artifact_read_only(
            engine,
            "w08",
            self.clock,
            deadline=self.clock.now + 20.0,
            retry_interval=2.0,
            max_checks=5,
        )
        self.assertTrue(second.verified)
        self.assertEqual(second.status, "VERIFIED")
        self.assertEqual(second.checks, 2)
        self.assertEqual(self.service.submit_count, 1)
        self.assertTrue(engine.status("w08")["ok"])
        self.assertTrue(engine.status("w08")["gv"])


if __name__ == "__main__":
    unittest.main()
