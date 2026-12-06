"""Work Profiles, projects, conversations, memory, decisions, findings and artifacts (PLAN.md 4.1).

`ProfileScope` is the single choke point: every read or write of profile data starts from one, and a scope can only be made by
`for_user` / `for_user_id`, which load the profile with `owner_user_id == user` and answer a uniform 404 otherwise. Queries filter
on `profile_id` before anything is decrypted; profile content is sealed with the vault purpose `wp:<profile_id>:content`, so a
row that reaches the wrong scope fails AES-GCM authentication instead of leaking. Conversations and messages (org-owned) use
`org:<org_id>:content`. The model never supplies a profile id: the engine builds the scope server-side.

Services take a writer session where they write (routers and the engine decide how long it is held). They return ORM rows;
`*_view` functions turn rows into the JSON the API sends.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import delete, func, literal_column, or_, select, update
from sqlalchemy.exc import IntegrityError

from ..mdtext import auto_title
from ..models import Conversation, Message, uid
from ..models_tenancy import OrgMember
from .gate import WorkError
from .models import (ChatConversationProject, WkAgent, WkEvent, WkExecSession, WkInbox, WkPlanVersion, WkRun, WkRunCache,
                     WkSource, WkStep, WkTask, WkToolCall, WorkArtifact2, WorkArtifactMeta, WorkArtifactVersion, WorkChunk,
                     WorkConversation, WorkConversationMeta, WorkDecision, WorkFinding, WorkMemory, WorkMessage, WorkPackLog,
                     WorkProfile, WorkProject, WorkProjectMeta, WorkSource)
from .storage import StorageError, get_storage

MODES = ("ask", "auto", "full")
MEMORY_KINDS = ("fact", "preference", "context", "lesson")
FINDING_STATUS = ("verified", "conflicting", "assumption", "open")
ARTIFACT_KINDS = ("report", "document", "chart", "code", "data", "html", "image", "video", "other")
ACTIVE_RUN = ("planning", "planned", "running", "paused", "wrapping_up", "cancelling")
MAX_TEXT = 16000


# ---------------------------------------------------------------------------------------------------------------------------
# Crypto helpers (purposes are the isolation boundary: see models.py)
# ---------------------------------------------------------------------------------------------------------------------------
def enc_profile(st, profile_id: str, text: str) -> str:
    return st.vault.encrypt(text or "", f"wp:{profile_id}:content")


def dec_profile(st, profile_id: str, blob: str) -> str:
    return st.vault.decrypt(blob, f"wp:{profile_id}:content") if blob else ""


def enc_org(st, org_id: str, text: str) -> str:
    return st.vault.encrypt(text or "", f"org:{org_id}:content")


def dec_org(st, org_id: str, blob: str) -> str:
    return st.vault.decrypt(blob, f"org:{org_id}:content") if blob else ""


def limit_value(st, s, key: str, default: int) -> int:
    try:
        v = st.settings.deployment(s, key)
        return int(v) if v is not None else default
    except Exception:
        return default


def _nf(what: str = "Profile") -> WorkError:
    return WorkError("not_found", f"{what} not found.", 404)


def _text(v, name: str, limit: int = MAX_TEXT, *, required: bool = False) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise WorkError("invalid", f"{name} must be text.", 422)
    v = v.strip()
    if required and not v:
        raise WorkError("invalid", f"{name} is required.", 422)
    if len(v) > limit:
        raise WorkError("invalid", f"{name} is limited to {limit} characters.", 422)
    return v


def _json_dict(v, name: str, max_chars: int = 8000) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise WorkError("invalid", f"{name} must be an object.", 422)
    try:
        if len(json.dumps(v)) > max_chars:
            raise WorkError("invalid", f"{name} is too large.", 422)
    except TypeError:
        raise WorkError("invalid", f"{name} must be plain data.", 422) from None
    return v


def _mode(v, *, nullable: bool = False) -> str | None:
    if v is None and nullable:
        return None
    if v not in MODES:
        raise WorkError("invalid", "Permission mode must be ask, auto or full.", 422)
    return v


# ---------------------------------------------------------------------------------------------------------------------------
# ProfileScope
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ProfileScope:
    org_id: str
    user_id: str
    profile_id: str
    project_id: str | None = None
    readable: tuple[str, ...] = ()      # other profiles that granted THIS profile read access to their profile-wide knowledge


def for_user_id(st, s, user_id: str, profile_id: str, project_id: str | None = None, *, include_archived: bool = False) -> ProfileScope:
    p = s.get(WorkProfile, profile_id) if profile_id else None
    if p is None or p.owner_user_id != user_id or (p.archived and not include_archived):
        raise _nf()
    m = s.get(OrgMember, (p.org_id, user_id))
    if m is None or m.status != "active":
        raise _nf()
    if project_id is not None:
        pj = s.get(WorkProject, project_id)
        if pj is None or pj.profile_id != p.id:
            raise _nf("Project")
    mine = s.execute(select(WorkProfile).where(WorkProfile.owner_user_id == user_id, WorkProfile.archived == False)).scalars()  # noqa: E712
    readable = tuple(sorted(o.id for o in mine if o.id != p.id and p.id in (o.cross_profile_grants or [])))
    return ProfileScope(p.org_id, user_id, p.id, project_id, readable)


def for_user(st, s, principal, profile_id: str, project_id: str | None = None, *, include_archived: bool = False) -> ProfileScope:
    """The only way to get a ProfileScope for a request. Raises WorkError 404 for anything not the caller's."""
    return for_user_id(st, s, principal.user_id, profile_id, project_id, include_archived=include_archived)


def project_scope(st, s, principal, project_id: str) -> ProfileScope:
    pj = s.get(WorkProject, project_id)
    if pj is None or pj.owner_user_id != principal.user_id:
        raise _nf("Project")
    return for_user(st, s, principal, pj.profile_id, pj.id)


def _profile(s, scope: ProfileScope) -> WorkProfile:
    p = s.get(WorkProfile, scope.profile_id)
    if p is None:
        raise _nf()
    return p


def _project(s, scope: ProfileScope, project_id: str | None = None) -> WorkProject:
    pj = s.get(WorkProject, project_id or scope.project_id or "")
    if pj is None or pj.profile_id != scope.profile_id:
        raise _nf("Project")
    return pj


# ---------------------------------------------------------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------------------------------------------------------
def _user_org(s, user_id: str) -> str:
    m = s.execute(select(OrgMember).where(OrgMember.user_id == user_id, OrgMember.status == "active")
                  .order_by(OrgMember.created_at)).scalars().first()
    if m is None:
        raise WorkError("no_org", "You are not a member of an organisation.", 403)
    return m.org_id


def _name_free(s, owner: str, name: str, *, except_id: str | None = None) -> None:
    q = select(WorkProfile.id).where(WorkProfile.owner_user_id == owner, func.lower(WorkProfile.name) == name.lower())
    for (pid,) in s.execute(q).all():
        if pid != except_id:
            raise WorkError("conflict", "You already have a profile with that name.", 409)


def create_profile(st, s, principal, *, name: str, description: str = "", identity: str = "", instructions: str = "",
                   background: str = "", model_prefs: dict | None = None, research_prefs: dict | None = None,
                   exec_prefs: dict | None = None, tool_prefs: dict | None = None, limits: dict | None = None,
                   permission_mode: str = "ask", color: str = "") -> WorkProfile:
    name = _text(name, "Name", 120, required=True)
    uid_ = principal.user_id
    cap = limit_value(st, s, "work2.profiles.max_per_user", 20)
    n = s.execute(select(func.count()).select_from(WorkProfile).where(WorkProfile.owner_user_id == uid_, WorkProfile.archived == False)).scalar()  # noqa: E712
    if n >= cap:
        raise WorkError("limit", f"You can have up to {cap} profiles. Archive one first.", 409)
    _name_free(s, uid_, name)
    p = WorkProfile(id=uid("wp_"), org_id=_user_org(s, uid_), owner_user_id=uid_, name=name,
                    description=_text(description, "Description", 500), color=_text(color, "Colour", 16),
                    model_prefs=_json_dict(model_prefs, "Model preferences"), research_prefs=_json_dict(research_prefs, "Research preferences"),
                    exec_prefs=_json_dict(exec_prefs, "Execution preferences"), tool_prefs=_json_dict(tool_prefs, "Tool preferences"),
                    limits=_json_dict(limits, "Limits"), permission_mode=_mode(permission_mode), cross_profile_grants=[])
    p.identity_enc = enc_profile(st, p.id, _text(identity, "Identity"))
    p.instructions_enc = enc_profile(st, p.id, _text(instructions, "Instructions"))
    p.background_enc = enc_profile(st, p.id, _text(background, "Background"))
    s.add(p)
    s.flush()
    return p


_PROFILE_PATCH = {"name", "description", "identity", "instructions", "background", "model_prefs", "research_prefs", "exec_prefs",
                  "tool_prefs", "limits", "permission_mode", "color", "cross_profile_grants", "archived"}


