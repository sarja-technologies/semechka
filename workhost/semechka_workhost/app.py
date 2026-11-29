"""HTTP API (workhost/API.md). Every request except /health passed AuthMiddleware (allowlist + HMAC) before routing."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import __version__
from . import podman as P
from .auth import AuthMiddleware, Verifier, load_keys
from .config import Config, ensure_dirs
from .execs import ExecManager, read_records
from .paths import PathError
from .research import Research
from .sessions import Sessions
from .store import Store

BROWSER_ACTIONS = {"goto", "click", "type", "press", "scroll", "back", "screenshot", "extract", "wait"}
BROWSER_FIELDS = {"url": str, "wait_until": str, "timeout_ms": int, "selector": str, "text": str, "x": (int, float),
                  "y": (int, float), "submit": bool, "key": str, "dx": (int, float), "dy": (int, float), "full_page": bool,
                  "max_chars": int, "ms": int}


def make_logger(level: str = "info"):
    def log(event: str, **kw) -> None:
        rec = {"ts": round(time.time(), 3), "event": event, **kw}
        sys.stderr.write(json.dumps(rec, default=str) + "\n")
        sys.stderr.flush()
    return log


class Service:
    def __init__(self, cfg: Config, log):
        self.cfg, self.log = cfg, log
        ensure_dirs(cfg)
        self.store = Store(cfg.db_path)
        self.execs = ExecManager(cfg, self.store, log)
        self.sessions = Sessions(cfg, self.store, self.execs, log)
        self.research = Research(cfg, self.sessions, log)
        self.sessions.research = self.research
        self.shutting_down = asyncio.Event()
        self._reaper: asyncio.Task | None = None

    async def startup(self) -> None:
        await self.sessions.refresh_images()
        await self.research.reconcile()
        stats = await self.sessions.reap()
        self.log("started", version=__version__, images=sorted(self.sessions.images), egress=self.sessions.egress_ok,
                 reconcile=stats, sessions_running=len(self.store.sessions(state="running")),
                 execs_running=len(self.execs.running()))
        self._reaper = asyncio.create_task(self._reap_loop())

    async def _reap_loop(self) -> None:
        n = 0
        while not self.shutting_down.is_set():
            try:
                await asyncio.wait_for(self.shutting_down.wait(), self.cfg.reaper_interval_s)
                return
            except asyncio.TimeoutError:
                pass
            try:
                n += 1
                if n % 10 == 0:
                    await self.sessions.refresh_images()
                stats = await self.sessions.reap()
                if any(stats.values()):
                    self.log("reaped", **stats)
            except Exception as e:  # noqa: BLE001 - the reaper must survive one bad pass
                self.log("reaper_error", error=type(e).__name__, detail=str(e)[:200])

    async def shutdown(self) -> None:
        self.shutting_down.set()
        if self._reaper:
            self._reaper.cancel()
        self.store.close()
        self.log("stopped")


async def _json(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise PathError(400, "bad_request", "The body is not valid JSON.") from None
    if not isinstance(body, dict):
        raise PathError(400, "bad_request", "The body must be a JSON object.")
    return body


def _int(v, name: str, lo: int, hi: int, default: int) -> int:
    if v is None or v == "":
        return default
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise PathError(400, "bad_request", f"{name} must be a whole number.") from None
    if not lo <= n <= hi:
        raise PathError(400, "bad_request", f"{name} must be between {lo} and {hi}.")
    return n


def create_app(cfg: Config, *, keys: dict[str, bytes] | None = None, log=None) -> FastAPI:
    log = log or make_logger(cfg.log_level)
    svc = Service(cfg, log)

    @asynccontextmanager
    async def lifespan(_app):
        await svc.startup()
        yield
        await svc.shutdown()

    app = FastAPI(title="semechka-workhost", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.svc = svc
    S, X, R = svc.sessions, svc.execs, svc.research

    @app.exception_handler(PathError)
    async def _path_error(_req, e: PathError):
        headers = {"Retry-After": "30"} if e.code == "capacity" else None
        return JSONResponse({"detail": {"code": e.code, "message": e.message}}, status_code=e.status, headers=headers)

    @app.exception_handler(Exception)
    async def _unexpected(req: Request, e: Exception):
        log("error", path=req.url.path, error=type(e).__name__)
        return JSONResponse({"detail": {"code": "internal", "message": "The execution host hit an internal error."}},
                            status_code=500)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        t0 = time.monotonic()
        resp = await call_next(request)
        if request.url.path not in ("/health", "/v1/health"):
            log("request", method=request.method, path=request.url.path, status=resp.status_code,
                ms=round((time.monotonic() - t0) * 1000, 1), key=getattr(request.state, "key_id", None) if hasattr(request, "state") else None)
        return resp

    # ---- health / capacity ----
    @app.get("/health")
    @app.get("/v1/health")
    async def health():
        return {"ok": True}

    @app.get("/v1/capacity")
    async def capacity():
        return S.capacity()

    # ---- workspaces ----
    @app.put("/v1/workspaces/{ws}")
    async def put_ws(ws: str, request: Request):
        b = await _json(request)
        return S.put_workspace(ws, b.get("instance", ""), b.get("quota_mb"))

    @app.get("/v1/workspaces/{ws}")
    async def get_ws(ws: str):
        return await asyncio.to_thread(S.get_workspace, ws)

    @app.delete("/v1/workspaces/{ws}")
    async def del_ws(ws: str, force: str = "0"):
        return await S.delete_workspace(ws, force in ("1", "true"))

    @app.get("/v1/workspaces/{ws}/tree")
    async def tree(ws: str, path: str = "", depth: str = "1", limit: str = "2000"):
        w = S.workspace(ws)
        entries, truncated = await asyncio.to_thread(w.tree, path, _int(depth, "depth", 1, 6, 1),
                                                     _int(limit, "limit", 1, 5000, 2000))
        return {"path": path, "entries": entries, "truncated": truncated}

    @app.get("/v1/workspaces/{ws}/file")
    async def get_file(ws: str, path: str = "", max_bytes: str = "2000000"):
        w = S.workspace(ws)
        data, size, trunc = await asyncio.to_thread(w.read, path, _int(max_bytes, "max_bytes", 1, cfg.file_max_bytes, 2_000_000))
        return Response(data, media_type="application/octet-stream",
                        headers={"X-WH-Size": str(size), "X-WH-Truncated": "1" if trunc else "0"})

    @app.put("/v1/workspaces/{ws}/file")
    async def put_file(ws: str, request: Request, path: str = ""):
        data = await request.body()
        if len(data) > cfg.file_max_bytes:
            raise PathError(413, "too_large", "Files are limited to 64 MiB per request.")
        S.check_disk()
        S.check_quota(ws, len(data))
        w = S.workspace(ws)
        out = await asyncio.to_thread(w.write, path, data)
        S.note_write(ws, len(data))
        return out

    @app.delete("/v1/workspaces/{ws}/file")
    async def del_file(ws: str, path: str = ""):
        w = S.workspace(ws)
        out = await asyncio.to_thread(w.delete, path)
        S._usage.pop(ws, None)
        return out

    @app.post("/v1/workspaces/{ws}/move")
    async def move(ws: str, request: Request):
        b = await _json(request)
        w = S.workspace(ws)
        src, dst = b.get("from"), b.get("to")
        if not isinstance(src, str) or not isinstance(dst, str):
            raise PathError(400, "bad_request", "from and to are required.")
        return await asyncio.to_thread(w.move, src, dst, bool(b.get("overwrite", False)))

    # ---- sessions ----
    @app.post("/v1/sessions", status_code=201)
    async def create_session(request: Request):
        return await S.create(await _json(request))

    @app.get("/v1/sessions")
    async def list_sessions(request: Request, workspace: str | None = None, state: str | None = None):
        return {"sessions": S.list(request.query_params.getlist("label"), workspace, state)}

    @app.get("/v1/sessions/{sid}")
    async def get_session(sid: str):
        return S.view(S.get(sid))

    @app.delete("/v1/sessions/{sid}")
    async def close_session(sid: str):
        return await S.close(sid, "closed_by_caller")

    # ---- exec ----
    @app.post("/v1/sessions/{sid}/exec")
    async def exec_(sid: str, request: Request):
        s = S.running_session(sid)
        b = await _json(request)
        if not b.get("idempotency_key") or not X.store.exec_by_key(sid, b.get("idempotency_key")):
            S.check_disk()
            S.check_quota(s["workspace"])
        return await X.start(s, b)

    @app.get("/v1/exec/{xid}")
    async def exec_status(xid: str, tail: str = "16384"):
        return X.status(xid, _int(tail, "tail", 1, 262144, 16384))

    @app.get("/v1/exec/{xid}/stream")
    async def exec_stream(xid: str, request: Request, offset: str = ""):
        off = offset or request.headers.get("last-event-id") or "0"
        o = _int(off, "offset", 0, 1 << 40, 0)
        X._get(xid)
        read_records(X.dir(xid) / "log", o, 1)   # 400 bad_offset before the stream starts
        return StreamingResponse(X.stream(xid, o, svc.shutting_down), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/exec/{xid}/cancel")
    async def exec_cancel(xid: str):
        x = X._get(xid)
        s = S.store.session(x["session"])
        return await X.cancel(xid, container=s["container"] if s and s["state"] == "running" else None)

    # ---- browser ----
    @app.post("/v1/sessions/{sid}/browser")
    async def browser(sid: str, request: Request):
        s = S.running_session(sid)
        if s["template"] != "browser":
            raise PathError(400, "bad_request", "This session has no browser (use template 'browser').")
        b = await _json(request)
        if b.get("action") not in BROWSER_ACTIONS:
            raise PathError(400, "bad_request", "Unknown browser action.")
        for k, v in b.items():
            if k == "action":
                continue
            t = BROWSER_FIELDS.get(k)
            if t is None or not isinstance(v, t) or isinstance(v, bool) and t is not bool or isinstance(v, str) and len(v) > 20000:
                raise PathError(400, "bad_request", f"Browser parameter {k!r} is not valid.")
        S.store.touch_session(sid)
        r = await P.run(cfg, [cfg.podman, "exec", "-i", "--user", P.CONTAINER_USER, s["container"], "python3", "-I",
                              "/opt/semechka/bctl.py"], input=json.dumps(b).encode() + b"\n", timeout=90,
                        max_out=8 * 1024 * 1024)
        if r.rc == -9:
            raise PathError(504, "timeout", "The browser did not answer in time.")
        try:
            out = json.loads(r.out)
        except ValueError:
            log("browser_bad_reply", session=sid, rc=r.rc)
            raise PathError(502, "runtime_error", "The browser did not answer.") from None
        if not isinstance(out, dict):
            raise PathError(502, "runtime_error", "The browser did not answer.")
        if "error" in out:
            e = out["error"] if isinstance(out["error"], dict) else {}
            code = str(e.get("code", "browser_error"))[:40]
            raise PathError(504 if code == "timeout" else 400, code, str(e.get("message", "The browser action failed."))[:500])
        return out

    # ---- research ----
    @app.post("/v1/search")
    async def search(request: Request):
        return await R.search(await _json(request))

    @app.post("/v1/fetch")
    async def fetch(request: Request):
        return await R.fetch(await _json(request))

    verifier = Verifier(keys if keys is not None else load_keys(cfg.key_files), cfg.skew_s)
    app.add_middleware(AuthMiddleware, verifier=verifier, allowed_clients=cfg.allowed_clients, body_max=cfg.body_max_bytes,
                       log=log)
    return app
