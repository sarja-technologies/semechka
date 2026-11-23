"""Video length in SECONDS, for every workflow that generates a clip from a prompt (chat media panel, media API, agent ``generate_video``).

People think in seconds; engines want frames and a frame rate, and video models only accept some frame counts (e.g. 1 more than a multiple of 4 or 8, or MiniMax H3's 17k + 5 at 24 FPS). This module is the single source of truth that turns one into the other, as pure functions (no I/O), so the page, the API and the agent tool cannot disagree:

* ``spec``      what to show for a model: the frame rate that will be used (automatic), the shortest and longest clip, the increment, exact durations on offer, and output FPS options.
* ``to_frames`` seconds -> (frames, fps, actual seconds): the exact or nearest frame count the model accepts, clamped to the model's range and to the organisation's longest-clip limit.
"""
from __future__ import annotations

import math

DEFAULT_FPS = 16
DEFAULT_STEP = 4
MAX_LISTED = 12          # up to this many valid lengths are offered as a list instead of a slider
H3_ALIGNMENT = "h3_17k_plus_5"
H3_NATIVE_FPS = 24
H3_DEFAULT_MIN_S = 4
H3_DEFAULT_MAX_S = 15
OUTPUT_FPS_OPTIONS = (24, 30, 48, 60)


class DurationError(ValueError):
    """A plain sentence for the person."""


def is_h3(limits: dict | None) -> bool:
    return (limits or {}).get("duration_alignment") == H3_ALIGNMENT


def h3_aligned_frames(seconds: float, fps: int = H3_NATIVE_FPS) -> int:
    """MiniMax H3 requires frame counts aligned to 17k + 5 at native 24 FPS, rounded UP so the delivered clip can be trimmed cleanly without altering playback speed."""
    raw = max(5, int(round(seconds * fps)))
    rem = (raw - 5) % 17
    return raw if rem == 0 else raw + (17 - rem)


def _facts(limits: dict | None, defaults: dict | None) -> tuple[int, int, int, int, int, int]:
    lim, dfl = limits or {}, defaults or {}
    f_lo, f_hi = (list(lim.get("frames") or [5, 121]) + [121])[:2]
    step = max(1, int(lim.get("frame_step") or DEFAULT_STEP))
    fps_lo, fps_hi = (list(lim.get("fps") or []) + [None, None])[:2] if lim.get("fps") else (None, None)
    fps = int(dfl.get("fps") or fps_lo or DEFAULT_FPS)
    fps_lo, fps_hi = int(fps_lo or fps), int(fps_hi or fps)
    return int(f_lo), int(f_hi), step, fps, fps_lo, fps_hi


