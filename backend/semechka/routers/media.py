"""Image and video generation API. Every route enforces the mode gate, ownership and quotas itself."""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.datastructures import UploadFile as StarUploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import imajutsu_presets as presets
from .. import imajutsu_svc as isvc
from .. import media_image, media_lib, media_post, media_queue, media_res, media_svc, prompt_override, services, tokens_svc, video_attachments, video_duration
from ..adapters import AdapterError
from ..backends_svc import adapter_for
from ..deps import Ctx, audit_ctx, current
from ..media_models import MediaAsset, MediaJob
from ..models import Backend, Model
from .media_image import ImageJobIn, create_image_job

router = APIRouter(prefix="/api/media")


def _gate(ctx: Ctx, kind: str) -> None:
    if kind in ("tool", "audio", "3d"):      # an Experimental tool job or its speech/music/3D file (media_extras): generated media must still be available
        from ..media_extras import gate
        gate(ctx)
        return
    st = services.mode_state(ctx.s, ctx.principal, ctx.st, kind)
    if st["enabled"]:
        return
    code = {"disabled": 403, "forbidden": 403, "no_model": 409, "unsupported": 501}.get(st.get("code"), 403)
    raise HTTPException(code, {"code": st.get("code", "forbidden"), "message": st["reason"]})


def _kind(kind: str) -> str:
    if kind not in media_svc.MEDIA_KINDS:
        raise HTTPException(422, {"code": "invalid", "message": "kind must be image or video."})
    return kind


def _val(ctx: Ctx, key: str):
    return ctx.st.settings.value_for(ctx.s, key, ctx.principal)


def _own_job(ctx: Ctx, jid: str) -> MediaJob:
    j = ctx.s.get(MediaJob, jid)
    if j is None or j.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    tokens_svc.assert_can_access_target(ctx.s, ctx, ("video", "image"), jid)
    return j


def _backend_error(e: AdapterError) -> HTTPException:
    status = e.status if e.status in (400, 422, 501) else 502
    return HTTPException(status, {"code": e.kind, "message": str(e)})


@router.get("/options")
def options(kind: str, ctx: Ctx = Depends(current)):
    """Models this person may use, with the engine's real limits and this deployment's caps."""
    _kind(kind)
    _gate(ctx, kind)
    vmax = _val(ctx, "media.video_max_seconds")
    size = _val(ctx, "media.default_image_size")
    from ..media_extras import display_name
    models = []
    for m, b in services.accessible_models(ctx.s, ctx.principal, ctx.st, kind):
        info = media_svc.media_info(m)
        ai = media_post.ai_for(ctx.st, ctx.s, kind, b.id) if kind == "video" else {"available": False, "name": ""}
        # quality tiers, 2K and AI enlarging are the VIDEO pipeline's; a picture model publishes the sizes it really makes and the settings it supports instead
        resolution = None if (kind == "image" or media_svc.profile_info(m)) else media_res.options_table(kind, media_svc.caps_for(kind, m), ai=ai["available"], ai_name=ai["name"])
        models.append({"resolution": resolution, "id": m.id, "alias": m.alias, "display_name": display_name(m), "pinned": m.pinned, "external": services.is_external(m, b),
                       "description": (m.meta or {}).get("description"), "negative_prompt": bool(info.get("negative_prompt")),
                       "modes": info.get("modes") or [], "audio": bool(info.get("audio")),
                       "speed_switch": bool(info.get("speed_switch")),
                       **({"steps_fixed": info.get("steps_fixed")} if isinstance(info.get("steps_fixed"), int) else {}),
                       **({"fast_steps": info.get("fast_steps")} if isinstance(info.get("fast_steps"), int) else {}),
                       **({"mode_fast_steps": info.get("mode_fast_steps")} if isinstance(info.get("mode_fast_steps"), dict) and info.get("mode_fast_steps") else {}),
                       **({"controls_note": info.get("controls_note")} if info.get("controls_note") else {}),
                       "references": int(info.get("references") or 0), "mode_pictures": info.get("mode_pictures") or {},
                       **({"ref_cap": media_svc.video_ref_cap(m)} if kind == "video" else {}),       # reference pictures a video model takes for reference-to-video (0 = none)
                       **({"attachment_roles": info.get("attachment_roles")} if info.get("attachment_roles") else {}),
                       **({"attachment_limits": info.get("attachment_limits")} if info.get("attachment_limits") else {}),
                       **({"output_fps_options": info.get("output_fps_options") or list(video_duration.OUTPUT_FPS_OPTIONS)} if kind == "video" and not media_svc.profile_info(m) else {}),
                       "schedulers": info.get("schedulers") or [], "limits": info.get("limits") or {},
                       "defaults": media_svc.option_defaults(kind, m, size, vmax),
                       **({"duration": media_svc.duration_spec(m, vmax)} if kind == "video" and media_svc.has_duration(m) else {}),
                       "loaded": (m.meta or {}).get("loaded"),
                       "profile": media_svc.profile_info(m),
                       **({"image": media_image.options(info, size)} if kind == "image" and not media_svc.profile_info(m) else {})})
    ephemeral = bool(_val(ctx, "privacy.ephemeral_allowed") and ctx.principal.can("chat.ephemeral"))
    return {"kind": kind, "resolution": media_res.public_spec() if kind == "video" else None, "models": models, "ephemeral": ephemeral, "retention_days": _val(ctx, "privacy.chat_retention_days"),
            "prompt_max": media_svc.PROMPT_MAX, "video_max_seconds": vmax if kind == "video" else None,
            "caps": {"concurrent": _val(ctx, "media.max_concurrent_jobs"),
                     "max_queued": max(_val(ctx, "media.max_queued_jobs"), _val(ctx, "media.max_concurrent_jobs")),
                     "generation_concurrency": ctx.st.settings.deployment(ctx.s, "media.generation_concurrency"),
                     "profile_upload_max_mb": _val(ctx, "media.profile_upload_max_mb"), "max_assets": _val(ctx, "media.max_assets"),
                     "daily": _val(ctx, "media.daily_generations") or None,
                     "active": media_svc.count_active(ctx.s, ctx.user.id),
                     "stored": media_svc.count_assets(ctx.s, ctx.user.id),
                     "today": media_svc.generations_today(ctx.s, ctx.user.id)}}


