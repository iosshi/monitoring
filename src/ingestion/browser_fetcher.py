import time

from src.observability.trace import BudgetError, active


def fetch_page_browser(url: str, *, timeout_seconds: float = 60, channel=None,
                       navigation_ms: int = 30000) -> str:
    from playwright.sync_api import sync_playwright

    deadline = time.perf_counter() + timeout_seconds

    def remaining_ms():
        remaining = int(1000 * (deadline - time.perf_counter()))
        if remaining <= 0:
            raise BudgetError("product deadline exhausted while fetching")
        return remaining

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, timeout=remaining_ms(),
                                    **({"channel": channel} if channel else {}))
        try:
            trace = active.get()
            metadata = {}
            if trace and trace.data["mode"] == "defense":
                metadata = trace.data["spans"][-1]["outputs"]
                metadata.update(browser=browser.version, channel=channel or "chromium")
            page = browser.new_page()
            page.set_default_timeout(remaining_ms())
            metadata["navigation_ms"] = min(navigation_ms, remaining_ms())
            response = page.goto(url, wait_until="domcontentloaded", timeout=metadata["navigation_ms"])
            metadata["http_status"] = response.status if response else None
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
