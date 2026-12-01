"""Session-aware Brave & Microsoft Edge browser automation with live OS observation and tab reuse."""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx
import psutil
import win32clipboard
import win32con
import win32gui
import win32process
from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from automation.keyboard_mouse import press_hotkey, send_hotkey_str, type_text
from automation.uia_controller import UIAutomationController
from automation.windows_control import list_visible_windows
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

SITE_SEARCH_PATTERNS: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "github": "https://github.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "amazon": "https://www.amazon.in/s?k={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "google": "https://www.google.com/search?q={q}",
    "brave": "https://search.brave.com/search?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
}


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
    reused: bool = False
    site: str = ""


def detect_browsers(settings: SettingsManager | None = None) -> dict[str, str | None]:
    brave_cfg = settings.get("browser.brave_path") if settings else None
    edge_cfg = settings.get("browser.edge_path") if settings else None

    brave_path = next((p for p in [brave_cfg, *BRAVE_CANDIDATES] if p and Path(p).exists()), None)
    edge_path = next((p for p in [edge_cfg, *EDGE_CANDIDATES] if p and Path(p).exists()), None)
    return {"brave": brave_path, "edge": edge_path}


def _infer_site_from_url_or_title(url: str, title: str) -> str:
    low_u = (url or "").lower()
    low_t = (title or "").lower()
    if "youtube.com" in low_u or "youtu.be" in low_u or "- youtube" in low_t or low_t.endswith("youtube"):
        return "youtube"
    if "github.com" in low_u or "github" in low_t:
        return "github"
    if "wikipedia.org" in low_u or "wikipedia" in low_t:
        return "wikipedia"
    if "google." in low_u or "google search" in low_t:
        return "google"
    if "search.brave.com" in low_u or "brave search" in low_t:
        return "brave"
    if "bing.com" in low_u:
        return "bing"
    if "amazon." in low_u:
        return "amazon"
    if "reddit.com" in low_u:
        return "reddit"
    if low_u.startswith(("http://", "https://")):
        return urlparse(low_u).netloc.removeprefix("www.")
    return ""


