"""Authoring source for the synthetic KT4 holdout, frozen before model evaluation."""
from decimal import Decimal
from html import escape
from pathlib import Path
import json
from bs4 import BeautifulSoup

OUT = Path(__file__).parent
# ID, catalog name, old price, changed field, new value. The catalog and
# its three HTML layouts were authored for KT4 without using model outputs.
CATALOG = [
    ("h01", "Метроном Ария", 6000, "price", 6299),
    ("h02", "Сушилка Иней", 8000, "price", 8400),
    ("h03", "Гончарный круг Лира", 4000, "price", 3799),
    ("h04", "Термограф Омега", 12500, "price", 11876),
    ("h05", "Дальномер Тропа", 2500, "price", 2375),
    ("h06", "Этюдник Рассвет", 5000, "price", 5251),
    ("h07", "Кофемолка Янтарь", 8900, "availability", "Нет на складе"),
    ("h08", "Увлажнитель Мята", 3200, "delivery_conditions", "Курьер за 490 рублей"),
    ("h09", "Микрофон Волна", 4100, "warranty_conditions", "Гарантия 36 месяцев"),
    ("h10", "Швейная лапка Ирис", 990, "payment_conditions", "Оплата только переводом"),
    ("h11", "Фильтр Бриз", 1190, "discount", "Скидка 12% по карте магазина"),
    ("h12", "Штатив Кедр", 5400, "delivery_conditions", "Самовывоз через пять дней"),
    ("h13", "Набор пастели Лазурь", 1600, "banner", "Вышел новый каталог"),
    ("h14", "Фонарь Вектор", 3700, "banner", "Читайте интервью с мастером"),
    ("h15", "Кувшин Роса", 2800, "banner", "Фотоконкурс открыт"),
    ("h16", "Камертон Альт", 900, "class", "autumn"),
    ("h17", "Пюпитр Нота", 1850, "class", "night"),
    ("h18", "Ролик Охра", 1240, "unchanged", None),
    ("h19", "Ракетка Липа", 3200, "invalid", ""),
    ("h20", "Флейта Лад", 8500, "invalid", "<title>Access denied</title><p>Request blocked</p>"),
    ("h21", "Лампа Факел", 7600, "invalid", "<main>Please enable JavaScript</main>"),
    ("h22", "Угольник Грань", 1480, "invalid", "<p>Прилавок закрыт</p>"),
    ("h23", "Колокол Звон", 1000, "price", 960),
    ("h24", "Холст Белила", 2000, "price", 2110),
]
LABEL = dict(price="Цена", availability="Наличие", delivery_conditions="Доставка",
             warranty_conditions="Гарантия", payment_conditions="Оплата", discount="Скидка")
CRITERIA = ["Изменение цены на 5% и более считается значимым",
            "Изменение наличия и условий продажи считается значимым"]


def render(name, offer, layout, banner, css):
    formats = [
        '<dt>{label}</dt><dd data-field="{field}">{value}</dd>',
        '<tr><th>{label}</th><td data-field="{field}">{value}</td></tr>',
        '<li>{label}: <b data-field="{field}">{value}</b></li>',
    ]
    values = "".join(formats[layout].format(label=LABEL[key], field=key, value=escape(value))
                     for key, value in offer.items())
    container = ["dl", "table", "ul"][layout]
    return (f'<!doctype html><html><head><title>{name}</title></head><body class="{css}">'
            f'<article><h1>{name}</h1><p>Информация об этом артикуле из действующего каталога мастерской.</p>'
            f'<{container}>{values}</{container}></article><aside>{banner}</aside></body></html>')


def make_rows():
    rows = []
    for index, (case_id, name, price, field, new) in enumerate(CATALOG):
        layout = index % 3
        url = f"https://mastercatalog.test/collection/{case_id}"
        offer = dict(price=f"{price} RUB", availability="В наличии", delivery_conditions="Самовывоз завтра",
                     warranty_conditions="Гарантия 12 месяцев", payment_conditions="Оплата картой",
                     discount="Без скидки")
        banner, css = "Новости мастерской", "spring"
        previous = render(name, offer, layout, banner, css)
        # Independently decode the actual before-page to construct the history.
        soup = BeautifulSoup(previous, "html.parser")
        history = {el["data-field"]: el.get_text(strip=True) for el in soup.select("[data-field]")}
        old_price, currency = history.pop("price").split()
        history.update(price=int(old_price), currency=currency, product_name=soup.h1.get_text(), source_url=url)
        fields = [field] if field in offer else []
        meaningful = bool(fields)
        if field == "price":
            meaningful = abs(Decimal(new) - price) / price >= Decimal(".05")
        if field in offer:
            offer[field] = f"{new} RUB" if field == "price" else new
        current = (new if field == "invalid" else render(name, offer, layout,
                   new if field == "banner" else banner, new if field == "class" else css))
        status = "error" if field == "invalid" else ("significant" if meaningful else "insignificant")
        rows.append(dict(id=case_id, url=url, product_description=name, split="holdout",
                         significance_criteria=CRITERIA, previous_html=previous, current_html=current,
                         previous_snapshot=history, expected_status=status, expected_fields=fields,
                         template=["definition-list", "spec-table", "spec-list"][layout],
                         source_expected=status, note=field))
    return rows


if __name__ == "__main__":
    path = OUT / "kt4_holdout.jsonl"
    path.write_bytes(("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in make_rows())).encode())
