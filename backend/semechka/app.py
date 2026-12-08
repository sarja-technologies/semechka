from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import delete, select

from . import (
    __version__,
    attachments_svc,
    audit,
    backends_svc,
    embed_svc,
    files_svc,
    film_engine,
    jobs_svc,
    media_queue,
    media_svc,
    services,
    goose_svc,
    work_svc,
)
from .config import Config
from .deps import flush_seen
from .models import Backend, Conversation, UsageEvent
from .routers import (  # sso: OIDC single sign-on
    admin_config,
    admin_content,
    admin_media,
    admin_people,
    agents,
    editor,
    film,
    history,
    assistants,
    auth,
    catalog,
    chat,
    cloud_admin,
    files,
    imajutsu,
    knowledge,
    lifecycle,
    me,
    media,
    media_assets,
    media_image,
    media_extras,
    misc,
    orgs,
    queue,
    schemra,
    search,
    setup,
    sso,
    studio,
    studio3d,
    theme,
    tokens,
    trinodal,
    work,
    work_goose,
    work_v2_profiles,  # work2:knowledge
)
from .state import AppState

log = logging.getLogger("semechka")


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    st = AppState.build(cfg)
    with st.db.session() as s:
        services.seed(s)
        backends_svc.reconcile_yaob_catalogue(s)
        s.commit()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        token = setup.ensure_setup_token(st)
        if token and sys.stdout.isatty():
            print(f"\n  Semechka setup token (one time, expires when the owner account is created):\n    {token}\n"
                  f"  Also saved to {cfg.setup_token_path}\n", flush=True)
        elif token:  # a journal or log file keeps what it is given: name the owner-only file, never the token
            print(f"\n  Semechka is waiting for its owner. The one-time setup token is in {cfg.setup_token_path}\n"
                  f"  (read it with: cat {cfg.setup_token_path})\n", flush=True)
        task = asyncio.create_task(_sweeper(st)) if cfg.background else None
        if cfg.background:
            await asyncio.to_thread(media_queue.recover_on_startup, st)
            await asyncio.to_thread(film_engine.recover_on_startup, st)
        media_task = asyncio.create_task(media_svc.pump(st)) if cfg.background else None  # media block
        film_task = asyncio.create_task(film_engine.pump(st)) if cfg.background else None  # AI Film Orchestrator DAG pump
        if cfg.background:
            n = await asyncio.to_thread(jobs_svc.recover_on_start, st)  # jobs a previous process left running resume now
            if n:
                log.info("requeued %d job(s) left running by the previous process", n)
        work_task = None
        if cfg.background:
            await asyncio.to_thread(goose_svc.startup, st)  # Work on Goose: settle turns a previous process left running, start the idle reaper
            await asyncio.to_thread(work_svc.startup, st)  # Work Mode: settle sessions whose runs ended, adopt/clean containers
            work_task = asyncio.create_task(work_svc.sweeper(st))  # idle stop + periodic reconcile
        jobs_task = asyncio.create_task(jobs_svc.pump(st)) if cfg.background else None  # durable workspace jobs
        seen_task = asyncio.create_task(_seen_flusher(st)) if cfg.background else None
        # ---- work2:engine ----
        work2_started = False
        if cfg.background:  # Work 0.22.0 orchestrator: boot reconcile (resume what a previous process left), then the supervisor
            from .work import engine as work2_engine
            try:
                await work2_engine.start(st)
                work2_started = True
            except Exception:
                log.exception("work2: the orchestrator did not start; Work runs wait until the next start")
        # ---- end work2:engine ----
        yield
        # ---- work2:engine ----
        if work2_started:  # graceful drain: running agents -> interrupted (resumed at the next start), container jobs keep running
            await work2_engine.stop(st)
        # ---- end work2:engine ----
        for t in (task, media_task, film_task, jobs_task, seen_task, work_task):
            if t:
                t.cancel()
        await asyncio.to_thread(goose_svc._mgr(st).close_all)  # Goose processes end with the service; sessions resume later
        await asyncio.to_thread(flush_seen, st)  # what people did in the last seconds survives a restart

    app = FastAPI(title="Semechka", version=__version__, lifespan=lifespan, redoc_url=None,
                  # The interactive API reference lists every route; it is off unless an operator asks for it.
                  docs_url="/api/docs" if os.environ.get("SEMECHKA_API_DOCS") == "1" else None,
                  openapi_url="/api/openapi.json" if os.environ.get("SEMECHKA_API_DOCS") == "1" else None)
    app.state.sem = st

    @app.middleware("http")
    async def security_headers_and_origin(request: Request, call_next):
        # CSRF defence for unauthenticated unsafe requests too: a browser always sends Origin on cross-site POSTs.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin:
                host = request.headers.get("host", "")
                if urlsplit(origin).netloc != host:
                    return JSONResponse({"detail": {"code": "bad_origin", "message": "Cross-site request refused."}}, status_code=403)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not request.url.path.startswith("/api/assets/"):
            resp.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
                                    f"script-src 'self' {' '.join(getattr(request.app.state, 'script_hashes', []))}; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.exception_handler(HTTPException)
    async def http_exc(_, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_exc(_, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
        return JSONResponse({"detail": {"code": "invalid", "message": f"{loc or 'Request'}: {first.get('msg', 'invalid')}"}}, status_code=422)

    for r in (setup.router, auth.router, me.router, tokens.router, chat.router, media_extras.router, media.router, media_image.router, media_assets.router, history.router, editor.router, film.router, studio.router, studio3d.router, imajutsu.router, knowledge.router, assistants.router, queue.router, admin_people.router, admin_config.router, admin_content.router, admin_media.router, catalog.router, lifecycle.router, theme.router, misc.router, sso.router, orgs.router, files.router, agents.router, cloud_admin.router, trinodal.router, schemra.router, search.router, work.router, work.skills_router, work_goose.router):
        app.include_router(r)
    # ---- work2:knowledge ----
    app.include_router(work_v2_profiles.router)
    # ---- end work2:knowledge ----
    # ---- work2:engine ----
    from .routers import work_v2
    app.include_router(work_v2.router)
    app.include_router(work_v2.status_router)   # GET /status: the gate runs inside (Work off -> {enabled: false})
    # ---- end work2:engine ----

    web = cfg.web_dir
    if web and web.exists():
        _mount_spa(app, web)
    return app


def _inline_script_hashes(index: Path) -> list[str]:
    """SvelteKit's static shell has one inline bootstrap script; allow exactly its hash, never 'unsafe-inline'."""
    html = index.read_text(encoding="utf-8")
    return ["'sha256-" + base64.b64encode(hashlib.sha256(m.encode()).digest()).decode() + "'"
            for m in re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S) if m.strip()]


def _mount_spa(app: FastAPI, web: Path):
    index = web / "index.html"
    app.state.script_hashes = _inline_script_hashes(index)

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        f = (web / path).resolve()
        if path and f.is_file() and web.resolve() in f.parents:
            return FileResponse(f, headers={"Cache-Control": "public, max-age=3600" if "_app/immutable" not in path else "public, max-age=31536000, immutable"})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


async def _seen_flusher(st: AppState):
    """Sessions' last-activity times are kept in memory per request and saved here, a batch every 20 seconds."""
    while True:
        await asyncio.sleep(20)
        try:
            await asyncio.to_thread(flush_seen, st)
        except Exception:
            log.exception("saving session activity failed")


async def _sweeper(st: AppState):
    """Retention: delete expired conversations and aged usage/audit rows. Also the catalogue's runtime refresh (every 5 minutes
    and at start-up): the llama.cpp router's per-request windows and loaded state follow its configuration."""
    while True:
        try:
            r = await asyncio.to_thread(sweep_once, st)
            await chat.cancel_jobs(st, r.get("cancel_jobs") or [])
        except Exception:
            log.exception("retention sweep failed")
        await _refresh_runtime_windows(st)
        await asyncio.sleep(300)


async def _refresh_runtime_windows(st: AppState) -> None:
    """The same catalogue sync the administrator's sync button runs, for every enabled llama.cpp router. A router that does not
    answer changes nothing: its catalogue rows keep their last known values."""
    with st.db.session() as s:
        ids = [b.id for b in s.execute(select(Backend).where(Backend.adapter == "llamacpp", Backend.enabled == True)).scalars()]  # noqa: E712
    for bid in ids:
        try:
            await backends_svc.sync_models(st.db.session, st, bid)
        except Exception as e:  # noqa: BLE001 - a refresh must never stop the sweeper
            log.info("runtime window refresh skipped for %s: %s", bid, e)


def sweep_once(st: AppState) -> dict:
    now = time.time()
    with st.db.session(write=True) as s:  # (runs in a worker thread; takes the write lock first instead of failing when a writer is active)
        expired = s.execute(select(Conversation).where(Conversation.expires_at != None, Conversation.expires_at < now)).scalars().all()
        running: list[str] = []
        for c in expired:  # with the conversation go its attachments and the media it produced
            attachments_svc.delete_for_conversation(st, s, c.user_id, c.id)
            running += media_svc.delete_for_conversation(st, s, c.id)
            s.delete(c)
        n_att = attachments_svc.sweep(st, s)
        ud = st.settings.deployment(s, "privacy.usage_retention_days")
        n_usage = s.execute(delete(UsageEvent).where(UsageEvent.ts < now - ud * 86400)).rowcount
        n = len(expired)
        if n:
            audit.record(s, "", "retention.sweep", "", {"conversations_deleted": n})
    media_svc.sweep(st)  # media block: asset and job retention
    with st.db.session(write=True) as s2:
        files_svc.sweep(st, s2)  # workspace trash, old versions, finished jobs, access records
    embed_svc.backfill(st)  # vectors for anything indexed while the embedding service was off or down
    # jobs of expired conversations that are still running hold no content any more; the caller cancels them
    return {"conversations": n, "usage_rows": n_usage, "attachments": n_att, "cancel_jobs": running}
