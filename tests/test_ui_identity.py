"""Identity and multiplicity checks for UI entry controls in examples.player."""
from tempfile import TemporaryDirectory
import unittest

from examples.player import (
    ENTRIES,
    FrameGuard,
    GuardedScreen,
    LayoutCoordCache,
    LayoutSignature,
    Player,
    TrackItem,
    UiScope,
    build_engine,
    build_guarded_engine,
    build_label_conflict_engine,
    register_layout_rule,
    resolve_label_conflict,
    sanitize_unknown_layout_obs,
    verify_queue_advance,
)
from task_aware import ActionSpec, TaskEngine, TaskStore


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


class UiFreshnessAndGuardTests(unittest.TestCase):
    def test_u02_occluded_button_blocks_tap_until_fresh_unoccluded_obs(self):
        bar = ENTRIES["bar"]
        for overlay in ("loading_overlay", "permission_dialog", "floating_layer"):
            with self.subTest(overlay=overlay):
                screen = GuardedScreen(
                    controls=(bar,),
                    bounds={bar: (100, 2200, 300, 2320)},
                    overlays=(overlay,),
                )
                with TemporaryDirectory() as root:
                    engine = build_guarded_engine(TaskStore(root), screen)
                    engine.create("Open player", {}, task_id=f"u02-{overlay}")
                    view = engine.discover(f"u02-{overlay}", replace_obs=True)
                    self.assertEqual(view["acts"], [])
                    res = engine.act(f"u02-{overlay}", "open_player")
                    self.assertFalse(res["ed"])
                    self.assertEqual(screen.opens, 0)
                    self.assertEqual(len(screen.taps), 0)

                    # Clear overlay and re-observe -> succeeds cleanly once.
                    screen.overlays = ()
                    screen.frame_seq += 1
                    view = engine.discover(f"u02-{overlay}", replace_obs=True)
                    self.assertEqual(view["acts"], ["open_player"])
                    engine.act(f"u02-{overlay}", "open_player")
                    verified = engine.verify(f"u02-{overlay}")
                    self.assertTrue(verified["gv"])
                    self.assertEqual(screen.opens, 1)
                    self.assertEqual(screen.wrong_taps, 0)

    def test_u02_overlay_appearing_before_tap_refuses_with_zero_taps(self):
        bar = ENTRIES["bar"]
        screen = GuardedScreen(
            controls=(bar,),
            bounds={bar: (100, 2200, 300, 2320)},
        )
        with TemporaryDirectory() as root:
            engine = build_guarded_engine(TaskStore(root), screen)
            engine.create("Open player", {}, task_id="u02-toctou")
            view = engine.discover("u02-toctou", replace_obs=True)
            self.assertEqual(view["acts"], ["open_player"])
            # Overlay arrives between observe and act.
            screen.overlays = ("loading_overlay",)
            res = engine.act("u02-toctou", "open_player")
            self.assertFalse(res["ed"])
            self.assertEqual(res["err"], "UI_OCCLUDED")
            self.assertEqual(screen.opens, 0)
            self.assertEqual(len(screen.taps), 0)

    def test_u03_out_of_order_late_frame_is_discarded(self):
        guard = FrameGuard()
        screen = GuardedScreen(
            controls=("confirm.buy",),
            bounds={"confirm.buy": (200, 1800, 600, 1920)},
            frame_seq=21,
            price=120,
        )
        frame_21 = screen.sense()
        frame_20 = dict(frame_21)
        frame_20["frame_seq"] = 20
        frame_20["price"] = 19
        frame_20["controls"] = ["confirm.buy", "promo.expired"]
        frames = iter([frame_21, frame_20])

        with TemporaryDirectory() as root:
            engine = build_guarded_engine(
                TaskStore(root),
                screen,
                frame_guard=guard,
                sense_fn=lambda: next(frames),
            )
            engine.create("Confirm purchase", {}, task_id="u03")
            v1 = engine.discover("u03", replace_obs=True)
            self.assertEqual(v1["discovered"]["frame_seq"], 21)
            self.assertEqual(v1["discovered"]["price"], 120)

            # Late frame 20 arrives with old price and removed button.
            v2 = engine.discover("u03", replace_obs=True)
            self.assertEqual(v2["discovered"]["frame_seq"], 21)
            self.assertEqual(v2["discovered"]["price"], 120)
            self.assertNotIn("promo.expired", v2["discovered"]["controls"])
            self.assertEqual(guard.dropped_seqs, [20])

            # Same-sequence frame with mutated payload must also be rejected.
            mutated_21 = dict(frame_21)
            mutated_21["price"] = 1
            accepted, effective = guard.accept(mutated_21)
            self.assertFalse(accepted)
            self.assertEqual(effective["price"], 120)
            self.assertEqual(guard.dropped_seqs, [20, 21])

    def test_u04_dual_display_binds_display_window_and_session(self):
        bar = ENTRIES["bar"]
        scope_a = UiScope("display-0", "win-a", "sess-1")
        scope_b = UiScope("display-1", "win-a", "sess-1")
        screen_a = GuardedScreen(
            controls=(bar,),
            bounds={bar: (100, 2200, 300, 2320)},
            scope=scope_a,
        )
        screen_b = GuardedScreen(
            controls=(bar,),
            bounds={bar: (100, 2200, 300, 2320)},
            scope=scope_b,
        )
        with TemporaryDirectory() as root:
            engine = build_guarded_engine(TaskStore(root), screen_a, target_scope=scope_a)
            engine.create("Open on display 0", {}, task_id="u04-hit")
            view = engine.discover("u04-hit", replace_obs=True)
            self.assertEqual(view["acts"], ["open_player"])
            engine.act("u04-hit", "open_player")
            self.assertTrue(engine.verify("u04-hit")["gv"])
            self.assertEqual(screen_a.opens, 1)
            self.assertEqual(screen_b.opens, 0)
            self.assertEqual(len(screen_b.taps), 0)

        # Mismatch on any single scope field rejects with zero taps on both screens.
        for wrong_scope in (
            UiScope("display-1", "win-a", "sess-1"),
            UiScope("display-0", "win-b", "sess-1"),
            UiScope("display-0", "win-a", "sess-2"),
        ):
            with self.subTest(wrong_scope=wrong_scope):
                other = GuardedScreen(
                    controls=(bar,),
                    bounds={bar: (100, 2200, 300, 2320)},
                    scope=wrong_scope,
                )
                with TemporaryDirectory() as root:
                    engine = build_guarded_engine(TaskStore(root), other, target_scope=scope_a)
                    engine.create("Open on display 0", {}, task_id="u04-mismatch")
                    view = engine.discover("u04-mismatch", replace_obs=True)
                    self.assertEqual(view["acts"], [])
                    res = engine.act("u04-mismatch", "open_player")
                    self.assertFalse(res["ed"])
                    self.assertEqual(other.opens, 0)
                    self.assertEqual(len(other.taps), 0)

    def test_u05_layout_change_invalidates_cached_coords_and_reidentifies(self):
        bar = ENTRIES["bar"]
        portrait = LayoutSignature("portrait", "full", 1.0, (1080, 2400))
        changes = (
            ("rotation", LayoutSignature("landscape", "full", 1.0, (2400, 1080)),
             {bar: (1800, 860, 2100, 980), "danger.delete": (100, 2200, 300, 2320)}),
            ("split_screen", LayoutSignature("portrait", "split", 1.0, (1080, 1200)),
             {bar: (600, 960, 880, 1080), "danger.delete": (100, 2200, 300, 2320)}),
            ("font_scale", LayoutSignature("portrait", "full", 1.5, (1080, 2400)),
             {bar: (100, 1600, 420, 1780), "danger.delete": (100, 2200, 300, 2320)}),
        )
        for label, new_layout, new_bounds in changes:
            with self.subTest(change=label):
                cache = LayoutCoordCache()
                screen = GuardedScreen(
                    controls=(bar, "danger.delete"),
                    bounds={bar: (100, 2200, 300, 2320), "danger.delete": (500, 2200, 700, 2320)},
                    layout=portrait,
                )
                self.assertEqual(cache.resolve(screen.sense(), bar), (200, 2260))

                with TemporaryDirectory() as root:
                    engine = build_guarded_engine(TaskStore(root), screen, coord_cache=cache)
                    engine.create("Open player", {}, task_id=f"u05-{label}")
                    engine.discover(f"u05-{label}", replace_obs=True)

                    # Layout changes; old coord now points at danger.delete.
                    screen.layout = new_layout
                    screen.bounds = new_bounds
                    screen.frame_seq += 1
                    stale = engine.act(f"u05-{label}", "open_player")
                    self.assertFalse(stale["ed"])
                    self.assertEqual(stale["err"], "LAYOUT_CHANGED")
                    self.assertEqual(screen.wrong_taps, 0)
                    self.assertEqual(len(screen.taps), 0)
                    self.assertIsNone(cache.get(new_layout, bar))
                    self.assertGreaterEqual(cache.invalidations, 1)

                    # Re-observe under new layout -> re-identifies and taps new center.
                    view = engine.discover(f"u05-{label}", replace_obs=True)
                    self.assertEqual(view["acts"], ["open_player"])
                    engine.act(f"u05-{label}", "open_player")
                    self.assertTrue(engine.verify(f"u05-{label}")["gv"])
                    self.assertEqual(screen.opens, 1)
                    self.assertEqual(screen.wrong_taps, 0)
                    self.assertEqual(screen.taps[-1]["hit"], bar)

    def test_u06_a11y_ocr_conflict_refuses_high_risk_and_respects_budget(self):
        decision_with_budget = resolve_label_conflict(
            {"a11y_label": "Delete all", "ocr_label": "Cancel"},
            high_risk=True,
            vision_budget=1,
        )
        self.assertFalse(decision_with_budget["allow_action"])
        self.assertEqual(decision_with_budget["error_code"], "LABEL_CONFLICT")
        self.assertEqual(decision_with_budget["escalate_to"], "local_vision")

        decision_no_budget = resolve_label_conflict(
            {"a11y_label": "Delete all", "ocr_label": "Cancel"},
            high_risk=True,
            vision_budget=0,
        )
        self.assertFalse(decision_no_budget["allow_action"])
        self.assertEqual(decision_no_budget["escalate_to"], "human_check")

        # Budgeted escalation via TaskEngine keeps vision action non-auto-eligible.
        ui_state = {
            "a11y_label": "Archive",
            "ocr_label": "Delete",
            "vision_budget": 1,
            "vision_confirms": False,
            "high_risk_calls": 0,
            "vision_calls": 0,
        }
        with TemporaryDirectory() as root:
            engine = build_label_conflict_engine(TaskStore(root), ui_state)
            engine.create("Review action", {}, task_id="u06-exhaust")
            view = engine.discover("u06-exhaust", replace_obs=True)
            self.assertEqual(view["acts"], ["verify_local_vision"])
            blocked = engine.act("u06-exhaust", "confirm_delete")
            self.assertFalse(blocked["ed"])
            self.assertEqual(ui_state["high_risk_calls"], 0)

            res = engine.act("u06-exhaust", "verify_local_vision")
            self.assertEqual(ui_state["vision_calls"], 1)
            self.assertEqual(ui_state["vision_budget"], 0)
            self.assertEqual(res["err"], "HUMAN_CHECK_REQUIRED")
            self.assertEqual(res["acts"], [])
            self.assertFalse(engine.verify("u06-exhaust")["gv"])
            self.assertEqual(ui_state["high_risk_calls"], 0)

        # Vision confirmation within budget allows exactly one high-risk execution.
        ui_confirmed = {
            "a11y_label": "Delete",
            "ocr_label": "Cancel",
            "vision_budget": 1,
            "vision_confirms": True,
            "high_risk_calls": 0,
            "vision_calls": 0,
        }
        with TemporaryDirectory() as root:
            engine = build_label_conflict_engine(TaskStore(root), ui_confirmed)
            engine.create("Review action", {}, task_id="u06-ok")
            engine.discover("u06-ok", replace_obs=True)
            engine.act("u06-ok", "verify_local_vision")
            engine.act("u06-ok", "confirm_delete")
            self.assertTrue(engine.verify("u06-ok")["gv"])
            self.assertEqual(ui_confirmed["high_risk_calls"], 1)

        # Verify engine ActionSpec marks vision cost class as non-auto-eligible.
        vision_spec = ActionSpec(
            "verify_local_vision", "Verify label", lambda s, p: None,
            safe_auto=True, side_effect="read", cost_class="vision", requires_explicit_gate=True,
        )
        self.assertFalse(vision_spec.auto_eligible)

    def test_u07_duplicate_titles_verify_queue_and_track_id_once(self):
        queue = (
            TrackItem("trk-001", "Track A"),
            TrackItem("trk-002", "Track A"),
            TrackItem("trk-003", "Track A"),
        )
        # Normal single advance: same title, different track_id, index +1.
        ok, _, facts, err = verify_queue_advance(
            "q-1", 0, "trk-001",
            {"queue_id": "q-1", "queue": queue, "queue_index": 1, "track_id": "trk-002", "title": "Track A"},
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(facts["track_id"], "trk-002")

        # No-op with identical title must fail.
        ok, _, _, err = verify_queue_advance(
            "q-1", 0, "trk-001",
            {"queue_id": "q-1", "queue": queue, "queue_index": 0, "track_id": "trk-001", "title": "Track A"},
        )
        self.assertFalse(ok)
        self.assertEqual(err, "TRACK_SKIP_COUNT_MISMATCH")

        # Double skip with identical title must fail.
        ok, _, _, err = verify_queue_advance(
            "q-1", 0, "trk-001",
            {"queue_id": "q-1", "queue": queue, "queue_index": 2, "track_id": "trk-003", "title": "Track A"},
        )
        self.assertFalse(ok)
        self.assertEqual(err, "TRACK_SKIP_COUNT_MISMATCH")

        # Mismatched track_id at index 1 must fail.
        ok, _, _, err = verify_queue_advance(
            "q-1", 0, "trk-001",
            {"queue_id": "q-1", "queue": queue, "queue_index": 1, "track_id": "trk-999", "title": "Track A"},
        )
        self.assertFalse(ok)
        self.assertEqual(err, "TRACK_IDENTITY_MISMATCH")

        # Replaced queue must fail.
        ok, _, _, err = verify_queue_advance(
            "q-1", 0, "trk-001",
            {"queue_id": "q-2", "queue": queue, "queue_index": 1, "track_id": "trk-002", "title": "Track A"},
        )
        self.assertFalse(ok)
        self.assertEqual(err, "QUEUE_CHANGED")

    def test_u08_unseen_gray_layout_logs_sanitized_obs_without_auto_rule(self):
        before_entries = dict(ENTRIES)
        unknown_log = []
        gray_key = "overlay.mini_bar.v2"
        screen = GuardedScreen(
            controls=(gray_key, "user_token_xyz", "demo@example.invalid"),
            bounds={gray_key: (100, 2100, 400, 2220)},
            app_version="2.4.0",
            layout_id="gray.variant_b",
        )
        raw_obs = screen.sense()
        raw_obs["account_email"] = "demo@example.invalid"
        raw_obs["auth_token"] = "FAKE_TOKEN_123"
        raw_obs["raw_text"] = "Private playlist name"

        sanitized = sanitize_unknown_layout_obs(raw_obs)
        self.assertEqual(sanitized["app_version"], "2.4.0")
        self.assertEqual(sanitized["layout_id"], "gray.variant_b")
        self.assertEqual(sanitized["reason"], "UNKNOWN_GRAY_LAYOUT")
        self.assertFalse(sanitized["rule_synthesized"])
        self.assertEqual(sanitized["control_keys"], [gray_key, "<redacted>", "<redacted>"])
        self.assertNotIn("account_email", sanitized)
        self.assertNotIn("auth_token", sanitized)
        self.assertNotIn("raw_text", sanitized)
        self.assertNotIn("bounds", sanitized)
        self.assertNotIn("FAKE_TOKEN_123", repr(sanitized))
        self.assertNotIn("demo@example.invalid", repr(sanitized))

        with TemporaryDirectory() as root:
            engine = build_guarded_engine(TaskStore(root), screen, unknown_log=unknown_log)
            engine.create("Open player", {}, task_id="u08")
            view = engine.discover("u08", replace_obs=True)
            self.assertEqual(view["acts"], [])
            self.assertEqual(screen.opens, 0)
            self.assertEqual(len(unknown_log), 1)
            self.assertFalse(unknown_log[0]["rule_synthesized"])
            self.assertEqual(ENTRIES, before_entries)

        # Cannot enable rule without offline regression pass.
        with self.assertRaises(ValueError):
            register_layout_rule(ENTRIES, "gray_b", gray_key, regression_passed=False)
        self.assertEqual(ENTRIES, before_entries)

        # After offline regression passes, explicit opt-in enables the variant.
        updated = register_layout_rule(ENTRIES, "gray_b", gray_key, regression_passed=True)
        self.assertEqual(ENTRIES, before_entries)
        gray_screen = GuardedScreen(
            controls=(gray_key,),
            bounds={gray_key: (100, 2100, 400, 2220)},
            app_version="2.4.0",
            layout_id="gray.variant_b",
            entry_controls=frozenset(updated.values()),
        )
        with TemporaryDirectory() as root:
            engine = build_guarded_engine(TaskStore(root), gray_screen, entries=updated)
            engine.create("Open player", {}, task_id="u08-after")
            view = engine.discover("u08-after", replace_obs=True)
            self.assertEqual(view["acts"], ["open_player"])
            engine.act("u08-after", "open_player")
            self.assertTrue(engine.verify("u08-after")["gv"])
            self.assertEqual(gray_screen.opens, 1)
