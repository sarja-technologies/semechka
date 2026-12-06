"""Tests for Semechka 0.25.0 Stream B1:
- Personalisation schema on GET/PATCH /api/me, explicit null clearing, and reset endpoints
- WCAG contrast & CSS injection safety via theme_svc.validate_user_personalisation_colors
- Admin policy enforcement (403 on restricted mutations + runtime clamping/ignoring)
- User background image upload & auth-gated serving (PNG/WebP/JPEG only, <= 2 MB)
- Work fallback defaults (model, subagent models, reasoning, permission mode ceiling, disabled tools union, research depth cap)
"""
from __future__ import annotations

import colorsys
import io
import struct
import zlib

from sqlalchemy import select

from semechka import theme_svc
from semechka.models import Backend, Model, Role, Team, User
from semechka.models_tenancy import Org
from semechka.work import gate, runner, runs
from semechka.work import settings as wsettings
from semechka.work.models import WkAgent, WkRun, WorkConversation, WorkProfile, WorkProject

from .conftest import Api, make_user
from .test_work2_models import ids, meminfo, principal, reset, router_url, spark, wapp  # noqa: F401
from .test_work2_profiles import enable_work

BASE = "/api/work/v2"

# Minimal valid 1x1 PNG, JPEG, and WebP payloads
def _make_png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"


def _is_purple(hex_color: str) -> bool:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    hue, s, v = colorsys.rgb_to_hsv(r, g, b)
    return 250.0 <= hue * 360.0 <= 335.0 and s > 0.12 and v > 0.2


def _setup_work_world(wapp, st):
    enable_work(wapp)
    m = ids(st)
    reset(st, loaded=["qwen3.6-35b-a3b", "qwen3-4b-instruct-2507", "gemma-4-26b-a4b"])
    assert wapp.put("/api/admin/settings/work2.max_mode", json={"value": "full"}).status_code == 200
    return m


def _grant_work_to_member(st) -> None:
    with st.db.session(write=True) as s:
        r = s.get(Role, "member")
        if r is not None and "mode.work" not in (r.grants or []):
            r.grants = [*(r.grants or []), "mode.work"]
            s.flush()


# --------------------------------------------------------------------------------------------------------------------------
# 1. Contrast, Presets & Swatches
# --------------------------------------------------------------------------------------------------------------------------
def test_presets_and_swatches_are_non_purple_and_wcag_compliant():
    assert len(theme_svc.BG_PRESETS) >= 4
    assert len(theme_svc.ACCENT_SWATCHES) >= 4
    light = theme_svc.preset("light")
    dark = theme_svc.preset("dark")
    graphite = theme_svc.preset("graphite")
    for p in theme_svc.BG_PRESETS:
        assert "gradient" not in str(p).lower()
        assert not _is_purple(p["light"]) and not _is_purple(p["dark"])
        for surface_val in (light,):
            assert theme_svc.contrast(surface_val["fg"], p["light"], p["light"]) >= 4.5
        for surface_val in (dark, graphite):
            assert theme_svc.contrast(surface_val["fg"], p["dark"], p["dark"]) >= 4.5
    for sw in theme_svc.ACCENT_SWATCHES:
        assert not _is_purple(sw["light"]) and not _is_purple(sw["dark"])
        assert theme_svc.contrast(sw["light"], light["bg"]) >= 4.5
        assert theme_svc.contrast(sw["light"], light["card-bg"]) >= 4.5
        assert theme_svc.contrast(sw["dark"], dark["bg"]) >= 4.5
        assert theme_svc.contrast(sw["dark"], dark["card-bg"]) >= 4.5
        assert theme_svc.contrast(sw["dark"], graphite["bg"]) >= 4.5
        assert theme_svc.contrast(sw["dark"], graphite["card-bg"]) >= 4.5


