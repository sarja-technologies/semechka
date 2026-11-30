"""Semechka Work 0.22 part 1: storage provider, profiles, projects, memories, decisions, artifacts, conversations, knowledge
upload, isolation between people and between profiles, purge. Real code throughout; the only double is the embedding endpoint
(tests/fake_embed.py), which stands in for the router and tests our plumbing, not embedding quality."""
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from semechka.work import knowledge as K
from semechka.work import profiles as P
from semechka.work.gate import WorkError
from semechka.work.models import (WkRun, WorkArtifact2, WorkChunk, WorkConversation, WorkMemory, WorkPackLog, WorkProfile, WorkSource)
from semechka.work.storage import LocalStorage, StorageError, get_storage

from . import fake_embed
from .conftest import Server, _free_port, make_user

BASE = "/api/work/v2"


def enable_work(owner):
    for k in ("modes.work.enabled", "work2.enabled"):
        r = owner.put(f"/api/admin/settings/{k}", json={"value": True})
        assert r.status_code == 200, r.text


@pytest.fixture
def w(owner):
    enable_work(owner)
    return owner


@pytest.fixture
def bob(w, app):
    return make_user(w, app, "bob@example.test", role="platform_admin")


def uid_of(api):
    return api.get("/api/me").json()["user"]["id"]


def principal(api):
    return SimpleNamespace(user_id=uid_of(api))


