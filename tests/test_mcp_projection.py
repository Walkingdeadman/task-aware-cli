import unittest
from unittest.mock import Mock

from task_aware.mcp import observe


class ProjectionTests(unittest.TestCase):
    def test_allowlist_not_blacklist(self):
        runner = Mock(actions={"send"})
        runner.dispatch.return_value = dict(acts=["send", "secret"], ed=False, gv=False,
                                            pin="secret", pending="secret", facts={"raw": "secret"},
                                            msg="secret", st="secret", future_field="secret")
        flags = observe(runner, "status")
        self.assertTrue(flags["pending"])
        self.assertNotIn("secret", str(flags))
        self.assertEqual(observe(runner, "actions"), {"acts": ["send"]})
        with self.assertRaises(ValueError):
            observe(runner, "act")
        self.assertEqual(runner.dispatch.call_count, 2)

    def test_no_exception_text_or_fabricated_verdict(self):
        runner = Mock()
        runner.dispatch.side_effect = ValueError("secret")
        self.assertEqual(observe(runner, "status"), {"err": "OBSERVATION_UNAVAILABLE"})
