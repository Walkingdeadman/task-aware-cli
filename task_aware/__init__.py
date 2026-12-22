"""Minimal, zero-dependency framework for building self-improving Task-Aware CLIs."""

from .core import (
    ActionSpec,
    TaskEngine,
    TaskState,
    TaskStore,
    TransitionResult,
    compact_json,
)
from .params import ParamSpec
from .metrics import (
    RunReport,
    analyze_trace,
    approx_tokens,
    compare_stages,
    render_markdown_table,
)

__all__ = [
    "ActionSpec",
    "ParamSpec",
    "RunReport",
    "TaskEngine",
    "TaskState",
    "TaskStore",
    "TransitionResult",
    "analyze_trace",
    "approx_tokens",
    "compact_json",
    "compare_stages",
    "render_markdown_table",
]
