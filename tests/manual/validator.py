from src.ingestion.fetcher import fetch_page
from src.ingestion.page_validator import validate_page


def main():
    urls = [
        "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html",
        "https://quotes.toscrape.com/js/",
    ]

    for url in urls:
        html = fetch_page(url)
        valid, reason = validate_page(html)

        print(f"\nURL: {url}")
        print("Valid:", valid)
        print("Reason:", reason)


if __name__ == "__main__":
    main()
