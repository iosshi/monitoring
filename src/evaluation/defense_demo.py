"""Offline demonstration of the pipeline with synthetic pages and temporary SQLite."""

import json
from html import escape
from pathlib import Path
from uuid import uuid4

from src.evaluation.scenario_harness import PRODUCT, SCENARIOS, URL, replay


def _render(report):
    cards = []
    for i, row in enumerate(report["outcomes"], 1):
        state = row["db_after"]
        price = escape(state["latest"]["price"])
        if row["status"] == "error":
            title = "Сайт недоступен"
            action = "Проверить источник. Новых данных о цене нет."
        elif row["status"] == "initialized":
            title = f"Первая цена · {price} ₽"
            action = "Снимок принят за точку отсчёта."
        else:
            change = next(c for c in row["changes"] if c["field"] == "price")
            old, new = change["old_value"], change["new_value"]
            delta = 100 * (float(new) / float(old) - 1)
            title = f"{escape(old)} → {escape(new)} ₽ ({delta:+.0f}%)"
            action = "Цена снизилась. Сравнить с собственным предложением."
        trace = row["trace_id"]
        cards.append(f"""<article class="{row['status']}">
          <small>ДЕНЬ {i} · {row['status']}</small>
          <h2>{title}</h2><p>{action}</p>
          <div>Последняя цена в базе <b>{price} ₽</b></div>
          <div>Снимков в SQLite <b>{state['rows']}</b></div>
          <div>Вызовов анализатора <b>{row['model_invocations']}</b></div>
          <footer>Старт прогона · {escape(row['started_at'])}<br>
          <a href="traces/{trace}.json">Трейс · {trace[:8]}</a></footer></article>""")
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Мониторинг · {escape(PRODUCT)}</title>
<style>
body{{background:#eff3f6;color:#162f42;font:17px/1.5 system-ui;margin:5vw auto;padding:0 4vw;max-width:1240px}}
main{{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));margin:32px 0}}
article{{background:white;padding:24px;border-radius:12px;border-top:5px solid #37699e;display:flex;flex-direction:column}}
.error{{border-color:#b56412}}.significant{{border-color:#00805d}}
small{{letter-spacing:1px;font-weight:700}} h1{{margin:5px 0}}h2{{font-size:23px;margin:20px 0 0}}
article p{{flex:1}}div{{display:flex;justify-content:space-between;border-top:1px solid #e4e8ef;padding:9px 0}}
footer{{font-size:14px;color:#475d70;margin-top:15px;overflow-wrap:anywhere}}a{{color:#125988}}
</style><small>ОТЧЁТ ПО ТОВАРУ · ПОРОГ ИЗМЕНЕНИЯ ЦЕНЫ 5%</small>
<h1>{escape(PRODUCT)}</h1>Источник · {escape(URL)}
<main>{''.join(cards)}</main>
<p>Автономная демонстрация. Три условных дня выполнены подряд.
HTML и ошибка HTTP 503 заданы сценарием. Анализатор работает по правилам без Groq.
Время указано в UTC.</p><a href="report.json">Полный отчёт и проверки состояния</a></html>"""


def run_demo(root=Path("runs/defense/demo")):
    run_id = uuid4().hex
    folder = root / run_id
    folder.mkdir(parents=True)
    scenario = next(s for s in SCENARIOS if s["id"] == "fetch_failure_mid_chain")
    report = replay(scenario, trace_dir=folder / "traces", run_id=run_id)
    report.update(run_id=run_id, source_url=URL, product=PRODUCT, adapter="fixture")
    for row in report["outcomes"]:
        path = folder / "traces" / (row["trace_id"] + ".json")
        trace = json.loads(path.read_text("utf-8"))
        row.update(started_at=trace["started_at"], escalated=trace["escalated"])
    (folder / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not report["passed"]:
        raise RuntimeError(f"Scenario failed, inspect {folder / 'report.json'}")
    page = folder / "index.html"
    page.write_text(_render(report), encoding="utf-8")
    return page


if __name__ == "__main__":
    print(run_demo())
