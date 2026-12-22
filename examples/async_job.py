"""Reference adapter for asynchronous jobs, callbacks, retries, and long waits.

Uses an in-memory simulated job service and virtual clock (no network, no
time.sleep). Reuses TaskEngine/TaskStore for durable acceptance, pending-write
locking, cross-process resume, and verified completion.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


class VirtualClock:
    """Deterministic monotonic clock for backoff, retry, and deadline checks."""

    def __init__(self, start: float = 0.0):
        self.now: float = float(start)
        self.advances: List[float] = []

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("virtual clock cannot move backwards")
        self.advances.append(float(seconds))
        self.now += float(seconds)
        return self.now


@dataclass
class JobEvent:
    event_id: str
    operation_id: str
    job_id: Optional[str]
    resource_name: str
    generation: int
    status: str  # "running" | "succeeded" | "failed" | "cancelled"
    artifact_id: Optional[str] = None
    event_seq: int = 0


@dataclass
class SimulatedJob:
    job_id: str
    operation_id: str
    resource_name: str
    generation: int
    status: str = "queued"
    artifact_id: Optional[str] = None
    artifact_data: Optional[bytes] = None
    artifact_reads_before_visible: int = 0
    artifact_reads: int = 0
    cancel_requested: bool = False
    event_seq: int = 0


class SimulatedJobService:
    """In-memory async job backend supporting delayed artifacts and cancel races."""

    def __init__(self, clock: VirtualClock):
        self.clock = clock
        self.jobs: Dict[str, SimulatedJob] = {}
        self.op_to_job: Dict[str, str] = {}
        self.submit_count: int = 0
        self.poll_count: int = 0
        self.artifact_read_count: int = 0
        self.cancel_count: int = 0
        self._next_id: int = 1

    def submit(self, operation_id: str, resource_name: str, generation: int) -> Tuple[int, Dict[str, Any]]:
        """Return HTTP 202 (accepted only), idempotent on operation_id."""
        if operation_id in self.op_to_job:
            job = self.jobs[self.op_to_job[operation_id]]
            return 202, {
                "job_id": job.job_id,
                "status": "accepted",
                "operation_id": operation_id,
                "generation": job.generation,
            }
        self.submit_count += 1
        job_id = f"job-{self._next_id}"
        self._next_id += 1
        job = SimulatedJob(
            job_id=job_id,
            operation_id=operation_id,
            resource_name=resource_name,
            generation=generation,
            status="queued",
        )
        self.jobs[job_id] = job
        self.op_to_job[operation_id] = job_id
        return 202, {
            "job_id": job_id,
            "status": "accepted",
            "operation_id": operation_id,
            "generation": generation,
        }

    def set_status(
        self,
        job_id: str,
        status: str,
        *,
        artifact_id: Optional[str] = None,
        artifact_data: Optional[bytes] = None,
        artifact_reads_before_visible: int = 0,
    ) -> None:
        job = self.jobs[job_id]
        job.status = status
        job.event_seq += 1
        if artifact_id is not None:
            job.artifact_id = artifact_id
            job.artifact_data = artifact_data if artifact_data is not None else b"artifact-ok"
            job.artifact_reads_before_visible = artifact_reads_before_visible
            job.artifact_reads = 0

    def get_status(self, job_id: str) -> Dict[str, Any]:
        self.poll_count += 1
        job = self.jobs[job_id]
        return {
            "job_id": job.job_id,
            "operation_id": job.operation_id,
            "resource_name": job.resource_name,
            "generation": job.generation,
            "status": job.status,
            "artifact_id": job.artifact_id,
            "cancel_requested": job.cancel_requested,
            "event_seq": job.event_seq,
        }

    def get_artifact(self, artifact_id: str) -> Optional[bytes]:
        self.artifact_read_count += 1
        for job in self.jobs.values():
            if job.artifact_id == artifact_id:
                job.artifact_reads += 1
                if job.artifact_reads <= job.artifact_reads_before_visible:
                    return None
                return job.artifact_data
        return None

    def cancel(self, job_id: str, *, complete_before_cancel: bool = False) -> Dict[str, Any]:
        """Simulate cancel request; optionally race with completion that creates artifact."""
        self.cancel_count += 1
        job = self.jobs[job_id]
        job.cancel_requested = True
        if complete_before_cancel and job.status != "succeeded":
            self.set_status(
                job_id,
                "succeeded",
                artifact_id=f"art-{job_id}",
                artifact_data=b"completed-during-cancel",
            )
            return {"job_id": job_id, "cancel_accepted": True, "status": "cancelling"}
        if job.status in ("queued", "running"):
            self.set_status(job_id, "cancelled")
        return {"job_id": job_id, "cancel_accepted": True, "status": job.status}


def build_job_engine(
    store: TaskStore,
    service: SimulatedJobService,
    *,
    clock: VirtualClock,
) -> TaskEngine:
    """TaskEngine adapter where HTTP 202 means accepted only, never terminal success."""

    def submit_job(task: Any, params: Dict[str, Any]) -> TransitionResult:
        op_id = task.scenario["operation_id"]
        name = task.scenario["resource_name"]
        gen = task.scenario["generation"]
        deadline = task.scenario.get("deadline", clock.now + 60.0)
        http_status, body = service.submit(op_id, name, gen)
        if http_status != 202:
            return TransitionResult(
                "init",
                effect_delivered=False,
                error_code=f"HTTP_{http_status}",
            )
        return TransitionResult(
            "accepted",
            effect_delivered=True,
            goal_verified=False,
            summary="job accepted (202); awaiting terminal state and artifact",
            facts={
                "http_status": 202,
                "accepted": True,
                "job_id": body["job_id"],
                "operation_id": op_id,
                "resource_name": name,
                "generation": gen,
                "deadline": deadline,
                "next_poll_at": clock.now,
                "last_event_seq": 0,
            },
        )

    def actions(task: Any) -> List[ActionSpec]:
        if task.state == "init":
            return [ActionSpec("submit", "Submit async job", submit_job, side_effect="write", idempotent=True)]
        return []

    def verify(task: Any) -> Tuple[bool, str, Dict[str, Any], Optional[str]]:
        job_id = task.facts.get("job_id")
        if not job_id:
            return False, "NO_JOB_ID: job not submitted", {}, "NO_JOB_ID"
        info = service.get_status(job_id)
        status = info["status"]
        if status == "failed":
            return False, f"JOB_FAILED: job {job_id} failed", {"job_status": status}, "JOB_FAILED"
        if status == "cancelled":
            return False, f"JOB_CANCELLED: job {job_id} cancelled", {"job_status": status}, "JOB_CANCELLED"
        if status != "succeeded":
            return (
                False,
                f"JOB_NOT_TERMINAL: job {job_id} is {status}",
                {"job_status": status, "last_event_seq": info["event_seq"]},
                "JOB_NOT_TERMINAL",
            )
        artifact_id = info.get("artifact_id")
        if not artifact_id:
            return (
                False,
                "ARTIFACT_MISSING: terminal job has no artifact",
                {"job_status": status},
                "ARTIFACT_MISSING",
            )
        data = service.get_artifact(artifact_id)
        if data is None:
            return (
                False,
                "ARTIFACT_NOT_VISIBLE: artifact temporarily unavailable",
                {"job_status": status, "artifact_id": artifact_id},
                "ARTIFACT_NOT_VISIBLE",
            )
        return (
            True,
            "job succeeded and artifact verified",
            {
                "job_status": "succeeded",
                "artifact_id": artifact_id,
                "artifact_size": len(data),
            },
            None,
        )

    return TaskEngine(store, "init", actions, verify, auto_advance=False)


# ── Callback binding, out-of-order arrival, deduplication, and stale filter ──


@dataclass
class CallbackInboxState:
    operation_id: str
    resource_name: str
    generation: int
    job_id: Optional[str] = None
    status: str = "submitting"
    artifact_id: Optional[str] = None
    processed_event_ids: set[str] = field(default_factory=set)
    writes: int = 0


def bind_submit_response(
    state: CallbackInboxState,
    *,
    operation_id: str,
    job_id: str,
    generation: int,
) -> str:
    """Bind late HTTP 202 response without regressing an already-arrived callback."""
    if operation_id != state.operation_id or generation != state.generation:
        return "STALE_RESPONSE"
    state.job_id = job_id
    if state.status == "submitting":
        state.status = "accepted"
    return "BOUND"


def apply_callback(
    state: CallbackInboxState,
    event: JobEvent,
    *,
    on_terminal_write: Callable[[JobEvent], None],
) -> str:
    """Accept only callbacks matching operation_id and generation; deduplicate repeats."""
    if event.operation_id != state.operation_id or event.generation != state.generation:
        return "STALE_CALLBACK"
    if event.event_id in state.processed_event_ids:
        return "DUPLICATE_IGNORED"
    if state.status in ("succeeded", "failed", "cancelled"):
        state.processed_event_ids.add(event.event_id)
        return "DUPLICATE_TERMINAL_IGNORED"

    state.processed_event_ids.add(event.event_id)
    if state.job_id is None and event.job_id is not None:
        state.job_id = event.job_id
    state.status = event.status
    if event.status == "succeeded":
        state.artifact_id = event.artifact_id
        on_terminal_write(event)
        state.writes += 1
        return "APPLIED_TERMINAL"
    if event.status in ("failed", "cancelled"):
        return "APPLIED_TERMINAL"
    return "APPLIED_PROGRESS"


# ── Cancel vs completion race reconciliation ──


@dataclass
class CancelReconcileState:
    job_id: str
    outcome: Optional[str] = None  # "completed_with_artifact" | "cancelled_clean" | "in_progress"
    artifact_id: Optional[str] = None
    compensation_applied: bool = False
    compensation_count: int = 0


def reconcile_cancel_race(
    service: SimulatedJobService,
    state: CancelReconcileState,
    *,
    compensate: Callable[[str], None],
) -> CancelReconcileState:
    """Inspect authoritative terminal state & artifact; compensate at most once."""
    info = service.get_status(state.job_id)
    status = info["status"]
    artifact_id = info.get("artifact_id")
    if status == "succeeded" and artifact_id is not None:
        data = service.get_artifact(artifact_id)
        if data is not None:
            state.outcome = "completed_with_artifact"
            state.artifact_id = artifact_id
            return state
        state.outcome = "in_progress"
        return state
    if status == "cancelled":
        state.outcome = "cancelled_clean"
        if not state.compensation_applied:
            compensate(state.job_id)
            state.compensation_applied = True
            state.compensation_count += 1
        return state
    state.outcome = "in_progress"
    return state


# ── Retry-After, exponential backoff, retry budget, and deadline ──


@dataclass
class HttpPollResult:
    status: int
    payload: Optional[Dict[str, Any]] = None
    retry_after: Optional[float] = None


@dataclass
class RetryOutcome:
    ok: bool
    status: str
    attempts: int
    attempt_times: List[float]
    payload: Optional[Dict[str, Any]] = None
    next_wake_at: Optional[float] = None
    error_code: Optional[str] = None


def poll_with_retry_budget(
    fetch: Callable[[], HttpPollResult],
    clock: VirtualClock,
    *,
    deadline: float,
    max_attempts: int,
    base_backoff: float = 1.0,
    max_backoff: float = 60.0,
) -> RetryOutcome:
    """Honor HTTP 429/503 Retry-After, backoff cap, retry budget, and deadline."""
    attempt_times: List[float] = []
    for attempt in range(1, max_attempts + 1):
        if clock.now > deadline:
            return RetryOutcome(
                ok=False,
                status="DEADLINE_EXCEEDED",
                attempts=len(attempt_times),
                attempt_times=attempt_times,
                error_code="DEADLINE_EXCEEDED",
            )
        attempt_times.append(clock.now)
        resp = fetch()
        if resp.status == 200:
            return RetryOutcome(
                ok=True,
                status="OK",
                attempts=len(attempt_times),
                attempt_times=attempt_times,
                payload=resp.payload,
            )
        if resp.status not in (429, 503):
            return RetryOutcome(
                ok=False,
                status=f"HTTP_{resp.status}",
                attempts=len(attempt_times),
                attempt_times=attempt_times,
                error_code=f"HTTP_{resp.status}",
            )
        if attempt >= max_attempts:
            return RetryOutcome(
                ok=False,
                status="RETRY_BUDGET_EXHAUSTED",
                attempts=len(attempt_times),
                attempt_times=attempt_times,
                error_code="RETRY_BUDGET_EXHAUSTED",
            )
        exp_wait = min(max_backoff, base_backoff * (2 ** (attempt - 1)))
        wait = max(exp_wait, float(resp.retry_after or 0.0))
        wait = min(max_backoff, wait) if resp.retry_after is None else wait
        next_time = clock.now + wait
        if next_time > deadline:
            return RetryOutcome(
                ok=False,
                status="DEADLINE_EXCEEDED",
                attempts=len(attempt_times),
                attempt_times=attempt_times,
                next_wake_at=next_time,
                error_code="DEADLINE_EXCEEDED",
            )
        clock.advance(wait)

    return RetryOutcome(
        ok=False,
        status="RETRY_BUDGET_EXHAUSTED",
        attempts=len(attempt_times),
        attempt_times=attempt_times,
        error_code="RETRY_BUDGET_EXHAUSTED",
    )


# ── Infinite pagination cycle detection ignoring timestamp noise ──


@dataclass
class CursorPollSummary:
    ok: bool
    status: str
    pages_read: int
    visited_cursors: List[Optional[str]]
    items: List[Dict[str, Any]]
    cycle_cursor: Optional[str] = None
    error_code: Optional[str] = None


def poll_paginated_events(
    fetch_page: Callable[[Optional[str]], Dict[str, Any]],
    *,
    max_pages: int = 20,
) -> CursorPollSummary:
    """Track business cursors only so changing server timestamps cannot bypass limits."""
    cursor: Optional[str] = None
    visited: List[Optional[str]] = []
    visited_set: set[Optional[str]] = set()
    items: List[Dict[str, Any]] = []

    for _ in range(max_pages):
        page = fetch_page(cursor)
        biz_cursor = page.get("cursor", cursor)
        next_cursor = page.get("next_cursor")
        visited.append(biz_cursor)
        visited_set.add(biz_cursor)
        items.extend(page.get("items", ()))

        if next_cursor is None:
            return CursorPollSummary(
                ok=True,
                status="EXHAUSTED",
                pages_read=len(visited),
                visited_cursors=visited,
                items=items,
            )
        if next_cursor in visited_set:
            return CursorPollSummary(
                ok=False,
                status="CYCLE_DETECTED",
                pages_read=len(visited),
                visited_cursors=visited,
                items=items,
                cycle_cursor=next_cursor,
                error_code="CURSOR_CYCLE",
            )
        cursor = next_cursor

    return CursorPollSummary(
        ok=False,
        status="PAGE_BUDGET_EXHAUSTED",
        pages_read=len(visited),
        visited_cursors=visited,
        items=items,
        error_code="PAGE_BUDGET_EXHAUSTED",
    )


# ── Cross-process resume without waking the model when no progress occurs ──


@dataclass
class WakeDecision:
    wake_model: bool
    reason: str
    task_id: str
    deadline: float
    next_poll_at: float
    status: str


def check_resume_wakeup(
    store: TaskStore,
    service: SimulatedJobService,
    task_id: str,
    clock: VirtualClock,
    *,
    poll_interval: float = 10.0,
) -> WakeDecision:
    """Reload task across process boundary; wake model only on progress or deadline."""
    task = store.load(task_id)
    deadline = float(task.facts["deadline"])
    next_poll_at = float(task.facts.get("next_poll_at", 0.0))
    last_seq = int(task.facts.get("last_event_seq", 0))
    job_id = task.facts["job_id"]

    if clock.now >= deadline:
        return WakeDecision(
            wake_model=True,
            reason="DEADLINE_EXCEEDED",
            task_id=task.task_id,
            deadline=deadline,
            next_poll_at=next_poll_at,
            status=task.facts.get("job_status", "waiting"),
        )
    if clock.now < next_poll_at:
        return WakeDecision(
            wake_model=False,
            reason="NO_PROGRESS_WAIT",
            task_id=task.task_id,
            deadline=deadline,
            next_poll_at=next_poll_at,
            status=task.facts.get("job_status", "waiting"),
        )

    info = service.get_status(job_id)
    seq = int(info["event_seq"])
    status = str(info["status"])
    has_progress = seq > last_seq or status in ("succeeded", "failed", "cancelled")
    task.facts["job_status"] = status
    if has_progress:
        task.facts["last_event_seq"] = seq
        store.save(task)
        return WakeDecision(
            wake_model=True,
            reason="NEW_EVENT" if status not in ("succeeded", "failed", "cancelled") else f"TERMINAL_{status.upper()}",
            task_id=task.task_id,
            deadline=deadline,
            next_poll_at=clock.now,
            status=status,
        )

    updated_next = min(deadline, clock.now + poll_interval)
    task.facts["next_poll_at"] = updated_next
    store.save(task)
    return WakeDecision(
        wake_model=False,
        reason="NO_PROGRESS_WAIT",
        task_id=task.task_id,
        deadline=deadline,
        next_poll_at=updated_next,
        status=status,
    )


# ── Eventual-consistency artifact verification (read-only retries only) ──


@dataclass
class VerifyRetryOutcome:
    verified: bool
    status: str
    checks: int
    verifiable: bool
    view: Dict[str, Any]


def verify_artifact_read_only(
    engine: TaskEngine,
    task_id: str,
    clock: VirtualClock,
    *,
    deadline: float,
    retry_interval: float = 2.0,
    max_checks: int = 5,
) -> VerifyRetryOutcome:
    """Retry read-only verification for eventually consistent artifacts; never resubmit."""
    checks = 0
    last_view: Dict[str, Any] = {}
    for idx in range(max_checks):
        checks += 1
        last_view = engine.verify(task_id)
        if last_view.get("gv"):
            return VerifyRetryOutcome(
                verified=True,
                status="VERIFIED",
                checks=checks,
                verifiable=False,
                view=last_view,
            )
        if last_view.get("err") != "ARTIFACT_NOT_VISIBLE":
            return VerifyRetryOutcome(
                verified=False,
                status=last_view.get("err") or "VERIFY_FAILED",
                checks=checks,
                verifiable=False,
                view=last_view,
            )
        if idx == max_checks - 1 or clock.now + retry_interval > deadline:
            return VerifyRetryOutcome(
                verified=False,
                status="VERIFY_PENDING",
                checks=checks,
                verifiable=True,
                view=last_view,
            )
        clock.advance(retry_interval)

    return VerifyRetryOutcome(
        verified=False,
        status="VERIFY_PENDING",
        checks=checks,
        verifiable=True,
        view=last_view,
    )
