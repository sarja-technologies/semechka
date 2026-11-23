"""Structured AI Film Planner: converts one natural-language film brief into a validated, dependency-aware
production plan (continuity bible + reference images + multi-shot timeline + model rationales).

Architecture (Requirement 2 & 11):
1. Calls the smallest capable local LLM (Qwen3-4B-Instruct-2507 on Spark LLM router) with the live
   CapabilityRegistry injected into the system prompt.
2. Validates the returned JSON strictly against real installed model limits (modes, durations, reference caps,
   DAG acyclicity, model policy).
3. If validation finds any violations, feeds the exact machine-readable errors back to the planner for up to
   MAX_REPAIR_ATTEMPTS (2) bounded self-correction passes.
4. Runs a deterministic normalizer that snaps durations to exact valid frame ladders, picks aspect-correct
   resolutions from each model's real supported sizes, and guarantees no invalid configuration can ever enter
   the execution queue."""
from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

import httpx

from .backends_svc import adapter_for
from .film_registry import CapabilityRegistry, MediaCapability
from .models import Backend

log = logging.getLogger("semechka.film_planner")

MAX_REPAIR_ATTEMPTS = 1
VALID_TRANSITIONS = {"cut", "crossfade", "fadeblack"}
ALLOWED_OUTPUT_FPS = (24, 30, 48, 60)
ALLOWED_RESOLUTIONS = ("768p", "1080p", "2K")


def _build_system_prompt(
    reg: CapabilityRegistry,
    *,
    target_duration_s: float,
    aspect: str,
    resolution: str,
    output_fps: int,
    speed_pref: str,
    model_policy: str,
    user_ref_ids: list[str],
) -> str:
    # Keep the live model payload compact (crucial for fast <=4B CPU planner latency)
    selected_models: list[MediaCapability] = []
    forced_v = reg.by_any_id(model_policy) if model_policy and model_policy != "auto" else None
    if forced_v is not None:
        selected_models.append(forced_v)
    else:
        vids = sorted(
            reg.videos,
            key=lambda m: (
                0 if "minimax-h3" in m.real_id.lower() else 1,
                0 if "ltx" in m.real_id.lower() else 1,
                m.typical_s,
            ),
        )
        selected_models.extend(vids[:3])
    imgs = sorted(
        reg.images,
        key=lambda m: (
            0 if any(k in m.real_id.lower() for k in ("flux2-klein", "z-image-turbo")) else 1,
            m.typical_s,
        ),
    )
    selected_models.extend(imgs[:2])

    models_payload = [
        {
            "id": m.real_id,
            "kind": m.kind,
            "modes": m.modes,
            "min_s": m.min_duration_s,
            "max_s": m.max_duration_s,
            "max_refs": m.max_refs,
            "audio": m.audio,
        }
        for m in selected_models
    ]
    max_clip_s = max((m.max_duration_s for m in reg.videos), default=15.0)
    # Sweet spot for H3 long-form films is 6–10s per shot (good pacing, high visual coherence, fast GB10 turnarounds)
    ideal_shot_s = min(max_clip_s, 10.0 if target_duration_s >= 45.0 else 6.0)
    rec_shots = max(2, round(target_duration_s / max(4.0, ideal_shot_s)))

    policy_note = (
        f"USER MODEL POLICY: Use ONLY video model '{model_policy}' for all video shots."
        if model_policy != "auto"
        else "USER MODEL POLICY: Auto — prefer unified 'video:minimax-h3' for all video shots (supports 4–15s, FL2VA first/last-frame chaining, Ref2VA multi-reference identity lock, and native audio)."
    )
    speed_note = {
        "fast": "SPEED PRIORITY: FAST. Prefer video:minimax-h3 (fast 8-step turbo) and fast reference images (flux2-klein-4b / z-image-turbo). AVOID slow models (>300s/clip like hunyuanvideo-1.5).",
        "balanced": "SPEED PRIORITY: BALANCED. Prefer video:minimax-h3 for cohesive multi-shot continuity and native audio. Avoid >300s/clip models unless explicitly requested.",
        "quality": "SPEED PRIORITY: QUALITY. Prioritize visual fidelity, cinematography, and hero reference-to-video consistency across shots.",
    }.get(speed_pref, "")

    user_refs_note = (
        f"USER-PROVIDED VISUAL/AUDIO REFERENCE ASSETS (already in Library, may be referenced directly as 'user_ref_1'..'user_ref_{len(user_ref_ids)}'): "
        + ", ".join(f"user_ref_{i + 1}" for i in range(len(user_ref_ids)))
        if user_ref_ids
        else "No user-uploaded reference assets provided; create 1-2 hero reference images in 'references' only when a recurring character/vehicle needs identity lock across non-continuous cuts, OR chain continuous shots via chain_from_prev_last_frame=true."
    )

    return f"""You are the AI Film Director & Orchestrator for Semechka Video Studio.
Convert the user's film prompt into a STRICT JSON production plan using ONLY the installed models listed below.
Think like a cinematographer: plan compelling story progression, shot composition, camera motion, lighting consistency, character/object continuity, audio/soundtrack atmosphere, and crisp transitions.

OUTPUT FORMAT:
Return ONLY a single valid JSON object (no markdown fences, no commentary) matching this exact schema:
{{
  "title": "Short cinematic film title",
  "target_duration_s": {target_duration_s},
  "continuity_bible": {{
    "subjects": ["Detailed consistent visual description of each recurring character, vehicle, or hero object"],
    "locations": ["Consistent environment, architecture, weather, time of day"],
    "visual_style": "Film stock / lens / cinematography style",
    "lighting": "Consistent lighting and color palette",
    "audio_mood": "Consistent ambient soundscape, dialogue/SFX cues, and musical atmosphere"
  }},
  "references": [
    {{
      "id": "ref_1",
      "label": "Hero Subject Reference",
      "model_id": "<installed image model id>",
      "mode": "txt2img",
      "prompt": "Detailed clean visual reference prompt matching continuity_bible",
      "depends_on": []
    }}
  ],
  "shots": [
    {{
      "id": "shot_1",
      "title": "Beat title",
      "duration_s": 10.0,
      "model_id": "<installed video model id>",
      "mode": "t2v",
      "prompt": "Rich cinematic shot prompt incorporating continuity_bible details, subject action, camera move, lighting, and audio cues",
      "negative_prompt": "",
      "camera": "e.g. Low anamorphic tracking shot gliding through wet neon streets",
      "audio_cue": "e.g. Distant rain, low synth drone, soft footsteps",
      "continuity_method": "establishing | chain_last_frame | ref_identity | scene_cut",
      "transition_in": "cut",
      "source_ref": null,
      "reference_ids": [],
      "chain_from_prev_last_frame": false,
      "rationale": "Why this shot mode and continuity method serve the scene"
    }}
  ]
}}

STRICT ENGINEERING RULES (violations will be rejected):
1. Target total duration is EXACTLY {target_duration_s}s at {aspect}, {resolution}, {output_fps} FPS. Plan approximately {rec_shots} shots (each between 4s and the model's max_duration_s) whose durations sum to {target_duration_s}s!
2. NEVER set a shot's duration_s above its model's max_duration_s or below its min_duration_s!
3. Every model_id MUST be an exact 'id' from INSTALLED MODELS below. Never invent models.
4. Every shot's 'mode' MUST be in that model's 'modes' list:
   - mode == "t2v": source_ref=null, reference_ids=[], chain_from_prev_last_frame=false.
   - mode == "i2v": EITHER source_ref is a valid reference id OR chain_from_prev_last_frame=true (for continuous action from previous shot's last frame). reference_ids=[].
   - mode == "r2v": reference_ids is a non-empty list of valid reference ids (<= mode_max_refs["r2v"]). source_ref=null. Use `<Picture 1>` etc. in prompt when referencing images.
   - mode == "flf": reference_ids has 2 valid reference ids (first & last frame).
5. Use chain_from_prev_last_frame=true (mode="i2v") whenever consecutive shots continue the same physical space/motion, and use hero references (mode="r2v" or "i2v") across scene cuts so characters and environments stay recognizable.
6. Use straight cinematic cuts ("cut") as the default transition_in; use "crossfade" or "fadeblack" only for deliberate time/scene transitions.
7. Keep all video shots on the same model (video:minimax-h3) to maximize visual consistency and avoid GPU reload overhead.
8. {policy_note}
9. {speed_note}
10. {user_refs_note}

INSTALLED MODELS (live capability registry):
{json.dumps(models_payload, separators=(",", ":"))}"""


