"use strict";
const {traces, links, timings, run: initialRun, expected} = JSON.parse(document.getElementById("data").textContent);
const byId = id => document.getElementById(id);
const missing = "—";
const number = (value, digits = 2) => Number.isFinite(value)
    ? value.toLocaleString("ru-RU", {maximumFractionDigits: digits}) : missing;
const ratio = (part, total) => total ? number(100 * part / total, 1) + "% (" + part + "/" + total + ")" : missing + " (0/0)";
const sum = values => values.reduce((total, value) => total + value, 0);
const valuesOf = values => [...new Set(values)].sort();
function quantile(values, fraction) {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    const position = (sorted.length - 1) * fraction;
    const low = Math.floor(position);
    return sorted[low] + (position - low) * (sorted[Math.ceil(position)] - sorted[low]);
}
function make(tag, text, className) {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    return element;
}
const note = value => make("p", value, "meta");
function table(headings, rows) {
    const element = make("table");
    const header = element.createTHead().insertRow();
    for (const heading of headings) header.append(make("th", heading));
    const body = element.createTBody();
    for (const values of rows) {
        const row = body.insertRow();
        for (const value of values) {
            const cell = row.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value ?? missing;
        }
    }
    return element;
}
const runOf = trace => String(trace.run_id || trace.batch_id || "(без идентификатора прогона)");
const definitions = [
    ["run", "Прогон", runOf],
    ["repeat", "Повтор", trace => trace.repeat],
    ["split", "Выборка", trace => trace.split],
    ["mode", "Режим", trace => trace.mode],
    ["outcome", "Исход", trace => trace.outcome]
];
const selects = {};
const selection = (trace, extract) => String(extract(trace) ?? "(не задано)");
function setOptions(select, values, allowAll, preferred) {
    select.replaceChildren();
    if (allowAll) select.add(new Option("Все", ""));
    for (const value of values) select.add(new Option(value, value));
    if (values.includes(preferred)) select.value = preferred;
}
function initializeFilters() {
    for (const [key, title, extract] of definitions) {
        const label = make("label", title);
        const select = make("select");
        selects[key] = select;
        label.append(select);
        byId("filters").append(label);
        if (key === "run") setOptions(select, valuesOf(traces.map(extract)), false, initialRun);
        select.addEventListener("change", () => {
            if (key === "run") updateOptions();
            render();
        });
    }
    updateOptions();
}
function updateOptions() {
    const run = traces.filter(t => runOf(t) === selects.run.value);
    for (const [key, , extract] of definitions.slice(1)) {
        const values = valuesOf(run.map(t => selection(t, extract)));
        setOptions(selects[key], values, key !== "mode", key === "mode" ? "eval" : "");
    }
}
const selected = () => traces.filter(trace => definitions.every(([key, , extract]) =>
    !selects[key].value || selection(trace, extract) === selects[key].value));
const activeSteps = trace => trace.spans.filter(s => s.status !== "skipped");