def update_profile(st, s, scope: ProfileScope, patch: dict) -> WorkProfile:
    p = _profile(s, scope)
    bad = set(patch) - _PROFILE_PATCH
    if bad:
        raise WorkError("invalid", f"Unknown field: {sorted(bad)[0]}.", 422)
    if "name" in patch:
        name = _text(patch["name"], "Name", 120, required=True)
        _name_free(s, p.owner_user_id, name, except_id=p.id)
        p.name = name
    if "description" in patch:
        p.description = _text(patch["description"], "Description", 500)
    if "color" in patch:
        p.color = _text(patch["color"], "Colour", 16)
    for k in ("identity", "instructions", "background"):
        if k in patch:
            setattr(p, f"{k}_enc", enc_profile(st, p.id, _text(patch[k], k.capitalize())))
    for k, label in (("model_prefs", "Model preferences"), ("research_prefs", "Research preferences"),
                     ("exec_prefs", "Execution preferences"), ("tool_prefs", "Tool preferences"), ("limits", "Limits")):
        if k in patch:
            setattr(p, k, _json_dict(patch[k], label))
    if "permission_mode" in patch:
        p.permission_mode = _mode(patch["permission_mode"])
    if "cross_profile_grants" in patch:
        ids = patch["cross_profile_grants"]
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > 50:
            raise WorkError("invalid", "Grants must be a list of profile ids.", 422)
        mine = {x for (x,) in s.execute(select(WorkProfile.id).where(WorkProfile.owner_user_id == p.owner_user_id)).all()}
        if any(i not in mine or i == p.id for i in ids):
            raise _nf()      # only your own other profiles can be granted access
        p.cross_profile_grants = sorted(set(ids))
    if "archived" in patch:
        p.archived = bool(patch["archived"])
    p.updated_at = time.time()
    s.flush()
    return p


def list_profiles(st, s, principal, *, include_archived: bool = False) -> list[WorkProfile]:
    q = select(WorkProfile).where(WorkProfile.owner_user_id == principal.user_id)
    if not include_archived:
        q = q.where(WorkProfile.archived == False)  # noqa: E712
    return list(s.execute(q.order_by(WorkProfile.created_at)).scalars())


def profile_view(st, s, p: WorkProfile, *, detail: bool = True) -> dict:
    out = {"id": p.id, "name": p.name, "description": p.description, "color": p.color, "permission_mode": p.permission_mode,
           "archived": p.archived, "created_at": p.created_at, "updated_at": p.updated_at}
    if detail:
        out.update({"identity": dec_profile(st, p.id, p.identity_enc), "instructions": dec_profile(st, p.id, p.instructions_enc),
                    "background": dec_profile(st, p.id, p.background_enc), "model_prefs": p.model_prefs or {},
                    "research_prefs": p.research_prefs or {}, "exec_prefs": p.exec_prefs or {}, "tool_prefs": p.tool_prefs or {},
                    "limits": p.limits or {}, "cross_profile_grants": p.cross_profile_grants or []})
        out["counts"] = {
            "projects": s.execute(select(func.count()).select_from(WorkProject).where(WorkProject.profile_id == p.id)).scalar(),
            "knowledge": s.execute(select(func.count()).select_from(WorkSource).where(WorkSource.profile_id == p.id)).scalar(),
            "memories": s.execute(select(func.count()).select_from(WorkMemory).where(WorkMemory.profile_id == p.id,
                                                                                   WorkMemory.status != "rejected")).scalar(),
            "conversations": s.execute(select(func.count()).select_from(WorkConversation).where(WorkConversation.profile_id == p.id)).scalar()}
    return out


# ---------------------------------------------------------------------------------------------------------------------------
# Purge (profile or one project): rows, blobs, index
# ---------------------------------------------------------------------------------------------------------------------------
def _guard_idle(s, profile_id: str, project_id: str | None) -> None:
    q = select(func.count()).select_from(WkRun).where(WkRun.profile_id == profile_id, WkRun.status.in_(ACTIVE_RUN))
    if project_id:
        q = q.where(WkRun.project_id == project_id)
    if s.execute(q).scalar():
        raise WorkError("busy", "A run is still active here. Stop it first.", 409)


def _purge(st, s, profile_id: str, project_id: str | None) -> dict:
    """Delete everything of a profile (project_id None) or of one project. Active runs block it."""
    from . import knowledge
    _guard_idle(s, profile_id, project_id)
    store = get_storage(st)

    def where(model):
        c = [model.profile_id == profile_id]
        if project_id:
            c.append(model.project_id == project_id)
        return c

    # host workspaces (execution host files) of the projects / standalone conversations removed here: deleted after commit
    wsq = select(WorkProject.workspace_id).where(WorkProject.profile_id == profile_id)
    if project_id:
        wsq = wsq.where(WorkProject.id == project_id)
    host_ws = [w for (w,) in s.execute(wsq).all() if w]
    if project_id is None:
        host_ws += [w for (w,) in s.execute(select(WorkConversation.workspace_id).where(
            WorkConversation.profile_id == profile_id, WorkConversation.project_id.is_(None))).all() if w]
    if host_ws:
        from . import events, hostgc

        def _gc(ws=host_ws):
            hostgc.enqueue(st, workspaces=ws)
            hostgc.schedule_drain(st)
        events.on_commit(st, s, _gc)
    art_rows = s.execute(select(WorkArtifact2.id, WorkArtifact2.blob_ref).where(*where(WorkArtifact2))).all()
    art_ids = [aid for aid, _ in art_rows]
    refs = [r for (r,) in s.execute(select(WorkSource.blob_ref).where(*where(WorkSource))).all() if r]
    refs += [r for _, r in art_rows if r]
    if art_ids:
        refs += [r for (r,) in s.execute(select(WorkArtifactVersion.blob_path).where(WorkArtifactVersion.artifact_id.in_(art_ids))).all() if r]
    refs = list(dict.fromkeys(refs))
    runs = [r for (r,) in s.execute(select(WkRun.id).where(*where(WkRun))).all()]
    convs = [c for (c,) in s.execute(select(WorkConversation.id).where(*where(WorkConversation))).all()]
    if project_id is None:
        conv_runs = []
        proj_ids = [pid_ for (pid_,) in s.execute(select(WorkProject.id).where(WorkProject.profile_id == profile_id)).all()]
    else:
        conv_runs = [r for (r,) in s.execute(select(WkRun.id).where(WkRun.conversation_id.in_(convs or [""]))).all()]
        proj_ids = [project_id]
    runs = list(dict.fromkeys(runs + conv_runs))
    agents = [a for (a,) in s.execute(select(WkAgent.id).where(WkAgent.run_id.in_(runs or [""]))).all()]
    n = Counter()
    for model, col, ids in ((WkStep, WkStep.agent_id, agents), (WkToolCall, WkToolCall.run_id, runs), (WkInbox, WkInbox.run_id, runs),
                            (WkEvent, WkEvent.run_id, runs), (WkRunCache, WkRunCache.run_id, runs),
                            (WkPlanVersion, WkPlanVersion.run_id, runs), (WkAgent, WkAgent.run_id, runs), (WkTask, WkTask.run_id, runs),
                            (WkExecSession, WkExecSession.run_id, runs), (WkRun, WkRun.id, runs)):
        if ids:
            n[model.__tablename__] += s.execute(delete(model).where(col.in_(ids))).rowcount or 0
    s.execute(delete(WkSource).where(*where(WkSource)))
    s.execute(delete(WorkPackLog).where(*where(WorkPackLog)))
    s.execute(delete(WorkChunk).where(*where(WorkChunk)))
    if art_ids:
        s.execute(delete(WorkArtifactVersion).where(WorkArtifactVersion.artifact_id.in_(art_ids)))
        s.execute(delete(WorkArtifactMeta).where(WorkArtifactMeta.artifact_id.in_(art_ids)))
    for model in (WorkSource, WorkMemory, WorkDecision, WorkFinding, WorkArtifact2):
        n[model.__tablename__] += s.execute(delete(model).where(*where(model))).rowcount or 0
    if convs:
        s.execute(delete(WorkConversationMeta).where(WorkConversationMeta.conversation_id.in_(convs)))
        s.execute(delete(WorkMessage).where(WorkMessage.conversation_id.in_(convs)))
        n["wp_conversations"] += s.execute(delete(WorkConversation).where(WorkConversation.id.in_(convs))).rowcount or 0
    if proj_ids:
        s.execute(delete(WorkProjectMeta).where(WorkProjectMeta.project_id.in_(proj_ids)))
        s.execute(delete(ChatConversationProject).where(ChatConversationProject.project_id.in_(proj_ids)))
    if project_id is None:
        s.execute(delete(ChatConversationProject).where(ChatConversationProject.profile_id == profile_id))
    s.flush()
    for ref in refs:
        try:
            store.delete(ref)
        except StorageError:
            pass
    if project_id is None:
        store.purge_scope(f"wp/{profile_id}")
    knowledge.invalidate(st, profile_id)
    return dict(n)


def archive_profile(st, s, scope: ProfileScope) -> WorkProfile:
    return update_profile(st, s, scope, {"archived": True})


