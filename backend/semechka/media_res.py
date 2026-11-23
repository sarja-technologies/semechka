"""Quality + aspect ratio for every image and video model: one table, one planner, no per-model copies.

The person chooses two things (Quality 768p | 1080p, Aspect 16:9 | 9:16 | 4:3 | 1:1) and optionally "Enhance to 2K". This module turns that into

* ``target``  the exact file size the person asked for (``TARGETS``),
* ``native``  the size the model is asked to generate at (the nearest size it really supports, from the limits the ENGINE published),
* ``scaling`` how the native result becomes the target, said plainly: ``exact`` (nothing done), ``trim`` (a sliver is cropped), ``fit`` (rounding, under 3 %), ``down``,
  ``up_plain`` (ordinary resizing, no new detail) or ``up_ai`` (AI super-resolution),
* the 2K size when "Enhance to 2K" is on.

Nothing here does I/O. ``media_post`` does the work and calls ``finish_plan`` with the REAL size of the file the engine returned, because the engine may round
a size or (edit models) follow the source picture: the plan made before the job is advice for the page, the plan made after is what is carried out.
A model that cannot make an aspect ratio near enough is refused with the reason, never silently given another shape.
"""
from __future__ import annotations

import math

QUALITIES = ("768p", "1080p", "2K")
DEFAULT_QUALITY = "1080p"
ASPECTS = {"16:9": ("Landscape", 16 / 9), "9:16": ("Portrait", 9 / 16), "4:3": ("Classic", 4 / 3), "1:1": ("Square", 1.0)}
DEFAULT_ASPECT = "16:9"

# the sizes the person gets (codec-compatible: every side even)
TARGETS: dict[tuple[str, str], tuple[int, int]] = {
    ("16:9", "768p"): (1366, 768), ("16:9", "1080p"): (1920, 1080), ("16:9", "2K"): (2560, 1440),
    ("9:16", "768p"): (768, 1366), ("9:16", "1080p"): (1080, 1920), ("9:16", "2K"): (1440, 2560),
    ("4:3", "768p"): (1024, 768), ("4:3", "1080p"): (1440, 1080), ("4:3", "2K"): (1920, 1440),
    ("1:1", "768p"): (768, 768), ("1:1", "1080p"): (1080, 1080), ("1:1", "2K"): (1440, 1440),
}
TWOK: dict[str, tuple[int, int]] = {"16:9": (2560, 1440), "9:16": (1440, 2560), "4:3": (1920, 1440), "1:1": (1440, 1440)}

ASPECT_TOL = 0.04           # a native shape within 4 % of the asked shape is "the same shape" (the engine rounds sizes to multiples of 32: H3's "4:3" is 3.6 % wide; the sliver is cropped, never stretched)
TRIM_AREA = 1.06            # native up to 6 % larger than the target in area, same shape: a sliver is trimmed, nothing is resampled in earnest
FIT_FACTOR = 1.03           # an enlargement of at most 3 % is rounding (a model that works in multiples of 16 or 32), not upscaling: called "fit", counted as native
AI_MIN_FACTOR = {"video": 1.15, "image": 1.2}    # below this the AI model adds nothing worth its time: ordinary resizing, labelled as such
MAX_AI_FACTOR = 4.0
SOURCE_SHAPE_MP = 1.0       # edit models follow the picture they are given; about this many megapixels (the engine's own choice, reported afterwards)


class ResError(ValueError):
    """A plain sentence for the person."""


def parse(quality: str | None, aspect: str | None) -> tuple[str, str]:
    q = quality or DEFAULT_QUALITY
    a = aspect or DEFAULT_ASPECT
    if q not in QUALITIES:
        raise ResError(f"Quality must be one of {', '.join(QUALITIES)}.")
    if a not in ASPECTS:
        raise ResError(f"Aspect ratio must be one of {', '.join(ASPECTS)}.")
    return q, a


def target_size(aspect: str, quality: str) -> tuple[int, int]:
    return TARGETS[(aspect, quality)]


def twok_size(aspect: str) -> tuple[int, int]:
    return TWOK[aspect]


def _ar(w: int, h: int) -> float:
    return w / h


def _near(w: int, h: int, aspect: str) -> float:
    return abs(_ar(w, h) / ASPECTS[aspect][1] - 1)


def _round_to(v: float, m: int) -> int:
    return max(m, int(round(v / m)) * m)


