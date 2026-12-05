"""Tests for Backend Stream B4: Encrypted-Respecting Universal Spotlight Search."""
from __future__ import annotations

import io
import time

from semechka import attachments_svc, files_svc, search_svc
from semechka import tenancy_svc as T
from semechka.authz import Authz
from semechka.media_models import MediaAsset
from semechka.models import ChatAttachment, Conversation, Message, Model
from semechka.models_files import DocText, File, FileVersion
from semechka.models_tenancy import OrgMember
from semechka.models_work import WorkSkill
from semechka.work import knowledge as K
from semechka.work import profiles as P
from semechka.work import storage as work_storage

from .conftest import Api, make_user


def _enable_work2(owner: Api) -> None:
    for k, v in (
        ("modes.work.enabled", True),
        ("work2.enabled", True),
        ("cloud.workspaces.enabled", True),
    ):
        assert owner.put(f"/api/admin/settings/{k}", json={"value": v}).status_code == 200


def _ensure_org(st, user_id: str, name: str = "Acme") -> str:
    with st.db.session(write=True) as s:
        existing = s.query(OrgMember).filter(OrgMember.user_id == user_id, OrgMember.status == "active").first()
        if existing:
            return existing.org_id
        org = T.create_org(s, "", name, owner_id=user_id)
        s.commit()
        return org.id


def test_unauthenticated_search_returns_401(app):
    anon = Api(app)
    assert anon.get("/api/search?q=hello").status_code == 401
    assert anon.post("/api/search/refresh").status_code == 401


