"""Tests for Semechka Work 0.24.0 Backend Stream B3:
- WorkConversationMeta (pinning, archiving, pinned_at, active_run_id) + ACL isolation
- Artifacts: video kind, JSON & multipart create, conversation/run listing, edit, rename, version history, restore, delete + link cleanup
- HTTP Range byte-range seeking on /content and /preview with strict CSP headers preserved
- Agent cancel modes (empty body + CancelIn) & /models reasoning descriptor fields
- /api/work/v2/capabilities, /api/work/v2/suggestions, and /api/me spotlight_shortcut preference
"""
from __future__ import annotations

from sqlalchemy import select

from semechka.models_work import WorkSkill
from semechka.work import profiles as P
from semechka.work.models import (
    WkAgent,
    WkRun,
    WkToolCall,
    WorkArtifactMeta,
    WorkArtifactVersion,
    WorkConversationMeta,
)

from .conftest import make_user
from .test_work2_profiles import BASE, bob, mkprofile, mkproject, note, principal, w  # noqa: F401
from .work2_fakes import Reply, say, w2, wait_until  # noqa: F401


def test_conversation_pin_archive_and_active_run_isolation(w, st, bob):  # noqa: F811
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    c1 = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"], "title": "First"}).json()
    c2 = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "title": "Second"}).json()
    assert c1["pinned"] is False and c1["archived"] is False and c1["pinned_at"] is None and c1["active_run_id"] is None

    # Pin c1 -> appears first, pinned_at populated
    r = w.patch(f"{BASE}/conversations/{c1['id']}", json={"pinned": True})
    assert r.status_code == 200
    pinned = r.json()
    assert pinned["pinned"] is True and isinstance(pinned["pinned_at"], float)
    listed = w.get(f"{BASE}/conversations", params={"profile_id": p["id"]}).json()
    assert listed[0]["id"] == c1["id"] and listed[0]["pinned"] is True

    # Attach an active run -> active_run_id surfaced on list & single GET
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"])
        run_row = WkRun(org_id=sc.org_id, user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"],
                        conversation_id=c1["id"], status="running")
        s.add(run_row)
        s.flush()
        rid = run_row.id
    got = w.get(f"{BASE}/conversations/{c1['id']}").json()
    assert got["active_run_id"] == rid
    listed = w.get(f"{BASE}/conversations", params={"profile_id": p["id"]}).json()
    assert next(x for x in listed if x["id"] == c1["id"])["active_run_id"] == rid

    # Unpin & archive c2
    assert w.patch(f"{BASE}/conversations/{c1['id']}", json={"pinned": False}).json()["pinned_at"] is None
    arch = w.patch(f"{BASE}/conversations/{c2['id']}", json={"archived": True}).json()
    assert arch["archived"] is True
    assert c2["id"] not in [x["id"] for x in w.get(f"{BASE}/conversations", params={"profile_id": p["id"]}).json()]
    assert c2["id"] in [x["id"] for x in w.get(f"{BASE}/conversations", params={"profile_id": p["id"], "archived": 1}).json()]

    # ACL: bob gets 404
    assert bob.get(f"{BASE}/conversations/{c1['id']}").status_code == 404
    assert bob.patch(f"{BASE}/conversations/{c1['id']}", json={"pinned": True}).status_code == 404
    assert c1["id"] not in [x["id"] for x in bob.get(f"{BASE}/conversations").json()]

    # Clean up active run so cleanup works
    with st.db.session(write=True) as s:
        meta = s.get(WorkConversationMeta, c1["id"])
        assert meta is not None and meta.pinned is False
        s.get(WkRun, rid).status = "cancelled"


