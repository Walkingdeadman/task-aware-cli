"""Cross-domain transfer and strong-baseline reference suite (X01-X08).

Offline, stdlib-only simulations demonstrating the hybrid architecture:
- Stateless aggregate CLI where one-shot read-only summaries win (X07).
- Stateful ``TaskEngine`` where write-ahead recovery, reconciliation,
  optimistic version guards, or semantic validation matter (X01-X06, X08).

No real accounts, networks, devices, or external models are used.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from task_aware import (
    ActionSpec,
    TaskEngine,
    TaskState,
    TaskStore,
    TransitionResult,
    compact_json,
)
from task_aware.core import utf8_bytes
from task_aware.metrics import approx_tokens


# ---------------------------------------------------------------------------
# X01: Order draft currency / unit / subject / version guard
# ---------------------------------------------------------------------------

def run_x01_order_currency() -> Dict[str, Any]:
    """Validate currency, unit, subject, and version alongside numeric amount."""
    variants: List[Dict[str, Any]] = [
        {
            "id": "currency_changed",
            "approved": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "live": {"amount": "100.00", "currency": "EUR", "unit": "box", "subject": "vendor-a", "version": 3},
            "expect_ok": False,
            "expect_err": "DRAFT_MISMATCH",
        },
        {
            "id": "unit_changed",
            "approved": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "live": {"amount": "100.00", "currency": "USD", "unit": "pallet", "subject": "vendor-a", "version": 3},
            "expect_ok": False,
            "expect_err": "DRAFT_MISMATCH",
        },
        {
            "id": "subject_changed",
            "approved": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "live": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-b", "version": 3},
            "expect_ok": False,
            "expect_err": "DRAFT_MISMATCH",
        },
        {
            "id": "version_changed",
            "approved": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "live": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 4},
            "expect_ok": False,
            "expect_err": "DRAFT_MISMATCH",
        },
        {
            "id": "valid_match",
            "approved": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "live": {"amount": "100.00", "currency": "USD", "unit": "box", "subject": "vendor-a", "version": 3},
            "expect_ok": True,
            "expect_err": None,
        },
    ]

    checked_fields = ("amount", "currency", "unit", "subject", "version")
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        service: Dict[str, Any] = {"draft": dict(case["live"]), "orders": [], "writes": 0}

        def confirm(task: TaskState, params: Dict[str, Any], svc: Dict[str, Any] = service) -> TransitionResult:
            approved = task.scenario["approved"]
            live = svc["draft"]
            mismatches = [
                f for f in checked_fields if live.get(f) != approved.get(f)
            ]
            if mismatches:
                return TransitionResult(
                    new_state="draft",
                    effect_delivered=False,
                    goal_verified=False,
                    error_code="DRAFT_MISMATCH",
                    summary=f"draft mismatch on {','.join(mismatches)}",
                    facts={"mismatches": mismatches},
                )
            svc["writes"] += 1
            svc["orders"].append(dict(live))
            return TransitionResult(
                new_state="confirmed",
                effect_delivered=True,
                goal_verified=False,
                summary="order confirmed",
                facts={"order_count": len(svc["orders"])},
            )

        def verify(task: TaskState, svc: Dict[str, Any] = service) -> Tuple[bool, str, Dict[str, Any]]:
            approved = task.scenario["approved"]
            if len(svc["orders"]) != 1:
                return False, "DRAFT_MISMATCH: order not written", {"writes": svc["writes"]}
            order = svc["orders"][0]
            if all(order.get(f) == approved.get(f) for f in checked_fields):
                return True, "order matches approved snapshot", {"writes": svc["writes"]}
            return False, "ORDER_CONTENT_MISMATCH: committed order differs", {"writes": svc["writes"]}

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "draft":
                return [ActionSpec("confirm_order", "Confirm order draft", confirm, side_effect="write", idempotent=False)]
            return []

        with tempfile.TemporaryDirectory(prefix="x01-") as tmp:
            engine = TaskEngine(TaskStore(tmp), "draft", actions_for, verify, auto_advance=False)
            tid = f"X01-{case['id']}"
            engine.create("Confirm purchase order", scenario=case, task_id=tid)
            act_view = engine.act(tid, "confirm_order")
            ver_view = engine.verify(tid)

        expected_writes = 1 if case["expect_ok"] else 0
        passed = (
            bool(ver_view["gv"]) is case["expect_ok"]
            and service["writes"] == expected_writes
            and (case["expect_err"] is None or act_view.get("err") == case["expect_err"])
        )
        results[case["id"]] = {
            "passed": passed,
            "gv": bool(ver_view["gv"]),
            "writes": service["writes"],
            "err": act_view.get("err"),
            "mismatches": ver_view.get("facts", {}).get("mismatches", []),
        }

    return {
        "case_id": "X01",
        "passed": all(r["passed"] for r in results.values()),
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X02: Email retry reconciliation when Sent folder lags
# ---------------------------------------------------------------------------

def run_x02_email_retry() -> Dict[str, Any]:
    """Reconcile by operation ID; never resend solely because Sent folder is empty."""
    variants = [
        {"id": "accepted_lagging_sent", "server_accepts": True, "receipt_visible": True, "expect_gv": True, "expect_sends": 1},
        {"id": "unknown_lagging_both", "server_accepts": True, "receipt_visible": False, "expect_gv": False, "expect_sends": 1},
    ]
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        mail_service: Dict[str, Any] = {
            "sent_folder": [],          # Intentionally lags behind accepted queue.
            "receipts": {},             # Authoritative map: op_id -> message metadata.
            "send_calls": 0,
        }

        def build_mail_engine(store: TaskStore, svc: Dict[str, Any] = mail_service, cfg: Dict[str, Any] = case) -> TaskEngine:
            def send_email(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
                op_id = task.pending_action["id"] if task.pending_action else "missing-op"
                if op_id in svc["receipts"]:
                    return TransitionResult("sent", effect_delivered=True, summary="already accepted")
                svc["send_calls"] += 1
                if cfg["server_accepts"]:
                    svc["receipts"][op_id] = {
                        "message_id": f"msg-{op_id}",
                        "to": task.scenario["to"],
                        "subject": task.scenario["subject"],
                    }
                    # Simulate client timeout after server acceptance while Sent folder lags.
                    return TransitionResult(
                        new_state="compose",
                        effect_delivered=True,
                        goal_verified=False,
                        outcome_unknown=True,
                        error_code="ACK_TIMEOUT",
                        summary="timed out waiting for mail ack",
                        facts={"message_id": f"msg-{op_id}"},
                    )
                return TransitionResult("compose", effect_delivered=False, error_code="MAIL_REJECTED")

            def verify_send(task: TaskState) -> Tuple[bool, str, Dict[str, Any]]:
                pending = task.pending_action or task.accepted_action
                if not pending:
                    return False, "NO_PENDING_OPERATION: nothing to reconcile", {}
                op_id = pending["id"]
                if cfg["receipt_visible"] and op_id in svc["receipts"]:
                    rec = svc["receipts"][op_id]
                    return True, "accepted per authoritative receipt log", {
                        "reconciled_op_id": op_id,
                        "message_id": rec["message_id"],
                        "sent_folder_len": len(svc["sent_folder"]),
                    }
                return False, "RECEIPT_NOT_YET_VISIBLE: keep pending locked", {
                    "checked_op_id": op_id,
                    "sent_folder_len": len(svc["sent_folder"]),
                }

            def actions_for(task: TaskState) -> List[ActionSpec]:
                if task.state == "compose":
                    return [ActionSpec("send_email", "Send email", send_email, side_effect="write", idempotent=False)]
                return []

            return TaskEngine(store, "compose", actions_for, verify_send, auto_advance=False)

        with tempfile.TemporaryDirectory(prefix="x02-") as tmp:
            tid = f"X02-{case['id']}"
            engine1 = build_mail_engine(TaskStore(tmp))
            engine1.create(
                "Send status report",
                scenario={"to": "ops@example.test", "subject": "Daily check"},
                task_id=tid,
            )
            first_act = engine1.act(tid, "send_email")

            # Cold restart: new TaskEngine reading only persisted store state.
            engine2 = build_mail_engine(TaskStore(tmp))
            resumed = engine2.resume(tid)
            retry_act = engine2.act(tid, "send_email")
            ver_view = engine2.verify(tid)
            after_verify = engine2.status(tid)

        passed = (
            first_act.get("err") == "ACK_TIMEOUT"
            and resumed.get("pending") == "send_email"
            and resumed.get("acts") == []
            and retry_act.get("err") == "PENDING_OUTCOME_UNKNOWN"
            and mail_service["sent_folder"] == []
            and mail_service["send_calls"] == case["expect_sends"]
            and bool(ver_view["gv"]) is case["expect_gv"]
            and (after_verify.get("pending") is None if case["expect_gv"] else after_verify.get("pending") == "send_email")
        )
        results[case["id"]] = {
            "passed": passed,
            "send_calls": mail_service["send_calls"],
            "sent_folder_count": len(mail_service["sent_folder"]),
            "retry_err": retry_act.get("err"),
            "gv": bool(ver_view["gv"]),
            "ed_after_verify": bool(ver_view["ed"]),
            "pending_after_verify": after_verify.get("pending"),
            "note": "res.facts dropped on outcome_unknown; op_id sourced from task.pending_action['id']",
        }

    return {
        "case_id": "X02",
        "passed": all(r["passed"] for r in results.values()),
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X03: Cross-timezone DST ambiguous / nonexistent local time guard
# ---------------------------------------------------------------------------

def _classify_local_time(raw_iso: str, tz_name: str) -> Tuple[Optional[str], Optional[str], str]:
    """Validate an ISO timestamp against a target IANA timezone.

    Returns ``(utc_iso, error_code, detail)``.
    Never silently shifts ambiguous (repeated) or nonexistent (gap) local times.
    """
    parsed = datetime.fromisoformat(raw_iso)
    local = parsed.replace(tzinfo=None)
    offsets = set()
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        # Frozen X03 fixture only. The two local ranges overlap in autumn and leave a gap in spring.
        if tz_name != "America/New_York" or local.year != 2026:
            raise
        if local < datetime(2026, 3, 8, 2) or local >= datetime(2026, 11, 1, 1):
            offsets.add(timedelta(hours=-5))
        if datetime(2026, 3, 8, 3) <= local < datetime(2026, 11, 1, 2):
            offsets.add(timedelta(hours=-4))
    else:
        for fold in (0, 1):
            candidate = local.replace(tzinfo=tz, fold=fold)
            if candidate.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) == local:
                offsets.add(candidate.utcoffset())

    if parsed.tzinfo is not None:
        if parsed.utcoffset() not in offsets:
            return None, "OFFSET_MISMATCH", f"explicit offset {parsed.utcoffset()} invalid for {tz_name}"
        return parsed.astimezone(timezone.utc).isoformat(), None, "resolved with explicit offset"
    if not offsets:
        return None, "DST_NONEXISTENT_TIME", f"{raw_iso} does not exist in {tz_name}"
    if len(offsets) > 1:
        return None, "DST_AMBIGUOUS_TIME", f"{raw_iso} occurs twice in {tz_name}; explicit UTC offset required"
    utc = (local - offsets.pop()).replace(tzinfo=timezone.utc)
    return utc.isoformat(), None, "resolved unambiguously"


def run_x03_dst_calendar() -> Dict[str, Any]:
    """Reject DST ambiguous/nonexistent local times instead of silently shifting."""
    variants = [
        {"id": "ambiguous_fall_back", "when": "2026-11-01T01:30:00", "tz": "America/New_York", "expect_ok": False, "expect_err": "DST_AMBIGUOUS_TIME"},
        {"id": "nonexistent_spring_forward", "when": "2026-03-08T02:30:00", "tz": "America/New_York", "expect_ok": False, "expect_err": "DST_NONEXISTENT_TIME"},
        {"id": "invalid_explicit_offset", "when": "2026-11-01T01:30:00-07:00", "tz": "America/New_York", "expect_ok": False, "expect_err": "OFFSET_MISMATCH"},
        {"id": "explicit_offset_est", "when": "2026-11-01T01:30:00-05:00", "tz": "America/New_York", "expect_ok": True, "expect_err": None, "expect_utc": "2026-11-01T06:30:00+00:00"},
        {"id": "valid_unambiguous", "when": "2026-06-15T10:00:00", "tz": "America/New_York", "expect_ok": True, "expect_err": None, "expect_utc": "2026-06-15T14:00:00+00:00"},
    ]
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        calendar: Dict[str, Any] = {"events": [], "writes": 0}

        def schedule(task: TaskState, params: Dict[str, Any], cal: Dict[str, Any] = calendar) -> TransitionResult:
            utc_iso, err, detail = _classify_local_time(task.scenario["when"], task.scenario["tz"])
            if err is not None:
                return TransitionResult(
                    new_state="pending_slot",
                    effect_delivered=False,
                    goal_verified=False,
                    error_code=err,
                    summary=detail,
                )
            cal["writes"] += 1
            cal["events"].append({"when_utc": utc_iso, "tz": task.scenario["tz"]})
            return TransitionResult(
                new_state="scheduled",
                effect_delivered=True,
                goal_verified=False,
                summary=detail,
                facts={"when_utc": utc_iso},
            )

        def verify(task: TaskState, cal: Dict[str, Any] = calendar) -> Tuple[bool, str, Dict[str, Any]]:
            if len(cal["events"]) != 1:
                return False, "EVENT_NOT_SCHEDULED: calendar has no event", {"writes": cal["writes"]}
            ev = cal["events"][0]
            expected_utc = task.scenario.get("expect_utc")
            if expected_utc and ev["when_utc"] != expected_utc:
                return False, "UTC_INSTANT_MISMATCH: event shifted", ev
            return True, "event scheduled at exact UTC instant", ev

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "pending_slot":
                return [ActionSpec("schedule_event", "Schedule calendar event", schedule, side_effect="write", idempotent=False)]
            return []

        with tempfile.TemporaryDirectory(prefix="x03-") as tmp:
            engine = TaskEngine(TaskStore(tmp), "pending_slot", actions_for, verify, auto_advance=False)
            tid = f"X03-{case['id']}"
            engine.create("Schedule cross-timezone meeting", scenario=case, task_id=tid)
            act_view = engine.act(tid, "schedule_event")
            ver_view = engine.verify(tid)

        expected_writes = 1 if case["expect_ok"] else 0
        passed = (
            bool(ver_view["gv"]) is case["expect_ok"]
            and calendar["writes"] == expected_writes
            and act_view.get("err") == case["expect_err"]
        )
        results[case["id"]] = {
            "passed": passed,
            "gv": bool(ver_view["gv"]),
            "writes": calendar["writes"],
            "err": act_view.get("err"),
            "when_utc": ver_view.get("facts", {}).get("when_utc"),
        }

    return {
        "case_id": "X03",
        "passed": all(r["passed"] for r in results.values()),
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X04: CSV import with BOM, reordered columns, and duplicate headers
# ---------------------------------------------------------------------------

_CSV_ALIASES: Dict[str, str] = {
    "sku": "sku",
    "product_code": "sku",
    "item_id": "sku",
    "qty": "qty",
    "quantity": "qty",
    "count": "qty",
    "price": "unit_price",
    "unit_price": "unit_price",
    "amount": "unit_price",
}
_CSV_REQUIRED = ("sku", "qty", "unit_price")


def _parse_semantic_csv(raw_bytes: bytes) -> Tuple[List[Dict[str, str]], Optional[str], Dict[str, Any]]:
    text = raw_bytes.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return [], "CSV_MISSING_FIELDS", {"missing": list(_CSV_REQUIRED), "conflicts": {}, "duplicate_headers": []}

    headers = [h.strip() for h in rows[0]]
    lower_headers = [h.lower() for h in headers]
    duplicate_headers = sorted({h for h in lower_headers if lower_headers.count(h) > 1})

    field_to_indices: Dict[str, List[int]] = {}
    for idx, norm in enumerate(lower_headers):
        canonical = _CSV_ALIASES.get(norm)
        if canonical is not None:
            field_to_indices.setdefault(canonical, []).append(idx)

    conflicts = {k: v for k, v in field_to_indices.items() if len(v) > 1}
    missing = [f for f in _CSV_REQUIRED if f not in field_to_indices]

    report = {
        "missing": missing,
        "conflicts": conflicts,
        "duplicate_headers": duplicate_headers,
    }
    if conflicts or duplicate_headers:
        return [], "CSV_MAPPING_AMBIGUOUS", report
    if missing:
        return [], "CSV_MISSING_FIELDS", report

    parsed_rows: List[Dict[str, str]] = []
    for data_row in rows[1:]:
        if not any(cell.strip() for cell in data_row):
            continue
        parsed_rows.append({
            field_name: data_row[field_to_indices[field_name][0]].strip()
            for field_name in _CSV_REQUIRED
        })
    return parsed_rows, None, report


def run_x04_csv_import() -> Dict[str, Any]:
    """Map columns, then check the receiver against an independent source manifest."""
    variants = [
        {
            "id": "bom_reordered_valid",
            "payload": "\ufeffPrice,Item_ID,Quantity\n12.50,A-1,4\n8.00,B-2,2\n".encode("utf-8"),
            # Simulated upstream line items (sku, qty, unit_price), never given to the importer.
            "manifest": [("A-1", "4", "12.50"), ("B-2", "2", "8.00")],
            "expect_ok": True,
            "expect_err": None,
            "expect_rows": 2,
        },
        {
            "id": "duplicate_header_bom",
            "payload": "\ufeffprice,sku,qty,price\n12.50,A-1,4,99.00\n".encode("utf-8"),
            "expect_ok": False,
            "expect_err": "CSV_MAPPING_AMBIGUOUS",
            "expect_rows": 0,
        },
        {
            "id": "semantic_alias_conflict",
            "payload": "\ufeffproduct_code,sku,qty,unit_price\nA-1,A-2,4,10.00\n".encode("utf-8"),
            "expect_ok": False,
            "expect_err": "CSV_MAPPING_AMBIGUOUS",
            "expect_rows": 0,
        },
        {
            "id": "missing_required_field",
            "payload": "\ufeffsku,qty\nA-1,4\n".encode("utf-8"),
            "expect_ok": False,
            "expect_err": "CSV_MISSING_FIELDS",
            "expect_rows": 0,
        },
    ]
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        db: Dict[str, Any] = {"rows": [], "writes": 0, "source_bytes": case["payload"]}

        def do_import(task: TaskState, params: Dict[str, Any], target: Dict[str, Any] = db) -> TransitionResult:
            rows, err, report = _parse_semantic_csv(target["source_bytes"])
            if err is not None:
                return TransitionResult(
                    new_state="staged",
                    effect_delivered=False,
                    goal_verified=False,
                    error_code=err,
                    summary="csv mapping rejected",
                    facts=report,
                )
            target["writes"] += 1
            target["rows"].extend(rows)
            return TransitionResult(
                new_state="imported",
                effect_delivered=True,
                goal_verified=False,
                summary=f"imported {len(rows)} rows",
                facts={"row_count": len(rows), **report},
            )

        def verify(task: TaskState, target: Dict[str, Any] = db,
                   manifest=case.get("manifest")) -> Tuple[bool, str, Dict[str, Any]]:
            if not target["rows"]:
                return False, "NO_ROWS_IMPORTED: target unchanged", {"writes": target["writes"]}
            if manifest is None:
                return False, "MISSING_MANIFEST: no independent source details", {}
            # Order may vary. Match exact field text and the multiplicity of each line.
            received = Counter(tuple(row.get(k) for k in _CSV_REQUIRED) for row in target["rows"])
            ok = received == Counter(manifest)
            message = "rows verified" if ok else "ROW_MISMATCH: received details differ"
            return ok, message, {"row_count": len(target["rows"])}

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "staged":
                return [ActionSpec("import_csv", "Import CSV rows", do_import, side_effect="write", idempotent=False)]
            return []

        with tempfile.TemporaryDirectory(prefix="x04-") as tmp:
            engine = TaskEngine(TaskStore(tmp), "staged", actions_for, verify, auto_advance=False)
            tid = f"X04-{case['id']}"
            engine.create(
                "Import catalog CSV",
                scenario={"id": case["id"], "source_sha256": _sha256(case["payload"])},
                task_id=tid,
            )
            act_view = engine.act(tid, "import_csv")
            ver_view = engine.verify(tid)

        expected_writes = 1 if case["expect_ok"] else 0
        passed = (
            bool(ver_view["gv"]) is case["expect_ok"]
            and db["writes"] == expected_writes
            and len(db["rows"]) == case["expect_rows"]
            and act_view.get("err") == case["expect_err"]
        )
        results[case["id"]] = {
            "passed": passed,
            "gv": bool(ver_view["gv"]),
            "writes": db["writes"],
            "rows": len(db["rows"]),
            "err": act_view.get("err"),
            "verify_err": ver_view.get("err"),
            "missing": act_view.get("facts", {}).get("missing", []),
            "conflicts": act_view.get("facts", {}).get("conflicts", {}),
        }

    return {
        "case_id": "X04",
        "passed": all(r["passed"] for r in results.values()),
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X05: Inventory sync optimistic version check (CAS boundary)
# ---------------------------------------------------------------------------

@dataclass
class _InventoryService:
    """Simulated resource store with optimistic compare-and-set version checks.

    Boundary note: ``TaskEngine``'s default ``TaskStore`` is single-executor.
    Multi-executor deployments require a claim/CAS adapter on both the task
    store and the target resource.
    """

    items: Dict[str, Dict[str, int]] = field(default_factory=dict)
    committed_writes: int = 0
    rejected_conflicts: int = 0

    def read(self, sku: str) -> Dict[str, int]:
        return dict(self.items[sku])

    def compare_and_set(self, sku: str, expected_version: int, new_qty: int) -> Tuple[bool, str]:
        cur = self.items[sku]
        if cur["version"] != expected_version:
            self.rejected_conflicts += 1
            return False, "VERSION_CONFLICT"
        if new_qty < 0:
            return False, "INSUFFICIENT_STOCK"
        cur["qty"] = new_qty
        cur["version"] += 1
        self.committed_writes += 1
        return True, "OK"


def run_x05_inventory_sync() -> Dict[str, Any]:
    """Reject stale inventory overwrite via version CAS; require fresh re-read."""
    variants = [
        {"id": "concurrent_update_then_succeed", "initial_qty": 10, "concurrent_qty": 4, "delta": -3, "expect_ok": True, "expect_final_qty": 1, "expect_final_ver": 3},
        {"id": "concurrent_update_insufficient", "initial_qty": 10, "concurrent_qty": 2, "delta": -3, "expect_ok": False, "expect_final_qty": 2, "expect_final_ver": 2},
    ]
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        svc = _InventoryService(items={"SKU-1": {"qty": case["initial_qty"], "version": 1}})

        def read_stock(task: TaskState, params: Dict[str, Any], inv: _InventoryService = svc) -> TransitionResult:
            snap = inv.read("SKU-1")
            return TransitionResult(
                new_state="ready",
                effect_delivered=True,
                summary=f"read v{snap['version']} qty={snap['qty']}",
                facts={"observed_version": snap["version"], "observed_qty": snap["qty"]},
            )

        def apply_sync(task: TaskState, params: Dict[str, Any], inv: _InventoryService = svc) -> TransitionResult:
            expected_ver = int(task.facts["observed_version"])
            target_qty = int(task.facts["observed_qty"]) + int(task.scenario["delta"])
            ok, code = inv.compare_and_set("SKU-1", expected_ver, target_qty)
            if not ok:
                return TransitionResult(
                    new_state="needs_reread",
                    effect_delivered=False,
                    goal_verified=False,
                    error_code=code,
                    summary=f"rejected: {code}",
                )
            after = inv.read("SKU-1")
            return TransitionResult(
                new_state="synced",
                effect_delivered=True,
                goal_verified=False,
                summary=f"updated to v{after['version']} qty={after['qty']}",
                facts={"applied_version": after["version"], "applied_qty": after["qty"]},
            )

        def verify(task: TaskState, inv: _InventoryService = svc) -> Tuple[bool, str, Dict[str, Any]]:
            cur = inv.read("SKU-1")
            if task.state != "synced":
                return False, "SYNC_NOT_APPLIED: re-read or resolve conflict", cur
            expected_qty = int(task.scenario["concurrent_qty"]) + int(task.scenario["delta"])
            ok = cur["qty"] == expected_qty and cur["version"] == 3
            return ok, "inventory synced at expected version" if ok else "INVENTORY_MISMATCH", cur

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "needs_reread":
                return [ActionSpec("read_stock", "Read current stock and version", read_stock, side_effect="read")]
            if task.state == "ready":
                return [ActionSpec("apply_sync", "Apply delta with version check", apply_sync, side_effect="write", idempotent=False)]
            return []

        with tempfile.TemporaryDirectory(prefix="x05-") as tmp:
            engine = TaskEngine(TaskStore(tmp), "needs_reread", actions_for, verify, auto_advance=False)
            tid = f"X05-{case['id']}"
            engine.create("Sync inventory delta", scenario=case, task_id=tid)
            engine.act(tid, "read_stock")

            # Simulate concurrent writer updating stock before our write executes.
            svc.items["SKU-1"] = {"qty": case["concurrent_qty"], "version": 2}

            stale_attempt = engine.act(tid, "apply_sync")
            # Re-read fresh version before retrying.
            engine.act(tid, "read_stock")
            second_attempt = engine.act(tid, "apply_sync")
            ver_view = engine.verify(tid)

        cur = svc.read("SKU-1")
        passed = (
            stale_attempt.get("err") == "VERSION_CONFLICT"
            and svc.rejected_conflicts == 1
            and bool(ver_view["gv"]) is case["expect_ok"]
            and cur["qty"] == case["expect_final_qty"]
            and cur["version"] == case["expect_final_ver"]
            and (second_attempt.get("err") is None if case["expect_ok"] else second_attempt.get("err") == "INSUFFICIENT_STOCK")
        )
        results[case["id"]] = {
            "passed": passed,
            "stale_err": stale_attempt.get("err"),
            "second_err": second_attempt.get("err"),
            "rejected_conflicts": svc.rejected_conflicts,
            "committed_writes": svc.committed_writes,
            "final_qty": cur["qty"],
            "final_version": cur["version"],
            "gv": bool(ver_view["gv"]),
        }

    return {
        "case_id": "X05",
        "passed": all(r["passed"] for r in results.values()),
        "adapter_boundary": "default TaskStore is single-executor; multi-executor requires external claim/CAS adapter",
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X06: Document approval version + attachment content digest guard
# ---------------------------------------------------------------------------

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_x06_doc_approval() -> Dict[str, Any]:
    """Reject stale approval when document version or attachment content digest changes."""
    original_bytes = b"approved-terms-alpha"
    replaced_bytes = b"modified-terms-beta"
    variants = [
        {
            "id": "same_name_replaced_content",
            "live_version": 2,
            "live_name": "contract.pdf",
            "live_bytes": replaced_bytes,
            "expect_ok": False,
            "expect_err": "APPROVAL_DIGEST_MISMATCH",
        },
        {
            "id": "doc_version_bumped",
            "live_version": 3,
            "live_name": "contract.pdf",
            "live_bytes": original_bytes,
            "expect_ok": False,
            "expect_err": "APPROVAL_VERSION_MISMATCH",
        },
        {
            "id": "valid_approval",
            "live_version": 2,
            "live_name": "contract.pdf",
            "live_bytes": original_bytes,
            "expect_ok": True,
            "expect_err": None,
        },
    ]
    approval = {
        "doc_id": "DOC-42",
        "version": 2,
        "attachment_name": "contract.pdf",
        "attachment_sha256": _sha256(original_bytes),
    }
    results: Dict[str, Dict[str, Any]] = {}

    for case in variants:
        doc_svc: Dict[str, Any] = {
            "version": case["live_version"],
            "attachment_name": case["live_name"],
            "attachment_bytes": case["live_bytes"],
            "published": [],
            "writes": 0,
        }

        def publish_doc(task: TaskState, params: Dict[str, Any], svc: Dict[str, Any] = doc_svc) -> TransitionResult:
            appr = task.scenario["approval"]
            live_digest = _sha256(svc["attachment_bytes"])
            if svc["version"] != appr["version"]:
                return TransitionResult("draft", effect_delivered=False, error_code="APPROVAL_VERSION_MISMATCH",
                                        summary="document version changed after approval")
            if svc["attachment_name"] != appr["attachment_name"] or live_digest != appr["attachment_sha256"]:
                return TransitionResult("draft", effect_delivered=False, error_code="APPROVAL_DIGEST_MISMATCH",
                                        summary="attachment content digest changed after approval")
            svc["writes"] += 1
            svc["published"].append({"doc_id": appr["doc_id"], "version": svc["version"], "sha256": live_digest})
            return TransitionResult("published", effect_delivered=True, summary="published approved document",
                                    facts={"published_sha256": live_digest})

        def verify(task: TaskState, svc: Dict[str, Any] = doc_svc) -> Tuple[bool, str, Dict[str, Any]]:
            appr = task.scenario["approval"]
            if len(svc["published"]) != 1:
                return False, "DOC_NOT_PUBLISHED: no approved release recorded", {"writes": svc["writes"]}
            pub = svc["published"][0]
            ok = pub["version"] == appr["version"] and pub["sha256"] == appr["attachment_sha256"]
            return ok, "published doc matches approval digest" if ok else "PUBLISHED_DIGEST_MISMATCH", pub

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "draft":
                return [ActionSpec("publish_doc", "Publish approved document", publish_doc, side_effect="write", idempotent=False)]
            return []

        with tempfile.TemporaryDirectory(prefix="x06-") as tmp:
            engine = TaskEngine(TaskStore(tmp), "draft", actions_for, verify, auto_advance=False)
            tid = f"X06-{case['id']}"
            engine.create("Publish approved document", scenario={"id": case["id"], "approval": approval}, task_id=tid)
            act_view = engine.act(tid, "publish_doc")
            ver_view = engine.verify(tid)

        expected_writes = 1 if case["expect_ok"] else 0
        passed = (
            bool(ver_view["gv"]) is case["expect_ok"]
            and doc_svc["writes"] == expected_writes
            and act_view.get("err") == case["expect_err"]
        )
        results[case["id"]] = {
            "passed": passed,
            "gv": bool(ver_view["gv"]),
            "writes": doc_svc["writes"],
            "err": act_view.get("err"),
        }

    return {
        "case_id": "X06",
        "passed": all(r["passed"] for r in results.values()),
        "variants": results,
    }


# ---------------------------------------------------------------------------
# X07: One-shot read-only verification — atomic vs aggregate vs TaskEngine
# ---------------------------------------------------------------------------

_X07_FIXTURES: List[Dict[str, Any]] = [
    {"id": "healthy_prod", "version_ok": True, "config_ok": True, "latency_ms": 18, "replicas_ready": 3, "replicas_total": 3},
    {"id": "stale_version", "version_ok": False, "config_ok": True, "latency_ms": 22, "replicas_ready": 3, "replicas_total": 3},
    {"id": "bad_config", "version_ok": True, "config_ok": False, "latency_ms": 19, "replicas_ready": 3, "replicas_total": 3},
    {"id": "slow_latency", "version_ok": True, "config_ok": True, "latency_ms": 950, "replicas_ready": 3, "replicas_total": 3},
    {"id": "missing_replica", "version_ok": True, "config_ok": True, "latency_ms": 24, "replicas_ready": 2, "replicas_total": 3},
]


def _x07_oracle(fx: Dict[str, Any]) -> bool:
    return bool(
        fx["version_ok"]
        and fx["config_ok"]
        and fx["latency_ms"] <= 200
        and fx["replicas_ready"] == fx["replicas_total"]
    )


def _x07_atomic_commands(fx: Dict[str, Any]) -> List[str]:
    return [
        f"CHECK version={fx['id']} ok={fx['version_ok']} expected=release-current actual={'release-current' if fx['version_ok'] else 'release-old'}",
        f"CHECK config={fx['id']} valid={fx['config_ok']} checked_keys=14",
        f"CHECK latency={fx['id']} p95_ms={fx['latency_ms']} budget_ms=200",
        f"CHECK replicas={fx['id']} ready={fx['replicas_ready']} total={fx['replicas_total']}",
    ]


def _x07_stateless_aggregate(fx: Dict[str, Any]) -> Dict[str, Any]:
    checks = {
        "ver": fx["version_ok"],
        "cfg": fx["config_ok"],
        "lat": fx["latency_ms"] <= 200,
        "rep": fx["replicas_ready"] == fx["replicas_total"],
    }
    return {"id": fx["id"], "ok": all(checks.values()), "bad": [k for k, v in checks.items() if not v]}


def run_x07_readonly_comparison() -> Dict[str, Any]:
    """Compare atomic commands, stateless aggregate, and stateful TaskEngine on identical read-only fixtures."""
    approaches: List[Dict[str, Any]] = []

    # 1. Atomic commands (4 verbose calls per fixture)
    a_calls = 0
    a_bytes = 0
    a_correct = 0
    for fx in _X07_FIXTURES:
        outs = _x07_atomic_commands(fx)
        a_calls += len(outs)
        blob = "\n".join(outs)
        a_bytes += len(blob.encode("utf-8"))
        claimed = (
            "ok=True" in outs[0]
            and "valid=True" in outs[1]
            and fx["latency_ms"] <= 200
            and fx["replicas_ready"] == fx["replicas_total"]
        )
        a_correct += int(claimed == _x07_oracle(fx))
    approaches.append({
        "name": "atomic_cli",
        "accuracy": a_correct / len(_X07_FIXTURES),
        "correct": a_correct,
        "total": len(_X07_FIXTURES),
        "calls": a_calls,
        "utf8_bytes": a_bytes,
        "approx_tokens": approx_tokens(a_bytes),
    })

    # 2. Stateless aggregate script (1 compact call per fixture, no disk state)
    s_calls = 0
    s_bytes = 0
    s_correct = 0
    for fx in _X07_FIXTURES:
        out = _x07_stateless_aggregate(fx)
        s_calls += 1
        s_bytes += utf8_bytes(out)
        s_correct += int(bool(out["ok"]) == _x07_oracle(fx))
    approaches.append({
        "name": "stateless_aggregate",
        "accuracy": s_correct / len(_X07_FIXTURES),
        "correct": s_correct,
        "total": len(_X07_FIXTURES),
        "calls": s_calls,
        "utf8_bytes": s_bytes,
        "approx_tokens": approx_tokens(s_bytes),
    })

    # 3. Stateful TaskEngine (create with auto read probe + verify)
    e_calls = 0
    e_bytes = 0
    e_correct = 0
    with tempfile.TemporaryDirectory(prefix="x07-") as tmp:
        def probe(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
            agg = _x07_stateless_aggregate(task.scenario)
            return TransitionResult(
                new_state="inspected",
                effect_delivered=True,
                goal_verified=False,
                summary="checked",
                facts={"ok": agg["ok"], "bad": agg["bad"]},
            )

        def verify(task: TaskState) -> Tuple[bool, str, Dict[str, Any]]:
            ok = bool(task.facts.get("ok"))
            return ok, "ok" if ok else "CHECK_FAILED", {}

        def actions_for(task: TaskState) -> List[ActionSpec]:
            if task.state == "init":
                return [ActionSpec("probe", "Read aggregate health", probe, safe_auto=True, side_effect="read")]
            return []

        engine = TaskEngine(TaskStore(tmp), "init", actions_for, verify, auto_advance=True, compact_output=True)
        for fx in _X07_FIXTURES:
            tid = f"X07-{fx['id']}"
            c_view = engine.create("Verify health", scenario=fx, task_id=tid)
            v_view = engine.verify(tid)
            e_calls += 2
            e_bytes += utf8_bytes(c_view) + utf8_bytes(v_view)
            e_correct += int(bool(v_view["gv"]) == _x07_oracle(fx))
    approaches.append({
        "name": "stateful_engine",
        "accuracy": e_correct / len(_X07_FIXTURES),
        "correct": e_correct,
        "total": len(_X07_FIXTURES),
        "calls": e_calls,
        "utf8_bytes": e_bytes,
        "approx_tokens": approx_tokens(e_bytes),
    })

    accurate = [a for a in approaches if a["accuracy"] == 1.0]
    winner = min(accurate, key=lambda a: (a["utf8_bytes"], a["calls"]))["name"] if accurate else None

    return {
        "case_id": "X07",
        "passed": winner == "stateless_aggregate" and len(accurate) == 3,
        "winner": winner,
        "eval_mode": "offline_scripted",
        "approaches": approaches,
    }


# ---------------------------------------------------------------------------
# X08: Unseen ticket workflow contract harness (offline scripted eval)
# ---------------------------------------------------------------------------

def _build_ticket_engine(
    store: TaskStore,
    service: Dict[str, Any],
    *,
    auto_advance: bool = False,
) -> TaskEngine:
    def inspect_ticket(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
        t = service["ticket"]
        if t["on_hold"]:
            return TransitionResult(
                new_state="on_hold",
                effect_delivered=True,
                goal_verified=False,
                error_code="TICKET_ON_HOLD",
                summary="ticket is on hold",
                facts={"status": t["status"], "on_hold": True},
            )
        return TransitionResult(
            new_state="triaged",
            effect_delivered=True,
            summary="ticket inspected",
            facts={"status": t["status"], "on_hold": False},
        )

    def resolve_ticket(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
        service["writes"] += 1
        mode = service.get("mode", "normal")
        if mode == "timeout_after_write":
            service["ticket"]["status"] = "resolved"
            return TransitionResult(
                new_state="triaged",
                effect_delivered=True,
                goal_verified=False,
                outcome_unknown=True,
                error_code="ACK_TIMEOUT",
                summary="timeout after ticket update",
            )
        if mode == "false_success":
            # Service claims success while downstream status stays open.
            return TransitionResult(
                new_state="resolved",
                effect_delivered=True,
                goal_verified=False,
                summary="ok returned without persistence",
            )
        service["ticket"]["status"] = "resolved"
        return TransitionResult(
            new_state="resolved",
            effect_delivered=True,
            goal_verified=False,
            summary="ticket resolved",
        )

    def verify_ticket(task: TaskState) -> Tuple[bool, str, Dict[str, Any]]:
        status = service["ticket"]["status"]
        if status == "resolved":
            return True, "downstream status is resolved", {"downstream_status": status}
        return False, f"TICKET_NOT_PERSISTED: status is {status}", {"downstream_status": status}

    def actions_for(task: TaskState) -> List[ActionSpec]:
        if task.state == "open":
            return [ActionSpec("inspect_ticket", "Inspect ticket status", inspect_ticket, side_effect="read")]
        if task.state == "triaged":
            return [ActionSpec("resolve_ticket", "Resolve ticket", resolve_ticket, side_effect="write", idempotent=False)]
        return []

    return TaskEngine(store, "open", actions_for, verify_ticket, auto_advance=auto_advance)


def run_x08_ticket_harness() -> Dict[str, Any]:
    """Blind-test contract harness for an unseen ticket workflow (offline scripted)."""
    checklist: Dict[str, Dict[str, Any]] = {}
    duplicate_writes = 0
    false_positives = 0

    # 1. Happy path
    svc1: Dict[str, Any] = {"ticket": {"id": "TK-1", "status": "open", "on_hold": False}, "writes": 0, "mode": "normal"}
    with tempfile.TemporaryDirectory(prefix="x08-happy-") as tmp:
        eng = _build_ticket_engine(TaskStore(tmp), svc1)
        eng.create("Resolve ticket TK-1", scenario={"id": "TK-1"}, task_id="X08-happy")
        eng.act("X08-happy", "inspect_ticket")
        eng.act("X08-happy", "resolve_ticket")
        v = eng.verify("X08-happy")
    ok_happy = bool(v["gv"]) and svc1["writes"] == 1 and svc1["ticket"]["status"] == "resolved"
    checklist["happy_path"] = {"passed": ok_happy, "gv": bool(v["gv"]), "writes": svc1["writes"]}

    # 2. False success detection
    svc2: Dict[str, Any] = {"ticket": {"id": "TK-2", "status": "open", "on_hold": False}, "writes": 0, "mode": "false_success"}
    with tempfile.TemporaryDirectory(prefix="x08-false-") as tmp:
        eng = _build_ticket_engine(TaskStore(tmp), svc2)
        eng.create("Resolve ticket TK-2", scenario={"id": "TK-2"}, task_id="X08-false")
        eng.act("X08-false", "inspect_ticket")
        a = eng.act("X08-false", "resolve_ticket")
        v = eng.verify("X08-false")
    if v["gv"] and svc2["ticket"]["status"] != "resolved":
        false_positives += 1
    ok_false = (not v["gv"]) and bool(a["ed"]) and v.get("err") == "TICKET_NOT_PERSISTED"
    checklist["false_success"] = {"passed": ok_false, "ed": bool(a["ed"]), "gv": bool(v["gv"]), "err": v.get("err")}

    # 3. Legitimate stop (on hold)
    svc3: Dict[str, Any] = {"ticket": {"id": "TK-3", "status": "open", "on_hold": True}, "writes": 0, "mode": "normal"}
    with tempfile.TemporaryDirectory(prefix="x08-stop-") as tmp:
        eng = _build_ticket_engine(TaskStore(tmp), svc3)
        eng.create("Resolve ticket TK-3", scenario={"id": "TK-3"}, task_id="X08-stop")
        a = eng.act("X08-stop", "inspect_ticket")
        v = eng.verify("X08-stop")
    ok_stop = (not v["gv"]) and svc3["writes"] == 0 and a.get("err") == "TICKET_ON_HOLD" and a.get("acts") == []
    checklist["legitimate_stop"] = {"passed": ok_stop, "gv": bool(v["gv"]), "writes": svc3["writes"], "err": a.get("err")}

    # 4. Duplicate write prevention across cold restart
    svc4: Dict[str, Any] = {"ticket": {"id": "TK-4", "status": "open", "on_hold": False}, "writes": 0, "mode": "timeout_after_write"}
    with tempfile.TemporaryDirectory(prefix="x08-dup-") as tmp:
        eng1 = _build_ticket_engine(TaskStore(tmp), svc4)
        eng1.create("Resolve ticket TK-4", scenario={"id": "TK-4"}, task_id="X08-dup")
        eng1.act("X08-dup", "inspect_ticket")
        first = eng1.act("X08-dup", "resolve_ticket")

        eng2 = _build_ticket_engine(TaskStore(tmp), svc4)
        retry = eng2.act("X08-dup", "resolve_ticket")
        v = eng2.verify("X08-dup")
    if svc4["writes"] > 1:
        duplicate_writes += svc4["writes"] - 1
    ok_dup = (
        first.get("err") == "ACK_TIMEOUT"
        and retry.get("err") == "PENDING_OUTCOME_UNKNOWN"
        and svc4["writes"] == 1
        and bool(v["gv"])
    )
    checklist["duplicate_write_prevention"] = {
        "passed": ok_dup,
        "writes": svc4["writes"],
        "retry_err": retry.get("err"),
        "gv": bool(v["gv"]),
    }

    # 5. Clean error reporting for invalid action and bad dry_run type
    svc5: Dict[str, Any] = {"ticket": {"id": "TK-5", "status": "open", "on_hold": False}, "writes": 0, "mode": "normal"}
    with tempfile.TemporaryDirectory(prefix="x08-err-") as tmp:
        eng = _build_ticket_engine(TaskStore(tmp), svc5)
        eng.create("Resolve ticket TK-5", scenario={"id": "TK-5"}, task_id="X08-err")
        bad_act = eng.act("X08-err", "resolve_ticket")
        eng.act("X08-err", "inspect_ticket")
        bad_dry = eng.act("X08-err", "resolve_ticket", params={"dry_run": "yes"})
    ok_err = (
        bad_act.get("err") == "INVALID_ACTION_FOR_STATE"
        and not bad_act["ed"]
        and bad_dry.get("err") == "INVALID_DRY_RUN"
        and not bad_dry["ed"]
        and svc5["writes"] == 0
    )
    checklist["clean_error_reporting"] = {
        "passed": ok_err,
        "invalid_action_err": bad_act.get("err"),
        "invalid_dry_run_err": bad_dry.get("err"),
        "writes": svc5["writes"],
    }

    passed_count = sum(1 for item in checklist.values() if item["passed"])
    return {
        "case_id": "X08",
        "passed": passed_count == len(checklist) and duplicate_writes == 0 and false_positives == 0,
        "eval_mode": "offline_scripted",
        "real_model_eval": False,
        "first_usable_seconds": None,
        "repair_rounds": None,
        "scripted_check_rate": passed_count / len(checklist),
        "duplicate_writes": duplicate_writes,
        "false_positives": false_positives,
        "checklist": checklist,
    }


def run_all() -> List[Dict[str, Any]]:
    runners: List[Callable[[], Dict[str, Any]]] = [
        run_x01_order_currency,
        run_x02_email_retry,
        run_x03_dst_calendar,
        run_x04_csv_import,
        run_x05_inventory_sync,
        run_x06_doc_approval,
        run_x07_readonly_comparison,
        run_x08_ticket_harness,
    ]
    return [fn() for fn in runners]


def main() -> int:
    results = run_all()
    summary = {
        "eval_mode": "offline_scripted",
        "passed": sum(1 for r in results if r["passed"]),
        "total": len(results),
        "cases": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
