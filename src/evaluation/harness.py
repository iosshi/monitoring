"""Run the HTML-diff baseline and the production pipeline on identical JSONL rows.

Each row contains: id, url, product_description, significance_criteria,
previous_html, current_html, previous_snapshot (object or null),
expected_status (initialized/significant/insignificant/uncertain), expected_fields (list).
The HTML is fixture data: the harness never fetches live pages or writes to the
production snapshot database.
"""
from __future__ import annotations

from contextlib import nullcontext
import argparse
import importlib.metadata
import uuid
import hashlib
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.extraction.llm_client import GroqClient
from src.extraction.prompts import SYSTEM_PROMPT
from src.extraction.schemas import CompetitorOffer
from src.ingestion.page_validator import validate_page
from sklearn.metrics import confusion_matrix, precision_score, recall_score
from src.pipeline import run_pipeline

HARNESS_VERSION = "2.0.0"
EXPECTED = {"initialized", "significant", "insignificant", "uncertain", "error"}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid JSONL at {path}:{line_no}: {error}") from error
        required = {"id", "url", "product_description", "significance_criteria",
                    "previous_html", "current_html", "expected_status", "expected_fields"}
        missing = required - row.keys()
        if missing:
            raise ValueError(f"{path}:{line_no}: missing fields {sorted(missing)}")
        if row["expected_status"] not in EXPECTED:
            raise ValueError(f"{path}:{line_no}: unsupported expected_status")
        if not isinstance(row["expected_fields"], list):
            raise ValueError(f"{path}:{line_no}: expected_fields must be a list")
        if "baseline_current_html" in row:
            # Migrate legacy KT2 inputs in memory without changing the archive.
            from src.evaluation.prepare_eval import prepare_page
            row["previous_html"] = prepare_page(row["previous_html"], row["id"])
            row["current_html"] = prepare_page(row.pop("baseline_current_html"), row["id"])
            row["split"] = "regression"
        rows.append(row)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate example ID")
    if not rows:
        raise ValueError(f"No evaluation rows in {path}")
    return rows


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _baseline(row: dict[str, Any], trace_context: dict | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    previous, current = row["previous_html"], row["current_html"]
    trace = None
    if trace_context:
        from src.observability.trace import ProductTrace
        trace = ProductTrace(dict(trace_context, mode="baseline", record_fixture=False),
                             max_steps=3, timeout=60)
    with (trace.step("html.diff") if trace else nullcontext(None)) as span:
        changed = previous != current
        status = "significant" if changed else "insignificant"
        if span is not None:
            span["inputs"].update(previous_sha256=_sha(previous), current_sha256=_sha(current))
            # Excerpts are permitted only for public, frozen fixture hashes.
            if trace_context.get("public_fixture") and changed:
                offset = next((i for i, (a, b) in enumerate(zip(previous, current)) if a != b),
                              min(len(previous), len(current)))
                span["inputs"].update(first_difference=offset,
                                      previous_excerpt=previous[max(0, offset-35):offset+65],
                                      current_excerpt=current[max(0, offset-35):offset+65])
            span["outputs"].update(changed=changed, status=status, model_calls=0, cost_usd=0)
    output = {"status": status, "fields": ["html"] if changed else [], "error": None,
              "model_calls": 0, "cost_usd": 0.0}
    if trace:
        trace.finish(status)
        output["trace_id"] = trace_context["trace_id"]
    return dict(output, elapsed_seconds=time.perf_counter() - started)


def replay_baseline(trace: dict) -> dict:
    """Recompute one frozen diff from its public pair; validate input and output."""
    files = {"regression": "kt4_regression.jsonl", "holdout": "kt4_holdout.jsonl"}
    if trace.get("schema_version") != 1 or trace.get("mode") != "baseline" or trace.get("split") not in files:
        raise ValueError("Replay requires a version 1 frozen baseline trace")
    root = Path(__file__).resolve().parents[2] / "tests/eval"
    split_file = root / files[trace["split"]]
    digest = hashlib.sha256(split_file.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    manifest = json.loads((root / "kt4_manifest.json").read_text("utf-8"))
    if digest != manifest["sha256"][split_file.name]:
        raise ValueError("Frozen split hash mismatch")
    rows = {r["id"]: r for r in _read_jsonl(split_file)}
    row = rows[trace["case_id"]]
    if [s["name"] for s in trace["spans"]] != ["html.diff"]:
        raise ValueError("Unexpected baseline steps")
    span = trace["spans"][0]
    for side in ("previous", "current"):
        if span["inputs"][side + "_sha256"] != _sha(row[side + "_html"]):
            raise ValueError(f"{side} input hash mismatch")
    result = _baseline(row)
    outputs = {"status": result["status"], "changed": bool(result["fields"]),
               "cost_usd": 0, "model_calls": 0}
    if span["outputs"] != outputs or trace["outcome"] != result["status"] or span["status"] != "ok":
        raise ValueError("Recorded and replayed baseline decisions differ")
    return dict(trace_id=trace["trace_id"], case_id=row["id"], mode="baseline",
                status=result["status"], expected_status=row["expected_status"], matched=True)


def _production(row: dict[str, Any], request_interval_seconds: float = 0.0,
                trace_context: dict | None = None) -> dict[str, Any]:
    previous = row.get("previous_snapshot")
    snapshot = CompetitorOffer.model_validate(previous) if previous else None
    page_is_valid, _ = validate_page(row["current_html"])
    if page_is_valid and request_interval_seconds:
        time.sleep(request_interval_seconds)
    started = time.perf_counter()
    client = None

    def analyzer_factory():
        nonlocal client
        client = GroqClient(retry_delay_floor_seconds=request_interval_seconds)
        return client

    try:
        result = run_pipeline(
            url=row["url"], product_description=row["product_description"],
            significance_criteria=row["significance_criteria"],
            previous_snapshot_override=snapshot, fetcher=lambda _: row["current_html"],
            analyzer_factory=analyzer_factory, persist=False,
            **({"trace_context": trace_context} if trace_context else {}),
        )
        out = {"status": result.status.value, "fields": [c.field for c in result.changes], "error": None}
    except Exception as error:
        # Provider exception bodies may contain headers or input. The type is sufficient
        # here; the sanitized phase and reason live in the associated trace.
        out = {"status": "error", "fields": [], "error": type(error).__name__}
    calls = client.call_count if client else 0
    inputs = client.total_prompt_tokens if client else 0
    outputs = client.total_completion_tokens if client else 0
    cost = 0.0 if not calls else None
    if calls and (in_rate := os.getenv("GROQ_INPUT_USD_PER_MILLION")) and (out_rate := os.getenv("GROQ_OUTPUT_USD_PER_MILLION")):
        cost = (inputs * float(in_rate) + outputs * float(out_rate)) / 1_000_000
    out.update(model_calls=calls, input_tokens=inputs, output_tokens=outputs,
               cost_usd=cost, elapsed_seconds=time.perf_counter()-started)
    if trace_context:
        out["trace_id"] = trace_context["trace_id"]
        # Traces count unknown usage per attempt and apply cached-token pricing.
        path = Path(trace_context["trace_dir"]) / (out["trace_id"] + ".json")
        trace = json.loads(path.read_text(encoding="utf-8"))
        attempts = [span for span in trace["spans"] if span["name"] == "llm.attempt"]
        prices = [span["outputs"].get("cost_usd") for span in attempts]
        out["cost_usd"] = sum(prices) if all(p is not None for p in prices) else None
        out["model_calls"] = len(attempts)
        out["unknown_cost_attempts"] = sum(p is None for p in prices)
        for report_key, span_key in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
            counts = [span["outputs"].get(span_key) for span in attempts]
            out[report_key] = sum(counts) if all(n is not None for n in counts) else None
    return out


def _binary_metrics(expected: list[bool], predicted: list[bool]) -> dict[str, Any]:
    tn, fp, fn, tp = confusion_matrix(expected, predicted, labels=[False, True]).ravel()
    return {"precision": float(precision_score(expected, predicted, zero_division=0)) if tp+fp else None,
            "recall": float(recall_score(expected, predicted, zero_division=0)) if tp+fn else None,
            "true_positive": int(tp), "false_positive": int(fp),
            "false_negative": int(fn), "true_negative": int(tn)}


def evaluate(rows: list[dict[str, Any]], runner: Callable, *,
             field_capable: bool = True) -> dict[str, Any]:
    outputs = []
    for row in rows:
        actual = runner(row)
        expected_fields = set(row["expected_fields"])
        predicted_fields = set(actual["fields"])
        outputs.append({"id": row["id"], "expected_status": row["expected_status"],
                        "expected_fields": sorted(expected_fields), **actual,
                        "source_expected": row.get("source_expected"),
                        "note": row.get("note"),
                        **({"previous_sha256": _sha(row["previous_html"]),
                            "current_sha256": _sha(row["current_html"])}
                           if "previous_html" in row and "current_html" in row else {}),
                        "field_exact_match": (expected_fields == predicted_fields
                                               if field_capable else None),
                        "status_correct": row["expected_status"] == actual["status"]})

    expects_significant = [r["expected_status"] == "significant" for r in rows]
    predicts_significant = [o["status"] == "significant" for o in outputs]
    expects_change = [bool(r["expected_fields"]) for r in rows]
    predicts_change = [bool(o["fields"]) for o in outputs]
    total_elapsed = sum(o.get("elapsed_seconds", 0) for o in outputs)
    known_costs = [o["cost_usd"] for o in outputs if o.get("cost_usd") is not None]
    field_scores = [o["field_exact_match"] for o in outputs
                    if o["field_exact_match"] is not None]
    return {
        "metrics": {
            "change_detection": _binary_metrics(expects_change, predicts_change),
            "significance_classification": _binary_metrics(expects_significant, predicts_significant),
            "status_accuracy": sum(o["status_correct"] for o in outputs) / len(outputs),
            "field_exact_match_rate": (sum(field_scores) / len(field_scores)
                                       if field_scores else None),
        },
        "run": {"examples": len(rows), "elapsed_seconds": total_elapsed,
                "model_calls": sum(o.get("model_calls") or 0 for o in outputs),
                "known_cost_usd": sum(known_costs) if len(known_costs) == len(rows) else None},
        "examples": outputs,
    }


def runtime_fingerprint() -> dict:
    root = Path(__file__).resolve().parents[2]
    files = ["src/evaluation/harness.py", "src/pipeline.py", "src/extraction/llm_client.py",
             "src/extraction/prompts.py", "src/extraction/schemas.py", "src/observability/model_usage.py",
             "src/observability/trace.py", "src/extraction/parser.py", "src/ingestion/page_validator.py"]
    try:
        # Trust only the checkout that contains this running module.
        head = subprocess.check_output(
            ["git", "-c", f"safe.directory={root.as_posix()}", "rev-parse", "HEAD"],
            cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        head = None
    return {"git_head": head,
            "source_sha256": {file: _sha((root / file).read_text(encoding="utf-8")) for file in files}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("eval_jsonl", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("runs"))
    parser.add_argument("--label", default="manual")
    parser.add_argument("--baseline-only", action="store_true",
                        help="Run the deterministic HTML-diff baseline without calling Groq")
    parser.add_argument("--request-interval-seconds", type=float, default=0.0,
                        help="Minimum spacing between model requests and retry floor (for example 15 on an 8k TPM tier)")
    parser.add_argument("--case-id", action="append", help="Evaluate only this ID; repeatable")
    parser.add_argument("--trace-dir", type=Path, default=Path("runs/kt4/traces"))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--resume", action="store_true",
                        help="Skip completed, matching repeats in the output directory")
    args = parser.parse_args()
    if not args.baseline_only and not os.getenv("GROQ_API_KEY"):
        parser.error("GROQ_API_KEY is required for system evaluation")
    if args.request_interval_seconds < 0 or args.repeats < 1:
        parser.error("Require non-negative interval and at least one repeat")
    if Path(args.label).name != args.label:
        parser.error("--label must be a filename component")
    rows = _read_jsonl(args.eval_jsonl)
    if args.case_id:
        selected = set(args.case_id)
        if selected - {r["id"] for r in rows}:
            parser.error("Unknown --case-id")
        rows = [row for row in rows if row["id"] in selected]
    splits = {row.get("split", "custom") for row in rows}
    if len(splits) != 1:
        parser.error("Use a separate report for each split")
    split = splits.pop()
    eval_hash = hashlib.sha256(args.eval_jsonl.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    manifest = json.loads((Path(__file__).resolve().parents[2] / "tests/eval/kt4_manifest.json").read_text("utf8"))
    public_fixture = eval_hash in manifest["sha256"].values()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for repeat in range(1, args.repeats+1):
        started_at = datetime.now(timezone.utc)
        run_id = f"{started_at:%Y%m%dT%H%M%SZ}-{args.label}-{split}-r{repeat}-{uuid.uuid4().hex[:8]}"
        metadata = dict(harness_version=HARNESS_VERSION, code=runtime_fingerprint(), eval_file=args.eval_jsonl.name,
                        eval_sha256=eval_hash, model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
                        system_prompt_sha256=_sha(SYSTEM_PROMPT), temperature=0, seed=None,
                        run_id=run_id, split=split, repeat=repeat, label=args.label,
                        started_at=started_at.isoformat(), case_ids=[r["id"] for r in rows],
                        mode="baseline_only" if args.baseline_only else "live",
                        dependencies={name: importlib.metadata.version(name) for name in
                                      ("scikit-learn", "pydantic", "openai", "beautifulsoup4")},
                        request_interval_seconds=args.request_interval_seconds)

        if args.resume:
            candidates = list(args.output_dir.glob(f"*-{args.label}-{split}-r{repeat}-*.json"))
            if candidates:
                if len(candidates) != 1:
                    parser.error(f"Ambiguous repeat {repeat} for {split}")
                prior = json.loads(candidates[0].read_text("utf8"))
                keys = ("mode", "eval_sha256", "model", "system_prompt_sha256", "temperature",
                        "seed", "case_ids", "request_interval_seconds", "split", "repeat")
                if any(prior["metadata"][key] != metadata[key] for key in keys):
                    parser.error(f"Incompatible run: {candidates[0]}")
                methods = ["baseline"] if args.baseline_only else ["baseline", "system"]
                for method in methods:
                    examples = prior[method]["examples"]
                    if [item["id"] for item in examples] != metadata["case_ids"]:
                        parser.error(f"Incomplete report: {candidates[0]}")
                    if any(not (args.trace_dir / (item["trace_id"] + ".json")).is_file()
                           for item in examples):
                        parser.error(f"Missing traces: {candidates[0]}")
                print(f"Already complete: {candidates[0]}", flush=True)
                continue

        def context(row):
            return dict(trace_id=uuid.uuid4().hex, run_id=run_id, case_id=row["id"],
                        mode="eval", split=split, repeat=repeat, trace_dir=str(args.trace_dir),
                        public_fixture=public_fixture, record_fixture=public_fixture)
        def run_product(row):
            result = _production(row, args.request_interval_seconds, context(row))
            print(f"{split} repeat {repeat}/{args.repeats} | case {row['id']} | "
                  f"{result['status']} | trace {result['trace_id']}", flush=True)
            if result.get("error") == "PermissionDeniedError":
                raise RuntimeError(f"Groq HTTP 403 on case {row['id']}; stopped. "
                                   f"Trace: {args.trace_dir / (result['trace_id'] + '.json')}")
            return result

        started = time.perf_counter()
        run = {"metadata": metadata,
               "baseline": evaluate(rows, lambda row: _baseline(row, context(row)), field_capable=False),
               "system": None if args.baseline_only else evaluate(
                   rows, run_product)}
        metadata["wall_seconds"] = time.perf_counter() - started
        output = args.output_dir / (run_id + ".json")
        output.write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
        print(output, flush=True)


if __name__ == "__main__":
    main()
