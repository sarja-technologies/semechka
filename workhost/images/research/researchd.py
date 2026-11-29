"""Research daemon (inside the research pod). HTTP on the unix socket /run/sr/research.sock, reachable only by the
workhost (the socket directory is the container's single bind mount). Endpoints:

  GET  /ready    {"ready": bool}            SearXNG answers on the pod loopback
  POST /search   {q, page, time_range, categories, language}  -> normalised SearXNG JSON results
  POST /fetch    {url, max_bytes, render}   -> text, metadata, links, hashes, PDF pages

Everything fetched is hostile: redirects are re-checked hop by hop, only public addresses are contacted (the host nft table
enforces the same independently), bodies are size-capped (also after decompression), PDFs are parsed by poppler in a
subprocess with a timeout, and errors leave as short codes, never as stack traces.
"""
import datetime as dt
import hashlib
import ipaddress
import json
import os
import socket
import socketserver
import subprocess
import tempfile
import threading
import zlib
from http.server import BaseHTTPRequestHandler
from urllib.parse import urljoin, urlsplit

import httpx

SOCK = "/run/sr/research.sock"
SEARXNG = "http://127.0.0.1:8080"
UA = "Mozilla/5.0 (compatible; SemechkaResearch/1.0; +https://semechka.invalid/research)"
MAX_REDIRECTS = 5
TEXT_TYPES = {"text/plain", "text/markdown", "text/csv", "application/json", "application/xml", "text/xml"}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
RENDER_SEM = threading.Semaphore(1)


