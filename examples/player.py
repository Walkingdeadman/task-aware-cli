"""One semantic task across different layouts. Run python3 -m examples.player.

Synthetic UI only. The adapter, not the engine, checks freshness and interprets
controls. No phone, credentials, screenshot, network or model is involved.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from tempfile import TemporaryDirectory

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


if __name__ == "__main__":
    main()
