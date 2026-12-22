"""Identity and multiplicity checks for UI entry controls in examples.player."""
from tempfile import TemporaryDirectory
import unittest

from examples.player import ENTRIES, Player, build_engine
from task_aware import TaskStore


class UiIdentityTests(unittest.TestCase):
    def _discover_and_maybe_open(self, controls, page="home", task_id="ui-identity"):
        player = Player(controls, page=page)
        with TemporaryDirectory() as root:
            engine = build_engine(TaskStore(root), player)
            engine.create("Advance from track 1 to track 2", {"target": 2}, task_id=task_id)
            view = engine.discover(task_id, replace_obs=True)
            if "open_player" in view["acts"]:
                engine.act(task_id, "open_player")
            return view, player

    def test_duplicate_identical_control_is_ambiguous(self):
        for name, control in ENTRIES.items():
            for controls in (
                (control, control),
                (control, "header.title", control),
                (control, control, control),
            ):
                with self.subTest(layout=name, controls=controls):
                    view, player = self._discover_and_maybe_open(controls, task_id=f"dup-{name}")
                    self.assertNotIn("open_player", view["acts"])
                    self.assertEqual(view["acts"], [])
                    self.assertEqual(player.opens, 0)
                    self.assertEqual(player.page, "home")

    def test_unique_control_still_opens_and_advances(self):
        for name, control in ENTRIES.items():
            for controls in ((control,), ("header.title", control, "other.button")):
                with self.subTest(layout=name, controls=controls):
                    player = Player(controls)
                    with TemporaryDirectory() as root:
                        engine = build_engine(TaskStore(root), player)
                        engine.create("Advance from track 1 to track 2", {"target": 2}, task_id=f"uniq-{name}")
                        view = engine.discover(f"uniq-{name}", replace_obs=True)
                        self.assertEqual(view["acts"], ["open_player"])
                        view = engine.act(f"uniq-{name}", "open_player")
                        self.assertEqual(player.opens, 1)
                        self.assertEqual(player.page, "player")
                        self.assertEqual(view["acts"], ["next_track"])
                        engine.act(f"uniq-{name}", "next_track")
                        verified = engine.verify(f"uniq-{name}")
                        self.assertTrue(verified["gv"])
                        self.assertEqual(player.track, 2)

    def test_cross_layout_ambiguity_never_opens(self):
        bar, corner, flt = ENTRIES["bar"], ENTRIES["corner"], ENTRIES["float"]
        for controls in (
            (bar, corner),
            (bar, flt),
            (corner, flt),
            (bar, corner, flt),
            (bar, corner, bar),
        ):
            with self.subTest(controls=controls):
                view, player = self._discover_and_maybe_open(controls, task_id="cross-ambig")
                self.assertNotIn("open_player", view["acts"])
                self.assertEqual(view["acts"], [])
                self.assertEqual(player.opens, 0)

    def test_non_home_and_unknown_controls_never_open(self):
        view, player = self._discover_and_maybe_open((ENTRIES["bar"],), page="settings")
        self.assertEqual(view["acts"], [])
        self.assertEqual(player.opens, 0)

        view, player = self._discover_and_maybe_open(("unknown.one", "unknown.two"))
        self.assertEqual(view["acts"], [])
        self.assertEqual(player.opens, 0)
