from pathlib import Path
import unittest
from unittest.mock import Mock

from examples.minimal import judge, routing
from task_aware.decision import Route, decide


class DecisionTests(unittest.TestCase):
    def test_select_before_request_and_withhold_failed_domains(self):
        data = routing.load_rows(Path(routing.__file__).with_name("routing.csv"))
        routes = judge.approved_routes(data["select"])
        self.assertEqual(set(routes), {"shop"})
        model = Mock(return_value="E")
        for domain, text in [("unknown", "query"), ("desk", "query"), ("shop", " ")]:
            self.assertIsNone(decide(routes, domain, text, model)["choice"])
        model.assert_not_called()
        choice = decide(routes, "shop", "query", model)
        self.assertEqual(choice, {"choice": "exchange", "config": "2B_code"})
        model.assert_called_once_with(routes["shop"], "query")
        with self.assertRaises(ValueError):
            judge.approved_routes(data["heldout"])
        for threshold in (0, True, 101):
            with self.assertRaises(ValueError):
                judge.approved_routes(data["select"], threshold)

    def test_stop_on_bad_format_or_adapter_error(self):
        routes = {"domain": Route("small", (("A", "one"), ("B", "two")))}
        for value in (None, 1, True, ["A"], " A", "A or B", "C"):
            self.assertIsNone(decide(routes, "domain", "query", Mock(return_value=value))["choice"])
        adapter = Mock(side_effect=TimeoutError("private"))
        self.assertEqual(decide(routes, "domain", "query", adapter),
                         {"choice": None, "reason": "PREDICTION_FAILED"})
        self.assertEqual(adapter.call_count, 1)

    def test_reject_ambiguous_maps(self):
        for bad in ((), (("x", "one"), ("x", "two")), (("x", "one"), ("y", "one")), ((" ", "go"),)):
            with self.assertRaises(ValueError):
                Route("config", bad)