# ---- what a model can make ------------------------------------------------------------------------------------
def caps_of(kind: str, limits: dict | None, *, edit_only: bool = False) -> dict:
    """Normalise the limits the engine published for a model into the shape this module reads.
    ``list``  : a list of sizes (every video model; fixed-shape picture models)
    ``range`` : any size inside min/max, in steps of ``multiple`` (free-size picture models)
    ``source``: the output follows the picture it is given (edit models); the size is the engine's own."""
    lim = limits or {}
    res = [tuple(map(int, r)) for r in (lim.get("resolutions") or []) if isinstance(r, (list, tuple)) and len(r) == 2]
    if res:
        return {"mode": "list", "sizes": sorted(set(res)), "kind": kind}
    sz = [tuple(map(int, r)) for r in (lim.get("sizes") or []) if isinstance(r, (list, tuple)) and len(r) == 2]
    if sz and lim.get("size_policy") == "snap_to_shape":
        return {"mode": "list", "sizes": sorted(set(sz)), "kind": kind}
    if lim.get("size_policy") == "source_shape" or edit_only:
        return {"mode": "source", "kind": kind}
    if lim.get("min_side") or lim.get("max_side"):
        return {"mode": "range", "kind": kind, "lo": int(lim.get("min_side") or 256), "hi": int(lim.get("max_side") or 1024), "mult": int(lim.get("multiple") or 8),
                "max_pixels": int(lim["max_pixels"]) if lim.get("max_pixels") else None}
    return {"mode": "none", "kind": kind}


def usable(native: tuple[int, int], out: tuple[int, int]) -> tuple[int, int]:
    """The part of ``native`` that is left after trimming it to the shape of ``out`` (centred; nothing is stretched)."""
    nw, nh = native
    ow, oh = out
    if nw * oh > nh * ow:
        nw = int(round(nh * ow / oh))
    else:
        nh = int(round(nw * oh / ow))
    return nw, nh


def _list_native(sizes: list[tuple[int, int]], aspect: str, target: tuple[int, int]) -> tuple[int, int] | None:
    cands = [s for s in sizes if _near(*s, aspect) <= ASPECT_TOL]
    if not cands:
        return None
    tw, th = target
    cut = {s: usable(s, target) for s in cands}
    big = [s for s in cands if cut[s][0] >= tw and cut[s][1] >= th]
    if big:
        return min(big, key=lambda s: (s[0] * s[1], _near(*s, aspect)))
    return max(cands, key=lambda s: (cut[s][0] * cut[s][1], -_near(*s, aspect)))


def _range_native(c: dict, aspect: str, target: tuple[int, int]) -> tuple[int, int] | None:
    lo, hi, m = c["lo"], c["hi"], c["mult"]
    tw, th = target
    f = min(1.0, hi / max(tw, th))
    if min(tw, th) * f < lo:
        f = lo / min(tw, th)
    if c.get("max_pixels") and tw * th * f * f > c["max_pixels"]:
        f = math.sqrt(c["max_pixels"] / (tw * th))
    dw, dh = tw * f, th * f
    best = None
    for w in {max(lo, math.floor(dw / m) * m), min(hi, math.ceil(dw / m) * m)}:
        for h in {max(lo, math.floor(dh / m) * m), min(hi, math.ceil(dh / m) * m)}:
            if w < lo or h < lo or w > hi or h > hi or w % m or h % m:
                continue
            if c.get("max_pixels") and w * h > c["max_pixels"]:
                continue
            err = _near(w, h, aspect)
            if err > ASPECT_TOL:
                continue
            key = (round(err, 4), abs(w * h - dw * dh))
            if best is None or key < best[0]:
                best = (key, (w, h))
    return best[1] if best else None


def native_for(caps: dict, aspect: str, quality: str) -> tuple[int, int] | None:
    t = target_size(aspect, quality)
    if caps["mode"] == "list":
        return _list_native(caps["sizes"], aspect, t)
    if caps["mode"] == "range":
        return _range_native(caps, aspect, t)
    return None


# ---- scaling decisions --------------------------------------------------------------------------------------------
def classify(native: tuple[int, int], out: tuple[int, int], kind: str) -> tuple[str, float]:
    """How ``native`` becomes ``out``: (exact | trim | down | up_plain | up_ai, the linear factor needed to cover ``out``)."""
    ow, oh = out
    if tuple(native) == (ow, oh):
        return "exact", 1.0
    nw, nh = usable(tuple(native), out)           # what is left of the native picture once it has the shape that was asked for
    if (nw, nh) == (ow, oh):
        return "trim", 1.0
    factor = max(ow / nw, oh / nh)
    if nw >= ow and nh >= oh:
        return ("trim" if (nw * nh) <= ow * oh * TRIM_AREA else "down"), factor
    if factor <= FIT_FACTOR:
        return "fit", factor
    if factor < AI_MIN_FACTOR.get(kind, 1.2):
        return "up_plain", factor
    return "up_ai", factor


