#!/usr/bin/env python3
"""Reference response-budget, redaction, tail-reading, and visual-cost adapters.

Pure Python standard library — zero external dependencies.
Demonstrates keeping control-plane payloads compact without hiding tail spikes,
leaking sensitive markers, losing recovery facts, or conflating visual cost with
UTF-8 text bytes.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult, approx_tokens, compact_json
from task_aware.core import utf8_bytes


DEFAULT_REDACTION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"DEMO_SECRET_[A-Z0-9_]+"),
    re.compile(r"DEMO_TOKEN_[A-Z0-9_]+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)\b(token|secret|password|api_key)\s*[=:]\s*([^\s,;\"'}]+)"),
)


def redact_text(
    text: str,
    *,
    patterns: Sequence[re.Pattern[str]] = DEFAULT_REDACTION_PATTERNS,
    marker: str = "[REDACTED]",
) -> Tuple[str, int]:
    """Redact matching synthetic secret patterns from text and return (text, count)."""
    out = text
    total = 0
    for pat in patterns:
        if pat.groups >= 2:
            def _repl(match: re.Match[str]) -> str:
                return f"{match.group(1)}={marker}"
            out, count = pat.subn(_repl, out)
        else:
            out, count = pat.subn(marker, out)
        total += count
    return out, total


def redact_value(
    value: Any,
    *,
    patterns: Sequence[re.Pattern[str]] = DEFAULT_REDACTION_PATTERNS,
    marker: str = "[REDACTED]",
) -> Tuple[Any, int]:
    """Recursively redact strings inside JSON-like structures without mutating input."""
    if isinstance(value, str):
        return redact_text(value, patterns=patterns, marker=marker)
    if isinstance(value, list):
        items = []
        total = 0
        for item in value:
            cleaned, count = redact_value(item, patterns=patterns, marker=marker)
            items.append(cleaned)
            total += count
        return items, total
    if isinstance(value, tuple):
        items = []
        total = 0
        for item in value:
            cleaned, count = redact_value(item, patterns=patterns, marker=marker)
            items.append(cleaned)
            total += count
        return tuple(items), total
    if isinstance(value, dict):
        cleaned_dict: Dict[Any, Any] = {}
        total = 0
        for key, item in value.items():
            cleaned, count = redact_value(item, patterns=patterns, marker=marker)
            cleaned_dict[key] = cleaned
            total += count
        return cleaned_dict, total
    return value, 0


def find_leaked_markers(obj: Any, markers: Sequence[str]) -> List[str]:
    """Return any markers still present in the serialized form of obj."""
    blob = obj if isinstance(obj, str) else compact_json(obj)
    return [m for m in markers if m in blob]


def sanitize_error_bundle(
    *,
    error_summary: str,
    stdout_view: Dict[str, Any],
    trace_events: List[Dict[str, Any]],
    learn_report: Dict[str, Any],
    patterns: Sequence[re.Pattern[str]] = DEFAULT_REDACTION_PATTERNS,
    marker: str = "[REDACTED]",
) -> Dict[str, Any]:
    """Apply one redaction policy consistently across all operator-facing surfaces."""
    err_clean, c1 = redact_text(error_summary, patterns=patterns, marker=marker)
    stdout_clean, c2 = redact_value(stdout_view, patterns=patterns, marker=marker)
    trace_clean, c3 = redact_value(trace_events, patterns=patterns, marker=marker)
    learn_clean, c4 = redact_value(learn_report, patterns=patterns, marker=marker)
    return {
        "error_summary": err_clean,
        "stdout_view": stdout_clean,
        "trace_events": trace_clean,
        "learn_report": learn_clean,
        "redacted_count": c1 + c2 + c3 + c4,
    }


def _nearest_rank_percentile(sorted_vals: Sequence[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(pct / 100.0 * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def summarize_payload_sizes(sizes: Sequence[int], *, budget: int = 260) -> Dict[str, Any]:
    """Summarize payload sizes or latencies without letting the mean hide tail spikes."""
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
        raise ValueError(f"budget must be a non-negative integer, got {budget!r}")
    for val in sizes:
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"sizes entries must be non-negative integers, got {val!r}")
    if not sizes:
        return {
            "count": 0,
            "total": 0,
            "mean": 0.0,
            "median": 0.0,
            "p95": 0,
            "p99": 0,
            "max": 0,
            "budget": budget,
            "over_budget_count": 0,
            "over_budget_rate": 0.0,
        }
    vals = sorted(sizes)
    n = len(vals)
    mid = n // 2
    median = float(vals[mid]) if n % 2 == 1 else (vals[mid - 1] + vals[mid]) / 2.0
    over = sum(1 for v in vals if v > budget)
    total = sum(vals)
    return {
        "count": n,
        "total": total,
        "mean": round(total / n, 2),
        "median": round(median, 2),
        "p95": _nearest_rank_percentile(vals, 95.0),
        "p99": _nearest_rank_percentile(vals, 99.0),
        "max": vals[-1],
        "budget": budget,
        "over_budget_count": over,
        "over_budget_rate": round(over / n, 4),
    }


def measure_payload_budget(
    obj: Any,
    *,
    tokenizer: Optional[Callable[[str], int]] = None,
) -> Dict[str, Any]:
    """Measure exact serialized UTF-8 bytes and separate estimated vs measured tokens."""
    serialized = compact_json(obj)
    escaped_ascii = json.dumps(obj, ensure_ascii=True, separators=(",", ":"))
    measured: Optional[int] = None
    source = "unavailable"
    if tokenizer is not None:
        count = tokenizer(serialized)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"tokenizer must return a non-negative integer, got {count!r}")
        measured = count
        source = "custom_tokenizer"
    return {
        "serialized": serialized,
        "char_len": len(serialized),
        "utf8_bytes": len(serialized.encode("utf-8")),
        "escaped_ascii_bytes": len(escaped_ascii.encode("utf-8")),
        "approx_tokens": approx_tokens(serialized),
        "measured_tokens": measured,
        "measured_tokens_source": source,
    }


def run_bounded_history_recovery(
    *,
    history_limit: Optional[int] = 8,
    total_reads: int = 10,
    doc_id: str = "DOC-001",
) -> Dict[str, Any]:
    """Run a multi-step task where final recovery depends on persisted facts, not history."""
    if total_reads < 1:
        raise ValueError("total_reads must be >= 1")
    with tempfile.TemporaryDirectory() as tmp:
        def build_engine(store: TaskStore) -> TaskEngine:
            def actions(task):
                if task.state == "init":
                    return [
                        ActionSpec(
                            "create_doc",
                            "record doc id in durable facts",
                            lambda s, p: TransitionResult(
                                "reading",
                                facts={"doc_id": doc_id, "reads_done": 0},
                            ),
                            side_effect="write",
                            idempotent=True,
                        )
                    ]
                if task.state == "reading":
                    done = int(task.facts.get("reads_done", 0))
                    if done < total_reads:
                        return [
                            ActionSpec(
                                "read_page",
                                "advance read cursor",
                                lambda s, p: TransitionResult(
                                    "reading",
                                    facts={"reads_done": done + 1},
                                    progress_key=str(done + 1),
                                ),
                                side_effect="read",
                            )
                        ]
                    return [
                        ActionSpec(
                            "finalize",
                            "finalize using durable doc_id fact",
                            lambda s, p: TransitionResult(
                                "done",
                                facts={"final_doc_id": s.facts.get("doc_id")},
                                goal_verified=bool(s.facts.get("doc_id") == doc_id),
                            ),
                            side_effect="read",
                        )
                    ]
                return []

            def verifier(task):
                ok = task.facts.get("final_doc_id") == doc_id and task.state == "done"
                return (ok, "doc_id recovered from facts" if ok else "DOC_ID_MISSING", {})

            return TaskEngine(
                store,
                "init",
                actions,
                verifier,
                auto_advance=False,
                history_limit=history_limit,
            )

        store = TaskStore(tmp)
        eng = build_engine(store)
        created = eng.create("recover doc", task_id="T-bounded")
        eng.act("T-bounded", "create_doc")
        for _ in range(total_reads):
            eng.act("T-bounded", "read_page")

        # Simulate a cold restart before final recovery step.
        restarted = build_engine(TaskStore(tmp))
        resumed = restarted.resume("T-bounded")
        final_view = restarted.act("T-bounded", "finalize")
        verified = restarted.verify("T-bounded")
        snapshot_path = next(Path(tmp).glob("t-*.json"))
        saved = store.load("T-bounded")
        return {
            "history_limit": history_limit,
            "created_state": created["st"],
            "resumed_state": resumed["st"],
            "resumed_doc_id": resumed.get("facts", {}).get("doc_id"),
            "final_state": final_view["st"],
            "final_doc_id": saved.facts.get("final_doc_id"),
            "done": bool(verified["ok"]),
            "goal_verified": bool(verified["gv"]),
            "attempts": saved.attempts,
            "retained_history_len": len(saved.history),
            "snapshot_bytes": snapshot_path.stat().st_size,
        }


def read_trace_tail(
    path: str | Path,
    *,
    tail_limit: int = 100,
    budget: int = 260,
) -> Dict[str, Any]:
    """Stream a JSONL trace keeping at most tail_limit valid events in memory."""
    if isinstance(tail_limit, bool) or not isinstance(tail_limit, int) or tail_limit < 1:
        raise ValueError(f"tail_limit must be a positive integer, got {tail_limit!r}")
    tail: deque[Dict[str, Any]] = deque(maxlen=tail_limit)
    total_lines_read = 0
    skipped_lines = 0
    total_valid_events = 0
    with Path(path).open("rb") as fh:
        for raw_line in fh:
            stripped = raw_line.strip()
            if not stripped:
                continue
            total_lines_read += 1
            try:
                decoded = stripped.decode("utf-8")
                row = json.loads(decoded)
            except (UnicodeDecodeError, json.JSONDecodeError):
                skipped_lines += 1
                continue
            if not isinstance(row, dict):
                skipped_lines += 1
                continue
            total_valid_events += 1
            tail.append(row)
    events = list(tail)
    tail_bytes = [int(ev["bytes"]) for ev in events if isinstance(ev.get("bytes"), int) and not isinstance(ev.get("bytes"), bool)]
    return {
        "events": events,
        "retained_count": len(events),
        "total_lines_read": total_lines_read,
        "total_valid_events": total_valid_events,
        "skipped_lines": skipped_lines,
        "bytes_summary": summarize_payload_sizes(tail_bytes, budget=budget),
    }


def compare_key_strategies(
    cases: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compare short keys, descriptive keys, and on-demand describe with full cost accounting.

    Each case dict expects:
      - `id`: str
      - `ambiguous`: bool (whether short ID alone risks choosing the wrong action)
      - `short_resp`: dict
      - `descriptive_resp`: dict
      - `describe_query`: dict (cost of requesting action details)
      - `describe_resp`: dict
      - `short_correct`: bool
      - `descriptive_correct`: bool
      - `on_demand_correct`: bool
    """
    totals: Dict[str, Dict[str, Any]] = {
        "short_keys": {
            "control_bytes": 0,
            "description_overhead_bytes": 0,
            "extra_queries": 0,
            "correct": 0,
        },
        "descriptive_keys": {
            "control_bytes": 0,
            "description_overhead_bytes": 0,
            "extra_queries": 0,
            "correct": 0,
        },
        "on_demand_describe": {
            "control_bytes": 0,
            "description_overhead_bytes": 0,
            "extra_queries": 0,
            "correct": 0,
        },
    }
    for case in cases:
        short_b = utf8_bytes(case["short_resp"])
        desc_b = utf8_bytes(case["descriptive_resp"])
        totals["short_keys"]["control_bytes"] += short_b
        totals["short_keys"]["correct"] += int(bool(case["short_correct"]))

        totals["descriptive_keys"]["control_bytes"] += short_b
        totals["descriptive_keys"]["description_overhead_bytes"] += max(0, desc_b - short_b)
        totals["descriptive_keys"]["correct"] += int(bool(case["descriptive_correct"]))

        totals["on_demand_describe"]["control_bytes"] += short_b
        if case["ambiguous"]:
            overhead = utf8_bytes(case["describe_query"]) + utf8_bytes(case["describe_resp"])
            totals["on_demand_describe"]["description_overhead_bytes"] += overhead
            totals["on_demand_describe"]["extra_queries"] += 1
        totals["on_demand_describe"]["correct"] += int(bool(case["on_demand_correct"]))

    n = len(cases)
    strategies: Dict[str, Dict[str, Any]] = {}
    for name, raw in totals.items():
        total_b = raw["control_bytes"] + raw["description_overhead_bytes"]
        strategies[name] = {
            "control_bytes": raw["control_bytes"],
            "description_overhead_bytes": raw["description_overhead_bytes"],
            "extra_queries": raw["extra_queries"],
            "total_bytes": total_b,
            "approx_tokens": approx_tokens(total_b) if total_b > 0 else 0,
            "decision_accuracy": round(raw["correct"] / n, 4) if n else 0.0,
        }

    max_acc = max((s["decision_accuracy"] for s in strategies.values()), default=0.0)
    accurate = [(name, s) for name, s in strategies.items() if s["decision_accuracy"] == max_acc]
    recommended = min(accurate, key=lambda pair: pair[1]["total_bytes"])[0] if accurate else "none"
    return {
        "cases": n,
        "strategies": strategies,
        "recommended": recommended,
    }