class MediaAttachmentIn(BaseModel):
    id: str = Field(min_length=3, max_length=64)
    role: Literal["first_frame", "last_frame", "subject", "style", "motion", "audio"]


class PromptOverrideIn(BaseModel):
    prompt: str = Field(max_length=media_svc.PROMPT_MAX + 1000)
    model_id: str | None = None
    allow_llm: bool = True
    allow_film: bool = False


@router.post("/parse-prompt-overrides")
async def parse_prompt_overrides_route(body: PromptOverrideIn, ctx: Ctx = Depends(current)):
    """Preview/parse explicit technical video settings from a prompt without running a generation."""
    ctx.need_scope("media:read")
    _gate(ctx, "video")
    vmax = _val(ctx, "media.video_max_seconds")
    lim, dfl, mname = None, None, "This model"
    if body.model_id:
        m = ctx.s.get(Model, body.model_id)
        if m is not None:
            info = media_svc.media_info(m)
            lim, dfl, mname = info.get("limits"), info.get("defaults"), m.alias
    return await prompt_override.parse_prompt_overrides(
        ctx.st, ctx.s, body.prompt,
        model_limits=lim, model_defaults=dfl, max_seconds=vmax, model_name=mname,
        allow_llm=body.allow_llm, allow_film=body.allow_film,
    )


class JobIn(BaseModel):
    """A request for a VIDEO. A picture request is ``ImageJobIn`` (routers/media_image.py): it has none of the length, frame-rate, quality or 2K fields below."""
    kind: Literal["video"]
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
    frames: int | None = None
    quality: Literal["768p", "1080p", "2K"] | None = None   # with ``aspect``: the size the person gets (media_res); no width/height needed. Neither given = the older behaviour (explicit width/height or the model default)
    aspect: Literal["16:9", "9:16", "4:3", "1:1"] | None = None
    enhance_2k: bool = False                          # legacy flag: also make a 2K copy (now superseded by quality="2K")
    seconds: float | None = Field(default=None, gt=0, le=3600)   # length in SECONDS (video): converted to the frame count the model accepts, at its own frame rate
    fps: int | None = None
    output_fps: Literal[24, 30, 48, 60] | None = None  # automatic RIFE motion-compensated output FPS for video
    prompt_override: bool = False                      # when True, explicitly stated technical settings in the prompt override manual controls
    save: bool = True
    source_id: str | None = None  # single starting picture (I2V), owned ma_/at_ id
    # video: library pictures (ma_ ids) used as REFERENCES, in order: the model sees them as <Picture 1> .. <Picture N>. Models that cannot take that many refuse; none is dropped.
    references: list[str] = Field(default_factory=list, max_length=12)
    # video: unified role-assigned attachments (first_frame, last_frame, subject, style, motion, audio)
    media_attachments: list[MediaAttachmentIn] = Field(default_factory=list, max_length=16)
    project_id: str | None = Field(default=None, max_length=64)  # optional project link (e.g. Video Studio image & video assets)
    origin: Literal["chat", "experiments", "studio", "mcp"] | None = None
    enqueue: bool = False  # when True, persists in Semechka's server-side queue (supports reordering, concurrency=1, recovery)
    idempotency_key: str | None = Field(default=None, max_length=128)
    priority: int = Field(default=0, ge=0, le=10)
    batch_id: str | None = Field(default=None, max_length=40)
    depends_on_job_id: str | None = Field(default=None, max_length=40)


class BatchJobItemIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=media_svc.PROMPT_MAX + 1000)
    model_id: str | None = None
    seconds: float | None = Field(default=None, gt=0, le=3600)
    output_fps: Literal[24, 30, 48, 60] | None = None
    quality: Literal["768p", "1080p", "2K"] | None = None
    aspect: Literal["16:9", "9:16", "4:3", "1:1"] | None = None
    speed: Literal["fast", "quality"] | None = None
    seed: int | None = None
    prompt_override: bool | None = None
    media_attachments: list[MediaAttachmentIn] | None = None
    source_id: str | None = None
    references: list[str] | None = None
    priority: int | None = Field(default=None, ge=0, le=10)
    idempotency_key: str | None = Field(default=None, max_length=128)
    depends_on_index: int | None = Field(default=None, ge=0, le=49)


class BatchJobsIn(BaseModel):
    kind: Literal["image", "video"] = "video"
    model_id: str
    items: list[BatchJobItemIn] = Field(min_length=1, max_length=25)
    seconds: float | None = Field(default=None, gt=0, le=3600)
    output_fps: Literal[24, 30, 48, 60] | None = None
    quality: Literal["768p", "1080p", "2K"] | None = None
    aspect: Literal["16:9", "9:16", "4:3", "1:1"] | None = None
    speed: Literal["fast", "quality"] | None = None
    prompt_override: bool = False
    media_attachments: list[MediaAttachmentIn] = Field(default_factory=list, max_length=16)
    ordered: bool = False
    batch_idempotency_key: str | None = Field(default=None, max_length=100)
    project_id: str | None = Field(default=None, max_length=64)
    origin: Literal["chat", "experiments", "studio", "mcp"] | None = None


class ReorderIn(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=200)


def admit_job(ctx: Ctx, save: bool, kind: str, *, queued: bool = False) -> bool:
    """Server-side limits for one new generation. Returns whether the result will be saved."""
    try:
        return media_svc.admit(ctx.st, ctx.s, ctx.principal, ctx.user.id, save, kind, queued=queued)
    except media_svc.AdmitError as e:
        raise HTTPException(e.status, {"code": e.code, "message": e.message}) from None


