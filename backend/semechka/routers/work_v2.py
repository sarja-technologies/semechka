"""Work 0.22.0, part 2 (workstream "engine"): status, models, messages -> runs, run control, events (SSE), transcripts,
approvals, the project/conversation workspace (files, a terminal) and browser views. PLAN.md 5.1; profiles, projects,
knowledge and conversations CRUD are in work_v2_profiles.py (workstream "knowledge").

Anonymous callers get 401 before anything else (the router gate depends on `current`); objects of other people answer 404;
every change is audited. The supervisor is woken only after the request's transaction commits (`events.on_commit`), so it
always sees what it is woken for.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import zipfile
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import audit
from ..deps import Ctx, abegin_write, current, require
from ..work import deps2, engine, events, policy, runs, storage
from ..work import settings as wsettings
from ..work import profiles as P
from ..work.contracts import ExecUnavailable
from ..work.gate import WorkError, ceiling, check, work2_gate
from ..work.journal import limits
from ..work.models import WkAgent, WkExecSession, WkRun
from ..work.tools import core

router = APIRouter(prefix="/api/work/v2", dependencies=[Depends(work2_gate)])
# GET /status runs the same gate itself: a person who holds `mode.work` asks it on every page load, and while Work is
# switched off that answer is {enabled: false} with the reason, not a 403 the browser logs as a failed request on every page
# of a server without Work. Without the permission it is still the gate's 403, so nobody else learns how Work is configured.
status_router = APIRouter(prefix="/api/work/v2")

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except WorkError as e:
        raise e.http() from None


def _audit(ctx: Ctx, action: str, target: str, org_id: str | None = None, **detail) -> None:
    audit.record(ctx.s, ctx.user.id, action, target, detail, ip=ctx.ip, org_id=org_id)


def _kick_after(ctx: Ctx) -> None:
    st = ctx.st
    events.on_commit(st, ctx.s, lambda: engine.kick(st))


def _err(code: str, message: str, status: int) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


# ---- status and models ---------------------------------------------------------------------------------------------------
@status_router.get("/status")
def status(ctx: Ctx = Depends(current)):
    st, s = ctx.st, ctx.s
    try:
        check(st, s, ctx.principal)
    except WorkError as e:
        if e.code == "disabled" and ctx.principal.can("mode.work"):
            return {"enabled": False, "code": e.code, "message": e.message}
        raise e.http() from None
    L = limits(st, s)
    problems: list[str] = []
    try:
        be = deps2.exec_backend(st, s)
    except Exception:  # a broken execution client is a problem to show, not a 500
        be = None
        problems.append("The execution host client failed to start.")
    try:
        research = deps2.research_client(st, s)
    except Exception:
        research = None
        problems.append("The research client failed to start.")
    exec_info = deps2.exec_status(st, s)
    if not exec_info.get("ready"):
        problems.append(exec_info.get("detail") or "The execution host is not ready.")
    ready_models = 0
    try:
        mc = deps2.modelcaps(st)
        ready_models = sum(1 for i in mc.list_models(st, s, ctx.principal) if i.caps.work_ready)
    except WorkError as e:
        problems.append(e.message)
    if not ready_models:
        problems.append("No work-ready model is available to you (it needs tool calling and enough context).")
    try:
        deps2.profiles(st)
    except WorkError as e:
        problems.append(e.message)
    caps = core.capabilities(be, research, knowledge=deps2.context_builder(st) is not None)
    sup = engine.get(st)
    return {"enabled": True, "ready": bool(ready_models) and sup is not None, "problems": problems,
            "exec": exec_info,
            "research": {"search": "search" in caps, "fetch": "fetch" in caps, "browser": "browser" in caps},
            "modes": policy.allowed_modes(ceiling(st, s, ctx.principal)),
            "limits": {"max_parallel_agents": L.max_parallel_agents, "parallel_ceiling": L.parallel_ceiling,
                       "max_depth": L.max_depth, "max_agents": L.max_agents, "budget_tokens": L.tokens,
                       "budget_wall_s": L.wall_s, "budget_tool_calls": L.tool_calls, "upload_max_mb": L.upload_max_mb,
                       "artifact_max_mb": L.artifact_max_mb},
            "models_ready": ready_models,
            "orchestrator": {"running": sup is not None, "agents_running_here": len(sup.runners) if sup else 0},
            "tools_unavailable": core.unavailable(st, caps)}


@router.get("/models")
def models(ctx: Ctx = Depends(current)):
    mc = run(deps2.modelcaps, ctx.st)
    return mc.models_payload(mc.list_models(ctx.st, ctx.s, ctx.principal))


@router.get("/models/auto")
def auto_model(profile_id: str = Query(..., min_length=1, max_length=64), project_id: str | None = Query(None, max_length=64),
               model: str | None = Query(None, max_length=200), reasoning: str | None = Query(None, max_length=16),
               ctx: Ctx = Depends(current)):
    """Read-only: what a new run of this profile (or project, or conversation) would use for its model and reasoning.
    "id"/"label" = the automatic pick with nothing chosen (null = no model available to this person now), as before.
    "setting" = what a run uses now, with the conversation's own choice (model, reasoning) given in the query, if any;
    "inherited" = the same without that choice. Each has {model: {id,label}|null, from: conversation|project|profile|automatic,
    unusable: {from,id}|null (a saved choice the run cannot use, so it uses the automatic pick), reasoning: {value, from, levels}}.
    Nothing is loaded or saved. The profile and project must be the caller's (uniform 404 otherwise)."""
    sc = run(P.for_user, ctx.st, ctx.s, ctx.principal, profile_id, project_id)
    mc = run(deps2.modelcaps, ctx.st)
    info = mc.choose(ctx.st, ctx.s, ctx.principal, "orchestrator", prefs={"org_id": sc.org_id}, pool=None, prefer_loaded=True)
    both = wsettings.resolve(ctx.st, ctx.s, ctx.principal, profile_id, project_id, {"orchestrator": model or "", "reasoning": reasoning or ""})
    return {"id": info.id if info is not None else None, "label": info.label if info is not None else None, **both}


