"""Bridge local trace IDs to the OpenTelemetry SDK and standard OTLP JSON files."""
import argparse
import json
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

from src.observability.trace import atomic_json

try:
    from opentelemetry import trace as api
    from opentelemetry.context import Context
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
    from opentelemetry.sdk.resources import Resource
except ImportError:
    tracer = None
else:
    requested_id = ContextVar("requested_trace_id")
    class ProductIds(RandomIdGenerator):
        def generate_trace_id(self):
            return requested_id.get()

    provider = TracerProvider(id_generator=ProductIds(), resource=Resource.create({"service.name": "monitoring"}))
    tracer = provider.get_tracer("monitoring.pipeline", "1")


def start_span(name, trace_id, parent=None):
    if tracer is None:
        return None
    token = requested_id.set(int(trace_id, 16))
    try:
        context = api.set_span_in_context(parent, Context()) if parent else Context()
        return tracer.start_span(name, context=context)
    finally:
        requested_id.reset(token)


def finish_span(span, status, fields):
    if span is not None:
        for key, value in fields.items():
            if value is not None:
                span.set_attribute(key, value if isinstance(value, (int, float, str, bool))
                                   else json.dumps(value, ensure_ascii=False))
        span.set_status(api.StatusCode.ERROR if status == "error" else api.StatusCode.OK)
        span.end()


def to_otlp(trace):
    epoch = round(datetime.fromisoformat(trace["started_at"]).timestamp()*1_000_000_000)
    def convert(span):
        start = epoch + round(span.get("offset_ms", 0)*1_000_000)
        attributes = [{"key": key, "value": {"stringValue": json.dumps(value, ensure_ascii=False)}}
                      for key, value in span.get("attributes", {}).items() if value is not None]
        item = {"name": span["name"], "traceId": trace["trace_id"], "spanId": span["span_id"],
                "startTimeUnixNano": str(start), "endTimeUnixNano": str(start+round(span["duration_ms"]*1_000_000)),
                "kind": 1, "status": {"code": 2 if span["status"] == "error" else 1}, "attributes": attributes}
        if span.get("parent_span_id"):
            item["parentSpanId"] = span["parent_span_id"]
        return item
    root = {"name": "monitor.product", "span_id": trace["root_span_id"], "duration_ms": trace["duration_ms"],
            "status": trace["outcome"], "attributes": {k: trace.get(k) for k in
                      ("run_id", "case_id", "split", "mode", "batch_id", "outcome", "state_action")}}
    spans = [convert(root)] + [convert({**s, "attributes": {"inputs": s["inputs"], "outputs": s["outputs"],
                                                            "step.status": s["status"]}}) for s in trace["spans"]]
    return {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": "monitoring"}}]},
        "scopeSpans": [{"scope": {"name": "monitoring.pipeline", "version": "1"}, "spans": spans}]}]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    atomic_json(args.output, to_otlp(json.loads(args.trace.read_text("utf-8"))))
