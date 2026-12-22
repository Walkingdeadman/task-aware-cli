"""Response budget, redaction, tail-reading, and visual-cost tests (L02-L08)."""

from __future__ import annotations

import json
import tempfile
import tracemalloc
import unittest
from pathlib import Path

from examples.compact_report import (
    VisualObservation,
    compare_key_strategies,
    find_leaked_markers,
    measure_payload_budget,
    read_trace_tail,
    run_bounded_history_recovery,
    sanitize_error_bundle,
    summarize_payload_sizes,
    summarize_visual_vs_control,
)


class ResponseBudgetTests(unittest.TestCase):
    def test_l02_redacts_synthetic_markers_across_all_surfaces(self):
        secret = "DEMO_SECRET_MARKER"
        token = "DEMO_TOKEN_EXAMPLE"
        bundle = sanitize_error_bundle(
            error_summary=f"downstream error carrying {secret}",
            stdout_view={"err": "UPSTREAM", "msg": f"token={token}", "nested": [secret]},
            trace_events=[
                {"op": "reject", "error_code": "UPSTREAM", "msg": f"Bearer {token}"},
                {"op": "resp", "facts": {"note": f"password={secret}"}},
            ],
            learn_report={
                "proposals": [{"kind": "new_recovery_rule", "evidence": f"saw {secret} and {token}"}]
            },
        )
        self.assertGreaterEqual(bundle["redacted_count"], 5)
        for surface in ("error_summary", "stdout_view", "trace_events", "learn_report"):
            with self.subTest(surface=surface):
                self.assertEqual(find_leaked_markers(bundle[surface], [secret, token]), [])

    def test_l03_tail_stats_surface_outlier_hidden_by_mean(self):
        sizes = [50] * 100 + [5000]
        stats = summarize_payload_sizes(sizes, budget=260)
        self.assertLess(stats["mean"], stats["budget"])
        self.assertEqual(stats["max"], 5000)
        self.assertEqual(stats["p95"], 50)
        self.assertEqual(stats["over_budget_count"], 1)
        self.assertAlmostEqual(stats["over_budget_rate"], round(1 / 101, 4))

        # When >= 5% exceed budget, p95 itself crosses the budget threshold.
        tail_heavy = [50] * 18 + [800, 900]
        stats2 = summarize_payload_sizes(tail_heavy, budget=260)
        self.assertGreater(stats2["p95"], stats2["budget"])
        self.assertEqual(stats2["over_budget_count"], 2)

        with self.assertRaises(ValueError):
            summarize_payload_sizes([10], budget=-1)
        with self.assertRaises(ValueError):
            summarize_payload_sizes([True], budget=10)

    def test_l04_exact_utf8_bytes_and_separate_tokenizer_counts(self):
        payload = {"msg": "中文测试 😀 e\u0301\nnext\tline \"quoted\" \\slash"}
        info = measure_payload_budget(payload)
        raw_bytes = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertEqual(info["utf8_bytes"], raw_bytes)
        self.assertNotEqual(info["utf8_bytes"], info["char_len"])
        self.assertNotEqual(info["utf8_bytes"], info["escaped_ascii_bytes"])
        self.assertIsNone(info["measured_tokens"])
        self.assertEqual(info["measured_tokens_source"], "unavailable")
        self.assertGreater(info["approx_tokens"], 0)

        with_tok = measure_payload_budget(payload, tokenizer=lambda s: 42)
        self.assertEqual(with_tok["measured_tokens"], 42)
        self.assertEqual(with_tok["measured_tokens_source"], "custom_tokenizer")
        self.assertNotEqual(with_tok["approx_tokens"], with_tok["measured_tokens"])

        with self.assertRaises(ValueError):
            measure_payload_budget(payload, tokenizer=lambda s: True)

    def test_l05_bounded_history_recovers_doc_id_from_facts(self):
        bounded = run_bounded_history_recovery(history_limit=8, total_reads=10, doc_id="DOC-001")
        unlimited = run_bounded_history_recovery(history_limit=None, total_reads=10, doc_id="DOC-001")

        self.assertEqual(bounded["retained_history_len"], 8)
        self.assertGreater(unlimited["retained_history_len"], bounded["retained_history_len"])
        self.assertLess(bounded["snapshot_bytes"], unlimited["snapshot_bytes"])
        for key in ("resumed_state", "resumed_doc_id", "final_state", "final_doc_id", "done", "goal_verified", "attempts"):
            with self.subTest(key=key):
                self.assertEqual(bounded[key], unlimited[key])
        self.assertTrue(bounded["goal_verified"])

    def test_l06_streaming_tail_matches_full_read_and_bounds_memory(self):
        total_events = 20_000
        tail_limit = 50
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            with trace.open("wb") as fh:
                fh.write(b"legacy header line\n")
                fh.write(b'{"partial": "\xe4\xb8\n')  # invalid UTF-8 fragment
                fh.write(b"[1,2,3]\n")  # non-dict JSON
                for i in range(total_events):
                    size = 5000 if i == total_events - 1 else 60 + (i % 7)
                    fh.write(f'{{"seq":{i},"op":"resp","bytes":{size}}}\n'.encode("utf-8"))

            full_events = []
            full_skipped = 0
            for raw in trace.read_bytes().split(b"\n"):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    row = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    full_skipped += 1
                    continue
                if not isinstance(row, dict):
                    full_skipped += 1
                    continue
                full_events.append(row)
            expected_tail = full_events[-tail_limit:]
            expected_stats = summarize_payload_sizes([e["bytes"] for e in expected_tail], budget=260)

            tracemalloc.start()
            tail_res = read_trace_tail(trace, tail_limit=tail_limit, budget=260)
            _, peak_mem = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            self.assertEqual(tail_res["skipped_lines"], full_skipped)
            self.assertEqual(tail_res["skipped_lines"], 3)
            self.assertEqual(tail_res["total_valid_events"], total_events)
            self.assertEqual(tail_res["retained_count"], tail_limit)
            self.assertEqual(tail_res["events"], expected_tail)
            self.assertEqual(tail_res["bytes_summary"], expected_stats)
            self.assertLess(peak_mem, trace.stat().st_size)

    def test_l07_key_strategies_account_for_overhead_and_accuracy(self):
        cases = [
            {
                "id": "ambiguous_pair",
                "ambiguous": True,
                "short_resp": {"st": "ready", "acts": ["a", "b"]},
                "descriptive_resp": {
                    "state": "ready",
                    "available_actions": [
                        {"id": "a", "description": "safe read-only status probe"},
                        {"id": "b", "description": "destructive delete operation"},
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
                "id": "clear_step_1",
                "ambiguous": False,
                "short_resp": {"st": "step1", "acts": ["next"]},
                "descriptive_resp": {
                    "state": "step1",
                    "available_actions": [{"id": "next", "description": "advance to step 2"}],
                },
                "describe_query": {"op": "actions", "describe": True},
                "describe_resp": {"acts": [{"id": "next", "side_effect": "read"}]},
                "short_correct": True,
                "descriptive_correct": True,
                "on_demand_correct": True,
            },
            {
                "id": "clear_step_2",
                "ambiguous": False,
                "short_resp": {"st": "step2", "acts": ["finish"]},
                "descriptive_resp": {
                    "state": "step2",
                    "available_actions": [{"id": "finish", "description": "complete workflow"}],
                },
                "describe_query": {"op": "actions", "describe": True},
                "describe_resp": {"acts": [{"id": "finish", "side_effect": "read"}]},
                "short_correct": True,
                "descriptive_correct": True,
                "on_demand_correct": True,
            },
        ]
        res = compare_key_strategies(cases)
        short = res["strategies"]["short_keys"]
        desc = res["strategies"]["descriptive_keys"]
        demand = res["strategies"]["on_demand_describe"]

        self.assertLess(short["total_bytes"], desc["total_bytes"])
        self.assertLess(short["decision_accuracy"], desc["decision_accuracy"])
        self.assertEqual(demand["extra_queries"], 1)
        self.assertGreater(demand["description_overhead_bytes"], 0)
        self.assertEqual(demand["decision_accuracy"], 1.0)
        self.assertNotEqual(res["recommended"], "short_keys")
        self.assertEqual(res["recommended"], "on_demand_describe")

    def test_l08_visual_cost_is_separate_from_control_bytes(self):
        control = [{"ok": True, "st": "inspect", "acts": ["confirm"]}]
        full = summarize_visual_vs_control(
            [VisualObservation("full_screen", 1920, 1080, visual_tokens=1200, recognition_error=True)],
            control_payloads=control,
        )
        crop = summarize_visual_vs_control(
            [VisualObservation("cropped_button", 320, 120, visual_tokens=120, recognition_error=False)],
            control_payloads=control,
        )
        self.assertEqual(full["control_plane"], crop["control_plane"])
        self.assertEqual(full["visual"]["image_count"], crop["visual"]["image_count"])
        self.assertGreater(full["visual"]["total_pixels"], crop["visual"]["total_pixels"])
        self.assertGreater(full["visual"]["visual_tokens"], crop["visual"]["visual_tokens"])
        self.assertEqual(full["visual"]["recognition_errors"], 1)
        self.assertEqual(crop["visual"]["recognition_errors"], 0)

        with self.assertRaises(ValueError):
            VisualObservation("bad", -1, 10, visual_tokens=1)
        with self.assertRaises(ValueError):
            VisualObservation("bad_err", 10, 10, visual_tokens=1, recognition_error="false")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
