import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.evaluation.defense_demo import run_demo
from src.observability.replay import replay


class DefenseDemoTest(unittest.TestCase):
    @patch("socket.socket.connect", side_effect=AssertionError("Offline demo"))
    def test_isolated_recovery(self, connect):
        with tempfile.TemporaryDirectory() as tmp:
            page = run_demo(Path(tmp))
            html = page.read_text("utf-8")
            report = json.loads((page.parent / "report.json").read_text("utf-8"))
            first, outage, recovery = report["outcomes"]
            self.assertEqual(outage["db_before"], outage["db_after"])
            self.assertTrue(outage["escalated"])
            self.assertEqual(outage["model_invocations"], 0)
            self.assertEqual(first["db_after"], recovery["db_before"])
            self.assertEqual(recovery["db_after"]["rows"], 2)
            self.assertIn("1000 → 900 ₽ (-10%)", html)
            self.assertIn(report["source_url"], html)
            for row in report["outcomes"]:
                self.assertIn(row["started_at"], html)
                self.assertIn(row["trace_id"], html)
                result = replay(row["trace_id"], page.parent / "traces")
                self.assertTrue(result["passed"])
            connect.assert_not_called()
