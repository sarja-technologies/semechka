"""A FAKE Aurora workhost (workhost/API.md) for the Work tests: a Starlette app served by uvicorn over real TLS with a throwaway
CA. It is a test double of an external service, shared by tests/test_work2_execution.py (the client on its own),
tests/test_work2_integration.py (the real engine end to end) and tests/work2_devserver.py.

What it reproduces, because the integration depends on it:
  * every request signature is verified with an implementation written independently of the client (API.md section 1), and
    every nonce is used once;
  * workspaces must exist (PUT) before files or sessions use them (404 "No such workspace."), file reads take max_bytes
    1..64 MiB (else 400) and answer X-WH-Size / X-WH-Truncated, the tree lists folders and honours depth;
  * sessions have templates and states: exec on a closed session is 409 conflict, an unknown one 404; browser actions need a
    'browser' session (400); closing a session stops its running commands;
  * commands run on the host's clock, not the caller's: they survive a Semechka restart, the same idempotency key on the same
    session returns the same command, output records carry BYTE offsets and the stream resumes from one;
  * search and fetch answer the API.md shapes (engines_failed [{engine, reason}], retrieved_at ISO 8601, robots.txt 404).

`started` lists every command really started (an idempotent repeat is not a start), `closed` every session closed, and
`delay` adds latency per route group (to prove nothing waits on the host while holding the database write lock).
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

FILE_MAX = 64 * 1024 * 1024
IDEM = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
# a 1x1 PNG (what a browser screenshot looks like on the wire)
PNG_1PX = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201"
    "a5f6e0e50000000049454e44ae426082")).decode()


# ---------------------------------------------------------------------------------------------------------------------------
# TLS material
# ---------------------------------------------------------------------------------------------------------------------------

def make_tls(tmp, cn="fake-workhost") -> dict:
    """A throwaway CA and a server certificate for 127.0.0.1 (files 0600 under tmp). -> {ca.pem, server.pem, server.key}."""
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{cn} CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
          .not_valid_after(now + dt.timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                                       encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))       # (Python 3.13+ verifies strictly: CA key usage and key identifiers)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])).issuer_name(ca_name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    paths = {}
    for name, data in (("ca.pem", ca.public_bytes(serialization.Encoding.PEM)),
                       ("server.pem", cert.public_bytes(serialization.Encoding.PEM)),
                       ("server.key", key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))):
        p = tmp / f"{cn}-{name}"
        p.write_bytes(data)
        os.chmod(p, 0o600)
        paths[name] = str(p)
    return paths


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------------------------------------------------------
# Commands: what a shell line "does" on the fake host
# ---------------------------------------------------------------------------------------------------------------------------

def default_program(host: "FakeWorkhost", ws: str, shell: str | None, argv: list | None) -> tuple[list, int]:
    """-> ([(seconds after start, stream, text)], exit code). Understands `a && b` sequences of: sleep N, echo TEXT
    [> FILE], seq N (one line every 0.05 s), cat FILE, exit N, python3 /work/... ; anything else prints 'ran: <cmd>'."""
    line = shell if shell is not None else " ".join(argv or [])
    t, out, code = 0.0, [], 0
    for part in [p.strip() for p in line.split("&&") if p.strip()]:
        w = part.split()
        if w[0] == "sleep" and len(w) > 1:
            t += float(w[1])
        elif w[0] == "echo":
            text = part[5:]
            m = re.match(r"^(.*?)\s*>\s*(\S+)$", text)
            if m:
                host.files[(ws, m.group(2).removeprefix("/work/"))] = (m.group(1).strip("'\"") + "\n").encode()
                host.mtimes[(ws, m.group(2).removeprefix("/work/"))] = time.time()
            else:
                out.append((t, "stdout", text.strip("'\"") + "\n"))
        elif w[0] == "seq" and len(w) > 1:
            for i in range(1, int(w[1]) + 1):
                out.append((t, "stdout", f"{i}\n"))
                t += 0.05
        elif w[0] == "cat" and len(w) > 1:
            data = host.files.get((ws, w[1].removeprefix("/work/")))
            if data is None:
                out.append((t, "stderr", f"cat: {w[1]}: No such file or directory\n"))
                code = 1
            else:
                out.append((t, "stdout", data.decode(errors="replace")))
        elif w[0] == "exit" and len(w) > 1:
            code = int(w[1])
            break
        elif w[0] in ("python3", "python"):
            out.append((t, "stdout", f"python ran {w[-1].rsplit('/', 1)[-1]}\n"))
        else:
            out.append((t, "stdout", f"ran: {part}\n"))
    return out, code


# ---------------------------------------------------------------------------------------------------------------------------
# The host
# ---------------------------------------------------------------------------------------------------------------------------

class FakeWorkhost:
    def __init__(self, key: bytes, *, caps: dict | None = None, program=None):
        self.key, self.kid = key, "k-" + hashlib.sha256(key).hexdigest()[:12]
        self.caps = {"accepting": True, "egress": True, "browser": True, "search": True, "fetch": True, **(caps or {})}
        self.program = program or default_program
        self.lock = threading.Lock()
        self.nonces: set[str] = set()
        self.calls: list[tuple[str, str, str]] = []
        self.workspaces: dict[str, dict] = {}
        self.files: dict[tuple[str, str], bytes] = {}
        self.mtimes: dict[tuple[str, str], float] = {}     # when each file was last written (the tree reports it as mtime)
        self.sessions: dict[str, dict] = {}
        self.execs: dict[str, dict] = {}
        self.started: list[dict] = []           # every command really started
        self.closed: list[str] = []             # every session closed (in order)
        self.cancelled: list[str] = []          # every exec cancel asked for
        self.browser_log: list[tuple[str, dict]] = []
        self.pages: dict[str, dict] = {}        # url -> {title, text, links, status, published, byline}
        self.search_index: list[tuple[str, list[dict]]] = []   # (keyword, results); first keyword found in q wins
        self.engines_failed: list[dict] = []
        self.searches: list[str] = []
        self.fetches: list[str] = []
        self.delay: dict[str, float] = {}       # route group -> seconds (capacity, workspace, file, session, exec, browser, search, fetch)
        self.fail_next: list[int] = []
        self.drop_stream_once = False
        self.app = Starlette(routes=[Route("/health", self.health), Route("/v1/{rest:path}", self.v1,
                                                                            methods=["GET", "PUT", "POST", "DELETE"])])

    # ---- helpers -----------------------------------------------------------------------------------------------------
    async def health(self, req: Request):
        return JSONResponse({"ok": True})

    def _verify(self, req: Request, body: bytes):
        h = req.headers
        try:
            ts, nonce, sig, kid = h["x-wh-ts"], h["x-wh-nonce"], h["x-wh-sig"], h["x-wh-key"]
        except KeyError:
            return "unauthorized"
        if kid != self.kid:
            return "unknown_key"
        if abs(time.time() - int(ts)) > 120:
            return "stale_request"
        raw_path = req.scope.get("raw_path", req.url.path.encode()).decode()
        query = req.scope.get("query_string", b"").decode()
        msg = f"{req.method}\n{raw_path}\n{query}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}".encode()
        if not hmac.compare_digest(hmac.new(self.key, msg, hashlib.sha256).hexdigest(), sig):
            return "bad_signature"
        with self.lock:
            if nonce in self.nonces:
                return "replayed_request"
            self.nonces.add(nonce)
        return None

    @staticmethod
    def err(status, code, message="refused"):
        return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)

    async def _wait(self, group: str) -> None:
        d = self.delay.get(group, 0.0)
        if d:
            await asyncio.sleep(d)

    def add_page(self, url: str, title: str, text: str, *, links=(), published: str | None = None, status: int = 200) -> None:
        self.pages[url] = {"title": title, "text": text, "links": list(links), "published": published, "status": status}

    def add_search(self, keyword: str, urls: list[str]) -> None:
        res = [{"url": u, "title": self.pages.get(u, {}).get("title") or u, "snippet": (self.pages.get(u, {}).get("text") or "")[:160],
                "engine": "duckduckgo", "engines": ["duckduckgo", "brave"], "published": self.pages.get(u, {}).get("published")}
               for u in urls]
        self.search_index.append((keyword.lower(), res))

    # ---- commands ------------------------------------------------------------------------------------------------------
    def _view(self, x: dict, now: float | None = None) -> tuple[str, int | None, list[tuple[str, str]]]:
        """(state, exit_code, visible output records) of a command at `now` (the host's clock)."""
        now = time.time() if now is None else now
        stop = x["cancelled_at"] if x["cancelled_at"] is not None else None
        elapsed = (stop if stop is not None else now) - x["start"]
        recs = [(s, t) for (at, s, t) in x["records"] if at <= elapsed]
        if stop is not None:
            return "done", 143, recs
        if elapsed >= x["dur"]:
            return "done", x["exit"], [(s, t) for (_at, s, t) in x["records"]]
        return "running", None, recs

    def _status(self, x: dict, *, tails: bool = True) -> dict:
        state, code, recs = self._view(x)
        out = "".join(t for s, t in recs if s == "stdout")
        err = "".join(t for s, t in recs if s == "stderr")
        body = {"exec_id": x["id"], "session": x["session"], "state": state, "exit_code": code,
                "signal": 15 if x["cancelled_at"] is not None else None, "timed_out": False,
                "cancelled": x["cancelled_at"] is not None, "oom_killed": False, "truncated": False,
                "output_bytes": len((out + err).encode()), "started": x["start"],
                "ended": (x["cancelled_at"] or x["start"] + x["dur"]) if state == "done" else None}
        if tails:
            body.update(stdout_tail=out[-16384:], stderr_tail=err[-16384:])
        return body

    def running(self, sid: str | None = None) -> list[str]:
        return [x["id"] for x in self.execs.values() if (sid is None or x["session"] == sid) and self._view(x)[0] == "running"]

    async def _stream(self, x: dict, offset: int):
        pos = 0
        sent_any = False
        while True:
            state, _code, recs = self._view(x)
            pos = 0
            for i, (stream, text) in enumerate(recs):
                n = len(text.encode())
                if pos >= offset:
                    data = {"offset": pos, "next": pos + n, "stream": stream, "text": text}
                    yield f"event: output\nid: {pos + n}\ndata: {json.dumps(data)}\n\n".encode()
                    offset = pos + n
                    sent_any = True
                    if self.drop_stream_once and i >= 1:
                        self.drop_stream_once = False
                        return                                   # the connection ends without 'end'
                pos += n
            if state != "running":
                yield f"event: end\ndata: {json.dumps(self._status(x, tails=False))}\n\n".encode()
                return
            await asyncio.sleep(0.05)
            if not sent_any:
                yield b": ka\n\n"
                sent_any = True

    # ---- the API ---------------------------------------------------------------------------------------------------------
    async def v1(self, req: Request):
        body = await req.body()
        bad = self._verify(req, body)
        rest = req.path_params["rest"]
        self.calls.append((req.method, rest, req.scope.get("query_string", b"").decode()))
        if bad:
            return self.err(401, bad)
        if self.fail_next:
            return self.err(self.fail_next.pop(0), "capacity", "busy")
        q = req.query_params
        try:
            j = json.loads(body) if body and req.headers.get("content-type") == "application/json" else {}
        except ValueError:
            return self.err(400, "bad_request", "The body is not JSON.")
        parts = rest.split("/")
        m = req.method
        if rest == "capacity":
            await self._wait("capacity")
            return JSONResponse({**self.caps, "templates": ["work", "browser"], "problems": [],
                                 "sessions": sum(1 for s in self.sessions.values() if s["state"] == "running"),
                                 "execs_running": len(self.running())})
        if parts[0] == "workspaces" and len(parts) >= 2:
            return await self._workspaces(m, parts, q, j, body)
        if parts[0] == "sessions":
            return await self._sessions(m, parts, q, j)
        if parts[0] == "exec" and len(parts) >= 2:
            await self._wait("exec")
            x = self.execs.get(parts[1])
            if x is None:
                return self.err(404, "not_found", "No such exec.")
            if len(parts) == 2 and m == "GET":
                return JSONResponse(self._status(x))
            if parts[2] == "cancel" and m == "POST":
                self.cancelled.append(x["id"])
                if self._view(x)[0] == "running":
                    x["cancelled_at"] = time.time()
                return JSONResponse({"exec_id": x["id"], "state": self._view(x)[0]})
            if parts[2] == "stream" and m == "GET":
                off = q.get("offset") or req.headers.get("last-event-id") or "0"
                return StreamingResponse(self._stream(x, int(off)), media_type="text/event-stream")
        if rest == "search" and m == "POST":
            await self._wait("search")
            qq = str(j.get("q") or "")
            if not 1 <= len(qq) <= 500:
                return self.err(400, "bad_request", "q must be 1-500 characters.")
            self.searches.append(qq)
            res = next((r for k, r in self.search_index if k in qq.lower()), None)
            if res is None:
                res = [{"url": u, "title": p["title"], "snippet": p["text"][:160], "engine": "duckduckgo",
                        "engines": ["duckduckgo"], "published": p.get("published")} for u, p in list(self.pages.items())[:5]]
            return JSONResponse({"query": qq, "page": j.get("page", 1), "results": res, "engines_failed": self.engines_failed})
        if rest == "fetch" and m == "POST":
            await self._wait("fetch")
            return self._fetch(j)
        return self.err(404, "not_found", "no route")

    def _fetch(self, j: dict):
        url = str(j.get("url") or "")
        self.fetches.append(url)
        if int(j.get("max_bytes") or 5_000_000) > 20_000_000:
            return self.err(400, "bad_request", "max_bytes must be at most 20000000.")
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        p = self.pages.get(url)
        if p is None:
            if urlsplit(url).path == "/robots.txt":
                p = {"title": "", "text": "Not Found", "links": [], "status": 404}
            else:
                host = urlsplit(url).hostname or "site"
                p = {"title": f"A page on {host}", "text": f"This page on {host} has no scripted content.", "links": [],
                     "status": 200}
        text = p["text"]
        raw = text.encode()
        return JSONResponse({"url": url, "final_url": url, "status": p.get("status", 200), "content_type": "text/html",
                             "title": p["title"], "text": text, "byline": p.get("byline"), "published": p.get("published"),
                             "links": p.get("links") or [], "bytes": len(raw), "bytes_sha256": hashlib.sha256(raw).hexdigest(),
                             "text_sha256": hashlib.sha256(raw).hexdigest(), "retrieved_at": now, "truncated": False,
                             "redirects": [], "rendered": bool(j.get("render")), "pdf": None})

    async def _workspaces(self, m, parts, q, j, body):
        ws = parts[1]
        if len(parts) == 2:
            await self._wait("workspace")
            if m == "PUT":
                old = self.workspaces.get(ws)
                if old and old["instance"] != j.get("instance"):
                    return self.err(409, "conflict", "This workspace id belongs to another instance.")
                self.workspaces[ws] = {"instance": j.get("instance"), "quota_mb": j.get("quota_mb")}
                return JSONResponse({"id": ws, "created": old is None, **self.workspaces[ws]})
            if ws not in self.workspaces:
                return self.err(404, "not_found", "No such workspace.")
            if m == "GET":
                return JSONResponse({"id": ws, **self.workspaces[ws]})
            if m == "DELETE":
                self.workspaces.pop(ws, None)
                for k in [k for k in self.files if k[0] == ws]:
                    del self.files[k]
                return JSONResponse({"id": ws, "deleted": True})
        await self._wait("file")
        if ws not in self.workspaces:
            return self.err(404, "not_found", "No such workspace.")
        op = parts[2]
        path = (q.get("path") or "").strip("/")
        if ".." in path.split("/"):
            return self.err(400, "bad_request", "The path may not contain '..'.")
        if op == "file":
            if not path:
                return self.err(400, "bad_request", "A file path is required.")
            if m == "PUT":
                if len(body) > FILE_MAX:
                    return self.err(413, "too_large", "Files are limited to 64 MiB per request.")
                self.files[(ws, path)] = body
                self.mtimes[(ws, path)] = time.time()
                return JSONResponse({"path": path, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()})
            if m == "GET":
                try:
                    mb = int(q.get("max_bytes") or 2_000_000)
                except ValueError:
                    return self.err(400, "bad_request", "max_bytes must be a whole number.")
                if not 1 <= mb <= FILE_MAX:
                    return self.err(400, "bad_request", f"max_bytes must be between 1 and {FILE_MAX}.")
                data = self.files.get((ws, path))
                if data is None:
                    return self.err(404, "not_found", "No such file in the workspace.")
                return Response(data[:mb], media_type="application/octet-stream",
                                headers={"X-WH-Size": str(len(data)), "X-WH-Truncated": "1" if len(data) > mb else "0"})
            if m == "DELETE":
                if (ws, path) in self.files:
                    del self.files[(ws, path)]
                    return JSONResponse({"path": path, "deleted": True, "kind": "file"})
                under = [k for k in self.files if k[0] == ws and k[1].startswith(path + "/")]
                if not under:
                    return self.err(404, "not_found", "No such file in the workspace.")
                for k in under:
                    del self.files[k]
                return JSONResponse({"path": path, "deleted": True, "kind": "dir"})
        if op == "tree" and m == "GET":
            depth = int(q.get("depth") or 1)
            if not 1 <= depth <= 6:
                return self.err(400, "bad_request", "depth must be between 1 and 6.")
            pre = path + "/" if path else ""
            mine = {p: b for (w, p), b in self.files.items() if w == ws and p.startswith(pre)}
            if path and not mine:
                return self.err(404, "not_found", "No such directory in the workspace.")
            entries: dict[str, dict] = {}
            for p, b in mine.items():
                segs = p[len(pre):].split("/")
                for i in range(1, min(len(segs), depth) + 1):
                    sub = pre + "/".join(segs[:i])
                    t = self.mtimes.get((ws, p), 1.0)
                    if i == len(segs):
                        entries[sub] = {"path": sub, "kind": "file", "size": len(b), "mtime": t}
                    else:
                        d = entries.setdefault(sub, {"path": sub, "kind": "dir", "size": 0, "mtime": t})
                        d["mtime"] = max(d["mtime"], t)
            return JSONResponse({"path": path, "entries": sorted(entries.values(), key=lambda e: e["path"]), "truncated": False})
        if op == "move" and m == "POST":
            src, dst = j.get("from", ""), j.get("to", "")
            if (ws, src) not in self.files:
                return self.err(404, "not_found", "No such file in the workspace.")
            if (ws, dst) in self.files and not j.get("overwrite"):
                return self.err(409, "conflict", "The destination already exists.")
            self.files[(ws, dst)] = self.files.pop((ws, src))
            self.mtimes[(ws, dst)] = self.mtimes.pop((ws, src), time.time())
            return JSONResponse({"from": src, "to": dst})
        return self.err(404, "not_found", "no route")

    async def _sessions(self, m, parts, q, j):
        if len(parts) == 1 and m == "POST":
            await self._wait("session")
            ws = j.get("workspace")
            if ws not in self.workspaces:
                return self.err(404, "not_found", "No such workspace.")
            if j.get("template", "work") not in ("work", "browser"):
                return self.err(400, "bad_request", "Unknown template.")
            sid = "s-" + secrets.token_hex(12)
            now = time.time()
            self.sessions[sid] = {"id": sid, "state": "running", "workspace": ws, "instance": self.workspaces[ws]["instance"],
                                  "template": j.get("template", "work"), "network": j.get("network", "none"),
                                  "mem_mb": j.get("mem_mb", 2048), "cpus": j.get("cpus", 2.0), "pids": 512,
                                  "ttl_s": j.get("ttl_s", 3600), "deadline": now + float(j.get("ttl_s", 3600)), "created_at": now,
                                  "last_used_at": now, "labels": dict(j.get("labels") or {}), "ended_at": None, "end_reason": None,
                                  "url": "about:blank", "title": ""}
            return JSONResponse(self._session_view(sid), status_code=201)
        if len(parts) == 1 and m == "GET":
            out = []
            for s in self.sessions.values():
                if q.get("workspace") and s["workspace"] != q["workspace"]:
                    continue
                if q.get("state") and s["state"] != q["state"]:
                    continue
                if q.get("label"):
                    k, _, v = q["label"].partition("=")
                    if s["labels"].get(k) != v:
                        continue
                out.append(self._session_view(s["id"]))
            return JSONResponse({"sessions": out})
        sid = parts[1]
        s = self.sessions.get(sid)
        if s is None:
            return self.err(404, "not_found", "No such session.")
        if len(parts) == 2 and m == "GET":
            return JSONResponse(self._session_view(sid))
        if len(parts) == 2 and m == "DELETE":
            await self._wait("session")
            if s["state"] == "running":
                s.update(state="closed", ended_at=time.time(), end_reason="closed")
                self.closed.append(sid)
                for xid in self.running(sid):
                    self.execs[xid]["cancelled_at"] = time.time()
            return JSONResponse(self._session_view(sid))
        if len(parts) == 3 and parts[2] == "exec" and m == "POST":
            await self._wait("exec")
            if s["state"] != "running":
                return self.err(409, "conflict", f"The session is {s['state']}.")
            shell, argv = j.get("shell"), j.get("argv")
            if (shell is None) == (argv is None):
                return self.err(400, "bad_request", "Give exactly one of argv or shell.")
            cwd = j.get("cwd", "/work")
            if not str(cwd).startswith(("/work", "/tmp", "/home/work")):
                return self.err(400, "bad_request", "cwd must be under /work, /tmp or /home/work.")
            if not 1 <= int(j.get("timeout_s", 600)) <= 7200:
                return self.err(400, "bad_request", "timeout_s must be between 1 and 7200.")
            key = j.get("idempotency_key")
            if key is not None and not IDEM.match(str(key)):
                return self.err(400, "bad_request", "Invalid idempotency key.")
            with self.lock:
                for x in self.execs.values():
                    if key and x["key"] == key and x["session"] == sid:
                        if (x["shell"], x["argv"]) != (shell, argv):
                            return self.err(409, "idempotency_conflict", "This idempotency key was used for a different command.")
                        return JSONResponse({"exec_id": x["id"], "existing": True, "state": self._view(x)[0]})
                recs, code = self.program(self, s["workspace"], shell, argv)
                dur = max([at for at, _s, _t in recs] + [0.0]) + 0.02
                if shell and shell.strip().startswith("sleep"):
                    dur = max(dur, sum(float(p.split()[1]) for p in shell.split("&&") if p.strip().startswith("sleep ")))
                xid = "x-" + secrets.token_hex(12)
                self.execs[xid] = {"id": xid, "session": sid, "key": key, "shell": shell, "argv": argv, "cwd": cwd,
                                   "start": time.time(), "dur": dur, "records": recs, "exit": code, "cancelled_at": None}
                self.started.append({"exec_id": xid, "session": sid, "shell": shell, "argv": argv, "key": key,
                                     "at": time.time()})
            s["last_used_at"] = time.time()
            return JSONResponse({"exec_id": xid, "existing": False, "state": "running"})
        if len(parts) == 3 and parts[2] == "browser" and m == "POST":
            await self._wait("browser")
            if s["template"] != "browser":
                return self.err(400, "bad_request", "This session has no browser (use template 'browser').")
            if s["state"] != "running":
                return self.err(409, "conflict", f"The session is {s['state']}.")
            return self._browser(s, j)
        return self.err(404, "not_found", "no route")

    def _session_view(self, sid: str) -> dict:
        s = self.sessions[sid]
        return {k: v for k, v in s.items() if k not in ("url", "title")} | {"execs_running": len(self.running(sid))}

    def _browser(self, s: dict, j: dict):
        act = j.get("action")
        self.browser_log.append((s["id"], dict(j)))
        if act == "goto":
            url = str(j.get("url") or "")
            if not url.startswith(("http://", "https://")):
                return self.err(400, "browser_error", "Only http and https pages can be opened.")
            s["url"] = url
            s["title"] = self.pages.get(url, {}).get("title") or f"A page on {urlsplit(url).hostname}"
            return JSONResponse({"url": url, "title": s["title"], "status": self.pages.get(url, {}).get("status", 200)})
        if act == "screenshot":
            return JSONResponse({"url": s["url"], "title": s["title"], "screenshot_b64": PNG_1PX, "screenshot_format": "png"})
        if act == "extract":
            p = self.pages.get(s["url"]) or {"text": f"Text of {s['url']}.", "links": []}
            links = [({"text": x.get("text", ""), "href": x.get("url") or x.get("href")} if isinstance(x, dict) else
                      {"text": "", "href": x}) for x in p.get("links") or []]
            return JSONResponse({"url": s["url"], "title": s["title"], "text": p["text"], "links": links})
        if act in ("click", "type", "press", "scroll", "back", "wait"):
            return JSONResponse({"url": s["url"], "title": s["title"]})
        return self.err(400, "bad_request", "Unknown browser action.")


# ---------------------------------------------------------------------------------------------------------------------------
# Serving it
# ---------------------------------------------------------------------------------------------------------------------------

def serve(tmp, *, caps: dict | None = None, program=None, port: int | None = None) -> SimpleNamespace:
    """Start a FakeWorkhost over TLS on 127.0.0.1 in a daemon thread. -> SimpleNamespace(fake, url, ca, keyf, key, tmp,
    other_ca, stop()). The HMAC key file is 0600 (the client refuses anything looser)."""
    key = secrets.token_bytes(32)
    keyf = tmp / "workhost-hmac.key"
    keyf.write_text(key.hex())
    os.chmod(keyf, 0o600)
    tls = make_tls(tmp)
    other = make_tls(tmp, cn="someone-else")
    fake = FakeWorkhost(key, caps=caps, program=program)
    port = port or free_port()
    srv = uvicorn.Server(uvicorn.Config(fake.app, host="127.0.0.1", port=port, log_level="error",
                                        ssl_certfile=tls["server.pem"], ssl_keyfile=tls["server.key"]))
    t = threading.Thread(target=srv.run, daemon=True, name="fake-workhost")
    t.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("the fake workhost did not start")

    def stop():
        srv.should_exit = True
        t.join(5)
    return SimpleNamespace(fake=fake, url=f"https://127.0.0.1:{port}", ca=tls["ca.pem"], other_ca=other["ca.pem"],
                           keyf=str(keyf), key=key, tmp=tmp, stop=stop, port=port)