def test_contrast_validation_rejects_low_contrast_and_injection(owner):
    # Low-contrast accent on default light theme
    r = owner.patch("/api/me", json={"accent_color": "#EAEAEA"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "contrast_error"

    # Low-contrast user bubble, assistant bg, chat bg, sidebar bg
    for field, bad_hex in (
        ("user_bubble_color", "#1F1F1F"),
        ("assistant_bg_color", "#202020"),
        ("chat_bg_color", "#171717"),
        ("sidebar_bg_color", "#222222"),
    ):
        resp = owner.patch("/api/me", json={field: bad_hex})
        assert resp.status_code == 422, (field, resp.text)

    # CSS injection / invalid / transparent colours rejected
    for bad_css in ("#112233; color: red", "url(https://evil.test/x.png)", "rgba(11, 110, 105, 0.4)"):
        resp = owner.patch("/api/me", json={"accent_color": bad_css})
        assert resp.status_code == 422

    # Valid rgb(...) / lowercase hex normalised cleanly to #RRGGBB
    ok = owner.patch("/api/me", json={
        "accent_color": "rgb(11, 110, 105)",
        "user_bubble_color": "#e8eceb",
        "assistant_bg_color": "#f5f5f4",
        "chat_bg_color": "#ffffff",
        "sidebar_bg_color": "#f3f4f6",
    })
    assert ok.status_code == 200, ok.text
    resolved = owner.get("/api/me").json()["ui"]["personalisation"]["resolved"]
    assert resolved["accent_color"] == "#0B6E69"
    assert resolved["user_bubble_color"] == "#E8ECEB"
    assert resolved["assistant_bg_color"] == "#F5F5F4"
    assert resolved["chat_bg_color"] == "#FFFFFF"
    assert resolved["sidebar_bg_color"] == "#F3F4F6"

    # Direct helper checks both light and dark when fallback_values is provided (system theme)
    cleaned, errs = theme_svc.validate_user_personalisation_colors(
        theme_svc.preset("light"),
        {"chat_bg_color": "#FFFFFF"},
        fallback_values=theme_svc.preset("dark"),
    )
    assert errs and "chat_bg_color" not in cleaned


# --------------------------------------------------------------------------------------------------------------------------
# 2. Full Schema, Null Clearing, Reset, Validation, Shortcuts
# --------------------------------------------------------------------------------------------------------------------------
def test_me_personalisation_all_fields_null_clear_and_reset(wapp, st, app):
    m = _setup_work_world(wapp, st)
    chat_m = m["qwen3-4b-instruct-2507"]
    work_m = m["qwen3.6-35b-a3b"]
    res_m = m["gemma-4-26b-a4b"]

    payload = {
        "display_name": "Olga Custom",
        "theme": "dark",
        "accent_color": "#6CC3B9",
        "user_bubble_color": "#2B3232",
        "user_align": "left",
        "assistant_appearance": "card",
        "assistant_bg_color": "#202424",
        "chat_bg_color": "#191919",
        "chat_bg_image": "preset:paper-warm",
        "chat_bg_scrim": 0.85,
        "sidebar_bg_color": "#151515",
        "sidebar_collapsed": True,
        "sidebar_width": 320,
        "density": "compact",
        "font_size": 16,
        "conversation_width": "wide",
        "reduced_motion": "on",
        "landing_mode": "work",
        "default_model_chat": chat_m,
        "default_model_work": work_m,
        "default_reasoning": "high",
        "default_permission_mode": "full",
        "default_disabled_tools": ["browser", "image_gen"],
        "default_research_depth": "deep",
        "default_subagent_models": {"research": res_m, "subagent": chat_m},
        "notifications": {"work_complete": False, "sound": True},
        "spotlight_shortcut": "Alt+Space",
        "shortcuts": {"new_chat": "Ctrl+Shift+Y"},
        "enter_sends": False,
        "prompt_history": True,
        "show_tech": True,
        "picker": {"view": "detailed", "sort": "name"},
        "favourite_models": [work_m, chat_m],
        "web_search": "on",
    }
    r = wapp.patch("/api/me", json=payload)
    assert r.status_code == 200, r.text

    me = wapp.get("/api/me").json()
    assert me["user"]["display_name"] == "Olga Custom"
    ui = me["ui"]
    assert ui["home"] == "work"
    assert ui["density"] == "compact"
    assert ui["sidebar_collapsed"] is True
    assert ui["default_models"]["text"] == chat_m
    assert ui["spotlight_shortcut"] == "Alt+Space"

    pers = ui["personalisation"]
    res = pers["resolved"]
    assert res["theme"] == "dark"
    assert res["accent_color"] == "#6CC3B9"
    assert res["user_align"] == "left"
    assert res["assistant_appearance"] == "card"
    assert res["chat_bg_image"] == "preset:paper-warm"
    assert res["chat_bg_scrim"] == 0.85
    assert res["sidebar_width"] == 320
    assert res["font_size"] == 16
    assert res["conversation_width"] == "wide"
    assert res["reduced_motion"] == "on"
    assert res["landing_mode"] == "work"
    assert res["default_model_chat"] == chat_m
    assert res["default_model_work"] == work_m
    assert res["default_reasoning"] == "high"
    assert res["default_permission_mode"] == "full"
    assert res["default_disabled_tools"] == ["browser", "image_gen"]
    assert res["default_research_depth"] == "deep"
    assert res["default_subagent_models"] == {"research": res_m, "subagent": chat_m}
    assert res["notifications"]["work_complete"] is False and res["notifications"]["sound"] is True
    assert res["shortcuts"]["spotlight"] == "Alt+Space"
    assert res["shortcuts"]["new_chat"] == "Ctrl+Shift+Y"

    # Explicit null clears individual keys (including density & show_tech)
    r_null = wapp.patch("/api/me", json={"density": None, "show_tech": None, "landing_mode": None, "font_size": None})
    assert r_null.status_code == 200
    me2 = wapp.get("/api/me").json()
    assert "density" not in me2["user"]["prefs"]
    assert "show_tech" not in me2["user"]["prefs"]
    assert me2["ui"]["density"] == "comfortable"
    assert me2["ui"]["home"] == "chat"
    assert me2["ui"]["personalisation"]["resolved"]["font_size"] == 14

    # Partial reset keeps untouched prefs and display_name
    r_part = wapp.post("/api/me/prefs/reset", json={"keys": ["accent_color", "default_reasoning"]})
    assert r_part.status_code == 200
    p_after = r_part.json()["user"]["prefs"]
    assert "accent_color" not in p_after and "default_reasoning" not in p_after
    assert p_after["theme"] == "dark"
    assert r_part.json()["user"]["display_name"] == "Olga Custom"

    # Full reset via DELETE /api/me/prefs clears all personalisation keys, keeps display_name
    r_del = wapp.delete("/api/me/prefs")
    assert r_del.status_code == 200
    d_body = r_del.json()
    assert d_body["user"]["display_name"] == "Olga Custom"
    assert d_body["user"]["prefs"] == {"spotlight_shortcut": "Ctrl+Space"}
    assert d_body["ui"]["theme"]["active"] == "light"


def test_validation_bounds_shortcuts_and_model_checks(wapp, st):
    m = _setup_work_world(wapp, st)
    # Invalid bounds / enums -> 422
    for bad in (
        {"font_size": 12},
        {"font_size": 19},
        {"sidebar_width": 180},
        {"sidebar_width": 500},
        {"conversation_width": "huge"},
        {"chat_bg_scrim": 0.4},
        {"chat_bg_scrim": 0.99},
        {"chat_bg_image": "https://evil.test/bg.png"},
        {"chat_bg_image": "preset:does-not-exist"},
        {"chat_bg_image": "/api/me/backgrounds/other/0123456789abcdef01234567.png"},
        {"default_disabled_tools": ["rm_rf"]},
        {"shortcuts": {"new_chat": "Delete"}},
        {"shortcuts": {"unknown_act": "Ctrl+J"}},
    ):
        assert wapp.patch("/api/me", json=bad).status_code == 422, bad

    # Duplicate shortcut combo -> 422
    assert wapp.patch("/api/me", json={"shortcuts": {"new_chat": "Ctrl+Space"}}).status_code == 422

    # Synchronise shortcuts["spotlight"] -> spotlight_shortcut
    assert wapp.patch("/api/me", json={"shortcuts": {"spotlight": "Ctrl+K"}}).status_code == 200
    me = wapp.get("/api/me").json()
    assert me["user"]["prefs"]["spotlight_shortcut"] == "Ctrl+K"
    assert me["ui"]["spotlight_shortcut"] == "Ctrl+K"

    # Disabled model rejected even for owner; non-work-ready model rejected for default_model_work
    with st.db.session(write=True) as s:
        b = s.execute(select(Backend)).scalars().first()
        dis = Model(backend_id=b.id, real_id="disabled-model", alias="Disabled", enabled=False, available=True,
                    capabilities={"chat": True, "tools": True, "context": 32768})
        small = Model(backend_id=b.id, real_id="tiny-chat", alias="Tiny", enabled=True, available=True,
                      capabilities={"chat": True, "tools": False, "context": 4096})
        s.add_all([dis, small])
        s.flush()
        dis_id, small_id = dis.id, small.id
    assert wapp.patch("/api/me", json={"default_model_chat": dis_id}).status_code == 422
    assert wapp.patch("/api/me", json={"default_model_work": small_id}).status_code == 422
    assert wapp.patch("/api/me", json={"default_subagent_models": {"research": small_id}}).status_code == 422
    assert wapp.patch("/api/me", json={"default_model_chat": m["qwen3-4b-instruct-2507"]}).status_code == 200


# --------------------------------------------------------------------------------------------------------------------------
# 3. Admin Policy Enforcement (Write 403 + Runtime Clamping/Ignoring)
# --------------------------------------------------------------------------------------------------------------------------
def test_admin_policies_block_writes_and_clamp_stored_prefs(wapp, st, app):
    m = _setup_work_world(wapp, st)
    bob = make_user(wapp, app, "bob@example.test", role="member")
    # Without mode.work permission, setting landing_mode="work" is denied (403)
    assert bob.patch("/api/me", json={"landing_mode": "work"}).status_code == 403
    _grant_work_to_member(st)
    chat_m = m["qwen3-4b-instruct-2507"]
    work_m = m["qwen3.6-35b-a3b"]
    owner_id = wapp.get("/api/me").json()["user"]["id"]

    # Bob first saves personalisation while all policies allow it
    assert bob.patch("/api/me", json={
        "theme": "dark",
        "accent_color": "#6CC3B9",
        "chat_bg_color": "#191919",
        "chat_bg_image": "preset:slate-mist",
        "density": "compact",
        "font_size": 17,
        "conversation_width": "wide",
        "landing_mode": "work",
        "default_model_chat": chat_m,
        "default_model_work": work_m,
        "default_reasoning": "high",
        "default_permission_mode": "full",
        "default_disabled_tools": ["browser"],
        "default_research_depth": "deep",
    }).status_code == 200

    # Admin tightens every policy + caps max_mode=auto and max_research_depth=standard (and role=quick!)
    for key, val in (
        ("theme.user_choice", False),
        ("theme.user_accent", False),
        ("theme.user_background", False),
        ("theme.user_background_image", False),
        ("theme.user_typography", False),
        ("nav.user_home", False),
        ("models.user_defaults", False),
        ("work2.user_defaults", False),
        ("work2.max_mode", "auto"),
        ("work2.max_research_depth", "standard"),
    ):
        assert wapp.put(f"/api/admin/settings/{key}", json={"value": val}).status_code == 200

    # Mutating any restricted category now returns 403
    assert bob.patch("/api/me", json={"theme": "light"}).status_code == 403
    for body in (
        {"accent_color": "#0B6E69"},
        {"user_align": "left"},
        {"chat_bg_color": "#FFFFFF"},
        {"chat_bg_image": "preset:paper-warm"},
        {"density": "comfortable"},
        {"font_size": 15},
        {"landing_mode": "chat"},
        {"default_model_chat": chat_m},
        {"default_model_work": work_m},
        {"default_reasoning": "low"},
        {"default_permission_mode": "ask"},
        {"default_disabled_tools": []},
        {"default_research_depth": "quick"},
    ):
        resp = bob.patch("/api/me", json=body)
        assert resp.status_code == 403, (body, resp.text)

    # Runtime ui_config ignores ALL previously stored prefs once policies are tightened
    me = bob.get("/api/me").json()
    ui = me["ui"]
    pers = ui["personalisation"]
    assert pers["policies"] == {
        "theme": False, "accent": False, "background": False, "background_image": False,
        "typography": False, "landing_mode": False, "model_defaults": False, "work_defaults": False,
        "max_mode": "auto", "max_research_depth": "standard",
    }
    assert ui["theme"]["active"] == "light"
    assert ui["home"] == "chat"
    assert ui["density"] == "comfortable"
    assert "text" not in ui["default_models"]
    res = pers["resolved"]
    assert res["accent_color"] is None
    assert res["chat_bg_color"] is None
    assert res["chat_bg_image"] == ""
    assert res["font_size"] == 14
    assert res["conversation_width"] == "normal"
    assert res["default_model_work"] is None
    assert res["default_reasoning"] is None
    assert res["default_permission_mode"] == "ask"
    assert res["default_disabled_tools"] == []
    assert res["default_research_depth"] == "standard"

    # Re-enable work2.user_defaults, keep caps; verify ceiling/depth caps reject over-limit writes & clamp stored prefs
    assert wapp.put("/api/admin/settings/work2.user_defaults", json={"value": True}).status_code == 200
    assert bob.patch("/api/me", json={"default_permission_mode": "full"}).status_code == 403
    assert bob.patch("/api/me", json={"default_research_depth": "deep"}).status_code == 403
    # Bob's previously saved "full" and "deep" are clamped to "auto" and "standard"
    res2 = bob.get("/api/me").json()["ui"]["personalisation"]["resolved"]
    assert res2["default_permission_mode"] == "auto"
    assert res2["default_research_depth"] == "standard"

    # Role-scoped work2.max_research_depth="quick" (note: alphabetically "deep" < "quick" < "standard")
    with st.db.session(write=True) as s:
        st.settings.set(s, owner_id, "work2.max_research_depth", "quick", "role", "member")
    res3 = bob.get("/api/me").json()["ui"]["personalisation"]["resolved"]
    assert res3["default_research_depth"] == "quick"


def test_nav_home_work_choice_and_fallback(wapp, st, app):
    _setup_work_world(wapp, st)
    _grant_work_to_member(st)
    bob = make_user(wapp, app, "homebob@example.test", role="member")
    assert wapp.put("/api/admin/settings/nav.home", json={"value": "work"}).status_code == 200
    assert bob.get("/api/me").json()["ui"]["home"] == "work"
    # Turning work2.enabled off falls back to "chat" cleanly
    assert wapp.put("/api/admin/settings/work2.enabled", json={"value": False}).status_code == 200
    assert bob.get("/api/me").json()["ui"]["home"] == "chat"
    assert bob.patch("/api/me", json={"landing_mode": "work"}).status_code == 403


# --------------------------------------------------------------------------------------------------------------------------
# 4. User Background Uploads
# --------------------------------------------------------------------------------------------------------------------------
def test_background_upload_and_auth_isolation(owner, app, st):
    bob = make_user(owner, app, "bgbob@example.test", role="member")

    for name, payload, mime in (
        ("bg.png", _make_png(), "image/png"),
        ("bg.jpg", _JPEG_BYTES, "image/jpeg"),
        ("bg.webp", _WEBP_BYTES, "image/webp"),
    ):
        up = owner.post("/api/me/backgrounds", files={"file": (name, payload, "application/octet-stream")})
        assert up.status_code == 200, up.text
        url = up.json()["url"]
        got = owner.get(url)
        assert got.status_code == 200 and got.content == payload
        assert got.headers["content-type"].startswith(mime)
        assert got.headers["x-content-type-options"] == "nosniff"
        # Save as chat_bg_image
        assert owner.patch("/api/me", json={"chat_bg_image": url}).status_code == 200
        # Bob cannot fetch owner's background
        assert bob.get(url).status_code == 403

    # SVG and arbitrary text rejected (415)
    assert owner.post("/api/me/backgrounds", files={"file": ("x.svg", b"<svg></svg>", "image/svg+xml")}).status_code == 415
    assert owner.post("/api/me/backgrounds", files={"file": ("x.txt", b"hello", "text/plain")}).status_code == 415
    # Oversize > 2 MB rejected (413)
    big = _make_png() + (b"\x00" * (2 * 1024 * 1024 + 10))
    assert owner.post("/api/me/backgrounds", files={"file": ("big.png", big, "image/png")}).status_code == 413
    # Invalid / traversal filename -> 404
    uid = owner.get("/api/me").json()["user"]["id"]
    assert owner.get(f"/api/me/backgrounds/{uid}/badname.png").status_code == 404

    # Policy off -> 403
    assert owner.put("/api/admin/settings/theme.user_background_image", json={"value": False}).status_code == 200
    assert owner.post("/api/me/backgrounds", files={"file": ("bg.png", _make_png(), "image/png")}).status_code == 403


# --------------------------------------------------------------------------------------------------------------------------
# 5. Work Backend Fallback Chain
# --------------------------------------------------------------------------------------------------------------------------
def test_work_fallback_chain_models_reasoning_mode_tools_and_depth(wapp, st):
    m = _setup_work_world(wapp, st)
    lead_m = m["qwen3.6-35b-a3b"]
    sub_m = m["qwen3-4b-instruct-2507"]
    res_m = m["gemma-4-26b-a4b"]

    assert wapp.patch("/api/me", json={
        "default_model_work": lead_m,
        "default_subagent_models": {"research": res_m, "subagent": sub_m},
        "default_reasoning": "high",
        "default_permission_mode": "full",
        "default_disabled_tools": ["browser", "web_fetch", "python"],
        "default_research_depth": "deep",
    }).status_code == 200

    # Create profile/project/conversation with NO overrides (and profile tool_prefs disabling web_search)
    prof = wapp.post(f"{BASE}/profiles", json={
        "name": "FallbackProf",
        "tool_prefs": {"disabled": ["web_search"]},
    }).json()
    pj = wapp.post(f"{BASE}/profiles/{prof['id']}/projects", json={"name": "FallbackProj"}).json()
    conv = wapp.post(f"{BASE}/conversations", json={
        "profile_id": prof["id"], "project_id": pj["id"], "title": "FallbackConv",
    }).json()

    # 1) work/settings.py resolve() reports "from": "account" when inherited from User.prefs
    auto = wapp.get(f"{BASE}/models/auto", params={"profile_id": prof["id"], "project_id": pj["id"]}).json()
    assert auto["setting"]["from"] == "account" and auto["setting"]["model"]["id"] == lead_m
    assert auto["setting"]["reasoning"]["from"] == "account"
    assert auto["inherited"]["from"] == "account"

    # Profile override beats account
    wapp.patch(f"{BASE}/profiles/{prof['id']}", json={"model_prefs": {"orchestrator": sub_m, "reasoning": "low"}})
    auto2 = wapp.get(f"{BASE}/models/auto", params={"profile_id": prof["id"], "project_id": pj["id"]}).json()
    assert auto2["setting"]["from"] == "profile" and auto2["setting"]["model"]["id"] == sub_m
    assert auto2["setting"]["reasoning"]["from"] == "profile"

    # Reset profile model_prefs back to empty for runs.py checks
    wapp.patch(f"{BASE}/profiles/{prof['id']}", json={"model_prefs": {}})

    # 2) capabilities unions profile.tool_prefs.disabled + user default_disabled_tools
    caps = wapp.get(f"{BASE}/capabilities", params={"profile_id": prof["id"]}).json()
    assert caps["browser"] is False
    assert caps["academic_search"] is False
    assert caps["web_search"] is False  # profile-disabled cannot be re-enabled by user

    # 3) runs.choose_model, runs.reasoning_for, gate.effective_mode, runs.effective_research_depth
    with st.db.session(write=True) as s:
        p = principal(s)
        u = s.get(User, p.user_id)
        prof_row = s.get(WorkProfile, prof["id"])
        proj_row = s.get(WorkProject, pj["id"])
        conv_row = s.get(WorkConversation, conv["id"])

        assert runs.choose_model(st, s, p, "lead", conv_row).id == lead_m
        assert runs.choose_model(st, s, p, "research", conv_row).id == res_m
        assert runs.choose_model(st, s, p, "coding", conv_row).id == sub_m

        # effective_mode when all three are None -> user default, clamped by ceiling
        assert gate.effective_mode(st, s, p, profile_mode=None, project_mode=None, conversation_mode=None) == "full"
        st.settings.set(s, u.id, "work2.max_mode", "auto", "deployment", "")
        assert gate.effective_mode(st, s, p, profile_mode=None, project_mode=None, conversation_mode=None) == "auto"

        # effective_research_depth chain + max_research_depth cap
        assert runs.effective_research_depth(st, s, p, conv_row, prof_row) == "deep"
        st.settings.set(s, u.id, "work2.max_research_depth", "standard", "deployment", "")
        assert runs.effective_research_depth(st, s, p, conv_row, prof_row) == "standard"

        # new_run picks up deep/auto strategy & reasoning_for reads account default
        st.settings.set(s, u.id, "work2.max_research_depth", "deep", "deployment", "")
        run_row = runs.new_run(st, s, user=u, principal=p, conv=conv_row, goal="Test fallback")
        assert run_row.budget["strategy"] == "deep"
        info = runs.choose_model(st, s, p, "lead", run_row)
        expected_r = runs.fit_reasoning("high", info.caps.reasoning_levels)
        assert runs.reasoning_for(s, run_row, info, st=st) == expected_r

        # runner._boot_info uses union of profile.tool_prefs.disabled + user default_disabled_tools and capped depth
        lead = runs.lead_of(s, run_row.id)
        lead.lease_epoch = 1
        s.flush()
        from types import SimpleNamespace
        fake_sup = SimpleNamespace(st=st)
        ar = runner.AgentRunner(fake_sup, lead.id, 1)
        boot = ar._boot_info(s)
        assert boot["research_depth"] == "deep"
        assert "web_search" in boot["disabled"]
        assert "browser_open" in boot["disabled"]
        assert "fetch_url" in boot["disabled"]
        assert "run_python" in boot["disabled"]

        # Disabling work2.user_defaults suppresses account reasoning/depth/tools/mode
        st.settings.set(s, u.id, "work2.user_defaults", False, "deployment", "")
        assert runs.reasoning_for(s, run_row, info, st=st) is None
        assert gate.effective_mode(st, s, p, profile_mode=None, project_mode=None, conversation_mode=None) == "ask"
        assert runs.effective_research_depth(st, s, p, conv_row, prof_row) == "standard"
        boot2 = ar._boot_info(s)
        assert boot2["disabled"] == ["web_search"]