def test_artifacts_create_edit_version_restore_delete_and_acl(w, st, cfg, bob):  # noqa: F811
    p = mkprofile(w)
    pj = mkproject(w, p["id"])
    conv = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "project_id": pj["id"], "title": "Deliverables"}).json()
    cid = conv["id"]

    # 1. Create inline JSON artifact
    res = w.post(f"{BASE}/conversations/{cid}/artifacts", json={
        "title": "Summary.md",
        "kind": "report",
        "content": "# Initial\nHello v1\n",
        "mime": "text/markdown",
        "workspace_path": "out/summary.md",
    })
    assert res.status_code == 200, res.text
    a1 = res.json()
    assert a1["title"] == "Summary.md" and a1["kind"] == "report" and a1["version_n"] == 1
    assert a1["conversation_id"] == cid and a1["workspace_path"] == "out/summary.md"

    # 2. Create multipart upload including video kind
    up = w.post(f"{BASE}/conversations/{cid}/artifacts",
                files={"file": ("demo.mp4", b"0123456789abcdef", "video/mp4")},
                data={"title": "Demo Clip", "kind": "video"})
    assert up.status_code == 200, up.text
    a_vid = up.json()
    assert a_vid["kind"] == "video" and a_vid["mime"] == "video/mp4" and a_vid["size"] == 16

    listed = w.get(f"{BASE}/conversations/{cid}/artifacts").json()
    assert {x["id"] for x in listed} == {a1["id"], a_vid["id"]}

    # 3. Edit content + rename -> creates v2, keeps v1 immutable
    ed = w.patch(f"{BASE}/artifacts/{a1['id']}", json={
        "title": "Summary Final.md",
        "content": "# Updated\nHello v2\n",
        "note": "Refined intro",
    })
    assert ed.status_code == 200, ed.text
    a1_v2 = ed.json()
    assert a1_v2["title"] == "Summary Final.md" and a1_v2["version_n"] == 2
    assert w.get(f"{BASE}/artifacts/{a1['id']}/preview").text == "# Updated\nHello v2\n"

    vers = w.get(f"{BASE}/artifacts/{a1['id']}/versions").json()
    assert [v["version_n"] for v in vers] == [2, 1]
    assert vers[0]["note"] == "Refined intro" and vers[0]["title"] == "Summary Final.md"
    assert vers[1]["note"] == "Created" and vers[1]["title"] == "Summary.md"
    v1_id = vers[1]["id"]

    # 4. Restore v1 -> creates v3 with v1's content
    rest = w.post(f"{BASE}/artifacts/{a1['id']}/versions/{v1_id}/restore")
    assert rest.status_code == 200, rest.text
    a1_v3 = rest.json()
    assert a1_v3["version_n"] == 3 and a1_v3["title"] == "Summary.md"
    assert w.get(f"{BASE}/artifacts/{a1['id']}/preview").text == "# Initial\nHello v1\n"
    vers_after = w.get(f"{BASE}/artifacts/{a1['id']}/versions").json()
    assert [v["version_n"] for v in vers_after] == [3, 2, 1]
    assert vers_after[0]["note"] == "Restored from v1"

    # 5. ACL isolation: bob cannot access or mutate any artifact or conversation artifacts
    assert bob.get(f"{BASE}/conversations/{cid}/artifacts").status_code == 404
    assert bob.post(f"{BASE}/conversations/{cid}/artifacts", json={"title": "x", "content": "y"}).status_code == 404
    assert bob.patch(f"{BASE}/artifacts/{a1['id']}", json={"title": "Hacked"}).status_code == 404
    assert bob.get(f"{BASE}/artifacts/{a1['id']}/versions").status_code == 404
    assert bob.post(f"{BASE}/artifacts/{a1['id']}/versions/{v1_id}/restore").status_code == 404
    assert bob.get(f"{BASE}/artifacts/{a1['id']}/content").status_code == 404
    assert bob.get(f"{BASE}/artifacts/{a1['id']}/preview").status_code == 404
    assert bob.delete(f"{BASE}/artifacts/{a1['id']}").status_code == 404

    # 6. Link cleanup & blob removal on DELETE
    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"])
        conv_row = P.get_conversation(st, s, principal(w), cid)
        P.append_message(st, s, conv_row, role="user", text="Attach", attachments=[{"artifact_id": a1["id"], "title": "Summary.md"}])
        r_row = WkRun(org_id=sc.org_id, user_id=sc.user_id, profile_id=p["id"], project_id=pj["id"], conversation_id=cid, status="succeeded")
        s.add(r_row)
        s.flush()
        ag = WkAgent(run_id=r_row.id, role="lead", status="succeeded")
        s.add(ag)
        s.flush()
        tc = WkToolCall(run_id=r_row.id, agent_id=ag.id, step_n=1, idx=0, tool="save_deliverable", status="succeeded",
                        artifacts=[{"artifact_id": a1["id"], "title": "Summary.md", "kind": "report"}])
        s.add(tc)
        s.flush()
        run_id = r_row.id
        # Attach run_id on a_vid via meta so /runs/{rid}/artifacts returns it
        vid_meta = s.get(WorkArtifactMeta, a_vid["id"])
        vid_meta.run_id = run_id

    assert a_vid["id"] in [x["id"] for x in w.get(f"{BASE}/runs/{run_id}/artifacts").json()]
    assert bob.get(f"{BASE}/runs/{run_id}/artifacts").status_code == 404

    assert w.delete(f"{BASE}/artifacts/{a1['id']}").json()["deleted"] is True
    with st.db.session() as s:
        assert s.get(WorkArtifactMeta, a1["id"]) is None
        assert s.execute(select(WorkArtifactVersion).where(WorkArtifactVersion.artifact_id == a1["id"])).scalars().all() == []
        tc_after = s.execute(select(WkToolCall).where(WkToolCall.run_id == run_id)).scalar_one()
        assert tc_after.artifacts == []
    assert w.get(f"{BASE}/conversations/{cid}/messages").json()[0]["attachments"] == []
    # Only a_vid blob remains
    blobs = [f for f in (cfg.data_dir / "work2" / "blobs").rglob("*") if f.is_file()]
    assert len(blobs) == 1


