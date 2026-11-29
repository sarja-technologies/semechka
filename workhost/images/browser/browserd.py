"""In-container browser daemon (main process of a `browser` session). One headless Chromium, one context, one persistent
page. Requests arrive as one JSON line on the unix socket /tmp/browserd.sock (only reachable inside this container, via
`podman exec ... bctl.py` from the workhost); each gets one JSON line back. Actions run one at a time.

Page content is untrusted: this daemon only reports it. Downloads are refused, popups are folded into the main page, and
only http/https top-level navigation is accepted.
"""
import asyncio
import base64
import json
import os
import signal
from urllib.parse import urlsplit

from playwright.async_api import Error as PWError
from playwright.async_api import TimeoutError as PWTimeout
from playwright.async_api import async_playwright

SOCK = "/tmp/browserd.sock"
VIEWPORT = {"width": 1280, "height": 800}
MAX_SHOT = 1_500_000
MAX_FULL_HEIGHT = 6000
ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--disable-extensions", "--disable-background-networking", "--disable-sync", "--mute-audio",
        "--disable-features=Translate,MediaRouter,OptimizationHints"]


class Fail(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _http_url(u):
    if not isinstance(u, str) or len(u) > 4000:
        raise Fail("bad_request", "url must be a string of at most 4000 characters.")
    p = urlsplit(u)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise Fail("bad_request", "Only http(s) addresses without credentials can be opened.")
    return u


class Browser:
    def __init__(self):
        self.pw = self.browser = self.ctx = self.page = None
        self.popup_url = None
        self.last_status = None

    async def start(self):
        self.pw = await async_playwright().start()
        await self._launch()

    async def _launch(self):
        self.browser = await self.pw.chromium.launch(headless=True, args=ARGS)
        self.ctx = await self.browser.new_context(viewport=VIEWPORT, accept_downloads=False, locale="en-US",
                                                  service_workers="block", ignore_https_errors=False)
        self.page = await self.ctx.new_page()
        self.page.set_default_timeout(30000)
        self.ctx.on("page", self._on_page)

    def _on_page(self, p):
        if p is not self.page:
            asyncio.ensure_future(self._fold_popup(p))

    async def _fold_popup(self, p):
        try:
            await p.wait_for_load_state("domcontentloaded", timeout=10000)
            self.popup_url = p.url
        except PWError:
            pass
        finally:
            try:
                await p.close()
            except PWError:
                pass

    async def ensure(self):
        if self.browser is None or not self.browser.is_connected() or self.page.is_closed():
            try:
                if self.browser is not None:
                    await self.browser.close()
            except PWError:
                pass
            await self._launch()

    async def _settle(self):
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except PWError:
            pass
        if self.popup_url and urlsplit(self.popup_url).scheme in ("http", "https"):
            u, self.popup_url = self.popup_url, None
            r = await self.page.goto(u, wait_until="load", timeout=30000)
            self.last_status = r.status if r else None

    async def _state(self, extra=None):
        out = {"url": self.page.url}
        try:
            out["title"] = (await self.page.title())[:500]
        except PWError:
            out["title"] = ""
        if extra:
            out.update(extra)
        return out

    async def act(self, req):
        await self.ensure()
        a = req.get("action")
        pg = self.page
        if a == "goto":
            url = _http_url(req.get("url"))
            wu = req.get("wait_until", "load")
            if wu not in ("load", "domcontentloaded", "networkidle"):
                raise Fail("bad_request", "wait_until must be load, domcontentloaded or networkidle.")
            r = await pg.goto(url, wait_until=wu, timeout=min(int(req.get("timeout_ms", 30000)), 45000))
            self.last_status = r.status if r else None
            if urlsplit(pg.url).scheme not in ("http", "https", "about"):
                await pg.goto("about:blank")
                raise Fail("bad_request", "The page navigated to an address type that is not allowed.")
            return await self._state({"status": self.last_status})
        if a == "click":
            if req.get("selector"):
                await pg.locator(req["selector"]).first.click(timeout=10000)
            elif req.get("text"):
                await pg.get_by_text(req["text"]).first.click(timeout=10000)
            elif "x" in req and "y" in req:
                await pg.mouse.click(float(req["x"]), float(req["y"]))
            else:
                raise Fail("bad_request", "click needs selector, text or x and y.")
            await self._settle()
            return await self._state()
        if a == "type":
            text = req.get("text")
            if not isinstance(text, str):
                raise Fail("bad_request", "type needs text.")
            extra = {}
            if req.get("selector"):
                el = pg.locator(req["selector"]).first
                extra["field_type"] = ((await el.get_attribute("type", timeout=10000)) or "text").lower()[:40]
                await el.fill(text, timeout=10000)
                if req.get("submit"):
                    await el.press("Enter")
            else:
                await pg.keyboard.type(text)
                if req.get("submit"):
                    await pg.keyboard.press("Enter")
            if req.get("submit"):
                await self._settle()
            return await self._state(extra)
        if a == "press":
            key = req.get("key")
            if not isinstance(key, str) or not key or len(key) > 50:
                raise Fail("bad_request", "press needs a key name.")
            if req.get("selector"):
                await pg.locator(req["selector"]).first.press(key, timeout=10000)
            else:
                await pg.keyboard.press(key)
            await self._settle()
            return await self._state()
        if a == "scroll":
            await pg.mouse.wheel(float(req.get("dx", 0)), float(req.get("dy", 600)))
            await asyncio.sleep(0.3)
            return await self._state()
        if a == "back":
            r = await pg.go_back(timeout=30000)
            self.last_status = r.status if r else None
            return await self._state({"status": self.last_status})
        if a == "screenshot":
            full = bool(req.get("full_page", False))
            kw = {"full_page": full}
            if full:
                h = await pg.evaluate("() => Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)")
                if isinstance(h, (int, float)) and h > MAX_FULL_HEIGHT:
                    kw["clip"] = {"x": 0, "y": 0, "width": VIEWPORT["width"], "height": MAX_FULL_HEIGHT}
            shot, fmt = await pg.screenshot(type="png", **kw), "png"
            for q in (75, 55, 35):
                if len(shot) <= MAX_SHOT:
                    break
                shot, fmt = await pg.screenshot(type="jpeg", quality=q, **kw), "jpeg"
            if len(shot) > MAX_SHOT:
                shot, fmt = await pg.screenshot(type="jpeg", quality=35), "jpeg"
            return await self._state({"screenshot_b64": base64.b64encode(shot).decode(), "screenshot_format": fmt,
                                      "screenshot_bytes": len(shot)})
        if a == "extract":
            mx = max(1, min(int(req.get("max_chars", 20000)), 200000))
            sel = req.get("selector") or "body"
            text = await pg.locator(sel).first.inner_text(timeout=10000)
            links = await pg.eval_on_selector_all(
                "a[href]", "els => els.slice(0, 600).map(e => ({text: (e.innerText || '').trim().slice(0, 200), href: e.href}))")
            seen, out = set(), []
            for ln in links:
                h = ln.get("href") or ""
                if h.startswith(("http://", "https://")) and h not in seen:
                    seen.add(h)
                    out.append({"text": ln.get("text", ""), "href": h[:2000]})
                if len(out) >= 200:
                    break
            return await self._state({"text": text[:mx], "text_truncated": len(text) > mx, "links": out})
        if a == "wait":
            if req.get("selector"):
                await pg.wait_for_selector(req["selector"], timeout=15000)
            else:
                await asyncio.sleep(max(0, min(int(req.get("ms", 1000)), 15000)) / 1000)
            return await self._state()
        raise Fail("bad_request", "Unknown browser action.")


async def main():
    b = Browser()
    await b.start()
    lock = asyncio.Lock()

    async def handle(reader, writer):
        try:
            line = await reader.readline()
            req = json.loads(line)
            async with lock:
                try:
                    out = await asyncio.wait_for(b.act(req), 80)
                except Fail as e:
                    out = {"error": {"code": e.code, "message": e.message}}
                except (PWTimeout, asyncio.TimeoutError):
                    out = {"error": {"code": "timeout", "message": "The page did not respond in time."}}
                except PWError as e:
                    msg = (str(e).strip().splitlines() or ["browser error"])[0][:300]
                    out = {"error": {"code": "browser_error", "message": msg}}
                except (ValueError, TypeError, KeyError):
                    out = {"error": {"code": "bad_request", "message": "The browser request is not valid."}}
            writer.write(json.dumps(out).encode() + b"\n")
            await writer.drain()
        except (ValueError, ConnectionError):
            pass
        finally:
            writer.close()

    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    server = await asyncio.start_unix_server(handle, path=SOCK, limit=1 << 20)
    os.chmod(SOCK, 0o600)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, stop.set)
    await stop.wait()
    server.close()
    try:
        await asyncio.wait_for(b.browser.close(), 5)
    except Exception:  # noqa: BLE001 - shutting down anyway
        pass


if __name__ == "__main__":
    asyncio.run(main())
