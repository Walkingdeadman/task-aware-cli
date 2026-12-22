"""Reference adapter for safe batch file operations, downloads, and paged exports.

Demonstrates the hybrid pattern: stateless aggregate helpers for planning,
collision detection, reconciliation, and pagination, paired with TaskEngine
when crash recovery and durable write-ahead locking are needed.

Pure Python standard library; uses local temp directories and in-memory
simulated servers with no real network access.
"""

from __future__ import annotations

import errno
import hashlib
import os
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_target_key(
    name: str,
    *,
    case_sensitive: bool = False,
    unicode_form: str = "NFC",
) -> str:
    normalized = unicodedata.normalize(unicode_form, name)
    return normalized if case_sensitive else normalized.casefold()


def atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    writer: Optional[Callable[[Any, bytes], None]] = None,
) -> None:
    """Write via a sibling temp file, fsync, and os.replace; never corrupt target."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            if writer is not None:
                writer(fh, data)
            else:
                fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class FileRecord:
    file_id: str
    rel_name: str
    src_path: Path
    dst_path: Path
    size: int
    version: int
    digest: str


@dataclass(frozen=True)
class MovePlan:
    plan_id: str
    items: Tuple[FileRecord, ...]
    collisions: Tuple[Dict[str, Any], ...] = ()

    @property
    def has_collisions(self) -> bool:
        return bool(self.collisions)


@dataclass
class MoveReport:
    moved: List[str] = field(default_factory=list)
    already_moved: List[str] = field(default_factory=list)
    source_cleaned: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    stale_sources: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    failed_items: Dict[str, str] = field(default_factory=dict)
    overwrites: int = 0
    cursor: int = 0


def scan_sources(
    entries: Sequence[Tuple[str, str, int]],
    src_dir: Path,
    dst_dir: Path,
) -> List[FileRecord]:
    """Build immutable identity snapshots from (file_id, rel_name, version) tuples."""
    records: List[FileRecord] = []
    for file_id, rel_name, version in entries:
        src_path = src_dir / rel_name
        dst_path = dst_dir / rel_name
        stat = src_path.stat()
        records.append(
            FileRecord(
                file_id=file_id,
                rel_name=rel_name,
                src_path=src_path,
                dst_path=dst_path,
                size=stat.st_size,
                version=version,
                digest=sha256_file(src_path),
            )
        )
    return records


def detect_plan_collisions(
    records: Sequence[FileRecord],
    *,
    case_sensitive: bool = False,
    unicode_form: str = "NFC",
) -> List[Dict[str, Any]]:
    """Detect duplicate records, case-folding clashes, and Unicode NFD/NFC clashes."""
    collisions: List[Dict[str, Any]] = []
    seen_ids: Dict[str, FileRecord] = {}
    by_key: Dict[str, List[FileRecord]] = {}

    for rec in records:
        if rec.file_id in seen_ids:
            collisions.append(
                {
                    "reason": "duplicate_file_id",
                    "file_id": rec.file_id,
                    "names": [seen_ids[rec.file_id].rel_name, rec.rel_name],
                }
            )
        else:
            seen_ids[rec.file_id] = rec
        key = normalize_target_key(
            rec.rel_name,
            case_sensitive=case_sensitive,
            unicode_form=unicode_form,
        )
        by_key.setdefault(key, []).append(rec)

    for key, group in by_key.items():
        if len(group) < 2:
            continue
        unique_ids = {r.file_id for r in group}
        unique_digests = {r.digest for r in group}
        if len(unique_ids) == 1 and len(unique_digests) == 1:
            reason = "duplicate_record"
        elif len({r.rel_name for r in group}) == 1:
            reason = "same_name_conflict"
        elif len({unicodedata.normalize(unicode_form, r.rel_name) for r in group}) == 1:
            reason = "unicode_normalization_collision"
        else:
            reason = "case_folding_collision"
        collisions.append(
            {
                "reason": reason,
                "target_key": key,
                "file_ids": [r.file_id for r in group],
                "names": [r.rel_name for r in group],
            }
        )
    return collisions


def build_move_plan(
    records: Sequence[FileRecord],
    *,
    case_sensitive: bool = False,
    unicode_form: str = "NFC",
) -> MovePlan:
    collisions = detect_plan_collisions(
        records,
        case_sensitive=case_sensitive,
        unicode_form=unicode_form,
    )
    payload = "|".join(f"{r.file_id}:{r.rel_name}:{r.version}:{r.digest}" for r in records)
    return MovePlan(
        plan_id=sha256_bytes(payload.encode("utf-8"))[:16],
        items=tuple(records),
        collisions=tuple(collisions),
    )


def reconcile_move_status(
    plan: MovePlan,
    *,
    version_lookup: Optional[Callable[[FileRecord], int]] = None,
) -> Dict[str, str]:
    """Classify each planned file by identity/digest across source and destination."""
    statuses: Dict[str, str] = {}
    for rec in plan.items:
        src_exists = rec.src_path.exists()
        dst_exists = rec.dst_path.exists()
        if dst_exists:
            dst_digest = sha256_file(rec.dst_path)
            if dst_digest == rec.digest:
                if src_exists:
                    statuses[rec.file_id] = "source_cleanup"
                else:
                    statuses[rec.file_id] = "moved"
            else:
                statuses[rec.file_id] = "conflict"
            continue
        if not src_exists:
            statuses[rec.file_id] = "missing"
            continue
        current_digest = sha256_file(rec.src_path)
        current_version = version_lookup(rec) if version_lookup is not None else rec.version
        if current_digest != rec.digest or current_version != rec.version:
            statuses[rec.file_id] = "source_changed"
        else:
            statuses[rec.file_id] = "pending"
    return statuses


class BatchCrashError(RuntimeError):
    """Simulated crash before durable cursor update."""


def execute_move_plan(
    plan: MovePlan,
    *,
    crash_after: Optional[int] = None,
    version_lookup: Optional[Callable[[FileRecord], int]] = None,
) -> MoveReport:
    """Move non-colliding items without overwriting; reconcile safely on restart."""
    if plan.has_collisions:
        return MoveReport(
            conflicts=[fid for c in plan.collisions for fid in c.get("file_ids", [c.get("file_id", "")]) if fid]
        )

    statuses = reconcile_move_status(plan, version_lookup=version_lookup)
    report = MoveReport()
    moved_this_run = 0

    for idx, rec in enumerate(plan.items, start=1):
        status = statuses[rec.file_id]
        if status == "moved":
            report.already_moved.append(rec.file_id)
            report.cursor = idx
            continue
        if status == "source_cleanup":
            # Destination already holds exact matching content; only unlink source.
            if sha256_file(rec.src_path) == rec.digest:
                rec.src_path.unlink()
                report.source_cleaned.append(rec.file_id)
                report.cursor = idx
            else:
                report.stale_sources.append(rec.file_id)
            continue
        if status == "conflict":
            report.conflicts.append(rec.file_id)
            continue
        if status == "source_changed":
            report.stale_sources.append(rec.file_id)
            continue
        if status == "missing":
            report.missing.append(rec.file_id)
            continue

        # Double-check source identity immediately before moving.
        current_digest = sha256_file(rec.src_path)
        current_version = version_lookup(rec) if version_lookup is not None else rec.version
        if current_digest != rec.digest or current_version != rec.version:
            report.stale_sources.append(rec.file_id)
            continue

        if rec.dst_path.exists():
            if sha256_file(rec.dst_path) != rec.digest:
                report.conflicts.append(rec.file_id)
                continue
            rec.src_path.unlink()
            report.source_cleaned.append(rec.file_id)
            report.cursor = idx
            continue

        rec.dst_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(rec.src_path, rec.dst_path)
        report.moved.append(rec.file_id)
        moved_this_run += 1
        if crash_after is not None and moved_this_run >= crash_after:
            # Crash before persisting cursor.
            raise BatchCrashError(f"simulated crash after {moved_this_run} moves")
        report.cursor = idx

    return report


def build_move_engine(
    store: TaskStore,
    plan: MovePlan,
    *,
    crash_after: Optional[int] = None,
    version_lookup: Optional[Callable[[FileRecord], int]] = None,
) -> TaskEngine:
    """Wrap a MovePlan in TaskEngine for write-ahead safety and restart verification."""

    def do_move(task: Any, params: Dict[str, Any]) -> TransitionResult:
        if plan.has_collisions:
            return TransitionResult(
                "conflict",
                effect_delivered=False,
                error_code="PLAN_COLLISION",
                summary="collisions detected; zero files moved",
                facts={"collisions": list(plan.collisions), "cursor": 0},
            )
        report = execute_move_plan(
            plan,
            crash_after=crash_after,
            version_lookup=version_lookup,
        )
        if report.stale_sources:
            return TransitionResult(
                "replan_required",
                effect_delivered=False,
                error_code="PLAN_STALE_SOURCE",
                summary="source changed after scan; invalidate plan and re-plan",
                facts={"plan_id": plan.plan_id, "stale_sources": report.stale_sources},
            )
        if report.conflicts:
            return TransitionResult(
                "conflict",
                effect_delivered=False,
                error_code="MOVE_CONFLICT",
                summary="destination conflict detected without overwrite",
                facts={"plan_id": plan.plan_id, "conflicts": report.conflicts},
            )
        return TransitionResult(
            "verify",
            effect_delivered=True,
            summary="batch move finished",
            facts={
                "plan_id": plan.plan_id,
                "cursor": report.cursor,
                "moved": len(report.moved) + len(report.already_moved) + len(report.source_cleaned),
            },
        )

    def actions(task: Any) -> List[ActionSpec]:
        if task.state == "planned":
            return [ActionSpec("execute_plan", "Execute planned file moves", do_move, side_effect="write")]
        return []

    def verify(task: Any) -> Tuple[bool, str, Dict[str, Any]]:
        statuses = reconcile_move_status(plan, version_lookup=version_lookup)
        moved_count = sum(1 for st in statuses.values() if st == "moved")
        ok = moved_count == len(plan.items)
        msg = "all files verified" if ok else f"INCOMPLETE_BATCH: {moved_count}/{len(plan.items)} moved"
        return ok, msg, {"moved_verified": moved_count, "expected": len(plan.items)}

    return TaskEngine(store, "planned", actions, verify, auto_advance=False)


# ── Quarantine conflicts (same-named attachments with different contents) ──


@dataclass
class QuarantineRecord:
    conflict_id: str
    name: str
    src_path: Path
    dst_path: Path
    quarantine_path: Path
    src_digest: str
    dst_digest: str
    status: str = "await_choice"
    choice: Optional[str] = None


def quarantine_if_conflict(
    src_path: Path,
    dst_dir: Path,
    quarantine_dir: Path,
    *,
    conflict_id: str,
) -> Optional[QuarantineRecord]:
    """Keep both originals intact and stage differing incoming attachment for review."""
    dst_path = dst_dir / src_path.name
    if not dst_path.exists():
        dst_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(dst_path, src_path.read_bytes())
        return None

    src_digest = sha256_file(src_path)
    dst_digest = sha256_file(dst_path)
    if src_digest == dst_digest:
        return None

    quarantine_dir.mkdir(parents=True, exist_ok=True)
    q_path = quarantine_dir / f"{conflict_id}-{src_path.name}"
    atomic_write_bytes(q_path, src_path.read_bytes())
    return QuarantineRecord(
        conflict_id=conflict_id,
        name=src_path.name,
        src_path=src_path,
        dst_path=dst_path,
        quarantine_path=q_path,
        src_digest=src_digest,
        dst_digest=dst_digest,
    )


def resolve_quarantine(
    record: QuarantineRecord,
    choice: str,
    *,
    renamed_name: Optional[str] = None,
) -> Path:
    """Apply an explicit user choice: keep_existing, replace_with_incoming, or keep_both."""
    if choice not in ("keep_existing", "replace_with_incoming", "keep_both"):
        raise ValueError(f"unsupported conflict choice: {choice!r}")
    if choice == "keep_existing":
        record.status = "resolved"
        record.choice = choice
        return record.dst_path
    if choice == "replace_with_incoming":
        atomic_write_bytes(record.dst_path, record.quarantine_path.read_bytes())
        record.status = "resolved"
        record.choice = choice
        return record.dst_path
    stem = record.dst_path.stem
    suffix = record.dst_path.suffix
    alt_name = renamed_name or f"{stem}-{record.conflict_id}{suffix}"
    alt_path = record.dst_path.parent / alt_name
    atomic_write_bytes(alt_path, record.quarantine_path.read_bytes())
    record.status = "resolved"
    record.choice = choice
    return alt_path


# ── Resumable download simulation (entity/ETag identity & Range handling) ──


@dataclass
class RemoteObject:
    name: str
    entity_id: str
    etag: str
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass
class DownloadResponse:
    status: int
    body: bytes
    entity_id: str
    etag: str
    total_size: int
    content_range: Optional[str] = None


class SimulatedDownloadServer:
    def __init__(self, obj: RemoteObject, *, ignore_range: bool = False):
        self.obj = obj
        self.ignore_range = ignore_range
        self.requests: List[Dict[str, Any]] = []

    def head(self) -> Dict[str, Any]:
        self.requests.append({"method": "HEAD", "name": self.obj.name})
        return {
            "name": self.obj.name,
            "entity_id": self.obj.entity_id,
            "etag": self.obj.etag,
            "size": self.obj.size,
        }

    def get(self, *, range_start: int = 0) -> DownloadResponse:
        self.requests.append({"method": "GET", "name": self.obj.name, "range_start": range_start})
        if range_start <= 0 or self.ignore_range:
            return DownloadResponse(
                status=200,
                body=self.obj.data,
                entity_id=self.obj.entity_id,
                etag=self.obj.etag,
                total_size=self.obj.size,
            )
        end = self.obj.size - 1
        return DownloadResponse(
            status=206,
            body=self.obj.data[range_start:],
            entity_id=self.obj.entity_id,
            etag=self.obj.etag,
            total_size=self.obj.size,
            content_range=f"bytes {range_start}-{end}/{self.obj.size}",
        )


@dataclass
class PartialEvidence:
    name: str
    entity_id: str
    etag: str
    total_size: int
    part_path: Path
    offset: int


@dataclass
class DownloadResult:
    ok: bool
    status: str
    dst_path: Optional[Path] = None
    digest: Optional[str] = None
    discarded_partial: bool = False
    reset_temp: bool = False
    error_code: Optional[str] = None


def resume_download(
    server: SimulatedDownloadServer,
    dst_path: Path,
    evidence: PartialEvidence,
    *,
    on_ignore_range: str = "restart",
) -> DownloadResult:
    """Resume only when remote identity matches and Range semantics are honored."""
    if on_ignore_range not in ("restart", "abort"):
        raise ValueError(f"invalid on_ignore_range: {on_ignore_range!r}")

    meta = server.head()
    identity_changed = (
        meta["entity_id"] != evidence.entity_id
        or meta["etag"] != evidence.etag
        or meta["size"] != evidence.total_size
    )
    if identity_changed:
        evidence.part_path.unlink(missing_ok=True)
        return DownloadResult(
            ok=False,
            status="REMOTE_IDENTITY_CHANGED",
            discarded_partial=True,
            error_code="REMOTE_IDENTITY_CHANGED",
        )

    existing = evidence.part_path.read_bytes() if evidence.part_path.exists() else b""
    if len(existing) != evidence.offset:
        evidence.part_path.unlink(missing_ok=True)
        return DownloadResult(
            ok=False,
            status="PARTIAL_SIZE_MISMATCH",
            discarded_partial=True,
            error_code="PARTIAL_SIZE_MISMATCH",
        )

    resp = server.get(range_start=evidence.offset)
    if resp.entity_id != evidence.entity_id or resp.etag != evidence.etag:
        evidence.part_path.unlink(missing_ok=True)
        return DownloadResult(
            ok=False,
            status="REMOTE_IDENTITY_CHANGED",
            discarded_partial=True,
            error_code="REMOTE_IDENTITY_CHANGED",
        )

    if resp.status == 200:
        if on_ignore_range == "abort":
            evidence.part_path.unlink(missing_ok=True)
            return DownloadResult(
                ok=False,
                status="RANGE_IGNORED_ABORTED",
                discarded_partial=True,
                error_code="RANGE_IGNORED",
            )
        # Server returned full 200; reset temp file instead of appending.
        if len(resp.body) != resp.total_size:
            return DownloadResult(
                ok=False,
                status="INCOMPLETE_BODY",
                reset_temp=True,
                error_code="INCOMPLETE_BODY",
            )
        atomic_write_bytes(evidence.part_path, resp.body)
        os.replace(evidence.part_path, dst_path)
        return DownloadResult(
            ok=True,
            status="RESTARTED_FULL_200",
            dst_path=dst_path,
            digest=sha256_file(dst_path),
            reset_temp=True,
        )

    if resp.status == 206:
        expected_prefix = f"bytes {evidence.offset}-"
        if not resp.content_range or not resp.content_range.startswith(expected_prefix):
            evidence.part_path.unlink(missing_ok=True)
            return DownloadResult(
                ok=False,
                status="CONTENT_RANGE_MISMATCH",
                discarded_partial=True,
                error_code="CONTENT_RANGE_MISMATCH",
            )
        combined = existing + resp.body
        if len(combined) != resp.total_size:
            return DownloadResult(
                ok=False,
                status="INCOMPLETE_BODY",
                error_code="INCOMPLETE_BODY",
            )
        atomic_write_bytes(evidence.part_path, combined)
        os.replace(evidence.part_path, dst_path)
        return DownloadResult(
            ok=True,
            status="RESUMED_206",
            dst_path=dst_path,
            digest=sha256_file(dst_path),
        )

    return DownloadResult(
        ok=False,
        status=f"UNEXPECTED_HTTP_{resp.status}",
        error_code="UNEXPECTED_HTTP_STATUS",
    )


# ── Batch sync with mid-write ENOSPC preservation and selective retry ──


@dataclass
class SyncBatchState:
    completed_ids: List[str] = field(default_factory=list)
    failed_ids: Dict[str, str] = field(default_factory=dict)
    attempts: Dict[str, int] = field(default_factory=dict)


def sync_items_atomic(
    items: Sequence[Tuple[str, Path, bytes]],
    state: SyncBatchState,
    *,
    enospc_on_ids: Iterable[str] = (),
    fail_after_bytes: int = 4,
) -> SyncBatchState:
    """Atomically sync items; preserve existing destinations on ENOSPC and skip done items."""
    enospc_set = set(enospc_on_ids)
    completed = set(state.completed_ids)
    for item_id, dst_path, data in items:
        if item_id in completed:
            continue
        state.attempts[item_id] = state.attempts.get(item_id, 0) + 1

        def _maybe_full(fh: Any, payload: bytes, *, _id: str = item_id) -> None:
            if _id in enospc_set:
                fh.write(payload[:fail_after_bytes])
                fh.flush()
                raise OSError(errno.ENOSPC, "No space left on device")
            fh.write(payload)

        try:
            atomic_write_bytes(dst_path, data, writer=_maybe_full)
        except OSError as exc:
            state.failed_ids[item_id] = errno.errorcode.get(exc.errno or 0, "IO_ERROR")
            continue
        state.failed_ids.pop(item_id, None)
        state.completed_ids.append(item_id)
        completed.add(item_id)
    return state


# ── Paged report export with empty middle pages ──


@dataclass(frozen=True)
class ExportPage:
    rows: Tuple[Dict[str, Any], ...]
    next_cursor: Optional[str]


@dataclass
class ExportSummary:
    pages_fetched: int
    empty_pages: int
    rows_by_id: Dict[str, Dict[str, Any]]
    duplicate_rows: int
    total_amount: int
    exhausted: bool
    error_code: Optional[str] = None


def export_all_pages(
    fetch_page: Callable[[Optional[str]], ExportPage],
    *,
    id_key: str = "id",
    amount_key: str = "amount",
    max_pages: int = 200,
) -> ExportSummary:
    """Stop only on cursor exhaustion; never terminate early on an empty middle page."""
    cursor: Optional[str] = None
    seen_cursors: set[Optional[str]] = set()
    rows_by_id: Dict[str, Dict[str, Any]] = {}
    pages_fetched = 0
    empty_pages = 0
    duplicate_rows = 0

    for _ in range(max_pages):
        seen_cursors.add(cursor)
        page = fetch_page(cursor)
        pages_fetched += 1
        if not page.rows:
            empty_pages += 1
        for row in page.rows:
            row_id = str(row[id_key])
            if row_id in rows_by_id:
                duplicate_rows += 1
            else:
                rows_by_id[row_id] = row
        if page.next_cursor is None:
            total = sum(int(r.get(amount_key, 0)) for r in rows_by_id.values())
            return ExportSummary(
                pages_fetched=pages_fetched,
                empty_pages=empty_pages,
                rows_by_id=rows_by_id,
                duplicate_rows=duplicate_rows,
                total_amount=total,
                exhausted=True,
            )
        if page.next_cursor in seen_cursors:
            total = sum(int(r.get(amount_key, 0)) for r in rows_by_id.values())
            return ExportSummary(
                pages_fetched=pages_fetched,
                empty_pages=empty_pages,
                rows_by_id=rows_by_id,
                duplicate_rows=duplicate_rows,
                total_amount=total,
                exhausted=False,
                error_code="CURSOR_CYCLE",
            )
        cursor = page.next_cursor

    total = sum(int(r.get(amount_key, 0)) for r in rows_by_id.values())
    return ExportSummary(
        pages_fetched=pages_fetched,
        empty_pages=empty_pages,
        rows_by_id=rows_by_id,
        duplicate_rows=duplicate_rows,
        total_amount=total,
        exhausted=False,
        error_code="PAGE_BUDGET_EXHAUSTED",
    )
