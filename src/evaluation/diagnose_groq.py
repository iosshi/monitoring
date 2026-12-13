"""Retry one recorded public eval request to diagnose a provider refusal."""
import argparse
import json
import os
from pathlib import Path

from openai import APIConnectionError, APIStatusError
from src.extraction.llm_client import GroqClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    path = parser.parse_args().trace
    trace = json.loads(path.read_bytes())
    if trace["mode"] != "eval" or trace.get("error_type") != "PermissionDeniedError":
        parser.error("Expected a public eval trace with PermissionDeniedError")
    from src.observability.trace import digest
    fixture = json.loads((path.parent / "fixtures" / path.name).read_bytes())
    if digest(fixture) != trace["fixture_sha256"]:
        parser.error("Recorded fixture hash mismatch")
    attempt = next(a for a in fixture["attempts"] if a.get("status_code") == 403)
    client = GroqClient().client.with_options(max_retries=0, timeout=45)
    try:
        with client.chat.completions.create(
            model=attempt["model"], messages=attempt["messages"], stream=True,
            stream_options={"include_usage": True}, response_format={"type": "json_object"},
            temperature=0, max_tokens=4096,
        ) as events:
            for event in events:
                if event.choices and event.choices[0].delta.content:
                    print("OK: first content received")
                    return
            print("Stream ended with no content")
    except APIStatusError as exc:
        print("HTTP", exc.status_code)
        body = exc.body
        if isinstance(body, dict):
            body = body.get("error", body)
        if isinstance(body, dict):
            for key in ("type", "code", "message"):
                if body.get(key):
                    text = str(body[key])
                    secret = os.getenv("GROQ_API_KEY")
                    print(key, (text.replace(secret, "[redacted]") if secret else text)[:600])
        else:
            print("Non-JSON response;", exc.response.headers.get("content-type", "unknown content type"))
        print("request_id", exc.response.headers.get("x-request-id", "unavailable"))
    except APIConnectionError as exc:
        print(type(exc).__name__, type(exc.__cause__).__name__)


if __name__ == "__main__":
    main()
