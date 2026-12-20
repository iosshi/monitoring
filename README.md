# Мониторинг цен и условий конкурентов

Версия 1.1. [Дизайн-док](docs/design_doc/design_doc.md) · [Результаты экспериментов](docs/defense/evidence.md) · [Проверка версий](docs/defense/reference.md)

В рабочем отчёте поле error относится к обработке товара. Отдельное поле trace_error появляется при сбое завершения или сохранения телеметрии. Сигнал остаётся в отчёте. Статус uncertain требует проверки и не обновляет снимок. Счётчик successful включает uncertain, поэтому для оценки записей используйте state_action в доступных трейсах.

## Проверка комплекта

Запускать команды из каталога с main.py. Для автономной проверки достаточно Python и установленных зависимостей. Рабочая БД создаётся при первом обычном обходе. Для сверки КТ 4 используются сохранённые фикстуры и отдельные временные БД. В комплекте есть итоговые отчёты и агрегаты анкет. Исходные ответы участников не распространяются. В файле задания курса ссылки на список тем и шаблоны ведут в структуру репозитория курса, его внешние материалы сюда не входят.

## Онлайн-защита 21 декабря

[Состояние проверок](docs/defense/evidence.md) · [Панель показа](runs/defense/dashboard.html) · [Речь для двоих](docs/defense/talk.md) · [Демо](docs/defense/demo.md) · [Вопросы](docs/defense/qa.md)

