"""Verify multi-day product changes through run_pipeline and a reopened SQLite DB."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from src.extraction.llm_client import GroqClient
from src.extraction.schemas import AnalysisRequest, AnalysisResult, CompetitorOffer, OfferChange
from src.pipeline import run_pipeline
from src.storage.sqlite import init_db


URL = "https://example.test/scenarios/desk-lamp"
PRODUCT = "Desk lamp L-24"
CRITERIA = ["Изменение цены минимум на 5% значимо", "Изменение наличия значимо"]


@dataclass(frozen=True)
class Day:
    price: int
    expected: str
    availability: str = "in stock"
    banner: str = ""
    failure: str | None = None
    max_steps: int = 20

    def page(self) -> str:
        return (f"<html><title>{PRODUCT}</title><body><h1>{PRODUCT}</h1>"
                f"<p>Price: {self.price} RUB. Availability: {self.availability}.</p>"
                "<p>Product description: brass desk lamp with an adjustable arm and a "
                "weighted base. Cable and instructions included.</p>"
                f"<aside>{self.banner}</aside></body></html>")


INIT = Day(1000, "initialized")
SCENARIOS = [
    {"id": "dependent_price_change", "steps": [INIT, Day(920, "significant")]},
    {"id": "cosmetic_html_change", "steps": [INIT, Day(1000, "insignificant", banner="New banner")]},
    {"id": "fetch_failure_mid_chain", "steps": [
        INIT, Day(900, "error", failure="HTTP 503 fixture failure"), Day(900, "significant")]},
    {"id": "contradictory_reversal", "steps": [INIT, Day(900, "significant"), Day(1000, "significant")]},
    {"id": "step_budget_exhaustion", "steps": [
        INIT, Day(970, "insignificant"), Day(900, "significant"),
        Day(850, "error", max_steps=5), Day(800, "error", max_steps=5)]},
    {"id": "availability_round_trip", "steps": [
        INIT, Day(1000, "significant", "out of stock"), Day(1000, "significant")]},
]


def fixture_analysis(request: AnalysisRequest) -> AnalysisResult:
    """A deterministic adapter that acts solely on the actual parsed request."""
    offer = re.search(r"Price: (\d+) RUB\. Availability: (in stock|out of stock)\.", request.page_text)
    if not offer:
        raise ValueError("Missing fixture offer")
    price = Decimal(offer[1])
    current = CompetitorOffer(source_url=request.source_url, product_name=PRODUCT,
                              price=price, currency="RUB", availability=offer[2])
    previous = request.previous_snapshot
    changes = []
    status = "initialized"
    if previous:
        for field in ("price", "availability"):
            old, new = getattr(previous, field), getattr(current, field)
            if old != new:
                changes.append(OfferChange(field=field, old_value=str(old), new_value=str(new),
                                           explanation="Observed in fixture offer."))
        significant = (previous.availability != current.availability
                       or abs(previous.price - price) >= previous.price * Decimal("0.05"))
        status = "significant" if significant else "insignificant"
    return AnalysisResult(status=status, current_snapshot=current, changes=changes,
                          explanation="Computed from the parsed page and the SQLite snapshot.")


def _db_state(db_path: Path) -> dict:
    with closing(sqlite3.connect(db_path)) as db:
        rows = db.execute("SELECT id, snapshot_json FROM snapshots WHERE source_url=? ORDER BY id",
                          (URL,)).fetchall()
    return {"rows": len(rows), "latest_id": rows[-1][0] if rows else None,
            "latest": json.loads(rows[-1][1]) if rows else None}


def _fingerprint(data: dict | None) -> str | None:
    if data is None:
        return None
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _run(scenario: dict, db_path: Path, trace_dir: Path, run_id: str, live: bool) -> dict:
    init_db(db_path=db_path)
    outcomes = []
    started = time.perf_counter()
    for index, day in enumerate(scenario["steps"], start=1):
        case_id = f"{scenario['id']}-day-{index}"
        trace_id = uuid.uuid4().hex
        before = _db_state(db_path)
        requests = []

        class FixtureAnalyzer:
            def analyze(self, request):
                requests.append(request)
                return fixture_analysis(request)

        class ObservedGroq(GroqClient):
            def analyze(self, request, *args, **kwargs):
                requests.append(request)
                return super().analyze(request, *args, **kwargs)

        def fetch(_url):
            if day.failure:
                raise RuntimeError(day.failure)
            return day.page()

        changes = []
        error_message = None
        try:
            result = run_pipeline(
                URL, PRODUCT, CRITERIA, fetcher=fetch,
                analyzer_factory=ObservedGroq if live else FixtureAnalyzer,
                db_path=db_path, max_steps=day.max_steps,
                trace_context={"trace_id": trace_id, "trace_dir": str(trace_dir),
                               "run_id": run_id, "case_id": case_id, "record_fixture": True,
                               "split": "development", "mode": "scenario_live" if live else "scenario"},
            )
            status = result.status.value
            changes = [change.model_dump(mode="json") for change in result.changes]
        except Exception as exc:
            status = "error"
            error_message = f"{type(exc).__name__}: {exc}" if not live else type(exc).__name__

        after = _db_state(db_path)
        success_expected = day.expected != "error"
        received = (requests[0].previous_snapshot.model_dump(mode="json")
                    if requests and requests[0].previous_snapshot else None)
        current = after["latest"] or {}
        retained = before == after
        expected_fields = set()
        if success_expected and before["latest"]:
            if Decimal(before["latest"]["price"]) != day.price:
                expected_fields.add("price")
            if before["latest"]["availability"] != day.availability:
                expected_fields.add("availability")
        checks = {
            "status": status == day.expected,
            "model_invocations": len(requests) == int(success_expected),
            "read_snapshot": received == before["latest"] if requests else not success_expected,
            "write_count": after["rows"] == before["rows"] + int(success_expected),
            "snapshot": (current.get("price") is not None and Decimal(current["price"]) == day.price
                         and current.get("availability") == day.availability) if success_expected else retained,
            "change_fields": {change["field"] for change in changes} == expected_fields,
            "trace_written": (trace_dir / f"{trace_id}.json").is_file(),
        }
        if day.failure:
            checks["failure_cause"] = day.failure in (error_message or "")
        elif not success_expected:
            checks["failure_cause"] = any(word in (error_message or "").lower()
                                          for word in ("budget", "step limit"))
        outcomes.append({
            "step": f"day-{index}", "case_id": case_id, "trace_id": trace_id,
            "expected_status": day.expected, "status": status, "error": error_message,
            "max_steps": day.max_steps, "model_invocations": len(requests),
            "request_previous_sha256": _fingerprint(received),
            "db_before": before, "db_after": after, "snapshot_retained": retained,
            "changes": changes, "checks": checks, "passed": all(checks.values()),
        })

    deferred = sum(item["status"] == "error" and item["max_steps"] == 5
                   and item["checks"]["failure_cause"] for item in outcomes)
    return {"scenario": scenario["id"], "planned_steps": len(outcomes),
            "attempted_days": len(outcomes), "executed_steps": len(outcomes) - deferred,
            "deferred_steps": deferred, "passed": all(item["passed"] for item in outcomes),
            "elapsed_seconds": time.perf_counter() - started, "outcomes": outcomes}


def replay(scenario: dict, *, trace_dir: Path | None = None,
           run_id: str | None = None, live: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        return _run(scenario, root / "state.db", trace_dir or root / "traces",
                    run_id or uuid.uuid4().hex, live)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="Run the two-day development price chain using Groq")
    parser.add_argument("--output-dir", type=Path, default=Path("runs/kt4/scenarios"))
    args = parser.parse_args()
    run_id = ("live-" if args.live else "offline-") + uuid.uuid4().hex
    directory = args.output_dir / run_id
    directory.mkdir(parents=True)
    selected = SCENARIOS[:1] if args.live else SCENARIOS
    scenarios = [replay(scenario, trace_dir=directory / "traces",
                        run_id=run_id, live=args.live) for scenario in selected]
    output = {"metadata": {"harness_version": "2", "run_id": run_id,
                           "adapter": "groq" if args.live else "fixture",
                           "split": "development", "trace_dir": "traces"},
              "scenarios": scenarios, "passed": sum(row["passed"] for row in scenarios)}
    path = directory / "report.json"
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{output['passed']}/{len(scenarios)}: {path}")
    if output["passed"] != len(scenarios):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
