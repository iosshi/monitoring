import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.evaluation import defense_economics as econ


class EconomicsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = econ.load()

    def test_registry(self):
        self.assertEqual(len(self.data), 624)
        problems = list(econ.errors(self.data))
        missed = [r for r in problems if r["kind"] == "FN"]
        self.assertEqual(len(missed), 18)
        self.assertEqual(len(set(r["id"] for r in missed)), 8)
        self.assertTrue(all(not r["escalated"] and r["status"] == "insignificant" for r in missed))
        self.assertEqual(sum(r["kind"] == "TP_fields" for r in problems), 10)

    def test_thresholds_preserve_original_labels(self):
        rows = list(econ.thresholds(self.data))
        self.assertEqual([r["break_even_fn_fp"] for r in rows if r["labels"] == "frozen"],
                         [10.2, 6.25, 10])
        self.assertEqual([r["system_fn"] for r in rows if r["labels"] == "alternate"], [3, 6, 4])
        self.assertEqual(list(econ.thresholds(self.data)), rows)

    def test_no_double_billing(self):
        a = dict(next(econ.assumptions()), pages=104, rub_per_usd=100)
        rows = list(econ.sensitivity(self.data, [a]))
        r = next(r for r in rows if r["method"] == "system" and r["repeat"] == 2)
        self.assertAlmostEqual(r["minutes"], 45*.5 + 18*1.5 + (104-45-18)*.05)
        self.assertAlmostEqual(r["api_rub"], .06016479 * 100)
        self.assertAlmostEqual(r["rub_day"], r["operating_rub"] + 3*2 + 8.5*5)
        self.assertAlmostEqual(r["rub_month"], r["rub_page"] * 104 * 30)
        self.assertIsNone(rows[0]["fn_loss"])

    def test_fixed_state(self):
        with TemporaryDirectory() as d:
            steps = econ.state_check(self.data, Path(d))["steps"]
            self.assertEqual(steps[1]["previous_available"], "in stock")
            self.assertTrue(steps[2]["previous_exists"])
            self.assertIsNone(steps[2]["previous_available"])
            self.assertFalse(steps[1]["escalated"])
