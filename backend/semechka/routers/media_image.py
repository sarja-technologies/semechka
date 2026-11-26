"""Picture generation API: one request, one model, one size, and the file the engine returns is the file that is stored.

This is the picture pipeline's own entry point (``POST /api/media/image-jobs``; ``POST /api/media/jobs`` with ``kind: "image"`` is the same call). It shares
the access, quota and storage rules of every media job with the video routes, and nothing else: no quality tier, no aspect-ratio crop, no 2K copy, no length or
frame rate, no frame interpolation, no post-processing stage (``media_post`` only ever takes video jobs). A request carrying any of those is refused, not
ignored (``media_image.reject_foreign_fields``). Making a finished picture larger is a separate action the person starts on it (``/api/imajutsu/assets/{id}/upscale``).
"""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import media_image, media_queue, media_svc, services, tokens_svc
from ..adapters import AdapterError
from ..backends_svc import adapter_for
from ..deps import Ctx, audit_ctx, current
from ..media_models import MediaJob
from ..models import Backend, Model

router = APIRouter(prefix="/api/media")


class ImageJobIn(BaseModel):
    """What a request for a picture may contain. Anything else (a video setting, a quality tier, a 2K copy) is refused with a sentence that says so."""
    model_config = ConfigDict(extra="allow")
    kind: Literal["image"] = "image"
    model_id: str
    prompt: str = Field(max_length=media_svc.PROMPT_MAX + 1000)
    negative_prompt: str | None = None
    width: int | None = None
    height: int | None = None
    steps: int | None = None
    speed: Literal["fast", "quality"] | None = None
    guidance: float | None = None
    seed: int | None = None
    scheduler: str | None = None
    save: bool = True
    preset: Literal["iphone_photo"] | None = None      # the shared iPhone Photo preset (prompt builder, 9:16, routed wording); see media.preset_params
    scenes: list[str] = Field(default_factory=list, max_length=12)
    source_id: str | None = None                       # the picture to edit (an owned ma_/at_ id)
    project_id: str | None = Field(default=None, max_length=64)
    origin: Literal["chat", "experiments", "studio", "mcp"] | None = None
    enqueue: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)
    priority: int = Field(default=0, ge=0, le=10)
    batch_id: str | None = Field(default=None, max_length=40)
    depends_on_job_id: str | None = Field(default=None, max_length=40)


def refuse_foreign(body: ImageJobIn) -> None:
    """Video settings, post-processing requests and unknown fields are refused by name."""
    extra = dict(body.model_extra or {})
    try:
        media_image.reject_foreign_fields(extra)
    except media_image.ImageParamError as e:
        raise HTTPException(422, {"code": "not_for_pictures", "message": str(e)}) from None
    if extra:
        k = sorted(extra)[0]
        raise HTTPException(422, {"code": "unknown_field", "message": f"{k} is not a setting of a picture request."})


