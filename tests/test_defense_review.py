import json
import unittest
from collections import Counter

from src.evaluation.defense_review import dataset, packet, matrix, agreement, validate, OUT


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full, cls.rows = dataset()
        cls.short, cls.sample = dataset(True)

    def test_counts(self):
        self.assertEqual((len(self.full["input"]),len(self.full["output"])), (104,121))
        self.assertEqual(len({r["trace_id"] for r in self.rows}), 312)
        self.assertEqual(Counter(r["repeat"] for r in self.rows if r["flag"]), {1:19,2:18,3:15})
        self.assertEqual((len(self.short["input"]),len(self.short["output"])), (54,67))
        self.assertEqual(Counter(r["stratum"] for r in self.sample),
                         {"ever_flagged":57,"never_flagged":105})
        self.assertEqual(sum(r["flag"] for r in self.sample),52)

    def test_blinding_and_bundles(self):
        for version, cards in [("v1", self.full), ("v1-54", self.short)]:
            a, b = [packet(cards,"input",p) for p in "AB"]
            self.assertCountEqual(a[1].values(), b[1].values())
            self.assertNotEqual(list(a[1].values()), list(b[1].values()))
            for payload, _ in (a,b):
                html = (OUT/version/"input"/f"input-{payload['person']}.html").read_text(encoding="utf8")
                data = json.loads(html.split("const d=",1)[1].split(", $=id",1)[0])
                self.assertEqual(data,payload)
                for bad in ("trace_id", "expected_", "proposal", "escalated", "https:", "Тестовый товар"):
                    self.assertNotIn(bad,json.dumps(payload,ensure_ascii=False))
                self.assertEqual(len(payload["pilot"]),4)
                with self.assertRaises(ValueError):
                    validate(cards,"input",payload["person"],dict(payload,complete=False))

    def test_metrics(self):
        result = agreement([(1,1),(1,0),(0,1),(0,0),(None,1)])
        self.assertEqual(result["kappa"],0)
        self.assertEqual(result["agreement"],.5)
        self.assertEqual(result["missing"],1)
        self.assertIsNone(agreement([(1,1)])["kappa"])
        result = matrix([(1,1),(0,1),(1,0),(0,0),(1,None),(1,1)])
        self.assertEqual(result["excluded"],1)
        self.assertAlmostEqual(result["precision"],2/3)
        self.assertAlmostEqual(result["recall"],2/3)
        self.assertIsNone(matrix([])["precision"])