def purge_profile(st, s, scope: ProfileScope) -> dict:
    """Remove the profile and all it holds (rows and blobs). The profile's other-profile grants disappear with it."""
    p = _profile(s, scope)
    res = _purge(st, s, p.id, None)
    for o in s.execute(select(WorkProfile).where(WorkProfile.owner_user_id == p.owner_user_id)).scalars():
        if p.id in (o.cross_profile_grants or []):
            o.cross_profile_grants = [g for g in o.cross_profile_grants if g != p.id]
    s.execute(delete(WorkProject).where(WorkProject.profile_id == p.id))
    s.delete(p)
    s.flush()
    return res


# ---------------------------------------------------------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------------------------------------------------------
def create_project(st, s, scope: ProfileScope, *, name: str, brief: str = "", objectives: str = "", instructions: str = "",
                   permission_mode: str | None = None, model_prefs: dict | None = None) -> WorkProject:
    p = _profile(s, scope)
    name = _text(name, "Name", 160, required=True)
    if s.execute(select(WorkProject.id).where(WorkProject.profile_id == p.id, func.lower(WorkProject.name) == name.lower())).first():
        raise WorkError("conflict", "This profile already has a project with that name.", 409)
    pj = WorkProject(id=uid("wpj_"), profile_id=p.id, org_id=p.org_id, owner_user_id=p.owner_user_id, name=name,
                     permission_mode=_mode(permission_mode, nullable=True), model_prefs=_json_dict(model_prefs, "Model preferences"))
    pj.brief_enc = enc_profile(st, p.id, _text(brief, "Brief"))
    pj.objectives_enc = enc_profile(st, p.id, _text(objectives, "Objectives"))
    pj.instructions_enc = enc_profile(st, p.id, _text(instructions, "Instructions"))
    s.add(pj)
    s.flush()
    return pj


def project_meta_map(s, project_ids: list[str]) -> dict[str, WorkProjectMeta]:
    if not project_ids:
        return {}
    rows = s.execute(select(WorkProjectMeta).where(WorkProjectMeta.project_id.in_(project_ids))).scalars()
    return {m.project_id: m for m in rows}


def update_project(st, s, scope: ProfileScope, patch: dict) -> WorkProject:
    pj = _project(s, scope)
    bad = set(patch) - {"name", "brief", "objectives", "instructions", "permission_mode", "model_prefs", "status", "pinned"}
    if bad:
        raise WorkError("invalid", f"Unknown field: {sorted(bad)[0]}.", 422)
    ts = time.time()
    if "name" in patch:
        name = _text(patch["name"], "Name", 160, required=True)
        for (i,) in s.execute(select(WorkProject.id).where(WorkProject.profile_id == pj.profile_id, func.lower(WorkProject.name) == name.lower())).all():
            if i != pj.id:
                raise WorkError("conflict", "This profile already has a project with that name.", 409)
        pj.name = name
    for k, label in (("brief", "Brief"), ("objectives", "Objectives"), ("instructions", "Instructions")):
        if k in patch:
            setattr(pj, f"{k}_enc", enc_profile(st, pj.profile_id, _text(patch[k], label)))
    if "permission_mode" in patch:
        pj.permission_mode = _mode(patch["permission_mode"], nullable=True)
    if "model_prefs" in patch:
        pj.model_prefs = _json_dict(patch["model_prefs"], "Model preferences")
    if "status" in patch:
        if patch["status"] not in ("active", "archived"):
            raise WorkError("invalid", "Status must be active or archived.", 422)
        pj.status = patch["status"]
    if "pinned" in patch:
        meta = s.get(WorkProjectMeta, pj.id)
        if meta is None:
            meta = WorkProjectMeta(project_id=pj.id, pinned=False, updated_at=ts)
            s.add(meta)
        pinned = bool(patch["pinned"])
        meta.pinned = pinned
        meta.pinned_at = ts if pinned else None
        meta.updated_at = ts
    pj.updated_at = ts
    s.flush()
    return pj


def list_projects(st, s, scope: ProfileScope, *, include_archived: bool = False) -> list[WorkProject]:
    q = select(WorkProject).where(WorkProject.profile_id == scope.profile_id)
    if not include_archived:
        q = q.where(WorkProject.status == "active")
    rows = list(s.execute(q.order_by(WorkProject.created_at)).scalars())
    if not rows:
        return rows
    metas = project_meta_map(s, [p.id for p in rows])
    rows.sort(key=lambda p: (
        not bool(metas[p.id].pinned) if p.id in metas else True,
        -(metas[p.id].pinned_at or p.updated_at or p.created_at) if (p.id in metas and metas[p.id].pinned) else p.created_at,
    ))
    return rows


def project_view(st, s, pj: WorkProject, *, meta: WorkProjectMeta | None = None) -> dict:
    pid = pj.profile_id
    if meta is None:
        meta = s.get(WorkProjectMeta, pj.id)
    pinned = bool(meta.pinned) if meta is not None else False
    pinned_at = meta.pinned_at if (meta is not None and pinned) else None
    now_ts = time.time()
    chat_count = s.execute(
        select(func.count()).select_from(ChatConversationProject)
        .join(Conversation, Conversation.id == ChatConversationProject.conversation_id)
        .where(
            ChatConversationProject.project_id == pj.id,
            Conversation.user_id == pj.owner_user_id,
            or_(Conversation.expires_at.is_(None), Conversation.expires_at > now_ts),
        )
    ).scalar() or 0
    return {"id": pj.id, "profile_id": pid, "name": pj.name, "brief": dec_profile(st, pid, pj.brief_enc),
            "objectives": dec_profile(st, pid, pj.objectives_enc), "instructions": dec_profile(st, pid, pj.instructions_enc),
            "permission_mode": pj.permission_mode, "model_prefs": pj.model_prefs or {}, "workspace_id": pj.workspace_id,
            "status": pj.status, "pinned": pinned, "pinned_at": pinned_at,
            "created_at": pj.created_at, "updated_at": pj.updated_at,
            "counts": {"knowledge": s.execute(select(func.count()).select_from(WorkSource).where(WorkSource.project_id == pj.id)).scalar(),
                       "decisions": s.execute(select(func.count()).select_from(WorkDecision).where(WorkDecision.project_id == pj.id)).scalar(),
                       "conversations": s.execute(select(func.count()).select_from(WorkConversation).where(WorkConversation.project_id == pj.id)).scalar(),
                       "chat_conversations": chat_count}}


def archive_project(st, s, scope: ProfileScope) -> WorkProject:
    return update_project(st, s, scope, {"status": "archived"})


def purge_project(st, s, scope: ProfileScope) -> dict:
    pj = _project(s, scope)
    res = _purge(st, s, pj.profile_id, pj.id)
    s.delete(pj)
    s.flush()
    return res


# ---------------------------------------------------------------------------------------------------------------------------
# Memories
# ---------------------------------------------------------------------------------------------------------------------------
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def norm_text(t: str) -> str:
    return " ".join(_PUNCT.sub(" ", t.casefold()).split())


def _tri(t: str) -> Counter:
    t = f"  {norm_text(t)}  "
    return Counter(t[i:i + 3] for i in range(len(t) - 2))


