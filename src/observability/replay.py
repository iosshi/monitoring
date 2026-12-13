"""Replay a saved public fixture through run_pipeline in a fresh SQLite database."""
import argparse
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

import httpx2
from openai import APIConnectionError, APITimeoutError, APIStatusError, RateLimitError

from src.extraction.llm_client import GroqClient
from src.extraction.schemas import AnalysisResult, CompetitorOffer
from src.observability.trace import digest
from src.pipeline import run_pipeline
from src.storage.sqlite import get_latest_snapshot, init_db, save_snapshot


class ReplayMismatch(AssertionError):
    pass


def replay(trace_id_or_path, trace_dir="runs/traces"):
    path = Path(trace_id_or_path)
    if not path.is_file():
        path = Path(trace_dir) / (str(trace_id_or_path) + ".json")
    trace = json.loads(path.read_text("utf-8"))
    if trace["mode"] == "baseline":
        from src.evaluation.harness import replay_baseline
        return replay_baseline(trace)
    fixture = json.loads((path.parent/"fixtures"/path.name).read_text("utf-8"))
    if digest(fixture) != trace.get("fixture_sha256") or fixture["trace_id"] != trace["trace_id"]:
        raise ReplayMismatch("fixture digest or trace ID mismatch")
    index = 0

    def fetch(url):
        if url != fixture["url"]:
            raise ReplayMismatch("recorded fetch URL differs")
        if "fetch_error" in fixture:
            # Restore the public exception category without retaining sensitive error text.
            raise type(fixture["fetch_error"], (RuntimeError,), {})("recorded fetch error")
        return fixture["html"]

    def complete(**kwargs):
        nonlocal index
        if index >= len(fixture["attempts"]):
            raise ReplayMismatch("unexpected model attempt")
        attempt = fixture["attempts"][index]
        index += 1
        if digest(kwargs["messages"]) != attempt["messages_sha256"] or kwargs["model"] != attempt["model"]:
            raise ReplayMismatch("recorded model input differs")
        failure = attempt.get("transport_error")
        if failure:
            req = httpx2.Request("POST", "https://replay.invalid/")
            if failure in {"APITimeoutError", "APIConnectionError"}:
                raise {"APITimeoutError": APITimeoutError, "APIConnectionError": APIConnectionError}[failure](request=req)
            if attempt.get("status_code"):
                cls = RateLimitError if failure == "RateLimitError" else APIStatusError
                raise cls("recorded status", response=httpx2.Response(attempt["status_code"], request=req), body=None)
            raise type(failure, (RuntimeError,), {})("recorded transport error")
        return NS(choices=[NS(message=NS(content=attempt["content"]))], usage=attempt["usage"])

    def analyzer():
        if "custom_result" in fixture:
            def analyze(req):
                if digest(req.model_dump(mode="json")) != fixture["request_sha256"]:
                    raise ReplayMismatch("recorded analyzer input differs")
                return AnalysisResult.model_validate(fixture["custom_result"])
            return NS(analyze=analyze)
        client = GroqClient.__new__(GroqClient)
        client.model = fixture["attempts"][0]["model"] if fixture["attempts"] else "openai/gpt-oss-120b"
        client.client = NS(chat=NS(completions=NS(create=complete)))
        client.call_count = client.total_prompt_tokens = client.total_completion_tokens = 0
        client.max_attempts = fixture.get("max_attempts", 3)
        client.retry_delay_floor_seconds = fixture.get("retry_delay_floor_seconds", 0)
        client.offline_replay = True
        return client

    with tempfile.TemporaryDirectory() as temporary:
        db = Path(temporary)/"replay.db"
        init_db(db_path=db)
        old = fixture.get("previous_snapshot")
        previous = CompetitorOffer.model_validate(old) if old else None
        if previous:
            save_snapshot(previous, db_path=db)
        status = "error"
        fields = []
        error = None
        try:
            result = run_pipeline(fixture["url"], fixture["product_description"], fixture["significance_criteria"],
                                  previous_snapshot_override=None if fixture["persist"] else previous,
                                  fetcher=fetch, analyzer_factory=analyzer, persist=fixture["persist"], db_path=db,
                                  trace_context={"mode": "replay", "trace_dir": temporary},
                                  max_steps=fixture["max_steps"], timeout_seconds=fixture["timeout_seconds"])
            status = result.status.value
            fields = [c.field for c in result.changes]
        except ReplayMismatch:
            raise
        except Exception as exc:
            error = type(exc).__name__
        stored = get_latest_snapshot(fixture["url"], db_path=db)
        actual_state = stored.model_dump(mode="json") if stored else None
        checks = {"state_matches": actual_state == fixture.get("final_snapshot"),
                  "fields_match": fields == fixture.get("expected_fields", []),
                  "status_matches": status == trace["outcome"],
                  "error_matches": error == fixture.get("error_type"),
                  "attempts_match": index == len(fixture["attempts"])}
        if not all(checks.values()):
            raise ReplayMismatch(str(checks))
        return {"trace_id": trace["trace_id"], "status": status, "fields": fields,
                **checks, "passed": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace")
    parser.add_argument("--trace-dir", default="runs/traces")
    args = parser.parse_args()
    print(json.dumps(replay(args.trace, args.trace_dir), ensure_ascii=False, indent=2))
