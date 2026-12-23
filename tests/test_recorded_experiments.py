import csv
import tempfile
import unittest
from pathlib import Path

from experiments import five_arms
from examples.minimal import routing


class RecordedExperiments(unittest.TestCase):
    def test_paired_observations(self):
        path = Path(five_arms.__file__).with_suffix(".csv")
        report = five_arms.summarize(five_arms.load(path))
        arms = report["strategies"]
        self.assertEqual([r["prefill"] for r in arms.values()], [15068, 13558, 4702, 4778, 4184])
        for arm in arms.values():
            self.assertEqual((arm["technical"], arm["ok"], arm["restarts"]), (100, 86, 30))
            self.assertEqual(arm["changed_vs_A"], [])
        self.assertEqual(report["D_to_E"]["before"]["calls_saved"], 10)
        self.assertEqual(report["D_to_E"]["except_before"]["mean_ms_saved"], -0.471)

    def test_reject_broken_pairs(self):
        lines = Path(five_arms.__file__).with_suffix(".csv").read_text().splitlines()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trials.csv"
            for broken in [lines[:1] + [line.replace(",none,1,", ",none,2,") for line in lines[1:]],
                           lines[:1] + [line.replace(",batch,", ",invalid,") for line in lines[1:]],
                           lines[:1] + [line.replace(",none,", ",unknown,") for line in lines[1:]],
                           lines[:-1], lines + [lines[1]], lines[:1] + lines[6:],
                           lines[:1] + [lines[1].replace(",batch,", ",write,")] + lines[2:]]:
                path.write_text("\n".join(broken))
                with self.assertRaises(ValueError):
                    five_arms.load(path)

    def test_invalid_routing_measurements(self):
        with Path(routing.__file__).with_suffix(".csv").open() as f:
            rows = list(csv.DictReader(f))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.csv"
            for field, bad in [("gold", "3"), ("3B_pred", "-1"), ("2B_input", "0"),
                               ("2B_code_us", "-5"), ("domain", "shop")]:
                with path.open("w", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows([{**r, field: bad} for r in rows])
                with self.assertRaises(ValueError):
                    routing.load_rows(path)