def mkprofile(api, name="Legal", **kw):
    r = api.post(f"{BASE}/profiles", json={"name": name, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def mkproject(api, pid, name="Merger", **kw):
    r = api.post(f"{BASE}/profiles/{pid}/projects", json={"name": name, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def note(api, where, title, text):
    r = api.post(f"{BASE}/{where}/knowledge", json={"title": title, "text": text})
    assert r.status_code == 200, r.text
    return r.json()


# ---- storage provider ----------------------------------------------------------------------------------------------------------
def test_storage_roundtrip_fanout_and_scope_binding(st, tmp_path):
    s1 = LocalStorage(tmp_path / "blobs", st.vault)
    ref = s1.put("wp/wp_aaa/sources/x1", b"hello blob")
    assert s1.put("wp/wp_aaa/sources/x1", b"hello blob") == ref          # idempotent
    assert s1.put("wp/wp_aaa/sources/x2", b"hello blob") != ref          # a second key never shares the blob
    kind, scope, addr = ref.split("/")
    path = tmp_path / "blobs" / kind / scope / addr[:2] / addr[2:4] / addr  # two-level fan-out, no names, no provider in the ref
    assert path.is_file() and b"hello blob" not in path.read_bytes()      # ciphertext only
    assert s1.get(ref) == b"hello blob" and s1.exists(ref) and s1.stat(ref).size == len(b"hello blob")
    # the same bytes moved under another profile's path cannot be opened: the purpose is part of the key
    other = tmp_path / "blobs" / "wp" / "wp_bbb" / addr[:2] / addr[2:4]
    other.mkdir(parents=True)
    (other / addr).write_bytes(path.read_bytes())
    with pytest.raises(StorageError) as e:
        s1.get(f"wp/wp_bbb/{addr}")
    assert e.value.code == "corrupt"
    s1.delete(ref)
    s1.delete(ref)
    assert not s1.exists(ref) and s1.stat(ref) is None
    with pytest.raises(StorageError):
        s1.get(ref)
    for bad in ("wp/../etc/x", "wp/wp_a", "zz/wp_a/sources/x", "wp/wp_a/s/../x"):
        with pytest.raises(StorageError):
            s1.put(bad, b"x")
    with pytest.raises(StorageError):
        s1.get("wp/wp_aaa/../../../etc/passwd")
    s1.put("wp/wp_ccc/artifacts/a", b"1")
    s1.put("wp/wp_ccc/artifacts/b", b"2")
    assert s1.purge_scope("wp/wp_ccc") == 2 and s1.purge_scope("wp/wp_ccc") == 0


def test_backup_covers_work_trees():
    from semechka import cli
    assert "work2" in cli.BACKUP_DIRS and "work_artifacts" in cli.BACKUP_DIRS


# ---- gate and profiles ---------------------------------------------------------------------------------------------------------
def test_gate_and_anonymous(owner, app):
    from .conftest import Api
    assert Api(app).get(f"{BASE}/profiles").status_code == 401
    assert owner.get(f"{BASE}/profiles").status_code == 403       # work2.enabled is off until an administrator turns it on
    enable_work(owner)
    assert owner.get(f"{BASE}/profiles").json() == []              # no seed data


def test_profile_crud_encrypted_and_archive(w, st, cfg):
    p = mkprofile(w, "Legal", instructions="Always answer in the style of zebra-secret-instruction.", identity="Counsel to Acme",
                  permission_mode="auto", model_prefs={"orchestrator": "m_1"})
    assert p["instructions"].startswith("Always") and p["permission_mode"] == "auto" and p["counts"]["projects"] == 0
    assert mkprofile_dup(w).status_code == 409
    got = w.get(f"{BASE}/profiles/{p['id']}").json()
    assert got["identity"] == "Counsel to Acme" and got["model_prefs"] == {"orchestrator": "m_1"}
    r = w.patch(f"{BASE}/profiles/{p['id']}", json={"description": "contracts", "instructions": "Be brief.", "permission_mode": "ask"})
    assert r.json()["instructions"] == "Be brief." and r.json()["permission_mode"] == "ask" and r.json()["description"] == "contracts"
    assert w.patch(f"{BASE}/profiles/{p['id']}", json={"permission_mode": "root"}).status_code == 422
    # encrypted at rest: no plaintext in the database file
    con = sqlite3.connect(cfg.data_dir / "semechka.db")
    raw = " ".join(str(x) for row in con.execute("select identity_enc, instructions_enc, background_enc from wp_profiles") for x in row)
    con.close()
    assert "zebra-secret" not in raw and "Counsel" not in raw and "Be brief" not in raw
    assert [x["id"] for x in w.get(f"{BASE}/profiles").json()] == [p["id"]]
    d = w.delete(f"{BASE}/profiles/{p['id']}").json()                # delete = archive
    assert d["archived"] is True
    assert w.get(f"{BASE}/profiles").json() == [] and len(w.get(f"{BASE}/profiles?archived=1").json()) == 1
    assert w.get(f"{BASE}/profiles/{p['id']}").json()["archived"] is True
    assert w.post(f"{BASE}/conversations", json={"profile_id": p["id"]}).status_code == 404   # archived profiles take no new work
    assert w.patch(f"{BASE}/profiles/{p['id']}", json={"archived": False}).json()["archived"] is False


def mkprofile_dup(api):
    return api.post(f"{BASE}/profiles", json={"name": "legal"})


def test_profile_limit(w, st):
    with st.db.session(write=True) as s:
        st.settings.set(s, "test", "work2.profiles.max_per_user", 2)
    mkprofile(w, "A")
    mkprofile(w, "B")
    r = w.post(f"{BASE}/profiles", json={"name": "C"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "limit"


# ---- isolation between people ----------------------------------------------------------------------------------------------------
def test_another_person_gets_404_everywhere(w, bob, st):
    p = mkprofile(w, "Private", instructions="mine")
    pj = mkproject(w, p["id"])
    mem = w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "I prefer metric units."}).json()
    dec = w.post(f"{BASE}/projects/{pj['id']}/decisions", json={"title": "Use Delaware law", "decision": "Contract governed by Delaware."}).json()
    src = note(w, f"profiles/{p['id']}", "Policy", "The refund window is thirty days.")
    conv = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"]}).json()
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"], pj["id"])
        art = P.save_artifact(st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"], run_id=None,
                              conversation_id=conv["id"], title="Memo", kind="document", mime="text/plain", data=b"memo body")
        aid = art.id
    paths = [("GET", f"/profiles/{p['id']}"), ("PATCH", f"/profiles/{p['id']}"), ("DELETE", f"/profiles/{p['id']}"),
             ("GET", f"/profiles/{p['id']}/knowledge"), ("POST", f"/profiles/{p['id']}/knowledge"),
             ("GET", f"/profiles/{p['id']}/memories"), ("POST", f"/profiles/{p['id']}/memories"),
             ("GET", f"/profiles/{p['id']}/projects"), ("POST", f"/profiles/{p['id']}/projects"),
             ("GET", f"/projects/{pj['id']}"), ("PATCH", f"/projects/{pj['id']}"), ("DELETE", f"/projects/{pj['id']}"),
             ("GET", f"/projects/{pj['id']}/knowledge"), ("GET", f"/projects/{pj['id']}/search?q=refund"),
             ("GET", f"/projects/{pj['id']}/decisions"), ("GET", f"/projects/{pj['id']}/findings"),
             ("GET", f"/projects/{pj['id']}/artifacts"), ("GET", f"/projects/{pj['id']}/sources"),
             ("PATCH", f"/memories/{mem['id']}"), ("DELETE", f"/memories/{mem['id']}"),
             ("PATCH", f"/decisions/{dec['id']}"), ("DELETE", f"/decisions/{dec['id']}"),
             ("DELETE", f"/knowledge/{src['id']}"), ("POST", f"/knowledge/{src['id']}/reindex"),
             ("GET", f"/artifacts/{aid}"), ("GET", f"/artifacts/{aid}/content"), ("GET", f"/artifacts/{aid}/preview"),
             ("DELETE", f"/artifacts/{aid}"),
             ("GET", f"/conversations/{conv['id']}"), ("PATCH", f"/conversations/{conv['id']}"),
             ("DELETE", f"/conversations/{conv['id']}"), ("GET", f"/conversations/{conv['id']}/messages")]
    for method, path in paths:
        r = bob.req(method, BASE + path, json={"name": "x", "text": "x", "title": "x", "decision": "x"} if method in ("POST", "PATCH") else None)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    assert bob.get(f"{BASE}/profiles").json() == [] and bob.get(f"{BASE}/conversations").json() == []
    assert bob.post(f"{BASE}/conversations", json={"profile_id": p["id"]}).status_code == 404
    assert bob.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "x"}).status_code == 404
    # nothing of Bob's attempts changed anything
    assert w.get(f"{BASE}/profiles/{p['id']}").json()["instructions"] == "mine"
    assert len(w.get(f"{BASE}/profiles/{p['id']}/memories").json()) == 1


def test_same_person_two_profiles_are_cryptographically_apart(w, st):
    a, b = mkprofile(w, "A", instructions="alpha secret instructions"), mkprofile(w, "B")
    with st.db.session() as s:
        ra = s.get(WorkProfile, a["id"])
        with pytest.raises(Exception):
            P.dec_profile(st, b["id"], ra.instructions_enc)         # wrong vault purpose: AES-GCM authentication fails
        assert P.dec_profile(st, a["id"], ra.instructions_enc) == "alpha secret instructions"


# ---- projects ----------------------------------------------------------------------------------------------------------------
def test_projects_crud_workspace_and_names(w):
    p = mkprofile(w)
    pj = mkproject(w, p["id"], brief="Acquire Foo Ltd.", objectives="Close by Q3", instructions="Cite clauses.")
    assert pj["workspace_id"].startswith("ws_") and pj["brief"] == "Acquire Foo Ltd." and pj["permission_mode"] is None
    assert w.post(f"{BASE}/profiles/{p['id']}/projects", json={"name": "merger"}).status_code == 409
    r = w.patch(f"{BASE}/projects/{pj['id']}", json={"permission_mode": "auto", "brief": "Updated"})
    assert r.json()["permission_mode"] == "auto" and r.json()["brief"] == "Updated"
    assert w.patch(f"{BASE}/projects/{pj['id']}", json={"permission_mode": None}).json()["permission_mode"] is None
    assert [x["id"] for x in w.get(f"{BASE}/profiles/{p['id']}/projects").json()] == [pj["id"]]
    assert w.delete(f"{BASE}/projects/{pj['id']}").json()["archived"] is True
    assert w.get(f"{BASE}/profiles/{p['id']}/projects").json() == []
    assert len(w.get(f"{BASE}/profiles/{p['id']}/projects?archived=1").json()) == 1


# ---- memories ----------------------------------------------------------------------------------------------------------------
def test_memories_review_flow_and_guards(w, st):
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    m = w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "I prefer metric units.", "kind": "preference", "pinned": True}).json()
    assert m["status"] == "active" and m["pinned"] and m["provenance"]["by"] == "user"
    assert w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "i prefer  metric units"}).status_code == 409    # duplicate
    r = w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "my api_key is sk-abcdefghijklmnopqrstuv"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "secret"
    r = w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "Deal closes in Q3", "scope": "project", "project_id": pj["id"]})
    assert r.json()["scope"] == "project" and r.json()["project_id"] == pj["id"]
    assert w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "x y z", "scope": "project"}).status_code == 422
    with st.db.session(write=True) as s:                              # an agent proposal
        pm = P.propose_memory(st, s, profile_id=p["id"], project_id=None, scope="profile", kind="fact", text="Works at Acme Corp",
                              provenance={"run_id": "wr_1", "by": "agent"})
        assert P.propose_memory(st, s, profile_id=p["id"], project_id=None, scope="profile", kind="fact", text="works at acme corp.",
                                provenance={}).id == pm.id           # dedup
        pid_ = pm.id
    assert [x["status"] for x in w.get(f"{BASE}/profiles/{p['id']}/memories?status=proposed").json()] == ["proposed"]
    assert w.patch(f"{BASE}/memories/{pid_}", json={"status": "active", "text": "Works at Acme Corp (legal dept)"}).json()["status"] == "active"
    assert w.patch(f"{BASE}/memories/{pid_}", json={"status": "bogus"}).status_code == 422
    assert w.patch(f"{BASE}/memories/{pid_}", json={"status": "rejected"}).json()["status"] == "rejected"
    with st.db.session(write=True) as s:                              # a rejected suggestion is not proposed again
        again = P.propose_memory(st, s, profile_id=p["id"], project_id=None, scope="profile", kind="fact", text="Works at Acme Corp (legal dept)",
                                 provenance={})
        assert again.id == pid_ and again.status == "rejected"
    assert len(w.get(f"{BASE}/profiles/{p['id']}/memories?project_id={pj['id']}").json()) == 3
    assert w.delete(f"{BASE}/memories/{pid_}").json()["deleted"]
    assert len(w.get(f"{BASE}/profiles/{p['id']}/memories").json()) == 2