def similarity(a: str, b: str) -> float:
    """Cosine of character-trigram counts: lexical, deterministic, language-independent (works for Russian word forms)."""
    x, y = _tri(a), _tri(b)
    dot = sum(v * y.get(k, 0) for k, v in x.items())
    na, nb = sum(v * v for v in x.values()) ** 0.5, sum(v * v for v in y.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


DUP_SIMILARITY = 0.9
SECRET = re.compile(r"(?i)(api[_-]?key|secret|passw(or)?d|token|bearer\s+[a-z0-9._-]{12,}|sk-[a-z0-9]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY)")


def _memory_row(st, s, pid: str, project_id: str | None, scope_kind: str, kind: str, text: str, status: str, provenance: dict,
                pinned: bool = False) -> WorkMemory:
    text = _text(text, "Memory", 600, required=True)
    if kind not in MEMORY_KINDS:
        raise WorkError("invalid", f"Kind must be one of {', '.join(MEMORY_KINDS)}.", 422)
    if scope_kind not in ("profile", "project"):
        raise WorkError("invalid", "Scope must be profile or project.", 422)
    if scope_kind == "project" and not project_id:
        raise WorkError("invalid", "A project memory needs a project.", 422)
    if scope_kind == "profile":
        project_id = None
    if SECRET.search(text):
        raise WorkError("secret", "That looks like a secret or credential, so it was not saved.", 422)
    cap = limit_value(st, s, "work2.memory.max_items", 2000)
    if s.execute(select(func.count()).select_from(WorkMemory).where(WorkMemory.profile_id == pid, WorkMemory.status != "rejected")).scalar() >= cap:
        raise WorkError("limit", f"A profile can hold {cap} memories. Delete some first.", 409)
    m = WorkMemory(id=uid("wpm_"), profile_id=pid, project_id=project_id, scope=scope_kind, kind=kind, status=status,
                   provenance=provenance, pinned=pinned)
    m.text_enc = enc_profile(st, pid, text)
    return m


def _find_memory_dup(st, s, pid: str, text: str) -> WorkMemory | None:
    n = norm_text(text)
    for m in s.execute(select(WorkMemory).where(WorkMemory.profile_id == pid)).scalars():
        try:
            other = dec_profile(st, pid, m.text_enc)
        except Exception:
            continue
        if norm_text(other) == n or similarity(other, text) >= DUP_SIMILARITY:
            return m
    return None


def create_memory(st, s, scope: ProfileScope, *, text: str, kind: str = "fact", memory_scope: str = "profile",
                  project_id: str | None = None, pinned: bool = False) -> WorkMemory:
    """A memory the person writes: active at once."""
    if project_id:
        _project(s, scope, project_id)
    dup = _find_memory_dup(st, s, scope.profile_id, text)
    if dup is not None and dup.status != "rejected":
        raise WorkError("duplicate", "That is already remembered.", 409)
    if dup is not None:
        s.delete(dup)
        s.flush()
    m = _memory_row(st, s, scope.profile_id, project_id, memory_scope, kind, text, "active", {"by": "user"}, pinned)
    s.add(m)
    s.flush()
    return m


def propose_memory(st, s, *, profile_id: str, project_id: str | None, scope: str, kind: str, text: str, provenance: dict) -> WorkMemory:
    """An agent-suggested memory: status `proposed`, the person reviews it. A near-identical memory (same normalised text or
    trigram cosine >= 0.9, any status) is returned instead of adding another one; a rejected one stays rejected."""
    if s.get(WorkProfile, profile_id) is None:
        raise _nf()
    if project_id and (s.get(WorkProject, project_id) or WorkProject(profile_id="")).profile_id != profile_id:
        raise _nf("Project")
    dup = _find_memory_dup(st, s, profile_id, text)
    if dup is not None:
        return dup
    m = _memory_row(st, s, profile_id, project_id, "project" if (scope == "project" and project_id) else "profile", kind, text,
                    "proposed", {**provenance, "by": provenance.get("by", "agent")})
    s.add(m)
    s.flush()
    return m


def list_memories(st, s, scope: ProfileScope, *, project_id: str | None = None, status: str | None = None) -> list[WorkMemory]:
    """project_id given: that project's memories plus profile-wide ones; omitted: every memory of the profile."""
    q = select(WorkMemory).where(WorkMemory.profile_id == scope.profile_id)
    if project_id:
        q = q.where(or_(WorkMemory.project_id == project_id, WorkMemory.project_id.is_(None)))
    if status:
        q = q.where(WorkMemory.status == status)
    return list(s.execute(q.order_by(WorkMemory.pinned.desc(), WorkMemory.created_at)).scalars())


def get_memory(st, s, principal, mid: str) -> tuple[WorkMemory, ProfileScope]:
    m = s.get(WorkMemory, mid)
    if m is None:
        raise _nf("Memory")
    return m, for_user(st, s, principal, m.profile_id, include_archived=True)


def update_memory(st, s, scope: ProfileScope, m: WorkMemory, patch: dict) -> WorkMemory:
    if m.profile_id != scope.profile_id:
        raise _nf("Memory")
    bad = set(patch) - {"text", "status", "pinned", "kind"}
    if bad:
        raise WorkError("invalid", f"Unknown field: {sorted(bad)[0]}.", 422)
    if "text" in patch:
        text = _text(patch["text"], "Memory", 600, required=True)
        if SECRET.search(text):
            raise WorkError("secret", "That looks like a secret or credential, so it was not saved.", 422)
        m.text_enc = enc_profile(st, m.profile_id, text)
        m.provenance = {**(m.provenance or {}), "edited": True}
    if "kind" in patch:
        if patch["kind"] not in MEMORY_KINDS:
            raise WorkError("invalid", "Unknown memory kind.", 422)
        m.kind = patch["kind"]
    if "status" in patch:
        if patch["status"] not in ("proposed", "active", "rejected"):
            raise WorkError("invalid", "Status must be proposed, active or rejected.", 422)
        m.status = patch["status"]
    if "pinned" in patch:
        m.pinned = bool(patch["pinned"])
    m.updated_at = time.time()
    s.flush()
    return m


def memory_view(st, m: WorkMemory) -> dict:
    return {"id": m.id, "profile_id": m.profile_id, "project_id": m.project_id, "scope": m.scope, "kind": m.kind,
            "text": dec_profile(st, m.profile_id, m.text_enc), "status": m.status, "pinned": m.pinned,
            "provenance": m.provenance or {}, "created_at": m.created_at, "updated_at": m.updated_at}


# ---------------------------------------------------------------------------------------------------------------------------
# Decisions and findings
# ---------------------------------------------------------------------------------------------------------------------------
def _decision_row(st, s, pid: str, project_id: str, title: str, decision: str, rationale: str, status: str, provenance: dict,
                  supersedes: str | None) -> WorkDecision:
    d = WorkDecision(id=uid("wpd_"), project_id=project_id, profile_id=pid, title=_text(title, "Title", 300, required=True),
                     status=status, provenance=provenance, supersedes=supersedes)
    d.decision_enc = enc_profile(st, pid, _text(decision, "Decision", required=True))
    d.rationale_enc = enc_profile(st, pid, _text(rationale, "Rationale"))
    return d


def create_decision(st, s, scope: ProfileScope, *, title: str, decision: str, rationale: str = "",
                    supersedes: str | None = None) -> WorkDecision:
    pj = _project(s, scope)
    if supersedes:
        old = s.get(WorkDecision, supersedes)
        if old is None or old.project_id != pj.id:
            raise _nf("Decision")
        old.status = "superseded"
    d = _decision_row(st, s, pj.profile_id, pj.id, title, decision, rationale, "active", {"by": "user"}, supersedes)
    s.add(d)
    s.flush()
    return d


def propose_decision(st, s, *, profile_id: str, project_id: str, title: str, decision: str, rationale: str = "",
                     provenance: dict | None = None) -> WorkDecision:
    pj = s.get(WorkProject, project_id)
    if pj is None or pj.profile_id != profile_id:
        raise _nf("Project")
    key = norm_text(title + " " + decision)
    for d in s.execute(select(WorkDecision).where(WorkDecision.project_id == project_id)).scalars():
        if similarity(d.title + " " + dec_profile(st, profile_id, d.decision_enc), key) >= DUP_SIMILARITY:
            return d
    d = _decision_row(st, s, profile_id, project_id, title, decision, rationale, "proposed", {**(provenance or {}), "by": "agent"}, None)
    s.add(d)
    s.flush()
    return d


def list_decisions(st, s, scope: ProfileScope, *, status: str | None = None) -> list[WorkDecision]:
    q = select(WorkDecision).where(WorkDecision.profile_id == scope.profile_id, WorkDecision.project_id == _project(s, scope).id)
    if status:
        q = q.where(WorkDecision.status == status)
    return list(s.execute(q.order_by(WorkDecision.created_at)).scalars())


def get_decision(st, s, principal, did: str) -> tuple[WorkDecision, ProfileScope]:
    d = s.get(WorkDecision, did)
    if d is None:
        raise _nf("Decision")
    return d, for_user(st, s, principal, d.profile_id, d.project_id, include_archived=True)


def update_decision(st, s, d: WorkDecision, patch: dict) -> WorkDecision:
    bad = set(patch) - {"title", "decision", "rationale", "status"}
    if bad:
        raise WorkError("invalid", f"Unknown field: {sorted(bad)[0]}.", 422)
    if "title" in patch:
        d.title = _text(patch["title"], "Title", 300, required=True)
    if "decision" in patch:
        d.decision_enc = enc_profile(st, d.profile_id, _text(patch["decision"], "Decision", required=True))
    if "rationale" in patch:
        d.rationale_enc = enc_profile(st, d.profile_id, _text(patch["rationale"], "Rationale"))
    if "status" in patch:
        if patch["status"] not in ("proposed", "active", "superseded", "rejected"):
            raise WorkError("invalid", "Unknown decision status.", 422)
        d.status = patch["status"]
    d.updated_at = time.time()
    s.flush()
    return d


def decision_view(st, d: WorkDecision) -> dict:
    return {"id": d.id, "project_id": d.project_id, "title": d.title, "decision": dec_profile(st, d.profile_id, d.decision_enc),
            "rationale": dec_profile(st, d.profile_id, d.rationale_enc), "status": d.status, "supersedes": d.supersedes,
            "provenance": d.provenance or {}, "created_at": d.created_at, "updated_at": d.updated_at}


def add_finding(st, s, *, profile_id: str, project_id: str | None, run_id: str | None, claim: str, status: str, confidence: float,
                source_ids: list[str], notes: str = "") -> WorkFinding:
    if s.get(WorkProfile, profile_id) is None:
        raise _nf()
    if project_id and (s.get(WorkProject, project_id) or WorkProject(profile_id="")).profile_id != profile_id:
        raise _nf("Project")
    if status not in FINDING_STATUS:
        raise WorkError("invalid", f"Finding status must be one of {', '.join(FINDING_STATUS)}.", 422)
    f = WorkFinding(id=uid("wpf_"), profile_id=profile_id, project_id=project_id, run_id=run_id, status=status,
                    confidence=max(0.0, min(1.0, float(confidence))), source_ids=[str(i) for i in (source_ids or [])][:50])
    f.claim_enc = enc_profile(st, profile_id, _text(claim, "Claim", 2000, required=True))
    f.notes_enc = enc_profile(st, profile_id, _text(notes, "Notes", 4000))
    s.add(f)
    s.flush()
    return f


def list_findings(st, s, scope: ProfileScope, *, project_id: str | None = None) -> list[WorkFinding]:
    q = select(WorkFinding).where(WorkFinding.profile_id == scope.profile_id)
    if project_id:
        q = q.where(WorkFinding.project_id == project_id)
    return list(s.execute(q.order_by(WorkFinding.created_at.desc())).scalars())


def finding_view(st, f: WorkFinding) -> dict:
    return {"id": f.id, "project_id": f.project_id, "run_id": f.run_id, "claim": dec_profile(st, f.profile_id, f.claim_enc),
            "status": f.status, "confidence": f.confidence, "source_ids": f.source_ids or [],
            "notes": dec_profile(st, f.profile_id, f.notes_enc), "created_at": f.created_at}


# ---------------------------------------------------------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------------------------------------------------------
def save_artifact(st, s, *, org_id: str, owner_user_id: str, profile_id: str, project_id: str | None, run_id: str | None,
                  conversation_id: str | None, title: str, kind: str, mime: str, data: bytes,
                  workspace_path: str | None = None, agent_id: str | None = None, tool_call_id: str | None = None,
                  step_n: int | None = None, message_id: str | None = None, user_id: str | None = None,
                  note: str = "Created") -> WorkArtifact2:
    """Store a deliverable. The bytes go to the StorageProvider (encrypted, keyed by profile); the row keeps the reference."""
    p = s.get(WorkProfile, profile_id)
    if p is None or p.owner_user_id != owner_user_id or p.org_id != org_id:
        raise _nf()
    if project_id and (s.get(WorkProject, project_id) or WorkProject(profile_id="")).profile_id != profile_id:
        raise _nf("Project")
    if conversation_id:
        c = s.get(WorkConversation, conversation_id)
        if c is None or c.owner_user_id != owner_user_id or c.profile_id != profile_id:
            raise _nf("Conversation")
    if not isinstance(data, (bytes, bytearray)):
        raise WorkError("invalid", "Artifact data must be bytes.", 422)
    ts = time.time()
    a = WorkArtifact2(id=uid("wpa_"), org_id=org_id, owner_user_id=owner_user_id, profile_id=profile_id, project_id=project_id,
                      run_id=run_id, conversation_id=conversation_id, title=_text(title, "Title", 300) or "Untitled",
                      kind=kind if kind in ARTIFACT_KINDS else "other", mime=_text(mime, "Type", 120) or "application/octet-stream",
                      size=len(data), workspace_path=(workspace_path or None), created_at=ts)
    a.sha256 = hashlib.sha256(data).hexdigest()
    try:
        a.blob_ref = get_storage(st).put(f"wp/{profile_id}/artifacts/{a.id}", bytes(data))
    except StorageError as e:
        raise WorkError(e.code, e.message, 413 if e.code == "too_large" else 500) from None
    clean_note = _text(note, "Note", 300) if note else ""
    meta = WorkArtifactMeta(artifact_id=a.id, run_id=run_id, agent_id=agent_id,
                            tool_call_id=(tool_call_id[:80] if tool_call_id else None),
                            step_n=step_n, message_id=message_id, version_n=1, updated_at=ts)
    ver = WorkArtifactVersion(id=uid("wpv_"), artifact_id=a.id, profile_id=profile_id, version_n=1, title=a.title,
                              kind=a.kind, mime=a.mime, size=a.size, sha256=a.sha256, blob_path=a.blob_ref,
                              workspace_path=a.workspace_path, note=clean_note,
                              created_by_user_id=user_id or (owner_user_id if not agent_id else None),
                              created_by_agent_id=agent_id, created_at=ts)
    s.add(a)
    s.flush()
    s.add(meta)
    s.add(ver)
    s.flush()
    return a


def get_artifact(st, s, principal, aid: str) -> WorkArtifact2:
    a = s.get(WorkArtifact2, aid)
    if a is None or a.owner_user_id != principal.user_id:
        raise _nf("Artifact")
    for_user(st, s, principal, a.profile_id, include_archived=True)
    return a


def artifact_bytes(st, a: WorkArtifact2) -> bytes:
    try:
        return get_storage(st).get(a.blob_ref)
    except StorageError as e:
        raise WorkError(e.code, e.message, 404 if e.code == "missing" else 500) from None


def artifact_meta_map(s, artifact_ids: list[str]) -> dict[str, WorkArtifactMeta]:
    if not artifact_ids:
        return {}
    rows = s.execute(select(WorkArtifactMeta).where(WorkArtifactMeta.artifact_id.in_(artifact_ids))).scalars()
    return {m.artifact_id: m for m in rows}


def list_artifacts(st, s, scope: ProfileScope, *, project_id: str | None = None, conversation_id: str | None = None,
                   run_id: str | None = None) -> list[WorkArtifact2]:
    q = select(WorkArtifact2).where(WorkArtifact2.profile_id == scope.profile_id)
    if project_id:
        q = q.where(WorkArtifact2.project_id == project_id)
    if conversation_id:
        conv_runs = [r for (r,) in s.execute(select(WkRun.id).where(WkRun.conversation_id == conversation_id,
                                                                     WkRun.profile_id == scope.profile_id)).all()]
        conds = [WorkArtifact2.conversation_id == conversation_id]
        if conv_runs:
            conds.append(WorkArtifact2.run_id.in_(conv_runs))
        q = q.where(or_(*conds))
    if run_id:
        meta_ids = [aid for (aid,) in s.execute(select(WorkArtifactMeta.artifact_id).where(WorkArtifactMeta.run_id == run_id)).all()]
        conds = [WorkArtifact2.run_id == run_id]
        if meta_ids:
            conds.append(WorkArtifact2.id.in_(meta_ids))
        q = q.where(or_(*conds))
    return list(s.execute(q.order_by(WorkArtifact2.created_at.desc())).scalars())


def artifact_view(a: WorkArtifact2, meta: WorkArtifactMeta | None = None) -> dict:
    return {"id": a.id, "profile_id": a.profile_id, "project_id": a.project_id,
            "run_id": a.run_id or (meta.run_id if meta else None),
            "conversation_id": a.conversation_id, "title": a.title, "kind": a.kind, "mime": a.mime, "size": a.size,
            "sha256": a.sha256, "workspace_path": a.workspace_path, "created_at": a.created_at,
            "version_n": meta.version_n if meta else 1,
            "updated_at": meta.updated_at if meta else a.created_at,
            "agent_id": meta.agent_id if meta else None,
            "tool_call_id": meta.tool_call_id if meta else None,
            "step_n": meta.step_n if meta else None,
            "message_id": meta.message_id if meta else None}


def _ensure_artifact_meta(s, a: WorkArtifact2) -> WorkArtifactMeta:
    meta = s.get(WorkArtifactMeta, a.id)
    ts = a.created_at or time.time()
    if meta is None:
        meta = WorkArtifactMeta(artifact_id=a.id, run_id=a.run_id, version_n=1, updated_at=ts)
        s.add(meta)
        s.flush()
    has_ver = s.execute(select(WorkArtifactVersion.id).where(WorkArtifactVersion.artifact_id == a.id).limit(1)).first()
    if has_ver is None:
        s.add(WorkArtifactVersion(id=uid("wpv_"), artifact_id=a.id, profile_id=a.profile_id, version_n=1, title=a.title,
                                  kind=a.kind, mime=a.mime, size=a.size, sha256=a.sha256, blob_path=a.blob_ref,
                                  workspace_path=a.workspace_path, note="Created", created_by_user_id=a.owner_user_id,
                                  created_at=ts))
        s.flush()
    return meta


def update_artifact(st, s, a: WorkArtifact2, *, user_id: str, title: str | None = None, content: str | None = None,
                    note: str | None = None) -> tuple[WorkArtifact2, WorkArtifactMeta]:
    meta = _ensure_artifact_meta(s, a)
    ts = time.time()
    if title is not None:
        a.title = _text(title, "Title", 300, required=True)
    if content is not None:
        if not isinstance(content, str):
            raise WorkError("invalid", "Content must be text.", 422)
        data = content.encode("utf-8")
        cap = limit_value(st, s, "work2.artifacts.max_mb", 50) * 1048576
        if len(data) > cap:
            raise WorkError("too_large", f"Artifacts are limited to {cap // 1048576} MB.", 413)
        next_v = (meta.version_n or 1) + 1
        try:
            ref = get_storage(st).put(f"wp/{a.profile_id}/artifacts/{a.id}/v{next_v}", data)
        except StorageError as e:
            raise WorkError(e.code, e.message, 413 if e.code == "too_large" else 500) from None
        a.blob_ref = ref
        a.size = len(data)
        a.sha256 = hashlib.sha256(data).hexdigest()
        meta.version_n = next_v
        clean_note = _text(note, "Note", 300) if note else "Edited"
        s.add(WorkArtifactVersion(id=uid("wpv_"), artifact_id=a.id, profile_id=a.profile_id, version_n=next_v,
                                  title=a.title, kind=a.kind, mime=a.mime, size=a.size, sha256=a.sha256,
                                  blob_path=ref, workspace_path=a.workspace_path, note=clean_note,
                                  created_by_user_id=user_id, created_at=ts))
    meta.updated_at = ts
    s.flush()
    return a, meta


def artifact_version_view(v: WorkArtifactVersion) -> dict:
    return {"id": v.id, "artifact_id": v.artifact_id, "version_n": v.version_n, "title": v.title, "kind": v.kind,
            "mime": v.mime, "size": v.size, "sha256": v.sha256, "workspace_path": v.workspace_path, "note": v.note,
            "created_by_user_id": v.created_by_user_id, "created_by_agent_id": v.created_by_agent_id,
            "created_at": v.created_at}


def list_artifact_versions(s, a: WorkArtifact2) -> list[dict]:
    rows = list(s.execute(select(WorkArtifactVersion).where(WorkArtifactVersion.artifact_id == a.id)
                          .order_by(WorkArtifactVersion.version_n.desc())).scalars())
    if not rows:
        return [{"id": f"legacy-{a.id}-1", "artifact_id": a.id, "version_n": 1, "title": a.title, "kind": a.kind,
                 "mime": a.mime, "size": a.size, "sha256": a.sha256, "workspace_path": a.workspace_path,
                 "note": "Created", "created_by_user_id": a.owner_user_id, "created_by_agent_id": None,
                 "created_at": a.created_at}]
    return [artifact_version_view(v) for v in rows]


def restore_artifact_version(st, s, a: WorkArtifact2, vid: str, *, user_id: str) -> tuple[WorkArtifact2, WorkArtifactMeta]:
    ver = s.execute(select(WorkArtifactVersion).where(WorkArtifactVersion.id == vid,
                                                      WorkArtifactVersion.artifact_id == a.id)).scalar_one_or_none()
    if ver is None:
        raise _nf("Artifact version")
    try:
        data = get_storage(st).get(ver.blob_path)
    except StorageError as e:
        raise WorkError(e.code, e.message, 404 if e.code == "missing" else 500) from None
    meta = _ensure_artifact_meta(s, a)
    next_v = (meta.version_n or 1) + 1
    ts = time.time()
    try:
        ref = get_storage(st).put(f"wp/{a.profile_id}/artifacts/{a.id}/v{next_v}", data)
    except StorageError as e:
        raise WorkError(e.code, e.message, 413 if e.code == "too_large" else 500) from None
    a.blob_ref = ref
    a.title = ver.title
    a.kind = ver.kind
    a.mime = ver.mime
    a.size = len(data)
    a.sha256 = hashlib.sha256(data).hexdigest()
    meta.version_n = next_v
    meta.updated_at = ts
    s.add(WorkArtifactVersion(id=uid("wpv_"), artifact_id=a.id, profile_id=a.profile_id, version_n=next_v,
                              title=a.title, kind=a.kind, mime=a.mime, size=a.size, sha256=a.sha256,
                              blob_path=ref, workspace_path=a.workspace_path,
                              note=f"Restored from v{ver.version_n}", created_by_user_id=user_id, created_at=ts))
    s.flush()
    return a, meta


def delete_artifact(st, s, a: WorkArtifact2) -> None:
    refs = {r for r in [a.blob_ref] if r}
    refs.update(r for (r,) in s.execute(select(WorkArtifactVersion.blob_path).where(WorkArtifactVersion.artifact_id == a.id)).all() if r)
    run_ids = {r for r in [a.run_id] if r}
    if a.conversation_id:
        run_ids.update(r for (r,) in s.execute(select(WkRun.id).where(WkRun.conversation_id == a.conversation_id)).all() if r)
        for msg in s.execute(select(WorkMessage).where(WorkMessage.conversation_id == a.conversation_id)).scalars():
            if any(isinstance(att, dict) and att.get("artifact_id") == a.id for att in (msg.attachments or [])):
                msg.attachments = [att for att in msg.attachments if not (isinstance(att, dict) and att.get("artifact_id") == a.id)]
    if run_ids:
        for tc in s.execute(select(WkToolCall).where(WkToolCall.run_id.in_(list(run_ids)))).scalars():
            if any(isinstance(x, dict) and x.get("artifact_id") == a.id for x in (tc.artifacts or [])):
                tc.artifacts = [x for x in tc.artifacts if not (isinstance(x, dict) and x.get("artifact_id") == a.id)]
    s.execute(delete(WorkArtifactVersion).where(WorkArtifactVersion.artifact_id == a.id))
    s.execute(delete(WorkArtifactMeta).where(WorkArtifactMeta.artifact_id == a.id))
    s.delete(a)
    s.flush()
    store = get_storage(st)
    for ref in refs:
        try:
            store.delete(ref)
        except StorageError:
            pass


# ---------------------------------------------------------------------------------------------------------------------------
# Conversations and messages (org-owned content)
# ---------------------------------------------------------------------------------------------------------------------------
def create_conversation(st, s, principal, *, profile_id: str, project_id: str | None = None, title: str = "") -> WorkConversation:
    scope = for_user(st, s, principal, profile_id, project_id)
    c = WorkConversation(id=uid("wcv_"), org_id=scope.org_id, owner_user_id=principal.user_id, profile_id=profile_id,
                         project_id=project_id)
    c.title_enc = enc_org(st, c.org_id, _text(title, "Title", 200))
    s.add(c)
    s.flush()
    return c


def get_conversation(st, s, principal, cid: str) -> WorkConversation:
    c = s.get(WorkConversation, cid)
    if c is None or c.owner_user_id != principal.user_id:
        raise _nf("Conversation")
    return c


def conversation_meta_map(s, cids: list[str]) -> dict[str, WorkConversationMeta]:
    if not cids:
        return {}
    rows = s.execute(select(WorkConversationMeta).where(WorkConversationMeta.conversation_id.in_(cids))).scalars()
    return {m.conversation_id: m for m in rows}


def active_run_map(s, cids: list[str]) -> dict[str, str]:
    if not cids:
        return {}
    rows = s.execute(select(WkRun.conversation_id, WkRun.id).where(
        WkRun.conversation_id.in_(cids), WkRun.status.in_(ACTIVE_RUN)).order_by(WkRun.created_at.desc())).all()
    out: dict[str, str] = {}
    for cid, rid in rows:
        if cid not in out:
            out[cid] = rid
    return out


def list_conversations(st, s, principal, *, profile_id: str | None = None, project_id: str | None = None,
                       standalone: bool = False, include_archived: bool = False) -> list[WorkConversation]:
    q = select(WorkConversation).where(WorkConversation.owner_user_id == principal.user_id)
    if profile_id:
        q = q.where(WorkConversation.profile_id == profile_id)
    if project_id:
        q = q.where(WorkConversation.project_id == project_id)
    if standalone:
        q = q.where(WorkConversation.project_id.is_(None))
    if not include_archived:
        q = q.where(WorkConversation.archived == False)  # noqa: E712
    rows = list(s.execute(q.order_by(WorkConversation.last_active_at.desc())).scalars())
    if not rows:
        return rows
    metas = conversation_meta_map(s, [c.id for c in rows])
    rows.sort(key=lambda c: (
        not bool(metas[c.id].pinned) if c.id in metas else True,
        -(metas[c.id].pinned_at or c.last_active_at) if (c.id in metas and metas[c.id].pinned) else -c.last_active_at,
    ))
    return rows


def update_conversation(st, s, c: WorkConversation, patch: dict) -> WorkConversation:
    bad = set(patch) - {"title", "permission_mode", "model_overrides", "archived", "pinned", "project_id", "research_prefs"}
    if bad:
        raise WorkError("invalid", f"Unknown field: {sorted(bad)[0]}.", 422)
    ts = time.time()
    if "title" in patch:
        c.title_enc = enc_org(st, c.org_id, _text(patch["title"], "Title", 200))
    if "permission_mode" in patch:
        c.permission_mode = _mode(patch["permission_mode"], nullable=True)
    if "model_overrides" in patch:
        c.model_overrides = _json_dict(patch["model_overrides"], "Model overrides")
    if "project_id" in patch:
        pid_new = patch["project_id"] or None
        if pid_new != c.project_id:
            active = s.execute(
                select(WkRun.id).where(WkRun.conversation_id == c.id, WkRun.status.in_(ACTIVE_RUN)).limit(1)
            ).first()
            if active:
                raise WorkError("busy", "A run is still active in this conversation. Stop it first.", 409)
            old_profile_id = c.profile_id
            new_profile_id = old_profile_id
            if pid_new is not None:
                pj = s.get(WorkProject, pid_new)
                if pj is None or pj.owner_user_id != c.owner_user_id or pj.org_id != c.org_id or pj.status != "active":
                    raise _nf("Project")
                new_profile_id = pj.profile_id
                if new_profile_id != old_profile_id:
                    tp = s.get(WorkProfile, new_profile_id)
                    if tp is None or tp.owner_user_id != c.owner_user_id or tp.org_id != c.org_id or tp.archived:
                        raise _nf("Project")
            conv_runs = [r for (r,) in s.execute(select(WkRun.id).where(WkRun.conversation_id == c.id)).all()]
            c.project_id = pid_new
            if pid_new is None and not c.workspace_id:
                c.workspace_id = uid("ws_")
            art_cond = WorkArtifact2.conversation_id == c.id
            if conv_runs:
                art_cond = or_(WorkArtifact2.conversation_id == c.id, WorkArtifact2.run_id.in_(conv_runs))
                s.execute(update(WkRun).where(WkRun.conversation_id == c.id).values(project_id=pid_new))
                s.execute(update(WkSource).where(WkSource.run_id.in_(conv_runs)).values(project_id=pid_new))
                s.execute(update(WorkFinding).where(WorkFinding.run_id.in_(conv_runs)).values(project_id=pid_new))
                s.execute(update(WorkPackLog).where(WorkPackLog.run_id.in_(conv_runs)).values(project_id=pid_new))
            s.execute(update(WorkArtifact2).where(art_cond).values(project_id=pid_new))

            if new_profile_id != old_profile_id:
                c.profile_id = new_profile_id
                if conv_runs:
                    s.execute(update(WkRun).where(WkRun.conversation_id == c.id).values(profile_id=new_profile_id))
                    s.execute(update(WorkPackLog).where(WorkPackLog.run_id.in_(conv_runs)).values(profile_id=new_profile_id))
                    for fn in s.execute(
                        select(WorkFinding).where(WorkFinding.run_id.in_(conv_runs)).execution_options(populate_existing=True)
                    ).scalars():
                        claim_pt = dec_profile(st, old_profile_id, fn.claim_enc)
                        notes_pt = dec_profile(st, old_profile_id, fn.notes_enc)
                        fn.profile_id = new_profile_id
                        fn.claim_enc = enc_profile(st, new_profile_id, claim_pt) if fn.claim_enc else ""
                        fn.notes_enc = enc_profile(st, new_profile_id, notes_pt) if fn.notes_enc else ""
                    for src in s.execute(
                        select(WkSource).where(WkSource.run_id.in_(conv_runs)).execution_options(populate_existing=True)
                    ).scalars():
                        snip_pt = dec_profile(st, old_profile_id, src.snippet_enc)
                        src.profile_id = new_profile_id
                        src.snippet_enc = enc_profile(st, new_profile_id, snip_pt) if src.snippet_enc else ""
                    for rc in s.execute(
                        select(WkRunCache).where(WkRunCache.run_id.in_(conv_runs)).execution_options(populate_existing=True)
                    ).scalars():
                        val_pt = dec_profile(st, old_profile_id, rc.value_enc)
                        rc.value_enc = enc_profile(st, new_profile_id, val_pt) if rc.value_enc else ""
                store = get_storage(st)
                arts = list(s.execute(
                    select(WorkArtifact2).where(art_cond).execution_options(populate_existing=True)
                ).scalars())
                art_ids = [a.id for a in arts]
                for a in arts:
                    if a.blob_ref:
                        try:
                            data = store.get(a.blob_ref)
                            a.blob_ref = store.put(f"wp/{new_profile_id}/artifacts/{a.id}", data)
                        except StorageError:
                            pass
                    a.profile_id = new_profile_id
                if art_ids:
                    for ver in s.execute(
                        select(WorkArtifactVersion).where(WorkArtifactVersion.artifact_id.in_(art_ids)).execution_options(populate_existing=True)
                    ).scalars():
                        if ver.blob_path:
                            try:
                                vdata = store.get(ver.blob_path)
                                ver.blob_path = store.put(f"wp/{new_profile_id}/artifacts/{ver.artifact_id}/v{ver.version_n}", vdata)
                            except StorageError:
                                pass
                        ver.profile_id = new_profile_id
            s.flush()
    if "archived" in patch:
        c.archived = bool(patch["archived"])
    if "pinned" in patch or "archived" in patch or "research_prefs" in patch:
        meta = s.get(WorkConversationMeta, c.id)
        if meta is None:
            meta = WorkConversationMeta(conversation_id=c.id, pinned=False, archived=bool(c.archived), updated_at=ts)
            s.add(meta)
        if "pinned" in patch:
            pinned = bool(patch["pinned"])
            meta.pinned = pinned
            meta.pinned_at = ts if pinned else None
        if "archived" in patch:
            meta.archived = bool(c.archived)
        if "research_prefs" in patch:
            rp = _json_dict(patch["research_prefs"], "Research preferences")
            tags = dict(meta.tags_json) if isinstance(meta.tags_json, dict) else {}
            tags["research_prefs"] = rp
            meta.tags_json = tags
        meta.updated_at = ts
    c.updated_at = ts
    s.flush()
    return c


def delete_conversation(st, s, c: WorkConversation) -> None:
    s.execute(delete(WorkConversationMeta).where(WorkConversationMeta.conversation_id == c.id))
    s.execute(delete(WorkMessage).where(WorkMessage.conversation_id == c.id))
    s.execute(update(WorkArtifact2).where(WorkArtifact2.conversation_id == c.id).values(conversation_id=None))
    s.delete(c)
    s.flush()


def conversation_view(st, c: WorkConversation, *, meta: WorkConversationMeta | None = None,
                      active_run_id: str | None = None) -> dict:
    pinned = bool(meta.pinned) if meta is not None else False
    archived = bool(c.archived or (meta.archived if meta is not None else False))
    tags = meta.tags_json if (meta is not None and isinstance(meta.tags_json, dict)) else {}
    return {"id": c.id, "profile_id": c.profile_id, "project_id": c.project_id, "title": dec_org(st, c.org_id, c.title_enc),
            "permission_mode": c.permission_mode, "model_overrides": c.model_overrides or {}, "workspace_id": c.workspace_id,
            "last_run_id": c.last_run_id, "active_run_id": active_run_id,
            "pinned": pinned, "pinned_at": meta.pinned_at if (meta is not None and pinned) else None,
            "archived": archived, "research_prefs": tags.get("research_prefs") or {},
            "created_at": c.created_at, "updated_at": c.updated_at, "last_active_at": c.last_active_at}


def append_message(st, s, conv: WorkConversation, *, role: str, text: str, run_id: str | None = None, citations: list | None = None,
                   attachments: list | None = None, client_msg_id: str | None = None) -> WorkMessage:
    """Add a message. A repeated client_msg_id returns the message already stored (safe retries)."""
    if role not in ("user", "assistant", "system"):
        raise WorkError("invalid", "Role must be user, assistant or system.", 422)
    if client_msg_id:
        old = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id,
                                                  WorkMessage.client_msg_id == client_msg_id)).scalar_one_or_none()
        if old is not None:
            return old
    msg = WorkMessage(id=uid("wcm_"), conversation_id=conv.id, role=role, run_id=run_id, citations=citations or [],
                      attachments=attachments or [], client_msg_id=client_msg_id or None)
    msg.content_enc = enc_org(st, conv.org_id, text or "")
    try:
        with s.begin_nested():
            s.add(msg)
            s.flush()
    except IntegrityError:
        old = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id,
                                                  WorkMessage.client_msg_id == client_msg_id)).scalar_one_or_none()
        if old is None:
            raise
        return old
    conv.last_active_at = conv.updated_at = time.time()
    if role == "user" and not dec_org(st, conv.org_id, conv.title_enc):
        conv.title_enc = enc_org(st, conv.org_id, auto_title(text, None, 60))
    s.flush()
    return msg