@router.post("/models/{model_id}/probe")
async def probe_model(model_id: str, allow_load: int = Query(0, ge=0, le=1), ctx: Ctx = Depends(require("admin.models.manage"))):
    """Admin only. With allow_load=1 the models workstream may load the model (only when memory allows; see modelcaps.probe)."""
    mc = run(deps2.modelcaps, ctx.st)
    try:
        await mc.probe(ctx.st, ctx.s, model_id, allow_load=bool(allow_load), created_by=ctx.user.id)
    except WorkError as e:
        raise e.http() from None
    except Exception as e:
        code, message = getattr(e, "code", None), getattr(e, "message", None)
        if code and message:
            raise _err(code, message, int(getattr(e, "status", 409))) from None
        raise
    info = mc.get_model(ctx.st, ctx.s, ctx.principal, model_id)
    await abegin_write(ctx)
    _audit(ctx, "work.model.probe", model_id, allow_load=bool(allow_load))
    if info is None:
        raise _err("not_found", "No such model.", 404)
    return mc.models_payload([info])[0]


# ---- messages -> runs --------------------------------------------------------------------------------------------------------
class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=60000)
    attachments: list[dict] | None = Field(default=None, max_length=20)
    kind: Literal["message", "queue", "interrupt", "redirect"] = "message"
    client_msg_id: str | None = Field(default=None, max_length=64)
    agent_id: str | None = Field(default=None, max_length=32)          # engine addition: address one agent of the active run
    strategy: Literal["auto", "single_agent", "deep"] | None = None    # engine addition: for a new run