def _h3_bounds(limits: dict | None, max_seconds: float | None = None) -> tuple[list[int], int, int]:
    lim = limits or {}
    declared = [int(round(float(x))) for x in (lim.get("durations") or []) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    if not declared:
        declared = list(range(H3_DEFAULT_MIN_S, H3_DEFAULT_MAX_S + 1))
    declared = sorted(set(declared))
    cap = float(max_seconds) if max_seconds else float(declared[-1])
    opts = [s for s in declared if s <= cap + 1e-9]
    return opts, declared[0], declared[-1]


def valid_frames(limits: dict | None, defaults: dict | None, fps: int | None = None, max_seconds: float | None = None) -> list[int]:
    """Every frame count the model accepts (1 + k*step, or 17k + 5 for H3, inside its range), cut to the organisation's longest clip at ``fps``."""
    f_lo, f_hi, step, dfps, _a, _b = _facts(limits, defaults)
    fps = fps or dfps
    if is_h3(limits):
        opts, _, _ = _h3_bounds(limits, max_seconds)
        if not opts:
            return []
        max_f = h3_aligned_frames(opts[-1], fps)
        first = f_lo if (f_lo - 5) % 17 == 0 else f_lo + (17 - (f_lo - 5) % 17)
        return list(range(first, min(f_hi, max_f) + 1, 17))
    first = f_lo if (f_lo - 1) % step == 0 else f_lo + (step - (f_lo - 1) % step)
    out = list(range(first, f_hi + 1, step))
    if max_seconds:
        out = [f for f in out if f / fps <= max_seconds + 1e-9]
    return out


def spec(limits: dict | None, defaults: dict | None, max_seconds: float | None = None) -> dict:
    """What the page shows for one model. ``options`` is a list of exact seconds when the model supports only specific lengths (declared, or few enough to list);
    otherwise null and the page uses a slider from ``min`` to ``max`` in steps of ``step``."""
    f_lo, f_hi, step, fps, fps_lo, fps_hi = _facts(limits, defaults)
    lim = limits or {}
    out_fps = [int(x) for x in (lim.get("output_fps_options") or OUTPUT_FPS_OPTIONS) if isinstance(x, (int, float)) and int(x) >= fps]
    if not out_fps:
        out_fps = list(OUTPUT_FPS_OPTIONS)
    if is_h3(limits):
        opts, model_min, model_max = _h3_bounds(limits, max_seconds)
        if not opts:
            return {"fps": fps, "fps_configurable": False, "fps_range": [fps, fps], "min": 0, "max": 0, "step": 1, "default": 0,
                    "options": None, "declared": True, "frames_min": 0, "frames_max": 0, "frame_step": 17, "available": False,
                    "duration_alignment": H3_ALIGNMENT, "output_fps_options": out_fps, "model_min": model_min, "model_max": model_max,
                    "why": f"This model's shortest clip ({model_min} s) is longer than your organisation's {max_seconds:g} s limit." if max_seconds else "No valid length."}
        d_sec = int(round(float((defaults or {}).get("seconds") or ((defaults or {}).get("frames") or 124) / fps)))
        default = min(opts, key=lambda s: abs(s - d_sec))
        return {"fps": fps, "fps_configurable": False, "fps_range": [fps, fps], "min": opts[0], "max": opts[-1], "step": 1, "default": default,
                "options": opts, "declared": True, "frames_min": h3_aligned_frames(opts[0], fps), "frames_max": h3_aligned_frames(opts[-1], fps),
                "frame_step": 17, "available": True, "why": None, "duration_alignment": H3_ALIGNMENT,
                "output_fps_options": out_fps, "model_min": model_min, "model_max": model_max, "exact_trim": True}
    declared = [float(x) for x in (lim.get("durations") or []) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    frames = valid_frames(limits, defaults, fps, max_seconds)
    if not frames:
        return {"fps": fps, "fps_configurable": fps_lo != fps_hi, "fps_range": [fps_lo, fps_hi], "min": 0, "max": 0, "step": step / fps, "default": 0, "options": None, "declared": False,
                "frames_min": 0, "frames_max": 0, "frame_step": step, "available": False, "output_fps_options": out_fps,
                "why": f"This model's shortest clip is longer than your organisation's {max_seconds:g} s limit." if max_seconds else "No valid length."}
    secs = [f / fps for f in frames]
    if declared:
        opts_f = sorted({s for s in declared if (max_seconds is None or s <= max_seconds + 1e-9)})
    elif len(frames) <= MAX_LISTED:
        opts_f = [round(s, 3) for s in secs]
    else:
        opts_f = None
    d_frames = int((defaults or {}).get("frames") or frames[0])
    d_frames = min(frames, key=lambda f: abs(f - d_frames))
    default = d_frames / fps
    if opts_f:
        default = min(opts_f, key=lambda s: abs(s - default))
    return {"fps": fps, "fps_configurable": fps_lo != fps_hi, "fps_range": [fps_lo, fps_hi], "min": round(opts_f[0] if opts_f else secs[0], 3), "max": round(opts_f[-1] if opts_f else secs[-1], 3),
            "step": round(step / fps, 4), "default": round(default, 3), "options": opts_f, "declared": bool(declared), "frames_min": frames[0], "frames_max": frames[-1], "frame_step": step,
            "available": True, "why": None, "output_fps_options": out_fps}


def to_frames(seconds: float, limits: dict | None, defaults: dict | None, max_seconds: float | None = None, fps: int | None = None) -> dict:
    """The clip the model will really make for ``seconds``: {"frames", "fps", "seconds" (actual), "requested", "adjusted" (bool)}. Raises DurationError for nonsense."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        raise DurationError("Duration must be a number of seconds greater than zero.")
    f_lo, f_hi, step, dfps, fps_lo, fps_hi = _facts(limits, defaults)
    if fps is not None:
        if isinstance(fps, bool) or int(fps) != fps or not fps_lo <= fps <= fps_hi:
            raise DurationError(f"fps must be between {fps_lo} and {fps_hi} for this model.")
        use = int(fps)
    else:
        use = dfps
    if is_h3(limits):
        opts, model_min, model_max = _h3_bounds(limits, max_seconds)
        if not opts:
            raise DurationError(f"None of this model's lengths ({model_min}–{model_max} s) fit your organisation's {max_seconds:g} s limit.")
        lo_s, hi_s = opts[0], opts[-1]
        if seconds < lo_s - 1e-9 or seconds > hi_s + 1e-9:
            if max_seconds and seconds <= model_max + 1e-9 and seconds > max_seconds + 1e-9:
                raise DurationError(f"Your organisation limits clips to {max_seconds:g} seconds (requested {seconds:g} s).")
            raise DurationError(f"MiniMax H3 supports clips from {lo_s} to {hi_s} seconds (requested {seconds:g} s).")
        snapped = float(round(seconds)) if abs(seconds - round(seconds)) < 0.01 else round(float(seconds), 2)
        aligned = h3_aligned_frames(snapped, use)
        if aligned > f_hi:
            raise DurationError(f"Requested {seconds:g} s needs {aligned} aligned frames, above this model's {f_hi}-frame limit.")
        aligned_s = round(aligned / use, 4)
        return {"frames": aligned, "fps": use, "seconds": snapped, "aligned_seconds": aligned_s,
                "requested": seconds, "adjusted": abs(snapped - seconds) > 0.05, "exact_trim": abs(aligned_s - snapped) > 0.02}
    declared = [float(x) for x in ((limits or {}).get("durations") or []) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    allowed = valid_frames(limits, defaults, use, max_seconds)
    if not allowed:
        raise DurationError("This model's shortest clip is longer than your organisation allows.")
    if declared:                                       # only specific lengths exist: snap to the nearest one that also has a valid frame count
        cands = [(abs(s - seconds), s, min(allowed, key=lambda f: abs(f / use - s))) for s in declared if max_seconds is None or s <= max_seconds + 1e-9]
        if not cands:
            raise DurationError("None of this model's lengths fit your organisation's limit.")
        _d, _s, frames = min(cands)
    else:
        frames = min(allowed, key=lambda f: (abs(f / use - seconds), f))
    actual = frames / use
    return {"frames": frames, "fps": use, "seconds": round(actual, 4), "requested": seconds, "adjusted": abs(actual - seconds) > 0.1}


def check_frames(frames: int, fps: int, limits: dict | None, defaults: dict | None, max_seconds: float | None = None) -> float:
    """Validate a frame-based request (the older API) with the same rules; returns the clip's seconds. Raises DurationError with the allowed values in the sentence."""
    f_lo, f_hi, step, _d, fps_lo, fps_hi = _facts(limits, defaults)
    if not fps_lo <= fps <= fps_hi:
        raise DurationError(f"fps must be between {fps_lo} and {fps_hi} for this model.")
    if not f_lo <= frames <= f_hi:
        raise DurationError(f"frames must be between {f_lo} and {f_hi} for this model.")
    if is_h3(limits):
        if (frames - 5) % 17:
            raise DurationError("frames must follow MiniMax H3's 17k + 5 alignment (e.g. 124, 192, 243, 294, 362).")
        if max_seconds and frames > h3_aligned_frames(max_seconds, fps):
            raise DurationError(f"Your organisation limits clips to {max_seconds:g} seconds ({frames} frames at {fps} fps exceeds that).")
        return frames / fps
    if (frames - 1) % step:
        raise DurationError(f"frames must be 1 more than a multiple of {step} for this model.")
    if max_seconds and frames / fps > max_seconds + 1e-9:
        raise DurationError(f"Your organisation limits clips to {max_seconds:g} seconds ({frames} frames at {fps} fps is {frames / fps:.1f}).")
    return frames / fps