def plan(kind: str, caps: dict, quality: str | None, aspect: str | None, enhance_2k: bool = False, *, ai: bool = True, ai_name: str = "") -> dict:
    """The page's and the server's view of one choice. ``ai``: whether an AI upscaler is available for this kind (changes the wording and the method only)."""
    q, a = parse(quality, aspect)
    tgt = target_size(a, q)
    # When quality itself is "2K", the primary target IS 2K — no separate secondary enhanced_2k copy is needed.
    twok = twok_size(a) if (enhance_2k and q != "2K") else None
    out: dict = {"quality": q, "aspect": a, "enhance_2k": bool(enhance_2k and q != "2K"), "target": {"w": tgt[0], "h": tgt[1]},
                 "twok": {"w": twok[0], "h": twok[1]} if twok else None, "supported": True, "reason": None, "native": None, "scaling": None,
                 "native_output": False, "ai": False, "factor": None, "note": ""}
    if caps["mode"] == "none":
        out.update(supported=False, reason="This model does not publish the sizes it can make, so a quality and aspect ratio cannot be promised.")
        return out
    if caps["mode"] == "source":
        # an edit model: the result has the shape of the picture it is given. The page fits the picture to the asked shape first (see media_post.fit_source).
        side = math.sqrt(SOURCE_SHAPE_MP * 1_000_000 / ASPECTS[a][1])
        est = (_round_to(side * ASPECTS[a][1], 16), _round_to(side, 16))
        sc, fac = classify(est, twok or tgt, kind)
        out.update(native=None, native_estimate={"w": est[0], "h": est[1]}, scaling=sc if sc != "exact" else "up_plain", factor=round(fac, 3), ai=sc == "up_ai" and ai)
        out["note"] = (f"The model works on your picture at about {SOURCE_SHAPE_MP:g} megapixel, so the {tgt[0]}×{tgt[1]} result is made from that "
                       + ("with AI upscaling." if out["ai"] else "by resizing (no new detail)."))
        return out
    nat = native_for(caps, a, q)
    if nat is None:
        names = sorted({f"{w}×{h}" for w, h in (caps.get("sizes") or [])})
        out.update(supported=False, reason=f"This model cannot make {a} ({ASPECTS[a][0].lower()}) {'videos' if kind == 'video' else 'pictures'}"
                   + (f"; the shapes it makes are {', '.join(names[:8])}." if names else "."))
        return out
    top = twok or tgt
    sc, fac = classify(nat, top, kind)
    out.update(native={"w": nat[0], "h": nat[1]}, scaling=sc, factor=round(fac, 3), ai=sc == "up_ai" and ai)
    # does the file the person asked for (not the optional 2K one) need more than trimming?
    sc_t, _ = classify(nat, tgt, kind)
    out["native_output"] = sc_t in ("exact", "trim", "fit")
    out["note"] = describe(nat, tgt, twok, sc_t, sc, ai, ai_name)
    return out


def describe(nat, tgt, twok, sc_t: str, sc_top: str, ai: bool, ai_name: str) -> str:
    n = f"{nat[0]}×{nat[1]}"
    t = f"{tgt[0]}×{tgt[1]}"
    how_ai = ("AI upscaling" + (f" ({ai_name})" if ai_name else "")) if ai else "ordinary resizing (no new detail)"
    if twok:
        z = f"{twok[0]}×{twok[1]}"
        base = {"exact": f"Made natively at {t}", "trim": f"Made natively at {n}, trimmed to {t}", "fit": f"Made natively at {n}, adjusted to {t}"}.get(sc_t, f"Made at {n}, then {t} comes from {how_ai}")
        return f"{base}; the 2K copy ({z}) comes from {how_ai if sc_top in ('up_ai', 'up_plain') else 'the same picture, resized'}."
    return {"exact": f"Made natively at {t}.", "trim": f"Made natively at {n}, trimmed to {t} (no scaling).",
            "fit": f"Made natively at {n}, adjusted by less than 3 % to {t}.",
            "down": f"Made at {n} and scaled down to {t}.",
            "up_plain": f"Made at {n}; {t} is that picture resized slightly (no new detail).",
            "up_ai": f"Made at {n}; {t} comes from {how_ai}."}[sc_t]


