"""Work 0.22.0, part 1: profiles, projects, knowledge, memories, decisions, findings, artifacts and conversations
(PLAN.md 5.1). Runs, events and the message-to-run path belong to the engine's router.

Everything answers 404 for objects that are not the caller's (ProfileScope); anonymous callers get 401 first (the gate depends
on `current`); every change is audited."""
from __future__ import annotations

import asyncio
import mimetypes
import re
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.datastructures import UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import audit, search_svc
from ..deps import Ctx, abegin_write, begin_write, current
from ..work import context as wctx
from ..work import deps2
from ..work import knowledge as K
from ..work import profiles as P
from ..work import runs as work_runs
from ..work import storage
from ..work.gate import WorkError, work2_gate
from ..work.models import WkRun, WkSource, WorkArtifactMeta, WorkConversationMeta, WorkSource
from ..work.tools import core as work_core

router = APIRouter(prefix="/api/work/v2", dependencies=[Depends(work2_gate)])

Mode = Literal["ask", "auto", "full"]


def run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except WorkError as e:
        raise e.http() from None


def _audit(ctx: Ctx, action: str, target: str, org_id: str | None = None, **detail) -> None:
    audit.record(ctx.s, ctx.user.id, action, target, detail, ip=ctx.ip, org_id=org_id)


def _scope(ctx: Ctx, pid: str, project_id: str | None = None, *, archived: bool = False) -> P.ProfileScope:
    return run(P.for_user, ctx.st, ctx.s, ctx.principal, pid, project_id, include_archived=archived)


# ---- profiles -----------------------------------------------------------------------------------------------------------------
class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    identity: str = Field(default="", max_length=16000)
    instructions: str = Field(default="", max_length=16000)
    background: str = Field(default="", max_length=16000)
    model_prefs: dict | None = None
    research_prefs: dict | None = None
    exec_prefs: dict | None = None
    tool_prefs: dict | None = None
    limits: dict | None = None
    permission_mode: Mode = "ask"
    color: str = Field(default="", max_length=16)


class ProfilePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    identity: str | None = Field(default=None, max_length=16000)
    instructions: str | None = Field(default=None, max_length=16000)
    background: str | None = Field(default=None, max_length=16000)
    model_prefs: dict | None = None
    research_prefs: dict | None = None
    exec_prefs: dict | None = None
    tool_prefs: dict | None = None
    limits: dict | None = None
    permission_mode: Mode | None = None
    color: str | None = Field(default=None, max_length=16)
    cross_profile_grants: list[str] | None = Field(default=None, max_length=50)
    archived: bool | None = None


@router.get("/profiles")
def list_profiles(archived: int = 0, ctx: Ctx = Depends(current)):
    # The web composer names the lead model from the active profile's list row, so the row carries the model choices too
    # (ids only: no prompts, keys or counts).
    return [{**P.profile_view(ctx.st, ctx.s, p, detail=False), "model_prefs": p.model_prefs or {}}
            for p in P.list_profiles(ctx.st, ctx.s, ctx.principal, include_archived=bool(archived))]


@router.post("/profiles")
def create_profile(body: ProfileIn, ctx: Ctx = Depends(current)):
    p = run(P.create_profile, ctx.st, ctx.s, ctx.principal, **body.model_dump())
    _audit(ctx, "work.profile.create", p.id, p.org_id)
    return P.profile_view(ctx.st, ctx.s, p)


@router.get("/profiles/{pid}")
def get_profile(pid: str, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid, archived=True)
    return P.profile_view(ctx.st, ctx.s, ctx.s.get(P.WorkProfile, sc.profile_id))


@router.patch("/profiles/{pid}")
def patch_profile(pid: str, body: ProfilePatch, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid, archived=True)
    patch = body.model_dump(exclude_unset=True)
    p = run(P.update_profile, ctx.st, ctx.s, sc, patch)
    _audit(ctx, "work.profile.update", p.id, p.org_id, fields=sorted(patch))
    return P.profile_view(ctx.st, ctx.s, p)


@router.delete("/profiles/{pid}")
def delete_profile(pid: str, purge: int = 0, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid, archived=True)
    if purge:
        res = run(P.purge_profile, ctx.st, ctx.s, sc)
        _audit(ctx, "work.profile.purge", pid, sc.org_id)
        return {"purged": True, "removed": res}
    p = run(P.archive_profile, ctx.st, ctx.s, sc)
    _audit(ctx, "work.profile.archive", pid, sc.org_id)
    return {"archived": True, "profile": P.profile_view(ctx.st, ctx.s, p, detail=False)}


