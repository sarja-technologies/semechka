"""Video Editor: saved projects (a timeline over the person's own Library videos) and a real ffmpeg export into a new Library item.

The editor is independent of OpenJutsu Studio: it accepts any video file the person has in their Library (uploads, results of any generator, edited
copies). A project never copies video; it names Library files by id and keeps the in/out points, order, crop, rotation and volume. Exporting
decrypts the sources into private scratch files for the seconds ffmpeg needs them, writes one playable file and stores it like any other asset
(origin ``export``). The export task is the same kind of task as a trim/crop edit, so ``/api/media/edits/{id}`` follows and cancels it."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from .. import media_lib, media_svc
from ..deps import Ctx, current
from ..media_lib import MediaError
from ..models_editor import EditorProject
from . import media_assets as ma

log = logging.getLogger("semechka.editor")
router = APIRouter(prefix="/api/editor")

MAX_CLIPS = 60
MAX_TOTAL_S = 3600.0
MIN_CLIP_S = 0.1
ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:3": (4, 3), "3:4": (3, 4), "21:9": (21, 9)}
HEIGHTS = (360, 480, 720, 1080, 1440, 2160)
CRF = {"mp4": {"draft": 28, "standard": 22, "high": 18}, "webm": {"draft": 38, "standard": 33, "high": 28}}


class Clip(BaseModel):
    id: str = Field(max_length=40)
    asset: str = Field(max_length=40)
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86400)
    volume: float = Field(default=1.0, ge=0, le=2)
    mute: bool = False
    crop: dict | None = None
    rotate: Literal[0, 90, 180, 270] = 0
    flip: bool = False
    label: str = Field(default="", max_length=120)

    @field_validator("crop")
    @classmethod
    def _crop(cls, v):
        if v is None:
            return None
        try:
            return {k: int(round(float(v[k]))) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            raise ValueError("a crop needs x, y, w and h") from None


class Canvas(BaseModel):
    aspect: Literal["source", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"] = "source"
    fit: Literal["contain", "cover", "stretch"] = "contain"
    fps: int | None = Field(default=None, ge=12, le=60)


class Doc(BaseModel):
    v: Literal[1] = 1
    clips: list[Clip] = Field(default_factory=list, max_length=MAX_CLIPS)
    canvas: Canvas = Field(default_factory=Canvas)
    volume: float = Field(default=1.0, ge=0, le=2)


class ProjectIn(BaseModel):
    title: str = Field(default="", max_length=120)
    doc: Doc = Field(default_factory=Doc)


class ProjectSave(ProjectIn):
    version: int


class ExportIn(BaseModel):
    height: Literal[360, 480, 720, 1080, 1440, 2160] = 720   # the shorter side of the picture, in pixels
    format: Literal["mp4", "webm"] = "mp4"
    quality: Literal["draft", "standard", "high"] = "standard"
    fps: int | None = Field(default=None, ge=12, le=60)
    name: str | None = Field(default=None, max_length=120)


# ---- projects ------------------------------------------------------------------------------------------------
def _own(ctx: Ctx, pid: str) -> EditorProject:
    p = ctx.s.get(EditorProject, pid)
    if p is None or p.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    return p


def _doc_of(ctx: Ctx, p: EditorProject) -> dict:
    try:
        return Doc.model_validate(json.loads(ctx.st.vault.decrypt(p.doc_enc, "media"))).model_dump() if p.doc_enc else Doc().model_dump()
    except (ValueError, TypeError):
        return Doc().model_dump()      # an unreadable document is shown as empty rather than failing the list


def _length(doc: dict) -> float:
    return round(sum(max(0.0, c["end"] - c["start"]) for c in doc["clips"]), 3)


def _out(ctx: Ctx, p: EditorProject, full: bool = True) -> dict:
    doc = _doc_of(ctx, p)
    o = {"id": p.id, "title": p.title, "version": p.version, "created_at": p.created_at, "updated_at": p.updated_at,
         "clips": len(doc["clips"]), "duration": _length(doc), "thumb": doc["clips"][0]["asset"] if doc["clips"] else None}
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
    return d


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
    """Replace the project. ``version`` must be the one last read: a stale save (another tab got there first) is refused with 409, never merged silently."""
    _need(ctx)
    p = _own(ctx, pid)
    if body.version != p.version:
        raise HTTPException(409, {"code": "conflict", "message": "This project was changed somewhere else since you opened it."})
    d = _tidy(body.doc)
    import time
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


# ---- export --------------------------------------------------------------------------------------------------
def _even(n: float) -> int:
    n = int(round(n))
    return max(2, n - n % 2)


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


def plan_inputs(doc: dict, infos: dict[str, dict], req: ExportIn) -> dict:
    """Everything ffmpeg will be told, as plain numbers: the output size and, per clip, the part, the rotation, the crop and whether it has sound.
    Raises MediaError(422) with a sentence a person can act on. Nothing here comes from text: every value is a checked number."""
    clips = doc["clips"]
    if not clips:
        raise MediaError(422, "empty", "Add at least one clip to the timeline before exporting.")
    total = 0.0
    out_clips = []
    for n, c in enumerate(clips, 1):
        info = infos.get(c["asset"])
        label = c.get("label") or f"Clip {n}"
        if info is None:
            raise MediaError(422, "asset_missing", f"{label} uses a video that is no longer in your Library. Remove the clip or add the video again.")
        dur = float(info["duration"] or 0)
        s0, e0 = float(c["start"]), float(c["end"])
        if e0 > dur + 0.05 or s0 >= e0:
            raise MediaError(422, "invalid", f"{label}: the selected part ({s0:.1f} to {e0:.1f} s) does not fit the {dur:.1f} s video. Trim it again.")
        e0 = min(e0, dur)
        w, h = int(info["width"]), int(info["height"])
        rw, rh = (h, w) if c["rotate"] in (90, 270) else (w, h)
        crop = c.get("crop")
        if crop:
            x, y, cw, ch = (crop[k] for k in ("x", "y", "w", "h"))
            x, y, cw, ch = x - x % 2, y - y % 2, cw - cw % 2, ch - ch % 2
            if cw < 16 or ch < 16 or x < 0 or y < 0 or x + cw > rw or y + ch > rh:
                raise MediaError(422, "invalid", f"{label}: the crop reaches outside the {rw} × {rh} picture.")
            if x == 0 and y == 0 and cw >= rw and ch >= rh:
                crop = None
            else:
                crop = {"x": x, "y": y, "w": cw, "h": ch}
        shown = (crop["w"], crop["h"]) if crop else (rw, rh)
        total += e0 - s0
        out_clips.append({"asset": c["asset"], "start": s0, "end": e0, "dur": e0 - s0, "volume": float(c["volume"]), "mute": bool(c["mute"]), "rotate": c["rotate"],
                          "flip": bool(c["flip"]), "crop": crop, "shown": shown, "audio": bool((info.get("media") or {}).get("audio", True)),
                          "demuxer": (info.get("media") or {}).get("demuxer") or media_lib.default_demuxer(info["mime"])})
    if total > MAX_TOTAL_S:
        raise MediaError(422, "too_long", f"The timeline is {total / 60:.0f} minutes long; the longest export is {int(MAX_TOTAL_S // 60)} minutes.")
    aspect = doc["canvas"]["aspect"]
    ar = ASPECTS[aspect][0] / ASPECTS[aspect][1] if aspect in ASPECTS else out_clips[0]["shown"][0] / out_clips[0]["shown"][1]
    short = req.height
    ow, oh = (_even(short * ar), _even(short)) if ar >= 1 else (_even(short), _even(short / ar))
    if max(ow, oh) > 4096:
        raise MediaError(422, "invalid", "That size is larger than 4096 pixels on one side. Choose a smaller export size.")
    fps = req.fps or doc["canvas"].get("fps") or 30
    return {"clips": out_clips, "w": ow, "h": oh, "fps": int(fps), "fit": doc["canvas"]["fit"], "volume": float(doc["volume"]), "total": total}


def build_command(ff: str, plan: dict, paths: dict[str, Path], req: ExportIn, out: Path) -> list[str]:
    cmd = [ff, *media_lib._IN]
    fg: list[str] = []
    W, H, F = plan["w"], plan["h"], plan["fps"]
    for i, c in enumerate(plan["clips"]):
        cmd += ["-ss", f"{c['start']:.3f}", "-t", f"{c['dur']:.3f}", "-f", c["demuxer"], "-i", f"file:{paths[c['asset']]}"]
        v = [{0: "", 90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[c["rotate"]]]
        if c["flip"]:
            v.append("hflip")
        if c["crop"]:
            k = c["crop"]
            v.append(f"crop={int(k['w'])}:{int(k['h'])}:{int(k['x'])}:{int(k['y'])}")
        if plan["fit"] == "stretch":
            v.append(f"scale={W}:{H}:flags=lanczos")
        elif plan["fit"] == "cover":
            v.append(f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H}")
        else:
            v.append(f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black")
        v += ["setsar=1", f"fps={F}", f"trim=duration={c['dur']:.3f}", "setpts=PTS-STARTPTS", "format=yuv420p"]
        fg.append(f"[{i}:v:0]{','.join(x for x in v if x)}[v{i}]")
        if c["audio"] and not c["mute"]:
            vol = f",volume={c['volume']:.3f}" if abs(c["volume"] - 1) > 1e-3 else ""
            fg.append(f"[{i}:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo{vol},apad=whole_dur={c['dur']:.3f},atrim=0:{c['dur']:.3f},asetpts=PTS-STARTPTS[a{i}]")
        else:
            fg.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{c['dur']:.3f},asetpts=PTS-STARTPTS[a{i}]")
    n = len(plan["clips"])
    fg.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    fg.append(f"[ac]volume={plan['volume']:.3f}[aout]" if abs(plan["volume"] - 1) > 1e-3 else "[ac]anull[aout]")
    q = CRF[req.format][req.quality]
    if req.format == "mp4":
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
    else:
        enc = ["-c:v", "libvpx-vp9", "-crf", str(q), "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1", "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"]
    return [*cmd, "-filter_complex", ";".join(fg), "-map", "[vc]", "-map", "[aout]", *enc, "-map_metadata", "-1", "-progress", "pipe:1", "-nostats", "-y", str(out)]


def _infos(ctx: Ctx, doc: dict) -> tuple[dict[str, dict], dict[str, object]]:
    """{asset id -> facts} and {asset id -> the owned row or in-memory id} for every distinct file the timeline uses."""
    infos: dict[str, dict] = {}
    objs: dict[str, object] = {}
    for aid in dict.fromkeys(c["asset"] for c in doc["clips"]):
        got = media_lib.owned(ctx.st, ctx.s, ctx.user.id, aid)
        if got is None:
            continue
        if isinstance(got, str):
            i = media_lib.mem_info(ctx.st, got)
        else:
            m = media_lib.meta_of(ctx.st, got)
            i = {"kind": got.kind, "mime": got.mime, "width": got.width, "height": got.height, "duration": got.duration, "media": m.get("media") or {},
                 "name": media_lib.display_name(m, got.kind, got.id)}
            ctx.s.expunge(got)
        if i["kind"] != "video":
            raise MediaError(422, "not_video", f"{i.get('name') or 'A file'} is not a video. Only videos go on the timeline.")
        infos[aid], objs[aid] = i, got
    return infos, objs


@router.post("/projects/{pid}/export")
async def export_project(pid: str, body: ExportIn, ctx: Ctx = Depends(current)):
    """Render the timeline to one new Library video. Returns a task: follow it with GET /api/media/edits/{id}."""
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
        plan = plan_inputs(doc, infos, body)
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
    cap = int(ma._val(ctx, "media.upload_max_mb")) * 2**20
    expires = ma._expires(ctx)
    title = (body.name or p.title or "Edited video").strip()
    t = media_lib.EditTask(id="ex_" + uuid.uuid4().hex[:20], user_id=ctx.user.id, source=pid, kind="video", mode="reencode")
    media_lib.tasks(st)[t.id] = t
    ctx.s.commit()
    task = asyncio.get_running_loop().create_task(_run_export(st, t, objs, plan, body, ff, title, p.id, expires, cap, ephemeral))
    st.__dict__.setdefault("media_edit_tasks", set()).add(task)
    task.add_done_callback(st.__dict__["media_edit_tasks"].discard)
    return media_lib.task_out(t)


async def _run_export(st, t: media_lib.EditTask, objs: dict, plan: dict, req: ExportIn, ff: str, title: str, pid: str, expires: float | None, cap: int, ephemeral: bool) -> None:
    ext = "mp4" if req.format == "mp4" else "webm"
    try:
        order = list(objs)
        with media_lib.scratch(st, ephemeral) as tmp, media_lib.materialise(st, [objs[a] for a in order]) as opened:
            paths = {}
            for aid, (fh, *_r) in zip(order, opened):
                fh.close()
                paths[aid] = Path(fh.name)
            out = tmp / f"out.{ext}"
            cmd = build_command(ff, plan, paths, req, out)
            total = max(plan["total"], 0.1)

            def on_out(line: str) -> None:
                if line.startswith(("out_time_us=", "out_time_ms=")):
                    with contextlib.suppress(ValueError):
                        t.progress = max(t.progress, min(0.99, int(line.split("=", 1)[1]) / 1e6 / total))

            async with media_lib._sem(st):
                if t.cancel.is_set():
                    t.status = "cancelled"
                    return
                code, err = await media_lib.run(cmd, timeout=max(600, total * 25), on_out=on_out, cancel=t.cancel)
            if t.cancel.is_set():
                t.status = "cancelled"
                return
            if code != 0 or not out.exists() or out.stat().st_size == 0:
                log.warning("export failed: %s", err[-400:])
                raise MediaError(422, "export_failed", "The video could not be exported. One of the files may use a codec this server cannot process.")
            if out.stat().st_size > cap:
                raise MediaError(413, "too_large", "The exported video is larger than this server allows. Choose a lower quality or size.")
            mime, dem = ("video/mp4", "mov,mp4,m4a,3gp,3g2,mj2") if ext == "mp4" else ("video/webm", "matroska,webm")
            pr = await media_lib.probe(out, media_lib.Sniffed("video", mime, dem), b"")
            thumb = tmp / "thumb.jpg"
            has_thumb = await media_lib.make_thumb(st, pr, out, thumb)
            name = media_lib.clean_name(f"{title}.{ext}", "video")
            first = plan["clips"][0]["asset"]
            asset = await media_lib._store(st, user_id=t.user_id, name=name, pr=pr, src=out, size=out.stat().st_size, thumb=thumb if has_thumb else None,
                                           ephemeral=ephemeral, expires_at=None if ephemeral else expires, origin="export",
                                           extra={"parent": first, "edit": {"project": pid, "clips": len(plan["clips"]), "size": [plan["w"], plan["h"]], "fps": plan["fps"]}})
            t.asset, t.progress, t.status = asset, 1.0, "completed"
    except MediaError as e:
        t.status, t.error = "failed", e.message
    except asyncio.CancelledError:
        t.status = "cancelled"
        raise
    except Exception:
        log.exception("export crashed")
        t.status, t.error = "failed", "The export failed unexpectedly."
