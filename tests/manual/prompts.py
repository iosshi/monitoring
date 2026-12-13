from src.extraction.schemas import AnalysisRequest
from src.extraction.prompts import SYSTEM_PROMPT, build_user_prompt
from src.ingestion.fetcher import fetch_page
from src.extraction.parser import parse_page


def main():
    url = "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html"

    parsed_data = parse_page(fetch_page(url))

    request = AnalysisRequest(
        source_url=url,
        product_description="Книга A Light in the Attic",
        page_title=parsed_data["title"],
        page_text=parsed_data["text"],
        previous_snapshot=None,
        significance_criteria=[
            "Изменение цены минимум на 100 рублей или 5%",
            "Изменение наличия товара",
            "Появление или исчезновение акции",
        ],
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_prompt(request)},
    ]

    for message in messages:
        print(f"\n--- {message['role'].upper()} ---")
        print(message["content"][:1500])


if __name__ == "__main__":
    main()
