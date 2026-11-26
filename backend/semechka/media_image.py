"""The picture pipeline: what a request for a picture may contain, what sizes the model really makes, and which settings it supports.

A picture is made by one model at one size and stored exactly as the engine returned it. Nothing runs after generation unless the person starts it
themselves on the finished picture (Upscale, Adjust: ``imajutsu`` routes). In particular a picture request has no

* quality tier, aspect-ratio crop, "2K copy" or any other resolution step (those belong to the video pipeline, ``media_res`` / ``media_post``),
* length, frame count, frame rate, frame interpolation, prompt override or attachment roles (video only),
* sharpening, restoration, face repair or automatic enhancement of any kind.

A request that carries one of those fields is refused with a sentence that says what to do instead. It is never silently ignored, so a client that still
sends a video setting finds out at once, and a picture can never change after the model has made it.

Nothing here does I/O or reads the database: the functions take the model's published ``media`` block (``media_svc.media_info``).
"""
from __future__ import annotations

import math
from typing import Any

# Video-only fields: a picture has no length, no frame rate and no attachment roles.
VIDEO_FIELDS = ("frames", "fps", "seconds", "output_fps", "prompt_override", "media_attachments", "start_image", "end_image")
# Post-processing fields (the video pipeline's resolution stage and anything like it): never part of making a picture.
POST_FIELDS = ("quality", "aspect", "enhance_2k", "upscale", "finish", "sharpen", "restore", "enhance")

POST_MESSAGE = ("A picture is returned exactly as the model makes it, so {k} is not accepted. Choose one of the sizes the model makes (width and height). "
                "To make a finished picture larger, use Upscale on it afterwards.")
VIDEO_MESSAGE = "{k} is a video setting. A picture has no length or frame rate."


class ImageParamError(ValueError):
    """A plain sentence for the person."""


def _present(v: Any) -> bool:
    return not (v is None or v is False or v == "" or v == [] or v == {})


def reject_foreign_fields(body: dict) -> None:
    """Raise when a picture request carries a video setting or a post-processing request."""
    for k in VIDEO_FIELDS:
        if _present(body.get(k)):
            raise ImageParamError(VIDEO_MESSAGE.format(k=k))
    for k in POST_FIELDS:
        if _present(body.get(k)):
            raise ImageParamError(POST_MESSAGE.format(k=k))


# ---- sizes ---------------------------------------------------------------------------------------------------------------------------------------------
# The shapes offered for a model that takes any size inside a range. The size beside each is the real one the model is asked for.
SHAPES: tuple[tuple[str, int, int, str], ...] = (
    ("1:1", 1, 1, "Square"), ("4:3", 4, 3, "Landscape"), ("3:4", 3, 4, "Portrait"), ("3:2", 3, 2, "Photo"), ("2:3", 2, 3, "Tall photo"),
    ("16:9", 16, 9, "Wide"), ("9:16", 9, 16, "Tall"),
)
SHAPE_TOLERANCE = 0.03       # a size whose shape is within 3 % of the asked one is "that shape" (a multiple of 16 cannot always hit it exactly)


def _limits(info: dict) -> tuple[dict, dict]:
    return info.get("limits") or {}, info.get("defaults") or {}


def size_policy(info: dict) -> str:
    """How the model's size is decided: ``list`` (it makes exactly the sizes it published), ``source`` (an edit model: the size of the picture it is
    given), ``range`` (any size inside a side range, in steps of ``multiple``) or ``none`` (it published nothing: the engine's own default is used)."""
    lim, _ = _limits(info)
    res = [r for r in (lim.get("resolutions") or []) if isinstance(r, (list, tuple)) and len(r) == 2]
    sizes = [r for r in (lim.get("sizes") or []) if isinstance(r, (list, tuple)) and len(r) == 2]
    if res or (sizes and lim.get("size_policy") == "snap_to_shape"):
        return "list"
    modes = info.get("modes") or []
    edit_only = bool(modes) and "txt2img" not in modes and any(x in modes for x in ("edit", "inpaint"))
    if lim.get("size_policy") == "source_shape" or edit_only:
        return "source"
    if lim.get("min_side") or lim.get("max_side"):
        return "range"
    return "none"


def _listed(info: dict) -> list[tuple[int, int]]:
    lim, _ = _limits(info)
    raw = lim.get("resolutions") or lim.get("sizes") or []
    return sorted({(int(r[0]), int(r[1])) for r in raw if isinstance(r, (list, tuple)) and len(r) == 2})


def shape_of(w: int, h: int) -> tuple[str, str]:
    """(ratio text, name) of a size: the nearest named shape when it is within tolerance, else the reduced ratio."""
    r = w / h
    best = min(SHAPES, key=lambda s: abs(r / (s[1] / s[2]) - 1))
    if abs(r / (best[1] / best[2]) - 1) <= SHAPE_TOLERANCE:
        return best[0], best[3]
    g = math.gcd(w, h)
    return f"{w // g}:{h // g}", ""


