"""Offline tests for batch file safety, downloads, and paged exports (B01-B08)."""

from __future__ import annotations

import tempfile
import unicodedata
import unittest
from pathlib import Path

from examples.batch_files import (
    BatchCrashError,
    ExportPage,
    PartialEvidence,
    RemoteObject,
    SimulatedDownloadServer,
    SyncBatchState,
    build_move_engine,
    build_move_plan,
    execute_move_plan,
    export_all_pages,
    quarantine_if_conflict,
    reconcile_move_status,
    resolve_quarantine,
    resume_download,
    scan_sources,
    sha256_bytes,
    sha256_file,
    sync_items_atomic,
)
from task_aware import TaskStore


class BatchFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        self.quarantine = self.root / "quarantine"
        self.state_dir = self.root / "state"
        self.src.mkdir()
        self.dst.mkdir()

    # B01: Crash after 7 of 20 moves before cursor write -> reconcile by identity.
    def test_b01_crash_after_seven_moves_reconciles_exact_twenty(self) -> None:
        entries = []
        expected = {}
        for i in range(1, 21):
            name = f"doc-{i:02d}.txt"
            payload = f"payload-{i:02d}".encode("utf-8")
            (self.src / name).write_bytes(payload)
            file_id = f"f-{i:02d}"
            entries.append((file_id, name, 1))
            expected[name] = payload

        records = scan_sources(entries, self.src, self.dst)
        plan = build_move_plan(records)
        engine = build_move_engine(TaskStore(self.state_dir), plan, crash_after=7)
        engine.create("Move 20 files safely", {"plan_id": plan.plan_id}, task_id="b01")

        with self.assertRaises(BatchCrashError):
            engine.act("b01", "execute_plan")

        # Cold restart must block blind replay while outcome is unknown.
        restarted = build_move_engine(TaskStore(self.state_dir), plan)
        resumed = restarted.resume("b01")
        self.assertEqual(resumed["err"], "PENDING_OUTCOME_UNKNOWN")
        self.assertEqual(resumed["acts"], [])
        self.assertEqual(len(list(self.dst.iterdir())), 7)
        self.assertEqual(len(list(self.src.iterdir())), 13)

        # Incomplete batch must stay locked after verify().
        partial_verify = restarted.verify("b01")
        self.assertFalse(partial_verify["gv"])
        self.assertEqual(partial_verify["err"], "INCOMPLETE_BATCH")
        self.assertEqual(restarted.resume("b01")["err"], "PENDING_OUTCOME_UNKNOWN")

        # Reconcile by file identity: only the remaining 13 items move.
        report = execute_move_plan(plan)
        self.assertEqual(len(report.already_moved), 7)
        self.assertEqual(len(report.moved), 13)
        self.assertEqual(report.conflicts, [])
        self.assertEqual(report.overwrites, 0)
        self.assertEqual(report.cursor, 20)

        verified = restarted.verify("b01")
        self.assertTrue(verified["ok"])
        self.assertTrue(verified["gv"])
        self.assertFalse(verified["ed"])  # Original crashed write had no acknowledgement.
        self.assertEqual(len(list(self.src.iterdir())), 0)
        self.assertEqual(
            {p.name: p.read_bytes() for p in self.dst.iterdir()},
            expected,
        )

    def test_b01_source_cleanup_when_copy_finished_before_unlink(self) -> None:
        name = "copied.txt"
        data = b"exact-bytes"
        (self.src / name).write_bytes(data)
        records = scan_sources([("f-1", name, 1)], self.src, self.dst)
        plan = build_move_plan(records)
        # Simulate crash between destination write and source unlink.
        (self.dst / name).write_bytes(data)

        report = execute_move_plan(plan)
        self.assertEqual(report.source_cleaned, ["f-1"])
        self.assertEqual(report.moved, [])
        self.assertFalse((self.src / name).exists())
        self.assertEqual((self.dst / name).read_bytes(), data)

    # B02: Same-named attachments with different contents -> quarantine conflict.
    def test_b02_quarantine_conflict_keeps_originals_until_choice(self) -> None:
        incoming = self.src / "invoice.pdf"
        existing = self.dst / "invoice.pdf"
        incoming.write_bytes(b"new-version-bytes")
        existing.write_bytes(b"old-version-bytes")

        record = quarantine_if_conflict(incoming, self.dst, self.quarantine, conflict_id="c1")
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record.status, "await_choice")
        self.assertEqual(incoming.read_bytes(), b"new-version-bytes")
        self.assertEqual(existing.read_bytes(), b"old-version-bytes")
        self.assertEqual(record.quarantine_path.read_bytes(), b"new-version-bytes")

        with self.assertRaises(ValueError):
            resolve_quarantine(record, "overwrite_silently")

        # Keep both preserves existing and writes a distinct copy for the incoming file.
        saved_alt = resolve_quarantine(record, "keep_both")
        self.assertEqual(record.status, "resolved")
        self.assertEqual(existing.read_bytes(), b"old-version-bytes")
        self.assertEqual(saved_alt.read_bytes(), b"new-version-bytes")
        self.assertNotEqual(saved_alt, existing)

    # B03: Remote ETag/entity ID changed with identical name and length -> refuse splice.
    def test_b03_resumed_download_rejects_changed_remote_identity(self) -> None:
        old_data = b"0123456789ABCDEF"
        new_data = b"ZZZZ456789ABCDEF"  # Same length (16) and same filename.
        self.assertEqual(len(old_data), len(new_data))

        part = self.root / "archive.bin.part"
        part.write_bytes(old_data[:8])
        evidence = PartialEvidence(
            name="archive.bin",
            entity_id="ent-1",
            etag='"etag-v-old"',
            total_size=len(old_data),
            part_path=part,
            offset=8,
        )
        server = SimulatedDownloadServer(
            RemoteObject(name="archive.bin", entity_id="ent-2", etag='"etag-v-new"', data=new_data)
        )
        dst = self.dst / "archive.bin"
        result = resume_download(server, dst, evidence)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "REMOTE_IDENTITY_CHANGED")
        self.assertTrue(result.discarded_partial)
        self.assertFalse(part.exists())
        self.assertFalse(dst.exists())

    # B04: Server ignores Range and returns full 200 -> reset or abort, never double-append.
    def test_b04_range_ignored_full_200_restarts_cleanly(self) -> None:
        payload = b"FULL-OBJECT-CONTENT-1234567890"
        part = self.root / "file.bin.part"
        part.write_bytes(payload[:10])
        evidence = PartialEvidence(
            name="file.bin",
            entity_id="ent-9",
            etag='"etag-9"',
            total_size=len(payload),
            part_path=part,
            offset=10,
        )
        server = SimulatedDownloadServer(
            RemoteObject(name="file.bin", entity_id="ent-9", etag='"etag-9"', data=payload),
            ignore_range=True,
        )
        dst = self.dst / "file.bin"
        result = resume_download(server, dst, evidence, on_ignore_range="restart")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "RESTARTED_FULL_200")
        self.assertTrue(result.reset_temp)
        self.assertEqual(dst.read_bytes(), payload)
        self.assertEqual(result.digest, sha256_bytes(payload))

    def test_b04_range_ignored_can_abort_without_corrupting(self) -> None:
        payload = b"FULL-OBJECT-CONTENT-1234567890"
        part = self.root / "abort.bin.part"
        part.write_bytes(payload[:10])
        evidence = PartialEvidence(
            name="abort.bin",
            entity_id="ent-9",
            etag='"etag-9"',
            total_size=len(payload),
            part_path=part,
            offset=10,
        )
        server = SimulatedDownloadServer(
            RemoteObject(name="abort.bin", entity_id="ent-9", etag='"etag-9"', data=payload),
            ignore_range=True,
        )
        dst = self.dst / "abort.bin"
        result = resume_download(server, dst, evidence, on_ignore_range="abort")
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "RANGE_IGNORED")
        self.assertTrue(result.discarded_partial)
        self.assertFalse(part.exists())
        self.assertFalse(dst.exists())

    # B05: Duplicate records, case-folding collisions, Unicode NFD/NFC collisions.
    def test_b05_detects_duplicate_casefold_and_unicode_collisions(self) -> None:
        nfc = unicodedata.normalize("NFC", "café.txt")
        nfd = unicodedata.normalize("NFD", "café.txt")
        self.assertNotEqual(nfc, nfd)

        # Write distinct physical sources inside separate subdirectories to simulate batch entries.
        src_a = self.root / "a"
        src_b = self.root / "b"
        src_c = self.root / "c"
        for d in (src_a, src_b, src_c):
            d.mkdir()

        def mkrec(fid: str, name: str, folder: Path, content: bytes):
            p = folder / name
            p.write_bytes(content)
            return scan_sources([(fid, name, 1)], folder, self.dst)[0]

        records = [
            mkrec("f-dup", "dup.txt", src_a, b"same"),
            mkrec("f-dup", "dup.txt", src_a, b"same"),
            mkrec("f-case-1", "Report.txt", src_a, b"upper"),
            mkrec("f-case-2", "report.txt", src_b, b"lower"),
            mkrec("f-nfc", nfc, src_a, b"nfc-bytes"),
            mkrec("f-nfd", nfd, src_c, b"nfd-bytes"),
        ]
        plan = build_move_plan(records, case_sensitive=False, unicode_form="NFC")
        self.assertTrue(plan.has_collisions)
        reasons = {c["reason"] for c in plan.collisions}
        self.assertIn("duplicate_file_id", reasons)
        self.assertIn("duplicate_record", reasons)
        self.assertIn("case_folding_collision", reasons)
        self.assertIn("unicode_normalization_collision", reasons)

        # Execution must refuse to write/overwrite any colliding files.
        report = execute_move_plan(plan)
        self.assertEqual(report.moved, [])
        self.assertEqual(report.overwrites, 0)
        self.assertEqual(list(self.dst.iterdir()), [])

        # Via TaskEngine, collision blocks writes and exposes error code.
        engine = build_move_engine(TaskStore(self.state_dir), plan)
        engine.create("Move colliding batch", task_id="b05")
        view = engine.act("b05", "execute_plan")
        self.assertEqual(view["err"], "PLAN_COLLISION")
        self.assertFalse(view["ed"])
        self.assertFalse(view["gv"])
        self.assertEqual(list(self.dst.iterdir()), [])

    # B06: Source replaced between scan and write -> invalidate plan and re-plan.
    def test_b06_source_change_after_scan_invalidates_plan_and_replans(self) -> None:
        versions = {"f-1": 1}
        src_file = self.src / "notes.txt"
        src_file.write_bytes(b"original-content")

        plan_old = build_move_plan(scan_sources([("f-1", "notes.txt", 1)], self.src, self.dst))

        # External process replaces source after scan.
        src_file.write_bytes(b"externally-replaced-content")
        versions["f-1"] = 2

        engine = build_move_engine(
            TaskStore(self.state_dir),
            plan_old,
            version_lookup=lambda rec: versions[rec.file_id],
        )
        engine.create("Move scanned file", {"plan_id": plan_old.plan_id}, task_id="b06-old")
        res = engine.act("b06-old", "execute_plan")
        self.assertEqual(res["err"], "PLAN_STALE_SOURCE")
        self.assertFalse(res["ed"])
        self.assertFalse((self.dst / "notes.txt").exists())
        self.assertEqual(reconcile_move_status(plan_old, version_lookup=lambda r: versions[r.file_id])["f-1"], "source_changed")

        # Re-plan against current source identity succeeds.
        plan_new = build_move_plan(scan_sources([("f-1", "notes.txt", 2)], self.src, self.dst))
        self.assertNotEqual(plan_new.plan_id, plan_old.plan_id)
        engine_new = build_move_engine(
            TaskStore(self.state_dir),
            plan_new,
            version_lookup=lambda rec: versions[rec.file_id],
        )
        engine_new.create("Move refreshed file", {"plan_id": plan_new.plan_id}, task_id="b06-new")
        engine_new.act("b06-new", "execute_plan")
        verified = engine_new.verify("b06-new")
        self.assertTrue(verified["gv"])
        self.assertEqual((self.dst / "notes.txt").read_bytes(), b"externally-replaced-content")

    # B07: Mid-write ENOSPC preserves old destination and retries only unfinished items.
    def test_b07_enospc_preserves_existing_file_and_retries_unfinished_only(self) -> None:
        item_a = self.dst / "a.txt"
        item_b = self.dst / "b.txt"
        item_c = self.dst / "c.txt"
        item_a.write_bytes(b"old-a")
        item_b.write_bytes(b"old-b-valid-version")
        item_c.write_bytes(b"old-c")

        items = [
            ("a", item_a, b"new-a"),
            ("b", item_b, b"new-b-replacement"),
            ("c", item_c, b"new-c"),
        ]
        state = SyncBatchState()
        sync_items_atomic(items, state, enospc_on_ids=("b",))

        # Item b failed with ENOSPC; previous valid file must remain untouched and no temp left.
        self.assertEqual(state.completed_ids, ["a", "c"])
        self.assertEqual(state.failed_ids, {"b": "ENOSPC"})
        self.assertEqual(item_a.read_bytes(), b"new-a")
        self.assertEqual(item_b.read_bytes(), b"old-b-valid-version")
        self.assertEqual(item_c.read_bytes(), b"new-c")
        self.assertEqual([p.name for p in self.dst.glob("*.tmp")], [])

        # Retry after freeing disk space processes only unfinished item b.
        sync_items_atomic(items, state)
        self.assertEqual(state.completed_ids, ["a", "c", "b"])
        self.assertEqual(state.failed_ids, {})
        self.assertEqual(state.attempts, {"a": 1, "b": 2, "c": 1})
        self.assertEqual(item_b.read_bytes(), b"new-b-replacement")
        self.assertEqual(sha256_file(item_b), sha256_bytes(b"new-b-replacement"))

    # B08: 50-page export with empty middle pages stops only on cursor exhaustion.
    def test_b08_fifty_page_export_crosses_empty_middle_pages(self) -> None:
        empty_pages = {12, 25, 39}
        pages: dict[str | None, ExportPage] = {}
        expected_total = 0
        expected_ids: set[str] = set()

        for page_num in range(1, 51):
            cursor = None if page_num == 1 else f"c-{page_num}"
            next_cursor = None if page_num == 50 else f"c-{page_num + 1}"
            if page_num in empty_pages:
                rows = ()
            else:
                row_id = f"row-{page_num:03d}"
                amount = page_num * 10
                expected_ids.add(row_id)
                expected_total += amount
                rows_list = [{"id": row_id, "amount": amount}]
                # Inject a duplicate on page 30 to confirm unique-row accounting.
                if page_num == 30:
                    rows_list.append({"id": "row-001", "amount": 10})
                rows = tuple(rows_list)
            pages[cursor] = ExportPage(rows=rows, next_cursor=next_cursor)

        summary = export_all_pages(lambda cur: pages[cur])
        self.assertTrue(summary.exhausted)
        self.assertIsNone(summary.error_code)
        self.assertEqual(summary.pages_fetched, 50)
        self.assertEqual(summary.empty_pages, 3)
        self.assertEqual(summary.duplicate_rows, 1)
        self.assertEqual(set(summary.rows_by_id.keys()), expected_ids)
        self.assertIn("row-050", summary.rows_by_id)
        self.assertEqual(summary.total_amount, expected_total)


if __name__ == "__main__":
    unittest.main()