def options_table(kind: str, caps: dict, *, ai: bool, ai_name: str) -> dict:
    """What the page needs for one model: every quality × aspect, with and without 2K, so it never has to compute anything itself."""
    rows: dict[str, dict] = {}
    for a in ASPECTS:
        for q in QUALITIES:
            rows[f"{a}|{q}"] = plan(kind, caps, q, a, False, ai=ai, ai_name=ai_name)
            rows[f"{a}|{q}|2k"] = plan(kind, caps, q, a, True, ai=ai, ai_name=ai_name)
    return {"plans": rows, "aspects": {a: {"label": v[0]} for a, v in ASPECTS.items()}}


# ---- the plan made AFTER generation, from the real file ------------------------------------------------------------------
def finish_plan(kind: str, actual: tuple[int, int], quality: str, aspect: str, enhance_2k: bool, *, ai_available: bool) -> dict:
    """What to do with a finished file of size ``actual``. Steps are listed in order; ``outputs`` are the files that end up in the library.
    ``ai_factor`` is how much the AI pass must enlarge the file (rounded UP to 5 %) so every output is made by shrinking, never by stretching."""
    tgt = target_size(aspect, quality)
    twok = twok_size(aspect) if (enhance_2k and quality != "2K") else None
    # the file the person asked for
    sc_t, f_t = classify(actual, tgt, kind)
    outputs = [{"variant": "final", "w": tgt[0], "h": tgt[1], "scaling": sc_t, "from": "original"}]
    top, sc_top, f_top = tgt, sc_t, f_t
    if twok:
        sc_z, f_z = classify(actual, twok, kind)
        outputs.append({"variant": "enhanced_2k", "w": twok[0], "h": twok[1], "scaling": sc_z, "from": "original"})
        top, sc_top, f_top = twok, sc_z, f_z
    ai_wanted = sc_top == "up_ai"
    use_ai = ai_wanted and ai_available and f_top <= MAX_AI_FACTOR
    mult = math.ceil(f_top * 20) / 20 if use_ai else None
    if twok and not use_ai and outputs[1]["scaling"] in ("up_ai", "up_plain"):
        outputs.pop(1)                         # a 2K copy that would only be a resized smaller file is not an enhancement: it is not made
    for o in outputs:
        if not use_ai and o["scaling"] == "up_ai":
            o["scaling"] = "up_plain"          # no AI available (or the factor is beyond it): said so, never called AI
        # a file that is only a trim or a shrink of the original is made from the original; one that must be enlarged is made from the AI result when there is one
        o["from"] = "enhanced" if use_ai and o["scaling"] in ("up_plain", "up_ai") else "original"
    # when the asked-for file is already the native one, it IS the original: no second copy
    final_is_original = outputs[0]["scaling"] == "exact"
    steps = (["enhance"] if use_ai else []) + (["finalize"] if any(not (o["scaling"] == "exact" and o["from"] == "original") for o in outputs) else [])
    return {"actual": {"w": actual[0], "h": actual[1]}, "target": {"w": tgt[0], "h": tgt[1]}, "twok": {"w": twok[0], "h": twok[1]} if twok else None,
            "outputs": outputs, "use_ai": use_ai, "ai_multiplier": mult, "ai_wanted": ai_wanted, "final_is_original": final_is_original, "steps": steps,
            "needs_work": bool(steps)}


def cover_filter(w: int, h: int) -> str:
    """ffmpeg/Lanczos filter that fills exactly w×h from a picture of (nearly) the same shape: scale to cover, then trim the sliver. Never stretches."""
    return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"


def public_spec() -> dict:
    """The fixed part of the choice, for the page: the two lists, their defaults and the sizes (the page shows them, it never computes them)."""
    return {"qualities": [{"id": q, "label": q} for q in QUALITIES], "default_quality": DEFAULT_QUALITY,
            "aspects": [{"id": a, "label": f"{a} · {v[0]}", "name": v[0]} for a, v in ASPECTS.items()], "default_aspect": DEFAULT_ASPECT,
            "targets": {f"{a}|{q}": list(t) for (a, q), t in TARGETS.items()}, "twok": {a: list(t) for a, t in TWOK.items()}}
