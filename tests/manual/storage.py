from src.pipeline import run_pipeline


def main():
    url = "https://books.toscrape.com/catalogue/tipping-the-velvet_999/index.html"

    result = run_pipeline(
        url=url,
        product_description="Книга Tipping the Velvet",
        significance_criteria=[
            "Снижение или увеличение цены минимум на 5% считается значимым",
            "Изменение наличия товара считается значимым",
        ],
    )

    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
