"""After the engine has made a picture or a video: bring it to the quality and shape the person asked for, and say honestly how.

``media_svc._collect`` stores the engine's file as the ORIGINAL asset. If the job carries a ``res`` block (quality + aspect, see ``media_res``) and the original is
not already the asked-for size, ``begin`` starts one background task here that

  1. probes the real file (ffprobe) and decides what is needed (``media_res.finish_plan``),
  2. runs ONE AI super-resolution pass when the file must be enlarged a lot (video: the engine's SeedVR2 profile; pictures: OpenSfield's upscale API), queued behind
     other enhancements and gated by the engine's own memory admission, reporting the engine's real progress,
  3. fits every output to its exact size with ffmpeg (Lanczos, scale-to-cover then trim a sliver; never stretches), keeps the original's sound, frame rate and length,
  4. validates every output with ffprobe before it is stored; an output that fails is not kept,
  5. stores the outputs next to the original (variant ``final`` / ``enhanced_2k``) and finishes the job.

The original is never replaced or removed. If the AI step fails the asked-for size is still made by ordinary resizing, labelled as such, the 2K copy is skipped, and the
reason is kept in ``res.post.error``. If everything fails the job still completes with the original and says what happened.
State lives in the job's encrypted parameters (``params.res``) so a restart resumes it; no-save jobs keep it in memory only.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from pathlib import Path

from sqlalchemy import select

from . import media_lib, media_res
from .adapters.base import AdapterError
from .media_models import MediaAsset, MediaJob

log = logging.getLogger("semechka.media_post")

VIDEO_PROFILE = "opensfield-video-upscale"
RIFE_PROFILE = "opensfield-rife-fps"
DURATION_TOL_S = 0.25            # an output's length may differ from target by at most this (a few frames)
FPS_TOL = 0.05
MAX_ATTEMPTS = 2                 # how often a restart may resume one enhancement
POLL_S = 2.0
ENHANCE_MAX_WAIT_S = 3 * 3600    # queue wait + memory wait + the work itself
VARIANT_RANK = {"final": 0, "enhanced_2k": 1, "original": 2}
POST_STAGES = ("enhancing", "interpolating", "encoding", "finalizing")


# ---- state -----------------------------------------------------------------------------------------------------------
def _tasks(st) -> dict:
    return st.__dict__.setdefault("media_post_tasks", {})


def _mem_res(st) -> dict:
    return st.__dict__.setdefault("media_post_res", {})


def _sem(st) -> asyncio.Semaphore:
    s = st.__dict__.get("media_post_sem")
    if s is None:
        s = st.__dict__["media_post_sem"] = asyncio.Semaphore(1)
    return s


def active(st, job_id: str) -> bool:
    t = _tasks(st).get(job_id)
    return bool(t and not t.done())


def any_active(st) -> bool:
    """True whenever any post-processing task (SeedVR2 upscale or RIFE interpolation) is running on this server."""
    return any(not t.done() for t in _tasks(st).values())


def res_block(params: dict | None) -> dict | None:
    r = (params or {}).get("res")
    if not isinstance(r, dict):
        return None
    if (r.get("quality") and r.get("aspect")) or r.get("output_fps") or r.get("target_seconds"):
        return r
    return None


def _load_params(st, j: MediaJob) -> dict:
    if j.params_enc:
        try:
            d = json.loads(st.vault.decrypt(j.params_enc, "media"))
            return d if isinstance(d, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def get_res(st, j: MediaJob) -> dict | None:
    """The job's resolution block (persisted for saved jobs, in memory for no-save jobs)."""
    return _mem_res(st).get(j.id) or res_block(_load_params(st, j))


def update_res(st, job_id: str, **fields) -> dict:
    """Merge fields into the job's ``res`` block (``post`` and ``outputs`` are merged one level deep)."""
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is None:
            return {}
        cur = _mem_res(st).get(job_id) or res_block(_load_params(st, j)) or {}
        for k, v in fields.items():
            if k == "post" and isinstance(v, dict):
                cur["post"] = {**(cur.get("post") or {}), **v}
            else:
                cur[k] = v
        _mem_res(st)[job_id] = cur
        if j.params_enc:
            p = _load_params(st, j)
            p["res"] = cur
            j.params_enc = st.vault.encrypt(json.dumps(p), "media")
        return cur


def stage_text(stage: str) -> str:
    return {
        "generating": "Generating",
        "enhancing": "Enhancing resolution",
        "interpolating": "Interpolating frame rate",
        "encoding": "Encoding",
        "finalizing": "Finalizing",
        "complete": "Complete",
    }.get(stage, stage)


def _set_stage(st, job_id: str, stage: str, *, progress: float | None = None, text: str | None = None, post: dict | None = None) -> None:
    update_res(st, job_id, stage=stage, **({"post": post} if post else {}))
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is not None and j.status in ("queued", "running"):
            j.status = "running"
            j.progress = progress
            j.progress_text = (text or stage_text(stage))[:300]


