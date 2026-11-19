"""Generation history: every picture and video job the signed-in person has started, newest first, in pages.

This reads the real ``media_jobs`` table (the one every screen writes to: Chat, the Images and Videos pages, Imajutsu and OpenJutsu Studio), so a job
started anywhere shows up here, survives a restart, and is never created twice. Nothing is invented: a job whose prompt was not kept (a no-save
generation) says so, and a result that has expired from storage is reported as gone. Only the caller's own jobs are ever returned, and only
fields that are safe to show (no server paths, no engine file ids)."""
from __future__ import annotations

import base64
import binascii
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_, select

from .. import media_svc, services
from ..deps import Ctx, current
from ..media_models import MediaJob
from ..models import Message, Model

router = APIRouter(prefix="/api/history")

SAFE_PARAMS = ("width", "height", "steps", "speed", "guidance", "seed", "scheduler", "frames", "fps", "seconds", "quality", "aspect", "negative_prompt", "enhance_2k")
STATUSES = ("queued", "running", "completed", "failed", "cancelled")
MAX_PAGE = 50


def _cursor(j: MediaJob) -> str:
    return base64.urlsafe_b64encode(json.dumps([j.created_at, j.id]).encode()).decode()


def _parse(cur: str) -> tuple[float, str]:
    try:
        t, i = json.loads(base64.urlsafe_b64decode(cur.encode()))
        return float(t), str(i)
    except (ValueError, TypeError, binascii.Error, json.JSONDecodeError):
        raise HTTPException(422, {"code": "invalid", "message": "That page marker is not valid."}) from None


def _origin(j: MediaJob, m: Model | None, params: dict) -> str:
    if j.conversation_id:
        return "chat"
    if m is not None and media_svc.profile_info(m):
        return "openjutsu"
    if params.get("project") or params.get("imajutsu") or params.get("mode"):
        return "imajutsu"
    return "studio"


def _preset(params: dict, msg_meta: dict | None) -> dict | None:
    p = params.get("preset") or (msg_meta or {}).get("preset")
    if isinstance(p, dict) and p.get("id"):
        return {"id": str(p["id"]), "label": str(p.get("label") or "iPhone Photo"), "scenes": [str(x) for x in (p.get("scenes") or [])][:12]}
    return None


def _words(ctx: Ctx, msg: Message | None) -> str | None:
    """What the person typed, kept as the text of the chat message that started the job (the job itself holds the prompt as it was sent to the engine)."""
    if msg is None or not msg.content_enc:
        return None
    try:
        return ctx.st.vault.decrypt(msg.content_enc, "content") or None
    except Exception:  # noqa: BLE001  (an unreadable or expired message just means the sent prompt is shown)
        return None


def row_out(ctx: Ctx, j: MediaJob, models: dict, msg: Message | None) -> dict:
    o = media_svc.job_out(ctx.st, ctx.s, ctx.principal, j, models)
    params = o["params"] if isinstance(o["params"], dict) else {}
    msg_meta = msg.meta if msg is not None else None
    preset = _preset(params, msg_meta)
    own = ((params.get("preset") or {}).get("prompt") if isinstance(params.get("preset"), dict) else None) or (_words(ctx, msg) if preset else None)
    sent = o["prompt"] or None
    m = models.get(j.model_id)
    assets = [{k: a.get(k) for k in ("id", "kind", "mime", "size", "width", "height", "duration", "saved", "created_at")} for a in o["assets"]]
    first = next((a for a in assets if a["kind"] in ("image", "video")), None)
    w = params.get("width") or (first or {}).get("width")
    h = params.get("height") or (first or {}).get("height")
    refs = params.get("references")
    seconds = params.get("seconds") or (first or {}).get("duration")
    gone = j.status == "completed" and not assets
    return {
        "id": j.id, "kind": j.kind, "status": j.status, "display_status": o["display_status"],
        "model_id": j.model_id, "model": o["model"], "origin": j.origin or _origin(j, m, params),
        "project_id": j.project_id, "retry_of": j.retry_of, "queue_order": j.queue_order,
        "can_cancel": o["can_cancel"], "can_retry": o["can_retry"], "can_reorder": o["can_reorder"],
        "preset": preset,
        "prompt": own or sent, "sent_prompt": sent if own and sent and own != sent else None, "prompt_kept": bool(j.prompt_enc),
        "params": {k: params[k] for k in SAFE_PARAMS if params.get(k) is not None},
        "applied": o["applied"],
        "width": w, "height": h, "seconds": seconds,
        "references": [r.get("asset") if isinstance(r, dict) else r for r in refs][:12] if isinstance(refs, list) else [],
        "created_at": j.created_at, "started_at": j.started_at, "finished_at": j.finished_at, "elapsed_s": o["elapsed_s"],
        "progress": j.progress, "progress_text": j.progress_text, "queue_position": j.queue_position,
        "error": j.error, "assets": assets, "thumb": first["id"] if first else None, "outputs_gone": gone,
        "conversation_id": j.conversation_id, "save": j.save,
    }