@router.post("/conversations/{cid}/messages")
async def post_message(cid: str, body: MessageIn, ctx: Ctx = Depends(current)):
    """A new run when the conversation has none active; otherwise the run's inbox (message / interrupt / redirect) or its
    queue (a follow-up run after this one)."""
    st = ctx.st
    mc = run(deps2.modelcaps, st)
    refresh = getattr(mc, "refresh_residency", None)
    if refresh is not None:   # model residency is fetched here, without blocking, not inside the write transaction below
        try:
            await refresh(st)
        except Exception:  # stale residency only changes which model is preferred
            pass
    await abegin_write(ctx)
    out = run(runs.submit_message, st, ctx.s, user=ctx.user, principal=ctx.principal, cid=cid, text=body.text,
              kind=body.kind, attachments=body.attachments, client_msg_id=body.client_msg_id, agent_id=body.agent_id,
              strategy=body.strategy)
    run_row = ctx.s.get(WkRun, out["run_id"])
    _audit(ctx, "work.message.send", out["message_id"], run_row.org_id if run_row else None, conversation=cid,
           run=out["run_id"], delivered=out["delivered"], kind=body.kind, chars=len(body.text))
    target = out.pop("interrupt", None)

    def wake():
        engine.kick(st)
        if target:
            engine.interrupt(st, target)   # stop the target's model stream now; the message is its next step
    events.on_commit(st, ctx.s, wake)
    return out


# ---- runs ----------------------------------------------------------------------------------------------------------------------
@router.get("/runs")
def list_runs(active: int = Query(0, ge=0, le=1), limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(current)):
    return runs.list_runs(ctx.st, ctx.s, ctx.user.id, active=bool(active), limit=limit)


@router.get("/projects/{prj}/runs")
def project_runs(prj: str, active: int = Query(0, ge=0, le=1), limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(current)):
    """The runs of one of the caller's projects, newest activity first (404 for a project that is not theirs)."""
    p = run(runs.project_for, ctx.s, ctx.user.id, prj)
    return {"runs": runs.list_runs(ctx.st, ctx.s, ctx.user.id, active=bool(active), limit=limit, project_id=p.id)}


