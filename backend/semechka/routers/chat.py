from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import uuid
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from .. import (
    attachments_svc,
    audit,
    catalog_svc,
    chat_context,
    chat_svc,
    lifecycle_svc,
    media_svc,
    search_svc,
    services,
)
from ..adapters import AdapterError, yaob
from ..backends_svc import adapter_for
from ..deps import Ctx, abegin_write, current
from ..media_models import MediaJob
from ..mdtext import auto_title, plain_title
from ..models import (
    Backend,
    Conversation,
    ConversationFolder,
    Message,
    Model,
    Role,
    UsageEvent,
    uid,
)
from ..models_knowledge import ConversationContext, MessageSources
from ..scheduler import QueueError
from ..speed import generation_speed
from ..state import AppState
from ..settings_reg import BY_ID as SETTING_DEFS_BY_ID
from ..work.models import ChatConversationProject, WorkProject
from . import media as media_routes

router = APIRouter(prefix="/api/chat")

PARAM_KEYS = ("temperature", "top_p", "top_k", "min_p", "max_tokens", "seed", "repeat_penalty", "thinking")


def _need_mode(ctx: Ctx, mode: str = "chat"):
    """Mode gate used by every chat route: UI hiding is never the boundary."""
    if mode == "work":
        raise HTTPException(422, {"code": "invalid", "message": "Work Mode sessions are under /api/work, not chat."})
    st = services.mode_state(ctx.s, ctx.principal, ctx.st, mode)
    if st["enabled"]:
        return
    code = {"disabled": 403, "forbidden": 403, "no_model": 409, "unsupported": 501}.get(st.get("code"), 403)
    raise HTTPException(code, {"code": st.get("code", "forbidden"), "message": st["reason"]})


def _title(ctx: Ctx, c: Conversation) -> str:
    return ctx.st.vault.decrypt(c.title_enc, "title")


def _text(ctx: Ctx, m: Message) -> str:
    return ctx.st.vault.decrypt(m.content_enc, "content")


def _out(st, s, p, user_id: str, m: Message, models: dict, sources: dict | None = None, kids: dict | None = None,
         jobs: dict | None = None, atts: dict | None = None) -> dict:
    mod = models.get(m.model_id) if m.model_id else None
    meta = m.meta or {}
    out = {"id": m.id, "parent_id": m.parent_id, "role": m.role, "kind": m.kind or "text",
           "content": st.vault.decrypt(m.content_enc, "content"), "status": m.status,
           "created_at": m.created_at, "model": mod.alias if mod else None, "model_id": m.model_id,
           "meta": chat_svc.public_meta(meta),
           "tech": services.filter_tech(p, m.stats or {}) if m.role == "assistant" else {},
           "tps": (m.stats or {}).get("tokens_per_s") if m.role == "assistant" else None}  # generation speed, shown under every reply
    if meta.get("attachments"):
        atts = atts if atts is not None else chat_svc.attachments_for(st, s, user_id, [m])
        out["attachments"] = [atts.get(i) or {"id": i, "missing": True} for i in meta["attachments"]]
    if m.kind in ("image", "video") and meta.get("job_id"):
        j = (jobs or {}).get(meta["job_id"]) if jobs is not None else s.get(MediaJob, meta["job_id"])
        out["media"] = media_svc.job_out(st, s, p, j, models) if j is not None and j.user_id == user_id else None
    if kids is not None:
        out["siblings"] = chat_svc.siblings(m, kids)
    if sources and m.id in sources:  # knowledge: passages that were given to the model for this reply
        out["sources"] = json.loads(st.vault.decrypt(sources[m.id], "sources"))
    return out


def _msg_out(ctx: Ctx, m: Message, models: dict, sources: dict | None = None, **kw) -> dict:
    return _out(ctx.st, ctx.s, ctx.principal, ctx.user.id, m, models, sources, **kw)


def _sources_for(ctx: Ctx, conv_id: str) -> dict:
    rows = ctx.s.execute(select(MessageSources.message_id, MessageSources.sources_enc)
                         .join(Message, Message.id == MessageSources.message_id).where(Message.conversation_id == conv_id)).all()
    return {r[0]: r[1] for r in rows}


def _own_conv(ctx: Ctx, cid: str) -> Conversation:
    c = ctx.s.get(Conversation, cid)
    # Same 404 for missing and for someone else's: existence is not disclosed.
    if c is None or c.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Conversation not found."})
    return c


@router.get("/models")
def list_models(ctx: Ctx = Depends(current), mode: str = "chat"):
    if mode not in services.MODES or mode == "work":
        raise HTTPException(422, {"code": "invalid", "message": "Unknown mode."})
    _need_mode(ctx, mode)
    out = []
    grants = catalog_svc.grants_by_model(ctx.s)
    for m, b in services.accessible_models(ctx.s, ctx.principal, ctx.st, mode):
        tagged = "code" in [t.lower() for t in (m.tags or [])]
        named = any(w in m.alias.lower() for w in ("code", "coder"))
        out.append({"id": m.id, "alias": m.alias, "pinned": m.pinned, "tags": m.tags or [],
                    "code_hint": "tagged for code by your administrator" if tagged else ("the name suggests code" if named else None),
                    "capabilities": m.capabilities or [], "external": services.is_external(m, b),
                    "restricted": services.is_restricted(ctx.s, ctx.principal, m, mode, grants.get(m.id, [])),
                    "tech": services.filter_tech(ctx.principal, _model_tech(m, b))})
    return out


def _model_tech(m: Model, b: Backend) -> dict:
    meta = m.meta or {}
    out = {"model_real_id": services.display_id(m.real_id), "family": meta.get("family"), "params": meta.get("params_label") or meta.get("params"),
           "quantization": meta.get("quantization"), "format": meta.get("format"), "context": meta.get("context"),
           "license": meta.get("license"), "runtime": b.adapter, "runtime_version": (b.options or {}).get("version"),
           "node": b.name}
    if meta.get("identity"):  # a Yaob system: the neural core and the node network are reported apart, never summed
        out["core"], out["network"] = yaob.core_label(meta), yaob.network_label(meta)
    return out


_UNSET = object()
_CHAT_CONV_IDEM_TTL_S = 120.0


def _chat_idem_cache(st) -> tuple[dict[tuple[str, str], tuple[str, str | None, str, float]], threading.Lock]:
    cache = st.__dict__.get("_chat_conv_idem")
    lock = st.__dict__.get("_chat_conv_idem_lock")
    if cache is None or lock is None:
        cache = st.__dict__["_chat_conv_idem"] = {}
        lock = st.__dict__["_chat_conv_idem_lock"] = threading.Lock()
    return cache, lock


def _own_active_project(ctx: Ctx, project_id: str) -> WorkProject:
    pj = ctx.s.get(WorkProject, project_id)
    if pj is None or pj.owner_user_id != ctx.user.id or pj.status != "active":
        raise HTTPException(404, {"code": "not_found", "message": "Project not found."})
    return pj


def _allow_user_model_defaults(ctx: Ctx) -> bool:
    if "models.user_defaults" not in SETTING_DEFS_BY_ID:
        return True
    return bool(ctx.st.settings.value_for(ctx.s, "models.user_defaults", ctx.principal))


def _resolve_default_chat_model(ctx: Ctx, mode: str) -> str | None:
    if mode != "chat":
        return None
    prefs = getattr(ctx.user, "prefs", None) or {}
    pref_mid = prefs.get("default_model_chat")
    if not pref_mid or not isinstance(pref_mid, str) or not _allow_user_model_defaults(ctx):
        return None
    accessible = {m.id for m, _b in services.accessible_models(ctx.s, ctx.principal, ctx.st, mode)}
    if pref_mid in accessible:
        return pref_mid
    resolved = services.resolve_model(ctx.s, pref_mid)
    if resolved is not None and resolved.id in accessible:
        return resolved.id
    return None


class NewConv(BaseModel):
    model_id: str | None = None
    mode: str = Field(default="chat", pattern="^(chat|code)$")
    assistant_id: str | None = None
    collection_ids: list[str] = Field(default_factory=list, max_length=20)
    project_id: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)


def _conv_row(ctx: Ctx, c: Conversation, *, project_id=_UNSET) -> dict:
    if project_id is _UNSET:
        link = ctx.s.get(ChatConversationProject, c.id)
        project_id = link.project_id if link is not None else None
    return {"id": c.id, "title": _title(ctx, c), "updated_at": c.updated_at, "created_at": c.created_at,
            "model_id": c.model_id, "expires_at": c.expires_at, "pinned": bool(c.pinned), "folder_id": c.folder_id,
            "mode": c.mode, "archived": bool(c.archived), "project_id": project_id}


