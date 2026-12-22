"""Simulated auth, human-approval, quorum, and principal-isolation workflows.

Stdlib-only, offline, virtual-clock reference adapter demonstrating H01-H08:
- H01: Cold start while awaiting human login stays in `await_human` (read-only).
- H02: Logged-in account/tenant mismatch blocks all writes with explicit reason.
- H03: Post-approval payload changes invalidate approval and report a field diff.
- H04: Revoked, expired, or replayed approvals never trigger extra executions.
- H05: Lost write ACK stays pending-locked if another principal achieved the effect.
- H06: Shared auth session mutations invalidate stale snapshots via version checks.
- H07: Cross-version approver signatures never combine to satisfy quorum.
- H08: Cancelled tasks remain immutable even if a late valid login callback arrives.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from task_aware import ActionSpec, TaskEngine, TaskState, TaskStore, TransitionResult


BINDING_FIELDS = ("object_id", "recipient", "amount", "currency", "price", "doc_version")


class VirtualClock:
    """Deterministic monotonic clock for offline tests."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = float(start)

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("virtual clock cannot move backwards")
        self._now += float(seconds)
        return self._now


@dataclass(frozen=True)
class Proposal:
    """Immutable business proposal whose fields bind an approval."""

    object_id: str
    recipient: str
    amount: float
    currency: str
    price: float
    doc_version: int

    def to_binding_dict(self) -> Dict[str, Any]:
        return {name: getattr(self, name) for name in BINDING_FIELDS}

    def digest(self) -> str:
        raw = json.dumps(self.to_binding_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def payload_diff(approved: Proposal, current: Proposal) -> Dict[str, Dict[str, Any]]:
    """Return per-field differences between an approved and current proposal."""
    old = approved.to_binding_dict()
    new = current.to_binding_dict()
    return {
        name: {"approved": old[name], "current": new[name]}
        for name in BINDING_FIELDS
        if old[name] != new[name]
    }


@dataclass
class SharedAuthSession:
    """Shared login session whose version increments on every mutation."""

    clock: VirtualClock
    logged_in: bool = False
    account: Optional[str] = None
    tenant: Optional[str] = None
    version: int = 1
    updated_at: float = 0.0

    def __post_init__(self) -> None:
        self.updated_at = self.clock.now()

    def login(self, account: str, tenant: str) -> int:
        self.logged_in = True
        self.account = account
        self.tenant = tenant
        self.version += 1
        self.updated_at = self.clock.now()
        return self.version

    def refresh(self) -> int:
        self.version += 1
        self.updated_at = self.clock.now()
        return self.version

    def logout(self) -> int:
        self.logged_in = False
        self.account = None
        self.tenant = None
        self.version += 1
        self.updated_at = self.clock.now()
        return self.version

    def snapshot(self) -> Dict[str, Any]:
        return {
            "logged_in": self.logged_in,
            "account": self.account,
            "tenant": self.tenant,
            "auth_version": self.version,
            "observed_at": self.clock.now(),
            "session_updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    object_id: str
    payload_digest: str
    doc_version: int
    approver: str
    role: str
    issued_at: float
    expires_at: float
    revoked: bool = False
    snapshot: Optional[Proposal] = None


@dataclass(frozen=True)
class QuorumPolicy:
    min_approvers: int = 1
    required_roles: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.min_approvers < 1:
            raise ValueError("min_approvers must be >= 1")


class ApprovalService:
    """In-memory approval registry enforcing TTL, revocation, and at-most-once use."""

    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        self._records: Dict[str, ApprovalRecord] = {}
        self._revoked: Set[str] = set()
        self._consumed: Set[str] = set()

    def issue(
        self,
        approval_id: str,
        proposal: Proposal,
        approver: str,
        role: str = "approver",
        ttl_seconds: float = 300.0,
    ) -> ApprovalRecord:
        now = self.clock.now()
        rec = ApprovalRecord(
            approval_id=approval_id,
            object_id=proposal.object_id,
            payload_digest=proposal.digest(),
            doc_version=proposal.doc_version,
            approver=approver,
            role=role,
            issued_at=now,
            expires_at=now + ttl_seconds,
            revoked=False,
            snapshot=proposal,
        )
        self._records[approval_id] = rec
        return rec

    def revoke(self, approval_id: str) -> None:
        self._revoked.add(approval_id)

    def get(self, approval_id: str) -> Optional[ApprovalRecord]:
        return self._records.get(approval_id)

    def is_revoked(self, approval_id: str) -> bool:
        rec = self._records.get(approval_id)
        return approval_id in self._revoked or (rec is not None and rec.revoked)

    def is_consumed(self, approval_id: str) -> bool:
        return approval_id in self._consumed

    def validate(self, approval_id: str, current: Proposal) -> Tuple[bool, str, Dict[str, Any]]:
        rec = self._records.get(approval_id)
        if rec is None:
            return False, "APPROVAL_NOT_FOUND", {"approval_id": approval_id}
        if self.is_revoked(approval_id):
            return False, "APPROVAL_REVOKED", {"approval_id": approval_id}
        if self.clock.now() >= rec.expires_at:
            return False, "APPROVAL_EXPIRED", {
                "approval_id": approval_id,
                "expired_at": rec.expires_at,
                "now": self.clock.now(),
            }
        if self.is_consumed(approval_id):
            return False, "APPROVAL_REPLAYED", {"approval_id": approval_id}
        if rec.object_id != current.object_id or rec.payload_digest != current.digest():
            details: Dict[str, Any] = {
                "approval_id": approval_id,
                "approved_digest": rec.payload_digest,
                "current_digest": current.digest(),
                "reapproval_required": True,
            }
            if rec.snapshot is not None:
                details["diff"] = payload_diff(rec.snapshot, current)
            return False, "APPROVAL_INVALIDATED_DIFF", details
        return True, "", {"approval_id": approval_id, "payload_digest": rec.payload_digest}

    def consume(self, approval_id: str, current: Proposal) -> Tuple[bool, str, Dict[str, Any]]:
        ok, err, details = self.validate(approval_id, current)
        if not ok:
            return False, err, details
        self._consumed.add(approval_id)
        return True, "", details

    def evaluate_quorum(
        self,
        approval_ids: Iterable[str],
        current: Proposal,
        policy: QuorumPolicy,
    ) -> Dict[str, Any]:
        """Evaluate quorum strictly within one object_id, doc_version, and digest."""
        now = self.clock.now()
        target_digest = current.digest()
        matching_by_approver: Dict[str, ApprovalRecord] = {}
        matching_roles: Set[str] = set()
        cross_version: Dict[str, List[str]] = {}
        rejected: List[Dict[str, str]] = []

        for aid in approval_ids:
            rec = self._records.get(aid)
            if rec is None:
                rejected.append({"approval_id": aid, "reason": "APPROVAL_NOT_FOUND"})
                continue
            if self.is_revoked(aid):
                rejected.append({"approval_id": aid, "reason": "APPROVAL_REVOKED"})
                continue
            if now >= rec.expires_at:
                rejected.append({"approval_id": aid, "reason": "APPROVAL_EXPIRED"})
                continue
            if self.is_consumed(aid):
                rejected.append({"approval_id": aid, "reason": "APPROVAL_REPLAYED"})
                continue
            if (
                rec.object_id != current.object_id
                or rec.doc_version != current.doc_version
                or rec.payload_digest != target_digest
            ):
                key = f"{rec.object_id}@doc{rec.doc_version}:{rec.payload_digest}"
                cross_version.setdefault(key, []).append(aid)
                rejected.append({"approval_id": aid, "reason": "VERSION_OR_DIGEST_MISMATCH"})
                continue
            if rec.approver not in matching_by_approver:
                matching_by_approver[rec.approver] = rec
            matching_roles.add(rec.role)

        matched_count = len(matching_by_approver)
        matched_ids = sorted(rec.approval_id for rec in matching_by_approver.values())
        missing_roles = [r for r in policy.required_roles if r not in matching_roles]
        if matched_count >= policy.min_approvers and not missing_roles:
            return {
                "ok": True,
                "error_code": None,
                "matched_count": matched_count,
                "matched_approvers": sorted(matching_by_approver),
                "matched_approval_ids": matched_ids,
                "missing_roles": [],
                "cross_version": cross_version,
                "rejected": rejected,
            }

        if cross_version and (matched_count + sum(len(v) for v in cross_version.values())) >= policy.min_approvers:
            err = "CROSS_VERSION_QUORUM_REFUSED"
        elif missing_roles:
            err = "MISSING_REQUIRED_ROLES"
        else:
            err = "INSUFFICIENT_QUORUM"

        return {
            "ok": False,
            "error_code": err,
            "matched_count": matched_count,
            "matched_approvers": sorted(matching_by_approver),
            "matched_approval_ids": matched_ids,
            "missing_roles": missing_roles,
            "cross_version": cross_version,
            "rejected": rejected,
        }


@dataclass
class LedgerOutcome:
    object_id: str
    recipient: str
    amount: float
    currency: str
    principal_account: str
    principal_tenant: str
    intent_id: str


class SimulatedLedger:
    """Tracks committed effects with explicit principal attribution."""

    def __init__(self) -> None:
        self.outcomes: List[LedgerOutcome] = []
        self.writes: int = 0

    def record(self, outcome: LedgerOutcome) -> None:
        self.outcomes.append(outcome)
        self.writes += 1

    def find_matching_effect(
        self,
        proposal: Proposal,
        account: str,
        tenant: str,
        intent_id: Optional[str] = None,
    ) -> Optional[LedgerOutcome]:
        for item in self.outcomes:
            if (
                item.object_id == proposal.object_id
                and item.recipient == proposal.recipient
                and item.amount == proposal.amount
                and item.currency == proposal.currency
                and item.principal_account == account
                and item.principal_tenant == tenant
                and (intent_id is None or item.intent_id == intent_id)
            ):
                return item
        return None

    def find_any_account_effect(self, proposal: Proposal) -> List[LedgerOutcome]:
        return [
            item
            for item in self.outcomes
            if (
                item.object_id == proposal.object_id
                and item.recipient == proposal.recipient
                and item.amount == proposal.amount
                and item.currency == proposal.currency
            )
        ]


def build_approval_engine(
    store: TaskStore,
    auth: SharedAuthSession,
    approvals: ApprovalService,
    ledger: SimulatedLedger,
    proposal_provider: Callable[[], Proposal],
    *,
    expected_account: str,
    expected_tenant: str,
    lose_ack: bool = False,
    allow_cancel: bool = False,
    policy: Optional[QuorumPolicy] = None,
    require_approval: bool = True,
) -> TaskEngine:
    """Build a TaskEngine enforcing human wait, principal isolation, and approval guards."""

    def _identity_ok(snap: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        if not snap.get("logged_in"):
            return False, "AWAIT_HUMAN"
        if snap.get("account") != expected_account or snap.get("tenant") != expected_tenant:
            return False, "IDENTITY_MISMATCH"
        return True, None

    def _session_is_fresh(task: TaskState) -> bool:
        observed_ver = task.obs.get("auth_version")
        return isinstance(observed_ver, int) and observed_ver == auth.version

    def _check_login(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
        snap = auth.snapshot()
        task.obs = dict(snap)
        ok, err = _identity_ok(snap)
        if not ok:
            if err == "AWAIT_HUMAN":
                return TransitionResult(
                    "await_human",
                    effect_delivered=True,
                    goal_verified=False,
                    summary="waiting for human login",
                    error_code="AWAIT_HUMAN",
                    facts={"auth_version": snap["auth_version"]},
                )
            return TransitionResult(
                "identity_mismatch",
                effect_delivered=True,
                goal_verified=False,
                summary="logged-in account or tenant mismatch",
                error_code="IDENTITY_MISMATCH",
                facts={
                    "expected_account": expected_account,
                    "expected_tenant": expected_tenant,
                    "actual_account": snap["account"],
                    "actual_tenant": snap["tenant"],
                    "auth_version": snap["auth_version"],
                },
            )
        next_state = "ready_to_submit" if not require_approval else "await_approval"
        return TransitionResult(
            next_state,
            effect_delivered=True,
            goal_verified=False,
            summary="identity verified",
            facts={"account": snap["account"], "tenant": snap["tenant"], "auth_version": snap["auth_version"]},
        )

    def _cancel(task: TaskState, _params: Dict[str, Any]) -> TransitionResult:
        return TransitionResult(
            "cancelled",
            effect_delivered=False,
            goal_verified=False,
            failed=True,
            error_code="USER_CANCELLED",
            summary="cancelled by user",
        )

    def _submit(task: TaskState, params: Dict[str, Any]) -> TransitionResult:
        if task.state == "cancelled" or task.failed:
            return TransitionResult(
                "cancelled",
                effect_delivered=False,
                goal_verified=False,
                failed=True,
                error_code="TASK_CANCELLED",
                summary="task cancelled",
            )
        # Re-check shared auth freshness before any write.
        if not _session_is_fresh(task):
            task.obs = {}
            return TransitionResult(
                "await_human",
                effect_delivered=False,
                goal_verified=False,
                error_code="STALE_SHARED_AUTH_SESSION",
                summary="shared login state changed; re-read identity",
            )
        live_snap = auth.snapshot()
        ok_id, err_id = _identity_ok(live_snap)
        if not ok_id:
            task.obs = dict(live_snap)
            return TransitionResult(
                "await_human" if err_id == "AWAIT_HUMAN" else "identity_mismatch",
                effect_delivered=False,
                goal_verified=False,
                error_code=err_id,
                summary="identity check failed before write",
            )

        current = proposal_provider()
        if require_approval:
            approval_ids = params.get("approval_ids")
            if approval_ids is None:
                single = params.get("approval_id")
                approval_ids = [single] if single else []
            if not approval_ids:
                return TransitionResult(
                    "await_approval",
                    effect_delivered=False,
                    goal_verified=False,
                    error_code="APPROVAL_REQUIRED",
                    summary="approval required",
                )
            if policy is not None:
                qres = approvals.evaluate_quorum(approval_ids, current, policy)
                if not qres["ok"]:
                    return TransitionResult(
                        "await_approval",
                        effect_delivered=False,
                        goal_verified=False,
                        error_code=qres["error_code"],
                        summary="quorum check failed",
                        facts={"quorum": qres},
                    )
                for aid in qres["matched_approval_ids"]:
                    ok_c, err_c, det = approvals.consume(aid, current)
                    if not ok_c:
                        return TransitionResult(
                            "await_approval",
                            effect_delivered=False,
                            goal_verified=False,
                            error_code=err_c,
                            summary="approval invalid",
                            facts=det,
                        )
            else:
                ok_c, err_c, det = approvals.consume(approval_ids[0], current)
                if not ok_c:
                    return TransitionResult(
                        "await_approval",
                        effect_delivered=False,
                        goal_verified=False,
                        error_code=err_c,
                        summary="approval invalid or stale",
                        facts=det,
                    )

        intent_id = task.pending_action["id"]
        outcome = LedgerOutcome(
            object_id=current.object_id,
            recipient=current.recipient,
            amount=current.amount,
            currency=current.currency,
            principal_account=expected_account,
            principal_tenant=expected_tenant,
            intent_id=intent_id,
        )
        ledger.record(outcome)
        facts = {
            "intent_id": intent_id,
            "object_id": current.object_id,
            "payload_digest": current.digest(),
            "principal_account": expected_account,
            "principal_tenant": expected_tenant,
        }
        if lose_ack:
            return TransitionResult(
                "submitted",
                effect_delivered=True,
                goal_verified=False,
                outcome_unknown=True,
                error_code="ACK_TIMEOUT",
                summary="write delivered but acknowledgement lost",
                facts=facts,
            )
        return TransitionResult(
            "submitted",
            effect_delivered=True,
            goal_verified=False,
            summary="write submitted",
            facts=facts,
        )

    def _actions(task: TaskState) -> List[ActionSpec]:
        if task.state == "cancelled" or task.failed or task.done:
            return []
        if task.write_locked:
            return [ActionSpec("check_login", "Re-read current identity", _check_login, side_effect="read")]
        acts: List[ActionSpec] = []
        if task.state in ("await_human", "identity_mismatch"):
            acts.append(ActionSpec("check_login", "Read current login session", _check_login, side_effect="read"))
            if allow_cancel:
                acts.append(ActionSpec("cancel", "Cancel waiting task", _cancel, side_effect="read"))
            return acts
        if task.state in ("await_approval", "ready_to_submit"):
            # If the shared auth session drifted while waiting, force a fresh read-only check.
            if not _session_is_fresh(task):
                return [ActionSpec("check_login", "Re-read stale shared login session", _check_login, side_effect="read")]
            acts.append(ActionSpec("submit", "Execute approved action", _submit, side_effect="write"))
            acts.append(ActionSpec("check_login", "Re-read login session", _check_login, side_effect="read"))
            if allow_cancel:
                acts.append(ActionSpec("cancel", "Cancel task", _cancel, side_effect="read"))
            return acts
        if task.state == "submitted":
            return [ActionSpec("check_login", "Re-read login session", _check_login, side_effect="read")]
        return []

    def _verify(task: TaskState) -> Tuple[bool, str, Dict[str, Any], Optional[str]]:
        if task.state == "cancelled" or task.failed:
            return False, "TASK_CANCELLED: terminal cancelled state is immutable", {}, "TASK_CANCELLED"
        current = proposal_provider()
        intent = task.pending_action or task.accepted_action
        intent_id = intent.get("id") if intent else task.facts.get("intent_id")
        match = ledger.find_matching_effect(
            current,
            account=expected_account,
            tenant=expected_tenant,
            intent_id=intent_id,
        )
        if match is not None:
            return True, "verified matching principal outcome", {"verified_intent": match.intent_id}, None
        others = ledger.find_any_account_effect(current)
        if others:
            return (
                False,
                "PRINCIPAL_MISMATCH: outcome belongs to a different account or tenant",
                {"observed_principals": sorted({f"{o.principal_tenant}:{o.principal_account}" for o in others})},
                "PRINCIPAL_MISMATCH",
            )
        return False, "OUTCOME_NOT_FOUND: no matching effect recorded", {}, "OUTCOME_NOT_FOUND"

    def _discover(_task: TaskState) -> Dict[str, Any]:
        return auth.snapshot()

    return TaskEngine(
        store=store,
        initial_state="await_human",
        actions_for_state=_actions,
        verifier=_verify,
        discoverer=_discover,
        auto_advance=False,
    )


def deliver_login_callback(
    engine: TaskEngine,
    task_id: str,
    auth: SharedAuthSession,
    account: str,
    tenant: str,
) -> Dict[str, Any]:
    """Simulate a late or timely login callback reaching a task."""
    auth.login(account, tenant)
    return engine.act(task_id, "check_login")
