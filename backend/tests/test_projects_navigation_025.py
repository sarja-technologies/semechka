"""Tests for Semechka 0.25.0 Stream B2:
Unified Projects, Chat+Work Membership, Transactional Conversation Moves & Search Sync.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka import services
from semechka.models import Conversation, User
from semechka.work import knowledge as K
from semechka.work import profiles as P
from semechka.work import sources as work_sources
from semechka.work.models import (
    WORK2_TABLES,
    ChatConversationProject,
    WkRun,
    WkSource,
    WorkArtifact2,
    WorkConversation,
    WorkFinding,
    WorkPackLog,
    WorkProjectMeta,
)

from .conftest import make_user
from .test_work2_profiles import BASE, bob, mkprofile, mkproject, note, principal, uid_of, w  # noqa: F401


def _chat_model_id(api) -> str:
    models = api.get("/api/chat/models").json()
    assert models
    return models[0]["id"]


def test_work2_tables_order_for_clean_downgrade():
    idx_meta = WORK2_TABLES.index("wp_project_meta")
    idx_ccp = WORK2_TABLES.index("chat_conversation_projects")
    idx_prj = WORK2_TABLES.index("wp_projects")
    assert idx_meta < idx_prj
    assert idx_ccp < idx_prj


def test_chat_and_work_creation_in_projects_idempotency_and_default_model(w, bob, st):  # noqa: F811
    p = mkprofile(w, "Workspace Profile")
    pj_a = mkproject(w, p["id"], "Alpha Project")
    pj_b = mkproject(w, p["id"], "Beta Project")
    mid = _chat_model_id(w)

    # Idempotent Chat conversation creation inside project A
    r1 = w.post("/api/chat/conversations", json={
        "model_id": mid,
        "project_id": pj_a["id"],
        "idempotency_key": "chat-idem-1",
    })
    r2 = w.post("/api/chat/conversations", json={
        "model_id": mid,
        "project_id": pj_a["id"],
        "idempotency_key": "chat-idem-1",
    })
    assert r1.status_code == 200 and r2.status_code == 200
    c_chat = r1.json()
    assert r2.json()["id"] == c_chat["id"]
    assert c_chat["project_id"] == pj_a["id"]

    # Standalone Chat conversation (no project_id)
    c_standalone = w.post("/api/chat/conversations", json={"model_id": mid, "idempotency_key": "chat-idem-2"}).json()
    assert c_standalone["id"] != c_chat["id"]
    assert c_standalone["project_id"] is None

    # List filters: project_id=pj_a and project_id=__none__
    in_a = w.get("/api/chat/conversations", params={"project_id": pj_a["id"]}).json()
    assert [x["id"] for x in in_a] == [c_chat["id"]]
    standalone_only = w.get("/api/chat/conversations", params={"project_id": "__none__"}).json()
    assert c_standalone["id"] in [x["id"] for x in standalone_only]
    assert c_chat["id"] not in [x["id"] for x in standalone_only]

    # Idempotent Work conversation creation inside project A
    w1 = w.post(f"{BASE}/conversations", json={
        "profile_id": p["id"],
        "project_id": pj_a["id"],
        "title": "Work Item 1",
        "idempotency_key": "work-idem-1",
    })
    w2 = w.post(f"{BASE}/conversations", json={
        "profile_id": p["id"],
        "project_id": pj_a["id"],
        "title": "Work Item 1",
        "idempotency_key": "work-idem-1",
    })
    assert w1.status_code == 200 and w2.status_code == 200
    assert w1.json()["id"] == w2.json()["id"]

    # Combined counts on GET /projects/{prj}
    pv = w.get(f"{BASE}/projects/{pj_a['id']}").json()
    assert pv["pinned"] is False and pv["pinned_at"] is None
    assert pv["counts"]["conversations"] == 1
    assert pv["counts"]["chat_conversations"] == 1

    # Bob cannot attach a Chat conversation to Alice's project
    assert bob.post("/api/chat/conversations", json={"project_id": pj_a["id"]}).status_code == 404

    # Cannot attach Chat conversation to an archived project
    w.delete(f"{BASE}/projects/{pj_b['id']}")
    assert w.post("/api/chat/conversations", json={"project_id": pj_b["id"]}).status_code == 404

    # User default_model_chat pref honored when model_id omitted; inaccessible pref falls back to None
    my_uid = uid_of(w)
    with st.db.session(write=True) as s:
        u = s.get(User, my_uid)
        u.prefs = {**(u.prefs or {}), "default_model_chat": mid}
    c_def = w.post("/api/chat/conversations", json={}).json()
    assert c_def["model_id"] == mid

    with st.db.session(write=True) as s:
        u = s.get(User, my_uid)
        u.prefs = {**(u.prefs or {}), "default_model_chat": "m_nonexistent"}
    c_fallback = w.post("/api/chat/conversations", json={}).json()
    assert c_fallback["model_id"] is None


def test_project_pinning_guard_and_purge_cleanup(w, st):  # noqa: F811
    p = mkprofile(w, "Pinning Profile")
    pj1 = mkproject(w, p["id"], "First Project")
    pj2 = mkproject(w, p["id"], "Second Project")
    mid = _chat_model_id(w)
    c_chat = w.post("/api/chat/conversations", json={"model_id": mid, "project_id": pj1["id"]}).json()

    # Pin pj2 -> appears first in list_projects
    r = w.patch(f"{BASE}/projects/{pj2['id']}", json={"pinned": True})
    assert r.status_code == 200
    pinned_pj = r.json()
    assert pinned_pj["pinned"] is True and isinstance(pinned_pj["pinned_at"], float)
    listed = w.get(f"{BASE}/profiles/{p['id']}/projects").json()
    assert [x["id"] for x in listed] == [pj2["id"], pj1["id"]]

    # Guard against ui.pinning setting
    assert w.put("/api/admin/settings/ui.pinning", json={"value": False}).status_code == 200
    assert w.patch(f"{BASE}/projects/{pj1['id']}", json={"pinned": True}).status_code == 403
    assert w.put("/api/admin/settings/ui.pinning", json={"value": True}).status_code == 200

    # Pin pj1 then purge pj1 -> cleans up WorkProjectMeta and ChatConversationProject
    assert w.patch(f"{BASE}/projects/{pj1['id']}", json={"pinned": True}).status_code == 200
    assert w.delete(f"{BASE}/projects/{pj1['id']}?purge=1").json()["purged"] is True
    with st.db.session() as s:
        assert s.get(WorkProjectMeta, pj1["id"]) is None
        assert s.get(ChatConversationProject, c_chat["id"]) is None
    got_chat = w.get(f"/api/chat/conversations/{c_chat['id']}").json()
    assert got_chat["project_id"] is None


def test_unified_project_conversations_and_search(w, bob, st):  # noqa: F811
    p = mkprofile(w, "Research")
    pj_a = mkproject(
        w,
        p["id"],
        "Fusion Reactor",
        brief="Tokamak magnetic confinement brief",
        objectives="Achieve net tritium breeding ratio",
        instructions="Always cite plasma density metrics",
    )
    pj_b = mkproject(w, p["id"], "Other Project", brief="Unrelated battery chemistry")
    mid = _chat_model_id(w)

    # Create Chat conversation + message in pj_a
    chat_a = w.post("/api/chat/conversations", json={"model_id": mid, "project_id": pj_a["id"]}).json()
    w.patch(f"/api/chat/conversations/{chat_a['id']}", json={"title": "Divertor Thermal Chat", "pinned": True})
    st_code, _ = w.stream(
        f"/api/chat/conversations/{chat_a['id']}/generate",
        {"mode": "send", "content": "Analyze tungsten divertor heat flux limits", "model_id": mid},
    )
    assert st_code == 200

    # Create Work conversation + message + active run + artifact + knowledge + decision + finding in pj_a
    work_a = w.post(f"{BASE}/conversations", json={
        "profile_id": p["id"],
        "project_id": pj_a["id"],
        "title": "Stellarator Coil Study",
    }).json()
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"], pj_a["id"])
        wc_row = s.get(WorkConversation, work_a["id"])
        P.append_message(st, s, wc_row, role="user", text="Measure superconducting quench threshold at 4.2K")
        run_row = WkRun(
            org_id=sc.org_id,
            user_id=sc.user_id,
            profile_id=p["id"],
            project_id=pj_a["id"],
            conversation_id=work_a["id"],
            status="running",
        )
        s.add(run_row)
        s.flush()
        active_rid = run_row.id

        P.save_artifact(
            st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj_a["id"],
            run_id=active_rid, conversation_id=work_a["id"], title="Blanket Neutronics Report",
            kind="report", mime="text/markdown", data=b"# Neutronics\nLithium-6 enrichment simulation output.",
            workspace_path="reports/neutronics.md",
        )
        prep = K.prepare(st, None, filename="plasma.md", data=b"ITER Q=10 baseline plasma confinement", title="Plasma Spec", kind="note")
        K.store(st, s, sc, prep, project_id=pj_a["id"], created_by=sc.user_id)
        P.create_decision(st, s, sc, title="Cooling Loop", decision="Use supercritical helium coolant")
        P.add_finding(
            st, s, profile_id=p["id"], project_id=pj_a["id"], run_id=active_rid,
            claim="REBCO tape withstands 18 Tesla peak field", status="verified", confidence=0.9, source_ids=[],
        )

    # Also add a conversation in pj_b that must NOT appear in pj_a
    chat_b = w.post("/api/chat/conversations", json={"model_id": mid, "project_id": pj_b["id"]}).json()
    w.patch(f"/api/chat/conversations/{chat_b['id']}", json={"title": "Secret Battery Thread"})

    # 1. Unified GET /projects/{prj}/conversations
    res = w.get(f"{BASE}/projects/{pj_a['id']}/conversations")
    assert res.status_code == 200
    body = res.json()
    assert [x["id"] for x in body["work"]] == [work_a["id"]]
    assert [x["id"] for x in body["chat"]] == [chat_a["id"]]
    # Pinned chat_a comes before unpinned work_a in combined items
    assert [x["id"] for x in body["items"]] == [chat_a["id"], work_a["id"]]
    chat_item = body["items"][0]
    work_item = body["items"][1]
    assert chat_item["kind"] == "chat" and chat_item["mode"] == "chat" and chat_item["pinned"] is True and chat_item["running"] is False
    assert work_item["kind"] == "work" and work_item["mode"] == "work" and work_item["running"] is True and work_item["active_run_id"] == active_rid
    assert bob.get(f"{BASE}/projects/{pj_a['id']}/conversations").status_code == 404

    # 2. Unified GET /projects/{prj}/search
    assert w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": ""}).json() == []

    brief_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "tritium breeding"}).json()
    assert any(h["kind"] == "brief" and h["href"] == f"/work/p/{pj_a['id']}" for h in brief_hits)

    wconv_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "Stellarator Coil"}).json()
    assert any(h["kind"] == "conversation" and h["href"] == f"/work/c/{work_a['id']}" for h in wconv_hits)

    wmsg_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "quench threshold"}).json()
    assert any(h["kind"] == "message" and h["href"].startswith(f"/work/c/{work_a['id']}?m=") for h in wmsg_hits)

    cconv_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "Divertor Thermal"}).json()
    assert any(h["kind"] == "conversation" and h["href"] == f"/chat/{chat_a['id']}" for h in cconv_hits)

    cmsg_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "tungsten divertor"}).json()
    assert any(h["kind"] == "message" and h["href"].startswith(f"/chat/{chat_a['id']}?m=") for h in cmsg_hits)

    art_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "Lithium-6 enrichment"}).json()
    assert any(h["kind"] == "artifact" and h["href"].startswith(f"/work/c/{work_a['id']}?artifact=") for h in art_hits)

    know_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "plasma confinement"}).json()
    assert any(h["kind"] == "knowledge" and h["href"] == f"/work/p/{pj_a['id']}" for h in know_hits)

    dec_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "supercritical helium"}).json()
    assert any(h["kind"] == "decision" and h["href"] == f"/work/p/{pj_a['id']}" for h in dec_hits)

    find_hits = w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "18 Tesla"}).json()
    assert any(h["kind"] == "finding" and h["href"] == f"/work/p/{pj_a['id']}" for h in find_hits)

    # Scoped strictly to pj_a: pj_b items never appear
    assert w.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "Secret Battery Thread"}).json() == []
    assert bob.get(f"{BASE}/projects/{pj_a['id']}/search", params={"q": "Stellarator"}).status_code == 404

    # Clean up active run
    with st.db.session(write=True) as s:
        s.get(WkRun, active_rid).status = "succeeded"


def test_transactional_work_conversation_move_same_and_cross_profile(w, bob, st):  # noqa: F811
    p1 = mkprofile(w, "Profile One")
    p2 = mkprofile(w, "Profile Two")
    pj_a = mkproject(w, p1["id"], "Project A")
    pj_b = mkproject(w, p1["id"], "Project B")
    pj_c = mkproject(w, p2["id"], "Project C")

    # Start standalone Work conversation
    conv = w.post(f"{BASE}/conversations", json={"profile_id": p1["id"], "title": "Movable Work"}).json()
    cid = conv["id"]

    with st.db.session(write=True) as s:
        sc1 = P.for_user(st, s, principal(w), p1["id"])
        wc = s.get(WorkConversation, cid)
        P.append_message(st, s, wc, role="user", text="Initial question about supply chains")
        run_row = WkRun(
            org_id=sc1.org_id,
            user_id=sc1.user_id,
            profile_id=p1["id"],
            project_id=None,
            conversation_id=cid,
            status="running",
        )
        s.add(run_row)
        s.flush()
        rid = run_row.id
        art = P.save_artifact(
            st, s, org_id=sc1.org_id, owner_user_id=sc1.user_id, profile_id=p1["id"], project_id=None,
            run_id=rid, conversation_id=cid, title="Supply Report", kind="report", mime="text/markdown",
            data=b"Port congestion data",
        )
        aid = art.id
        src = work_sources.record_source(
            st, s, run_id=rid, profile_id=p1["id"], project_id=None, agent_id=None,
            url="https://example.org/ports", title="Port Stats", snippet="Rotterdam throughput",
        )
        src_id = src.id
        fn = P.add_finding(
            st, s, profile_id=p1["id"], project_id=None, run_id=rid,
            claim="Lead time is 14 days", status="verified", confidence=0.88, source_ids=[src_id],
            notes="Confirmed by Q2 manifest",
        )
        fid = fn.id
        s.add(WorkPackLog(run_id=rid, agent_id=None, profile_id=p1["id"], project_id=None, query_hash="abc", items=[], total_tokens=10))

    # Active run blocks move with 409 busy
    blocked = w.patch(f"{BASE}/conversations/{cid}", json={"project_id": pj_a["id"]})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "busy"

    # Mark run succeeded so move is allowed
    with st.db.session(write=True) as s:
        s.get(WkRun, rid).status = "succeeded"

    # 1. standalone -> pj_a
    r1 = w.patch(f"{BASE}/conversations/{cid}", json={"project_id": pj_a["id"]})
    assert r1.status_code == 200 and r1.json()["project_id"] == pj_a["id"]

    # 2. pj_a -> pj_b (same profile)
    r2 = w.patch(f"{BASE}/conversations/{cid}", json={"project_id": pj_b["id"]})
    assert r2.status_code == 200 and r2.json()["project_id"] == pj_b["id"]

    with st.db.session() as s:
        assert s.get(WorkConversation, cid).project_id == pj_b["id"]
        assert s.get(WkRun, rid).project_id == pj_b["id"]
        assert s.get(WorkArtifact2, aid).project_id == pj_b["id"]
        assert s.get(WkSource, src_id).project_id == pj_b["id"]
        assert s.get(WorkFinding, fid).project_id == pj_b["id"]
        plog = s.execute(select(WorkPackLog).where(WorkPackLog.run_id == rid)).scalar_one()
        assert plog.project_id == pj_b["id"]

    # 3. pj_b -> pj_c (cross-profile within same owner & org)
    r3 = w.patch(f"{BASE}/conversations/{cid}", json={"project_id": pj_c["id"]})
    assert r3.status_code == 200
    assert r3.json()["project_id"] == pj_c["id"]
    assert r3.json()["profile_id"] == p2["id"]

    with st.db.session() as s:
        assert s.get(WorkConversation, cid).profile_id == p2["id"]
        assert s.get(WkRun, rid).profile_id == p2["id"]
        art_row = s.get(WorkArtifact2, aid)
        assert art_row.profile_id == p2["id"] and art_row.project_id == pj_c["id"]
        assert P.artifact_bytes(st, art_row) == b"Port congestion data"
        src_row = s.get(WkSource, src_id)
        assert src_row.profile_id == p2["id"] and src_row.project_id == pj_c["id"]
        assert P.dec_profile(st, p2["id"], src_row.snippet_enc) == "Rotterdam throughput"
        fn_row = s.get(WorkFinding, fid)
        assert fn_row.profile_id == p2["id"] and fn_row.project_id == pj_c["id"]
        assert P.dec_profile(st, p2["id"], fn_row.claim_enc) == "Lead time is 14 days"
        assert P.dec_profile(st, p2["id"], fn_row.notes_enc) == "Confirmed by Q2 manifest"
        with pytest.raises(Exception):
            P.dec_profile(st, p1["id"], fn_row.claim_enc)
        plog = s.execute(select(WorkPackLog).where(WorkPackLog.run_id == rid)).scalar_one()
        assert plog.profile_id == p2["id"] and plog.project_id == pj_c["id"]

    # 4. pj_c -> standalone (None)
    r4 = w.patch(f"{BASE}/conversations/{cid}", json={"project_id": None})
    assert r4.status_code == 200 and r4.json()["project_id"] is None and r4.json()["workspace_id"].startswith("ws_")
    msgs = w.get(f"{BASE}/conversations/{cid}/messages").json()
    assert len(msgs) == 1 and "supply chains" in msgs[0]["content"]

    # Cannot move into another user's project
    bob_p = mkprofile(bob, "Bob Profile")
    bob_pj = mkproject(bob, bob_p["id"], "Bob Project")
    assert w.patch(f"{BASE}/conversations/{cid}", json={"project_id": bob_pj["id"]}).status_code == 404


def test_chat_conversation_move_preserves_messages_and_cleans_up_on_delete(w, st):  # noqa: F811
    p = mkprofile(w, "Chat Move Profile")
    pj_a = mkproject(w, p["id"], "Chat Proj A")
    pj_b = mkproject(w, p["id"], "Chat Proj B")
    mid = _chat_model_id(w)

    cid = w.post("/api/chat/conversations", json={"model_id": mid}).json()["id"]
    status, _ = w.stream(
        f"/api/chat/conversations/{cid}/generate",
        {"mode": "send", "content": "Preserve this message across moves", "model_id": mid},
    )
    assert status == 200

    # standalone -> pj_a -> pj_b -> standalone
    assert w.patch(f"/api/chat/conversations/{cid}", json={"project_id": pj_a["id"]}).json()["project_id"] == pj_a["id"]
    assert w.patch(f"/api/chat/conversations/{cid}", json={"project_id": pj_b["id"]}).json()["project_id"] == pj_b["id"]
    assert w.patch(f"/api/chat/conversations/{cid}", json={"project_id": ""}).json()["project_id"] is None
    assert w.patch(f"/api/chat/conversations/{cid}", json={"project_id": pj_a["id"]}).json()["project_id"] == pj_a["id"]

    msgs = w.get(f"/api/chat/conversations/{cid}").json()["messages"]
    assert len(msgs) == 2 and msgs[0]["content"] == "Preserve this message across moves"

    # Delete removes ChatConversationProject row cleanly
    assert w.delete(f"/api/chat/conversations/{cid}").status_code == 200
    with st.db.session() as s:
        assert s.get(Conversation, cid) is None
        assert s.get(ChatConversationProject, cid) is None


def test_universal_search_sync_canonical_hrefs_and_user_prefs(w, st):  # noqa: F811
    p = mkprofile(w, "Search Profile")
    pj = mkproject(w, p["id"], "Apollo Navigation")
    mid = _chat_model_id(w)

    chat_conv = w.post("/api/chat/conversations", json={"model_id": mid, "project_id": pj["id"]}).json()
    w.stream(
        f"/api/chat/conversations/{chat_conv['id']}/generate",
        {"mode": "send", "content": "Lunar module descent telemetry", "model_id": mid},
    )
    w.patch(f"/api/chat/conversations/{chat_conv['id']}", json={"title": "Apollo Guidance Chat"})

    work_conv = w.post(f"{BASE}/conversations", json={
        "profile_id": p["id"],
        "project_id": pj["id"],
        "title": "Orbital Mechanics Work",
    }).json()
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"], pj["id"])
        wc_row = s.get(WorkConversation, work_conv["id"])
        wm = P.append_message(st, s, wc_row, role="user", text="Compute delta-v for lunar orbit insertion")
        art_conv = P.save_artifact(
            st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"],
            run_id=None, conversation_id=work_conv["id"], title="Trajectory Burn Table", kind="report",
            mime="text/markdown", data=b"Pericynthion burn 890 m/s",
        )
        art_proj = P.save_artifact(
            st, s, org_id=sc.org_id, owner_user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"],
            run_id=None, conversation_id=None, title="CSM Mass Budget", kind="data",
            mime="text/plain", data=b"Dry mass 11900 kg",
        )

    # Canonical /work/p/{pid} and /work/c/{cid} hrefs
    proj_hit = next(x for x in w.get("/api/search", params={"q": "Apollo Navigation"}).json()["results"] if x["kind"] == "projects")
    assert proj_hit["href"] == f"/work/p/{pj['id']}"

    wconv_hit = next(x for x in w.get("/api/search", params={"q": "Orbital Mechanics Work"}).json()["results"] if x["id"] == f"wconv:{work_conv['id']}")
    assert wconv_hit["href"] == f"/work/c/{work_conv['id']}"
    assert wconv_hit["project_id"] == pj["id"]

    wmsg_hit = next(x for x in w.get("/api/search", params={"q": "lunar orbit insertion"}).json()["results"] if x["kind"] == "messages")
    assert wmsg_hit["href"] == f"/work/c/{work_conv['id']}?m={wm.id}"

    art_c_hit = next(x for x in w.get("/api/search", params={"q": "Pericynthion burn"}).json()["results"] if x["kind"] == "artifacts")
    assert art_c_hit["href"] == f"/work/c/{work_conv['id']}?artifact={art_conv.id}"

    art_p_hit = next(x for x in w.get("/api/search", params={"q": "Dry mass 11900"}).json()["results"] if x["kind"] == "artifacts")
    assert art_p_hit["href"] == f"/work/p/{pj['id']}?artifact={art_proj.id}"

    # Chat conversation & message indexed with project_id
    chat_hit = next(x for x in w.get("/api/search", params={"q": "Apollo Guidance Chat"}).json()["results"] if x["id"] == f"conv:{chat_conv['id']}")
    assert chat_hit["project_id"] == pj["id"]
    assert chat_hit["href"] == f"/chat/{chat_conv['id']}"

    chat_msg_hit = next(x for x in w.get("/api/search", params={"q": "descent telemetry"}).json()["results"] if x["kind"] == "messages")
    assert chat_msg_hit["project_id"] == pj["id"]

    # Cache invalidation on move updates project_id in search immediately
    pj2 = mkproject(w, p["id"], "Apollo Recovery")
    assert w.patch(f"/api/chat/conversations/{chat_conv['id']}", json={"project_id": pj2["id"]}).status_code == 200
    chat_hit_after = next(x for x in w.get("/api/search", params={"q": "Apollo Guidance Chat"}).json()["results"] if x["id"] == f"conv:{chat_conv['id']}")
    assert chat_hit_after["project_id"] == pj2["id"]

    # Expanded user_prefs docs in search_svc
    for kw in (
        "accent", "background", "messages", "default_model", "permission_mode",
        "reasoning", "notifications", "shortcuts", "landing_mode", "layout", "reset",
    ):
        res = w.get("/api/search", params={"q": kw}).json()["results"]
        assert any(
            x["kind"] == "settings" and x["subtype"] == "user_pref" and x["id"] == f"pref:{kw}"
            for x in res
        ), f"Missing pref:{kw} in search results: {res}"