@router.get("/conversations")
def list_conversations(ctx: Ctx = Depends(current), q: str | None = None, archived: bool = False, mode: str = "chat",
                       limit: int = 500, before: float | None = None, folder_id: str | None = None,
                       project_id: str | None = None):
    """Newest first. Page with `before` (the last row's updated_at). Pinned rows come first on the first page."""
    if mode not in ("chat", "code"):
        raise HTTPException(422, {"code": "invalid", "message": "Unknown workspace."})
    _need_mode(ctx, mode)
    limit = max(1, min(limit, 500))
    qy = select(Conversation).where(Conversation.user_id == ctx.user.id, Conversation.archived == archived,
                                    Conversation.mode == mode)
    if folder_id:
        qy = qy.where(Conversation.folder_id == folder_id)
    if project_id == "__none__":
        qy = qy.where(Conversation.id.not_in(select(ChatConversationProject.conversation_id)))
    elif project_id:
        qy = qy.join(ChatConversationProject, ChatConversationProject.conversation_id == Conversation.id).where(
            ChatConversationProject.project_id == project_id
        )
    if before is not None:
        qy = qy.where(Conversation.updated_at < before, Conversation.pinned == False)  # noqa: E712
        order = [Conversation.updated_at.desc()]
    else:
        order = [Conversation.pinned.desc(), Conversation.updated_at.desc()]
    rows = ctx.s.execute(qy.order_by(*order).limit(limit if not q else 500)).scalars().all()
    cids = [c.id for c in rows]
    proj_map = (
        {
            r.conversation_id: r.project_id
            for r in ctx.s.execute(
                select(ChatConversationProject).where(ChatConversationProject.conversation_id.in_(cids))
            ).scalars()
        }
        if cids
        else {}
    )
    out = [_conv_row(ctx, c, project_id=proj_map.get(c.id)) for c in rows]
    if q:
        ql = q.lower()
        # Titles and message text are encrypted at rest, so search decrypts in process (bounded to 500 titles).
        hits = []
        for c, row in zip(rows, out):
            if ql in row["title"].lower() or ql in plain_title(row["title"]).lower():
                hits.append(row)
                continue
            for m in ctx.s.execute(select(Message).where(Message.conversation_id == c.id).limit(200)).scalars():
                if ql in _text(ctx, m).lower():
                    hits.append(row)
                    break
        out = hits
    return out


# ---- folders --------------------------------------------------------------------------------------------
class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    sort: int | None = None


def _own_folder(ctx: Ctx, fid: str) -> ConversationFolder:
    f = ctx.s.get(ConversationFolder, fid)
    if f is None or f.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Folder not found."})
    return f


def _need_folders(ctx: Ctx):
    if not ctx.st.settings.value_for(ctx.s, "ui.folders", ctx.principal):
        raise HTTPException(403, {"code": "disabled", "message": "Folders are turned off by your administrator."})


@router.get("/folders")
def list_folders(ctx: Ctx = Depends(current)):
    rows = ctx.s.execute(select(ConversationFolder).where(ConversationFolder.user_id == ctx.user.id)
                         .order_by(ConversationFolder.sort, ConversationFolder.created_at)).scalars().all()
    return [{"id": f.id, "name": ctx.st.vault.decrypt(f.name_enc, "folder"), "sort": f.sort} for f in rows]


@router.post("/folders")
def create_folder(body: FolderIn, ctx: Ctx = Depends(current)):
    _need_folders(ctx)
    n = ctx.s.execute(select(func.count()).select_from(ConversationFolder)
                      .where(ConversationFolder.user_id == ctx.user.id)).scalar() or 0
    if n >= 200:
        raise HTTPException(409, {"code": "limit", "message": "You can have up to 200 folders."})
    f = ConversationFolder(user_id=ctx.user.id, name_enc=ctx.st.vault.encrypt(body.name.strip(), "folder"),
                           sort=body.sort if body.sort is not None else n)
    ctx.s.add(f)
    ctx.s.flush()
    return {"id": f.id, "name": body.name.strip(), "sort": f.sort}


@router.patch("/folders/{fid}")
def rename_folder(fid: str, body: FolderIn, ctx: Ctx = Depends(current)):
    _need_folders(ctx)
    f = _own_folder(ctx, fid)
    f.name_enc = ctx.st.vault.encrypt(body.name.strip(), "folder")
    if body.sort is not None:
        f.sort = body.sort
    return {"id": f.id, "name": body.name.strip(), "sort": f.sort}


@router.delete("/folders/{fid}")
def delete_folder(fid: str, ctx: Ctx = Depends(current)):
    """Removes the folder only; its conversations move back to the main list."""
    f = _own_folder(ctx, fid)
    for c in ctx.s.execute(select(Conversation).where(Conversation.folder_id == f.id,
                                                      Conversation.user_id == ctx.user.id)).scalars():
        c.folder_id = None
    ctx.s.delete(f)
    return {"ok": True}


@router.post("/conversations")
def new_conversation(body: NewConv, ctx: Ctx = Depends(current)):
    _need_mode(ctx, body.mode)
    days = ctx.st.settings.value_for(ctx.s, "privacy.chat_retention_days", ctx.principal)
    if days == 0:
        raise HTTPException(409, {"code": "no_history", "message": "Your organisation does not store chat history. Use a no-save conversation."})
    pid = body.project_id or None
    idem = (body.idempotency_key or "").strip()
    if idem:
        cache, lock = _chat_idem_cache(ctx.st)
        now_m = time.monotonic()
        with lock:
            for k in [k for k, (_, _, _, ts) in cache.items() if now_m - ts > _CHAT_CONV_IDEM_TTL_S]:
                cache.pop(k, None)
            hit = cache.get((ctx.user.id, idem))
        if hit is not None:
            existing = ctx.s.get(Conversation, hit[0])
            if existing is not None and existing.user_id == ctx.user.id and hit[1] == pid and hit[2] == body.mode:
                return _conv_row(ctx, existing)
    pj = _own_active_project(ctx, pid) if pid is not None else None
    model_id = body.model_id if body.model_id is not None else _resolve_default_chat_model(ctx, body.mode)
    c = Conversation(user_id=ctx.user.id, title_enc=ctx.st.vault.encrypt("New conversation", "title"), model_id=model_id,
                     mode=body.mode, expires_at=time.time() + days * 86400 if days > 0 else None,
                     retention_note=f"Stored for {days} days" if days > 0 else "Stored until you delete it")
    ctx.s.add(c)
    ctx.s.flush()
    if pj is not None:
        ctx.s.add(ChatConversationProject(conversation_id=c.id, project_id=pj.id, profile_id=pj.profile_id,
                                          updated_at=time.time()))
        ctx.s.flush()
    if body.assistant_id or body.collection_ids:
        _set_context(ctx, c, body.assistant_id, body.collection_ids)
    if idem:
        cache, lock = _chat_idem_cache(ctx.st)
        with lock:
            cache[(ctx.user.id, idem)] = (c.id, pid, body.mode, time.monotonic())
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return _conv_row(ctx, c, project_id=pj.id if pj is not None else None)


def _set_context(ctx: Ctx, c: Conversation, assistant_id: str | None, collection_ids: list[str]):
    """Attach an assistant / knowledge collections to a saved conversation (validated against the caller's access)."""
    chat_context.resolve(ctx, workspace=c.mode, assistant_id=assistant_id, collection_ids=collection_ids)
    chat_context.check_collection_ids(ctx, collection_ids)
    row = ctx.s.get(ConversationContext, c.id)
    if row is None:
        row = ConversationContext(conversation_id=c.id)
        ctx.s.add(row)
    row.assistant_id, row.collection_ids = assistant_id, list(dict.fromkeys(collection_ids))


def _conv_head(ctx: Ctx, c: Conversation) -> dict:
    cc = ctx.s.get(ConversationContext, c.id)
    return {**_conv_row(ctx, c), "active_leaf": c.active_leaf, "retention_note": c.retention_note,
            "context": {"assistant_id": cc.assistant_id if cc else None, "collection_ids": (cc.collection_ids if cc else [])}}


@router.get("/conversations/{cid}")
def get_conversation(cid: str, ctx: Ctx = Depends(current)):
    """Every message of every branch (for export-like clients). Interfaces should use /thread instead."""
    c = _own_conv(ctx, cid)
    _need_mode(ctx, c.mode)
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}
    msgs = ctx.s.execute(select(Message).where(Message.conversation_id == c.id).order_by(Message.created_at, Message.id)).scalars().all()
    srcs = _sources_for(ctx, c.id)
    jobs = chat_svc.jobs_for(ctx.s, msgs)
    atts = chat_svc.attachments_for(ctx.st, ctx.s, ctx.user.id, msgs)
    return {**_conv_head(ctx, c), "messages": [_msg_out(ctx, m, models, srcs, jobs=jobs, atts=atts) for m in msgs]}


def _thread_out(ctx: Ctx, c: Conversation, limit: int, before: str | None) -> dict:
    rows = chat_svc.load_rows(ctx.s, c.id)
    kids = chat_svc.children(rows)
    path = chat_svc.path_to(rows, chat_svc.leaf_of(c, rows, kids))
    end = len(path)
    if before:
        idx = next((i for i, m in enumerate(path) if m.id == before), None)
        if idx is None:
            raise HTTPException(404, {"code": "not_found", "message": "Message not found in this thread."})
        end = idx
    start = max(0, end - limit)
    part = path[start:end]
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}
    srcs = _sources_for(ctx, c.id)
    jobs = chat_svc.jobs_for(ctx.s, part)
    atts = chat_svc.attachments_for(ctx.st, ctx.s, ctx.user.id, part)
    return {**_conv_head(ctx, c), "leaf": path[-1].id if path else None, "total": len(path), "start": start,
            "has_more": start > 0,
            "messages": [_msg_out(ctx, m, models, srcs, kids=kids, jobs=jobs, atts=atts) for m in part]}


