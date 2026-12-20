"""Aggregate the paired short questionnaires without publishing individual answers."""
import argparse
import json
from collections import Counter
from pathlib import Path

from .defense_review import agreement, dataset, matrix, ratio, read, validate


def compare(pairs):
    n = len(pairs)
    x, y = (Counter(pair[i]["action"] for pair in pairs) for i in range(2))
    same = Counter(a["action"] for a, b in pairs if a["action"] == b["action"])
    expected = sum(x[k] * y[k] for k in x)
    count = sum(same.values())
    votes = {"Да": True, "Нет": False}
    return dict(n=n, same_action=count, agreed_actions=dict(same),
                action_kappa=ratio(n * count - expected, n*n - expected),
                need=agreement((votes.get(a["need"]), votes.get(b["need"])) for a, b in pairs))


def report(folder):
    cards, rows = dataset(True)
    result = {}
    for stage in ("input", "output"):
        answers = [validate(cards, stage, p, read(folder / f"{stage}-{p}.json")) for p in "AB"]
        data = dict(seconds=[round(sum(v["seconds"] for v in a.values()), 1) for a in answers])
        for group in ("ever_flagged", "never_flagged"):
            observations = [r for r in rows if r["stratum"] == group]
            keys = sorted({r[stage] for r in observations})
            pairs = [(answers[0][k], answers[1][k]) for k in keys]
            item = compare(pairs)
            item["both_high"] = compare([(a,b) for a,b in pairs if a["confidence"] == b["confidence"] == "Высокая"])
            item["by_repeat"] = {}
            for repeat in (1, 2, 3):
                subset = [r for r in observations if r["repeat"] == repeat]
                item["by_repeat"][repeat] = [
                    matrix((r["flag"], {"Да":True,"Нет":False}.get(a[r[stage]]["need"])) for r in subset)
                    for a in answers]
            data[group] = item
        result[stage] = data
    for flag in (True, False):
        keys = {r["output"] for r in rows if r["flag"] == flag}
        if any(r["output"] in keys and r["flag"] != flag for r in rows):
            raise ValueError("Ambiguous flag for displayed variant")
        result["output"]["flagged" if flag else "unflagged"] = compare(
            [(answers[0][k], answers[1][k]) for k in keys])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = report(args.folder)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
