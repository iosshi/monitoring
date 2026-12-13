def fetch_page(url: str, *, timeout_seconds: float = 60) -> str:
    from src.ingestion.browser_fetcher import fetch_page_browser
    return fetch_page_browser(url, timeout_seconds=timeout_seconds)