def list_messages(st, s, conv: WorkConversation, limit: int = 200) -> list[dict]:
    rows = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id)
                     .order_by(WorkMessage.created_at.desc(), literal_column("rowid").desc()).limit(max(1, min(limit, 1000)))).scalars().all()
    # "content" is the PLAN/web field name (WorkMessage.content_enc without the suffix); "text" is kept for older callers
    return [{"id": m.id, "conversation_id": conv.id, "role": m.role, **dict.fromkeys(("content", "text"), dec_org(st, conv.org_id, m.content_enc)),
             "run_id": m.run_id,
             "citations": m.citations or [], "attachments": m.attachments or [], "client_msg_id": m.client_msg_id,
             "created_at": m.created_at} for m in reversed(rows)]


# ---------------------------------------------------------------------------------------------------------------------------
# Unified project workspace conversations & search (Chat + Work)
# ---------------------------------------------------------------------------------------------------------------------------
def list_project_conversations(st, s, principal, pj: WorkProject, *, include_archived: bool = False) -> dict:
    """Return combined Work and Chat conversations belonging to `pj`, sorted pinned-first then recency."""
    work_rows = list_conversations(st, s, principal, project_id=pj.id, include_archived=include_archived)
    cids = [c.id for c in work_rows]
    metas = conversation_meta_map(s, cids)
    runs_map = active_run_map(s, cids)
    work_items = []
    for c in work_rows:
        v = conversation_view(st, c, meta=metas.get(c.id), active_run_id=runs_map.get(c.id))
        v["kind"] = "work"
        v["mode"] = "work"
        v["running"] = bool(v["active_run_id"])
        work_items.append(v)

    now_ts = time.time()
    cq = (
        select(Conversation)
        .join(ChatConversationProject, ChatConversationProject.conversation_id == Conversation.id)
        .where(
            ChatConversationProject.project_id == pj.id,
            Conversation.user_id == principal.user_id,
            or_(Conversation.expires_at.is_(None), Conversation.expires_at > now_ts),
        )
    )
    if not include_archived:
        cq = cq.where(Conversation.archived == False)  # noqa: E712
    chat_rows = list(s.execute(cq.order_by(Conversation.pinned.desc(), Conversation.updated_at.desc())).scalars())
    chat_items = []
    for c in chat_rows:
        try:
            title = st.vault.decrypt(c.title_enc, "title")
        except Exception:
            title = ""
        chat_items.append({
            "id": c.id,
            "title": title,
            "kind": "chat",
            "mode": c.mode or "chat",
            "project_id": pj.id,
            "profile_id": pj.profile_id,
            "model_id": c.model_id,
            "folder_id": c.folder_id,
            "expires_at": c.expires_at,
            "pinned": bool(c.pinned),
            "pinned_at": None,
            "archived": bool(c.archived),
            "active_run_id": None,
            "running": False,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
            "last_active_at": c.updated_at,
        })

    def _sort_key(item: dict):
        pinned = bool(item.get("pinned"))
        ts_val = (
            item.get("pinned_at") or item.get("last_active_at") or item.get("updated_at") or item.get("created_at") or 0.0
            if pinned
            else item.get("last_active_at") or item.get("updated_at") or item.get("created_at") or 0.0
        )
        return (not pinned, -float(ts_val))

    work_items.sort(key=_sort_key)
    chat_items.sort(key=_sort_key)
    items = sorted(work_items + chat_items, key=_sort_key)
    return {"work": work_items, "chat": chat_items, "items": items}


