"""Removing a person or an organisation takes their Work data with them (Semechka Work 0.22.0).

Called from the existing removal paths (Administration > People > Delete through work_svc.purge_user, and
tenant_ops_svc.purge_org), inside the caller's write transaction. Rows go in that transaction; blobs and the execution host's
workspaces go only AFTER it commits (a rolled-back removal must not have deleted anything outside the database):

    * active runs are cancelled first (live agents and their commands are stopped by the supervisor);
    * every profile the person owns is removed with everything inside it (projects, conversations, messages, runs, agents,
      steps, tool calls, events, sources, findings, memories, decisions, artifacts, knowledge, pack logs);
    * leftovers that point at the person directly (runs, conversations, artifacts) are removed too;
    * the host workspaces of those projects and conversations are queued in hostgc and deleted after the commit.
"""
from __future__ import annotations

import logging
from collections import Counter

from sqlalchemy import delete, select

from .models import (WkAgent, WkEvent, WkExecSession, WkInbox, WkPlanVersion, WkRun, WkRunCache, WkSource, WkStep, WkTask,
                     WkToolCall, WorkArtifact2, WorkChunk, WorkConversation, WorkDecision, WorkFinding, WorkMemory, WorkMessage,
                     WorkPackLog, WorkProfile, WorkProject, WorkSource)

log = logging.getLogger("semechka.work")

def _cancel_active(st, s, runs: list[WkRun]) -> None:
    """Cancel the runs that are still going. Rows are about to be removed, so this only has to stop live work."""
    from . import engine, events, runs as R
    from .journal import RUN_TERMINAL
    for run in runs:
        if run.status in RUN_TERMINAL:
            continue
        try:
            out = R.cancel_tree(st, s, run, reason="The account was removed.", by="system")
        except Exception:
            log.warning("work2: cancelling run %s during removal failed", run.id, exc_info=True)
            continue
        events.on_commit(st, s, lambda out=out: engine.after_api_cancel(st, out))


def _delete_runs(s, run_ids: list[str], n: Counter) -> None:
    if not run_ids:
        return
    agents = [a for (a,) in s.execute(select(WkAgent.id).where(WkAgent.run_id.in_(run_ids))).all()]
    if agents:
        n[WkStep.__tablename__] += s.execute(delete(WkStep).where(WkStep.agent_id.in_(agents))).rowcount or 0
    for model in (WkToolCall, WkInbox, WkEvent, WkRunCache, WkPlanVersion, WkAgent, WkTask, WkExecSession, WkSource):
        n[model.__tablename__] += s.execute(delete(model).where(model.run_id.in_(run_ids))).rowcount or 0
    n[WkRun.__tablename__] += s.execute(delete(WkRun).where(WkRun.id.in_(run_ids))).rowcount or 0


def _purge_profiles(st, s, profile_ids: list[str], n: Counter, blob_refs: list[str], scopes: list[str]) -> None:
    """Everything stored under these profiles. Blob deletions are only collected here (done after the commit)."""
    if not profile_ids:
        return
    run_ids = [r for (r,) in s.execute(select(WkRun.id).where(WkRun.profile_id.in_(profile_ids))).all()]
    _delete_runs(s, run_ids, n)
    blob_refs += [r for (r,) in s.execute(select(WorkSource.blob_ref).where(WorkSource.profile_id.in_(profile_ids))).all() if r]
    blob_refs += [r for (r,) in s.execute(select(WorkArtifact2.blob_ref).where(WorkArtifact2.profile_id.in_(profile_ids))).all() if r]
    convs = [c for (c,) in s.execute(select(WorkConversation.id).where(WorkConversation.profile_id.in_(profile_ids))).all()]
    if convs:
        n[WorkMessage.__tablename__] += s.execute(delete(WorkMessage).where(WorkMessage.conversation_id.in_(convs))).rowcount or 0
        n[WorkConversation.__tablename__] += s.execute(delete(WorkConversation).where(WorkConversation.id.in_(convs))).rowcount or 0
    for model in (WkSource, WorkPackLog, WorkChunk, WorkSource, WorkMemory, WorkDecision, WorkFinding, WorkArtifact2, WorkProject):
        n[model.__tablename__] += s.execute(delete(model).where(model.profile_id.in_(profile_ids))).rowcount or 0
    n[WorkProfile.__tablename__] += s.execute(delete(WorkProfile).where(WorkProfile.id.in_(profile_ids))).rowcount or 0
    scopes += [f"wp/{pid}" for pid in profile_ids]


