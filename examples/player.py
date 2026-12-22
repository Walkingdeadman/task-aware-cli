"""One semantic task across different layouts. Run python3 -m examples.player.

Synthetic UI only. The adapter, not the engine, checks freshness and interprets
controls. No phone, credentials, screenshot, network or model is involved.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import re
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult, compact_json


ENTRIES = {"bar": "footer.playback", "corner": "toolbar.playback", "float": "window.playback"}
LAYOUTS = {name: (key,) for name, key in ENTRIES.items()}
LAYOUTS.update(
    unknown=("new.layout",),
    ambiguous=(ENTRIES["bar"], ENTRIES["corner"]),
    stale=(ENTRIES["bar"],),
    lost_ack=(ENTRIES["float"],),
    no_effect=(ENTRIES["corner"],),
)


@dataclass
class Player:
    """External state stays alive when the controller restarts."""
    controls: tuple[str, ...]
    revision: int = 1
    page: str = "home"
    track: int = 1
    opens: int = 0
    skips: int = 0
    lose_ack: bool = False
    ignore_tap: bool = False

    def sense(self):
        return {"rev": self.revision, "controls": list(self.controls),
                "page": self.page, "track": self.track}

    def tap(self, key):
        if key not in self.controls:
            raise ValueError("missing control")
        self.revision += 1
        if key == "player.next":
            self.skips += 1
            if not self.ignore_tap:
                self.track += 1
            if self.lose_ack:
                raise TimeoutError("simulated lost acknowledgement")
        else:
            self.opens += 1
            self.page = "player"
            self.controls = ("player.next",)


def build_engine(store, player):
    def entry(obs):
        if obs.get("page") != "home":
            return None
        entry_values = set(ENTRIES.values())
        matches = [control for control in obs.get("controls", ()) if control in entry_values]
        if len(matches) == 1:
            return matches[0]
        return None

    def tap(t, key, new_state):
        # Match again immediately before interacting, including the UI revision.
        if not key or player.sense() != t.obs:
            t.obs = {}
            return TransitionResult(t.state, effect_delivered=False, error_code="STALE_UI")
        player.tap(key)
        t.obs = player.sense()
        return TransitionResult(new_state)

    def actions(t):
        if t.state == "home" and entry(t.obs):
            return [ActionSpec("open_player", "Open the current player",
                               lambda s, p: tap(s, entry(s.obs), "player"))]
        if (t.state == "player" and t.obs.get("page") == "player"
                and "player.next" in t.obs.get("controls", ()) and t.obs.get("track") == 1):
            return [ActionSpec("next_track", "Advance once",
                               lambda s, p: tap(s, "player.next", "check"))]
        return []

    def verify(t):
        fresh = player.sense()
        ok = fresh["track"] == t.scenario["target"] and fresh["page"] == "player"
        return ok, "track confirmed" if ok else "TRACK_MISMATCH: target not reached", {}

    return TaskEngine(store, "home", actions, verify, discoverer=lambda t: player.sense())


def run_case(name):
    player = Player(LAYOUTS[name], lose_ack=name == "lost_ack", ignore_tap=name == "no_effect")
    with TemporaryDirectory() as root:
        engine = build_engine(TaskStore(root), player)
        engine.create("Advance from track 1 to track 2", {"target": 2}, task_id=name)
        view = engine.discover(name, replace_obs=True)
        path = []
        recovered = False
        if name == "stale":
            player.revision += 1  # An apparently identical window has replaced the observed one.
        if view["acts"] == ["open_player"]:
            path.append("open_player")
            view = engine.act(name, "open_player")
        if view["acts"] == ["next_track"]:
            path.append("next_track")
            try:
                engine.act(name, "next_track")
            except TimeoutError:
                engine = build_engine(TaskStore(root), player)
                pending = engine.resume(name)
                if pending.get("err") != "PENDING_OUTCOME_UNKNOWN" or pending["acts"]:
                    raise RuntimeError("uncertain tap must stay locked")
                engine.discover(name, replace_obs=True)
                recovered = True
            view = engine.verify(name)
        return {"case": name, "actions": path, "opens": player.opens, "skips": player.skips,
                "track": player.track, "gv": view["gv"], "recovered": recovered,
                "reason": view.get("err") or ("verified" if view["gv"] else "NO_UNIQUE_ENTRY")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=LAYOUTS)
    name = parser.parse_args().case
    for case in ([name] if name else LAYOUTS):
        print(compact_json(run_case(case)))


# ---------------------------------------------------------------------------
# Guarded UI observation & identity helpers (opt-in; default run_case intact)
# ---------------------------------------------------------------------------

_SAFE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
_SENSITIVE_KEY_PARTS = (
    "token", "secret", "password", "auth", "cookie", "session",
    "email", "phone", "user", "account", "name", "raw", "text",
    "clipboard", "screenshot", "coord", "bounds", "price",
)


@dataclass(frozen=True)
class UiScope:
    """Display, window, and session binding for multi-display/window isolation."""
    display_id: str
    window_id: str
    session_id: str


@dataclass(frozen=True)
class LayoutSignature:
    """Layout traits whose change invalidates cached screen coordinates."""
    orientation: str
    split_mode: str
    font_scale: float
    viewport: tuple[int, int]


@dataclass(frozen=True)
class TrackItem:
    """Queue entry keyed by stable track_id rather than display title."""
    track_id: str
    title: str


@dataclass
class FrameGuard:
    """Rejects out-of-order stale frames so old prices/buttons never return."""
    latest_seq: int | None = None
    latest_frame: dict[str, Any] | None = None
    dropped_seqs: list[int] = field(default_factory=list)

    def accept(self, frame: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        seq = frame.get("frame_seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            raise ValueError("frame_seq must be an integer")
        candidate = dict(frame)
        if self.latest_seq is not None and seq < self.latest_seq:
            self.dropped_seqs.append(seq)
            assert self.latest_frame is not None
            return False, dict(self.latest_frame)
        if self.latest_seq is not None and seq == self.latest_seq and candidate != self.latest_frame:
            self.dropped_seqs.append(seq)
            assert self.latest_frame is not None
            return False, dict(self.latest_frame)
        self.latest_seq = seq
        self.latest_frame = candidate
        return True, dict(candidate)


def _normalize_scope(raw: Any) -> UiScope | None:
    if isinstance(raw, UiScope):
        return raw
    if isinstance(raw, (tuple, list)) and len(raw) == 3 and all(isinstance(v, str) and v for v in raw):
        return UiScope(raw[0], raw[1], raw[2])
    if isinstance(raw, Mapping):
        values = (raw.get("display_id"), raw.get("window_id"), raw.get("session_id"))
        if all(isinstance(v, str) and v for v in values):
            return UiScope(*values)
    return None


def _normalize_layout(raw: Any) -> LayoutSignature | None:
    if isinstance(raw, LayoutSignature):
        return raw
    if isinstance(raw, Mapping):
        orientation = raw.get("orientation")
        split_mode = raw.get("split_mode")
        font_scale = raw.get("font_scale")
        viewport = raw.get("viewport")
        if (isinstance(orientation, str) and isinstance(split_mode, str)
                and isinstance(font_scale, (int, float)) and not isinstance(font_scale, bool)
                and isinstance(viewport, (tuple, list)) and len(viewport) == 2
                and all(isinstance(d, int) and not isinstance(d, bool) and d > 0 for d in viewport)):
            return LayoutSignature(orientation, split_mode, float(font_scale), (viewport[0], viewport[1]))
    return None


def _unique_entry(obs: Mapping[str, Any], entries: Mapping[str, str] = ENTRIES) -> str | None:
    if obs.get("page") != "home":
        return None
    entry_values = set(entries.values())
    matches = [c for c in obs.get("controls", ()) if c in entry_values]
    return matches[0] if len(matches) == 1 else None


def is_occluded(obs: Mapping[str, Any], target_key: str | None = None) -> bool:
    """Return True when an overlay, dialog, floating layer, or flag blocks taps."""
    if obs.get("occluded") is True:
        return True
    if obs.get("overlays"):
        return True
    if target_key is not None and target_key in set(obs.get("occluded_controls") or ()):
        return True
    return False


def check_scope(obs: Mapping[str, Any], expected: UiScope) -> bool:
    """Return True only when display, window, and session all match."""
    return _normalize_scope(obs.get("scope")) == expected


class LayoutCoordCache:
    """Caches control center coordinates scoped strictly to LayoutSignature."""

    def __init__(self) -> None:
        self._layout: LayoutSignature | None = None
        self._coords: dict[str, tuple[int, int]] = {}
        self.invalidations: int = 0

    def _sync_layout(self, layout: LayoutSignature) -> bool:
        if self._layout is not None and self._layout != layout:
            self._coords.clear()
            self.invalidations += 1
            self._layout = layout
            return True
        self._layout = layout
        return False

    def get(self, layout: LayoutSignature, control_key: str) -> tuple[int, int] | None:
        if self._sync_layout(layout):
            return None
        return self._coords.get(control_key)

    def resolve(self, obs: Mapping[str, Any], control_key: str) -> tuple[int, int] | None:
        layout = _normalize_layout(obs.get("layout"))
        if layout is None:
            return None
        self._sync_layout(layout)
        controls = list(obs.get("controls") or ())
        if controls.count(control_key) != 1:
            return None
        bounds = (obs.get("bounds") or {}).get(control_key)
        if (not isinstance(bounds, (tuple, list)) or len(bounds) != 4
                or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in bounds)):
            return None
        x1, y1, x2, y2 = bounds
        if x2 <= x1 or y2 <= y1:
            return None
        coord = (int((x1 + x2) // 2), int((y1 + y2) // 2))
        self._coords[control_key] = coord
        return coord


def _normalize_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.strip().split()).casefold()
    return cleaned or None


def resolve_label_conflict(
    obs: Mapping[str, Any],
    *,
    high_risk: bool = True,
    vision_budget: int = 0,
) -> dict[str, Any]:
    """Compare accessibility-tree and OCR labels; refuse high-risk on mismatch."""
    a11y = _normalize_label(obs.get("a11y_label"))
    ocr = _normalize_label(obs.get("ocr_label"))
    conflict = a11y is None or ocr is None or a11y != ocr
    if conflict and high_risk:
        return {
            "allow_action": False,
            "conflict": True,
            "error_code": "LABEL_CONFLICT",
            "escalate_to": "local_vision" if vision_budget > 0 else "human_check",
            "vision_budget_remaining": vision_budget,
        }
    return {
        "allow_action": not conflict,
        "conflict": conflict,
        "error_code": "LABEL_CONFLICT" if conflict else None,
        "escalate_to": None,
        "vision_budget_remaining": vision_budget,
    }


def verify_queue_advance(
    before_queue_id: str,
    before_index: int,
    before_track_id: str,
    after_obs: Mapping[str, Any],
    *,
    expected_steps: int = 1,
) -> tuple[bool, str, dict[str, Any], str | None]:
    """Verify track advance via queue identity, index delta, and track_id (not title)."""
    after_queue_id = after_obs.get("queue_id")
    after_index = after_obs.get("queue_index")
    after_track_id = after_obs.get("track_id")
    raw_queue = list(after_obs.get("queue") or ())
    if after_queue_id != before_queue_id:
        return False, "QUEUE_CHANGED: queue replaced during skip", {}, "QUEUE_CHANGED"
    if (not isinstance(after_index, int) or isinstance(after_index, bool)
            or not (0 <= after_index < len(raw_queue))):
        return False, "TRACK_IDENTITY_MISMATCH: invalid queue index", {}, "TRACK_IDENTITY_MISMATCH"
    item = raw_queue[after_index]
    item_id = item.track_id if isinstance(item, TrackItem) else (item.get("track_id") if isinstance(item, Mapping) else None)
    if after_index - before_index != expected_steps:
        facts = {"before_index": before_index, "after_index": after_index, "track_id": after_track_id}
        return False, "TRACK_SKIP_COUNT_MISMATCH: queue position delta invalid", facts, "TRACK_SKIP_COUNT_MISMATCH"
    if not isinstance(after_track_id, str) or not after_track_id or after_track_id == before_track_id or after_track_id != item_id:
        facts = {"before_track_id": before_track_id, "after_track_id": after_track_id, "expected_track_id": item_id}
        return False, "TRACK_IDENTITY_MISMATCH: track_id did not advance consistently", facts, "TRACK_IDENTITY_MISMATCH"
    return True, "track identity and queue position confirmed", {
        "queue_id": after_queue_id,
        "queue_index": after_index,
        "track_id": after_track_id,
    }, None


def _safe_token(value: Any) -> str:
    if not isinstance(value, str):
        return "<non_str>"
    lower = value.strip().lower()
    if any(part in lower for part in _SENSITIVE_KEY_PARTS) or "@" in lower:
        return "<redacted>"
    if _SAFE_TOKEN_RE.match(lower):
        return lower
    return "<redacted>"


def sanitize_unknown_layout_obs(obs: Mapping[str, Any]) -> dict[str, Any]:
    """Emit minimal sanitized structure for an unseen gray-release layout variant."""
    controls = list(obs.get("controls") or ())
    return {
        "app_version": str(obs.get("app_version") or ""),
        "page": _safe_token(obs.get("page")),
        "layout_id": _safe_token(obs.get("layout_id")),
        "control_keys": [_safe_token(c) for c in controls],
        "control_count": len(controls),
        "reason": "UNKNOWN_GRAY_LAYOUT",
        "rule_synthesized": False,
    }


def register_layout_rule(
    entries: Mapping[str, str],
    variant: str,
    control_key: str,
    *,
    regression_passed: bool = False,
) -> dict[str, str]:
    """Return updated rule table only after offline regression passes."""
    if not regression_passed:
        raise ValueError("offline regression must pass before enabling a layout rule")
    updated = dict(entries)
    updated[variant] = control_key
    return updated


@dataclass
class GuardedScreen:
    """Simulated UI surface carrying scope, layout bounds, overlays, and frame sequence."""
    controls: tuple[str, ...]
    bounds: dict[str, tuple[int, int, int, int]]
    scope: UiScope = field(default_factory=lambda: UiScope("display-0", "win-0", "sess-0"))
    layout: LayoutSignature = field(default_factory=lambda: LayoutSignature("portrait", "full", 1.0, (1080, 2400)))
    overlays: tuple[str, ...] = ()
    frame_seq: int = 1
    page: str = "home"
    price: int | None = None
    app_version: str = "1.0.0"
    layout_id: str = "default"
    entry_controls: frozenset[str] = field(default_factory=lambda: frozenset(ENTRIES.values()))
    opens: int = 0
    skips: int = 0
    purchases: int = 0
    wrong_taps: int = 0
    taps: list[dict[str, Any]] = field(default_factory=list)

    def sense(self) -> dict[str, Any]:
        return {
            "frame_seq": self.frame_seq,
            "scope": (self.scope.display_id, self.scope.window_id, self.scope.session_id),
            "layout": {
                "orientation": self.layout.orientation,
                "split_mode": self.layout.split_mode,
                "font_scale": self.layout.font_scale,
                "viewport": self.layout.viewport,
            },
            "controls": list(self.controls),
            "bounds": {k: list(v) for k, v in self.bounds.items()},
            "overlays": list(self.overlays),
            "page": self.page,
            "price": self.price,
            "app_version": self.app_version,
            "layout_id": self.layout_id,
        }

    def hit_test(self, x: int, y: int) -> str | None:
        for key, (x1, y1, x2, y2) in self.bounds.items():
            if x1 <= x <= x2 and y1 <= y <= y2:
                return key
        return None

    def tap_at(self, x: int, y: int, *, expected_control: str) -> str | None:
        if self.overlays:
            self.wrong_taps += 1
            self.taps.append({"x": x, "y": y, "hit": None, "occluded": True, "scope": self.scope})
            return None
        hit = self.hit_test(x, y)
        self.taps.append({"x": x, "y": y, "hit": hit, "occluded": False, "scope": self.scope})
        if hit != expected_control:
            self.wrong_taps += 1
            return hit
        self.frame_seq += 1
        if hit in self.entry_controls:
            self.opens += 1
            self.page = "player"
            self.controls = ("player.next",)
            self.bounds = {"player.next": (100, 100, 300, 200)}
        elif hit == "player.next":
            self.skips += 1
        elif hit == "confirm.buy":
            self.purchases += 1
        return hit


def build_guarded_engine(
    store: TaskStore,
    screen: GuardedScreen,
    *,
    target_scope: UiScope | None = None,
    entries: Mapping[str, str] = ENTRIES,
    frame_guard: FrameGuard | None = None,
    coord_cache: LayoutCoordCache | None = None,
    unknown_log: list[dict[str, Any]] | None = None,
    sense_fn: Any = None,
) -> TaskEngine:
    """TaskEngine adapter enforcing freshness, occlusion, scope, layout, and gray-layout guards."""
    scope = target_scope or screen.scope
    guard = frame_guard or FrameGuard()
    cache = coord_cache or LayoutCoordCache()
    probe = sense_fn or screen.sense

    def discover(t):
        raw = probe()
        accepted, effective = guard.accept(raw)
        if not accepted:
            return effective
        if (effective.get("page") == "home"
                and _unique_entry(effective, entries) is None
                and effective.get("controls")
                and not set(effective["controls"]).intersection(entries.values())
                and unknown_log is not None):
            unknown_log.append(sanitize_unknown_layout_obs(effective))
        return effective

    def guarded_tap(t, control_key: str, new_state: str) -> TransitionResult:
        fresh = screen.sense()
        if not check_scope(t.obs, scope) or not check_scope(fresh, scope):
            return TransitionResult(t.state, effect_delivered=False, error_code="SCOPE_MISMATCH")
        if is_occluded(t.obs, control_key) or is_occluded(fresh, control_key):
            return TransitionResult(t.state, effect_delivered=False, error_code="UI_OCCLUDED")
        obs_layout = _normalize_layout(t.obs.get("layout"))
        fresh_layout = _normalize_layout(fresh.get("layout"))
        if obs_layout is None or fresh_layout is None or obs_layout != fresh_layout:
            if fresh_layout is not None:
                cache.get(fresh_layout, control_key)
            return TransitionResult(t.state, effect_delivered=False, error_code="LAYOUT_CHANGED")
        if fresh.get("frame_seq") != t.obs.get("frame_seq"):
            return TransitionResult(t.state, effect_delivered=False, error_code="STALE_UI")
        coord = cache.resolve(fresh, control_key)
        if coord is None:
            return TransitionResult(t.state, effect_delivered=False, error_code="NO_UNIQUE_ENTRY")
        hit = screen.tap_at(coord[0], coord[1], expected_control=control_key)
        if hit != control_key:
            return TransitionResult(t.state, effect_delivered=False, error_code="TAP_MISS")
        t.obs = screen.sense()
        guard.accept(t.obs)
        return TransitionResult(new_state)

    def actions(t):
        if not check_scope(t.obs, scope):
            return []
        if is_occluded(t.obs):
            return []
        entry_key = _unique_entry(t.obs, entries)
        if t.state == "home" and entry_key and not is_occluded(t.obs, entry_key):
            return [ActionSpec("open_player", "Open the current player",
                               lambda s, p: guarded_tap(s, entry_key, "player"))]
        if (t.state == "home"
                and list(t.obs.get("controls") or ()).count("confirm.buy") == 1
                and not is_occluded(t.obs, "confirm.buy")):
            return [ActionSpec("confirm_buy", "Confirm purchase at observed price",
                               lambda s, p: guarded_tap(s, "confirm.buy", "purchased"),
                               side_effect="destructive")]
        return []

    def verify(t):
        fresh = screen.sense()
        if not check_scope(fresh, scope):
            return False, "SCOPE_MISMATCH: wrong display, window, or session", {}
        if t.state == "purchased":
            ok = screen.purchases == 1 and screen.wrong_taps == 0
            return ok, "purchase confirmed" if ok else "PURCHASE_MISMATCH: unexpected state", {}
        ok = fresh.get("page") == "player" and screen.opens == 1 and screen.wrong_taps == 0
        return ok, "player opened once" if ok else "OPEN_MISMATCH: player not opened cleanly", {}

    return TaskEngine(store, "home", actions, verify, discoverer=discover)


def build_label_conflict_engine(
    store: TaskStore,
    ui_state: dict[str, Any],
) -> TaskEngine:
    """Engine refusing high-risk actions on a11y-vs-OCR conflict with budgeted escalation."""
    def discover(t):
        return {
            "a11y_label": ui_state.get("a11y_label"),
            "ocr_label": ui_state.get("ocr_label"),
            "vision_budget": ui_state.get("vision_budget", 0),
            "vision_verified": bool(ui_state.get("vision_verified", False)),
        }

    def confirm_delete(t, p):
        decision = resolve_label_conflict(
            ui_state, high_risk=True, vision_budget=int(ui_state.get("vision_budget", 0))
        )
        if not decision["allow_action"] and not ui_state.get("vision_verified"):
            return TransitionResult(t.state, effect_delivered=False, error_code=decision["error_code"])
        ui_state["high_risk_calls"] = ui_state.get("high_risk_calls", 0) + 1
        return TransitionResult("deleted", facts={"deleted": True})

    def escalate_vision(t, p):
        budget = int(ui_state.get("vision_budget", 0))
        if budget <= 0:
            return TransitionResult(t.state, effect_delivered=False, error_code="HUMAN_CHECK_REQUIRED")
        ui_state["vision_budget"] = budget - 1
        ui_state["vision_calls"] = ui_state.get("vision_calls", 0) + 1
        resolved = bool(ui_state.get("vision_confirms", False))
        ui_state["vision_verified"] = resolved
        t.obs["vision_budget"] = ui_state["vision_budget"]
        t.obs["vision_verified"] = resolved
        if not resolved:
            return TransitionResult(
                t.state,
                effect_delivered=True,
                error_code="HUMAN_CHECK_REQUIRED" if ui_state["vision_budget"] == 0 else "VISION_UNCERTAIN",
            )
        return TransitionResult("verified_label", facts={"vision_verified": True})

    def actions(t):
        if t.state == "deleted":
            return []
        decision = resolve_label_conflict(
            t.obs, high_risk=True, vision_budget=int(ui_state.get("vision_budget", 0))
        )
        if t.obs.get("vision_verified") or decision["allow_action"]:
            return [ActionSpec("confirm_delete", "Execute high-risk delete",
                               confirm_delete, side_effect="destructive")]
        if int(ui_state.get("vision_budget", 0)) > 0:
            return [ActionSpec("verify_local_vision", "Verify label with local vision",
                               escalate_vision, side_effect="read",
                               cost_class="vision", requires_explicit_gate=True)]
        return []

    def verify(t):
        ok = t.state == "deleted" and ui_state.get("high_risk_calls", 0) == 1
        return ok, "high-risk action verified" if ok else "HUMAN_CHECK_REQUIRED: unresolved label conflict", {}

    return TaskEngine(store, "review", actions, verify, discoverer=discover)


if __name__ == "__main__":
    main()