def check_params(ctx: Ctx, kind: str, m: Model, body: dict) -> dict:
    try:
        return media_svc.validate_params(kind, m, body, _val(ctx, "media.video_max_seconds"))
    except media_svc.ParamError as e:
        raise HTTPException(422, {"code": "invalid", "message": str(e)}) from e


async def preset_params(ctx: Ctx, kind: str, m: Model, prompt: str, media_in: dict, scenes: list[str] | None, *, keep_size: bool = False) -> tuple[dict, dict]:
    """The iPhone Photo preset for a picture made from a chat (or the media API): the SAME builder, 9:16 size, steps and wording rules as Imajutsu (it runs
    Imajutsu's plan for the model that was chosen), so there is one implementation. -> (the request for ``check_params``, what to remember about it: id, scenes,
    label, size, model). ``keep_size``: a regenerate keeps the size of the first picture instead of insisting on one in ``media_in``."""
    if kind != "image":
        raise HTTPException(422, {"code": "invalid", "message": "iPhone Photo makes pictures, not videos."})
    raw: dict = {"mode": "iphone_photo", "prompt": prompt, "negative": str(media_in.get("negative_prompt") or ""), "model": m.id,
                 "preset": {"id": presets.PRESET_ID, "scenes": scenes or [], "finish": False, "tier": None}}
    seed = media_in.get("seed")
    if isinstance(seed, int) and not isinstance(seed, bool) and seed >= 0:
        raw["seed"] = seed
    w, h = media_in.get("width"), media_in.get("height")
    if isinstance(w, int) and isinstance(h, int) and not isinstance(w, bool) and not isinstance(h, bool) and w > 0 and h > 0:
        if abs(w / h - 9 / 16) <= 0.015:
            raw["size"] = {"native": {"width": w, "height": h}}
        elif not keep_size:
            raise HTTPException(422, {"code": "invalid", "message": f"iPhone Photo is 9:16 (for example 720×1280); {w}×{h} is another shape. Choose a 9:16 size or switch the preset off."})
    try:
        spec = isvc.normalize_spec(ctx.st, ctx.s, ctx.user.id, raw)
        r = await isvc.build_plan(ctx.st, ctx.s, ctx.user, spec, estimate=False)
    except isvc.ImajutsuError as e:
        raise HTTPException(e.status, {"code": e.code, "message": e.message}) from e
    pln = r["plan"]
    if pln["errors"]:
        raise HTTPException(422, {"code": "plan_errors", "message": " ".join(pln["errors"])})
    body = {"prompt": pln["prompt"]["final"], "width": pln["work"]["width"], "height": pln["work"]["height"], "steps": pln["steps"], "guidance": pln["guidance"],
            "seed": media_in.get("seed"), **({"negative_prompt": pln["prompt"]["negative"]} if pln["prompt"]["negative_sent"] else {})}
    return body, {"id": presets.PRESET_ID, "label": presets.PRESET_LABEL, "scenes": list((pln["prompt"].get("preset") or {}).get("scenes") or []),
                  "width": pln["work"]["width"], "height": pln["work"]["height"], "warnings": pln["warnings"]}


def backend_error(e: AdapterError) -> HTTPException:
    return _backend_error(e)


