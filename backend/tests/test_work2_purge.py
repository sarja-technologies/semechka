"""Semechka Work 0.22: removing a person or an organisation removes their Work data, and the execution host's workspaces of
removed Work data are deleted after the commit (work/purge.py, work/hostgc.py). Real code; the execution host is a recording
double injected through st.__dict__["work2_exec"] (work/deps2.py)."""
import asyncio

from sqlalchemy import func, select

from semechka.work import hostgc
from semechka.work import models as M
from semechka.work import profiles as P
from semechka.work.contracts import ExecUnavailable
from semechka.work.execution import ExecRefused

from .conftest import make_user
from .test_work2_profiles import BASE, enable_work, mkprofile, mkproject, note, principal

PERSONAL = (M.WorkProfile, M.WorkProject, M.WorkSource, M.WorkChunk, M.WorkMemory, M.WorkDecision, M.WorkArtifact2,
            M.WorkConversation, M.WkRun, M.WkAgent)


class FakeHost:
    name = "aurora"
    capabilities = {"exec", "persistent"}

    def __init__(self, fail: dict | None = None):
        self.deleted, self.fail = [], dict(fail or {})

    async def delete_workspace(self, workspace_id: str, *, force: bool = False) -> None:
        assert force is True
        err = self.fail.get(workspace_id)
        if err is not None:
            raise err
        self.deleted.append(workspace_id)


def seed(st, api, name):
    """A profile with a project, knowledge, a memory, a decision, a project conversation, a standalone conversation, an
    artifact and a RUNNING run with one agent."""
    p = mkprofile(api, name)
    pj = mkproject(api, p["id"])
    api.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": f"{name} prefers metric units."})
    api.post(f"{BASE}/projects/{pj['id']}/decisions", json={"title": "Law", "decision": f"{name}: Delaware law."})
    note(api, f"projects/{pj['id']}", "Policy", f"{name} refund window is thirty days.")
    conv = api.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"]}).json()
    solo = api.post(f"{BASE}/conversations", json={"profile_id": p["id"]}).json()
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(api), p["id"], pj["id"])
        art = P.save_artifact(st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"],
                              run_id=None, conversation_id=conv["id"], title="Memo", kind="document", mime="text/plain",
                              data=f"{name} memo".encode())
        run = M.WkRun(org_id=sc.org_id, user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"], conversation_id=conv["id"],
                      status="running")
        s.add(run)
        s.flush()
        s.add(M.WkAgent(run_id=run.id, status="queued", role="lead"))
        ws = {"project": s.get(M.WorkProject, pj["id"]).workspace_id, "solo": s.get(M.WorkConversation, solo["id"]).workspace_id}
        ref = art.blob_ref
        s.commit()
    return {"profile": p["id"], "project": pj["id"], "artifact": art.id, "ref": ref, "ws": ws}


def counts(st, *, user_id=None, profile_id=None):
    with st.db.session() as s:
        out = {}
        for m in PERSONAL:
            q = select(func.count()).select_from(m)
            if profile_id and m is M.WorkProfile:
                q = q.where(m.id == profile_id)
            elif profile_id and hasattr(m, "profile_id"):
                q = q.where(m.profile_id == profile_id)
            elif m is M.WkAgent and profile_id:
                q = q.where(m.run_id.in_(select(M.WkRun.id).where(M.WkRun.profile_id == profile_id)))
            elif user_id and hasattr(m, "owner_user_id"):
                q = q.where(m.owner_user_id == user_id)
            out[m.__tablename__] = s.execute(q).scalar()
        return out


def test_deleting_a_person_removes_their_work_data_and_queues_their_host_workspaces(owner, app, st):
    enable_work(owner)
    bob = make_user(owner, app, "bob-purge@example.test", role="platform_admin")
    mine = seed(st, owner, "Owner")
    his = seed(st, bob, "Bob")
    before_mine = counts(st, profile_id=mine["profile"])
    assert all(v > 0 for k, v in counts(st, profile_id=his["profile"]).items() if k not in ("wp_chunks",))
    store = __import__("semechka.work.storage", fromlist=["get_storage"]).get_storage(st)
    assert store.exists(his["ref"])

    r = owner.delete(f"/api/admin/users/{bob.user_id}")
    assert r.status_code == 200, r.text

    left = counts(st, profile_id=his["profile"])
    assert all(v == 0 for v in left.values()), left
    with st.db.session() as s:
        assert s.execute(select(func.count()).select_from(M.WkRun).where(M.WkRun.user_id == bob.user_id)).scalar() == 0
        assert s.execute(select(func.count()).select_from(M.WorkConversation)
                         .where(M.WorkConversation.owner_user_id == bob.user_id)).scalar() == 0
    assert not store.exists(his["ref"])                                   # blob removed after the commit
    assert counts(st, profile_id=mine["profile"]) == before_mine          # the owner's own Work data is untouched
    assert store.exists(mine["ref"])
    q = hostgc.pending(st)
    assert set(his["ws"].values()) <= set(q) and not (set(mine["ws"].values()) & set(q))

    # the queue drains through the execution backend; a host that no longer knows a workspace counts as done
    host = FakeHost(fail={his["ws"]["solo"]: ExecRefused("gone", code="not_found", status=404)})
    st.__dict__["work2_exec"] = host
    try:
        res = asyncio.run(hostgc.drain(st))
    finally:
        del st.__dict__["work2_exec"]
    assert res["left"] == 0 and his["ws"]["project"] in host.deleted
    assert hostgc.pending(st) == []


def test_host_trouble_keeps_the_entry_for_the_next_drain(st):
    hostgc.enqueue(st, workspaces=["ws_keepme", "ws_okay"])
    host = FakeHost(fail={"ws_keepme": ExecUnavailable("The execution host is not reachable.")})
    st.__dict__["work2_exec"] = host
    try:
        res = asyncio.run(hostgc.drain(st))
    finally:
        del st.__dict__["work2_exec"]
    assert res == {"deleted": 1, "left": 1}
    d = hostgc._load(st)["workspaces"]
    assert list(d) == ["ws_keepme"] and d["ws_keepme"]["attempts"] == 1 and "not reachable" in d["ws_keepme"]["last_error"]
    assert (hostgc._path(st).stat().st_mode & 0o777) == 0o600


def test_purging_a_project_queues_only_that_projects_workspace(owner, st):
    enable_work(owner)
    mine = seed(st, owner, "Solo")
    with st.db.session(write=True) as s:                                  # the seeded run is RUNNING: finish it first
        for run in s.execute(select(M.WkRun).where(M.WkRun.profile_id == mine["profile"])).scalars():
            run.status = "succeeded"
        s.commit()
    r = owner.delete(f"{BASE}/projects/{mine['project']}?purge=1")
    assert r.status_code == 200, r.text
    q = hostgc.pending(st)
    assert mine["ws"]["project"] in q and mine["ws"]["solo"] not in q


def test_removing_an_organisation_removes_its_work_data(owner, app, st):
    from semechka import tenant_ops_svc
    from semechka.models_tenancy import Org
    enable_work(owner)
    mine = seed(st, owner, "OrgWide")
    with st.db.session(write=True) as s:
        org_id = s.get(M.WorkProfile, mine["profile"]).org_id
        tenant_ops_svc.purge_org(st, s, s.get(Org, org_id))
        s.commit()
    assert all(v == 0 for v in counts(st, profile_id=mine["profile"]).values())
    assert mine["ws"]["project"] in hostgc.pending(st)
