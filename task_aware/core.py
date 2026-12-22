"""Core state machine, atomic storage, action routing, and trace logging.

Pure Python standard library — zero external dependencies.
Design principles:
1. Decouple full task history (persisted on disk) from the Agent's active context.
2. Separate `effect_delivered` (command ran) from `goal_verified` (post-check passed).
3. Constrain the Agent to valid `available_actions` only (1-4 short action IDs).
4. Optionally `auto_advance` when a state has exactly one deterministic safe action.
5. Append compact structured events to `trace.jsonl` for `task learn` iteration.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


def utc_ts() -> float:
    return round(time.time(), 3)


def compact_json(obj: Any) -> str:
    """Serialize compact JSON with no wasted whitespace (saves tokens)."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@dataclass
class ActionSpec:
    id: str
    desc: str
    handler: Callable[["TaskState", Dict[str, Any]], "TransitionResult"]
    safe_auto: bool = False  # Eligible for auto_advance when it is the sole action


@dataclass
class TransitionResult:
    new_state: str
    effect_delivered: bool = True
    goal_verified: bool = False
    summary: str = ""
    facts: Dict[str, Any] = field(default_factory=dict)
    error_code: Optional[str] = None
    auto_note: Optional[str] = None


@dataclass
class TaskState:
    task_id: str
    goal: str
    state: str
    scenario: Dict[str, Any] = field(default_factory=dict)
    facts: Dict[str, Any] = field(default_factory=dict)
    history: List[Dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=utc_ts)
    updated_at: float = field(default_factory=utc_ts)
    attempts: int = 0
    done: bool = False
    failed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "state": self.state,
            "scenario": self.scenario,
            "facts": self.facts,
            "history": self.history,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "attempts": self.attempts,
            "done": self.done,
            "failed": self.failed,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskState":
        return cls(
            task_id=data["task_id"],
            goal=data["goal"],
            state=data["state"],
            scenario=data.get("scenario") or {},
            facts=data.get("facts") or {},
            history=data.get("history") or [],
            created_at=data.get("created_at", utc_ts()),
            updated_at=data.get("updated_at", utc_ts()),
            attempts=int(data.get("attempts", 0)),
            done=bool(data.get("done", False)),
            failed=bool(data.get("failed", False)),
        )