@dataclass(frozen=True)
class VisualObservation:
    """Visual payload accounting kept separate from text/control UTF-8 bytes."""

    label: str
    width: int
    height: int
    visual_tokens: int
    recognition_error: bool = False

    def __post_init__(self) -> None:
        for name in ("width", "height", "visual_tokens"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {val!r}")
        if not isinstance(self.recognition_error, bool):
            raise ValueError("recognition_error must be a bool")

    @property
    def pixels(self) -> int:
        return self.width * self.height


def summarize_visual_vs_control(
    observations: Sequence[VisualObservation],
    *,
    control_payloads: Sequence[Any],
) -> Dict[str, Any]:
    """Report visual costs independently of control-plane UTF-8 bytes."""
    control_bytes = sum(utf8_bytes(p) for p in control_payloads)
    return {
        "control_plane": {
            "calls": len(control_payloads),
            "utf8_bytes": control_bytes,
            "approx_tokens": approx_tokens(control_bytes) if control_bytes > 0 else 0,
        },
        "visual": {
            "image_count": len(observations),
            "total_pixels": sum(o.pixels for o in observations),
            "visual_tokens": sum(o.visual_tokens for o in observations),
            "recognition_errors": sum(1 for o in observations if o.recognition_error),
        },
    }


def _demo() -> Dict[str, Any]:
    sanitized = sanitize_error_bundle(
        error_summary="upstream failed: DEMO_SECRET_MARKER",
        stdout_view={"err": "UPSTREAM", "msg": "token=DEMO_TOKEN_SAMPLE"},
        trace_events=[{"op": "reject", "msg": "Bearer DEMO_TOKEN_SAMPLE"}],
        learn_report={"proposals": [{"evidence": "saw DEMO_SECRET_MARKER"}]},
    )
    tail_stats = summarize_payload_sizes([64] * 100 + [4096], budget=260)
    utf8_sample = measure_payload_budget({"text": "中文😀e\u0301\nline2\"q"})
    bounded = run_bounded_history_recovery(history_limit=8, total_reads=10, doc_id="DOC-001")
    unlimited = run_bounded_history_recovery(history_limit=None, total_reads=10, doc_id="DOC-001")
    key_cmp = compare_key_strategies([
        {
            "id": "ambiguous_submit",
            "ambiguous": True,
            "short_resp": {"st": "ready", "acts": ["a", "b"]},
            "descriptive_resp": {
                "state": "ready",
                "available_actions": [
                    {"id": "a", "description": "read-only preview"},
                    {"id": "b", "description": "destructive delete"},
                ],
            },
            "describe_query": {"op": "actions", "describe": True},
            "describe_resp": {
                "acts": [
                    {"id": "a", "side_effect": "read"},
                    {"id": "b", "side_effect": "destructive"},
                ]
            },
            "short_correct": False,
            "descriptive_correct": True,
            "on_demand_correct": True,
        },
        {
            "id": "clear_read",
            "ambiguous": False,
            "short_resp": {"st": "done", "acts": ["verify"]},
            "descriptive_resp": {
                "state": "done",
                "available_actions": [
                    {"id": "verify", "description": "verify completion state"},
                ],
            },
            "describe_query": {"op": "actions", "describe": True},
            "describe_resp": {"acts": [{"id": "verify", "side_effect": "read"}]},
            "short_correct": True,
            "descriptive_correct": True,
            "on_demand_correct": True,
        },
    ])
    full_screen = summarize_visual_vs_control(
        [VisualObservation("full", 1920, 1080, visual_tokens=1200)],
        control_payloads=[{"ok": True, "st": "inspect"}],
    )
    cropped = summarize_visual_vs_control(
        [VisualObservation("crop", 320, 120, visual_tokens=120)],
        control_payloads=[{"ok": True, "st": "inspect"}],
    )
    return {
        "redaction": {"redacted_count": sanitized["redacted_count"]},
        "tail_stats": tail_stats,
        "utf8_sample": {
            "char_len": utf8_sample["char_len"],
            "utf8_bytes": utf8_sample["utf8_bytes"],
            "escaped_ascii_bytes": utf8_sample["escaped_ascii_bytes"],
            "approx_tokens": utf8_sample["approx_tokens"],
            "measured_tokens": utf8_sample["measured_tokens"],
        },
        "history_recovery": {"bounded": bounded, "unlimited": unlimited},
        "key_strategies": key_cmp,
        "visual_vs_control": {"full_screen": full_screen, "cropped": cropped},
    }


def main() -> int:
    print(compact_json(_demo()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
