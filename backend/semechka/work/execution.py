"""Where Semechka Work runs commands (PLAN.md 2, 5.2): the Aurora execution host, or the Spark's no-network sandbox.

  WorkhostClient       ExecBackend + ResearchClient for semechka-workhost (workhost/API.md): HTTPS with the host's own
                       pinned CA (work2.exec_ca_file), every request HMAC-signed with work2.exec_key_file. Persistent
                       workspaces, sessions, streamed execs, network, browser, search and fetch.
  SparkSandboxBackend  Tier B: the existing one-shot sandbox (sandbox_svc) on the Spark. Only "exec" of Python code or
                       one allow-listed tool, no shell, no network, no persistent files. Uses the same admission as the
                       agent tools (the server-wide gate and the measured-free-memory check).
  get_backend(st, s) / get_research(st, s) / status(st, s) / astatus(st, s)

Errors are ExecUnavailable (contracts) with a message that is safe to show; ExecRefused adds the host's code and HTTP
status. Key material is read from its file, used for signing and never logged, shown or put in an exception.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import ssl
import threading
import time
import urllib.parse
from typing import AsyncIterator

from .contracts import ExecResult, ExecUnavailable, FileEntry

API = "/v1"
GET_RETRIES = (0.5, 1.5)                     # back-off before each retry of an idempotent GET
RETRY_STATUS = {502, 503, 504}
ALL_CAPS = {"exec", "persistent", "network", "browser", "search", "fetch"}
HOST_FILE_MAX_BYTES = 64 * 1024 * 1024        # workhost file_max_bytes: the most one file read or write may carry


class ExecRefused(ExecUnavailable):
    """The execution host answered and refused or failed the request. `code` is the host's error code (workhost/API.md
    section 2, e.g. capacity, quota_exceeded, not_found, bad_request); `status` its HTTP status."""

    def __init__(self, message: str, *, code: str = "error", status: int = 0):
        super().__init__(message)
        self.code, self.status = code, status


class HostNotFound(ExecRefused, LookupError):
    """404 not_found: the host has no such workspace, file, session or command. Also a LookupError, so callers written against
    the ExecBackend protocol (which raises LookupError / FileNotFoundError) handle the real client the same way."""


class FileMissing(HostNotFound, FileNotFoundError):
    """No such file or folder in the workspace (or no such workspace yet)."""


class SessionGone(HostNotFound):
    """The container session is unknown (404) or no longer running (409 conflict): open a fresh one."""


def _refusal(status: int, code: str, msg: str) -> ExecRefused:
    return (HostNotFound if status == 404 else ExecRefused)(msg, code=code, status=status)


def _read_key(path: str) -> bytes:
    """Hex key file, at least 32 bytes, not readable by group/others (same rule as the host)."""
    try:
        st = os.stat(path)
        if st.st_mode & 0o077:
            raise ExecUnavailable("The execution host key file must not be readable by other accounts (chmod 600).")
        with open(path) as f:
            key = bytes.fromhex(f.read().strip())
    except ExecUnavailable:
        raise
    except (OSError, ValueError):
        raise ExecUnavailable("The execution host key file is missing or unreadable.") from None
    if len(key) < 32:
        raise ExecUnavailable("The execution host key is too short.")
    return key


def sign(key: bytes, method: str, path: str, query: str, ts: str, nonce: str, body: bytes) -> str:
    """X-WH-Sig of workhost/API.md section 1."""
    canon = "\n".join([method.upper(), path, query, ts, nonce, hashlib.sha256(body).hexdigest()]).encode()
    return hmac.new(key, canon, hashlib.sha256).hexdigest()


def _safe_message(status: int, data) -> tuple[str, str]:
    d = data.get("detail") if isinstance(data, dict) else None
    if isinstance(d, dict) and isinstance(d.get("code"), str):
        return str(d["code"])[:40], str(d.get("message") or "The execution host refused the request.")[:300]
    return "http_error", f"The execution host answered with HTTP {status}."


# ---------------------------------------------------------------------------------------------------------------------------
# Aurora execution host
# ---------------------------------------------------------------------------------------------------------------------------

class WorkhostClient:
    """ExecBackend and ResearchClient over the signed HTTPS API. Safe to share between tasks (no connection state kept:
    each call opens its own pooled client, so it works from any event loop)."""

    name = "aurora"

    def __init__(self, base_url: str, ca_file: str, key_file: str, instance: str, *, timeout: float = 30.0):
        u = urllib.parse.urlsplit(base_url or "")
        if u.scheme != "https" or not u.hostname:
            raise ExecUnavailable("The execution host address must be an https:// URL.")
        if not instance or not all(c.isalnum() or c in "_-" for c in instance) or len(instance) > 32:
            raise ExecUnavailable("Set work2.instance (letters, digits, '_' and '-') before using the execution host.")
        self.base = f"https://{u.netloc}"
        self.instance = instance
        self.timeout = timeout
        self._key = _read_key(key_file)
        self.key_id = "k-" + hashlib.sha256(self._key).hexdigest()[:12]
        try:
            self._ssl = ssl.create_default_context(cafile=ca_file)
        except (OSError, ssl.SSLError):
            raise ExecUnavailable("The execution host certificate file is missing or not a PEM certificate.") from None
        self.capabilities: set[str] = set(ALL_CAPS)      # narrowed by capacity() to what the host offers right now

    def __repr__(self) -> str:                           # never the key
        return f"WorkhostClient({self.base}, instance={self.instance}, key={self.key_id})"

    # ---- transport ----
    def _headers(self, method: str, path: str, query: str, body: bytes) -> dict:
        ts, nonce = str(int(time.time())), secrets.token_hex(12)
        return {"X-WH-Key": self.key_id, "X-WH-Ts": ts, "X-WH-Nonce": nonce,
                "X-WH-Sig": sign(self._key, method, path, query, ts, nonce, body)}

    def _client(self, timeout: float | None):
        import httpx
        return httpx.AsyncClient(verify=self._ssl, timeout=httpx.Timeout(timeout or self.timeout, connect=10.0),
                                 follow_redirects=False, trust_env=False)

    def _prepare(self, method: str, path: str, params: dict | None, body: bytes, ctype: str | None) -> tuple[str, dict]:
        """URL and signed headers. The query string is encoded here once and sent exactly as signed."""
        full = API + path
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None}, quote_via=urllib.parse.quote)
        headers = self._headers(method, full, query, body)          # fresh timestamp and nonce every time
        if ctype:
            headers["Content-Type"] = ctype
        return self.base + full + (f"?{query}" if query else ""), headers

    async def _request(self, method: str, path: str, *, params: dict | None = None, json_body=None, data: bytes | None = None,
                       timeout: float | None = None, raw: bool = False):
        """One signed call. Only GETs are retried (connect errors, timeouts, 502/503/504); a POST may have taken effect, so
        it is never repeated here (exec start carries an idempotency key for the caller's own retry)."""
        import httpx
        body = json.dumps(json_body).encode() if json_body is not None else (data or b"")
        ctype = "application/json" if json_body is not None else ("application/octet-stream" if data is not None else None)
        attempts = (0.0, *GET_RETRIES) if method == "GET" else (0.0,)
        last: Exception | None = None
        for n, delay in enumerate(attempts):
            if delay:
                await asyncio.sleep(delay)
            url, headers = self._prepare(method, path, params, body, ctype)
            try:
                async with self._client(timeout) as c:
                    r = await c.request(method, url, content=body if body or method in ("POST", "PUT") else None,
                                        headers=headers)
            except httpx.ConnectError as e:
                if "CERTIFICATE" in str(e).upper():
                    raise ExecUnavailable("The execution host's certificate is not the pinned one.") from None
                last = e
                continue
            except httpx.HTTPError as e:            # timeouts, protocol errors, a dropped connection
                last = e
                continue
            if r.status_code >= 400:
                code, msg = _safe_message(r.status_code, self._json(r))
                last = _refusal(r.status_code, code, msg)
                if r.status_code in RETRY_STATUS and n < len(attempts) - 1:
                    continue
                raise last
            if raw:
                return r
            out = self._json(r)
            if out is None:
                raise ExecRefused("The execution host returned an unreadable answer.", code="bad_reply", status=r.status_code)
            return out
        if isinstance(last, ExecRefused):
            raise last
        if isinstance(last, httpx.TimeoutException):
            raise ExecUnavailable("The execution host did not answer in time.")
        raise ExecUnavailable("The execution host is not reachable.")

    @staticmethod
    def _json(r):
        try:
            return r.json()
        except ValueError:
            return None

    # ---- ExecBackend ----
    async def capacity(self) -> dict:
        cap = await self._request("GET", "/capacity")
        caps = {"exec", "persistent"}
        if cap.get("egress"):
            caps.add("network")
        for k in ("browser", "search", "fetch"):
            if cap.get(k):
                caps.add(k)
        self.capabilities = caps
        return cap

    async def ensure_workspace(self, workspace_id: str, *, quota_mb: int = 5120) -> None:
        await self._request("PUT", f"/workspaces/{_seg(workspace_id)}", json_body={"instance": self.instance, "quota_mb": quota_mb})

    async def delete_workspace(self, workspace_id: str, *, force: bool = False) -> None:
        await self._request("DELETE", f"/workspaces/{_seg(workspace_id)}", params={"force": "1" if force else None})

    async def open_session(self, workspace_id: str, *, template: str = "work", network: str = "none", mem_mb: int = 2048,
                           cpus: float = 2.0, ttl_s: int = 3600, labels: dict | None = None) -> str:
        body = {"workspace": workspace_id, "template": template, "network": network, "mem_mb": mem_mb, "cpus": cpus,
                "ttl_s": ttl_s, "labels": labels or {}}
        try:
            r = await self._request("POST", "/sessions", json_body=body, timeout=120)
        except HostNotFound:                       # the workspace does not exist on the host yet (first browser, new host)
            await self.ensure_workspace(workspace_id)
            r = await self._request("POST", "/sessions", json_body=body, timeout=120)
        return r["id"]

    async def session(self, session_id: str) -> dict:
        return await self._request("GET", f"/sessions/{_seg(session_id)}")

    async def list_sessions(self, *, label: str | None = None, workspace: str | None = None, state: str | None = None) -> list[dict]:
        return (await self._request("GET", "/sessions", params={"label": label, "workspace": workspace, "state": state}))["sessions"]

    async def close_session(self, session_id: str) -> None:
        try:
            await self._request("DELETE", f"/sessions/{_seg(session_id)}", timeout=90)
        except ExecRefused as e:
            if e.code != "not_found":              # closing what is already gone is done
                raise

    async def exec(self, session_id: str, *, shell: str | None = None, argv: list[str] | None = None, cwd: str = "/work",
                   env: dict | None = None, timeout_s: int = 600, idempotency_key: str | None = None) -> str:
        body: dict = {"cwd": cwd, "env": env or {}, "timeout_s": timeout_s}
        if shell is not None:
            body["shell"] = shell
        if argv is not None:
            body["argv"] = argv
        if idempotency_key:
            body["idempotency_key"] = idempotency_key
        try:
            r = await self._request("POST", f"/sessions/{_seg(session_id)}/exec", json_body=body, timeout=60)
        except HostNotFound as e:
            raise SessionGone(str(e), code=e.code, status=e.status) from None
        except ExecRefused as e:
            if e.status == 409 and e.code == "conflict":      # "The session is closed/expired/...": not an idempotency clash
                raise SessionGone(str(e), code=e.code, status=e.status) from None
            raise
        return r["exec_id"]

    async def exec_status(self, exec_id: str) -> ExecResult:
        try:
            r = await self._request("GET", f"/exec/{_seg(exec_id)}")
        except HostNotFound:                       # the host no longer knows the command (ExecBackend protocol: state 'lost')
            return ExecResult(exec_id=exec_id, state="lost")
        end = r.get("ended") or time.time()
        return ExecResult(exec_id=r["exec_id"], state=r["state"], exit_code=r.get("exit_code"), stdout=r.get("stdout_tail", ""),
                          stderr=r.get("stderr_tail", ""), truncated=bool(r.get("truncated")),
                          seconds=round(max(0.0, end - (r.get("started") or end)), 2))

    async def exec_detail(self, exec_id: str) -> dict:
        """Everything the host reports (signal, timed_out, cancelled, oom_killed, output_bytes...)."""
        return await self._request("GET", f"/exec/{_seg(exec_id)}")

    async def exec_events(self, exec_id: str, offset: int = 0, *, max_reconnects: int = 5) -> AsyncIterator[dict]:
        """Live output records {"offset","next","stream","text"} from `offset`, then one {"end": <status>}. When the
        connection drops it reconnects from the last offset; a re-attach after a Semechka restart passes the saved one."""
        import httpx
        path, failures = f"/exec/{_seg(exec_id)}/stream", 0
        while True:
            url, headers = self._prepare("GET", path, {"offset": offset or None}, b"", None)
            try:
                # read timeout 60 s: the host sends a keep-alive comment every 15 s while the command is quiet
                async with httpx.AsyncClient(verify=self._ssl, timeout=httpx.Timeout(60.0, connect=10.0), trust_env=False) as c:
                    async with c.stream("GET", url, headers=headers) as r:
                        if r.status_code >= 400:
                            await r.aread()
                            code, msg = _safe_message(r.status_code, self._json(r))
                            raise _refusal(r.status_code, code, msg)
                        ev, data = "message", None
                        async for line in r.aiter_lines():
                            if line.startswith("event: "):
                                ev = line[7:].strip()
                            elif line.startswith("data: "):
                                try:
                                    data = json.loads(line[6:])
                                except ValueError:
                                    data = None
                            elif line == "" and data is not None:
                                if ev == "output":
                                    offset = int(data["next"])
                                    failures = 0
                                    yield data
                                elif ev == "end":
                                    yield {"end": data}
                                    return
                                ev, data = "message", None
            except httpx.ConnectError as e:
                if "CERTIFICATE" in str(e).upper():
                    raise ExecUnavailable("The execution host's certificate is not the pinned one.") from None
            except httpx.HTTPError:
                pass
            failures += 1                           # the stream ended without 'end' (host restart, 30 min cap, network)
            if failures > max_reconnects:
                raise ExecUnavailable("The output stream of the command kept breaking off.")
            await asyncio.sleep(min(10.0, 0.5 * 2 ** failures))

    async def exec_stream(self, exec_id: str, offset: int = 0) -> AsyncIterator[str]:
        """Text chunks (stdout and stderr in order) until the command ends."""
        async for ev in self.exec_events(exec_id, offset):
            if "text" in ev:
                yield ev["text"]

    async def exec_cancel(self, exec_id: str) -> None:
        await self._request("POST", f"/exec/{_seg(exec_id)}/cancel")

    async def _files(self, coro):
        """A workspace file call: 404 (no such file, folder or workspace) is FileMissing, also a FileNotFoundError."""
        try:
            return await coro
        except FileMissing:
            raise
        except HostNotFound as e:
            raise FileMissing(str(e), code=e.code, status=e.status) from None

    async def list_files(self, workspace_id: str, path: str = "", depth: int = 1) -> list[FileEntry]:
        r = await self._files(self._request("GET", f"/workspaces/{_seg(workspace_id)}/tree",
                                            params={"path": path or None, "depth": depth}))
        return [FileEntry(path=e["path"], kind=e["kind"], size=int(e.get("size") or 0), mtime=float(e.get("mtime") or 0))
                for e in r.get("entries", [])]

    async def read_file(self, workspace_id: str, path: str, max_bytes: int = 2_000_000) -> bytes:
        """Up to max_bytes of the file. The host serves at most HOST_FILE_MAX_BYTES per request (it refuses a larger
        max_bytes with 400), so a larger ask is clamped; a file cut by that clamp is refused as too_large rather than
        returned short, because callers ask for limit + 1 bytes to tell 'too large' from 'fits'."""
        n = max(1, min(int(max_bytes), HOST_FILE_MAX_BYTES))
        r = await self._files(self._request("GET", f"/workspaces/{_seg(workspace_id)}/file",
                                            params={"path": path, "max_bytes": n}, raw=True, timeout=120))
        if n < max_bytes and r.headers.get("X-WH-Truncated") == "1":
            raise ExecRefused(f"The file is larger than the execution host serves in one piece ({HOST_FILE_MAX_BYTES // 1048576} MiB).",
                              code="too_large", status=413)
        return r.content

    async def write_file(self, workspace_id: str, path: str, data: bytes) -> None:
        put = lambda: self._request("PUT", f"/workspaces/{_seg(workspace_id)}/file", params={"path": path},  # noqa: E731
                                    data=bytes(data), timeout=120)
        try:
            await put()
        except HostNotFound:                       # no workspace on the host yet: create it, then write once more
            await self.ensure_workspace(workspace_id)
            await self._files(put())

    async def delete_file(self, workspace_id: str, path: str) -> None:
        await self._files(self._request("DELETE", f"/workspaces/{_seg(workspace_id)}/file", params={"path": path}))

    async def move_file(self, workspace_id: str, src: str, dst: str, *, overwrite: bool = False) -> None:
        await self._files(self._request("POST", f"/workspaces/{_seg(workspace_id)}/move",
                                        json_body={"from": src, "to": dst, "overwrite": overwrite}))

    async def browser(self, session_id: str, action: dict) -> dict:
        return await self._request("POST", f"/sessions/{_seg(session_id)}/browser", json_body=action, timeout=120)

    # ---- ResearchClient ----
    async def search(self, q: str, *, categories: str | None = None, time_range: str | None = None,
                     language: str | None = None, page: int = 1) -> dict:
        body = {"q": q, "page": page}
        for k, v in (("categories", categories), ("time_range", time_range), ("language", language)):
            if v is not None:
                body[k] = v
        return await self._request("POST", "/search", json_body=body, timeout=90)

    async def fetch(self, url: str, *, max_bytes: int = 5_000_000, render: bool = False) -> dict:
        return await self._request("POST", "/fetch", json_body={"url": url, "max_bytes": max_bytes, "render": render}, timeout=180)

    # ---- health ----
    async def health(self) -> bool:
        try:
            async with self._client(5) as c:
                r = await c.get(self.base + "/health")
            return r.status_code == 200
        except Exception:  # noqa: BLE001 - any failure = not healthy
            return False


def _seg(v: str) -> str:
    """One URL path segment (ids are [A-Za-z0-9_-] on the host; anything else is refused there, never re-routed here)."""
    if not isinstance(v, str) or not v or "/" in v or v in (".", ".."):
        raise ExecRefused("Invalid id.", code="bad_request", status=400)
    return urllib.parse.quote(v, safe="")


# ---------------------------------------------------------------------------------------------------------------------------
# Spark sandbox (Tier B)
# ---------------------------------------------------------------------------------------------------------------------------

class SparkSandboxBackend:
    """The one-shot no-network sandbox as an ExecBackend with capabilities {"exec"} only.

    A 'session' is just a handle (no container stays up); each exec starts a fresh sandbox container, runs either Python
    (argv ["python3", "-c", code]) or one allow-listed tool (agent_svc.SHELL_ALLOW), and returns. There is no shell, no
    network, no environment, no persistent workspace and no live output (the result arrives when the command ends). Exec
    records live in this process only: after a Semechka restart an earlier exec reports state "lost"."""

    name = "spark"
    capabilities = {"exec"}
    MAX_RECORDS = 200

    def __init__(self, host: str, image: str, ceiling, max_concurrent: int, reserve_mb: int):
        self.host, self.image, self.ceiling = host, image, ceiling
        self.max_concurrent, self.reserve_mb = max(1, max_concurrent), reserve_mb
        self._execs: dict[str, dict] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _refuse(msg: str, code: str = "unsupported") -> ExecRefused:
        return ExecRefused(msg, code=code, status=400)

    async def capacity(self) -> dict:
        from .. import sandbox_svc as SB
        from .. import usage_svc
        ok, detail = await asyncio.to_thread(SB.available, self.host, self.image)
        free = usage_svc.mem_available_mb()
        running = sum(1 for x in self._execs.values() if x["state"] == "running")
        return {"backend": "spark", "available": ok, "detail": detail if not ok else "ready", "running": running,
                "max_running": self.max_concurrent, "mem_free_mb": free, "mem_needed_mb": self.ceiling.memory_mb + self.reserve_mb,
                "templates": [], "egress": False, "search": False, "fetch": False, "browser": False}

    async def ensure_workspace(self, workspace_id: str, *, quota_mb: int = 5120) -> None:
        return None                                   # nothing persists between sandbox calls

    async def open_session(self, workspace_id: str, *, template: str = "work", network: str = "none", mem_mb: int = 2048,
                           cpus: float = 2.0, ttl_s: int = 3600, labels: dict | None = None) -> str:
        if template != "work":
            raise self._refuse("The Spark sandbox has no browser.")
        if network != "none":
            raise self._refuse("The Spark sandbox has no network access.")
        return "sb-session-" + secrets.token_hex(8)

    async def close_session(self, session_id: str) -> None:
        return None

    def _spec(self, shell: str | None, argv: list[str] | None, cwd: str, env: dict | None) -> dict:
        from ..agent_svc import SHELL_ALLOW
        if shell is not None:
            raise self._refuse("The Spark sandbox runs Python code or one allow-listed tool, not shell commands.")
        if env:
            raise self._refuse("The Spark sandbox does not take environment variables.")
        if cwd not in ("/work", "/work/", ""):
            raise self._refuse("The Spark sandbox always runs in /work.")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise self._refuse("Give argv.", "bad_request")
        if len(argv) == 3 and argv[0] in ("python", "python3") and argv[1] == "-c":
            if not argv[2].strip() or len(argv[2]) > 60000:
                raise self._refuse("Python code must be 1-60,000 characters.", "bad_request")
            return {"mode": "python", "code": argv[2]}
        if argv[0] in SHELL_ALLOW and len(argv) <= 60 and all(0 < len(a) <= 400 for a in argv):
            return {"mode": "tool", "argv": argv}
        raise self._refuse("The Spark sandbox runs python3 -c <code> or one of: " + ", ".join(sorted(SHELL_ALLOW)) + ".")

    def _admit(self, need_mb: int, wait_s: float = 60.0) -> None:
        """Same rule as the agent tools (agent_svc._admit_memory): wait up to a minute for measured headroom."""
        from .. import usage_svc
        deadline = time.monotonic() + wait_s
        while True:
            free = usage_svc.mem_available_mb()
            if free is None or free >= need_mb + self.reserve_mb:
                return
            if time.monotonic() > deadline:
                raise ExecUnavailable(f"The Spark is short of memory right now ({free} MB free, {need_mb + self.reserve_mb} MB "
                                      "needed); try again later.")
            time.sleep(2)

    def _run_blocking(self, xid: str, spec: dict, lim) -> None:
        from .. import agent_svc, sandbox_svc as SB
        rec = self._execs[xid]
        sem = agent_svc._SANDBOX_GATE.setdefault(self.max_concurrent, threading.BoundedSemaphore(self.max_concurrent))
        try:
            with sem:                                 # the whole server shares the agent tools' sandbox slots
                if rec.get("cancel"):
                    raise ExecUnavailable("Cancelled before it started.")
                self._admit(lim.memory_mb)
                rec["phase"] = "running"
                res = SB.run(self.host, self.image, spec, {}, lim, job_label=xid)
            rec.update(state="done", exit_code=res.exit, stdout=res.stdout, stderr=res.stderr, files=res.files,
                       timed_out=res.timed_out, killed=res.killed, truncated=bool(res.files_truncated))
        except SB.SandboxError as e:
            rec.update(state="done", exit_code=125, stderr=str(e))
        except ExecUnavailable as e:
            rec.update(state="done", exit_code=125, stderr=str(e))
        except Exception as e:  # noqa: BLE001 - recorded; the message stays generic
            rec.update(state="done", exit_code=125, stderr=f"The sandbox failed ({type(e).__name__}).")
        finally:
            rec["ended"] = time.time()

    async def exec(self, session_id: str, *, shell: str | None = None, argv: list[str] | None = None, cwd: str = "/work",
                   env: dict | None = None, timeout_s: int = 600, idempotency_key: str | None = None) -> str:
        from .. import sandbox_svc as SB
        spec = self._spec(shell, argv, cwd, env)
        lim = SB.Limits(memory_mb=self.ceiling.memory_mb, cpus=self.ceiling.cpus, timeout_s=int(timeout_s)).clamp(self.ceiling)
        with self._lock:
            if idempotency_key and (session_id, idempotency_key) in self._keys:
                return self._keys[(session_id, idempotency_key)]
            xid = "sb-" + secrets.token_hex(12)
            self._execs[xid] = {"state": "running", "started": time.time(), "session": session_id}
            if idempotency_key:
                self._keys[(session_id, idempotency_key)] = xid
            self._trim()
        self._execs[xid]["task"] = asyncio.get_running_loop().run_in_executor(None, self._run_blocking, xid, spec, lim)
        return xid

    def _trim(self) -> None:
        done = [k for k, v in self._execs.items() if v["state"] != "running"]
        for k in done[: max(0, len(self._execs) - self.MAX_RECORDS)]:
            self._execs.pop(k, None)
        self._keys = {k: v for k, v in self._keys.items() if v in self._execs}

    async def exec_status(self, exec_id: str) -> ExecResult:
        rec = self._execs.get(exec_id)
        if rec is None:
            return ExecResult(exec_id=exec_id, state="lost")
        end = rec.get("ended") or time.time()
        return ExecResult(exec_id=exec_id, state=rec["state"], exit_code=rec.get("exit_code"), stdout=rec.get("stdout", ""),
                          stderr=rec.get("stderr", ""), truncated=bool(rec.get("truncated")), seconds=round(end - rec["started"], 2))

    def exec_files(self, exec_id: str) -> dict[str, bytes]:
        """Files the command saved under /work/out (the sandbox's only output channel besides stdout/stderr)."""
        return dict((self._execs.get(exec_id) or {}).get("files") or {})

    async def exec_stream(self, exec_id: str, offset: int = 0) -> AsyncIterator[str]:
        """No live output: waits for the end, then yields stdout and stderr once."""
        rec = self._execs.get(exec_id)
        if rec is None:
            return
        task = rec.get("task")
        if task is not None:
            await asyncio.shield(task)
        for part in (rec.get("stdout", ""), rec.get("stderr", "")):
            if part:
                yield part

    async def exec_cancel(self, exec_id: str) -> None:
        from .. import sandbox_svc as SB
        rec = self._execs.get(exec_id)
        if rec is None or rec["state"] != "running":
            return
        rec["cancel"] = True
        r = await asyncio.to_thread(SB._docker, self.host, "ps", "-q", "--filter", f"label=semechka.job={exec_id}", timeout=15)
        for cid in r.stdout.decode().split():
            await asyncio.to_thread(SB._docker, self.host, "kill", cid, timeout=15)

    async def list_files(self, workspace_id: str, path: str = "", depth: int = 1) -> list[FileEntry]:
        raise self._refuse("The Spark sandbox has no persistent workspace.")

    async def read_file(self, workspace_id: str, path: str, max_bytes: int = 2_000_000) -> bytes:
        raise self._refuse("The Spark sandbox has no persistent workspace.")

    async def write_file(self, workspace_id: str, path: str, data: bytes) -> None:
        raise self._refuse("The Spark sandbox has no persistent workspace.")

    async def delete_file(self, workspace_id: str, path: str) -> None:
        raise self._refuse("The Spark sandbox has no persistent workspace.")

    async def browser(self, session_id: str, action: dict) -> dict:
        raise self._refuse("The Spark sandbox has no browser.")


# ---------------------------------------------------------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------------------------------------------------------

_CACHE: dict[tuple, object] = {}
_CACHE_LOCK = threading.Lock()


def _setting(st, s, key: str, default=None):
    try:
        v = st.settings.deployment(s, key)
    except KeyError:                     # a key this build does not define
        return default
    return default if v in (None, "") else v


def _aurora(st, s) -> WorkhostClient | None:
    url = _setting(st, s, "work2.exec_url", "")
    if not url:
        return None
    ca, keyf, inst = _setting(st, s, "work2.exec_ca_file", ""), _setting(st, s, "work2.exec_key_file", ""), _setting(st, s, "work2.instance", "")
    try:
        mt = (os.stat(keyf).st_mtime_ns, os.stat(ca).st_mtime_ns)
    except OSError:
        raise ExecUnavailable("The execution host key or certificate file is missing.") from None
    k = ("aurora", url, ca, keyf, inst, mt)
    with _CACHE_LOCK:
        c = _CACHE.get(k)
        if c is None:
            for old in [x for x in _CACHE if x[0] == "aurora"]:
                _CACHE.pop(old, None)
            c = _CACHE[k] = WorkhostClient(url, ca, keyf, inst)
    return c  # type: ignore[return-value]


def _spark(st, s) -> SparkSandboxBackend | None:
    if not _setting(st, s, "sandbox.enabled", False):
        return None
    from .. import sandbox_svc as SB
    ceiling = SB.Limits(memory_mb=int(_setting(st, s, "sandbox.memory_mb", 1024)), cpus=float(_setting(st, s, "sandbox.cpus", 2.0)),
                        timeout_s=int(_setting(st, s, "sandbox.timeout_s", 120)))
    host, image = _setting(st, s, "sandbox.docker_host", ""), _setting(st, s, "sandbox.image", "")
    cap, reserve = int(_setting(st, s, "sandbox.max_concurrent", 2)), int(_setting(st, s, "sandbox.reserve_mb", 0))
    k = ("spark", host, image, ceiling.memory_mb, ceiling.cpus, ceiling.timeout_s, cap, reserve)
    with _CACHE_LOCK:
        b = _CACHE.get(k)
        if b is None:
            b = _CACHE[k] = SparkSandboxBackend(host, image, ceiling, cap, reserve)
    return b  # type: ignore[return-value]


def get_backend(st, s):
    """The ExecBackend Work should use, by work2.exec_backend: auto (Aurora when configured, else the Spark sandbox),
    aurora, spark or off. Raises ExecUnavailable (safe message) when the chosen one is not configured."""
    choice = _setting(st, s, "work2.exec_backend", "auto")
    if choice == "off":
        raise ExecUnavailable("Command execution for Work is turned off on this server.")
    if choice in ("auto", "aurora"):
        a = _aurora(st, s)
        if a is not None:
            return a
        if choice == "aurora":
            raise ExecUnavailable("The execution host is not configured (work2.exec_url).")
    sp = _spark(st, s)
    if sp is not None:
        return sp
    raise ExecUnavailable("No execution host is configured for Work, and the Spark sandbox is off.")


def get_research(st, s) -> WorkhostClient:
    """Web search and fetch run on the execution host only (hostile parsing stays off the Spark)."""
    if _setting(st, s, "work2.exec_backend", "auto") == "off":
        raise ExecUnavailable("Command execution for Work is turned off on this server.")
    a = _aurora(st, s)
    if a is None:
        raise ExecUnavailable("Web research needs the execution host (work2.exec_url).")
    return a


async def astatus(st, s) -> dict:
    """What an admin page shows: which backend, reachable or not, what it offers now. Never key material (the key id is
    the public fingerprint the host logs)."""
    out: dict = {"backend": None, "configured": False, "reachable": False, "capabilities": [], "capacity": None, "problems": []}
    try:
        b = get_backend(st, s)
    except ExecUnavailable as e:
        out["problems"].append(str(e))
        return out
    out.update(backend=b.name, configured=True)
    if isinstance(b, WorkhostClient):
        out.update(url=b.base, instance=b.instance, key_id=b.key_id)
    try:
        cap = await b.capacity()
        out.update(reachable=True if b.name == "aurora" else bool(cap.get("available")), capacity=cap,
                   capabilities=sorted(b.capabilities))
        out["problems"] += list(cap.get("problems") or ([] if cap.get("available", True) else [cap.get("detail", "")]))
    except ExecUnavailable as e:
        out["problems"].append(str(e))
    return out


def status(st, s) -> dict:
    """Synchronous astatus for code that is not async (runs its own short event loop in a worker thread)."""
    box: dict = {}

    def run() -> None:
        box["v"] = asyncio.run(astatus(st, s))
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(40)
    return box.get("v") or {"backend": None, "configured": False, "reachable": False, "capabilities": [], "capacity": None,
                            "problems": ["The status check did not finish in time."]}
