"""Task-Aware CLI for deploy_guard using the compact state contract.

Design highlights:
- Always preserves `ed` (effect_delivered) and `gv` (goal_verified) even in compact mode.
- Read-only / idempotent single-branch steps auto-advance (`preflight`, `sync_config`, `deploy`).
- Destructive steps (`stop_stale`, `rollback`) ALWAYS require an explicit decision.

Run directly as a CLI:
  python3 -m examples.deploy_guard.task_cli create --scenario port_conflict
  python3 -m examples.deploy_guard.task_cli act <task_id> <action_id>
  python3 -m examples.deploy_guard.task_cli status <task_id>
  python3 -m examples.deploy_guard.task_cli verify <task_id>
  python3 -m examples.deploy_guard.task_cli resume <task_id>
  python3 -m examples.deploy_guard.task_cli discover <task_id>
  python3 -m examples.deploy_guard.task_cli learn
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_aware import ActionSpec, TaskEngine, TaskState, TaskStore, TransitionResult, compact_json
from examples.deploy_guard.scenarios import get_scenario


def _probe_health(sc: Dict[str, Any]) -> Tuple[bool, str]:
    ver = sc.get("running_ver")
    if not ver:
        return False, "not_running"
    if ver == sc["target_version"] and sc.get("needs_migration"):
        return False, "schema_mismatch"
    if ver == sc["target_version"] and sc.get("new_version_broken"):
        return False, "crash_500"
    return True, "ok"


def _act_preflight(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    sc = task.scenario
    if not sc.get("config_valid"):
        return TransitionResult(
            new_state="config_missing",
            effect_delivered=True,
            goal_verified=False,
            summary=f"missing {sc['missing_key']}",
            facts={"missing": sc["missing_key"]},
            error_code="MISSING_CONFIG",
        )
    if sc.get("port_busy"):
        return TransitionResult(
            new_state="port_conflict",
            effect_delivered=True,
            goal_verified=False,
            summary=f"port 8080 busy (pid {sc['stale_pid']})",
            facts={"pid": sc["stale_pid"]},
            error_code="PORT_BUSY",
        )
    return TransitionResult(
        new_state="ready_to_deploy",
        effect_delivered=True,
        goal_verified=False,
        summary="preflight ok",
        facts={"ver": sc["target_version"]},
    )


def _act_sync_config(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    task.scenario["config_valid"] = True
    return TransitionResult(new_state="preflight", summary="config synced", facts={"config": "ok"})


def _act_stop_stale(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    task.scenario["port_busy"] = False
    return TransitionResult(new_state="preflight", summary="stale pid stopped", facts={"port": "free"})


def _preview_deploy(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    return TransitionResult(
        new_state=task.state, dry_run=True,
        summary=f"would start {task.scenario['target_version']} and probe /health",
    )


def _act_deploy(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
    sc = task.scenario
    pre_migrated = False
    if sc.get("needs_migration") and params.get("pre_migrate", True):
        sc["needs_migration"] = False
        pre_migrated = True
    sc["running_ver"] = sc["target_version"]
    healthy, reason = _probe_health(sc)
    if healthy:
        facts: Dict[str, Any] = {"running": sc["target_version"], "health": "200"}
        if pre_migrated:
            facts["pre_migrated"] = True
        return TransitionResult(
            new_state="verified",
            effect_delivered=True,
            goal_verified=True,
            summary=("pre-migrated; " if pre_migrated else "") + f"{sc['target_version']} healthy",
            facts=facts,
        )
    if reason == "schema_mismatch":
        return TransitionResult(
            new_state="unhealthy_schema",
            effect_delivered=True,
            goal_verified=False,
            summary="exit 0 but /health 503",
            facts={"running": sc["target_version"], "health": "503"},
            error_code="SCHEMA_MISMATCH",
        )
    return TransitionResult(
        new_state="unhealthy_crash",
        effect_delivered=True,
        goal_verified=False,
        summary="exit 0 but /health 500",
        facts={"running": sc["target_version"], "health": "500"},
        error_code="HEALTH_500",
    )


def _act_migrate_and_reprobe(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    sc = task.scenario
    sc["needs_migration"] = False
    healthy, reason = _probe_health(sc)
    if healthy:
        return TransitionResult(
            new_state="verified",
            effect_delivered=True,
            goal_verified=True,
            summary=f"migrated; {sc['target_version']} healthy",
            facts={"health": "200", "schema": "head"},
        )
    return TransitionResult(
        new_state="unhealthy_crash",
        effect_delivered=True,
        goal_verified=False,
        summary=f"still unhealthy: {reason}",
        error_code="HEALTH_500",
    )


def _act_rollback_and_verify(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    sc = task.scenario
    sc["running_ver"] = sc["prev_version"]
    sc["rolled_back"] = True
    healthy, reason = _probe_health(sc)
    return TransitionResult(
        new_state="rolled_back_verified" if healthy else "failed",
        effect_delivered=True,
        goal_verified=healthy,
        summary=f"rolled back to {sc['prev_version']} ({reason})",
        facts={"running": sc["prev_version"], "health": "200" if healthy else reason},
    )


def _verifier(task: TaskState) -> Tuple[bool, str, Dict[str, Any]]:
    sc = task.scenario
    healthy, reason = _probe_health(sc)
    # A reachable process can still be the wrong release. Only accept a fallback
    # after a confirmed rollback, never an unrelated pre-existing service.
    rollback = task.state == "rolled_back_verified" and sc.get("rolled_back")
    expected = sc["prev_version"] if rollback else sc["target_version"]
    if healthy and sc.get("running_ver") != expected:
        return False, "VERSION_MISMATCH: unexpected release", {"running": sc["running_ver"], "health": "200"}
    return healthy, f"health={reason}", {"health": "200" if healthy else reason}


def _discoverer(task: TaskState) -> Dict[str, Any]:
    sc = task.scenario
    return {
        "port_busy": bool(sc.get("port_busy")),
        "config_valid": bool(sc.get("config_valid")),
        "needs_migration": bool(sc.get("needs_migration")),
        "running_ver": sc.get("running_ver"),
    }


def build_engine(store: TaskStore, auto_advance: bool = True) -> TaskEngine:
    """Build the compact Task-Aware CLI engine (always preserves `ed` and `gv`)."""

    def actions_for_state(task: TaskState) -> List[ActionSpec]:
        st = task.state
        if st == "preflight":
            return [ActionSpec("preflight", "Probe config/port", _act_preflight, safe_auto=True, side_effect="read")]
        if st == "config_missing":
            return [ActionSpec("sync_config", "Sync missing env key", _act_sync_config, safe_auto=True, side_effect="write", idempotent=True)]
        if st == "port_conflict":
            return [
                ActionSpec("stop_stale", "Stop stale PID on 8080", _act_stop_stale, safe_auto=False, side_effect="destructive"),
                ActionSpec("abort", "Abort without stopping PID", lambda t, p: TransitionResult("aborted", summary="aborted", failed=True), side_effect="read"),
            ]
        if st == "ready_to_deploy":
            return [ActionSpec("deploy", "Start version & probe /health", _act_deploy, safe_auto=True,
                               side_effect="write", idempotent=True, preview=_preview_deploy)]
        if st == "unhealthy_schema":
            return [
                ActionSpec("migrate", "Migrate & re-probe", _act_migrate_and_reprobe, safe_auto=False, side_effect="write", idempotent=True),
                ActionSpec("rollback", "Rollback to prev version", _act_rollback_and_verify, safe_auto=False, side_effect="destructive"),
            ]
        if st == "unhealthy_crash":
            # Explicitly NOT safe_auto: destructive rollback needs conscious approval.
            return [
                ActionSpec("rollback", "Rollback to prev version", _act_rollback_and_verify, safe_auto=False, side_effect="destructive"),
            ]
        return []

    return TaskEngine(
        store=store,
        initial_state="preflight",
        actions_for_state=actions_for_state,
        verifier=_verifier,
        discoverer=_discoverer,
        auto_advance=auto_advance,
        compact_output=True,
        id_only_actions=True,
    )


def main(argv: List[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="deploy-guard", description="Generic Task-Aware CLI example")
    p.add_argument("--state-dir", default=".task_state/deploy_guard")
    p.add_argument("--no-auto", action="store_true", help="Disable auto_advance (for step-by-step debugging)")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create")
    c.add_argument("--goal", default="Deploy service and verify /health 200")
    c.add_argument("--scenario", default="clean_deploy")
    c.add_argument("--task-id", default=None)
    c.add_argument("--dry-run", action="store_true", help="Preview safe reads without creating a task")

    for name in ("status", "actions", "verify", "resume", "discover"):
        sp = sub.add_parser(name)
        sp.add_argument("task_id")
        if name == "actions":
            sp.add_argument("--describe", action="store_true", help="Include risk, cost and preview support")

    a = sub.add_parser("act")
    a.add_argument("task_id")
    a.add_argument("action_id")
    a.add_argument("--dry-run", action="store_true")

    ln = sub.add_parser("learn")
    ln.add_argument("--min-errors", type=int, default=2)
    ln.add_argument("--bytes-threshold", type=int, default=260)
    ln.add_argument("--recipes", type=Path, help="trusted offline regression templates")

    args = p.parse_args(argv)
    store = TaskStore(args.state_dir)
    engine = build_engine(store, auto_advance=not args.no_auto)

    if args.cmd == "create":
        out = engine.create(args.goal, scenario=get_scenario(args.scenario), task_id=args.task_id,
                            dry_run=args.dry_run)
    elif args.cmd == "status":
        out = engine.status(args.task_id)
    elif args.cmd == "actions":
        out = engine.actions(args.task_id, describe=args.describe)
    elif args.cmd == "act":
        out = engine.act(args.task_id, args.action_id, params={"dry_run": args.dry_run} if args.dry_run else None)
    elif args.cmd == "verify":
        out = engine.verify(args.task_id)
    elif args.cmd == "resume":
        out = engine.resume(args.task_id)
    elif args.cmd == "discover":
        out = engine.discover(args.task_id)
    elif args.cmd == "learn":
        try:
            recipes = json.loads(args.recipes.read_text(encoding="utf-8")) if args.recipes else None
            if args.recipes and not isinstance(recipes, list):
                raise ValueError("expected a recipe list")
            out = engine.learn(args.min_errors, args.bytes_threshold, recipes=recipes)
        except (OSError, ValueError):
            p.error("check the trace directory and approved recipes")
        proposals = out.pop("proposals")
        out["diagnostics"] = [item for item in proposals if not item["requires_review"]]
        out["policy_drafts"] = [item for item in proposals if item["requires_review"]]
    else:
        raise RuntimeError(f"unknown cmd: {args.cmd}")

    print(compact_json(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
