from __future__ import annotations

import asyncio
import re
import time

from sqlalchemy import delete, func, select, update

from . import adapters
from .adapters import AdapterError, yaob
from .models import (
    Backend,
    Conversation,
    Message,
    Model,
    ModelGrant,
    ModelGroupMember,
    SettingValue,
    UsageEvent,
    User,
)


def adapter_for(b: Backend, st) -> adapters.Adapter:
    key = st.vault.decrypt(b.api_key_enc, "backend") if b.api_key_enc else None
    return adapters.make(b.adapter, b.base_url, key, {**(b.options or {}), "external": b.external})


def friendly_alias(real_id: str) -> str:
    base = real_id.split("/")[-1]
    base = re.sub(r"\.(gguf|bin)$", "", base, flags=re.I)
    base = base.split(":", 1)[-1] if base.startswith(("local:", "endpoint:", "image:", "video:", "tool:")) else base
    a, _, b = base.partition(":")
    if a and a == b:  # endpoint:trinodal:trinodal -> trinodal (an endpoint and its one model share a name)
        base = b
    return base[:100]


async def sync_models(session_factory, st, backend_id: str) -> dict:
    """Discover from the backend and upsert the catalogue. New models start disabled and with no access grants."""
    with session_factory() as s:
        b = s.get(Backend, backend_id)
        if b is None:
            raise AdapterError("Unknown backend.", status=404)
        ad = adapter_for(b, st)
    try:
        found = await ad.discover()
        health = await ad.health()
    except AdapterError:
        if b.adapter == "yaob":  # the runtime is not reachable or serves no official release: nothing is offered
            with session_factory() as s:
                for m in s.execute(select(Model).where(Model.backend_id == backend_id)).scalars():
                    m.available = False
                s.commit()
        raise
    with session_factory() as s:
        # This transaction writes the catalogue: take the write lock before the first read, on a worker thread (see
        # deps.abegin_write). Read first and written later, it failed at once with "database is locked" whenever another
        # request committed in between (seen in the first-run wizard's /api/setup/complete).
        await asyncio.to_thread(st.db.upgrade, s)
        b = s.get(Backend, backend_id)
        b.options = {**(b.options or {}), "version": health.get("version"), "last_seen": time.time()}
        existing = {m.real_id: m for m in s.execute(select(Model).where(Model.backend_id == backend_id)).scalars()}
        added = updated = 0
        seen = set()
        taken = {m.alias for m in existing.values()}  # a new row never takes a name another model here already shows
        for d in found:
            meta = dict(d.meta)
            if d.external:
                meta["external"] = True
            if d.loaded is not None:
                meta["loaded"] = d.loaded
            # Match by exact real_id, or on Yaob backends by canonical_id / legacy_ids so one release never duplicates.
            m = existing.get(d.real_id)
            if m is None and b.adapter == "yaob":
                alias_keys = [meta.get("canonical_id"), *(meta.get("legacy_ids") or [])]
                for ak in alias_keys:
                    if ak and ak in existing:
                        m = existing[ak]
                        break
            runtime_name = meta.get("display_name") if meta.get("identity") else None  # a Yaob system names itself
            if m is None:
                seen.add(d.real_id)
                alias = runtime_name if runtime_name and runtime_name not in taken else friendly_alias(d.real_id)
                taken.add(alias)
                s.add(Model(backend_id=backend_id, real_id=d.real_id, alias=alias,
                            capabilities=d.capabilities, meta=meta, enabled=False))
                added += 1
            else:
                old_rid = m.real_id
                if b.adapter == "yaob" and m.real_id != d.real_id and d.real_id not in existing:
                    m.real_id = d.real_id  # the runtime now serves this product under its official id
                seen.update({old_rid, m.real_id})
                # Preserve merged_ids and peer alias ids for seamless historical resolution.
                old_meta = m.meta or {}
                if old_meta.get("merged_ids"):
                    meta["merged_ids"] = list(dict.fromkeys(old_meta["merged_ids"]))
                if b.adapter == "yaob" and old_rid != d.real_id:
                    meta["legacy_ids"] = sorted(set([*(meta.get("legacy_ids") or []), d.real_id, old_rid]) - {d.real_id})
                # An alias that still equals the runtime name reported last time follows the new one (a node network
                # that grew from N119M to N120M); an alias an administrator typed is left alone.
                before = old_meta.get("display_name") if old_meta.get("identity") else None
                if runtime_name and before and m.alias == before and runtime_name != before:
                    m.alias = runtime_name
                if runtime_name and b.adapter == "yaob" and m.alias in yaob.LEGACY_DISPLAY_NAMES:
                    m.alias = runtime_name
                # Replaced, not merged: a value the backend stopped reporting must not linger. A hand-registered
                # model the backend now lists becomes an ordinary discovered one.
                m.capabilities, m.meta, m.available = d.capabilities, meta, True
                updated += 1
        for rid, m in existing.items():
            if rid not in seen and not (m.meta or {}).get("manual"):
                m.available = False
                if b.adapter == "yaob":
                    m.enabled = False
                    m.hidden = True
        if b.adapter == "yaob":
            reconcile_yaob_catalogue(s)
        s.commit()
    return {"found": len(found), "added": added, "updated": updated, "version": health.get("version")}


