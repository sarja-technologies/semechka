"""Real FFmpeg multitrack timeline planner & filtergraph builder for Video Studio.

Supports:
- Visual Track 0 (main sequence of video AND image clips with trim/duration, crop, rotate, flip, scale, position, volume/mute)
- Real clip-to-clip transitions via FFmpeg xfade + acrossfade (cut, crossfade, fadeblack, wipeleft, wiperight, slideleft, slideright)
- Visual Track 1+ overlays (PiP / B-roll images and videos at arbitrary timeline timestamps with scale, position, opacity)
- Animated Text & Title overlays via drawtext + real installed TrueType/OpenType fonts (font family, weight, size, color, backdrop, alignment, position, entrance/exit animations)
- Multitrack Audio clips (trim, timeline position via adelay, volume, mute, fade-in, fade-out, mixed with main audio via amix)
- Single source of truth for timeline duration math matching web/src/lib/editor/timeline.ts.
"""
from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

from . import media_lib
from .media_lib import MediaError

MAX_TOTAL_S = 3600.0
MIN_CLIP_S = 0.1
ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:3": (4, 3), "3:4": (3, 4), "21:9": (21, 9)}
CRF = {"mp4": {"draft": 28, "standard": 22, "high": 18}, "webm": {"draft": 38, "standard": 33, "high": 28}}

XFADE_MAP = {
    "crossfade": "fade",
    "fadeblack": "fadeblack",
    "wipeleft": "wipeleft",
    "wiperight": "wiperight",
    "slideleft": "slideleft",
    "slideright": "slideright",
}