Для повторения проверки на Windows с Python 3.12 используйте зафиксированное окружение. Команды запускаются рядом с `main.py`. Панель открывается локально, переключение стрелками или цифрами 1–8. Клавиша F11 включает полноэкранный режим браузера.

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-defense.txt
& $py -m unittest discover -s tests -q
& $py -m src.evaluation.prepare_eval --verify
& $py -m src.evaluation.defense_check
& $py -m src.evaluation.scenario_harness --output-dir runs/defense/scenarios
& $py -m src.evaluation.defense_demo
```

Если окружение КТ 4 уже есть, начните с `$py = '.\.venv-kt4\Scripts\python.exe'` и проверки тестов. Не переустанавливайте его. Демо и сверка не требуют доступа к Groq. Новые результаты сохраняются в `runs/defense/`. Для человеческой оценки сначала прочитайте [протокол](docs/defense/review_protocol.md), разборы ошибок откройте после фиксации ответов. [Сетевые серии](docs/defense/latency.md) запускаются отдельно. Далее приведены исходные инструкции КТ 4, включая команды с записью в каталог КТ 4.

## Прототип КТ 4

Сервис сравнивает страницу товара с последним подтверждённым снимком в SQLite. Категорийный менеджер получает отчёт с изменениями цены, наличия и условий предложения. Правила значимости задаются для каждого товара в [products.json](products.json). Требования, результаты экспериментов и ограничения приведены в [дизайн-доке](docs/design_doc/design_doc.md). Статус каждого требования и ссылки на доказательства собраны в [сверке КТ 4](docs/KT4_evidence.md).

## Установка

Выполняйте команды из каталога, в котором лежит `main.py`. Для PowerShell в чистом checkout создайте окружение и установите зависимости.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Для обхода внешних страниц дополнительно установите Chromium командой `python -m playwright install chromium`. Для обращения к модели задайте `GROQ_API_KEY` в переменной окружения или в локальном файле `.env`. Рабочий обход запускает `python main.py`. Он читает список товаров, печатает JSON-отчёт и записывает подтверждённые снимки в `data/monitoring.db`.

## Проверка без сети

```powershell
python -m unittest discover -s tests
python -m src.evaluation.prepare_eval --verify
python -m src.evaluation.scenario_harness
```

Первая команда запускает автоматические тесты. Ручные сетевые пробы вынесены в [tests/manual](tests/manual) и запускаются по отдельности, например `python -m tests.manual.browser`. Вторая команда сверяет замороженные данные с [манифестом](tests/eval/kt4_manifest.json). Третья прогоняет последовательности дней через рабочий пайплайн с временной SQLite и сохраняет результаты в [runs/kt4/scenarios](runs/kt4/scenarios).

## Дашборд и реплей

Откройте [готовый дашборд](runs/kt4/dashboard.html) или [снимок стартового экрана](runs/kt4/dashboard.png). При открытии выбран третий прогон модели на holdout. Три полных повтора на 80 регрессионных и 24 отложенных примерах дали 312 трейсов модели и 312 трейсов baseline. Ещё 18 трейсов относятся к шести офлайн-сценариям SQLite, 2 — к двухшаговому сценарию с Groq. Всего доступны 644 трейса. Выберите прогон, режим и ID товара, чтобы увидеть шаги.

```powershell
$live = "runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2"
$offlineScenario = "runs/kt4/scenarios/offline-741e676640044a6db216c50ebb6f1d4b"
$liveScenario = "runs/kt4/scenarios/live-768b72a941b44c7c87db8e4d2d5a6d3d"
$reports = @(Get-ChildItem "$live/*-kt4-live-*.json" | ForEach-Object { "--report"; $_.FullName })
python -m src.evaluation.dashboard "$live/traces" "$offlineScenario/traces" "$liveScenario/traces" @reports --report "$offlineScenario/report.json" --report "$liveScenario/report.json" --reported-only --run 20261213T132642Z-kt4-live-holdout-r3-8fdbbbf7 --output runs/kt4/dashboard-local.html
Start-Process runs/kt4/dashboard-local.html
```

Команды ниже повторяют сохранённую обработку двух товаров из [живой приёмки](runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2/20261212T164335Z-pilot-regression-r1-045fcf6b.json) без API-ключа. Для товара 01 Groq обнаружил изменение цены. Обработка 13 завершилась при проверке страницы до вызова модели. Реплей сверяет статус, поля и состояние SQLite с исходным трейсом.

```powershell
$traces = "runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2/traces"
python -m src.observability.replay 420acac90ca44b0aa6311f4f3eea5fc0 --trace-dir $traces
python -m src.observability.replay 25673c57e8e54762966fb5a121a04cc3 --trace-dir $traces
```

## Полное сравнение

Все 80 примеров КТ 2 входили в сравнение промптов КТ 3. Они составляют регрессионный набор. Для КТ 4 отдельно зафиксирован новый holdout из 24 пар. Состав и происхождение пар описаны в [документации eval](tests/eval/README.md).

В приложенном эксперименте завершены все три запланированных повтора на каждом наборе. На всех 104 парах у модели 2–3 ложные тревоги и 5–8 пропусков за повтор. У baseline 53 ложные тревоги и 0 пропусков. [Результаты по повторам и срезам](runs/kt4/live/5c3d0d8d486c42c59cfdba2962470eb2/summary.json).

Для повторения baseline на фиксированных HTML запустите команды ниже. Числа по обоим наборам доступны в [сводке baseline](runs/kt4/baseline/summary.json).

```powershell
python -m src.evaluation.harness tests/eval/kt4_regression.jsonl --baseline-only --label regression
python -m src.evaluation.harness tests/eval/kt4_holdout.jsonl --baseline-only --label holdout
```

Для проверки модели с доступом к Groq выполните следующую команду.

```powershell
python -m src.evaluation.kt4_experiment
```

Сначала эксперимент проверяет два товара, наличие измеренного TTFT, длительность, usage, расчёт стоимости и офлайн-реплей. После успешной приёмки выполняет по три повтора на каждом наборе с той же конфигурацией и сохраняет отчёты, трейсы, сводку и HTML в отдельном каталоге под `runs/kt4/live`. Для одной сетевой приёмки добавьте `--pilot-only`. Сетевые задержки сайтов в этих замерах исключены, поскольку обе системы получают страницы с диска.

Двухдневный сценарий с реальными ответами Groq и повторным чтением SQLite проверен отдельно. [Отчёт сценария](runs/kt4/scenarios/live-768b72a941b44c7c87db8e4d2d5a6d3d/report.json)
