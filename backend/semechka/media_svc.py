"""Image and video generation: job lifecycle, encrypted asset storage, limits.

Design notes (all of this is enforced here, not in the interface):
- Progress is poll-driven: every status read advances the job, and an optional background pump (cfg.background)
  advances jobs nobody is watching. No state is held only in a task, so a service restart loses nothing but
  the in-memory results of no-save requests.
- Results are copied into data_dir/assets/<user_id>/<asset_id>.bin, AES-256-GCM encrypted with an id-bound
  associated-data tag, then discarded from the inference engine's own library.
- A no-save request stores no prompt, no parameters and no file. Its result is held in process memory for
  EPHEMERAL_TTL seconds so the browser can fetch it, then forgotten.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from . import adapters, media_res, media_store, services, video_duration
from .adapters import AdapterError
from .backends_svc import adapter_for
from .media_models import MediaAsset, MediaJob
from .models import Backend, Message, Model, UsageEvent, User

log = logging.getLogger("semechka.media")

MEDIA_KINDS = ("image", "video")
MAX_BYTES = {"image": 40 * 1024 * 1024, "video": 1024 * 1024 * 1024}  # saved results stream to disk, so the cap is about disk, not memory
EPHEMERAL_MAX = 200 * 1024 * 1024  # no-save results are held in memory
EPHEMERAL_TTL = 15 * 60
EPHEMERAL_CAP_BYTES = 512 * 1024 * 1024
UNREACHABLE_GIVE_UP_S = 10 * 60
MAX_FETCH_FAILURES = 5
PROMPT_MAX = 4000
SAFE_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "video/mp4": "mp4", "video/webm": "webm"}
# Experimental tools (media_extras.py): speech/music and 3D results. Additive; image/video behaviour is unchanged.
SAFE_MIME.update({"audio/wav": "wav", "audio/mpeg": "mp3", "audio/flac": "flac", "model/gltf-binary": "glb"})
MAX_BYTES.update({"audio": 200 * 1024 * 1024, "3d": 300 * 1024 * 1024, "tool": 300 * 1024 * 1024})   # "tool": a job of media_extras (per file)
OUTPUT_KINDS = ("image", "video", "audio", "3d")
ACTIVE = ("queued", "running")


# ---- availability ----------------------------------------------------------------------------------
def backend_supports_media(s) -> bool:
    for b in s.execute(select(Backend).where(Backend.enabled == True)).scalars():  # noqa: E712
        cls = adapters.REGISTRY.get(b.adapter)
        if cls is not None and cls.manifest.media:
            return True
    return False


def unavailable_reason(s, mode: str) -> str | None:
    """Why image/video cannot work at all in this deployment, or None when a media-capable backend exists."""
    if backend_supports_media(s):
        return None
    what = "images" if mode == "image" else "video"
    return (f"No connected inference backend can generate {what}. Connect a media engine that has {mode} models "
            "installed (Administration, Backends).")


# ---- parameters ------------------------------------------------------------------------------------
def clean_text(v) -> str:
    """An engine-supplied sentence, safe to show: server file paths removed, bounded length."""
    from .adapters.sarness_media import clean_error
    return clean_error(v) if v else ""


def media_info(m: Model) -> dict:
    return (m.meta or {}).get("media") or {}


def video_ref_cap(m: Model) -> int:
    """How many reference pictures a plain video model takes for reference-to-video (its ``r2v`` mode), from what the engine published: 0 = none."""
    info = media_info(m)
    if "r2v" not in (info.get("modes") or []):
        return 0
    n = (info.get("mode_pictures") or {}).get("r2v")
    if not isinstance(n, int) or isinstance(n, bool):
        n = info.get("references")
    return max(0, min(int(n), MAX_VIDEO_REFS)) if isinstance(n, int) and not isinstance(n, bool) else 0


MAX_VIDEO_REFS = 9           # MiniMax H3 Ref2VA: nine pictures (the ComfyUI node's own limit); a model may take fewer


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _round_to(v: int, mult: int) -> int:
    return max(mult, int(round(v / mult)) * mult)


def option_defaults(kind: str, m: Model, default_size: int, video_max_s: int) -> dict:
    info = media_info(m)
    d, lim = dict(info.get("defaults") or {}), info.get("limits") or {}
    if kind == "image" and default_size:
        mult, lo, hi = int(lim.get("multiple") or 8), int(lim.get("min_side") or 256), int(lim.get("max_side") or 1024)
        side = _clamp(_round_to(default_size, mult), lo, hi)
        d["width"] = d["height"] = side
    if kind == "video":
        fps = d.get("fps") or 16
        step = int(lim.get("frame_step") or 4)
        fr = d.get("frames") or 33
        while fr > 1 and fr / fps > video_max_s and fr - step >= int((lim.get("frames") or [5, 5])[0]):
            fr -= step
        d["frames"] = fr
        ds = video_duration.spec(lim, d, video_max_s) if lim.get("frames") else {"available": False}   # a profile (video editing) has no frame limits: no length to choose
        if ds["available"]:
            d["seconds"] = ds["default"]            # what the page shows: the length of the default clip, in seconds
    return d


def has_duration(m: Model) -> bool:
    """A plain video model that declares frame limits (profiles, e.g. video editing, take their length from the source video)."""
    return not profile_info(m) and bool((media_info(m).get("limits") or {}).get("frames"))


def duration_spec(m: Model, video_max_s: int) -> dict:
    """The seconds-based length facts of a video model for the page (see video_duration.spec)."""
    info = media_info(m)
    return video_duration.spec(info.get("limits") or {}, info.get("defaults") or {}, video_max_s)


class ParamError(ValueError):
    pass


def validate_params(kind: str, m: Model, body: dict, video_max_s: int) -> dict:
    info = media_info(m)
    lim, dfl = info.get("limits") or {}, info.get("defaults") or {}

    def pick(name, default=None):
        v = body.get(name)
        return default if v is None else v

    def num(name, lo, hi, integer=True):
        v = pick(name, dfl.get(name))
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ParamError(f"{name} must be a number.")
        if integer and int(v) != v:
            raise ParamError(f"{name} must be a whole number.")
        if not lo <= v <= hi:
            raise ParamError(f"{name} must be between {lo} and {hi} for this model.")
        return int(v) if integer else float(v)

    out: dict[str, Any] = {}
    res_block = _resolution_request(kind, m, body)       # quality + aspect (+ 2K): sets the size the model is asked for and what happens afterwards
    if res_block and res_block["native"]:
        ew, eh = body.get("width"), body.get("height")
        if ew is None and eh is None:
            body = {**body, "width": res_block["native"]["w"], "height": res_block["native"]["h"]}
        elif kind == "video":
            if isinstance(ew, bool) or isinstance(eh, bool) or not isinstance(ew, int) or not isinstance(eh, int):
                raise ParamError("width and height must be whole numbers.")
            res_list = [tuple(r) for r in (lim.get("resolutions") or [])]
            if res_list and (ew, eh) not in res_list:
                raise ParamError("Pick one of the resolutions this model supports.")
            if media_res._near(ew, eh, res_block["aspect"]) > media_res.ASPECT_TOL:
                raise ParamError(f"{ew}×{eh} does not match the {res_block['aspect']} aspect ratio.")
            res_block = {**res_block, "native": {"w": ew, "h": eh}}
        else:
            body = {**body, "width": res_block["native"]["w"], "height": res_block["native"]["h"]}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise ParamError("Write a prompt first.")
    if len(prompt) > PROMPT_MAX:
        raise ParamError(f"The prompt is longer than {PROMPT_MAX} characters.")
    out["prompt"] = prompt
    neg = str(body.get("negative_prompt") or "").strip()
    if neg:
        if not info.get("negative_prompt"):
            raise ParamError("This model does not use a negative prompt.")
        if len(neg) > PROMPT_MAX:
            raise ParamError(f"The negative prompt is longer than {PROMPT_MAX} characters.")
        out["negative_prompt"] = neg
    seed = pick("seed", -1)
    if isinstance(seed, bool) or not isinstance(seed, int) or not -1 <= seed <= 2**31 - 1:
        raise ParamError("seed must be -1 (random) or a whole number up to 2147483647.")
    out["seed"] = seed
    speed = body.get("speed")
    if speed is not None:
        if not isinstance(speed, str) or speed.lower() not in ("fast", "quality"):
            raise ParamError("speed must be 'fast' or 'quality'.")
        speed = speed.lower()
        if not info.get("speed_switch"):
            raise ParamError(f"{m.alias} does not have a Fast/Quality speed switch.")
        out["speed"] = speed

    raw_steps = body.get("steps")
    steps_lim = lim.get("steps")
    steps_fixed = info.get("steps_fixed")
    if kind == "video" and not steps_lim and isinstance(steps_fixed, int) and steps_fixed > 0:
        if raw_steps is not None:
            if isinstance(raw_steps, bool) or not isinstance(raw_steps, (int, float)) or int(raw_steps) != raw_steps:
                raise ParamError("steps must be a whole number.")
            if int(raw_steps) != steps_fixed:
                raise ParamError(f"{m.alias} uses a fixed {steps_fixed}-step workflow; inference steps cannot be changed.")
            out["steps"] = steps_fixed
    elif info.get("speed_switch") and steps_lim:
        q_lo, q_hi = int(steps_lim[0]), int(steps_lim[1])
        mfs = info.get("mode_fast_steps") or {}
        if body.get("references") and isinstance(mfs.get("r2v"), int):
            fast_allowed = {int(mfs["r2v"])}
        elif mfs:
            fast_allowed = {int(v) for v in mfs.values() if isinstance(v, int) and v > 0}
        elif isinstance(info.get("fast_steps"), int) and info["fast_steps"] > 0:
            fast_allowed = {int(info["fast_steps"])}
        else:
            fast_allowed = {4, 8}
        if raw_steps is not None:
            if isinstance(raw_steps, bool) or not isinstance(raw_steps, (int, float)) or int(raw_steps) != raw_steps:
                raise ParamError("steps must be a whole number.")
            iv = int(raw_steps)
            if speed == "fast":
                if iv not in fast_allowed:
                    flist = "/".join(str(x) for x in sorted(fast_allowed))
                    raise ParamError(f"{m.alias} Fast mode uses a fixed {flist}-step accelerated recipe. Switch to Quality to set {q_lo}–{q_hi} inference steps.")
            elif speed == "quality":
                if not q_lo <= iv <= q_hi:
                    raise ParamError(f"steps must be between {q_lo} and {q_hi} in Quality mode for this model.")
            else:
                if iv not in fast_allowed and not q_lo <= iv <= q_hi:
                    flist = "/".join(str(x) for x in sorted(fast_allowed))
                    raise ParamError(f"steps must be {flist} (Fast) or between {q_lo} and {q_hi} (Quality) for this model.")
            out["steps"] = iv
    else:
        s_lo, s_hi = (steps_lim or [1, 100])[:2]
        if info.get("speed_switch"):
            s_lo = min(1, s_lo)
        if raw_steps is not None or not info.get("speed_switch"):
            out["steps"] = num("steps", s_lo, s_hi)

    g_lo, g_hi = (lim.get("guidance") or [0, 20])[:2]
    out["guidance"] = num("guidance", g_lo, g_hi, integer=False)
    mult = int(lim.get("multiple") or 8)
    if kind == "image":
        lo, hi = int(lim.get("min_side") or 256), int(lim.get("max_side") or 1024)
        for k in ("width", "height"):
            out[k] = num(k, lo, hi)
            if out[k] is None or out[k] % mult:
                raise ParamError(f"{k} must be a multiple of {mult} for this model.")
        sched = body.get("scheduler")
        if sched:
            if sched not in (info.get("schedulers") or []):
                raise ParamError("This model does not offer that scheduler.")
            out["scheduler"] = sched
    else:
        res = [tuple(r) for r in (lim.get("resolutions") or [])]
        w, h = pick("width", dfl.get("width")), pick("height", dfl.get("height"))
        if res and (w, h) not in res:
            raise ParamError("Pick one of the resolutions this model supports.")
        out["width"], out["height"] = int(w), int(h)
        if body.get("seconds") is not None and body.get("frames") is None:
            # a length in SECONDS: the nearest frame count this model accepts, at its own frame rate (frames/fps win when both are sent: older clients keep working)
            try:
                plan = video_duration.to_frames(body["seconds"], lim, dfl, video_max_s, fps=body.get("fps"))
            except video_duration.DurationError as e:
                raise ParamError(str(e)) from None
            body = {**body, "frames": plan["frames"], "fps": plan["fps"]}
            out["seconds"] = plan["seconds"]
            if plan.get("exact_trim"):
                out["_target_seconds"] = plan["seconds"]
        f_lo, f_hi = (lim.get("frames") or [5, 121])[:2]
        frames = num("frames", f_lo, f_hi)
        fps_lo, fps_hi = (lim.get("fps") or [8, 30])[:2]
        fps = num("fps", fps_lo, fps_hi)
        if frames is None or fps is None:
            raise ParamError("frames and fps are required for video generation.")
        try:
            video_duration.check_frames(frames, fps, lim, dfl, video_max_s)
        except video_duration.DurationError as e:
            raise ParamError(str(e)) from None
        out["frames"], out["fps"] = frames, fps
        ofps = body.get("output_fps")
        if ofps is not None:
            if isinstance(ofps, bool) or not isinstance(ofps, (int, float)) or int(ofps) != ofps or int(ofps) not in video_duration.OUTPUT_FPS_OPTIONS:
                raise ParamError(f"output_fps must be one of {', '.join(str(x) for x in video_duration.OUTPUT_FPS_OPTIONS)}.")
            out["output_fps"] = int(ofps)
        if out.get("_target_seconds") or (out.get("output_fps") and out["output_fps"] > fps):
            if res_block is None:
                res_block = {"v": 1, "quality": None, "aspect": None, "enhance_2k": False, "plan": None, "native": {"w": out["width"], "h": out["height"]}, "stage": "generating"}
            if out.get("_target_seconds"):
                res_block["target_seconds"] = float(out["_target_seconds"])
            if out.get("output_fps"):
                res_block["output_fps"] = int(out["output_fps"])
        out.pop("_target_seconds", None)
    out = {k: v for k, v in out.items() if v is not None}
    if res_block:
        out["_res"] = res_block          # never sent to the engine: ``submit`` keeps it with the job (params.res)
    return out


def caps_for(kind: str, m: Model) -> dict:
    """What sizes this model can make, from the limits the engine published (see media_res.caps_of)."""
    info = media_info(m)
    modes = info.get("modes") or []
    edit_only = kind == "image" and bool(modes) and "txt2img" not in modes and any(x in modes for x in ("edit", "inpaint"))
    return media_res.caps_of(kind, info.get("limits") or {}, edit_only=edit_only)


def _resolution_request(kind: str, m: Model, body: dict) -> dict | None:
    """The ``res`` block for a request that asks for a quality and/or aspect ratio (the other one then takes its default: 1080p, 16:9). Every Semechka screen sends both.
    A request that names neither (older clients, scripts, Experimental with raw sizes) keeps its width/height or the model's own default and gets no block."""
    asked = body.get("quality") is not None or body.get("aspect") is not None
    if not asked:
        return None
    try:
        q, a = media_res.parse(body.get("quality"), body.get("aspect"))
    except media_res.ResError as e:
        raise ParamError(str(e)) from None
    enh = bool(body.get("enhance_2k"))
    pl = media_res.plan(kind, caps_for(kind, m), q, a, enh)
    if not pl["supported"]:
        raise ParamError(f"{m.alias}: {pl['reason']}")
    return {"v": 1, "quality": q, "aspect": a, "enhance_2k": enh, "plan": pl, "native": pl["native"], "stage": "generating"}


