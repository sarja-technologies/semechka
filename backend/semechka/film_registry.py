"""Dynamic capability registry & resource-aware scheduler helpers for the AI Film Orchestrator.

Reads the real installed image, video, and local LLM models from Semechka's database and live backends.
Never assumes model limits from static documentation — every mode, frame ladder, duration bound, resolution,
reference-image cap, VRAM estimate, and typical generation time comes from the live model metadata."""
from __future__ import annotations

import logging
import os
import urllib.request
import json as _json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from . import media_svc, services
from .models import Backend, Model

log = logging.getLogger("semechka.film_registry")

# Empirical strength hints keyed by architecture / real_id substrings (advisory only; limits always come from live metadata).
_STRENGTH_HINTS: list[tuple[str, str]] = [
    ("flux2-klein", "fast hero reference frames and multi-reference character/vehicle consistency (up to 4 refs)"),
    ("z-image-turbo", "ultra-fast establishing stills and rapid concept keyframes (~6s)"),
    ("qwen-image-2512", "high-detail photorealistic hero reference stills and crisp signage"),
    ("qwen-image-edit", "high-fidelity multi-reference image re-staging and scene editing"),
    ("krea2-turbo", "lightweight photographic establishing stills"),
    ("minimax-h3", "dynamic motion, chases, multi-reference R2V identity lock (up to 9 refs), and native audio"),
    ("ltx-2.3", "first-and-last-frame (flf) transitions, smooth cinematic camera movement, up to 10s, native audio"),
    ("wan2.2-i2v-a14b", "high-fidelity image-to-video animation from a hero reference image"),
    ("wan2.2-t2v-a14b", "high-detail text-to-video cinematic scenes"),
    ("wan2.2-ti2v-5b", "low-VRAM fast text-to-video establishing, landscape, and atmospheric shots"),
    ("hunyuanvideo-1.5", "very slow (~13 min/clip) high-detail cinematic shots; avoid when speed is prioritized"),
]

# Preferred small local planner LLMs (<= 4B parameters, ordered smallest-capable first).
PREFERRED_PLANNER_IDS = (
    "qwen3-4b-instruct-2507",
    "qwen3.5-4b",
    "qwen3-4b",
    "qwen2.5-3b",
    "llama-3.2-3b",
)

# Resident zero-GPU CPU 4B endpoints checked when no <=4B model is active in the DB router
DEFAULT_LOCAL_PLANNER_URLS = (
    "http://127.0.0.1:8872/v1",  # Qwen3-4B-Instruct-2507-Q8_0 (CPU -ngl 0 on Spark)
    "http://127.0.0.1:8871/v1",  # Qwen3.5-4B-Q8_0 (CPU -ngl 0 on Spark)
)


def _hint_for(real_id: str) -> str:
    low = real_id.lower()
    for needle, hint in _STRENGTH_HINTS:
        if needle in low:
            return hint
    return "general-purpose generative model"


