import unittest

from experiments.agreement.verify import read, score


class AgreementTests(unittest.TestCase):
    def setUp(self):
        self.cases = read("cases.csv")
        self.answers = read("answers.csv")

    def test_paired_results(self):
        report = score(self.cases, self.answers)
        primary = report["primary"]
        for name, result in [("3b", (27, 9, 0)), ("2b", (15, 21, 0)),
                             ("agree", (12, 5, 19)), ("defer_all", (0, 0, 36))]:
            self.assertEqual(tuple(primary[name][k] for k in ("correct", "wrong", "deferred")), result)
        self.assertEqual(primary["agree"]["wrong_ids"], ["p03", "p25", "p32", "p33", "p36"])
        self.assertEqual(primary["usage"]["3b"], {"calls": 36, "input_tokens": 1867})
        self.assertEqual(primary["usage"]["2b"], {"calls": 36, "input_tokens": 2073})
        full = report["all_orders"]
        self.assertEqual((full["pairs"], full["agreed"], full["wrong_agreements"]), (216, 96, 32))
        self.assertEqual(full["tickets_with_wrong_agreement"], 20)
        self.assertEqual(full["changed_team"], {"3b": 26, "2b": 36})
        self.assertEqual(full["unanimous_12"]["deferred"], 36)
        self.assertEqual(sum(v["input_tokens"] for v in full["usage"].values()), 23640)

    def test_compare_semantics_not_letters(self):
        for row in self.answers:
            row["answer_2b"] = row["answer_3b"] = "ABC"[row["order"].index("I")]
        full = score(self.cases, self.answers)["all_orders"]
        self.assertEqual(full["changed_team"], {"3b": 0, "2b": 0})
        self.assertEqual(full["unanimous_12"]["wrong"], 24)
        self.assertEqual(full["unanimous_12"]["deferred"], 0)

    def test_bad_pairs(self):
        for answers in (self.answers[:-1], self.answers[:-1] + [self.answers[0]],
                        [dict(self.answers[0], order="IIF")] + self.answers[1:],
                        [dict(self.answers[0], answer_2b="")] + self.answers[1:],
                        [dict(self.answers[0], input_3b="0")] + self.answers[1:]):
            with self.assertRaises(ValueError):
                score(self.cases, answers)