# ---- composite profiles (e.g. OpenJutsu) --------------------------------------------------------------------
FILE_MIMES = ("video/", "image/")


def profile_info(m: Model) -> dict | None:
    return media_info(m).get("profile")


def _operation(prof: dict, schema: dict, inputs: dict) -> str | None:
    op = inputs.get("operation") or (schema.get("operation") or {}).get("default")
    if op:
        return str(op)
    ops = (prof.get("capabilities") or {}).get("operations") or prof.get("operations") or []
    return str(ops[0]) if len(ops) == 1 else None


def _ref_cap(prof: dict, schema: dict, inputs: dict) -> int | None:
    """How many reference pictures the engine really uses for this operation (its published reference_policy), or None when it does not say."""
    pol = (prof.get("reference_policy") or {}).get(_operation(prof, schema, inputs) or "")
    v = pol.get("active_max") if isinstance(pol, dict) else None
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _op_words(prof: dict, schema: dict, inputs: dict) -> str:
    op = _operation(prof, schema, inputs) or "this"
    return "Reference to video" if op == "reference_video" else op.replace("_", " ").capitalize()


def field_name(name: str, spec: dict | None) -> str:
    """The words a person knows an engine input by: its published label without the "(operation)" hint, or the key."""
    label = str((spec or {}).get("label") or "").strip()
    label = re.sub(r"\s*\([^)]*\)\s*$", "", label).strip() or name.replace("_", " ")
    return label[:1].upper() + label[1:]