def test_universal_search_across_all_categories_and_deep_links(owner, app, st, cfg):
    _enable_work2(owner)
    alice = make_user(owner, app, "alice@example.test")
    alice_me = alice.get("/api/me").json()
    alice_uid = alice_me["user"]["id"]

    # Ensure Alice has an active org + Work profile + project + conversation + knowledge + artifact
    org_id = _ensure_org(st, alice_uid, "AlphaOrg")
    # Give Alice `mode.work`? Default member role has mode.work? Let's grant mode.work + skills if needed.
    with st.db.session(write=True) as s:
        from semechka.models import UserOverride
        ov = s.get(UserOverride, alice_uid) or UserOverride(user_id=alice_uid, grants=[], denies=[])
        ov.grants = sorted(set((ov.grants or []) + ["mode.work", "mode.code"]))
        s.add(ov)
        s.commit()

    # Create Chat conversation + historical message
    models = alice.get("/api/chat/models").json()
    mid = models[0]["id"]
    cid = alice.post("/api/chat/conversations", json={"model_id": mid}).json()["id"]
    status, ev = alice.stream(
        f"/api/chat/conversations/{cid}/generate",
        {"mode": "send", "content": "Investigate thorium molten salt reactor cooling", "model_id": mid},
    )
    assert status == 200
    assert alice.patch(f"/api/chat/conversations/{cid}", json={"title": "Quantum Nebula Roadmap"}).status_code == 200
    chat_msg_id = ev[-1]["message_id"] if "message_id" in ev[-1] else None
    if not chat_msg_id:
        conv_data = alice.get(f"/api/chat/conversations/{cid}").json()
        chat_msg_id = conv_data["messages"][0]["id"]

    # Create Work profile, project, conversation, message, source, memory, finding, artifacts
    with st.db.session(write=True) as s:
        from semechka import services
        from semechka.models import User
        u = s.get(User, alice_uid)
        p = services.load_principal(s, u)

        wp = P.create_profile(st, s, p, name="Research Profile")
        sc = P.for_user(st, s, p, wp.id)
        pj = P.create_project(
            st,
            s,
            sc,
            name="Helios Fusion Project",
            brief="Tokamak magnetic confinement superconductor brief",
            objectives="Verify niobium-tin coil quench margin",
        )
        wc = P.create_conversation(st, s, p, profile_id=wp.id, project_id=pj.id, title="Magnet Quench Analysis")
        wm = P.append_message(st, s, wc, role="user", text="Check cryogenic helium flowrate during ramp")

        # Knowledge source + memory + finding
        prep = K.prepare(
            st,
            None,
            filename="field_notes.md",
            data=b"REBCO tape critical current density at 20 Kelvin",
            title="Superconductor Field Notes",
            kind="note",
        )
        src = K.store(st, s, sc, prep, project_id=pj.id, created_by=alice_uid)
        mem = P.create_memory(st, s, sc, project_id=pj.id, memory_scope="project", kind="fact",
                              text="Preferred cryostat baseline pressure is 1.2 bar")
        fn = P.add_finding(st, s, profile_id=wp.id, project_id=pj.id, run_id=None,
                           claim="HTS joint resistance stays below 2 nano-ohms", status="verified", confidence=0.95,
                           source_ids=[src.id], notes="Measured across three thermal cycles")

        # Artifacts: text artifact with conversation_id, and project-only artifact without cid, plus >256KB binary/oversize artifact
        art_conv = P.save_artifact(
            st, s, org_id=org_id, owner_user_id=alice_uid, profile_id=wp.id, project_id=pj.id,
            run_id=None, conversation_id=wc.id, title="Quench Report", kind="report", mime="text/markdown",
            data=b"# Quench Report\nDetailed telemetry shows stable vanadium alloy busbar.",
            workspace_path="reports/quench_report.md",
        )
        art_proj = P.save_artifact(
            st, s, org_id=org_id, owner_user_id=alice_uid, profile_id=wp.id, project_id=pj.id,
            run_id=None, conversation_id=None, title="Coil Geometry Spec", kind="code", mime="text/plain",
            data=b"coil_turns = 420\nspecial_marker_alpha = True\n",
            workspace_path="src/coil_spec.py",
        )
        big_data = b"oversize_needle_should_not_index " + b"x" * (260 * 1024)
        art_big = P.save_artifact(
            st, s, org_id=org_id, owner_user_id=alice_uid, profile_id=wp.id, project_id=pj.id,
            run_id=None, conversation_id=None, title="Large Telemetry Dump", kind="data", mime="text/plain",
            data=big_data,
            workspace_path="data/huge.txt",
        )

        # ChatAttachment (encrypted name + text body)
        att_info = attachments_svc.store(st, s, alice_uid, "reactor_notes.md", b"zirconium cladding oxidation curve", ephemeral=False)

        # MediaAsset (encrypted prompt)
        ma = MediaAsset(
            user_id=alice_uid,
            kind="image",
            model_id=mid,
            mime="image/png",
            size=1234,
            prompt_enc=st.vault.encrypt("Bioluminescent abyssal jellyfish illustration", "media"),
            params_enc="",
        )
        s.add(ma)

        # Enterprise Workspace + File + DocText (org owner creates workspace, grants Alice ws_admin)
        owner_uid = owner.get("/api/me").json()["user"]["id"]
        az_owner = Authz(s, owner_uid)
        ws = T.create_workspace(s, az_owner, org_id, "Engineering Vault")
        T.set_workspace_member(s, az_owner, ws.id, "user", alice_uid, "ws_admin")
        az_alice = Authz(s, alice_uid)
        wf, wv = files_svc.create_file(st, s, az_alice, ws.id, "turbine_blade_manual.txt", b"titanium aluminide airfoil spec")
        dt = s.get(DocText, wv.id)
        dt.status = "ok"
        dt.extractor = "text"
        dt.n_chars = 36
        dt.text_enc = st.vault.encrypt("inconel thermal barrier coating spec", f"org:{org_id}:content")

        # WorkSkill (enabled + disabled)
        sk_on = WorkSkill(
            scope="org",
            org_id=org_id,
            name="cryo-analyzer",
            title="Cryogenic Analyzer Skill",
            description="Analyzes helium loop stability",
            category="engineering",
            body_enc=st.vault.encrypt("Use enthalpy tables for supercritical helium", f"org:{org_id}:content"),
            enabled=True,
        )
        sk_off = WorkSkill(
            scope="org",
            org_id=org_id,
            name="hidden-disabled-skill",
            title="Disabled Skill Secret",
            description="Should never show up",
            category="engineering",
            body_enc=st.vault.encrypt("disabled_skill_needle", f"org:{org_id}:content"),
            enabled=False,
        )
        s.add_all([sk_on, sk_off])
        s.commit()

    # 1. Chat title & message search + deep links
    r = alice.get("/api/search", params={"q": "Quantum Nebula"}).json()
    assert r["counts"]["conversations"] >= 1
    conv_hit = next(x for x in r["results"] if x["kind"] == "conversations" and x["conversation_id"] == cid)
    assert conv_hit["href"] == f"/chat/{cid}"

    r = alice.get("/api/search", params={"q": "thorium molten"}).json()
    msg_hit = next(x for x in r["results"] if x["kind"] == "messages" and x["conversation_id"] == cid)
    assert msg_hit["href"] == f"/chat/{cid}?m={msg_hit['message_id']}"
    assert "thorium" in msg_hit["snippet"].lower()

    # 2. Work conversation title & message + deep links
    r = alice.get("/api/search", params={"q": "Magnet Quench"}).json()
    wconv_hit = next(x for x in r["results"] if x["kind"] == "conversations" and x["conversation_id"] == wc.id)
    assert wconv_hit["href"] == f"/work?c={wc.id}"

    r = alice.get("/api/search", params={"q": "cryogenic helium"}).json()
    wmsg_hit = next(x for x in r["results"] if x["kind"] == "messages" and x["message_id"] == wm.id)
    assert wmsg_hit["href"] == f"/work?c={wc.id}&m={wm.id}"

    # 3. Project search (name + decrypted brief/objectives)
    r = alice.get("/api/search", params={"q": "niobium-tin"}).json()
    proj_hit = next(x for x in r["results"] if x["kind"] == "projects" and x["project_id"] == pj.id)
    assert proj_hit["href"] == f"/work?project={pj.id}"

    # 4. Knowledge: WorkSource + WorkMemory + WorkFinding
    assert any(x["kind"] == "knowledge" for x in alice.get("/api/search", params={"q": "REBCO tape"}).json()["results"])
    assert any(x["kind"] == "knowledge" for x in alice.get("/api/search", params={"q": "cryostat baseline"}).json()["results"])
    assert any(x["kind"] == "knowledge" for x in alice.get("/api/search", params={"q": "nano-ohms"}).json()["results"])

    # 5. Artifacts: title + text content <= 256KB + deep links + >256KB content skipped
    r = alice.get("/api/search", params={"q": "vanadium alloy"}).json()
    art_hit = next(x for x in r["results"] if x["kind"] == "artifacts" and x["artifact_id"] == art_conv.id)
    assert art_hit["href"] == f"/work?c={wc.id}&artifact={art_conv.id}"

    r = alice.get("/api/search", params={"q": "special_marker_alpha"}).json()
    art_proj_hit = next(x for x in r["results"] if x["kind"] == "artifacts" and x["artifact_id"] == art_proj.id)
    assert art_proj_hit["href"] == f"/work?project={pj.id}&artifact={art_proj.id}"

    r = alice.get("/api/search", params={"q": "oversize_needle_should_not_index"}).json()
    assert not any(x["artifact_id"] == art_big.id for x in r["results"])
    # Still searchable by title!
    assert any(x["artifact_id"] == art_big.id for x in alice.get("/api/search", params={"q": "Large Telemetry Dump"}).json()["results"])

    # 6. Uploaded ChatAttachment (by name and by content)
    assert any(x["kind"] == "files" and x["id"] == f"att:{att_info['id']}" for x in alice.get("/api/search", params={"q": "reactor_notes"}).json()["results"])
    assert any(x["kind"] == "files" and x["id"] == f"att:{att_info['id']}" for x in alice.get("/api/search", params={"q": "zirconium cladding"}).json()["results"])

    # 7. MediaAsset (by encrypted prompt)
    assert any(x["kind"] == "files" and x["id"] == f"media:{ma.id}" for x in alice.get("/api/search", params={"q": "abyssal jellyfish"}).json()["results"])

    # 8. Enterprise WsFile (by filename and DocText)
    assert any(x["kind"] == "files" and x["id"] == f"wsfile:{wf.id}" for x in alice.get("/api/search", params={"q": "turbine_blade_manual"}).json()["results"])
    assert any(x["kind"] == "files" and x["id"] == f"wsfile:{wf.id}" for x in alice.get("/api/search", params={"q": "inconel thermal barrier"}).json()["results"])

    # 9. Authorized Models (alias found; real_id NOT exposed to normal user)
    assert owner.patch(f"/api/admin/models/{mid}", json={"alias": "Small Assistant"}).status_code == 200
    r = alice.get("/api/search", params={"q": "Small Assistant"}).json()
    assert any(x["kind"] == "models" and x["id"] == f"model:{mid}" for x in r["results"])
    # Technical real_id ('fake-small') must NOT be leaked to normal member without tech.model.id
    assert not any(x["kind"] == "models" for x in alice.get("/api/search", params={"q": "fake-small"}).json()["results"])

    # 10. Plugins & Skills (enabled WorkSkill + default configured goose.mcp_servers 'repo-stats'; disabled skill hidden)
    assert any(x["kind"] == "plugins" and x["id"] == f"skill:{sk_on.id}" for x in alice.get("/api/search", params={"q": "Cryogenic Analyzer"}).json()["results"])
    assert not any(x["kind"] == "plugins" for x in alice.get("/api/search", params={"q": "disabled_skill_needle"}).json()["results"])
    assert any(x["kind"] == "plugins" and x["id"] == "mcp:repo-stats" for x in alice.get("/api/search", params={"q": "Repository statistics"}).json()["results"])

    # 11. Settings gating: Alice (plain member) sees user prefs, NOT admin settings; Owner sees admin settings!
    assert any(x["kind"] == "settings" and x["id"] == "pref:spotlight_shortcut" for x in alice.get("/api/search", params={"q": "Spotlight"}).json()["results"])
    assert not any(x["subtype"] == "admin_setting" for x in alice.get("/api/search", params={"q": "work2.exec_url"}).json()["results"])
    owner_settings = owner.get("/api/search", params={"q": "work2.exec_url"}).json()
    assert any(x["kind"] == "settings" and x["subtype"] == "admin_setting" and "work2.exec_url" in x["subtitle"] for x in owner_settings["results"])

    # 12. Ensure NO plaintext index file was written to disk under data_dir
    for p in cfg.data_dir.rglob("*"):
        if p.is_file():
            assert "search" not in p.name.lower()


