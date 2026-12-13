"""Re-score immutable KT3 predictions and verify KT4 pair identity offline."""
import json
import unittest
from pathlib import Path

from src.evaluation import harness

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests/eval"


class FrozenEvalTests(unittest.TestCase):
    def test_historical_predictions_match_all_metrics(self):
        run = json.loads((ROOT / "runs/20261122T111422Z-kt2-full-balanced.json").read_text("utf8"))
        for method in ("baseline", "system"):
            examples = run[method]["examples"]
            actual = harness.evaluate(examples, lambda row: row, field_capable=method=="system")
            self.assertEqual(actual["metrics"], run[method]["metrics"])

    def test_splits_have_disjoint_products_and_page_pairs(self):
        old = harness._read_jsonl(DATA / "kt4_regression.jsonl")
        new = harness._read_jsonl(DATA / "kt4_holdout.jsonl")
        for key in ("id", "url", "product_description"):
            self.assertFalse({r[key] for r in old} & {r[key] for r in new})
        self.assertFalse({(r["previous_html"], r["current_html"]) for r in old}
                         & {(r["previous_html"], r["current_html"]) for r in new})
        self.assertEqual(len({r["url"] for r in new}), 24)
        self.assertTrue(all("data-field=" in r["previous_html"] for r in new))
        self.assertTrue(all("data-field=" not in r["previous_html"] for r in old))

    def test_fixture_fetcher_receives_the_exact_baseline_input(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        for row in harness._read_jsonl(DATA / "kt4_regression.jsonl"):
            def inspect_input(**kwargs):
                self.assertEqual(kwargs["fetcher"](row["url"]).encode(), row["current_html"].encode())
                self.assertEqual(str(kwargs["previous_snapshot_override"].source_url), row["url"])
                return SimpleNamespace(status=SimpleNamespace(value="insignificant"), changes=[])
            with patch.object(harness, "run_pipeline", side_effect=inspect_input):
                self.assertIsNone(harness._production(row)["error"])
            self.assertEqual(harness._baseline(row)["status"] == "significant",
                             row["previous_html"].encode() != row["current_html"].encode())

    def test_legacy_inputs_migrate_to_common_pages(self):
        old = harness._read_jsonl(DATA / "kt2_frozen.jsonl")
        new = harness._read_jsonl(DATA / "kt4_regression.jsonl")
        for a,b in zip(old,new, strict=True):
            for key in ("id", "previous_html", "current_html", "previous_snapshot", "expected_status"):
                self.assertEqual(a[key], b[key])

    def test_frozen_provider_labels_do_not_force_invalid_pages(self):
        rows = harness._read_jsonl(DATA / "kt4_regression.jsonl")
        errors = [r for r in rows if r["expected_status"] == "error"]
        self.assertEqual(len(errors), 15)
        self.assertEqual([r["id"] for r in errors if harness.validate_page(r["current_html"])[0]],
                         ["14", "15", "20", "75", "79"])