def reconcile_yaob_catalogue(s) -> dict:
    """Idempotent cleanup: ensure every Yaob backend exposes at most ONE canonical standalone model.

    Remaps conversations, messages, usage events, assistants, groups, defaults and user favourites from obsolete
    duplicates and internal ablation variants (`-core`, `-retrieval`, `-rag`, disabled placeholders) onto the
    canonical release entry, stores merged IDs/aliases in `meta`, and deletes the obsolete rows.
    """
    from .models_knowledge import Assistant

    yaob_backends = list(s.execute(select(Backend).where(Backend.adapter == "yaob")).scalars())
    removed = 0
    remapped = 0
    for b in yaob_backends:
        rows = list(s.execute(select(Model).where(Model.backend_id == b.id)).scalars())
        if len(rows) <= 1:
            continue
        non_variants = [m for m in rows if not yaob.is_internal_variant(m.real_id, m.alias, m.meta)]
        pool = non_variants or rows
        pref = (b.options or {}).get("primary_model")

        def _rank(m: Model) -> tuple:
            convs = s.execute(select(func.count()).select_from(Conversation).where(Conversation.model_id == m.id)).scalar() or 0
            grants = s.execute(select(func.count()).select_from(ModelGrant).where(ModelGrant.model_id == m.id)).scalar() or 0
            is_pref = 1 if (pref and m.real_id == pref) else 0
            return (1 if m.enabled else 0, is_pref, convs, grants, 1 if m.available else 0, -m.created_at)

        canonical = max(pool, key=_rank)
        obsolete = [m for m in rows if m.id != canonical.id]
        if not obsolete:
            continue

        cmeta = dict(canonical.meta or {})
        merged_ids = list(cmeta.get("merged_ids") or [])
        legacy_ids = list(cmeta.get("legacy_ids") or [])

        for ob in obsolete:
            if ob.id not in merged_ids:
                merged_ids.append(ob.id)
            if not yaob.is_internal_variant(ob.real_id, ob.alias, ob.meta) and ob.real_id != canonical.real_id:
                if ob.real_id not in legacy_ids:
                    legacy_ids.append(ob.real_id)

            # Reassign historical references so chat history and usage records stay intact.
            for tbl in (Conversation, Message, UsageEvent, Assistant):
                res = s.execute(update(tbl).where(tbl.model_id == ob.id).values(model_id=canonical.id))
                remapped += res.rowcount or 0

            # Preserve group memberships without violating unique constraints.
            existing_grps = set(s.execute(select(ModelGroupMember.group_id).where(ModelGroupMember.model_id == canonical.id)).scalars())
            for gm in list(s.execute(select(ModelGroupMember).where(ModelGroupMember.model_id == ob.id)).scalars()):
                if gm.group_id not in existing_grps:
                    gm.model_id = canonical.id
                    existing_grps.add(gm.group_id)
                else:
                    s.delete(gm)

            # Rewrite any default-model setting pointing to the obsolete row.
            for sv in list(s.execute(select(SettingValue).where(SettingValue.key.like("models.default.%"))).scalars()):
                if isinstance(sv.value, dict) and sv.value.get("v") == ob.id:
                    sv.value = {**sv.value, "v": canonical.id}
                elif sv.value == ob.id:
                    sv.value = canonical.id

            # Rewrite any user favourite_models referencing the obsolete row.
            for u in list(s.execute(select(User)).scalars()):
                prefs = dict(u.prefs or {})
                favs = prefs.get("favourite_models")
                if isinstance(favs, list) and ob.id in favs:
                    prefs["favourite_models"] = list(dict.fromkeys(canonical.id if x == ob.id else x for x in favs))
                    u.prefs = prefs

            # Remove obsolete grants and the obsolete model row.
            s.execute(delete(ModelGrant).where(ModelGrant.model_id == ob.id))
            s.delete(ob)
            removed += 1

        cmeta["yaob"] = True
        if merged_ids:
            cmeta["merged_ids"] = merged_ids
        if legacy_ids:
            cmeta["legacy_ids"] = sorted(set(legacy_ids) - {canonical.real_id})
        canonical.meta = cmeta
        canonical.hidden = False
        canonical.available = True

    if removed:
        s.flush()
    return {"removed": removed, "remapped": remapped}
