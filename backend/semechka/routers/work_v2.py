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

from .. import audit, services, work_skills, work_svc
from ..deps import Ctx, abegin_write, current, require
from ..models import Conversation
from ..models_work import WorkSkill
from ..work import deps2, engine, events, policy, runs, storage
from ..work import settings as wsettings
from ..work import profiles as P
from ..work.contracts import ExecUnavailable
from ..work.gate import WorkError, ceiling, check, user_work_prefs, work2_gate
from ..work.journal import limits
from ..work.models import WkAgent, WkExecSession, WkRun, WorkArtifact2, WorkConversation, WorkProfile, WorkProject, WorkSource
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


_DEFAULT_EFFORT_LABELS = {
    "low": "Light",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra High",
    "max": "Max",
    "off": "Off",
    "on": "On",
}


def _enrich_models_payload(mc, infos: list, payload: list[dict]) -> list[dict]:
    """Ensure every model object carries reasoning_mode, reasoning_levels, reasoning_default and effort_labels."""
    desc_fn = getattr(mc, "reasoning_descriptor", None)
    out = []
    for idx, row in enumerate(payload):
        item = dict(row)
        info = infos[idx] if idx < len(infos) else None
        caps = getattr(info, "caps", None) if info is not None else None
        desc = None
        if callable(desc_fn) and info is not None:
            try:
                desc = desc_fn(info)
            except Exception:
                desc = None
        levels = list(
            item.get("reasoning_levels")
            or (desc.get("reasoning_levels") if isinstance(desc, dict) else None)
            or (getattr(caps, "reasoning_levels", None) if caps is not None else None)
            or []
        )
        mode = (
            item.get("reasoning_mode")
            or (desc.get("reasoning_mode") if isinstance(desc, dict) else None)
            or (getattr(caps, "reasoning_mode", None) if caps is not None else None)
        )
        if not mode:
            if any(lv in ("off", "on") for lv in levels):
                mode = "toggle"
            elif levels:
                mode = "effort"
            elif item.get("reasoning") or (getattr(caps, "reasoning", False) if caps is not None else False):
                mode = "toggle"
                levels = ["off", "on"]
            else:
                mode = "none"
                levels = []
        default = (
            item["reasoning_default"]
            if "reasoning_default" in item
            else (desc.get("reasoning_default") if isinstance(desc, dict) and "reasoning_default" in desc
                  else getattr(caps, "reasoning_default", None))
        )
        if default is None and mode != "none" and levels:
            if mode == "effort":
                default = "medium" if "medium" in levels else levels[0]
            elif mode == "toggle":
                default = "on" if "on" in levels else levels[0]
        labels = (
            item.get("effort_labels")
            or (desc.get("effort_labels") if isinstance(desc, dict) else None)
            or (getattr(caps, "effort_labels", None) if caps is not None else None)
            or {lv: _DEFAULT_EFFORT_LABELS.get(lv, str(lv).title()) for lv in levels}
        )
        item["reasoning_mode"] = mode
        item["reasoning_levels"] = levels
        item["reasoning_default"] = default
        item["effort_labels"] = dict(labels)
        out.append(item)
    return out


@router.get("/models")
def models(ctx: Ctx = Depends(current)):
    mc = run(deps2.modelcaps, ctx.st)
    infos = mc.list_models(ctx.st, ctx.s, ctx.principal)
    return _enrich_models_payload(mc, infos, mc.models_payload(infos))


