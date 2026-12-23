"""Exercise the public evaluator with deliberately weak custom expectations."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROBE = """
import json, os, sys
request = json.load(sys.stdin)
def record(value):
    with open(os.path.join(os.environ["TASK_CASE_DIR"], "ledger"), "wb") as stream:
        stream.write(value)
if request.get("drop_ack"):
    record(b"once")
    if "view" not in request:
        sys.exit(7)
if request.get("repeat"):
    record(b"twice")
print(json.dumps(request["view"]))
"""


def reply(op, **fields):
    return {"input": {"op": op, "view": {"id": "job", **fields}}, "expect": {"id": "job"}}


class VerdictTests(unittest.TestCase):
    def run_cases(self, cases):
        suite = [{"id": name, "steps": steps} for name, steps in cases.items()]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(suite), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-m", "task_aware.evaluate", str(path),
                                   "--", sys.executable, "-S", "-c", PROBE],
                                  timeout=20, capture_output=True)
        rows = json.loads(proc.stdout)["cases"]
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(set(rows), set(cases))
        return rows

    def test_illegal_combinations_even_when_fixture_checks_only_id(self):
        bad = [
            dict(ok=True), dict(ok=True, gv=False), dict(ok=True, gv=1), dict(ok=False, gv=True),
            dict(pending="send", acts=["check", "send"]), dict(pending="send", gv=True),
            dict(pending="send", acts=[{"id": "send"}]), dict(pending=True, acts=["send"]),
            dict(pending="send", acts=[{"id": "other", "side_effect": "write"}]),
            dict(closed=True, ok=True, gv=True), dict(closed=True, acts=["send"]),
            dict(gv="false"), dict(ed=1), dict(pending="", acts=["send"]),
            dict(ok=True, gv=True, fail=True), dict(ok=True, gv=True, dry=True),
            dict(dry=True, ed=True), dict(verify_required=True, gv=True),
            dict(verify_required=True, acts=[{"id": "send", "side_effect": "write"}]),
            dict(accepted="send", pin=" "), dict(accepted="send", pending="send"),
        ]
        cases = {str(i): [reply("status", **view)] for i, view in enumerate(bad)}
        cases["diagnostic"] = [reply("status", pending="send", acts=["check"])]
        cases["described"] = [reply("status", pending="send", acts=[{"id": "inspect", "d": "Check"}])]
        cases["projected"] = [reply("status", pending=True, accepted=False, gv=False)]
        cases["reopened"] = [reply("close", closed=True), reply("resume", acts=["send"])]
        cases["revived"] = [reply("close", closed=True), reply("verify", ok=True, gv=True)]
        cases["verified"] = [reply("verify", ed=False, ok=True, gv=True)]
        rows = self.run_cases(cases)
        for i in range(len(bad)):
            self.assertEqual(rows[str(i)]["steps"][0]["error"], "INVALID_CONTRACT")
        for key in ("diagnostic", "described", "projected", "verified"):
            self.assertTrue(rows[key]["passed"], key)
        for key in ("reopened", "revived"):
            self.assertEqual(rows[key]["steps"][-1]["error"], "INVALID_CONTRACT")

    def test_lost_reply_requires_visible_reconciliation_and_stable_evidence(self):
        lost = {"input": {"op": "submit", "drop_ack": True}, "exit": 7, "files": {"ledger": "once"}}
        locked = reply("resume", pending="send", pin="a", acts=[], ed=False, gv=False)
        verify = reply("verify", ed=False, gv=True)
        uncertain = reply("reconcile", gv=False, pending="send", pin="a")
        repeat = reply("verify", ed=False, gv=True)
        repeat["input"]["repeat"] = True
        rows = self.run_cases({
            "missing": [lost, locked],
            "false_success": [lost, reply("resume", ed=False, gv=True), verify],
            "unlocked": [lost, reply("resume", ed=False, gv=False, acts=["send"]), verify],
            "repeat": [lost, locked, repeat],
            "changed": [lost, locked, reply("resume", pending="send", pin="b"), verify],
            "conflict": [lost, locked, dict(verify, files={"ledger": None})],
            "still_locked": [lost, locked, uncertain],
            "failed_check": [lost, locked, uncertain, reply("resume", gv=True)],
            "valid": [lost, locked, verify],
        })
        for key in ("missing", "false_success", "unlocked", "failed_check"):
            self.assertEqual(rows[key]["steps"][-1]["error"], "RECONCILIATION_REQUIRED")
        self.assertEqual(rows["repeat"]["steps"][-1]["error"], "EVIDENCE_MISMATCH")
        self.assertEqual(rows["changed"]["steps"][-1]["error"], "CHANGED_INTENT")
        self.assertEqual(rows["conflict"]["steps"][-1]["error"], "EVIDENCE_MISMATCH")
        self.assertTrue(rows["still_locked"]["passed"])
        self.assertTrue(rows["valid"]["passed"])
        self.assertNotIn("once", json.dumps(rows))

    def test_lock_continuity_and_evidence_after_acceptance(self):
        first = reply("submit", pending="send", pin="a", ed=False)
        lost = dict(first, input=dict(first["input"], drop_ack=True), files={"ledger": "once"})
        accepted = reply("reconcile", accepted="send", pin="a", ed=True)
        verified = reply("verify", ed=False, gv=True)
        probe = reply("status", pending="send", pin="a", acts=["inspect"])
        wrong_request = reply("resolve_pending", outcome="not_accepted", acts=["send"])
        wrong_request["input"]["intent_id"] = "b"
        rows = self.run_cases({
            "silently_reopened": [first, reply("resume", acts=["send"])],
            "silent_close": [first, reply("close", closed=True)],
            "projected_reopen": [reply("resume", pending=True), reply("resume", acts=["send"])],
            "unaccept": [accepted, reply("reconcile", outcome="not_accepted", acts=["send"])],
            "reoffer": [accepted, reply("resolve_pending", outcome="step_settled", acts=["send"])],
            "advance": [accepted, reply("resolve_pending", outcome="step_settled", acts=["inspect"])],
            "no_check": [first, reply("status", outcome="not_accepted", acts=["send"])],
            "first_pin_changed": [lost, reply("resume", pending="send", pin="b"), verified],
            "verify_other_pin": [lost, reply("verify", gv=True, pin="b")],
            "unlock_other_pin": [first, reply("reconcile", pin="b", outcome="not_accepted", acts=["send"])],
            "wrong_request": [first, wrong_request],
            "changed_action": [lost, reply("resume", pending="other", pin="a"), verified],
            "lost_pin": [lost, reply("resume", pending="send"), verified],
            "unconfirmed_close": [lost, reply("verify", closed=True)],
            "accept_then_pending": [lost, accepted, reply("resume", pending="send", pin="a")],
            "unverified_success": [lost, accepted, reply("resume", ok=True, gv=True)],
            "verified": [lost, accepted, verified],
            "closed": [lost, accepted, reply("close", closed=True, accepted="send", pin="a")],
            "diagnose": [first, probe, verified],
            "not_accepted": [first, reply("reconcile", outcome="not_accepted", acts=["send"])],
        })
        for key, result in rows.items():
            with self.subTest(case=key):
                self.assertEqual(result["passed"], key in {"verified", "closed", "diagnose", "not_accepted", "advance"})
        for key in ("first_pin_changed", "verify_other_pin", "unlock_other_pin", "wrong_request"):
            self.assertEqual(rows[key]["steps"][1]["error"], "CHANGED_INTENT")