@router.post("/profile-jobs")
async def create_profile_job(request: Request, ctx: Ctx = Depends(current)):
    """Edit or transform a video with a composite profile (OpenJutsu ...). multipart/form-data: model_id, save, inputs (JSON of plain
    settings incl. the prompt) and file parts named ``file:<input>`` (repeat the name for several files). The engine runs it as a durable
    job; the result is collected and stored exactly like any other generation."""
    _gate(ctx, "video")
    s, st, p = ctx.s, ctx.st, ctx.principal
    form = await request.form()
    m = s.get(Model, str(form.get("model_id") or ""))
    b = s.get(Backend, m.backend_id) if m else None
    if m is None or b is None or not media_svc.profile_info(m):
        raise HTTPException(404, {"code": "not_found", "message": "That editing profile was not found."})
    ok, why = services.model_access(s, p, m, b, st, "video")
    if not ok:
        raise HTTPException(403, {"code": "model_forbidden", "message": why})
    try:
        inputs = json.loads(str(form.get("inputs") or "{}"))
        if not isinstance(inputs, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(422, {"code": "invalid", "message": "inputs must be a JSON object."}) from None
    uploads: dict[str, list[tuple]] = {}
    for key, val in form.multi_items():
        if key.startswith("file:") and isinstance(val, StarUploadFile):
            uploads.setdefault(key[5:], []).append((val.file, val.content_type or "", val.filename or "upload"))
    sizes = {n: [((mime or ""), _size(fo)) for fo, mime, _ in items] for n, items in uploads.items()}
    # Files already in the person's library (uploaded, edited or generated) are named by id: ``asset:<input>`` = <asset id>, in order.
    picked: dict[str, list] = {}
    for key, val in form.multi_items():
        if key.startswith("asset:") and isinstance(val, str):
            got = media_lib.owned(st, s, ctx.user.id, val.strip())
            if got is None:
                raise HTTPException(422, {"code": "asset_missing", "message": "A selected file is no longer in your library. Remove it and add it again."})
            picked.setdefault(key[6:], []).append((val.strip(), got))
            info = media_lib.mem_info(st, got) if isinstance(got, str) else {"mime": got.mime, "size": got.size}
            sizes.setdefault(key[6:], []).append((info["mime"], info["size"]))
    if sum(len(v) for v in picked.values()) > 12:
        raise HTTPException(422, {"code": "invalid", "message": "At most 12 library files can be used at once."})
    days = _val(ctx, "privacy.chat_retention_days")
    save = admit_job(ctx, str(form.get("save", "true")).lower() != "false", "video")
    try:
        clean = media_svc.validate_profile_inputs(m, inputs, sizes, int(_val(ctx, "media.profile_upload_max_mb")) * 2**20)
    except media_svc.ParamError as e:
        raise HTTPException(422, {"code": "invalid", "message": str(e)}) from e
    s.commit()
    expires = time.time() + days * 86400 if days and days > 0 else None
    try:
        with media_lib.materialise(st, [g for lst in picked.values() for _, g in lst]) as opened:
            it = iter(opened)
            for name, lst in picked.items():
                for _aid, _g in lst:
                    fh, mime, nm, _k = next(it)
                    uploads.setdefault(name, []).append((fh, mime, nm))
            jid = await media_svc.submit_profile(st, ctx.user, m, b, clean, uploads, save, expires,
                                                 sources={n: [i for i, _ in lst] for n, lst in picked.items()} or None)
    except AdapterError as e:
        raise _backend_error(e) from e
    await media_svc.refresh(st, jid)
    s.expire_all()
    return {**media_svc.job_out(st, s, p, s.get(MediaJob, jid)), "forced_unsaved": days == 0 and str(form.get("save", "true")).lower() != "false"}


def _size(fo) -> int:
    pos = fo.tell()
    fo.seek(0, 2)
    n = fo.tell()
    fo.seek(pos)
    return n


@router.post("/jobs")
async def create_job(body: Annotated[ImageJobIn | JobIn, Field(discriminator="kind")], ctx: Ctx = Depends(current)):
    """Make a picture (``kind: "image"``: the picture pipeline, routers/media_image.py) or a video (``kind: "video"``: this function). They share access, quota
    and storage rules and nothing else."""
    if isinstance(body, ImageJobIn):
        return await create_image_job(body, ctx)
    ctx.need_scope("media:write")
    _gate(ctx, body.kind)
    s, st, p = ctx.s, ctx.st, ctx.principal
    # Idempotency check: return existing job instead of duplicating on network retry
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
    ok, why = services.model_access(s, p, m, b, st, body.kind)
    if not ok:
        raise HTTPException(403, {"code": "model_forbidden", "message": why})
    if media_svc.profile_info(m):
        raise HTTPException(422, {"code": "invalid", "message": "This is an editing profile; send it with its source files (profile-jobs)."})
    if body.depends_on_job_id:
        _own_job(ctx, body.depends_on_job_id)
    days = _val(ctx, "privacy.chat_retention_days")
    save = admit_job(ctx, body.save, body.kind, queued=body.enqueue)
    req = body.model_dump()
    prompt_override_meta: dict | None = None
    if body.prompt_override:
        info = media_svc.media_info(m)
        po = await prompt_override.parse_prompt_overrides(
            st, s, body.prompt,
            model_limits=info.get("limits"), model_defaults=info.get("defaults"),
            max_seconds=_val(ctx, "media.video_max_seconds"), model_name=m.alias,
        )
        if po["errors"]:
            raise HTTPException(422, {"code": "prompt_override_unsupported", "message": " ".join(po["errors"])})
        if po["overrides"]:
            for k, v in po["overrides"].items():
                req[k] = v
                if k == "seconds":
                    req["frames"] = None
                if k in ("aspect", "quality"):
                    req["width"] = None
                    req["height"] = None
            prompt_override_meta = {"applied": po["overrides"], "source": po["source"], **({"llm_model": po["llm_model"]} if po.get("llm_model") else {})}

    from .. import chat_svc
    modes = media_svc.media_info(m).get("modes") or []
    src: tuple[dict, bytes] | None = None
    source_id = body.source_id.strip() if body.source_id else None
    ref_ids = list(dict.fromkeys(body.references))
    resolved_atts: list[dict] = []
    att_route: dict | None = None
    if body.media_attachments:
        try:
            resolved_atts, att_route = video_attachments.validate_attachments(
                st, s, ctx.user.id, m, [a.model_dump() for a in body.media_attachments]
            )
        except video_attachments.AttachmentRoleError as e:
            raise HTTPException(e.status, {"code": e.code, "message": e.message}) from None
        source_id = None
        ref_ids = []
    elif source_id and ref_ids:
        raise HTTPException(422, {"code": "invalid", "message": "Send either a starting picture (source_id) or reference pictures (references), not both."})
    elif source_id:
        if modes and not any(x in modes for x in ("i2v", "ti2v")):
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} cannot animate a starting picture."})
        got = chat_svc.load_source(st, s, ctx.user.id, source_id) if source_id.startswith(("ma_", "at_")) else None
        if got is None or got[0]["kind"] != "image":
            raise HTTPException(422, {"code": "asset_missing", "message": "The starting picture is not a picture in your library."})
        src = got
    elif not ref_ids:
        if modes and not any(x in modes for x in ("t2v", "ti2v")):
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} needs a starting picture."})

    refs: list[tuple[dict, bytes]] = []
    if ref_ids:
        cap = media_svc.video_ref_cap(m)
        if cap < 1:
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} cannot use reference pictures."})
        if len(ref_ids) > cap:
            raise HTTPException(422, {"code": "too_many_pictures", "message": f"{m.alias} takes at most {cap} reference pictures; {len(ref_ids)} were sent. Remove {len(ref_ids) - cap}."})
        for rid in ref_ids:
            got = chat_svc.load_source(st, s, ctx.user.id, rid) if rid.startswith(("ma_", "at_")) else None
            if got is None or got[0]["kind"] != "image":
                raise HTTPException(422, {"code": "asset_missing", "message": "A reference picture is not a picture in your library."})
            refs.append(got)
    if resolved_atts and att_route and att_route["family"] == "ref2va":
        req["references"] = [x["id"] for x in resolved_atts if x["role"] in ("subject", "style")]
    params = check_params(ctx, body.kind, m, req)
    expires = time.time() + days * 86400 if days and days > 0 else None
    extra = {
        **({"prompt_overrides": prompt_override_meta} if prompt_override_meta else {}),
        **({"h3_route": att_route} if att_route else {}),
        "origin_client": tokens_svc.client_display_name(ctx),
        **({"batch_id": body.batch_id} if body.batch_id else {}),
        **({"priority": body.priority} if body.priority else {}),
        **({"depends_on_job_id": body.depends_on_job_id} if body.depends_on_job_id else {}),
    }

    if body.enqueue:
        jid = media_queue.enqueue(
            st, s, ctx.user, body.kind, m, b, params, save, expires,
            source_id=source_id, references=ref_ids or None,
            media_attachments=resolved_atts or None,
            project_id=body.project_id, origin=body.origin or ("mcp" if ctx.token is not None else "experiments"),
            extra_params=extra,
            priority=body.priority if (ctx.token is None or "autonomous:submit" in (ctx.token.scopes or [])) else 0,
            depends_on_job_id=body.depends_on_job_id,
        )
        tokens_svc.record_agent_job(
            s, ctx, job_type=body.kind, target_id=jid,
            batch_id=body.batch_id, idempotency_key=body.idempotency_key,
            priority=body.priority, depends_on_id=body.depends_on_job_id,
        )
        audit_ctx(ctx, "media.job.enqueue", jid, {"kind": body.kind, "model": m.alias, "client": ctx.client_name, "batch_id": body.batch_id})
        s.commit()
        # Dispatch immediately if a GPU slot is available (when background pump is off in tests or for instant responsiveness).
        if not st.cfg.background:
            await media_queue.dispatch_once(st)
        s.expire_all()
        return {**media_svc.job_out(st, s, p, s.get(MediaJob, jid)), "forced_unsaved": days == 0 and body.save}

    s.commit()  # release the request transaction before the service opens its own
    try:
        if resolved_atts:
            ad = adapter_for(b, st)
            eng_fields = await video_attachments.upload_for_engine(st, ctx.user.id, m, ad, resolved_atts, res_block=params.get("_res"))
            params.update(eng_fields)
        elif src is not None:
            ad = adapter_for(b, st)
            sdata, smime = src[1], src[0]["mime"]
            if params.get("_res"):
                sdata, smime, fit = await media_post.fit_source(st, sdata, smime, params["_res"]["aspect"], params["_res"].get("native"))
                params["_res"]["source_fit"] = fit
            params["start_image"] = await ad.media_upload(sdata, smime, "source." + smime.split("/")[-1])
        if refs:
            ad = adapter_for(b, st)
            params["extra_references"] = [await ad.media_upload(d[1], d[0]["mime"], f"reference-{n + 1}." + d[0]["mime"].split("/")[-1]) for n, d in enumerate(refs)]
        jid = await media_svc.submit(st, ctx.user, body.kind, m, b, params, save, expires,
                                     origin=body.origin or ("mcp" if ctx.token is not None else None), project_id=body.project_id, source_id=source_id, references=ref_ids or None,
                                     extra_params={**({"references": [{"image": n + 1, "asset": rid} for n, rid in enumerate(ref_ids)]} if refs else {}),
                                                   **({"media_attachments": resolved_atts} if resolved_atts else {}),
                                                   **(extra or {})} or None)
    except AdapterError as e:
        raise _backend_error(e) from e
    with st.db.session(write=True) as ws:
        tokens_svc.record_agent_job(
            ws, ctx, job_type=body.kind, target_id=jid,
            batch_id=body.batch_id, idempotency_key=body.idempotency_key,
            priority=body.priority, depends_on_id=body.depends_on_job_id,
        )
    await media_svc.refresh(st, jid)
    s.expire_all()
    return {**media_svc.job_out(st, s, p, s.get(MediaJob, jid)), "forced_unsaved": days == 0 and body.save}