# ---- looking at files -----------------------------------------------------------------------------------------------------
async def probe_file(path: Path) -> dict:
    """ffprobe the real file: {w, h, duration, fps, frames, audio, acodec, vcodec}. Raises media_lib.MediaError."""
    _, fp = media_lib.need_ffmpeg()
    code, out = await media_lib._capture([fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-i", f"file:{path}"], 60)
    if code != 0:
        raise media_lib.MediaError(422, "unreadable", "The result file could not be read.")
    d = json.loads(out)
    v = next((s for s in d.get("streams") or [] if s.get("codec_type") == "video"), None)
    if v is None:
        raise media_lib.MediaError(422, "no_video", "The result has no picture.")
    a = next((s for s in d.get("streams") or [] if s.get("codec_type") == "audio"), None)
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    rot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            rot = round(float(sd["rotation"]))
    if rot % 180:
        w, h = h, w
    dur = None
    for src in (v.get("duration"), (d.get("format") or {}).get("duration")):
        with contextlib.suppress(TypeError, ValueError):
            dur = float(src)
            break
    nb = None
    with contextlib.suppress(TypeError, ValueError):
        nb = int(v.get("nb_frames"))
    return {"w": w, "h": h, "duration": dur, "fps": media_lib._fps(v.get("avg_frame_rate")) or media_lib._fps(v.get("r_frame_rate")), "frames": nb,
            "audio": a is not None, "acodec": a.get("codec_name") if a else None, "vcodec": v.get("codec_name")}


def validate(kind: str, got: dict, want: tuple[int, int], orig: dict, *, expected_fps: float | None = None, expected_duration: float | None = None) -> list[str]:
    """Problems with an output, as plain sentences (empty = fine)."""
    bad = []
    if (got["w"], got["h"]) != want:
        bad.append(f"the file is {got['w']}×{got['h']}, not {want[0]}×{want[1]}")
    if kind == "video":
        if orig.get("audio") and not got.get("audio"):
            bad.append("the sound track was lost")
        want_dur = expected_duration if expected_duration else orig.get("duration")
        if want_dur and got.get("duration") and abs(want_dur - got["duration"]) > DURATION_TOL_S:
            bad.append(f"the length is {got['duration']:.2f} s, expected {want_dur:.2f} s")
        want_fps = expected_fps if expected_fps else orig.get("fps")
        if want_fps and got.get("fps") and abs(want_fps - got["fps"]) / want_fps > FPS_TOL:
            bad.append(f"the frame rate is {got['fps']:g} FPS, expected {want_fps:g} FPS")
    return bad


async def trim_video_exact(st, src: Path, dest: Path, target_seconds: float, orig: dict, *, timeout: float = 600) -> None:
    """Trim an H3 17k+5 aligned clip cleanly to ``target_seconds`` without altering playback speed."""
    ff, _ = media_lib.need_ffmpeg()
    fps = float(orig.get("fps") or 24.0)
    target_frames = max(1, int(round(target_seconds * fps)))
    cmd = [
        ff, "-nostdin", "-v", "error", "-y", "-i", f"file:{src}",
        "-map", "0:v:0", *(["-map", "0:a:0"] if orig.get("audio") else []),
        "-frames:v", str(target_frames),
        "-c:v", "libx264", "-preset", "fast", "-crf", "12", "-pix_fmt", "yuv420p",
        "-fps_mode", "passthrough",
    ]
    if orig.get("audio"):
        cmd += ["-t", f"{target_seconds:.6f}", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", f"file:{dest}"]
    async with media_lib._sem(st):
        code, err = await media_lib.run(cmd, timeout=timeout)
    if code != 0 or not dest.exists():
        raise media_lib.MediaError(500, "trim_failed", f"Could not trim clip to {target_seconds:g}s: {err[-200:] or 'ffmpeg failed'}")


async def fit_file(st, src: Path, audio_from: Path | None, dest: Path, kind: str, w: int, h: int, orig: dict, *, target_duration: float | None = None, timeout: float = 1800) -> None:
    """Make ``dest`` exactly w×h from ``src`` (nearly the same shape): Lanczos scale-to-cover then trim the sliver. Video: H.264/AAC MP4 at the source's frame
    rate with the original's sound (copied when it is AAC and not trimmed). Picture: PNG (JPEG stays JPEG)."""
    ff, _ = media_lib.need_ffmpeg()
    vf = media_res.cover_filter(w, h)
    if kind == "image":
        jpeg = dest.suffix.lower() in (".jpg", ".jpeg")
        cmd = [ff, "-nostdin", "-v", "error", "-y", "-i", f"file:{src}", "-vf", vf, "-frames:v", "1", *(["-q:v", "1"] if jpeg else ["-compression_level", "3"]), f"file:{dest}"]
    else:
        cmd = [ff, "-nostdin", "-v", "error", "-y", "-i", f"file:{src}"]
        has_a = bool(audio_from and orig.get("audio"))
        if has_a:
            cmd += ["-i", f"file:{audio_from}"]
        cmd += ["-map", "0:v:0", *(["-map", "1:a:0"] if has_a else []), "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p",
                "-fps_mode", "passthrough", "-movflags", "+faststart"]
        if has_a:
            if target_duration:
                cmd += ["-t", f"{target_duration:.6f}", "-c:a", "aac", "-b:a", "192k", "-shortest"]
            else:
                cmd += ["-c:a", "copy" if orig.get("acodec") == "aac" else "aac", *([] if orig.get("acodec") == "aac" else ["-b:a", "192k"])]
        cmd += [f"file:{dest}"]
    async with media_lib._sem(st):
        code, err = await media_lib.run(cmd, timeout=timeout)
    if code != 0 or not dest.exists():
        raise media_lib.MediaError(500, "fit_failed", f"The file could not be brought to {w}×{h}: {err[-200:] or 'ffmpeg failed'}")


# ---- finding the upscalers ---------------------------------------------------------------------------------------------------
def video_upscaler(st, s, backend_id: str) -> dict | None:
    """The engine's SeedVR2 video profile on this backend: {profile, scale (does it take a multiplier), max_scale}, or None. Read from the catalog rows (no network)."""
    from .models import Model
    for m in s.execute(select(Model).where(Model.backend_id == backend_id)).scalars():
        prof = ((m.meta or {}).get("media") or {}).get("profile")
        if prof and prof.get("id") == VIDEO_PROFILE and prof.get("ready") and m.real_id.endswith(VIDEO_PROFILE):
            schema = prof.get("inputs_schema") or {}
            sc = schema.get("scale") or {}
            ck = schema.get("chunking") or {}
            return {"profile": VIDEO_PROFILE, "scale": bool(sc), "max_scale": float(sc.get("max") or 2.0), "chunking": bool(ck)}
    return None


def ai_for(st, s, kind: str, backend_id: str) -> dict:
    """What AI enlarging is available for pictures/videos of this backend (cheap, used for the page and to plan)."""
    if kind == "video":
        v = video_upscaler(st, s, backend_id)
        return {"available": bool(v), "name": "", "multiplier": bool(v and v["scale"]), "max_scale": v["max_scale"] if v else None}
    from . import opensfield_upscale as ou
    c = ou._CAPS.get("value") or {}
    e = ou.engine_info(c, "seedvr2") if c else None
    # unknown yet (never asked): assume it is there, the real answer comes when the work starts and the result is labelled by what really happened
    return {"available": True if not c else bool(c.get("reachable") and e and e.get("ready")), "name": "", "multiplier": True, "max_scale": media_res.MAX_AI_FACTOR}


# ---- entry from media_svc ----------------------------------------------------------------------------------------------------
async def begin(st, job_id: str, kind: str, user_id: str, save: bool, primary, dims: tuple[int, int] | None) -> bool:
    """Called by ``media_svc._collect`` once the engine's file is stored. Returns True when this module took over the job (it finishes it)."""
    with st.db.session() as s:
        j = s.get(MediaJob, job_id)
        res = get_res(st, j) if j else None
        backend_id = j.backend_id if j else None
        if not res or kind not in ("image", "video"):
            return False
        ai = ai_for(st, s, kind, backend_id)
    needs_fps = bool(kind == "video" and res.get("output_fps") and int(res["output_fps"]) > 24)
    needs_trim = bool(kind == "video" and res.get("target_seconds"))
    has_res = bool(res.get("quality") and res.get("aspect"))
    if dims and not needs_fps and not needs_trim:
        if not has_res:
            return False
        fp = media_res.finish_plan(kind, dims, res["quality"], res["aspect"], bool(res.get("enhance_2k")), ai_available=ai["available"])
        if not fp["needs_work"]:
            update_res(st, job_id, stage="complete", original_asset=primary, actual={"w": dims[0], "h": dims[1]}, outputs=[
                {"variant": "final", "asset": primary, "w": dims[0], "h": dims[1], "scaling": "exact", "method": "native", "validated": True}],
                post={"state": "none"})
            _tag_variant(st, primary, save, "final", dims, {"scaling": "exact", "method": "native"})
            return False
    first_stage = "enhancing" if has_res else ("interpolating" if needs_fps else "encoding")
    first_text = "Waiting to enhance resolution" if first_stage == "enhancing" else ("Waiting to interpolate frame rate" if first_stage == "interpolating" else "Trimming & encoding")
    update_res(st, job_id, stage=first_stage, original_asset=primary, post={"state": "queued", "attempts": 0})
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        j.status, j.progress, j.progress_text = "running", None, first_text
    launch(st, job_id)
    return True


def launch(st, job_id: str) -> None:
    if active(st, job_id):
        return
    _tasks(st)[job_id] = asyncio.create_task(_guard(st, job_id), name=f"media-post-{job_id}")


async def resume_pending(st) -> None:
    """Restart recovery (called from the pump): an enhancement that was running when the server stopped is started again, a limited number of times."""
    with st.db.session() as s:
        ids = [j.id for j in s.execute(select(MediaJob).where(MediaJob.status.in_(("queued", "running")), MediaJob.save == True)).scalars()]  # noqa: E712
    for jid in ids:
        if active(st, jid):
            continue
        with st.db.session() as s:
            j = s.get(MediaJob, jid)
            res = get_res(st, j) if j else None
        if not res or res.get("stage") not in POST_STAGES:
            continue
        attempts = int((res.get("post") or {}).get("attempts") or 0)
        if attempts >= MAX_ATTEMPTS:
            await _give_up(st, jid, "The server restarted while the resolution was being enhanced, more than once. The original result is kept.")
            continue
        update_res(st, jid, post={"attempts": attempts + 1})
        launch(st, jid)


def cancel_requested(st, job_id: str) -> bool:
    with st.db.session() as s:
        j = s.get(MediaJob, job_id)
        return bool(j and j.cancel_requested)


async def _guard(st, job_id: str) -> None:
    try:
        await _run(st, job_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("enhancement of %s failed", job_id)
        await _give_up(st, job_id, _plain_error(e))
    finally:
        _tasks(st).pop(job_id, None)


def _plain_error(e: BaseException) -> str:
    if isinstance(e, _EnhanceFailed):
        return str(e)[:300]
    if isinstance(e, (media_lib.MediaError, AdapterError)):
        return str(getattr(e, "message", None) or e)[:300]
    return "The resolution could not be enhanced because of an unexpected error. The original result is kept."


async def _give_up(st, job_id: str, why: str) -> None:
    """The enhancement cannot be completed: the job completes with the original and the reason."""
    from . import media_svc
    update_res(st, job_id, stage="complete", post={"state": "failed", "error": why[:300]})
    res = update_res(st, job_id)
    orig = res.get("original_asset")
    if orig and not res.get("outputs"):
        _tag_variant(st, orig, _is_saved(st, job_id), "original", None, {"scaling": "exact", "method": "native"})
    media_svc._finish(st, job_id, "completed", text="Done (the original is kept)")


def _is_saved(st, job_id: str) -> bool:
    with st.db.session() as s:
        j = s.get(MediaJob, job_id)
        return bool(j and j.save)


def _tag_variant(st, asset_ref: str, save: bool, variant: str, dims, extra: dict) -> None:
    """Record on the asset itself which variant it is (the page labels from this)."""
    if not asset_ref:
        return
    if not save:
        from . import media_svc
        v = media_svc._mem(st).get(asset_ref)
        if v:
            v["meta"]["res"] = {"variant": variant, **extra}
        return
    with st.db.session(write=True) as s:
        a = s.get(MediaAsset, asset_ref)
        if a is None:
            return
        try:
            p = json.loads(st.vault.decrypt(a.params_enc, "media")) if a.params_enc else {}
        except (ValueError, TypeError):
            p = {}
        r = p.get("res") if isinstance(p.get("res"), dict) else {}
        p["res"] = {"quality": r.get("quality"), "aspect": r.get("aspect"), "enhance_2k": r.get("enhance_2k"), "variant": variant,
                    "w": dims[0] if dims else a.width, "h": dims[1] if dims else a.height, **extra}
        a.params_enc = st.vault.encrypt(json.dumps(p), "media")


# ---- the work -----------------------------------------------------------------------------------------------------------------
async def _materialise(st, job: MediaJob, ref: str, save: bool, dest_dir: Path) -> Path:
    """The original result as a plain file in a scratch folder."""
    from . import media_svc
    if save:
        with st.db.session() as s:
            a = s.get(MediaAsset, ref)
            if a is None:
                raise media_lib.MediaError(404, "gone", "The original result is no longer in the library.")
            ext = media_lib.SERVE_MIME.get(a.mime, "bin")
            user_id, size, aid = a.user_id, a.size, a.id
            row = a
            dest = dest_dir / f"original.{ext}"

            def chunks():
                for c in media_lib.iter_asset(st, row, 0, size):
                    yield c
            gen = chunks()
        await asyncio.to_thread(_write_stream, gen, dest)
        return dest
    v = media_svc._mem(st).get(ref)
    if not v:
        raise media_lib.MediaError(404, "gone", "The original result expired before it could be enhanced.")
    dest = dest_dir / f"original.{media_lib.SERVE_MIME.get(v['mime'], 'bin')}"
    dest.write_bytes(v["data"])
    return dest


def _write_stream(chunks, dest: Path) -> None:
    with open(dest, "wb") as f:
        for c in chunks:
            f.write(c)


async def _run(st, job_id: str) -> None:
    from . import media_svc
    with st.db.session() as s:
        j = s.get(MediaJob, job_id)
        if j is None or j.status not in ("queued", "running"):
            return
        kind, user_id, save, backend_id, model_id = j.kind, j.user_id, j.save, j.backend_id, j.model_id
        res = get_res(st, j) or {}
        ai = ai_for(st, s, kind, backend_id)
    ref = res.get("original_asset")
    if not ref:
        await _give_up(st, job_id, "The original result could not be found.")
        return
    quality, aspect, want2k = res.get("quality"), res.get("aspect"), bool(res.get("enhance_2k"))
    output_fps = int(res["output_fps"]) if res.get("output_fps") else None
    target_seconds = float(res["target_seconds"]) if res.get("target_seconds") else None
    has_res = bool(quality and aspect)
    _set_stage(st, job_id, "enhancing" if has_res else ("interpolating" if output_fps and output_fps > 24 else "encoding"),
               text="Waiting for post-processing slot", post={"state": "queued", "started": time.time()})
    async with _sem(st):                                    # one post-processing task at a time on this server
        if cancel_requested(st, job_id):
            await _finish_cancelled(st, job_id, ref, save)
            return
        with media_lib.scratch(st, not save) as tmp:
            orig_path = await _materialise(st, None, ref, save, tmp)
            orig = await probe_file(orig_path)
            warnings: list[str] = []

            # 1. Exact duration trim (H3 17k+5 alignment -> exact requested duration without changing speed)
            work_path = orig_path
            audio_src = orig_path
            expected_duration = orig.get("duration")
            trimmed = False
            if kind == "video" and target_seconds and orig.get("duration") and orig["duration"] - target_seconds > 0.04:
                try:
                    trim_dest = tmp / "trimmed.mp4"
                    await trim_video_exact(st, orig_path, trim_dest, target_seconds, orig)
                    work_path = trim_dest
                    audio_src = trim_dest
                    expected_duration = target_seconds
                    trimmed = True
                except (media_lib.MediaError, OSError) as e:
                    warnings.append(f"Duration trim to {target_seconds:g}s failed: {_plain_error(e)}")

            # 2. Resolution plan & optional SeedVR2 AI upscaling (done at native 24 FPS before RIFE!)
            if has_res:
                fp = media_res.finish_plan(kind, (orig["w"], orig["h"]), quality, aspect, want2k, ai_available=ai["available"])
            else:
                fp = {
                    "actual": {"w": orig["w"], "h": orig["h"]},
                    "target": {"w": orig["w"], "h": orig["h"]},
                    "twok": None,
                    "outputs": [{"variant": "final", "w": orig["w"], "h": orig["h"], "scaling": "exact", "from": "original"}],
                    "use_ai": False, "ai_multiplier": None, "ai_wanted": False,
                    "final_is_original": True, "steps": [], "needs_work": False,
                }
            update_res(st, job_id, actual={"w": orig["w"], "h": orig["h"]}, finish=fp)
            enhanced: Path | None = None
            method = "native"
            if fp["use_ai"]:
                _set_stage(st, job_id, "enhancing", progress=0.0, text="Enhancing resolution", post={"state": "running", "multiplier": fp["ai_multiplier"], "method": "seedvr2"})
                try:
                    if kind == "video":
                        enhanced = await _enhance_video(st, job_id, backend_id, work_path, tmp, fp["ai_multiplier"], ai)
                    else:
                        enhanced = await _enhance_image(st, job_id, work_path, tmp, fp)
                    method = "seedvr2"
                except _Cancelled:
                    await _finish_cancelled(st, job_id, ref, save)
                    return
                except (AdapterError, media_lib.MediaError, _EnhanceFailed) as e:
                    warnings.append("AI enhancement failed: " + _plain_error(e))
                    log.warning("enhancement of %s failed: %s", job_id, e)
                    fp = media_res.finish_plan(kind, (orig["w"], orig["h"]), quality, aspect, False, ai_available=False)
                    update_res(st, job_id, finish=fp)
                    method = "lanczos"

            # 3. Automatic RIFE v4.26 arbitrary-timestamp frame interpolation when output_fps > native fps
            orig_fps = float(orig.get("fps") or 24.0)
            want_rife = bool(kind == "video" and output_fps and output_fps > orig_fps + 0.5)
            rife_method = "native"
            expected_fps = orig_fps
            interpolated_main: Path | None = None
            interpolated_orig: Path | None = None
            if want_rife:
                _set_stage(st, job_id, "interpolating", progress=0.0, text=f"Interpolating to {output_fps} FPS (RIFE)",
                           post={"state": "running", "target_fps": output_fps, "fps_method": "rife_v4.26"})
                try:
                    rife_src = enhanced if enhanced is not None else work_path
                    interpolated_main = await _interpolate_video(
                        st, job_id, backend_id, rife_src, tmp,
                        target_fps=output_fps, target_duration=target_seconds,
                    )
                    rife_method = "rife_v4.26"
                    expected_fps = float(output_fps)
                    if enhanced is None:
                        interpolated_orig = interpolated_main
                except _Cancelled:
                    await _finish_cancelled(st, job_id, ref, save)
                    return
                except (AdapterError, media_lib.MediaError, _EnhanceFailed) as e:
                    warnings.append(f"Frame interpolation to {output_fps} FPS failed: {_plain_error(e)} Original {orig_fps:g} FPS video is preserved.")
                    log.warning("RIFE interpolation of %s failed: %s", job_id, e)
                    rife_method = "failed_preserved_native"
                    expected_fps = orig_fps

            # 4. Finalize / encode + ffprobe verification
            _set_stage(st, job_id, "encoding", progress=None, text="Encoding & verifying", post={"state": "running"})
            stored: list[dict] = []
            for o in fp["outputs"]:
                use_interp = bool(interpolated_main is not None and (o["from"] == "enhanced" or enhanced is None))
                if not trimmed and not use_interp and o["scaling"] == "exact" and o["from"] == "original":
                    stored.append({"variant": o["variant"], "asset": ref, "w": o["w"], "h": o["h"], "scaling": "exact",
                                   "method": "native", "fps_method": rife_method, "output_fps": round(expected_fps, 2), "validated": True})
                    _tag_variant(st, ref, save, o["variant"], (o["w"], o["h"]),
                                 {"scaling": "exact", "method": "native", "fps_method": rife_method, "output_fps": round(expected_fps, 2)})
                    continue
                if use_interp and interpolated_main is not None:
                    src = interpolated_main
                elif o["from"] == "enhanced" and enhanced is not None:
                    src = enhanced
                else:
                    src = work_path
                ext = ".mp4" if kind == "video" else (".jpg" if orig_path.suffix.lower() in (".jpg", ".jpeg") else ".png")
                dest = tmp / f"{o['variant']}{ext}"
                how = "seedvr2" if (o["from"] == "enhanced" and enhanced is not None) else ("trim" if o["scaling"] == "trim" else ("native" if o["scaling"] == "exact" else "lanczos"))
                try:
                    # If src already has exact target w×h and is our freshly encoded RIFE/trimmed mp4, avoid double re-encode!
                    src_probe = await probe_file(src)
                    if kind == "video" and (src_probe["w"], src_probe["h"]) == (o["w"], o["h"]) and (src is interpolated_main or src is work_path and trimmed):
                        dest = src
                        got = src_probe
                    else:
                        await fit_file(st, src, audio_src, dest, kind, o["w"], o["h"], orig, target_duration=target_seconds if trimmed else None)
                        got = await probe_file(dest)
                    bad = validate(kind, got, (o["w"], o["h"]), orig, expected_fps=expected_fps if kind == "video" else None,
                                   expected_duration=expected_duration if kind == "video" else None)
                    if bad:
                        raise media_lib.MediaError(422, "invalid_output", "the " + ("2K copy" if o["variant"] == "enhanced_2k" else "result") + " failed its check: " + "; ".join(bad))
                    aid = await _store_output(st, job_id, user_id, model_id, kind, save, dest, got, o, how, res, ref,
                                              fps_method=rife_method, output_fps=got.get("fps"))
                    stored.append({"variant": o["variant"], "asset": aid, "w": o["w"], "h": o["h"], "scaling": o["scaling"], "method": how,
                                   "fps_method": rife_method, "output_fps": got.get("fps"), "validated": True,
                                   "actual_probe": {"w": got["w"], "h": got["h"], "duration": got.get("duration"), "fps": got.get("fps"), "audio": got.get("audio")}})
                except (media_lib.MediaError, OSError) as e:
                    warnings.append(_plain_error(e))
                    log.warning("output %s of %s dropped: %s", o["variant"], job_id, e)
            if want2k and quality != "2K" and not any(x["variant"] == "enhanced_2k" for x in stored) and not any("2K" in w for w in warnings):
                warnings.append("The 2K copy was not made.")
            if not stored:
                await _give_up(st, job_id, "; ".join(warnings) or "Nothing could be produced from the original.")
                return
            if not any(x["asset"] == ref for x in stored):
                _tag_variant(st, ref, save, "original", (orig["w"], orig["h"]), {"scaling": "exact", "method": "native", "fps_method": "native", "output_fps": orig.get("fps")})
            update_res(st, job_id, stage="complete", outputs=stored,
                       post={"state": "done", "method": method, "fps_method": rife_method, "output_fps": round(expected_fps, 2),
                             "target_seconds": target_seconds, "warnings": warnings, "error": warnings[0] if warnings else None,
                             "finished": time.time()})
    media_svc._finish(st, job_id, "completed")


class _Cancelled(Exception):
    pass


class _EnhanceFailed(Exception):
    pass


async def _finish_cancelled(st, job_id: str, ref: str, save: bool) -> None:
    from . import media_svc
    update_res(st, job_id, stage="complete", post={"state": "cancelled", "error": "Enhancement was cancelled; the original result is kept."})
    _tag_variant(st, ref, save, "original", None, {"scaling": "exact", "method": "native"})
    media_svc._finish(st, job_id, "completed", text="Done (enhancement cancelled)")


async def _enhance_video(st, job_id: str, backend_id: str, src: Path, tmp: Path, mult: float, ai: dict) -> Path:
    from . import media_svc
    from .models import Backend
    with st.db.session() as s:
        b = s.get(Backend, backend_id)
        if b is None:
            raise _EnhanceFailed("The media engine was removed.")
        up = video_upscaler(st, s, backend_id)
    if up is None:
        raise _EnhanceFailed("The engine has no video upscaler ready.")
    ad = media_svc.adapter_for(b, st)
    inputs: dict[str, object] = {"seed": 0}
    if up.get("chunking"):
        inputs["chunking"] = "on"
    if up["scale"]:
        inputs["scale"] = max(1.0, min(float(mult), up["max_scale"]))
    elif mult > 2.0:
        raise _EnhanceFailed("This engine's video upscaler can only enlarge twofold.")
    with open(src, "rb") as fh:
        vid = await ad.media_upload(fh, "video/mp4", "enhance-input.mp4")
    key = "post_" + job_id
    remote = await ad.media_submit_profile(VIDEO_PROFILE, {**inputs, "video": vid}, key)
    t0 = time.monotonic()
    out = None
    try:
        while True:
            if cancel_requested(st, job_id):
                with contextlib.suppress(AdapterError):
                    await ad.media_cancel(remote)
                raise _Cancelled
            r = await ad.media_status(remote)
            st_ = r["status"]
            if st_ == "queued":
                _set_stage(st, job_id, "enhancing", progress=None, text="Waiting for the GPU" + (f" (position {r['queue_position']})" if r.get("queue_position") else ""))
            elif st_ == "running":
                p = r.get("progress")
                _set_stage(st, job_id, "enhancing", progress=p, text="Enhancing resolution" + (f" {int(p * 100)}%" if p else ""), post={"state": "running", "progress": p})
            elif st_ == "completed":
                out = r["outputs"]
                break
            elif st_ in ("failed", "cancelled"):
                raise _EnhanceFailed(r.get("error") or "The engine could not enhance the video.")
            if time.monotonic() - t0 > ENHANCE_MAX_WAIT_S:
                with contextlib.suppress(AdapterError):
                    await ad.media_cancel(remote)
                raise _EnhanceFailed("The enhancement took too long and was stopped.")
            await asyncio.sleep(POLL_S)
        if not out:
            raise _EnhanceFailed("The engine finished without producing a file.")
        dest = tmp / "enhanced.mp4"
        await ad.media_fetch_to(out[-1]["ref"], dest, media_svc.MAX_BYTES["video"])
        return dest
    finally:
        for o in out or []:
            await media_svc._discard(ad, o)


async def _interpolate_video(st, job_id: str, backend_id: str, src: Path, tmp: Path, *, target_fps: int, target_duration: float | None = None) -> Path:
    """Run arbitrary-timestamp motion-compensated RIFE v4.26 frame interpolation on the Spark media engine."""
    from . import media_svc
    from .models import Backend
    with st.db.session() as s:
        b = s.get(Backend, backend_id)
        if b is None:
            raise _EnhanceFailed("The media engine was removed.")
    ad = media_svc.adapter_for(b, st)
    with open(src, "rb") as fh:
        vid = await ad.media_upload(fh, "video/mp4", "rife-input.mp4")
    inputs: dict[str, object] = {"video": vid, "target_fps": int(target_fps)}
    if target_duration is not None and target_duration > 0:
        inputs["target_duration"] = float(target_duration)
    key = f"rife_{job_id}_{target_fps}"
    remote = await ad.media_submit_profile(RIFE_PROFILE, inputs, key, title=f"rife {target_fps}fps")
    t0 = time.monotonic()
    out = None
    try:
        while True:
            if cancel_requested(st, job_id):
                with contextlib.suppress(AdapterError):
                    await ad.media_cancel(remote)
                raise _Cancelled
            r = await ad.media_status(remote)
            st_ = r["status"]
            if st_ == "queued":
                _set_stage(st, job_id, "interpolating", progress=None,
                           text=f"Waiting for GPU to interpolate to {target_fps} FPS" + (f" (position {r['queue_position']})" if r.get("queue_position") else ""))
            elif st_ == "running":
                p = r.get("progress")
                _set_stage(st, job_id, "interpolating", progress=p,
                           text=f"Interpolating to {target_fps} FPS" + (f" ({int(p * 100)}%)" if p else ""),
                           post={"state": "running", "progress": p, "target_fps": target_fps, "fps_method": "rife_v4.26"})
            elif st_ == "completed":
                out = r["outputs"]
                break
            elif st_ in ("failed", "cancelled"):
                raise _EnhanceFailed(r.get("error") or f"RIFE interpolation to {target_fps} FPS failed.")
            if time.monotonic() - t0 > ENHANCE_MAX_WAIT_S:
                with contextlib.suppress(AdapterError):
                    await ad.media_cancel(remote)
                raise _EnhanceFailed("Frame interpolation took too long and was stopped.")
            await asyncio.sleep(POLL_S)
        if not out:
            raise _EnhanceFailed("Frame interpolation finished without producing a file.")
        dest = tmp / f"rife_{target_fps}fps.mp4"
        await ad.media_fetch_to(out[-1]["ref"], dest, media_svc.MAX_BYTES["video"])
        return dest
    finally:
        for o in out or []:
            await media_svc._discard(ad, o)


async def _enhance_image(st, job_id: str, src: Path, tmp: Path, fp: dict) -> Path:
    from . import opensfield_upscale as ou
    top = fp["twok"] or fp["target"]
    caps = await ou.capabilities()
    eng = ou.engine_info(caps, "seedvr2")
    if not caps.get("configured") or not caps.get("reachable") or not eng or not eng.get("ready"):
        log.info("picture upscaler unavailable: %s", caps.get("reason"))
        raise _EnhanceFailed("AI upscaling is not available on this server right now.")
    data = src.read_bytes()
    big = top["w"] * top["h"] > 24_000_000
    fmt = "JPEG" if (src.suffix.lower() in (".jpg", ".jpeg") or big) else "PNG"
    last = {"p": 0.0}

    def prog(p: float, _ph: str) -> None:
        last["p"] = p
        _set_stage(st, job_id, "enhancing", progress=min(0.97, p), text=f"Enhancing resolution {int(min(0.97, p) * 100)}%", post={"progress": p})
    try:
        body, _res = await ou.upscale(data, src.name, "seedvr2", top["w"], top["h"], fmt, on_progress=prog, cancelled=lambda: cancel_requested(st, job_id))
    except asyncio.CancelledError:
        raise _Cancelled from None
    except ou.UpscaleUnavailable as e:
        raise _EnhanceFailed(str(e)) from e
    dest = tmp / ("enhanced.jpg" if fmt == "JPEG" else "enhanced.png")
    dest.write_bytes(body)
    return dest


async def _store_output(st, job_id: str, user_id: str, model_id: str, kind: str, save: bool, path: Path, got: dict, o: dict, how: str, res: dict, ref: str, *, fps_method: str | None = None, output_fps: float | None = None) -> str:
    """Put one validated output next to the original (same job, same retention)."""
    from . import media_svc
    mime = "video/mp4" if kind == "video" else ("image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png")
    meta = {"variant": o["variant"], "quality": res.get("quality"), "aspect": res.get("aspect"), "enhance_2k": bool(res.get("enhance_2k")), "w": o["w"], "h": o["h"],
            "scaling": o["scaling"], "method": how, "from": {"w": res.get("actual", {}).get("w"), "h": res.get("actual", {}).get("h")},
            **({"fps_method": fps_method} if fps_method else {}),
            **({"output_fps": round(float(output_fps), 2)} if output_fps else {})}
    if not save:
        data = path.read_bytes()
        mid = "me_" + uuid.uuid4().hex[:24]
        media_svc._mem(st)[mid] = {"user_id": user_id, "job_id": job_id, "data": data, "mime": mime, "expires": time.time() + media_svc.EPHEMERAL_TTL,
                                   "meta": {"kind": kind, "width": got["w"], "height": got["h"], "duration": got.get("duration"), "seed": None, "created_at": time.time(), "res": meta}}
        return mid
    with st.db.session() as s:
        j = s.get(MediaJob, job_id)
        base = _load_params(st, j) if j else {}
        prompt_enc = j.prompt_enc if j else None
        orig = s.get(MediaAsset, ref)
        expires = orig.expires_at if orig else None
        seed = orig.seed if orig else None
    base.pop("res", None)
    base["res"] = meta
    aid = media_lib.new_asset_id()
    size = await media_lib.seal_to_store(st, user_id, aid, path)
    try:
        with st.db.session(write=True) as s:
            s.add(MediaAsset(id=aid, user_id=user_id, job_id=job_id, kind=kind, model_id=model_id, mime=mime, size=size, width=got["w"], height=got["h"],
                             duration=got.get("duration") if kind == "video" else None, seed=seed, prompt_enc=prompt_enc or "",
                             params_enc=st.vault.encrypt(json.dumps(base), "media"), expires_at=expires))
    except BaseException:
        media_lib.remove_files(st, user_id, aid)
        raise
    return aid


def rank_assets(assets: list[dict]) -> list[dict]:
    """Order the assets of one job for display: the file that was asked for first, the 2K copy next, the original last. Jobs without a ``res`` keep their order."""
    def key(a: dict):
        v = ((a.get("params") or {}).get("res") or {}).get("variant")
        return VARIANT_RANK.get(v, 0)
    return sorted(assets, key=key) if any(((a.get("params") or {}).get("res") or {}).get("variant") for a in assets) else assets


# ---- a picture the person gives the model (reference / first frame) -------------------------------------------------------------
SOURCE_SAME_SHAPE = 0.012        # a source this close to the asked shape is used as it is
SOURCE_MAX_CROP = 0.30           # up to this much of the picture may be trimmed away to reach the asked shape; beyond it the picture is kept whole and extended instead


async def fit_source(st, data: bytes, mime: str, aspect: str, canvas: dict | None = None) -> tuple[bytes, str, dict]:
    """Bring a source picture to the shape that was asked for BEFORE the model sees it, so the model's result has that shape without the composition being
    stretched. A small difference is trimmed (centred). A large one (more than 30 % would be lost) keeps the whole picture and extends the canvas with a blurred
    copy of the picture's own edges. -> (bytes, mime, what was done). Never stretches. Falls back to the picture as it is, with ``mode: "unchanged"``, if ffmpeg fails."""
    ar = media_res.ASPECTS[aspect][1]
    ff, _ = media_lib.need_ffmpeg()
    jpeg = mime == "image/jpeg"
    with media_lib.scratch(st) as tmp:
        src = tmp / ("src.jpg" if jpeg else "src.png" if mime == "image/png" else "src.webp" if mime == "image/webp" else "src.img")
        src.write_bytes(data)
        try:
            pr = await probe_file(src)
        except media_lib.MediaError:
            return data, mime, {"mode": "unchanged"}
        sw, sh = pr["w"], pr["h"]
        sa = sw / sh
        info = {"from": {"w": sw, "h": sh}, "aspect": aspect}
        if abs(sa / ar - 1) <= SOURCE_SAME_SHAPE:
            return data, mime, {**info, "mode": "unchanged"}
        lost = (1 - ar / sa) if sa > ar else (1 - sa / ar)
        out = tmp / ("out.jpg" if jpeg else "out.png")
        if lost <= SOURCE_MAX_CROP:
            cw, ch = (int(sh * ar) // 2 * 2, sh // 2 * 2) if sa > ar else (sw // 2 * 2, int(sw / ar) // 2 * 2)
            vf, info["mode"], info["to"] = f"crop={cw}:{ch}", "crop", {"w": cw, "h": ch}
            info["lost"] = round(lost, 3)
        else:
            cw, ch = (sw, int(round(sw / ar)) // 2 * 2) if sa > ar else (int(round(sh * ar)) // 2 * 2, sh)
            k = min(1.0, 2048 / max(cw, ch))                   # the canvas never needs to be larger than the models work at
            cw, ch = int(cw * k) // 2 * 2, int(ch * k) // 2 * 2
            vf = (f"split[a][b];[a]scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch},gblur=sigma=40[bg];"
                  f"[b]scale={cw}:{ch}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
            info["mode"], info["to"] = "pad", {"w": cw, "h": ch}
        cmd = [ff, "-nostdin", "-v", "error", "-y", "-i", f"file:{src}", "-filter_complex" if info["mode"] == "pad" else "-vf", vf, "-frames:v", "1", *(["-q:v", "1"] if jpeg else []), f"file:{out}"]
        code, err = await media_lib.run(cmd, timeout=120)
        if code != 0 or not out.exists():
            log.warning("could not fit the source picture: %s", err[-200:])
            return data, mime, {**info, "mode": "unchanged", "error": "could not be fitted"}
        return out.read_bytes(), ("image/jpeg" if jpeg else "image/png"), info
