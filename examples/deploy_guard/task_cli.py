"""Task-Aware CLI for deploy_guard (supports both v1 initial and v2 learned profile).

Run directly as a CLI:
  python3 -m examples.deploy_guard.task_cli create --scenario false_positive_start --profile v2
  python3 -m examples.deploy_guard.task_cli act <task_id> <action_id>
  python3 -m examples.deploy_guard.task_cli status <task_id>
  python3 -m examples.deploy_guard.task_cli verify <task_id>
  python3 -m examples.deploy_guard.task_cli resume <task_id>
  python3 -m examples.deploy_guard.task_cli discover <task_id>
  python3 -m examples.deploy_guard.task_cli learn
"""

from __future__ import annotations

import argparse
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
    issues = []
    if not sc.get("config_valid"):
        issues.append("missing_config")
    if sc.get("port_busy"):
        issues.append("port_busy")
    if not issues:
        return TransitionResult(
            new_state="ready_to_deploy",
            summary="preflight ok",
            facts={"ver": sc["target_version"], "prev": sc["prev_version"]},
        )
    if "missing_config" in issues:
        return TransitionResult(
            new_state="config_missing",
            summary=f"missing {sc['missing_key']}",
            facts={"missing": sc["missing_key"]},
            error_code="MISSING_CONFIG",
        )
    return TransitionResult(
        new_state="port_conflict",
        summary=f"port 8080 busy (pid {sc['stale_pid']})",
        facts={"pid": sc["stale_pid"]},
        error_code="PORT_BUSY",
    )


def _act_sync_config(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    task.scenario["config_valid"] = True
    return TransitionResult(new_state="preflight", summary="config synced", facts={"config": "ok"})


def _act_stop_stale(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    task.scenario["port_busy"] = False
    return TransitionResult(new_state="preflight", summary="stale pid stopped", facts={"port": "free"})


def _act_deploy_and_probe(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    sc = task.scenario
    sc["running_ver"] = sc["target_version"]
    healthy, reason = _probe_health(sc)
    if healthy:
        return TransitionResult(
            new_state="verified",
            effect_delivered=True,
            goal_verified=True,
            summary=f"{sc['target_version']} healthy",
            facts={"running": sc["target_version"], "health": "200"},
        )
    if reason == "schema_mismatch":
        return TransitionResult(
            new_state="unhealthy_schema",
            effect_delivered=True,
            goal_verified=False,
            summary="exit 0 but /health 503 (schema_mismatch)",
            facts={"running": sc["target_version"], "health": "503"},
            error_code="SCHEMA_MISMATCH",
        )
    return TransitionResult(
        new_state="unhealthy_crash",
        effect_delivered=True,
        goal_verified=False,
        summary="exit 0 but /health 500 (crash_500)",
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
        summary=f"rolled back to {sc['prev_version']} (health={reason})",
        facts={"running": sc["prev_version"], "health": "200" if healthy else reason, "rollback": True},
    )


def _act_deploy_v2_precheck(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
    """Learned v2 rule: proactively run pending migrations before boot to avoid 503 false start."""
    sc = task.scenario
    auto_note = None
    if sc.get("needs_migration"):
        sc["needs_migration"] = False
        auto_note = "pre_migrated"
    res = _act_deploy_and_probe(task, {})
    if auto_note:
        res.facts["pre_migrated"] = True
        res.summary = "pre-migrated; " + res.summary
    return res


def _verifier(task: TaskState) -> Tuple[bool, str, Dict[str, Any]]:
    healthy, reason = _probe_health(task.scenario)
    return healthy, f"health={reason}", {"health": "200" if healthy else reason}


def _discoverer(task: TaskState) -> Dict[str, Any]:
    sc = task.scenario
    return {
        "port_busy": bool(sc.get("port_busy")),
        "config_valid": bool(sc.get("config_valid")),
        "needs_migration": bool(sc.get("needs_migration")),
        "running_ver": sc.get("running_ver"),
    }


def build_engine(store: TaskStore, profile: str = "v1") -> TaskEngine:
    """Build either v1 (initial Task-Aware CLI) or v2 (post-`learn` optimized CLI)."""
    is_v2 = profile == "v2"

    def actions_for_state(task: TaskState) -> List[ActionSpec]:
        st = task.state
        if st == "preflight":
            return [ActionSpec("preflight", "Probe config and port before deploying", _act_preflight, safe_auto=True)]
        if st == "config_missing":
            return [ActionSpec("sync_config", "Sync missing required config key", _act_sync_config, safe_auto=is_v2)]
        if st == "port_conflict":
            return [
                ActionSpec("stop_stale", "Stop stale process holding port 8080", _act_stop_stale, safe_auto=False),
                ActionSpec("abort", "Leave service untouched and stop", lambda t, p: TransitionResult("aborted", summary="aborted")),
            ]
        if st == "ready_to_deploy":
            fn = _act_deploy_v2_precheck if is_v2 else _act_deploy_and_probe
            return [ActionSpec("deploy", "Start target version and probe /health", fn, safe_auto=True)]
        if st == "unhealthy_schema":
            return [
                ActionSpec("migrate", "Run DB migration and re-probe /health", _act_migrate_and_reprobe, safe_auto=False),
                ActionSpec("rollback", "Roll back to previous stable version", _act_rollback_and_verify, safe_auto=False),
            ]
        if st == "unhealthy_crash":
            return [
                ActionSpec("rollback", "Roll back to previous stable version and verify", _act_rollback_and_verify, safe_auto=is_v2),
            ]
        return []

    return TaskEngine(
        store=store,
        initial_state="preflight",
        actions_for_state=actions_for_state,
        verifier=_verifier,
        discoverer=_discoverer,
        auto_advance=is_v2,
        compact_output=is_v2,
        id_only_actions=is_v2,
    )


def main(argv: List[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="deploy-guard", description="Generic Task-Aware CLI example")
    p.add_argument("--state-dir", default=".task_state/deploy_guard")
    p.add_argument("--profile", choices=["v1", "v2"], default="v2")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create")
    c.add_argument("--goal", default="Deploy service and verify /health 200")
    c.add_argument("--scenario", default="clean_deploy")
    c.add_argument("--task-id", default=None)

    for name in ("status", "actions", "verify", "resume", "discover"):
        sp = sub.add_parser(name)
        sp.add_argument("task_id")

    a = sub.add_parser("act")
    a.add_argument("task_id")
    a.add_argument("action_id")

    sub.add_parser("learn")

    args = p.parse_args(argv)
    store = TaskStore(args.state_dir)
    engine = build_engine(store, profile=args.profile)

    if args.cmd == "create":
        out = engine.create(args.goal, scenario=get_scenario(args.scenario), task_id=args.task_id)
    elif args.cmd == "status":
        out = engine.status(args.task_id)
    elif args.cmd == "actions":
        out = engine.actions(args.task_id)
    elif args.cmd == "act":
        out = engine.act(args.task_id, args.action_id)
    elif args.cmd == "verify":
        out = engine.verify(args.task_id)
    elif args.cmd == "resume":
        out = engine.resume(args.task_id)
    elif args.cmd == "discover":
        out = engine.discover(args.task_id)
    elif args.cmd == "learn":
        out = engine.learn()
    else:
        raise RuntimeError(f"unknown cmd: {args.cmd}")

    print(compact_json(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