@router.post("/batch")
async def create_batch_jobs(body: BatchJobsIn, ctx: Ctx = Depends(current)):
    """Idempotently enqueue a batch of media jobs into the shared persistent server-side queue."""
    ctx.need_scope("media:write")
    if ctx.token is not None:
        ctx.need_scope("autonomous:submit")
    _gate(ctx, body.kind)
    s, st, p = ctx.s, ctx.st, ctx.principal
    tokens_svc.check_workload_quota(s, ctx, adding=len(body.items))
    batch_id = f"mb_{uuid.uuid4().hex[:16]}"
    jobs_out: list[dict[str, Any]] = []
    created_ids: list[str] = []
    dedup_count = 0

    for idx, item in enumerate(body.items):
        ikey = item.idempotency_key or (f"{body.batch_idempotency_key}:{idx}" if body.batch_idempotency_key else None)
        if ikey:
            existing_rec = tokens_svc.find_idempotent(s, ctx, ikey)
            if existing_rec is not None:
                ej = s.get(MediaJob, existing_rec.target_id)
                if ej is not None:
                    created_ids.append(ej.id)
                    jobs_out.append({**media_svc.job_out(st, s, p, ej), "deduplicated": True})
                    dedup_count += 1
                    continue

        dep_id: str | None = None
        if item.depends_on_index is not None:
            if item.depends_on_index >= idx or item.depends_on_index >= len(created_ids):
                raise HTTPException(422, {"code": "invalid_dependency", "message": f"Item {idx} depends_on_index={item.depends_on_index} must reference an earlier item."})
            dep_id = created_ids[item.depends_on_index]
        elif body.ordered and idx > 0 and created_ids:
            dep_id = created_ids[-1]

        if body.kind == "image":
            # a batch of pictures: the picture pipeline's own request. Length, quality tiers and the other video settings are refused, never dropped.
            carried = {"seconds": item.seconds if item.seconds is not None else body.seconds, "output_fps": item.output_fps if item.output_fps is not None else body.output_fps,
                       "quality": item.quality if item.quality is not None else body.quality, "aspect": item.aspect if item.aspect is not None else body.aspect,
                       "prompt_override": item.prompt_override if item.prompt_override is not None else body.prompt_override,
                       "media_attachments": item.media_attachments if item.media_attachments is not None else body.media_attachments}
            try:
                media_image.reject_foreign_fields(carried)
            except media_image.ImageParamError as e:
                raise HTTPException(422, {"code": "not_for_pictures", "message": f"Item {idx}: {e}"}) from None
            sub = ImageJobIn(
                model_id=item.model_id or body.model_id, prompt=item.prompt, speed=item.speed if item.speed is not None else body.speed, seed=item.seed,
                source_id=item.source_id, project_id=body.project_id, origin=body.origin or ("mcp" if ctx.token is not None else "experiments"),
                enqueue=True, idempotency_key=ikey, priority=item.priority or 0, batch_id=batch_id, depends_on_job_id=dep_id)
            res_job = await create_image_job(sub, ctx)
            created_ids.append(res_job["id"])
            jobs_out.append(res_job)
            continue
        sub = JobIn(
            kind="video",
            model_id=item.model_id or body.model_id,
            prompt=item.prompt,
            seconds=item.seconds if item.seconds is not None else body.seconds,
            output_fps=item.output_fps if item.output_fps is not None else body.output_fps,
            quality=item.quality if item.quality is not None else body.quality,
            aspect=item.aspect if item.aspect is not None else body.aspect,
            speed=item.speed if item.speed is not None else body.speed,
            seed=item.seed,
            prompt_override=item.prompt_override if item.prompt_override is not None else body.prompt_override,
            media_attachments=item.media_attachments if item.media_attachments is not None else body.media_attachments,
            source_id=item.source_id,
            references=item.references or [],
            project_id=body.project_id,
            origin=body.origin or ("mcp" if ctx.token is not None else "experiments"),
            enqueue=True,
            idempotency_key=ikey,
            priority=item.priority or 0,
            batch_id=batch_id,
            depends_on_job_id=dep_id,
        )
        res_job = await create_job(sub, ctx)
        created_ids.append(res_job["id"])
        jobs_out.append(res_job)

    return {
        "batch_id": batch_id,
        "count": len(jobs_out),
        "deduplicated_count": dedup_count,
        "job_ids": created_ids,
        "jobs": jobs_out,
    }