@router.get("/runs/{rid}")
def get_run(rid: str, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    return runs.run_view(ctx.st, ctx.s, r)


@router.get("/runs/{rid}/events")
async def run_events(rid: str, request: Request, since: int = Query(0, ge=0), focus: str = Query("", max_length=400),
                     include_reasoning: int = Query(0, ge=0, le=1), ctx: Ctx = Depends(current)):
    """SSE: durable events after `since` (or Last-Event-ID), then live; `delta` frames only for the focused agent ids
    (`focus=*`: every agent of this run). Internal reasoning deltas are excluded unless `include_reasoning=1`."""
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    want = {x for x in focus.split(",") if x.strip()}
    if events.ALL in want:
        want = {events.ALL}
    elif want:
        ids = {a for (a,) in ctx.s.execute(select(WkAgent.id).where(WkAgent.run_id == r.id)).all()}
        want &= ids
    last = since
    lid = request.headers.get("last-event-id")
    if lid and lid.isdigit():
        last = max(last, int(lid))
    st, org_id = ctx.st, r.org_id
    ctx.s.commit()  # a stream must not hold a connection
    return StreamingResponse(events.sse(st, run_id=rid, org_id=org_id, since_id=last, focus=want,
                                        is_disconnected=request.is_disconnected, include_reasoning=bool(include_reasoning)),
                             media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/runs/{rid}/agents/{aid}/transcript")
def transcript(rid: str, aid: str, ctx: Ctx = Depends(current)):
    a, r = run(runs.agent_for, ctx.s, ctx.user.id, aid)
    if r.id != rid:
        raise _err("not_found", "No such agent.", 404)
    return runs.transcript(ctx.st, ctx.s, r, a)


class CancelIn(BaseModel):
    mode: Literal["normal", "graceful", "hard"] = "normal"


@router.post("/runs/{rid}/cancel")
def cancel_run(rid: str, body: CancelIn | None = Body(default=None), ctx: Ctx = Depends(current)):
    st = ctx.st
    mode = body.mode if body is not None else "normal"
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    if r.status in runs.RUN_TERMINAL:
        return runs.run_out(r)
    reason = {"normal": "Cancelled by you.", "graceful": "Stopped gracefully by you.", "hard": "Hard-stopped by you."}[mode]
    out = runs.cancel_tree(st, ctx.s, r, reason=reason, by=ctx.user.id, mode=mode)
    _audit(ctx, "work.run.cancel", rid, r.org_id, live=len(out["live"]), mode=mode)
    events.on_commit(st, ctx.s, lambda: engine.after_api_cancel(st, out))
    return runs.run_out(r)


@router.post("/runs/{rid}/pause")
def pause_run(rid: str, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    live = run(runs.request_pause, ctx.st, ctx.s, r, ctx.user.id)
    _audit(ctx, "work.run.pause", rid, r.org_id, running=len(live))
    _kick_after(ctx)
    return {**runs.run_out(r), "still_running": live}


@router.post("/runs/{rid}/resume")
def resume_run(rid: str, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    run(runs.resume, ctx.st, ctx.s, r, ctx.user.id)
    _audit(ctx, "work.run.resume", rid, r.org_id)
    _kick_after(ctx)
    return runs.run_out(r)


class PlanIn(BaseModel):
    tasks: list[dict] = Field(min_length=1, max_length=64)
    notes: str = Field(default="", max_length=4000)


@router.post("/runs/{rid}/plan")
def edit_plan(rid: str, body: PlanIn, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    out = run(runs.revise_plan, ctx.st, ctx.s, r, tasks=body.tasks, notes=body.notes, author="user")
    _audit(ctx, "work.plan.edit", rid, r.org_id, version=out["version"])
    _kick_after(ctx)
    return {**out, "plan": runs.plan_of(ctx.st, ctx.s, r)}


@router.post("/runs/{rid}/plan/approve")
def approve_plan(rid: str, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    run(runs.approve_plan, ctx.st, ctx.s, r, ctx.user.id)
    _audit(ctx, "work.plan.approve", rid, r.org_id, version=r.plan_version)
    _kick_after(ctx)
    return runs.run_out(r)


@router.post("/agents/{aid}/cancel")
def cancel_agent(aid: str, ctx: Ctx = Depends(current)):
    st = ctx.st
    a, r = run(runs.agent_for, ctx.s, ctx.user.id, aid)
    if a.status in runs.AGENT_TERMINAL:
        return runs.agent_out(a)
    root = None if a.parent_agent_id is None else a.id   # cancelling the lead cancels the run
    out = runs.cancel_tree(st, ctx.s, r, root_id=root, reason="Cancelled by you.", by=ctx.user.id)
    _audit(ctx, "work.agent.cancel", aid, r.org_id, run=r.id)
    events.on_commit(st, ctx.s, lambda: engine.after_api_cancel(st, out))
    return runs.agent_out(a)


class DecisionIn(BaseModel):
    decision: Literal["approve", "deny"]
    note: str = Field(default="", max_length=2000)


@router.post("/tool_calls/{tcid}/decision")
def decide(tcid: str, body: DecisionIn, ctx: Ctx = Depends(current)):
    tc, r = run(runs.call_for, ctx.s, ctx.user.id, tcid)
    run(runs.decide_call, ctx.st, ctx.s, tc, r, approve=body.decision == "approve", note=body.note, by=ctx.user.id)
    _audit(ctx, "work.tool_call.decision", tcid, r.org_id, run=r.id, tool=tc.tool, decision=body.decision)
    _kick_after(ctx)
    return runs.call_out(ctx.st, tc, r.org_id)


@router.get("/tool_calls/{tcid}/result")
def call_result(tcid: str, ctx: Ctx = Depends(current)):
    tc, r = run(runs.call_for, ctx.s, ctx.user.id, tcid)
    return runs.call_result(ctx.st, tc, r)


# ---- workspace: files and a terminal for the person ----------------------------------------------------------------------
def _workspace(ctx: Ctx, kind: str, oid: str) -> tuple[str, str, str | None]:
    """-> (workspace id, org id, project id) of the caller's project or conversation (404 otherwise)."""
    if kind == "projects":
        p = run(runs.project_for, ctx.s, ctx.user.id, oid)
        return p.workspace_id, p.org_id, p.id
    c = run(runs.conversation_for, ctx.s, ctx.user.id, oid)
    ws = runs.workspace_of(ctx.s, c)
    return ws, c.org_id, c.project_id


def _backend(ctx: Ctx):
    be = deps2.exec_backend(ctx.st, ctx.s)
    if be is None:
        raise _err("exec_unavailable", "No execution host is configured or reachable, so there is no workspace.", 503)
    return be


def _path(p: str | None, *, root: bool = True) -> str:
    try:
        return core.norm_path(p, allow_root=root)
    except core.ToolError as e:
        raise _err("invalid_path", str(e), 422) from None


async def _host(coro):
    """Host errors as API errors. Order matters: the real client's 'not found' errors are FileNotFoundError / LookupError AND
    ExecUnavailable (ExecRefused); a refusal with a 4xx status (too large, bad request, quota) keeps that status."""
    try:
        return await coro
    except FileNotFoundError:
        raise _err("not_found", "No such file or folder in the workspace.", 404) from None
    except LookupError:
        raise _err("not_found", "No such file, folder or command on the execution host.", 404) from None
    except ExecUnavailable as e:
        status = int(getattr(e, "status", 0) or 0)
        if 400 <= status < 500 and status not in (401, 403, 404):    # auth problems are the server's, not the person's
            raise _err(str(getattr(e, "code", "") or "refused"), str(e), status) from None
        raise _err("exec_unavailable", str(e) or "The execution host is unavailable.", 503) from None


@router.get("/{kind}/{oid}/workspace/tree")
async def ws_tree(kind: Literal["projects", "conversations"], oid: str, path: str = Query("", max_length=1000),
                  depth: int = Query(1, ge=1, le=6), ctx: Ctx = Depends(current)):
    ws, _org, _prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    p = _path(path)
    st = ctx.st
    ctx.s.commit()
    await _host(be.ensure_workspace(ws))
    rows = await _host(be.list_files(ws, p, depth=depth))
    origins = await asyncio.to_thread(storage.ws_origins, st, ws)
    return {"path": p, "entries": [{"path": e.path, "kind": e.kind, "size": e.size, "mtime": e.mtime,
                                    "origin": storage.file_origin(origins, e.path) if e.kind == "file" else None}
                                   for e in sorted(rows, key=lambda e: e.path)[:5000]], "truncated": len(rows) > 5000}


@router.get("/{kind}/{oid}/workspace/search")
async def ws_search(kind: Literal["projects", "conversations"], oid: str, q: str = Query("", max_length=300),
                    ctx: Ctx = Depends(current)):
    ws, _org, _prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    needle = q.strip().lower()
    st = ctx.st
    ctx.s.commit()
    await _host(be.ensure_workspace(ws))
    rows = await _host(be.list_files(ws, "", depth=6))
    origins = await asyncio.to_thread(storage.ws_origins, st, ws)
    matched = [e for e in sorted(rows, key=lambda e: e.path) if not needle or needle in e.path.lower()][:500]
    return {"query": q.strip(), "entries": [{"path": e.path, "kind": e.kind, "size": e.size, "mtime": e.mtime,
                                             "origin": storage.file_origin(origins, e.path) if e.kind == "file" else None}
                                            for e in matched]}


@router.get("/{kind}/{oid}/workspace/zip")
async def ws_zip(kind: Literal["projects", "conversations"], oid: str, path: str = Query("", max_length=1000),
                 ctx: Ctx = Depends(current)):
    """Download a workspace directory (or the entire workspace when path='') as a ZIP archive."""
    ws, _org, _prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    p = _path(path)
    cap = min(128_000_000, max(16_000_000, limits(ctx.st, ctx.s).upload_max_mb * 1_000_000))
    ctx.s.commit()
    await _host(be.ensure_workspace(ws))
    rows = await _host(be.list_files(ws, p, depth=6))
    files = [e for e in sorted(rows, key=lambda e: e.path) if e.kind == "file"]
    total = 0
    pairs: list[tuple[str, bytes]] = []
    prefix = (p + "/") if p else ""
    for e in files[:2000]:
        if e.size > 64_000_000 or total + e.size > cap:
            raise _err("too_large", "This folder exceeds the ZIP download size limit.", 413)
        data = await _host(be.read_file(ws, e.path, max_bytes=min(64_000_000, cap - total + 1)))
        total += len(data)
        if total > cap:
            raise _err("too_large", "This folder exceeds the ZIP download size limit.", 413)
        rel = e.path[len(prefix):] if prefix and e.path.startswith(prefix) else e.path
        pairs.append((rel or e.path.rsplit("/", 1)[-1], data))

    def build_zip() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if not pairs:
                zf.writestr(".empty", b"")
            for arc, raw in pairs:
                zf.writestr(arc, raw)
        return buf.getvalue()

    archive = await asyncio.to_thread(build_zip)
    base_raw = p.rsplit("/", 1)[-1] if p else f"workspace-{oid[:12]}"
    safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in base_raw).strip("_.") or "workspace"
    return Response(archive, media_type="application/zip",
                    headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{safe_name}.zip"'})


@router.get("/{kind}/{oid}/workspace/file")
async def ws_read(kind: Literal["projects", "conversations"], oid: str, path: str = Query(..., max_length=1000),
                  ctx: Ctx = Depends(current)):
    ws, _org, _prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    p = _path(path, root=False)
    cap = limits(ctx.st, ctx.s).upload_max_mb * 1_000_000
    ctx.s.commit()
    data = await _host(be.read_file(ws, p, max_bytes=cap + 1))
    if len(data) > cap:
        raise _err("too_large", "The file is larger than the download limit.", 413)
    name = p.rsplit("/", 1)[-1].replace('"', "")
    return Response(data, media_type="application/octet-stream",
                    headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{name}"'})


@router.put("/{kind}/{oid}/workspace/file")
async def ws_write(kind: Literal["projects", "conversations"], oid: str, request: Request, path: str = Query(..., max_length=1000),
                   ctx: Ctx = Depends(current)):
    """Upload: the raw request body, or a multipart form with one 'file' field. Recorded with origin='source'."""
    ws, org, prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    p = _path(path, root=False)
    cap = limits(ctx.st, ctx.s).upload_max_mb * 1_000_000
    st = ctx.st
    ctx.s.commit()
    if (request.headers.get("content-type") or "").startswith("multipart/form-data"):
        form = await request.form(max_files=1)
        f = form.get("file")
        if f is None or not hasattr(f, "read"):
            raise _err("invalid", "Send the file in a form field named 'file'.", 422)
        data = await f.read(cap + 1)
    else:
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > cap:
                break
        data = bytes(buf)
    if len(data) > cap:
        raise _err("too_large", f"Uploads are limited to {cap // 1_000_000} MB.", 413)
    await _host(be.ensure_workspace(ws))
    await _host(be.write_file(ws, p, data))
    await asyncio.to_thread(storage.ws_mark_origin, st, ws, p, "source")
    await abegin_write(ctx)
    _audit(ctx, "work.workspace.upload", f"{kind}/{oid}", org, path=p, bytes=len(data))
    q_runs = select(WkRun).where(WkRun.status.not_in(runs.RUN_TERMINAL))
    q_runs = q_runs.where(WkRun.project_id == prj) if prj else q_runs.where(WkRun.conversation_id == oid)
    for r in ctx.s.execute(q_runs).scalars():
        runs._ev(st, ctx.s, r, "workspace_changed", {"action": "upload", "path": p, "origin": "source", "size": len(data)})
    return {"path": p, "size": len(data)}


@router.delete("/{kind}/{oid}/workspace/file")
async def ws_delete(kind: Literal["projects", "conversations"], oid: str, path: str = Query(..., max_length=1000),
                    ctx: Ctx = Depends(current)):
    ws, org, prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    p = _path(path, root=False)
    st = ctx.st
    ctx.s.commit()
    await _host(be.delete_file(ws, p))
    await asyncio.to_thread(storage.ws_mark_origin, st, ws, p, None)
    await abegin_write(ctx)
    _audit(ctx, "work.workspace.delete", f"{kind}/{oid}", org, path=p)
    q_runs = select(WkRun).where(WkRun.status.not_in(runs.RUN_TERMINAL))
    q_runs = q_runs.where(WkRun.project_id == prj) if prj else q_runs.where(WkRun.conversation_id == oid)
    for r in ctx.s.execute(q_runs).scalars():
        runs._ev(st, ctx.s, r, "workspace_changed", {"action": "delete", "path": p, "origin": None})
    return {"path": p, "deleted": True}


class ExecIn(BaseModel):
    command: str = Field(min_length=1, max_length=20000)
    cwd: str = Field(default="", max_length=1000)
    network: bool = False
    timeout_s: int = Field(default=600, ge=5, le=3600)


def _exec_token(st, user_id: str, backend: str, remote: str) -> str:
    """The person's exec id: the host's id plus a MAC over (person, backend, host id), so only the person who started a command
    can stream or cancel it, with no table to keep."""
    return f"{remote}~{st.vault.mac(f'{user_id}:{backend}:{remote}', 'work2-exec')[:32]}"


def _exec_remote(ctx: Ctx, be, token: str) -> str:
    remote = token.rpartition("~")[0]
    if not remote or not hmac.compare_digest(_exec_token(ctx.st, ctx.user.id, be.name, remote), token):
        raise _err("not_found", "No such command.", 404)
    return remote


@router.post("/{kind}/{oid}/workspace/exec")
async def ws_exec(kind: Literal["projects", "conversations"], oid: str, body: ExecIn, ctx: Ctx = Depends(current)):
    """The person's own terminal in the workspace container (their action: no approval; network only when asked and offered)."""
    ws, org, prj = _workspace(ctx, kind, oid)
    be = _backend(ctx)
    if "exec" not in (be.capabilities or set()):
        raise _err("exec_unavailable", core.MISSING["exec"], 503)
    if body.network and "network" not in (be.capabilities or set()):
        raise _err("exec_unavailable", core.MISSING["network"], 503)
    cwd = "/work/" + _path(body.cwd) if body.cwd.strip() else "/work"
    L = limits(ctx.st, ctx.s)
    ctx.s.commit()
    labels = {"semechka.user": ctx.user.id, "semechka.terminal": "1"}
    remote = None
    for attempt in (0, 1):
        sess = await _host(engine.exec_session(ctx.st, be, run_id=None, agent_id=None, project_id=prj, workspace_id=ws,
                                               network=body.network, labels=labels, L=L, fresh=attempt == 1))
        try:
            remote = await be.exec(sess, shell=body.command, cwd=cwd, timeout_s=min(body.timeout_s, L.exec_timeout_s))
            break
        except LookupError:       # first: the real client's SessionGone is a LookupError and an ExecUnavailable
            if attempt == 1:
                raise _err("exec_unavailable", "The container session could not be opened.", 503) from None
        except ExecUnavailable as e:
            raise _err("exec_unavailable", str(e) or "The execution host is unavailable.", 503) from None
    await abegin_write(ctx)
    _audit(ctx, "work.workspace.exec", f"{kind}/{oid}", org, cwd=cwd, chars=len(body.command), network=body.network)
    return {"exec_id": _exec_token(ctx.st, ctx.user.id, be.name, remote)}


@router.get("/exec/{exec_id}/stream")
async def exec_stream(exec_id: str, request: Request, offset: int = Query(0, ge=0), ctx: Ctx = Depends(current)):
    """SSE: `stdout` frames {text} (id = output offset, so a reconnect resumes), then one `exit` frame {state, exit_code}."""
    be = _backend(ctx)
    remote = _exec_remote(ctx, be, exec_id)
    lid = request.headers.get("last-event-id")
    pos = max(offset, int(lid)) if lid and lid.isdigit() else offset
    ctx.s.commit()

    async def gen():
        nonlocal pos
        yield "retry: 2000\n\n"
        q: asyncio.Queue = asyncio.Queue(maxsize=256)

        events_of = getattr(be, "exec_events", None)    # the workhost client: records with the host's byte offsets

        async def pump():
            try:
                if events_of is not None:
                    async for ev in events_of(remote, pos):
                        if isinstance(ev.get("text"), str):
                            await q.put((int(ev.get("next") or 0), ev["text"]))
                else:
                    n = pos
                    async for chunk in be.exec_stream(remote, pos):
                        n += len(chunk.encode())
                        await q.put((n, chunk))
            except Exception:
                pass
            await q.put(None)
        t = asyncio.get_running_loop().create_task(pump())
        try:
            while True:
                if await request.is_disconnected():
                    return
                try:
                    chunk = await asyncio.wait_for(q.get(), 15.0)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if chunk is None:
                    break
                pos, text = chunk           # the SSE id is the host's output offset (bytes), so Last-Event-ID resumes exactly
                yield f"id: {pos}\nevent: stdout\ndata: {json.dumps({'text': text})}\n\n"
            try:
                res = await be.exec_status(remote)
                end = {"state": res.state, "exit_code": res.exit_code, "seconds": res.seconds}
            except Exception:
                end = {"state": "unknown", "exit_code": None}
            yield f"event: exit\ndata: {json.dumps(end)}\n\n"
        finally:
            t.cancel()
    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/exec/{exec_id}/cancel")
async def exec_cancel(exec_id: str, ctx: Ctx = Depends(current)):
    be = _backend(ctx)
    remote = _exec_remote(ctx, be, exec_id)
    ctx.s.commit()
    await _host(be.exec_cancel(remote))
    await abegin_write(ctx)
    _audit(ctx, "work.workspace.exec_cancel", remote)
    return {"exec_id": exec_id, "cancelled": True}


# ---- browser views ---------------------------------------------------------------------------------------------------------
@router.get("/runs/{rid}/browser")
def run_browsers(rid: str, ctx: Ctx = Depends(current)):
    r = run(runs.run_for, ctx.s, ctx.user.id, rid)
    rows = ctx.s.execute(select(WkExecSession).where(WkExecSession.run_id == r.id, WkExecSession.kind == "browser")
                         .order_by(WkExecSession.created_at)).scalars()
    return [{"id": x.id, "agent_id": x.agent_id, "url": x.url, "title": x.title, "state": x.state, "updated_at": x.last_used_at}
            for x in rows]


@router.get("/browser/{bid}/screenshot")
async def browser_screenshot(bid: str, live: int = Query(0, ge=0, le=1), ctx: Ctx = Depends(current)):
    """The newest screenshot the agent took (research tools store it), or with live=1 / none stored, a fresh one from the host."""
    x = ctx.s.get(WkExecSession, bid)
    r = ctx.s.get(WkRun, x.run_id) if x is not None and x.run_id else None
    if x is None or x.kind != "browser" or r is None or r.user_id != ctx.user.id:
        raise _err("not_found", "No such browser.", 404)
    png = None
    if not live:
        try:
            from ..work.tools import research as rt   # workstream "research"; optional
            png = rt.latest_screenshot(ctx.st, ctx.s, run_id=r.id, profile_id=r.profile_id, session_id=x.id)
        except (ImportError, AttributeError):
            png = None
    remote, state = x.remote_id, x.state
    if png is None:
        if state != "open":
            raise _err("not_found", "This browser is closed and has no stored screenshot.", 404)
        be = _backend(ctx)
        ctx.s.commit()
        resp = await _host(be.browser(remote, {"action": "screenshot"}))
        b64 = str((resp or {}).get("screenshot_b64") or "")
        if not b64:
            raise _err("no_screenshot", "The browser did not return a screenshot.", 502)
        png = base64.b64decode(b64)
    return Response(png, media_type="image/png", headers={**NO_STORE, "Content-Security-Policy": "default-src 'none'"})