def test_artifact_http_range_requests_and_csp(w):  # noqa: F811
    p = mkprofile(w)
    conv = w.post(f"{BASE}/conversations", json={"profile_id": p["id"], "title": "Media"}).json()
    payload = b"0123456789ABCDEF"
    up = w.post(f"{BASE}/conversations/{conv['id']}/artifacts",
                files={"file": ("clip.mp4", payload, "video/mp4")},
                data={"title": "Clip", "kind": "video"}).json()
    aid = up["id"]

    full_p = w.get(f"{BASE}/artifacts/{aid}/preview")
    assert full_p.status_code == 200
    assert full_p.headers["accept-ranges"] == "bytes"
    assert "sandbox" in full_p.headers["content-security-policy"]
    assert full_p.content == payload

    r1 = w.get(f"{BASE}/artifacts/{aid}/preview", headers={"Range": "bytes=0-3"})
    assert r1.status_code == 206
    assert r1.headers["content-range"] == "bytes 0-3/16"
    assert r1.headers["accept-ranges"] == "bytes"
    assert r1.content == b"0123"
    assert "sandbox" in r1.headers["content-security-policy"]

    r2 = w.get(f"{BASE}/artifacts/{aid}/content", headers={"Range": "bytes=10-"})
    assert r2.status_code == 206
    assert r2.headers["content-range"] == "bytes 10-15/16"
    assert r2.content == b"ABCDEF"
    assert r2.headers["content-disposition"].startswith("attachment")

    r3 = w.get(f"{BASE}/artifacts/{aid}/preview", headers={"Range": "bytes=-4"})
    assert r3.status_code == 206 and r3.headers["content-range"] == "bytes 12-15/16" and r3.content == b"CDEF"

    r_bad = w.get(f"{BASE}/artifacts/{aid}/preview", headers={"Range": "bytes=99-120"})
    assert r_bad.status_code == 416 and r_bad.headers["content-range"] == "bytes */16"


