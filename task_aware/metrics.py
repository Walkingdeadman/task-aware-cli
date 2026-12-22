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


_HUGE_FLOAT_THRESHOLD = 1e300
_HUGE_INT_THRESHOLD = 10**300


def _log10_positive(val: int | float) -> float:
    """Compute log10(val) for positive ints/floats without overflowing float."""
    if isinstance(val, int):
        bits = val.bit_length()
        if bits <= 1000:
            return math.log10(val)
        shift = bits - 53
        return math.log10(val >> shift) + shift * math.log10(2)
    return math.log10(val)


def _format_log10(log10_val: float, decimals: int = 2) -> str:
    exp = math.floor(log10_val)
    mantissa = 10.0 ** (log10_val - exp)
    if round(mantissa, decimals) >= 10.0:
        mantissa /= 10.0
        exp += 1
    return f"{mantissa:.{decimals}f}e+{exp}" if exp >= 0 else f"{mantissa:.{decimals}f}e{exp}"


def _safe_space_value(val: int | float) -> float | str:
    if isinstance(val, int):
        if val <= 0:
            return 0.0
        if val < _HUGE_INT_THRESHOLD:
            return round(float(val), 2)
        return _format_log10(_log10_positive(val), decimals=2)
    if not math.isfinite(val) or val >= _HUGE_FLOAT_THRESHOLD:
        if val > 0 and math.isfinite(val):
            return _format_log10(math.log10(val), decimals=2)
        return "inf" if val > 0 else "0.0"
    return round(val, 2)


def _safe_space_ratio_int(total: int, count: int) -> float | str:
    if total <= 0:
        return 0.0
    if total < _HUGE_INT_THRESHOLD * count:
        try:
            val = total / count
            if math.isfinite(val) and val < _HUGE_FLOAT_THRESHOLD:
                return round(val, 2)
        except OverflowError:
            pass
    return _format_log10(_log10_positive(total) - math.log10(count), decimals=2)


def _safe_pow_space(base: float, exp: float) -> float | str:
    try:
        val = base ** exp
        if math.isfinite(val) and val < _HUGE_FLOAT_THRESHOLD:
            return round(val, 2)
    except OverflowError:
        pass
    return _format_log10(exp * math.log10(base), decimals=2)


def _ratio_from_log10(num_log10: float, den_log10: float) -> float | str:
    diff = num_log10 - max(0.0, den_log10)
    if diff >= 300.0:
        return _format_log10(diff, decimals=1)
    if diff <= -300.0:
        return 0.0
    val = 10.0 ** diff
    if not math.isfinite(val) or val >= _HUGE_FLOAT_THRESHOLD:
        return _format_log10(diff, decimals=1)
    return round(val, 1)


def _safe_search_space_ratio(
    base_val: float | str,
    cand_val: float | str,
    base_log10: float,
    cand_log10: float,
) -> float | str:
    if isinstance(base_val, (int, float)) and isinstance(cand_val, (int, float)):
        try:
            ratio = base_val / max(1.0, cand_val)
            if math.isfinite(ratio) and ratio < _HUGE_FLOAT_THRESHOLD:
                return round(ratio, 1)
        except OverflowError:
            pass
    return _ratio_from_log10(base_log10, cand_log10)


def _reduction_pct(base_val: int, cand_val: int) -> float | None:
    if base_val == 0:
        return 0.0 if cand_val == 0 else None
    return round((1 - cand_val / base_val) * 100, 1)