# ---- decisions and findings --------------------------------------------------------------------------------------------------
def test_decisions_and_findings(w, st):
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    d1 = w.post(f"{BASE}/projects/{pj['id']}/decisions", json={"title": "Law", "decision": "Delaware", "rationale": "Counterparty is there"}).json()
    d2 = w.post(f"{BASE}/projects/{pj['id']}/decisions", json={"title": "Law v2", "decision": "New York", "supersedes": d1["id"]}).json()
    by = {d["id"]: d for d in w.get(f"{BASE}/projects/{pj['id']}/decisions").json()}
    assert by[d1["id"]]["status"] == "superseded" and by[d2["id"]]["supersedes"] == d1["id"] and by[d2["id"]]["status"] == "active"
    assert [d["id"] for d in w.get(f"{BASE}/projects/{pj['id']}/decisions?status=active").json()] == [d2["id"]]
    assert w.patch(f"{BASE}/decisions/{d2['id']}", json={"rationale": "Better case law"}).json()["rationale"] == "Better case law"
    with st.db.session(write=True) as s:
        pr = P.propose_decision(st, s, profile_id=p["id"], project_id=pj["id"], title="Venue", decision="London arbitration", provenance={"run_id": "wr_9"})
        assert pr.status == "proposed"
        assert P.propose_decision(st, s, profile_id=p["id"], project_id=pj["id"], title="Venue", decision="London arbitration.").id == pr.id
        f = P.add_finding(st, s, profile_id=p["id"], project_id=pj["id"], run_id="wr_9", claim="The statute was amended in 2021.",
                          status="verified", confidence=0.9, source_ids=["wks_1"], notes="two sources")
        with pytest.raises(WorkError):
            P.add_finding(st, s, profile_id=p["id"], project_id=pj["id"], run_id=None, claim="x", status="maybe", confidence=0.5, source_ids=[])
        with pytest.raises(WorkError):                                # a project of another profile is refused
            P.add_finding(st, s, profile_id=p["id"], project_id="wpj_nope", run_id=None, claim="x", status="open", confidence=0, source_ids=[])
        fid = f.id
    got = w.get(f"{BASE}/projects/{pj['id']}/findings").json()
    assert got[0]["id"] == fid and got[0]["claim"].startswith("The statute") and got[0]["source_ids"] == ["wks_1"] and got[0]["status"] == "verified"
    assert w.delete(f"{BASE}/decisions/{d1['id']}").json()["deleted"]