@dataclass
class MediaCapability:
    id: str  # Semechka Model.id (e.g. m_...)
    real_id: str  # Engine id (e.g. video:minimax-h3, image:flux2-klein-4b)
    alias: str
    backend_id: str
    kind: str  # "image" | "video"
    modes: list[str]
    mode_pictures: dict[str, int]
    max_refs: int
    audio: bool
    negative_prompt: bool
    min_duration_s: float
    max_duration_s: float
    durations: list[float]
    fps: int
    frame_bounds: tuple[int, int]
    frame_step: int
    steps_bounds: tuple[int, int] | None
    fast_steps: int | None
    mode_fast_steps: dict[str, int]
    speed_switch: bool
    resolutions: list[tuple[int, int]]
    default_width: int
    default_height: int
    vram_mb: int
    typical_s: float
    strengths: str
    enabled: bool = True
    loaded: bool = False

    def supports_mode(self, mode: str) -> bool:
        return mode in self.modes

    def max_refs_for(self, mode: str) -> int:
        if mode in self.mode_pictures:
            return int(self.mode_pictures[mode] or 0)
        if mode in ("t2v", "txt2img"):
            return 0
        return self.max_refs

    def snap_duration(self, requested_s: float) -> float:
        """Snap requested duration to the nearest valid duration supported by this model."""
        if self.kind != "video":
            return 0.0
        if self.durations:
            return min(self.durations, key=lambda d: abs(d - requested_s))
        clamped = max(self.min_duration_s, min(self.max_duration_s, requested_s))
        return round(clamped, 3)

    def pick_resolution(self, aspect: str, resolution_tier: str = "768p") -> tuple[int, int]:
        """Select the closest valid native (width, height) from this model's real supported resolutions."""
        target_ar = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:3": 4 / 3, "3:4": 3 / 4}.get(aspect, 16 / 9)
        tier_l = (resolution_tier or "768p").lower()
        target_short = 480 if tier_l == "480p" else 768
        if self.kind == "image":
            target_short = 1024 if tier_l in ("1080p", "2k") else 768

        if self.resolutions:
            def score(wh: tuple[int, int]) -> tuple[float, float]:
                w, h = wh
                ar_err = abs((w / max(h, 1)) - target_ar)
                short_err = abs(min(w, h) - target_short) / 1000.0
                return (round(ar_err, 3), short_err)
            return min(self.resolutions, key=score)

        # Fallback for models with free multiples (e.g. flux2-klein-4b, qwen-image-2512)
        if aspect == "16:9":
            return (1280, 720) if tier_l in ("1080p", "2k") else (1024, 576)
        if aspect == "9:16":
            return (720, 1280) if tier_l in ("1080p", "2k") else (576, 1024)
        if aspect == "4:3":
            return (1024, 768)
        return (1024, 1024) if tier_l in ("1080p", "2k") else (768, 768)

    def to_prompt_dict(self) -> dict[str, Any]:
        """Compact representation fed to the small local orchestration LLM."""
        d: dict[str, Any] = {
            "id": self.real_id,
            "alias": self.alias,
            "kind": self.kind,
            "modes": self.modes,
            "mode_max_refs": self.mode_pictures,
            "vram_gb": round(self.vram_mb / 1024.0, 1),
            "typical_s": round(self.typical_s, 1),
            "strengths": self.strengths,
        }
        if self.kind == "video":
            d["min_duration_s"] = round(self.min_duration_s, 3)
            d["max_duration_s"] = round(self.max_duration_s, 3)
            d["fps"] = self.fps
            d["native_audio"] = self.audio
        return d

    def to_api_dict(self) -> dict[str, Any]:
        return {
            **self.to_prompt_dict(),
            "model_id": self.id,
            "enabled": self.enabled,
            "loaded": self.loaded,
            "durations": self.durations,
            "default_size": [self.default_width, self.default_height],
            "speed_switch": self.speed_switch,
            "fast_steps": self.fast_steps,
            "steps_bounds": list(self.steps_bounds) if self.steps_bounds else None,
        }


@dataclass
class CapabilityRegistry:
    images: list[MediaCapability] = field(default_factory=list)
    videos: list[MediaCapability] = field(default_factory=list)
    planner_model_id: str | None = None
    planner_real_id: str | None = None
    planner_backend_id: str | None = None
    planner_direct_url: str | None = None

    @property
    def all_media(self) -> list[MediaCapability]:
        return [*self.images, *self.videos]

    def by_any_id(self, key: str | None) -> MediaCapability | None:
        if not key:
            return None
        low = key.strip().lower()
        for m in self.all_media:
            if m.id == key or m.real_id == key or m.real_id.lower() == low or m.alias.lower() == low:
                return m
        # Partial match fallback (e.g. "minimax-h3" -> "video:minimax-h3")
        for m in self.all_media:
            if low in m.real_id.lower():
                return m
        return None

    def default_image_model(self) -> MediaCapability | None:
        for pref in ("flux2-klein", "z-image-turbo", "qwen-image-2512", "krea2"):
            for m in self.images:
                if pref in m.real_id.lower() and "txt2img" in m.modes:
                    return m
        for m in self.images:
            if "txt2img" in m.modes:
                return m
        return self.images[0] if self.images else None

    def default_video_model(self, *, need_i2v: bool = False, speed_pref: str = "balanced") -> MediaCapability | None:
        cands = [m for m in self.videos if (not need_i2v or any(x in m.modes for x in ("i2v", "r2v", "flf")))]
        if not cands:
            cands = list(self.videos)
        if not cands:
            return None
        # Always prefer unified MiniMax H3 first (4–15s, FL2VA + Ref2VA + native audio)
        for m in cands:
            if "minimax-h3" in m.real_id.lower():
                return m
        if speed_pref == "fast":
            cands.sort(key=lambda m: (m.typical_s, m.vram_mb))
            return cands[0]
        fast_enough = [m for m in cands if m.typical_s < 300] or cands
        for pref in ("ltx-2.3", "wan2.2-i2v-a14b", "wan2.2-ti2v-5b", "wan2.2-t2v-a14b"):
            for m in fast_enough:
                if pref in m.real_id.lower():
                    return m
        return fast_enough[0]