@router.get("/jobs")
async def list_jobs(kind: str | None = None, project_id: str | None = None, origin: str | None = None,
                    status: str | None = None, limit: int = 50, offset: int = 0, ctx: Ctx = Depends(current)):
    ctx.need_scope("media:read")
    if kind:
        _kind(kind)
        _gate(ctx, kind)
    else:
        if not any(services.mode_state(ctx.s, ctx.principal, ctx.st, k)["enabled"] for k in media_svc.MEDIA_KINDS):
            raise HTTPException(403, {"code": "forbidden", "message": "Image and video generation are not available to you."})
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    media_svc.purge_mem(ctx.st)
    ctx.s.commit()
    allowed_ids = tokens_svc.visible_target_ids_for_ctx(ctx.s, ctx, ("video", "image"))
    if allowed_ids is not None and not allowed_ids:
        return []
    q = select(MediaJob).where(MediaJob.user_id == ctx.user.id)
    if allowed_ids is not None:
        q = q.where(MediaJob.id.in_(allowed_ids))
    if kind:
        q = q.where(MediaJob.kind == kind)
    if project_id:
        q = q.where(MediaJob.project_id == project_id)
    if origin:
        q = q.where(MediaJob.origin == origin)
    if status:
        q = q.where(MediaJob.status == status)
    rows = ctx.s.execute(q.order_by(MediaJob.created_at.desc()).offset(offset).limit(limit)).scalars().all()
    refresh_ids = [j.id for j in rows if j.status in media_svc.ACTIVE and j.remote_id]
    ctx.s.commit()  # end read transaction before refresh() opens its own write session
    for jid in refresh_ids:
        await media_svc.refresh(ctx.st, jid)
    ctx.s.expire_all()
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}
    out = []
    for j in ctx.s.execute(q.order_by(MediaJob.created_at.desc()).offset(offset).limit(limit)).scalars().all():
        o = media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models)
        if not j.save and j.status == "completed" and not o["assets"]:
            continue  # a no-save result that has expired from memory is simply gone
        out.append(o)
    return out


@router.get("/queue")
async def get_queue(kind: str | None = None, project_id: str | None = None, origin: str | None = None,
                    limit: int = 50, ctx: Ctx = Depends(current)):
    """Structured view of the caller's server-side generation queue (active, pending in queue_order, and recent finished)."""
    ctx.need_scope("media:read")
    if kind:
        _kind(kind)
        _gate(ctx, kind)
    else:
        if not any(services.mode_state(ctx.s, ctx.principal, ctx.st, k)["enabled"] for k in media_svc.MEDIA_KINDS):
            raise HTTPException(403, {"code": "forbidden", "message": "Image and video generation are not available to you."})
    limit = max(1, min(100, limit))
    media_svc.purge_mem(ctx.st)
    ctx.s.commit()
    allowed_ids = tokens_svc.visible_target_ids_for_ctx(ctx.s, ctx, ("video", "image"))
    base = select(MediaJob).where(MediaJob.user_id == ctx.user.id)
    if allowed_ids is not None:
        if not allowed_ids:
            return {
                "active": [], "pending": [], "finished": [],
                "counts": {"active": 0, "pending": 0, "completed": 0, "failed": 0, "cancelled": 0},
                "concurrency": ctx.st.settings.deployment(ctx.s, "media.generation_concurrency"),
                "max_queued": max(_val(ctx, "media.max_queued_jobs"), _val(ctx, "media.max_concurrent_jobs")),
            }
        base = base.where(MediaJob.id.in_(allowed_ids))
    if kind:
        base = base.where(MediaJob.kind == kind)
    if project_id:
        base = base.where(MediaJob.project_id == project_id)
    if origin:
        base = base.where(MediaJob.origin == origin)
    dispatched_ids = [
        j.id for j in ctx.s.execute(
            base.where(MediaJob.status.in_(media_svc.ACTIVE), MediaJob.remote_id != None)  # noqa: E711
        ).scalars().all()
    ]
    ctx.s.commit()  # release SQLite read snapshot so refreshed statuses are visible immediately
    for jid in dispatched_ids:
        await media_svc.refresh(ctx.st, jid)
    ctx.s.expire_all()
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}
    active_rows = list(ctx.s.execute(
        base.where(MediaJob.status.in_(media_svc.ACTIVE), MediaJob.remote_id != None)  # noqa: E711
        .order_by(MediaJob.started_at.asc(), MediaJob.created_at.asc())
    ).scalars())
    pending_rows = list(ctx.s.execute(
        base.where(MediaJob.status == "queued", MediaJob.remote_id == None)  # noqa: E711
        .order_by(MediaJob.queue_order.asc(), MediaJob.created_at.asc(), MediaJob.id.asc())
    ).scalars())
    finished_rows = list(ctx.s.execute(
        base.where(MediaJob.status.notin_(media_svc.ACTIVE))
        .order_by(MediaJob.finished_at.desc(), MediaJob.created_at.desc())
        .limit(limit)
    ).scalars())
    active_out = [media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models) for j in active_rows]
    pending_out = [media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models) for j in pending_rows]
    finished_out = []
    for j in finished_rows:
        o = media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models)
        if not j.save and j.status == "completed" and not o["assets"]:
            continue
        finished_out.append(o)
    return {
        "active": active_out,
        "pending": pending_out,
        "finished": finished_out,
        "counts": {
            "active": len(active_out),
            "pending": len(pending_out),
            "completed": sum(1 for x in finished_out if x["status"] == "completed"),
            "failed": sum(1 for x in finished_out if x["status"] == "failed"),
            "cancelled": sum(1 for x in finished_out if x["status"] == "cancelled"),
        },
        "concurrency": ctx.st.settings.deployment(ctx.s, "media.generation_concurrency"),
        "max_queued": max(_val(ctx, "media.max_queued_jobs"), _val(ctx, "media.max_concurrent_jobs")),
    }