# ---- artifacts ---------------------------------------------------------------------------------------------------------------
def save(st, api, p, pj, **kw):
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(api), p["id"], pj["id"] if pj else None)
        a = P.save_artifact(st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"] if pj else None,
                            run_id=None, conversation_id=None, **kw)
        return a.id


def test_artifact_save_download_and_preview_headers(w, st, cfg):
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    html = b"<html><body><h1>Report</h1><script>alert(1)</script></body></html>"
    a_html = save(st, w, p, pj, title="Report", kind="html", mime="text/html", data=html)
    a_doc = save(st, w, p, pj, title="Notes", kind="document", mime="text/html", data=html)
    a_md = save(st, w, p, pj, title="Plan", kind="report", mime="text/markdown", data=b"# Plan\nstep one")
    a_png = save(st, w, p, pj, title="Chart", kind="chart", mime="image/png", data=b"\x89PNG\r\n\x1a\nfake")
    a_bin = save(st, w, p, pj, title="Model", kind="other", mime="application/x-custom", data=b"\x00\x01\x02")
    meta = w.get(f"{BASE}/artifacts/{a_html}").json()
    assert meta["size"] == len(html) and len(meta["sha256"]) == 64 and "blob_ref" not in meta
    assert {x["id"] for x in w.get(f"{BASE}/projects/{pj['id']}/artifacts").json()} == {a_html, a_doc, a_md, a_png, a_bin}
    r = w.get(f"{BASE}/artifacts/{a_html}/content")                        # download: attachment, never rendered
    assert r.content == html and r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]
    r = w.get(f"{BASE}/artifacts/{a_html}/preview")                        # html preview: sandboxed, no script allowed
    csp = r.headers["content-security-policy"]
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and csp.startswith("sandbox;")
    assert "script-src" not in csp and "allow-scripts" not in csp and "default-src 'none'" in csp and r.headers["x-frame-options"] == "SAMEORIGIN"
    r = w.get(f"{BASE}/artifacts/{a_html}/preview?interactive=1")          # kind html + interactive: scripts, but no same-origin, no network
    csp = r.headers["content-security-policy"]
    assert "allow-scripts" in csp and "allow-same-origin" not in csp and "connect-src 'none'" in csp
    csp = w.get(f"{BASE}/artifacts/{a_doc}/preview?interactive=1").headers["content-security-policy"]   # not kind html: still no scripts
    assert "allow-scripts" not in csp
    r = w.get(f"{BASE}/artifacts/{a_md}/preview")
    assert r.headers["content-type"].startswith("text/plain") and r.text.startswith("# Plan")
    assert w.get(f"{BASE}/artifacts/{a_png}/preview").headers["content-type"] == "image/png"
    assert w.get(f"{BASE}/artifacts/{a_bin}/preview").status_code == 415
    assert w.get(f"{BASE}/artifacts/{a_bin}/content").content == b"\x00\x01\x02"
    # bytes are encrypted at rest under work2/blobs
    blobs = [f for f in (cfg.data_dir / "work2" / "blobs").rglob("*") if f.is_file()]
    assert len(blobs) == 5 and all(b"Report" not in f.read_bytes() and b"step one" not in f.read_bytes() for f in blobs)
    assert w.delete(f"{BASE}/artifacts/{a_bin}").json()["deleted"]
    assert len([f for f in (cfg.data_dir / "work2" / "blobs").rglob("*") if f.is_file()]) == 4
    # service guards: a profile that is not the owner's, and a project of another profile
    other = mkprofile(w, "Other")
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"])
        with pytest.raises(WorkError):
            P.save_artifact(st, s, org_id=sc.org_id, owner_user_id="u_someone_else", profile_id=p["id"], project_id=None, run_id=None,
                            conversation_id=None, title="x", kind="other", mime="text/plain", data=b"x")
        with pytest.raises(WorkError):
            P.save_artifact(st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=other["id"], project_id=pj["id"], run_id=None,
                            conversation_id=None, title="x", kind="other", mime="text/plain", data=b"x")