def _fit(ratio: float, area: float, lo: int, hi: int, mult: int, max_pixels: int | None) -> tuple[int, int] | None:
    """The size of shape ``ratio`` nearest to ``area`` pixels, on the model's grid, or None when the grid cannot make that shape."""
    w0 = math.sqrt(area * ratio)
    best: tuple[float, tuple[int, int]] | None = None
    start = max(lo, (int(w0) // mult - 2) * mult)
    for w in range(start, min(hi, int(w0) + 3 * mult) + 1, mult):
        h0 = w / ratio
        for h in {(int(h0) // mult) * mult, (int(h0) // mult + 1) * mult}:
            if h < lo or h > hi or w < lo or w > hi or (max_pixels and w * h > max_pixels):
                continue
            err = abs((w / h) / ratio - 1)
            if err > SHAPE_TOLERANCE:
                continue
            score = err * 4 + abs(w * h - area) / area
            if best is None or score < best[0]:
                best = (score, (w, h))
    return best[1] if best else None


def default_size(info: dict, default_side: int | None = None) -> dict | None:
    """The size the page starts on: the model's own default, else the deployment's default picture size, else the smallest listed size."""
    lim, dfl = _limits(info)
    pol = size_policy(info)
    w, h = dfl.get("width"), dfl.get("height")
    if pol == "list":
        sizes = _listed(info)
        if w and h and (int(w), int(h)) in sizes:
            return {"w": int(w), "h": int(h)}
        return {"w": sizes[0][0], "h": sizes[0][1]} if sizes else None
    if pol == "range":
        mult, lo, hi = int(lim.get("multiple") or 8), int(lim.get("min_side") or 256), int(lim.get("max_side") or 1024)
        if not (w and h) and default_side:
            w = h = default_side
        if not (w and h):
            w = h = min(hi, 1024)
        w, h = (min(hi, max(lo, round(int(v) / mult) * mult)) for v in (w, h))
        return {"w": w, "h": h}
    return None


def size_options(info: dict, default_side: int | None = None) -> dict:
    """What the page offers for the size of a picture, computed from what the engine published. Every entry is a size the model really makes: nothing
    offered here is reached by resizing afterwards.

    -> {"policy", "sizes": [{w, h, ratio, name, tier}], "default": {w, h} | None, "free": {lo, hi, multiple, max_pixels} | None, "follows_source": bool}"""
    lim, dfl = _limits(info)
    pol = size_policy(info)
    out: dict = {"policy": pol, "sizes": [], "default": default_size(info, default_side), "free": None, "follows_source": pol == "source"}
    if pol == "list":
        for w, h in _listed(info):
            ratio, name = shape_of(w, h)
            out["sizes"].append({"w": w, "h": h, "ratio": ratio, "name": name, "tier": "standard"})
    elif pol == "range":
        mult, lo, hi = int(lim.get("multiple") or 8), int(lim.get("min_side") or 256), int(lim.get("max_side") or 1024)
        mp = int(lim["max_pixels"]) if lim.get("max_pixels") else None
        base = out["default"] or {"w": min(hi, 1024), "h": min(hi, 1024)}
        std = float(base["w"] * base["h"])
        large = min(std * 2.0, float(hi * hi), float(mp) if mp else float("inf"))
        tiers = [("standard", std)] + ([("large", large)] if large >= std * 1.4 else [])
        for tier, area in tiers:
            for ratio_text, a, b, name in SHAPES:
                fit = _fit(a / b, area, lo, hi, mult, mp)
                if fit and not any(s["w"] == fit[0] and s["h"] == fit[1] for s in out["sizes"]):
                    out["sizes"].append({"w": fit[0], "h": fit[1], "ratio": ratio_text, "name": name, "tier": tier})
        out["free"] = {"lo": lo, "hi": hi, "multiple": mult, "max_pixels": mp}
        if out["default"] and not any(s["w"] == out["default"]["w"] and s["h"] == out["default"]["h"] for s in out["sizes"]):
            ratio, name = shape_of(out["default"]["w"], out["default"]["h"])
            out["sizes"].insert(0, {"w": out["default"]["w"], "h": out["default"]["h"], "ratio": ratio, "name": name, "tier": "standard"})
    return out


def controls(info: dict) -> dict:
    """The settings this model supports, so the page shows those and no others. Seed is always there; everything else is offered only when the engine
    published it for the model."""
    lim, dfl = _limits(info)
    steps = lim.get("steps")
    guidance = lim.get("guidance")
    return {
        "negative_prompt": bool(info.get("negative_prompt")),
        "seed": True,
        "steps": [int(steps[0]), int(steps[1])] if isinstance(steps, (list, tuple)) and len(steps) >= 2 else None,
        "default_steps": dfl.get("steps"),
        "guidance": [float(guidance[0]), float(guidance[1])] if isinstance(guidance, (list, tuple)) and len(guidance) >= 2 else None,
        "default_guidance": dfl.get("guidance"),
        "speed": bool(info.get("speed_switch")),
        "schedulers": list(info.get("schedulers") or []),
        "default_scheduler": dfl.get("scheduler"),
    }


def options(info: dict, default_side: int | None = None) -> dict:
    """The ``image`` block of /api/media/options for one picture model."""
    return {"sizes": size_options(info, default_side), "controls": controls(info)}


# ---- the request -------------------------------------------------------------------------------------------------------------------------------------
def validate_params(alias: str, info: dict, body: dict) -> dict:
    """Check a request for ONE picture against the model's published limits. Returns exactly what the engine is sent (``prompt``, ``width``, ``height``,
    and the settings the model supports that were given or have a default). Raises ``ImageParamError``."""
    from .media_svc import PROMPT_MAX      # late: media_svc imports this module
    reject_foreign_fields(body)
    lim, dfl = _limits(info)

    def pick(name, default=None):
        v = body.get(name)
        return default if v is None else v

    def num(name, lo, hi, integer=True):
        v = pick(name, dfl.get(name))
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ImageParamError(f"{name} must be a number.")
        if integer and int(v) != v:
            raise ImageParamError(f"{name} must be a whole number.")
        if not lo <= v <= hi:
            raise ImageParamError(f"{name} must be between {lo} and {hi} for this model.")
        return int(v) if integer else float(v)

    out: dict[str, Any] = {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise ImageParamError("Write a prompt first.")
    if len(prompt) > PROMPT_MAX:
        raise ImageParamError(f"The prompt is longer than {PROMPT_MAX} characters.")
    out["prompt"] = prompt
    neg = str(body.get("negative_prompt") or "").strip()
    if neg:
        if not info.get("negative_prompt"):
            raise ImageParamError("This model does not use a negative prompt.")
        if len(neg) > PROMPT_MAX:
            raise ImageParamError(f"The negative prompt is longer than {PROMPT_MAX} characters.")
        out["negative_prompt"] = neg
    seed = pick("seed", -1)
    if isinstance(seed, bool) or not isinstance(seed, int) or not -1 <= seed <= 2**31 - 1:
        raise ImageParamError("seed must be -1 (random) or a whole number up to 2147483647.")
    out["seed"] = seed

    speed = body.get("speed")
    if speed is not None:
        if not isinstance(speed, str) or speed.lower() not in ("fast", "quality"):
            raise ImageParamError("speed must be 'fast' or 'quality'.")
        speed = speed.lower()
        if not info.get("speed_switch"):
            raise ImageParamError(f"{alias} does not have a Fast/Quality speed switch.")
        out["speed"] = speed

    raw_steps, steps_lim = body.get("steps"), lim.get("steps")
    if info.get("speed_switch") and steps_lim:
        q_lo, q_hi = int(steps_lim[0]), int(steps_lim[1])
        mfs = info.get("mode_fast_steps") or {}
        if mfs:
            fast_allowed = {int(v) for v in mfs.values() if isinstance(v, int) and v > 0}
        elif isinstance(info.get("fast_steps"), int) and info["fast_steps"] > 0:
            fast_allowed = {int(info["fast_steps"])}
        else:
            fast_allowed = {4, 8}
        if raw_steps is not None:
            if isinstance(raw_steps, bool) or not isinstance(raw_steps, (int, float)) or int(raw_steps) != raw_steps:
                raise ImageParamError("steps must be a whole number.")
            iv = int(raw_steps)
            flist = "/".join(str(x) for x in sorted(fast_allowed))
            if speed == "fast":
                if iv not in fast_allowed:
                    raise ImageParamError(f"{alias} Fast mode uses a fixed {flist}-step accelerated recipe. Switch to Quality to set {q_lo}–{q_hi} steps.")
            elif speed == "quality":
                if not q_lo <= iv <= q_hi:
                    raise ImageParamError(f"steps must be between {q_lo} and {q_hi} in Quality mode for this model.")
            elif iv not in fast_allowed and not q_lo <= iv <= q_hi:
                raise ImageParamError(f"steps must be {flist} (Fast) or between {q_lo} and {q_hi} (Quality) for this model.")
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
    lo, hi = int(lim.get("min_side") or 256), int(lim.get("max_side") or 1024)
    pol = size_policy(info)
    follows = pol == "source" and pick("width") is None and pick("height") is None      # an edit model keeps the shape of the picture it is given: no size is sent
    for k in () if follows else ("width", "height"):
        out[k] = num(k, lo, hi)
        if out[k] is None or out[k] % mult:
            raise ImageParamError(f"{k} must be a multiple of {mult} for this model.")
    if pol == "list":
        listed = _listed(info)
        if listed and (out["width"], out["height"]) not in listed:
            raise ImageParamError(f"{alias} makes only these sizes: " + ", ".join(f"{w}×{h}" for w, h in listed) + ".")
    mp = lim.get("max_pixels")
    if mp and not follows and out["width"] * out["height"] > int(mp):
        raise ImageParamError(f"{out['width']}×{out['height']} is more pixels than {alias} can make ({int(mp) / 1e6:.1f} megapixels at most).")

    sched = body.get("scheduler")
    if sched:
        if sched not in (info.get("schedulers") or []):
            raise ImageParamError("This model does not offer that scheduler.")
        out["scheduler"] = sched
    return {k: v for k, v in out.items() if v is not None}
