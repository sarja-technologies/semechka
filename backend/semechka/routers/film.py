"""AI Film Orchestrator REST API (integrated into Video Studio).

Endpoints:
- GET  /api/film/capabilities                          -> live installed image/video capability registry & planner LLM
- POST /api/film/plan                                  -> generate a validated structured film plan (no GPU jobs yet)
- POST /api/film/productions                           -> persist a film production (from brief or reviewed plan)
- GET  /api/film/productions?project_id=...            -> list user's film productions
- GET  /api/film/productions/{fid}                     -> full film status, continuity bible, DAG nodes, QC, output
- POST /api/film/productions/{fid}/start               -> start a planned production
- POST /api/film/productions/{fid}/pause               -> pause scheduling new nodes (keeps completed shots)
- POST /api/film/productions/{fid}/resume              -> resume a paused/failed production
- POST /api/film/productions/{fid}/cancel              -> cancel active/pending nodes (preserves completed shots)
- POST /api/film/productions/{fid}/assemble            -> trigger or re-run final film assembly
- PATCH /api/film/productions/{fid}/nodes/{node_id}    -> edit shot prompt, model, mode, or duration
- POST /api/film/productions/{fid}/nodes/{node_id}/regenerate -> regenerate one individual shot & re-assemble"""
from __future__ import annotations

import json
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import film_engine, film_planner, film_registry, media_lib, media_queue, tokens_svc
from ..deps import Ctx, audit_ctx, current
from ..media_models import MediaJob
from ..models_editor import EditorProject
from ..models_film import FilmNode, FilmProduction
from . import media_assets as ma

router = APIRouter(prefix="/api/film")


def _need(ctx: Ctx) -> None:
    ma.need_library(ctx)


def _own_film(ctx: Ctx, fid: str) -> FilmProduction:
    f = ctx.s.get(FilmProduction, fid)
    if f is None or f.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Film production not found."})
    tokens_svc.assert_can_access_target(ctx.s, ctx, "film", fid)
    return f


def _ensure_project(ctx: Ctx, pid: str | None, title: str) -> EditorProject:
    if pid:
        p = ctx.s.get(EditorProject, pid)
        if p is None or p.user_id != ctx.user.id:
            raise HTTPException(404, {"code": "not_found", "message": "Video Studio project not found."})
        return p
    now = time.time()
    p = EditorProject(
        user_id=ctx.user.id,
        title=(title or "AI Film")[:120],
        doc_enc=ctx.st.vault.encrypt(json.dumps({"v": 2, "clips": [], "texts": [], "audio_clips": [], "media_ids": []}), "media"),
        version=1,
        created_at=now,
        updated_at=now,
    )
    ctx.s.add(p)
    ctx.s.flush()
    return p


class FilmAttachmentIn(BaseModel):
    id: str = Field(min_length=3, max_length=64)
    role: Literal["first_frame", "last_frame", "subject", "style", "motion", "audio"]


class PlanIn(BaseModel):
    brief: str = Field(min_length=4, max_length=8000)
    target_duration_s: float = Field(default=30.0, ge=8.0, le=180.0)
    aspect: Literal["16:9", "9:16", "1:1", "4:3"] = "16:9"
    resolution: Literal["768p", "1080p", "2K"] = "768p"
    output_fps: Literal[24, 30, 48, 60] = 24
    speed_pref: Literal["fast", "balanced", "quality"] = "balanced"
    model_policy: str = Field(default="auto", max_length=120)
    reference_asset_ids: list[str] = Field(default_factory=list, max_length=9)
    media_attachments: list[FilmAttachmentIn] = Field(default_factory=list, max_length=12)
    soundtrack_asset_id: str | None = Field(default=None, max_length=64)


class ProductionCreateIn(PlanIn):
    project_id: str | None = Field(default=None, max_length=40)
    plan: dict[str, Any] | None = None
    auto_start: bool = True
    idempotency_key: str | None = Field(default=None, max_length=128)
    batch_id: str | None = Field(default=None, max_length=40)


