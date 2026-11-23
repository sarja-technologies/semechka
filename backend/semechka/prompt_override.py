"""Prompt Override: parse explicitly stated technical video generation settings from natural-language prompts.

Design rules:
1. Deterministic regex/rule parsing ALWAYS runs first for clear numeric settings (duration, FPS, resolution,
   explicit or unambiguous aspect ratios). Zero latency, 100% reproducible, zero hallucination.
2. Small local LLM semantic fallback runs ONLY when:
   - the deterministic parser did not already extract all fields AND the prompt contains semantic technical cues
     (e.g. written-out numbers like "ten seconds", "half a minute", "ultra smooth", "Reels/TikTok format",
     "cinematic frame rate"), AND
   - a lightweight local model (<= 4B parameters, e.g. qwen3.5-0.8b or qwen3-4b) is configured & available.
   It NEVER invokes a large 27B/120B model.
3. Strict schema validation: only allowed fields (`seconds`, `output_fps`, `aspect`, `quality`) and allowed values.
   Ambiguous or conflicting statements are rejected rather than guessed.
4. Unsupported explicit requests (e.g. "30 seconds", "1 minute", "120 FPS", "4K") return clear, honest errors
   explaining the actual model/deployment limits — NEVER silently reducing or capping!
5. Creative prompt content is NEVER rewritten or altered.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import select

from . import media_res, video_duration
from .backends_svc import adapter_for
from .models import Backend, Model

log = logging.getLogger("semechka.prompt_override")

ALLOWED_FPS = (24, 30, 48, 60)
ALLOWED_ASPECTS = tuple(media_res.ASPECTS.keys())
ALLOWED_QUALITIES = tuple(media_res.QUALITIES)

# Written-out numbers for clean deterministic handling too (zero LLM needed for "ten seconds"!)
_WORD_NUMS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60,
}

# ---- Deterministic patterns --------------------------------------------------------------------------------
_DUR_MIN_RE = re.compile(
    r"\b(?P<val>\d+(?:\.\d+)?|" + "|".join(_WORD_NUMS) + r")\s*[-\s]?\s*(?:min(?:ute)?s?)\b",
    re.IGNORECASE,
)
_DUR_HALF_MIN_RE = re.compile(r"\bhalf\s+(?:a\s+)?minute\b", re.IGNORECASE)
_DUR_SEC_RE = re.compile(
    r"\b(?P<val>\d+(?:\.\d+)?|" + "|".join(_WORD_NUMS) + r")\s*[-\s]?\s*(?:seconds?|secs?|s)(?=\b|[\s,.;:!?)]|$)",
    re.IGNORECASE,
)
# Avoid matching "1990s", "80s", "5s" inside product codes like "iPhone 5s" or "10s of people"
_DUR_S_FALSE_POS = re.compile(r"\b(?:19\d0s|20[0-2]0s|[2-9]0s|iphone\s*\d+s|galaxy\s*s\d+)\b", re.IGNORECASE)

_FPS_RE = re.compile(
    r"\b(?P<val>\d{2,3})\s*[-\s]?\s*(?:fps|frames?\s+per\s+second|frame\s+rate)\b",
    re.IGNORECASE,
)

_ASPECT_NUM_RE = re.compile(r"\b(?P<w>\d{1,2})\s*[:x×/]\s*(?P<h>\d{1,2})\b")
_ASPECT_WORD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:vertical|portrait)\b", re.IGNORECASE), "9:16"),
    (re.compile(r"\b(?:landscape|widescreen|horizontal)\b", re.IGNORECASE), "16:9"),
    (re.compile(r"\bsquare(?:\s+(?:aspect|ratio|format|video|frame))?\b", re.IGNORECASE), "1:1"),
]

_RES_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:768p)\b", re.IGNORECASE), "768p"),
    (re.compile(r"\b(?:1080p|full\s*hd|fhd)\b", re.IGNORECASE), "1080p"),
    (re.compile(r"\b(?:2k|1440p|qhd)\b", re.IGNORECASE), "2K"),
]
_UNSUPPORTED_RES_RE = re.compile(r"\b(?P<val>4k|8k|2160p|4320p|480p|360p)\b", re.IGNORECASE)

# Ambiguity cues (explicit uncertainty like "5 or 10 seconds", "either 24 or 60 fps")
_OR_DUR_RE = re.compile(r"\b\d+\s*(?:or|to|-)\s*\d+\s*[-\s]?(?:seconds?|secs?|s)\b", re.IGNORECASE)
_OR_FPS_RE = re.compile(r"\b\d{2,3}\s*(?:or|/)\s*\d{2,3}\s*(?:fps|frames?\s+per\s+second)\b", re.IGNORECASE)

# Semantic cues that justify calling a tiny local LLM (<= 4B) if deterministic parsing found no match
_SEMANTIC_CUES_RE = re.compile(
    r"\b(?:tiktok|reels?|shorts?|instagram\s+story|youtube\s+short|phone\s+screen|mobile\s+format|"
    r"ultra[\s-]?smooth|silky\s+smooth|high\s+frame\s*rate|cinematic\s+frame\s*rate|"
    r"cinema\s+standard|quarter\s+minute|a\s+dozen\s+seconds|ultra\s+hd|uhd|high\s+def(?:inition)?)\b",
    re.IGNORECASE,
)

# Small local LLM patterns allowed for semantic fallback (never large 27B/120B models)
_SMALL_LLM_RE = re.compile(r"(?:0\.5b|0\.6b|0\.8b|1b|1\.5b|1\.7b|2b|3b|4b)", re.IGNORECASE)
_LARGE_LLM_RE = re.compile(r"(?:7b|8b|9b|12b|14b|20b|24b|27b|30b|32b|70b|72b|120b|235b|405b)", re.IGNORECASE)


def _num_val(raw: str) -> float | None:
    low = raw.strip().lower()
    if low in _WORD_NUMS:
        return float(_WORD_NUMS[low])
    try:
        return float(low)
    except ValueError:
        return None


def _duration_limits(model_limits: dict | None, model_defaults: dict | None, max_seconds: int | None) -> tuple[float, float, float]:
    """-> (effective_min, effective_max, model_max)."""
    sp = video_duration.spec(model_limits, model_defaults, max_seconds)
    model_sp = video_duration.spec(model_limits, model_defaults, None)
    eff_min = float(sp.get("min") or 4)
    eff_max = float(sp.get("max") or (max_seconds or 15))
    model_max = float(model_sp.get("max") or eff_max)
    return eff_min, eff_max, model_max


def _validate_extracted(
    raw: dict[str, Any],
    *,
    model_limits: dict | None = None,
    model_defaults: dict | None = None,
    max_seconds: int | None = None,
    model_name: str = "This model",
    source: str = "deterministic",
    allow_film: bool = False,
    film_max_seconds: float = 180.0,
) -> dict[str, Any]:
    """Validate extracted candidate values against allowed schemas and real model/org limits."""
    overrides: dict[str, Any] = {}
    errors: list[str] = []
    notes: list[str] = []
    mode = "clip"
    eff_min, eff_max, model_max = _duration_limits(model_limits, model_defaults, max_seconds)

    if "seconds" in raw and raw["seconds"] is not None:
        sec = float(raw["seconds"])
        if sec <= 0:
            errors.append("Prompt requested a non-positive duration.")
        elif sec < eff_min - 1e-9:
            errors.append(
                f"Prompt requested {sec:g}s, which is shorter than {model_name}'s minimum clip length of {eff_min:g}s."
            )
        elif sec > eff_max + 1e-9:
            if allow_film and sec <= film_max_seconds + 1e-9:
                mode = "film"
                overrides["seconds"] = int(round(sec)) if abs(sec - round(sec)) < 1e-6 else round(sec, 2)
                notes.append(f"Detected long-form film duration ({overrides['seconds']}s): routing to multi-shot Film Production mode.")
            elif allow_film and sec > film_max_seconds + 1e-9:
                errors.append(
                    f"Prompt requested {sec:g}s, which exceeds the supported long-form film limit of {film_max_seconds:g}s."
                )
            elif max_seconds and sec <= model_max + 1e-9 and max_seconds < model_max:
                errors.append(
                    f"Prompt requested {sec:g}s, which exceeds your organisation's {max_seconds:g}s clip limit "
                    f"(the model supports up to {model_max:g}s)."
                )
            else:
                errors.append(
                    f"Prompt requested {sec:g}s, which exceeds {model_name}'s supported single-clip range of "
                    f"{eff_min:g}–{model_max:g}s. Shorten the requested duration or split into multiple clips."
                )
        else:
            # Round clean integers
            overrides["seconds"] = int(round(sec)) if abs(sec - round(sec)) < 1e-6 else round(sec, 2)

    if "output_fps" in raw and raw["output_fps"] is not None:
        fps = int(round(float(raw["output_fps"])))
        if fps not in ALLOWED_FPS:
            errors.append(
                f"Prompt requested {fps} FPS, which is not supported. Supported output frame rates are "
                f"{', '.join(str(x) for x in ALLOWED_FPS)} FPS."
            )
        else:
            overrides["output_fps"] = fps

    if "aspect" in raw and raw["aspect"] is not None:
        a = str(raw["aspect"]).strip()
        if a not in ALLOWED_ASPECTS:
            errors.append(
                f"Prompt requested aspect ratio {a}, which is not supported. Supported aspect ratios are "
                f"{', '.join(ALLOWED_ASPECTS)}."
            )
        else:
            overrides["aspect"] = a

    if "quality" in raw and raw["quality"] is not None:
        q = str(raw["quality"]).strip()
        q_norm = "2K" if q.lower() == "2k" else q.lower()
        if q_norm not in ALLOWED_QUALITIES:
            errors.append(
                f"Prompt requested resolution {q}, which is not supported. Supported output resolutions are "
                f"{', '.join(ALLOWED_QUALITIES)}."
            )
        else:
            overrides["quality"] = q_norm

    return {
        "overrides": overrides,
        "errors": errors,
        "notes": notes,
        "mode": mode,
        "source": source if overrides else "none",
    }


def parse_deterministic(
    prompt: str,
    *,
    model_limits: dict | None = None,
    model_defaults: dict | None = None,
    max_seconds: int | None = None,
    model_name: str = "This model",
    allow_film: bool = False,
    film_max_seconds: float = 180.0,
) -> dict[str, Any]:
    """Pure deterministic parser for clear explicit technical specs in natural-language prompts."""
    text = (prompt or "").strip()
    if not text:
        return {"overrides": {}, "errors": [], "notes": [], "mode": "clip", "source": "none", "needs_semantic": False}

    raw: dict[str, Any] = {}
    errors: list[str] = []
    notes: list[str] = []

    # 1. Duration
    if _OR_DUR_RE.search(text):
        notes.append("Ignored ambiguous duration range in prompt.")
    else:
        durs: list[float] = []
        if _DUR_HALF_MIN_RE.search(text):
            durs.append(30.0)
        for m in _DUR_MIN_RE.finditer(text):
            v = _num_val(m.group("val"))
            if v is not None:
                durs.append(v * 60.0)
        # Strip decade/product false positives like "1980s" or "iPhone 5s" before scanning seconds
        cleaned = _DUR_S_FALSE_POS.sub(" ", text)
        for m in _DUR_SEC_RE.finditer(cleaned):
            # If unit is bare "s", ensure preceding token is digits (avoid matching words like "two s")
            full = m.group(0).strip().lower()
            val_s = m.group("val").strip().lower()
            if full.endswith("s") and not full.endswith(("sec", "secs", "second", "seconds")):
                if not re.fullmatch(r"\d+(?:\.\d+)?", val_s):
                    continue
            v = _num_val(val_s)
            if v is not None:
                durs.append(v)
        uniq_durs = sorted({round(x, 3) for x in durs})
        if len(uniq_durs) == 1:
            raw["seconds"] = uniq_durs[0]
        elif len(uniq_durs) > 1:
            notes.append(f"Ignored conflicting durations in prompt ({', '.join(f'{d:g}s' for d in uniq_durs)}).")

    # 2. Output FPS
    if _OR_FPS_RE.search(text):
        notes.append("Ignored ambiguous FPS specification in prompt.")
    else:
        fps_vals = sorted({int(m.group("val")) for m in _FPS_RE.finditer(text)})
        if len(fps_vals) == 1:
            raw["output_fps"] = fps_vals[0]
        elif len(fps_vals) > 1:
            notes.append(f"Ignored conflicting FPS values in prompt ({', '.join(str(x) for x in fps_vals)}).")

    # 3. Aspect ratio
    aspects_found: set[str] = set()
    unsupported_aspects: set[str] = set()
    for m in _ASPECT_NUM_RE.finditer(text):
        pair = f"{int(m.group('w'))}:{int(m.group('h'))}"
        if pair in ALLOWED_ASPECTS:
            aspects_found.add(pair)
        elif pair in ("21:9", "3:2", "2:3", "4:5", "5:4", "3:4", "2:1"):
            unsupported_aspects.add(pair)
    for pat, a in _ASPECT_WORD_PATTERNS:
        if pat.search(text):
            # "square" is common in scenes ("city square", "town square"); only match when clearly a format/aspect cue
            if a == "1:1" and not re.search(
                r"\b(?:square\s+(?:aspect|ratio|format|video|frame|clip)|in\s+square|aspect\s+square|1:1)\b",
                text,
                re.IGNORECASE,
            ):
                continue
            aspects_found.add(a)
    if len(aspects_found) == 1 and not unsupported_aspects:
        raw["aspect"] = next(iter(aspects_found))
    elif len(aspects_found) > 1:
        notes.append(f"Ignored conflicting aspect ratios in prompt ({', '.join(sorted(aspects_found))}).")
    elif unsupported_aspects and not aspects_found:
        bad = ", ".join(sorted(unsupported_aspects))
        errors.append(f"Prompt requested aspect ratio {bad}, which is not supported. Supported aspect ratios are {', '.join(ALLOWED_ASPECTS)}.")

    # 4. Resolution
    res_found: set[str] = set()
    for pat, q in _RES_PATTERNS:
        if pat.search(text):
            res_found.add(q)
    bad_res = {m.group("val").upper() for m in _UNSUPPORTED_RES_RE.finditer(text)}
    if len(res_found) == 1 and not bad_res:
        raw["quality"] = next(iter(res_found))
    elif len(res_found) > 1:
        notes.append(f"Ignored conflicting resolutions in prompt ({', '.join(sorted(res_found))}).")
    elif bad_res and not res_found:
        errors.append(
            f"Prompt requested {', '.join(sorted(bad_res))} output, which is not supported. "
            f"Supported output resolutions are {', '.join(ALLOWED_QUALITIES)}."
        )

    res = _validate_extracted(
        raw,
        model_limits=model_limits,
        model_defaults=model_defaults,
        max_seconds=max_seconds,
        model_name=model_name,
        source="deterministic",
        allow_film=allow_film,
        film_max_seconds=film_max_seconds,
    )
    res["errors"] = [*errors, *res["errors"]]
    res["notes"] = [*notes, *res["notes"]]
    res["needs_semantic"] = bool(
        not res["errors"]
        and _SEMANTIC_CUES_RE.search(text)
        and len(res["overrides"]) < 4
    )
    return res


def _pick_small_local_llm(s) -> tuple[Model, Backend] | None:
    """Find a lightweight local LLM (<= 4B parameters) for semantic fallback. Never picks large models."""
    rows = s.execute(
        select(Model, Backend)
        .join(Backend, Backend.id == Model.backend_id)
        .where(Model.enabled == True, Model.available == True, Backend.enabled == True)  # noqa: E712
    ).all()
    cands: list[tuple[int, Model, Backend]] = []
    for m, b in rows:
        if b.adapter not in ("llamacpp", "openai_compat", "ollama"):
            continue
        caps = set(m.capabilities or [])
        if "chat" not in caps and "text" not in caps:
            continue
        ident = f"{m.real_id} {m.alias}".lower()
        if _LARGE_LLM_RE.search(ident):
            continue
        if not _SMALL_LLM_RE.search(ident):
            continue
        # Prefer smallest models first (0.8b -> 1b-2b -> 3b-4b)
        prio = 0 if "0.8b" in ident or "0.5b" in ident or "0.6b" in ident else (1 if "1." in ident or "2b" in ident else 2)
        cands.append((prio, m, b))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    return cands[0][1], cands[0][2]


_LLM_SYSTEM = (
    "You extract ONLY explicitly stated technical video output settings from a user's video prompt. "
    "Return a single JSON object with ONLY these optional keys when clearly requested: "
    '{"seconds": number|null, "output_fps": 24|30|48|60|null, "aspect": "16:9"|"9:16"|"4:3"|"1:1"|null, "quality": "768p"|"1080p"|"2K"|null}. '
    "Rules: "
    "1) NEVER guess or invent values not stated in the prompt. "
    "2) Map unambiguous platform formats only: TikTok/Reels/Shorts/phone vertical -> aspect \"9:16\". "
    "3) Map \"cinematic frame rate\" -> output_fps 24; \"ultra smooth\"/\"high frame rate\" -> output_fps 60. "
    "4) If a field is ambiguous or not requested, set it to null. "
    "5) Output raw JSON only, no markdown fences, no commentary."
)


async def parse_prompt_overrides(
    st,
    s,
    prompt: str,
    *,
    model_limits: dict | None = None,
    model_defaults: dict | None = None,
    max_seconds: int | None = None,
    model_name: str = "This model",
    allow_llm: bool = True,
    allow_film: bool = False,
    film_max_seconds: float = 180.0,
) -> dict[str, Any]:
    """Full Prompt Override parser: deterministic first, lightweight local <=4B LLM fallback only when needed."""
    det = parse_deterministic(
        prompt,
        model_limits=model_limits,
        model_defaults=model_defaults,
        max_seconds=max_seconds,
        model_name=model_name,
        allow_film=allow_film,
        film_max_seconds=film_max_seconds,
    )
    if not allow_llm or not det.get("needs_semantic") or det["errors"]:
        det.pop("needs_semantic", None)
        return det

    picked = _pick_small_local_llm(s)
    if picked is None:
        det.pop("needs_semantic", None)
        return det

    m, b = picked
    try:
        ad = adapter_for(b, st)
        chunks: list[str] = []
        async for ev in ad.chat_stream(
            m.real_id,
            [{"role": "system", "content": _LLM_SYSTEM}, {"role": "user", "content": prompt[:1000]}],
            {"temperature": 0.0, "max_tokens": 120, "thinking": False},
        ):
            if ev.get("type") == "delta" and ev.get("content"):
                chunks.append(ev["content"])
        raw_txt = "".join(chunks).strip()
        # Strip accidental markdown code fences if any
        m_json = re.search(r"\{[^{}]*\}", raw_txt, re.S)
        if not m_json:
            det.pop("needs_semantic", None)
            return det
        parsed = json.loads(m_json.group(0))
        if not isinstance(parsed, dict):
            det.pop("needs_semantic", None)
            return det
        # Only fill fields the deterministic parser did not already extract
        candidate = {
            k: parsed.get(k)
            for k in ("seconds", "output_fps", "aspect", "quality")
            if parsed.get(k) is not None and k not in det["overrides"]
        }
        if not candidate:
            det.pop("needs_semantic", None)
            return det
        sem = _validate_extracted(
            candidate,
            model_limits=model_limits,
            model_defaults=model_defaults,
            max_seconds=max_seconds,
            model_name=model_name,
            source="llm",
            allow_film=allow_film,
            film_max_seconds=film_max_seconds,
        )
        merged_overrides = {**det["overrides"], **sem["overrides"]}
        return {
            "overrides": merged_overrides,
            "errors": [*det["errors"], *sem["errors"]],
            "notes": [*det["notes"], *sem["notes"]],
            "mode": "film" if (det.get("mode") == "film" or sem.get("mode") == "film") else "clip",
            "source": "hybrid" if (det["overrides"] and sem["overrides"]) else (sem["source"] if sem["overrides"] else det["source"]),
            "llm_model": m.alias if sem["overrides"] else None,
        }
    except Exception as e:  # noqa: BLE001
        log.debug("prompt_override semantic fallback skipped: %s", e)
        det.pop("needs_semantic", None)
        return det
