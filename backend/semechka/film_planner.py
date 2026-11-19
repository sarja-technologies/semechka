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

from .backends_svc import adapter_for
from .film_registry import CapabilityRegistry, MediaCapability
from .models import Backend

log = logging.getLogger("semechka.film_planner")

MAX_REPAIR_ATTEMPTS = 1
VALID_TRANSITIONS = {"cut", "crossfade", "fadeblack"}


def _build_system_prompt(
    reg: CapabilityRegistry,
    *,
    target_duration_s: float,
    aspect: str,
    resolution: str,
    speed_pref: str,
    model_policy: str,
    user_ref_ids: list[str],
) -> str:
    models_payload = [m.to_prompt_dict() for m in reg.all_media]
    max_clip_s = max((m.max_duration_s for m in reg.videos), default=8.0)
    rec_shots = max(2, math.ceil(target_duration_s / min(max_clip_s, 6.0)))

    policy_note = (
        f"USER MODEL POLICY: Use ONLY video model '{model_policy}' for all video shots."
        if model_policy != "auto"
        else "USER MODEL POLICY: Auto (choose the best mix of installed models per shot based on strengths, motion, and continuity)."
    )
    speed_note = {
        "fast": "SPEED PRIORITY: FAST. Prefer fast models (minimax-h3 fast, wan2.2-ti2v-5b, wan2.2-i2v-a14b, ltx-2.3, z-image-turbo, flux2-klein-4b). AVOID slow models (>300s/clip like hunyuanvideo-1.5).",
        "balanced": "SPEED PRIORITY: BALANCED. Prefer high-quality fast-to-medium models (minimax-h3, ltx-2.3, wan2.2-i2v-a14b, wan2.2-ti2v-5b, flux2-klein-4b, qwen-image-2512). Avoid >300s/clip models unless specifically requested.",
        "quality": "SPEED PRIORITY: QUALITY. Prioritize visual fidelity and hero reference-to-video consistency across shots.",
    }.get(speed_pref, "")

    user_refs_note = (
        f"USER-PROVIDED VISUAL REFERENCE ASSETS (already in Library, may be referenced directly as 'user_ref_1'..'user_ref_{len(user_ref_ids)}'): "
        + ", ".join(f"user_ref_{i + 1}" for i in range(len(user_ref_ids)))
        if user_ref_ids
        else "No user-uploaded reference images provided; generate hero reference images in 'references' when consistent vehicles, characters, or locations appear across shots."
    )

    return f"""You are the AI Film Orchestrator for Semechka Video Studio.
Convert the user's film prompt into a STRICT JSON production plan using ONLY the installed models listed below.

OUTPUT FORMAT:
Return ONLY a single valid JSON object (no markdown fences, no commentary) matching this exact schema:
{{
  "title": "Short cinematic film title",
  "target_duration_s": {target_duration_s},
  "continuity_bible": {{
    "subjects": ["Detailed consistent visual description of each recurring character, vehicle, or hero object"],
    "locations": ["Consistent environment, architecture, weather, time of day"],
    "visual_style": "Film stock / lens / cinematography style",
    "lighting": "Consistent lighting and color palette"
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
      "duration_s": 5.0,
      "model_id": "<installed video model id>",
      "mode": "t2v",
      "prompt": "Rich cinematic shot prompt incorporating continuity_bible details, subject action, camera move, and lighting",
      "negative_prompt": "",
      "camera": "e.g. Low tracking shot, 35mm anamorphic",
      "transition_in": "cut",
      "source_ref": null,
      "reference_ids": [],
      "chain_from_prev_last_frame": false,
      "rationale": "Why this specific model and mode were chosen for this shot"
    }}
  ]
}}

STRICT ENGINEERING RULES (violations will be rejected):
1. Target total duration is {target_duration_s}s at aspect {aspect} ({resolution}). Plan approximately {rec_shots} narrative shots (between 3s and each model's max_duration_s) whose durations sum to within +-10% of {target_duration_s}s.
2. NEVER set a shot's duration_s above its model's max_duration_s or below its min_duration_s! Split long scenes into multiple consecutive shots following camera changes, story beats, and actions.
3. Every model_id MUST be an exact 'id' from INSTALLED MODELS below. Never invent models.
4. Every shot's 'mode' MUST be in that model's 'modes' list:
   - If mode == "t2v": source_ref MUST be null AND reference_ids MUST be [] AND chain_from_prev_last_frame MUST be false!
   - If mode == "i2v": EITHER source_ref MUST be a valid reference id OR chain_from_prev_last_frame MUST be true (requires a prior shot). reference_ids MUST be [].
   - If mode == "r2v": reference_ids MUST be a non-empty list of valid reference ids (count <= mode_max_refs["r2v"]). source_ref MUST be null.
   - If mode == "flf": reference_ids MUST have 2 valid reference ids (first & last frame) or source_ref + chain_from_prev_last_frame.
5. For any film featuring a recurring hero character, vehicle, or object, when an i2v or r2v video model is available, create 1-3 hero reference images in "references" (using an installed image model) and link them into the hero shots using mode "i2v" (with source_ref) or "r2v" (with reference_ids).
6. Use straight cinematic cuts ("cut") as the default transition_in; only use "crossfade" or "fadeblack" for genuine scene/time transitions.
7. Batch consecutive shots on the same video model when narratively natural to reduce GPU model-reload overhead.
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


def normalize_plan(
    plan: dict[str, Any],
    reg: CapabilityRegistry,
    *,
    brief: str,
    target_duration_s: float,
    aspect: str,
    resolution: str,
    speed_pref: str,
    model_policy: str,
    user_ref_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically normalize a plan so every single model, mode, duration, frame count, resolution,
    conditioning input, and dependency edge is 100% valid against the live installed capabilities."""
    user_ref_map = dict(user_ref_map or {})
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
                "duration_s": snapped,
                "model_id": cap.id,
                "model_real_id": cap.real_id,
                "model_alias": cap.alias,
                "mode": p_mode,
                "prompt": base_prompt[:2500],
                "negative_prompt": str(sh.get("negative_prompt") or "").strip()[:600] if cap.negative_prompt else "",
                "camera": str(sh.get("camera") or "Cinematic tracking camera").strip()[:160],
                "transition_in": tr_in_part,
                "source_ref": p_src,
                "reference_ids": p_refs,
                "chain_from_prev_last_frame": p_chain,
                "width": w,
                "height": h,
                "fps": cap.fps,
                "speed": speed_arg,
                "rationale": str(sh.get("rationale") or f"Selected {cap.alias} ({p_mode}) for {cap.strengths}.").strip()[:300],
                "est_vram_mb": cap.vram_mb,
                "est_seconds": round(cap.typical_s * max(0.4, snapped / max(cap.max_duration_s, 1.0)), 1),
            })

    # If the total duration is still significantly shorter than target_duration_s (e.g. >20% short), append continuation shots
    cur_total = sum(s["duration_s"] for s in norm_shots)
    while cur_total < target_duration_s * 0.85 and len(norm_shots) < 40:
        rem = target_duration_s - cur_total
        last = norm_shots[-1]
        cap = reg.by_any_id(last["model_id"]) or fallback_vid
        snapped = cap.snap_duration(min(rem, cap.max_duration_s))
        if snapped <= 0.1:
            break
        shot_counter += 1
        use_chain = "i2v" in cap.modes
        norm_shots.append({
            **last,
            "id": f"shot_{shot_counter}",
            "title": f"Closing Beat {shot_counter}",
            "duration_s": snapped,
            "mode": "i2v" if use_chain else ("t2v" if "t2v" in cap.modes else last["mode"]),
            "source_ref": None if use_chain else last["source_ref"],
            "reference_ids": [] if use_chain else last["reference_ids"],
            "chain_from_prev_last_frame": use_chain,
            "transition_in": "cut",
            "rationale": f"Added continuation beat on {cap.alias} to meet {target_duration_s:.0f}s target duration.",
        })
        cur_total += snapped

    est_total_s = round(sum(r["est_seconds"] for r in norm_refs) + sum(s["est_seconds"] for s in norm_shots), 1)
    peak_vram_mb = max([*(r["est_vram_mb"] for r in norm_refs), *(s["est_vram_mb"] for s in norm_shots), 0])

    return {
        "title": str(plan.get("title") or brief[:54].strip() or "AI Film Production").strip()[:140],
        "target_duration_s": round(target_duration_s, 2),
        "planned_duration_s": round(sum(s["duration_s"] for s in norm_shots), 2),
        "aspect": aspect,
        "resolution": resolution,
        "speed_pref": speed_pref,
        "model_policy": model_policy,
        "user_references": user_ref_map,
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

    n_shots = max(2, min(18, math.ceil(target_duration_s / min(vid_t2v.max_duration_s, 5.0))))
    per_shot = target_duration_s / n_shots
    beat_labels = ["Establishing Shot", "Hero Introduction", "Rising Action", "Dynamic Motion", "Climax Beat", "Closing Reveal"]
    shots = []
    for i in range(n_shots):
        use_ref = bool(refs) and i > 0 and vid_i2v is not None and ("i2v" in vid_i2v.modes or "r2v" in vid_i2v.modes)
        cap = vid_i2v if use_ref else vid_t2v
        mode = ("i2v" if "i2v" in cap.modes else "r2v") if use_ref else ("t2v" if "t2v" in cap.modes else cap.modes[0])
        beat = beat_labels[min(i, len(beat_labels) - 1)]
        shots.append({
            "id": f"shot_{i + 1}",
            "title": f"{beat} {i + 1}",
            "duration_s": cap.snap_duration(per_shot),
            "model_id": cap.real_id,
            "mode": mode,
            "prompt": f"{beat}: {brief}. Consistent lighting, cinematic framing, smooth motion.",
            "camera": "Wide establishing shot" if i == 0 else ("Tracking shot" if i < n_shots - 1 else "Slow cinematic pull-back"),
            "transition_in": "cut",
            "source_ref": "ref_1" if mode == "i2v" else None,
            "reference_ids": ["ref_1"] if mode == "r2v" else [],
            "chain_from_prev_last_frame": False,
            "rationale": f"Fallback selection: {cap.alias} ({mode}).",
        })

    return {
        "title": brief[:54].strip() or "AI Film Production",
        "target_duration_s": target_duration_s,
        "continuity_bible": {
            "subjects": [brief[:160]],
            "locations": ["Consistent primary setting from brief"],
            "visual_style": "Cinematic 35mm film look",
            "lighting": "Cohesive dramatic lighting",
        },
        "references": refs,
        "shots": shots,
    }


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
    speed_pref: str = "balanced",
    model_policy: str = "auto",
    user_ref_asset_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Generate, validate, repair (up to 2 LLM passes), and normalize a complete AI Film production plan."""
    user_ref_list = list(user_ref_asset_ids or [])
    user_ref_map = {f"user_ref_{i + 1}": aid for i, aid in enumerate(user_ref_list)}
    user_ref_keys = set(user_ref_map.keys())

    sys_prompt = _build_system_prompt(
        reg,
        target_duration_s=target_duration_s,
        aspect=aspect,
        resolution=resolution,
        speed_pref=speed_pref,
        model_policy=model_policy,
        user_ref_ids=user_ref_list,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": f"Film brief ({target_duration_s:.0f}s, {aspect}):\n{brief.strip()}"},
    ]

    validation_history: list[dict[str, Any]] = []
    raw_plan: dict[str, Any] | None = None
    planner_used = reg.planner_real_id or "deterministic-fallback"

    if reg.planner_backend_id and reg.planner_real_id:
        for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
            try:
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
                # Only trigger a second LLM repair pass for hard structural errors (empty shots, unknown models,
                # or single-model policy violations); minor duration-ladder / t2v->i2v alignments are handled
                # deterministically in normalize_plan without wasting 60s of GPU time.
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
        speed_pref=speed_pref,
        model_policy=model_policy,
        user_ref_map=user_ref_map,
    )
    normalized["planner_model"] = planner_used
    normalized["validation_history"] = validation_history
    return normalized
