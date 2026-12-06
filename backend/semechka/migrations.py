"""Versioned, reversible schema migrations.

`Base.metadata.create_all` creates missing TABLES but never alters existing ones, so any release that adds a column
or changes a constraint needs a migration here. The database records the schema version it was last written with;
a program older than its database refuses to start (a downgrade would otherwise corrupt data silently).

Every step has an `up` and a `down`. `apply()` runs pending `up` steps at start-up; `downgrade(db, target)` runs `down`
steps newest-first and is what `semechka migrate --to N` calls BEFORE an older program is reinstalled (see
docs/INSTALL.md, Rollback). A `down` step removes only what its `up` added: data that exists solely because of the
newer release (for example chat attachments) is removed with it, everything else is kept.

Add a migration by appending to MIGRATIONS with the next integer; each step runs once, inside a transaction, in order.
Steps must be idempotent (safe to run against a database that create_all already brought up to date).
"""
from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from .db import Database


class SchemaTooNew(RuntimeError):
    pass


def add_column_if_missing(conn: Connection, table: str, column: str, ddl: str) -> None:
    cols = {c["name"] for c in inspect(conn).get_columns(table)}
    if column not in cols:
        conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {ddl}'))


def drop_column_if_present(conn: Connection, table: str, column: str) -> None:
    insp = inspect(conn)
    if table not in insp.get_table_names():
        return
    if column in {c["name"] for c in insp.get_columns(table)}:
        for ix in insp.get_indexes(table):  # SQLite refuses to drop an indexed column
            if column in (ix.get("column_names") or []):
                conn.execute(text(f'DROP INDEX IF EXISTS "{ix["name"]}"'))
        conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))


def drop_table_if_present(conn: Connection, table: str) -> None:
    conn.execute(text(f'DROP TABLE IF EXISTS "{table}"'))


def _setting(conn: Connection, key: str, scope_type: str = "deployment", scope_id: str = ""):
    row = conn.execute(text("select value from setting_values where key=:k and scope_type=:t and scope_id=:i"),
                       {"k": key, "t": scope_type, "i": scope_id}).fetchone()
    if not row:
        return None
    v = row[0]
    v = json.loads(v) if isinstance(v, str) else v
    return (v or {}).get("v")


def _put_setting(conn: Connection, key: str, value, scope_type: str = "deployment", scope_id: str = "") -> None:
    conn.execute(text("delete from setting_values where key=:k and scope_type=:t and scope_id=:i"),
                 {"k": key, "t": scope_type, "i": scope_id})
    conn.execute(text("insert into setting_values(key, scope_type, scope_id, value, updated_at, updated_by) "
                      "values (:k, :t, :i, :v, :ts, 'migration')"),
                 {"k": key, "t": scope_type, "i": scope_id, "v": json.dumps({"v": value}), "ts": time.time()})


def _del_setting(conn: Connection, key: str) -> None:
    conn.execute(text("delete from setting_values where key=:k"), {"k": key})


@dataclass
class Step:
    description: str
    up: Callable[[Connection, "Ctx"], None]
    down: Callable[[Connection, "Ctx"], None]


@dataclass
class Ctx:
    data_dir: Path | None = None


