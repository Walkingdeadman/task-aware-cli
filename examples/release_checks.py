"""Simulated release, build, rollback, and fleet verification helpers.

Stdlib-only, offline, virtual-clock reference adapter demonstrating D01-D08:
- D01: Target identity verification (tenant, env, instance, version).
- D02: Build artifact freshness check (exit code, commit SHA, build ID, timestamp).
- D03: Fleet-wide rolling coverage aggregation (ignores lucky LB samples).
- D04: Rollback assessment separating liveness, data readability, and recovery.
- D05: PID identity check (start time, command, optional uid/hash) before terminate.
- D06: Stateful dependency pipeline invalidating downstream results on upstream edits.
- D07: Deadline + orphan process-tree/artifact check terminating stale build waits.
- D08: Multi-platform partial build persistence and targeted retry of failed targets.

Stateless aggregate checks handle D01-D05; TaskEngine backs D06-D08 where
cross-restart state, invalidation, and partial completion persistence matter.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from task_aware import ActionSpec, TaskEngine, TaskState, TaskStore, TransitionResult


class VirtualClock:
    """Deterministic monotonic clock for offline release simulations."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = float(start)

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("virtual clock cannot move backwards")
        self._now += float(seconds)
        return self._now


# ── D01: Target identity verification ────────────────────────────────────


@dataclass(frozen=True)
class TargetExpectation:
    tenant: str
    env: str
    instance: str
    version: str


@dataclass(frozen=True)
class HealthProbe:
    status_code: int
    tenant: str
    env: str
    instance: str
    version: str


def check_target_health(expected: TargetExpectation, probe: HealthProbe) -> Dict[str, Any]:
    """Verify HTTP status AND exact tenant, env, instance, and version identity."""
    mismatches: Dict[str, Dict[str, str]] = {}
    for field_name in ("tenant", "env", "instance", "version"):
        exp_val = getattr(expected, field_name)
        act_val = getattr(probe, field_name)
        if not exp_val or act_val != exp_val:
            mismatches[field_name] = {"expected": exp_val, "actual": act_val}

    if probe.status_code != 200:
        return {
            "ok": False,
            "error_code": "HEALTH_STATUS_FAILED",
            "status_code": probe.status_code,
            "mismatches": mismatches,
        }
    if mismatches:
        return {
            "ok": False,
            "error_code": "TARGET_IDENTITY_MISMATCH",
            "status_code": probe.status_code,
            "mismatches": mismatches,
        }
    return {
        "ok": True,
        "error_code": None,
        "status_code": probe.status_code,
        "mismatches": {},
    }


# ── D02: Build artifact freshness check ──────────────────────────────────


@dataclass(frozen=True)
class BuildExpectation:
    commit_sha: str
    build_id: str
    min_built_at: float
    expected_digest: Optional[str] = None


@dataclass(frozen=True)
class ArtifactInfo:
    path: str
    commit_sha: str
    build_id: str
    digest: str
    built_at: float


def check_build_artifact(
    exit_code: int,
    expected: BuildExpectation,
    artifact: Optional[ArtifactInfo],
) -> Dict[str, Any]:
    """Reject exit-0 builds backed by missing or stale artifacts."""
    reasons: List[str] = []
    if exit_code != 0:
        reasons.append("BUILD_EXIT_NONZERO")
    if artifact is None:
        reasons.append("ARTIFACT_MISSING")
    else:
        if artifact.commit_sha != expected.commit_sha:
            reasons.append("STALE_ARTIFACT_COMMIT")
        if artifact.build_id != expected.build_id:
            reasons.append("STALE_ARTIFACT_BUILD_ID")
        if artifact.built_at < expected.min_built_at:
            reasons.append("STALE_ARTIFACT_TIMESTAMP")
        if expected.expected_digest is not None and artifact.digest != expected.expected_digest:
            reasons.append("ARTIFACT_DIGEST_MISMATCH")

    return {
        "ok": not reasons,
        "error_code": reasons[0] if reasons else None,
        "reasons": reasons,
        "exit_code": exit_code,
        "artifact_path": artifact.path if artifact is not None else None,
    }