@router.post("/jobs/reorder")
def reorder_jobs(body: ReorderIn, ctx: Ctx = Depends(current)):
    """Reorder pending queued jobs owned by the caller."""
    ctx.need_scope("media:write")
    for jid in body.job_ids:
        _own_job(ctx, jid)
    try:
        order = media_queue.reorder(ctx.s, ctx.user.id, body.job_ids)
    except media_queue.QueueError as e:
        raise HTTPException(e.status, {"code": e.code, "message": e.message}) from None
    ctx.s.commit()
    return {"ok": True, "order": order}


@router.post("/jobs/{jid}/retry")
async def retry_job(jid: str, ctx: Ctx = Depends(current)):
    """Queue a fresh retry of a failed or cancelled job without creating duplicate active runs."""
    ctx.need_scope("media:write")
    j = _own_job(ctx, jid)
    _gate(ctx, j.kind)
    tokens_svc.check_workload_quota(ctx.s, ctx, adding=1)
    try:
        new_id = media_queue.retry(ctx.st, ctx.s, ctx.principal, ctx.user, j)
    except media_queue.QueueError as e:
        raise HTTPException(e.status, {"code": e.code, "message": e.message}) from None
    tokens_svc.record_agent_job(ctx.s, ctx, job_type=j.kind, target_id=new_id)
    audit_ctx(ctx, "media.job.retry", new_id, {"retry_of": jid, "client": ctx.client_name})
    ctx.s.commit()
    if not ctx.st.cfg.background:
        await media_queue.dispatch_once(ctx.st)
    ctx.s.expire_all()
    return media_svc.job_out(ctx.st, ctx.s, ctx.principal, ctx.s.get(MediaJob, new_id))


