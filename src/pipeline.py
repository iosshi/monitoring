import hashlib
from urllib.parse import urlsplit

from src.ingestion.fetcher import fetch_page
from src.ingestion.page_validator import validate_page
from src.extraction.parser import parse_page
from src.extraction.schemas import AnalysisRequest, AnalysisStatus
from src.extraction.llm_client import GroqClient
from src.storage.sqlite import init_db, save_snapshot, get_latest_snapshot
from src.observability.trace import ProductTrace, active, digest


def run_pipeline(url, product_description, significance_criteria, previous_snapshot_override=None,
                 *, fetcher=fetch_page, analyzer_factory=GroqClient, persist=True,
                 trace_context=None, db_path=None, max_steps=20, timeout_seconds=60,
                 diagnostics=None):
    """Process one product. Only explicitly designated public fixtures are replayable."""
    trace = ProductTrace(trace_context, max_steps, timeout_seconds)
    token = active.set(trace)
    db = {"db_path": db_path} if db_path is not None else {}
    fixture = trace.fixture if trace.record else {}
    fixture.update(url=url if trace.record else None, product_description=product_description,
                   significance_criteria=significance_criteria, persist=persist,
                   max_steps=max_steps, timeout_seconds=timeout_seconds,
                   previous_snapshot=(previous_snapshot_override.model_dump(mode="json")
                                      if previous_snapshot_override else None))
    trace.data["state_action"] = "no_write"
    outcome = "error"
    error = None
    try:
        with trace.step("fetch", {"host": urlsplit(url).hostname, "url_hash": digest(url)}, "tool") as span:
            try:
                html = (fetcher(url, timeout_seconds=trace.remaining()) if fetcher is fetch_page
                        else fetcher(url))
            except Exception as exc:
                fixture["fetch_error"] = type(exc).__name__
                raise
            if trace.record:
                fixture["html"] = html
            span["outputs"].update(characters=len(html), html_sha256=hashlib.sha256(html.encode("utf-8")).hexdigest())
        with trace.step("validate") as span:
            valid, reason = validate_page(html)
            span["outputs"].update(valid=valid, reason=reason)
            if not valid:
                raise RuntimeError(f"Page validation failed: {reason}")
        with trace.step("parse") as span:
            parsed = parse_page(html)
            span["outputs"].update(characters=len(parsed["text"]), text_sha256=digest(parsed["text"]))
            if trace.record:
                span["outputs"]["excerpt"] = parsed["text"][:2500]
            if len(parsed["text"]) > 100_000:
                raise RuntimeError("Page text exceeds the 100000-character context budget")
        with trace.step("sqlite.read", kind="tool") as span:
            previous = previous_snapshot_override
            source = "fixture" if previous is not None else "empty"
            if persist:
                init_db(**db)
                if previous is None:
                    source = "sqlite"
                    previous = get_latest_snapshot(url, **db)
            old = previous.model_dump(mode="json") if previous is not None else None
            fixture["previous_snapshot"] = old
            span["outputs"].update(hit=previous is not None, source=source, snapshot_sha256=digest(old))
            if source != "sqlite":
                span["status"] = "skipped"
            if trace.record:
                span["outputs"]["snapshot"] = old
        with trace.step("request.build") as span:
            request = AnalysisRequest(source_url=url, product_description=product_description,
                                      page_title=parsed["title"], page_text=parsed["text"],
                                      previous_snapshot=previous, significance_criteria=significance_criteria)
            request_hash = digest(request.model_dump(mode="json"))
            fixture["request_sha256"] = request_hash
            span["outputs"]["request_sha256"] = request_hash
            if trace.record:
                span["outputs"]["criteria"] = significance_criteria
        analyzer = analyzer_factory()
        if isinstance(analyzer, GroqClient):
            result = analyzer.analyze(request)
        else:
            with trace.step("analyze", {"request_sha256": request_hash}, "tool") as span:
                result = analyzer.analyze(request)
                if trace.record:
                    fixture["custom_result"] = result.model_dump(mode="json")
                span["outputs"]["status"] = result.status.value
        with trace.step("decision", {"has_previous": previous is not None}) as span:
            if result.current_snapshot and result.current_snapshot.source_url != request.source_url:
                raise ValueError("Model snapshot source URL differs from request")
            if previous is None and result.status not in (AnalysisStatus.INITIALIZED, AnalysisStatus.UNCERTAIN):
                raise ValueError("Expected INITIALIZED status for a new product")
            if previous is not None and result.status == AnalysisStatus.INITIALIZED:
                raise ValueError("Unexpected INITIALIZED status for an existing product")
            span["outputs"].update(status=result.status.value, fields=[c.field for c in result.changes])
            if trace.record:
                span["outputs"]["changes"] = [c.model_dump(mode="json") for c in result.changes]
                span["outputs"]["snapshot"] = (result.current_snapshot.model_dump(mode="json")
                                                if result.current_snapshot else None)
        with trace.step("sqlite.write", kind="tool") as span:
            write = persist and result.current_snapshot is not None and result.status != AnalysisStatus.UNCERTAIN
            span["outputs"]["written"] = write
            if write:
                stats = save_snapshot(result.current_snapshot, **db)
                trace.data["state_action"] = "written"
                if isinstance(stats, dict):
                    span["outputs"].update(stats)
            else:
                span["status"] = "skipped"
        outcome = result.status.value
        fixture["expected_fields"] = [change.field for change in result.changes]
        fixture["final_snapshot"] = (result.current_snapshot.model_dump(mode="json") if write else old)
        return result
    except Exception as exc:
        error = exc
        fixture["error_type"] = type(exc).__name__
        fixture["final_snapshot"] = fixture.get("previous_snapshot")
        raise
    finally:
        active.reset(token)
        try:
            trace.finish(outcome, error)
        except Exception as exc:
            # SQLite may already be committed. Export must not hide a signal or
            # replace the exception from a failed product operation.
            trace.report_export_error(exc)
        if diagnostics is not None and trace.export_error:
            diagnostics["trace_error"] = trace.export_error
