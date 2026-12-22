import tempfile
import unittest

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult


class ParameterTests(unittest.TestCase):
    def test_no_write_until_scope_is_explicit_and_unambiguous(self):
        calls = []
        def submit(t, p):
            calls.append(p)
            return TransitionResult("sent")
        schema = ParamSpec(defaults={"target": "demo", "format": "txt"},
                           aliases={"dest": "target"}, scope=("target",))
        with tempfile.TemporaryDirectory() as tmp:
            e = TaskEngine(TaskStore(tmp), "s", lambda t: [
                ActionSpec("send", "", submit, params=schema, safe_auto=True, idempotent=True)], self.fail)
            tid = e.create("send")["id"]
            for params in ({}, {"Target": "x"}, {"target": " "}, {"target": "x", "dest": "y"},
                           {"dest": "x", "typo": True}, {"target": False}, []):
                bad = e.act(tid, "send", params)
                self.assertEqual(bad["err"], "INVALID_PARAMS")
                self.assertIn("target", bad["allowed"])
            self.assertEqual(calls, [])
            self.assertEqual(e.store.load(tid).attempts, 0)
            v = e.act(tid, "send", {"dest": "x"})
            self.assertEqual(v["resolved"], {"target": "explicit", "format": "default"})
            self.assertEqual(calls, [{"target": "x", "format": "txt"}])

    def test_invalid_schemas(self):
        for kwargs in (dict(required=("dry_run",)), dict(scope=("missing",)), dict(aliases={"x": "missing"})):
            with self.assertRaises(ValueError):
                ParamSpec(**kwargs)