def test_models_reasoning_descriptor_and_agent_cancel_modes(w2):  # noqa: F811
    models = w2.api.get(f"{BASE}/models").json()
    assert len(models) >= 1
    for m in models:
        assert m["reasoning_mode"] in ("none", "toggle", "effort")
        assert isinstance(m["reasoning_levels"], list)
        assert "reasoning_default" in m
        assert isinstance(m["effort_labels"], dict)

    cid = w2.conversation(mode="full")
    w2.model.script("slow-agent", lambda t, m, tools: Reply(text="working", delay=10.0))
    rid = w2.send(cid, "[[slow-agent]] run")["run_id"]
    wait_until(lambda: any(a.status == "running" for a in w2.agents(rid)), what="lead running")
    lead = w2.agents(rid)[0]
    res = w2.api.post(f"{BASE}/agents/{lead.id}/cancel", json={"mode": "hard"})
    assert res.status_code == 200
    fin = w2.wait_run(rid, timeout=5.0)
    assert fin["status"] == "cancelled"

    # Empty body still works
    cid2 = w2.conversation(mode="full")
    w2.model.script("slow-agent2", lambda t, m, tools: Reply(text="working", delay=10.0))
    rid2 = w2.send(cid2, "[[slow-agent2]] run")["run_id"]
    wait_until(lambda: any(a.status == "running" for a in w2.agents(rid2)), what="lead2 running")
    lead2 = w2.agents(rid2)[0]
    assert w2.api.post(f"{BASE}/agents/{lead2.id}/cancel").status_code == 200
    assert w2.wait_run(rid2, timeout=5.0)["status"] == "cancelled"


def test_capabilities_suggestions_and_spotlight_shortcut(w, st, bob):  # noqa: F811
    p = mkprofile(w)
    pj = mkproject(w, p["id"], name="Q4 Audit", brief="Audit cloud spend and security posture",
                   objectives="Identify top 3 savings levers")
    note(w, f"projects/{pj['id']}", "AWS Billing Export", "EC2 and RDS spend increased 18% MoM.")

    # Add a user WorkSkill and an MCP server setting
    assert w.put("/api/admin/settings/goose.mcp_servers", json={
        "value": {
            "repo-stats": {"label": "Repo Stats", "description": "Counts lines", "command": "/bin/true", "args": [], "env": {"SECRET": "x"}, "enabled": True},
            "disabled-srv": {"label": "Disabled", "description": "Off", "command": "/bin/false", "args": [], "env": {}, "enabled": False},
        }
    }).status_code == 200

    with st.db.session(write=True) as s:
        sc = P.for_user(st, s, principal(w), p["id"])
        s.add(WorkSkill(scope="user", org_id=sc.org_id, owner_user_id=sc.user_id, name="audit-skill",
                        title="Audit Skill", description="Checks controls", category="general", enabled=True))

    caps = w.get(f"{BASE}/capabilities").json()
    for key in ("attachments", "media_library", "image_generation", "web_search", "academic_search",
                "browser", "sandbox_shell", "persistent_workspace", "voice_input", "mcp_servers", "skills"):
        assert key in caps
    assert caps["voice_input"] is False
    assert caps["mcp_servers"] == [{"id": "repo-stats", "label": "Repo Stats", "description": "Counts lines"}]
    assert all("command" not in m and "env" not in m for m in caps["mcp_servers"])
    assert any(sk["name"] == "audit-skill" for sk in caps["skills"])

    # Suggestions: 3 real contextual prompts, 404 on other user's project
    sug = w.get(f"{BASE}/suggestions", params={"project_id": pj["id"]}).json()
    assert len(sug["suggestions"]) == 3
    joined = " ".join(x["title"] + " " + x["prompt"] for x in sug["suggestions"])
    assert "Q4 Audit" in joined
    assert "AWS Billing Export" in joined
    assert bob.get(f"{BASE}/suggestions", params={"project_id": pj["id"]}).status_code == 404

    # /api/me spotlight_shortcut default + validation + update
    me0 = w.get("/api/me").json()
    assert me0["user"]["prefs"]["spotlight_shortcut"] == "Ctrl+Space"
    assert me0["ui"]["spotlight_shortcut"] == "Ctrl+Space"

    assert w.patch("/api/me", json={"spotlight_shortcut": "Alt+Space"}).status_code == 200
    me1 = w.get("/api/me").json()
    assert me1["user"]["prefs"]["spotlight_shortcut"] == "Alt+Space"
    assert me1["ui"]["spotlight_shortcut"] == "Alt+Space"

    assert w.patch("/api/me", json={"spotlight_shortcut": "Ctrl+Shift+Delete"}).status_code == 422
    assert w.patch("/api/me", json={"spotlight_shortcut": None}).status_code == 200
    assert w.get("/api/me").json()["user"]["prefs"]["spotlight_shortcut"] == "Ctrl+Space"
