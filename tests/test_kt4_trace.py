import json
import tempfile
import unittest
from pathlib import Path

from src.observability.otel import to_otlp
from src.observability.pilot import run
from src.observability.replay import replay, ReplayMismatch
from src.observability.trace import digest


class TraceAcceptanceTests(unittest.TestCase):
    def test_stream_and_failure_replay_without_network_and_reject_changed_request(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = run(directory)
            self.assertEqual([row["replay"]["status"] for row in evidence["examples"]], ["initialized", "error"])
            trace_id = evidence["examples"][0]["replay"]["trace_id"]
            path = Path(directory) / "traces" / (trace_id + ".json")
            trace = json.loads(path.read_text("utf-8"))
            otlp = to_otlp(trace)["resourceSpans"][0]["scopeSpans"][0]["spans"]
            self.assertTrue(all(s["parentSpanId"] == otlp[0]["spanId"] for s in otlp[1:]))
            fixture_path = path.parent / "fixtures" / path.name
            fixture = json.loads(fixture_path.read_text("utf-8"))
            fixture["significance_criteria"] = ["Different threshold"]
            trace["fixture_sha256"] = digest(fixture)
            fixture_path.write_text(json.dumps(fixture), "utf-8")
            path.write_text(json.dumps(trace), "utf-8")
            with self.assertRaises(ReplayMismatch):
                replay(path)