_FONT_CANDIDATES: dict[tuple[str, str], list[str]] = {
    ("sans", "normal"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/opentype/cantarell/Cantarell-Regular.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusSans-Regular.otf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ],
    ("sans", "bold"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/opentype/cantarell/Cantarell-Bold.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusSans-Bold.otf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ],
    ("serif", "normal"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/opentype/urw-base35/NimbusRoman-Regular.otf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    ],
    ("serif", "bold"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/opentype/urw-base35/NimbusRoman-Bold.otf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    ],
    ("mono", "normal"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/opentype/urw-base35/NimbusMonoPS-Regular.otf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ],
    ("mono", "bold"): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/opentype/urw-base35/NimbusMonoPS-Bold.otf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
    ],
    ("condensed", "normal"): [
        "/usr/share/fonts/opentype/urw-base35/NimbusSansNarrow-Regular.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ],
    ("condensed", "bold"): [
        "/usr/share/fonts/opentype/urw-base35/NimbusSansNarrow-Bold.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    ("display", "normal"): [
        "/usr/share/fonts/opentype/cantarell/Cantarell-Regular.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ],
    ("display", "bold"): [
        "/usr/share/fonts/opentype/cantarell/Cantarell-ExtraBold.otf",
        "/usr/share/fonts/opentype/cantarell/Cantarell-Bold.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
}

_FC_QUERY = {
    ("sans", "normal"): "DejaVu Sans:style=Regular",
    ("sans", "bold"): "DejaVu Sans:style=Bold",
    ("serif", "normal"): "DejaVu Serif:style=Regular",
    ("serif", "bold"): "DejaVu Serif:style=Bold",
    ("mono", "normal"): "DejaVu Sans Mono:style=Regular",
    ("mono", "bold"): "DejaVu Sans Mono:style=Bold",
    ("condensed", "normal"): "Nimbus Sans Narrow:style=Regular",
    ("condensed", "bold"): "Nimbus Sans Narrow:style=Bold",
    ("display", "normal"): "Cantarell:style=Regular",
    ("display", "bold"): "Cantarell:style=Extra Bold",
}

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _even(n: float) -> int:
    v = int(round(n))
    return max(2, v - v % 2)


def _ff_color(c: str | None, default: str = "#ffffff") -> str:
    s = (c or default).strip()
    if not _HEX_COLOR.match(s):
        s = default
    return "0x" + s[1:].upper()


def _ff_escape_path(p: Path) -> str:
    return str(p).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


@functools.lru_cache(maxsize=32)
def resolve_font(font: str, weight: str) -> str | None:
    key = (font if font in ("sans", "serif", "mono", "condensed", "display") else "sans",
           "bold" if weight == "bold" else "normal")
    for cand in _FONT_CANDIDATES.get(key, []):
        if Path(cand).is_file():
            return cand
    # Fallback via fc-match if available
    try:
        q = _FC_QUERY.get(key, "sans")
        out = subprocess.run(["fc-match", "-f", "%{file}", q], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout.strip()
        if out and Path(out).is_file():
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    # Final fallback: any sans font candidate
    for cand in _FONT_CANDIDATES[("sans", "normal")]:
        if Path(cand).is_file():
            return cand
    return None


def main_track_layout(clips: list[dict]) -> tuple[list[dict], float]:
    """Compute exact timeline start/end and clamped transition overlap for Track 0 clips."""
    out: list[dict] = []
    cursor = 0.0
    for i, c in enumerate(clips):
        dur = max(0.0, float(c["end"]) - float(c["start"]))
        tr = c.get("transition") or {}
        ttype = tr.get("type") if isinstance(tr, dict) else "none"
        tdur = float(tr.get("duration") or 0.0) if isinstance(tr, dict) else 0.0
        if i == 0 or ttype not in XFADE_MAP or tdur <= 0:
            ttype, tdur = "none", 0.0
        else:
            prev_dur = out[-1]["dur"]
            tdur = round(min(tdur, prev_dur * 0.45, dur * 0.45), 3)
            if tdur < 0.05:
                ttype, tdur = "none", 0.0
        tl_start = max(0.0, cursor - tdur)
        tl_end = tl_start + dur
        out.append({**c, "dur": dur, "tr_type": ttype, "tr_dur": tdur, "tl_start": round(tl_start, 3), "tl_end": round(tl_end, 3)})
        cursor = tl_end
    return out, round(cursor, 3)


def _validate_clip(c: dict, n: int, infos: dict[str, dict]) -> dict:
    info = infos.get(c["asset"])
    label = c.get("label") or f"Clip {n}"
    if info is None:
        raise MediaError(422, "asset_missing", f"{label} uses a file that is no longer in your Library. Remove the clip or add the file again.")
    kind = info["kind"]
    if kind not in ("video", "image"):
        raise MediaError(422, "not_visual", f"{label} is not a video or picture.")
    s0, e0 = float(c["start"]), float(c["end"])
    if kind == "video":
        dur = float(info["duration"] or 0)
        if e0 > dur + 0.05 or s0 >= e0:
            raise MediaError(422, "invalid", f"{label}: the selected part ({s0:.1f} to {e0:.1f} s) does not fit the {dur:.1f} s video. Trim it again.")
        e0 = min(e0, dur)
    else:
        if e0 - s0 < MIN_CLIP_S or e0 - s0 > 600:
            raise MediaError(422, "invalid", f"{label}: picture duration must be between 0.1 s and 600 s.")
    w, h = int(info["width"] or 0), int(info["height"] or 0)
    if w < 2 or h < 2:
        raise MediaError(422, "invalid", f"{label}: picture size is unknown.")
    rotate = int(c.get("rotate") or 0)
    rw, rh = (h, w) if rotate in (90, 270) else (w, h)
    crop = c.get("crop")
    if crop:
        x, y, cw, ch = (int(round(float(crop[k]))) for k in ("x", "y", "w", "h"))
        x, y, cw, ch = x - x % 2, y - y % 2, cw - cw % 2, ch - ch % 2
        if cw < 16 or ch < 16 or x < 0 or y < 0 or x + cw > rw or y + ch > rh:
            raise MediaError(422, "invalid", f"{label}: the crop reaches outside the {rw} × {rh} picture.")
        crop = None if (x == 0 and y == 0 and cw >= rw and ch >= rh) else {"x": x, "y": y, "w": cw, "h": ch}
    shown = (crop["w"], crop["h"]) if crop else (rw, rh)
    raw_audio = (info.get("media") or {}).get("audio")
    has_audio = (bool(raw_audio) if raw_audio is not None else None) if kind == "video" else False
    return {
        "id": c["id"],
        "asset": c["asset"],
        "kind": kind,
        "track": int(c.get("track") or 0),
        "at": float(c["at"]) if c.get("at") is not None else None,
        "start": s0,
        "end": e0,
        "dur": round(e0 - s0, 3),
        "volume": float(c.get("volume", 1.0)),
        "mute": bool(c.get("mute", False)),
        "crop": crop,
        "rotate": rotate,
        "flip": bool(c.get("flip", False)),
        "scale": max(0.1, min(4.0, float(c.get("scale", 1.0)))),
        "x": max(-1.0, min(1.0, float(c.get("x", 0.0)))),
        "y": max(-1.0, min(1.0, float(c.get("y", 0.0)))),
        "opacity": max(0.0, min(1.0, float(c.get("opacity", 1.0)))),
        "transition": c.get("transition"),
        "shown": shown,
        "audio": has_audio,
        "demuxer": (info.get("media") or {}).get("demuxer") or media_lib.default_demuxer(info["mime"]),
    }


def plan_timeline(doc: dict, infos: dict[str, dict], req) -> dict:
    """Validate and plan a multitrack Video Studio export (images + videos + overlays + transitions + texts + audio)."""
    raw_clips = doc.get("clips") or []
    if not raw_clips:
        raise MediaError(422, "empty", "Add at least one clip to the timeline before exporting.")

    main_raw = [c for c in raw_clips if int(c.get("track") or 0) == 0]
    overlay_raw = [c for c in raw_clips if int(c.get("track") or 0) > 0]
    if not main_raw:
        raise MediaError(422, "empty", "Add at least one clip to the main visual track before exporting.")

    main_checked = [_validate_clip(c, i, infos) for i, c in enumerate(main_raw, 1)]
    main_clips, total = main_track_layout(main_checked)
    overlays = [_validate_clip(c, i + len(main_raw), infos) for i, c in enumerate(overlay_raw, 1)]
    for ov in overlays:
        ov["at"] = max(0.0, float(ov["at"] if ov["at"] is not None else 0.0))

    if total > MAX_TOTAL_S:
        raise MediaError(422, "too_long", f"The timeline is {total / 60:.0f} minutes long; the longest export is {int(MAX_TOTAL_S // 60)} minutes.")

    # Validate audio clips
    audio_clips: list[dict] = []
    for i, ac in enumerate(doc.get("audio_clips") or [], 1):
        info = infos.get(ac["asset"])
        label = ac.get("label") or f"Audio {i}"
        if info is None:
            raise MediaError(422, "asset_missing", f"{label} uses an audio file that is no longer in your Library.")
        if info["kind"] not in ("audio", "video"):
            raise MediaError(422, "not_audio", f"{label} is not an audio or video file.")
        if info["kind"] == "video" and not (info.get("media") or {}).get("audio", True):
            raise MediaError(422, "no_audio", f"{label} has no audio track.")
        src_dur = float(info["duration"] or 0)
        s0, e0 = float(ac.get("start", 0.0)), float(ac.get("end", src_dur))
        if e0 > src_dur + 0.1 or s0 >= e0:
            raise MediaError(422, "invalid", f"{label}: trim range ({s0:.1f} to {e0:.1f} s) does not fit the {src_dur:.1f} s audio.")
        e0 = min(e0, src_dur)
        dur = round(e0 - s0, 3)
        if dur < MIN_CLIP_S:
            raise MediaError(422, "invalid", f"{label} must be at least 0.1 s long.")
        at = max(0.0, float(ac.get("at", 0.0)))
        if at >= total:
            continue  # audio starts after video ends
        eff_dur = round(min(dur, total - at), 3)
        if eff_dur < MIN_CLIP_S:
            continue
        fi = max(0.0, min(float(ac.get("fade_in", 0.0)), eff_dur * 0.5))
        fo = max(0.0, min(float(ac.get("fade_out", 0.0)), eff_dur * 0.5))
        audio_clips.append({
            "id": ac["id"],
            "asset": ac["asset"],
            "track": int(ac.get("track") or 0),
            "at": at,
            "start": s0,
            "end": round(s0 + eff_dur, 3),
            "dur": eff_dur,
            "volume": float(ac.get("volume", 0.8)),
            "mute": bool(ac.get("mute", False)),
            "fade_in": round(fi, 3),
            "fade_out": round(fo, 3),
            "demuxer": (info.get("media") or {}).get("demuxer") or media_lib.default_demuxer(info["mime"]),
        })

    # Validate text overlays
    texts: list[dict] = []
    for tx in doc.get("texts") or []:
        body = str(tx.get("text") or "").strip()
        if not body:
            continue
        s0 = max(0.0, float(tx.get("start", 0.0)))
        e0 = min(total, float(tx.get("end", total)))
        if e0 - s0 < 0.05:
            continue
        texts.append({
            "id": tx["id"],
            "text": body[:300],
            "start": round(s0, 3),
            "end": round(e0, 3),
            "font": str(tx.get("font") or "sans"),
            "size": max(12, min(200, int(tx.get("size") or 48))),
            "weight": "bold" if tx.get("weight") == "bold" else "normal",
            "color": _ff_color(tx.get("color"), "#ffffff"),
            "bg": _ff_color(tx.get("bg"), "#000000") if tx.get("bg") else None,
            "x": max(0.0, min(1.0, float(tx.get("x", 0.5)))),
            "y": max(0.0, min(1.0, float(tx.get("y", 0.82)))),
            "align": tx.get("align") if tx.get("align") in ("left", "center", "right") else "center",
            "anim_in": tx.get("anim_in") if tx.get("anim_in") in ("none", "fade", "slide_up", "slide_down") else "none",
            "anim_out": tx.get("anim_out") if tx.get("anim_out") in ("none", "fade", "slide_up", "slide_down") else "none",
            "anim_dur": max(0.05, min(2.0, float(tx.get("anim_dur", 0.35)))),
        })

    canvas = doc.get("canvas") or {}
    aspect = canvas.get("aspect") or "source"
    ar = ASPECTS[aspect][0] / ASPECTS[aspect][1] if aspect in ASPECTS else main_clips[0]["shown"][0] / main_clips[0]["shown"][1]
    short = int(req.height)
    ow, oh = (_even(short * ar), _even(short)) if ar >= 1 else (_even(short), _even(short / ar))
    if max(ow, oh) > 4096:
        raise MediaError(422, "invalid", "That size is larger than 4096 pixels on one side. Choose a smaller export size.")
    fps = int(req.fps or canvas.get("fps") or 30)
    return {
        "clips": main_clips,
        "overlays": overlays,
        "audio_clips": audio_clips,
        "texts": texts,
        "w": ow,
        "h": oh,
        "fps": fps,
        "fit": canvas.get("fit") or "contain",
        "bg": _ff_color(canvas.get("bg"), "#000000"),
        "volume": float(doc.get("volume", 1.0)),
        "total": total,
    }


def _visual_chain(in_idx: int, c: dict, W: int, H: int, F: int, fit: str, bg: str, out_label: str, *, for_overlay: bool = False) -> list[str]:
    """Build FFmpeg filter steps for one visual clip (video or image), returning filtergraph fragments ending at [out_label]."""
    v: list[str] = []
    rot = {0: "", 90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[c["rotate"]]
    if rot:
        v.append(rot)
    if c["flip"]:
        v.append("hflip")
    if c["crop"]:
        k = c["crop"]
        v.append(f"crop={int(k['w'])}:{int(k['h'])}:{int(k['x'])}:{int(k['y'])}")

    sc = c["scale"]
    ox_n, oy_n = c["x"], c["y"]

    if for_overlay:
        # Overlay clip: scale to fit W*sc x H*sc preserving aspect ratio, with alpha channel for opacity
        tw = _even(max(16, W * sc))
        th = _even(max(16, H * sc))
        v.append(f"scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=lanczos")
        v += ["setsar=1", f"fps={F}", f"trim=duration={c['dur']:.3f}", "setpts=PTS-STARTPTS", "format=rgba"]
        if c["opacity"] < 0.999:
            v.append(f"colorchannelmixer=aa={c['opacity']:.3f}")
        return [f"[{in_idx}:v:0]{','.join(v)}[{out_label}]"]

    custom_pos = abs(sc - 1.0) > 1e-3 or abs(ox_n) > 1e-3 or abs(oy_n) > 1e-3 or c["opacity"] < 0.999
    if not custom_pos:
        if fit == "stretch":
            v.append(f"scale={W}:{H}:flags=lanczos")
        elif fit == "cover":
            v.append(f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H}")
        else:
            v.append(f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={bg}")
        v += ["setsar=1", f"fps={F}", f"trim=duration={c['dur']:.3f}", "setpts=PTS-STARTPTS", "format=yuv420p"]
        return [f"[{in_idx}:v:0]{','.join(v)}[{out_label}]"]

    # Positioned / scaled / transparent main clip composited over a solid canvas of WxH
    tw = _even(max(16, W * sc))
    th = _even(max(16, H * sc))
    if fit == "stretch":
        v.append(f"scale={tw}:{th}:flags=lanczos")
    elif fit == "cover":
        v.append(f"scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,crop={tw}:{th}")
    else:
        v.append(f"scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=lanczos")
    v += ["setsar=1", f"fps={F}", f"trim=duration={c['dur']:.3f}", "setpts=PTS-STARTPTS", "format=rgba"]
    if c["opacity"] < 0.999:
        v.append(f"colorchannelmixer=aa={c['opacity']:.3f}")
    fg_lbl = f"{out_label}_fg"
    bg_lbl = f"{out_label}_bg"
    px = int(round(ox_n * W * 0.5))
    py = int(round(oy_n * H * 0.5))
    return [
        f"[{in_idx}:v:0]{','.join(v)}[{fg_lbl}]",
        f"color=c={bg}:s={W}x{H}:d={c['dur']:.3f}:r={F}[{bg_lbl}]",
        f"[{bg_lbl}][{fg_lbl}]overlay=x=(W-w)/2+{px}:y=(H-h)/2+{py}:shortest=1,format=yuv420p[{out_label}]",
    ]


@functools.lru_cache(maxsize=4)
def _is_ffmpeg6(ff: str) -> bool:
    """FFmpeg 6.x drawtext passes character count instead of UTF-8 byte count to HarfBuzz, truncating 1 trailing byte per multi-byte UTF-8 codepoint."""
    try:
        out = subprocess.run([ff, "-version"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
        return "ffmpeg version 6." in (out or "")
    except (OSError, subprocess.SubprocessError):
        return False


def _prepare_drawtext_content(text: str, ff: str) -> str:
    if not _is_ffmpeg6(ff):
        return text
    lines = text.split("\n")
    fixed = []
    for line in lines:
        extra = len(line.encode("utf-8")) - len(line)
        fixed.append(line + (" " * extra if extra > 0 else ""))
    return "\n".join(fixed)


def _drawtext_filter(tx: dict, text_file: Path, W: int, H: int) -> str:
    """Build one safe FFmpeg drawtext filter string with real font, alignment, position, and entrance/exit animation."""
    fsize = max(12, int(round(tx["size"] * H / 720.0)))
    font_path = resolve_font(tx["font"], tx["weight"])
    parts = [f"textfile='{_ff_escape_path(text_file)}'", "expansion=none"]
    if font_path:
        parts.append(f"fontfile='{_ff_escape_path(Path(font_path))}'")
    parts += [f"fontsize={fsize}", f"fontcolor={tx['color']}"]
    if tx.get("bg"):
        parts += ["box=1", f"boxcolor={tx['bg']}@0.58", f"boxborderw={max(6, fsize // 5)}"]
    else:
        parts += ["shadowcolor=0x000000@0.65", "shadowx=2", "shadowy=2"]

    s, e = tx["start"], tx["end"]
    ad = min(tx["anim_dur"], (e - s) * 0.45)

    # X coordinate by alignment
    bx = tx["x"] * W
    if tx["align"] == "left":
        x_expr = f"{bx:.1f}"
    elif tx["align"] == "right":
        x_expr = f"{bx:.1f}-text_w"
    else:
        x_expr = f"{bx:.1f}-text_w/2"

    # Y coordinate with optional entrance/exit slide
    by = tx["y"] * H
    slide_px = max(18.0, H * 0.06)
    y_terms = [f"{by:.1f}-text_h/2"]
    if tx["anim_in"] == "slide_up":
        y_terms.append(f"+if(lt(t,{s + ad:.3f}),{slide_px:.1f}*(1-(t-{s:.3f})/{ad:.3f}),0)")
    elif tx["anim_in"] == "slide_down":
        y_terms.append(f"-if(lt(t,{s + ad:.3f}),{slide_px:.1f}*(1-(t-{s:.3f})/{ad:.3f}),0)")
    if tx["anim_out"] == "slide_up":
        y_terms.append(f"-if(gt(t,{e - ad:.3f}),{slide_px:.1f}*((t-{e - ad:.3f})/{ad:.3f}),0)")
    elif tx["anim_out"] == "slide_down":
        y_terms.append(f"+if(gt(t,{e - ad:.3f}),{slide_px:.1f}*((t-{e - ad:.3f})/{ad:.3f}),0)")
    y_expr = "".join(y_terms)

    # Alpha expression for fade / slide entrance & exit
    in_fade = tx["anim_in"] in ("fade", "slide_up", "slide_down")
    out_fade = tx["anim_out"] in ("fade", "slide_up", "slide_down")
    if in_fade and out_fade:
        a_expr = f"if(lt(t,{s + ad:.3f}),(t-{s:.3f})/{ad:.3f},if(gt(t,{e - ad:.3f}),({e:.3f}-t)/{ad:.3f},1))"
    elif in_fade:
        a_expr = f"if(lt(t,{s + ad:.3f}),(t-{s:.3f})/{ad:.3f},1)"
    elif out_fade:
        a_expr = f"if(gt(t,{e - ad:.3f}),({e:.3f}-t)/{ad:.3f},1)"
    else:
        a_expr = "1"

    parts += [
        f"x='{x_expr}'",
        f"y='{y_expr}'",
        f"alpha='{a_expr}'",
        f"enable='between(t,{s:.3f},{e:.3f})'",
    ]
    return "drawtext=" + ":".join(parts)


def probe_has_audio(path: Path) -> bool:
    """Fast factual check whether a materialized video file actually contains an audio stream."""
    fp = media_lib.ffbin("ffprobe")
    if not fp:
        return False
    try:
        r = subprocess.run(
            [fp, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", f"file:{path}"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        return r.returncode == 0 and "audio" in (r.stdout or "").lower()
    except (OSError, subprocess.SubprocessError):
        return False


def resolve_audio_flags(plan: dict, paths: dict[str, Path]) -> None:
    """Fill in factual `audio` boolean for any video clip (e.g. AI-generated video) whose metadata lacked `media.audio`."""
    cache: dict[str, bool] = {}
    for group in (plan.get("clips") or [], plan.get("overlays") or []):
        for c in group:
            if c.get("kind") != "video":
                c["audio"] = False
            elif c.get("audio") is None:
                aid = c["asset"]
                if aid not in cache:
                    p = paths.get(aid)
                    cache[aid] = probe_has_audio(p) if p is not None else False
                c["audio"] = cache[aid]


def build_command(ff: str, plan: dict, paths: dict[str, Path], req, out: Path, tmp_dir: Path | None = None) -> list[str]:
    """Build the complete FFmpeg command for a planned Video Studio timeline."""
    resolve_audio_flags(plan, paths)
    cmd = [ff, *media_lib._IN]
    fg: list[str] = []
    W, H, F = plan["w"], plan["h"], plan["fps"]
    fit, bg = plan["fit"], plan["bg"]
    total = plan["total"]
    in_idx = 0

    # 1. Track 0 Main Visual Clips (video + image)
    main_clips = plan["clips"]
    for i, c in enumerate(main_clips):
        if c["kind"] == "image":
            cmd += ["-loop", "1", "-t", f"{c['dur']:.3f}", "-framerate", str(F), "-f", c["demuxer"], "-i", f"file:{paths[c['asset']]}"]
        else:
            cmd += ["-ss", f"{c['start']:.3f}", "-t", f"{c['dur']:.3f}", "-f", c["demuxer"], "-i", f"file:{paths[c['asset']]}"]
        fg += _visual_chain(in_idx, c, W, H, F, fit, bg, f"v{i}")
        if c["audio"] and not c["mute"]:
            vol = f",volume={c['volume']:.3f}" if abs(c["volume"] - 1.0) > 1e-3 else ""
            # Subtle 20ms anti-click micro-fades on hard cuts prevent audio pops between stitched shots
            af = ""
            if c["dur"] >= 0.25:
                fi = ",afade=t=in:st=0:d=0.02" if (i > 0 and c["tr_type"] == "none") else ""
                fo = f",afade=t=out:st={max(0.0, c['dur'] - 0.02):.3f}:d=0.02" if i < len(main_clips) - 1 else ""
                af = fi + fo
            fg.append(f"[{in_idx}:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo{vol},apad=whole_dur={c['dur']:.3f},atrim=0:{c['dur']:.3f},asetpts=PTS-STARTPTS{af}[a{i}]")
        else:
            fg.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{c['dur']:.3f},asetpts=PTS-STARTPTS[a{i}]")
        in_idx += 1

    # 2. Sequence Track 0 with transitions (xfade + acrossfade) or fast concat when no transitions
    n = len(main_clips)
    has_transitions = any(c["tr_type"] != "none" and c["tr_dur"] > 0 for c in main_clips[1:])
    if not has_transitions:
        fg.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vmain][amain]")
    else:
        cur_v, cur_a = "v0", "a0"
        cur_dur = main_clips[0]["dur"]
        for i in range(1, n):
            c = main_clips[i]
            nxt_v = f"vx{i}" if i < n - 1 else "vmain"
            nxt_a = f"ax{i}" if i < n - 1 else "amain"
            if c["tr_type"] != "none" and c["tr_dur"] > 0:
                td = c["tr_dur"]
                off = max(0.0, cur_dur - td)
                xf = XFADE_MAP[c["tr_type"]]
                # FFmpeg 6.x requires identical timebases on both xfade inputs; xfade's own output is AV_TIME_BASE, so chained transitions need every input normalised.
                fg.append(f"[{cur_v}]settb=AVTB[{cur_v}_tb]")
                fg.append(f"[v{i}]settb=AVTB[v{i}_tb]")
                fg.append(f"[{cur_v}_tb][v{i}_tb]xfade=transition={xf}:duration={td:.3f}:offset={off:.3f},format=yuv420p[{nxt_v}]")
                fg.append(f"[{cur_a}][a{i}]acrossfade=d={td:.3f}:c1=tri:c2=tri[{nxt_a}]")
                cur_dur = cur_dur + c["dur"] - td
            else:
                fg.append(f"[{cur_v}][v{i}]concat=n=2:v=1:a=0[{nxt_v}]")
                fg.append(f"[{cur_a}][a{i}]concat=n=2:v=0:a=1[{nxt_a}]")
                cur_dur = cur_dur + c["dur"]
            cur_v, cur_a = nxt_v, nxt_a

    # 3. Track 1+ Visual Overlays (PiP / B-roll)
    cur_v = "vmain"
    extra_audio_labels: list[str] = []
    for j, ov in enumerate(plan.get("overlays") or []):
        if ov["kind"] == "image":
            cmd += ["-loop", "1", "-t", f"{ov['dur']:.3f}", "-framerate", str(F), "-f", ov["demuxer"], "-i", f"file:{paths[ov['asset']]}"]
        else:
            cmd += ["-ss", f"{ov['start']:.3f}", "-t", f"{ov['dur']:.3f}", "-f", ov["demuxer"], "-i", f"file:{paths[ov['asset']]}"]
        ov_lbl = f"ov{j}"
        fg += _visual_chain(in_idx, ov, W, H, F, fit, bg, ov_lbl, for_overlay=True)
        at = ov["at"]
        px = int(round(ov["x"] * W * 0.5))
        py = int(round(ov["y"] * H * 0.5))
        fg.append(f"[{ov_lbl}]setpts=PTS-STARTPTS+{at:.3f}/TB[{ov_lbl}t]")
        nxt_v = f"vcomp{j}"
        fg.append(f"[{cur_v}][{ov_lbl}t]overlay=x=(W-w)/2+{px}:y=(H-h)/2+{py}:eof_action=pass:enable='between(t,{at:.3f},{at + ov['dur']:.3f})',format=yuv420p[{nxt_v}]")
        cur_v = nxt_v
        if ov["audio"] and not ov["mute"] and ov["volume"] > 0:
            albl = f"a_ov{j}"
            delay_ms = int(round(at * 1000))
            fg.append(
                f"[{in_idx}:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={ov['volume']:.3f},atrim=0:{ov['dur']:.3f},asetpts=PTS-STARTPTS,"
                f"adelay={delay_ms}|{delay_ms},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[{albl}]"
            )
            extra_audio_labels.append(albl)
        in_idx += 1

    # 4. Text Overlays (drawtext)
    texts = plan.get("texts") or []
    if texts:
        text_dir = tmp_dir or out.parent
        dt_filters: list[str] = []
        for idx, tx in enumerate(texts):
            tf = text_dir / f"text_{idx}.txt"
            tf.write_text(_prepare_drawtext_content(tx["text"], ff), encoding="utf-8")
            dt_filters.append(_drawtext_filter(tx, tf, W, H))
        fg.append(f"[{cur_v}]{','.join(dt_filters)},format=yuv420p[vout]")
    else:
        fg.append(f"[{cur_v}]null[vout]")

    # 5. Multitrack Audio Clips (music / voice / SFX)
    for k, ac in enumerate(plan.get("audio_clips") or []):
        if ac["mute"] or ac["volume"] <= 0:
            continue
        cmd += ["-ss", f"{ac['start']:.3f}", "-t", f"{ac['dur']:.3f}", "-f", ac["demuxer"], "-i", f"file:{paths[ac['asset']]}"]
        chain = [
            "aresample=48000:async=1",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
            f"atrim=0:{ac['dur']:.3f}",
            "asetpts=PTS-STARTPTS",
        ]
        if abs(ac["volume"] - 1.0) > 1e-3:
            chain.append(f"volume={ac['volume']:.3f}")
        if ac["fade_in"] > 0.01:
            chain.append(f"afade=t=in:st=0:d={ac['fade_in']:.3f}")
        if ac["fade_out"] > 0.01:
            st_out = max(0.0, ac["dur"] - ac["fade_out"])
            chain.append(f"afade=t=out:st={st_out:.3f}:d={ac['fade_out']:.3f}")
        delay_ms = int(round(ac["at"] * 1000))
        if delay_ms > 0:
            chain.append(f"adelay={delay_ms}|{delay_ms}")
        chain.append(f"apad=whole_dur={total:.3f}")
        chain.append(f"atrim=0:{total:.3f}")
        albl = f"aud{k}"
        fg.append(f"[{in_idx}:a:0]{','.join(chain)}[{albl}]")
        extra_audio_labels.append(albl)
        in_idx += 1

    # Mix main audio + extra audio tracks, then apply master volume
    if extra_audio_labels:
        inputs = "[amain]" + "".join(f"[{lbl}]" for lbl in extra_audio_labels)
        fg.append(f"{inputs}amix=inputs={1 + len(extra_audio_labels)}:duration=first:dropout_transition=0:normalize=0[amix]")
        a_src = "amix"
    else:
        a_src = "amain"
    fg.append(f"[{a_src}]volume={plan['volume']:.3f}[aout]" if abs(plan["volume"] - 1.0) > 1e-3 else f"[{a_src}]anull[aout]")

    q = CRF[req.format][req.quality]
    if req.format == "mp4":
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    else:
        enc = ["-c:v", "libvpx-vp9", "-crf", str(q), "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1", "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"]
    return [*cmd, "-filter_complex", ";".join(fg), "-map", "[vout]", "-map", "[aout]", *enc, "-map_metadata", "-1", "-progress", "pipe:1", "-nostats", "-y", str(out)]