def _extract_cap(m: Model, vmax: float | None) -> MediaCapability | None:
    info = media_svc.media_info(m)
    kind = info.get("kind")
    if kind not in ("image", "video"):
        return None
    # Skip non-generative video tools (upscaler, reverse, video-edit, openjutsu composite profiles)
    modes = list(info.get("modes") or [])
    if kind == "video" and not any(x in modes for x in ("t2v", "i2v", "r2v", "flf")):
        return None
    if kind == "image" and not any(x in modes for x in ("txt2img", "edit", "img2img")):
        return None
    if media_svc.profile_info(m):
        return None

    limits = info.get("limits") or {}
    defaults = info.get("defaults") or {}
    timing = info.get("timing") or {}
    mode_pics = {str(k): int(v or 0) for k, v in (info.get("mode_pictures") or {}).items()}
    max_refs = max([int(info.get("references") or 0), *mode_pics.values(), 0])

    # Extract durations & frame bounds
    raw_durs = [float(x) for x in (limits.get("durations") or []) if isinstance(x, (int, float)) and x > 0]
    if vmax and vmax > 0:
        capped = [d for d in raw_durs if d <= float(vmax) + 0.25]
        if capped:
            raw_durs = capped
    fps_raw = limits.get("fps")
    fps = int(defaults.get("fps") or (fps_raw[0] if isinstance(fps_raw, list) and fps_raw else 24) or 24)
    fb = limits.get("frames")
    frame_bounds = (int(fb[0]), int(fb[1])) if isinstance(fb, list) and len(fb) == 2 else (25, 121)
    frame_step = int(limits.get("frame_step") or fps or 24)

    if kind == "video":
        if raw_durs:
            min_d, max_d = min(raw_durs), max(raw_durs)
        else:
            min_d = round(frame_bounds[0] / max(fps, 1), 3)
            max_d = round(frame_bounds[1] / max(fps, 1), 3)
            if vmax and vmax > 0:
                max_d = min(max_d, float(vmax))
    else:
        min_d, max_d = 0.0, 0.0

    # Resolutions
    res_list: list[tuple[int, int]] = []
    for pair in (limits.get("resolutions") or limits.get("sizes") or []):
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            res_list.append((int(pair[0]), int(pair[1])))

    # Timing
    typ_vals = [
        float(v.get("typical_seconds"))
        for v in timing.values()
        if isinstance(v, dict) and isinstance(v.get("typical_seconds"), (int, float))
    ]
    typical_s = min(typ_vals) if typ_vals else (60.0 if kind == "video" else 20.0)

    # VRAM estimate
    meta = m.meta or {}
    vram_mb = int(meta.get("vram_estimate_mb") or (24000 if kind == "video" else 16000))
    steps_raw = limits.get("steps")
    steps_bounds = (int(steps_raw[0]), int(steps_raw[1])) if isinstance(steps_raw, list) and len(steps_raw) == 2 else None

    return MediaCapability(
        id=m.id,
        real_id=m.real_id,
        alias=m.alias,
        backend_id=m.backend_id,
        kind=kind,
        modes=modes,
        mode_pictures=mode_pics,
        max_refs=max_refs,
        audio=bool(info.get("audio")),
        negative_prompt=bool(info.get("negative_prompt")),
        min_duration_s=min_d,
        max_duration_s=max_d,
        durations=raw_durs,
        fps=fps,
        frame_bounds=frame_bounds,
        frame_step=frame_step,
        steps_bounds=steps_bounds,
        fast_steps=int(info["fast_steps"]) if isinstance(info.get("fast_steps"), int) else None,
        mode_fast_steps={str(k): int(v) for k, v in (info.get("mode_fast_steps") or {}).items() if isinstance(v, int)},
        speed_switch=bool(info.get("speed_switch")),
        resolutions=res_list,
        default_width=int(defaults.get("width") or (864 if kind == "video" else 1024)),
        default_height=int(defaults.get("height") or (480 if kind == "video" else 1024)),
        vram_mb=vram_mb,
        typical_s=typical_s,
        strengths=_hint_for(m.real_id),
        enabled=bool(m.enabled),
        loaded=bool(meta.get("loaded")),
    )