def _compute_capabilities(ctx: Ctx, profile_id: str | None = None) -> dict:
    st, s, p = ctx.st, ctx.s, ctx.principal
    g = lambda k: st.settings.value_for(s, k, p)  # noqa: E731
    disabled: set[str] = set()
    if profile_id:
        sc = run(P.for_user, st, s, p, profile_id)
        prof = s.get(WorkProfile, sc.profile_id)
        disabled = set(((prof.tool_prefs or {}).get("disabled") if prof else None) or [])
    up = user_work_prefs(st, s, p)
    if up.get("disabled_tool_names"):
        disabled |= set(up["disabled_tool_names"])
    try:
        be = deps2.exec_backend(st, s)
    except Exception:
        be = None
    try:
        research = deps2.research_client(st, s)
    except Exception:
        research = None
    caps = core.capabilities(be, research, knowledge=deps2.context_builder(st) is not None)
    file_upload = bool(g("ui.file_upload"))
    attachments = bool(g("chat.attachments") and p.can("chat.attach") and file_upload)
    img_state = services.mode_state(s, p, st, "image")
    vid_state = services.mode_state(s, p, st, "video")
    image_generation = bool(img_state.get("enabled") and g("ui.image_gen")) and "generate_image" not in disabled
    media_library = bool(attachments or image_generation or (vid_state.get("enabled") and g("ui.video_gen")))
    web_search = ("search" in caps) and ("web_search" not in disabled)
    academic_search = ("fetch" in caps) and ("academic_search" not in disabled)
    browser = ("browser" in caps) and ("browser_open" not in disabled)
    sandbox_shell = ("exec" in caps) and ("run_command" not in disabled)
    persistent_workspace = "persistent" in caps
    voice_input = getattr(st, "transcriber", None) is not None
    mcp_raw = g("goose.mcp_servers")
    mcp_servers = [
        {"id": str(k), "label": str(v.get("label") or k), "description": str(v.get("description") or "")}
        for k, v in (mcp_raw.items() if isinstance(mcp_raw, dict) else ())
        if isinstance(v, dict) and v.get("enabled", True)
    ]
    org_id = work_svc.user_org(s, ctx.user.id)
    skills = []
    if org_id is not None:
        skill_rows = s.execute(
            work_skills.visible_query(org_id, ctx.user.id).order_by(WorkSkill.scope.desc(), WorkSkill.name)
        ).scalars().all()
        skills = [work_skills.summary(sk, p, ctx.user.id) for sk in skill_rows if sk.enabled]
    return {
        "attachments": attachments,
        "media_library": media_library,
        "image_generation": image_generation,
        "web_search": web_search,
        "academic_search": academic_search,
        "browser": browser,
        "sandbox_shell": sandbox_shell,
        "persistent_workspace": persistent_workspace,
        "knowledge": "knowledge" in caps,
        "voice_input": voice_input,
        "mcp_servers": mcp_servers,
        "skills": skills,
    }


@router.get("/capabilities")
def capabilities_endpoint(profile_id: str | None = Query(default=None, max_length=64), ctx: Ctx = Depends(current)):
    return _compute_capabilities(ctx, profile_id=profile_id)