@router.get("/conversations/{cid}/thread")
def get_thread(cid: str, ctx: Ctx = Depends(current), limit: int = 40, before: str | None = None):
    """The visible branch, newest `limit` messages (or those before message `before`), with sibling navigation."""
    c = _own_conv(ctx, cid)
    _need_mode(ctx, c.mode)
    return _thread_out(ctx, c, max(1, min(limit, 400)), before)


class BranchIn(BaseModel):
    message_id: str
    limit: int = Field(default=40, ge=1, le=400)


@router.post("/conversations/{cid}/branch")
def switch_branch(cid: str, body: BranchIn, ctx: Ctx = Depends(current)):
    """Show another branch: the thread continues to the newest reply under the chosen message."""
    c = _own_conv(ctx, cid)
    _need_mode(ctx, c.mode)
    rows = chat_svc.load_rows(ctx.s, c.id)
    if body.message_id not in rows:
        raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
    c.active_leaf = chat_svc.descend(chat_svc.children(rows), body.message_id)
    ctx.s.flush()
    return _thread_out(ctx, c, body.limit, None)


class Rename(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    archived: bool | None = None
    active_leaf: str | None = None
    model_id: str | None = None
    assistant_id: str | None = None  # send null with collection_ids/assistant_id in the body to clear
    collection_ids: list[str] | None = None
    pinned: bool | None = None
    folder_id: str | None = None  # "" moves the conversation out of its folder
    project_id: str | None = None  # null or "" detaches the conversation from its project


@router.patch("/conversations/{cid}")
def patch_conversation(cid: str, body: Rename, ctx: Ctx = Depends(current)):
    c = _own_conv(ctx, cid)
    _need_mode(ctx, c.mode)
    if "assistant_id" in body.model_fields_set or body.collection_ids is not None:
        cc = ctx.s.get(ConversationContext, c.id)
        _set_context(ctx, c, body.assistant_id if "assistant_id" in body.model_fields_set else (cc.assistant_id if cc else None),
                     body.collection_ids if body.collection_ids is not None else (list(cc.collection_ids) if cc else []))
    if body.title:
        c.title_enc = ctx.st.vault.encrypt(body.title.strip(), "title")
    if body.archived is not None:
        c.archived = body.archived
    if body.active_leaf:
        m = ctx.s.get(Message, body.active_leaf)
        if not m or m.conversation_id != c.id:
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        c.active_leaf = m.id
    if body.model_id:
        c.model_id = body.model_id
    if body.pinned is not None:
        if not ctx.st.settings.value_for(ctx.s, "ui.pinning", ctx.principal):
            raise HTTPException(403, {"code": "disabled", "message": "Pinning is turned off by your administrator."})
        c.pinned = body.pinned
    if body.folder_id is not None:
        if body.folder_id:
            _need_folders(ctx)
            _own_folder(ctx, body.folder_id)
        c.folder_id = body.folder_id or None
    if "project_id" in body.model_fields_set:
        if not body.project_id:
            ctx.s.execute(delete(ChatConversationProject).where(ChatConversationProject.conversation_id == c.id))
        else:
            pj = _own_active_project(ctx, body.project_id)
            link = ctx.s.get(ChatConversationProject, c.id)
            ts = time.time()
            if link is None:
                ctx.s.add(ChatConversationProject(conversation_id=c.id, project_id=pj.id, profile_id=pj.profile_id, updated_at=ts))
            else:
                link.project_id = pj.id
                link.profile_id = pj.profile_id
                link.updated_at = ts
        ctx.s.flush()
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return {"ok": True, **_conv_row(ctx, c)}


def remove_conversation(st, s, c: Conversation) -> list[str]:
    """Delete a conversation with everything it produced: messages, attachments, generated media.
    Returns media job ids still running on the engine (the caller cancels them)."""
    attachments_svc.delete_for_conversation(st, s, c.user_id, c.id)
    running = media_svc.delete_for_conversation(st, s, c.id)
    s.execute(delete(ChatConversationProject).where(ChatConversationProject.conversation_id == c.id))
    s.delete(c)
    search_svc.invalidate(st, user_id=c.user_id)
    return running


async def cancel_jobs(st, ids: list[str]) -> None:
    for jid in ids:
        try:
            await media_svc.cancel(st, jid)
        except AdapterError:
            pass  # the job row has already lost its content and expires; the engine result is discarded on collection


@router.delete("/conversations/{cid}")
async def delete_conversation(cid: str, ctx: Ctx = Depends(current)):
    c = _own_conv(ctx, cid)
    if not ctx.st.settings.value_for(ctx.s, "privacy.user_delete_conversations", ctx.principal):
        raise HTTPException(403, {"code": "disabled", "message": "Your organisation removes conversations only through "
                                                                 "its retention policy."})
    running = remove_conversation(ctx.st, ctx.s, c)
    audit.record(ctx.s, ctx.user.id, "chat.delete", cid, {}, ctx.ip)
    ctx.s.commit()
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    await cancel_jobs(ctx.st, running)
    return {"ok": True}


# ---- attachments ----------------------------------------------------------------------------------------
def _need_attach(ctx: Ctx):
    g = lambda k: ctx.st.settings.value_for(ctx.s, k, ctx.principal)  # noqa: E731
    if not g("chat.attachments") or not g("ui.file_upload"):
        raise HTTPException(403, {"code": "disabled", "message": "Attachments are turned off by your administrator."})
    ctx.need("chat.attach")


def _att_error(e: attachments_svc.AttachmentError) -> HTTPException:
    return HTTPException(e.status, {"code": e.code, "message": str(e)})


@router.post("/attachments")
async def upload_attachment(file: UploadFile = File(...), ephemeral: bool = False, ctx: Ctx = Depends(current)):
    """Upload before sending. Saved uploads become part of the conversation they are first sent in; uploads that are
    never sent are removed after a day. No-save uploads stay in memory only."""
    _need_mode(ctx, "chat")
    _need_attach(ctx)
    if ephemeral and not (ctx.st.settings.value_for(ctx.s, "privacy.ephemeral_allowed", ctx.principal)
                          and ctx.principal.can("chat.ephemeral")):
        raise HTTPException(403, {"code": "ephemeral_forbidden", "message": "No-save conversations are not available to you."})
    cap = ctx.st.settings.value_for(ctx.s, "privacy.attachment_max_mb", ctx.principal) * 1024 * 1024
    data = await file.read(cap + 1)
    if len(data) > cap:
        raise HTTPException(413, {"code": "too_large", "message": f"Attachments are limited to {cap // (1024 * 1024)} MB."})
    if not data:
        raise HTTPException(422, {"code": "empty", "message": "The file is empty."})
    if not ephemeral and ctx.st.settings.value_for(ctx.s, "privacy.chat_retention_days", ctx.principal) == 0:
        ephemeral = True  # nothing is stored in this deployment
    try:
        return attachments_svc.store(ctx.st, ctx.s, ctx.user.id, file.filename or "attachment", data, ephemeral=ephemeral)
    except attachments_svc.AttachmentError as e:
        raise _att_error(e) from e


@router.get("/attachments/{aid}/content")
def attachment_content(aid: str, ctx: Ctx = Depends(current)):
    got = chat_svc.load_source(ctx.st, ctx.s, ctx.user.id, aid) if aid.startswith(("at_", "ae_")) else None
    if got is None:
        raise HTTPException(404, {"code": "not_found", "message": "Attachment not found."})
    d, data = got
    mime = d["mime"] if d["kind"] == "image" else "text/plain; charset=utf-8"
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": "inline" if d["kind"] == "image" else "attachment"})


@router.delete("/attachments/{aid}")
def delete_attachment(aid: str, ctx: Ctx = Depends(current)):
    """Remove an upload that has not been sent yet. Sent attachments go with their conversation."""
    if aid.startswith("ae_"):
        v = attachments_svc._mem(ctx.st).get(aid)
        if v is None or v["user_id"] != ctx.user.id:
            raise HTTPException(404, {"code": "not_found", "message": "Attachment not found."})
        attachments_svc._mem(ctx.st).pop(aid, None)
        return {"ok": True}
    from ..models import ChatAttachment
    row = ctx.s.get(ChatAttachment, aid)
    if row is None or row.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Attachment not found."})
    if row.conversation_id:
        raise HTTPException(409, {"code": "sent", "message": "This file is part of a conversation; delete the conversation to remove it."})
    attachments_svc.remove(ctx.st, ctx.user.id, row.id)
    ctx.s.delete(row)
    return {"ok": True}


def _md_text(t: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", t)


@router.get("/conversations/{cid}/export")
def export_conversation(cid: str, ctx: Ctx = Depends(current), format: str = "md"):
    if not ctx.st.settings.value_for(ctx.s, "chat.export", ctx.principal):
        raise HTTPException(403, {"code": "disabled", "message": "Export is turned off by your administrator."})
    ctx.need("chat.export")
    c = _own_conv(ctx, cid)
    models = {m.id: m for m in ctx.s.execute(select(Model)).scalars()}
    srcs = _sources_for(ctx, c.id)
    msgs = [_msg_out(ctx, m, models, srcs) for m in ctx.s.execute(select(Message).where(Message.conversation_id == c.id).order_by(Message.created_at)).scalars()]
    if format == "json":
        return {"schema": "semechka.conversation/1", "title": _title(ctx, c), "messages": msgs}
    lines = [f"# {_title(ctx, c)}", ""]
    for m in msgs:
        lines += [f"**{'You' if m['role'] == 'user' else (m['model'] or 'Assistant')}**", "", m["content"], ""]
        cited = [x for x in m.get("sources") or [] if x.get("url")]  # web documents a Yaob system cited
        if cited:
            lines += ["Sources:", ""] + [f"{x['n']}. [{_md_text(x.get('title') or x['url'])}](<{x['url']}>)"
                                         + (f" ({x['published']})" if x.get("published") else "") for x in cited] + [""]
    return PlainTextResponse("\n".join(lines), media_type="text/markdown")


# ---- generation ---------------------------------------------------------------------------------------
def _queue_args(ctx: Ctx, b: Backend) -> dict:
    """Scheduling inputs for one request: the person's best role rank and the configured limits."""
    g = lambda k: ctx.st.settings.value_for(ctx.s, k, ctx.principal)  # noqa: E731
    ranks = ctx.s.execute(select(Role.rank).where(Role.id.in_(ctx.principal.role_ids or [""]))).scalars().all()
    return {"rank": min(ranks) if ranks else 100, "user_label": ctx.user.display_name,
            "backend_limit": int((b.options or {}).get("max_concurrency") or g("queue.backend_concurrency")),
            "user_limit": g("queue.user_slots_per_backend"), "max_wait": g("queue.wait_timeout_seconds"),
            "max_depth": g("queue.max_depth")}


_FILE_BLOCK = re.compile(r"<file name=.*?</file>", re.S)


def _prepare_extras(ctx: Ctx, workspace: str, assistant_id: str | None, collection_ids: list[str], last_user_text: str):
    """-> (resolved context, system parts, sources). Retrieval is read-only and never stored for no-save chats."""
    r = chat_context.resolve(ctx, workspace=workspace, assistant_id=assistant_id, collection_ids=collection_ids)
    query = _FILE_BLOCK.sub(" ", last_user_text)[:2000]
    sources = chat_context.retrieve(ctx, r, query)
    return r, list(r.system_parts), sources


def _apply_assistant_params(params: dict, requested: dict | None, r) -> dict:
    """Assistant defaults sit under what the person asked for and never exceed the administrator's token cap."""
    for k, v in (r.assistant_params or {}).items():
        if k in PARAM_KEYS and k not in (requested or {}):
            params[k] = min(v, params["max_tokens"]) if k == "max_tokens" else v
    return params


class GenIn(BaseModel):
    mode: str = Field(default="send", pattern="^(send|regenerate|edit)$")
    # text: a reply (images attached are read when the model can see); image / video: generate in this thread
    operation: str = Field(default="text", pattern="^(text|image|video)$")
    content: str | None = Field(default=None, max_length=1_000_000)
    parent_id: str | None = None  # send: parent message; edit: the user message being replaced
    model_id: str | None = None
    params: dict | None = None
    attachments: list[str] = Field(default_factory=list, max_length=10)  # ids from POST /attachments, or ma_ results
    media: dict | None = None  # image/video parameters (width, height, steps, frames, fps, seed, negative_prompt...)
    source_id: str | None = None  # image/video: the picture to edit or animate (an attachment or a generated image)
    # video: pictures that are REFERENCES (reference-to-video), in the order shown: <Picture 1> .. <Picture N> in the prompt. Not combined with source_id (a first frame).
    references: list[str] = Field(default_factory=list, max_length=12)
    # video: unified role-assigned attachments (first_frame, last_frame, subject, style, motion, audio)
    media_attachments: list[media_routes.MediaAttachmentIn] = Field(default_factory=list, max_length=16)
    prompt_override: bool = False  # video: parse explicitly stated technical settings from prompt when enabled
    # image: the shared "iPhone Photo" preset (Imajutsu's prompt builder, 9:16, routed wording); the other attachments are reference pictures
    preset: Literal["iphone_photo"] | None = None
    scenes: list[str] = Field(default_factory=list, max_length=12)
    no_save_history: list[dict] | None = None  # ephemeral only: the client-held transcript
    # Web search for this reply (Yaob systems that report web_search): auto lets the system decide, off forbids it.
    # Ignored for every other model, which never receives it.
    web_search: Literal["auto", "on", "off"] | None = None


class EphemeralIn(BaseModel):
    messages: list[dict] = Field(max_length=200)  # each: role, content, optional attachments (ae_/ma_ ids)
    model_id: str
    params: dict | None = None
    workspace: str = Field(default="chat", pattern="^(chat|code)$")
    assistant_id: str | None = None
    collection_ids: list[str] = Field(default_factory=list, max_length=20)
    web_search: Literal["auto", "on", "off"] | None = None


def _sse(ev: dict) -> str:
    return f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"


def _resolve_model(ctx: Ctx, model_id: str | None, fallback: str | None, mode: str = "chat"):
    mid = model_id or fallback
    if not mid:
        raise HTTPException(422, {"code": "no_model", "message": "Choose a model first."})
    m = services.resolve_model(ctx.s, mid)
    # Not found and not permitted look identical, so model identifiers cannot be probed.
    if m is None:
        raise HTTPException(403, {"code": "model_forbidden", "message": "You do not have access to this model."})
    b = ctx.s.get(Backend, m.backend_id)
    ok, reason = services.model_access(ctx.s, ctx.principal, m, b, ctx.st, mode)
    if not ok:
        raise HTTPException(403, {"code": "model_forbidden", "message": reason or "You do not have access to this model."})
    return m, b


def _can_see(ctx: Ctx, m: Model, b: Backend) -> bool:
    """Images reach the model only when it reports vision AND this person may use it for image analysis."""
    return services.model_access(ctx.s, ctx.principal, m, b, ctx.st, "vision")[0]


def _effective_params(ctx: Ctx, m: Model, requested: dict | None) -> dict:
    requested = {k: v for k, v in (requested or {}).items() if k in PARAM_KEYS and v is not None}
    if requested and not ctx.principal.can("ops.gen.edit_params"):
        raise HTTPException(403, {"code": "forbidden", "permission": "ops.gen.edit_params",
                                  "message": "You are not allowed to change generation settings."})
    cap = ctx.st.settings.value_for(ctx.s, "quota.max_tokens", ctx.principal)
    cap = min(cap, (m.gen_limits or {}).get("max_tokens", cap))
    params = dict(requested)
    for k, lim in (m.gen_limits or {}).items():
        if k != "max_tokens" and k in PARAM_KEYS and k not in params:
            params[k] = lim
    params["max_tokens"] = min(int(params.get("max_tokens") or cap), cap)
    ctx_tokens = (m.defaults or {}).get("ctx")
    if ctx_tokens:  # the administrator's context window for this model, passed to engines that load on demand
        params["ctx"] = int(ctx_tokens)
    return params


def _web_mode(m: Model, requested: str | None) -> str | None:
    """The web search mode sent with this reply: only to models whose runtime identity lists web_search (auto unless
    the person chose otherwise); None, and nothing is sent, for every other model."""
    if not yaob.has_web_search(m.meta):
        return None
    return requested if requested in yaob.WEB_MODES else "auto"


def merge_sources(knowledge: list[dict], web: list[dict]) -> list[dict]:
    """Knowledge passages first (numbered as the model saw them), then the documents a Yaob system cited, which keep
    their own numbers because the reply's [n] markers refer to them."""
    return [*(knowledge or []), *({**w, "kind": w.get("kind") or "web"} for w in (web or []))]


def _admit(ctx: Ctx):
    """Quota and concurrency admission, server-side."""
    s, st, p = ctx.s, ctx.st, ctx.principal
    daily = st.settings.value_for(s, "quota.daily_messages", p)
    if daily and services.messages_today(s, ctx.user.id) >= daily:
        raise HTTPException(429, {"code": "quota_exceeded", "message": f"You have reached your limit of {daily} messages in 24 hours."})
    limit = st.settings.value_for(s, "quota.concurrent_requests", p)
    if st.active.get(ctx.user.id, 0) >= limit:
        raise HTTPException(429, {"code": "too_many_active", "message": "You already have the maximum number of replies generating."})


def _queue_stat(q: dict | None) -> dict:
    q = q or {}
    waited = q.get("waited_s", 0.0)
    state = q.get("state", "immediate")
    note = {"immediate": "A slot was free: the request started at once.",
            "waited": f"The request waited {waited:.1f} s in the queue (position {q.get('position_on_arrival')} on arrival)."}.get(
        state, "The request did not run: " + state.replace("_", " ") + ".")
    return {"state": state, "waited_s": waited, "position_on_arrival": q.get("position_on_arrival"), "note": note}


def _stats(m: Model, b: Backend, params: dict, t0: float, t_first: float | None, t_end: float, ev_done: dict | None,
           out_chars: int, queue_info: dict | None = None, t_last: float | None = None) -> dict:
    usage = (ev_done or {}).get("usage") or {}
    tim = (ev_done or {}).get("timings") or {}
    ct = usage.get("completion_tokens")
    elapsed = t_end - t0
    stats = {**_model_tech(m, b), "gen_params": params, "elapsed_s": round(elapsed, 3),
             "ttft_s": round(t_first - t0, 3) if t_first else None,
             "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": ct,
             "tokens_source": "backend" if ct is not None else None,
             "queue": _queue_stat(queue_info),
             "trace_id": uuid.uuid4().hex[:16], "finish_reason": (ev_done or {}).get("finish_reason")}
    # the model server's own speed, else tokens over the time from the first to the last token (speed.py): never an estimate
    speed = generation_speed(timings=tim, completion_tokens=ct, first_at=t_first, last_at=t_last)
    if speed:
        stats["tokens_per_s"], stats["tps_source"] = speed
    if (ev_done or {}).get("provenance"):  # a Yaob server's record of this reply; shown with tech.job.trace
        stats["provenance_id"] = ev_done["provenance"]
    if isinstance((ev_done or {}).get("trinodal"), dict) and ev_done["trinodal"]:
        stats["trinodal"] = ev_done["trinodal"]  # run metadata of a Trinodal AI reply; filtered by tech.* permission on every read
    return {k: v for k, v in stats.items() if v is not None}


HEARTBEAT_SECONDS = 2.0


async def _with_heartbeat(agen):
    """Pass through an async generator, emitting an SSE comment while it is quiet.

    The server only learns that a client has gone when a send fails, so without periodic writes a closed tab would keep
    its place in the queue until its turn came. Comments are ignored by the client's SSE reader."""
    it = agen.__aiter__()
    pending = None
    try:
        while True:
            pending = asyncio.ensure_future(it.__anext__())
            while True:
                done, _ = await asyncio.wait({pending}, timeout=HEARTBEAT_SECONDS)
                if done:
                    break
                yield ": waiting\n\n"
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            pending = None
            yield item
    finally:
        if pending is not None and not pending.done():
            pending.cancel()


QUEUE_MESSAGES = {
    "queue_timeout": "Your request waited too long in the queue and was cancelled. Try again in a moment.",
    "queue_cancelled": "Your request was cancelled while it was waiting in the queue.",
}
ENGINE_BUSY = ("The engine was writing another client's reply with a different model for too long, so it was not "
               "switched. Try again in a moment.")


async def _engine_slot(adapter, m: Model, params: dict, max_wait: float):
    """On an engine with one chat model for every client: SSE events while switching it now would cut off another
    client's reply (lifecycle_svc.wait_for_chat_slot), then a final "running" event if there was a wait. Raises
    TimeoutError when the wait runs out."""
    waited = False
    try:
        async for _ in lifecycle_svc.wait_for_chat_slot(adapter, lifecycle_svc.engine_id(m.real_id),
                                                        lifecycle_svc.want_ctx(m, params), time.monotonic() + max_wait):
            waited = True
            yield _sse({"type": "queue", "position": 0, "reason": "engine_busy"})
    except AdapterError:  # the engine could not say; the request itself reports what is wrong
        pass
    if waited:
        yield _sse({"type": "queue", "position": 0, "running": True})


async def _stream(ctx_args, model_pk, messages, params, *, save, conv_id, user_msg_id, parent_for_asst, request):
    """Shared generation loop. Persists the assistant message (even partial on stop) when `save` is set.

    Every generation first takes a ticket from the scheduler (a per-backend queue), so concurrency limits, priority
    and fairness apply identically to every request. The wait is reported to the client as `queue` events."""
    st: AppState = ctx_args["st"]
    user_id, principal = ctx_args["user_id"], ctx_args["principal"]
    with st.db.session() as s:
        m = s.get(Model, model_pk)
        b = s.get(Backend, m.backend_id)
        adapter = adapter_for(b, st)
        sys_prompt = m.system_prompt
        m_copy, b_copy = m, b
        exclusive = adapter.manifest.exclusive_chat_model and lifecycle_svc.kind_of(m) == "llm"
    # Model instructions, workspace prompt, assistant prompt and retrieved passages travel as ONE system message
    # (several chat templates only accept a single leading system message).
    sys_parts = [x for x in [sys_prompt, *ctx_args.get("extra_system", [])] if x]
    if sys_parts:
        messages = [{"role": "system", "content": "\n\n".join(sys_parts)}] + messages
    sources = ctx_args.get("sources") or []
    knowledge = list(sources)
    provenance = None
    asst_id = uid("g_")
    yield _sse({"type": "start", "assistant_id": asst_id, "user_message_id": user_msg_id,
                "model": m_copy.alias, "saved": save})
    n_ctx, ratio = chat_svc.window_for(st, m_copy)
    messages, dropped = chat_svc.fit(messages, n_ctx, params["max_tokens"], ratio)
    if dropped:
        yield _sse({"type": "trimmed", "dropped": dropped})
    if sources or ctx_args.get("skipped_collections"):
        yield _sse({"type": "sources", "sources": sources, "skipped": ctx_args.get("skipped_collections", 0)})
    st.active[user_id] = st.active.get(user_id, 0) + 1
    t0 = time.monotonic()
    t_first = None
    t_last = None
    text, reasoning = [], []
    done_ev = None
    status = "complete"
    err = None
    ticket = None
    queue_info = {"state": "immediate", "waited_s": 0.0}
    admin_stop = False
    try:
        try:
            qa = ctx_args["queue"]
            ticket = st.scheduler.submit(backend_id=b_copy.id, user_id=user_id, rank=qa["rank"], kind="chat",
                                         label=m_copy.alias, user_label=qa["user_label"], backend_limit=qa["backend_limit"],
                                         user_limit=qa["user_limit"], max_wait=qa["max_wait"], max_depth=qa["max_depth"],
                                         model_id=m_copy.id, exclusive=exclusive)
            queue_info["position_on_arrival"] = ticket.position_on_arrival
            if ticket.state == "waiting":
                queue_info["state"] = "waited"
                async for w in _with_heartbeat(ticket.updates()):
                    yield w if isinstance(w, str) else _sse({"type": "queue", **w})
                yield _sse({"type": "queue", "position": 0, "running": True})
            queue_info["waited_s"] = round(ticket.waited, 3)
            if exclusive:
                async for w in _with_heartbeat(_engine_slot(adapter, m_copy, params, qa["max_wait"] or 300)):
                    queue_info["state"] = "waited"
                    yield w
        except TimeoutError:
            status, err = "error", ENGINE_BUSY
            queue_info["state"] = "engine_busy"
        except QueueError as e:
            code = getattr(e, "code", "queue_error")
            if code == "queue_cancelled" and ticket is not None and ticket.ended_by == "admin":
                err = "An administrator cancelled your request while it was waiting."
            else:
                err = QUEUE_MESSAGES.get(code) or str(e) or "The queue could not take your request."
            status = "error"
            queue_info["state"] = code
        if status != "error":
            t0 = time.monotonic()  # timings measure generation, not time spent waiting for a slot
            retried = False
            while True:
                try:
                    async for ev in adapter.chat_stream(m_copy.real_id, messages, params):
                        if ev["type"] == "delta":
                            if t_first is None and (ev["content"] or ev["reasoning"]):
                                t_first = time.monotonic()
                            if ev["content"] or ev["reasoning"]:
                                t_last = time.monotonic()
                            if ev["content"]:
                                text.append(ev["content"])
                            if ev["reasoning"]:
                                reasoning.append(ev["reasoning"])
                            yield _sse({"type": "delta", "content": ev["content"], "reasoning": ev["reasoning"]})
                        elif ev["type"] == "status" and ev.get("state") in yaob.STATUS_STATES:
                            # a Yaob system is searching the web, reading what it found, or checking its answer
                            yield _sse({"type": "activity", **{k: ev[k] for k in ("state", "query", "count") if k in ev}})
                        elif ev["type"] == "status":  # a cold model is loading (llamacpp adapter): say so instead of going quiet
                            yield _sse({"type": "engine", "state": ev.get("state"), "model": m_copy.alias,
                                        "elapsed": ev.get("elapsed")})
                        elif ev["type"] == "sources":  # documents a Yaob system cites; the latest list wins
                            sources = merge_sources(knowledge, ev.get("sources") or [])
                            yield _sse({"type": "sources", "sources": sources, "skipped": ctx_args.get("skipped_collections", 0)})
                        elif ev["type"] == "done":
                            done_ev = ev
                            provenance = ev.get("provenance")
                        if ticket is not None and ticket.abort.is_set():  # an operator asked this request to stop
                            status, admin_stop = "stopped", True
                            break
                    break
                except AdapterError as e:
                    # The engine said the request does not fit the context window it loaded the model with:
                    # learn the window, leave out the oldest turns, try once more.
                    n_ctx = None if (retried or text or reasoning) else chat_svc.learn(st, m_copy.id, str(e), messages)
                    if n_ctx:
                        retried = True
                        messages, more = chat_svc.fit(messages, n_ctx, params["max_tokens"], chat_svc.window_for(st, m_copy)[1])
                        if more:
                            dropped += more
                            yield _sse({"type": "trimmed", "dropped": dropped})
                            continue
                    status, err = "error", str(e)
                    break
    except (asyncio.CancelledError, GeneratorExit):
        status = "stopped"
        _finish(st, ctx_args, m_copy, b_copy, params, messages, text, status, save, conv_id, asst_id, parent_for_asst,
                t0, t_first, done_ev, queue_info, sources, dropped, t_last=t_last)
        st.active[user_id] = max(0, st.active.get(user_id, 1) - 1)
        if ticket is not None:
            ticket.release() if ticket.state == "running" else ticket.cancel("client")
        raise
    st.active[user_id] = max(0, st.active.get(user_id, 1) - 1)
    if ticket is not None and ticket.state in ("running", "waiting"):
        ticket.release()
    if admin_stop:
        err = "An administrator stopped this request."
    stats = _finish(st, ctx_args, m_copy, b_copy, params, messages, text, status, save, conv_id, asst_id, parent_for_asst,
                    t0, t_first, done_ev, queue_info, sources, dropped, t_last=t_last)
    if err:
        yield _sse({"type": "error", "message": err or "The model backend failed.", "assistant_id": asst_id})
    done = {"type": "done", "assistant_id": asst_id, "status": status, "content": "".join(text),
            "reasoning": "".join(reasoning), "tech": services.filter_tech(principal, stats), "sources": sources,
            "tps": (stats or {}).get("tokens_per_s"), "trimmed": dropped or None}
    if save:  # the stored messages as /thread would return them, so the interface needs no reload
        with st.db.session() as s:
            rows = chat_svc.load_rows(s, conv_id)
            kids = chat_svc.children(rows)
            models = {m_copy.id: s.get(Model, m_copy.id)}
            srcs = {asst_id: s.get(MessageSources, asst_id).sources_enc} if sources and s.get(MessageSources, asst_id) else None
            if asst_id in rows:
                done["message"] = _out(st, s, principal, user_id, rows[asst_id], models, srcs, kids=kids)
            if user_msg_id in rows:
                done["user_message"] = _out(st, s, principal, user_id, rows[user_msg_id], models, kids=kids)
    yield _sse(done)


def _finish(st, ctx_args, m, b, params, messages, text, status, save, conv_id, asst_id, parent, t0, t_first, done_ev,
            queue_info=None, sources=None, dropped=0, t_last=None):
    stats = _stats(m, b, params, t0, t_first, time.monotonic(), done_ev, sum(len(t) for t in text), queue_info, t_last=t_last)
    meta = {}
    if dropped:
        meta["trimmed"] = dropped
    if (done_ev or {}).get("provenance"):
        meta["provenance"] = done_ev["provenance"]
    if params.get("web_search"):
        meta["web_search"] = params["web_search"]
    with st.db.session() as s:
        if save:
            s.add(Message(id=asst_id, conversation_id=conv_id, parent_id=parent, role="assistant", model_id=m.id,
                          content_enc=st.vault.encrypt("".join(text), "content"), stats=stats, status=status,
                          meta=meta or None))
            if sources:
                s.flush()
                s.add(MessageSources(message_id=asst_id, sources_enc=st.vault.encrypt(json.dumps(sources, ensure_ascii=False), "sources")))
            c = s.get(Conversation, conv_id)
            if c:
                c.active_leaf, c.updated_at = asst_id, time.time()
        ct = stats.get("completion_tokens")
        s.add(UsageEvent(user_id=ctx_args["user_id"], model_id=m.id, kind="chat", prompt_tokens=stats.get("prompt_tokens"),
                         completion_tokens=ct, tokens_source="backend" if ct is not None else "unavailable",
                         duration_s=stats.get("elapsed_s"), ephemeral=not save, status=status))
    return stats


def _check_text(ctx: Ctx, content: str | None, need: bool = True) -> str:
    maxc = ctx.st.settings.value_for(ctx.s, "chat.max_input_chars", ctx.principal)
    content = content or ""
    if need and not content.strip():
        raise HTTPException(422, {"code": "invalid", "message": "Write a message first."})
    if len(content) > maxc:
        raise HTTPException(413, {"code": "too_long", "message": f"Messages are limited to {maxc} characters."})
    return content


def _claim(ctx: Ctx, ids: list[str], c: Conversation | None) -> list[dict]:
    if not ids:
        return []
    if any(not i.startswith("ma_") for i in ids):
        _need_attach(ctx)
    try:
        return chat_svc.claim_attachments(ctx.st, ctx.s, ctx.user.id, ids, c)
    except attachments_svc.AttachmentError as e:
        raise _att_error(e) from e


def _new_user_message(ctx: Ctx, c: Conversation, parent: str | None, content: str, att_ids: list[str],
                      operation: str) -> Message:
    meta = {}
    if att_ids:
        meta["attachments"] = att_ids
    if operation != "text":
        meta["operation"] = operation
    um = Message(conversation_id=c.id, parent_id=parent, role="user", meta=meta or None,
                 content_enc=ctx.st.vault.encrypt(content, "content"))
    ctx.s.add(um)
    ctx.s.flush()
    if parent is None:
        c.title_enc = ctx.st.vault.encrypt(auto_title(content, 7, 80, "Conversation"), "title")
    return um


@router.post("/conversations/{cid}/generate")
async def generate(cid: str, body: GenIn, request: Request, ctx: Ctx = Depends(current)):
    c = _own_conv(ctx, cid)
    _need_mode(ctx, c.mode)
    if body.mode in ("regenerate", "edit") and not ctx.st.settings.value_for(ctx.s, "chat.branching", ctx.principal):
        raise HTTPException(403, {"code": "disabled", "message": "Editing and regenerating are turned off by your administrator."})
    if body.mode == "regenerate":
        target = ctx.s.get(Message, body.parent_id or "")
        if target is None or target.conversation_id != c.id or target.role != "assistant":
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        if target.kind in ("image", "video"):  # make another picture or clip from the same request
            return await _generate_media(ctx, c, body, regenerate=target)
    if body.operation in ("image", "video"):
        return await _generate_media(ctx, c, body)
    cc = ctx.s.get(ConversationContext, c.id)
    try:
        r0 = chat_context.resolve(ctx, workspace=c.mode, assistant_id=cc.assistant_id if cc else None,
                                  collection_ids=list(cc.collection_ids) if cc else [])
    except HTTPException as e:
        if e.status_code == 404:
            raise HTTPException(409, {"code": "assistant_gone", "message": "The assistant used by this conversation is no longer available to you. Remove it from the conversation to continue."}) from None
        raise
    m, b = _resolve_model(ctx, body.model_id, c.model_id or r0.assistant_model_id)
    params = _apply_assistant_params(_effective_params(ctx, m, body.params), body.params, r0)
    if web := _web_mode(m, body.web_search):
        params["web_search"] = web
    _admit(ctx)
    # Everything above only reads. This handler is a coroutine, so its session began as a reader: take the write lock explicitly (on a worker
    # thread) before the first write. Without this, two people starting a chat in the same instant made the second one fail with
    # "database is locked" (HTTP 500) because a reader cannot upgrade over another writer's commit.
    await abegin_write(ctx)
    user_msg_id = None
    if body.mode == "send":
        content = _check_text(ctx, body.content, need=not body.attachments)
        parent = body.parent_id or c.active_leaf
        pm = ctx.s.get(Message, parent) if parent else None
        if parent and (pm is None or pm.conversation_id != c.id):
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        atts = _claim(ctx, body.attachments, c)
        um = _new_user_message(ctx, c, parent, content, [a["id"] for a in atts], "text")
        user_msg_id, leaf = um.id, um.id
    elif body.mode == "edit":
        if not body.parent_id:
            raise HTTPException(422, {"code": "invalid", "message": "Provide the edited message and its id."})
        orig = ctx.s.get(Message, body.parent_id)
        if orig is None or orig.conversation_id != c.id or orig.role != "user":
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        keep = list((orig.meta or {}).get("attachments") or [])
        ids = body.attachments if "attachments" in body.model_fields_set else keep
        content = _check_text(ctx, body.content, need=not ids)
        atts = _claim(ctx, [i for i in ids if i not in keep], c)
        ids = [i for i in ids if i in keep] + [a["id"] for a in atts]
        um = Message(conversation_id=c.id, parent_id=orig.parent_id, role="user", meta={"attachments": ids} if ids else None,
                     content_enc=ctx.st.vault.encrypt(content, "content"))
        ctx.s.add(um)
        ctx.s.flush()
        user_msg_id, leaf = um.id, um.id
    else:  # regenerate: new sibling of the assistant message under the same user message
        leaf = target.parent_id
        user_msg_id = leaf
    rows = chat_svc.load_rows(ctx.s, c.id)
    path = chat_svc.path_to(rows, leaf)
    messages = chat_svc.build_messages(ctx.st, ctx.s, ctx.user.id, path, _can_see(ctx, m, b))
    c.model_id = m.id
    c.active_leaf = leaf
    last_user = next((ctx.st.vault.decrypt(x.content_enc, "content") for x in reversed(path) if x.role == "user"), "")
    r, extra, sources = _prepare_extras(ctx, c.mode, cc.assistant_id if cc else None,
                                        list(cc.collection_ids) if cc else [], last_user)
    qargs = _queue_args(ctx, b)
    ctx.s.commit()
    args = {"st": ctx.st, "user_id": ctx.user.id, "principal": ctx.principal, "extra_system": extra, "sources": sources,
            "skipped_collections": r.skipped_collections, "queue": qargs}
    return StreamingResponse(
        _stream(args, m.id, messages, params, save=True, conv_id=c.id, user_msg_id=user_msg_id, parent_for_asst=leaf, request=request),
        media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _media_modes(m: Model) -> list[str]:
    return list(media_svc.media_info(m).get("modes") or [])


async def _generate_media(ctx: Ctx, c: Conversation, body: GenIn, regenerate: Message | None = None):
    """Image or video generation as a turn of the conversation: the person's message, then a result message that
    follows the job (queued, running, done, failed, cancelled). Returns both messages; poll the job for progress."""
    from .. import prompt_override, video_attachments
    s, st, p = ctx.s, ctx.st, ctx.principal
    raw_media_atts: list[dict] = []
    if regenerate is not None:
        kind = regenerate.kind
        user_msg = s.get(Message, regenerate.parent_id or "")
        if user_msg is None:
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        prompt = st.vault.decrypt(user_msg.content_enc, "content")
        old = s.get(MediaJob, (regenerate.meta or {}).get("job_id") or "")
        source_id = (regenerate.meta or {}).get("source")
        ref_ids = list((regenerate.meta or {}).get("refs") or [])
        as_refs = bool((regenerate.meta or {}).get("ref_mode"))
        raw_media_atts = list((regenerate.meta or {}).get("media_attachments") or [])
        preset = ((regenerate.meta or {}).get("preset") or {})
        preset_id, scenes = body.preset or preset.get("id"), list(body.scenes or preset.get("scenes") or [])
        if body.media is not None:
            media_in = dict(body.media)
        else:  # the same request again, with a new random seed so it is another take, not the same picture
            media_in = json.loads(st.vault.decrypt(old.params_enc, "media")) if old and old.params_enc else {}
            media_in.pop("seed", None)
        model_id = body.model_id or regenerate.model_id
    else:
        kind = body.operation
        prompt = _check_text(ctx, body.content).strip()
        pics = [i for i in body.attachments if i.startswith(("at_", "ma_"))]
        raw_media_atts = [a.model_dump() for a in body.media_attachments] if (kind == "video" and body.media_attachments) else []
        source_id = None if raw_media_atts else (body.source_id or next(iter(pics), None))
        # every other picture of the message goes along as a reference picture (kind image only; the model must take them)
        ref_ids = [i for i in dict.fromkeys(pics) if i != source_id] if kind == "image" else []
        as_refs = False
        if kind == "video" and not raw_media_atts:
            # video: the pictures are EITHER a first frame (one picture) OR references for reference-to-video (all of them, in order). None is dropped.
            want = [i for i in dict.fromkeys(body.references) if i.startswith(("at_", "ma_"))]
            if body.references and len(want) != len(body.references):
                raise HTTPException(422, {"code": "invalid", "message": "A reference picture is not valid."})
            allp = list(dict.fromkeys(pics))
            if not want and len(allp) >= 2:
                want = allp
            if want:
                if body.source_id and body.source_id not in want:
                    raise HTTPException(422, {"code": "invalid", "message": "A first frame and reference pictures cannot be combined: use one or the other."})
                as_refs, ref_ids, source_id = True, want, None
        preset_id, scenes = body.preset, list(body.scenes)
        media_in = dict(body.media or {})
        model_id = body.model_id
    _need_mode(ctx, kind)
    m, b = _resolve_model(ctx, model_id, None, kind)
    modes = _media_modes(m)
    src = None
    refs: list[tuple[dict, bytes]] = []
    resolved_atts: list[dict] = []
    att_route: dict | None = None
    if preset_id and (source_id or ref_ids or raw_media_atts):
        raise HTTPException(422, {"code": "unsupported", "message": "iPhone Photo makes a new picture from words; it does not use attached pictures. "
                                                                    "Remove them or switch the preset off."})
    if kind == "video" and raw_media_atts:
        try:
            resolved_atts, att_route = video_attachments.validate_attachments(st, s, ctx.user.id, m, raw_media_atts)
        except video_attachments.AttachmentRoleError as e:
            raise HTTPException(e.status, {"code": e.code, "message": e.message}) from None
    elif kind == "video" and as_refs:
        cap = media_svc.video_ref_cap(m)
        if cap < 1:
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} cannot use reference pictures. Choose a model that can (for example MiniMax H3), or attach one starting picture."})
        if len(ref_ids) > cap:
            raise HTTPException(422, {"code": "too_many_pictures", "message": f"{m.alias} takes at most {cap} reference pictures; {len(ref_ids)} are attached. Remove {len(ref_ids) - cap}."})
        for rid in ref_ids:
            got = chat_svc.load_source(st, s, ctx.user.id, rid)
            if got is None or got[0]["kind"] != "image":
                raise HTTPException(404, {"code": "not_found", "message": "A reference image was not found."})
            refs.append(got)
    elif source_id:
        src = chat_svc.load_source(st, s, ctx.user.id, source_id)
        if src is None or src[0]["kind"] != "image":
            raise HTTPException(404, {"code": "not_found", "message": "The source image was not found."})
        want = ("edit", "img2img") if kind == "image" else ("i2v", "ti2v")
        if modes and not any(x in modes for x in want):
            what = "edit pictures" if kind == "image" else "animate a picture"
            raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} cannot {what}. Choose a model that can, "
                                                                        "or remove the picture."})
        if ref_ids:
            cap = int(media_svc.media_info(m).get("references") or 0) if "edit" in modes else 1
            if 1 + len(ref_ids) > max(1, cap):
                raise HTTPException(422, {"code": "too_many_pictures", "message": f"{m.alias} takes {'one picture' if cap <= 1 else f'at most {cap} pictures'}; "
                                                                                  f"{1 + len(ref_ids)} are attached. Remove {1 + len(ref_ids) - max(1, cap)} or choose another model."})
            for rid in ref_ids:
                got = chat_svc.load_source(st, s, ctx.user.id, rid)
                if got is None or got[0]["kind"] != "image":
                    raise HTTPException(404, {"code": "not_found", "message": "A reference image was not found."})
                refs.append(got)
    elif modes and kind == "video" and not any(x in modes for x in ("t2v", "ti2v")):
        raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} needs a starting picture. Attach one."})
    elif modes and kind == "image" and not any(x in modes for x in ("txt2img",)):
        raise HTTPException(422, {"code": "unsupported", "message": f"{m.alias} edits pictures. Attach the picture to change."})
    media_routes.admit_job(ctx, True, kind)
    preset_meta = None
    prompt_override_meta: dict | None = None
    if preset_id:  # the words go through the shared builder; the person's own words stay as the message
        req, preset_meta = await media_routes.preset_params(ctx, kind, m, prompt, media_in, scenes, keep_size=regenerate is not None)
    else:
        req = {**media_in, "prompt": prompt}
    use_po = bool(body.prompt_override or media_in.get("prompt_override"))
    if kind == "video" and use_po:
        info = media_svc.media_info(m)
        vmax = st.settings.value_for(s, "media.video_max_seconds", p)
        po = await prompt_override.parse_prompt_overrides(
            st, s, prompt,
            model_limits=info.get("limits"), model_defaults=info.get("defaults"),
            max_seconds=vmax, model_name=m.alias,
        )
        if po["errors"]:
            raise HTTPException(422, {"code": "prompt_override_unsupported", "message": " ".join(po["errors"])})
        if po["overrides"]:
            for k, v in po["overrides"].items():
                req[k] = v
                if k == "seconds":
                    req.pop("frames", None)
                if k in ("aspect", "quality"):
                    req.pop("width", None)
                    req.pop("height", None)
            prompt_override_meta = {"applied": po["overrides"], "source": po["source"], **({"llm_model": po["llm_model"]} if po.get("llm_model") else {})}
    if resolved_atts and att_route and att_route["family"] == "ref2va":
        req["references"] = [x["id"] for x in resolved_atts if x["role"] in ("subject", "style")]
    params = media_routes.check_params(ctx, kind, m, req)
    if regenerate is not None:
        parent_id = regenerate.parent_id
        user_msg_id = parent_id
    else:
        parent = body.parent_id or c.active_leaf
        pm = s.get(Message, parent) if parent else None
        if parent and (pm is None or pm.conversation_id != c.id):
            raise HTTPException(404, {"code": "not_found", "message": "Message not found."})
        atts = _claim(ctx, body.attachments, c)
        if source_id and source_id not in [a["id"] for a in atts]:
            atts += _claim(ctx, [source_id], c)
        if as_refs:
            miss = [r for r in ref_ids if r not in [a["id"] for a in atts]]
            if miss:
                atts += _claim(ctx, miss, c)
        if resolved_atts:
            miss = [x["id"] for x in resolved_atts if x["id"] not in [a["id"] for a in atts]]
            if miss:
                atts += _claim(ctx, miss, c)
        um = _new_user_message(ctx, c, parent, prompt, [a["id"] for a in atts], kind)
        if preset_meta:  # so editing the message later keeps the preset
            um.meta = {**(um.meta or {}), "preset": {"id": preset_meta["id"], "scenes": preset_meta["scenes"]}}
        parent_id = user_msg_id = um.id
    job_id = media_svc.new_job_id()
    meta = {"job_id": job_id, "operation": kind}
    if source_id:
        meta["source"] = source_id
    if ref_ids:
        meta["refs"] = ref_ids
    if as_refs:
        meta["ref_mode"] = True
    if resolved_atts:
        meta["media_attachments"] = resolved_atts
    if preset_meta:
        meta["preset"] = {"id": preset_meta["id"], "label": preset_meta["label"], "scenes": preset_meta["scenes"]}
    am = Message(conversation_id=c.id, parent_id=parent_id, role="assistant", kind=kind, model_id=m.id, status="pending",
                 content_enc=st.vault.encrypt(prompt, "content"), meta=meta)
    s.add(am)
    s.flush()
    c.active_leaf, c.updated_at = am.id, time.time()
    days = st.settings.value_for(s, "privacy.chat_retention_days", p)
    expires = c.expires_at or (time.time() + days * 86400 if days and days > 0 else None)
    am_id = am.id
    s.commit()
    try:
        if resolved_atts:
            ad = adapter_for(b, st)
            eng_fields = await video_attachments.upload_for_engine(st, ctx.user.id, m, ad, resolved_atts, res_block=params.get("_res"))
            params.update(eng_fields)
        elif src is not None:  # the engine reads source images from its own upload store
            ad = adapter_for(b, st)
            sdata, smime = src[1], src[0]["mime"]
            if params.get("_res"):   # a quality + aspect was asked for: the picture is brought to that shape first (trimmed a little, or extended; never stretched)
                from .. import media_post
                sdata, smime, fit = await media_post.fit_source(st, sdata, smime, params["_res"]["aspect"], params["_res"].get("native"))
                params["_res"]["source_fit"] = fit
            ref = await ad.media_upload(sdata, smime, "source." + smime.split("/")[-1])
            params["reference_image" if kind == "image" else "start_image"] = ref
            if refs:  # the engine numbers the pictures in the order it receives them: the source first
                params["extra_references"] = [await ad.media_upload(d[1], d[0]["mime"], f"reference-{n + 2}." + d[0]["mime"].split("/")[-1]) for n, d in enumerate(refs)]
        if as_refs:  # reference-to-video: every picture goes to the model, in the order shown (the engine names them <Picture 1> ..)
            ad = adapter_for(b, st)
            params["extra_references"] = [await ad.media_upload(d[1], d[0]["mime"], f"reference-{n + 1}." + d[0]["mime"].split("/")[-1]) for n, d in enumerate(refs)]
        extra_p = {
            **({"references": [{"image": n + 1, "asset": rid} for n, rid in enumerate(ref_ids)]} if as_refs else {}),
            **({"media_attachments": resolved_atts} if resolved_atts else {}),
            **({"h3_route": att_route} if att_route else {}),
            **({"prompt_overrides": prompt_override_meta} if prompt_override_meta else {}),
        } or None
        await media_svc.submit(st, ctx.user, kind, m, b, params, True, expires, job_id=job_id, conversation_id=c.id,
                               message_id=am_id, extra_params=extra_p)
    except AdapterError as e:
        am = s.get(Message, am_id)
        am.status, am.meta = "error", {**meta, "error": str(e)[:300]}
        s.commit()
    else:
        await media_svc.refresh(st, job_id)
    s.expire_all()
    rows = chat_svc.load_rows(s, c.id)
    kids = chat_svc.children(rows)
    models = {m.id: s.get(Model, m.id)}
    return {"message": _msg_out(ctx, rows[am_id], models, kids=kids),
            "user_message": _msg_out(ctx, rows[user_msg_id], models, kids=kids) if user_msg_id in rows else None}


