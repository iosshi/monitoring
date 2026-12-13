"""Exercise the streaming adapter with public synthetic events and a failed fetch."""
import argparse
import json
import os
import socket
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

from src.extraction.llm_client import GroqClient
from src.extraction.schemas import AnalysisResult, CompetitorOffer
from src.observability.model_usage import MODEL
from src.observability.replay import replay
from src.observability.trace import atomic_json
from src.pipeline import run_pipeline


def run(directory):
    directory = Path(directory)
    traces = directory / "traces"
    product = "https://public.example/pilot"
    html = "<p>" + "Public pilot product. Price 10 RUB, delivery free. "*4 + "</p>"
    content = AnalysisResult(status="initialized", current_snapshot=CompetitorOffer(source_url=product, price=10),
                             explanation="Public synthetic response").model_dump_json()

    def stream(**kwargs):
        for part in ["", content[:16], content[16:]]:
            yield NS(choices=[NS(delta=NS(content=part))], usage=None)
        yield NS(choices=[], usage={"prompt_tokens": 100, "completion_tokens": 20,
                                    "prompt_tokens_details": {"cached_tokens": 40}})

    def analyzer():
        client = GroqClient.__new__(GroqClient)
        client.model = MODEL
        client.max_attempts = 3
        client.retry_delay_floor_seconds = 0
        client.call_count = client.total_prompt_tokens = client.total_completion_tokens = 0
        client.client = NS(chat=NS(completions=NS(create=stream)))
        return client

    def failure(_):
        raise RuntimeError("SYNTHETIC_PRIVATE_MARKER_8031")

    evidence = {"profile": "synthetic_stream_adapter_offline", "provider_requests": 0, "examples": []}
    with tempfile.TemporaryDirectory() as temporary, patch.object(socket.socket, "connect",
            side_effect=AssertionError("network disabled")), patch.dict(os.environ, {"GROQ_API_KEY": ""}):
        for case, fetcher in [("success", lambda _: html), ("fetch_error", failure)]:
            ident = uuid4().hex
            context = dict(trace_id=ident, trace_dir=str(traces), run_id="pilot-offline", split="public",
                           case_id=case, mode="pilot-offline", record_fixture=True)
            try:
                run_pipeline(product, "Pilot product", ["Price change at least 5%"], fetcher=fetcher,
                             db_path=Path(temporary)/f"{case}.db", analyzer_factory=analyzer, trace_context=context)
            except RuntimeError:
                if case != "fetch_error":
                    raise
            result = replay(ident, traces)
            trace = json.loads((traces/f"{ident}.json").read_text("utf-8"))
            attempts = [s for s in trace["spans"] if s["name"] == "llm.attempt"]
            assert trace["duration_ms"] > 0
            if case == "success":
                metrics = attempts[0]["outputs"]
                expected = (60*0.33+40*0.17+20*0.71)/1_000_000
                assert abs(metrics["cost_usd"]-expected) < 1e-15 and 0 < metrics["ttft_ms"] <= trace["duration_ms"]
                assert len(attempts) == 1 and result["status"] == "initialized"
            else:
                assert not attempts and result["status"] == "error" and trace["state_action"] == "no_write"
            assert "SYNTHETIC_PRIVATE_MARKER_8031" not in (traces/f"{ident}.json").read_text("utf-8")
            evidence["examples"].append({"case_id": case, "replay": result, "model_attempts": len(attempts),
                                         "duration_ms": trace["duration_ms"], "usage": attempts[0]["outputs"] if attempts else {}})
    atomic_json(directory/"acceptance.json", evidence)
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("runs/kt4/pilot-offline"))
    print(json.dumps(run(parser.parse_args().output), indent=2))
