"""Unified video attachment validation, H3 FL2VA/Ref2VA routing classification, and upload preparation.

Shared by POST /api/media/jobs, POST /api/chat/conversations/{id}/generate, and media_queue._dispatch_job
so direct requests, queued requests, chat turns, and retries obey identical rules.
"""
from __future__ import annotations

from typing import Any

from . import chat_svc, media_lib, media_post, media_svc
from .models import Model

VALID_ROLES = ("first_frame", "last_frame", "subject", "style", "motion", "audio")
IMAGE_ROLES = ("first_frame", "last_frame", "subject", "style")
VIDEO_ROLES = ("motion",)
AUDIO_ROLES = ("audio",)

MAX_REF_IMAGES = 9
MAX_REF_VIDEOS = 3
MAX_REF_AUDIOS = 3


class AttachmentRoleError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _is_h3_model(m: Model) -> bool:
    info = media_svc.media_info(m)
    if (info.get("limits") or {}).get("duration_alignment") == "h3_17k_plus_5":
        return True
    if info.get("attachment_roles"):
        return True
    return "minimax-h3" in (m.real_id or "").lower()


def classify_route(items: list[dict[str, str]]) -> dict[str, Any]:
    """Validate role limits & combinations and classify the MiniMax H3 internal route.
    Each item has ``{"id": str, "role": str, "kind": "image"|"video"|"audio"}``.
    """
    first = [x for x in items if x["role"] == "first_frame"]
    last = [x for x in items if x["role"] == "last_frame"]
    ref_imgs = [x for x in items if x["role"] in ("subject", "style")]
    ref_vids = [x for x in items if x["role"] == "motion"]
    ref_auds = [x for x in items if x["role"] == "audio"]

    if len(first) > 1:
        raise AttachmentRoleError("too_many_first_frames", "Only one image can be assigned as First frame.")
    if len(last) > 1:
        raise AttachmentRoleError("too_many_last_frames", "Only one image can be assigned as Last frame.")
    if len(ref_imgs) > MAX_REF_IMAGES:
        raise AttachmentRoleError("too_many_pictures", f"At most {MAX_REF_IMAGES} subject/style reference images are supported ({len(ref_imgs)} attached).")
    if len(ref_vids) > MAX_REF_VIDEOS:
        raise AttachmentRoleError("too_many_videos", f"At most {MAX_REF_VIDEOS} motion reference videos are supported ({len(ref_vids)} attached).")
    if len(ref_auds) > MAX_REF_AUDIOS:
        raise AttachmentRoleError("too_many_audios", f"At most {MAX_REF_AUDIOS} audio references are supported ({len(ref_auds)} attached).")

    has_fl = bool(first or last)
    has_ref_visual = bool(ref_imgs or ref_vids)
    if has_fl and has_ref_visual:
        raise AttachmentRoleError(
            "incompatible_roles",
            "First/last frame conditioning cannot be combined with subject, style, or motion references in the same clip. "
            "Use either First/Last frame mode or Reference-to-Video mode.",
        )

    if not items:
        return {"mode": "t2v", "family": "fl2va", "label": "Text to video"}

    if has_fl:
        if first and last:
            mode = "fl2va_audio" if ref_auds else "flf2v"
            label = "First & last frame + audio" if ref_auds else "First & last frame"
        elif first:
            mode = "fl2va_audio" if ref_auds else "i2v_first"
            label = "First frame + audio" if ref_auds else "First frame to video"
        else:
            mode = "fl2va_audio" if ref_auds else "i2v_last"
            label = "Last frame + audio" if ref_auds else "Last frame to video"
        return {"mode": mode, "family": "fl2va", "label": label}

    if not has_ref_visual and ref_auds:
        return {"mode": "fl2va_audio", "family": "fl2va", "label": "Audio-conditioned video"}

    # Ref2VA branch
    kinds_present = sum(1 for grp in (ref_imgs, ref_vids, ref_auds) if grp)
    if kinds_present >= 2:
        return {"mode": "omni_ref", "family": "ref2va", "label": "Omni-reference"}
    if ref_vids:
        return {"mode": "r2v_video", "family": "ref2va", "label": "Motion reference"}
    if ref_auds:
        return {"mode": "r2v_audio", "family": "ref2va", "label": "Audio reference"}
    return {"mode": "r2v_image", "family": "ref2va", "label": "Reference images"}


