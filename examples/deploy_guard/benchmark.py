#!/usr/bin/env python3
"""Reproducible 3-stage benchmark: v0 Stateless CLI -> v1 Task-Aware -> v2 Learned Task-Aware.

Runs all 5 deterministic fault scenarios offline with zero network calls and prints
exact bytes, approx tokens, turns, candidate branching factor, search space, and
verification rate — plus the concrete `task learn` proposals extracted from v1 traces.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_aware import RunReport, TaskStore, approx_tokens, compact_json, compare_stages, render_markdown_table
from examples.deploy_guard.scenarios import SCENARIOS
from examples.deploy_guard.stateless_cli import ATOMIC_TOOLS, run_atomic
from examples.deploy_guard.task_cli import build_engine


def run_v0_stateless() -> RunReport:
    """Simulate a competent agent using the 12-command stateless atomic CLI."""
    total_bytes = 0
    total_tokens = 0
    turns = 0
    succeeded = 0
    verified = 0
    errors_caught = 0

    for sc in SCENARIOS:
        env = dict(sc)
        # Competent agent follows standard ops checklist with atomic tools
        plan = ["check_env", "netstat_port"]
        if not env["config_valid"]:
            plan.append("diff_config")
        if env["port_busy"]:
            plan.extend(["ps_list", "kill_pid"])
        plan.append("start_svc")
        plan.append("probe_http")

        outputs: List[str] = []
        for cmd in plan:
            out = run_atomic(env, cmd)
            outputs.append(out)
            turns += 1
            if "503" in out or "500" in out:
                errors_caught += 1

        last = outputs[-1]
        if "503 Service Unavailable" in last:
            for cmd in ("cat_logs", "run_migrate", "probe_http"):
                out = run_atomic(env, cmd)
                outputs.append(out)
                turns += 1
            last = outputs[-1]
        elif "500 Internal Server Error" in last:
            for cmd in ("cat_logs", "rollback", "probe_http"):
                out = run_atomic(env, cmd)
                outputs.append(out)
                turns += 1
            last = outputs[-1]

        blob = "\n".join(outputs)
        total_bytes += len(blob.encode("utf-8"))
        total_tokens += approx_tokens(blob)
        if "200 OK" in last:
            succeeded += 1
            verified += 1

    return RunReport(
        stage="v0 传统无状态 CLI",
        scenarios=len(SCENARIOS),
        succeeded=succeeded,
        verified=verified,
        agent_turns=turns,
        cli_calls=turns,
        auto_steps=0,
        total_output_bytes=total_bytes,
        total_output_tokens=total_tokens,
        avg_candidates_per_turn=float(len(ATOMIC_TOOLS)),
        search_space_depth=4,
        errors_caught=errors_caught,
    )


def _drive_task_cli(profile: str, stage_label: str) -> tuple[RunReport, dict]:
    total_bytes = 0
    total_tokens = 0
    turns = 0
    cli_calls = 0
    auto_steps = 0
    succeeded = 0
    verified = 0
    candidates_seen: List[int] = []
    errors_caught = 0

    policy = {
        "preflight": "preflight",
        "config_missing": "sync_config",
        "port_conflict": "stop_stale",
        "ready_to_deploy": "deploy",
        "unhealthy_schema": "migrate",
        "unhealthy_crash": "rollback",
    }

    with tempfile.TemporaryDirectory(prefix=f"ta-{profile}-") as tmp:
        store = TaskStore(tmp)
        engine = build_engine(store, profile=profile)

        for sc in SCENARIOS:
            resp = engine.create(f"Deploy {sc['name']}", scenario=dict(sc))
            s = compact_json(resp)
            total_bytes += len(s.encode("utf-8"))
            total_tokens += approx_tokens(s)
            cli_calls += 1
            turns += 1
            auto_steps += len(resp.get("auto_executed") or resp.get("auto") or [])

            for _ in range(10):
                is_done = resp.get("done") if "done" in resp else resp.get("ok")
                if is_done:
                    break
                st = resp.get("state") or resp.get("st")
                acts = resp.get("available_actions") if "available_actions" in resp else resp.get("acts", [])
                candidates_seen.append(len(acts))
                if st in ("unhealthy_schema", "unhealthy_crash", "config_missing", "port_conflict"):
                    errors_caught += 1
                chosen = policy[st]
                resp = engine.act(resp.get("task_id") or resp.get("id"), chosen)
                s = compact_json(resp)
                total_bytes += len(s.encode("utf-8"))
                total_tokens += approx_tokens(s)
                cli_calls += 1
                turns += 1
                auto_steps += len(resp.get("auto_executed") or resp.get("auto") or [])

            if resp.get("done") or resp.get("ok"):
                succeeded += 1
                verified += 1

        learn_report = engine.learn()

    avg_cands = sum(candidates_seen) / len(candidates_seen) if candidates_seen else 1.0
    rep = RunReport(
        stage=stage_label,
        scenarios=len(SCENARIOS),
        succeeded=succeeded,
        verified=verified,
        agent_turns=turns,
        cli_calls=cli_calls,
        auto_steps=auto_steps,
        total_output_bytes=total_bytes,
        total_output_tokens=total_tokens,
        avg_candidates_per_turn=avg_cands,
        search_space_depth=4,
        errors_caught=errors_caught,
    )
    return rep, learn_report


def main() -> int:
    r0 = run_v0_stateless()
    r1, learn_v1 = _drive_task_cli("v1", "v1 Task-Aware（初版）")
    r2, _ = _drive_task_cli("v2", "v2 Task-Aware（learn 优化）")

    reports = [r0, r1, r2]
    print("### 3-Stage Before / After Benchmark (5 deterministic deploy scenarios)\n")
    print(render_markdown_table(reports))
    print("\n### Improvement Summary (v2 vs v0 baseline)\n")
    summary = compare_stages(reports)
    imp = summary["improvement_vs_baseline"]
    print(f"- Output Tokens reduced: **{imp['token_reduction_pct']}%** ({r0.total_output_tokens:,} → {r2.total_output_tokens:,})")
    print(f"- Output Bytes reduced:  **{imp['bytes_reduction_pct']}%** ({r0.total_output_bytes:,} → {r2.total_output_bytes:,})")
    print(f"- Agent Turns reduced:   **{imp['turn_reduction_pct']}%** ({r0.agent_turns} → {r2.agent_turns})")
    print(f"- Search Space narrowed: **{imp['search_space_ratio']:,}×** ({r0.search_space:,} → {r2.search_space:,})")
    print("\n### Automated `task learn` Proposals from v1 Trace\n")
    print(json.dumps(learn_v1, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
