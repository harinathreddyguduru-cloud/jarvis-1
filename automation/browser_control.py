"""Playwright-based browser automation for Brave Browser (preferred) and Microsoft Edge."""

from __future__ import annotations

import base64
import logging
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx
from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from config.settings import SettingsManager
from core.permissions import PermissionManager
from core.verification import verify_process_running

logger = logging.getLogger("jarvis.browser")

BRAVE_CANDIDATES = [
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
]

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str = ""
    date_hint: str = ""
    extracted_summary: str = ""


@dataclass
class BrowserActionResult:
    ok: bool
    browser: str
    final_url: str = ""
    title: str = ""
    content: str = ""
    hits: list[SearchHit] = field(default_factory=list)
    message: str = ""
    offline: bool = False


def detect_browsers(settings: SettingsManager | None = None) -> dict[str, str | None]:
    brave_cfg = settings.get("browser.brave_path") if settings else None
    edge_cfg = settings.get("browser.edge_path") if settings else None

    brave_path = next((p for p in [brave_cfg, *BRAVE_CANDIDATES] if p and Path(p).exists()), None)
    edge_path = next((p for p in [edge_cfg, *EDGE_CANDIDATES] if p and Path(p).exists()), None)
    return {"brave": brave_path, "edge": edge_path}


class BrowserController:
    """Controls Brave and Microsoft Edge via Playwright with safe fallbacks."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions

    def resolve_browser(self, requested: str = "") -> tuple[str, str | None]:
        detected = detect_browsers(self.settings)
        pref = (requested or self.settings.get("browser.preferred", "brave")).strip().lower()
        if "edge" in pref:
            if detected["edge"]:
                return "edge", detected["edge"]
            if detected["brave"]:
                return "brave", detected["brave"]
            return "edge", None
        if detected["brave"]:
            return "brave", detected["brave"]
        if detected["edge"]:
            return "edge", detected["edge"]
        return "brave", None

    @staticmethod
    def check_internet() -> bool:
        try:
            with httpx.Client(timeout=4.0) as client:
                resp = client.head("https://duckduckgo.com", follow_redirects=True)
                return resp.status_code < 500
        except httpx.HTTPError:
            return False

    def open_url(self, url: str = "", browser: str = "") -> BrowserActionResult:
        b_name, b_path = self.resolve_browser(browser)
        if not b_path:
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                message=f"Neither Brave nor Edge executable was found on this system.",
            )

        target_url = url.strip()
        if target_url and not target_url.startswith(("http://", "https://")):
            target_url = "https://" + target_url

        if target_url and not self.check_internet():
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                final_url=target_url,
                offline=True,
                message="Internet connection appears unavailable. Cannot reach external websites right now.",
            )

        decision = self.permissions.check_and_confirm(
            "browser_navigate",
            f"Open {b_name.title()} browser" + (f" at {target_url}" if target_url else ""),
            details={"browser": b_name, "url": target_url},
        )
        if not decision.approved:
            return BrowserActionResult(ok=False, browser=b_name, message=decision.reason)

        # Launch actual visible Brave/Edge window for the user
        args = [b_path]
        if target_url:
            args.append(target_url)
        try:
            proc = subprocess.Popen(args, shell=False)
            time.sleep(1.2)
            proc_name = "brave.exe" if b_name == "brave" else "msedge.exe"
            ver = verify_process_running([proc_name], pid=proc.pid)
            return BrowserActionResult(
                ok=ver.ok,
                browser=b_name,
                final_url=target_url,
                message=ver.message if ver.ok else f"Launched {b_name}, process check inconclusive.",
            )
        except Exception as exc:
            return BrowserActionResult(ok=False, browser=b_name, message=f"Failed to launch {b_name}: {exc}")

    def read_page(self, url: str, browser: str = "") -> BrowserActionResult:
        b_name, b_path = self.resolve_browser(browser)
        if not b_path:
            return BrowserActionResult(ok=False, browser=b_name, message="No supported browser found.")
        if not self.check_internet():
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                offline=True,
                message="Internet connection is unavailable.",
            )

        target_url = url if url.startswith(("http://", "https://")) else f"https://{url}"
        timeout_ms = int(self.settings.get("browser.navigation_timeout_ms", 25000))
        headless = bool(self.settings.get("browser.headless", False))

        try:
            with sync_playwright() as p:
                launch_kwargs: dict[str, Any] = {
                    "executable_path": b_path,
                    "headless": headless,
                    "args": ["--disable-blink-features=AutomationControlled"],
                }
                browser_inst = p.chromium.launch(**launch_kwargs)
                context = browser_inst.new_context(viewport={"width": 1280, "height": 800})
                page = context.new_page()
                page.set_default_timeout(timeout_ms)
                page.goto(target_url, wait_until="domcontentloaded")
                page.wait_for_timeout(1200)
                final_url = page.url
                title = page.title()
                html = page.content()
                browser_inst.close()

            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
            return BrowserActionResult(
                ok=True,
                browser=b_name,
                final_url=final_url,
                title=title,
                content=text[:6000],
                message=f"Read page '{title}' ({final_url}) via {b_name.title()}.",
            )
        except PlaywrightError as exc:
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                final_url=target_url,
                message=f"Browser failed to load {target_url}: {exc}",
            )

    def search_web(
        self,
        query: str,
        browser: str = "",
        max_results: int = 5,
        open_in_visible_browser: bool = True,
    ) -> BrowserActionResult:
        b_name, b_path = self.resolve_browser(browser)
        if not b_path:
            return BrowserActionResult(ok=False, browser=b_name, message="No supported browser found.")

        if not self.check_internet():
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                offline=True,
                message="Internet connection is unavailable. I can help with offline tasks instead.",
            )

        search_url = f"https://www.bing.com/search?q={quote_plus(query)}"
        visible_search_url = f"https://search.brave.com/search?q={quote_plus(query)}" if b_name == "brave" else search_url

        if open_in_visible_browser:
            try:
                subprocess.Popen([b_path, visible_search_url], shell=False)
            except Exception as exc:
                logger.warning("Could not open visible browser tab: %s", exc)

        hits: list[SearchHit] = []
        try:
            with sync_playwright() as p:
                browser_inst = p.chromium.launch(executable_path=b_path, headless=True)
                context = browser_inst.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    )
                )
                page = context.new_page()
                page.set_default_timeout(int(self.settings.get("browser.navigation_timeout_ms", 25000)))
                page.goto(search_url, wait_until="domcontentloaded")
                page.wait_for_timeout(800)
                html = page.content()

                soup = BeautifulSoup(html, "html.parser")
                for res in soup.select("li.b_algo")[:max_results]:
                    a = res.select_one("h2 a")
                    snip = res.select_one(".b_caption p")
                    if a and a.get("href"):
                        raw_href = str(a.get("href"))
                        clean_url = self._decode_bing_url(raw_href)
                        hits.append(
                            SearchHit(
                                title=a.get_text(strip=True),
                                url=clean_url,
                                snippet=snip.get_text(" ", strip=True) if snip else "",
                            )
                        )

                # Read top 2 pages to gather verified content and dates
                for hit in hits[:2]:
                    try:
                        p2 = context.new_page()
                        p2.set_default_timeout(12000)
                        p2.goto(hit.url, wait_until="domcontentloaded")
                        s2 = BeautifulSoup(p2.content(), "html.parser")
                        for t in s2(["script", "style", "noscript"]):
                            t.decompose()
                        body = " ".join(s2.get_text(" ").split())
                        hit.extracted_summary = body[:1200]
                        time_el = s2.find("time")
                        if time_el:
                            hit.date_hint = time_el.get_text(strip=True)
                        p2.close()
                    except Exception:
                        pass

                browser_inst.close()
        except PlaywrightError as exc:
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                final_url=visible_search_url,
                message=f"Browser search error in {b_name}: {exc}",
            )

        if not hits:
            return BrowserActionResult(
                ok=False,
                browser=b_name,
                final_url=visible_search_url,
                message=f"Opened {b_name.title()} search for '{query}', but no extractable organic results were returned.",
            )

        lines = []
        for idx, h in enumerate(hits, 1):
            date_part = f" [{h.date_hint}]" if h.date_hint else ""
            lines.append(f"{idx}. {h.title}{date_part}\n   URL: {h.url}\n   Snippet: {h.snippet}")
        return BrowserActionResult(
            ok=True,
            browser=b_name,
            final_url=visible_search_url,
            title=f"Search: {query}",
            content="\n".join(lines),
            hits=hits,
            message=f"Searched '{query}' in {b_name.title()} and verified {len(hits)} results.",
        )

    @staticmethod
    def _decode_bing_url(raw_href: str) -> str:
        try:
            parsed = urlparse(raw_href)
            if "bing.com" in parsed.netloc and parsed.path.startswith("/ck/a"):
                u_vals = parse_qs(parsed.query).get("u", [])
                if u_vals and u_vals[0].startswith("a1"):
                    b64 = u_vals[0][2:]
                    b64 += "=" * (-len(b64) % 4)
                    decoded = base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
                    if decoded.startswith(("http://", "https://")):
                        return decoded
        except Exception:
            pass
        return raw_href