# ---- knowledge ----------------------------------------------------------------------------------------------------------------
async def _add_knowledge(request: Request, ctx: Ctx, scope: P.ProfileScope, project_id: str | None):
    """Multipart (file [+ title]) or JSON {title, text}. Extraction and embedding run outside the database transaction."""
    limit = P.limit_value(ctx.st, ctx.s, "work2.knowledge.max_source_mb", 25) * 1048576
    ct = request.headers.get("content-type", "")
    if ct.startswith("multipart/"):
        form = await request.form()
        f = form.get("file")
        if not isinstance(f, UploadFile):
            raise WorkError("invalid", "Choose a file to upload.", 422).http()
        data = await f.read(limit + 1)
        if len(data) > limit:
            raise WorkError("too_large", f"Files are limited to {limit // 1048576} MB here.", 413).http()
        filename, title, kind = f.filename or "upload", str(form.get("title") or ""), "file"
    else:
        try:
            body = await request.json()
        except ValueError:
            raise WorkError("invalid", "Send a file, or JSON with a title and text.", 422).http() from None
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise WorkError("invalid", "A note needs some text.", 422).http()
        title = str(body.get("title") or "").strip()
        if not title:
            raise WorkError("invalid", "A note needs a title.", 422).http()
        data = text.encode()
        if len(data) > limit:
            raise WorkError("too_large", "That note is too long.", 413).http()
        filename, kind = "", "note"
    cfg, _why = await asyncio.to_thread(K.embed_config_fresh, ctx.st)   # health check: off the event loop, no session held
    try:
        prep = await asyncio.to_thread(K.prepare, ctx.st, cfg, filename=filename, data=data, title=title, kind=kind)
    except WorkError as e:
        raise e.http() from None
    await abegin_write(ctx)
    src = run(K.store, ctx.st, ctx.s, scope, prep, project_id=project_id, created_by=ctx.user.id)
    _audit(ctx, "work.knowledge.add", src.id, scope.org_id, profile=scope.profile_id, kind=kind, passages=len(prep.chunks))
    return {**K.source_view(ctx.s, src), "notes": prep.notes}


@router.get("/profiles/{pid}/knowledge")
def list_profile_knowledge(pid: str, ctx: Ctx = Depends(current)):
    return K.list_sources(ctx.st, ctx.s, _scope(ctx, pid))


@router.post("/profiles/{pid}/knowledge")
async def add_profile_knowledge(pid: str, request: Request, ctx: Ctx = Depends(current)):
    return await _add_knowledge(request, ctx, _scope(ctx, pid), None)


