"""Offline audit of the six complete KT4 reports. Prints JSON unless --save."""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import quantiles

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "tests/eval"
LIVE = ROOT / "runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2"
REFERENCE = ROOT / "runs/defense/reference"


def require(condition, label):
    if not condition:
        raise ValueError(f"KT4 mismatch: {label}")


def load(path):
    return json.loads(path.read_text("utf8"))


def sha(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def binary(pairs):
    counts = Counter(pairs)
    tp, fp, fn, tn = (counts[p] for p in ((1, 1), (0, 1), (1, 0), (0, 0)))
    return dict(true_positive=tp, false_positive=fp, false_negative=fn, true_negative=tn,
                precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None)


def metrics(rows, system):
    return dict(
        significance_classification=binary((r["expected_status"] == "significant",
                                            r["status"] == "significant") for r in rows),
        change_detection=binary((bool(r["expected_fields"]), bool(r["fields"])) for r in rows),
        status_accuracy=sum(r["expected_status"] == r["status"] for r in rows) / len(rows),
        field_exact_match_rate=(sum(set(r["expected_fields"]) == set(r["fields"])
                                    for r in rows) / len(rows) if system else None))


def latency(values):
    q = quantiles(values, n=100, method="inclusive")
    return dict(n=len(values), p50_ms=q[49], p95_ms=q[94])


def check():
    from src.evaluation.repeat_summary import summarize
    from src.extraction.prompts import SYSTEM_PROMPT
    from src.observability.replay import replay

    manifest = load(DATA / "kt4_manifest.json")
    for name, expected in manifest["sha256"].items():
        require(sha((DATA / name).read_text("utf8")) == expected, name)
    reports = sorted(LIVE.glob("*-kt4-live-*.json"))
    require(len(reports) == 6, "report count")
    seen, runs, timings, attempts, outcomes = set(), {}, [], [], Counter()
    common = None
    source_hashes = {}
    for path in reports:
        report = load(path)
        m = report["metadata"]
        split, repeat = m["split"], m["repeat"]
        run = f"{split}/r{repeat}"
        require(run not in runs and path.stem == m["run_id"], run)
        filename = f"kt4_{split}.jsonl"
        require(m["eval_file"] == filename and m["eval_sha256"] == manifest["sha256"][filename], run)
        fixed = {k: m[k] for k in ("model", "system_prompt_sha256", "temperature", "seed",
                                    "dependencies", "harness_version", "request_interval_seconds")}
        fixed["git_head"] = m["code"]["git_head"]
        if common is None:
            common = fixed
        require(fixed == common and sha(SYSTEM_PROMPT) == m["system_prompt_sha256"], run)
        source_hashes[run] = m["code"]["source_sha256"]
        data = [json.loads(line) for line in (DATA / filename).read_text("utf8").splitlines()]
        ids = [r["id"] for r in data]
        require(ids == m["case_ids"] == manifest["splits"][split]["ids"] and len(ids) == len(set(ids)), run)
        runs[run] = dict(run_id=path.stem, n=len(ids), report_sha256=sha(path.read_text("utf8")))
        for method in ("baseline", "system"):
            rows = report[method]["examples"]
            require(metrics(rows, method == "system") == report[method]["metrics"], run + method)
            for item, row in zip(data, rows, strict=True):
                tid = row["trace_id"]
                require(tid not in seen and row["id"] == item["id"], tid)
                seen.add(tid)
                require(row["expected_status"] == item["expected_status"] and
                        sorted(item["expected_fields"]) == row["expected_fields"], tid)
                for side in ("previous", "current"):
                    require(sha(item[side + "_html"]) == row[side + "_sha256"], tid)
                trace_path = LIVE / "traces" / (tid + ".json")
                trace = load(trace_path)
                require((trace["split"], trace["repeat"], trace["run_id"], trace["case_id"],
                         trace["trace_id"], trace["mode"]) ==
                        (split, repeat, path.stem, item["id"], tid, "eval" if method == "system" else "baseline"), tid)
                result = replay(trace_path)
                require(result["status"] == row["status"] == trace["outcome"], tid)
                if method == "system":
                    require(result["fields"] == row["fields"], tid)
                    require(trace["escalated"] == (row["status"] in ("error", "uncertain")), tid)
                    timings.append(trace["duration_ms"])
                    outcomes[row["status"]] += 1
                    calls = [s["outputs"] for s in trace["spans"] if s["name"] == "llm.attempt"]
                    require(len(calls) == row["model_calls"] and
                            sum(c["cost_usd"] for c in calls) == row["cost_usd"], tid)
                    attempts.extend(calls)
                else:
                    require(row["fields"] == (["html"] if result["status"] == "significant" else []), tid)
    require(set(runs) == {f"{s}/r{n}" for s in ("holdout", "regression") for n in (1, 2, 3)}, "coverage")
    require(len(seen) == 624 and len(timings) == 312, "trace counts")
    current = {name: sha((ROOT / name).read_text("utf8")) for name in source_hashes["regression/r3"]}
    require(len(current) == 9, "fingerprint size")
    # Preserve the strict R3 comparison; replay itself runs on the current code.
    historical = current.copy()
    fixes = load(REFERENCE / "fixes_sha256.json")
    require(set(fixes) == {"src/pipeline.py", "src/extraction/schemas.py", "src/observability/trace.py"},
            "Unexpected defense source set")
    for name, expected in fixes.items():
        require(current[name] == expected, f"Defense version changed: {name}")
        historical[name] = sha((REFERENCE / "kt4_source" / (name + ".txt")).read_text("utf8"))
    harness = "src/evaluation/harness.py"
    for run, hashes in source_hashes.items():
        require(hashes.keys() == current.keys(), run)
        differences = [name for name in current if historical[name] != hashes[name]]
        require(differences == ([] if run.endswith("r3") else [harness]), run + " source")
        require(hashes[harness] == source_hashes["regression/" + ("r3" if run.endswith("r3") else "r1")][harness], run)
        runs[run]["harness_sha256"] = hashes[harness]
    summary = summarize(reports)
    require(summary == load(LIVE / "summary.json"), "summary")
    return dict(configuration=common, current_source_sha256=current, kt4_source_sha256=historical, runs=runs,
                caveat="R1/R2 harness differs from R3. Earlier source unavailable.",
                matches_summary=True, baseline=summary["baseline/all"]["repeats"],
                system=summary["system/all"]["repeats"], outcomes=dict(outcomes),
                replay_passed=dict(system=len(timings), baseline=len(seen) - len(timings)),
                e2e=latency(timings), ttft=latency([c["ttft_ms"] for c in attempts]),
                tokens_in=sum(c["prompt_tokens"] for c in attempts),
                tokens_out=sum(c["completion_tokens"] for c in attempts),
                tariff_usd=round(sum(c["cost_usd"] for c in attempts), 8))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Update the defense reference defense_checks.json")
    args = parser.parse_args()
    blocked = []

    def block_network(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg"}:
            blocked.append(event)
            raise PermissionError("No network during offline verification")

    sys.addaudithook(block_network)
    report = check()
    require(not blocked, "network access attempted")
    report["network"] = dict(python_socket_guard=True, blocked_attempts=len(blocked))
    output = json.dumps(report, indent=2)
    if args.save:
        REFERENCE.mkdir(parents=True, exist_ok=True)
        (REFERENCE / "defense_checks.json").write_text(output + "\n", encoding="utf8")
    print(output)