class NodePatchIn(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    prompt: str | None = Field(default=None, max_length=3000)
    negative_prompt: str | None = Field(default=None, max_length=800)
    model_id: str | None = Field(default=None, max_length=120)
    mode: str | None = Field(default=None, max_length=24)
    duration_s: float | None = Field(default=None, gt=0.5, le=30.0)
    transition_in: Literal["cut", "crossfade", "fadeblack"] | None = None


@router.get("/capabilities")
def film_capabilities(ctx: Ctx = Depends(current)):
    """Return the live installed image & video model capabilities and active local orchestrator LLM."""
    ctx.need_scope("film:read")
    _need(ctx)
    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    return {
        "planner_model": reg.planner_real_id,
        "planner_ready": bool((reg.planner_direct_url or reg.planner_backend_id) and reg.planner_real_id),
        "planner_zero_gpu": bool(reg.planner_direct_url),
        "duration_range_s": [16, 180],
        "output_fps_options": [24, 30, 48, 60],
        "resolution_options": ["768p", "1080p", "2K"],
        "images": [m.to_api_dict() for m in reg.images],
        "videos": [m.to_api_dict() for m in reg.videos],
    }


@router.post("/plan")
async def plan_film(body: PlanIn, ctx: Ctx = Depends(current)):
    """Use the local <=4B orchestration LLM + deterministic validator to produce a structured film plan without starting GPU jobs."""
    ctx.need_scope("film:write")
    _need(ctx)
    valid_refs: list[str] = []
    for aid in body.reference_asset_ids:
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is not None:
            valid_refs.append(aid)
    valid_atts: list[dict[str, str]] = []
    for att in body.media_attachments:
        if media_lib.owned(ctx.st, ctx.s, ctx.user.id, att.id) is not None:
            valid_atts.append(att.model_dump())
    soundtrack_id = body.soundtrack_asset_id if (body.soundtrack_asset_id and media_lib.owned(ctx.st, ctx.s, ctx.user.id, body.soundtrack_asset_id) is not None) else None

    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    if not reg.videos:
        raise HTTPException(409, {"code": "no_video_models", "message": "No generative video models are installed on this server."})
    # Release any SQLite write lock before awaiting the planner LLM so concurrent requests never block.
    ctx.s.commit()
    try:
        plan = await film_planner.create_production_plan(
            ctx.st,
            ctx.s,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            output_fps=body.output_fps,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_asset_ids=valid_refs,
            user_attachments=valid_atts,
            soundtrack_asset_id=soundtrack_id,
        )
    except ValueError as exc:
        raise HTTPException(422, {"code": "plan_failed", "message": str(exc)}) from None
    return {"plan": plan}


@router.post("/productions")
async def create_production(body: ProductionCreateIn, ctx: Ctx = Depends(current)):
    """Create a persistent AI Film Production (DAG), auto-creating a Video Studio project if omitted, and optionally start it immediately."""
    ctx.need_scope("film:write")
    if body.auto_start and ctx.token is not None:
        ctx.need_scope("autonomous:submit")
    _need(ctx)
    if body.idempotency_key:
        rec = tokens_svc.find_idempotent(ctx.s, ctx, body.idempotency_key)
        if rec is not None:
            ef = ctx.s.get(FilmProduction, rec.target_id)
            if ef is not None:
                return {**film_engine.production_out(ctx.st, ctx.s, ef, include_nodes=True), "deduplicated": True}
    if body.auto_start:
        tokens_svc.check_film_quota(ctx.s, ctx)

    valid_refs: list[str] = []
    for aid in body.reference_asset_ids:
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is not None:
            valid_refs.append(aid)
    valid_atts: list[dict[str, str]] = []
    for att in body.media_attachments:
        if media_lib.owned(ctx.st, ctx.s, ctx.user.id, att.id) is not None:
            valid_atts.append(att.model_dump())
    soundtrack_id = body.soundtrack_asset_id if (body.soundtrack_asset_id and media_lib.owned(ctx.st, ctx.s, ctx.user.id, body.soundtrack_asset_id) is not None) else None

    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    if not reg.videos:
        raise HTTPException(409, {"code": "no_video_models", "message": "No generative video models are installed on this server."})

    if body.plan is not None:
        for att in valid_atts:
            if att["id"] not in valid_refs and att["role"] in ("first_frame", "last_frame", "subject", "style"):
                valid_refs.append(att["id"])
        user_ref_map = {f"user_ref_{i + 1}": aid for i, aid in enumerate(valid_refs)}
        plan = film_planner.normalize_plan(
            body.plan,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            output_fps=body.output_fps,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_map=user_ref_map,
            user_attachments=valid_atts,
            soundtrack_asset_id=soundtrack_id,
        )
        plan["planner_model"] = str(body.plan.get("planner_model") or reg.planner_real_id or "reviewed-plan")
        plan["validation_history"] = list(body.plan.get("validation_history") or [])
    else:
        # Release SQLite write lock before awaiting the planner LLM
        ctx.s.commit()
        plan = await film_planner.create_production_plan(
            ctx.st,
            ctx.s,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            output_fps=body.output_fps,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_asset_ids=valid_refs,
            user_attachments=valid_atts,
            soundtrack_asset_id=soundtrack_id,
        )

    proj = _ensure_project(ctx, body.project_id, plan.get("title") or body.brief[:60])

    film = film_engine.materialize_production(
        ctx.st,
        ctx.s,
        user_id=ctx.user.id,
        project_id=proj.id,
        brief=body.brief,
        plan=plan,
        auto_start=body.auto_start,
        origin_client=tokens_svc.client_display_name(ctx),
        batch_id=body.batch_id,
        idempotency_key=body.idempotency_key,
    )
    tokens_svc.record_agent_job(
        ctx.s, ctx, job_type="film", target_id=film.id,
        batch_id=body.batch_id, idempotency_key=body.idempotency_key,
    )
    audit_ctx(ctx, "film.create", film.id, {"duration_s": body.target_duration_s, "fps": body.output_fps, "res": body.resolution, "auto_start": body.auto_start, "client": ctx.client_name})
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, film, include_nodes=True)