def too_long_message(name: str, spec: dict | None, n: int, limit: int) -> str:
    """"Who is replaced is 134 characters; this takes up to 120. Shorten it by 14." (the field in the engine's own words, never the bare key)."""
    return f"{field_name(name, spec)} is {n} characters; this takes up to {limit}. Shorten it by {n - limit}."


def text_limit(spec: dict | None) -> int:
    return min(int((spec or {}).get("max_length", PROMPT_MAX)), PROMPT_MAX)


def validate_profile_inputs(m: Model, inputs: dict, files: dict[str, list[tuple[str, int]]], max_bytes: int) -> dict:
    """Check a profile request against the schema THE ENGINE published for it (the engine validates again): returns the plain inputs.
    ``files`` maps an input name to [(mime, size)]. A profile that is not ready is refused with the engine's own reason."""
    prof = profile_info(m)
    if not prof:
        raise ParamError("This model is not an editing profile.")
    if not prof.get("ready"):
        raise ParamError(f"This is not ready on the server yet: {prof.get('reason') or 'unknown reason'}")
    schema = prof.get("inputs_schema") or {}
    out: dict[str, Any] = {}
    # Some profiles (OpenJutsu) have several operations and each input says which ones use it. An input that the chosen operation does not
    # use is neither required nor sent; a file given for one is refused with a plain reason (the person decides what to remove).
    op = inputs.get("operation", (schema.get("operation") or {}).get("default")) if "operation" in schema else None

    def used(spec: dict) -> bool:
        return not op or not spec.get("operations") or op in spec["operations"]

    for name, spec in schema.items():
        t = spec.get("type", "string")
        if not used(spec) and name != "operation":
            if t == "file" and files.get(name):
                raise ParamError(f"{spec.get('label') or name} are not used by the '{op}' operation. Remove them or choose another operation.")
            continue
        if t == "file":
            got = files.get(name) or []
            if spec.get("required") and not got:
                raise ParamError(f"'{name}' is required: add the file.")
            if len(got) > (int(spec.get("max_files", 9)) if spec.get("multi") else 1):
                raise ParamError(f"'{name}' takes " + (f"at most {spec.get('max_files', 9)} files." if spec.get("multi") else "one file."))
            cap = _ref_cap(prof, schema, inputs) if name == "refs" else None
            if cap is not None and len(got) > cap:
                n = len(got)
                raise ParamError(f"{field_name(name, spec)}: {_op_words(prof, schema, inputs)} uses up to {cap} picture{'s' if cap != 1 else ''}, and {n} {'is' if n == 1 else 'are'} attached. "
                                 f"Remove {n - cap} of them.")
            for mime, size in got:
                if not mime.startswith(FILE_MIMES):
                    raise ParamError(f"'{name}' must be a video or a picture (got {mime or 'unknown type'}).")
                if spec.get("kind") and not mime.startswith(spec["kind"] + "/"):
                    raise ParamError(f"'{name}' must be a {spec['kind']}.")
                if size > max_bytes:
                    raise ParamError(f"'{name}' is larger than the {max_bytes // 2**20} MB this server accepts.")
                if size == 0:
                    raise ParamError(f"'{name}' is empty.")
            continue
        v = inputs.get(name, spec.get("default"))
        if v in (None, ""):
            if spec.get("required"):
                raise ParamError(f"'{name}' is required.")
            continue
        if t == "string":
            v = str(v).strip()
            if len(v) > text_limit(spec):
                raise ParamError(too_long_message(name, spec, len(v), text_limit(spec)))
        elif t in ("int", "float"):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ParamError(f"'{name}' must be a number.")
            if t == "int" and int(v) != v:
                raise ParamError(f"'{name}' must be a whole number.")
            if ("min" in spec and v < spec["min"]) or ("max" in spec and v > spec["max"]):
                raise ParamError(f"'{name}' must be between {spec.get('min')} and {spec.get('max')}.")
            v = int(v) if t == "int" else float(v)
        elif t == "bool":
            if not isinstance(v, bool):
                raise ParamError(f"'{name}' must be on or off.")
        elif t == "json":  # structured values (a box, a list of points): sent as native JSON
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except ValueError:
                    raise ParamError(f"'{name}' must be valid JSON.") from None
            if not isinstance(v, (list, dict)) or len(json.dumps(v)) > int(spec.get("max_length", 20000)):
                raise ParamError(f"'{name}' must be a JSON list or object of reasonable size.")
        elif t == "enum" and v not in spec.get("values", []):
            raise ParamError(f"'{name}' must be one of: {', '.join(map(str, spec.get('values', [])))}.")
        out[name] = v
    unknown = set(inputs) - set(schema)
    if unknown:
        raise ParamError(f"Unknown setting: {', '.join(sorted(unknown))}.")
    return out