@router.get("")
async def history(kind: str | None = None, status: str | None = None, cursor: str | None = None, limit: int = 20, ctx: Ctx = Depends(current)):
    """One page of the person's generation jobs. ``cursor`` is the ``next`` value of the previous page."""
    if kind not in (None, "image", "video"):
        raise HTTPException(422, {"code": "invalid", "message": "kind must be image or video."})
    if status is not None and status not in STATUSES:
        raise HTTPException(422, {"code": "invalid", "message": f"status must be one of {', '.join(STATUSES)}."})
    if not any(services.mode_state(ctx.s, ctx.principal, ctx.st, k)["enabled"] for k in media_svc.MEDIA_KINDS):
        raise HTTPException(403, {"code": "forbidden", "message": "Image and video generation are not available to you."})
    limit = max(1, min(MAX_PAGE, limit))
    media_svc.purge_mem(ctx.st)
    ctx.s.commit()
    uid = ctx.user.id
    q = select(MediaJob).where(MediaJob.user_id == uid, MediaJob.kind.in_(["image", "video"]))
    if kind:
        q = q.where(MediaJob.kind == kind)
    if status:
        q = q.where(MediaJob.status == status)
    if cursor:
        t, i = _parse(cursor)
        q = q.where(or_(MediaJob.created_at < t, and_(MediaJob.created_at == t, MediaJob.id < i)))
    rows = list(ctx.s.execute(q.order_by(MediaJob.created_at.desc(), MediaJob.id.desc()).limit(limit + 1)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    ids = [j.id for j in rows]
    active = [j.id for j in rows if j.status in media_svc.ACTIVE][:8]
    ctx.s.commit()
    for jid in active:
        await media_svc.refresh(ctx.st, jid)      # the engine is asked, so a job that finished while nobody watched shows as finished
    ctx.s.expire_all()
    rows = [ctx.s.get(MediaJob, i) for i in ids]
    rows = [j for j in rows if j is not None]
    models = {m.id: m for m in ctx.s.execute(select(Model).where(Model.id.in_({j.model_id for j in rows}))).scalars()} if rows else {}
    msgs: dict[str, Message] = {}
    mids = [j.message_id for j in rows if j.message_id]
    if mids:
        msgs = {m.id: m for m in ctx.s.execute(select(Message).where(Message.id.in_(mids))).scalars()}
    n_active = ctx.s.execute(select(MediaJob.id).where(MediaJob.user_id == uid, MediaJob.status.in_(list(media_svc.ACTIVE)))).all()
    return {"items": [row_out(ctx, j, models, msgs.get(j.message_id) if j.message_id else None) for j in rows],
            "next": _cursor(rows[-1]) if more and rows else None, "active": len(n_active)}


@router.get("/{jid}")
async def one(jid: str, ctx: Ctx = Depends(current)):
    """One of the person's jobs in the same shape as a history row (a foreign or missing id is the same 404)."""
    j = ctx.s.get(MediaJob, jid)
    if j is None or j.user_id != ctx.user.id or j.kind not in ("image", "video"):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    ctx.s.commit()
    await media_svc.refresh(ctx.st, jid)
    ctx.s.expire_all()
    j = ctx.s.get(MediaJob, jid)
    models = {j.model_id: m for m in [ctx.s.get(Model, j.model_id)] if m is not None}
    return row_out(ctx, j, models, ctx.s.get(Message, j.message_id) if j.message_id else None)
