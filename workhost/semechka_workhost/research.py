"""Research pod: SearXNG + the research daemon, sharing one egress network namespace, no published ports.

The workhost reaches the daemon over a unix socket in a private directory (the only bind mount of that container); the
daemon reaches SearXNG on the pod's own loopback. Hostile HTML/PDF parsing happens in the research container, never here.
Started on first use, stopped when idle, stopped at once if the host egress policy is not active.
"""
from __future__ import annotations

import asyncio
import time

import httpx

from . import podman as P
from .config import Config
from .paths import PathError

TIME_RANGES = {"day", "week", "month", "year"}


class Research:
    def __init__(self, cfg: Config, sessions, log):
        self.cfg, self.sessions, self.log = cfg, sessions, log
        self._lock = asyncio.Lock()
        self.last_used = 0.0
        self.running = False
        self.sock = cfg.run_dir / "research" / "research.sock"

    def available(self) -> bool:
        imgs = self.sessions.images
        return self.cfg.research_enabled and self.cfg.searxng_image in imgs and self.cfg.research_image in imgs

    def reserved_mb(self) -> int:
        return (self.cfg.searxng_mem_mb + self.cfg.research_mem_mb) if self.running else 0

    async def _pod_state(self) -> str:
        r = await P.run(self.cfg, [self.cfg.podman, "pod", "inspect", "--format", "{{.State}}", P.RESEARCH_POD], timeout=20)
        return r.out.strip().lower() if r.rc == 0 else "missing"

    async def stop(self, reason: str) -> None:
        await P.run(self.cfg, [self.cfg.podman, "pod", "rm", "-f", "-t", "5", P.RESEARCH_POD], timeout=90)
        if self.running:
            self.log("research_stopped", reason=reason)
        self.running = False
        try:
            self.sock.unlink()
        except OSError:      # absent, or owned by the container user (the daemon replaces a stale socket itself)
            pass

    async def ensure(self) -> None:
        if not self.available():
            raise PathError(503, "research_unavailable", "Web research is not installed on the execution host.")
        if not self.sessions.egress_ok:
            raise PathError(503, "egress_unavailable", "Web research is unavailable: the host egress policy is not active.")
        async with self._lock:
            self.last_used = time.time()
            if self.running and await self._pod_state() == "running" and self.sock.exists():
                return
            if self.sessions.reserved_mb() - self.reserved_mb() + self.cfg.searxng_mem_mb + self.cfg.research_mem_mb > \
                    self.cfg.mem_budget_mb:
                raise PathError(503, "capacity", "The execution host has no memory left for web research right now.")
            await self.stop("restart")
            self.sessions.check_disk()
            await self.sessions.fs.call("sockdir")     # owned by the container user, reachable (x) by the service
            for argv in (P.research_pod_argv(self.cfg), P.searxng_argv(self.cfg), P.researchd_argv(self.cfg)):
                r = await P.run(self.cfg, argv, timeout=90)
                if r.rc != 0:
                    self.log("research_start_failed", step=argv[1:3], rc=r.rc, err=r.err[-300:])
                    await self.stop("start_failed")
                    raise PathError(503, "research_unavailable", "Web research could not be started.")
            self.running = True
            for _ in range(120):  # SearXNG takes a few seconds; the daemon answers /ready when it can reach it
                if self.sock.exists():
                    try:
                        if (await self._call("GET", "/ready", None, timeout=5)).get("ready"):
                            self.log("research_started")
                            return
                    except PathError:
                        pass
                await asyncio.sleep(0.5)
            await self.stop("not_ready")
            raise PathError(503, "research_unavailable", "Web research did not become ready.")

    async def _call(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        transport = httpx.AsyncHTTPTransport(uds=str(self.sock))
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://research", timeout=timeout) as c:
                r = await c.request(method, path, json=body)
        except httpx.TimeoutException:
            raise PathError(504, "timeout", "The research service did not answer in time.") from None
        except httpx.HTTPError:
            raise PathError(503, "research_unavailable", "The research service is not reachable.") from None
        try:
            data = r.json()
        except ValueError:
            raise PathError(502, "fetch_failed", "The research service returned an unreadable answer.") from None
        if r.status_code >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            code = str((err or {}).get("code", "fetch_failed"))[:40]
            msg = str((err or {}).get("message", "The request failed."))[:300]
            raise PathError(r.status_code if r.status_code in (400, 502, 504) else 502, code, msg)
        return data

    async def search(self, body: dict) -> dict:
        q = body.get("q")
        if not isinstance(q, str) or not 1 <= len(q.strip()) <= 500:
            raise PathError(400, "bad_request", "q must be 1-500 characters.")
        page = body.get("page", 1)
        if not isinstance(page, int) or not 1 <= page <= 10:
            raise PathError(400, "bad_request", "page must be 1-10.")
        tr = body.get("time_range")
        if tr is not None and tr not in TIME_RANGES:
            raise PathError(400, "bad_request", "time_range must be day, week, month or year.")
        cats, lang = body.get("categories"), body.get("language")
        for v in (cats, lang):
            if v is not None and (not isinstance(v, str) or len(v) > 100 or not all(ch.isalnum() or ch in ",-_ " for ch in v)):
                raise PathError(400, "bad_request", "categories/language are short lists of names.")
        await self.ensure()
        self.last_used = time.time()
        return await self._call("POST", "/search", {"q": q.strip(), "page": page, "time_range": tr, "categories": cats,
                                                     "language": lang}, timeout=40)

    async def fetch(self, body: dict) -> dict:
        url = body.get("url")
        if not isinstance(url, str) or not 1 <= len(url) <= 4000 or not url.lower().startswith(("http://", "https://")):
            raise PathError(400, "bad_request", "url must be an http(s) address of at most 4000 characters.")
        mb = body.get("max_bytes", 5_000_000)
        if not isinstance(mb, int) or not 1 <= mb <= 20_000_000:
            raise PathError(400, "bad_request", "max_bytes must be 1..20000000.")
        render = bool(body.get("render", False))
        await self.ensure()
        self.last_used = time.time()
        return await self._call("POST", "/fetch", {"url": url, "max_bytes": mb, "render": render}, timeout=120)

    async def reap(self, egress_ok: bool) -> None:
        if not self.running:
            return
        if not egress_ok:
            await self.stop("egress_policy_inactive")
        elif time.time() - self.last_used > self.cfg.research_idle_stop_s:
            await self.stop("idle")
        elif await self._pod_state() not in ("running", "degraded"):
            await self.stop("pod_not_running")

    async def reconcile(self) -> None:
        """At start: a research pod left by a previous process is removed (it is recreated on demand)."""
        if await self._pod_state() != "missing":
            await self.stop("reconcile")