async def submit_profile(st, user: User, m: Model, b: Backend, inputs: dict, uploads: dict[str, list[tuple[Any, str, str]]], save: bool,
                         expires_at: float | None, *, job_id: str | None = None, origin: str | None = None,
                         sources: dict[str, list[str]] | None = None, extra_params: dict | None = None) -> str:
    """Hand source files and settings to the engine, which runs the profile as an ordinary durable job. Raises AdapterError and leaves
    nothing behind. ``uploads`` maps an input name to [(file object or bytes, mime, filename)]; ``sources`` records which library assets they came from."""
    job_id = job_id or "mj_" + uuid.uuid4().hex[:24]
    ad = adapter_for(b, st)
    spec = (profile_info(m) or {}).get("inputs_schema") or {}
    sent = dict(inputs)
    for name, items in uploads.items():
        ids = [await ad.media_upload(fo, mime, fname) for fo, mime, fname in items]
        sent[name] = ids if (spec.get(name) or {}).get("multi") else ids[0]
    if (extra_params or {}).get("res"):
        _mem_res_set(st, job_id, extra_params["res"])
    remote = await ad.media_submit_profile(m.real_id.split(":", 1)[1], sent, job_id, **({"title": origin + " " + m.real_id.split(":", 1)[1]} if origin else {}))
    # what is shown for the job: the prompt, or the main text the operation takes (first string input of the schema)
    prompt = str(inputs.get("prompt") or next((v for k, v in inputs.items() if isinstance(v, str) and v and (spec.get(k) or {}).get("type") == "string"), ""))
    with st.db.session(write=True) as s:
        s.add(MediaJob(id=job_id, user_id=user.id, kind="video", model_id=m.id, backend_id=b.id, remote_id=remote, save=save,
                       prompt_enc=st.vault.encrypt(prompt, "media") if save else None,
                       params_enc=st.vault.encrypt(json.dumps({**{k: v for k, v in inputs.items() if k != "prompt"}, **({"sources": sources} if sources else {}),
                                                        **(extra_params or {})}), "media") if save else None,
                       status="queued", progress_text="Queued", started_at=None, expires_at=expires_at if save else None))
    return job_id


# ---- storage ---------------------------------------------------------------------------------------
def assets_dir(cfg) -> Path:
    return cfg.data_dir / "assets"


def asset_path(cfg, user_id: str, asset_id: str) -> Path:
    return assets_dir(cfg) / user_id / f"{asset_id}.bin"


def _mem(st) -> dict:
    return st.__dict__.setdefault("media_mem", {})


def _locks(st) -> dict:
    return st.__dict__.setdefault("media_locks", {})


def purge_mem(st) -> None:
    now = time.time()
    mem = _mem(st)
    for k in [k for k, v in mem.items() if v["expires"] < now]:
        mem.pop(k, None)


def mem_bytes(st) -> int:
    return sum(len(v["data"]) for v in _mem(st).values())


def write_asset(st, user_id: str, asset_id: str, data: bytes) -> None:
    p = asset_path(st.cfg, user_id, asset_id)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(st.vault.encrypt_bytes(data, "asset", asset_id))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def read_asset(st, a: MediaAsset) -> bytes:
    """The whole file. Meant for pictures; large videos are streamed by range instead (media_lib.iter_asset)."""
    p = asset_path(st.cfg, a.user_id, a.id)
    if media_store.kind_of(p) == "chunked":
        return media_store.read_all(st.vault.key_for("asset"), "asset", a.id, p, a.size)
    return st.vault.decrypt_bytes(p.read_bytes(), "asset", a.id)