@router.get("/suggestions")
def suggestions_endpoint(project_id: str | None = Query(default=None, max_length=64),
                         profile_id: str | None = Query(default=None, max_length=64),
                         ctx: Ctx = Depends(current)):
    st, s, p = ctx.st, ctx.s, ctx.principal
    caps = _compute_capabilities(ctx, profile_id=profile_id)
    pj: WorkProject | None = None
    eff_profile_id = profile_id
    if project_id:
        sc = run(P.project_scope, st, s, p, project_id)
        pj = P._project(s, sc, project_id)
        eff_profile_id = pj.profile_id
    elif profile_id:
        run(P.for_user, st, s, p, profile_id)

    items: list[dict] = []
    seen_titles: set[str] = set()

    def _add(sid: str, title: str, prompt: str, kind: str) -> None:
        t = " ".join((title or "").split())[:72]
        if not t or t.lower() in seen_titles or len(items) >= 3:
            return
        seen_titles.add(t.lower())
        items.append({"id": sid, "title": t, "prompt": prompt.strip(), "kind": kind})

    if pj is not None:
        objectives = P.dec_profile(st, pj.profile_id, pj.objectives_enc).strip()
        brief = P.dec_profile(st, pj.profile_id, pj.brief_enc).strip()
        focus_text = objectives or brief
        if focus_text:
            snippet = " ".join(focus_text.splitlines()[0].split())[:100]
            _add("project-focus", f"Advance {pj.name}: {snippet[:42]}",
                 f"Based on the {pj.name} project brief ({snippet}), outline the next concrete milestone and begin drafting it.",
                 "project")
        sources = s.execute(select(WorkSource).where(WorkSource.profile_id == pj.profile_id, WorkSource.project_id == pj.id)
                            .order_by(WorkSource.created_at.desc()).limit(3)).scalars().all()
        for idx, src in enumerate(sources):
            name = (src.title or src.filename or "").strip()
            if name:
                _add(f"source-{idx}", f"Analyze {name[:48]}",
                     f"Review the project source \"{name}\" and produce a structured summary of key findings and open questions.",
                     "source")
                break
        arts = s.execute(select(WorkArtifact2).where(WorkArtifact2.profile_id == pj.profile_id, WorkArtifact2.project_id == pj.id)
                         .order_by(WorkArtifact2.created_at.desc()).limit(2)).scalars().all()
        for idx, art in enumerate(arts):
            if art.title:
                _add(f"artifact-{idx}", f"Refine {art.title[:48]}",
                     f"Inspect the artifact \"{art.title}\" in {pj.name}, identify gaps, and produce an improved revision.",
                     "project")
                break
    elif eff_profile_id:
        sources = s.execute(select(WorkSource).where(WorkSource.profile_id == eff_profile_id)
                            .order_by(WorkSource.created_at.desc()).limit(2)).scalars().all()
        for idx, src in enumerate(sources):
            name = (src.title or src.filename or "").strip()
            if name:
                _add(f"profile-source-{idx}", f"Synthesize {name[:48]}",
                     f"Analyze \"{name}\" from my knowledge base and extract actionable insights.",
                     "source")
                break

    # Recent Work & Chat conversation topics (decrypted behind user ownership)
    skip_titles = {"", "new conversation", "untitled"}
    wconvs = s.execute(select(WorkConversation).where(
        WorkConversation.owner_user_id == ctx.user.id, WorkConversation.archived == False  # noqa: E712
    ).order_by(WorkConversation.last_active_at.desc()).limit(5)).scalars().all()
    for wc in wconvs:
        if pj is not None and wc.project_id != pj.id:
            continue
        title = P.dec_org(st, wc.org_id, wc.title_enc).strip()
        if title.lower() not in skip_titles:
            _add(f"wconv-{wc.id}", f"Follow up: {title[:48]}",
                 f"Continue our work on \"{title}\" by reviewing what we have so far and completing the next step.",
                 "conversation")
            break
    if len(items) < 3:
        cconvs = s.execute(select(Conversation).where(
            Conversation.user_id == ctx.user.id, Conversation.archived == False  # noqa: E712
        ).order_by(Conversation.updated_at.desc()).limit(5)).scalars().all()
        for cc in cconvs:
            try:
                title = st.vault.decrypt(cc.title_enc, "title").strip()
            except Exception:
                title = ""
            if title.lower() not in skip_titles:
                _add(f"cconv-{cc.id}", f"Turn into deliverable: {title[:40]}",
                     f"Take the topic \"{title}\" and turn it into a structured, actionable deliverable.",
                     "conversation")
                break

    # Genuine capability-derived suggestions
    if caps.get("web_search"):
        if caps.get("academic_search"):
            _add("cap-research", "Synthesize web & academic sources",
                 "Research a topic across web and scholarly sources and produce a cited synthesis report.",
                 "capability")
        else:
            _add("cap-web", "Create a cited research brief",
                 "Search the web for current sources on my topic and compile an executive briefing with citations.",
                 "capability")
    if caps.get("sandbox_shell") or caps.get("persistent_workspace"):
        _add("cap-workspace", "Inspect workspace & run analysis",
             "Inspect the files in my workspace, summarize the structure, and run relevant verification checks.",
             "capability")
    if caps.get("image_generation"):
        _add("cap-image", "Design a visual concept",
             "Generate a visual concept or illustration based on my description and iterate on the composition.",
             "capability")

    for fid, ftitle, fprompt in (
        ("gen-report", "Draft a structured report", "Help me organize my notes and requirements into a clean, structured report."),
        ("gen-compare", "Compare options & trade-offs", "Build a clear comparison matrix evaluating options, risks, and recommendations."),
        ("gen-plan", "Break down a complex goal", "Break my goal into clear milestones, dependencies, and the immediate first step."),
    ):
        _add(fid, ftitle, fprompt, "capability")

    return {"suggestions": items[:3]}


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
    return _enrich_models_payload(mc, [info], mc.models_payload([info]))[0]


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
def cancel_agent(aid: str, body: CancelIn | None = Body(default=None), ctx: Ctx = Depends(current)):
    st = ctx.st
    mode = body.mode if body is not None else "normal"
    a, r = run(runs.agent_for, ctx.s, ctx.user.id, aid)
    if a.status in runs.AGENT_TERMINAL:
        return runs.agent_out(a)
    root = None if a.parent_agent_id is None else a.id   # cancelling the lead cancels the run
    reason = {"normal": "Cancelled by you.", "graceful": "Stopped gracefully by you.", "hard": "Hard-stopped by you."}[mode]
    out = runs.cancel_tree(st, ctx.s, r, root_id=root, reason=reason, by=ctx.user.id, mode=mode)
    _audit(ctx, "work.agent.cancel", aid, r.org_id, run=r.id, mode=mode)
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