def test_cross_user_cross_org_and_acl_isolation(owner, app, st):
    _enable_work2(owner)
    alice = make_user(owner, app, "alice_iso@example.test")
    bob = make_user(owner, app, "bob_iso@example.test")
    gina = make_user(owner, app, "gina_iso@example.test")

    alice_uid = alice.get("/api/me").json()["user"]["id"]
    bob_uid = bob.get("/api/me").json()["user"]["id"]
    gina_uid = gina.get("/api/me").json()["user"]["id"]

    with st.db.session(write=True) as s:
        from semechka.models import User, UserOverride
        for uid_ in (alice_uid, bob_uid, gina_uid):
            ov = s.get(UserOverride, uid_) or UserOverride(user_id=uid_, grants=[], denies=[])
            ov.grants = sorted(set((ov.grants or []) + ["mode.work"]))
            s.add(ov)

        # Two separate organisations: Acme (alice=ws_admin, bob=member without ws access), Globex (gina=owner)
        acme = T.create_org(s, "", "AcmeIso", owner_id=alice_uid)
        T.add_member(s, Authz(s, alice_uid), acme.id, bob_uid, ["member"])
        globex = T.create_org(s, "", "GlobexIso", owner_id=gina_uid)

        # Alice creates restricted & private workspace files
        az_a = Authz(s, alice_uid)
        ws_priv = T.create_workspace(s, az_a, acme.id, "Alice Private Workspace")
        files_svc.create_file(st, s, az_a, ws_priv.id, "top_secret_merger_plan.txt", b"confidential")

        ws_shared = T.create_workspace(s, az_a, acme.id, "Shared Workspace", visibility="shared")
        T.set_workspace_member(s, az_a, ws_shared.id, "user", bob_uid, "viewer")
        files_svc.create_file(st, s, az_a, ws_shared.id, "public_handbook.txt", b"handbook")
        restricted_f, _ = files_svc.create_file(st, s, az_a, ws_shared.id, "restricted_payroll_2026.csv", b"salary")
        restricted_f.restricted = True

        # Gina creates Globex workspace file + Globex skill
        az_g = Authz(s, gina_uid)
        ws_globex = T.create_workspace(s, az_g, globex.id, "Globex Vault")
        files_svc.create_file(st, s, az_g, ws_globex.id, "globex_blueprint.txt", b"globex")
        s.add(WorkSkill(
            scope="org", org_id=globex.id, name="globex-only-skill",
            title="Globex Exclusive Skill", description="Secret Globex workflow",
            body_enc=st.vault.encrypt("globex_skill_secret", f"org:{globex.id}:content"), enabled=True,
        ))

        # Alice creates Chat, Work v2 profile, project, conversation, message, artifact, attachment, media
        from semechka import services
        p_alice = services.load_principal(s, s.get(User, alice_uid))
        wp = P.create_profile(st, s, p_alice, name="Alice Secret Profile")
        sc = P.for_user(st, s, p_alice, wp.id)
        pj = P.create_project(st, s, sc, name="Alice Secret Project", brief="alice_unique_brief_token")
        wc = P.create_conversation(st, s, p_alice, profile_id=wp.id, project_id=pj.id, title="Alice Work Secret")
        P.append_message(st, s, wc, role="user", text="alice_work_msg_secret")
        P.save_artifact(st, s, org_id=wp.org_id, owner_user_id=alice_uid, profile_id=wp.id, project_id=pj.id,
                        run_id=None, conversation_id=wc.id, title="Alice Secret Deliverable", kind="report",
                        mime="text/plain", data=b"alice_artifact_secret_payload")
        attachments_svc.store(st, s, alice_uid, "alice_private_att.txt", b"alice_att_secret", ephemeral=False)
        s.add(MediaAsset(user_id=alice_uid, kind="image", model_id="m_x", mime="image/png", size=100,
                         prompt_enc=st.vault.encrypt("alice_media_secret_prompt", "media"), params_enc=""))
        s.commit()

    # Alice also creates a Chat conversation
    mid = alice.get("/api/chat/models").json()[0]["id"]
    c_alice = alice.post("/api/chat/conversations", json={"model_id": mid}).json()["id"]
    alice.stream(f"/api/chat/conversations/{c_alice}/generate", {"mode": "send", "content": "alice_chat_msg_secret", "model_id": mid})
    alice.patch(f"/api/chat/conversations/{c_alice}", json={"title": "Alice Chat Secret"})

    # Bob (same org Acme, viewer in Shared Workspace) can see public_handbook.txt ONLY:
    assert any(x["title"] == "public_handbook.txt" for x in bob.get("/api/search", params={"q": "public_handbook"}).json()["results"])
    for forbidden_needle in (
        "top_secret_merger_plan",
        "restricted_payroll_2026",
        "globex_blueprint",
        "Globex Exclusive Skill",
        "Alice Chat Secret",
        "alice_chat_msg_secret",
        "Alice Work Secret",
        "alice_work_msg_secret",
        "Alice Secret Project",
        "alice_unique_brief_token",
        "Alice Secret Deliverable",
        "alice_artifact_secret_payload",
        "alice_private_att",
        "alice_media_secret_prompt",
    ):
        res = bob.get("/api/search", params={"q": forbidden_needle}).json()
        assert res["results"] == [], f"Bob leaked {forbidden_needle}: {res['results']}"

    # Gina (different org Globex) sees Globex items, NEVER Acme or Alice items:
    assert any(x["title"] == "globex_blueprint.txt" for x in gina.get("/api/search", params={"q": "globex_blueprint"}).json()["results"])
    assert bob.get("/api/search", params={"q": "globex_blueprint"}).json()["results"] == []
    assert gina.get("/api/search", params={"q": "public_handbook"}).json()["results"] == []

    # Model grant isolation: deny fake-small for Bob, allow fake-other
    items = owner.get("/api/admin/models").json()["items"]
    m_small = next(m for m in items if m["real_id"] == "fake-small")["id"]
    m_other = next(m for m in items if m["real_id"] == "fake-other")["id"]
    owner.patch(f"/api/admin/models/{m_other}", json={"enabled": True})
    owner.put(f"/api/admin/models/{m_other}/grants", json={"grants": [{"subject_type": "role", "subject_id": "member", "effect": "allow"}]})
    owner.put(f"/api/admin/models/{m_small}/grants", json={"grants": [
        {"subject_type": "role", "subject_id": "member", "effect": "allow"},
        {"subject_type": "user", "subject_id": bob_uid, "effect": "deny"},
    ]})
    owner.patch(f"/api/admin/models/{m_small}", json={"alias": "Denied Small Model"})
    owner.patch(f"/api/admin/models/{m_other}", json={"alias": "Allowed Other Model"})

    assert not any(x["id"] == f"model:{m_small}" for x in bob.get("/api/search", params={"q": "Denied Small Model"}).json()["results"])
    assert any(x["id"] == f"model:{m_other}" for x in bob.get("/api/search", params={"q": "Allowed Other Model"}).json()["results"])


