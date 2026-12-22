"""Core state machine, atomic storage, action routing, and trace logging.

Pure Python standard library — zero external dependencies.
Design principles:
1. Decouple full task history (persisted on disk) from the Agent's active context.
2. Always preserve `ed` (effect_delivered) and `gv` (goal_verified) — even in compact mode.
3. Enforce strict `dry_run` semantics at the engine layer: `ed=False, gv=False, failed=False`,
   and NO mutation of persistent `task.state`, `task.facts`, or `task.attempts`.
4. Guard `auto_advance` strictly: never run `destructive` actions, never run non-idempotent
   `write` actions, and stop immediately on `dry_run`, `error_code`, `failed`, or fixed points.
5. Support explicit terminal `failed` state via `TransitionResult(failed=True)`.
6. Log UTF-8 bytes, side-effect, idempotency, dry-run, and `ed`/`gv` metadata to `trace.jsonl`.
7. Timeout ownership: handlers / outer callers MUST enforce timeouts on all blocking I/O.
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


VALID_SIDE_EFFECTS = ("read", "write", "destructive")


def utc_ts() -> float:
    return round(time.time(), 3)


def compact_json(obj: Any) -> str:
    """Serialize compact JSON with no wasted whitespace (saves tokens)."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def utf8_bytes(obj: Any) -> int:
    """Measure serialized UTF-8 byte length (accurate for CJK and ASCII alike)."""
    return len(compact_json(obj).encode("utf-8"))


@dataclass
class ActionSpec:
    id: str
    desc: str
    handler: Callable[["TaskState", Dict[str, Any]], "TransitionResult"]
    safe_auto: bool = False  # Eligible for auto_advance when sole, safe, non-destructive action
    side_effect: str = "write"  # "read" | "write" | "destructive"
    idempotent: bool = False  # Required to be True for auto_advance on side_effect="write"

    def __post_init__(self) -> None:
        if self.side_effect not in VALID_SIDE_EFFECTS:
            raise ValueError(f"invalid side_effect: {self.side_effect!r} (expected {VALID_SIDE_EFFECTS})")
        if self.side_effect == "read":
            self.idempotent = True

    @property
    def auto_eligible(self) -> bool:
        if not self.safe_auto or self.side_effect == "destructive":
            return False
        if self.side_effect == "write" and not self.idempotent:
            return False
        return True