class BrowserController:
    """Session-aware Brave & Edge controller that inspects live windows/tabs and reuses open sessions."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions
        self.uia = UIAutomationController()

        # Live session state
        self.active_browser: str = ""
        self.active_hwnd: int = 0
        self.active_title: str = ""
        self.active_url: str = ""
        self.active_site: str = ""
        self.tabs: list[str] = []
        self.history: list[str] = []
        self.last_hits: list[SearchHit] = []

    def resolve_browser(self, requested: str = "") -> tuple[str, str | None]:
        detected = detect_browsers(self.settings)
        # If no explicit browser requested and one is already open, reuse active browser!
        pref = (requested or self.active_browser or self.settings.get("browser.preferred", "brave")).strip().lower()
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
    def _focus_hwnd(hwnd: int) -> bool:
        if not hwnd:
            return False
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    def find_browser_window(self, browser_name: str = "") -> tuple[str, int, str] | None:
        """Find an existing visible Brave or Edge window without launching anything."""
        target = browser_name.strip().lower()
        fg_hwnd = 0
        try:
            fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
        except Exception:
            pass

        matches: list[tuple[str, int, str]] = []
        for w in list_visible_windows():
            if "j.a.r.v.i.s" in w.title.lower():
                continue
            pname = ""
            try:
                _, pid = win32process.GetWindowThreadProcessId(w.hwnd)
                if pid:
                    pname = psutil.Process(pid).name().lower()
            except Exception:
                pass
            if "brave" in pname or w.title.lower().endswith("- brave"):
                b = "brave"
            elif "msedge" in pname or "microsoft edge" in w.title.lower():
                b = "edge"
            else:
                continue
            if target and b != target:
                continue
            item = (b, w.hwnd, w.title)
            if w.hwnd == fg_hwnd:
                return item
            matches.append(item)
        return matches[0] if matches else None

    def observe_live_state(self, preferred_browser: str = "", inspect_uia: bool = True) -> dict[str, Any]:
        """Inspect actual running browser window, title, active tab URL, and tab titles."""
        found = self.find_browser_window(preferred_browser)
        if found is None and preferred_browser:
            found = self.find_browser_window("")
        if found is None:
            self.active_hwnd = 0
            return {"open": False, "browser": "", "hwnd": 0, "title": "", "url": "", "site": "", "tabs": []}

        b_name, hwnd, win_title = found
        clean_title = re.sub(r"\s*-\s*(Brave|Microsoft.*Edge)\s*$", "", win_title, flags=re.I).strip()
        live_url = self.active_url if self.active_hwnd == hwnd else ""
        tabs: list[str] = []

        if inspect_uia:
            try:
                _, uia = self.uia._get_automation()
                root = uia.GetRootElement()
                # Locate browser HWND element cleanly without forcing foreground focus
                cond = uia.CreatePropertyCondition(30020, hwnd) if hasattr(uia, "CreatePropertyCondition") else None  # UIA_NativeWindowHandlePropertyId
                el = root.FindFirst(2, cond) if cond is not None else None
                if el is not None:
                    true_c = uia.CreateTrueCondition()
                    nodes = el.FindAll(4, true_c)
                    for i in range(min(nodes.Length, 180)):
                        nd = nodes.GetElement(i)
                        ctype = int(nd.CurrentControlType or 0)
                        cname = (nd.CurrentName or "").strip()
                        # TabItem = 50019
                        if ctype == 50019 and cname:
                            tabs.append(cname[:70])
                        # Edit = 50004 (Address bar)
                        elif ctype == 50004 and ("address" in cname.lower() or "search" in cname.lower()):
                            try:
                                mod, _ = self.uia._get_automation()
                                val_iface = getattr(mod, "IUIAutomationValuePattern", None)
                                if val_iface is not None:
                                    pat = nd.GetCurrentPattern(10002)
                                    if pat:
                                        v = pat.QueryInterface(val_iface).CurrentValue
                                        if v:
                                            live_url = v if v.startswith("http") else f"https://{v}"
                            except Exception:
                                pass
            except Exception as exc:
                logger.debug("Browser UIA inspection skipped: %s", exc)

        site = _infer_site_from_url_or_title(live_url, clean_title) or self.active_site
        self.active_browser = b_name
        self.active_hwnd = hwnd
        self.active_title = clean_title
        if live_url:
            self.active_url = live_url
        if site:
            self.active_site = site
        if tabs:
            self.tabs = tabs

        return {
            "open": True,
            "browser": b_name,
            "hwnd": hwnd,
            "title": clean_title,
            "url": self.active_url,
            "site": self.active_site,
            "tabs": tabs,
        }

    @staticmethod
    def _clipboard_paste_text(text: str) -> bool:
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
            send_hotkey_str("ctrl+v")
            return True
        except Exception:
            return False

    def _navigate_in_existing_window(self, hwnd: int, url: str, new_tab: bool = False) -> bool:
        if not self._focus_hwnd(hwnd):
            return False
        time.sleep(0.15)
        if new_tab:
            send_hotkey_str("ctrl+t")
            time.sleep(0.25)
        send_hotkey_str("ctrl+l")
        time.sleep(0.12)
        if not self._clipboard_paste_text(url):
            type_text(url, interval=0.002)
        time.sleep(0.08)
        send_hotkey_str("enter")
        return True

    @staticmethod
    def check_internet() -> bool:
        try:
            with httpx.Client(timeout=4.0) as client:
                resp = client.head("https://duckduckgo.com", follow_redirects=True)
                return resp.status_code < 500
        except httpx.HTTPError:
            return False

    def open_url(
        self,
        url: str = "",
        browser: str = "",
        new_tab: bool = False,
        new_window: bool = False,
    ) -> BrowserActionResult:
        b_name, b_path = self.resolve_browser(browser)
        if not b_path:
            return BrowserActionResult(ok=False, browser=b_name, message="Neither Brave nor Edge executable was found on this system.")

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

        # Check whether browser window already exists and can be reused!
        obs = self.observe_live_state(preferred_browser=b_name, inspect_uia=True)
        if obs["open"] and not new_window and (not browser or obs["browser"] == b_name):
            hwnd = obs["hwnd"]
            cur_site = obs["site"]
            cur_url = obs["url"]
            if not target_url:
                self._focus_hwnd(hwnd)
                return BrowserActionResult(
                    ok=True,
                    browser=obs["browser"],
                    final_url=cur_url,
                    title=obs["title"],
                    site=cur_site,
                    reused=True,
                    message=f"Focused existing {obs['browser'].title()} window ('{obs['title'] or 'Browser'}').",
                )

            # If already on that exact URL/domain home and not requesting reload
            req_site = _infer_site_from_url_or_title(target_url, "")
            if not new_tab and req_site and req_site == cur_site and urlparse(target_url).path in ("", "/"):
                self._focus_hwnd(hwnd)
                return BrowserActionResult(
                    ok=True,
                    browser=obs["browser"],
                    final_url=cur_url or target_url,
                    title=obs["title"],
                    site=cur_site,
                    reused=True,
                    message=f"{obs['browser'].title()} is already on {req_site.title()}. Focused active tab.",
                )

            if self._navigate_in_existing_window(hwnd, target_url, new_tab=new_tab):
                if cur_url:
                    self.history.append(cur_url)
                self.active_url = target_url
                self.active_site = req_site or cur_site
                time.sleep(0.9)
                self.observe_live_state(preferred_browser=obs["browser"], inspect_uia=True)
                return BrowserActionResult(
                    ok=True,
                    browser=obs["browser"],
                    final_url=self.active_url or target_url,
                    title=self.active_title,
                    site=self.active_site,
                    reused=True,
                    message=f"Navigated existing {obs['browser'].title()} tab to {target_url}.",
                )

        # Launch actual visible Brave/Edge window when none is running (or new_window=True)
        args = [b_path]
        if target_url:
            args.append(target_url)
        try:
            proc = subprocess.Popen(args, shell=False)
            time.sleep(1.2)
            proc_name = "brave.exe" if b_name == "brave" else "msedge.exe"
            ver = verify_process_running([proc_name], pid=proc.pid)
            self.active_browser = b_name
            if target_url:
                self.active_url = target_url
                self.active_site = _infer_site_from_url_or_title(target_url, "")
                self.history.append(target_url)
            self.observe_live_state(preferred_browser=b_name, inspect_uia=True)
            return BrowserActionResult(
                ok=ver.ok,
                browser=b_name,
                final_url=self.active_url or target_url,
                title=self.active_title,
                site=self.active_site,
                reused=False,
                message=ver.message if ver.ok else f"Launched {b_name}, process check inconclusive.",
            )
        except Exception as exc:
            return BrowserActionResult(ok=False, browser=b_name, message=f"Failed to launch {b_name}: {exc}")

    def go_back(self, browser: str = "") -> BrowserActionResult:
        obs = self.observe_live_state(preferred_browser=browser, inspect_uia=True)
        if not obs["open"]:
            return BrowserActionResult(ok=False, browser=browser or "brave", message="No open browser window to navigate back.")
        before_title = obs["title"]
        before_url = obs["url"]
        self._focus_hwnd(obs["hwnd"])
        time.sleep(0.1)
        send_hotkey_str("alt+left")
        time.sleep(0.75)
        after = self.observe_live_state(preferred_browser=obs["browser"], inspect_uia=True)
        if (after["title"] == before_title and after["url"] == before_url) and self.history:
            prev_url = self.history.pop()
            self._navigate_in_existing_window(obs["hwnd"], prev_url, new_tab=False)
            time.sleep(0.8)
            after = self.observe_live_state(preferred_browser=obs["browser"], inspect_uia=True)
        return BrowserActionResult(
            ok=True,
            browser=obs["browser"],
            final_url=after["url"],
            title=after["title"],
            site=after["site"],
            reused=True,
            message=f"Navigated back in {obs['browser'].title()} ('{after['title'] or after['url']}').",
        )

    def media_action(self, action: str = "play", browser: str = "") -> BrowserActionResult:
        obs = self.observe_live_state(preferred_browser=browser, inspect_uia=False)
        b = obs["browser"] or self.active_browser or "brave"
        if obs["open"]:
            self._focus_hwnd(obs["hwnd"])
            time.sleep(0.12)
            # YouTube supports 'k' cleanly to toggle play/pause; space works broadly on players
            if obs["site"] == "youtube":
                send_hotkey_str("k")
            else:
                send_hotkey_str("space")
            return BrowserActionResult(
                ok=True,
                browser=b,
                final_url=obs["url"],
                title=obs["title"],
                site=obs["site"],
                reused=True,
                message=f"Sent media '{action}' action to {b.title()} ('{obs['title']}').",
            )
        # Fallback: global Windows media play/pause key
        import win32api
        press_hotkey(win32con.VK_MEDIA_PLAY_PAUSE)
        return BrowserActionResult(ok=True, browser=b, message=f"Sent Windows media play/pause signal.")

    def _fetch_youtube_hits(self, query: str, max_results: int = 5) -> list[SearchHit]:
        url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        hits: list[SearchHit] = []
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            }
            resp = httpx.get(url, headers=headers, timeout=10.0, follow_redirects=True)
            m = re.search(r"var\s+ytInitialData\s*=\s*(\{.*?\});</script>", resp.text)
            if m:
                data = json.loads(m.group(1))
                seen_ids: set[str] = set()

                def _walk(node: Any) -> None:
                    if len(hits) >= max_results:
                        return
                    if isinstance(node, dict):
                        vr = node.get("videoRenderer")
                        if isinstance(vr, dict) and vr.get("videoId"):
                            vid = str(vr["videoId"])
                            if vid not in seen_ids:
                                seen_ids.add(vid)
                                runs = (vr.get("title") or {}).get("runs") or []
                                title = "".join(str(r.get("text", "")) for r in runs).strip() or f"Video {vid}"
                                owner_runs = ((vr.get("ownerText") or {}).get("runs") or [])
                                channel = "".join(str(r.get("text", "")) for r in owner_runs).strip()
                                length_txt = str((vr.get("lengthText") or {}).get("simpleText", ""))
                                snip = " | ".join(p for p in (channel, length_txt) if p)
                                hits.append(SearchHit(title=title, url=f"https://www.youtube.com/watch?v={vid}", snippet=snip))
                                return
                        for v in node.values():
                            _walk(v)
                    elif isinstance(node, list):
                        for item in node:
                            _walk(item)

                _walk(data)
        except Exception as exc:
            logger.debug("YouTube result extraction fallback (%s).", exc)
        return hits

    def read_page(self, url: str, browser: str = "") -> BrowserActionResult:
        b_name, b_path = self.resolve_browser(browser)
        if not b_path:
            return BrowserActionResult(ok=False, browser=b_name, message="No supported browser found.")
        if not self.check_internet():
            return BrowserActionResult(ok=False, browser=b_name, offline=True, message="Internet connection is unavailable.")

        target_url = url if url.startswith(("http://", "https://")) else f"https://{url}"
        timeout_ms = int(self.settings.get("browser.navigation_timeout_ms", 25000))
        headless = bool(self.settings.get("browser.headless", False))

        try:
            with sync_playwright() as p:
                browser_inst = p.chromium.launch(
                    executable_path=b_path,
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                )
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
            self.active_url = final_url
            self.active_title = title
            self.active_site = _infer_site_from_url_or_title(final_url, title)
            return BrowserActionResult(
                ok=True,
                browser=b_name,
                final_url=final_url,
                title=title,
                content=text[:6000],
                site=self.active_site,
                message=f"Read page '{title}' ({final_url}) via {b_name.title()}.",
            )
        except PlaywrightError as exc:
            return BrowserActionResult(ok=False, browser=b_name, final_url=target_url, message=f"Browser failed to load {target_url}: {exc}")

    def search_web(
        self,
        query: str,
        browser: str = "",
        site_hint: str = "",
        max_results: int = 5,
        open_in_visible_browser: bool = True,
        new_tab: bool = False,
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

        # Observe live browser session BEFORE deciding where and how to search!
        obs = self.observe_live_state(preferred_browser=b_name, inspect_uia=True)
        effective_site = (site_hint or "").strip().lower()
        if not effective_site and obs["open"] and obs["site"] in SITE_SEARCH_PATTERNS and obs["site"] not in ("bing", "brave", "google"):
            effective_site = obs["site"]
        elif not effective_site and self.active_site in ("youtube", "github", "wikipedia", "amazon", "reddit", "stackoverflow"):
            effective_site = self.active_site

        if effective_site in SITE_SEARCH_PATTERNS:
            visible_search_url = SITE_SEARCH_PATTERNS[effective_site].format(q=quote_plus(query))
        else:
            visible_search_url = (
                f"https://search.brave.com/search?q={quote_plus(query)}"
                if b_name == "brave"
                else f"https://www.bing.com/search?q={quote_plus(query)}"
            )
            effective_site = effective_site or ("brave" if b_name == "brave" else "bing")

        reused = False
        if open_in_visible_browser:
            if obs["open"]:
                reused = self._navigate_in_existing_window(obs["hwnd"], visible_search_url, new_tab=new_tab)
            else:
                try:
                    subprocess.Popen([b_path, visible_search_url], shell=False)
                except Exception as exc:
                    logger.warning("Could not open visible browser tab: %s", exc)

        hits: list[SearchHit] = []
        if effective_site == "youtube":
            hits = self._fetch_youtube_hits(query, max_results=max_results)

        if not hits:
            bing_query = f"site:{effective_site}.com {query}" if effective_site in ("github", "reddit", "stackoverflow") else query
            search_url = f"https://www.bing.com/search?q={quote_plus(bing_query)}"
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
                    soup = BeautifulSoup(page.content(), "html.parser")
                    for res in soup.select("li.b_algo")[:max_results]:
                        a = res.select_one("h2 a")
                        snip = res.select_one(".b_caption p")
                        if a and a.get("href"):
                            hits.append(
                                SearchHit(
                                    title=a.get_text(strip=True),
                                    url=self._decode_bing_url(str(a.get("href"))),
                                    snippet=snip.get_text(" ", strip=True) if snip else "",
                                )
                            )
                    browser_inst.close()
            except PlaywrightError as exc:
                if not hits:
                    return BrowserActionResult(
                        ok=reused,
                        browser=b_name,
                        final_url=visible_search_url,
                        site=effective_site,
                        reused=reused,
                        message=f"Opened search for '{query}' on {effective_site.title()}, extract warning: {exc}",
                    )

        self.active_browser = b_name
        self.active_site = effective_site
        if self.active_url:
            self.history.append(self.active_url)
        self.active_url = visible_search_url
        self.last_hits = hits

        if not hits:
            return BrowserActionResult(
                ok=reused,
                browser=b_name,
                final_url=visible_search_url,
                site=effective_site,
                reused=reused,
                message=f"Navigated {b_name.title()} to {effective_site.title()} search for '{query}'.",
            )

        lines = []
        for idx, h in enumerate(hits, 1):
            date_part = f" [{h.date_hint}]" if h.date_hint else ""
            lines.append(f"{idx}. {h.title}{date_part}\n   URL: {h.url}\n   Snippet: {h.snippet}")
        action_verb = "Searched inside" if effective_site not in ("brave", "bing") else "Searched"
        return BrowserActionResult(
            ok=True,
            browser=b_name,
            final_url=visible_search_url,
            title=f"{effective_site.title()} Search: {query}",
            content="\n".join(lines),
            hits=hits,
            site=effective_site,
            reused=reused,
            message=f"{action_verb} {effective_site.title()} for '{query}' in {'existing' if reused else 'new'} {b_name.title()} tab and found {len(hits)} results.",
        )

    def select_result(self, index_1_based: int, browser: str = "", new_tab: bool = False) -> BrowserActionResult:
        if not self.last_hits or not (1 <= index_1_based <= len(self.last_hits)):
            return BrowserActionResult(
                ok=False,
                browser=browser or self.active_browser or "brave",
                message=f"Result #{index_1_based} is not available in the current search results.",
            )
        hit = self.last_hits[index_1_based - 1]
        res = self.open_url(url=hit.url, browser=browser, new_tab=new_tab, new_window=False)
        if res.ok:
            res.title = hit.title
            res.message = f"Opened result #{index_1_based}: '{hit.title}' ({hit.url}) in the active {res.browser.title()} tab."
        return res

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
