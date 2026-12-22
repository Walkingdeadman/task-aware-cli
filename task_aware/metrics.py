"""Metrics, trace analysis, and before/after benchmark reporting."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List


def approx_tokens(text_or_bytes: str | int) -> int:
    """Rough tokenizer-independent estimate for JSON/text control-plane payloads.

    NOTE: Does NOT cover screenshot/image/audio tokens in multimodal workflows.
    """
    if isinstance(text_or_bytes, int):
        return max(1, round(text_or_bytes / 3.8))
    cjk = sum(1 for c in text_or_bytes if "\u4e00" <= c <= "\u9fff")
    other = len(text_or_bytes) - cjk
    return max(1, round(cjk / 1.4 + other / 3.8))


@dataclass
class RunReport:
    stage: str
    scenarios: int
    succeeded: int
    verified: int
    agent_turns: int
    cli_calls: int
    auto_steps: int
    total_output_bytes: int
    total_output_tokens: int
    avg_candidates_per_turn: float
    # Per-task actual product of branching factors along executed path (optional).
    # Falls back to avg_candidates_per_turn ** avg_turns when not supplied.
    avg_actual_search_space: float | None = None
    errors_caught: int = 0
    false_positives: int = 0
    notes: List[str] = field(default_factory=list)

    @property
    def success_rate(self) -> float:
        return self.succeeded / self.scenarios if self.scenarios else 0.0

    @property
    def verify_rate(self) -> float:
        return self.verified / self.scenarios if self.scenarios else 0.0

    @property
    def avg_turns(self) -> float:
        return self.agent_turns / self.scenarios if self.scenarios else 0.0

    @property
    def avg_tokens_per_task(self) -> float:
        return self.total_output_tokens / self.scenarios if self.scenarios else 0.0

    @property
    def search_space(self) -> float:
        if self.avg_actual_search_space is not None:
            return round(max(1.0, self.avg_actual_search_space), 2)
        return round(max(1.0, self.avg_candidates_per_turn) ** max(1.0, self.avg_turns), 2)


def analyze_trace(
    events: List[Dict[str, Any]],
    min_error_count: int = 2,
    bytes_threshold: int = 260,
) -> Dict[str, Any]:
    """Turn raw trace events into actionable `task learn` optimization proposals.

    Proposals follow Propose -> Test -> Promote: humans/AI turn them into rules
    backed by regression fixtures before promoting.

    Args:
        min_error_count: minimum occurrences of `(state, error_code)` before proposing a rule.
        bytes_threshold: tunable guideline (UTF-8 bytes) for flagging verbose responses.
    """
    transitions = Counter()
    failures = Counter()
    invalid_actions = Counter()
    bytes_by_state: Dict[str, List[int]] = defaultdict(list)
    branches_by_state: Dict[str, List[int]] = defaultdict(list)
    side_effects_by_state: Dict[str, set[str]] = defaultdict(set)

    for ev in events:
        op = ev.get("op")
        if op == "act":
            key = (ev.get("from", "?"), ev.get("action", "?"), ev.get("to", "?"))
            transitions[key] += 1
            if ev.get("error_code"):
                failures[(ev.get("from", "?"), ev["error_code"])] += 1
        elif op == "reject":
            st = ev.get("state", "?")
            invalid_actions[(st, ev.get("action", "?"))] += 1
            if "bytes" in ev:
                bytes_by_state[st].append(int(ev["bytes"]))
        elif op in ("resp", "create", "status", "actions", "verify", "resume", "discover"):
            st = ev.get("state", "?")
            if "bytes" in ev:
                bytes_by_state[st].append(int(ev["bytes"]))
            if "branch_count" in ev:
                branches_by_state[st].append(int(ev["branch_count"]))
            for se in ev.get("next_side_effects") or []:
                side_effects_by_state[st].add(str(se))

    proposals: List[Dict[str, Any]] = []

    # 1. Single-branch states => distinguish read-only vs side-effect/destructive!
    for st, counts in branches_by_state.items():
        if counts and max(counts) == 1 and len(counts) >= 2:
            ses = side_effects_by_state.get(st, set())
            if "destructive" in ses:
                proposals.append({
                    "kind": "require_explicit_decision",
                    "state": st,
                    "side_effect": "destructive",
                    "evidence": f"observed {len(counts)}x with 1 destructive action",
                    "recommendation": f"Keep '{st}' manual (never auto_advance destructive actions).",
                })
            elif ses == {"read"}:
                proposals.append({
                    "kind": "auto_advance",
                    "state": st,
                    "side_effect": "read",
                    "evidence": f"observed {len(counts)}x with 1 read-only action",
                    "recommendation": f"Mark the sole read-only action in '{st}' safe_auto=True.",
                })
            else:
                proposals.append({
                    "kind": "review_auto_advance",
                    "state": st,
                    "side_effect": ",".join(sorted(ses)) or "unknown",
                    "evidence": f"observed {len(counts)}x with 1 action (non-read side effect)",
                    "recommendation": f"Verify idempotency & rollback safety before setting safe_auto=True in '{st}'.",
                })

    # 2. Repeated error codes => add proactive probe or recovery action
    for (st, err), cnt in failures.most_common():
        if cnt >= min_error_count:
            proposals.append({
                "kind": "new_recovery_rule",
                "state": st,
                "error_code": err,
                "evidence": f"failed {cnt}x in state '{st}' (threshold={min_error_count})",
                "recommendation": f"Add pre-check or deterministic recovery branch for '{err}' in '{st}'.",
            })

    # 3. Verbose responses => compress payload (tunable UTF-8 bytes guideline)
    for st, sizes in bytes_by_state.items():
        avg_b = sum(sizes) / len(sizes)
        if avg_b > bytes_threshold:
            proposals.append({
                "kind": "compact_output",
                "state": st,
                "evidence": f"avg {avg_b:.0f} UTF-8 bytes across {len(sizes)} calls (threshold={bytes_threshold})",
                "recommendation": f"Trim redundant fields / descriptions in '{st}' or drop verbose facts.",
            })

    # 4. Invalid action attempts => tighten description or state guard
    for (st, act), cnt in invalid_actions.most_common():
        proposals.append({
            "kind": "guard_invalid_action",
            "state": st,
            "action": act,
            "evidence": f"rejected {cnt}x in '{st}'",
            "recommendation": f"Clarify state transition contract so agent does not emit '{act}' in '{st}'.",
        })

    return {
        "events_analyzed": len(events),
        "unique_transitions": len(transitions),
        "min_error_count": min_error_count,
        "bytes_threshold": bytes_threshold,
        "proposal_count": len(proposals),
        "proposals": proposals,
    }


def compare_stages(reports: List[RunReport]) -> Dict[str, Any]:
    if not reports:
        return {}
    base = reports[0]
    candidate = reports[-1]
    verify_delta = round(candidate.verify_rate - base.verify_rate, 3)
    return {
        "stages": [
            {
                "stage": r.stage,
                "scenarios": r.scenarios,
                "success_rate": round(r.success_rate, 3),
                "verify_rate": round(r.verify_rate, 3),
                "false_positives": r.false_positives,
                "agent_turns": r.agent_turns,
                "avg_turns": round(r.avg_turns, 2),
                "auto_steps": r.auto_steps,
                "output_bytes": r.total_output_bytes,
                "approx_tokens": r.total_output_tokens,
                "avg_tokens_per_task": round(r.avg_tokens_per_task, 1),
                "avg_candidates": round(r.avg_candidates_per_turn, 2),
                "actual_search_space": r.search_space,
                "errors_caught": r.errors_caught,
            }
            for r in reports
        ],
        "improvement_vs_baseline": {
            "token_reduction_pct": round((1 - candidate.total_output_tokens / max(1, base.total_output_tokens)) * 100, 1),
            "bytes_reduction_pct": round((1 - candidate.total_output_bytes / max(1, base.total_output_bytes)) * 100, 1),
            "turn_reduction_pct": round((1 - candidate.agent_turns / max(1, base.agent_turns)) * 100, 1),
            "search_space_ratio": round(base.search_space / max(1, candidate.search_space), 1),
            "verify_rate_delta": verify_delta,
            "verify_rate_regression": verify_delta < 0,
        },
    }


def render_markdown_table(reports: List[RunReport]) -> str:
    lines = [
        "| 阶段 | 成功率 | 验证通过率 | 决策轮数 (均值) | 自动步数 | UTF-8 Bytes | 估算 Tokens | 均值候选 | 实测路径空间 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        space_str = f"{r.search_space:,.0f}" if r.search_space >= 100 else f"{r.search_space:.2f}"
        lines.append(
            f"| {r.stage} | {r.success_rate*100:.0f}% | {r.verify_rate*100:.0f}% | "
            f"{r.agent_turns} ({r.avg_turns:.1f}) | {r.auto_steps} | {r.total_output_bytes:,} | "
            f"{r.total_output_tokens:,} | {r.avg_candidates_per_turn:.2f} | {space_str} |"
        )
    return "\n".join(lines)


def path_product(branch_counts: List[int]) -> int:
    """Actual decision-path search space product: Π branch_count_i."""
    if not branch_counts:
        return 1
    return int(math.prod(max(1, c) for c in branch_counts))
