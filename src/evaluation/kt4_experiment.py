"""Run the live KT4 pilot before releasing the two frozen splits to the model."""
import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("runs/kt4/live"))
    parser.add_argument("--interval", type=float, default=15)
    parser.add_argument("--pilot-only", action="store_true")
    parser.add_argument("--pilot-report", type=Path, help="Validate an existing live pilot before continuing")
    args = parser.parse_args()
    root = args.pilot_report.parent if args.pilot_report else args.output_dir / uuid4().hex
    traces = root / "traces"
    regression = "tests/eval/kt4_regression.jsonl"
    holdout = "tests/eval/kt4_holdout.jsonl"

    def harness(dataset, label, *options):
        subprocess.run([sys.executable, "-m", "src.evaluation.harness", dataset,
                        "--label", label, "--trace-dir", str(traces),
                        "--output-dir", str(root), "--request-interval-seconds",
                        str(args.interval), *options], check=True)

    if args.pilot_report:
        report_path = args.pilot_report
    else:
        harness(regression, "pilot", "--case-id", "01", "--case-id", "13")
        report_path, = root.glob("*.json")
    report = json.loads(report_path.read_text("utf8"))
    products = {row["id"]: row for row in report["system"]["examples"]}
    for case_id in ("01", "13"):
        trace_id = products[case_id]["trace_id"]
        path = traces / f"{trace_id}.json"
        trace = json.loads(path.read_text("utf8"))
        attempts = [s for s in trace["spans"] if s["name"] == "llm.attempt"]
        if trace["trace_id"] != trace_id or trace["duration_ms"] <= 0:
            raise RuntimeError(f"Invalid root span: {path}")
        if case_id == "01":
            if trace["outcome"] in ("error", "uncertain") or not attempts:
                raise RuntimeError(f"Live pilot failed: {path}")
            for attempt in attempts:
                values = attempt["outputs"]
                if any(values.get(k) is None for k in
                       ("ttft_ms", "prompt_tokens", "completion_tokens", "cost_usd")):
                    raise RuntimeError(f"Incomplete live timing or usage: {path}")
                pricing = attempt["inputs"]["pricing"]
                cached = values.get("cached_tokens") or 0
                calculated = ((values["prompt_tokens"] - cached) * pricing["input"]
                              + cached * pricing["cached_input"]
                              + values["completion_tokens"] * pricing["output"]) / pricing["per_tokens"]
                if not math.isclose(calculated, values["cost_usd"], abs_tol=1e-12):
                    raise RuntimeError(f"Usage does not explain cost: {path}")
                if not 0 <= values["ttft_ms"] <= attempt["duration_ms"] <= trace["duration_ms"]:
                    raise RuntimeError(f"Inconsistent span timing: {path}")
        elif trace["outcome"] != "error" or attempts:
            raise RuntimeError(f"Invalid-page pilot failed: {path}")
        subprocess.run([sys.executable, "-m", "src.observability.replay", str(path)], check=True)
    print(f"Pilot passed: {report_path}", flush=True)
    if not args.pilot_only:
        for dataset in (regression, holdout):
            harness(dataset, "kt4-live", "--repeats", "3", "--resume")
        from src.evaluation.repeat_summary import summarize
        summary = summarize(root.glob("*.json"))
        (root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
        from src.evaluation.dashboard import export
        reports = sorted(root.glob("*-kt4-live-*.json"))
        export([traces], root / "dashboard.html", reports, None, reported_only=True)


if __name__ == "__main__":
    main()