# ---- conversations -------------------------------------------------------------------------------------------------------------
def test_conversations_and_messages(w, st):
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    c1 = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"]}).json()
    c2 = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "title": "Loose chat"}).json()
    assert c1["workspace_id"].startswith("ws_") and c1["workspace_id"] != c2["workspace_id"] and c2["title"] == "Loose chat"
    assert {c["id"] for c in w.get(f"{BASE}/conversations?profile_id={p['id']}").json()} == {c1["id"], c2["id"]}
    assert [c["id"] for c in w.get(f"{BASE}/conversations?standalone=1").json()] == [c2["id"]]
    assert [c["id"] for c in w.get(f"{BASE}/conversations?project_id={pj['id']}").json()] == [c1["id"]]
    assert w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": "wpj_missing"}).status_code == 404
    with st.db.session(write=True) as s:
        conv = P.get_conversation(st, s, principal(w), c1["id"])
        m1 = P.append_message(st, s, conv, role="user", text="Hello, summarise the contract", client_msg_id="c-1")
        again = P.append_message(st, s, conv, role="user", text="Hello, summarise the contract", client_msg_id="c-1")
        assert again.id == m1.id                                      # a retried send does not duplicate
        P.append_message(st, s, conv, role="assistant", text="Here is the summary [1]", run_id="wr_7",
                         citations=[{"n": 1, "source_id": "wks_1"}])
        with pytest.raises(WorkError):
            P.append_message(st, s, conv, role="tool", text="x")
        assert [m["role"] for m in P.list_messages(st, s, conv, limit=1)] == ["assistant"]
    msgs = w.get(f"{BASE}/conversations/{c1['id']}/messages").json()
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["citations"] == [{"n": 1, "source_id": "wks_1"}]
    assert msgs[0]["text"] == "Hello, summarise the contract" and msgs[1]["run_id"] == "wr_7"
    assert w.get(f"{BASE}/conversations/{c1['id']}").json()["title"].startswith("Hello, summarise")   # title from the first message
    r = w.patch(f"{BASE}/conversations/{c1['id']}", json={"title": "Contract chat", "permission_mode": "auto", "model_overrides": {"orchestrator": "m_2"}})
    assert r.json()["title"] == "Contract chat" and r.json()["permission_mode"] == "auto"
    with st.db.session() as s:                                       # messages are sealed with the org purpose, not stored in clear
        raw = " ".join(m.content_enc for m in s.execute(select(__import__("semechka.work.models", fromlist=["WorkMessage"]).WorkMessage)).scalars())
        assert "summarise the contract" not in raw
    assert w.delete(f"{BASE}/conversations/{c1['id']}").json()["deleted"]
    assert w.get(f"{BASE}/conversations/{c1['id']}").status_code == 404
    assert w.get(f"{BASE}/conversations/{c1['id']}/messages").status_code == 404


