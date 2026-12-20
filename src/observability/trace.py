"""One locally exported, allowlisted trace per product operation."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

active = ContextVar("product_trace", default=None)


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


class BudgetError(RuntimeError):
    pass


class ProductTrace:
    def __init__(self, context, max_steps, timeout):
        context = context or {}
        self.directory = Path(context.get("trace_dir", "runs/traces"))
        trace_id = context.get("trace_id", uuid4().hex)
        if not re.fullmatch("[0-9a-f]{32}", trace_id):
            raise ValueError("trace_id must contain 32 lowercase hex characters")
        mode = context.get("mode", "production")
        from src.observability import otel
        self.otel = otel
        self.root = otel.start_span("monitor.product", trace_id)
        root_id = f"{self.root.get_span_context().span_id:016x}" if self.root else uuid4().hex[:16]
        self.record = bool(context.get("record_fixture", False))
        self.data = {key: context.get(key) for key in ("run_id", "case_id", "split", "batch_id", "repeat")}
        self.data.update(schema_version=1, root_span_id=root_id, instrumentation="otel_sdk" if self.root else "local_otlp_compatible", trace_id=trace_id, mode=mode, spans=[],
                         started_at=datetime.now(timezone.utc).isoformat(), max_steps=max_steps,
                         timeout_seconds=timeout)
        self.fixture = {"trace_id": trace_id, "attempts": []}
        self.start = time.perf_counter()
        self.deadline = self.start + timeout
        self.max_steps = max_steps
        self.export_error = None

    def report_export_error(self, exc):
        # Keep the original business outcome. Never log raw exception text or URLs.
        if self.export_error is None:
            self.export_error = type(exc).__name__
            logging.getLogger(__name__).warning("Trace export failed trace_id=%s type=%s",
                                                self.data["trace_id"], self.export_error)

    def _finish_span(self, span, status, attributes):
        try:
            self.otel.finish_span(span, status, attributes)
        except Exception as exc:
            self.report_export_error(exc)

    def remaining(self):
        remaining = self.deadline - time.perf_counter()
        if remaining <= 0:
            raise BudgetError("product deadline exhausted")
        return remaining

    @contextmanager
    def step(self, name, inputs=None, kind="operation"):
        spans = self.data["spans"]
        if len(spans) >= self.max_steps:
            raise BudgetError(f"step budget exhausted before {name}")
        self.remaining()
        started = time.perf_counter()
        native = self.otel.start_span(name, self.data["trace_id"], self.root)
        span_id = f"{native.get_span_context().span_id:016x}" if native else uuid4().hex[:16]
        span = dict(span_id=span_id, name=name, parent_span_id=self.data["root_span_id"], kind=kind, status="ok",
                    offset_ms=(started-self.start)*1000, duration_ms=0,
                    inputs=inputs or {}, outputs={})
        spans.append(span)
        try:
            yield span
        except Exception as exc:
            span["status"] = "error"
            span["outputs"]["error_type"] = type(exc).__name__
            raise
        finally:
            span["duration_ms"] = (time.perf_counter()-started)*1000
            self._finish_span(native, span["status"], {"step.inputs": span["inputs"], "step.outputs": span["outputs"]})

    def finish(self, outcome, error=None):
        self.data.update(duration_ms=(time.perf_counter()-self.start)*1000, outcome=outcome,
                         escalated=outcome in {"uncertain", "error"})
        self._finish_span(self.root, outcome, {"outcome": outcome, "mode": self.data["mode"],
                                                   "run_id": self.data.get("run_id")})
        if self.export_error:
            self.data["export_error"] = self.export_error
        if error:
            self.data["error_type"] = type(error).__name__
            if isinstance(error, BudgetError):
                self.data["stop_reason"] = str(error)
        if self.record:
            self.data["fixture_sha256"] = digest(self.fixture)
            atomic_json(self.directory / "fixtures" / (self.data["trace_id"] + ".json"), self.fixture)
        atomic_json(self.directory / (self.data["trace_id"] + ".json"), self.data)