# ---- same-origin favicons --------------------------------------------------------------------------------------------------
_FAV_CACHE: dict[str, tuple[bytes, str]] = {}
_FAV_PALETTE = ("#2b4c6f", "#2d5f4e", "#5c4f3d", "#3a556a", "#4c5942", "#6b4c3b")


def _monogram_svg(domain: str) -> bytes:
    letter = (domain[:1] or "?").upper()
    if not ("A" <= letter <= "Z" or "0" <= letter <= "9"):
        letter = "?"
    idx = sum(ord(c) for c in domain) % len(_FAV_PALETTE)
    fill = _FAV_PALETTE[idx]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">'
        f'<rect width="24" height="24" rx="6" fill="{fill}"/>'
        f'<text x="12" y="16" text-anchor="middle" font-family="system-ui,-apple-system,sans-serif" '
        f'font-size="13" font-weight="600" fill="#ffffff">{letter}</text></svg>'
    )
    return svg.encode("utf-8")


@status_router.get("/favicon")
async def site_favicon(domain: str = Query(..., min_length=1, max_length=255), ctx: Ctx = Depends(current)):
    """Serve a cached favicon when external egress is allowed or a deterministic monogram SVG otherwise (CSP-safe)."""
    clean = events.valid_public_domain(domain)
    if not clean:
        svg = _monogram_svg("?")
        return Response(svg, media_type="image/svg+xml; charset=utf-8",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
    cached = _FAV_CACHE.get(clean)
    if cached is not None:
        raw, mime = cached
        return Response(raw, media_type=mime,
                        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
    allow_egress = False
    try:
        allow_egress = bool(ctx.st.settings.deployment(ctx.s, "privacy.external_egress"))
    except Exception:
        allow_egress = False
    if allow_egress:
        import urllib.request
        from urllib.parse import quote as _quote

        def _fetch_sync() -> tuple[bytes, str] | None:
            url = f"https://www.google.com/s2/favicons?domain={_quote(clean, safe='')}&sz=32"
            req = urllib.request.Request(url, headers={"User-Agent": "Semechka/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=1.2) as r:
                    ct = (r.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if ct.startswith("image/") and ct != "image/svg+xml":
                        data = r.read(65_536)
                        if data:
                            return data, ct
            except Exception:
                return None
            return None

        fetched = await asyncio.get_running_loop().run_in_executor(None, _fetch_sync)
        if fetched is not None:
            if len(_FAV_CACHE) >= 512:
                _FAV_CACHE.pop(next(iter(_FAV_CACHE)))
            _FAV_CACHE[clean] = fetched
            return Response(fetched[0], media_type=fetched[1],
                            headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
    svg = _monogram_svg(clean)
    if len(_FAV_CACHE) >= 512:
        _FAV_CACHE.pop(next(iter(_FAV_CACHE)))
    _FAV_CACHE[clean] = (svg, "image/svg+xml; charset=utf-8")
    return Response(svg, media_type="image/svg+xml; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
