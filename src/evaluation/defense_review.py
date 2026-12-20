"""Build offline review packets and score independent exports. No network calls."""
import argparse
import csv
import hashlib
import json
import math
import random
import re
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup

from .defense_review_ui import PAGE

ROOT = Path(__file__).resolve().parents[2]
LIVE = ROOT / "runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2"
OUT = ROOT / "runs/defense/review"
VERSION = "v1"
ACTIONS = {
    "input": ["Сигнал", "Без сигнала", "Повторить сбор", "Ручной разбор", "Недостаточно данных"],
    "output": ["Оставить", "Исправить", "Повторить сбор", "Отложить", "Недостаточно данных"],
}
REASONS = ["Всё однозначно", "Цена или валюта", "Наличие", "Условия продажи",
           "Оформление", "Недоступность", "Неясные данные", "Другое"]
NEEDS = ["Да", "Нет", "Не могу оценить"]
CONFIDENCE = ["Высокая", "Средняя", "Низкая"]
STATUS = {"significant": "Сообщить об изменении", "insignificant": "Не сообщать об изменении",
          "uncertain": "Вывод не определён", "error": "Данные не получены"}
FIELDS = dict(price="Цена", currency="Валюта", discount="Скидка", availability="Наличие",
              delivery_conditions="Доставка", payment_conditions="Оплата",
              warranty_conditions="Гарантия", return_conditions="Возврат")
PILOT = [
    ("1000 ₽", "940 ₽", "Сообщить об изменении цены", "Падение на 6% проходит порог."),
    ("В наличии", "В наличии · 12 отзывов", "Сообщить о новом отзыве", "Отзывы не входят в критерии."),
    ("1100 ₽", "Временная ошибка загрузки", "Данные не получены", "До срока отчёта можно повторить сбор."),
    ("Срок доставки 2 дня", "Доставка по согласованию, сроки уточняйте",
     "Срок доставки 2 дня", "Если условия нельзя подтвердить до отчёта, нужен разбор."),
]


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clean(value):
    return re.sub(r"Тестовый товар \d+", "Товар", str(value))


def evidence(row, before):
    key = "source_before_html" if before else "source_after_html"
    source = row.get(key, row["previous_html" if before else "current_html"])
    soup = BeautifulSoup(source, "html.parser")
    for tag in soup.find_all(["s", "del"]):
        tag.replace_with("Зачёркнуто: " + tag.get_text() + " ·")
    for tag in soup.find_all(["img", "script"]):
        tag.replace_with(str(tag))
    return [clean((soup.body or soup).get_text(" ", strip=True) or source), clean(source)]


def decision(ex, trace):
    status = ex["status"]
    if status == "error":
        return {"action": STATUS[status], "changes": [], "snapshot": {}}
    spans = [s["outputs"] for s in trace["spans"] if s["name"] == "decision"]
    result, = spans
    if result["status"] != status:
        raise ValueError("Decision and report differ")
    snapshot = (result["snapshot"] or {}).copy()
    for key in ("source_url", "product_name"):
        snapshot.pop(key, None)

    def show(x):
        return clean(x) if x is not None else "—"

    return {"action": STATUS[status],
            "changes": [f"{FIELDS.get(c['field'], c['field'])}: {show(c['old_value'])} → {show(c['new_value'])}"
                        for c in result["changes"]],
            "snapshot": {FIELDS.get(k, k): show(v) for k, v in snapshot.items() if v is not None}}