@router.get("/projects/{prj}/knowledge")
def list_project_knowledge(prj: str, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return K.list_sources(ctx.st, ctx.s, sc, project_id=prj)


@router.post("/projects/{prj}/knowledge")
async def add_project_knowledge(prj: str, request: Request, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return await _add_knowledge(request, ctx, sc, prj)


def _source_scope(ctx: Ctx, sid: str) -> tuple[WorkSource, P.ProfileScope]:
    src = ctx.s.get(WorkSource, sid)
    if src is None:
        raise WorkError("not_found", "Knowledge item not found.", 404).http()
    return src, _scope(ctx, src.profile_id, src.project_id)


@router.delete("/knowledge/{sid}")
def delete_knowledge(sid: str, ctx: Ctx = Depends(current)):
    _src, sc = _source_scope(ctx, sid)
    run(K.delete_source, ctx.st, ctx.s, sc, sid)
    _audit(ctx, "work.knowledge.delete", sid, sc.org_id, profile=sc.profile_id)
    return {"deleted": True}


@router.post("/knowledge/{sid}/reindex")
async def reindex_knowledge(sid: str, ctx: Ctx = Depends(current)):
    """Read the stored file again, re-chunk it and embed it (use after the embedding service came back)."""
    src, sc = _source_scope(ctx, sid)
    data = run(K.source_text, ctx.st, src)
    cfg, _why = await asyncio.to_thread(K.embed_config_fresh, ctx.st)   # health check: off the event loop, no session held
    kind, filename, title = src.kind, src.filename, src.title
    try:
        prep = await asyncio.to_thread(K.prepare, ctx.st, cfg, filename=filename, data=data, title=title, kind=kind)
    except WorkError as e:
        raise e.http() from None
    await abegin_write(ctx)
    src = ctx.s.get(WorkSource, sid)
    run(K.store, ctx.st, ctx.s, sc, prep, project_id=src.project_id, created_by=ctx.user.id, source=src)
    _audit(ctx, "work.knowledge.reindex", sid, sc.org_id, profile=sc.profile_id)
    return {**K.source_view(ctx.s, src), "notes": prep.notes}


@router.get("/projects/{prj}/search")
def project_search(prj: str, q: str = "", limit: int = 12, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    if not q.strip():
        return []
    pj = P._project(ctx.s, sc)
    rows, res = P.unified_project_search(ctx.st, ctx.s, sc, pj, q[:500], max(1, min(limit, 30)))
    if res is not None and any(h.granted for h in res.hits):
        begin_write(ctx)
        K.audit_cross_read(ctx.s, sc, res)
    return rows


@router.get("/projects/{prj}/conversations")
def list_project_conversations(prj: str, archived: int = 0, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    pj = P._project(ctx.s, sc)
    return P.list_project_conversations(ctx.st, ctx.s, ctx.principal, pj, include_archived=bool(archived))


# ---- memories -----------------------------------------------------------------------------------------------------------------
class MemoryIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    kind: Literal["fact", "preference", "context", "lesson"] = "fact"
    scope: Literal["profile", "project"] = "profile"
    project_id: str | None = None
    pinned: bool = False


class MemoryPatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=600)
    kind: Literal["fact", "preference", "context", "lesson"] | None = None
    status: Literal["proposed", "active", "rejected"] | None = None
    pinned: bool | None = None


@router.get("/profiles/{pid}/memories")
def list_memories(pid: str, project_id: str | None = None, status: str | None = None, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid, project_id)
    return [P.memory_view(ctx.st, m) for m in P.list_memories(ctx.st, ctx.s, sc, project_id=project_id, status=status)]


@router.post("/profiles/{pid}/memories")
def add_memory(pid: str, body: MemoryIn, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid, body.project_id)
    m = run(P.create_memory, ctx.st, ctx.s, sc, text=body.text, kind=body.kind, memory_scope=body.scope,
            project_id=body.project_id, pinned=body.pinned)
    _audit(ctx, "work.memory.create", m.id, sc.org_id, profile=pid)
    return P.memory_view(ctx.st, m)


@router.patch("/memories/{mid}")
def patch_memory(mid: str, body: MemoryPatch, ctx: Ctx = Depends(current)):
    m, sc = run(P.get_memory, ctx.st, ctx.s, ctx.principal, mid)
    patch = body.model_dump(exclude_unset=True)
    run(P.update_memory, ctx.st, ctx.s, sc, m, patch)
    _audit(ctx, "work.memory.update", mid, sc.org_id, profile=sc.profile_id, fields=sorted(patch), status=m.status)
    return P.memory_view(ctx.st, m)


@router.delete("/memories/{mid}")
def delete_memory(mid: str, ctx: Ctx = Depends(current)):
    m, sc = run(P.get_memory, ctx.st, ctx.s, ctx.principal, mid)
    ctx.s.delete(m)
    _audit(ctx, "work.memory.delete", mid, sc.org_id, profile=sc.profile_id)
    return {"deleted": True}


# ---- projects -----------------------------------------------------------------------------------------------------------------
class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    brief: str = Field(default="", max_length=16000)
    objectives: str = Field(default="", max_length=16000)
    instructions: str = Field(default="", max_length=16000)
    permission_mode: Mode | None = None
    model_prefs: dict | None = None


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    brief: str | None = Field(default=None, max_length=16000)
    objectives: str | None = Field(default=None, max_length=16000)
    instructions: str | None = Field(default=None, max_length=16000)
    permission_mode: Mode | None = None
    model_prefs: dict | None = None
    status: Literal["active", "archived"] | None = None
    pinned: bool | None = None


def _project_views(ctx: Ctx, rows: list[P.WorkProject]) -> list[dict]:
    metas = P.project_meta_map(ctx.s, [p.id for p in rows])
    return [P.project_view(ctx.st, ctx.s, p, meta=metas.get(p.id)) for p in rows]


@router.get("/profiles/{pid}/projects")
def list_projects(pid: str, archived: int = 0, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid)
    return _project_views(ctx, P.list_projects(ctx.st, ctx.s, sc, include_archived=bool(archived)))


@router.post("/profiles/{pid}/projects")
def create_project(pid: str, body: ProjectIn, ctx: Ctx = Depends(current)):
    sc = _scope(ctx, pid)
    pj = run(P.create_project, ctx.st, ctx.s, sc, **body.model_dump())
    _audit(ctx, "work.project.create", pj.id, sc.org_id, profile=pid)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return P.project_view(ctx.st, ctx.s, pj)


@router.get("/projects/{prj}")
def get_project(prj: str, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return P.project_view(ctx.st, ctx.s, P._project(ctx.s, sc))


@router.patch("/projects/{prj}")
def patch_project(prj: str, body: ProjectPatch, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    if body.pinned is not None and not ctx.st.settings.value_for(ctx.s, "ui.pinning", ctx.principal):
        raise HTTPException(403, {"code": "disabled", "message": "Pinning is turned off by your administrator."})
    patch = body.model_dump(exclude_unset=True)
    pj = run(P.update_project, ctx.st, ctx.s, sc, patch)
    _audit(ctx, "work.project.update", prj, sc.org_id, fields=sorted(patch))
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return P.project_view(ctx.st, ctx.s, pj)


@router.delete("/projects/{prj}")
def delete_project(prj: str, purge: int = 0, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    if purge:
        res = run(P.purge_project, ctx.st, ctx.s, sc)
        _audit(ctx, "work.project.purge", prj, sc.org_id)
        search_svc.invalidate(ctx.st, user_id=ctx.user.id)
        return {"purged": True, "removed": res}
    pj = run(P.archive_project, ctx.st, ctx.s, sc)
    _audit(ctx, "work.project.archive", prj, sc.org_id)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return {"archived": True, "project": P.project_view(ctx.st, ctx.s, pj)}


# ---- decisions, findings, sources, artifacts of a project ---------------------------------------------------------------------
class DecisionIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    decision: str = Field(min_length=1, max_length=16000)
    rationale: str = Field(default="", max_length=16000)
    supersedes: str | None = None


class DecisionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    decision: str | None = Field(default=None, min_length=1, max_length=16000)
    rationale: str | None = Field(default=None, max_length=16000)
    status: Literal["proposed", "active", "superseded", "rejected"] | None = None


@router.get("/projects/{prj}/decisions")
def list_decisions(prj: str, status: str | None = None, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return [P.decision_view(ctx.st, d) for d in P.list_decisions(ctx.st, ctx.s, sc, status=status)]


@router.post("/projects/{prj}/decisions")
def add_decision(prj: str, body: DecisionIn, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    d = run(P.create_decision, ctx.st, ctx.s, sc, **body.model_dump())
    _audit(ctx, "work.decision.create", d.id, sc.org_id, project=prj)
    return P.decision_view(ctx.st, d)


@router.patch("/decisions/{did}")
def patch_decision(did: str, body: DecisionPatch, ctx: Ctx = Depends(current)):
    d, sc = run(P.get_decision, ctx.st, ctx.s, ctx.principal, did)
    patch = body.model_dump(exclude_unset=True)
    run(P.update_decision, ctx.st, ctx.s, d, patch)
    _audit(ctx, "work.decision.update", did, sc.org_id, fields=sorted(patch), status=d.status)
    return P.decision_view(ctx.st, d)


@router.delete("/decisions/{did}")
def delete_decision(did: str, ctx: Ctx = Depends(current)):
    d, sc = run(P.get_decision, ctx.st, ctx.s, ctx.principal, did)
    ctx.s.delete(d)
    _audit(ctx, "work.decision.delete", did, sc.org_id)
    return {"deleted": True}


@router.get("/projects/{prj}/findings")
def list_findings(prj: str, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return [P.finding_view(ctx.st, f) for f in P.list_findings(ctx.st, ctx.s, sc, project_id=prj)]


@router.get("/projects/{prj}/sources")
def list_research_sources(prj: str, ctx: Ctx = Depends(current)):
    """Research sources (wk_sources, written by the research tools) gathered for this project."""
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    rows = ctx.s.execute(select(WkSource).where(WkSource.profile_id == sc.profile_id, WkSource.project_id == prj)
                         .order_by(WkSource.retrieved_at.desc()).limit(500)).scalars()
    return [{"id": r.id, "n": (r.meta or {}).get("n"), "run_id": r.run_id, "agent_id": r.agent_id, "url": r.url,
             "final_url": r.final_url, "title": r.title, "site": r.site, "kind": r.kind, "retrieved_at": r.retrieved_at,
             "status_code": r.status_code, "content_sha256": r.content_sha256, "meta": r.meta or {}}
            for r in rows]


def _artifact_views(ctx: Ctx, rows: list[P.WorkArtifact2]) -> list[dict]:
    metas = P.artifact_meta_map(ctx.s, [a.id for a in rows])
    return [P.artifact_view(a, meta=metas.get(a.id)) for a in rows]


def _conv_views(ctx: Ctx, rows: list[P.WorkConversation]) -> list[dict]:
    cids = [c.id for c in rows]
    metas = P.conversation_meta_map(ctx.s, cids)
    runs_map = P.active_run_map(ctx.s, cids)
    return [P.conversation_view(ctx.st, c, meta=metas.get(c.id), active_run_id=runs_map.get(c.id)) for c in rows]


@router.get("/projects/{prj}/artifacts")
def list_artifacts(prj: str, ctx: Ctx = Depends(current)):
    sc = run(P.project_scope, ctx.st, ctx.s, ctx.principal, prj)
    return _artifact_views(ctx, P.list_artifacts(ctx.st, ctx.s, sc, project_id=prj))


# ---- artifacts ----------------------------------------------------------------------------------------------------------------
_RASTER = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_TEXTY = {"application/json", "application/xml", "application/x-yaml", "application/javascript", "text/csv"}
_HEAD = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
         "X-Frame-Options": "SAMEORIGIN"}
CSP_STATIC = ("sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; base-uri 'none'")
CSP_INTERACTIVE = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                   "img-src data: blob:; font-src data:; media-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _infer_kind(mime: str, filename: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else "")
    if m.startswith("video/") or ext in ("mp4", "webm", "mov", "mkv"):
        return "video"
    if m.startswith("image/") or ext in ("png", "jpg", "jpeg", "gif", "webp", "svg"):
        return "image"
    if m == "text/html" or ext in ("html", "htm"):
        return "html"
    if m == "text/csv" or m == "application/json" or ext in ("csv", "json", "tsv", "xlsx"):
        return "data"
    if ext in ("py", "js", "ts", "svelte", "rs", "go", "sh", "css", "sql", "yaml", "yml"):
        return "code"
    if m == "text/markdown" or ext in ("md", "docx", "pdf", "txt", "pptx"):
        return "document"
    return "other"


def _default_mime(kind: str, title: str) -> str:
    guessed, _ = mimetypes.guess_type(title or "")
    if guessed:
        return guessed
    return {"html": "text/html", "data": "application/json", "report": "text/markdown",
            "document": "text/markdown", "code": "text/plain", "chart": "image/svg+xml",
            "image": "image/png", "video": "video/mp4"}.get(kind, "text/plain")


def _range_response(request: Request, data: bytes, *, media_type: str, headers: dict[str, str]) -> Response:
    total = len(data)
    base_headers = {**headers, "Accept-Ranges": "bytes"}
    rng = request.headers.get("range")
    if not rng:
        return Response(data, status_code=200, media_type=media_type,
                        headers={**base_headers, "Content-Length": str(total)})
    m = _RANGE_RE.match(rng.strip())
    if not m or (not m.group(1) and not m.group(2)) or total == 0:
        return Response(b"", status_code=416, headers={**base_headers, "Content-Range": f"bytes */{total}"})
    s_raw, e_raw = m.group(1), m.group(2)
    if not s_raw:
        suffix = int(e_raw)
        if suffix <= 0:
            return Response(b"", status_code=416, headers={**base_headers, "Content-Range": f"bytes */{total}"})
        start = max(0, total - suffix)
        end = total - 1
    else:
        start = int(s_raw)
        end = int(e_raw) if e_raw else total - 1
    if start >= total or start > end:
        return Response(b"", status_code=416, headers={**base_headers, "Content-Range": f"bytes */{total}"})
    end = min(end, total - 1)
    chunk = data[start:end + 1]
    return Response(chunk, status_code=206, media_type=media_type,
                    headers={**base_headers, "Content-Range": f"bytes {start}-{end}/{total}", "Content-Length": str(len(chunk))})


def _artifact_ws_id(s, a: P.WorkArtifact2) -> str | None:
    if a.project_id:
        pj = s.get(P.WorkProject, a.project_id)
        if pj is not None:
            return pj.workspace_id
    if a.conversation_id:
        conv = s.get(P.WorkConversation, a.conversation_id)
        if conv is not None:
            return conv.workspace_id
    return None


async def _sync_workspace_best_effort(st, ws_id: str | None, ws_path: str | None, data: bytes) -> None:
    if not ws_id or not ws_path:
        return
    try:
        clean_path = work_core.norm_path(ws_path, allow_root=False)
    except work_core.ToolError:
        return
    try:
        with st.db.session() as s:
            be = deps2.exec_backend(st, s)
        if be is None or "persistent" not in (getattr(be, "capabilities", None) or set()):
            return
        await be.ensure_workspace(ws_id)
        await be.write_file(ws_id, clean_path, data)
        await asyncio.to_thread(storage.ws_mark_origin, st, ws_id, clean_path, "generated")
    except Exception:
        pass


def _fname(title: str, mime: str) -> str:
    base = "".join(c if c.isalnum() or c in "-_. " else "_" for c in (title or "artifact"))[:80].strip() or "artifact"
    ext = {"text/html": ".html", "text/markdown": ".md", "application/json": ".json", "text/plain": ".txt", "text/csv": ".csv",
           "application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/svg+xml": ".svg",
           "video/mp4": ".mp4", "video/webm": ".webm", "audio/mpeg": ".mp3", "audio/wav": ".wav",
           "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
           "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx"}.get(mime, "")
    return base if base.lower().endswith(ext) else base + ext


def _office_preview_html(mime: str, title: str, data: bytes) -> str | None:
    """Render DOCX, XLSX, or PPTX artifacts into clean, self-contained HTML for sandboxed preview."""
    import html as _html
    import io as _io
    esc = _html.escape
    css = ("body{font:14px/1.55 system-ui,-apple-system,sans-serif;margin:16px;color:#171717;background:#fafaf9}"
           "@media(prefers-color-scheme:dark){body{color:#ececec;background:#191919}th{background:#222 !important}"
           "td,th,.slide{border-color:#2d2d2d !important}.slide{background:#212121 !important}}"
           "h1,h2,h3{margin:0.8em 0 0.4em;line-height:1.25}p{margin:0 0 0.65em}"
           "table{border-collapse:collapse;width:100%;margin:0.8em 0;font-size:13px}"
           "th,td{border:1px solid #e5e5e3;padding:6px 10px;text-align:left;vertical-align:top}"
           "th{background:#f1f1f0;font-weight:600}"
           ".tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;font-weight:600;font-size:13px}"
           ".slide{border:1px solid #e5e5e3;border-radius:10px;padding:14px 18px;margin:0 0 12px;background:#fff}"
           ".slide-num{font-size:11px;opacity:0.65;text-transform:uppercase;letter-spacing:0.04em}")
    try:
        if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            from docx import Document
            doc = Document(_io.BytesIO(data))
            parts = [f"<h1>{esc(title)}</h1>"] if title else []
            for p in doc.paragraphs[:400]:
                txt = p.text.strip()
                if not txt:
                    continue
                st_name = (p.style.name or "").lower() if p.style else ""
                if "heading 1" in st_name or st_name == "title":
                    parts.append(f"<h2>{esc(txt)}</h2>")
                elif "heading" in st_name:
                    parts.append(f"<h3>{esc(txt)}</h3>")
                elif "list" in st_name:
                    parts.append(f"<p>• {esc(txt)}</p>")
                else:
                    parts.append(f"<p>{esc(txt)}</p>")
            for tbl in doc.tables[:40]:
                rows_html = []
                for ri, row in enumerate(tbl.rows[:150]):
                    tag = "th" if ri == 0 else "td"
                    cells = "".join(f"<{tag}>{esc(c.text.strip())}</{tag}>" for c in row.cells[:30])
                    rows_html.append(f"<tr>{cells}</tr>")
                parts.append(f"<table>{''.join(rows_html)}</table>")
            return f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>{''.join(parts)}</body></html>"

        if mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            from openpyxl import load_workbook
            wb = load_workbook(_io.BytesIO(data), read_only=True, data_only=True)
            parts = []
            for name in wb.sheetnames[:15]:
                ws = wb[name]
                parts.append(f"<h2>{esc(name)}</h2>")
                rows_html = []
                for ri, row in enumerate(ws.iter_rows(values_only=True)):
                    if ri >= 200:
                        break
                    tag = "th" if ri == 0 else "td"
                    cells = "".join(f"<{tag}>{esc('' if v is None else str(v))}</{tag}>" for v in list(row)[:40])
                    rows_html.append(f"<tr>{cells}</tr>")
                parts.append(f"<table>{''.join(rows_html)}</table>" if rows_html else "<p><em>Empty sheet</em></p>")
            wb.close()
            return f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>{''.join(parts)}</body></html>"

        if mime == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
            from pptx import Presentation
            prs = Presentation(_io.BytesIO(data))
            parts = []
            for idx, slide in enumerate(prs.slides, 1):
                if idx > 80:
                    break
                stitle = slide.shapes.title.text.strip() if slide.shapes.title and slide.shapes.title.text else f"Slide {idx}"
                lines = []
                for sh in slide.shapes:
                    if sh == slide.shapes.title or not getattr(sh, "has_text_frame", False):
                        continue
                    for para in sh.text_frame.paragraphs:
                        t = para.text.strip()
                        if t:
                            lines.append(f"<li>{esc(t)}</li>")
                ul = f"<ul>{''.join(lines)}</ul>" if lines else ""
                parts.append(f"<section class='slide'><div class='slide-num'>Slide {idx}</div><h3>{esc(stitle)}</h3>{ul}</section>")
            return f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>{''.join(parts)}</body></html>"
    except Exception:
        return None
    return None


class ArtifactPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    content: str | None = None
    note: str | None = Field(default=None, max_length=300)


@router.get("/conversations/{cid}/artifacts")
def list_conversation_artifacts(cid: str, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    sc = _scope(ctx, c.profile_id, c.project_id, archived=True)
    return _artifact_views(ctx, P.list_artifacts(ctx.st, ctx.s, sc, conversation_id=cid))


@router.get("/runs/{rid}/artifacts")
def list_run_artifacts(rid: str, ctx: Ctx = Depends(current)):
    r = run(work_runs.run_for, ctx.s, ctx.user.id, rid)
    sc = _scope(ctx, r.profile_id, r.project_id, archived=True)
    return _artifact_views(ctx, P.list_artifacts(ctx.st, ctx.s, sc, run_id=r.id))


@router.post("/conversations/{cid}/artifacts")
async def create_conversation_artifact(cid: str, request: Request, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    _scope(ctx, c.profile_id, c.project_id, archived=True)
    limit = P.limit_value(ctx.st, ctx.s, "work2.artifacts.max_mb", 50) * 1048576
    ct = request.headers.get("content-type", "")
    if ct.startswith("multipart/"):
        form = await request.form()
        f = form.get("file")
        if not isinstance(f, UploadFile):
            raise WorkError("invalid", "Choose a file to upload.", 422).http()
        data = await f.read(limit + 1)
        if len(data) > limit:
            raise WorkError("too_large", f"Files are limited to {limit // 1048576} MB here.", 413).http()
        filename = f.filename or "artifact"
        title = str(form.get("title") or "").strip() or filename
        mime = str(form.get("mime") or getattr(f, "content_type", None) or "").strip() or _default_mime("other", filename)
        kind = str(form.get("kind") or "").strip() or _infer_kind(mime, filename)
        workspace_path = str(form.get("workspace_path") or "").strip() or None
        note = str(form.get("note") or "Uploaded").strip()[:300]
    else:
        try:
            body = await request.json()
        except ValueError:
            raise WorkError("invalid", "Send a file upload, or JSON with title, kind and content.", 422).http() from None
        if not isinstance(body, dict):
            raise WorkError("invalid", "Body must be an object.", 422).http()
        content = body.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise WorkError("invalid", "Content must be text.", 422).http()
        data = content.encode("utf-8")
        if len(data) > limit:
            raise WorkError("too_large", f"Artifacts are limited to {limit // 1048576} MB here.", 413).http()
        title = str(body.get("title") or "").strip() or "Untitled"
        kind = str(body.get("kind") or "document").strip() or "document"
        mime = str(body.get("mime") or "").strip() or _default_mime(kind, title)
        workspace_path = str(body.get("workspace_path") or "").strip() or None
        note = str(body.get("note") or "Created").strip()[:300]
    await abegin_write(ctx)
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    a = run(P.save_artifact, ctx.st, ctx.s, org_id=c.org_id, owner_user_id=ctx.user.id, profile_id=c.profile_id,
            project_id=c.project_id, run_id=None, conversation_id=c.id, title=title, kind=kind, mime=mime,
            data=data, workspace_path=workspace_path, user_id=ctx.user.id, note=note)
    meta = ctx.s.get(WorkArtifactMeta, a.id)
    _audit(ctx, "work.artifact.create", a.id, c.org_id, profile=c.profile_id, conversation=c.id, kind=a.kind)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return P.artifact_view(a, meta=meta)


@router.get("/artifacts/{aid}")
def get_artifact(aid: str, ctx: Ctx = Depends(current)):
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    return P.artifact_view(a, meta=ctx.s.get(WorkArtifactMeta, a.id))


@router.patch("/artifacts/{aid}")
async def patch_artifact(aid: str, body: ArtifactPatch, ctx: Ctx = Depends(current)):
    await abegin_write(ctx)
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    patch = body.model_dump(exclude_unset=True)
    a, meta = run(P.update_artifact, ctx.st, ctx.s, a, user_id=ctx.user.id,
                  title=patch.get("title"), content=patch.get("content"), note=patch.get("note"))
    _audit(ctx, "work.artifact.update", a.id, a.org_id, profile=a.profile_id, fields=sorted(patch), version=meta.version_n)
    view = P.artifact_view(a, meta=meta)
    ws_id = _artifact_ws_id(ctx.s, a)
    ws_path = a.workspace_path
    content = patch.get("content")
    ctx.s.commit()
    if content is not None and ws_id and ws_path:
        await _sync_workspace_best_effort(ctx.st, ws_id, ws_path, content.encode("utf-8"))
    return view


@router.get("/artifacts/{aid}/versions")
def list_artifact_versions(aid: str, ctx: Ctx = Depends(current)):
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    return P.list_artifact_versions(ctx.s, a)


@router.post("/artifacts/{aid}/versions/{vid}/restore")
async def restore_artifact_version(aid: str, vid: str, ctx: Ctx = Depends(current)):
    await abegin_write(ctx)
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    a, meta = run(P.restore_artifact_version, ctx.st, ctx.s, a, vid, user_id=ctx.user.id)
    _audit(ctx, "work.artifact.restore", a.id, a.org_id, profile=a.profile_id, version_id=vid, version=meta.version_n)
    view = P.artifact_view(a, meta=meta)
    ws_id = _artifact_ws_id(ctx.s, a)
    ws_path = a.workspace_path
    data = run(P.artifact_bytes, ctx.st, a) if (ws_id and ws_path) else b""
    ctx.s.commit()
    if ws_id and ws_path:
        await _sync_workspace_best_effort(ctx.st, ws_id, ws_path, data)
    return view


@router.get("/artifacts/{aid}/content")
def artifact_content(aid: str, request: Request, ctx: Ctx = Depends(current)):
    """Download: always an attachment, never rendered by the browser."""
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    data = run(P.artifact_bytes, ctx.st, a)
    mime = (a.mime or "application/octet-stream").split(";")[0].lower()
    return _range_response(request, data, media_type=mime,
                           headers={**_HEAD, "Content-Disposition": f'attachment; filename="{_fname(a.title, mime)}"',
                                    "Content-Security-Policy": "sandbox; default-src 'none'"})


@router.get("/artifacts/{aid}/preview")
def artifact_preview(aid: str, request: Request, interactive: int = 0, ctx: Ctx = Depends(current)):
    """Inline preview under a strict sandbox CSP. HTML runs no script unless kind == 'html' and ?interactive=1, and even then
    without same-origin access (sandbox allow-scripts only), with no network (connect-src 'none')."""
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    mime = (a.mime or "").split(";")[0].lower()
    data = run(P.artifact_bytes, ctx.st, a)
    if mime == "text/html":
        csp = CSP_INTERACTIVE if (interactive and a.kind == "html") else CSP_STATIC
        return _range_response(request, data, media_type="text/html; charset=utf-8", headers={**_HEAD, "Content-Security-Policy": csp})
    if mime in _RASTER:
        return _range_response(request, data, media_type=mime, headers={**_HEAD, "Content-Security-Policy": "sandbox; default-src 'none'"})
    if mime == "image/svg+xml":
        return _range_response(request, data, media_type=mime, headers={**_HEAD, "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"})
    if mime == "application/pdf":
        return _range_response(request, data, media_type="application/pdf", headers={**_HEAD, "Content-Disposition": "inline"})
    if mime.startswith("video/") or mime.startswith("audio/"):
        return _range_response(request, data, media_type=mime, headers={**_HEAD, "Content-Security-Policy": "sandbox; default-src 'none'; media-src 'self' data: blob:"})
    office_html = _office_preview_html(mime, a.title, data)
    if office_html is not None:
        return _range_response(request, office_html.encode("utf-8"), media_type="text/html; charset=utf-8",
                               headers={**_HEAD, "Content-Security-Policy": CSP_STATIC})
    if mime.startswith("text/") or mime in _TEXTY:
        return _range_response(request, data, media_type="text/plain; charset=utf-8", headers={**_HEAD, "Content-Security-Policy": "sandbox; default-src 'none'"})
    raise WorkError("no_preview", "This kind of file has no preview here. Download it instead.", 415).http()


@router.delete("/artifacts/{aid}")
def delete_artifact(aid: str, ctx: Ctx = Depends(current)):
    a = run(P.get_artifact, ctx.st, ctx.s, ctx.principal, aid)
    P.delete_artifact(ctx.st, ctx.s, a)
    _audit(ctx, "work.artifact.delete", aid, a.org_id, profile=a.profile_id)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return {"deleted": True}


# ---- conversations ------------------------------------------------------------------------------------------------------------
_WORK_CONV_IDEM_TTL_S = 120.0


def _work_idem_cache(st) -> tuple[dict[tuple[str, str], tuple[str, float]], threading.Lock]:
    cache = st.__dict__.get("_work2_conv_idem")
    lock = st.__dict__.get("_work2_conv_idem_lock")
    if cache is None or lock is None:
        cache = st.__dict__["_work2_conv_idem"] = {}
        lock = st.__dict__["_work2_conv_idem_lock"] = threading.Lock()
    return cache, lock


class ConversationIn(BaseModel):
    profile_id: str
    project_id: str | None = None
    title: str = Field(default="", max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=64)


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    permission_mode: Mode | None = None
    model_overrides: dict | None = None
    archived: bool | None = None
    pinned: bool | None = None
    project_id: str | None = None
    research_prefs: dict | None = None


@router.get("/conversations")
def list_conversations(profile_id: str | None = None, project_id: str | None = None, standalone: int = 0, archived: int = 0,
                       ctx: Ctx = Depends(current)):
    rows = P.list_conversations(ctx.st, ctx.s, ctx.principal, profile_id=profile_id, project_id=project_id,
                                standalone=bool(standalone), include_archived=bool(archived))
    return _conv_views(ctx, rows)


@router.post("/conversations")
def create_conversation(body: ConversationIn, ctx: Ctx = Depends(current)):
    idem = (body.idempotency_key or "").strip()
    if idem:
        cache, lock = _work_idem_cache(ctx.st)
        now_m = time.monotonic()
        with lock:
            for k in [k for k, (_cid, ts) in cache.items() if now_m - ts > _WORK_CONV_IDEM_TTL_S]:
                cache.pop(k, None)
            hit = cache.get((ctx.user.id, idem))
        if hit is not None:
            existing = ctx.s.get(P.WorkConversation, hit[0])
            if (existing is not None and existing.owner_user_id == ctx.user.id
                    and existing.profile_id == body.profile_id and existing.project_id == body.project_id):
                return _conv_views(ctx, [existing])[0]
    c = run(P.create_conversation, ctx.st, ctx.s, ctx.principal, profile_id=body.profile_id, project_id=body.project_id, title=body.title)
    if idem:
        cache, lock = _work_idem_cache(ctx.st)
        with lock:
            cache[(ctx.user.id, idem)] = (c.id, time.monotonic())
    _audit(ctx, "work.conversation.create", c.id, c.org_id, profile=c.profile_id)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return P.conversation_view(ctx.st, c)


@router.get("/conversations/{cid}")
def get_conversation(cid: str, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    return _conv_views(ctx, [c])[0]


@router.patch("/conversations/{cid}")
def patch_conversation(cid: str, body: ConversationPatch, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    patch = body.model_dump(exclude_unset=True)
    run(P.update_conversation, ctx.st, ctx.s, c, patch)
    if "permission_mode" in patch or "project_id" in patch:
        work_runs.apply_mode(ctx.st, ctx.s, ctx.principal, c)
    _audit(ctx, "work.conversation.update", cid, c.org_id, fields=sorted(patch))
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return _conv_views(ctx, [c])[0]


@router.delete("/conversations/{cid}")
def delete_conversation(cid: str, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    active = ctx.s.execute(select(WkRun.id).where(WkRun.conversation_id == cid, WkRun.status.in_(P.ACTIVE_RUN)).limit(1)).first()
    if active:
        raise WorkError("busy", "A run is still active in this conversation. Stop it first.", 409).http()
    P.delete_conversation(ctx.st, ctx.s, c)
    _audit(ctx, "work.conversation.delete", cid, c.org_id)
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return {"deleted": True}


@router.get("/conversations/{cid}/messages")
def conversation_messages(cid: str, limit: int = 200, ctx: Ctx = Depends(current)):
    c = run(P.get_conversation, ctx.st, ctx.s, ctx.principal, cid)
    return P.list_messages(ctx.st, ctx.s, c, limit)