def remove_asset_file(st, user_id: str, asset_id: str) -> None:
    """The asset's file and everything derived from it (preview picture, filmstrips, converted copy)."""
    d = asset_path(st.cfg, user_id, asset_id).parent
    if d.is_dir():
        for f in d.glob(f"{asset_id}.*"):
            f.unlink(missing_ok=True)


# ---- serialisation ---------------------------------------------------------------------------------
def asset_out(st, a: MediaAsset) -> dict:
    return {"id": a.id, "kind": a.kind, "mime": a.mime, "size": a.size, "width": a.width, "height": a.height,
            "duration": a.duration, "seed": a.seed, "created_at": a.created_at, "expires_at": a.expires_at,
            "prompt": st.vault.decrypt(a.prompt_enc, "media") if a.prompt_enc else "",
            "params": json.loads(st.vault.decrypt(a.params_enc, "media")) if a.params_enc else {},
            "saved": True, "model_id": a.model_id}


def _queue_tech(j: MediaJob) -> dict:
    if j.status == "queued":
        return {"state": "queued", "position": j.queue_position, "note": "Waiting for the inference engine's GPU queue."}
    return {"state": j.status, "position": None, "note": "Jobs run one at a time on the inference engine's GPU."}


def display_status(st, j: MediaJob, res: dict | None = None) -> str:
    """Unified queue status: pending | generating | enhancing | interpolating | encoding | completed | failed | cancelled."""
    if j.status == "queued":
        return "pending"
    if j.status == "running":
        stage = (res or {}).get("stage")
        if stage == "interpolating":
            return "interpolating"
        if stage in ("enhancing", "encoding", "finalizing"):
            return "enhancing"
        return "generating"
    return j.status


def job_out(st, s, p, j: MediaJob, models: dict | None = None) -> dict:
    from .models import Model as M
    m = (models or {}).get(j.model_id) or s.get(M, j.model_id)
    b = s.get(Backend, j.backend_id)
    params = json.loads(st.vault.decrypt(j.params_enc, "media")) if j.params_enc else {}
    end = j.finished_at or time.time()
    elapsed = max(0.0, end - (j.started_at or j.created_at))
    assets = [asset_out(st, a) for a in s.execute(select(MediaAsset).where(MediaAsset.job_id == j.id)
                                                  .order_by(MediaAsset.created_at)).scalars()]
    for mid, v in _mem(st).items():
        if v["job_id"] == j.id and v["user_id"] == j.user_id:
            assets.append({**{k: x for k, x in v["meta"].items() if k != "res"}, "id": mid, "mime": v["mime"], "size": len(v["data"]), "saved": False,
                           "expires_at": v["expires"], "prompt": "", "params": {"res": v["meta"]["res"]} if v["meta"].get("res") else {}, "model_id": j.model_id})
    from . import media_post
    res = media_post._mem_res(st).get(j.id) or media_post.res_block(params)
    if res:
        params = {**params, "res": res}
        assets = media_post.rank_assets(assets)
    dstatus = display_status(st, j, res)
    origin_client = params.get("origin_client") or "Semechka UI"
    return {"id": j.id, "kind": j.kind, "status": j.status, "display_status": dstatus, "model_id": j.model_id, "model": m.alias if m else None,
            "prompt": st.vault.decrypt(j.prompt_enc, "media") if j.prompt_enc else "", "params": params,
            "applied": params.get("applied") if isinstance(params.get("applied"), dict) else None,
            "progress": j.progress, "progress_text": j.progress_text, "queue_position": j.queue_position,
            "queue_order": j.queue_order, "dispatched": j.remote_id is not None,
            "project_id": j.project_id, "origin": j.origin, "origin_client": origin_client,
            "batch_id": params.get("batch_id"), "depends_on_job_id": params.get("depends_on_job_id"),
            "priority": params.get("priority", 0), "retry_of": j.retry_of,
            "can_cancel": j.status in ACTIVE,
            "can_retry": j.status in ("failed", "cancelled") and bool(j.save),
            "can_reorder": j.status == "queued" and j.remote_id is None and not j.cancel_requested,
            "elapsed_s": round(elapsed, 1), "error": j.error, "save": j.save, "created_at": j.created_at,
            "started_at": j.started_at, "finished_at": j.finished_at, "assets": assets, "conversation_id": j.conversation_id,
            "stage": ((res or {}).get("stage") or ("generating" if j.status in ACTIVE else "complete")) if res else None,
            "tech": services.filter_tech(p, {
                "model_real_id": services.display_id(m.real_id) if m else None, "gen_params": params or None,
                "elapsed_s": round(elapsed, 1), "queue": _queue_tech(j), "node": b.name if b else None,
                "trace_id": j.remote_id})}


# ---- lifecycle -------------------------------------------------------------------------------------
def _finish(st, job_id: str, status: str, error: str | None = None, text: str | None = None) -> None:
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is None or j.status not in ACTIVE:
            return
        j.status, j.finished_at = status, time.time()
        j.queue_position = None
        j.error = error[:400] if error else None
        j.progress_text = text or {"completed": "Done", "failed": "Failed", "cancelled": "Cancelled"}[status]
        if status == "completed":
            j.progress = 1.0
        if j.message_id:  # a generation that lives in a conversation: the message shows the job's outcome
            msg = s.get(Message, j.message_id)
            if msg is not None:
                msg.status = {"completed": "complete", "failed": "error", "cancelled": "stopped"}[status]
        s.add(UsageEvent(user_id=j.user_id, model_id=j.model_id, kind=j.kind, tokens_source="unavailable",
                         duration_s=j.finished_at - (j.started_at or j.created_at), ephemeral=not j.save,
                         status={"completed": "complete"}.get(status, status)))
    from . import media_queue
    media_queue.kick(st)


async def upload_inputs(st, b: Backend, uploads: dict[str, list[tuple[Any, str, str]]]) -> dict[str, Any]:
    """Hand source pictures to the engine once. ``uploads`` maps an engine input name to [(file object or bytes, mime, filename)]; the result maps the name
    to the engine's file id (a list for ``extra_references``). Used for image jobs that start from a picture, a mask or more pictures (Imajutsu)."""
    ad = adapter_for(b, st)
    out: dict[str, Any] = {}
    for name, items in uploads.items():
        ids = [await ad.media_upload(fo, mime, fname) for fo, mime, fname in items]
        out[name] = ids if name == "extra_references" else ids[0]
    return out


