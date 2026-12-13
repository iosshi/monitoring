import time

from src.observability.trace import BudgetError


def fetch_page_browser(url: str, *, timeout_seconds: float = 60) -> str:
    from playwright.sync_api import sync_playwright

    deadline = time.perf_counter() + timeout_seconds

    def remaining_ms():
        remaining = int(1000 * (deadline - time.perf_counter()))
        if remaining <= 0:
            raise BudgetError("product deadline exhausted while fetching")
        return remaining

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, timeout=remaining_ms())
        try:
            page = browser.new_page()
            page.set_default_timeout(remaining_ms())
            response = page.goto(url, wait_until="domcontentloaded", timeout=min(30000, remaining_ms()))
            if response and response.status >= 400:
                raise RuntimeError(f"Page returned HTTP {response.status}")
            page.wait_for_timeout(min(2000, remaining_ms()))
            remaining_ms()
            html = page.content()
            if not html.strip():
                raise RuntimeError("Empty page")
            return html
        finally:
            browser.close()