def _workspaces(s, profile_ids: list[str], *, user_id: str | None = None, org_id: str | None = None) -> list[str]:
    ws = set()
    if profile_ids:
        ws |= {w for (w,) in s.execute(select(WorkProject.workspace_id).where(WorkProject.profile_id.in_(profile_ids))).all() if w}
        ws |= {w for (w,) in s.execute(select(WorkConversation.workspace_id).where(WorkConversation.profile_id.in_(profile_ids),
                                                                                   WorkConversation.project_id.is_(None))).all() if w}
    q = select(WorkConversation.workspace_id).where(WorkConversation.project_id.is_(None))
    if user_id:
        ws |= {w for (w,) in s.execute(q.where(WorkConversation.owner_user_id == user_id)).all() if w}
    if org_id:
        ws |= {w for (w,) in s.execute(q.where(WorkConversation.org_id == org_id)).all() if w}
    return sorted(ws)


def _finish(st, s, n: Counter, blob_refs: list[str], scopes: list[str], workspaces: list[str], profile_ids: list[str]) -> dict:
    from . import events, hostgc
    from .storage import StorageError, get_storage

    def after():
        store = get_storage(st)
        for ref in blob_refs:
            try:
                store.delete(ref)
            except StorageError:
                pass
            except Exception:
                log.warning("work2: removing a blob during account removal failed", exc_info=True)
        for sc in scopes:
            try:
                store.purge_scope(sc)
            except Exception:
                log.warning("work2: removing %s during account removal failed", sc, exc_info=True)
        try:
            from . import knowledge
            for pid in profile_ids:
                knowledge.invalidate(st, pid)
        except Exception:
            pass
        if workspaces:
            hostgc.enqueue(st, workspaces=workspaces)
            hostgc.schedule_drain(st)

    events.on_commit(st, s, after)
    s.flush()
    out = {k: v for k, v in n.items() if v}
    out["host_workspaces_queued"] = len(workspaces)
    return out


def purge_user(st, s, user_id: str) -> dict:
    """The person is being removed: their Work profiles and everything in them, and any run, conversation or artifact that
    still points at them."""
    n: Counter = Counter()
    blob_refs: list[str] = []
    scopes: list[str] = []
    runs = list(s.execute(select(WkRun).where(WkRun.user_id == user_id)).scalars())
    _cancel_active(st, s, runs)
    profile_ids = [p for (p,) in s.execute(select(WorkProfile.id).where(WorkProfile.owner_user_id == user_id)).all()]
    workspaces = _workspaces(s, profile_ids, user_id=user_id)
    _purge_profiles(st, s, profile_ids, n, blob_refs, scopes)
    _delete_runs(s, [r.id for r in runs if s.get(WkRun, r.id) is not None], n)
    convs = [c for (c,) in s.execute(select(WorkConversation.id).where(WorkConversation.owner_user_id == user_id)).all()]
    if convs:
        n[WorkMessage.__tablename__] += s.execute(delete(WorkMessage).where(WorkMessage.conversation_id.in_(convs))).rowcount or 0
        n[WorkConversation.__tablename__] += s.execute(delete(WorkConversation).where(WorkConversation.id.in_(convs))).rowcount or 0
    blob_refs += [r for (r,) in s.execute(select(WorkArtifact2.blob_ref).where(WorkArtifact2.owner_user_id == user_id)).all() if r]
    n[WorkArtifact2.__tablename__] += s.execute(delete(WorkArtifact2).where(WorkArtifact2.owner_user_id == user_id)).rowcount or 0
    n[WorkProject.__tablename__] += s.execute(delete(WorkProject).where(WorkProject.owner_user_id == user_id)).rowcount or 0
    return _finish(st, s, n, blob_refs, scopes, workspaces, profile_ids)


def purge_org(st, s, org_id: str) -> dict:
    """The organisation is being removed: every Work profile, run and conversation in it."""
    n: Counter = Counter()
    blob_refs: list[str] = []
    scopes: list[str] = []
    runs = list(s.execute(select(WkRun).where(WkRun.org_id == org_id)).scalars())
    _cancel_active(st, s, runs)
    profile_ids = [p for (p,) in s.execute(select(WorkProfile.id).where(WorkProfile.org_id == org_id)).all()]
    workspaces = _workspaces(s, profile_ids, org_id=org_id)
    _purge_profiles(st, s, profile_ids, n, blob_refs, scopes)
    _delete_runs(s, [r.id for r in runs if s.get(WkRun, r.id) is not None], n)
    convs = [c for (c,) in s.execute(select(WorkConversation.id).where(WorkConversation.org_id == org_id)).all()]
    if convs:
        n[WorkMessage.__tablename__] += s.execute(delete(WorkMessage).where(WorkMessage.conversation_id.in_(convs))).rowcount or 0
        n[WorkConversation.__tablename__] += s.execute(delete(WorkConversation).where(WorkConversation.id.in_(convs))).rowcount or 0
    blob_refs += [r for (r,) in s.execute(select(WorkArtifact2.blob_ref).where(WorkArtifact2.org_id == org_id)).all() if r]
    for model in (WorkArtifact2, WorkProject):
        n[model.__tablename__] += s.execute(delete(model).where(model.org_id == org_id)).rowcount or 0
    return _finish(st, s, n, blob_refs, scopes, workspaces, profile_ids)