@router.get("/jobs/{jid}")
async def get_job(jid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("media:read")
    j = _own_job(ctx, jid)
    _gate(ctx, j.kind)
    ctx.s.commit()
    await media_svc.refresh(ctx.st, jid)
    ctx.s.expire_all()
    return media_svc.job_out(ctx.st, ctx.s, ctx.principal, ctx.s.get(MediaJob, jid))


@router.get("/jobs/{jid}/analysis")
async def job_analysis(jid: str, ctx: Ctx = Depends(current)):
    """Reverse Engineer Video: the measured analysis and the editable plan of a finished ``reverse-video`` job, read from the media engine (it keeps them for a few
    days; the stored result in the library is the contact sheet). 404 for any other job or an engine that has no analysis."""
    from ..backends_svc import adapter_for
    j = _own_job(ctx, jid)
    _gate(ctx, j.kind)
    b = ctx.s.get(Backend, j.backend_id)
    ad = adapter_for(b, ctx.st) if b is not None else None
    if ad is None or not hasattr(ad, "media_reverse") or not j.remote_id or j.status != "completed":
        raise HTTPException(404, {"code": "not_found", "message": "There is no analysis for this job."})
    ctx.s.commit()
    try:
        return await ad.media_reverse(j.remote_id)
    except AdapterError as e:
        raise HTTPException(404 if e.status in (404, 409) else 502, {"code": e.kind, "message": str(e)}) from e


_REA_FILE = re.compile(r"shot_\d{3}_(first|mid|last|q1|q3)\.jpg|contact_sheet\.jpg")


@router.get("/jobs/{jid}/analysis/files/{name}")
async def job_analysis_file(jid: str, name: str, ctx: Ctx = Depends(current)):
    """REA keyframes (``shot_001_mid.jpg`` ...) and the contact sheet of the person's own finished analysis job, proxied from the media engine. Pictures
    only (JPEG names from a fixed pattern), so nothing else on the engine can be read through this route."""
    from ..backends_svc import adapter_for
    if not _REA_FILE.fullmatch(name):
        raise HTTPException(404, {"code": "not_found", "message": "No such file."})
    j = _own_job(ctx, jid)
    _gate(ctx, j.kind)
    b = ctx.s.get(Backend, j.backend_id)
    ad = adapter_for(b, ctx.st) if b is not None else None
    if ad is None or not hasattr(ad, "media_reverse_file") or not j.remote_id or j.status != "completed":
        raise HTTPException(404, {"code": "not_found", "message": "No such file."})
    ctx.s.commit()
    try:
        code, data, mime = await ad.media_reverse_file(j.remote_id, name)
    except AdapterError as e:
        raise HTTPException(502, {"code": e.kind, "message": str(e)}) from e
    if code != 200 or data is None or mime != "image/jpeg":
        raise HTTPException(404, {"code": "not_found", "message": "No such file."})
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.post("/jobs/{jid}/cancel")
async def cancel_job(jid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("media:write")
    j = _own_job(ctx, jid)
    _gate(ctx, j.kind)
    audit_ctx(ctx, "media.job.cancel", jid, {"client": ctx.client_name})
    ctx.s.commit()
    try:
        await media_svc.cancel(ctx.st, jid)
    except AdapterError as e:
        raise _backend_error(e) from e
    ctx.s.expire_all()
    return media_svc.job_out(ctx.st, ctx.s, ctx.principal, ctx.s.get(MediaJob, jid))


@router.delete("/jobs/{jid}")
def delete_job(jid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("media:write")
    j = _own_job(ctx, jid)
    if j.status in media_svc.ACTIVE:
        raise HTTPException(409, {"code": "active", "message": "Cancel the generation before removing it."})
    for a in ctx.s.execute(select(MediaAsset).where(MediaAsset.job_id == jid, MediaAsset.user_id == ctx.user.id)).scalars().all():
        media_svc.remove_asset_file(ctx.st, a.user_id, a.id)
        ctx.s.delete(a)
    mem = media_svc._mem(ctx.st)
    for k in [k for k, v in mem.items() if v["job_id"] == jid and v["user_id"] == ctx.user.id]:
        mem.pop(k, None)
    ctx.s.delete(j)
    return {"ok": True}


def _ranged(data: bytes, mime: str, request: Request, filename: str | None) -> Response:
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store",
               "Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff",
               "Content-Disposition": f'{"attachment" if filename else "inline"}{f"; filename={filename}" if filename else ""}'}
    rng = request.headers.get("range", "")
    if rng.startswith("bytes=") and "," not in rng:
        a, _, b = rng[6:].partition("-")
        try:
            start = int(a) if a else max(0, len(data) - int(b))
            end = int(b) if (a and b) else len(data) - 1
        except ValueError:
            start, end = 0, len(data) - 1
        end = min(end, len(data) - 1)
        if start > end or start >= len(data):
            return Response(status_code=416, headers={"Content-Range": f"bytes */{len(data)}", **headers})
        return Response(data[start:end + 1], status_code=206, media_type=mime,
                        headers={"Content-Range": f"bytes {start}-{end}/{len(data)}", **headers})
    return Response(data, media_type=mime, headers=headers)


@router.get("/assets/{aid}/content")
def asset_content(aid: str, request: Request, download: bool = False, preview: bool = False, ctx: Ctx = Depends(current)):
    """The file, by byte range. Same 404 for missing and for someone else's: existence is not disclosed. ``preview`` asks for the converted
    copy of a video the browser cannot play, when there is one."""
    ctx.need_scope("assets:read")
    from . import media_assets
    return media_assets.serve_content(request, ctx, aid, download, preview)


@router.delete("/assets/{aid}")
def delete_asset(aid: str, ctx: Ctx = Depends(current)):
    ctx.need_scope("assets:write")
    if aid.startswith("me_"):
        v = media_svc._mem(ctx.st).get(aid)
        if v is None or v["user_id"] != ctx.user.id:
            raise HTTPException(404, {"code": "not_found", "message": "Not found."})
        media_svc._mem(ctx.st).pop(aid, None)
        return {"ok": True}
    a = ctx.s.get(MediaAsset, aid)
    if a is None or a.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    media_svc.remove_asset_file(ctx.st, a.user_id, a.id)
    ctx.s.delete(a)
    return {"ok": True}


@router.get("/protection")
def protection(kind: str, ctx: Ctx = Depends(current)):
    """What is and is not stored for generated media, from the live configuration."""
    _kind(kind)
    _gate(ctx, kind)
    days = _val(ctx, "privacy.chat_retention_days")
    ephemeral_ok = bool(_val(ctx, "privacy.ephemeral_allowed") and ctx.principal.can("chat.ephemeral"))
    lines = [
        {"topic": "Where it is processed", "status": "info",
         "text": "Your prompt is sent in readable form to the inference backend that generates the result. "
                 "This is not end-to-end encryption."},
        {"topic": "Stored results", "status": "info" if days != 0 else "ok",
         "text": ("This organisation stores no generated files. Results are held in server memory for "
                  f"{media_svc.EPHEMERAL_TTL // 60} minutes so you can download them, then discarded." if days == 0 else
                  "Results are saved to your gallery, encrypted on the server with a key held on the server, and "
                  + (f"deleted automatically after {days} days." if days > 0 else "kept until you delete them."))},
        {"topic": "Prompts", "status": "info",
         "text": "Saved prompts and settings are encrypted with your results. The inference engine also keeps a record of "
                 "each job (including the prompt) in its own job history, which Semechka cannot remove; the "
                 "result file is deleted from the engine as soon as Semechka has copied it."},
    ]
    if ephemeral_ok:
        lines.append({"topic": "No-save", "status": "ok",
                      "text": "With no-save on, the prompt, settings and result are not written to Semechka's database "
                              f"or disk. The result lives in server memory for {media_svc.EPHEMERAL_TTL // 60} minutes. "
                              "The engine's own job record (see above) still exists, and usage counts (no text) are kept."})
    lines.append({"topic": "Files you add",
                  "text": "Pictures and videos you upload are encrypted on the server in the same way as results (kept for "
                          + (f"{days} days" if days and days > 0 else "as long as you keep them" if days != 0 else "a few minutes only: this organisation stores no files")
                          + "). While one is being checked, previewed or edited, a temporary plain copy exists on the server's disk for a few seconds "
                            "(in memory for no-save items) and is then deleted. Only you can open them; they are sent to the inference backend only "
                            "when you use one in a request."})
    lines.append({"topic": "Who can see it", "status": "info",
                  "text": "Only you can open your results through Semechka. Administrator screens do not show them."})
    return {"lines": lines, "ephemeral_available": ephemeral_ok}
