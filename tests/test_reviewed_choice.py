import csv
import tempfile
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from examples.minimal.reviewed_choice import Approval, Desk, Scope, build_engine, demo
from experiments.handoff.verify import ROOT


class ReviewedChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.scope = Scope("ticket", "r1", "policy")
        self.desk = Desk(self.scope)
        self.approval = Approval(self.scope, "Travel", 5)
        self.engine().create("Assign", {"scope": asdict(self.scope), "suggestions": ["IT", "IT"]},
                             task_id="job")

    def engine(self, **kwargs):
        return build_engine(self.root, self.desk, **kwargs)

    def ready(self):
        self.desk.approval = self.approval
        self.assertEqual(self.engine().act("job", "check")["acts"], ["submit"])

    def test_correction_and_lost_ack(self):
        self.assertEqual(demo(), {"before_review": "REVIEW_REQUIRED", "accepted_team": "Travel",
                                  "acknowledged": False, "verified": True, "tickets": 1})

    def test_saved_predictions_and_untrusted_parameters_cannot_authorize(self):
        self.assertEqual(self.engine().act("job", "check", {"approval": asdict(self.approval)})["err"],
                         "INVALID_PARAMS")
        self.assertEqual(self.engine().resume("job")["acts"], ["check"])
        self.assertFalse(self.engine().act("job", "submit")["ed"])
        self.ready()
        self.assertEqual(self.engine().act("job", "submit", {"team": "IT"})["err"], "INVALID_PARAMS")
        self.assertFalse(self.engine().act("job", "submit", {"dry_run": True})["ed"])
        self.assertFalse(self.desk.receipts)
        self.assertFalse(self.desk.assignments)

    def test_restart_after_change_requires_new_check(self):
        self.ready()
        for scope in (replace(self.scope, ticket="other"), replace(self.scope, policy="new"),
                      replace(self.scope, revision="r2")):
            self.desk.current = scope
            self.desk.approval = replace(self.approval, scope=scope)
            self.assertEqual(self.engine().resume("job")["acts"], ["check"])
            self.assertFalse(self.engine().act("job", "submit")["ed"])
        self.desk.current = self.scope
        for approval in (None, replace(self.approval, expires=0), replace(self.approval, team="unknown"),
                         replace(self.approval, team="Finance")):
            self.desk.approval = approval
            self.assertFalse(self.engine().act("job", "submit")["ed"])
        self.assertFalse(self.desk.receipts)
        self.assertEqual(self.engine().act("job", "check")["acts"], ["submit"])
        result = self.engine().act("job", "submit")
        self.assertTrue(result["ed"])
        self.assertFalse(result["gv"])
        self.assertTrue(self.engine().verify("job")["gv"])
        self.assertEqual(self.desk.assignments["ticket"], "Finance")

    def test_invalid_scope_or_expiry_never_opens_submit(self):
        for field in ("ticket", "revision", "policy"):
            self.desk.current = replace(self.scope, **{field: " "})
            self.desk.approval = replace(self.approval, scope=self.desk.current)
            self.assertIsNone(self.desk.live(asdict(self.desk.current)))
        self.desk.current = self.scope
        self.desk.approval = replace(self.approval, expires=True)
        self.assertEqual(self.engine().act("job", "check")["err"], "REVIEW_REQUIRED")

    def test_expiry_between_action_lookup_and_acceptance(self):
        self.ready()
        accept = self.desk.accept

        def expire(*args):
            self.desk.now = self.approval.expires
            return accept(*args)

        with patch.object(self.desk, "accept", expire):
            result = self.engine().act("job", "submit")
        self.assertEqual(result["err"], "REVIEW_REQUIRED")
        self.assertEqual(result["acts"], ["check"])
        self.assertFalse(result["ed"])
        self.assertFalse(self.desk.receipts)

    def test_pending_requires_matching_receipt_even_if_review_expires(self):
        self.ready()
        self.engine(lose_ack=True).act("job", "submit")
        intent, approval = self.desk.receipts.pop("ticket")
        self.desk.now = 10
        self.assertFalse(self.engine().verify("job")["gv"])
        for wrong in (("other", approval), (intent, replace(approval, team="IT"))):
            self.desk.receipts["ticket"] = wrong
            self.assertFalse(self.engine().verify("job")["gv"])
            self.assertEqual(self.engine().resume("job")["acts"], [])
            self.assertFalse(self.engine().act("job", "submit")["ed"])
            self.assertEqual(self.desk.receipts["ticket"], wrong)
        self.desk.receipts["ticket"] = (intent, approval)
        self.desk.assignments["ticket"] = "IT"
        self.assertFalse(self.engine().verify("job")["gv"])
        self.assertEqual(self.engine().resume("job")["acts"], [])
        self.desk.assignments["ticket"] = "Travel"
        self.assertTrue(self.engine().verify("job")["gv"])
        self.assertTrue(self.engine().verify("job")["gv"])
        self.desk.receipts.clear()
        self.assertFalse(self.engine().verify("job")["gv"])
        self.assertEqual(self.engine().resume("job")["acts"], [])

    def test_existing_ticket_is_never_replaced_or_claimed(self):
        self.ready()
        self.desk.receipts["ticket"] = ("existing", self.approval)
        self.assertEqual(self.engine().act("job", "submit")["err"], "ALREADY_EXISTS")
        self.assertFalse(self.engine().verify("job")["gv"])
        self.assertEqual(self.desk.receipts["ticket"][0], "existing")

    def test_unreviewed_choices_from_previous_outages_defer(self):
        # New fixture per candidate, no labels or actual writes from the original experiment.
        with (ROOT / "records.csv").open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        starts = {(r["id"], r["first"]): r["team"] for r in rows
                  if r["arm"] == "C" and r["step"] == "start" and r["exit"] == "71"}
        candidates = [r for r in rows if r["arm"] == "C" and r["step"] == "outage" and r["write"] == "1"]
        self.assertEqual(len(candidates), 18)
        for row in candidates:
            ticket, first = row["id"], row["first"]
            scope = Scope(ticket, "r1", "policy")
            desk = Desk(scope)
            job = ticket + first
            build_engine(self.root, desk).create(
                "Assign", {"scope": asdict(scope), "suggestions": [starts[ticket, first]]}, task_id=job)
            resumed = build_engine(self.root, desk)
            self.assertEqual(resumed.act(job, "check")["err"], "REVIEW_REQUIRED")
            self.assertFalse(resumed.act(job, "submit")["ed"])
            self.assertFalse(desk.receipts)
            self.assertFalse(desk.assignments)
