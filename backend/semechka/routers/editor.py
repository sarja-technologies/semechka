"""AI-Native Video Studio: saved multitrack projects (AI-generated images & videos, project queue association, text overlays,
transitions, multitrack audio, and real FFmpeg MP4/WebM export into the server Library).

Independent of OpenJutsu Studio; shares Semechka's media models, Phase 2 job queue (via MediaJob.project_id), and encrypted
MediaAsset library. Backward-compatible with existing v1 EditorProject documents (no destructive schema migration)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import time
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from .. import editor_render as er
from .. import media_lib, media_post, media_svc
from ..deps import Ctx, current
from ..media_lib import MediaError
from ..media_models import MediaAsset, MediaJob
from ..models import Backend, Model
from ..models_editor import EditorProject
from . import media_assets as ma

log = logging.getLogger("semechka.editor")
router = APIRouter(prefix="/api/editor")

MAX_CLIPS = 120
MAX_TEXTS = 100
MAX_AUDIO = 60
MAX_MEDIA_IDS = 300
MIN_CLIP_S = er.MIN_CLIP_S
ASPECTS = er.ASPECTS
HEIGHTS = (360, 480, 720, 1080, 1440, 2160)
CRF = er.CRF

STUDIO_FONTS = [
    {"id": "sans", "label": "Sans (DejaVu / Modern)", "css": "'DejaVu Sans', 'Cantarell', system-ui, sans-serif"},
    {"id": "serif", "label": "Serif (Editorial)", "css": "'DejaVu Serif', Georgia, serif"},
    {"id": "mono", "label": "Monospace (Technical)", "css": "'DejaVu Sans Mono', ui-monospace, monospace"},
    {"id": "condensed", "label": "Condensed (Cinema)", "css": "'Nimbus Sans Narrow', 'Arial Narrow', sans-serif"},
    {"id": "display", "label": "Display (Bold Title)", "css": "'Cantarell', 'DejaVu Sans', system-ui, sans-serif"},
]


class Transition(BaseModel):
    type: Literal["none", "crossfade", "fadeblack", "wipeleft", "wiperight", "slideleft", "slideright"] = "none"
    duration: float = Field(default=0.5, ge=0.0, le=3.0)


class Clip(BaseModel):
    id: str = Field(max_length=40)
    asset: str = Field(max_length=40)
    kind: Literal["video", "image"] = "video"
    track: int = Field(default=0, ge=0, le=3)
    at: float | None = Field(default=None, ge=0, le=86400)
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86400)
    volume: float = Field(default=1.0, ge=0, le=2)
    mute: bool = False
    crop: dict | None = None
    rotate: Literal[0, 90, 180, 270] = 0
    flip: bool = False
    scale: float = Field(default=1.0, ge=0.1, le=4.0)
    x: float = Field(default=0.0, ge=-1.0, le=1.0)
    y: float = Field(default=0.0, ge=-1.0, le=1.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    transition: Transition | None = None
    label: str = Field(default="", max_length=120)
    prompt: str | None = Field(default=None, max_length=4000)
    model: str | None = Field(default=None, max_length=120)

    @field_validator("crop")
    @classmethod
    def _crop(cls, v):
        if v is None:
            return None
        try:
            return {k: int(round(float(v[k]))) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            raise ValueError("a crop needs x, y, w and h") from None


class TextOverlay(BaseModel):
    id: str = Field(max_length=40)
    text: str = Field(min_length=1, max_length=300)
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86400)
    font: Literal["sans", "serif", "mono", "condensed", "display"] = "sans"
    size: int = Field(default=48, ge=12, le=200)
    weight: Literal["normal", "bold"] = "bold"
    color: str = Field(default="#ffffff", max_length=16)
    bg: str | None = Field(default=None, max_length=16)
    x: float = Field(default=0.5, ge=0.0, le=1.0)
    y: float = Field(default=0.82, ge=0.0, le=1.0)
    align: Literal["left", "center", "right"] = "center"
    anim_in: Literal["none", "fade", "slide_up", "slide_down"] = "fade"
    anim_out: Literal["none", "fade", "slide_up", "slide_down"] = "fade"
    anim_dur: float = Field(default=0.35, ge=0.05, le=2.0)


class AudioClip(BaseModel):
    id: str = Field(max_length=40)
    asset: str = Field(max_length=40)
    label: str = Field(default="", max_length=120)
    track: int = Field(default=0, ge=0, le=3)
    at: float = Field(default=0.0, ge=0, le=86400)
    start: float = Field(default=0.0, ge=0, le=86400)
    end: float = Field(gt=0, le=86400)
    volume: float = Field(default=0.8, ge=0, le=2)
    mute: bool = False
    fade_in: float = Field(default=0.0, ge=0, le=10.0)
    fade_out: float = Field(default=0.0, ge=0, le=10.0)


class Canvas(BaseModel):
    aspect: Literal["source", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"] = "16:9"
    fit: Literal["contain", "cover", "stretch"] = "contain"
    fps: int | None = Field(default=None, ge=12, le=60)
    bg: str = Field(default="#000000", max_length=16)


class ExportPreset(BaseModel):
    height: Literal[360, 480, 720, 1080, 1440, 2160] = 1080
    format: Literal["mp4", "webm"] = "mp4"
    quality: Literal["draft", "standard", "high"] = "standard"
    fps: int | None = Field(default=None, ge=12, le=60)
    enhance_2k: bool = False


class Doc(BaseModel):
    v: Literal[1, 2] = 2
    clips: list[Clip] = Field(default_factory=list, max_length=MAX_CLIPS)
    texts: list[TextOverlay] = Field(default_factory=list, max_length=MAX_TEXTS)
    audio_clips: list[AudioClip] = Field(default_factory=list, max_length=MAX_AUDIO)
    canvas: Canvas = Field(default_factory=Canvas)
    volume: float = Field(default=1.0, ge=0, le=2)
    media_ids: list[str] = Field(default_factory=list, max_length=MAX_MEDIA_IDS)
    export_preset: ExportPreset | None = None


class ProjectIn(BaseModel):
    title: str = Field(default="", max_length=120)
    doc: Doc = Field(default_factory=Doc)


class ProjectSave(ProjectIn):
    version: int


class ExportIn(BaseModel):
    height: Literal[360, 480, 720, 1080, 1440, 2160] = 720
    format: Literal["mp4", "webm"] = "mp4"
    quality: Literal["draft", "standard", "high"] = "standard"
    fps: int | None = Field(default=None, ge=12, le=60)
    name: str | None = Field(default=None, max_length=120)
    enhance_2k: bool = False


# ---- helpers -------------------------------------------------------------------------------------------------
def _own(ctx: Ctx, pid: str) -> EditorProject:
    p = ctx.s.get(EditorProject, pid)
    if p is None or p.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    return p


def _doc_of(ctx: Ctx, p: EditorProject) -> dict:
    try:
        raw = json.loads(ctx.st.vault.decrypt(p.doc_enc, "media")) if p.doc_enc else {}
        return Doc.model_validate(raw).model_dump()
    except (ValueError, TypeError):
        return Doc().model_dump()


def _length(doc: dict) -> float:
    main = [c for c in doc.get("clips") or [] if int(c.get("track") or 0) == 0]
    if not main:
        return 0.0
    _, total = er.main_track_layout(main)
    return total


def _out(ctx: Ctx, p: EditorProject, full: bool = True) -> dict:
    doc = _doc_of(ctx, p)
    clips = doc.get("clips") or []
    first_clip = clips[0] if clips else None
    o = {
        "id": p.id,
        "title": p.title,
        "version": p.version,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
        "clips": len(clips),
        "texts": len(doc.get("texts") or []),
        "audio_clips": len(doc.get("audio_clips") or []),
        "duration": _length(doc),
        "thumb": first_clip["asset"] if first_clip else None,
        "thumb_kind": first_clip.get("kind", "video") if first_clip else None,
    }
    if full:
        o["doc"] = doc
    return o


def _need(ctx: Ctx) -> None:
    ma.need_library(ctx)


def _tidy(doc: Doc) -> dict:
    d = doc.model_dump()
    for c in d["clips"]:
        if c["end"] - c["start"] < MIN_CLIP_S:
            raise HTTPException(422, {"code": "invalid", "message": "Every clip must be at least 0.1 s long."})
    for tx in d["texts"]:
        if tx["end"] - tx["start"] < 0.05:
            raise HTTPException(422, {"code": "invalid", "message": "Every text overlay must be at least 0.05 s long."})
    for ac in d["audio_clips"]:
        if ac["end"] - ac["start"] < MIN_CLIP_S:
            raise HTTPException(422, {"code": "invalid", "message": "Every audio clip must be at least 0.1 s long."})
    d["media_ids"] = list(dict.fromkeys(x for x in (d.get("media_ids") or []) if isinstance(x, str) and x.startswith(("ma_", "me_"))))[:MAX_MEDIA_IDS]
    return d


# ---- project routes ------------------------------------------------------------------------------------------
@router.get("/fonts")
def list_fonts(ctx: Ctx = Depends(current)):
    _need(ctx)
    return {"fonts": STUDIO_FONTS}


@router.get("/projects")
def list_projects(ctx: Ctx = Depends(current)):
    _need(ctx)
    rows = ctx.s.execute(select(EditorProject).where(EditorProject.user_id == ctx.user.id).order_by(EditorProject.updated_at.desc()).limit(200)).scalars().all()
    return [_out(ctx, p, full=False) for p in rows]


@router.post("/projects")
def create_project(body: ProjectIn, ctx: Ctx = Depends(current)):
    _need(ctx)
    if len(ctx.s.execute(select(EditorProject.id).where(EditorProject.user_id == ctx.user.id)).all()) >= 200:
        raise HTTPException(409, {"code": "too_many", "message": "You have 200 saved projects, the maximum. Delete some to make room."})
    d = _tidy(body.doc)
    p = EditorProject(user_id=ctx.user.id, title=body.title.strip() or "Untitled project", doc_enc=ctx.st.vault.encrypt(json.dumps(d), "media"))
    ctx.s.add(p)
    ctx.s.flush()
    return _out(ctx, p)


@router.get("/projects/{pid}")
def get_project(pid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    return _out(ctx, _own(ctx, pid))


@router.put("/projects/{pid}")
def save_project(pid: str, body: ProjectSave, ctx: Ctx = Depends(current)):
    """Replace the project. ``version`` must be the one last read: a stale save is refused with 409, never merged silently."""
    _need(ctx)
    p = _own(ctx, pid)
    if body.version != p.version:
        raise HTTPException(409, {"code": "conflict", "message": "This project was changed somewhere else since you opened it."})
    d = _tidy(body.doc)
    p.title = body.title.strip() or p.title or "Untitled project"
    p.doc_enc = ctx.st.vault.encrypt(json.dumps(d), "media")
    p.version += 1
    p.updated_at = time.time()
    ctx.s.flush()
    return _out(ctx, p)


@router.delete("/projects/{pid}")
def delete_project(pid: str, ctx: Ctx = Depends(current)):
    _need(ctx)
    ctx.s.delete(_own(ctx, pid))
    return {"ok": True}


@router.get("/projects/{pid}/media")
async def project_media(pid: str, ctx: Ctx = Depends(current)):
    """All assets belonging to this Video Studio project:
    1) Completed AI-generated images & videos from MediaJobs linked to project_id == pid (with prompt, model, applied steps, variants)
    2) Any manually imported/uploaded assets referenced in doc.media_ids or on the timeline."""
    _need(ctx)
    p = _own(ctx, pid)
    doc = _doc_of(ctx, p)
    # Refresh any active dispatched jobs of this project first so completed results appear immediately
    jobs = list(
        ctx.s.execute(
            select(MediaJob)
            .where(MediaJob.user_id == ctx.user.id, MediaJob.project_id == pid)
            .order_by(MediaJob.created_at.desc())
            .limit(200)
        ).scalars()
    )
    active_ids = [j.id for j in jobs if j.status in media_svc.ACTIVE and j.remote_id]
    ctx.s.commit()
    for jid in active_ids:
        await media_svc.refresh(ctx.st, jid)
    ctx.s.expire_all()

    jobs = list(
        ctx.s.execute(
            select(MediaJob)
            .where(MediaJob.user_id == ctx.user.id, MediaJob.project_id == pid)
            .order_by(MediaJob.created_at.desc())
            .limit(200)
        ).scalars()
    )
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}

    generated_items: list[dict] = []
    seen_assets: set[str] = set()
    for j in jobs:
        if j.status != "completed":
            continue
        jo = media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models)
        assets = jo.get("assets") or []
        if not assets:
            continue
        primary = assets[0]
        seen_assets.add(primary["id"])
        for a in assets:
            seen_assets.add(a["id"])
        generated_items.append({
            "id": primary["id"],
            "job_id": j.id,
            "kind": primary.get("kind") or j.kind,
            "mime": primary.get("mime"),
            "size": primary.get("size"),
            "width": primary.get("width"),
            "height": primary.get("height"),
            "duration": primary.get("duration"),
            "seed": primary.get("seed"),
            "prompt": jo.get("prompt") or "",
            "model_id": j.model_id,
            "model": jo.get("model"),
            "applied": jo.get("applied"),
            "params": jo.get("params"),
            "created_at": j.finished_at or j.created_at,
            "origin": "generated",
            "name": (jo.get("prompt") or "")[:48] or (jo.get("model") or "Generated"),
            "variants": assets,
        })

    # Also include pinned/imported project media_ids and any non-generated timeline assets
    extra_ids = list(dict.fromkeys([
        *(doc.get("media_ids") or []),
        *(c["asset"] for c in doc.get("clips") or []),
        *(a["asset"] for a in doc.get("audio_clips") or []),
    ]))
    imported_items: list[dict] = []
    for aid in extra_ids:
        if aid in seen_assets:
            continue
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is None:
            continue
        seen_assets.add(aid)
        item = media_lib.mem_out(ctx.st, got) if isinstance(got, str) else media_lib.asset_json(ctx.st, got)
        imported_items.append({
            "id": item["id"],
            "job_id": item.get("job_id"),
            "kind": item["kind"],
            "mime": item["mime"],
            "size": item["size"],
            "width": item.get("width"),
            "height": item.get("height"),
            "duration": item.get("duration"),
            "seed": item.get("seed"),
            "prompt": item.get("prompt") or "",
            "model": None,
            "applied": (item.get("params") or {}).get("applied"),
            "params": item.get("params") or {},
            "created_at": item.get("created_at") or 0,
            "origin": item.get("origin") or "upload",
            "name": item.get("name") or item["id"],
            "variants": [item],
        })

    return {"generated": generated_items, "imported": imported_items}


# ---- export --------------------------------------------------------------------------------------------------
def has_encoder(name: str) -> bool:
    ff = media_lib.ffbin("ffmpeg")
    if not ff:
        return False
    cache = has_encoder.__dict__.setdefault("c", {})
    if name not in cache:
        try:
            out = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL).stdout
            cache[name] = any(line.split()[1:2] == [name] for line in out.splitlines() if line.startswith(" V"))
        except (OSError, subprocess.SubprocessError):
            cache[name] = False
    return cache[name]


# Keep backward-compatible module-level names for any callers/tests importing them directly
plan_inputs = er.plan_timeline
build_command = er.build_command


def _infos(ctx: Ctx, doc: dict) -> tuple[dict[str, dict], dict[str, object]]:
    """{asset id -> facts} and {asset id -> the owned row or in-memory id} for every distinct file the timeline uses."""
    infos: dict[str, dict] = {}
    objs: dict[str, object] = {}
    needed = list(dict.fromkeys([
        *(c["asset"] for c in doc.get("clips") or []),
        *(a["asset"] for a in doc.get("audio_clips") or []),
    ]))
    for aid in needed:
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is None:
            continue
        if isinstance(got, str):
            i = media_lib.mem_info(ctx.st, got)
        else:
            m = media_lib.meta_of(ctx.st, got)
            i = {
                "kind": got.kind,
                "mime": got.mime,
                "width": got.width,
                "height": got.height,
                "duration": got.duration,
                "media": m.get("media") or {},
                "name": media_lib.display_name(m, got.kind, got.id),
            }
            ctx.s.expunge(got)
        infos[aid], objs[aid] = i, got
    return infos, objs


def _video_upscale_backend(ctx: Ctx) -> str | None:
    for b in ctx.s.execute(select(Backend).where(Backend.enabled == True)).scalars():  # noqa: E712
        if media_post.video_upscaler(ctx.st, ctx.s, b.id):
            return b.id
    return None


@router.post("/projects/{pid}/export")
async def export_project(pid: str, body: ExportIn, ctx: Ctx = Depends(current)):
    """Render the multitrack timeline to a new Library MP4/WebM. Returns a task tracked via GET /api/media/edits/{id}."""
    _need(ctx)
    p = _own(ctx, pid)
    doc = _doc_of(ctx, p)
    st = ctx.st
    try:
        ff, _ = media_lib.need_ffmpeg()
        if body.format == "webm" and not has_encoder("libvpx-vp9"):
            raise MediaError(503, "no_encoder", "This server cannot write WebM files (no VP9 encoder). Export as MP4.")
        if not has_encoder("libx264") and body.format == "mp4":
            raise MediaError(503, "no_encoder", "This server cannot write MP4 files (no H.264 encoder installed).")
        infos, objs = _infos(ctx, doc)
        plan = er.plan_timeline(doc, infos, body)
    except MediaError as e:
        raise ma._fail(e) from e
    ephemeral = any(isinstance(o, str) for o in objs.values())
    if not ephemeral:
        quota = ma._val(ctx, "media.max_assets")
        if quota and media_svc.count_assets(ctx.s, ctx.user.id) >= quota:
            raise HTTPException(409, {"code": "gallery_full", "message": f"Your library holds {quota} items, the maximum. Delete some to make room."})
    mine = [t for t in media_lib.tasks(st).values() if t.user_id == ctx.user.id and t.status == "running"]
    if mine:
        raise HTTPException(429, {"code": "busy", "message": "An edit or export is already running. Wait for it to finish or cancel it."})
    if len([t for t in media_lib.tasks(st).values() if t.status == "running"]) >= 4:
        raise HTTPException(429, {"code": "busy", "message": "The server is busy editing other files. Try again in a minute."})
    upscale_bid = _video_upscale_backend(ctx) if body.enhance_2k else None
    cap = int(ma._val(ctx, "media.upload_max_mb")) * 2**20
    expires = ma._expires(ctx)
    title = (body.name or p.title or "Edited video").strip()
    t = media_lib.EditTask(id="ex_" + uuid.uuid4().hex[:20], user_id=ctx.user.id, source=pid, kind="video", mode="reencode")
    media_lib.tasks(st)[t.id] = t
    ctx.s.commit()
    task = asyncio.get_running_loop().create_task(
        _run_export(st, t, objs, plan, body, ff, title, p.id, expires, cap, ephemeral, upscale_bid)
    )
    st.__dict__.setdefault("media_edit_tasks", set()).add(task)
    task.add_done_callback(st.__dict__["media_edit_tasks"].discard)
    return media_lib.task_out(t)


async def _run_export(
    st,
    t: media_lib.EditTask,
    objs: dict,
    plan: dict,
    req: ExportIn,
    ff: str,
    title: str,
    pid: str,
    expires: float | None,
    cap: int,
    ephemeral: bool,
    upscale_bid: str | None = None,
) -> None:
    ext = "mp4" if req.format == "mp4" else "webm"
    try:
        order = list(objs)
        with media_lib.scratch(st, ephemeral) as tmp, media_lib.materialise(st, [objs[a] for a in order]) as opened:
            paths = {}
            for aid, (fh, *_r) in zip(order, opened):
                fh.close()
                paths[aid] = Path(fh.name)
            out = tmp / f"out.{ext}"
            cmd = er.build_command(ff, plan, paths, req, out, tmp_dir=tmp)
            total = max(plan["total"], 0.1)
            max_p = 0.75 if (req.enhance_2k and upscale_bid and req.format == "mp4") else 0.99

            def on_out(line: str) -> None:
                if line.startswith(("out_time_us=", "out_time_ms=")):
                    with contextlib.suppress(ValueError):
                        t.progress = max(t.progress, min(max_p, (int(line.split("=", 1)[1]) / 1e6 / total) * max_p))

            async with media_lib._sem(st):
                if t.cancel.is_set():
                    t.status = "cancelled"
                    return
                code, err = await media_lib.run(cmd, timeout=max(600, total * 30), on_out=on_out, cancel=t.cancel)
            if t.cancel.is_set():
                t.status = "cancelled"
                return
            if code != 0 or not out.exists() or out.stat().st_size == 0:
                log.warning("export failed: %s", err[-500:])
                raise MediaError(422, "export_failed", "The video could not be exported. One of the files or overlays could not be processed.")

            final_out = out
            enhanced_2k = False
            if req.enhance_2k and upscale_bid and req.format == "mp4" and max(plan["w"], plan["h"]) < 2560:
                try:
                    t.progress = max(t.progress, 0.78)
                    mult = min(2.0, 2560.0 / max(plan["w"], plan["h"]))
                    up_path = await media_post._enhance_video(st, t.id, upscale_bid, out, tmp, mult, {"available": True})
                    orig_pr = await media_post.probe_file(out)
                    tw = er._even(plan["w"] * mult)
                    th = er._even(plan["h"] * mult)
                    fitted = tmp / "out_2k.mp4"
                    await media_post.fit_file(st, up_path, out, fitted, "video", tw, th, orig_pr)
                    final_out = fitted
                    enhanced_2k = True
                    t.progress = 0.98
                except Exception as exc:  # noqa: BLE001
                    log.warning("export 2K enhancement skipped, keeping base export: %s", exc)

            if final_out.stat().st_size > cap:
                raise MediaError(413, "too_large", "The exported video is larger than this server allows. Choose a lower quality or size.")
            mime, dem = ("video/mp4", "mov,mp4,m4a,3gp,3g2,mj2") if ext == "mp4" else ("video/webm", "matroska,webm")
            pr = await media_lib.probe(final_out, media_lib.Sniffed("video", mime, dem), b"")
            thumb = tmp / "thumb.jpg"
            has_thumb = await media_lib.make_thumb(st, pr, final_out, thumb)
            name = media_lib.clean_name(f"{title}.{ext}", "video")
            first = plan["clips"][0]["asset"]
            asset = await media_lib._store(
                st,
                user_id=t.user_id,
                name=name,
                pr=pr,
                src=final_out,
                size=final_out.stat().st_size,
                thumb=thumb if has_thumb else None,
                ephemeral=ephemeral,
                expires_at=None if ephemeral else expires,
                origin="export",
                extra={
                    "parent": first,
                    "edit": {
                        "project": pid,
                        "clips": len(plan["clips"]) + len(plan.get("overlays") or []),
                        "texts": len(plan.get("texts") or []),
                        "audio_clips": len(plan.get("audio_clips") or []),
                        "size": [pr.width, pr.height],
                        "fps": plan["fps"],
                        "enhanced_2k": enhanced_2k,
                    },
                },
            )
            t.asset, t.progress, t.status = asset, 1.0, "completed"
    except MediaError as e:
        t.status, t.error = "failed", e.message
    except asyncio.CancelledError:
        t.status = "cancelled"
        raise
    except Exception:
        log.exception("export crashed")
        t.status, t.error = "failed", "The export failed unexpectedly."
