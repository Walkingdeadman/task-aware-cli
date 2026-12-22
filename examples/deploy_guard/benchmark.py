#!/usr/bin/env python3
"""Reproducible before/after benchmark: Stateless CLI vs Compact Task-Aware CLI.

Directly skips the bloated verbose-JSON intermediate stage (v1), preserves `ed`/`gv`
in compact output, keeps destructive actions (`stop_stale`, `rollback`) manual, and
measures actual UTF-8 bytes and actual per-path search space product.
"""

from __future__ import annotations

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


def run_stateless_baseline() -> RunReport:
    """Simulate a competent agent using the 12-command stateless atomic CLI."""
    total_bytes = 0
    total_tokens = 0
    turns = 0
    succeeded = 0
    verified = 0
    errors_caught = 0
    per_task_spaces: List[int] = []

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
        if "200 OK" in last:
            succeeded += 1
            verified += 1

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
    )


def run_task_aware() -> tuple[RunReport, dict]:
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

    with tempfile.TemporaryDirectory(prefix="ta-compact-") as tmp:
        store = TaskStore(tmp)
        engine = build_engine(store, auto_advance=True)

        for sc in SCENARIOS:
            resp = engine.create(f"Deploy {sc['name']}", scenario=dict(sc))
            s = compact_json(resp)
            total_bytes += len(s.encode("utf-8"))
            total_tokens += approx_tokens(s)
            cli_calls += 1
            turns += 1
            auto_steps += len(resp.get("auto") or [])
            path_branches: List[int] = []

            for _ in range(10):
                if resp.get("ok"):
                    break
                st = resp["st"]
                acts = resp.get("acts", [])
                candidates_seen.append(len(acts))
                path_branches.append(len(acts))
                if st in ("unhealthy_schema", "unhealthy_crash", "config_missing", "port_conflict"):
                    errors_caught += 1
                resp = engine.act(resp["id"], policy[st])
                s = compact_json(resp)
                total_bytes += len(s.encode("utf-8"))
                total_tokens += approx_tokens(s)
                cli_calls += 1
                turns += 1
                auto_steps += len(resp.get("auto") or [])

            per_task_spaces.append(path_product(path_branches))
            if resp.get("ok") and resp.get("gv"):
                succeeded += 1
                verified += 1

        learn_report = engine.learn()

    avg_cands = sum(candidates_seen) / len(candidates_seen) if candidates_seen else 1.0
    rep = RunReport(
        stage="Task-Aware CLI（紧凑契约 + ed/gv）",
        scenarios=len(SCENARIOS),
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
    )
    return rep, learn_report


def main() -> int:
    r_base = run_stateless_baseline()
    r_ta, learn_report = run_task_aware()

    reports = [r_base, r_ta]
    print("### Before / After Benchmark (5 deterministic deploy scenarios)\n")
    print(render_markdown_table(reports))
    print("\n### Improvement Summary (Task-Aware vs Stateless baseline)\n")
    summary = compare_stages(reports)
    imp = summary["improvement_vs_baseline"]
    print(f"- Output Tokens reduced: **{imp['token_reduction_pct']}%** ({r_base.total_output_tokens:,} → {r_ta.total_output_tokens:,})")
    print(f"- Output UTF-8 Bytes:    **{imp['bytes_reduction_pct']}%** ({r_base.total_output_bytes:,} → {r_ta.total_output_bytes:,})")
    print(f"- Agent Turns reduced:   **{imp['turn_reduction_pct']}%** ({r_base.agent_turns} → {r_ta.agent_turns})")
    print(f"- Median path space:     **{imp['median_search_space_ratio']:,}×** ({r_base.median_search_space:,.0f} → {r_ta.median_search_space:.2f})")
    print(f"- Mean path space:       **{imp['mean_search_space_ratio']:,}×** ({r_base.search_space:,.1f} → {r_ta.search_space:.2f})")
    print(f"- Verify rate regression: **{imp['verify_rate_regression']}** (delta={imp['verify_rate_delta']})")
    print(f"- False pos regression:  **{imp['false_positive_regression']}** (delta={imp['false_positive_delta']})")
    print("\n### `task learn` Output (min_error_count=2, bytes_threshold=260)\n")
    print(json.dumps(learn_report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