def _as_tuple(val: Any, cast: Any) -> tuple[Any, ...] | None:
    if isinstance(val, (list, tuple)):
        return tuple(cast(x) for x in val)
    return None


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
    # Per-task actual products of branching factors along executed path (recommended).
    per_task_search_spaces: List[int] | None = None
    avg_actual_search_space: float | None = None
    errors_caught: int = 0
    false_positives: int = 0
    # distinguish legitimate negative outcomes (safe stop with gv=False)
    # from true verification regressions.
    expected_negatives: int = 0
    correctly_blocked: int = 0
    notes: List[str] = field(default_factory=list)
    # Stable fixture ID -> independently checked correct outcome (including safe stops).
    fixture_results: Dict[str, bool] = field(default_factory=dict)

    def __post_init__(self) -> None:
        int_fields = (
            "scenarios",
            "succeeded",
            "verified",
            "agent_turns",
            "cli_calls",
            "auto_steps",
            "total_output_bytes",
            "total_output_tokens",
            "errors_caught",
            "false_positives",
            "expected_negatives",
            "correctly_blocked",
        )
        for name in int_fields:
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {val!r}")
        if self.per_task_search_spaces is not None:
            for val in self.per_task_search_spaces:
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    raise ValueError(f"per_task_search_spaces entries must be non-negative integers, got {val!r}")
        if self.expected_negatives > 0 and self.verified + self.correctly_blocked > self.scenarios:
            raise ValueError(
                f"verified ({self.verified}) + correctly_blocked ({self.correctly_blocked}) "
                f"exceeds scenarios ({self.scenarios})"
            )

    @property
    def success_rate(self) -> float:
        return self.succeeded / self.scenarios if self.scenarios else 0.0

    @property
    def verify_rate(self) -> float:
        return self.verified / self.scenarios if self.scenarios else 0.0

    @property
    def correct_outcomes(self) -> int:
        return self.verified + self.correctly_blocked

    @property
    def verification_accuracy(self) -> float:
        if not self.scenarios:
            return 0.0
        if self.expected_negatives > 0:
            return self.correct_outcomes / self.scenarios
        return self.verify_rate

    @property
    def avg_turns(self) -> float:
        return self.agent_turns / self.scenarios if self.scenarios else 0.0

    @property
    def avg_tokens_per_task(self) -> float:
        return self.total_output_tokens / self.scenarios if self.scenarios else 0.0

    def _log10_mean_space(self) -> float:
        if self.per_task_search_spaces:
            total = sum(self.per_task_search_spaces)
            if total <= 0:
                return 0.0
            return _log10_positive(total) - math.log10(len(self.per_task_search_spaces))
        if self.avg_actual_search_space is not None:
            return math.log10(max(1.0, self.avg_actual_search_space))
        return max(1.0, self.avg_turns) * math.log10(max(1.0, self.avg_candidates_per_turn))

    def _log10_median_space(self) -> float:
        if self.per_task_search_spaces:
            vals = sorted(self.per_task_search_spaces)
            mid = len(vals) // 2
            if len(vals) % 2 == 1:
                return _log10_positive(vals[mid]) if vals[mid] > 0 else 0.0
            total = vals[mid - 1] + vals[mid]
            if total <= 0:
                return 0.0
            return _log10_positive(total) - math.log10(2)
        return self._log10_mean_space()

    @property
    def search_space(self) -> float | str:
        if self.per_task_search_spaces:
            return _safe_space_ratio_int(sum(self.per_task_search_spaces), len(self.per_task_search_spaces))
        if self.avg_actual_search_space is not None:
            return _safe_space_value(max(1.0, self.avg_actual_search_space))
        return _safe_pow_space(max(1.0, self.avg_candidates_per_turn), max(1.0, self.avg_turns))

    @property
    def median_search_space(self) -> float | str:
        if self.per_task_search_spaces:
            vals = sorted(self.per_task_search_spaces)
            mid = len(vals) // 2
            if len(vals) % 2 == 1:
                return _safe_space_value(vals[mid])
            return _safe_space_ratio_int(vals[mid - 1] + vals[mid], 2)
        return self.search_space


