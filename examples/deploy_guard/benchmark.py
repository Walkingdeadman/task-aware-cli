#!/usr/bin/env python3
"""Reproducible before/after benchmark: Stateless CLI vs Compact Task-Aware CLI.

Uses the compact state contract preserving `ed`/`gv`, keeps destructive actions
(`stop_stale`, `rollback`) manual, and measures actual UTF-8 bytes and per-path
search space product.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_aware import (
    RunReport,
    TaskStore,
    approx_tokens,
    compact_json,
    compare_stages,
    render_markdown_table,
)
from task_aware.metrics import path_product
from examples.deploy_guard.scenarios import SCENARIOS
from examples.deploy_guard.stateless_cli import ATOMIC_TOOLS, run_atomic
from examples.deploy_guard.task_cli import build_engine


def expected_outcome(sc: dict, env: dict, *, expected: str | None = None) -> bool:
    """Check the simulated environment against the original fixture, independent of gv."""
    if expected is None:
        expected = "rollback" if sc["new_version_broken"] else "deploy"
    if expected not in ("deploy", "rollback"):
        raise ValueError("unknown expected outcome")
    rollback = expected == "rollback"
    version = sc["prev_version"] if rollback else sc["target_version"]
    return bool(
        env.get("running_ver") == version and env.get("config_valid") and not env.get("port_busy")
        and bool(env.get("rolled_back")) == rollback
        and (rollback or not (env.get("needs_migration") or env.get("new_version_broken")))
    )


def run_stateless_baseline() -> RunReport:
    """Simulate a competent agent using the 12-command stateless atomic CLI."""
    total_bytes = 0
    total_tokens = 0
    turns = 0
    succeeded = 0
    verified = 0
    errors_caught = 0
    per_task_spaces: List[int] = []

    results = {}
    for sc in SCENARIOS:
        env = dict(sc)
        plan = ["check_env", "netstat_port"]
        if not env["config_valid"]:
            plan.append("diff_config")
        if env["port_busy"]:
            plan.extend(["ps_list", "kill_pid"])
        plan.append("start_svc")
        plan.append("probe_http")

        outputs: List[str] = []
        branch_counts: List[int] = []
        for cmd in plan:
            out = run_atomic(env, cmd)
            outputs.append(out)
            branch_counts.append(len(ATOMIC_TOOLS))
            turns += 1
            if "503" in out or "500" in out:
                errors_caught += 1

        last = outputs[-1]
        if "503 Service Unavailable" in last:
            for cmd in ("cat_logs", "run_migrate", "probe_http"):
                out = run_atomic(env, cmd)
                outputs.append(out)
                branch_counts.append(len(ATOMIC_TOOLS))
                turns += 1
            last = outputs[-1]
        elif "500 Internal Server Error" in last:
            for cmd in ("cat_logs", "rollback", "probe_http"):
                out = run_atomic(env, cmd)
                outputs.append(out)
                branch_counts.append(len(ATOMIC_TOOLS))
                turns += 1
            last = outputs[-1]

        blob = "\n".join(outputs)
        total_bytes += len(blob.encode("utf-8"))
        total_tokens += approx_tokens(blob)
        per_task_spaces.append(path_product(branch_counts))
        claimed = "200 OK" in last
        results[sc["name"]] = claimed and expected_outcome(sc, env)
        succeeded += int(claimed)
        verified += int(results[sc["name"]])

    return RunReport(
        stage="传统无状态 CLI",
        scenarios=len(SCENARIOS),
        succeeded=succeeded,
        verified=verified,
        agent_turns=turns,
        cli_calls=turns,
        auto_steps=0,
        total_output_bytes=total_bytes,
        total_output_tokens=total_tokens,
        avg_candidates_per_turn=float(len(ATOMIC_TOOLS)),
        per_task_search_spaces=per_task_spaces,
        errors_caught=errors_caught,
        false_positives=succeeded - verified,
        fixture_results=results,
    )


def run_task_aware(*, auto: bool = True, compact: bool = True, scenarios=SCENARIOS) -> tuple[RunReport, dict]:
    total_bytes = 0
    total_tokens = 0
    turns = 0
    cli_calls = 0
    auto_steps = 0
    succeeded = 0
    verified = 0
    candidates_seen: List[int] = []
    per_task_spaces: List[int] = []
    errors_caught = 0

    policy = {
        "preflight": "preflight",
        "config_missing": "sync_config",
        "port_conflict": "stop_stale",
        "ready_to_deploy": "deploy",
        "unhealthy_schema": "migrate",
        "unhealthy_crash": "rollback",
    }

    results = {}
    with tempfile.TemporaryDirectory(prefix="ta-compact-") as tmp:
        store = TaskStore(tmp)
        engine = build_engine(store, auto_advance=auto)
        engine.compact_output = compact
        state_key, acts_key, ok_key, gv_key, auto_key = (
            ("st", "acts", "ok", "gv", "auto") if compact else
            ("state", "available_actions", "done", "goal_verified", "auto_executed")
        )

        for idx, sc in enumerate(scenarios):
            tid = f"T-{idx:08d}"
            resp = engine.create(f"Deploy {sc['name']}", scenario=dict(sc), task_id=tid)
            s = compact_json(resp)
            total_bytes += len(s.encode("utf-8"))
            total_tokens += approx_tokens(s)
            cli_calls += 1
            turns += 1
            auto_steps += len(resp.get(auto_key) or [])
            path_branches: List[int] = []

            for _ in range(10):
                if resp[ok_key]:
                    break
                st = resp[state_key]
                acts = resp[acts_key]
                if policy.get(st) not in acts:
                    break
                candidates_seen.append(len(acts))
                path_branches.append(len(acts))
                if st in ("unhealthy_schema", "unhealthy_crash", "config_missing", "port_conflict"):
                    errors_caught += 1
                resp = engine.act(tid, policy[st])
                s = compact_json(resp)
                total_bytes += len(s.encode("utf-8"))
                total_tokens += approx_tokens(s)
                cli_calls += 1
                turns += 1
                auto_steps += len(resp.get(auto_key) or [])

            per_task_spaces.append(path_product(path_branches))
            claimed = resp[ok_key] and resp[gv_key]
            results[sc["name"]] = claimed and expected_outcome(sc, store.load(tid).scenario)
            succeeded += int(claimed)
            verified += int(results[sc["name"]])

        learn_report = engine.learn()

    avg_cands = sum(candidates_seen) / len(candidates_seen) if candidates_seen else 1.0
    rep = RunReport(
        stage=f"Task-Aware CLI（{'紧凑' if compact else '完整'} / {'自动' if auto else '逐步'}）",
        scenarios=len(scenarios),
        succeeded=succeeded,
        verified=verified,
        agent_turns=turns,
        cli_calls=cli_calls,
        auto_steps=auto_steps,
        total_output_bytes=total_bytes,
        total_output_tokens=total_tokens,
        avg_candidates_per_turn=avg_cands,
        per_task_search_spaces=per_task_spaces,
        errors_caught=errors_caught,
        false_positives=succeeded - verified,
        fixture_results=results,
    )
    return rep, learn_report


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline scripted benchmark. No model is called.")
    parser.add_argument("--json", action="store_true", help="Return all stages and fixture-level results as JSON")
    args = parser.parse_args()
    r_base = run_stateless_baseline()
    r_ta, learn_report = run_task_aware()

    reports = [r_base, run_task_aware(auto=False, compact=False)[0],
               run_task_aware(auto=False)[0], run_task_aware(compact=False)[0], r_ta]
    summary = compare_stages(reports)
    imp = summary["improvement_vs_baseline"]
    failed = any(r.verified != r.scenarios or r.false_positives for r in reports)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return int(failed)
    print("### Scripted offline benchmark (5 deploy scenarios, no model)\n")
    print(render_markdown_table(reports))
    print("\n### Improvement Summary (Task-Aware vs Stateless baseline)\n")
    print(f"- Output Tokens reduced: **{imp['token_reduction_pct']}%** ({r_base.total_output_tokens:,} → {r_ta.total_output_tokens:,})")
    print(f"- Output UTF-8 Bytes:    **{imp['bytes_reduction_pct']}%** ({r_base.total_output_bytes:,} → {r_ta.total_output_bytes:,})")
    print(f"- Agent Turns reduced:   **{imp['turn_reduction_pct']}%** ({r_base.agent_turns} → {r_ta.agent_turns})")
    print("- Path products are descriptive branch counts, not measured speedups.")
    print(f"- Paired fixtures: {imp['fixture_comparison']}")
    print(f"- Verify rate regression: **{imp['verify_rate_regression']}** (delta={imp['verify_rate_delta']})")
    print(f"- False pos regression:  **{imp['false_positive_regression']}** (delta={imp['false_positive_delta']})")
    print("\n### `task learn` Output (min_error_count=2, bytes_threshold=260)\n")
    print(json.dumps(learn_report, ensure_ascii=False, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
