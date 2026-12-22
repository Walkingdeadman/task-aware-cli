"""Metrics, trace analysis, and before/after benchmark reporting."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List


def approx_tokens(text_or_chars: str | int) -> int:
    """Rough tokenizer-independent estimate: ~3.5 chars/token for mixed JSON/ASCII,
    slightly denser for CJK characters."""
    if isinstance(text_or_chars, int):
        return max(1, round(text_or_chars / 3.5))
    cjk = sum(1 for c in text_or_chars if "\u4e00" <= c <= "\u9fff")
    other = len(text_or_chars) - cjk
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
    search_space_depth: int
    errors_caught: int = 0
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
    def search_space(self) -> int:
        return int(round(max(1.0, self.avg_candidates_per_turn) ** max(1, self.search_space_depth)))


def analyze_trace(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Turn raw trace events into actionable `task learn` optimization proposals.

    Proposals follow Propose -> Test -> Promote: humans/AI turn them into rules
    backed by regression fixtures before promoting.
    """
    transitions = Counter()
    failures = Counter()
    invalid_actions = Counter()
    bytes_by_state: Dict[str, List[int]] = defaultdict(list)
    branches_by_state: Dict[str, List[int]] = defaultdict(list)
    state_visits = Counter()

    for ev in events:
        op = ev.get("op")
        if op == "act":
            key = (ev.get("from", "?"), ev.get("action", "?"), ev.get("to", "?"))
            transitions[key] += 1
            state_visits[ev.get("from", "?")] += 1
            if ev.get("error_code"):
                failures[(ev.get("from", "?"), ev["error_code"])] += 1
        elif op == "reject":
            invalid_actions[(ev.get("state", "?"), ev.get("action", "?"))] += 1
        elif op in ("resp", "create"):
            st = ev.get("state", "?")
            if "bytes" in ev:
                bytes_by_state[st].append(int(ev["bytes"]))
            if "branch_count" in ev:
                branches_by_state[st].append(int(ev["branch_count"]))

    proposals: List[Dict[str, Any]] = []

    # 1. Single-branch states => candidate for auto_advance
    for st, counts in branches_by_state.items():
        if counts and max(counts) == 1 and len(counts) >= 2:
            proposals.append({
                "kind": "auto_advance",
                "state": st,
                "evidence": f"observed {len(counts)}x with exactly 1 valid action",
                "recommendation": f"Mark the sole action in '{st}' safe_auto=True to save 1 model turn.",
            })

    # 2. Repeated error codes => add proactive probe or recovery action
    for (st, err), cnt in failures.most_common():
        if cnt >= 1:
            proposals.append({
                "kind": "new_recovery_rule",
                "state": st,
                "error_code": err,
                "evidence": f"failed {cnt}x in state '{st}'",
                "recommendation": f"Add pre-check or deterministic recovery branch for '{err}' in '{st}'.",
            })

    # 3. Verbose responses => compress payload / switch to ID-only actions
    for st, sizes in bytes_by_state.items():
        avg_b = sum(sizes) / len(sizes)
        if avg_b > 260:
            proposals.append({
                "kind": "compact_output",
                "state": st,
                "evidence": f"avg payload {avg_b:.0f} bytes across {len(sizes)} calls",
                "recommendation": f"Trim redundant fields / descriptions in '{st}' (switch to id_only_actions).",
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
        "proposal_count": len(proposals),
        "proposals": proposals,
    }


def compare_stages(reports: List[RunReport]) -> Dict[str, Any]:
    if not reports:
        return {}
    base = reports[0]
    best = reports[-1]
    return {
        "stages": [
            {
                "stage": r.stage,
                "scenarios": r.scenarios,
                "success_rate": round(r.success_rate, 3),
                "verify_rate": round(r.verify_rate, 3),
                "agent_turns": r.agent_turns,
                "avg_turns": round(r.avg_turns, 2),
                "auto_steps": r.auto_steps,
                "output_bytes": r.total_output_bytes,
                "approx_tokens": r.total_output_tokens,
                "avg_tokens_per_task": round(r.avg_tokens_per_task, 1),
                "avg_candidates": round(r.avg_candidates_per_turn, 2),
                "search_space": r.search_space,
                "errors_caught": r.errors_caught,
            }
            for r in reports
        ],
        "improvement_vs_baseline": {
            "token_reduction_pct": round((1 - best.total_output_tokens / max(1, base.total_output_tokens)) * 100, 1),
            "bytes_reduction_pct": round((1 - best.total_output_bytes / max(1, base.total_output_bytes)) * 100, 1),
            "turn_reduction_pct": round((1 - best.agent_turns / max(1, base.agent_turns)) * 100, 1),
            "search_space_ratio": round(base.search_space / max(1, best.search_space), 1),
        },
    }


def render_markdown_table(reports: List[RunReport]) -> str:
    lines = [
        "| 阶段 | 成功率 | 验证通过率 | 总决策轮数 | 自动推进步数 | 总输出 Bytes | 估算 Tokens | 均值候选动作 | 理论搜索空间 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        lines.append(
            f"| {r.stage} | {r.success_rate*100:.0f}% | {r.verify_rate*100:.0f}% | "
            f"{r.agent_turns} | {r.auto_steps} | {r.total_output_bytes:,} | "
            f"{r.total_output_tokens:,} | {r.avg_candidates_per_turn:.2f} | {r.search_space:,} |"
        )
    return "\n".join(lines)
