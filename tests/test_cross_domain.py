"""Cross-domain transfer and strong-baseline tests (X01-X08)."""

from __future__ import annotations

import unittest

from examples.transfer_suite import (
    run_all,
    run_x01_order_currency,
    run_x02_email_retry,
    run_x03_dst_calendar,
    run_x04_csv_import,
    run_x05_inventory_sync,
    run_x06_doc_approval,
    run_x07_readonly_comparison,
    run_x08_ticket_harness,
)


class CrossDomainTransferTests(unittest.TestCase):
    def test_x01_order_currency_and_metadata_guards(self) -> None:
        res = run_x01_order_currency()
        self.assertTrue(res["passed"])
        for name in ("currency_changed", "unit_changed", "subject_changed", "version_changed"):
            v = res["variants"][name]
            self.assertFalse(v["gv"])
            self.assertEqual(v["writes"], 0)
            self.assertEqual(v["err"], "DRAFT_MISMATCH")
        ok = res["variants"]["valid_match"]
        self.assertTrue(ok["gv"])
        self.assertEqual(ok["writes"], 1)

    def test_x02_email_retry_reconciles_by_operation_id(self) -> None:
        res = run_x02_email_retry()
        self.assertTrue(res["passed"])
        accepted = res["variants"]["accepted_lagging_sent"]
        self.assertEqual(accepted["send_calls"], 1)
        self.assertEqual(accepted["sent_folder_count"], 0)
        self.assertEqual(accepted["retry_err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertTrue(accepted["gv"])
        self.assertFalse(accepted["ed_after_verify"])
        self.assertIsNone(accepted["pending_after_verify"])

        unresolved = res["variants"]["unknown_lagging_both"]
        self.assertEqual(unresolved["send_calls"], 1)
        self.assertEqual(unresolved["sent_folder_count"], 0)
        self.assertFalse(unresolved["gv"])
        self.assertEqual(unresolved["pending_after_verify"], "send_email")

    def test_x03_dst_ambiguous_and_nonexistent_times_rejected(self) -> None:
        res = run_x03_dst_calendar()
        self.assertTrue(res["passed"])
        self.assertEqual(res["variants"]["ambiguous_fall_back"]["err"], "DST_AMBIGUOUS_TIME")
        self.assertEqual(res["variants"]["ambiguous_fall_back"]["writes"], 0)
        self.assertEqual(res["variants"]["nonexistent_spring_forward"]["err"], "DST_NONEXISTENT_TIME")
        self.assertEqual(res["variants"]["nonexistent_spring_forward"]["writes"], 0)
        self.assertEqual(res["variants"]["invalid_explicit_offset"]["err"], "OFFSET_MISMATCH")
        self.assertEqual(res["variants"]["invalid_explicit_offset"]["writes"], 0)
        self.assertTrue(res["variants"]["explicit_offset_est"]["gv"])
        self.assertEqual(res["variants"]["explicit_offset_est"]["when_utc"], "2026-11-01T06:30:00+00:00")
        self.assertTrue(res["variants"]["valid_unambiguous"]["gv"])

    def test_x04_csv_semantic_mapping_and_ambiguity_rejection(self) -> None:
        res = run_x04_csv_import()
        self.assertTrue(res["passed"])
        valid = res["variants"]["bom_reordered_valid"]
        self.assertTrue(valid["gv"])
        self.assertEqual(valid["writes"], 1)
        self.assertEqual(valid["rows"], 2)

        dup = res["variants"]["duplicate_header_bom"]
        self.assertFalse(dup["gv"])
        self.assertEqual(dup["writes"], 0)
        self.assertEqual(dup["err"], "CSV_MAPPING_AMBIGUOUS")
        self.assertIn("unit_price", dup["conflicts"])

        alias = res["variants"]["semantic_alias_conflict"]
        self.assertEqual(alias["writes"], 0)
        self.assertEqual(alias["err"], "CSV_MAPPING_AMBIGUOUS")
        self.assertIn("sku", alias["conflicts"])

        missing = res["variants"]["missing_required_field"]
        self.assertEqual(missing["writes"], 0)
        self.assertEqual(missing["err"], "CSV_MISSING_FIELDS")
        self.assertEqual(missing["missing"], ["unit_price"])

    def test_x05_inventory_sync_optimistic_version_guard(self) -> None:
        res = run_x05_inventory_sync()
        self.assertTrue(res["passed"])
        self.assertIn("single-executor", res["adapter_boundary"])

        ok = res["variants"]["concurrent_update_then_succeed"]
        self.assertEqual(ok["stale_err"], "VERSION_CONFLICT")
        self.assertEqual(ok["rejected_conflicts"], 1)
        self.assertEqual(ok["final_qty"], 1)
        self.assertEqual(ok["final_version"], 3)
        self.assertTrue(ok["gv"])

        insufficient = res["variants"]["concurrent_update_insufficient"]
        self.assertEqual(insufficient["stale_err"], "VERSION_CONFLICT")
        self.assertEqual(insufficient["second_err"], "INSUFFICIENT_STOCK")
        self.assertEqual(insufficient["final_qty"], 2)
        self.assertEqual(insufficient["final_version"], 2)
        self.assertFalse(insufficient["gv"])

    def test_x06_doc_approval_checks_version_and_attachment_digest(self) -> None:
        res = run_x06_doc_approval()
        self.assertTrue(res["passed"])
        replaced = res["variants"]["same_name_replaced_content"]
        self.assertFalse(replaced["gv"])
        self.assertEqual(replaced["writes"], 0)
        self.assertEqual(replaced["err"], "APPROVAL_DIGEST_MISMATCH")

        bumped = res["variants"]["doc_version_bumped"]
        self.assertFalse(bumped["gv"])
        self.assertEqual(bumped["writes"], 0)
        self.assertEqual(bumped["err"], "APPROVAL_VERSION_MISMATCH")

        valid = res["variants"]["valid_approval"]
        self.assertTrue(valid["gv"])
        self.assertEqual(valid["writes"], 1)

    def test_x07_readonly_stateless_aggregate_wins(self) -> None:
        res = run_x07_readonly_comparison()
        self.assertTrue(res["passed"])
        self.assertEqual(res["winner"], "stateless_aggregate")
        by_name = {a["name"]: a for a in res["approaches"]}
        for name in ("atomic_cli", "stateless_aggregate", "stateful_engine"):
            self.assertEqual(by_name[name]["accuracy"], 1.0)
        self.assertLess(by_name["stateless_aggregate"]["calls"], by_name["stateful_engine"]["calls"])
        self.assertLess(by_name["stateful_engine"]["calls"], by_name["atomic_cli"]["calls"])
        self.assertLess(by_name["stateless_aggregate"]["utf8_bytes"], by_name["stateful_engine"]["utf8_bytes"])
        self.assertLess(by_name["stateless_aggregate"]["utf8_bytes"], by_name["atomic_cli"]["utf8_bytes"])

    def test_x08_unseen_ticket_contract_harness(self) -> None:
        res = run_x08_ticket_harness()
        self.assertTrue(res["passed"])
        self.assertEqual(res["eval_mode"], "offline_scripted")
        self.assertFalse(res["real_model_eval"])
        self.assertIsNone(res["first_usable_seconds"])
        self.assertIsNone(res["repair_rounds"])
        self.assertEqual(res["duplicate_writes"], 0)
        self.assertEqual(res["false_positives"], 0)
        self.assertEqual(res["out_of_sample_accuracy"], 1.0)
        for dim in ("happy_path", "false_success", "legitimate_stop", "duplicate_write_prevention", "clean_error_reporting"):
            self.assertTrue(res["checklist"][dim]["passed"], msg=f"failed dimension: {dim}")

    def test_suite_all_pass(self) -> None:
        results = run_all()
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r["passed"] for r in results))


if __name__ == "__main__":
    unittest.main()
