"""Web search wrapper delegating to verified Brave/Edge browser automation."""

from __future__ import annotations

from automation.browser_control import BrowserActionResult, BrowserController


class WebSearchTool:
    """Provides verified web search results without fabricating URLs or snippets."""

    def __init__(self, browser_controller: BrowserController) -> None:
        self.browser = browser_controller

    def search(self, query: str, browser: str = "") -> BrowserActionResult:
        return self.browser.search_web(query=query, browser=browser, open_in_visible_browser=True)