def test_conversation_with_active_run_cannot_be_deleted(w, st):
    p = mkprofile(w)
    c = w.post(f"{BASE}/conversations", json={"profile_id": p["id"]}).json()
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"])
        s.add(WkRun(org_id=sc.org_id, user_id=sc.user_id, profile_id=p["id"], conversation_id=c["id"], status="running"))
    r = w.delete(f"{BASE}/conversations/{c['id']}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "busy"


# ---- knowledge upload -----------------------------------------------------------------------------------------------------------
def test_knowledge_upload_note_html_and_errors(w, st):
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    n = note(w, f"profiles/{p['id']}", "Refunds", "Refunds are accepted within thirty days of purchase.")
    assert n["status"] == "indexed" and n["passages"] == 1 and n["embedded"] == 0 and n["notes"]      # honest: not embedded
    assert note.__name__ and w.post(f"{BASE}/profiles/{p['id']}/knowledge", json={"title": "Refunds", "text": "Refunds are accepted within thirty days of purchase."}).status_code == 409
    md = b"# Warranty\n\nThe warranty lasts two years.\n\n## Exclusions\n\nWater damage is excluded.\n"
    r = w.post(f"{BASE}/projects/{pj['id']}/knowledge", files={"file": ("warranty.md", md, "text/markdown")}, data={"title": "Warranty terms"})
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Warranty terms" and r.json()["project_id"] == pj["id"]
    html = b"<html><head><title>FAQ</title><style>p{}</style></head><body><h1>Shipping</h1><p>We ship on Mondays.</p><script>bad()</script></body></html>"
    r = w.post(f"{BASE}/profiles/{p['id']}/knowledge", files={"file": ("faq.html", html, "text/html")})
    assert r.status_code == 200
    with st.db.session() as s:
        scope = P.for_user(st, s, principal(w), p["id"])
        res = K.search(st, s, scope, "ship Mondays", use_embeddings=False)
        assert res.hits and "bad()" not in res.hits[0].text and "Mondays" in res.hits[0].text and not res.semantic
    assert w.post(f"{BASE}/profiles/{p['id']}/knowledge", files={"file": ("pic.png", b"\x89PNG\r\n\x1a\n....", "image/png")}).status_code == 422
    assert w.post(f"{BASE}/profiles/{p['id']}/knowledge", files={"file": ("bad.exe", b"MZ\x90\x00PE\x00\x00", "application/octet-stream")}).status_code == 422
    assert w.post(f"{BASE}/profiles/{p['id']}/knowledge", json={"title": "", "text": "x"}).status_code == 422
    assert w.post(f"{BASE}/profiles/{p['id']}/knowledge", files={"file": ("empty.txt", b"", "text/plain")}).status_code == 422
    names = {x["title"] for x in w.get(f"{BASE}/profiles/{p['id']}/knowledge").json()}
    assert names == {"Refunds", "faq.html"}                           # project knowledge is listed under its project only
    assert [x["title"] for x in w.get(f"{BASE}/projects/{pj['id']}/knowledge").json()] == ["Warranty terms"]
    sid = w.get(f"{BASE}/profiles/{p['id']}/knowledge").json()[0]["id"]
    assert w.delete(f"{BASE}/knowledge/{sid}").json()["deleted"]
    with st.db.session() as s:
        assert s.execute(select(func.count()).select_from(WorkChunk).where(WorkChunk.source_id == sid)).scalar() == 0
    limit = w.post(f"{BASE}/profiles/{p['id']}/knowledge", json={"title": "Big", "text": "word " * 100})
    assert limit.status_code == 200


# ---- embeddings available: upload embeds, reindex repairs -----------------------------------------------------------------------
@pytest.fixture(scope="module")
def embed_url():
    srv = Server(fake_embed.app, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}"
    srv.stop()


def set_embeddings(st, url):
    fake_embed.STATE.update(down=False, calls=0)
    with st.db.session(write=True) as s:
        st.settings.set(s, "test", "embeddings.url", url)
        st.settings.set(s, "test", "embeddings.model", "fake-embed-1")
        st.settings.set(s, "test", "embeddings.min_score", 0.5)
    st.health_cache.clear()


def test_reindex_embeds_after_the_service_comes_back(w, st, embed_url):
    p = mkprofile(w)
    set_embeddings(st, embed_url)
    fake_embed.STATE["down"] = True
    st.health_cache.clear()
    n = note(w, f"profiles/{p['id']}", "Travel", "Taxi rides over fifty dollars need director approval.")
    assert n["embedded"] == 0 and any("keyword" in x for x in n["notes"])
    fake_embed.STATE["down"] = False
    st.health_cache.clear()
    r = w.post(f"{BASE}/knowledge/{n['id']}/reindex")
    assert r.status_code == 200 and r.json()["embedded"] == r.json()["passages"] == 1 and r.json()["notes"] == []
    with st.db.session() as s:
        scope = P.for_user(st, s, principal(w), p["id"])
        res = K.search(st, s, scope, "cab permission")             # no shared word: found by meaning
        assert res.semantic and res.hits and res.hits[0].source_title == "Travel" and res.hits[0].mode == "semantic"


# ---- purge -----------------------------------------------------------------------------------------------------------------------
def test_purge_profile_removes_rows_blobs_and_index(w, st, cfg):
    keep = mkprofile(w, "Keeper")
    note(w, f"profiles/{keep['id']}", "Keep me", "Unrelated keeper knowledge about gardening.")
    p = mkprofile(w, "Doomed", instructions="doomed")
    pj = mkproject(w, p["id"])
    note(w, f"profiles/{p['id']}", "Doc", "The vault combination is stored in the safe room.")
    w.post(f"{BASE}/profiles/{p['id']}/memories", json={"text": "Doomed memory"})
    w.post(f"{BASE}/projects/{pj['id']}/decisions", json={"title": "D", "decision": "dd"})
    c = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"]}).json()
    save(st, w, p, pj, title="Out", kind="report", mime="text/plain", data=b"deliverable")
    with st.db.session(write=True) as s:
        P.append_message(st, s, P.get_conversation(st, s, principal(w), c["id"]), role="user", text="hi")
        scope = P.for_user(st, s, principal(w), p["id"])
        assert K.search(st, s, scope, "vault combination", use_embeddings=False).hits                      # index is warm
        s.add(WkRun(org_id=scope.org_id, user_id=scope.user_id, profile_id=p["id"], conversation_id=c["id"], status="running", id="wr_busy"))
    r = w.delete(f"{BASE}/profiles/{p['id']}?purge=1")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "busy"        # never while a run is active
    with st.db.session(write=True) as s:
        s.get(WkRun, "wr_busy").status = "succeeded"
    r = w.delete(f"{BASE}/profiles/{p['id']}?purge=1")
    assert r.status_code == 200 and r.json()["purged"]
    assert w.get(f"{BASE}/profiles/{p['id']}").status_code == 404
    with st.db.session() as s:
        for model in (WorkChunk, WorkSource, WorkMemory, WorkArtifact2, WorkConversation, WkRun):
            assert s.execute(select(func.count()).select_from(model).where(model.profile_id == p["id"])).scalar() == 0, model
        assert s.execute(select(func.count()).select_from(WorkChunk).where(WorkChunk.profile_id == keep["id"])).scalar() == 1
    assert not (cfg.data_dir / "work2" / "blobs" / "wp" / p["id"]).exists()
    assert (cfg.data_dir / "work2" / "blobs" / "wp" / keep["id"]).exists()
    assert p["id"] not in K.cache_for(st).items


def test_purge_project_keeps_the_profile(w, st):
    p = mkprofile(w)
    a, b = mkproject(w, p["id"], "A"), mkproject(w, p["id"], "B")
    note(w, f"projects/{a['id']}", "A doc", "Alpha project knowledge unique zebra.")
    note(w, f"projects/{b['id']}", "B doc", "Beta project knowledge unique giraffe.")
    note(w, f"profiles/{p['id']}", "Shared", "Shared profile knowledge.")
    assert w.delete(f"{BASE}/projects/{a['id']}?purge=1").json()["purged"]
    assert w.get(f"{BASE}/projects/{a['id']}").status_code == 404
    assert [x["title"] for x in w.get(f"{BASE}/projects/{b['id']}/knowledge").json()] == ["B doc"]
    assert [x["title"] for x in w.get(f"{BASE}/profiles/{p['id']}/knowledge").json()] == ["Shared"]


def test_settings_registered(st):
    from semechka.settings_reg import BY_ID
    for k in ("work2.profiles.max_per_user", "work2.knowledge.max_source_mb", "work2.knowledge.max_chunks_per_profile", "work2.memory.max_items"):
        assert k in BY_ID


def test_auto_model_is_read_only_and_only_for_the_owner(w, bob):
    """GET /models/auto: the automatic pick (id/label, or null when no model is usable here) and the setting a run uses, which
    with no choice anywhere is that same automatic pick. Another person's profile, a missing one and a project of another
    profile answer 404. (The order itself is tested in test_work2_settings.py against the fake router.)"""
    p = mkprofile(w, "Auto")
    r = w.get(f"{BASE}/models/auto", params={"profile_id": p["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    auto = None if body["id"] is None else {"id": body["id"], "label": body["label"]}
    for k in ("setting", "inherited"):
        assert (body[k]["model"] or {}).get("id") == (auto or {}).get("id") and body[k]["from"] == "automatic" and body[k]["unusable"] is None
        assert set(body[k]["reasoning"]) == {"value", "from", "levels", "default"}
        assert body[k]["reasoning"]["value"] is None and body[k]["reasoning"]["from"] is None
    assert bob.get(f"{BASE}/models/auto", params={"profile_id": p["id"]}).status_code == 404
    assert w.get(f"{BASE}/models/auto", params={"profile_id": "wp_missing"}).status_code == 404
    other = mkprofile(w, "Other")
    pj = mkproject(w, other["id"], "Elsewhere")
    assert w.get(f"{BASE}/models/auto", params={"profile_id": p["id"], "project_id": pj["id"]}).status_code == 404


def test_auto_model_setting_follows_the_run_chain_and_changes_nothing(w):
    """The chain a run uses: conversation, then project, then profile. A saved choice that cannot be used (not in the
    catalogue) makes the run use the automatic pick, and the response names it. Reading it writes nothing."""
    p = mkprofile(w, "Chain", model_prefs={"orchestrator": "m_profile_gone", "reasoning": "high"})
    pj = mkproject(w, p["id"], "Chain project", model_prefs={"orchestrator": "m_project_gone"})
    c = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"], "title": "c"}).json()
    before = w.get(f"{BASE}/conversations/{c['id']}").json()
    q = {"profile_id": p["id"], "project_id": pj["id"]}
    a = w.get(f"{BASE}/models/auto", params=q).json()
    auto = None if a["id"] is None else {"id": a["id"], "label": a["label"]}
    assert a["setting"]["unusable"] == {"from": "project", "id": "m_project_gone"}
    assert a["setting"]["from"] == "automatic" and (a["setting"]["model"] or {}).get("id") == (auto or {}).get("id")
    assert a["setting"]["reasoning"]["from"] == "profile"
    assert a["inherited"]["unusable"] == {"from": "project", "id": "m_project_gone"}
    a2 = w.get(f"{BASE}/models/auto", params={**q, "model": "m_chat_gone", "reasoning": "default"}).json()
    assert a2["setting"]["unusable"] == {"from": "conversation", "id": "m_chat_gone"}
    assert a2["setting"]["reasoning"]["value"] is None and a2["setting"]["reasoning"]["from"] == "conversation"
    assert a2["inherited"]["unusable"] == {"from": "project", "id": "m_project_gone"}
    no_proj = w.get(f"{BASE}/models/auto", params={"profile_id": p["id"]}).json()
    assert no_proj["inherited"]["unusable"] == {"from": "profile", "id": "m_profile_gone"}
    assert no_proj["inherited"]["reasoning"]["from"] == "profile"
    assert w.get(f"{BASE}/conversations/{c['id']}").json() == before
    assert w.get(f"{BASE}/profiles/{p['id']}").json()["model_prefs"] == {"orchestrator": "m_profile_gone", "reasoning": "high"}