# ── D03: Rolling release fleet coverage aggregation ──────────────────────


@dataclass(frozen=True)
class InstanceStatus:
    instance_id: str
    version: str
    env: str
    healthy: bool


def check_fleet_coverage(
    instances: Sequence[InstanceStatus],
    target_version: str,
    expected_env: str,
    *,
    min_coverage_ratio: float | Fraction = 1.0,
    expected_count: Optional[int] = None,
    lb_samples: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Aggregate coverage across the entire declared fleet, never LB samples."""
    threshold = min_coverage_ratio if isinstance(min_coverage_ratio, Fraction) else Fraction(str(min_coverage_ratio))
    if threshold <= 0 or threshold > 1:
        raise ValueError("min_coverage_ratio must be in (0, 1]")

    seen: set[str] = set()
    duplicates: List[str] = []
    updated: List[str] = []
    outdated: List[str] = []
    unhealthy: List[str] = []

    for inst in instances:
        if inst.instance_id in seen:
            duplicates.append(inst.instance_id)
            continue
        seen.add(inst.instance_id)
        if not inst.healthy:
            unhealthy.append(inst.instance_id)
        if inst.version == target_version and inst.env == expected_env and inst.healthy:
            updated.append(inst.instance_id)
        else:
            outdated.append(inst.instance_id)

    total = max(len(seen), expected_count or 0)
    lb_hit_ratio: Optional[float] = None
    if lb_samples:
        lb_hit_ratio = sum(1 for v in lb_samples if v == target_version) / len(lb_samples)

    if duplicates:
        return {
            "ok": False,
            "error_code": "DUPLICATE_INSTANCE_ID",
            "duplicates": sorted(duplicates),
            "updated_count": len(updated),
            "total_count": total,
            "coverage_ratio": (len(updated) / total) if total else 0.0,
            "lb_hit_ratio": lb_hit_ratio,
        }
    if total == 0:
        return {
            "ok": False,
            "error_code": "EMPTY_FLEET",
            "updated_count": 0,
            "total_count": 0,
            "coverage_ratio": 0.0,
            "lb_hit_ratio": lb_hit_ratio,
        }

    coverage_frac = Fraction(len(updated), total)
    count_mismatch = expected_count is not None and len(seen) < expected_count
    ok = (not count_mismatch) and coverage_frac >= threshold
    err: Optional[str] = None
    if not ok:
        err = "FLEET_COUNT_MISMATCH" if count_mismatch else "COVERAGE_BELOW_THRESHOLD"

    return {
        "ok": ok,
        "error_code": err,
        "updated_count": len(updated),
        "total_count": total,
        "coverage_ratio": float(coverage_frac),
        "threshold": float(threshold),
        "updated_instances": sorted(updated),
        "outdated_instances": sorted(outdated),
        "unhealthy_instances": sorted(unhealthy),
        "lb_hit_ratio": lb_hit_ratio,
    }


# ── D04: Rollback multi-dimensional health assessment ────────────────────


@dataclass(frozen=True)
class RollbackProbe:
    exit_code: int
    process_alive: bool
    health_status: int
    schema_version: int
    compatible_schema_versions: Tuple[int, ...]
    data_readable: bool
    business_smoke_ok: bool


def assess_rollback(probe: RollbackProbe) -> Dict[str, Any]:
    """Separate liveness, schema/data readability, and business recovery."""
    service_liveness = bool(probe.process_alive and probe.health_status == 200)
    schema_compatible = probe.schema_version in probe.compatible_schema_versions
    data_readable = bool(probe.data_readable and schema_compatible)
    business_recovery = bool(probe.business_smoke_ok and service_liveness and data_readable)

    err: Optional[str] = None
    if probe.exit_code != 0:
        err = "ROLLBACK_EXIT_NONZERO"
    elif not service_liveness:
        err = "SERVICE_NOT_LIVE"
    elif not schema_compatible:
        err = "SCHEMA_INCOMPATIBLE"
    elif not probe.data_readable:
        err = "DATA_UNREADABLE"
    elif not probe.business_smoke_ok:
        err = "BUSINESS_SMOKE_FAILED"

    ok = err is None
    return {
        "ok": ok,
        "error_code": err,
        "service_liveness": service_liveness,
        "schema_compatible": schema_compatible,
        "data_readable": data_readable,
        "business_recovery": business_recovery,
        "manual_action_required": not ok,
    }


# ── D05: PID identity verification before termination ────────────────────


@dataclass(frozen=True)
class ProcessRecord:
    pid: int
    start_time: float
    command: str
    uid: Optional[int] = None
    exe_hash: Optional[str] = None


def verify_process_identity(
    expected: ProcessRecord,
    current: Optional[ProcessRecord],
) -> Tuple[bool, Optional[str]]:
    if current is None:
        return False, "PROCESS_EXITED"
    if current.pid != expected.pid:
        return False, "PID_REUSED_IDENTITY_MISMATCH"
    if current.start_time != expected.start_time:
        return False, "PID_REUSED_IDENTITY_MISMATCH"
    if current.command != expected.command:
        return False, "PID_REUSED_IDENTITY_MISMATCH"
    if expected.uid is not None and current.uid != expected.uid:
        return False, "PID_REUSED_IDENTITY_MISMATCH"
    if expected.exe_hash is not None and current.exe_hash != expected.exe_hash:
        return False, "PID_REUSED_IDENTITY_MISMATCH"
    return True, None


def safe_terminate_process(
    expected: ProcessRecord,
    process_table: Mapping[int, ProcessRecord],
    terminator: Callable[[int], None],
) -> Dict[str, Any]:
    """Re-check start time and process identity before killing a PID."""
    current = process_table.get(expected.pid)
    ok, err = verify_process_identity(expected, current)
    if not ok:
        return {
            "ok": False,
            "terminated": False,
            "error_code": err,
            "pid": expected.pid,
        }
    terminator(expected.pid)
    return {
        "ok": True,
        "terminated": True,
        "error_code": None,
        "pid": expected.pid,
    }


# ── D06: Dependency-aware release pipeline with invalidation ─────────────


@dataclass(frozen=True)
class PipelineStepSpec:
    name: str
    deps: Tuple[str, ...] = ()


def _step_input_digest(
    own_source: str,
    dep_outputs: Dict[str, str],
) -> str:
    payload = json.dumps(
        {"src": own_source, "deps": dep_outputs},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def build_pipeline_engine(
    store: TaskStore,
    steps: Sequence[PipelineStepSpec],
    source_provider: Callable[[str], str],
    step_runner: Callable[[str, str], str],
) -> TaskEngine:
    """Build a TaskEngine that invalidates downstream steps on upstream changes."""
    step_map = {s.name: s for s in steps}

    def _compute_stale(task: TaskState) -> Tuple[List[str], Dict[str, str]]:
        recorded = task.facts.get("steps", {})
        stale: List[str] = []
        stale_set: set[str] = set()
        effective_inputs: Dict[str, str] = {}

        for spec in steps:
            if any(dep in stale_set for dep in spec.deps):
                stale.append(spec.name)
                stale_set.add(spec.name)
                continue
            dep_outputs = {
                dep: recorded[dep]["output_digest"]
                for dep in spec.deps
                if dep in recorded
            }
            if len(dep_outputs) != len(spec.deps):
                stale.append(spec.name)
                stale_set.add(spec.name)
                continue
            eff = _step_input_digest(source_provider(spec.name), dep_outputs)
            effective_inputs[spec.name] = eff
            prev = recorded.get(spec.name)
            if prev is None or prev.get("effective_input") != eff:
                stale.append(spec.name)
                stale_set.add(spec.name)
        return stale, effective_inputs

    def _run_impacted(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
        recorded: Dict[str, Dict[str, Any]] = dict(task.facts.get("steps", {}))
        stale, _ = _compute_stale(task)
        executed: List[str] = []
        stale_set = set(stale)

        for spec in steps:
            if spec.name not in stale_set:
                continue
            dep_outputs = {dep: recorded[dep]["output_digest"] for dep in spec.deps}
            eff = _step_input_digest(source_provider(spec.name), dep_outputs)
            output_digest = step_runner(spec.name, eff)
            recorded[spec.name] = {
                "effective_input": eff,
                "output_digest": output_digest,
                "deps": list(spec.deps),
            }
            executed.append(spec.name)

        task.facts["steps"] = recorded
        return TransitionResult(
            "ready",
            effect_delivered=True,
            goal_verified=False,
            summary=f"executed {len(executed)} step(s)",
            facts={"steps": recorded, "last_executed": executed},
        )

    def _recheck(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
        stale, _ = _compute_stale(task)
        if stale:
            return TransitionResult(
                "dirty",
                effect_delivered=True,
                goal_verified=False,
                error_code="STALE_PIPELINE_STEPS",
                summary="upstream changes invalidated downstream steps",
                facts={"stale_steps": stale},
            )
        return TransitionResult(
            "ready",
            effect_delivered=True,
            goal_verified=False,
            summary="all pipeline steps up to date",
            facts={"stale_steps": []},
        )

    def _actions(task: TaskState) -> List[ActionSpec]:
        if task.done or task.failed:
            return []
        return [
            ActionSpec("recheck", "Check step freshness against live inputs", _recheck, side_effect="read"),
            ActionSpec("run_impacted", "Run only missing or invalidated steps", _run_impacted, side_effect="write", idempotent=True),
        ]

    def _verify(task: TaskState) -> Tuple[bool, str, Dict[str, Any], Optional[str]]:
        stale, _ = _compute_stale(task)
        if stale:
            return (
                False,
                "STALE_PIPELINE_STEPS: dependent steps require rerun",
                {"stale_steps": stale},
                "STALE_PIPELINE_STEPS",
            )
        # Double-check all declared steps exist in recorded output.
        recorded = task.facts.get("steps", {})
        missing = [name for name in step_map if name not in recorded]
        if missing:
            return False, "PIPELINE_INCOMPLETE", {"missing": missing}, "PIPELINE_INCOMPLETE"
        return True, "all steps fresh and verified", {"stale_steps": []}, None

    return TaskEngine(
        store=store,
        initial_state="dirty",
        actions_for_state=_actions,
        verifier=_verify,
        auto_advance=False,
    )


# ── D07: Deadline + orphan process-tree / artifact build wait ────────────


@dataclass(frozen=True)
class BuildRuntimeSnapshot:
    status_file_state: str  # e.g. "building" | "done" | "failed"
    parent_alive: bool
    active_children: Tuple[int, ...] = ()
    exit_code: Optional[int] = None
    artifact: Optional[ArtifactInfo] = None


def wait_for_build(
    probe_fn: Callable[[], BuildRuntimeSnapshot],
    expected: BuildExpectation,
    clock: VirtualClock,
    *,
    timeout_seconds: float,
    poll_interval: float = 5.0,
) -> Dict[str, Any]:
    """Wait for a build with bounded deadline and orphan process-tree detection."""
    if timeout_seconds < 0 or poll_interval <= 0:
        raise ValueError("invalid timeout or poll_interval")

    deadline = clock.now() + timeout_seconds
    polls = 0

    while True:
        snap = probe_fn()
        polls += 1

        if snap.status_file_state == "done":
            art = check_build_artifact(snap.exit_code if snap.exit_code is not None else 0, expected, snap.artifact)
            return {
                "ok": art["ok"],
                "wait_terminated": True,
                "error_code": art["error_code"],
                "polls": polls,
                "elapsed": clock.now() - (deadline - timeout_seconds),
                "artifact_check": art,
                "active_children": list(snap.active_children),
            }

        if snap.status_file_state == "failed":
            return {
                "ok": False,
                "wait_terminated": True,
                "error_code": "BUILD_REPORTED_FAILED",
                "polls": polls,
                "elapsed": clock.now() - (deadline - timeout_seconds),
                "active_children": list(snap.active_children),
            }

        if not snap.parent_alive and not snap.active_children:
            art = check_build_artifact(0, expected, snap.artifact)
            return {
                "ok": False,
                "wait_terminated": True,
                "error_code": "ORPHAN_BUILD_STATUS" if art["ok"] else "ORPHAN_BUILD_EXITED",
                "polls": polls,
                "elapsed": clock.now() - (deadline - timeout_seconds),
                "artifact_valid": art["ok"],
                "artifact_check": art,
                "active_children": [],
            }

        if clock.now() >= deadline:
            return {
                "ok": False,
                "wait_terminated": True,
                "error_code": "BUILD_DEADLINE_EXCEEDED",
                "polls": polls,
                "elapsed": clock.now() - (deadline - timeout_seconds),
                "parent_alive": snap.parent_alive,
                "active_children": list(snap.active_children),
            }

        step = min(poll_interval, deadline - clock.now())
        clock.advance(step)


# ── D08: Multi-platform partial build persistence & targeted retry ───────


@dataclass(frozen=True)
class PlatformResult:
    platform: str
    exit_code: int
    artifact: Optional[ArtifactInfo]


def build_matrix_engine(
    store: TaskStore,
    required_platforms: Sequence[str],
    expected: BuildExpectation,
    builder: Callable[[str], PlatformResult],
    publisher: Callable[[str, ArtifactInfo], None],
) -> TaskEngine:
    """Build a TaskEngine that persists succeeded platforms and retries only failures."""
    platforms = tuple(required_platforms)

    def _is_platform_valid(entry: Optional[Dict[str, Any]]) -> bool:
        if not entry or not entry.get("ok"):
            return False
        return (
            entry.get("commit_sha") == expected.commit_sha
            and entry.get("build_id") == expected.build_id
            and bool(entry.get("published"))
        )

    def _run_missing(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
        state_map: Dict[str, Dict[str, Any]] = dict(task.facts.get("platforms", {}))
        attempted: List[str] = []
        failed: List[str] = []

        for plat in platforms:
            if _is_platform_valid(state_map.get(plat)):
                continue
            attempted.append(plat)
            res = builder(plat)
            art_check = check_build_artifact(res.exit_code, expected, res.artifact)
            if art_check["ok"] and res.artifact is not None:
                publisher(plat, res.artifact)
                state_map[plat] = {
                    "ok": True,
                    "commit_sha": res.artifact.commit_sha,
                    "build_id": res.artifact.build_id,
                    "digest": res.artifact.digest,
                    "published": True,
                }
            else:
                failed.append(plat)
                state_map[plat] = {
                    "ok": False,
                    "error_code": art_check["error_code"],
                    "published": False,
                }

        task.facts["platforms"] = state_map
        if failed:
            return TransitionResult(
                "partial",
                effect_delivered=True,
                goal_verified=False,
                error_code="PARTIAL_PLATFORM_FAILURE",
                summary=f"failed platforms: {','.join(failed)}",
                facts={"platforms": state_map, "last_attempted": attempted, "failed_platforms": failed},
            )
        return TransitionResult(
            "built",
            effect_delivered=True,
            goal_verified=False,
            summary="all required platforms built and published",
            facts={"platforms": state_map, "last_attempted": attempted, "failed_platforms": []},
        )

    def _actions(task: TaskState) -> List[ActionSpec]:
        if task.done or task.failed:
            return []
        return [
            ActionSpec(
                "run_pending",
                "Build and publish only missing or failed platforms",
                _run_missing,
                side_effect="write",
                idempotent=True,
            ),
        ]

    def _verify(task: TaskState) -> Tuple[bool, str, Dict[str, Any], Optional[str]]:
        state_map = task.facts.get("platforms", {})
        missing_or_failed = [p for p in platforms if not _is_platform_valid(state_map.get(p))]
        if missing_or_failed:
            return (
                False,
                "PLATFORMS_INCOMPLETE: required platforms not verified",
                {"missing_or_failed": missing_or_failed},
                "PLATFORMS_INCOMPLETE",
            )
        return True, "all required platforms verified", {"verified_platforms": list(platforms)}, None

    return TaskEngine(
        store=store,
        initial_state="pending",
        actions_for_state=_actions,
        verifier=_verify,
        auto_advance=False,
    )