@router.get("/productions")
def list_productions(project_id: str | None = Query(default=None), status: str | None = Query(default=None), limit: int = Query(default=50, ge=1, le=200), ctx: Ctx = Depends(current)):
    ctx.need_scope("film:read")
    _need(ctx)
    allowed = tokens_svc.visible_target_ids_for_ctx(ctx.s, ctx, "film")
    if allowed is not None and not allowed:
        return {"productions": []}
    q = select(FilmProduction).where(FilmProduction.user_id == ctx.user.id)
    if allowed is not None:
        q = q.where(FilmProduction.id.in_(allowed))
    if project_id:
        q = q.where(FilmProduction.project_id == project_id)
    if status:
        q = q.where(FilmProduction.status == status)
    rows = list(ctx.s.execute(q.order_by(FilmProduction.created_at.desc()).limit(limit)).scalars())
    return {"productions": [film_engine.production_out(ctx.st, ctx.s, f, include_nodes=False) for f in rows]}


@router.get("/productions/{fid}")
def get_production(fid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("film:read")
    _need(ctx)
    f = _own_film(ctx, fid)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.get("/productions/{fid}/manifest")
def get_production_manifest(fid: str, ctx: Ctx = Depends(current)):
    """Downloadable structured production & shot manifest."""
    ctx.need_scope("film:read")
    _need(ctx)
    f = _own_film(ctx, fid)
    return film_engine.build_manifest(ctx.st, ctx.s, f)


@router.post("/productions/{fid}/start")
def start_production(fid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status in ("completed", "cancelled"):
        raise HTTPException(409, {"code": "invalid_state", "message": f"Production is already {f.status}."})
    tokens_svc.check_film_quota(ctx.s, ctx)
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    audit_ctx(ctx, "film.start", fid, {"client": ctx.client_name})
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/pause")
def pause_production(fid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status in ("completed", "cancelled"):
        return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)
    f.status = "paused"
    f.updated_at = time.time()
    audit_ctx(ctx, "film.pause", fid, {"client": ctx.client_name})
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/resume")
def resume_production(fid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status == "completed":
        return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)
    tokens_svc.check_film_quota(ctx.s, ctx)
    nodes = list(ctx.s.execute(select(FilmNode).where(FilmNode.film_id == f.id)).scalars())
    for n in nodes:
        if n.status in ("failed", "cancelled"):
            n.status = "pending"
            n.media_job_id = None
            n.error = None
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    audit_ctx(ctx, "film.resume", fid, {"client": ctx.client_name})
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/cancel")
def cancel_production(fid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    nodes = list(ctx.s.execute(select(FilmNode).where(FilmNode.film_id == f.id)).scalars())
    now = time.time()
    for n in nodes:
        if n.status in ("pending", "queued", "running"):
            if n.media_job_id:
                mj = ctx.s.get(MediaJob, n.media_job_id)
                if mj and mj.status in ("queued", "running"):
                    mj.cancel_requested = True
                    if mj.remote_id is None:
                        mj.status = "cancelled"
                        mj.finished_at = now
                        mj.progress_text = "Cancelled"
            n.status = "cancelled"
            n.finished_at = now
    media_queue.recalculate_positions(ctx.s)
    f.status = "cancelled"
    f.updated_at = now
    f.finished_at = now
    audit_ctx(ctx, "film.cancel", fid, {"client": ctx.client_name})
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/assemble")
def assemble_production(fid: str, partial: bool = Query(default=False), ctx: Ctx = Depends(current)):
    """Manually trigger or re-run final MP4 assembly (set partial=true for partial-output recovery from completed shots)."""
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    asm = ctx.s.execute(
        select(FilmNode).where(FilmNode.film_id == f.id, FilmNode.node_key == "assemble")
    ).scalar_one_or_none()
    if asm is None:
        raise HTTPException(404, {"code": "not_found", "message": "Assembly node not found."})
    params = film_engine._dec(ctx.st, asm.params_enc, {})
    params["partial"] = bool(partial)
    asm.params_enc = film_engine._enc(ctx.st, params)
    asm.status = "pending"
    asm.output_asset_id = None
    asm.error = None
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/nodes/{node_id}/retry")
def retry_node(fid: str, node_id: str, cascade_downstream: bool = Query(default=True), ctx: Ctx = Depends(current)):
    """Retry a single failed/cancelled shot (optionally resetting downstream dependent frames & assembly)."""
    ctx.need_scope("film:write")
    _need(ctx)
    return regenerate_node(fid, node_id, ctx, cascade_downstream=cascade_downstream)


@router.patch("/productions/{fid}/nodes/{node_id}")
def patch_node(fid: str, node_id: str, body: NodePatchIn, ctx: Ctx = Depends(current)):
    """Edit an individual shot or reference node's prompt, model, mode, or duration (validated against live capabilities)."""
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    node = ctx.s.get(FilmNode, node_id)
    if node is None or node.film_id != f.id:
        raise HTTPException(404, {"code": "not_found", "message": "Node not found."})
    if node.node_type not in ("reference_image", "video_shot"):
        raise HTTPException(422, {"code": "invalid", "message": "Only reference image and video shot nodes can be edited."})

    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    params = film_engine._dec(ctx.st, node.params_enc, {})

    if body.title is not None:
        node.title = body.title.strip()[:160] or node.title
    if body.prompt is not None:
        params["prompt"] = body.prompt.strip()
    if body.negative_prompt is not None:
        params["negative_prompt"] = body.negative_prompt.strip()
    if body.transition_in is not None:
        params["transition_in"] = body.transition_in

    cap = reg.by_any_id(body.model_id or node.model_id)
    if body.model_id is not None:
        if cap is None or (node.node_type == "reference_image" and cap.kind != "image") or (node.node_type == "video_shot" and cap.kind != "video"):
            raise HTTPException(422, {"code": "invalid_model", "message": f"Model '{body.model_id}' is not valid for this node."})
        node.model_id = cap.id
        node.model_real_id = cap.real_id
        params["model_alias"] = cap.alias
        w, h = cap.pick_resolution(f.aspect, f.resolution)
        params["width"], params["height"] = w, h
        if cap.kind == "video":
            params["fps"] = cap.fps
            params["duration_s"] = cap.snap_duration(float(params.get("duration_s") or 5.0))
        node.resource_json = json.dumps({"est_vram_mb": cap.vram_mb, "est_seconds": round(cap.typical_s, 1)})

    if body.mode is not None and cap is not None:
        m_low = body.mode.strip().lower()
        if not cap.supports_mode(m_low):
            raise HTTPException(422, {"code": "invalid_mode", "message": f"Mode '{m_low}' is not supported by {cap.real_id}."})
        node.mode = m_low
        if m_low == "t2v":
            params["source_ref"] = None
            params["reference_ids"] = []
            params["chain_from_prev_last_frame"] = False

    if body.duration_s is not None and node.node_type == "video_shot" and cap is not None:
        params["duration_s"] = cap.snap_duration(body.duration_s)

    node.params_enc = film_engine._enc(ctx.st, params)
    f.updated_at = time.time()
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/nodes/{node_id}/regenerate")
def regenerate_node(fid: str, node_id: str, ctx: Ctx = Depends(current), cascade_downstream: bool = Query(default=True)):
    """Regenerate one specific shot (or reference image) and invalidate only its downstream dependents,
    preserving every other already-completed shot."""
    ctx.need_scope("film:write")
    _need(ctx)
    f = _own_film(ctx, fid)
    target = ctx.s.get(FilmNode, node_id)
    if target is None or target.film_id != f.id:
        raise HTTPException(404, {"code": "not_found", "message": "Node not found."})

    nodes = list(ctx.s.execute(select(FilmNode).where(FilmNode.film_id == f.id).order_by(FilmNode.seq.asc())).scalars())
    reset_keys = {target.node_key}
    if cascade_downstream:
        changed = True
        while changed:
            changed = False
            for n in nodes:
                if n.node_key in reset_keys:
                    continue
                deps = json.loads(n.depends_on_json or "[]")
                if any(d in reset_keys for d in deps):
                    reset_keys.add(n.node_key)
                    changed = True
    else:
        reset_keys.add("assemble")

    for n in nodes:
        if n.node_key in reset_keys:
            n.status = "pending"
            n.media_job_id = None
            n.output_asset_id = None
            n.error = None
            n.qc_json = "{}"
            n.retries = 0
            n.started_at = None
            n.finished_at = None

    f.status = "running"
    f.error = None
    f.finished_at = None
    f.updated_at = time.time()
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)