def dataset(short=False):
    cards = {"input": {}, "output": {}}
    observations = []
    seen = set()
    for split in ("regression", "holdout"):
        path = ROOT / f"tests/eval/kt4_{split}.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        for row in rows:
            cards["input"][row["id"]] = {
                "before": evidence(row, True), "after": evidence(row, False),
                "criteria": row["significance_criteria"]}
        for repeat in (1, 2, 3):
            report, = LIVE.glob(f"*-kt4-live-{split}-r{repeat}-*.json")
            data = read(report)
            if data["metadata"]["eval_sha256"] != hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest():
                raise ValueError("Unexpected split hash")
            examples = data["system"]["examples"]
            if sorted(e["id"] for e in examples) != sorted(row["id"] for row in rows):
                raise ValueError("Incomplete report")
            for ex in examples:
                tid = ex["trace_id"]
                trace = read(LIVE / "traces" / f"{tid}.json")
                if (tid in seen or trace["trace_id"] != tid or trace["case_id"] != ex["id"]
                        or trace["repeat"] != repeat or trace["outcome"] != ex["status"]):
                    raise ValueError(f"Trace mismatch: {tid}")
                seen.add(tid)
                proposal = decision(ex, trace)
                variant = ex["id"] + "-" + digest(proposal)
                cards["output"][variant] = {**cards["input"][ex["id"]], "proposal": proposal}
                observations.append(dict(input=ex["id"], output=variant, repeat=repeat, split=split,
                                         status=ex["status"], flag=trace["escalated"], trace_id=tid))
    if len(cards["input"]) != 104 or len(seen) != 312:
        raise ValueError("Unexpected reference size")
    flagged = {o["input"] for o in observations if o["flag"]}
    if len(flagged) != 19:
        raise ValueError("Flag strata differ from KT4")
    if short:
        others = sorted(set(cards["input"]) - flagged)
        selected = flagged.union(random.Random(20261220).sample(others, 35))
        observations = [o for o in observations if o["input"] in selected]
        for stage in ACTIONS:
            cards[stage] = {o[stage]: cards[stage][o[stage]] for o in observations}
    for obs in observations:
        obs["stratum"] = "ever_flagged" if obs["input"] in flagged else "never_flagged"
    return cards, observations


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def packet(cards, stage, person):
    keys = sorted(cards[stage])
    version = VERSION if len(cards["input"]) == 104 else VERSION + "-54"
    random.Random(f"{version}-{stage}-{person}").shuffle(keys)
    mapping = {f"{person}{i:03}": key for i, key in enumerate(keys, 1)}
    content = dict(person=person, stage=stage, version=version, actions=ACTIONS[stage],
                   needs=NEEDS, reasons=REASONS, confidence=CONFIDENCE,
                   cards=[dict(code=k, **cards[stage][v]) for k, v in mapping.items()],
                   pilot=[[x, y, z if stage == "output" else "", note] for x, y, z, note in PILOT])
    content["token"] = digest(content)
    return content, mapping


def build(cards, stage, dest):
    dest.mkdir(parents=True, exist_ok=True)
    for person in "AB":
        payload, _ = packet(cards, stage, person)
        output = dest / f"{stage}-{person}.html"
        html = PAGE.replace("__DATA__", json.dumps(payload, ensure_ascii=False).replace("<", r"\u003c"))
        if output.exists() and output.read_text(encoding="utf8") != html:
            raise FileExistsError(output)
        output.write_text(html, encoding="utf8")
        print(output, len(payload["cards"]))


def ratio(a, b):
    return a / b if b else None


def agreement(pairs):
    pairs = list(pairs)
    valid = [(a, b) for a, b in pairs if a is not None and b is not None]
    n = len(valid)
    same = sum(a == b for a, b in valid)
    yes_a = sum(a for a, _ in valid)
    yes_b = sum(b for _, b in valid)
    expected = yes_a * yes_b + (n - yes_a) * (n - yes_b)
    return dict(n=n, missing=len(pairs)-n, equal=same, agreement=ratio(same, n),
                kappa=ratio(n*same-expected, n*n-expected))


def matrix(pairs):
    pairs = list(pairs)
    c = Counter((flag, need) for flag, need in pairs if need is not None)
    tp, fp, fn, tn = (c[x] for x in [(True, True), (True, False), (False, True), (False, False)])
    return dict(n=sum(c.values()), excluded=len(pairs)-sum(c.values()), tp=tp, fp=fp, fn=fn, tn=tn,
                precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn),
                human_count=tp+fn, human_share=ratio(tp+fn, sum(c.values())))


def validate(cards, stage, person, response):
    payload, mapping = packet(cards, stage, person)
    if response["token"] != payload["token"] or response["person"] != person or response["stage"] != stage:
        raise ValueError("Incorrect packet or reviewer")
    if not response.get("complete") or set(response["answers"]) != set(mapping):
        raise ValueError("Both reviewers must finish all cards")
    result = {}
    for code, answer in response["answers"].items():
        for key, choices in (("action", ACTIONS[stage]), ("need", NEEDS), ("reason", REASONS),
                             ("confidence", CONFIDENCE)):
            if answer.get(key) not in choices:
                raise ValueError(f"{code}: invalid {key}")
        seconds = answer["seconds"]
        if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"{code}: invalid duration")
        if not answer.get("done") or (answer["action"] == "Исправить" or answer["reason"] == "Другое") and not str(answer.get("note", "")).strip():
            raise ValueError(f"{code}: unfinished answer")
        result[mapping[code]] = answer
    return result