async def create_image_job(body: ImageJobIn, ctx: Ctx) -> dict:
    from . import media as M      # the shared helpers (late: media imports this module)
    ctx.need_scope("media:write")
    M._gate(ctx, "image")
    refuse_foreign(body)
    s, st, p = ctx.s, ctx.st, ctx.principal
    if body.idempotency_key:
        existing_rec = tokens_svc.find_idempotent(s, ctx, body.idempotency_key)
        if existing_rec is not None:
            existing_job = s.get(MediaJob, existing_rec.target_id)
            if existing_job is not None:
                return {**media_svc.job_out(st, s, p, existing_job), "deduplicated": True, "forced_unsaved": False}
    tokens_svc.check_workload_quota(s, ctx, adding=1)
    m = s.get(Model, body.model_id)
    b = s.get(Backend, m.backend_id) if m else None
    if m is None or b is None:
        raise HTTPException(404, {"code": "not_found", "message": "Model not found."})
    ok, why = services.model_access(s, p, m, b, st, "image")
    if not ok:
        raise HTTPException(403, {"code": "model_forbidden", "message": why})
    if media_svc.profile_info(m):
        raise HTTPException(422, {"code": "invalid", "message": "This is an editing profile; send it with its source files (profile-jobs)."})
    if body.depends_on_job_id:
        M._own_job(ctx, body.depends_on_job_id)
    days = M._val(ctx, "privacy.chat_retention_days")
    save = M.admit_job(ctx, body.save, "image", queued=body.enqueue)
    req = body.model_dump()
    req.pop("kind", None)

    preset_meta: dict | None = None
    if body.preset:
        req, _meta = await M.preset_params(ctx, "image", m, body.prompt, req, body.scenes)
        preset_meta = {"id": _meta["id"], "label": _meta["label"], "scenes": _meta["scenes"], "prompt": body.prompt}

    from .. import chat_svc
    modes = media_svc.media_info(m).get("modes") or []
    src: tuple[dict, bytes] | None = None
    source_id = body.source_id.strip() if body.source_id else None
    if source_id:
        if modes and not any(x in modes for x in ("edit", "img2img")):
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} cannot edit a starting picture."})
        got = chat_svc.load_source(st, s, ctx.user.id, source_id) if source_id.startswith(("ma_", "at_")) else None
        if got is None or got[0]["kind"] != "image":
            raise HTTPException(422, {"code": "asset_missing", "message": "The starting picture is not a picture in your library."})
        src = got
    elif modes and "txt2img" not in modes:
        raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} edits pictures. Attach a starting picture."})

    params = M.check_params(ctx, "image", m, req)
    expires = time.time() + days * 86400 if days and days > 0 else None
    extra: dict[str, Any] = {
        **({"preset": preset_meta} if preset_meta else {}),
        "origin_client": tokens_svc.client_display_name(ctx),
        **({"batch_id": body.batch_id} if body.batch_id else {}),
        **({"priority": body.priority} if body.priority else {}),
        **({"depends_on_job_id": body.depends_on_job_id} if body.depends_on_job_id else {}),
    }
    origin = body.origin or ("mcp" if ctx.token is not None else "experiments")

    if body.enqueue:
        jid = media_queue.enqueue(
            st, s, ctx.user, "image", m, b, params, save, expires, source_id=source_id, references=None, media_attachments=None,
            project_id=body.project_id, origin=origin, extra_params=extra,
            priority=body.priority if (ctx.token is None or "autonomous:submit" in (ctx.token.scopes or [])) else 0,
            depends_on_job_id=body.depends_on_job_id)
        tokens_svc.record_agent_job(s, ctx, job_type="image", target_id=jid, batch_id=body.batch_id, idempotency_key=body.idempotency_key,
                                    priority=body.priority, depends_on_id=body.depends_on_job_id)
        audit_ctx(ctx, "media.job.enqueue", jid, {"kind": "image", "model": m.alias, "client": ctx.client_name, "batch_id": body.batch_id})
        s.commit()
        if not st.cfg.background:
            await media_queue.dispatch_once(st)
        s.expire_all()
        return {**media_svc.job_out(st, s, p, s.get(MediaJob, jid)), "forced_unsaved": days == 0 and body.save}

    s.commit()
    try:
        if src is not None:
            # the starting picture goes to the engine exactly as it is stored: no trimming, no extending, no re-encoding
            ad = adapter_for(b, st)
            params["reference_image"] = await ad.media_upload(src[1], src[0]["mime"], "source." + src[0]["mime"].split("/")[-1])
        jid = await media_svc.submit(st, ctx.user, "image", m, b, params, save, expires, origin=body.origin or ("mcp" if ctx.token is not None else None),
                                     project_id=body.project_id, source_id=source_id, references=None, extra_params=extra or None)
    except AdapterError as e:
        raise HTTPException(e.status if e.status in (400, 422, 501) else 502, {"code": e.kind, "message": str(e)}) from e
    with st.db.session(write=True) as ws:
        tokens_svc.record_agent_job(ws, ctx, job_type="image", target_id=jid, batch_id=body.batch_id, idempotency_key=body.idempotency_key,
                                    priority=body.priority, depends_on_id=body.depends_on_job_id)
    await media_svc.refresh(st, jid)
    s.expire_all()
    return {**media_svc.job_out(st, s, p, s.get(MediaJob, jid)), "forced_unsaved": days == 0 and body.save}


@router.post("/image-jobs")
async def create_image_job_route(body: ImageJobIn, ctx: Ctx = Depends(current)):
    """Make one picture. The model's own file is stored exactly as it comes back."""
    return await create_image_job(body, ctx)