async def submit(st, user: User, kind: str, m: Model, b: Backend, params: dict, save: bool,
                 expires_at: float | None, *, job_id: str | None = None, conversation_id: str | None = None,
                 message_id: str | None = None, origin: str | None = None, project_id: str | None = None,
                 source_id: str | None = None, references: list[str] | None = None, extra_params: dict | None = None) -> str:
    """Create the job row and hand the job to the engine. Raises AdapterError (nothing is left behind).
    `params` may carry engine-side source images (reference_image / extra_references / mask_image / start_image, as engine file ids); they are not stored
    here. ``extra_params`` is kept with the job's (encrypted) parameters and never sent to the engine (Imajutsu keeps its project snapshot there)."""
    job_id = job_id or "mj_" + uuid.uuid4().hex[:24]
    ad = adapter_for(b, st)
    real = m.real_id.split(":", 1)[1]
    raw_for_retry = dict(params)
    params = dict(params)
    res = params.pop("_res", None)
    if res:
        extra_params = {**(extra_params or {}), "res": res}
        _mem_res_set(st, job_id, res)
    if source_id:
        extra_params = {**(extra_params or {}), "source_id": source_id}
    remote = await ad.media_submit(kind, {**params, "model": real}, job_id, **({"title": f"{origin} {kind}"} if origin else {}))
    params = {k: v for k, v in params.items() if k not in ("reference_image", "start_image", "end_image", "extra_references", "mask_image", "media_attachments")}
    from . import media_queue
    req_enc = media_queue._encode_request(st, params=raw_for_retry, source_id=source_id, references=references, extra_params=extra_params) if save else None
    with st.db.session(write=True) as s:
        j = MediaJob(id=job_id, user_id=user.id, kind=kind, model_id=m.id, backend_id=b.id, remote_id=remote, save=save,
                     prompt_enc=st.vault.encrypt(params["prompt"], "media") if save else None,
                     params_enc=st.vault.encrypt(json.dumps({**{k: v for k, v in params.items() if k != "prompt"}, **(extra_params or {})}), "media")
                     if save else None, status="queued", progress_text="Queued", started_at=None,
                     expires_at=expires_at if save else None, conversation_id=conversation_id,
                     message_id=message_id, project_id=project_id, origin=origin, request_enc=req_enc)
        s.add(j)
    return job_id


def _mem_res_set(st, job_id: str, res: dict) -> None:
    st.__dict__.setdefault("media_post_res", {})[job_id] = res


def new_job_id() -> str:
    return "mj_" + uuid.uuid4().hex[:24]


def delete_for_conversation(st, s, conversation_id: str) -> list[str]:
    """Remove the jobs and result files a conversation produced (conversation deletion and retention).
    Returns the ids of jobs still running, which the caller cancels; their rows and any late result expire at once."""
    running: list[str] = []
    for j in s.execute(select(MediaJob).where(MediaJob.conversation_id == conversation_id)).scalars().all():
        for a in s.execute(select(MediaAsset).where(MediaAsset.job_id == j.id)).scalars().all():
            remove_asset_file(st, a.user_id, a.id)
            s.delete(a)
        for k in [k for k, v in _mem(st).items() if v["job_id"] == j.id]:
            _mem(st).pop(k, None)
        if j.status in ACTIVE:
            j.conversation_id = j.message_id = None
            j.prompt_enc, j.params_enc, j.expires_at = None, None, time.time()  # the sweep removes what remains
            running.append(j.id)
        else:
            s.delete(j)
    return running


async def refresh(st, job_id: str) -> None:
    """Advance one job from the engine's state. Safe to call concurrently and repeatedly."""
    lock = _locks(st).setdefault(job_id, asyncio.Lock())
    async with lock:
        with st.db.session() as s:
            j = s.get(MediaJob, job_id)
            if j is None or j.status not in ACTIVE:
                return
            if not j.remote_id:
                return             # pending in Semechka's server-side queue; media_queue.dispatch_once owns dispatch
            from . import media_post
            _r = media_post.get_res(st, j)
            if _r and _r.get("stage") in ("enhancing", "interpolating", "encoding", "finalizing"):
                return             # the engine's part is finished; media_post owns the job now
            b = s.get(Backend, j.backend_id)
            if b is None:
                _finish(st, job_id, "failed", "The inference backend was removed.")
                return
            ad = adapter_for(b, st)
            remote, kind, last_ok, user_id = j.remote_id, j.kind, j.last_ok, j.user_id
            save, model_id = j.save, j.model_id
            prompt = st.vault.decrypt(j.prompt_enc, "media") if j.prompt_enc else ""
            params_enc = j.params_enc
        try:
            r = await ad.media_status(remote)
        except AdapterError as e:
            if time.time() - last_ok > UNREACHABLE_GIVE_UP_S:
                _finish(st, job_id, "failed", f"The inference backend has not answered for {UNREACHABLE_GIVE_UP_S // 60} minutes.")
            else:
                with st.db.session(write=True) as s:
                    j = s.get(MediaJob, job_id)
                    if j:
                        j.progress_text = "Waiting for the inference backend" if e.kind == "unreachable" else str(e)[:300]
            return
        status = r["status"]
        applied = r.get("applied") if isinstance(r.get("applied"), dict) else None
        with st.db.session(write=True) as s:
            j = s.get(MediaJob, job_id)
            j.last_ok = time.time()
            j.queue_position = r.get("queue_position")
            if applied and j.save:
                cur_p = json.loads(st.vault.decrypt(j.params_enc, "media")) if j.params_enc else {}
                if not isinstance(cur_p, dict):
                    cur_p = {}
                cur_p["applied"] = applied
                if isinstance(applied.get("steps"), int) and not isinstance(applied.get("steps"), bool):
                    cur_p["steps"] = int(applied["steps"])
                if isinstance(applied.get("speed"), str) and applied["speed"]:
                    cur_p["speed"] = applied["speed"].lower()
                if isinstance(applied.get("guidance"), (int, float)) and not isinstance(applied.get("guidance"), bool):
                    cur_p["guidance"] = float(applied["guidance"])
                j.params_enc = params_enc = st.vault.encrypt(json.dumps(cur_p), "media")
            if status in ("running", "completed") and j.started_at is None:
                j.started_at = time.time()
            if status in ACTIVE:
                j.status = status
                j.progress = r["progress"] if (status == "running" and r["progress"]) else None
                j.progress_text = r["text"] or ("Queued" if status == "queued" else "Working")
        if status == "failed":
            _finish(st, job_id, "failed", r.get("error") or "The engine reported a failure.")
        elif status == "cancelled":
            _finish(st, job_id, "cancelled")
        elif status == "completed":
            await _collect(st, job_id, ad, r["outputs"], kind, user_id, model_id, save, prompt, params_enc)