class TaskStore:
    """Atomic JSON file persistence + append-only JSONL trace log."""

    def __init__(self, root: str | Path = ".task_state"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.root / "trace.jsonl"

    def _task_path(self, task_id: str) -> Path:
        safe = "".join(c for c in task_id if c.isalnum() or c in "-_")
        if not safe:
            raise ValueError(f"invalid task_id: {task_id!r}")
        return self.root / f"{safe}.json"

    def save(self, task: TaskState) -> None:
        task.updated_at = utc_ts()
        target = self._task_path(task.task_id)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(self.root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(task.to_dict(), ensure_ascii=False, indent=2))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def load(self, task_id: str) -> TaskState:
        p = self._task_path(task_id)
        if not p.exists():
            raise FileNotFoundError(f"task not found: {task_id}")
        return TaskState.from_dict(json.loads(p.read_text(encoding="utf-8")))

    def log_trace(self, event: Dict[str, Any]) -> None:
        event = {"ts": utc_ts(), **event}
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(compact_json(event) + "\n")

    def read_trace(self) -> List[Dict[str, Any]]:
        if not self.trace_path.exists():
            return []
        rows: List[Dict[str, Any]] = []
        for line in self.trace_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows


class TaskEngine:
    """State-constrained task controller implementing the 8 standard primitives:

    create / status / actions / act / verify / resume / discover / learn
    """

    def __init__(
        self,
        store: TaskStore,
        initial_state: str,
        actions_for_state: Callable[[TaskState], List[ActionSpec]],
        verifier: Callable[[TaskState], Tuple[bool, str, Dict[str, Any]]],
        discoverer: Optional[Callable[[TaskState], Dict[str, Any]]] = None,
        auto_advance: bool = False,
        compact_output: bool = False,
        id_only_actions: bool = False,
        max_auto_steps: int = 8,
    ):
        self.store = store
        self.initial_state = initial_state
        self.actions_for_state = actions_for_state
        self.verifier = verifier
        self.discoverer = discoverer
        self.auto_advance = auto_advance
        self.compact_output = compact_output
        self.id_only_actions = id_only_actions
        self.max_auto_steps = max_auto_steps

    def _format_actions(self, specs: List[ActionSpec]) -> Any:
        if self.id_only_actions:
            return [s.id for s in specs]
        if self.compact_output:
            return [{"id": s.id, "d": s.desc} for s in specs]
        return [{"id": s.id, "description": s.desc} for s in specs]

    def _view(
        self,
        task: TaskState,
        extra: Optional[Dict[str, Any]] = None,
        auto_steps: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        specs = [] if (task.done or task.failed) else self.actions_for_state(task)
        if self.compact_output:
            out: Dict[str, Any] = {
                "id": task.task_id,
                "st": task.state,
                "ok": task.done,
                "acts": self._format_actions(specs),
            }
            if task.facts:
                out["facts"] = task.facts
            if auto_steps:
                out["auto"] = auto_steps
            if extra:
                for k, v in extra.items():
                    if v is not None and v != "" and v != {}:
                        out[k] = v
            return out

        out = {
            "task_id": task.task_id,
            "goal": task.goal,
            "state": task.state,
            "done": task.done,
            "failed": task.failed,
            "attempts": task.attempts,
            "facts": task.facts,
            "available_actions": self._format_actions(specs),
        }
        if auto_steps:
            out["auto_executed"] = auto_steps
        if extra:
            out.update(extra)
        return out

    def create(
        self,
        goal: str,
        scenario: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        tid = task_id or f"T-{uuid.uuid4().hex[:8]}"
        task = TaskState(
            task_id=tid,
            goal=goal,
            state=self.initial_state,
            scenario=dict(scenario or {}),
        )
        auto_steps: List[str] = []
        if self.auto_advance:
            auto_steps = self._run_auto_chain(task)
        self.store.save(task)
        view = self._view(task, auto_steps=auto_steps)
        self.store.log_trace({
            "op": "create",
            "task_id": tid,
            "state": task.state,
            "auto_steps": len(auto_steps),
            "bytes": len(compact_json(view)),
            "branch_count": len(self.actions_for_state(task)) if not task.done else 0,
        })
        return view

    def _run_auto_chain(self, task: TaskState) -> List[str]:
        executed: List[str] = []
        for _ in range(self.max_auto_steps):
            if task.done or task.failed:
                break
            specs = self.actions_for_state(task)
            if len(specs) != 1 or not specs[0].safe_auto:
                break
            spec = specs[0]
            res = spec.handler(task, {})
            self._apply_transition(task, spec.id, res, auto=True)
            executed.append(spec.id)
        return executed

    def _apply_transition(
        self,
        task: TaskState,
        action_id: str,
        res: TransitionResult,
        auto: bool = False,
    ) -> None:
        prev = task.state
        task.state = res.new_state
        task.attempts += 1
        if res.facts:
            task.facts.update(res.facts)
        if res.goal_verified:
            task.done = True
            task.failed = False
        task.history.append({
            "step": task.attempts,
            "from": prev,
            "action": action_id,
            "to": res.new_state,
            "auto": auto,
            "effect_delivered": res.effect_delivered,
            "goal_verified": res.goal_verified,
            "error_code": res.error_code,
            "summary": res.summary,
        })
        self.store.log_trace({
            "op": "act",
            "task_id": task.task_id,
            "from": prev,
            "action": action_id,
            "to": res.new_state,
            "auto": auto,
            "effect_delivered": res.effect_delivered,
            "goal_verified": res.goal_verified,
            "error_code": res.error_code,
        })

    def status(self, task_id: str) -> Dict[str, Any]:
        task = self.store.load(task_id)
        return self._view(task)

    def actions(self, task_id: str) -> Dict[str, Any]:
        task = self.store.load(task_id)
        specs = [] if (task.done or task.failed) else self.actions_for_state(task)
        return {"task_id": task.task_id, "state": task.state, "actions": self._format_actions(specs)}

    def act(self, task_id: str, action_id: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        task = self.store.load(task_id)
        if task.done or task.failed:
            return self._view(task, extra={"note": "task already terminal"})
        specs = self.actions_for_state(task)
        spec = next((s for s in specs if s.id == action_id), None)
        if spec is None:
            view = self._view(task, extra={
                "error": f"action '{action_id}' not valid in state '{task.state}'",
                "error_code": "INVALID_ACTION_FOR_STATE",
            })
            self.store.log_trace({
                "op": "reject",
                "task_id": task_id,
                "state": task.state,
                "action": action_id,
                "error_code": "INVALID_ACTION_FOR_STATE",
                "bytes": len(compact_json(view)),
            })
            return view

        res = spec.handler(task, dict(params or {}))
        self._apply_transition(task, action_id, res, auto=False)
        auto_steps: List[str] = []
        if self.auto_advance and not task.done and not task.failed:
            auto_steps = self._run_auto_chain(task)
        self.store.save(task)

        extra: Dict[str, Any] = (
            {"msg": res.summary} if self.compact_output else {
                "effect_delivered": res.effect_delivered,
                "goal_verified": res.goal_verified,
                "summary": res.summary,
            }
        )
        if res.error_code:
            extra["err"] = res.error_code
        view = self._view(task, extra=extra, auto_steps=auto_steps)
        self.store.log_trace({
            "op": "resp",
            "task_id": task_id,
            "state": task.state,
            "auto_steps": len(auto_steps),
            "bytes": len(compact_json(view)),
            "branch_count": len(self.actions_for_state(task)) if not task.done else 0,
        })
        return view

    def verify(self, task_id: str) -> Dict[str, Any]:
        task = self.store.load(task_id)
        ok, msg, facts = self.verifier(task)
        if facts:
            task.facts.update(facts)
        if ok:
            task.done = True
            task.failed = False
        self.store.save(task)
        self.store.log_trace({
            "op": "verify",
            "task_id": task_id,
            "state": task.state,
            "goal_verified": ok,
        })
        return self._view(task, extra={"verified": ok, "msg": msg})

    def resume(self, task_id: str) -> Dict[str, Any]:
        """Resume an interrupted task from its persisted snapshot (no chat history needed)."""
        task = self.store.load(task_id)
        last = task.history[-1] if task.history else None
        extra = {"last_step": last} if last else {}
        return self._view(task, extra=extra)

    def discover(self, task_id: str) -> Dict[str, Any]:
        """Run environment probe hooks to uncover unknown state before acting."""
        task = self.store.load(task_id)
        if self.discoverer is None:
            return self._view(task, extra={"msg": "no discoverer registered"})
        found = self.discoverer(task)
        task.facts.update(found)
        self.store.save(task)
        self.store.log_trace({
            "op": "discover",
            "task_id": task_id,
            "state": task.state,
            "discovered_keys": sorted(found.keys()),
        })
        return self._view(task, extra={"discovered": found})

    def learn(self) -> Dict[str, Any]:
        """Analyze recorded traces and propose concrete improvements (never mutates code directly)."""
        from .metrics import analyze_trace
        return analyze_trace(self.store.read_trace())