# ---- 2: unified conversations -------------------------------------------------------------------
def _up_2(conn: Connection, _c: Ctx) -> None:
    add_column_if_missing(conn, "conversations", "pinned", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing(conn, "conversations", "folder_id", "VARCHAR(32)")
    add_column_if_missing(conn, "messages", "kind", "VARCHAR(12) NOT NULL DEFAULT 'text'")
    add_column_if_missing(conn, "messages", "meta", "JSON")
    add_column_if_missing(conn, "media_jobs", "conversation_id", "VARCHAR(32)")
    add_column_if_missing(conn, "media_jobs", "message_id", "VARCHAR(32)")


def _down_2(conn: Connection, c: Ctx) -> None:
    # Image and video results that lived only inside a conversation stay in the gallery (media_assets is older).
    conn.execute(text("delete from messages where kind != 'text'"))
    for t, col in (("conversations", "pinned"), ("conversations", "folder_id"), ("messages", "kind"),
                   ("messages", "meta"), ("media_jobs", "conversation_id"), ("media_jobs", "message_id")):
        drop_column_if_present(conn, t, col)
    drop_table_if_present(conn, "chat_attachments")
    drop_table_if_present(conn, "conversation_folders")
    if c.data_dir:
        shutil.rmtree(c.data_dir / "attachments", ignore_errors=True)


# ---- 3: model registry ---------------------------------------------------------------------------
def _up_3(conn: Connection, _c: Ctx) -> None:
    add_column_if_missing(conn, "models", "profile", "JSON")
    add_column_if_missing(conn, "models", "sort", "INTEGER NOT NULL DEFAULT 0")
    add_column_if_missing(conn, "models", "hidden", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing(conn, "models", "defaults", "JSON")
    add_column_if_missing(conn, "model_grants", "modes", "JSON")
    # Keep the order people saw before: pinned first, then by name.
    rows = conn.execute(text("select id from models order by pinned desc, alias")).fetchall()
    for i, (mid,) in enumerate(rows):
        conn.execute(text("update models set sort=:s where id=:i"), {"s": (i + 1) * 10, "i": mid})


def _down_3(conn: Connection, _c: Ctx) -> None:
    # A mode-restricted allow would become an unrestricted allow in the older release, so it is removed instead.
    insp = inspect(conn)
    if "modes" in {c["name"] for c in insp.get_columns("model_grants")}:
        conn.execute(text("delete from model_grants where modes is not null and effect='allow'"))
    conn.execute(text("delete from model_grants where subject_type='everyone'"))
    for col in ("profile", "sort", "hidden", "defaults"):
        drop_column_if_present(conn, "models", col)
    drop_column_if_present(conn, "model_grants", "modes")
    drop_table_if_present(conn, "model_group_members")
    drop_table_if_present(conn, "model_groups")


# ---- 4: accounts: MFA policy and recovery codes --------------------------------------------------
def _up_4(conn: Connection, _c: Ctx) -> None:
    add_column_if_missing(conn, "users", "mfa_recovery", "JSON")
    if _setting(conn, "auth.mfa_policy") is None:
        if _setting(conn, "auth.mfa_required_all"):
            policy = "everyone"
        elif _setting(conn, "auth.mfa_required_admins"):
            policy = "admins"
        else:
            policy = None  # the registry default (optional) applies
        if policy:
            _put_setting(conn, "auth.mfa_policy", policy)
    _del_setting(conn, "auth.mfa_required_all")
    _del_setting(conn, "auth.mfa_required_admins")


def _down_4(conn: Connection, _c: Ctx) -> None:
    policy = _setting(conn, "auth.mfa_policy")
    if policy == "everyone":
        _put_setting(conn, "auth.mfa_required_all", True)
    elif policy in ("admins", "roles"):
        _put_setting(conn, "auth.mfa_required_admins", True)  # nearest stricter equivalent the older release has
    _del_setting(conn, "auth.mfa_policy")
    _del_setting(conn, "auth.mfa_roles")
    drop_column_if_present(conn, "users", "mfa_recovery")


# ---- 5: themes: Light, Dark, Graphite, Custom ----------------------------------------------------
_THEME_UP = {"paper": "light", "carbon": "dark", "graphite": "graphite"}
_THEME_DOWN = {"light": "paper", "dark": "carbon", "graphite": "graphite", "custom": "paper"}


def _users_prefs(conn: Connection):
    for uid, prefs in conn.execute(text("select id, prefs from users")).fetchall():
        p = json.loads(prefs) if isinstance(prefs, str) else (prefs or {})
        yield uid, (p or {})


def _up_5(conn: Connection, _c: Ctx) -> None:
    accent_l, accent_d = _setting(conn, "brand.accent_light"), _setting(conn, "brand.accent_dark")
    old = _setting(conn, "brand.theme_default")
    # what the older release had, so a rollback restores it exactly even after the Custom theme is edited
    conn.execute(text("delete from meta where key='m5_theme'"))
    conn.execute(text("insert into meta(key, value) values ('m5_theme', :v)"),
                 {"v": json.dumps({"default": old, "accent_light": accent_l, "accent_dark": accent_d})})
    # 0.2.x showed its default theme regardless of the device unless 'system' was chosen. Keep exactly that.
    _put_setting(conn, "theme.follow_system", old == "system")
    if old is not None:
        _put_setting(conn, "brand.theme_default", "light" if old == "system" else _THEME_UP.get(old, "light"))
    if accent_l or accent_d:
        # An administrator had changed the accent. Keep that look: a published Custom theme built on the presets with
        # the same accents, used as the default (the older release applied the accent on top of every preset).
        from .theme_svc import custom_from_legacy_accent
        base = _THEME_UP.get(old or "paper", "light")
        _put_setting(conn, "theme.custom", custom_from_legacy_accent(accent_l, accent_d, base))
        _put_setting(conn, "brand.theme_default", "custom")
    _del_setting(conn, "brand.accent_light")
    _del_setting(conn, "brand.accent_dark")
    # 0.2.x also allowed a per-person default theme as a setting; 0.3.0 keeps a person's theme in their preferences.
    prefs = dict(_users_prefs(conn))
    for uid, val in conn.execute(text("select scope_id, value from setting_values where key='brand.theme_default' "
                                      "and scope_type='user'")).fetchall():
        v = (json.loads(val) if isinstance(val, str) else val or {}).get("v")
        if uid in prefs and v and "theme" not in prefs[uid]:
            prefs[uid]["theme"] = v
            conn.execute(text("update users set prefs=:p where id=:i"), {"p": json.dumps(prefs[uid]), "i": uid})
    conn.execute(text("delete from setting_values where key='brand.theme_default' and scope_type='user'"))
    for uid, p in _users_prefs(conn):
        if p.get("theme") in _THEME_UP:  # 'system' keeps its meaning and its name
            p["theme"] = _THEME_UP[p["theme"]]
            conn.execute(text("update users set prefs=:p where id=:i"), {"p": json.dumps(p), "i": uid})


def _down_5(conn: Connection, _c: Ctx) -> None:
    cur = _setting(conn, "brand.theme_default")
    follow = _setting(conn, "theme.follow_system")
    row = conn.execute(text("select value from meta where key='m5_theme'")).fetchone()
    saved = json.loads(row[0]) if row else {}
    if cur == "custom":  # the theme 0.2.x had (with its accents) when this one came from the upgrade
        if saved.get("default"):
            _put_setting(conn, "brand.theme_default", saved["default"])
        else:
            _del_setting(conn, "brand.theme_default")
        for k in ("accent_light", "accent_dark"):
            if saved.get(k):
                _put_setting(conn, f"brand.{k}", saved[k])
    elif cur is not None or follow:
        _put_setting(conn, "brand.theme_default", "system" if follow and cur in (None, "light", "dark") else
                     _THEME_DOWN.get(cur or "light", "paper"))
    conn.execute(text("delete from setting_values where key='brand.theme_default' and scope_type in ('role','team')"))
    conn.execute(text("delete from meta where key='m5_theme'"))
    for k in [r[0] for r in conn.execute(text("select distinct key from setting_values where key like 'theme.%'")).fetchall()]:
        _del_setting(conn, k)
    for uid, p in _users_prefs(conn):
        if p.get("theme") in _THEME_DOWN:
            p["theme"] = _THEME_DOWN[p["theme"]]
            conn.execute(text("update users set prefs=:p where id=:i"), {"p": json.dumps(p), "i": uid})


# ---- 6: model permissions split, model display settings ------------------------------------------
# Permissions 0.4.0 introduces. Whoever could already edit the catalogue and its access rules (admin.models.manage)
# could give themselves all of these, so the upgrade grants them to exactly those roles: nobody gains power.
# new permission -> the 0.3.0 permissions whose holders receive it on upgrade (any one suffices)
_GRANTS_6 = {"admin.models.present": ("admin.models.manage",), "admin.models.defaults": ("admin.models.manage",),
             "models.view_all": ("admin.models.manage",), "models.use_all": ("admin.models.manage",),
             "models.status.view": ("admin.models.manage",),
             "ops.queue.view": ("ops.jobs.cancel_others", "ops.model.load")}
_PERMS_6 = list(_GRANTS_6)
# Settings keys (or prefixes ending in '.') that only 0.4.0 understands; removed on downgrade.
_SETTINGS_6 = ["models.display.", "models.developer_logos", "deployment.preset", "chat.enter_sends",
               "chat.prompt_history"]
_PREFS_6 = ("favourite_models", "picker", "enter_sends", "prompt_history")  # personal preferences 0.3.0 lacks


def _rows(conn: Connection, table: str):
    for rid, grants, denies in conn.execute(text(f'select {"id" if table != "user_overrides" else "user_id"}, grants, '
                                                 f'denies from "{table}"')).fetchall():
        g = json.loads(grants) if isinstance(grants, str) else (grants or [])
        d = json.loads(denies) if isinstance(denies, str) else (denies or [])
        yield rid, g or [], d or []


def _up_6(conn: Connection, _c: Ctx) -> None:
    from . import perms
    added: dict[str, list[str]] = {}
    for rid, grants, denies in _rows(conn, "roles"):
        def holds(pid, grants=grants, denies=denies):
            return any(perms._matches(x, pid, for_grant=True) for x in grants) and \
                not any(perms._matches(x, pid, for_grant=False) for x in denies)
        new = [pid for pid, needs in _GRANTS_6.items() if any(map(holds, needs)) and not holds(pid)]
        if new:
            conn.execute(text("update roles set grants=:g where id=:i"), {"g": json.dumps(grants + new), "i": rid})
            added[rid] = new
    conn.execute(text("delete from meta where key='m6_roles'"))
    conn.execute(text("insert into meta(key, value) values ('m6_roles', :v)"), {"v": json.dumps(added)})


def _down_6(conn: Connection, _c: Ctx) -> None:
    # 0.3.0 does not know these permission ids: remove every mention, wherever an administrator put them since.
    gone = set(_PERMS_6)
    for table, key in (("roles", "id"), ("teams", "id"), ("user_overrides", "user_id")):
        for rid, grants, denies in _rows(conn, table):
            g2, d2 = [x for x in grants if x not in gone], [x for x in denies if x not in gone]
            if (g2, d2) != (grants, denies):
                conn.execute(text(f'update "{table}" set grants=:g, denies=:d where {key}=:i'),
                             {"g": json.dumps(g2), "d": json.dumps(d2), "i": rid})
    conn.execute(text("delete from meta where key='m6_roles'"))
    for k in _SETTINGS_6:
        conn.execute(text("delete from setting_values where key like :k" if k.endswith(".") else
                          "delete from setting_values where key = :k"), {"k": k + "%" if k.endswith(".") else k})
        conn.execute(text("delete from setting_revisions where key like :k" if k.endswith(".") else
                          "delete from setting_revisions where key = :k"), {"k": k + "%" if k.endswith(".") else k})
    for uid, p in _users_prefs(conn):  # 0.4.0 preferences 0.3.0 would carry around unused
        if any(k in p for k in _PREFS_6):
            for k in _PREFS_6:
                p.pop(k, None)
            conn.execute(text("update users set prefs=:p where id=:i"), {"p": json.dumps(p), "i": uid})


# ---- 7: image and video generation reachable for everyday roles -----------------------------------
# 0.4.0 seeded mode.image / mode.video for the owner only and defaulted both modes off, so a deployment with image and
# video models connected still told everyone "turned off" or "no access". Instances that have enabled at least one
# image or video model have shown they want media: their everyday roles gain the two permissions, and what was added
# is recorded so `down` removes exactly that. Nobody who could not already generate gains anything else.
_PERMS_7 = ["mode.image", "mode.video"]
_ROLES_7 = ("platform_admin", "org_admin", "team_manager", "member")


def _up_7(conn: Connection, _c: Ctx) -> None:
    wants = conn.execute(text("select count(*) from models where enabled=1 and capabilities like '%\"image\"%' "
                              "or enabled=1 and capabilities like '%\"video\"%'")).scalar()
    added: dict[str, list[str]] = {}
    if wants:
        for rid, grants, _d in _rows(conn, "roles"):
            if rid in _ROLES_7 and "mode.code" in grants:
                new = [p for p in _PERMS_7 if p not in grants]
                if new:
                    conn.execute(text("update roles set grants=:g where id=:i"), {"g": json.dumps(grants + new), "i": rid})
                    added[rid] = new
    conn.execute(text("delete from meta where key='m7_roles'"))
    conn.execute(text("insert into meta(key, value) values ('m7_roles', :v)"), {"v": json.dumps(added)})


def _down_7(conn: Connection, _c: Ctx) -> None:
    row = conn.execute(text("select value from meta where key='m7_roles'")).fetchone()
    added = json.loads(row[0]) if row else {}
    for rid, grants, _d in _rows(conn, "roles"):
        gone = added.get(rid)
        if gone:
            conn.execute(text("update roles set grants=:g where id=:i"),
                         {"g": json.dumps([x for x in grants if x not in gone]), "i": rid})
    conn.execute(text("delete from meta where key='m7_roles'"))


# ---- 8: organisations, workspaces and access rules -----------------------------------------------
_TABLES_8 = ["acl_entries", "workspace_members", "workspaces", "org_group_members", "org_groups", "org_members",
             "org_roles", "orgs"]  # drop order: children first
_TABLES_10 = ["agent_memory", "agent_steps", "agent_runs", "agent_versions", "agents"]
_TABLES_9 = ["context_versions", "context_attachments", "context_items", "contexts", "jobs", "ws_chunks", "ws_doc_text",
             "ws_file_access", "ws_file_versions", "ws_files", "ws_folders"]


def _up_8(conn: Connection, _c: Ctx) -> None:
    """Existing installs get a Default organisation holding every existing person; conversations stay personal."""
    from sqlalchemy.orm import Session

    from . import models_tenancy, tenancy_svc
    from .db import Base
    Base.metadata.create_all(conn, tables=[Base.metadata.tables[n] for n in reversed(_TABLES_8)])
    add_column_if_missing(conn, "audit_events", "org_id", "VARCHAR(32)")
    conn.execute(text('CREATE INDEX IF NOT EXISTS ix_audit_events_org_id ON audit_events (org_id)'))
    if conn.execute(text("select count(*) from orgs")).scalar():
        return
    name = _setting(conn, "brand.org_name") or "Default organisation"
    s = Session(bind=conn)
    org = tenancy_svc.create_org(s, "migration", name, "default", is_default=True, auto_join=True)
    roles = {r.key: r.id for r in s.query(models_tenancy.OrgRole).filter_by(org_id=org.id)}
    s.flush()
    held: dict[str, list[list[str]]] = {}
    for uid_, rid in conn.execute(text("select user_id, role_id from user_roles")).fetchall():
        held.setdefault(uid_, []).append(rid)
    grants = {rid: g for rid, g, _d in _rows(conn, "roles")}
    from . import perms
    n = 0
    for uid_, status in conn.execute(text("select id, status from users where status != 'deleted' order by created_at")).fetchall():
        my = held.get(uid_, [])
        can_manage = any(any(perms._matches(x, "admin.users.manage", for_grant=True) for x in grants.get(r, [])) for r in my)
        key = "org_owner" if "owner" in my else "org_admin" if can_manage else "member"
        conn.execute(text("insert into org_members(org_id, user_id, status, role_ids, added_by, created_at) "
                          "values (:o, :u, :s, :r, 'migration', :t)"),
                     {"o": org.id, "u": uid_, "s": "suspended" if status == "suspended" else "active",
                      "r": json.dumps([roles[key]]), "t": time.time()})
        n += 1
    gmap = {}
    for tid, tname in conn.execute(text("select id, name from teams")).fetchall():
        gid = "g_" + tid[2:]
        gmap[tid] = gid
        conn.execute(text("insert into org_groups(id, org_id, parent_id, name, kind, created_at) values (:i, :o, null, :n, 'team', :t)"),
                     {"i": gid, "o": org.id, "n": tname, "t": time.time()})
    for tid, uid_ in conn.execute(text("select team_id, user_id from team_members")).fetchall():
        if conn.execute(text("select 1 from org_members where org_id=:o and user_id=:u"), {"o": org.id, "u": uid_}).fetchone():
            conn.execute(text("insert into org_group_members(group_id, user_id, is_admin) values (:g, :u, 0)"), {"g": gmap[tid], "u": uid_})
    conn.execute(text("delete from meta where key='seeded_default_org'"))
    conn.execute(text("insert into meta(key, value) values ('seeded_default_org', :v)"), {"v": json.dumps({"org": org.id, "members": n})})


def _down_8(conn: Connection, _c: Ctx) -> None:
    # Everything here is new in this release: organisations, groups, workspaces and access rules go with it.
    for tbl in _TABLES_8:
        drop_table_if_present(conn, tbl)
    drop_column_if_present(conn, "audit_events", "org_id")
    conn.execute(text("delete from meta where key='seeded_default_org'"))


# ---- 9: workspace files, durable jobs, contexts -----------------------------------------------------
def _up_9(conn: Connection, _c: Ctx) -> None:
    from . import models_files  # noqa: F401
    from .db import Base
    Base.metadata.create_all(conn, tables=[Base.metadata.tables[n] for n in reversed(_TABLES_9)])


def _down_9(conn: Connection, c: Ctx) -> None:
    # Workspace files exist only in this release: the tables go, and so do the encrypted blobs they pointed at.
    for tbl in _TABLES_9:
        drop_table_if_present(conn, tbl)
    if c.data_dir:
        shutil.rmtree(c.data_dir / "workspaces", ignore_errors=True)


# ---- 10: cloud agents -------------------------------------------------------------------------------
def _up_10(conn: Connection, _c: Ctx) -> None:
    from . import models_agents  # noqa: F401
    from .db import Base
    Base.metadata.create_all(conn, tables=[Base.metadata.tables[n] for n in reversed(_TABLES_10)])


def _down_10(conn: Connection, _c: Ctx) -> None:
    # Agents, their run history and their memory exist only in this release.
    for tbl in _TABLES_10:
        drop_table_if_present(conn, tbl)


# ---- 11: Work Mode ----------------------------------------------------------------------------------
_TABLES_11 = ["work_skills", "work_artifacts", "work_events", "work_messages", "work_sessions"]  # drop order: children first
_ROLE_GRANTS_11 = {"owner": ["work.network", "work.skills.manage"],
                   "platform_admin": ["mode.work", "work.network", "work.skills.manage"]}
_SETTINGS_11 = ["work.", "modes.work."]
_PERMS_11 = ["mode.work", "work.network", "work.skills.manage"]


def _up_11(conn: Connection, _c: Ctx) -> None:
    from . import models_work  # noqa: F401
    from .db import Base
    Base.metadata.create_all(conn, tables=[Base.metadata.tables[n] for n in reversed(_TABLES_11)])
    add_column_if_missing(conn, "agents", "kind", "VARCHAR(12) NOT NULL DEFAULT 'cloud'")
    add_column_if_missing(conn, "agent_runs", "session_id", "VARCHAR(32)")
    conn.execute(text('CREATE INDEX IF NOT EXISTS "ix_agent_runs_session_id" ON "agent_runs" ("session_id")'))
    # Only administrators gain anything: the network grant is named (no wildcard covers it) and the mode itself stays off
    # until an administrator switches work.enabled and modes.work.enabled on. Recorded so `down` removes exactly this.
    added: dict[str, list[str]] = {}
    for rid, grants, _d in _rows(conn, "roles"):
        want = [p for p in _ROLE_GRANTS_11.get(rid, []) if p not in grants]
        if want:
            conn.execute(text("update roles set grants=:g where id=:i"), {"g": json.dumps(grants + want), "i": rid})
            added[rid] = want
    conn.execute(text("delete from meta where key='m11_roles'"))
    conn.execute(text("insert into meta(key, value) values ('m11_roles', :v)"), {"v": json.dumps(added)})


def _down_11(conn: Connection, c: Ctx) -> None:
    for tbl in ("work_goose_events", "work_goose_sessions"):  # Work on Goose (created by create_all, not by a numbered step)
        drop_table_if_present(conn, tbl)
    # Work sessions, their timeline, artifacts and skills exist only in this release. The workspace VOLUMES live in the
    # container runtime, not here: remove them with `docker ps -a --filter label=semechka.work` and `docker volume ls`
    # (docs/WORK_MODE.md, Rollback) before or after this step.
    insp = inspect(conn)
    if "agent_runs" in insp.get_table_names() and "session_id" in {x["name"] for x in insp.get_columns("agent_runs")}:
        ids = [r[0] for r in conn.execute(text("select id from agent_runs where session_id is not null")).fetchall()]
        for i in ids:
            conn.execute(text("delete from agent_steps where run_id=:i"), {"i": i})
            conn.execute(text("delete from agent_runs where id=:i"), {"i": i})
    conn.execute(text("delete from jobs where kind='work'"))
    if "agents" in insp.get_table_names() and "kind" in {x["name"] for x in insp.get_columns("agents")}:
        wa = [r for r in conn.execute(text("select id, workspace_id from agents where kind='work'")).fetchall()]
        for aid, wsid in wa:
            conn.execute(text("delete from agent_versions where agent_id=:i"), {"i": aid})
            conn.execute(text("delete from agent_runs where agent_id=:i"), {"i": aid})
            conn.execute(text("delete from agents where id=:i"), {"i": aid})
            conn.execute(text("delete from workspaces where id=:i and policy like '%\"system\": \"work\"%'"), {"i": wsid})
    drop_column_if_present(conn, "agents", "kind")
    drop_column_if_present(conn, "agent_runs", "session_id")
    for tbl in _TABLES_11:
        drop_table_if_present(conn, tbl)
    # The older release does not know these permissions, so they leave every role, team and personal override that holds them
    # (not only the ones this release's upgrade added; a fresh 0.6.0 install seeded them from the role templates).
    gone = set(_PERMS_11)
    for table in ("roles", "teams", "user_overrides"):
        if table not in insp.get_table_names():
            continue
        key = "user_id" if table == "user_overrides" else "id"
        for rid, grants, denies in _rows(conn, table):
            if gone & set(grants) or gone & set(denies):
                conn.execute(text(f'update "{table}" set grants=:g, denies=:d where {key}=:i'),
                             {"g": json.dumps([x for x in grants if x not in gone]), "d": json.dumps([x for x in denies if x not in gone]), "i": rid})
    conn.execute(text("delete from meta where key='m11_roles' or key like 'work_builtin_skills:%'"))  # the built-in skills go with their table
    for pref in _SETTINGS_11:
        conn.execute(text("delete from setting_values where key like :k"), {"k": pref + "%"})
    if c.data_dir:
        shutil.rmtree(c.data_dir / "work_artifacts", ignore_errors=True)


# ---- 12: shared server-side media queue (ordering, project link, origin, retry lineage, dispatch payload) ---
_COLS_12 = (
    ("queue_order", "INTEGER"),
    ("project_id", "VARCHAR(64)"),
    ("origin", "VARCHAR(32)"),
    ("retry_of", "VARCHAR(32)"),
    ("request_enc", "TEXT"),
)
_IDX_12 = (
    ("ix_media_jobs_queue_order", "queue_order"),
    ("ix_media_jobs_project_id", "project_id"),
    ("ix_media_jobs_retry_of", "retry_of"),
)


def _up_12(conn: Connection, _c: Ctx) -> None:
    for col, ddl in _COLS_12:
        add_column_if_missing(conn, "media_jobs", col, ddl)
    for idx, col in _IDX_12:
        conn.execute(text(f'CREATE INDEX IF NOT EXISTS "{idx}" ON "media_jobs" ("{col}")'))


def _down_12(conn: Connection, _c: Ctx) -> None:
    for idx, _col in _IDX_12:
        conn.execute(text(f'DROP INDEX IF EXISTS "{idx}"'))
    for col, _ddl in _COLS_12:
        drop_column_if_present(conn, "media_jobs", col)


# ---- 13: official Yaob product names (2026-11-24) ----------------------------------------------------------------
# Renames the Yaob rows to their official ids (yaob-n10k-c4b, yaob-n119m-c4b) and moves the history of the retired
# original N10K (`yaob-n10k`) to its successor. Every row it changes is recorded in one snapshot (setting
# `yaob.migration13`), so `down` restores the exact previous state. Old ids stay readable through yaob.LEGACY_IDS.
_YAOB13_KEY = "yaob.migration13"


def _rowsd(conn: Connection, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _jobj(v):
    return json.loads(v) if isinstance(v, str) else dict(v or {})


def _insert_row(conn: Connection, table: str, row: dict) -> None:
    cols = list(row)
    conn.execute(text(f'INSERT INTO "{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) '
                      f'VALUES ({", ".join(":" + c for c in cols)})'), row)


def _model_id_tables(conn: Connection) -> list[tuple[str, list[str]]]:
    insp = inspect(conn)
    out = []
    for t in insp.get_table_names():
        if "model_id" in {c["name"] for c in insp.get_columns(t)}:
            out.append((t, list(insp.get_pk_constraint(t).get("constrained_columns") or [])))
    return out


def _remap_model_refs(conn: Connection, snap: dict, old: str, new: str) -> None:
    """Point every `model_id` reference from `old` to `new`. Rows that would collide with an existing `new` row are
    deleted (recorded in full); everything else is updated in place (recorded by key)."""
    for t, pk in _model_id_tables(conn):
        if not pk:
            continue
        for row in _rowsd(conn, f'select * from "{t}" where model_id=:o', {"o": old}):
            key = {c: row[c] for c in pk}
            if "model_id" in pk:
                clash = dict(key, model_id=new)
                where = " and ".join(f'"{c}"=:{c}' for c in clash)
                if conn.execute(text(f'select 1 from "{t}" where {where}'), clash).fetchone():
                    conn.execute(text(f'delete from "{t}" where {" and ".join(f"{chr(34)}{c}{chr(34)}=:{c}" for c in pk)}'), key)
                    snap["refs"].append({"op": "row", "t": t, "row": row})
                    continue
            where = " and ".join(f'"{c}"=:{c}' for c in key)
            conn.execute(text(f'update "{t}" set model_id=:n where {where}'), {**key, "n": new})
            snap["refs"].append({"op": "upd", "t": t, "key": key, "old": old, "new": new})


def _up_13(conn: Connection, _c: Ctx) -> None:
    from .adapters import yaob

    snap = _setting(conn, _YAOB13_KEY) or {"backends": [], "options": {}, "models": [], "grants": [], "refs": [],
                                             "settings": [], "prefs": [], "messages": []}
    yaob_backends = _rowsd(conn, "select * from backends where adapter='yaob'")
    if not yaob_backends:
        return  # no Yaob runtime was ever configured here: nothing to rename
    for b in yaob_backends:
        snap["options"].setdefault(b["id"], b["options"] if isinstance(b["options"], str) else json.dumps(b["options"]))

    # 1. Rename legacy rows in place (or merge into an official row already on the same backend).
    for m in _rowsd(conn, "select m.* from models m join backends b on b.id=m.backend_id where b.adapter='yaob' "
                          "order by m.id"):
        canon = yaob.official_id(m["real_id"])
        if canon is None or m["real_id"] == canon:
            continue
        dup = conn.execute(text("select id from models where backend_id=:b and real_id=:r"),
                           {"b": m["backend_id"], "r": canon}).fetchone()
        if dup:
            _retire_model_row(conn, snap, m, dup[0])
            continue
        meta = _jobj(m["meta"])
        snap["models"].append({"op": "rename", "id": m["id"], "real_id": m["real_id"], "alias": m["alias"],
                               "meta": m["meta"] if isinstance(m["meta"], str) else json.dumps(m["meta"])})
        legacy = set(meta.get("legacy_ids") or []) | {m["real_id"]}
        legacy |= set(yaob.legacy_ids_for(canon))
        legacy.discard(canon)
        meta.update({"canonical_id": canon, "display_name": yaob.official_display(canon),
                     "legacy_ids": sorted(legacy)})
        alias = yaob.official_display(canon) if m["alias"] in yaob.LEGACY_DISPLAY_NAMES else m["alias"]
        conn.execute(text("update models set real_id=:r, alias=:a, meta=:j where id=:i"),
                     {"r": canon, "a": alias, "j": json.dumps(meta), "i": m["id"]})

    # 2. Backend options: the configured primary model becomes the official id.
    for b in _rowsd(conn, "select * from backends where adapter='yaob'"):
        opts = _jobj(b["options"])
        pm = yaob.official_id(opts.get("primary_model"))
        if pm and pm != opts.get("primary_model"):
            opts["primary_model"] = pm
            conn.execute(text("update backends set options=:o where id=:i"), {"o": json.dumps(opts), "i": b["id"]})

    # 3. The retired original N10K (exactly `yaob-n10k`) is removed; its history continues on yaob-n10k-c4b.
    for r in _rowsd(conn, "select * from models where real_id=:r", {"r": "yaob-n10k"}):
        succ = conn.execute(text("select m.id from models m join backends b on b.id=m.backend_id "
                                 "where b.adapter='yaob' and m.real_id='yaob-n10k-c4b' "
                                 "order by m.enabled desc, m.available desc limit 1")).fetchone()
        if succ is None:  # nothing to move the history to yet: keep the row, hidden and unavailable
            snap["models"].append({"op": "hide", "id": r["id"], "hidden": r["hidden"], "enabled": r["enabled"],
                                   "available": r["available"]})
            conn.execute(text("update models set hidden=1, enabled=0, available=0 where id=:i"), {"i": r["id"]})
            continue
        _retire_model_row(conn, snap, r, succ[0], retire_backend_if_empty=True)

    _rewrite_message_stats(conn, snap)
    _put_setting(conn, _YAOB13_KEY, snap)


def _retire_model_row(conn: Connection, snap: dict, m: dict, target: str, retire_backend_if_empty: bool = False) -> None:
    """Move every reference from model row `m` to row `target`, then delete `m` (with its grants), keeping full copies."""
    from .adapters import yaob

    for g in _rowsd(conn, "select * from model_grants where model_id=:i", {"i": m["id"]}):
        snap["grants"].append(g)
    conn.execute(text("delete from model_grants where model_id=:i"), {"i": m["id"]})
    _remap_model_refs(conn, snap, m["id"], target)
    # Conversations, settings and favourites that name the row by its id.
    for sv in _rowsd(conn, "select key, scope_type, scope_id, value from setting_values where key like 'models.default.%'"):
        val = sv["value"]
        obj = _jobj(val) if isinstance(val, str) else dict(val or {})
        if obj.get("v") == m["id"]:
            snap["settings"].append({"key": sv["key"], "scope_type": sv["scope_type"], "scope_id": sv["scope_id"],
                                     "value": val if isinstance(val, str) else json.dumps(val)})
            conn.execute(text("update setting_values set value=:v where key=:k and scope_type=:t and scope_id=:i"),
                         {"v": json.dumps({**obj, "v": target}), "k": sv["key"], "t": sv["scope_type"], "i": sv["scope_id"]})
    for u in _rowsd(conn, "select id, prefs from users"):
        prefs = _jobj(u["prefs"])
        favs = prefs.get("favourite_models")
        if isinstance(favs, list) and m["id"] in favs:
            snap["prefs"].append({"id": u["id"], "prefs": u["prefs"] if isinstance(u["prefs"], str) else json.dumps(u["prefs"])})
            prefs["favourite_models"] = list(dict.fromkeys(target if x == m["id"] else x for x in favs))
            conn.execute(text("update users set prefs=:p where id=:i"), {"p": json.dumps(prefs), "i": u["id"]})
    snap["models"].append({"op": "row", "row": {k: (v if not isinstance(v, bytes) else v.decode()) for k, v in m.items()}})
    conn.execute(text("delete from models where id=:i"), {"i": m["id"]})
    if retire_backend_if_empty:
        bid = m["backend_id"]
        left = conn.execute(text("select count(*) from models where backend_id=:b"), {"b": bid}).scalar()
        if not left:
            brow = _rowsd(conn, "select * from backends where id=:b", {"b": bid})[0]
            snap["backends"].append(brow)
            base = (brow["base_url"] or "").rstrip("/")
            base = base[:-3] if base.endswith("/v1") else base
            for other in _rowsd(conn, "select id, options from backends where adapter='yaob' and id!=:b", {"b": bid}):
                opts = _jobj(other["options"])
                peers = opts.get("peer_yaob_urls")
                if isinstance(peers, list) and base in [p.rstrip("/") for p in peers]:
                    opts["peer_yaob_urls"] = [p for p in peers if p.rstrip("/") != base]
                    conn.execute(text("update backends set options=:o where id=:i"), {"o": json.dumps(opts), "i": other["id"]})
            conn.execute(text("delete from backends where id=:b"), {"b": bid})


def _rewrite_message_stats(conn: Connection, snap: dict) -> None:
    """Message statistics name the runtime id that answered (`model_real_id`): the official id now; the old one is kept."""
    from .adapters import yaob

    for msg in _rowsd(conn, "select id, stats from messages where stats like '%model_real_id%'"):
        st = _jobj(msg["stats"])
        old = st.get("model_real_id")
        new_rid = yaob.official_id(old) or yaob.RETIRED_IDS.get(old)
        if new_rid and new_rid != old:
            snap["messages"].append({"id": msg["id"], "stats": msg["stats"] if isinstance(msg["stats"], str) else json.dumps(msg["stats"])})
            st["model_real_id"] = new_rid
            conn.execute(text("update messages set stats=:s where id=:i"), {"s": json.dumps(st), "i": msg["id"]})


def _down_13(conn: Connection, _c: Ctx) -> None:
    snap = _setting(conn, _YAOB13_KEY)
    if not snap:
        return
    for rec in snap["messages"]:
        conn.execute(text("update messages set stats=:s where id=:i"), {"s": rec["stats"], "i": rec["id"]})
    for rec in snap["settings"]:
        conn.execute(text("update setting_values set value=:v where key=:k and scope_type=:t and scope_id=:i"),
                     {"v": rec["value"], "k": rec["key"], "t": rec["scope_type"], "i": rec["scope_id"]})
    for rec in snap["prefs"]:
        conn.execute(text("update users set prefs=:p where id=:i"), {"p": rec["prefs"], "i": rec["id"]})
    for b in snap["backends"]:
        if not conn.execute(text("select 1 from backends where id=:i"), {"i": b["id"]}).fetchone():
            _insert_row(conn, "backends", b)
    for bid, opts in snap["options"].items():
        if conn.execute(text("select 1 from backends where id=:i"), {"i": bid}).fetchone():
            conn.execute(text("update backends set options=:o where id=:i"), {"o": opts, "i": bid})
    for rec in snap["models"]:
        if rec["op"] == "row":
            if not conn.execute(text("select 1 from models where id=:i"), {"i": rec["row"]["id"]}).fetchone():
                _insert_row(conn, "models", rec["row"])
        elif rec["op"] == "rename":
            conn.execute(text("update models set real_id=:r, alias=:a, meta=:j where id=:i"),
                         {"r": rec["real_id"], "a": rec["alias"], "j": rec["meta"], "i": rec["id"]})
        elif rec["op"] == "hide":
            conn.execute(text("update models set hidden=:h, enabled=:e, available=:v where id=:i"),
                         {"h": rec["hidden"], "e": rec["enabled"], "v": rec["available"], "i": rec["id"]})
    for g in snap["grants"]:
        if not conn.execute(text("select 1 from model_grants where id=:i"), {"i": g["id"]}).fetchone():
            _insert_row(conn, "model_grants", g)
    for ref in reversed(snap["refs"]):
        if ref["op"] == "row":
            row, t = ref["row"], ref["t"]
            pk = inspect(conn).get_pk_constraint(t).get("constrained_columns") or []
            if not conn.execute(text(f'select 1 from "{t}" where ' + " and ".join(f'"{c}"=:{c}' for c in pk)),
                                {c: row[c] for c in pk}).fetchone():
                _insert_row(conn, t, row)
        else:
            where = " and ".join(f'"{c}"=:{c}' for c in ref["key"])
            conn.execute(text(f'update "{ref["t"]}" set model_id=:o where {where} and model_id=:n'),
                         {**ref["key"], "o": ref["old"], "n": ref["new"]})
    conn.execute(text("delete from setting_values where key=:k"), {"k": _YAOB13_KEY})


# version -> step. Version 1 is the 0.1.0/0.2.0 schema and needs no step.
MIGRATIONS: dict[int, Step] = {
    2: Step("0.3.0: pinned conversations, folders, message kinds, attachments, media in conversations", _up_2, _down_2),
    3: Step("0.3.0: model registry (profiles, order, visibility, groups, mode-scoped access)", _up_3, _down_3),
    4: Step("0.3.0: MFA policy and recovery codes", _up_4, _down_4),
    5: Step("0.3.0: themes Light, Dark, Graphite and Custom", _up_5, _down_5),
    6: Step("0.4.0: model permissions (see all, use restricted, presentation, defaults) and model display settings",
            _up_6, _down_6),
    7: Step("0.4.1: image and video generation permissions for everyday roles (where media models are enabled)",
            _up_7, _down_7),
    8: Step("0.4.2: organisations, groups, workspaces and access rules (existing people join a Default organisation)",
            _up_8, _down_8),
    9: Step("0.4.3: workspace files and versions, durable jobs, contexts and the retrieval index", _up_9, _down_9),
    10: Step("0.5.0: cloud agents, durable run steps and agent memory", _up_10, _down_10),
    11: Step("0.6.0: Work Mode (sessions, timeline, artifacts, skills; Work agent kind, run-to-session link)", _up_11, _down_11),
    12: Step("0.15.0: shared server-side media queue (ordering, project association, origin, retry lineage, persisted dispatch payload)", _up_12, _down_12),
    13: Step("0.20.1: official Yaob product ids (Yaob N10K-C4B, Yaob N119M-C4B); the retired Yaob N10K history moves to its successor", _up_13, _down_13),
}

SCHEMA_VERSION = max([1, *MIGRATIONS])

# Tables a step's `up` relies on create_all for; listed so `down` can be checked against them in tests.
NEW_TABLES = {2: ["conversation_folders", "chat_attachments"], 3: ["model_groups", "model_group_members"]}


def current_version(conn: Connection) -> int | None:
    row = conn.execute(text("select value from meta where key='schema_version'")).fetchone()
    return int(row[0]) if row else None


def apply(db: Database, data_dir: Path | None = None) -> list[str]:
    """Bring the database to SCHEMA_VERSION. Returns descriptions of the steps that ran."""
    ran: list[str] = []
    with db.engine.begin() as conn:
        have = current_version(conn)
        if have is None:
            fresh = conn.execute(text("select count(*) from users")).scalar() == 0 \
                and conn.execute(text("select count(*) from meta")).scalar() == 0
            have = SCHEMA_VERSION if fresh else 1  # a pre-versioning 0.1.0 database is version 1
            conn.execute(text("insert into meta(key, value) values ('schema_version', :v)"), {"v": str(have)})
        if have > SCHEMA_VERSION:
            raise SchemaTooNew(
                f"This data was written by a newer Semechka (schema {have}; this program understands up to {SCHEMA_VERSION}). "
                "Install the newer version, or restore the backup taken before the update (see docs/INSTALL.md, Rollback).")
        for v in range(have + 1, SCHEMA_VERSION + 1):
            MIGRATIONS[v].up(conn, Ctx(data_dir))
            conn.execute(text("update meta set value=:v where key='schema_version'"), {"v": str(v)})
            ran.append(f"{v}: {MIGRATIONS[v].description}")
    return ran


# Additive tables created by `create_all` with no migration step: a new table changes nothing for an older program, which simply ignores it, so the schema
# version is not raised (that would make the previous release refuse the data). `downgrade` still removes them.
from .work.models import WORK2_TABLES  # noqa: E402  (0.22.0 Work overhaul: additive tables)

UNVERSIONED_TABLES = [
    "film_nodes", "film_productions",
    "studio_projects", "editor_projects", "studio3d_jobs", "studio3d_uploads", "studio3d_projects",
    "api_tokens", "agent_job_records",
] + WORK2_TABLES  # 0.9.0 OpenJutsu Studio projects; 0.14.0 Video Editor projects; 0.18.0 3D Studio; 0.20.0 MCP scoped tokens & batch/idempotency records; 0.25.0 film productions/nodes


def downgrade(db: Database, target: int, data_dir: Path | None = None) -> list[str]:
    """Run `down` steps until the database is at `target`. The program must be the newer one (it knows the steps)."""
    if target < 1:
        raise ValueError("The oldest schema is 1.")
    ran: list[str] = []
    with db.engine.begin() as conn:
        have = current_version(conn) or 1
        if have > SCHEMA_VERSION:
            raise SchemaTooNew(f"Schema {have} is newer than this program ({SCHEMA_VERSION}); use the newer program to downgrade.")
        for v in range(have, target, -1):
            MIGRATIONS[v].down(conn, Ctx(data_dir))
            conn.execute(text("update meta set value=:v where key='schema_version'"), {"v": str(v - 1)})
            ran.append(f"{v} -> {v - 1}: undo {MIGRATIONS[v].description}")
        if ran:  # tables added without a schema version (so an older program still opens the data) go when the database is rolled back
            for tbl in UNVERSIONED_TABLES:
                drop_table_if_present(conn, tbl)
    return ran