async def _collect(st, job_id, ad, outputs, kind, user_id, model_id, save, prompt, params_enc) -> None:
    """Copy the engine's result files into Semechka. Saved results are streamed engine -> scratch file -> sealed chunked file (never held in
    memory, so large videos work); no-save results are held in memory for a few minutes, so they keep the smaller cap."""
    import contextlib

    from . import media_lib
    if not outputs:
        _finish(st, job_id, "failed", "The engine finished without producing a file.")
        return
    cap = MAX_BYTES[kind] if save else min(MAX_BYTES[kind], EPHEMERAL_MAX)
    with contextlib.ExitStack() as stack:
        tmp = stack.enter_context(media_lib.scratch(st, not save)) if save else None
        fetched = []
        try:
            for i, o in enumerate(outputs):
                if save:
                    dest = tmp / f"out{i}"
                    mime = await ad.media_fetch_to(o["ref"], dest, cap)
                    payload = dest
                else:
                    payload, mime = await ad.media_fetch(o["ref"], cap)
                if mime not in SAFE_MIME:
                    raise AdapterError("The engine returned a file type Semechka does not serve.", kind="bad_type")
                fetched.append((o, payload, mime))
        except AdapterError as e:
            permanent = e.kind in ("too_large", "bad_type")
            key = f"fetch_fail:{job_id}"
            cnt = st.__dict__.setdefault("media_counters", {})
            cnt[key] = cnt.get(key, 0) + 1
            if permanent or cnt[key] >= MAX_FETCH_FAILURES:
                cnt.pop(key, None)
                _finish(st, job_id, "failed", str(e))
                for o in outputs:
                    await _discard(ad, o)
            else:
                with st.db.session(write=True) as s:
                    j = s.get(MediaJob, job_id)
                    j.progress_text = "Retrieving the result"
            return
        now = time.time()
        if save:
            with st.db.session() as s:
                u = s.get(User, user_id)
                days = st.settings.value_for(s, "privacy.chat_retention_days", services.load_principal(s, u)) if u else -1
            expires = now + days * 86400 if days and days > 0 else None
            rows = []
            try:
                for o, path, mime in fetched:  # files first (slow), the write lock only for the rows (fast)
                    aid = "ma_" + uuid.uuid4().hex[:24]
                    size = await media_lib.seal_to_store(st, user_id, aid, path)
                    rows.append(MediaAsset(id=aid, user_id=user_id, job_id=job_id, kind=_asset_kind(kind, o, mime), model_id=model_id, mime=mime,
                                           size=size, width=o.get("width"), height=o.get("height"),
                                           duration=o.get("duration"), seed=o.get("seed"),
                                           prompt_enc=st.vault.encrypt(prompt, "media"), params_enc=params_enc or "",
                                           expires_at=expires))
                with st.db.session(write=True) as s:
                    s.add_all(rows)
            except BaseException:
                for r in rows:
                    remove_asset_file(st, user_id, r.id)
                raise
        else:
            purge_mem(st)
            if mem_bytes(st) + sum(len(d) for _, d, _ in fetched) > EPHEMERAL_CAP_BYTES:
                _finish(st, job_id, "failed", "Temporary storage for no-save results is full. Try again in a few minutes.")
                for o in outputs:
                    await _discard(ad, o)
                return
            for o, data, mime in fetched:
                _mem(st)["me_" + uuid.uuid4().hex[:24]] = {
                    "user_id": user_id, "job_id": job_id, "data": data, "mime": mime, "expires": now + EPHEMERAL_TTL,
                    "meta": {"kind": _asset_kind(kind, o, mime), "width": o.get("width"), "height": o.get("height"),
                             "duration": o.get("duration"), "seed": o.get("seed"), "created_at": now}}
    st.__dict__.setdefault("media_counters", {}).pop(f"fetch_fail:{job_id}", None)
    for o in outputs:  # the engine keeps no copy of the result file
        await _discard(ad, o)
    if kind in ("image", "video") and outputs:
        from . import media_post
        primary = rows[0].id if save else next(iter(k for k, v in reversed(list(_mem(st).items())) if v["job_id"] == job_id), None)
        dims = (outputs[0].get("width"), outputs[0].get("height"))
        if primary and await media_post.begin(st, job_id, kind, user_id, save, primary, dims if all(dims) else None):
            return                                        # resolution work follows; media_post finishes the job
    _finish(st, job_id, "completed")


def _asset_kind(job_kind: str, o: dict, mime: str) -> str:
    """What one stored result is. Image and video jobs keep their kind; an Experimental tool's job can deliver more than one kind of file (a 3D mesh AND its
    depth picture), so each file is filed by what the engine says it is (checked against its MIME type)."""
    if job_kind in ("image", "video"):
        return job_kind
    by_mime = "image" if mime.startswith("image/") else "audio" if mime.startswith("audio/") else "3d" if mime == "model/gltf-binary" else "video" if mime.startswith("video/") else job_kind
    return by_mime if by_mime in OUTPUT_KINDS else job_kind


async def _discard(ad, o) -> None:
    try:
        if o.get("discard_id"):
            await ad.media_discard(o["discard_id"])
    except AdapterError:
        log.warning("could not discard an engine-side result")


async def cancel(st, job_id: str) -> None:
    backend_id = None
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is None or j.status not in ACTIVE:
            return
        backend_id = j.backend_id
        j.cancel_requested = True
        remote = j.remote_id
        if not remote:
            # Pending in Semechka's server-side queue (not yet sent to engine): cancel immediately.
            j.status, j.finished_at, j.progress_text, j.queue_position = "cancelled", time.time(), "Cancelled", None
            from . import media_queue
            media_queue.recalculate_positions(s, backend_id)
            st.__dict__.get("media_ephemeral_req", {}).pop(job_id, None)
            return
        b = s.get(Backend, j.backend_id)
        ad = adapter_for(b, st) if b is not None else None
        from . import media_post
        enhancing = (media_post.get_res(st, j) or {}).get("stage") in ("enhancing", "interpolating", "encoding", "finalizing")
    if enhancing:
        return          # the original result is already stored; media_post sees the flag within seconds, stops the enhancement and keeps the original
    if ad is None:
        _finish(st, job_id, "cancelled")
        return
    await ad.media_cancel(remote)
    await refresh(st, job_id)
    from . import media_queue
    media_queue.kick(st)