function showLatency(items, attempts) {
    const ttft = attempts.map(s => s.outputs.ttft_ms).filter(Number.isFinite);
    const e2e = items.map(t => t.duration_ms).filter(Number.isFinite);
    const durations = (name, values, total) => [name, number(quantile(values, 0.5)), number(quantile(values, 0.95)), values.length + "/" + total];
    const timing = timings[selects.run.value];
    const wall = timing ? number(timing.seconds, 2) + " с (" + timing.file + ")" : "не зарегистрировано";
    byId("latency").replaceChildren(table(["Интервал", "P50, мс", "P95, мс", "Покрытие"], [
        durations("TTFT · попытка LLM", ttft, attempts.length),
        durations("E2E · товар", e2e, items.length)
    ]), note("Товары быстрее 60 с — " + ratio(e2e.filter(v => v < 60000).length, e2e.length)),
    note("TTFT — первый непустой фрагмент. E2E включает повторные попытки и ожидание внутри товара. Квантили рассчитаны линейной интерполяцией."),
    note("Время всего прогона с паузами, без фильтров — " + wall + "."));
}
function showCost(items, attempts) {
    const measured = attempts.filter(s => Number.isFinite(s.outputs.cost_usd));
    const cost = sum(measured.map(s => s.outputs.cost_usd));
    const withUsage = attempts.filter(s => Number.isFinite(s.outputs.prompt_tokens) && Number.isFinite(s.outputs.completion_tokens));
    const total = field => sum(withUsage.map(s => s.outputs[field]));
    const cache = withUsage.filter(s => Number.isFinite(s.outputs.cached_tokens));
    const complete = items.length > 0 && measured.length === attempts.length;
    const pricing = valuesOf(attempts.filter(s => s.inputs.pricing).map(s => JSON.stringify(s.inputs.pricing)));
    const rates = make("details");
    rates.append(make("summary", "Модель и тариф"), make("pre", pricing.length ? pricing.map(v => JSON.stringify(JSON.parse(v), null, 2)).join("\n") : missing));
    byId("cost").replaceChildren(make("div", (complete ? number(cost / items.length, 8) : missing) + " USD / товар", "stat"),
        note("Сумма известных стоимостей — " + number(cost, 8) + " USD. Попыток без оценки — " + (attempts.length - measured.length) + "/" + attempts.length + ". В знаменателе все товары, включая отказ до модели."),
        note("Токены при известном usage (" + withUsage.length + "/" + attempts.length + " попыток): вход " + total("prompt_tokens") + ", выход " + total("completion_tokens") + ". Кешированные на входе — " + (cache.length ? sum(cache.map(s => s.outputs.cached_tokens)) : missing) + " (" + cache.length + "/" + attempts.length + ")."),
        note("Фактические списания аккаунта в трейсах отсутствуют."), rates);
}
function showRoutes(items, allSpans) {
    const failed = items.filter(t => t.outcome === "error");
    const escalated = items.filter(t => t.escalated);
    byId("routes").replaceChildren(table(["Маршрут", "Доля товаров"], [
        ["Технический отказ", ratio(failed.length, items.length)],
        ["Ручная проверка", ratio(escalated.length, items.length)],
        ["Оба маршрута", ratio(failed.filter(t => t.escalated).length, items.length)]
    ]), note("Ручная проверка учитывается по полю escalated в итоговом трейсе."));
    const tools = allSpans.filter(s => s.kind === "tool");
    const rows = valuesOf(tools.map(s => s.name)).map(name => {
        const calls = tools.filter(s => s.name === name);
        return [name, ratio(calls.filter(s => s.status === "error").length, calls.length)];
    });
    byId("tools").replaceChildren(table(["Инструмент", "Ошибки / вызовы"], rows),
        note("Каждая выполненная попытка инструмента входит в знаменатель один раз. Пропущенные шаги исключены."));
}
function showSteps(items) {
    const counts = items.map(t => activeSteps(t).length);
    const distribution = new Map();
    for (const count of counts) distribution.set(count, 1 + (distribution.get(count) || 0));
    const bins = [...distribution.entries()].sort(([a], [b]) => a - b);
    const chart = make("div", null, "dist");
    for (const [steps, frequency] of bins) {
        const bar = make("span");
        bar.style.height = (100 * frequency / Math.max(...distribution.values())) + "%";
        bar.title = steps + " шагов · " + frequency + " товаров";
        chart.append(bar);
    }
    byId("steps").replaceChildren(make("div", "Среднее " + number(sum(counts) / counts.length) + " · P95 " + number(quantile(counts, .95)), "stat"),
        chart, note("Шаги → число товаров: " + (bins.map(([steps, n]) => steps + " → " + n).join(" · ") || missing)),
        note("Шаг — выполненный дочерний span. Повтор LLM и его валидация считаются отдельно."));
}
function showState(spans) {
    const reads = spans.filter(s => s.name === "sqlite.read" && s.outputs.source === "sqlite" && s.status === "ok");
    const writes = spans.filter(s => s.name === "sqlite.write" && s.outputs.written);
    const known = writes.filter(s => Number.isFinite(s.outputs.rows_pruned));
    const removed = sum(known.map(s => s.outputs.rows_pruned));
    const rows = writes.map(s => s.outputs.rows_after).filter(Number.isFinite);
    byId("state").replaceChildren(table(["Показатель", "Значение"], [
        ["Чтения с найденным снимком", ratio(reads.filter(s => s.outputs.hit).length, reads.length)],
        ["Сохранено снимков", writes.length], ["Удалено при очистке", known.length === writes.length ? removed : missing],
        ["Прирост в наблюдаемых операциях", known.length === writes.length ? writes.length - removed : missing],
        ["Снимков после записи, мин–макс", rows.length ? number(Math.min(...rows)) + "–" + number(Math.max(...rows)) : missing]
    ]), note("Фикстуры исключены из чтений SQLite. Прирост равен числу записей за вычетом удалений в выбранных трейсах."));
}
function openTrace(trace) {
    const link = make("a", "Открыть JSON");
    link.href = links[trace.trace_id];
    const body = byId("detail-body");
    body.replaceChildren(note(trace.trace_id), link, note([trace.case_id, trace.outcome, number(trace.duration_ms) + " мс"].join(" · ")));
    for (const span of trace.spans) {
        const details = make("details");
        details.append(make("summary", span.name + " · " + span.status + " · " + number(span.duration_ms) + " мс"),
            make("pre", JSON.stringify({inputs: span.inputs, outputs: span.outputs}, null, 2)));
        body.append(details);
    }
    if (!byId("detail").open) byId("detail").showModal();
}
function showList(items) {
    const search = byId("trace-search").value.trim().toLowerCase();
    const matching = items.filter(t => [t.trace_id, t.case_id].some(v => String(v).toLowerCase().includes(search)));
    const rows = matching.map(t => {
        const button = make("button", t.trace_id, "link");
        button.addEventListener("click", () => openTrace(t));
        return [t.case_id, button, expected?.[t.trace_id] ?? missing, t.outcome, activeSteps(t).length, number(t.duration_ms)];
    });
    byId("list").replaceChildren(table(["Товар", "Trace ID", "Ожидание", "Исход", "Шаги", "E2E, мс"], rows));
}
function render() {
    const items = selected();
    const spans = items.flatMap(activeSteps);
    const attempts = spans.filter(s => s.name === "llm.attempt");
    byId("scope").textContent = "Товаров: " + items.length + " · попыток LLM: " + attempts.length + " · режим: " + (valuesOf(items.map(t => t.mode)).join(", ") || missing) + ".";
    showLatency(items, attempts);
    showCost(items, attempts);
    showRoutes(items, spans);
    showSteps(items);
    showState(spans);
    showList(items);
}
initializeFilters();
render();
byId("trace-search").addEventListener("input", () => showList(selected()));
byId("close").addEventListener("click", () => byId("detail").close());
const deepLink = traces.find(t => t.trace_id === location.hash.slice(1));
if (deepLink) {
    selects.run.value = runOf(deepLink);
    updateOptions();
    selects.mode.value = deepLink.mode;
    render();
    openTrace(deepLink);
}