def analyze_trace(
    events: List[Dict[str, Any]],
    min_error_count: int = 2,
    bytes_threshold: int = 260,
) -> Dict[str, Any]:
    """Turn raw trace events into actionable `task learn` optimization proposals.

    Proposals follow Propose -> Test -> Promote: humans/AI turn them into rules
    backed by regression fixtures before promoting.
    """
    transitions = Counter()
    failures = Counter()
    invalid_actions = Counter()
    bytes_by_state: Dict[str, List[int]] = defaultdict(list)
    branches_by_state: Dict[str, List[int]] = defaultdict(list)
    side_effects_by_state: Dict[str, set[str]] = defaultdict(set)
    idempotent_by_state: Dict[str, List[bool]] = defaultdict(list)
    obs_auto_by_state: Dict[str, List[bool]] = defaultdict(list)
    cost_classes_by_state: Dict[str, set[str]] = defaultdict(set)
    explicit_gates_by_state: Dict[str, bool] = defaultdict(bool)
    action_ids_by_state: Dict[str, set[tuple[str, ...] | None]] = defaultdict(set)
    meta_sigs_by_state: Dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    meta_missing_by_state: Dict[str, bool] = defaultdict(bool)
    facts_bytes_by_state: Dict[str, List[int]] = defaultdict(list)
    stalled_states = Counter()
    auto_loops = Counter()
    unverified_effects = 0
    dry_run_count = 0

    for ev in events:
        op = ev.get("op")
        if op == "dry_run":
            dry_run_count += 1
        elif op == "act":
            key = (ev.get("from", "?"), ev.get("action", "?"), ev.get("to", "?"))
            transitions[key] += 1
            if ev.get("effect_delivered") and not ev.get("goal_verified"):
                unverified_effects += 1
            if ev.get("auto") and ev.get("from") == ev.get("to") and not ev.get("progressed"):
                auto_loops[(ev.get("from", "?"), ev.get("action", "?"))] += 1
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
            if op in ("verify", "discover") and ev.get("error_code"):
                failures[(st, ev["error_code"])] += 1
            se_tuple = _as_tuple(ev.get("next_side_effects"), str)
            idem_tuple = _as_tuple(ev.get("next_idempotent"), bool)
            ae_tuple = _as_tuple(ev.get("next_auto_eligible"), bool)
            cc_tuple = _as_tuple(ev.get("next_cost_classes"), str)
            gate_tuple = _as_tuple(ev.get("next_explicit_gates"), bool)
            aid_tuple = _as_tuple(ev.get("next_action_ids"), str)
            for se in se_tuple or ():
                side_effects_by_state[st].add(se)
            for idem in idem_tuple or ():
                idempotent_by_state[st].append(idem)
            for cc in cc_tuple or ():
                cost_classes_by_state[st].add(cc)
            if gate_tuple and any(gate_tuple):
                explicit_gates_by_state[st] = True
            if "next_action_ids" in ev:
                action_ids_by_state[st].add(aid_tuple)
            if "branch_count" in ev:
                bc = int(ev["branch_count"])
                branches_by_state[st].append(bc)
                if bc > 0 and (not se_tuple or len(se_tuple) != bc):
                    meta_missing_by_state[st] = True
                if aid_tuple is not None and bc > 0 and len(aid_tuple) != bc:
                    meta_missing_by_state[st] = True
                obs_auto_by_state[st].append(bool(ae_tuple) and len(ae_tuple) == bc and all(ae_tuple))
                meta_sigs_by_state[st].add((
                    se_tuple if se_tuple else None,
                    idem_tuple,
                    ae_tuple,
                    cc_tuple,
                    gate_tuple,
                    aid_tuple if aid_tuple else None,
                ))
            if "facts_bytes" in ev:
                facts_bytes_by_state[st].append(int(ev["facts_bytes"]))
            if ev.get("auto_stop_reason") in ("no_progress_cycle", "budget_exhausted"):
                stalled_states[(st, ev["auto_stop_reason"])] += 1

    proposals: List[Dict[str, Any]] = []

    # 1. Single-branch states => skip already-auto or stalled states; distinguish side effects!
    stalled_state_names = {st for (st, _reason) in stalled_states}
    for st, counts in branches_by_state.items():
        if counts and max(counts) == 1 and len(counts) >= 2:
            if st in stalled_state_names:
                continue
            ses = side_effects_by_state.get(st, set())
            idems = idempotent_by_state.get(st, [])
            ccs = cost_classes_by_state.get(st, set())
            obs_auto = obs_auto_by_state.get(st, [])
            meta_missing = meta_missing_by_state.get(st, False)
            meta_changed = len(meta_sigs_by_state.get(st, set())) > 1 or len(action_ids_by_state.get(st, set())) > 1
            if "destructive" in ses:
                proposals.append({
                    "kind": "require_explicit_decision",
                    "state": st,
                    "side_effect": "destructive",
                    "evidence": f"observed {len(counts)}x with 1 destructive action",
                    "recommendation": f"Keep '{st}' manual (never auto_advance destructive actions).",
                })
            elif "vision" in ccs or explicit_gates_by_state.get(st, False):
                proposals.append({
                    "kind": "review_decision_gate",
                    "state": st,
                    "cost_class": ",".join(sorted(ccs)) or "vision",
                    "evidence": f"observed {len(counts)}x with 1 gated/vision action",
                    "recommendation": f"Keep '{st}' behind an explicit decision gate (read-only does not mean free to auto-advance).",
                })
            elif obs_auto and all(obs_auto) and not meta_missing and not meta_changed:
                continue
            elif meta_missing or meta_changed:
                reason = "changed" if meta_changed else "missing/incomplete"
                proposals.append({
                    "kind": "require_explicit_decision",
                    "state": st,
                    "side_effect": ",".join(sorted(ses)) or "unknown",
                    "evidence": f"observed {len(counts)}x with {reason} action metadata",
                    "recommendation": f"Keep '{st}' manual until action metadata is complete and consistent across observations.",
                })
            elif ses == {"read"}:
                proposals.append({
                    "kind": "auto_advance",
                    "state": st,
                    "side_effect": "read",
                    "evidence": f"observed {len(counts)}x with 1 read-only action",
                    "recommendation": f"Mark the sole read-only action in '{st}' safe_auto=True.",
                })
            elif ses == {"write"} and idems and all(idems):
                proposals.append({
                    "kind": "review_auto_advance",
                    "state": st,
                    "side_effect": "write(idempotent)",
                    "evidence": f"observed {len(counts)}x with 1 idempotent write action",
                    "recommendation": f"Verify rollback safety before setting safe_auto=True in '{st}'.",
                })
            else:
                proposals.append({
                    "kind": "require_explicit_decision",
                    "state": st,
                    "side_effect": ",".join(sorted(ses)) or "unknown",
                    "evidence": f"observed {len(counts)}x with 1 non-idempotent/unknown action",
                    "recommendation": f"Keep '{st}' manual unless idempotency and safety are verified.",
                })

    # 2. Auto-advance self-loops & multi-state no-progress cycles => guard transition
    for (st, act), cnt in auto_loops.most_common():
        proposals.append({
            "kind": "auto_loop_guard",
            "state": st,
            "action": act,
            "evidence": f"auto action '{act}' stayed in '{st}' {cnt}x",
            "recommendation": f"Ensure '{act}' advances state, returns an error_code, or disables safe_auto.",
        })
    for (st, reason), cnt in stalled_states.most_common():
        proposals.append({
            "kind": "auto_loop_guard",
            "state": st,
            "reason": reason,
            "evidence": f"auto chain stopped in '{st}' ({reason}) {cnt}x",
            "recommendation": f"Wait for external state change or pass a progress_key before auto-advancing '{st}'.",
        })

    # 3. Repeated error codes => add proactive probe or recovery action
    for (st, err), cnt in failures.most_common():
        if cnt >= min_error_count:
            proposals.append({
                "kind": "new_recovery_rule",
                "state": st,
                "error_code": err,
                "evidence": f"failed {cnt}x in state '{st}' (threshold={min_error_count})",
                "recommendation": f"Add pre-check or deterministic recovery branch for '{err}' in '{st}'.",
            })

    # 4. Verbose responses => compress payload (tunable UTF-8 bytes guideline)
    for st, sizes in bytes_by_state.items():
        avg_b = sum(sizes) / len(sizes)
        if avg_b > bytes_threshold:
            proposals.append({
                "kind": "compact_output",
                "state": st,
                "evidence": f"avg {avg_b:.0f} UTF-8 bytes across {len(sizes)} calls (threshold={bytes_threshold})",
                "recommendation": f"Trim redundant fields / descriptions in '{st}' or drop verbose facts.",
            })

    # 5. Invalid action attempts => tighten description or state guard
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
        "unverified_effects": unverified_effects,
        "dry_run_count": dry_run_count,
        "auto_loop_count": sum(auto_loops.values()),
        "max_facts_bytes": max((max(v) for v in facts_bytes_by_state.values() if v), default=0),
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
    # Exact cross-multiplied comparison avoids rounding away small regressions (e.g. 5000 -> 4999).
    if base.scenarios > 0 and candidate.scenarios > 0:
        verify_regressed = candidate.verified * base.scenarios < base.verified * candidate.scenarios
        verify_delta: float | None = round(
            (candidate.verified / candidate.scenarios) - (base.verified / base.scenarios), 6
        )
        base_ok = base.correct_outcomes if base.expected_negatives > 0 else base.verified
        cand_ok = candidate.correct_outcomes if candidate.expected_negatives > 0 else candidate.verified
        accuracy_regressed = cand_ok * base.scenarios < base_ok * candidate.scenarios
        accuracy_delta: float | None = round(
            (cand_ok / candidate.scenarios) - (base_ok / base.scenarios), 6
        )
    else:
        verify_regressed = False
        verify_delta = None
        accuracy_regressed = False
        accuracy_delta = None
    fp_delta = candidate.false_positives - base.false_positives
    old, new = base.fixture_results, candidate.fixture_results
    common = old.keys() & new.keys()
    lost = sorted(k for k in common if old[k] and not new[k])
    gained = sorted(k for k in common if not old[k] and new[k])
    missing = sorted(old.keys() - new.keys())
    added = sorted(new.keys() - old.keys())
    paired = bool(old or new)
    incomplete = paired and (len(old) != base.scenarios or len(new) != candidate.scenarios)
    return {
        "stages": [
            {
                "stage": r.stage,
                "scenarios": r.scenarios,
                "success_rate": round(r.success_rate, 3),
                "verify_rate": round(r.verify_rate, 3),
                "verification_accuracy": round(r.verification_accuracy, 3),
                "expected_negatives": r.expected_negatives,
                "correctly_blocked": r.correctly_blocked,
                "false_positives": r.false_positives,
                "agent_turns": r.agent_turns,
                "avg_turns": round(r.avg_turns, 2),
                "auto_steps": r.auto_steps,
                "output_bytes": r.total_output_bytes,
                "approx_tokens": r.total_output_tokens,
                "avg_tokens_per_task": round(r.avg_tokens_per_task, 1),
                "avg_candidates": round(r.avg_candidates_per_turn, 2),
                "mean_path_space": r.search_space,
                "median_path_space": r.median_search_space,
                "errors_caught": r.errors_caught,
                "fixture_results": r.fixture_results,
            }
            for r in reports
        ],
        "improvement_vs_baseline": {
            "token_reduction_pct": _reduction_pct(base.total_output_tokens, candidate.total_output_tokens),
            "bytes_reduction_pct": _reduction_pct(base.total_output_bytes, candidate.total_output_bytes),
            "turn_reduction_pct": _reduction_pct(base.agent_turns, candidate.agent_turns),
            "median_search_space_ratio": _safe_search_space_ratio(
                base.median_search_space,
                candidate.median_search_space,
                base._log10_median_space(),
                candidate._log10_median_space(),
            ),
            "mean_search_space_ratio": _safe_search_space_ratio(
                base.search_space,
                candidate.search_space,
                base._log10_mean_space(),
                candidate._log10_mean_space(),
            ),
            "verify_rate_delta": verify_delta,
            "verify_rate_regression": verify_regressed,
            "accuracy_delta": accuracy_delta,
            "accuracy_regression": accuracy_regressed,
            "false_positive_delta": fp_delta,
            "false_positive_regression": fp_delta > 0,
            "fixture_comparison": {
                "enabled": paired, "incomplete": incomplete,
                "lost": lost, "gained": gained, "missing": missing, "added": added,
            },
            "fixture_regression": bool(lost or missing or incomplete),
        },
    }


def _fmt_space(val: float | str) -> str:
    if isinstance(val, str):
        return val
    return f"{val:,.0f}" if val >= 100 else f"{val:.2f}"


def render_markdown_table(reports: List[RunReport]) -> str:
    lines = [
        "| 阶段 | 成功率 | 验证率 | 决策轮数 (均值) | 自动步数 | UTF-8 Bytes | 估算 Tokens | 均值候选 | 路径空间 (中位/均值) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        lines.append(
            f"| {r.stage} | {r.success_rate*100:.0f}% | {r.verify_rate*100:.0f}% | "
            f"{r.agent_turns} ({r.avg_turns:.1f}) | {r.auto_steps} | {r.total_output_bytes:,} | "
            f"{r.total_output_tokens:,} | {r.avg_candidates_per_turn:.2f} | "
            f"{_fmt_space(r.median_search_space)} / {_fmt_space(r.search_space)} |"
        )
    return "\n".join(lines)


def path_product(branch_counts: List[int]) -> int:
    """Actual decision-path search space product: Π branch_count_i."""
    if not branch_counts:
        return 1
    return int(math.prod(max(1, c) for c in branch_counts))