@router.post("/ephemeral/generate")
async def ephemeral_generate(body: EphemeralIn, request: Request, ctx: Ctx = Depends(current)):
    """No-save conversation: the transcript is held by the client; nothing is written to the chat tables."""
    _need_mode(ctx, body.workspace)
    ctx.need("chat.ephemeral")
    if not ctx.st.settings.value_for(ctx.s, "privacy.ephemeral_allowed", ctx.principal):
        raise HTTPException(403, {"code": "ephemeral_disabled", "message": "No-save conversations are turned off for you by your organisation's policy."})
    chat_context.check_collection_ids(ctx, body.collection_ids)
    r0 = chat_context.resolve(ctx, workspace=body.workspace, assistant_id=body.assistant_id, collection_ids=body.collection_ids)
    m, b = _resolve_model(ctx, body.model_id, r0.assistant_model_id)
    params = _apply_assistant_params(_effective_params(ctx, m, body.params), body.params, r0)
    if web := _web_mode(m, body.web_search):
        params["web_search"] = web
    _admit(ctx)
    raw = []
    for x in body.messages:
        if x.get("role") not in ("user", "assistant") or not isinstance(x.get("content"), str):
            raise HTTPException(422, {"code": "invalid", "message": "Each message needs a role and text."})
        ids = x.get("attachments") or []
        if not isinstance(ids, list) or len(ids) > 10 or not all(isinstance(i, str) for i in ids):
            raise HTTPException(422, {"code": "invalid", "message": "attachments must be a list of up to 10 ids."})
        if ids and any(not i.startswith("ma_") for i in ids):
            _need_attach(ctx)
        _check_text(ctx, x["content"], need=False)
        raw.append({"role": x["role"], "content": x["content"], "attachments": ids})
    if not raw or raw[-1]["role"] != "user":
        raise HTTPException(422, {"code": "invalid", "message": "Send a message first."})
    msgs = chat_svc.ephemeral_messages(ctx.st, ctx.s, ctx.user.id, raw, _can_see(ctx, m, b))
    r, extra, sources = _prepare_extras(ctx, body.workspace, body.assistant_id, body.collection_ids, raw[-1]["content"])
    qargs = _queue_args(ctx, b)
    ctx.s.commit()
    args = {"st": ctx.st, "user_id": ctx.user.id, "principal": ctx.principal, "extra_system": extra, "sources": sources,
            "skipped_collections": r.skipped_collections, "queue": qargs}
    return StreamingResponse(
        _stream(args, m.id, msgs, params, save=False, conv_id=None, user_msg_id=None, parent_for_asst=None, request=request),
        media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/protection")
def protection(request: Request, ctx: Ctx = Depends(current), model_id: str | None = None, ephemeral: bool = False):
    """'How is this chat protected?' — statements derived from the live configuration, not marketing."""
    s, st, p = ctx.s, ctx.st, ctx.principal
    g = lambda k: st.settings.value_for(s, k, p)  # noqa: E731
    from ..deps import is_https
    m = b = None
    if model_id:
        m, b = _resolve_model(ctx, model_id, None)
    external = bool(m and services.is_external(m, b))
    days = g("privacy.chat_retention_days")
    lines = []
    https = is_https(request)
    lines.append({"topic": "In transit", "status": "ok" if https else "warn",
                  "text": "This connection to Semechka is encrypted (HTTPS)." if https else
                          "This connection to Semechka is not encrypted (plain HTTP). Use it only on a network you trust, or ask your administrator to enable HTTPS."})
    if m:
        local_text = ("runs on an external service outside this organisation's network. Your messages are sent there in readable form."
                      if external else
                      f"is processed by the '{b.name}' backend ({b.adapter}) configured by your administrator.")
        lines.append({"topic": "Where it is processed", "status": "warn" if external else "info",
                      "text": f"The model '{m.alias}' {local_text} While it answers, that backend must read your messages in plain text; this is not end-to-end encryption."})
    else:
        lines.append({"topic": "Where it is processed", "status": "info",
                      "text": "The model backend must read your messages in plain text in order to answer. This is not end-to-end encryption."})
    if ephemeral:
        lines.append({"topic": "Stored history", "status": "ok",
                      "text": "Not saved. This conversation is not written to the chat database; it disappears when you close or reload the page. Usage counts (no text) are still recorded for quotas."})
    elif days == 0:
        lines.append({"topic": "Stored history", "status": "info", "text": "Chat history is not stored in this deployment."})
    else:
        lines.append({"topic": "Stored history", "status": "info",
                      "text": (f"Saved for {days} days, then deleted automatically." if days > 0 else "Saved until you delete it.")
                              + " Stored text is encrypted with a key held on the server; backups carry the same encryption and expire on their own schedule."})
    if st.settings.deployment(s, "privacy.admin_content_access") == "audited":
        who = ("Your organisation allows audited access: a person holding the 'Read other people's conversations' permission "
               "can open a conversation after stating a reason. Every such access is written to the audit log and listed in "
               "your account under Privacy. No other administrator screen shows conversations.")
    else:
        who = ("No administrator screen in Semechka shows other people's conversations, and technical or admin permissions "
               "never include reading them.")
    lines.append({"topic": "Who can read it", "status": "info",
                  "text": who + " A person with direct access to the server's files and its encryption key could still read "
                                "stored text, so host access should be limited."})
    if g("chat.attachments") and p.can("chat.attach"):
        lines.append({"topic": "Attachments", "status": "info",
                      "text": "Files you attach are stored encrypted with the conversation and deleted with it. Images are sent "
                              "to the model only when it can read images. When you edit or animate a picture, a copy is handed "
                              "to the inference engine, which keeps uploaded pictures in its own storage; Semechka cannot delete "
                              "them there, so ask your administrator how that storage is cleaned."})
    if p.can("mode.knowledge") and g("modes.knowledge.enabled"):
        lines.append({"topic": "Knowledge", "status": "info",
                      "text": "Documents in your knowledge collections are stored encrypted. To search one, its passages are decrypted into the "
                              "server's memory only (never written to disk readable) and kept there briefly. The best-matching passages are then sent to "
                              "the model backend together with your question, in readable form, like any other part of your message. Search is by keyword, "
                              "not by meaning."})
    lines.append({"topic": "Logs", "status": "ok", "text": "Message text is never written to the audit log or application logs."})
    mode = g("privacy.mode")
    mode_text = {"standard": "Standard private deployment.", "user_controlled": "You control your own history within the limits above.",
                 "enterprise": "This is an organisation-managed deployment. Your organisation may set retention and review rules that apply to you."}[mode]
    notice = st.settings.deployment(s, "privacy.notice")
    return {"mode": mode, "summary": mode_text, "lines": lines, "organisation_notice": notice,
            "external": external, "ephemeral": ephemeral}


@router.get("/stats-fields")
def stats_fields(ctx: Ctx = Depends(current)):
    return {"fields": services.tech_fields_allowed(ctx.principal)}