def validate_attachments(
    st,
    s,
    user_id: str,
    m: Model,
    raw_attachments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Verify every attached asset exists, belongs to ``user_id``, matches its role's media kind, and fits ``m``'s capabilities.
    Returns ``(resolved_items, route_info)`` where each item is ``{"id", "role", "kind", "mime", "name"}``.
    """
    if not raw_attachments:
        return [], {"mode": "t2v", "family": "fl2va", "label": "Text to video"}

    seen: set[str] = set()
    resolved: list[dict[str, Any]] = []
    for entry in raw_attachments:
        aid = str(entry.get("id") or "").strip()
        role = str(entry.get("role") or "").strip().lower()
        if not aid or not aid.startswith(("ma_", "at_", "ae_")):
            raise AttachmentRoleError("invalid", "An attached file identifier is not valid.")
        if aid in seen:
            continue
        seen.add(aid)
        if role not in VALID_ROLES:
            raise AttachmentRoleError("invalid", f"Unknown attachment role '{role}'. Choose one of: {', '.join(VALID_ROLES)}.")
        desc = chat_svc.describe_source(st, s, user_id, aid)
        if desc is None:
            raise AttachmentRoleError("asset_missing", "An attached file is no longer in your library.", status=422)
        kind = desc["kind"]
        if role in IMAGE_ROLES and kind != "image":
            raise AttachmentRoleError("invalid_kind", f"'{desc['name']}' is a {kind}, so it cannot be assigned the '{role}' role (requires an image).")
        if role in VIDEO_ROLES and kind != "video":
            raise AttachmentRoleError("invalid_kind", f"'{desc['name']}' is a {kind}, so it cannot be assigned the 'motion' role (requires a video).")
        if role in AUDIO_ROLES and kind != "audio":
            raise AttachmentRoleError("invalid_kind", f"'{desc['name']}' is a {kind}, so it cannot be assigned the 'audio' role (requires audio).")
        resolved.append({"id": aid, "role": role, "kind": kind, "mime": desc["mime"], "name": desc.get("name") or aid})

    route = classify_route(resolved)
    modes = media_svc.media_info(m).get("modes") or []
    is_h3 = _is_h3_model(m)

    if not is_h3:
        # Non-H3 video models only support first_frame (i2v/ti2v) or first+last frame (flf)
        if any(x["role"] in ("subject", "style", "motion", "audio") for x in resolved):
            cap = media_svc.video_ref_cap(m)
            if any(x["role"] in ("motion", "audio") for x in resolved) or cap < 1:
                raise AttachmentRoleError("unsupported", f"{m.alias} does not support motion, audio, or multi-reference attachments. Select MiniMax H3 instead.")
            if len([x for x in resolved if x["role"] in ("subject", "style")]) > cap:
                raise AttachmentRoleError("too_many_pictures", f"{m.alias} takes at most {cap} reference pictures.")
        if any(x["role"] == "last_frame" for x in resolved) and "flf" not in modes:
            raise AttachmentRoleError("unsupported", f"{m.alias} does not support last-frame conditioning. Select MiniMax H3 or a first+last frame model.")
        if any(x["role"] == "first_frame" for x in resolved) and modes and not any(x in modes for x in ("i2v", "ti2v", "flf")):
            raise AttachmentRoleError("unsupported", f"{m.alias} cannot animate a starting image.")

    return resolved, route


async def upload_for_engine(
    st,
    user_id: str,
    m: Model,
    ad,
    resolved: list[dict[str, Any]],
    *,
    res_block: dict | None = None,
) -> dict[str, Any]:
    """Upload validated attachments to the media engine and return engine parameter fields to merge into ``params``.
    Streams large library videos from disk without loading them all into RAM.
    """
    if not resolved:
        return {}
    is_h3 = _is_h3_model(m)
    uploaded: list[dict[str, str]] = []
    start_up: str | None = None
    end_up: str | None = None
    extra_refs: list[str] = []

    for idx, item in enumerate(resolved):
        aid, role, kind = item["id"], item["role"], item["kind"]
        if aid.startswith("ma_"):
            with st.db.session() as s:
                target = media_lib.owned(st, s, user_id, aid)
            if target is None:
                raise AttachmentRoleError("asset_missing", "An attached file was removed from your library before the job started.")
            with media_lib.materialise(st, [target]) as [(fh, mime, name, _k)]:
                if kind == "image" and role in ("first_frame", "last_frame") and res_block and res_block.get("aspect"):
                    raw = fh.read()
                    raw, mime, fit = await media_post.fit_source(st, raw, mime, res_block["aspect"], res_block.get("native"))
                    if role == "first_frame":
                        res_block["source_fit"] = fit
                    up_id = await ad.media_upload(raw, mime, f"{role}-{idx + 1}." + mime.split("/")[-1])
                else:
                    up_id = await ad.media_upload(fh, mime, name or f"{role}-{idx + 1}")
        else:
            with st.db.session() as s:
                got = chat_svc.load_source(st, s, user_id, aid)
            if got is None:
                raise AttachmentRoleError("asset_missing", "An attached file is no longer available.")
            d, raw = got
            mime = d["mime"]
            if kind == "image" and role in ("first_frame", "last_frame") and res_block and res_block.get("aspect"):
                raw, mime, fit = await media_post.fit_source(st, raw, mime, res_block["aspect"], res_block.get("native"))
                if role == "first_frame":
                    res_block["source_fit"] = fit
            up_id = await ad.media_upload(raw, mime, d.get("name") or f"{role}-{idx + 1}." + mime.split("/")[-1])

        uploaded.append({"id": up_id, "role": role, "kind": kind})
        if role == "first_frame":
            start_up = up_id
        elif role == "last_frame":
            end_up = up_id
        elif role in ("subject", "style"):
            extra_refs.append(up_id)

    out: dict[str, Any] = {}
    if is_h3:
        out["media_attachments"] = uploaded
    else:
        if start_up:
            out["start_image"] = start_up
        if end_up:
            out["end_image"] = end_up
        if extra_refs:
            out["extra_references"] = extra_refs
    return out
