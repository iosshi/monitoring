"""Regression coverage for the three defects identified before the defense."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from src.batch import run_batch
from src.evaluation.defense_live import FixedAnalyzer, card, product
from src.extraction.schemas import AnalysisResult
from src.storage.sqlite import get_latest_snapshot


class DefenseRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "test.db"
        self.url = "https://example.test"

    def check_page(self, price=1000, *, url=None, directory=None, analyzer=FixedAnalyzer, fetch=None):
        report = run_batch(products=[product(url or self.url, "Lamp")],
                           fetcher=fetch or (lambda _: card(price)), analyzer_factory=analyzer,
                           trace_dir=directory or self.root / "traces", db_path=self.db)
        return report["results"][0]

    def test_signal_survives_unwritable_trace_path(self):
        self.check_page()
        bad = self.root / "not-a-directory"
        bad.touch()
        with self.assertLogs("src.observability.trace", level="WARNING") as logs:
            result = self.check_page(900, directory=bad)
        self.assertEqual(result["status"], "significant")
        self.assertEqual(result["changes"][0]["new_value"], "900")
        self.assertIsNone(result["error"])
        self.assertIn("trace_error", result)
        self.assertNotIn(str(bad), str(logs.output))
        self.assertEqual(get_latest_snapshot(self.url, db_path=self.db).price, 900)
        self.assertEqual(self.check_page(900)["status"], "insignificant")

    def test_export_does_not_mask_original_failure(self):
        def broken_fetch(_):
            raise TimeoutError("sensitive")
        with patch("src.observability.trace.atomic_json", side_effect=PermissionError("private")), \
             self.assertLogs("src.observability.trace") as logs:
            result = self.check_page(fetch=broken_fetch)
        self.assertEqual((result["error"], result["trace_error"]), ("TimeoutError", "PermissionError"))
        self.assertNotIn("private", str(logs.output))

    def test_otel_failure_does_not_discard_json(self):
        with patch("src.observability.otel.finish_span", side_effect=RuntimeError()), \
             self.assertLogs("src.observability.trace"):
            row = self.check_page()
        trace = json.loads((self.root / "traces" / (row["trace_id"] + ".json")).read_text("utf8"))
        self.assertEqual(row["status"], "initialized")
        self.assertEqual(trace["export_error"], "RuntimeError")
        self.assertEqual(trace["state_action"], "written")

    def test_url_normalization_preserves_product_parameters(self):
        self.assertEqual(self.check_page()["status"], "initialized")
        self.assertEqual(self.check_page(900, url="https://EXAMPLE.test:443/")["status"], "significant")
        self.assertEqual(self.check_page(900)["status"], "insignificant")
        for variant in ("red", "blue"):
            self.assertEqual(self.check_page(url=self.url + "/?color=" + variant)["status"], "initialized")

    def test_inconsistent_results_rejected(self):
        offer = dict(source_url=self.url, price=100)
        change = dict(field="price", explanation="drop")
        for status, snapshot, changes in [
            ("initialized", None, []), ("insignificant", None, []),
            ("significant", None, [change]), ("significant", offer, []),
            ("significant", offer, [dict(change, field=" ")]),
            ("initialized", offer, [change]),
        ]:
            with self.subTest(status=status, changes=changes), self.assertRaises(ValidationError):
                AnalysisResult(status=status, current_snapshot=snapshot, changes=changes, explanation="test")
        AnalysisResult(status="insignificant", current_snapshot=offer, changes=[change],
                       explanation="below threshold")

    def test_invalid_decision_preserves_previous_snapshot(self):
        class Invalid:
            def analyze(self, request):
                return AnalysisResult(status="significant", current_snapshot=request.previous_snapshot,
                                      explanation="empty signal")
        self.check_page()
        result = self.check_page(900, analyzer=Invalid)
        self.assertEqual(result["error"], "ValidationError")
        self.assertEqual(get_latest_snapshot(self.url, db_path=self.db).price, 1000)
        self.assertEqual(self.check_page(900)["status"], "significant")

    def test_uncertain_first_observation_is_not_initialization(self):
        class Ambiguous:
            def analyze(self, request):
                return AnalysisResult(status="uncertain", explanation="ambiguous product")
        row = self.check_page(analyzer=Ambiguous)
        self.assertEqual(row["status"], "uncertain")
        self.assertIsNone(get_latest_snapshot(self.url, db_path=self.db))
        self.assertEqual(self.check_page()["status"], "initialized")