def test_empty_query_types_filter_limit_and_refresh(owner, app):
    alice = make_user(owner, app, "alice_q@example.test")
    mid = alice.get("/api/chat/models").json()[0]["id"]
    cid = alice.post("/api/chat/conversations", json={"model_id": mid}).json()["id"]
    alice.patch(f"/api/chat/conversations/{cid}", json={"title": "Weekly Planning Thread"})
    alice.stream(f"/api/chat/conversations/{cid}/generate", {"mode": "send", "content": "Review weekly milestones", "model_id": mid})

    # Empty query returns quick-recent results and full category counts
    r = alice.get("/api/search", params={"q": "", "limit": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["query"] == ""
    assert isinstance(body["elapsed_ms"], (int, float))
    assert len(body["results"]) <= 5
    assert body["counts"]["conversations"] >= 1
    assert body["counts"]["messages"] >= 1
    assert body["counts"]["settings"] >= 1

    # Category types filtering
    r_conv = alice.get("/api/search", params={"q": "weekly", "types": "conversations"}).json()
    assert len(r_conv["results"]) >= 1
    assert all(x["kind"] == "conversations" for x in r_conv["results"])
    # Counts still reflect matches across categories before types filter
    assert r_conv["counts"]["messages"] >= 1

    r_multi = alice.get("/api/search", params={"q": "weekly", "types": "conversations,messages"}).json()
    kinds = {x["kind"] for x in r_multi["results"]}
    assert kinds == {"conversations", "messages"}

    # Explicit refresh endpoint invalidates caller cache cleanly
    ref = alice.post("/api/search/refresh")
    assert ref.status_code == 200
    assert ref.json()["ok"] is True

    # Invalid/unknown type returns empty results cleanly
    r_none = alice.get("/api/search", params={"q": "weekly", "types": "unknown_category"}).json()
    assert r_none["results"] == []