def _extract_json(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    # Strip <think>...</think> blocks if any model emits reasoning tags
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.DOTALL).strip()
    if s.startswith("```"):
        parts = s.split("\n", 1)
        s = parts[1] if len(parts) > 1 else s[3:]
        if "```" in s:
            s = s.rsplit("```", 1)[0]
        s = s.strip()
    # Locate outermost JSON object
    first = s.find("{")
    last = s.rfind("}")
    if first >= 0 and last > first:
        s = s[first : last + 1]
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError("Planner output must be a JSON object.")
    return obj


def validate_plan(
    plan: dict[str, Any],
    reg: CapabilityRegistry,
    *,
    target_duration_s: float,
    model_policy: str = "auto",
    user_ref_keys: set[str] | None = None,
) -> list[str]:
    """Deterministically verify every schema, capability, duration, conditioning, and DAG rule."""
    errors: list[str] = []
    if not isinstance(plan, dict):
        return ["Plan must be a JSON object."]

    refs = plan.get("references")
    if refs is None:
        refs = []
    if not isinstance(refs, list):
        errors.append("'references' must be a list.")
        refs = []

    shots = plan.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("'shots' must be a non-empty list of planned shots.")
        return errors

    valid_ref_ids: set[str] = set(user_ref_keys or set())
    seen_ref_ids: set[str] = set()
    ref_deps: dict[str, list[str]] = {}

    for idx, r in enumerate(refs):
        if not isinstance(r, dict):
            errors.append(f"references[{idx}] must be an object.")
            continue
        rid = str(r.get("id") or "").strip()
        if not rid:
            errors.append(f"references[{idx}] is missing 'id'.")
            continue
        if rid in seen_ref_ids:
            errors.append(f"Duplicate reference id '{rid}'.")
        seen_ref_ids.add(rid)
        valid_ref_ids.add(rid)
        cap = reg.by_any_id(r.get("model_id"))
        if cap is None or cap.kind != "image":
            errors.append(f"Reference '{rid}' uses invalid image model '{r.get('model_id')}'.")
        else:
            rmode = str(r.get("mode") or "txt2img")
            if rmode not in cap.modes:
                errors.append(f"Reference '{rid}' mode '{rmode}' is not supported by {cap.real_id} (supported: {cap.modes}).")
        if not str(r.get("prompt") or "").strip():
            errors.append(f"Reference '{rid}' has an empty prompt.")
        deps = [str(d) for d in (r.get("depends_on") or []) if d]
        ref_deps[rid] = deps

    # Check reference DAG for cycles or missing parents
    for rid, deps in ref_deps.items():
        for d in deps:
            if d == rid:
                errors.append(f"Reference '{rid}' cannot depend on itself.")
            elif d not in valid_ref_ids:
                errors.append(f"Reference '{rid}' depends on unknown reference '{d}'.")

    # Resolve model policy constraint if a single model was requested
    forced_cap: MediaCapability | None = None
    if model_policy and model_policy != "auto":
        forced_cap = reg.by_any_id(model_policy)

    total_dur = 0.0
    seen_shot_ids: set[str] = set()
    for idx, sh in enumerate(shots):
        if not isinstance(sh, dict):
            errors.append(f"shots[{idx}] must be an object.")
            continue
        sid = str(sh.get("id") or f"shot_{idx + 1}").strip()
        if sid in seen_shot_ids:
            errors.append(f"Duplicate shot id '{sid}'.")
        seen_shot_ids.add(sid)

        cap = reg.by_any_id(sh.get("model_id"))
        if cap is None or cap.kind != "video":
            errors.append(f"Shot '{sid}' uses invalid video model '{sh.get('model_id')}'.")
            continue
        if forced_cap is not None and cap.id != forced_cap.id:
            errors.append(f"Shot '{sid}' used '{cap.real_id}' but user requested single model '{forced_cap.real_id}'.")

        mode = str(sh.get("mode") or "t2v").strip().lower()
        if mode not in cap.modes:
            errors.append(f"Shot '{sid}' mode '{mode}' is not supported by {cap.real_id} (supported: {cap.modes}).")

        try:
            dur = float(sh.get("duration_s") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        if dur < cap.min_duration_s - 0.05 or dur > cap.max_duration_s + 0.05:
            errors.append(
                f"Shot '{sid}' duration_s={dur} is outside {cap.real_id}'s supported range [{cap.min_duration_s}, {cap.max_duration_s}]. Split long scenes into multiple shots."
            )
        total_dur += max(0.0, dur)

        src_ref = sh.get("source_ref")
        ref_ids = [str(x) for x in (sh.get("reference_ids") or []) if x]
        chain_prev = bool(sh.get("chain_from_prev_last_frame"))

        if mode == "t2v":
            if src_ref or ref_ids or chain_prev:
                errors.append(f"Shot '{sid}' uses mode='t2v' so source_ref must be null, reference_ids must be [], and chain_from_prev_last_frame must be false (use mode='i2v' or 'r2v' on a supporting model instead).")
        elif mode == "i2v":
            if chain_prev and idx == 0:
                errors.append(f"Shot '{sid}' is the first shot and cannot set chain_from_prev_last_frame=true.")
            if not src_ref and not chain_prev:
                errors.append(f"Shot '{sid}' uses mode='i2v' and requires either source_ref or chain_from_prev_last_frame=true.")
            if src_ref and src_ref not in valid_ref_ids:
                errors.append(f"Shot '{sid}' references unknown source_ref '{src_ref}'.")
            if cap.max_refs_for("i2v") < 1:
                errors.append(f"Shot '{sid}' model {cap.real_id} does not accept an i2v source image.")
        elif mode == "r2v":
            max_r = cap.max_refs_for("r2v")
            if not ref_ids:
                errors.append(f"Shot '{sid}' uses mode='r2v' and requires at least one id in reference_ids.")
            elif len(ref_ids) > max_r:
                errors.append(f"Shot '{sid}' passes {len(ref_ids)} references but {cap.real_id} supports at most {max_r}.")
            for rid in ref_ids:
                if rid not in valid_ref_ids:
                    errors.append(f"Shot '{sid}' references unknown reference_id '{rid}'.")
        elif mode == "flf":
            for rid in ref_ids:
                if rid not in valid_ref_ids:
                    errors.append(f"Shot '{sid}' references unknown reference_id '{rid}'.")

        if not str(sh.get("prompt") or "").strip():
            errors.append(f"Shot '{sid}' has an empty prompt.")

    tol = max(2.5, target_duration_s * 0.18)
    if abs(total_dur - target_duration_s) > tol:
        errors.append(
            f"Total planned duration is {total_dur:.1f}s, which differs from target {target_duration_s:.1f}s by more than +-18%. Add or adjust shots so the sum is close to {target_duration_s:.1f}s."
        )

    return errors


def _net_timeline_duration(shots: list[dict[str, Any]]) -> float:
    """Compute exact assembled timeline runtime accounting for crossfade/fadeblack overlap."""
    total = 0.0
    prev_dur = 0.0
    for idx, sh in enumerate(shots):
        dur = float(sh["duration_s"])
        tr = str(sh.get("transition_in") or "cut").lower()
        overlap = 0.0
        if idx > 0 and tr in ("crossfade", "fadeblack"):
            overlap = round(min(0.4, prev_dur * 0.25, dur * 0.25), 3)
        total += dur - overlap
        prev_dur = dur
    return round(total, 3)


def _enforce_exact_duration(
    norm_shots: list[dict[str, Any]],
    reg: CapabilityRegistry,
    fallback_vid: MediaCapability,
    target_duration_s: float,
) -> list[dict[str, Any]]:
    """Adjust shot durations within each model's real [min_duration_s, max_duration_s] bounds so the
    assembled timeline matches target_duration_s EXACTLY (accounting for transition overlaps)."""
    if not norm_shots or target_duration_s <= 0:
        return norm_shots

    def bounds_for(sh: dict[str, Any]) -> tuple[float, float]:
        cap = reg.by_any_id(sh.get("model_id")) or fallback_vid
        return float(cap.min_duration_s or 4.0), float(cap.max_duration_s or 15.0)

    # First ensure we have enough shots to reach target_duration_s without exceeding max_duration_s
    for _ in range(30):
        net = _net_timeline_duration(norm_shots)
        diff = round(target_duration_s - net, 2)
        if abs(diff) <= 0.02:
            break
        if diff > 0:
            # Try growing existing shots up to their model's max_duration_s
            grew = False
            for sh in norm_shots:
                if diff <= 0.02:
                    break
                _, hi = bounds_for(sh)
                room = round(hi - float(sh["duration_s"]), 2)
                if room >= 0.05:
                    add = round(min(diff, room), 2)
                    sh["duration_s"] = round(float(sh["duration_s"]) + add, 2)
                    diff = round(diff - add, 2)
                    grew = True
            if diff > 0.02 and not grew and len(norm_shots) < 40:
                last = norm_shots[-1]
                cap = reg.by_any_id(last["model_id"]) or fallback_vid
                lo, hi = float(cap.min_duration_s or 4.0), float(cap.max_duration_s or 15.0)
                # If all shots are already at cap.max_duration_s and only a tiny crossfade overlap (< 1.0s) remains, do not invent an extra shot
                if diff < 1.0 and sum(float(s["duration_s"]) for s in norm_shots) >= target_duration_s - 0.05:
                    break
                if diff < lo:
                    # Borrow time from the longest existing shot so the new shot is >= lo
                    borrow_need = round(lo - diff, 2)
                    for sh in sorted(norm_shots, key=lambda x: -float(x["duration_s"])):
                        s_lo, _ = bounds_for(sh)
                        spare = round(float(sh["duration_s"]) - s_lo, 2)
                        if spare >= 0.1:
                            take = round(min(borrow_need, spare), 2)
                            sh["duration_s"] = round(float(sh["duration_s"]) - take, 2)
                            borrow_need = round(borrow_need - take, 2)
                            diff = round(diff + take, 2)
                        if borrow_need <= 0.01:
                            break
                new_dur = round(max(lo, min(hi, diff)), 2)
                use_chain = "i2v" in cap.modes
                norm_shots.append({
                    **last,
                    "id": f"shot_{len(norm_shots) + 1}",
                    "title": f"Closing Beat {len(norm_shots) + 1}",
                    "duration_s": new_dur,
                    "mode": "i2v" if use_chain else ("t2v" if "t2v" in cap.modes else last["mode"]),
                    "source_ref": None if use_chain else last["source_ref"],
                    "reference_ids": [] if use_chain else last["reference_ids"],
                    "chain_from_prev_last_frame": use_chain,
                    "continuity_method": "chain_last_frame" if use_chain else "scene_cut",
                    "transition_in": "cut",
                    "rationale": f"Continuation beat on {cap.alias} to match exact {target_duration_s:g}s runtime.",
                })
        else:
            # Over target: trim smoothly from the longest shots down to min_duration_s
            excess = round(-diff, 2)
            trimmed = False
            for sh in sorted(norm_shots, key=lambda x: -float(x["duration_s"])):
                if excess <= 0.02:
                    break
                lo, _ = bounds_for(sh)
                spare = round(float(sh["duration_s"]) - lo, 2)
                if spare >= 0.05:
                    cut = round(min(excess, spare), 2)
                    sh["duration_s"] = round(float(sh["duration_s"]) - cut, 2)
                    excess = round(excess - cut, 2)
                    trimmed = True
            if excess > 0.02 and not trimmed and len(norm_shots) > 1:
                norm_shots.pop()
            elif not trimmed:
                break

    # Clean up sequential IDs
    for idx, sh in enumerate(norm_shots):
        sh["id"] = f"shot_{idx + 1}"
    return norm_shots


def normalize_plan(
    plan: dict[str, Any],
    reg: CapabilityRegistry,
    *,
    brief: str,
    target_duration_s: float,
    aspect: str,
    resolution: str,
    output_fps: int = 24,
    speed_pref: str = "balanced",
    model_policy: str = "auto",
    user_ref_map: dict[str, str] | None = None,
    user_attachments: list[dict[str, str]] | None = None,
    soundtrack_asset_id: str | None = None,
) -> dict[str, Any]:
    """Deterministically normalize a plan so every single model, mode, duration, frame count, resolution,
    conditioning input, and dependency edge is 100% valid against the live installed capabilities."""
    user_ref_map = dict(user_ref_map or {})
    output_fps = int(output_fps) if int(output_fps or 24) in ALLOWED_OUTPUT_FPS else 24
    resolution = "2K" if str(resolution or "768p").lower() == "2k" else (resolution if resolution in ALLOWED_RESOLUTIONS else "768p")
    forced_cap = reg.by_any_id(model_policy) if model_policy and model_policy != "auto" else None
    fallback_vid = forced_cap or reg.default_video_model(speed_pref=speed_pref)
    fallback_img = reg.default_image_model()
    if fallback_vid is None:
        raise ValueError("No generative video models are installed or available on this server.")

    bible_raw = plan.get("continuity_bible") if isinstance(plan.get("continuity_bible"), dict) else {}
    bible = {
        "subjects": [str(x).strip() for x in (bible_raw.get("subjects") or []) if str(x).strip()][:12],
        "locations": [str(x).strip() for x in (bible_raw.get("locations") or []) if str(x).strip()][:8],
        "visual_style": str(bible_raw.get("visual_style") or "Cinematic 35mm film, natural motion, consistent color grade").strip(),
        "lighting": str(bible_raw.get("lighting") or "Consistent atmospheric lighting across cuts").strip(),
        "audio_mood": str(bible_raw.get("audio_mood") or "Cohesive cinematic ambience and naturalistic sound design").strip(),
    }

    # Normalize references
    norm_refs: list[dict[str, Any]] = []
    valid_ref_ids: set[str] = set(user_ref_map.keys())
    for idx, r in enumerate(plan.get("references") or []):
        if not isinstance(r, dict) or fallback_img is None:
            continue
        rid = str(r.get("id") or f"ref_{idx + 1}").strip()
        cap = reg.by_any_id(r.get("model_id"))
        if cap is None or cap.kind != "image":
            cap = fallback_img
        rmode = str(r.get("mode") or "txt2img").strip().lower()
        if rmode not in cap.modes:
            rmode = "txt2img" if "txt2img" in cap.modes else cap.modes[0]
        deps = [str(d) for d in (r.get("depends_on") or []) if str(d) in valid_ref_ids and str(d) != rid]
        if rmode == "txt2img":
            deps = []
        w, h = cap.pick_resolution(aspect, resolution)
        norm_refs.append({
            "id": rid,
            "label": str(r.get("label") or f"Reference {idx + 1}").strip()[:120],
            "model_id": cap.id,
            "model_real_id": cap.real_id,
            "model_alias": cap.alias,
            "mode": rmode,
            "prompt": str(r.get("prompt") or brief[:300]).strip()[:2000],
            "width": w,
            "height": h,
            "depends_on": deps,
            "est_vram_mb": cap.vram_mb,
            "est_seconds": round(cap.typical_s, 1),
        })
        valid_ref_ids.add(rid)

    # Normalize shots (splitting any over-length shot cleanly into sub-shots <= cap.max_duration_s)
    norm_shots: list[dict[str, Any]] = []
    raw_shots = plan.get("shots") or []
    shot_counter = 0

    for raw_idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            continue
        cap = forced_cap or reg.by_any_id(sh.get("model_id"))
        if cap is None or cap.kind != "video":
            cap = fallback_vid

        req_mode = str(sh.get("mode") or "t2v").strip().lower()
        src_ref = str(sh.get("source_ref")).strip() if sh.get("source_ref") else None
        if src_ref and src_ref not in valid_ref_ids:
            src_ref = None
        ref_ids = [str(x).strip() for x in (sh.get("reference_ids") or []) if str(x).strip() in valid_ref_ids]
        chain_prev = bool(sh.get("chain_from_prev_last_frame")) and len(norm_shots) > 0

        # Auto-align mode with conditioning inputs and model capabilities
        if req_mode not in cap.modes:
            if (src_ref or chain_prev) and "i2v" in cap.modes:
                req_mode = "i2v"
            elif ref_ids and "r2v" in cap.modes:
                req_mode = "r2v"
            elif "t2v" in cap.modes:
                req_mode = "t2v"
            else:
                req_mode = cap.modes[0]

        if req_mode == "t2v":
            # If planner linked a reference on a model that ALSO supports i2v/r2v, upgrade mode instead of dropping continuity!
            if src_ref and "i2v" in cap.modes:
                req_mode = "i2v"
            elif ref_ids and "r2v" in cap.modes:
                req_mode = "r2v"
            else:
                src_ref = None
                ref_ids = []
                chain_prev = False

        if req_mode == "i2v":
            ref_ids = []
            if not src_ref and not chain_prev:
                if norm_refs:
                    src_ref = norm_refs[0]["id"]
                elif len(norm_shots) > 0:
                    chain_prev = True
                elif "t2v" in cap.modes:
                    req_mode = "t2v"
        elif req_mode == "r2v":
            src_ref = None
            chain_prev = False
            max_r = max(1, cap.max_refs_for("r2v"))
            ref_ids = ref_ids[:max_r]
            if not ref_ids:
                if norm_refs:
                    ref_ids = [norm_refs[0]["id"]]
                elif "t2v" in cap.modes:
                    req_mode = "t2v"
        elif req_mode == "flf":
            max_f = max(1, cap.max_refs_for("flf"))
            ref_ids = ref_ids[:max_f]
            if len(ref_ids) < 2:
                if src_ref or ref_ids:
                    req_mode = "i2v" if "i2v" in cap.modes else ("t2v" if "t2v" in cap.modes else cap.modes[0])
                    if req_mode == "i2v":
                        src_ref = src_ref or ref_ids[0]
                        ref_ids = []
                    else:
                        src_ref = None
                        ref_ids = []
                elif "t2v" in cap.modes:
                    req_mode = "t2v"

        try:
            req_dur = float(sh.get("duration_s") or 5.0)
        except (TypeError, ValueError):
            req_dur = 5.0
        req_dur = max(cap.min_duration_s, req_dur)

        # Split over-length beats cleanly into <= cap.max_duration_s sub-shots
        n_parts = max(1, math.ceil(req_dur / max(cap.max_duration_s, 1.0)))
        part_dur = req_dur / n_parts
        w, h = cap.pick_resolution(aspect, resolution)
        tr_in = str(sh.get("transition_in") or "cut").strip().lower()
        if tr_in not in VALID_TRANSITIONS:
            tr_in = "cut"

        for p_idx in range(n_parts):
            shot_counter += 1
            snapped = cap.snap_duration(part_dur)
            p_mode = req_mode
            p_src = src_ref
            p_refs = list(ref_ids)
            p_chain = chain_prev
            if p_idx > 0:
                tr_in_part = "cut"
                # Sub-shot continuation chains from previous sub-shot's last frame if model supports i2v
                if "i2v" in cap.modes:
                    p_mode = "i2v"
                    p_src = None
                    p_refs = []
                    p_chain = True
            else:
                tr_in_part = "cut" if len(norm_shots) == 0 else tr_in

            speed_arg = "fast" if (cap.speed_switch and speed_pref in ("fast", "balanced")) else ("quality" if cap.speed_switch else None)
            base_prompt = str(sh.get("prompt") or brief[:300]).strip()
            if p_idx > 0:
                base_prompt = f"{base_prompt} (continuous action beat {p_idx + 1}/{n_parts})"

            norm_shots.append({
                "id": f"shot_{shot_counter}",
                "title": (f"{str(sh.get('title') or f'Shot {raw_idx + 1}').strip()} ({p_idx + 1}/{n_parts})" if n_parts > 1 else str(sh.get("title") or f"Shot {shot_counter}").strip())[:140],
                "duration_s": round(float(snapped), 2),
                "model_id": cap.id,
                "model_real_id": cap.real_id,
                "model_alias": cap.alias,
                "mode": p_mode,
                "prompt": base_prompt[:2500],
                "negative_prompt": str(sh.get("negative_prompt") or "").strip()[:600] if cap.negative_prompt else "",
                "camera": str(sh.get("camera") or "Cinematic tracking camera").strip()[:160],
                "audio_cue": str(sh.get("audio_cue") or "").strip()[:240],
                "continuity_method": str(sh.get("continuity_method") or ("chain_last_frame" if p_chain else ("ref_identity" if (p_refs or p_src) else ("establishing" if shot_counter == 1 else "scene_cut")))).strip()[:40],
                "transition_in": tr_in_part,
                "source_ref": p_src,
                "reference_ids": p_refs,
                "chain_from_prev_last_frame": p_chain,
                "width": w,
                "height": h,
                "fps": cap.fps,
                "output_fps": output_fps,
                "speed": speed_arg,
                "rationale": str(sh.get("rationale") or f"Selected {cap.alias} ({p_mode}) for {cap.strengths}.").strip()[:300],
                "est_vram_mb": cap.vram_mb,
                "est_seconds": round(cap.typical_s * max(0.4, snapped / max(cap.max_duration_s, 1.0)), 1),
            })

    # Enforce exact requested film runtime (accounting for crossfade/fadeblack transition overlaps)
    norm_shots = _enforce_exact_duration(norm_shots, reg, fallback_vid, target_duration_s)
    planned_net_s = _net_timeline_duration(norm_shots)

    est_total_s = round(sum(r["est_seconds"] for r in norm_refs) + sum(s["est_seconds"] for s in norm_shots), 1)
    peak_vram_mb = max([*(r["est_vram_mb"] for r in norm_refs), *(s["est_vram_mb"] for s in norm_shots), 0])

    return {
        "title": str(plan.get("title") or brief[:54].strip() or "AI Film Production").strip()[:140],
        "target_duration_s": round(target_duration_s, 2),
        "planned_duration_s": round(planned_net_s, 2),
        "aspect": aspect,
        "resolution": resolution,
        "output_fps": output_fps,
        "speed_pref": speed_pref,
        "model_policy": model_policy,
        "user_references": user_ref_map,
        "user_attachments": list(user_attachments or []),
        "soundtrack_asset_id": soundtrack_asset_id,
        "continuity_bible": bible,
        "references": norm_refs,
        "shots": norm_shots,
        "estimates": {
            "total_nodes": len(norm_refs) + len(norm_shots) + 1,
            "reference_count": len(norm_refs),
            "shot_count": len(norm_shots),
            "est_generation_seconds": est_total_s,
            "peak_vram_mb": peak_vram_mb,
        },
    }


def _heuristic_fallback_plan(
    reg: CapabilityRegistry,
    *,
    brief: str,
    target_duration_s: float,
    speed_pref: str,
    model_policy: str,
) -> dict[str, Any]:
    """Fallback structured plan when no local LLM is reachable."""
    forced = reg.by_any_id(model_policy) if model_policy != "auto" else None
    vid_i2v = forced or reg.default_video_model(need_i2v=True, speed_pref=speed_pref)
    vid_t2v = forced or reg.default_video_model(need_i2v=False, speed_pref=speed_pref)
    img_cap = reg.default_image_model()
    assert vid_t2v is not None

    refs = []
    if img_cap and vid_i2v and any(m in vid_i2v.modes for m in ("i2v", "r2v")):
        refs.append({
            "id": "ref_1",
            "label": "Hero Subject Reference",
            "model_id": img_cap.real_id,
            "mode": "txt2img",
            "prompt": f"Cinematic keyframe reference for: {brief}. Sharp focus, detailed lighting, clean composition.",
            "depends_on": [],
        })

    ideal = min(vid_t2v.max_duration_s, 10.0 if target_duration_s >= 45.0 else 6.0)
    n_shots = max(2, min(24, round(target_duration_s / max(4.0, ideal))))
    per_shot = round(target_duration_s / n_shots, 2)
    beat_labels = ["Establishing Shot", "World & Atmosphere", "Hero Introduction", "Rising Momentum", "Dynamic Progression", "Climax Sequence", "Closing Reveal"]
    camera_moves = [
        "Slow wide aerial establishing dolly",
        "Gliding medium tracking shot",
        "Intimate push-in on hero subject",
        "Dynamic lateral tracking shot",
        "Sweeping low-angle arc",
        "Slow cinematic pull-back reveal",
    ]
    shots = []
    for i in range(n_shots):
        cap = vid_i2v if (i > 0 and vid_i2v is not None) else vid_t2v
        use_chain = i > 0 and "i2v" in cap.modes
        use_ref = bool(refs) and i > 0 and not use_chain and ("i2v" in cap.modes or "r2v" in cap.modes)
        mode = "i2v" if use_chain else (("i2v" if "i2v" in cap.modes else "r2v") if use_ref else ("t2v" if "t2v" in cap.modes else cap.modes[0]))
        beat = beat_labels[min(i, len(beat_labels) - 1)]
        cam = camera_moves[i % len(camera_moves)]
        shots.append({
            "id": f"shot_{i + 1}",
            "title": f"{beat} ({i + 1}/{n_shots})",
            "duration_s": max(cap.min_duration_s, min(cap.max_duration_s, per_shot)),
            "model_id": cap.real_id,
            "mode": mode,
            "prompt": f"{beat}: {brief}. {cam}. Consistent lighting, cinematic framing, smooth continuous motion, rich ambient audio.",
            "camera": cam,
            "audio_cue": "Continuous cinematic ambience matching the visual scene",
            "continuity_method": "chain_last_frame" if use_chain else ("ref_identity" if use_ref else "establishing"),
            "transition_in": "cut",
            "source_ref": "ref_1" if (use_ref and mode == "i2v") else None,
            "reference_ids": ["ref_1"] if (use_ref and mode == "r2v") else [],
            "chain_from_prev_last_frame": use_chain,
            "rationale": f"Deterministic structured shot plan using {cap.alias} ({mode}).",
        })

    return {
        "title": brief[:54].strip() or "AI Film Production",
        "target_duration_s": target_duration_s,
        "continuity_bible": {
            "subjects": [brief[:160]],
            "locations": ["Consistent primary setting from brief"],
            "visual_style": "Cinematic 35mm film look",
            "lighting": "Cohesive dramatic lighting",
            "audio_mood": "Atmospheric cinematic soundscape",
        },
        "references": refs,
        "shots": shots,
    }


async def _call_direct_planner_llm(direct_url: str, model_id: str, messages: list[dict[str, str]]) -> str:
    """Call an already-resident zero-GPU local OpenAI-compatible <=4B LLM (e.g. Spark CPU llama-server)."""
    payload = {
        "model": model_id,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 1800,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    async with httpx.AsyncClient(timeout=75.0) as client:
        r = await client.post(direct_url.rstrip("/") + "/chat/completions", json=payload)
        r.raise_for_status()
        data = r.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("Direct planner LLM returned no choices.")
    return str(((choices[0].get("message") or {}).get("content")) or "")


async def _call_planner_llm(st, s, backend_id: str, real_id: str, messages: list[dict[str, str]]) -> str:
    b = s.get(Backend, backend_id)
    if b is None:
        raise RuntimeError("Planner LLM backend not found.")
    ad = adapter_for(b, st)
    chunks: list[str] = []
    params = {"temperature": 0.2, "max_tokens": 2400}
    async for ev in ad.chat_stream(real_id, messages, params):
        if ev.get("type") == "delta" and ev.get("content"):
            chunks.append(ev["content"])
    return "".join(chunks)


async def create_production_plan(
    st,
    s,
    reg: CapabilityRegistry,
    *,
    brief: str,
    target_duration_s: float = 30.0,
    aspect: str = "16:9",
    resolution: str = "768p",
    output_fps: int = 24,
    speed_pref: str = "balanced",
    model_policy: str = "auto",
    user_ref_asset_ids: list[str] | None = None,
    user_attachments: list[dict[str, str]] | None = None,
    soundtrack_asset_id: str | None = None,
) -> dict[str, Any]:
    """Generate, validate, repair (up to 2 LLM passes), and normalize a complete AI Film production plan."""
    user_ref_list = list(user_ref_asset_ids or [])
    for att in (user_attachments or []):
        aid = att.get("id")
        if aid and aid not in user_ref_list and att.get("role") in ("first_frame", "last_frame", "subject", "style"):
            user_ref_list.append(aid)
    user_ref_map = {f"user_ref_{i + 1}": aid for i, aid in enumerate(user_ref_list)}
    user_ref_keys = set(user_ref_map.keys())

    sys_prompt = _build_system_prompt(
        reg,
        target_duration_s=target_duration_s,
        aspect=aspect,
        resolution=resolution,
        output_fps=output_fps,
        speed_pref=speed_pref,
        model_policy=model_policy,
        user_ref_ids=user_ref_list,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": f"Film brief ({target_duration_s:g}s, {aspect}, {resolution}, {output_fps} FPS):\n{brief.strip()}"},
    ]

    validation_history: list[dict[str, Any]] = []
    raw_plan: dict[str, Any] | None = None
    planner_used = reg.planner_real_id or "deterministic-fallback"

    has_llm = bool((reg.planner_direct_url and reg.planner_real_id) or (reg.planner_backend_id and reg.planner_real_id))
    if has_llm:
        for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
            try:
                if reg.planner_direct_url and reg.planner_real_id:
                    reply = await _call_direct_planner_llm(reg.planner_direct_url, reg.planner_real_id, messages)
                else:
                    reply = await _call_planner_llm(st, s, reg.planner_backend_id, reg.planner_real_id, messages)
                parsed = _extract_json(reply)
                errs = validate_plan(
                    parsed,
                    reg,
                    target_duration_s=target_duration_s,
                    model_policy=model_policy,
                    user_ref_keys=user_ref_keys,
                )
                validation_history.append({"attempt": attempt + 1, "valid": len(errs) == 0, "errors": errs})
                raw_plan = parsed
                hard_errs = [
                    e for e in errs
                    if any(k in e for k in ("invalid video model", "invalid image model", "non-empty list", "single model", "empty prompt"))
                ]
                if not hard_errs:
                    break
                if attempt < MAX_REPAIR_ATTEMPTS:
                    messages.append({"role": "assistant", "content": json.dumps(parsed)})
                    messages.append({
                        "role": "user",
                        "content": (
                            "Your JSON production plan failed capability validation with these exact errors:\n- "
                            + "\n- ".join(errs)
                            + "\nFix ALL of these errors and return ONLY the corrected JSON object."
                        ),
                    })
            except Exception as exc:  # noqa: BLE001
                log.warning("Film planner LLM attempt %d failed: %s", attempt + 1, exc)
                validation_history.append({"attempt": attempt + 1, "valid": False, "errors": [str(exc)]})
                if attempt == MAX_REPAIR_ATTEMPTS:
                    break

    if raw_plan is None:
        planner_used = "deterministic-fallback"
        raw_plan = _heuristic_fallback_plan(
            reg,
            brief=brief,
            target_duration_s=target_duration_s,
            speed_pref=speed_pref,
            model_policy=model_policy,
        )

    normalized = normalize_plan(
        raw_plan,
        reg,
        brief=brief,
        target_duration_s=target_duration_s,
        aspect=aspect,
        resolution=resolution,
        output_fps=output_fps,
        speed_pref=speed_pref,
        model_policy=model_policy,
        user_ref_map=user_ref_map,
        user_attachments=user_attachments,
        soundtrack_asset_id=soundtrack_asset_id,
    )
    normalized["planner_model"] = planner_used
    normalized["validation_history"] = validation_history
    return normalized
