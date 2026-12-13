"""Summarize complete, paired KT4 repeats; skip pilots and non-eval files."""
import argparse
import json
from collections import defaultdict
from pathlib import Path

from src.evaluation.harness import _binary_metrics


def summarize(paths):
    groups = defaultdict(dict)
    for path in paths:
        report = json.loads(path.read_text("utf8"))
        meta = report.get("metadata", {})
        split = meta.get("split")
        if split not in {"regression", "holdout"}:
            continue
        ids = set(meta.get("case_ids", []))
        expected_ids = ({f"{i:02}" for i in range(1, 81)} if split == "regression"
                        else {f"h{i:02}" for i in range(1, 25)})
        if ids != expected_ids:
            continue
        for method in ("baseline", "system"):
            if not report.get(method):
                continue
            repeats = groups[method, meta["repeat"]]
            if split in repeats:
                raise ValueError(f"Duplicate {split} report for the same repeat: {path}")
            repeats[split] = report[method]["examples"]
    results = defaultdict(list)
    for (method, repeat), splits in sorted(groups.items()):
        if splits.keys() == {"regression", "holdout"}:
            splits = {**splits, "all": splits["regression"] + splits["holdout"]}
        for split, rows in splits.items():
            metrics = _binary_metrics([r["expected_status"] == "significant" for r in rows],
                                      [r["status"] == "significant" for r in rows])
            costs = [r.get("cost_usd") for r in rows]
            results[f"{method}/{split}"].append(dict(repeat=repeat, n=len(rows),
                errors=sum(r["status"] == "error" for r in rows),
                cost_usd=sum(costs) if all(c is not None for c in costs) else None, **metrics))
    summary = {}
    for name, values in results.items():
        ranges = {}
        for metric in values[0]:
            if metric in ("repeat", "n"):
                continue
            observations = [v[metric] for v in values]
            if None not in observations:
                ranges[metric] = [min(observations), max(observations)]
        summary[name] = {"repeats": values, "min_max": ranges}
    if not summary:
        raise ValueError("No complete KT4 reports found")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = summarize(args.directory.glob("*.json"))
    args.output.write_text(json.dumps(report, indent=2), encoding="utf8")