def _score_project_hit(text: str, q_str: str, terms: list[str]) -> float:
    tl = (text or "").lower()
    if not tl:
        return 0.0
    ql = q_str.lower()
    if ql in tl:
        return max(similarity(text, q_str), 0.85)
    if terms and all(t in tl for t in terms):
        return max(similarity(text, q_str), 0.65)
    sc = similarity(text, q_str)
    return sc if sc >= 0.25 else 0.0


def _clip_match(text: str, ql: str, limit_chars: int = 240) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit_chars:
        return clean
    pos = clean.lower().find(ql)
    if pos < 0:
        return clean[: limit_chars - 1].rstrip() + "…"
    start = max(0, pos - limit_chars // 3)
    end = min(len(clean), start + limit_chars)
    chunk = clean[start:end].strip()
    if start > 0:
        chunk = "…" + chunk
    if end < len(clean):
        chunk = chunk.rstrip() + "…"
    return chunk


def _is_text_artifact(a: WorkArtifact2) -> bool:
    m = (a.mime or "").lower().split(";")[0].strip()
    if m.startswith("text/") or m in (
        "application/json", "application/xml", "application/javascript",
        "application/x-yaml", "application/yaml", "application/toml", "image/svg+xml",
    ):
        return True
    return a.kind in ("report", "document", "code", "data", "html")


def unified_project_search(st, s, scope: ProfileScope, pj: WorkProject, q: str, limit: int = 12):
    """Search within `pj` across knowledge/memories/decisions/findings, brief/objectives/instructions,
    Work & Chat conversations (titles + messages), and WorkArtifact2 deliverables."""
    from . import context as wctx

    q_clean = (q or "").strip()
    if not q_clean:
        return [], None
    ql = q_clean.lower()
    terms = [t for t in re.findall(r"\w+", ql) if t][:16]

    out, res = wctx.project_search(st, s, scope, q_clean, limit)
    for item in out:
        item.setdefault("href", f"/work/p/{pj.id}")
        item.setdefault("project_id", pj.id)

    # Brief / Objectives / Instructions
    brief = dec_profile(st, pj.profile_id, pj.brief_enc)
    obj = dec_profile(st, pj.profile_id, pj.objectives_enc)
    inst = dec_profile(st, pj.profile_id, pj.instructions_enc)
    meta_text = "\n".join(x for x in (pj.name, brief, obj, inst) if x and x.strip())
    if meta_text:
        sc_meta = _score_project_hit(meta_text, q_clean, terms)
        if sc_meta > 0:
            out.append({
                "kind": "brief",
                "id": pj.id,
                "title": pj.name,
                "snippet": _clip_match(meta_text, ql),
                "score": round(sc_meta, 3),
                "href": f"/work/p/{pj.id}",
                "project_id": pj.id,
            })

    # Work conversations + messages
    wconvs = list(s.execute(
        select(WorkConversation)
        .where(WorkConversation.project_id == pj.id, WorkConversation.owner_user_id == scope.user_id)
        .order_by(WorkConversation.last_active_at.desc())
        .limit(200)
    ).scalars())
    for wc in wconvs:
        title = dec_org(st, wc.org_id, wc.title_enc).strip() or "Work conversation"
        sc_t = _score_project_hit(title, q_clean, terms)
        if sc_t > 0:
            out.append({
                "kind": "conversation",
                "mode": "work",
                "id": wc.id,
                "conversation_id": wc.id,
                "title": title,
                "snippet": title,
                "score": round(sc_t + 0.3, 3),
                "href": f"/work/c/{wc.id}",
                "project_id": pj.id,
            })
        for wm in s.execute(
            select(WorkMessage).where(WorkMessage.conversation_id == wc.id).order_by(WorkMessage.created_at.desc()).limit(200)
        ).scalars():
            txt = dec_org(st, wc.org_id, wm.content_enc).strip()
            if not txt:
                continue
            sc_m = _score_project_hit(txt, q_clean, terms)
            if sc_m > 0:
                out.append({
                    "kind": "message",
                    "mode": "work",
                    "id": wm.id,
                    "conversation_id": wc.id,
                    "title": title,
                    "snippet": _clip_match(txt, ql),
                    "score": round(sc_m, 3),
                    "href": f"/work/c/{wc.id}?m={wm.id}",
                    "project_id": pj.id,
                })

    # Chat conversations + messages
    now_ts = time.time()
    cconvs = list(s.execute(
        select(Conversation)
        .join(ChatConversationProject, ChatConversationProject.conversation_id == Conversation.id)
        .where(
            ChatConversationProject.project_id == pj.id,
            Conversation.user_id == scope.user_id,
            or_(Conversation.expires_at.is_(None), Conversation.expires_at > now_ts),
        )
        .order_by(Conversation.updated_at.desc())
        .limit(200)
    ).scalars())
    for cc in cconvs:
        try:
            title = st.vault.decrypt(cc.title_enc, "title").strip() or "New chat"
        except Exception:
            title = "New chat"
        sc_t = _score_project_hit(title, q_clean, terms)
        if sc_t > 0:
            out.append({
                "kind": "conversation",
                "mode": cc.mode or "chat",
                "id": cc.id,
                "conversation_id": cc.id,
                "title": title,
                "snippet": title,
                "score": round(sc_t + 0.3, 3),
                "href": f"/chat/{cc.id}",
                "project_id": pj.id,
            })
        for cm in s.execute(
            select(Message).where(Message.conversation_id == cc.id).order_by(Message.created_at.desc()).limit(200)
        ).scalars():
            try:
                txt = st.vault.decrypt(cm.content_enc, "content").strip()
            except Exception:
                txt = ""
            if not txt:
                continue
            sc_m = _score_project_hit(txt, q_clean, terms)
            if sc_m > 0:
                out.append({
                    "kind": "message",
                    "mode": cc.mode or "chat",
                    "id": cm.id,
                    "conversation_id": cc.id,
                    "title": title,
                    "snippet": _clip_match(txt, ql),
                    "score": round(sc_m, 3),
                    "href": f"/chat/{cc.id}?m={cm.id}",
                    "project_id": pj.id,
                })

    # WorkArtifact2 deliverables
    arts = list(s.execute(
        select(WorkArtifact2)
        .where(WorkArtifact2.profile_id == pj.profile_id, WorkArtifact2.project_id == pj.id)
        .order_by(WorkArtifact2.created_at.desc())
        .limit(200)
    ).scalars())
    for a in arts:
        parts = [x for x in (a.title, a.workspace_path, a.kind) if x]
        body_txt = ""
        if a.blob_ref and 0 < (a.size or 0) <= 256 * 1024 and _is_text_artifact(a):
            try:
                raw = artifact_bytes(st, a)
                if raw and b"\x00" not in raw[:4096]:
                    body_txt = raw.decode("utf-8", errors="ignore")
                    if body_txt:
                        parts.append(body_txt[:32768])
            except WorkError:
                pass
        joined = "\n".join(parts)
        sc_a = _score_project_hit(joined, q_clean, terms)
        if sc_a > 0:
            href = f"/work/c/{a.conversation_id}?artifact={a.id}" if a.conversation_id else f"/work/p/{pj.id}?artifact={a.id}"
            out.append({
                "kind": "artifact",
                "id": a.id,
                "title": a.title,
                "snippet": _clip_match(body_txt or joined, ql),
                "score": round(sc_a, 3),
                "href": href,
                "project_id": pj.id,
                "conversation_id": a.conversation_id,
                "artifact_id": a.id,
            })

    out.sort(key=lambda r: -float(r.get("score") or 0.0))
    return out[:limit], res
