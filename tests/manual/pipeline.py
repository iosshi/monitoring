from src.pipeline import run_pipeline


def main():
    result = run_pipeline(
        "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html",
        "A Light in the Attic",
        ["Alert when the price changes by at least 5% or availability changes."],
        persist=False,
    )
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
