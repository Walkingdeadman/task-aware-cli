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

    def test_pending_id_must_survive_a_rejected_retry(self):
        command = [sys.executable, "-c", """
import json, sys
print(json.dumps(dict(id="export", st="ready", ed=False, gv=False, ok=False, acts=[],
                      pending="send", pin=json.load(sys.stdin)["value"])))
"""]
        case = {"id": "retry", "steps": [{"input": {"value": x}, "expect": {"pending": "send"}}
                                         for x in ("private-first", "private-second")]}
        result = evaluate([case], command, profile="recovery")
        self.assertEqual(result["cases"]["retry"]["steps"][1]["error"], "CHANGED_INTENT")
        self.assertNotIn("private", str(result))

    def test_inconsistent_outputs(self):
        self.assertFalse(valid_view({"gv": 1, "reason": "verified"}, "read"))
        view = dict(id="export", st="ready", ed=False, gv=False, ok=False, acts=[])
        self.assertTrue(valid_view(dict(view, pending="send", pin="x"), "recovery"))
        for patch in (dict(pending="send"), dict(pin="x"), dict(pending="send", pin="x", ed=True),
                      dict(gv=True), dict(ed=1), dict(ok=True, gv=True, acts=["send"]),
                      dict(fail=True, acts=["send"]), dict(dry=True, ed=True), dict(acts=["a", "a"]),
                      dict(acts=[1]), dict(dry="true"), dict(err=""), dict(st="")):
            with self.subTest(patch=patch):
                self.assertFalse(valid_view(dict(view, **patch), "recovery"))