class Fail(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def check_url(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise Fail(400, "bad_request", "Only http(s) addresses can be fetched.")
    if p.username or p.password:
        raise Fail(400, "bad_request", "Addresses with credentials are not fetched.")
    port = p.port or (443 if p.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise Fail(502, "connect_failed", "The host name does not resolve.") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise Fail(502, "blocked_address", "The address is not on the public internet.")


class Capped:
    """Content-decoding with an output cap (a decompression bomb cannot grow past max_bytes)."""

    def __init__(self, encoding, max_bytes):
        enc = (encoding or "identity").lower().strip()
        if enc in ("gzip", "x-gzip"):
            self.d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif enc == "deflate":
            self.d = zlib.decompressobj()
        elif enc in ("identity", ""):
            self.d = None
        else:
            raise Fail(502, "unsupported_type", f"Unsupported content encoding {enc[:20]}.")
        self.max, self.buf, self.truncated = max_bytes, bytearray(), False

    def feed(self, chunk):
        room = self.max - len(self.buf)
        if room <= 0:
            self.truncated = True
            return False
        if self.d is None:
            out = chunk[:room]
            if len(chunk) > room:
                self.truncated = True
        else:
            try:
                out = self.d.decompress(chunk, room)
            except zlib.error:
                raise Fail(502, "http_error", "The response is not validly compressed.") from None
            if self.d.unconsumed_tail:
                self.truncated = True
        self.buf += out
        return not self.truncated


def http_fetch(url, max_bytes):
    hops = []
    cur = url
    headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,text/plain;q=0.8,*/*;q=0.5",
               "Accept-Language": "en;q=0.9,*;q=0.5", "Accept-Encoding": "gzip, deflate"}
    with httpx.Client(follow_redirects=False, timeout=httpx.Timeout(30, connect=10), headers=headers) as c:
        for _ in range(MAX_REDIRECTS + 1):
            check_url(cur)
            try:
                with c.stream("GET", cur) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        cur = urljoin(cur, r.headers["location"])
                        hops.append(cur)
                        continue
                    cap = Capped(r.headers.get("content-encoding"), max_bytes)
                    for chunk in r.iter_raw(65536):
                        if not cap.feed(chunk):
                            break
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    return {"status": r.status_code, "final_url": str(r.url), "content_type": ctype,
                            "charset": r.charset_encoding, "body": bytes(cap.buf), "truncated": cap.truncated,
                            "redirects": hops}
            except httpx.TimeoutException:
                raise Fail(504, "timeout", "The site did not answer in time.") from None
            except httpx.ConnectError:
                raise Fail(502, "connect_failed", "The site could not be reached.") from None
            except httpx.HTTPError:
                raise Fail(502, "http_error", "The site sent a malformed response.") from None
    raise Fail(502, "too_many_redirects", "The address redirects too many times.")


def render_fetch(url):
    check_url(url)
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright
    with RENDER_SEM:
        try:
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
                try:
                    ctx = b.new_context(accept_downloads=False, service_workers="block", viewport={"width": 1280, "height": 800})
                    pg = ctx.new_page()
                    r = pg.goto(url, wait_until="load", timeout=30000)
                    try:
                        pg.wait_for_load_state("networkidle", timeout=5000)
                    except PWError:
                        pass
                    html = pg.content()
                    return {"status": r.status if r else None, "final_url": pg.url, "content_type": "text/html",
                            "charset": "utf-8", "body": html.encode(), "truncated": False, "redirects": []}
                finally:
                    b.close()
        except PWError:
            raise Fail(502, "connect_failed", "The page could not be rendered.") from None


def pdf_text(body):
    with tempfile.NamedTemporaryFile(dir="/tmp", suffix=".pdf") as f:
        f.write(body)
        f.flush()
        meta = {}
        try:
            info = subprocess.run(["pdfinfo", f.name], capture_output=True, timeout=30, check=False).stdout.decode("utf-8", "replace")
            for line in info.splitlines():
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
            r = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-l", "500", f.name, "-"], capture_output=True,
                               timeout=90, check=False)
        except subprocess.TimeoutExpired:
            raise Fail(504, "timeout", "The PDF took too long to read.") from None
        pages = r.stdout.decode("utf-8", "replace").split("\f")
        if pages and not pages[-1].strip():
            pages = pages[:-1]
        total, out = 0, []
        for pt in pages:
            pt = pt[:50000]
            total += len(pt)
            if total > 2_000_000:
                break
            out.append(pt)
        try:
            n = int(meta.get("Pages", len(out)))
        except ValueError:
            n = len(out)
        return out, n, meta


def extract_html(body, final_url, charset):
    import lxml.html
    import trafilatura
    text, title, byline, published = "", "", None, None
    try:
        doc = trafilatura.bare_extraction(body, url=final_url, include_comments=False, include_tables=True, with_metadata=True)
    except Exception:  # noqa: BLE001 - a hostile page must not crash the daemon
        doc = None
    if doc is not None:
        get = doc.get if isinstance(doc, dict) else (lambda k, d=None: getattr(doc, k, d))
        text = get("text") or ""
        title = get("title") or ""
        byline = get("author")
        published = get("date")
    links = []
    try:
        tree = lxml.html.fromstring(body)
        if not title:
            t = tree.findtext(".//title")
            title = (t or "").strip()
        if not text:
            text = " ".join(tree.text_content().split())
        seen = set()
        for el in tree.iter("a"):
            h = el.get("href")
            if not h:
                continue
            u = urljoin(final_url, h.strip())
            if u.startswith(("http://", "https://")) and u not in seen:
                seen.add(u)
                links.append(u[:2000])
            if len(links) >= 200:
                break
    except Exception:  # noqa: BLE001
        pass
    return text, title[:500], byline, published, links


def do_fetch(req):
    url = req.get("url")
    if not isinstance(url, str) or len(url) > 4000:
        raise Fail(400, "bad_request", "url is required.")
    max_bytes = int(req.get("max_bytes", 5_000_000))
    render = bool(req.get("render", False))
    raw = render_fetch(url) if render else http_fetch(url, max_bytes)
    body, ctype = raw["body"], raw["content_type"]
    out = {"url": url, "final_url": raw["final_url"], "status": raw["status"], "content_type": ctype, "title": "",
           "text": "", "byline": None, "published": None, "links": [], "bytes": len(body),
           "bytes_sha256": hashlib.sha256(body).hexdigest(), "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
           "truncated": raw["truncated"], "redirects": raw["redirects"], "rendered": render, "pdf": None}
    if ctype == "application/pdf" or body[:5] == b"%PDF-":
        if raw["truncated"]:
            raise Fail(502, "too_large", "The PDF is larger than max_bytes; fetch it with a larger limit.")
        pages, n, meta = pdf_text(body)
        out.update(content_type="application/pdf", text="\n\n".join(pages), title=meta.get("Title", "")[:500],
                   byline=meta.get("Author") or None, published=meta.get("CreationDate") or None,
                   pdf={"pages": n, "page_texts": pages})
    elif ctype in HTML_TYPES or (not ctype and b"<html" in body[:2000].lower()):
        text, title, byline, published, links = extract_html(body, raw["final_url"], raw["charset"])
        out.update(text=text, title=title, byline=byline, published=published, links=links)
    elif ctype in TEXT_TYPES or ctype.startswith("text/"):
        out["text"] = body.decode(raw["charset"] or "utf-8", "replace")
    else:
        raise Fail(502, "unsupported_type", f"Content type {ctype[:60] or 'unknown'} is not read.")
    out["text_sha256"] = hashlib.sha256(out["text"].encode()).hexdigest()
    return out


def do_search(req):
    q = req.get("q")
    if not isinstance(q, str) or not q.strip():
        raise Fail(400, "bad_request", "q is required.")
    params = {"q": q, "format": "json", "pageno": int(req.get("page") or 1)}
    for k in ("time_range", "categories", "language"):
        if req.get(k):
            params[k] = req[k]
    try:
        r = httpx.get(f"{SEARXNG}/search", params=params, timeout=30)
        d = r.json()
    except (httpx.HTTPError, ValueError):
        raise Fail(502, "search_failed", "The search service did not answer.") from None
    results = []
    for x in d.get("results", [])[:60]:
        u = x.get("url")
        if not isinstance(u, str) or not u.startswith(("http://", "https://")):
            continue
        results.append({"url": u[:2000], "title": str(x.get("title") or "")[:500], "snippet": str(x.get("content") or "")[:1000],
                        "engine": str(x.get("engine") or ""), "engines": [str(e) for e in (x.get("engines") or [])][:10],
                        "published": x.get("publishedDate")})
    failed = [{"engine": str(e[0]), "reason": str(e[1])[:200]} for e in d.get("unresponsive_engines", [])
              if isinstance(e, (list, tuple)) and len(e) >= 2]
    return {"query": q, "page": params["pageno"], "results": results, "engines_failed": failed}


def ready():
    try:
        return httpx.get(f"{SEARXNG}/healthz", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # no request logging: URLs may be sensitive research topics
        pass

    def address_string(self):
        return "unix"

    def _send(self, status, obj):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/ready":
            return self._send(200, {"ready": ready()})
        self._send(404, {"error": {"code": "not_found", "message": "No such endpoint."}})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
            if self.path == "/search":
                return self._send(200, do_search(req))
            if self.path == "/fetch":
                return self._send(200, do_fetch(req))
            self._send(404, {"error": {"code": "not_found", "message": "No such endpoint."}})
        except Fail as e:
            self._send(e.status, {"error": {"code": e.code, "message": e.message}})
        except (ValueError, TypeError):
            self._send(400, {"error": {"code": "bad_request", "message": "The request is not valid."}})
        except Exception:  # noqa: BLE001 - never a stack trace to the caller
            self._send(502, {"error": {"code": "fetch_failed", "message": "The fetch failed."}})


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main():
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    old = os.umask(0o111)   # socket 0666: the service connects as another uid; the directories above keep everyone else out
    srv = Server(SOCK, Handler)
    os.umask(old)
    srv.serve_forever()


if __name__ == "__main__":
    main()
