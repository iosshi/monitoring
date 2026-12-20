"""No browser, public network, API usage or persisted datasets."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.evaluation.defense_live import Experiment, card, public_products, quantiles, summarize
from src.observability.trace import active


class DefenseLiveTests(unittest.TestCase):
    def test_public_list(self):
        self.assertEqual(len(public_products(None, True)), 2)
        items = public_products(None, False)
        self.assertEqual(len(items), 12)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            items[0]["url"] += "?key=private"
            path.write_text(json.dumps(items))
            with self.assertRaises(ValueError):
                public_products(path, False)

    def test_quantiles_exclude_unobserved(self):
        self.assertEqual(quantiles([None, None])["p95"], None)
        self.assertEqual(quantiles([0, None, 100]), dict(n=2, missing=1, p50=50, p95=95, maximum=100))

    @patch("src.batch.load_products", side_effect=AssertionError("production config"))
    @patch("src.storage.sqlite.DB_PATH", "Z:/wrong-db")
    def test_isolated_recovery(self, _):
        server = SimpleNamespace(server_port=12345)

        def fake_browser(url, **kwargs):
            phase = server.state if url.endswith("/target") else "ok"
            span = active.get().data["spans"][-1]
            span["outputs"].update(navigation_ms=kwargs["navigation_ms"])
            if phase == "http503":
                span["outputs"].update(http_status=503)
                raise RuntimeError("secret error")
            if phase == "timeout":
                raise TimeoutError("secret error")
            if phase == "blocked":
                return "<html>Access denied</html>"
            return card(920 if phase == "recovery" else 1000)

        with tempfile.TemporaryDirectory() as tmp, patch(
                "src.evaluation.defense_live.fetch_page_browser", side_effect=fake_browser):
            root = Path(tmp)
            exp = Experiment(root, True, False, None)
            for fault in ("http503", "timeout", "blocked"):
                exp.chain(server, root / (fault + ".db"), fault, 1)
                self.assertTrue(exp.checks[-1]["passed"], exp.checks[-1])
            self.assertEqual(len(exp.rows), 18)
            self.assertEqual(summarize(exp.rows)["all"]["errors"], 3)
            self.assertFalse((root / "traces/fixtures").exists())
            for path in root.rglob("*.json"):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("secret error", text)
                self.assertNotIn("http://127", text)
                self.assertNotIn("Desktop lamp", text)

