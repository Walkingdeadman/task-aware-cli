"""Exercise the public evaluator with deliberately weak custom expectations."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROBE = """
import json, os, sys
from pathlib import Path
request = json.load(sys.stdin)
ledger = Path(os.environ["TASK_CASE_DIR"], "ledger")
if request.get("drop_ack"):
    ledger.write_bytes(b"once")
    sys.exit(7)
if request.get("repeat"):
    ledger.write_bytes(b"twice")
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
                                   "--", sys.executable, "-c", PROBE],
                                  timeout=20, capture_output=True)
        self.assertEqual(proc.returncode, 1)
        return json.loads(proc.stdout)["cases"]

    def test_illegal_combinations_even_when_fixture_checks_only_id(self):
        bad = [
            dict(ok=True), dict(ok=True, gv=False), dict(ok=True, gv=1),
            dict(pending="send", acts=["check", "send"]), dict(pending="send", gv=True),
            dict(pending="send", acts=[{"id": "send"}]), dict(pending=True, acts=["send"]),
            dict(pending="send", acts=[{"id": "other", "side_effect": "write"}]),
            dict(closed=True, ok=True, gv=True), dict(closed=True, acts=["send"]),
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
