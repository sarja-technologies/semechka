"""Encrypted-respecting Spotlight Universal Search across Semechka.

Security & privacy model:
  * Authorization and ownership filters (`user_id`, active `OrgMember`, `Authz`, `ProfileScope`, `mode` gates,
    `admin.settings.view`) are strictly evaluated BEFORE any ciphertext is decrypted.
  * Decrypted plaintext is indexed ONLY inside an in-memory SQLite FTS5 (`unicode61`) database (`sqlite3.connect(":memory:")`)
    keyed per `(user_id, org_key, admin_flag)` with bounded LRU eviction, short TTL (~60s), lightweight DB fingerprint
    checks, and explicit invalidation (`POST /api/search/refresh`). Plaintext NEVER touches disk.
  * Infrastructure / model technical internals (`real_id`, `runtime`, `node`) are never exposed unless permitted by
    `tech.model.id` / `services.filter_tech`.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib.parse import quote

from sqlalchemy import and_, func, or_, select

from . import attachments_svc, authz, files_svc, services, work_svc
from .knowledge_svc import TEXT_EXT
from .media_models import MediaAsset
from .models import (
    ChatAttachment,
    Conversation,
    Message,
    Model,
    ModelGrant,
    SettingValue,
)
from .models_files import DocText, File, FileVersion
from .models_tenancy import AclEntry, Org, OrgMember, Workspace, WorkspaceMember
from .models_work import WorkArtifact, WorkSession, WorkSkill
from .models_work import WorkMessage as LegacyWorkMessage
from .settings_reg import DEFS as SETTING_DEFS
from .work import journal as work_journal
from .work import profiles as work_profiles
from .work import storage as work_storage
from .work.models import (
    ChatConversationProject,
    WorkArtifact2,
    WorkChunk,
    WorkConversation,
    WorkFinding,
    WorkMemory,
    WorkMessage,
    WorkProfile,
    WorkProject,
    WorkProjectMeta,
    WorkSource,
)

log = logging.getLogger("semechka.search")

CATEGORIES = (
    "conversations",
    "messages",
    "projects",
    "knowledge",
    "artifacts",
    "files",
    "models",
    "plugins",
    "settings",
)

TYPE_ALIASES: dict[str, str] = {
    "conversation": "conversations",
    "conversations": "conversations",
    "conv": "conversations",
    "convs": "conversations",
    "message": "messages",
    "messages": "messages",
    "msg": "messages",
    "msgs": "messages",
    "project": "projects",
    "projects": "projects",
    "knowledge": "knowledge",
    "source": "knowledge",
    "sources": "knowledge",
    "memory": "knowledge",
    "memories": "knowledge",
    "finding": "knowledge",
    "findings": "knowledge",
    "artifact": "artifacts",
    "artifacts": "artifacts",
    "file": "files",
    "files": "files",
    "attachment": "files",
    "attachments": "files",
    "media": "files",
    "model": "models",
    "models": "models",
    "plugin": "plugins",
    "plugins": "plugins",
    "skill": "plugins",
    "skills": "plugins",
    "mcp": "plugins",
    "setting": "settings",
    "settings": "settings",
    "action": "settings",
    "actions": "settings",
}

CACHE_MAX_ENTRIES = 64
CACHE_MAX_BYTES = 64 * 1024 * 1024
CACHE_TTL_S = 60.0

MAX_CONVS = 500
MAX_MSGS_PER_CONV = 200
MAX_TOTAL_MSGS = 3000
MAX_PROJECTS = 200
MAX_KNOWLEDGE = 500
MAX_ARTIFACTS = 500
MAX_FILES = 1000
MAX_ARTIFACT_BYTES = 256 * 1024
MAX_DOC_BODY_CHARS = 32_768
MAX_INDEX_BYTES = 16 * 1024 * 1024

TEXT_MIMES = frozenset({
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-javascript",
    "application/x-yaml",
    "application/yaml",
    "application/toml",
    "image/svg+xml",
})

_QUERY_TOKEN = re.compile(r"\w+", re.UNICODE)
_WS_RE = re.compile(r"\s+")

_MIME_SHORT = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "XLSX",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PPTX",
    "text/markdown": "Markdown",
    "text/plain": "Text",
    "text/html": "HTML",
    "text/csv": "CSV",
    "application/pdf": "PDF",
    "application/json": "JSON",
}


def _short_mime(mime: str | None) -> str:
    m = (mime or "").split(";", 1)[0].strip().lower()
    if not m:
        return ""
    if m in _MIME_SHORT:
        return _MIME_SHORT[m]
    if m.startswith(("image/", "video/", "audio/")):
        return m.split("/", 1)[1].upper()
    return m.split("/", 1)[-1][:24]


def parse_types(types_csv: str | None) -> set[str] | None:
    if types_csv is None or not types_csv.strip():
        return None
    out: set[str] = set()
    for part in types_csv.split(","):
        k = TYPE_ALIASES.get(part.strip().lower())
        if k:
            out.add(k)
    return out


def _safe_dec(fn, *args) -> str:
    try:
        return fn(*args) or ""
    except Exception:
        return ""


def _is_text_blob(mime: str, kind: str = "", path: str = "") -> bool:
    m = (mime or "").lower().split(";")[0].strip()
    if m.startswith("text/") or m in TEXT_MIMES:
        return True
    if kind in ("report", "document", "code", "data", "html"):
        ext = path.rsplit(".", 1)[-1].lower() if path and "." in path else ""
        if not ext or ext in TEXT_EXT:
            return True
    if path and "." in path:
        return path.rsplit(".", 1)[-1].lower() in TEXT_EXT
    return False


def _decode_text(raw: bytes, *, max_bytes: int = MAX_ARTIFACT_BYTES) -> str:
    if not raw or len(raw) > max_bytes or b"\x00" in raw[:8192]:
        return ""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="ignore")


def _snippet(body: str, subtitle: str, query: str, terms: list[str], limit: int = 180) -> str:
    text = _WS_RE.sub(" ", body or "").strip()
    if not text:
        return subtitle or ""
    if len(text) <= limit:
        return text
    ql = query.strip().lower()
    pos = -1
    if ql:
        pos = text.lower().find(ql)
    if pos < 0:
        tl = text.lower()
        for t in terms:
            p = tl.find(t)
            if p >= 0:
                pos = p
                break
    if pos < 0:
        return text[: limit - 1].rstrip() + "…"
    start = max(0, pos - limit // 3)
    end = min(len(text), start + limit)
    if end - start < limit and start > 0:
        start = max(0, end - limit)
    chunk = text[start:end].strip()
    if start > 0:
        chunk = "…" + chunk
    if end < len(text):
        chunk = chunk.rstrip() + "…"
    return chunk


@dataclass
class SearchDoc:
    rowid: int
    item_id: str
    kind: str
    subtype: str
    title: str
    subtitle: str
    body: str
    href: str
    conversation_id: str | None = None
    message_id: str | None = None
    project_id: str | None = None
    artifact_id: str | None = None
    updated_at: float = 0.0
    title_l: str = field(init=False, repr=False)
    sub_l: str = field(init=False, repr=False)
    body_l: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.title_l = (self.title or "").lower()
        self.sub_l = (self.subtitle or "").lower()
        self.body_l = (self.body or "").lower()

    def to_dict(self, query: str, terms: list[str]) -> dict:
        return {
            "id": self.item_id,
            "kind": self.kind,
            "subtype": self.subtype,
            "title": self.title,
            "subtitle": self.subtitle,
            "snippet": _snippet(self.body, self.subtitle, query, terms),
            "href": self.href,
            "conversation_id": self.conversation_id,
            "message_id": self.message_id,
            "project_id": self.project_id,
            "artifact_id": self.artifact_id,
            "updated_at": self.updated_at,
        }


class UserSearchIndex:
    """In-memory SQLite FTS5 + substring index for one authenticated (user, orgs, admin_flag) scope."""

    def __init__(self, docs: list[SearchDoc], fingerprint: tuple):
        self.docs = docs
        self.by_rowid: dict[int, SearchDoc] = {d.rowid: d for d in docs}
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.execute(
            "CREATE VIRTUAL TABLE docs USING fts5(title, subtitle, body, tokenize='unicode61 remove_diacritics 2')"
        )
        if docs:
            self.con.executemany(
                "INSERT INTO docs(rowid, title, subtitle, body) VALUES (?, ?, ?, ?)",
                [(d.rowid, d.title, d.subtitle, d.body) for d in docs],
            )
        self.fingerprint = fingerprint
        self.created_at = time.monotonic()
        self.last_used = self.created_at
        self.lock = threading.Lock()
        self.size_bytes = sum(len(d.title) * 2 + len(d.subtitle) * 2 + len(d.body) * 3 + 256 for d in docs)

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:
            pass

    def search(self, query: str, *, types: set[str] | None, limit: int) -> tuple[dict[str, int], list[dict]]:
        self.last_used = time.monotonic()
        q = (query or "").strip()
        if not q:
            counts = {c: 0 for c in CATEGORIES}
            for d in self.docs:
                counts[d.kind] = counts.get(d.kind, 0) + 1
            pool = [d for d in self.docs if types is None or d.kind in types]
            pool.sort(key=lambda d: (-d.updated_at, d.kind, d.item_id))
            return counts, [d.to_dict("", []) for d in pool[:limit]]

        ql = q.lower()
        terms = _QUERY_TOKEN.findall(ql)[:16]
        fts_scores: dict[int, float] = {}
        if terms:
            match_expr = " AND ".join(f'"{t}"*' for t in terms)
            with self.lock:
                try:
                    cur = self.con.execute(
                        "SELECT rowid, bm25(docs, 10.0, 3.0, 1.0) AS s FROM docs WHERE docs MATCH ? ORDER BY s LIMIT 400",
                        (match_expr,),
                    )
                    for rowid, bm in cur.fetchall():
                        fts_scores[int(rowid)] = max(0.0, float(-bm))
                except sqlite3.OperationalError:
                    pass

        scored: list[tuple[float, SearchDoc]] = []
        for d in self.docs:
            bm = fts_scores.get(d.rowid)
            phrase_title = ql in d.title_l
            phrase_sub = ql in d.sub_l
            phrase_body = ql in d.body_l
            sub_hit = phrase_title or phrase_sub or phrase_body
            if not sub_hit and len(terms) > 1:
                combined_hit = all((t in d.title_l or t in d.sub_l or t in d.body_l) for t in terms)
                sub_hit = combined_hit
            elif not sub_hit and len(terms) == 1:
                t = terms[0]
                sub_hit = (t in d.title_l) or (t in d.sub_l) or (t in d.body_l)

            if bm is None and not sub_hit:
                continue

            score = bm or 0.0
            if d.title_l == ql:
                score += 100.0
            elif d.title_l.startswith(ql):
                score += 50.0
            elif phrase_title:
                score += 35.0
            elif terms and all(t in d.title_l for t in terms):
                score += 20.0
            if phrase_sub:
                score += 12.0
            if phrase_body:
                score += 8.0
            score += min(max(d.updated_at, 0.0) / 1e10, 1.0)
            scored.append((score, d))

        counts = {c: 0 for c in CATEGORIES}
        for _, d in scored:
            counts[d.kind] = counts.get(d.kind, 0) + 1

        if types is not None:
            scored = [(sc, d) for sc, d in scored if d.kind in types]

        scored.sort(key=lambda item: (-item[0], -item[1].updated_at, item[1].item_id))
        return counts, [d.to_dict(q, terms) for _, d in scored[:limit]]


def _active_orgs(s, user_id: str) -> tuple[list[str], authz.Authz]:
    az = authz.Authz(s, user_id)
    rows = s.execute(
        select(OrgMember.org_id)
        .join(Org, Org.id == OrgMember.org_id)
        .where(OrgMember.user_id == user_id, OrgMember.status == "active", Org.status == "active")
        .order_by(OrgMember.org_id)
    ).all()
    org_ids = [oid for (oid,) in rows if az.membership(oid) is not None]
    return org_ids, az


def _fingerprint(st, s, user_id: str, principal, org_ids: list[str], admin_flag: bool) -> tuple:
    c_n, c_mx = s.execute(
        select(func.count(), func.coalesce(func.max(Conversation.updated_at), 0.0)).where(Conversation.user_id == user_id)
    ).one()
    m_n, m_mx = s.execute(
        select(func.count(), func.coalesce(func.max(Message.created_at), 0.0))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id)
    ).one()
    wc_n, wc_mx = s.execute(
        select(func.count(), func.coalesce(func.max(WorkConversation.updated_at), 0.0)).where(
            WorkConversation.owner_user_id == user_id
        )
    ).one()
    wm_n, wm_mx = s.execute(
        select(func.count(), func.coalesce(func.max(WorkMessage.created_at), 0.0))
        .join(WorkConversation, WorkConversation.id == WorkMessage.conversation_id)
        .where(WorkConversation.owner_user_id == user_id)
    ).one()
    wp_n, wp_mx = s.execute(
        select(func.count(), func.coalesce(func.max(WorkProject.updated_at), 0.0)).where(
            WorkProject.owner_user_id == user_id
        )
    ).one()
    ccp_n, ccp_mx = s.execute(
        select(func.count(), func.coalesce(func.max(ChatConversationProject.updated_at), 0.0))
        .join(Conversation, Conversation.id == ChatConversationProject.conversation_id)
        .where(Conversation.user_id == user_id)
    ).one()
    wpm_n, wpm_mx = s.execute(
        select(func.count(), func.coalesce(func.max(WorkProjectMeta.updated_at), 0.0))
        .join(WorkProject, WorkProject.id == WorkProjectMeta.project_id)
        .where(WorkProject.owner_user_id == user_id)
    ).one()
    wa_n, wa_mx = s.execute(
        select(func.count(), func.coalesce(func.max(WorkArtifact2.created_at), 0.0)).where(
            WorkArtifact2.owner_user_id == user_id
        )
    ).one()
    att_n = s.execute(select(func.count()).select_from(ChatAttachment).where(ChatAttachment.user_id == user_id)).scalar()
    ma_n = s.execute(select(func.count()).select_from(MediaAsset).where(MediaAsset.user_id == user_id)).scalar()
    mod_n = tuple(tuple(r) for r in s.execute(select(Model.id, Model.alias, Model.enabled, Model.hidden).order_by(Model.id)).all())
    mg_n = s.execute(select(func.count()).select_from(ModelGrant)).scalar()
    sk_n, sk_mx = s.execute(select(func.count(), func.coalesce(func.max(WorkSkill.updated_at), 0.0))).one()
    wsrc_n, wsrc_mx = s.execute(select(func.count(), func.coalesce(func.max(WorkSource.created_at), 0.0))).one()
    wmem_n, wmem_mx = s.execute(select(func.count(), func.coalesce(func.max(WorkMemory.updated_at), 0.0))).one()
    wfn_n, wfn_mx = s.execute(select(func.count(), func.coalesce(func.max(WorkFinding.created_at), 0.0))).one()
    ws_n, ws_mx = s.execute(
        select(func.count(), func.coalesce(func.max(File.updated_at), 0.0)).where(
            File.org_id.in_(org_ids or [""]), File.deleted_at.is_(None)
        )
    ).one()
    acl_n = s.execute(select(func.count()).select_from(AclEntry).where(AclEntry.org_id.in_(org_ids or [""]))).scalar()
    wsm_n = s.execute(select(func.count()).select_from(WorkspaceMember)).scalar()
    set_n, set_mx = s.execute(select(func.count(), func.coalesce(func.max(SettingValue.updated_at), 0.0))).one()
    modes_sig = tuple(
        (
            m,
            bool(st.settings.value_for(s, f"modes.{m}.enabled", principal)),
            bool(principal.can(f"mode.{m}")),
        )
        for m in ("chat", "code", "work", "image", "video")
    )
    gates_sig = (
        bool(st.settings.deployment(s, "work2.enabled")),
        bool(st.settings.deployment(s, "work.enabled")),
        bool(services.cloud_open_to(st, s, principal)),
        bool(principal.can("tech.model.id")),
    )
    return (
        tuple(org_ids),
        admin_flag,
        modes_sig,
        gates_sig,
        (c_n, c_mx, m_n, m_mx, wc_n, wc_mx, wm_n, wm_mx, wp_n, wp_mx, ccp_n, ccp_mx, wpm_n, wpm_mx, wa_n, wa_mx),
        (att_n, ma_n, tuple(mod_n), mg_n, sk_n, sk_mx, wsrc_n, wsrc_mx, wmem_n, wmem_mx, wfn_n, wfn_mx, ws_n, ws_mx, acl_n, wsm_n, set_n, set_mx),
    )


def _build_index(st, s, user, principal, org_ids: list[str], az: authz.Authz, admin_flag: bool, fp: tuple) -> UserSearchIndex:
    docs: list[SearchDoc] = []
    now_ts = time.time()
    total_bytes = 0

    def add(
        item_id: str,
        kind: str,
        subtype: str,
        title: str,
        subtitle: str = "",
        body: str = "",
        href: str = "/",
        *,
        conversation_id: str | None = None,
        message_id: str | None = None,
        project_id: str | None = None,
        artifact_id: str | None = None,
        updated_at: float = 0.0,
    ) -> None:
        nonlocal total_bytes
        if total_bytes >= MAX_INDEX_BYTES:
            return
        b = (body or "")[:MAX_DOC_BODY_CHARS]
        t = (title or "").strip()
        if not t and not b:
            return
        d = SearchDoc(
            rowid=len(docs) + 1,
            item_id=item_id,
            kind=kind,
            subtype=subtype,
            title=t[:300],
            subtitle=(subtitle or "")[:200],
            body=b,
            href=href,
            conversation_id=conversation_id,
            message_id=message_id,
            project_id=project_id,
            artifact_id=artifact_id,
            updated_at=float(updated_at or 0.0),
        )
        docs.append(d)
        total_bytes += len(d.title) * 2 + len(d.subtitle) * 2 + len(d.body) * 3 + 256

    chat_modes = [
        m for m in ("chat", "code")
        if st.settings.value_for(s, f"modes.{m}.enabled", principal) and principal.can(f"mode.{m}")
    ]
    work2_ok = bool(
        st.settings.value_for(s, "modes.work.enabled", principal)
        and principal.can("mode.work")
        and st.settings.deployment(s, "work2.enabled")
    )
    work1_ok = bool(
        st.settings.value_for(s, "modes.work.enabled", principal)
        and principal.can("mode.work")
        and st.settings.deployment(s, "work.enabled")
    )

    # 1. Chat & Code conversations + historical messages (owner strictly checked before decryption)
    if chat_modes:
        convs = s.execute(
            select(Conversation)
            .where(
                Conversation.user_id == user.id,
                Conversation.mode.in_(chat_modes),
                or_(Conversation.expires_at.is_(None), Conversation.expires_at > now_ts),
            )
            .order_by(Conversation.updated_at.desc())
            .limit(MAX_CONVS)
        ).scalars().all()
        chat_proj_map: dict[str, str] = {}
        if convs:
            for ccp in s.execute(
                select(ChatConversationProject).where(
                    ChatConversationProject.conversation_id.in_([c.id for c in convs])
                )
            ).scalars():
                chat_proj_map[ccp.conversation_id] = ccp.project_id
        msg_count = 0
        for c in convs:
            c_pid = chat_proj_map.get(c.id)
            title = _safe_dec(st.vault.decrypt, c.title_enc, "title").strip() or "New chat"
            sub = f"{'Code' if c.mode == 'code' else 'Chat'} conversation" + (" · Archived" if c.archived else "")
            add(
                f"conv:{c.id}",
                "conversations",
                c.mode or "chat",
                title,
                sub,
                title,
                f"/chat/{c.id}",
                conversation_id=c.id,
                project_id=c_pid,
                updated_at=c.updated_at,
            )
            if msg_count >= MAX_TOTAL_MSGS:
                continue
            msgs = s.execute(
                select(Message)
                .where(Message.conversation_id == c.id)
                .order_by(Message.created_at.desc())
                .limit(MAX_MSGS_PER_CONV)
            ).scalars().all()
            for m in msgs:
                if msg_count >= MAX_TOTAL_MSGS:
                    break
                content = _safe_dec(st.vault.decrypt, m.content_enc, "content").strip()
                if not content:
                    continue
                msg_count += 1
                add(
                    f"msg:{m.id}",
                    "messages",
                    c.mode or "chat",
                    title,
                    f"{m.role.title()} message in {title}",
                    content,
                    f"/chat/{c.id}?m={m.id}",
                    conversation_id=c.id,
                    message_id=m.id,
                    project_id=c_pid,
                    updated_at=m.created_at,
                )

    # 2. Work v2 (ProfileScope + active OrgMember enforced BEFORE decrypting)
    if work2_ok and org_ids:
        raw_profiles = s.execute(
            select(WorkProfile).where(
                WorkProfile.owner_user_id == user.id,
                WorkProfile.org_id.in_(org_ids),
                WorkProfile.archived == False,  # noqa: E712
            )
        ).scalars().all()
        scoped_profiles: list[tuple[WorkProfile, work_profiles.ProfileScope]] = []
        for p in raw_profiles:
            try:
                sc = work_profiles.for_user_id(st, s, user.id, p.id)
                scoped_profiles.append((p, sc))
            except Exception:
                continue
        scoped_pids = [p.id for p, _ in scoped_profiles]
        profile_names = {p.id: p.name for p, _ in scoped_profiles}

        if scoped_pids:
            # 2a. Work projects
            projects = s.execute(
                select(WorkProject)
                .where(
                    WorkProject.profile_id.in_(scoped_pids),
                    WorkProject.owner_user_id == user.id,
                    WorkProject.org_id.in_(org_ids),
                )
                .order_by(WorkProject.updated_at.desc())
                .limit(MAX_PROJECTS)
            ).scalars().all()
            project_names: dict[str, str] = {}
            for pj in projects:
                project_names[pj.id] = pj.name
                brief = _safe_dec(work_profiles.dec_profile, st, pj.profile_id, pj.brief_enc)
                obj = _safe_dec(work_profiles.dec_profile, st, pj.profile_id, pj.objectives_enc)
                inst = _safe_dec(work_profiles.dec_profile, st, pj.profile_id, pj.instructions_enc)
                body = "\n".join(x for x in (brief, obj, inst) if x.strip())
                sub = f"Project · {profile_names.get(pj.profile_id, 'Work')}" + (" · Archived" if pj.status == "archived" else "")
                add(
                    f"proj:{pj.id}",
                    "projects",
                    "work_project",
                    pj.name,
                    sub,
                    body,
                    f"/work/p/{pj.id}",
                    project_id=pj.id,
                    updated_at=pj.updated_at,
                )

            # 2b. Work v2 conversations & messages
            wconvs = s.execute(
                select(WorkConversation)
                .where(
                    WorkConversation.owner_user_id == user.id,
                    WorkConversation.org_id.in_(org_ids),
                    WorkConversation.profile_id.in_(scoped_pids),
                )
                .order_by(WorkConversation.last_active_at.desc())
                .limit(MAX_CONVS)
            ).scalars().all()
            wmsg_count = 0
            for wc in wconvs:
                title = _safe_dec(work_journal.dec, st, wc.org_id, wc.title_enc).strip() or "Work conversation"
                pname = project_names.get(wc.project_id or "")
                sub = f"Work conversation{f' · {pname}' if pname else ''}" + (" · Archived" if wc.archived else "")
                add(
                    f"wconv:{wc.id}",
                    "conversations",
                    "work",
                    title,
                    sub,
                    title,
                    f"/work/c/{wc.id}",
                    conversation_id=wc.id,
                    project_id=wc.project_id,
                    updated_at=wc.last_active_at or wc.updated_at,
                )
                if wmsg_count >= MAX_TOTAL_MSGS:
                    continue
                wmsgs = s.execute(
                    select(WorkMessage)
                    .where(WorkMessage.conversation_id == wc.id)
                    .order_by(WorkMessage.created_at.desc())
                    .limit(MAX_MSGS_PER_CONV)
                ).scalars().all()
                for wm in wmsgs:
                    if wmsg_count >= MAX_TOTAL_MSGS:
                        break
                    content = _safe_dec(work_journal.dec, st, wc.org_id, wm.content_enc).strip()
                    if not content:
                        continue
                    wmsg_count += 1
                    add(
                        f"wmsg:{wm.id}",
                        "messages",
                        "work",
                        title,
                        f"Work {wm.role} message in {title}",
                        content,
                        f"/work/c/{wc.id}?m={wm.id}",
                        conversation_id=wc.id,
                        message_id=wm.id,
                        project_id=wc.project_id,
                        updated_at=wm.created_at,
                    )

            # 2c. Knowledge sources (WorkSource + bounded WorkChunk text)
            sources = s.execute(
                select(WorkSource)
                .where(WorkSource.profile_id.in_(scoped_pids))
                .order_by(WorkSource.created_at.desc())
                .limit(MAX_KNOWLEDGE)
            ).scalars().all()
            for src in sources:
                chunks = s.execute(
                    select(WorkChunk)
                    .where(WorkChunk.source_id == src.id, WorkChunk.profile_id == src.profile_id)
                    .order_by(WorkChunk.n)
                    .limit(12)
                ).scalars().all()
                text_parts = [_safe_dec(work_profiles.dec_profile, st, src.profile_id, ch.text_enc) for ch in chunks]
                body = "\n".join(x for x in [src.filename, *text_parts] if x)
                title = src.title or src.filename or "Knowledge source"
                href = f"/work/p/{src.project_id}" if src.project_id else "/work"
                add(
                    f"wsrc:{src.id}",
                    "knowledge",
                    f"work_source:{src.kind}",
                    title,
                    f"Work {src.kind} · {project_names.get(src.project_id or '', profile_names.get(src.profile_id, ''))}".strip(" ·"),
                    body,
                    href,
                    project_id=src.project_id,
                    updated_at=src.created_at,
                )

            # 2d. Work memories
            memories = s.execute(
                select(WorkMemory)
                .where(WorkMemory.profile_id.in_(scoped_pids), WorkMemory.status != "rejected")
                .order_by(WorkMemory.updated_at.desc())
                .limit(MAX_KNOWLEDGE)
            ).scalars().all()
            for mem in memories:
                txt = _safe_dec(work_profiles.dec_profile, st, mem.profile_id, mem.text_enc).strip()
                if not txt:
                    continue
                href = f"/work/p/{mem.project_id}" if mem.project_id else "/work"
                add(
                    f"wmem:{mem.id}",
                    "knowledge",
                    f"work_memory:{mem.kind}",
                    txt[:100] + ("…" if len(txt) > 100 else ""),
                    f"Memory ({mem.kind}) · {project_names.get(mem.project_id or '', profile_names.get(mem.profile_id, ''))}".strip(" ·"),
                    txt,
                    href,
                    project_id=mem.project_id,
                    updated_at=mem.updated_at or mem.created_at,
                )

            # 2e. Work findings
            findings = s.execute(
                select(WorkFinding)
                .where(WorkFinding.profile_id.in_(scoped_pids))
                .order_by(WorkFinding.created_at.desc())
                .limit(MAX_KNOWLEDGE)
            ).scalars().all()
            for fn in findings:
                claim = _safe_dec(work_profiles.dec_profile, st, fn.profile_id, fn.claim_enc).strip()
                notes = _safe_dec(work_profiles.dec_profile, st, fn.profile_id, fn.notes_enc).strip()
                if not claim and not notes:
                    continue
                href = f"/work/p/{fn.project_id}" if fn.project_id else "/work"
                add(
                    f"wfind:{fn.id}",
                    "knowledge",
                    "work_finding",
                    (claim or notes)[:100],
                    f"Finding ({fn.status}) · {project_names.get(fn.project_id or '', profile_names.get(fn.profile_id, ''))}".strip(" ·"),
                    "\n".join(x for x in (claim, notes) if x),
                    href,
                    project_id=fn.project_id,
                    updated_at=fn.created_at,
                )

            # 2f. Generated Work Artifacts (WorkArtifact2)
            artifacts = s.execute(
                select(WorkArtifact2)
                .where(
                    WorkArtifact2.profile_id.in_(scoped_pids),
                    WorkArtifact2.owner_user_id == user.id,
                    WorkArtifact2.org_id.in_(org_ids),
                )
                .order_by(WorkArtifact2.created_at.desc())
                .limit(MAX_ARTIFACTS)
            ).scalars().all()
            store = work_storage.get_storage(st)
            for a in artifacts:
                body_parts = [p for p in (a.workspace_path, a.kind, a.mime) if p]
                if a.blob_ref and 0 < (a.size or 0) <= MAX_ARTIFACT_BYTES and _is_text_blob(a.mime, a.kind, a.workspace_path or a.title):
                    try:
                        raw = store.get(a.blob_ref)
                        txt = _decode_text(raw, max_bytes=MAX_ARTIFACT_BYTES)
                        if txt:
                            body_parts.append(txt)
                    except Exception:
                        pass
                if a.conversation_id:
                    href = f"/work/c/{a.conversation_id}?artifact={a.id}"
                elif a.project_id:
                    href = f"/work/p/{a.project_id}?artifact={a.id}"
                else:
                    href = f"/work?artifact={a.id}"
                add(
                    f"art:{a.id}",
                    "artifacts",
                    a.kind or "other",
                    a.title or "Artifact",
                    f"{(a.kind or 'artifact').title()} · {_short_mime(a.mime) or a.mime}" + (f" · {a.workspace_path}" if a.workspace_path else ""),
                    "\n".join(body_parts),
                    href,
                    conversation_id=a.conversation_id,
                    project_id=a.project_id,
                    artifact_id=a.id,
                    updated_at=a.created_at,
                )

    # 2g. Legacy Work v1 sessions / messages / artifacts (only if work.enabled)
    if work1_ok and org_ids:
        sessions = s.execute(
            select(WorkSession)
            .where(
                WorkSession.user_id == user.id,
                WorkSession.org_id.in_(org_ids),
                WorkSession.deleted_at.is_(None),
            )
            .order_by(WorkSession.last_active_at.desc())
            .limit(MAX_CONVS)
        ).scalars().all()
        for wsess in sessions:
            stitle = wsess.title or _safe_dec(work_svc.dec, st, wsess.org_id, wsess.objective_enc)[:120] or "Work session"
            add(
                f"wsess:{wsess.id}",
                "conversations",
                "work",
                stitle,
                "Work session",
                stitle,
                f"/work?session={wsess.id}",
                conversation_id=wsess.id,
                updated_at=wsess.last_active_at or wsess.updated_at,
            )
            for lm in s.execute(
                select(LegacyWorkMessage).where(LegacyWorkMessage.session_id == wsess.id).order_by(LegacyWorkMessage.seq.desc()).limit(50)
            ).scalars():
                content = _safe_dec(work_svc.dec, st, wsess.org_id, lm.content_enc).strip()
                if content:
                    add(
                        f"lwmsg:{lm.id}",
                        "messages",
                        "work",
                        stitle,
                        f"Work {lm.role} message",
                        content,
                        f"/work?session={wsess.id}&m={lm.id}",
                        conversation_id=wsess.id,
                        message_id=lm.id,
                        updated_at=lm.created_at,
                    )
            for la in s.execute(select(WorkArtifact).where(WorkArtifact.session_id == wsess.id)).scalars():
                body_parts = [la.path, la.mime]
                if 0 < (la.size or 0) <= MAX_ARTIFACT_BYTES and _is_text_blob(la.mime, "", la.path or la.name):
                    try:
                        raw = work_svc.read_artifact(st, la, user.id)
                        txt = _decode_text(raw, max_bytes=MAX_ARTIFACT_BYTES)
                        if txt:
                            body_parts.append(txt)
                    except Exception:
                        pass
                add(
                    f"lart:{la.id}",
                    "artifacts",
                    "artifact",
                    la.name,
                    f"Artifact · {la.path}",
                    "\n".join(x for x in body_parts if x),
                    f"/work?session={wsess.id}&artifact={la.id}",
                    conversation_id=wsess.id,
                    artifact_id=la.id,
                    updated_at=la.updated_at or la.created_at,
                )

    # 3. Files & Media
    # 3a. Chat attachments (owner_id == user.id)
    atts = s.execute(
        select(ChatAttachment)
        .where(
            ChatAttachment.user_id == user.id,
            or_(ChatAttachment.expires_at.is_(None), ChatAttachment.expires_at > now_ts),
        )
        .order_by(ChatAttachment.created_at.desc())
        .limit(MAX_FILES)
    ).scalars().all()
    for att in atts:
        name = _safe_dec(st.vault.decrypt, att.name_enc, "attachment-name").strip() or att.id
        body_parts = [name, att.mime, att.kind]
        if att.kind == "text" and 0 < (att.size or 0) <= MAX_ARTIFACT_BYTES:
            loaded = None
            try:
                loaded = attachments_svc.load(st, s, user.id, att.id)
            except Exception:
                loaded = None
            if loaded is not None:
                txt = _decode_text(loaded[1], max_bytes=MAX_ARTIFACT_BYTES)
                if txt:
                    body_parts.append(txt)
        href = f"/chat/{att.conversation_id}" if att.conversation_id else "/chat"
        add(
            f"att:{att.id}",
            "files",
            "attachment",
            name,
            f"Chat attachment · {att.mime}",
            "\n".join(x for x in body_parts if x),
            href,
            conversation_id=att.conversation_id,
            updated_at=att.created_at,
        )

    # 3b. Media assets (owner_id == user.id)
    assets = s.execute(
        select(MediaAsset)
        .where(
            MediaAsset.user_id == user.id,
            or_(MediaAsset.expires_at.is_(None), MediaAsset.expires_at > now_ts),
        )
        .order_by(MediaAsset.created_at.desc())
        .limit(MAX_FILES)
    ).scalars().all()
    for ma in assets:
        prompt = _safe_dec(st.vault.decrypt, ma.prompt_enc, "media").strip() if ma.prompt_enc else ""
        title = (prompt[:100] + ("…" if len(prompt) > 100 else "")) if prompt else f"{ma.kind.title()} asset"
        add(
            f"media:{ma.id}",
            "files",
            f"media:{ma.kind}",
            title,
            f"Media library · {ma.kind} · {ma.mime}",
            "\n".join(x for x in (prompt, ma.kind, ma.mime) if x),
            f"/library?asset={ma.id}",
            updated_at=ma.created_at,
        )

    # 3c. Enterprise Workspace files (`models_files.File`, strictly filtered via `authz.Authz` BEFORE indexing/decrypting)
    if org_ids and services.cloud_open_to(st, s, principal):
        file_count = 0
        for oid in org_ids:
            if file_count >= MAX_FILES:
                break
            workspaces = s.execute(
                select(Workspace).where(Workspace.org_id == oid, Workspace.archived == False).order_by(Workspace.name)  # noqa: E712
            ).scalars().all()
            for ws in workspaces:
                if (ws.policy or {}).get("system"):
                    continue
                ws_files = s.execute(
                    select(File)
                    .where(File.workspace_id == ws.id, File.deleted_at.is_(None))
                    .order_by(File.updated_at.desc())
                    .limit(MAX_FILES)
                ).scalars().all()
                for f in ws_files:
                    if file_count >= MAX_FILES:
                        break
                    # Mandatory Authz check before reading name/tags or decrypting DocText
                    if not az.check("file.read", ws, files_svc.nodes_for_file(s, f)).allowed:
                        continue
                    file_count += 1
                    body_parts = [f.name, ws.name, f.kind, f.mime, " ".join(str(t) for t in (f.tags or []))]
                    dt_row = s.execute(
                        select(DocText.text_enc)
                        .join(FileVersion, FileVersion.id == DocText.version_id)
                        .where(
                            DocText.file_id == f.id,
                            FileVersion.file_id == f.id,
                            FileVersion.n == f.current,
                            DocText.status == "ok",
                        )
                    ).first()
                    if dt_row and dt_row[0]:
                        txt = _safe_dec(st.vault.decrypt, dt_row[0], f"org:{f.org_id}:content")
                        if txt:
                            body_parts.append(txt[:MAX_DOC_BODY_CHARS])
                    add(
                        f"wsfile:{f.id}",
                        "files",
                        "ws_file",
                        f.name,
                        f"Workspace: {ws.name} · {f.mime}",
                        "\n".join(x for x in body_parts if x),
                        f"/workspaces?ws={ws.id}&file={f.id}",
                        updated_at=f.updated_at or f.created_at,
                    )

    # 4. Authorized Models (`services.accessible_models`)
    model_map: dict[str, tuple[Model, object, list[str]]] = {}
    for mode in ("chat", "code", "work", "image", "video", "vision"):
        gate_mode = "chat" if mode == "vision" else mode
        if not (st.settings.value_for(s, f"modes.{gate_mode}.enabled", principal) and principal.can(f"mode.{gate_mode}")):
            continue
        if mode == "work" and not (st.settings.deployment(s, "work2.enabled") or st.settings.deployment(s, "work.enabled")):
            continue
        for m, b in services.accessible_models(s, principal, st, mode, include_hidden=False):
            entry = model_map.get(m.id)
            if entry is None:
                model_map[m.id] = (m, b, [mode])
            elif mode not in entry[2]:
                entry[2].append(mode)
    allow_tech_id = principal.can("tech.model.id")
    for mid, (m, _b, m_modes) in model_map.items():
        caps = ", ".join(m.capabilities or [])
        tags = ", ".join(m.tags or [])
        body_parts = [m.alias, " ".join(m_modes), caps, tags]
        if allow_tech_id:
            body_parts.append(services.display_id(m.real_id))
        href = f"/work?new=1&model={m.id}" if "work" in m_modes else f"/chat?new=1&model={m.id}"
        add(
            f"model:{m.id}",
            "models",
            "model",
            m.alias,
            f"Model · {', '.join(m_modes)}" + (f" · {tags}" if tags else ""),
            " ".join(x for x in body_parts if x),
            href,
            updated_at=0.0,
        )

    # 5. Plugins & Skills (enabled `WorkSkill` rows visible to user/org + configured `goose.mcp_servers`)
    if principal.can("mode.work") and st.settings.value_for(s, "modes.work.enabled", principal):
        if org_ids:
            skills = s.execute(
                select(WorkSkill)
                .where(
                    WorkSkill.enabled == True,  # noqa: E712
                    or_(
                        and_(WorkSkill.scope == "org", WorkSkill.org_id.in_(org_ids)),
                        and_(WorkSkill.scope == "user", WorkSkill.owner_user_id == user.id),
                    ),
                )
                .order_by(WorkSkill.scope.desc(), WorkSkill.name)
            ).scalars().all()
            for sk in skills:
                body_text = _safe_dec(work_svc.dec, st, sk.org_id, sk.body_enc) if sk.org_id else ""
                add(
                    f"skill:{sk.id}",
                    "plugins",
                    "skill",
                    sk.title or sk.name,
                    f"Work skill · {sk.category} · {sk.scope}",
                    "\n".join(x for x in (sk.name, sk.title, sk.description, sk.category, body_text[:8000]) if x),
                    f"/work?skill={sk.id}",
                    updated_at=sk.updated_at or sk.created_at,
                )
        mcp = st.settings.deployment(s, "goose.mcp_servers")
        if isinstance(mcp, dict):
            for sid, cfg in mcp.items():
                if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                    continue
                label = str(cfg.get("label") or sid)
                desc = str(cfg.get("description") or "")
                add(
                    f"mcp:{sid}",
                    "plugins",
                    "mcp_server",
                    label,
                    f"MCP server · {sid}",
                    "\n".join(x for x in (sid, label, desc) if x),
                    f"/work?mcp={quote(str(sid))}",
                    updated_at=0.0,
                )

    # 6. Settings & Quick Actions
    user_prefs = (
        ("theme", "Theme & Appearance", "Switch between Light, Dark, Graphite, Custom, or System theme", "/account#appearance"),
        ("accent", "Accent Colour", "Customize primary accent and button highlight colour", "/account#appearance"),
        ("background", "Chat & Sidebar Background", "Customize chat background colour, preset pattern, or uploaded background image", "/account#appearance"),
        ("messages", "Message Appearance & Alignment", "Customize user message bubble colour, alignment, and assistant card style", "/account#appearance"),
        ("layout", "Layout & Typography", "Adjust font size, conversation width, and sidebar layout", "/account#appearance"),
        ("density", "Appearance Density", "Adjust interface spacing: compact or comfortable", "/account#appearance"),
        ("landing_mode", "Default Landing Mode", "Choose whether Semechka opens in Chat or Work mode", "/account#preferences"),
        ("default_model", "Default Models", "Set personal default model for Chat and Work conversations", "/account#models"),
        ("permission_mode", "Default Work Permission Mode", "Set default Work autonomy and permission mode (ask, auto, full)", "/account#work"),
        ("reasoning", "Default Reasoning Effort", "Set default reasoning effort level and research depth for Work runs", "/account#work"),
        ("notifications", "Notifications & Alerts", "Configure Work completion, approval, error, sound, and desktop notifications", "/account#notifications"),
        ("shortcuts", "Keyboard Shortcuts", "Customize keyboard shortcuts for Spotlight, new chat, new work, sidebar, and mode switch", "/account#shortcuts"),
        ("spotlight_shortcut", "Spotlight Search Shortcut", "Customize the keyboard shortcut for Spotlight universal search (default Ctrl+Space)", "/account#appearance"),
        ("reset", "Reset Personalisation to Defaults", "Reset all personal appearance, layout, and preference overrides to defaults", "/account#appearance"),
        ("account", "Account & Security", "Manage display name, password, MFA, API tokens, and personal data export", "/account"),
    )
    for pid, title, desc, href in user_prefs:
        add(
            f"pref:{pid}",
            "settings",
            "user_pref",
            title,
            "User preference",
            f"{title} {desc} {pid}",
            href,
            updated_at=0.0,
        )

    if admin_flag:
        for d in SETTING_DEFS:
            aliases = " ".join(d.aliases or ())
            add(
                f"setting:{d.id}",
                "settings",
                "admin_setting",
                d.label,
                f"Admin setting · {d.category} · {d.id}",
                " ".join(x for x in (d.id, d.label, d.description, d.category, aliases) if x),
                f"/admin/settings?q={quote(d.id)}",
                updated_at=0.0,
            )

    return UserSearchIndex(docs, fp)


class SearchIndexCache:
    """Bounded LRU cache of per-user in-memory search indexes."""

    def __init__(self, max_entries: int = CACHE_MAX_ENTRIES, max_bytes: int = CACHE_MAX_BYTES, ttl_s: float = CACHE_TTL_S):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl_s = ttl_s
        self.items: OrderedDict[tuple[str, str, bool], UserSearchIndex] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, st, s, user, principal) -> UserSearchIndex:
        org_ids, az = _active_orgs(s, user.id)
        admin_flag = bool(principal.can("admin.settings.view"))
        key = (user.id, ",".join(org_ids), admin_flag)
        fp = _fingerprint(st, s, user.id, principal, org_ids, admin_flag)
        now_m = time.monotonic()

        with self.lock:
            for k in [k for k, v in self.items.items() if now_m - v.created_at > self.ttl_s]:
                self.items.pop(k).close()
            idx = self.items.get(key)
            if idx is not None and idx.fingerprint == fp:
                self.items.move_to_end(key)
                idx.last_used = now_m
                return idx
            if idx is not None:
                self.items.pop(key).close()

        idx = _build_index(st, s, user, principal, org_ids, az, admin_flag, fp)
        with self.lock:
            prev = self.items.pop(key, None)
            if prev is not None:
                prev.close()
            self.items[key] = idx
            while len(self.items) > self.max_entries or (
                len(self.items) > 1 and sum(v.size_bytes for v in self.items.values()) > self.max_bytes
            ):
                _, old = self.items.popitem(last=False)
                old.close()
        return idx

    def invalidate(self, user_id: str | None = None) -> None:
        with self.lock:
            if user_id is None:
                while self.items:
                    _, idx = self.items.popitem(last=False)
                    idx.close()
                return
            for k in [k for k in self.items if k[0] == user_id]:
                self.items.pop(k).close()


def cache_for(st) -> SearchIndexCache:
    c = st.__dict__.get("universal_search_cache")
    if c is None:
        c = st.__dict__["universal_search_cache"] = SearchIndexCache()
    return c


def invalidate(st, user_id: str | None = None) -> None:
    cache_for(st).invalidate(user_id=user_id)


def search(
    st,
    s,
    user,
    principal,
    query: str,
    *,
    types: set[str] | None = None,
    limit: int = 30,
) -> tuple[dict[str, int], list[dict]]:
    idx = cache_for(st).get(st, s, user, principal)
    return idx.search(query, types=types, limit=max(1, min(100, limit)))
