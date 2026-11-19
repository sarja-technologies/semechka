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

from .. import film_engine, film_planner, film_registry, media_lib, media_queue
from ..deps import Ctx, current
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
    return f


def _own_project(ctx: Ctx, pid: str) -> EditorProject:
    p = ctx.s.get(EditorProject, pid)
    if p is None or p.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Video Studio project not found."})
    return p


class PlanIn(BaseModel):
    brief: str = Field(min_length=4, max_length=8000)
    target_duration_s: float = Field(default=30.0, ge=5.0, le=600.0)
    aspect: Literal["16:9", "9:16", "1:1", "4:3"] = "16:9"
    resolution: Literal["768p", "1080p"] = "768p"
    speed_pref: Literal["fast", "balanced", "quality"] = "balanced"
    model_policy: str = Field(default="auto", max_length=120)
    reference_asset_ids: list[str] = Field(default_factory=list, max_length=6)


class ProductionCreateIn(PlanIn):
    project_id: str = Field(max_length=40)
    plan: dict[str, Any] | None = None
    auto_start: bool = True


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
    _need(ctx)
    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    return {
        "planner_model": reg.planner_real_id,
        "planner_ready": bool(reg.planner_backend_id and reg.planner_real_id),
        "images": [m.to_api_dict() for m in reg.images],
        "videos": [m.to_api_dict() for m in reg.videos],
    }


@router.post("/plan")
async def plan_film(body: PlanIn, ctx: Ctx = Depends(current)):
    """Use the local orchestration LLM + deterministic validator to produce a structured film plan without starting GPU jobs."""
    _need(ctx)
    # Verify any user-provided reference assets belong to this user
    valid_refs: list[str] = []
    for aid in body.reference_asset_ids:
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is not None:
            valid_refs.append(aid)

    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    if not reg.videos:
        raise HTTPException(409, {"code": "no_video_models", "message": "No generative video models are installed on this server."})
    try:
        plan = await film_planner.create_production_plan(
            ctx.st,
            ctx.s,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_asset_ids=valid_refs,
        )
    except ValueError as exc:
        raise HTTPException(422, {"code": "plan_failed", "message": str(exc)}) from None
    return {"plan": plan}


@router.post("/productions")
async def create_production(body: ProductionCreateIn, ctx: Ctx = Depends(current)):
    """Create a persistent AI Film Production (DAG) linked to a Video Studio project and optionally start it immediately."""
    _need(ctx)
    _own_project(ctx, body.project_id)

    valid_refs: list[str] = []
    for aid in body.reference_asset_ids:
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is not None:
            valid_refs.append(aid)

    reg = film_registry.build_registry(ctx.st, ctx.s, ctx.principal, include_installed=True)
    if not reg.videos:
        raise HTTPException(409, {"code": "no_video_models", "message": "No generative video models are installed on this server."})

    if body.plan is not None:
        user_ref_map = {f"user_ref_{i + 1}": aid for i, aid in enumerate(valid_refs)}
        plan = film_planner.normalize_plan(
            body.plan,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_map=user_ref_map,
        )
        plan["planner_model"] = str(body.plan.get("planner_model") or reg.planner_real_id or "reviewed-plan")
        plan["validation_history"] = list(body.plan.get("validation_history") or [])
    else:
        plan = await film_planner.create_production_plan(
            ctx.st,
            ctx.s,
            reg,
            brief=body.brief,
            target_duration_s=body.target_duration_s,
            aspect=body.aspect,
            resolution=body.resolution,
            speed_pref=body.speed_pref,
            model_policy=body.model_policy,
            user_ref_asset_ids=valid_refs,
        )

    film = film_engine.materialize_production(
        ctx.st,
        ctx.s,
        user_id=ctx.user.id,
        project_id=body.project_id,
        brief=body.brief,
        plan=plan,
        auto_start=body.auto_start,
    )
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, film, include_nodes=True)


@router.get("/productions")
def list_productions(project_id: str | None = Query(default=None), ctx: Ctx = Depends(current)):
    _need(ctx)
    q = select(FilmProduction).where(FilmProduction.user_id == ctx.user.id)
    if project_id:
        q = q.where(FilmProduction.project_id == project_id)
    rows = list(ctx.s.execute(q.order_by(FilmProduction.created_at.desc()).limit(50)).scalars())
    return {"productions": [film_engine.production_out(ctx.st, ctx.s, f, include_nodes=False) for f in rows]}


@router.get("/productions/{fid}")
def get_production(fid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    f = _own_film(ctx, fid)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/start")
def start_production(fid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status in ("completed", "cancelled"):
        raise HTTPException(409, {"code": "invalid_state", "message": f"Production is already {f.status}."})
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/pause")
def pause_production(fid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status in ("completed", "cancelled"):
        return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)
    f.status = "paused"
    f.updated_at = time.time()
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/resume")
def resume_production(fid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    f = _own_film(ctx, fid)
    if f.status == "completed":
        return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)
    # Reset any failed/cancelled nodes back to pending while NEVER discarding completed nodes!
    nodes = list(ctx.s.execute(select(FilmNode).where(FilmNode.film_id == f.id)).scalars())
    for n in nodes:
        if n.status in ("failed", "cancelled"):
            n.status = "pending"
            n.media_job_id = None
            n.error = None
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/cancel")
def cancel_production(fid: str, ctx: Ctx = Depends(current)):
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
    ctx.s.commit()
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.post("/productions/{fid}/assemble")
def assemble_production(fid: str, ctx: Ctx = Depends(current)):
    """Manually trigger or re-run final MP4 assembly from all completed shots."""
    _need(ctx)
    f = _own_film(ctx, fid)
    asm = ctx.s.execute(
        select(FilmNode).where(FilmNode.film_id == f.id, FilmNode.node_key == "assemble")
    ).scalar_one_or_none()
    if asm is None:
        raise HTTPException(404, {"code": "not_found", "message": "Assembly node not found."})
    asm.status = "pending"
    asm.output_asset_id = None
    asm.error = None
    f.status = "running"
    f.error = None
    f.updated_at = time.time()
    ctx.s.commit()
    film_engine.kick(ctx.st)
    return film_engine.production_out(ctx.st, ctx.s, f, include_nodes=True)


@router.patch("/productions/{fid}/nodes/{node_id}")
def patch_node(fid: str, node_id: str, body: NodePatchIn, ctx: Ctx = Depends(current)):
    """Edit an individual shot or reference node's prompt, model, mode, or duration (validated against live capabilities)."""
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
def regenerate_node(fid: str, node_id: str, ctx: Ctx = Depends(current)):
    """Regenerate one specific shot (or reference image) and invalidate only its downstream dependents,
    preserving every other already-completed shot."""
    _need(ctx)
    f = _own_film(ctx, fid)
    target = ctx.s.get(FilmNode, node_id)
    if target is None or target.film_id != f.id:
        raise HTTPException(404, {"code": "not_found", "message": "Node not found."})

    nodes = list(ctx.s.execute(select(FilmNode).where(FilmNode.film_id == f.id).order_by(FilmNode.seq.asc())).scalars())
    # Find transitive downstream dependents (including 'assemble')
    reset_keys = {target.node_key}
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
