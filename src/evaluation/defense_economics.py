"""Offline analysis of the six KT4 reports. All monetary scenarios are hypothetical."""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from src.extraction.schemas import AnalysisResult, CompetitorOffer
from src.pipeline import run_pipeline
from src.storage.sqlite import get_latest_snapshot


SOURCE = Path("runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2")
OUT = Path("runs/defense/economics")
# First observable discrepancy or information gap, not inferred model reasoning.
CASES = {
    "07": ("sqlite.read", "Срок возврата 14 дней отсутствует в снимке", "Опоздание с пересмотром условий возврата", 1),
    "16": ("llm.attempt", "Лишнее поле currency при первом RUB", "Проверка валюты вручную", 0),
    "17": ("llm.attempt", "Первое RUB трактуется как смена валюты", "Проверка без изменения цены", 0),
    "20": ("ground_truth", "Эталон error при смене цены 3990 → 1299", "Сигнал потенциально полезен", 0),
    "23": ("ground_truth", "Цена к оплате прежняя, добавлено зачёркнутое значение", "Не замечен маркетинговый приём", .25),
    "25": ("ground_truth", "Плашка Хит продаж размечена как значимая", "Не замечена новая плашка", .25),
    "27": ("llm.attempt", "При смене валюты не отмечено поле price", "Проверка сравнимости цен", 0),
    "29": ("sqlite.read", "Отсутствует прежняя дата акции", "Запоздавшая реакция на продление акции", 1),
    "31": ("sqlite.read", "Отсутствует прежнее количество в упаковке", "Неверное сравнение стоимости за единицу", 2),
    "36": ("llm.attempt", "Ожидается 12.10 превращено в null", "Пропущено окно продаж при дефиците у конкурента", 2),
    "38": ("llm.attempt", "Дополнительно отмечено availability", "Проверка фактического наличия", 0),
    "42": ("sqlite.read", "Срок возврата 30 дней отсутствует в снимке", "Не замечено преимущество собственного срока возврата", 1),
    "47": ("sqlite.read", "Прежний бесплатный возврат отсутствует в снимке", "Опоздание с пересмотром условий возврата", 1),
    "75": ("llm.attempt", "Цена null вместо суммы вызвала тревогу", "Ручная проверка отсутствующего значения", 0),
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def load():
    data = {}
    for path in sorted(SOURCE.glob("*-kt4-live-*.json")):
        report = read(path)
        meta = report["metadata"]
        split, repeat = meta["split"], meta["repeat"]
        for method in ("baseline", "system"):
            for r in report[method]["examples"]:
                key = repeat, method, split, r["id"]
                if key in data or r["cost_usd"] is None or r.get("unknown_cost_attempts"):
                    raise ValueError(key)
                trace = read(SOURCE / "traces" / (r["trace_id"] + ".json"))
                if trace["outcome"] != r["status"] or trace["run_id"] != meta["run_id"]:
                    raise ValueError(r["trace_id"])
                data[key] = dict(r, method=method, split=split, repeat=repeat,
                                 escalated=trace["escalated"], state=trace.get("state_action"))
    expected = {(i, m, split, row["id"]): row["expected_status"]
                for i in range(1, 4) for m in ("baseline", "system")
                for split in ("regression", "holdout")
                for row in map(json.loads, Path(f"tests/eval/kt4_{split}.jsonl").read_text("utf8").splitlines())}
    if expected != {key: row["expected_status"] for key, row in data.items()}:
        raise ValueError("KT4 pairing mismatch")
    return list(data.values())


def classify(row, alternate=False):
    positive = row["expected_status"] == "significant"
    if alternate and row["id"] in ("20", "23", "25"):
        positive = row["id"] == "20"
    alert = row["status"] == "significant"
    return ("T" if alert == positive else "F") + ("P" if alert else "N")


def errors(data):
    for row in data:
        kind = classify(row)
        if kind == "TP" and row["field_exact_match"] is False:
            kind = "TP_fields"
        elif kind not in ("FP", "FN"):
            continue
        if row["method"] == "baseline":
            step, evidence, impact, weight = "html_diff", "Различие HTML", "Проверка лишнего сигнала", 0
        else:
            step, evidence, impact, weight = CASES[row["id"]]
        yield {**{k: row[k] for k in ("method", "repeat", "split", "id", "expected_status",
                                       "status", "trace_id", "escalated", "state")},
               "kind": kind, "expected_fields": "|".join(row["expected_fields"]),
               "fields": "|".join(row["fields"]), "step": step, "observation": evidence,
               "confidence": "disputed_label" if row["id"] in ("20", "23", "25") else "trace",
               "possible_effect": impact, "scenario_fn_weight": weight if kind == "FN" else None}


def thresholds(data):
    for repeat in range(1, 4):
        for alternate in (False, True):
            b, s = [Counter(classify(r, alternate) for r in data
                            if r["repeat"] == repeat and r["method"] == m)
                    for m in ("baseline", "system")]
            delta_fn = s["FN"] - b["FN"]
            yield dict(repeat=repeat, labels="alternate" if alternate else "frozen",
                       baseline_fp=b["FP"], baseline_fn=b["FN"], system_fp=s["FP"],
                       system_fn=s["FN"], break_even_fn_fp=(b["FP"] - s["FP"]) / delta_fn
                       if delta_fn > 0 else None)


def assumptions():
    for name, loss, minutes in (("low", 5, 1), ("middle", 50, 1.5), ("high", 500, 2)):
        for fx in (80, 100, 120):
            for mix, positive, invalid in (("kt4", 50/104, 19/104), ("rare", .02, .01),
                                           ("frequent", .10, .05)):
                yield dict(level=name, mix=mix, significant_share=positive, error_share=invalid,
                           rub_per_usd=fx, pages=200, days=30, rub_per_hour=500,
                           manual_min=minutes, signal_min=.5, review_min=1.5, audit_min=1,
                           audit_share=.05, infra_rub_day=20, fp_residual_rub=2,
                           fn_base_rub=loss)


def compare(rows, a):
    """Reweight by historical ground truth. No presumed savings from correcting FN."""
    counts = Counter(r["expected_status"] for r in rows)
    shares = {"significant": a["significant_share"], "error": a["error_share"],
              "insignificant": 1 - a["significant_share"] - a["error_share"]}
    totals = Counter()
    for r in rows:
        label = r["expected_status"]
        n = a["pages"] * shares[label] / counts[label]
        totals["api_rub"] += r["cost_usd"] * a["rub_per_usd"] * n
        if r["status"] == "significant":
            totals["signals"] += n
        elif r["escalated"]:
            totals["reviews"] += n
        else:
            totals["audits"] += n * a["audit_share"]
        kind = classify(r)
        if kind == "FP":
            totals["fp_loss"] += n * a["fp_residual_rub"]
        if kind == "FN":
            totals["fn_loss"] += n * a["fn_base_rub"] * CASES[r["id"]][3]
    return totals


def sensitivity(data, scenarios):
    for a in scenarios:
        for repeat in range(1, 4):
            for method in ("manual", "baseline", "system"):
                manual = method == "manual"
                t = Counter() if manual else compare(
                    [r for r in data if r["repeat"] == repeat and r["method"] == method], a)
                minutes = a["manual_min"] * a["pages"] if manual else (
                    t["signals"] * a["signal_min"] + t["reviews"] * a["review_min"]
                    + t["audits"] * a["audit_min"])
                labor = minutes * a["rub_per_hour"] / 60
                operating = labor + t["api_rub"] + (0 if manual else a["infra_rub_day"])
                total = operating + t["fp_loss"] + t["fn_loss"]
                yield dict(level=a["level"], mix=a["mix"], rub_per_usd=a["rub_per_usd"],
                           repeat=repeat, method=method, minutes=minutes, labor_rub=labor,
                           api_rub=t["api_rub"], operating_rub=operating,
                           signals=None if manual else t["signals"], reviews=None if manual else t["reviews"],
                           audits=None if manual else t["audits"],
                           fp_loss=None if manual else t["fp_loss"], fn_loss=None if manual else t["fn_loss"],
                           rub_page=total/a["pages"], rub_day=total, rub_month=total*a["days"],
                           scope="labor_only" if manual else "modeled_with_residual_losses")


def state_check(data, out):
    """Replay the R2 availability miss in a fresh DB, then freeze input for a third day."""
    source = next(r for r in data if r["id"] == "36" and r["repeat"] == 2 and r["method"] == "system")
    f = read(SOURCE / "traces" / "fixtures" / (source["trace_id"] + ".json"))
    row = next(r for r in map(json.loads, Path("tests/eval/kt4_regression.jsonl").read_text("utf8").splitlines())
               if r["id"] == "36")
    before = CompetitorOffer.model_validate(f["previous_snapshot"])
    missed = AnalysisResult.model_validate_json(f["attempts"][-1]["content"])
    if before.availability != "in stock" or missed.current_snapshot.availability is not None:
        raise ValueError("Unexpected state for 36")
    steps = []
    with TemporaryDirectory() as tmp:
        db = Path(tmp) / "state.db"
        for day, (html, answer, expected) in enumerate([
            (row["previous_html"], AnalysisResult(status="initialized", current_snapshot=before,
                                                  changes=[], explanation="Начальный снимок"), None),
            (row["current_html"], missed, before),
            (row["current_html"], missed, missed.current_snapshot),
        ], 1):
            class Fixed:
                def analyze(self, request):
                    if request.previous_snapshot != expected:
                        raise ValueError("Unexpected previous snapshot")
                    return answer
            tid = uuid4().hex
            result = run_pipeline(row["url"], row["product_description"], row["significance_criteria"],
                                  fetcher=lambda url: html, analyzer_factory=Fixed, db_path=db,
                                  trace_context=dict(trace_id=tid, trace_dir=out/"traces",
                                                     mode="fixed", case_id="36", run_id=out.name))
            stored = get_latest_snapshot(row["url"], db_path=db)
            trace = read(out/"traces"/(tid+".json"))
            if stored != answer.current_snapshot or trace["state_action"] != "written":
                raise ValueError("Write not confirmed")
            steps.append(dict(day=day, trace_id=tid, status=result.status.value,
                              previous_available=expected.availability if expected else None,
                              previous_exists=expected is not None, stored_available=stored.availability,
                              state=trace["state_action"], escalated=trace["escalated"]))
    return dict(source_trace=source["trace_id"], fixed_responses=True, steps=steps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    args = parser.parse_args()
    if Path(args.run_id).name != args.run_id or args.run_id in ("", ".."):
        parser.error("Expected single run ID")
    out = OUT / args.run_id
    out.mkdir(parents=True, exist_ok=False)
    data = load()
    scenarios = list(assumptions())
    save_csv(out/"errors.csv", list(errors(data)))
    save_csv(out/"thresholds.csv", list(thresholds(data)))
    save_csv(out/"assumptions.csv", scenarios)
    save_csv(out/"sensitivity.csv", list(sensitivity(data, scenarios)))
    (out/"state.json").write_text(json.dumps(state_check(data, out), indent=2), encoding="utf8")
    print(out)


if __name__ == "__main__":
    main()
