import sys
import unittest

from task_aware.conformance import cases, valid_view
from task_aware.evaluate import evaluate


class ProfileTests(unittest.TestCase):
    def test_reference_commands(self):
        for profile, name, count in (("read", "inspect_job", 6), ("recovery", "export_job", 5)):
            report = evaluate(cases(profile), [sys.executable, "-m", "examples.minimal." + name],
                              profile=profile)
            self.assertEqual((report["passed"], report["total"]), (count, count), report)

    def test_profile_is_stronger_than_matching_one_verdict(self):
        command = [sys.executable, "-c", """print('{"gv":true}')"""]
        case = [{"id": "simple", "steps": [{"input": {}, "expect": {"gv": True}}]}]
        self.assertEqual(evaluate(case, command)["passed"], 1)
        bad = evaluate(case, command, profile="read")
        self.assertEqual(bad["cases"]["simple"]["steps"][0]["error"], "INVALID_CONTRACT")
        with self.assertRaises(ValueError):
            cases("../other")

    def test_pending_id_must_survive_rejection_and_acceptance(self):
        command = [sys.executable, "-c", """
import json, sys
print(json.dumps(dict(id="export", st="ready", gv=False, ok=False, acts=[], **json.load(sys.stdin))))
"""]
        for state in ("pending", "accepted"):
            case = {"id": "retry", "steps": [
                {"input": {"pending": "send", "pin": "private-first", "ed": False}, "expect": {"pending": "send"}},
                {"input": {state: "send", "pin": "private-second", "ed": state == "accepted"}, "expect": {state: "send"}},
            ]}
            result = evaluate([case], command, profile="recovery")
            self.assertEqual(result["cases"]["retry"]["steps"][1]["error"], "CHANGED_INTENT")
            self.assertNotIn("private", str(result))

    def test_inconsistent_outputs(self):
        self.assertFalse(valid_view({"gv": 1, "reason": "verified"}, "read"))
        self.assertFalse(valid_view(dict(ok=True, gv=False, reason="missing_or_wrong_artifact"), "read"))
        view = dict(id="export", st="ready", ed=False, gv=False, ok=False, acts=[])
        self.assertTrue(valid_view(dict(view, pending="send", pin="x"), "recovery"))
        for patch in (dict(pending="send"), dict(pin="x"), dict(pending="send", pin="x", ed=True),
                      dict(gv=True), dict(ed=1), dict(ok=True, gv=True, acts=["send"]),
                      dict(fail=True, acts=["send"]), dict(dry=True, ed=True), dict(acts=["a", "a"]),
                      dict(acts=[1]), dict(dry="true"), dict(err=""), dict(st="")):
            with self.subTest(patch=patch):
                self.assertFalse(valid_view(dict(view, **patch), "recovery"))

    def test_locked_and_verified_export_views(self):
        base = dict(id="export", st="ready", ed=False, gv=False, ok=False, acts=[])
        verified = dict(base, ok=True, gv=True)
        pending = dict(base, pending="send", pin="x")
        accepted = dict(base, accepted="send", pin="x", ed=True)
        closed = dict(accepted, closed=True, outcome="closed_unverified")
        for view in (verified, dict(verified, err="TASK_ALREADY_TERMINAL"), pending,
                     dict(base, verify_required=True), dict(accepted, can_close=True), closed,
                     dict(closed, ed=False, err="TASK_ALREADY_TERMINAL")):
            self.assertTrue(valid_view(view, "recovery"), view)
        for view in (dict(verified, closed=True), dict(verified, verify_required=True),
                     dict(pending, fail=True), dict(pending, accepted="send"),
                     dict(pending, verify_required=True), dict(base, accepted="send"),
                     dict(accepted, acts=["send"]), dict(base, can_close=True),
                     dict(closed, can_close=True), dict(closed, ok=True, gv=True),
                     dict(verified, outcome="accepted_unverified"), dict(closed, outcome="accepted_unverified"),
                     dict(closed, closed=False), dict(base, closed="false"),
                     dict(base, ed=True, acts=["send"])):
            self.assertFalse(valid_view(view, "recovery"), view)

    def test_success_cannot_hide_missing_receipt_or_removed_export(self):
        normal = next(case for case in cases("recovery") if case["id"] == "normal")
        command = [sys.executable, "-c", """
import json, os, sys
from pathlib import Path
from examples.minimal.export_job import run
root = Path(os.environ["TASK_CASE_DIR"])
request = json.load(sys.stdin)
view = run(root, request)
if view["ok"] and request["op"] == sys.argv[1]:
    (root / sys.argv[2]).unlink()
print(json.dumps(view))
"""]
        for op, name, step in (("verify", "accepted.log", 2), ("submit", "export.txt", 3)):
            result = evaluate([normal], [*command, op, name], profile="recovery")
            steps = result["cases"]["normal"]["steps"]
            self.assertEqual(len(steps), step)
            self.assertEqual(steps[-1]["error"], "EVIDENCE_MISMATCH")
