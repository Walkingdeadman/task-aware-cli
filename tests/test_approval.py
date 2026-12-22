"""Offline tests for simulated auth, approval, quorum, and principal isolation (H01-H08)."""

from __future__ import annotations

import tempfile
import unittest

from examples.approval import (
    ApprovalService,
    LedgerOutcome,
    Proposal,
    QuorumPolicy,
    SharedAuthSession,
    SimulatedLedger,
    VirtualClock,
    build_approval_engine,
    deliver_login_callback,
)
from task_aware import TaskStore


class ApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)
        self.clock = VirtualClock(1000.0)
        self.auth = SharedAuthSession(self.clock)
        self.approvals = ApprovalService(self.clock)
        self.ledger = SimulatedLedger()
        self.proposal = Proposal(
            object_id="doc-42",
            recipient="payee-a",
            amount=100.0,
            currency="USD",
            price=25.0,
            doc_version=1,
        )

    def _engine(self, **kwargs):
        return build_approval_engine(
            self.store,
            self.auth,
            self.approvals,
            self.ledger,
            lambda: self.proposal,
            expected_account=kwargs.pop("expected_account", "acct-alpha"),
            expected_tenant=kwargs.pop("expected_tenant", "tenant-prod"),
            **kwargs,
        )

    # ── H01: Cold start during QR/human login ────────────────────────────

    def test_h01_cold_start_stays_await_human_read_only(self) -> None:
        engine = self._engine()
        created = engine.create("transfer", task_id="h01")
        self.assertEqual(created["st"], "await_human")
        self.assertFalse(created["ok"])
        self.assertFalse(created["gv"])
        self.assertNotIn("fail", created)
        self.assertEqual(created["acts"], ["check_login"])

        checked = engine.act("h01", "check_login")
        self.assertEqual(checked["st"], "await_human")
        self.assertEqual(checked["err"], "AWAIT_HUMAN")
        self.assertFalse(checked["ok"])
        self.assertFalse(checked["gv"])
        self.assertNotIn("fail", checked)

        # Cold restart must not busy-loop, mark terminal, or expose writes.
        restarted = self._engine()
        resumed = restarted.resume("h01")
        self.assertEqual(resumed["st"], "await_human")
        self.assertFalse(resumed["ok"])
        self.assertNotIn("fail", resumed)
        self.assertEqual(resumed["acts"], ["check_login"])

        described = restarted.actions("h01", describe=True)
        self.assertEqual([a["side_effect"] for a in described["acts"]], ["read"])
        self.assertEqual(self.store.load("h01").attempts, 1)
        self.assertEqual(self.ledger.writes, 0)

    # ── H02: Wrong account or tenant blocks writes ───────────────────────

    def test_h02_identity_mismatch_blocks_writes(self) -> None:
        engine = self._engine()
        engine.create("transfer", task_id="h02-acct")
        self.auth.login("acct-wrong", "tenant-prod")
        res = engine.act("h02-acct", "check_login")
        self.assertEqual(res["st"], "identity_mismatch")
        self.assertEqual(res["err"], "IDENTITY_MISMATCH")
        self.assertEqual(res["acts"], ["check_login"])
        self.assertEqual(res["facts"]["actual_account"], "acct-wrong")
        self.assertEqual(res["facts"]["expected_account"], "acct-alpha")

        blocked = engine.act("h02-acct", "submit")
        self.assertEqual(blocked["err"], "INVALID_ACTION_FOR_STATE")
        self.assertEqual(self.ledger.writes, 0)

        # Wrong tenant with matching account is also blocked.
        engine.create("transfer", task_id="h02-tenant")
        self.auth.login("acct-alpha", "tenant-stage")
        res2 = engine.act("h02-tenant", "check_login")
        self.assertEqual(res2["st"], "identity_mismatch")
        self.assertEqual(res2["err"], "IDENTITY_MISMATCH")
        self.assertEqual(res2["facts"]["actual_tenant"], "tenant-stage")
        self.assertEqual(self.ledger.writes, 0)

    # ── H03: Payload change after approval invalidates approval with diff ─

    def test_h03_post_approval_changes_invalidate_with_diff(self) -> None:
        cases = [
            ("recipient", dict(recipient="payee-b")),
            ("amount", dict(amount=999.0)),
            ("price", dict(price=40.0)),
            ("doc_version", dict(doc_version=2)),
        ]
        for field_name, patch in cases:
            with self.subTest(changed_field=field_name):
                base = Proposal(
                    object_id="doc-42",
                    recipient="payee-a",
                    amount=100.0,
                    currency="USD",
                    price=25.0,
                    doc_version=1,
                )
                self.proposal = base
                self.auth.login("acct-alpha", "tenant-prod")
                aid = f"appr-h03-{field_name}"
                self.approvals.issue(aid, base, approver="mgr-1")

                tid = f"h03-{field_name}"
                engine = self._engine()
                engine.create("transfer", task_id=tid)
                engine.act(tid, "check_login")

                # Mutate proposal after approval.
                kwargs = base.to_binding_dict()
                kwargs.update(patch)
                self.proposal = Proposal(**kwargs)

                out = engine.act(tid, "submit", params={"approval_id": aid})
                self.assertEqual(out["err"], "APPROVAL_INVALIDATED_DIFF")
                self.assertFalse(out["ed"])
                self.assertFalse(out["gv"])
                self.assertTrue(out["facts"]["reapproval_required"])
                self.assertIn(field_name, out["facts"]["diff"])
                self.assertEqual(out["facts"]["diff"][field_name]["approved"], getattr(base, field_name))
                self.assertEqual(out["facts"]["diff"][field_name]["current"], patch[field_name])
                self.assertEqual(self.ledger.writes, 0)

        # Re-approval on current payload succeeds.
        self.approvals.issue("appr-fresh", self.proposal, approver="mgr-1")
        out_ok = self._engine().act("h03-doc_version", "submit", params={"approval_id": "appr-fresh"})
        self.assertTrue(out_ok["ed"])
        self.assertEqual(self.ledger.writes, 1)
        self.assertTrue(self._engine().verify("h03-doc_version")["gv"])

    # ── H04: Revoked, expired, and replayed approvals ────────────────────

    def test_h04_revoked_expired_and_replayed_approvals(self) -> None:
        self.auth.login("acct-alpha", "tenant-prod")
        engine = self._engine()

        # Revoked approval -> 0 executions.
        self.approvals.issue("appr-revoked", self.proposal, approver="mgr-1", ttl_seconds=300)
        self.approvals.revoke("appr-revoked")
        engine.create("transfer", task_id="h04-rev")
        engine.act("h04-rev", "check_login")
        r_rev = engine.act("h04-rev", "submit", params={"approval_id": "appr-revoked"})
        self.assertEqual(r_rev["err"], "APPROVAL_REVOKED")
        self.assertFalse(r_rev["ed"])
        self.assertEqual(self.ledger.writes, 0)

        # Expired approval -> 0 executions.
        self.approvals.issue("appr-exp", self.proposal, approver="mgr-1", ttl_seconds=60)
        self.clock.advance(60.0)
        engine.create("transfer", task_id="h04-exp")
        engine.act("h04-exp", "check_login")
        r_exp = engine.act("h04-exp", "submit", params={"approval_id": "appr-exp"})
        self.assertEqual(r_exp["err"], "APPROVAL_EXPIRED")
        self.assertFalse(r_exp["ed"])
        self.assertEqual(self.ledger.writes, 0)

        # Valid approval executes at most once, even if replayed into a second task.
        self.approvals.issue("appr-once", self.proposal, approver="mgr-1", ttl_seconds=120)
        engine.create("transfer", task_id="h04-first")
        engine.act("h04-first", "check_login")
        r1 = engine.act("h04-first", "submit", params={"approval_id": "appr-once"})
        self.assertTrue(r1["ed"])
        self.assertEqual(self.ledger.writes, 1)

        engine.create("transfer", task_id="h04-replay")
        engine.act("h04-replay", "check_login")
        r2 = engine.act("h04-replay", "submit", params={"approval_id": "appr-once"})
        self.assertEqual(r2["err"], "APPROVAL_REPLAYED")
        self.assertFalse(r2["ed"])
        self.assertEqual(self.ledger.writes, 1)

    # ── H05: Lost write ACK with another account achieving same outcome ──

    def test_h05_lost_ack_wrong_principal_keeps_pending_locked(self) -> None:
        self.auth.login("acct-alpha", "tenant-prod")
        self.approvals.issue("appr-h05", self.proposal, approver="mgr-1")

        # Separate ledger where only another account completed the identical effect.
        external_ledger = SimulatedLedger()
        engine = build_approval_engine(
            self.store,
            self.auth,
            self.approvals,
            external_ledger,
            lambda: self.proposal,
            expected_account="acct-alpha",
            expected_tenant="tenant-prod",
            lose_ack=True,
        )
        engine.create("transfer", task_id="h05")
        engine.act("h05", "check_login")
        sub = engine.act("h05", "submit", params={"approval_id": "appr-h05"})
        self.assertEqual(sub["err"], "ACK_TIMEOUT")
        self.assertFalse(sub["gv"])
        self.assertEqual(sub["pending"], "submit")
        orig_intent = self.store.load("h05").pending_action["id"]

        # Replace ledger records so only a different principal achieved the same outcome.
        external_ledger.outcomes.clear()
        external_ledger.record(
            LedgerOutcome(
                object_id=self.proposal.object_id,
                recipient=self.proposal.recipient,
                amount=self.proposal.amount,
                currency=self.proposal.currency,
                principal_account="acct-other",
                principal_tenant="tenant-prod",
                intent_id=orig_intent,
            )
        )

        ver = engine.verify("h05")
        self.assertFalse(ver["gv"])
        self.assertFalse(ver["ok"])
        self.assertEqual(ver["err"], "PRINCIPAL_MISMATCH")
        self.assertEqual(ver["acts"], ["check_login"])
        self.assertEqual(ver["pin"], orig_intent)
        self.assertEqual(self.store.load("h05").pending_action["id"], orig_intent)

        # Replay remains blocked while pending.
        replay = engine.act("h05", "submit", params={"approval_id": "appr-h05"})
        self.assertEqual(replay["err"], "PENDING_OUTCOME_UNKNOWN")

        # Once the matching principal & intent appear, verification clears pending.
        external_ledger.record(
            LedgerOutcome(
                object_id=self.proposal.object_id,
                recipient=self.proposal.recipient,
                amount=self.proposal.amount,
                currency=self.proposal.currency,
                principal_account="acct-alpha",
                principal_tenant="tenant-prod",
                intent_id=orig_intent,
            )
        )
        ver_ok = engine.verify("h05")
        self.assertTrue(ver_ok["gv"])
        self.assertTrue(ver_ok["ok"])
        self.assertFalse(ver_ok["ed"])
        self.assertIsNone(self.store.load("h05").pending_action)

    # ── H06: Shared login mutated/logged out by task B while A waits ─────

    def test_h06_shared_auth_mutation_invalidates_task_a_snapshot(self) -> None:
        self.auth.login("acct-alpha", "tenant-prod")
        self.approvals.issue("appr-h06", self.proposal, approver="mgr-1")

        engine = self._engine()
        engine.create("task A", task_id="h06-a")
        ready = engine.act("h06-a", "check_login")
        self.assertEqual(ready["st"], "await_approval")
        self.assertIn("submit", ready["acts"])

        # Task B refreshes / logs out the shared session.
        self.clock.advance(5.0)
        self.auth.logout()

        # Resuming Task A must hide write actions and require re-reading identity.
        resumed = engine.resume("h06-a")
        self.assertEqual(resumed["acts"], ["check_login"])
        blocked = engine.act("h06-a", "submit", params={"approval_id": "appr-h06"})
        self.assertEqual(blocked["err"], "INVALID_ACTION_FOR_STATE")
        self.assertEqual(self.ledger.writes, 0)

        # After fresh read, Task A sees logged-out session and returns to await_human.
        rechecked = engine.act("h06-a", "check_login")
        self.assertEqual(rechecked["st"], "await_human")
        self.assertEqual(rechecked["err"], "AWAIT_HUMAN")
        self.assertEqual(self.ledger.writes, 0)

    # ── H07: Cross-version quorum accumulation refused ───────────────────

    def test_h07_cross_version_quorum_refused(self) -> None:
        self.auth.login("acct-alpha", "tenant-prod")
        p_old = Proposal(
            object_id="doc-42",
            recipient="payee-a",
            amount=100.0,
            currency="USD",
            price=25.0,
            doc_version=1,
        )
        p_new = Proposal(
            object_id="doc-42",
            recipient="payee-a",
            amount=100.0,
            currency="USD",
            price=25.0,
            doc_version=2,
        )
        self.proposal = p_new
        self.approvals.issue("a-old-fin", p_old, approver="fin-1", role="finance")
        self.approvals.issue("a-new-leg", p_new, approver="leg-1", role="legal")

        policy = QuorumPolicy(min_approvers=2, required_roles=("finance", "legal"))
        engine = self._engine(policy=policy)
        engine.create("quorum", task_id="h07")
        engine.act("h07", "check_login")

        refused = engine.act("h07", "submit", params={"approval_ids": ["a-old-fin", "a-new-leg"]})
        self.assertEqual(refused["err"], "CROSS_VERSION_QUORUM_REFUSED")
        self.assertFalse(refused["ed"])
        self.assertEqual(self.ledger.writes, 0)

        # Even if the same approver later approves the new version, old approval is ignored.
        self.approvals.issue("a-new-fin", p_new, approver="fin-1", role="finance")
        ok_res = engine.act("h07", "submit", params={"approval_ids": ["a-old-fin", "a-new-fin", "a-new-leg"]})
        self.assertTrue(ok_res["ed"])
        self.assertEqual(self.ledger.writes, 1)
        self.assertFalse(self.approvals.is_consumed("a-old-fin"))
        self.assertTrue(self.approvals.is_consumed("a-new-fin"))
        self.assertTrue(self.approvals.is_consumed("a-new-leg"))

    # ── H08: Cancel terminal state immune to late valid login callback ───

    def test_h08_cancelled_task_ignores_late_login_callback(self) -> None:
        engine = self._engine(allow_cancel=True, require_approval=False)
        engine.create("cancellable", task_id="h08")
        cancelled = engine.act("h08", "cancel")
        self.assertEqual(cancelled["st"], "cancelled")
        self.assertTrue(cancelled["fail"])
        self.assertFalse(cancelled["ok"])
        self.assertEqual(cancelled["acts"], [])

        # Late valid login callback arrives after cancellation.
        cb = deliver_login_callback(engine, "h08", self.auth, "acct-alpha", "tenant-prod")
        self.assertEqual(cb["err"], "TASK_ALREADY_TERMINAL")
        self.assertEqual(cb["st"], "cancelled")
        self.assertTrue(cb["fail"])
        self.assertFalse(cb["ok"])
        self.assertEqual(cb["acts"], [])

        # Direct submit and verify cannot resurrect cancelled task.
        sub = engine.act("h08", "submit")
        self.assertEqual(sub["err"], "TASK_ALREADY_TERMINAL")
        ver = engine.verify("h08")
        self.assertFalse(ver["gv"])
        self.assertFalse(ver["ok"])
        self.assertEqual(ver["err"], "TASK_CANCELLED")
        self.assertTrue(self.store.load("h08").failed)
        self.assertFalse(self.store.load("h08").done)
        self.assertEqual(self.ledger.writes, 0)


if __name__ == "__main__":
    unittest.main()