async def pump(st) -> None:
    """Background: dispatch pending queued jobs and advance every active job so results are collected even when nobody is polling."""
    from . import media_post, media_queue
    while True:
        try:
            await media_queue.dispatch_once(st)
            with st.db.session() as s:
                ids = [r for r in s.execute(select(MediaJob.id).where(MediaJob.status.in_(ACTIVE), MediaJob.remote_id != None)).scalars()]  # noqa: E711
            for i in ids:
                await refresh(st, i)
            await media_post.resume_pending(st)
            await media_queue.dispatch_once(st)
        except Exception:  # noqa: BLE001
            log.exception("media pump failed")
        await media_queue.wait_tick(st, 3.0)


def sweep(st) -> dict:
    """Retention for assets, plus housekeeping for orphans, no-save leftovers and stuck jobs."""
    now = time.time()
    purge_mem(st)
    removed = orphans = 0
    with st.db.session(write=True) as s:
        for a in s.execute(select(MediaAsset).where(MediaAsset.expires_at != None, MediaAsset.expires_at < now)).scalars().all():  # noqa: E711
            remove_asset_file(st, a.user_id, a.id)
            s.delete(a)
            removed += 1
        # a saved job's prompt and parameters expire with the retention window, even if it produced nothing
        for j in s.execute(select(MediaJob).where(MediaJob.expires_at != None, MediaJob.expires_at < now,  # noqa: E711
                                                  MediaJob.status.notin_(ACTIVE))).scalars().all():
            for a in s.execute(select(MediaAsset).where(MediaAsset.job_id == j.id)).scalars().all():
                remove_asset_file(st, a.user_id, a.id)
                s.delete(a)
            s.delete(j)
            removed += 1
        # no-save job rows carry no content; drop them once their in-memory results are gone
        live_jobs = {v["job_id"] for v in _mem(st).values()}
        for j in s.execute(select(MediaJob).where(MediaJob.save == False, MediaJob.status.notin_(ACTIVE),  # noqa: E712
                                                  MediaJob.finished_at < now - EPHEMERAL_TTL)).scalars().all():
            if j.id not in live_jobs:
                s.delete(j)
        for j in s.execute(select(MediaJob).where(MediaJob.status.in_(ACTIVE), MediaJob.created_at < now - 12 * 3600)).scalars():
            j.status, j.error, j.finished_at = "failed", "The job never finished.", now
        known = {a for a in s.execute(select(MediaAsset.id)).scalars()}
        users = {u for u in s.execute(select(User.id)).scalars()}
    root = assets_dir(st.cfg)
    if root.exists():
        for udir in root.iterdir():
            if not udir.is_dir():
                continue
            for f in udir.iterdir():
                stale = f.suffix == ".tmp" and f.stat().st_mtime < now - 3600
                if stale or (f.suffix == ".bin" and f.name.split(".", 1)[0] not in known and f.stat().st_mtime < now - 3600):
                    f.unlink(missing_ok=True)
                    orphans += 1
            if udir.name not in users:
                for f in udir.iterdir():
                    f.unlink(missing_ok=True)
                    orphans += 1
                udir.rmdir()
    from . import media_lib
    orphans += media_lib.sweep_scratch(st)
    return {"expired_assets": removed, "orphan_files": orphans}


class AdmitError(Exception):
    """A generation was refused before it started: a limit, a setting or a permission. `code` and `status` are the HTTP form."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def admit(st, s, principal, user_id: str, save: bool, kind: str, n: int = 1, *, queued: bool = False) -> bool:
    """Server-side limits for ``n`` new generations at once (the Video/Image routes and Work Mode's engine tools share this one gate; Imajutsu starts up to
    four variations together and wants all of them admitted or none). Returns whether the result will be saved; raises AdmitError."""
    def val(key):
        return st.settings.value_for(s, key, principal)
    if not val(f"ui.{kind}_gen"):
        raise AdmitError(403, "disabled", f"{kind.capitalize()} generation is turned off for you by your administrator.")
    days = val("privacy.chat_retention_days")
    if not save and not (val("privacy.ephemeral_allowed") and principal.can("chat.ephemeral")):
        raise AdmitError(403, "ephemeral_forbidden", "No-save generation is not available to you.")
    if days == 0:
        save = False  # the organisation stores nothing; the result is only held briefly for download
    limit = max(val("media.max_queued_jobs"), val("media.max_concurrent_jobs")) if queued else val("media.max_concurrent_jobs")
    if count_active(s, user_id) + n > limit:
        free = max(0, limit - count_active(s, user_id))
        if queued:
            raise AdmitError(429, "queue_full", f"Your generation queue is full ({limit} pending or running jobs). Wait for one to finish or cancel one before adding more.")
        raise AdmitError(429, "busy", "You already have the maximum number of generations running. Wait for one to finish or cancel it." if n == 1 else
                         f"You can have {limit} generations queued or running at once and {free} {'is' if free == 1 else 'are'} free. Ask for {free} variation{'s' if free != 1 else ''} "
                         "or wait for a running one to finish.")
    daily = val("media.daily_generations")
    if daily and generations_today(s, user_id) + count_active(s, user_id) + n > daily:
        raise AdmitError(429, "daily_limit", f"Daily limit of {daily} generations reached.")
    cap = val("media.max_assets")
    if save and cap and count_assets(s, user_id) + n > cap:
        raise AdmitError(409, "gallery_full", f"Your gallery holds {cap} items, the maximum. Delete some to continue.")
    return save


def count_active(s, user_id: str) -> int:
    return s.execute(select(func.count()).select_from(MediaJob).where(MediaJob.user_id == user_id,
                                                                     MediaJob.status.in_(ACTIVE))).scalar() or 0


def count_assets(s, user_id: str) -> int:
    return s.execute(select(func.count()).select_from(MediaAsset).where(MediaAsset.user_id == user_id)).scalar() or 0


def generations_today(s, user_id: str) -> int:
    return s.execute(select(func.count()).select_from(UsageEvent).where(
        UsageEvent.user_id == user_id, UsageEvent.ts >= time.time() - 86400,
        UsageEvent.kind.in_(MEDIA_KINDS + ("tool",)))).scalar() or 0      # Experimental tool jobs count towards the same daily limit