def _probe_direct_planner() -> tuple[str | None, str | None]:
    """Probe an already-resident zero-GPU <=4B OpenAI-compatible local endpoint (e.g. Spark CPU llama-server)."""
    env_url = os.environ.get("SEMECHKA_PLANNER_LLM_URL", "").strip()
    env_model = os.environ.get("SEMECHKA_PLANNER_LLM_MODEL", "").strip()
    if env_url.lower() in ("0", "none", "off", "disabled"):
        return None, None
    urls = [env_url] if env_url else list(DEFAULT_LOCAL_PLANNER_URLS)
    for base in urls:
        base_clean = base.rstrip("/")
        try:
            with urllib.request.urlopen(base_clean + "/models", timeout=0.6) as resp:
                data = _json.loads(resp.read().decode("utf-8", "replace"))
            models = data.get("data") or data.get("models") or []
            for item in models:
                mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
                if not mid:
                    continue
                low = mid.lower()
                if env_model and env_model.lower() in low:
                    return base_clean, mid
                if any(p in low for p in ("4b", "3b", "2b", "1.5b", "1b", "0.8b")):
                    return base_clean, mid
            if env_model:
                return base_clean, env_model
        except Exception:
            continue
    return None, None


def discover_planner_llm(s) -> tuple[str | None, str | None, str | None, str | None]:
    """Find the best lightweight local LLM (<=4B parameters):
    1. Prefer an already-resident zero-GPU CPU <=4B OpenAI-compatible endpoint (0 extra GPU VRAM).
    2. Otherwise use a <=4B local chat model registered in Semechka's database."""
    direct_url, direct_model = _probe_direct_planner()
    if direct_url and direct_model:
        return None, direct_model, None, direct_url

    rows = list(
        s.execute(
            select(Model, Backend)
            .join(Backend, Backend.id == Model.backend_id)
            .where(Backend.enabled == True, Model.available == True)  # noqa: E712
        ).all()
    )
    chat_candidates: list[tuple[Model, Backend]] = []
    for m, b in rows:
        caps = m.capabilities or []
        if "chat" in caps and b.adapter in ("llamacpp", "openai_compat", "ollama"):
            chat_candidates.append((m, b))
    for pref in PREFERRED_PLANNER_IDS:
        for m, b in chat_candidates:
            if pref in (m.real_id or "").lower():
                return m.id, m.real_id, b.id, None
    # Fallback: any <=4B chat model
    for m, b in chat_candidates:
        low = f"{m.real_id} {m.alias}".lower()
        if any(k in low for k in ("4b", "3b", "2b", "1.5b", "1b", "0.8b")):
            return m.id, m.real_id, b.id, None
    # Final fallback: any enabled local chat model
    for m, b in chat_candidates:
        if m.enabled:
            return m.id, m.real_id, b.id, None
    if chat_candidates:
        m, b = chat_candidates[0]
        return m.id, m.real_id, b.id, None
    return None, None, None, None


def build_registry(st, s, principal=None, *, include_installed: bool = True) -> CapabilityRegistry:
    """Build the live capability registry from Semechka's database.
    When ``principal`` is provided, uses ``services.accessible_models`` for enabled models; when ``include_installed``
    is True, also includes available installed models on enabled media backends (deduplicated by real_id) so the
    orchestrator can leverage mixed-model pipelines (e.g. FLUX + MiniMax H3 + LTX-2.3 + Wan 2.2) cleanly."""
    vmax = st.settings.value_for(s, "media.video_max_seconds", principal) if principal else st.settings.deployment(s, "media.video_max_seconds")
    reg = CapabilityRegistry()
    seen_real: set[str] = set()

    def _add(m: Model) -> None:
        if m.real_id in seen_real:
            return
        cap = _extract_cap(m, vmax)
        if cap is None:
            return
        seen_real.add(m.real_id)
        if cap.kind == "image":
            reg.images.append(cap)
        else:
            reg.videos.append(cap)

    if principal is not None:
        for kind in ("image", "video"):
            for m, _b in services.accessible_models(s, principal, st, kind):
                _add(m)

    if include_installed or principal is None:
        rows = list(
            s.execute(
                select(Model)
                .join(Backend, Backend.id == Model.backend_id)
                .where(Backend.enabled == True, Model.available == True)  # noqa: E712
                .order_by(Model.enabled.desc(), Model.pinned.desc(), Model.alias.asc())
            ).scalars()
        )
        for m in rows:
            if (m.real_id or "").startswith(("image:", "video:")):
                _add(m)

    reg.planner_model_id, reg.planner_real_id, reg.planner_backend_id, reg.planner_direct_url = discover_planner_llm(s)
    return reg