@dataclass
class TransitionResult:
    new_state: str
    effect_delivered: bool = True
    goal_verified: bool = False
    summary: str = ""
    facts: Dict[str, Any] = field(default_factory=dict)
    error_code: Optional[str] = None
    dry_run: bool = False
    failed: bool = False
    auto_note: Optional[str] = None

    def __post_init__(self) -> None:
        # Hard invariant: dry-run never delivers real side effects, verifies goals, or marks failure.
        if self.dry_run:
            self.effect_delivered = False
            self.goal_verified = False
            self.failed = False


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

    Defaults directly to the compact contract (preserving `ed`/`gv` and short action IDs)
    so users skip verbose JSON bloat from day one.
    """

    def __init__(
        self,
        store: TaskStore,
        initial_state: str,
        actions_for_state: Callable[[TaskState], List[ActionSpec]],
        verifier: Callable[[TaskState], Tuple[bool, str, Dict[str, Any]]],
        discoverer: Optional[Callable[[TaskState], Dict[str, Any]]] = None,
        auto_advance: bool = True,
        compact_output: bool = True,
        id_only_actions: bool = True,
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
            if task.failed:
                out["fail"] = True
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

    def _err_extra(self, code: str, message: str) -> Dict[str, Any]:
        if self.compact_output:
            return {"err": code, "msg": message}
        return {"error_code": code, "error": message}

    def _last_transition_flags(self, task: TaskState) -> Optional[Dict[str, Any]]:
        if not task.history:
            return None
        last = task.history[-1]
        return {
            "effect_delivered": bool(last.get("effect_delivered", False)),
            "goal_verified": bool(last.get("goal_verified", False)),
            "dry_run": bool(last.get("dry_run", False)),
            "error_code": last.get("error_code"),
            "summary": last.get("summary", ""),
        }

    def _flags_extra(self, flags: Dict[str, Any], include_summary: bool = True) -> Dict[str, Any]:
        if self.compact_output:
            out: Dict[str, Any] = {
                "ed": flags["effect_delivered"],
                "gv": flags["goal_verified"],
            }
            if flags.get("dry_run"):
                out["dry"] = True
            if include_summary and flags.get("summary"):
                out["msg"] = flags["summary"]
            if flags.get("error_code"):
                out["err"] = flags["error_code"]
            return out
        out = {
            "effect_delivered": flags["effect_delivered"],
            "goal_verified": flags["goal_verified"],
        }
        if include_summary:
            out["summary"] = flags.get("summary", "")
        if flags.get("dry_run"):
            out["dry_run"] = True
        if flags.get("error_code"):
            out["error_code"] = flags["error_code"]
        return out

    def _next_trace_meta(self, task: TaskState) -> Dict[str, Any]:
        next_specs = [] if (task.done or task.failed) else self.actions_for_state(task)
        return {
            "branch_count": len(next_specs),
            "next_side_effects": [s.side_effect for s in next_specs],
            "next_idempotent": [s.idempotent for s in next_specs],
        }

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
        preview_flags: Optional[Dict[str, Any]] = None
        if self.auto_advance:
            auto_steps, preview_flags = self._run_auto_chain(task)
        self.store.save(task)

        flags = preview_flags if preview_flags is not None else self._last_transition_flags(task)
        extra = self._flags_extra(flags) if flags is not None else None
        view = self._view(task, extra=extra, auto_steps=auto_steps)

        self.store.log_trace({
            "op": "create",
            "task_id": tid,
            "state": task.state,
            "auto_steps": len(auto_steps),
            "bytes": utf8_bytes(view),
            **self._next_trace_meta(task),
        })
        return view

    def _run_auto_chain(self, task: TaskState) -> Tuple[List[str], Optional[Dict[str, Any]]]:
        executed: List[str] = []
        preview_flags: Optional[Dict[str, Any]] = None
        for _ in range(self.max_auto_steps):
            if task.done or task.failed:
                break
            specs = self.actions_for_state(task)
            if len(specs) != 1 or not specs[0].auto_eligible:
                break
            spec = specs[0]
            prev_state = task.state
            res = spec.handler(task, {})
            if res.dry_run:
                # Log preview without mutating persistent state or spinning in a loop.
                self.store.log_trace({
                    "op": "dry_run",
                    "task_id": task.task_id,
                    "from": prev_state,
                    "action": spec.id,
                    "to": res.new_state,
                    "auto": True,
                    "side_effect": spec.side_effect,
                    "effect_delivered": False,
                    "goal_verified": False,
                })
                preview_flags = {
                    "effect_delivered": False,
                    "goal_verified": False,
                    "dry_run": True,
                    "error_code": res.error_code,
                    "summary": res.summary,
                }
                break
            self._apply_transition(task, spec, res, auto=True)
            executed.append(spec.id)
            # Stop immediately on error, explicit failure, or fixed point (self-loop).
            if res.error_code or res.failed or res.new_state == prev_state:
                break
        return executed, preview_flags

    def _apply_transition(
        self,
        task: TaskState,
        spec: ActionSpec,
        res: TransitionResult,
        auto: bool = False,
    ) -> None:
        if res.dry_run:
            # Defense-in-depth: dry_run NEVER mutates persistent state, facts, or attempts.
            self.store.log_trace({
                "op": "dry_run",
                "task_id": task.task_id,
                "from": task.state,
                "action": spec.id,
                "to": res.new_state,
                "auto": auto,
                "side_effect": spec.side_effect,
                "effect_delivered": False,
                "goal_verified": False,
            })
            return

        prev = task.state
        task.state = res.new_state
        task.attempts += 1
        if res.facts:
            task.facts.update(res.facts)
        goal_verified = bool(res.goal_verified)
        if goal_verified:
            task.done = True
            task.failed = False
        elif res.failed:
            task.failed = True
            task.done = False
        task.history.append({
            "step": task.attempts,
            "from": prev,
            "action": spec.id,
            "to": res.new_state,
            "auto": auto,
            "side_effect": spec.side_effect,
            "dry_run": False,
            "effect_delivered": bool(res.effect_delivered),
            "goal_verified": goal_verified,
            "failed": bool(res.failed),
            "error_code": res.error_code,
            "summary": res.summary,
        })
        self.store.log_trace({
            "op": "act",
            "task_id": task.task_id,
            "from": prev,
            "action": spec.id,
            "to": res.new_state,
            "auto": auto,
            "side_effect": spec.side_effect,
            "dry_run": False,
            "effect_delivered": bool(res.effect_delivered),
            "goal_verified": goal_verified,
            "failed": bool(res.failed),
            "error_code": res.error_code,
        })

    def status(self, task_id: str) -> Dict[str, Any]:
        task = self.store.load(task_id)
        last_flags = self._last_transition_flags(task)
        extra = self._flags_extra(last_flags, include_summary=False) if last_flags is not None else None
        view = self._view(task, extra=extra)
        self.store.log_trace({
            "op": "status",
            "task_id": task_id,
            "state": task.state,
            "bytes": utf8_bytes(view),
        })
        return view

    def actions(self, task_id: str) -> Dict[str, Any]:
        task = self.store.load(task_id)
        specs = [] if (task.done or task.failed) else self.actions_for_state(task)
        view = {"id": task.task_id, "st": task.state, "acts": self._format_actions(specs)} if self.compact_output else {
            "task_id": task.task_id, "state": task.state, "actions": self._format_actions(specs)
        }
        self.store.log_trace({
            "op": "actions",
            "task_id": task_id,
            "state": task.state,
            "branch_count": len(specs),
            "bytes": utf8_bytes(view),
        })
        return view

    def act(self, task_id: str, action_id: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        task = self.store.load(task_id)
        if task.done or task.failed:
            return self._view(task, extra={"msg" if self.compact_output else "note": "task already terminal"})
        specs = self.actions_for_state(task)
        spec = next((s for s in specs if s.id == action_id), None)
        if spec is None:
            view = self._view(task, extra=self._err_extra(
                "INVALID_ACTION_FOR_STATE",
                f"invalid '{action_id}' in '{task.state}'",
            ))
            self.store.log_trace({
                "op": "reject",
                "task_id": task_id,
                "state": task.state,
                "action": action_id,
                "error_code": "INVALID_ACTION_FOR_STATE",
                "bytes": utf8_bytes(view),
            })
            return view

        call_params = dict(params or {})
        requested_dry = call_params.get("dry_run") is True
        res = spec.handler(task, call_params)
        # Hard engine-layer guard: even if handler forgot to propagate dry_run=True, enforce it.
        if requested_dry:
            res = TransitionResult(
                new_state=res.new_state,
                effect_delivered=False,
                goal_verified=False,
                summary=res.summary,
                error_code=res.error_code,
                dry_run=True,
                failed=False,
            )

        if res.dry_run:
            self._apply_transition(task, spec, res, auto=False)
            preview_flags = {
                "effect_delivered": False,
                "goal_verified": False,
                "dry_run": True,
                "error_code": res.error_code,
                "summary": res.summary,
            }
            view = self._view(task, extra=self._flags_extra(preview_flags))
            self.store.log_trace({
                "op": "resp",
                "task_id": task_id,
                "state": task.state,
                "dry_run": True,
                "bytes": utf8_bytes(view),
                **self._next_trace_meta(task),
            })
            return view

        self._apply_transition(task, spec, res, auto=False)
        auto_steps: List[str] = []
        preview_flags = None
        if self.auto_advance and not task.done and not task.failed:
            auto_steps, preview_flags = self._run_auto_chain(task)
        self.store.save(task)

        flags = preview_flags if preview_flags is not None else self._last_transition_flags(task)
        assert flags is not None
        view = self._view(task, extra=self._flags_extra(flags), auto_steps=auto_steps)

        self.store.log_trace({
            "op": "resp",
            "task_id": task_id,
            "state": task.state,
            "auto_steps": len(auto_steps),
            "bytes": utf8_bytes(view),
            **self._next_trace_meta(task),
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
        last_flags = self._last_transition_flags(task)
        extra: Dict[str, Any] = {"gv": ok, "msg": msg} if self.compact_output else {"verified": ok, "msg": msg}
        if last_flags is not None:
            extra["ed" if self.compact_output else "effect_delivered"] = last_flags["effect_delivered"]
        view = self._view(task, extra=extra)
        self.store.log_trace({
            "op": "verify",
            "task_id": task_id,
            "state": task.state,
            "goal_verified": ok,
            "bytes": utf8_bytes(view),
        })
        return view

    def resume(self, task_id: str) -> Dict[str, Any]:
        """Resume an interrupted task from its persisted snapshot (no chat history needed)."""
        task = self.store.load(task_id)
        last_flags = self._last_transition_flags(task)
        extra: Dict[str, Any] = {}
        if last_flags is not None:
            extra = self._flags_extra(last_flags, include_summary=False)
            if not self.compact_output and task.history:
                extra["last_step"] = task.history[-1]
        view = self._view(task, extra=extra)
        self.store.log_trace({
            "op": "resume",
            "task_id": task_id,
            "state": task.state,
            "bytes": utf8_bytes(view),
        })
        return view

    def discover(self, task_id: str) -> Dict[str, Any]:
        """Run environment probe hooks to uncover unknown state before acting."""
        task = self.store.load(task_id)
        if self.discoverer is None:
            view = self._view(task, extra={"msg": "no discoverer registered"})
            self.store.log_trace({
                "op": "discover",
                "task_id": task_id,
                "state": task.state,
                "discovered_keys": [],
                "bytes": utf8_bytes(view),
            })
            return view
        found = self.discoverer(task)
        task.facts.update(found)
        self.store.save(task)
        view = self._view(task, extra={"discovered": found})
        self.store.log_trace({
            "op": "discover",
            "task_id": task_id,
            "state": task.state,
            "discovered_keys": sorted(found.keys()),
            "bytes": utf8_bytes(view),
        })
        return view

    def learn(self, min_error_count: int = 2, bytes_threshold: int = 260) -> Dict[str, Any]:
        """Analyze recorded traces and propose concrete improvements (never mutates code directly)."""
        from .metrics import analyze_trace
        return analyze_trace(
            self.store.read_trace(),
            min_error_count=min_error_count,
            bytes_threshold=bytes_threshold,
        )