def write_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def score(cards, observations, stage, paths, dest, resolution=None):
    answers = {p: validate(cards, stage, p, read(path)) for p, path in zip("AB", paths, strict=True)}
    votes = {p: {k: {"Да": True, "Нет": False}.get(a["need"]) for k, a in aa.items()}
             for p, aa in answers.items()}
    strata = {o[stage]: o["stratum"] for o in observations}
    groups = ["ever_flagged", "never_flagged"]
    if len(cards["input"]) == 104:
        groups.insert(0, "all")
    result = {g: agreement((votes["A"][k], votes["B"][k]) for k in cards[stage]
                           if g == "all" or strata[k] == g) for g in groups}
    result["stage"] = stage
    result["work"] = {p: dict(cards=len(aa), seconds=sum(a["seconds"] for a in aa.values()),
                              actions=Counter(a["action"] for a in aa.values()),
                              unknown=sum(v is None for v in votes[p].values()))
                      for p, aa in answers.items()}
    disputes = []
    agreed = {}
    for key in sorted(cards[stage]):
        a, b = votes["A"][key], votes["B"][key]
        agreed[key] = a if a == b else None
        if agreed[key] is None or answers["A"][key]["action"] != answers["B"][key]["action"]:
            disputes.append(dict(key=key, A=answers["A"][key]["need"], B=answers["B"][key]["need"],
                                 action_A=answers["A"][key]["action"], action_B=answers["B"][key]["action"],
                                 final="", reason=""))
    if resolution:
        with resolution.open(encoding="utf-8-sig") as f:
            updates = list(csv.DictReader(f))
        if sorted(r["key"] for r in updates) != sorted(r["key"] for r in disputes):
            raise ValueError("Mismatched disputes")
        for row in updates:
            if row["final"] not in NEEDS or not row["reason"].strip():
                raise ValueError("Provide a justified final decision or mark unresolved")
            agreed[row["key"]] = {"Да": True, "Нет": False}.get(row["final"])
    votes["resolved" if resolution else "agreed"] = agreed
    metrics, decisions = [], []
    for obs in observations:
        key = obs[stage]
        for person in "AB":
            answer = answers[person][key]
            decisions.append({**obs, "reviewer": person,
                              **{field: answer[field] for field in ("need","action","reason","confidence","seconds")},
                              "final_need": agreed[key]})
    for person, labels in votes.items():
        for repeat in (1, 2, 3):
            for stratum in groups:
                for group in ("all", "error", "uncertain", "unflagged"):
                    rows = [o for o in observations if o["repeat"] == repeat and
                            (stratum == "all" or o["stratum"] == stratum) and
                            (group == "all" or group == o["status"] or (group == "unflagged" and not o["flag"]))]
                    metrics.append(dict(stage=stage, label=person, repeat=repeat, group=group,
                                        stratum=stratum,
                                        **matrix((o["flag"], labels[o[stage]]) for o in rows)))
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "agreement.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    write_csv(dest / "metrics_by_repeat.csv", metrics)
    write_csv(dest / "decisions.csv", decisions)
    if disputes and not resolution:
        write_csv(dest / "disputes.csv", disputes)
    print(dest, result)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("task", choices=["build", "score"])
    cli.add_argument("stage", choices=list(ACTIONS))
    cli.add_argument("--answers", type=Path, nargs=2, metavar=("A", "B"))
    cli.add_argument("--destination", type=Path)
    cli.add_argument("--resolution", type=Path)
    cli.add_argument("--short", action="store_true", help="19 ever flagged + 35 randomly sampled others")
    args = cli.parse_args()
    cards, observations = dataset(args.short)
    if args.task == "build":
        if args.stage == "output":
            if not args.answers:
                cli.error("First lock both independent input forms with --answers A B")
            for p, path in zip("AB", args.answers):
                validate(cards, "input", p, read(path))
        version = VERSION + "-54" if args.short else VERSION
        build(cards, args.stage, args.destination or OUT / version / args.stage)
    else:
        if not args.answers or not args.destination:
            cli.error("Specify --answers A B and --destination path-to-new-folder")
        score(cards, observations, args.stage, args.answers, args.destination, args.resolution)


if __name__ == "__main__":
    main()
