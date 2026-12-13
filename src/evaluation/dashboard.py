"""Build an offline, interactive KT4 dashboard from exported product traces."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import quote


def export(trace_dirs: list[Path], output: Path, reports: list[Path], run_id: str | None,
           reported_only: bool = False) -> None:
    traces = []
    links = {}
    for directory in trace_dirs:
        if not directory.is_dir():
            raise ValueError(f"Missing trace directory {directory}")
        for path in sorted(directory.rglob("*.json")):
            if len(path.stem) != 32 or any(c not in "0123456789abcdefABCDEF" for c in path.stem):
                continue
            trace = json.loads(path.read_text(encoding="utf-8"))
            if trace.get("schema_version") != 1 or "spans" not in trace:
                continue
            identifier = trace["trace_id"]
            if identifier != path.stem or identifier in links:
                raise ValueError(f"Mismatched or duplicate trace ID in {path}")
            links[identifier] = quote(Path(os.path.relpath(path, output.parent)).as_posix(), safe="/.")
            traces.append(trace)
    if not traces:
        raise ValueError("No version 1 product traces found")
    if run_id and not any(trace.get("run_id") == run_id for trace in traces):
        raise ValueError(f"Unknown run_id {run_id}")
    timings = {}
    expected = {}
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        meta = report.get("metadata", report)
        run = meta.get("run_id") or meta.get("batch_id")
        elapsed = meta.get("wall_seconds", meta.get("elapsed_seconds"))
        if run is None:
            raise ValueError(f"Missing run ID in {path}")
        if elapsed is not None:
            timings[run] = {"seconds": elapsed, "file": path.name}
        examples = []
        for method in ("baseline", "system"):
            examples.extend((report.get(method) or {}).get("examples", []))
        for scenario in report.get("scenarios", []):
            examples.extend(scenario["outcomes"])
        for example in examples:
            identifier = example.get("trace_id")
            if identifier and identifier not in links and reported_only:
                raise ValueError(f"Missing trace {identifier} referenced by {path}")
            if identifier in links:
                expected[identifier] = example["expected_status"]
    if reported_only:
        if not expected:
            raise ValueError("No trace IDs found in selected reports")
        traces = [trace for trace in traces if trace["trace_id"] in expected]
        links = {identifier: links[identifier] for identifier in expected}
        if run_id and not any(trace.get("run_id") == run_id for trace in traces):
            raise ValueError(f"Selected reports omit run {run_id}")
    values = {"traces": traces, "links": links, "timings": timings, "expected": expected, "run": run_id}
    # JSON embedded in a script raw-text element must never contain a literal '<'.
    serialized = json.dumps(values, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    html = template.replace("/* DASHBOARD_JS */", Path(__file__).with_name("dashboard.js").read_text(encoding="utf-8"))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html.replace("<!-- TRACE_DATA -->", serialized.replace("<", r"\u003c")), encoding="utf-8")
    print(f"{output}: {len(traces)} traces")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace_dirs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", action="append", type=Path, default=[], help="Optional full run timing JSON (repeatable)")
    parser.add_argument("--reported-only", action="store_true", help="Include only trace IDs listed in the selected reports")
    parser.add_argument("--run", help="Run selected on open")
    args = parser.parse_args()
    export(args.trace_dirs, args.output, args.report, args.run, args.reported_only)
