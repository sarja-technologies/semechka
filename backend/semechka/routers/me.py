from __future__ import annotations

import hashlib
import re

from fastapi import APIRouter, Body, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import audit, services, theme_svc
from ..deps import Ctx, abegin_write, audit_ctx, current, mfa_required_for
from ..models import Model, Role, Team
from ..models_tenancy import OrgMember
from ..work import gate as work_gate
from ..work.contracts import MODE_ORDER, narrow

LABELS = {"agents": "Assistants", "knowledge": "Knowledge", "code": "Code"}  # 'agents' is the stored id; it has no tools

router = APIRouter(prefix="/api")

THEME_CHOICES = ["light", "dark", "graphite", "custom", "system"]  # system: Light or Dark following the device
UI_FLAGS = ["sidebar", "search", "folders", "pinning", "history_grouping", "model_chooser", "model_names", "model_meta",
            "quantization", "context_size", "gen_params", "tool_indicators", "image_gen", "video_gen", "file_upload",
            "retention_notice", "help_links", "org_branding", "mode_selector", "technical_drawer"]
PAGES = ("knowledge", "agents", "code", "usage", "help")  # secondary pages; chat, image and video share one thread


def retention_text(days: int) -> str:
    """The notice says exactly what the retention policy does (the sweep deletes at this age)."""
    if days == 0:
        return "Conversations are not saved."
    if days < 0:
        return "Conversations are kept until you delete them."
    return f"Conversations are deleted automatically {days} day{'s' if days != 1 else ''} after they start."


def operations(ctx_s, st, p, g, modes: dict) -> dict:
    """Which kinds of turn the composer may offer, enforced again by the API on every request."""
    chat = modes["chat"]
    vision_ok = chat["enabled"] and bool(services.accessible_models(ctx_s, p, st, "vision"))
    out = {"text": {"enabled": chat["enabled"], "reason": chat["reason"]},
           "vision": {"enabled": vision_ok and bool(g("chat.attachments") and p.can("chat.attach") and g("ui.file_upload")),
                      "reason": "" if vision_ok else "No model available to you can read images."}}
    for k in ("image", "video"):
        st_k = modes[k]
        shown = g(f"ui.{k}_gen")
        out[k] = {"enabled": bool(st_k["enabled"] and shown),
                  "reason": st_k["reason"] if not st_k["enabled"] else ("" if shown else "Hidden by your administrator.")}
    out["code"] = {"enabled": modes["code"]["enabled"], "reason": modes["code"]["reason"]}
    out["work"] = {"enabled": modes["work"]["enabled"], "reason": modes["work"]["reason"]}  # the Work navigation entry
    from .. import studio_svc
    out["openjutsu"] = studio_svc.availability(st, ctx_s, p, modes["video"])  # the OpenJutsu Studio navigation entry (an editing model the person may use)
    from .. import imajutsu_svc
    out["imajutsu"] = imajutsu_svc.availability(st, ctx_s, p, modes["image"])  # the Imajutsu navigation entry (an image model with txt2img or edit the person may use)
    keep = bool(g("chat.attachments") and g("ui.file_upload") and p.can("chat.attach")) or modes["image"]["enabled"] or modes["video"]["enabled"]   # same rule as media_assets.library_ok
    out["editor"] = {"enabled": keep, "reason": "Adding pictures and videos is turned off for you by your administrator."}   # the Video Editor navigation entry (it works on files in the Library)
    from .. import studio3d_svc
    out["studio3d"] = studio3d_svc.availability(st, ctx_s, p, modes)  # the 3D Studio entry under Experiments (a Studio3D service is set up and the person may use generated media)
    from .. import media_extras
    out["extras"] = media_extras.availability(st, ctx_s, p, modes)  # the Experimental Audio / Tools / 3D groups (tools an administrator enabled for this person)
    return out


SPOTLIGHT_SHORTCUTS = ("Ctrl+Space", "Alt+Space", "Ctrl+Shift+Space", "Ctrl+K", "Meta+Space")
SHORTCUT_ACTIONS = ("spotlight", "new_chat", "new_work", "toggle_sidebar", "toggle_panel", "mode_switch")
DEFAULT_SHORTCUTS: dict[str, str] = {
    "spotlight": "Ctrl+Space",
    "new_chat": "Ctrl+Shift+O",
    "new_work": "Ctrl+Shift+W",
    "toggle_sidebar": "Ctrl+Shift+S",
    "toggle_panel": "Ctrl+Shift+P",
    "mode_switch": "Ctrl+M",
}
_SHORTCUT_RX = re.compile(
    r"^(?:Ctrl|Alt|Meta)(?:\+(?:Shift|Alt))?\+(?:Space|Enter|Tab|Slash|Period|Comma|Backslash|[A-Z0-9]|F(?:[1-9]|1[0-2])|[/\\.,])$"
)
PICKER_CHOICES = {"view": ("compact", "detailed"), "group_by": ("groups", "family", "capability", "engine", "size", "none"),
                  "sort": ("custom", "name", "size_desc", "size_asc", "context")}
NOTIFICATION_KEYS = ("work_complete", "approvals", "errors", "sound", "desktop")
DEFAULT_NOTIFICATIONS: dict[str, bool] = {
    "work_complete": True, "approvals": True, "errors": True, "sound": False, "desktop": False,
}
WORK_REASONING_CHOICES = ("default", "on", "off", "low", "medium", "high", "xhigh", "max")
PERSONALISATION_KEYS: tuple[str, ...] = (
    "theme", "accent_color", "user_bubble_color", "user_align", "assistant_appearance", "assistant_bg_color",
    "chat_bg_color", "chat_bg_image", "chat_bg_scrim", "sidebar_bg_color", "sidebar_collapsed", "sidebar_width",
    "density", "font_size", "conversation_width", "reduced_motion", "landing_mode",
    "default_model_chat", "default_model_work", "default_reasoning", "default_permission_mode",
    "default_disabled_tools", "default_research_depth", "default_subagent_models",
    "notifications", "spotlight_shortcut", "shortcuts", "enter_sends", "prompt_history",
    "show_tech", "picker", "favourite_models", "web_search",
)
_BG_MAX = 2 * 1024 * 1024
_BG_NAME_RX = re.compile(r"^[0-9a-f]{24}\.(png|webp|jpg)$")
_BG_MIME = {"png": "image/png", "webp": "image/webp", "jpg": "image/jpeg"}


def _policy_err(msg: str) -> HTTPException:
    return HTTPException(403, {"code": "policy_restricted", "message": msg})


def _invalid(msg: str, code: str = "invalid") -> HTTPException:
    return HTTPException(422, {"code": code, "message": msg})


def _work_enabled(ctx_s, st, p, g) -> bool:
    return bool(g("modes.work.enabled") and st.settings.deployment(ctx_s, "work2.enabled") and p.can("mode.work"))


def _theme_surfaces(g, active_theme: str) -> tuple[dict[str, str], dict[str, str] | None]:
    if active_theme == "system":
        return theme_svc.preset("light"), theme_svc.preset("dark")
    if active_theme == "custom":
        custom = g("theme.custom")
        if isinstance(custom, dict) and "light" in custom and "dark" in custom:
            return custom["light"], (custom["dark"] if g("theme.follow_system") else None)
        return theme_svc.preset("light"), None
    if active_theme in ("light", "dark", "graphite"):
        return theme_svc.preset(active_theme), None
    return theme_svc.preset("light"), None


def _valid_bg_image(user_id: str | None, value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if value == "":
        return ""
    if value.startswith("preset:"):
        pid = value[7:]
        return value if pid in theme_svc.BG_PRESET_IDS else None
    if user_id and not user_id.startswith("preview:"):
        prefix = f"/api/me/backgrounds/{user_id}/"
        if value.startswith(prefix) and _BG_NAME_RX.fullmatch(value[len(prefix):]):
            return value
    return None


def _resolve_chat_model(s, st, p, model_ref: str | None) -> str | None:
    if not model_ref or not isinstance(model_ref, str):
        return None
    target = services.resolve_model(s, model_ref.strip())
    want_id = target.id if target is not None else model_ref.strip()
    for m, _b in services.accessible_models(s, p, st, "chat"):
        if m.enabled and (m.id == want_id or m.id == model_ref.strip()):
            return m.id
    return None


def _resolve_work_model(s, st, p, model_ref: str | None) -> str | None:
    if not model_ref or not isinstance(model_ref, str):
        return None
    from .. import work_svc
    from ..work import deps2
    try:
        mc = deps2.modelcaps(st)
    except work_gate.WorkError:
        return None
    org_id = work_svc.user_org(s, p.user_id) if p.user_id and not p.user_id.startswith("preview:") else None
    try:
        min_ctx = int(st.settings.deployment(s, "work2.min_context") or 16384)
    except (KeyError, TypeError, ValueError):
        min_ctx = 16384
    want = model_ref.strip()
    for info in mc.list_models(st, s, p, org_id=org_id):
        if want in (info.id, info.real_id):
            m = s.get(Model, info.id)
            if m is not None and m.enabled and info.caps.work_ready and info.caps.context >= min_ctx:
                return info.id
    return None


def default_chat_model(ctx: Ctx) -> str | None:
    """Resolved personal default chat model if permitted and accessible, else org default."""
    s, st, p = ctx.s, ctx.st, ctx.principal
    prefs = ctx.user.prefs or {}
    if st.settings.value_for(s, "models.user_defaults", p) and st.settings.value_for(s, "ui.model_chooser", p):
        chosen = _resolve_chat_model(s, st, p, prefs.get("default_model_chat"))
        if chosen:
            return chosen
    return st.settings.value_for(s, "models.default.chat", p) or None


def theme_config(ctx_s, st, g) -> dict:
    t = theme_svc.bundle_from_settings(g)
    choices = ["light", "dark", "graphite"] + (["custom"] if t.get("custom") else [])
    t["choices"] = choices
    t["tokens"] = theme_svc.token_ids()
    if t["default"] == "custom" and not t.get("custom"):
        t["default"] = "light"
    return t


def ui_config(ctx_s, st, p, *, preview=False, prefs: dict | None = None) -> dict:
    """What this principal's interface looks like. Computed from the same rules the API enforces."""
    g = lambda k: st.settings.value_for(ctx_s, k, p)  # noqa: E731
    pub = st.settings.public_values(ctx_s)
    modes = {m: services.mode_state(ctx_s, p, st, m) for m in services.MODES}
    flags = {k: bool(g(f"ui.{k}")) for k in UI_FLAGS}
    pages = []
    for it in g("nav.items"):
        iid = it["id"]
        if iid not in PAGES or not it.get("enabled", True):
            continue
        if iid in modes:
            state = modes[iid]
            if state.get("code") in ("disabled", "forbidden"):
                continue  # hidden entirely; the API rejects it too
            pages.append({"id": iid, "label": it.get("label") or LABELS.get(iid, iid.title()),
                          "available": state["enabled"], "reason": state["reason"]})
        elif iid == "usage" or (iid == "help" and flags["help_links"]):
            pages.append({"id": iid, "label": it.get("label") or LABELS.get(iid, iid.title()), "available": True, "reason": ""})
    if g("cloud.workspaces.enabled") and services.cloud_open_to(st, ctx_s, p) and p.user_id and not p.user_id.startswith("preview:") and \
            ctx_s.query(OrgMember).filter(OrgMember.user_id == p.user_id, OrgMember.status == "active").first():
        pages.append({"id": "workspaces", "label": "Workspaces", "available": True, "reason": ""})
    if modes["image"]["enabled"] or modes["video"]["enabled"]:
        pages.insert(0, {"id": "library", "label": "Library", "available": True, "reason": ""})
    ops = operations(ctx_s, st, p, g, modes)
    days = g("privacy.chat_retention_days")
    theme = theme_config(ctx_s, st, g)
    prefs = prefs or {}
    active_theme = (prefs.get("theme") if theme["user_choice"] and prefs.get("theme") in
                    (theme["choices"] + ["system"]) else None) or theme["default"]

    # Policies
    pol_theme = bool(theme["user_choice"])
    pol_accent = bool(g("theme.user_accent"))
    pol_bg = bool(g("theme.user_background"))
    pol_bg_img = bool(g("theme.user_background_image"))
    pol_typo = bool(g("theme.user_typography"))
    pol_home = bool(g("nav.user_home"))
    pol_model_defaults = bool(g("models.user_defaults") and flags["model_chooser"])
    pol_work_defaults = bool(g("work2.user_defaults"))
    max_mode = work_gate.ceiling(st, ctx_s, p)
    max_depth = work_gate.max_research_depth(st, ctx_s, p)
    work_ok = _work_enabled(ctx_s, st, p, g)

    # Default models
    defaults = {}
    for op, key in (("text", "chat"), ("vision", "vision"), ("code", "code"), ("image", "image"), ("video", "video")):
        mid = g(f"models.default.{key}")
        if mid:
            defaults[op] = mid
    if pol_model_defaults and prefs.get("default_model_chat"):
        user_chat_m = _resolve_chat_model(ctx_s, st, p, prefs.get("default_model_chat"))
        if user_chat_m:
            defaults["text"] = user_chat_m

    # Home / landing mode
    org_home = g("nav.home") or "chat"
    if pol_home and prefs.get("landing_mode") in ("chat", "work"):
        home = "work" if (prefs["landing_mode"] == "work" and work_ok) else "chat"
    else:
        home = org_home
    if home == "work" and not work_ok:
        home = "chat"

    # Density & sidebar
    density = prefs["density"] if (pol_typo and prefs.get("density") in ("comfortable", "compact")) else g("brand.density")
    sidebar_collapsed = prefs["sidebar_collapsed"] if isinstance(prefs.get("sidebar_collapsed"), bool) else bool(g("nav.sidebar_collapsed"))
    raw_sw = prefs.get("sidebar_width")
    sidebar_width = max(220, min(420, raw_sw)) if (isinstance(raw_sw, int) and not isinstance(raw_sw, bool)) else int(g("layout.sidebar_width"))
    raw_fs = prefs.get("font_size")
    font_size = raw_fs if (pol_typo and isinstance(raw_fs, int) and not isinstance(raw_fs, bool) and 13 <= raw_fs <= 18) else int(g("theme.font_size"))
    conv_width = prefs["conversation_width"] if (pol_typo and prefs.get("conversation_width") in ("narrow", "normal", "wide")) else g("layout.message_width")
    reduced_motion = prefs["reduced_motion"] if prefs.get("reduced_motion") in ("system", "on", "off") else "system"

    # Colors (re-verified against active theme & current policies)
    base_sfc, fb_sfc = _theme_surfaces(g, active_theme)
    raw_colors = {}
    if pol_accent:
        for k in ("accent_color", "user_bubble_color", "assistant_bg_color"):
            if prefs.get(k):
                raw_colors[k] = prefs[k]
    if pol_bg:
        for k in ("chat_bg_color", "sidebar_bg_color"):
            if prefs.get(k):
                raw_colors[k] = prefs[k]
    safe_colors, _ = theme_svc.validate_user_personalisation_colors(base_sfc, raw_colors, fallback_values=fb_sfc)

    user_align = prefs["user_align"] if (pol_accent and prefs.get("user_align") in ("right", "left")) else g("layout.user_align")
    asst_app = prefs["assistant_appearance"] if (pol_accent and prefs.get("assistant_appearance") in ("flat", "card", "tinted")) else "flat"
    bg_image = (_valid_bg_image(p.user_id, prefs.get("chat_bg_image")) or "") if pol_bg_img else ""
    raw_scrim = prefs.get("chat_bg_scrim")
    if pol_bg_img and isinstance(raw_scrim, (int, float)) and not isinstance(raw_scrim, bool):
        bg_scrim = round(max(0.55, min(0.95, float(raw_scrim))), 3)
    else:
        bg_scrim = 0.78

    # Work defaults (resolved against current policies/ceilings)
    res_work_model = _resolve_work_model(ctx_s, st, p, prefs.get("default_model_work")) if pol_model_defaults else None
    res_subagent_models: dict[str, str] = {}
    if pol_model_defaults and isinstance(prefs.get("default_subagent_models"), dict):
        for role_k in ("subagent", "research", "coding", "review"):
            m_id = _resolve_work_model(ctx_s, st, p, prefs["default_subagent_models"].get(role_k))
            if m_id:
                res_subagent_models[role_k] = m_id
    res_reasoning = (prefs.get("default_reasoning")
                     if (pol_work_defaults and work_ok and prefs.get("default_reasoning") in WORK_REASONING_CHOICES)
                     else None)
    raw_perm = prefs.get("default_permission_mode") if (pol_work_defaults and work_ok and prefs.get("default_permission_mode") in MODE_ORDER) else "ask"
    res_perm = narrow(max_mode, raw_perm)
    res_disabled_tools = ([t for t in dict.fromkeys(prefs.get("default_disabled_tools") or [])
                           if isinstance(t, str) and t in work_gate.ALLOWED_DISABLED_TOOLS]
                          if (pol_work_defaults and work_ok) else [])
    raw_depth = prefs.get("default_research_depth") if (pol_work_defaults and work_ok and prefs.get("default_research_depth") in work_gate.DEPTH_ORDER) else "standard"
    res_depth = work_gate.cap_research_depth(raw_depth, max_depth)

    # Notifications & shortcuts
    res_notif = dict(DEFAULT_NOTIFICATIONS)
    if isinstance(prefs.get("notifications"), dict):
        for nk in NOTIFICATION_KEYS:
            if isinstance(prefs["notifications"].get(nk), bool):
                res_notif[nk] = prefs["notifications"][nk]
    res_shortcuts = dict(DEFAULT_SHORTCUTS)
    if isinstance(prefs.get("shortcuts"), dict):
        for sk in SHORTCUT_ACTIONS:
            sv = prefs["shortcuts"].get(sk)
            if isinstance(sv, str) and _SHORTCUT_RX.match(sv):
                res_shortcuts[sk] = sv
    if prefs.get("spotlight_shortcut") in SPOTLIGHT_SHORTCUTS:
        res_shortcuts["spotlight"] = prefs["spotlight_shortcut"]

    brand = {k.split(".", 1)[1]: v for k, v in pub.items() if k.startswith("brand.")}
    if not flags["org_branding"]:
        brand = {**brand, "header_content": "none", "sidebar_brand": False}
    return {
        "brand": brand,
        "theme": {**theme, "active": active_theme},
        "ui": flags,
        "pages": pages,
        "nav": pages,  # 0.2.x name, kept for custom interfaces
        "home": home,
        "modes": modes,
        "operations": ops,
        "default_models": defaults,
        "sidebar_collapsed": sidebar_collapsed, "suggested_prompts": g("nav.suggested_prompts"),
        "density": density,
        "composer": {"attachments": bool(g("chat.attachments") and p.can("chat.attach") and flags["file_upload"]),
                     "attachment_max_mb": g("privacy.attachment_max_mb"),
                     "media_library": bool((g("chat.attachments") and p.can("chat.attach") and flags["file_upload"]) or any((ops.get(k) or {}).get("enabled") for k in ("image", "video"))),
                     "media_upload_max_mb": g("media.upload_max_mb"),
                     "branching": g("chat.branching"), "export": g("chat.export") and p.can("chat.export"),
                     "max_chars": g("chat.max_input_chars"),
                     "ephemeral": bool(g("privacy.ephemeral_allowed") and p.can("chat.ephemeral")),
                     "edit_params": p.can("ops.gen.edit_params") and flags["gen_params"],
                     "delete": bool(g("privacy.user_delete_conversations")),
                     # personal choice first, then the organisation's default
                     "enter_sends": prefs["enter_sends"] if isinstance(prefs.get("enter_sends"), bool) else bool(g("chat.enter_sends")),
                     "prompt_history": prefs["prompt_history"] if isinstance(prefs.get("prompt_history"), bool)
                     else bool(g("chat.prompt_history"))},
        "tech": {"drawer": bool(g("tech.drawer_enabled") and flags["technical_drawer"] and services.has_any_tech(p)),
                 "fields": services.tech_fields_allowed(p) if g("tech.drawer_enabled") else []},
        "retention_days": days,
        "retention": {"days": days, "text": retention_text(days), "show": flags["retention_notice"],
                      "place": g("ui.retention_notice_place")},
        "privacy_notice": pub.get("privacy.notice") or "",
        "spotlight_shortcut": res_shortcuts["spotlight"],
        "personalisation": {
            "policies": {
                "theme": pol_theme,
                "accent": pol_accent,
                "background": pol_bg,
                "background_image": pol_bg_img,
                "typography": pol_typo,
                "landing_mode": pol_home,
                "model_defaults": pol_model_defaults,
                "work_defaults": pol_work_defaults,
                "max_mode": max_mode,
                "max_research_depth": max_depth,
            },
            "resolved": {
                "theme": active_theme,
                "accent_color": safe_colors.get("accent_color"),
                "user_bubble_color": safe_colors.get("user_bubble_color"),
                "user_align": user_align,
                "assistant_appearance": asst_app,
                "assistant_bg_color": safe_colors.get("assistant_bg_color"),
                "chat_bg_color": safe_colors.get("chat_bg_color"),
                "chat_bg_image": bg_image,
                "chat_bg_scrim": bg_scrim,
                "sidebar_bg_color": safe_colors.get("sidebar_bg_color"),
                "sidebar_collapsed": sidebar_collapsed,
                "sidebar_width": sidebar_width,
                "density": density,
                "font_size": font_size,
                "conversation_width": conv_width,
                "reduced_motion": reduced_motion,
                "landing_mode": home,
                "default_model_chat": defaults.get("text"),
                "default_model_work": res_work_model,
                "default_reasoning": res_reasoning,
                "default_permission_mode": res_perm,
                "default_disabled_tools": res_disabled_tools,
                "default_research_depth": res_depth,
                "default_subagent_models": res_subagent_models,
                "notifications": res_notif,
                "shortcuts": res_shortcuts,
            },
            "presets": {
                "backgrounds": theme_svc.BG_PRESETS,
                "accents": theme_svc.ACCENT_SWATCHES,
            },
        },
    }


@router.get("/me")
def me(ctx: Ctx = Depends(current)):
    s, st, p = ctx.s, ctx.st, ctx.principal
    roles = {r.id: r for r in s.execute(select(Role)).scalars()}
    teams = {t.id: t for t in s.execute(select(Team)).scalars()}
    prefs = {"spotlight_shortcut": "Ctrl+Space", **(ctx.user.prefs or {})}
    return {
        "user": {"id": ctx.user.id, "email": ctx.user.email, "display_name": ctx.user.display_name,
                 "mfa": ctx.user.totp_enabled, "prefs": prefs},
        "roles": [{"id": r, "label": roles[r].label} for r in p.role_ids if r in roles],
        "teams": [{"id": t, "name": teams[t].name} for t in p.team_ids if t in teams],
        "permissions": p.all_allowed(),
        "admin": services.is_admin_like(p),
        "mfa_enrolment_required": bool(mfa_required_for(ctx) and not ctx.user.totp_enabled),
        "can_delete_account": bool(st.settings.deployment(s, "auth.allow_user_delete")),
        "csrf": ctx.session.csrf,
        "ui": ui_config(s, st, p, prefs=ctx.user.prefs or {}),
    }


class PrefsIn(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    theme: str | None = None
    accent_color: str | None = None
    user_bubble_color: str | None = None
    user_align: str | None = None
    assistant_appearance: str | None = None
    assistant_bg_color: str | None = None
    chat_bg_color: str | None = None
    chat_bg_image: str | None = None
    chat_bg_scrim: float | None = None
    sidebar_bg_color: str | None = None
    sidebar_collapsed: bool | None = None
    sidebar_width: int | None = None
    density: str | None = None
    font_size: int | None = None
    conversation_width: str | None = None
    reduced_motion: str | None = None
    landing_mode: str | None = None
    default_model_chat: str | None = None
    default_model_work: str | None = None
    default_reasoning: str | None = None
    default_permission_mode: str | None = None
    default_disabled_tools: list[str] | None = None
    default_research_depth: str | None = None
    default_subagent_models: dict[str, str | None] | None = None
    notifications: dict[str, bool | None] | None = None
    spotlight_shortcut: str | None = None
    shortcuts: dict[str, str | None] | None = None
    enter_sends: bool | None = None
    prompt_history: bool | None = None
    show_tech: bool | None = None
    picker: dict | None = None  # {"view": compact|detailed, "group_by": ..., "sort": ...}; a null value clears one
    favourite_models: list[str] | None = Field(default=None, max_length=200)
    web_search: str | None = None  # the composer's web search choice for models that offer it: auto | on | off


@router.patch("/me")
def update_me(body: PrefsIn, ctx: Ctx = Depends(current)):
    s, st, p = ctx.s, ctx.st, ctx.principal
    g = lambda k: st.settings.value_for(s, k, p)  # noqa: E731
    if body.display_name:
        ctx.user.display_name = body.display_name.strip()
    prefs = dict(ctx.user.prefs or {})
    fset = body.model_fields_set

    # Handle explicit null clearing for every personalisation key
    for k in PERSONALISATION_KEYS:
        if k in fset and getattr(body, k) is None:
            prefs.pop(k, None)
            if k == "spotlight_shortcut" and isinstance(prefs.get("shortcuts"), dict):
                sc = dict(prefs["shortcuts"])
                sc.pop("spotlight", None)
                if sc:
                    prefs["shortcuts"] = sc
                else:
                    prefs.pop("shortcuts", None)
            elif k == "shortcuts":
                prefs.pop("spotlight_shortcut", None)

    # Theme
    if body.theme is not None:
        if body.theme not in THEME_CHOICES:
            raise _invalid("Unknown theme.")
        if not g("theme.user_choice"):
            raise HTTPException(403, {"code": "disabled", "message": "Your organisation sets one theme for everyone."})
        prefs["theme"] = body.theme

    # Accent / message appearance policy
    accent_fields = ("accent_color", "user_bubble_color", "user_align", "assistant_appearance", "assistant_bg_color")
    if any(getattr(body, k) is not None for k in accent_fields):
        if not g("theme.user_accent"):
            raise _policy_err("Your organisation restricts accent and message colour customisation.")
    if body.user_align is not None:
        if body.user_align not in ("right", "left"):
            raise _invalid("Message alignment must be right or left.")
        prefs["user_align"] = body.user_align
    if body.assistant_appearance is not None:
        if body.assistant_appearance not in ("flat", "card", "tinted"):
            raise _invalid("Assistant appearance must be flat, card or tinted.")
        prefs["assistant_appearance"] = body.assistant_appearance

    # Surface background policy
    if body.chat_bg_color is not None or body.sidebar_bg_color is not None:
        if not g("theme.user_background"):
            raise _policy_err("Your organisation restricts chat and sidebar background colour customisation.")

    # Colour normalisation & contrast safety
    color_inputs: dict[str, str] = {}
    for ck in theme_svc.USER_COLOR_FIELDS:
        val = getattr(body, ck)
        if val is not None:
            if val == "":
                prefs.pop(ck, None)
            else:
                color_inputs[ck] = val
    if color_inputs:
        if "chat_bg_color" not in color_inputs and prefs.get("chat_bg_color"):
            color_inputs["chat_bg_color"] = prefs["chat_bg_color"]
        tcfg = theme_config(s, st, g)
        active_theme = (prefs.get("theme") if tcfg["user_choice"] and prefs.get("theme") in
                        (tcfg["choices"] + ["system"]) else None) or tcfg["default"]
        base_sfc, fb_sfc = _theme_surfaces(g, active_theme)
        cleaned_colors, errors = theme_svc.validate_user_personalisation_colors(
            base_sfc, color_inputs, fallback_values=fb_sfc,
        )
        if errors:
            raise HTTPException(422, {"code": "contrast_error", "message": errors[0], "errors": errors})
        for ck, hexval in cleaned_colors.items():
            if getattr(body, ck) is not None:
                prefs[ck] = hexval

    # Background image & scrim
    if body.chat_bg_image is not None or body.chat_bg_scrim is not None:
        if not g("theme.user_background_image"):
            raise _policy_err("Your organisation restricts custom background images.")
    if body.chat_bg_image is not None:
        valid_img = _valid_bg_image(ctx.user.id, body.chat_bg_image)
        if valid_img is None:
            raise _invalid("Background image must be blank, a built-in preset, or one of your uploaded backgrounds.")
        prefs["chat_bg_image"] = valid_img
    if body.chat_bg_scrim is not None:
        if isinstance(body.chat_bg_scrim, bool) or not (0.55 <= float(body.chat_bg_scrim) <= 0.95):
            raise _invalid("Background scrim must be between 0.55 and 0.95.")
        prefs["chat_bg_scrim"] = round(float(body.chat_bg_scrim), 3)

    # Sidebar & accessibility
    if body.sidebar_collapsed is not None:
        prefs["sidebar_collapsed"] = bool(body.sidebar_collapsed)
    if body.sidebar_width is not None:
        if isinstance(body.sidebar_width, bool) or not (220 <= body.sidebar_width <= 420):
            raise _invalid("Sidebar width must be between 220 and 420 px.")
        prefs["sidebar_width"] = int(body.sidebar_width)
    if body.reduced_motion is not None:
        if body.reduced_motion not in ("system", "on", "off"):
            raise _invalid("Reduced motion must be system, on or off.")
        prefs["reduced_motion"] = body.reduced_motion

    # Typography & density
    if body.density is not None or body.font_size is not None or body.conversation_width is not None:
        if not g("theme.user_typography"):
            raise _policy_err("Your organisation restricts typography and density customisation.")
    if body.density is not None:
        if body.density not in ("comfortable", "compact"):
            raise _invalid("Unknown density.")
        prefs["density"] = body.density
    if body.font_size is not None:
        if isinstance(body.font_size, bool) or not (13 <= body.font_size <= 18):
            raise _invalid("Font size must be between 13 and 18 px.")
        prefs["font_size"] = int(body.font_size)
    if body.conversation_width is not None:
        if body.conversation_width not in ("narrow", "normal", "wide"):
            raise _invalid("Conversation width must be narrow, normal or wide.")
        prefs["conversation_width"] = body.conversation_width

    # Landing mode
    if body.landing_mode is not None:
        if body.landing_mode not in ("chat", "work"):
            raise _invalid("Landing mode must be chat or work.")
        if not g("nav.user_home"):
            raise _policy_err("Your organisation sets the start page for everyone.")
        if body.landing_mode == "work" and not _work_enabled(s, st, p, g):
            raise _policy_err("Work is not enabled for your account.")
        prefs["landing_mode"] = body.landing_mode

    # Personal default models (Chat, Work, Subagents)
    if any(getattr(body, k) is not None for k in ("default_model_chat", "default_model_work", "default_subagent_models")):
        if not (g("models.user_defaults") and g("ui.model_chooser")):
            raise _policy_err("Your organisation restricts personal default model overrides.")
    if body.default_model_chat is not None:
        if body.default_model_chat == "":
            prefs.pop("default_model_chat", None)
        else:
            mid = _resolve_chat_model(s, st, p, body.default_model_chat)
            if not mid:
                raise _invalid("That chat model is not enabled or available to you.", "invalid_model")
            prefs["default_model_chat"] = mid
    if body.default_model_work is not None:
        if body.default_model_work == "":
            prefs.pop("default_model_work", None)
        else:
            mid = _resolve_work_model(s, st, p, body.default_model_work)
            if not mid:
                raise _invalid("That Work model is not enabled, work-ready or available to you.", "invalid_model")
            prefs["default_model_work"] = mid
    if body.default_subagent_models is not None:
        sub = dict(prefs.get("default_subagent_models") or {})
        for role_k, val in body.default_subagent_models.items():
            if role_k not in ("subagent", "research", "coding", "review"):
                raise _invalid(f"Unknown subagent role: {role_k}.")
            if val is None or val == "":
                sub.pop(role_k, None)
            else:
                mid = _resolve_work_model(s, st, p, val)
                if not mid:
                    raise _invalid(f"Model for {role_k} is not enabled, work-ready or available to you.", "invalid_model")
                sub[role_k] = mid
        prefs["default_subagent_models"] = sub

    # Work defaults (reasoning, permission mode, disabled tools, research depth)
    work_default_fields = ("default_reasoning", "default_permission_mode", "default_disabled_tools", "default_research_depth")
    if any(getattr(body, k) is not None for k in work_default_fields):
        if not g("work2.user_defaults") or not _work_enabled(s, st, p, g):
            raise _policy_err("Your organisation restricts personal Work defaults.")
    if body.default_reasoning is not None:
        if body.default_reasoning not in WORK_REASONING_CHOICES:
            raise _invalid("Unknown reasoning level.")
        prefs["default_reasoning"] = body.default_reasoning
    if body.default_permission_mode is not None:
        if body.default_permission_mode not in MODE_ORDER:
            raise _invalid("Permission mode must be ask, auto or full.")
        ceil = work_gate.ceiling(st, s, p)
        if MODE_ORDER[body.default_permission_mode] > MODE_ORDER[ceil]:
            raise _policy_err("Permission mode exceeds your organisation's maximum allowed level.")
        prefs["default_permission_mode"] = body.default_permission_mode
    if body.default_disabled_tools is not None:
        bad_tools = [t for t in body.default_disabled_tools if not isinstance(t, str) or t not in work_gate.ALLOWED_DISABLED_TOOLS]
        if bad_tools:
            raise _invalid(f"Unknown tool name: {bad_tools[0]}.")
        prefs["default_disabled_tools"] = list(dict.fromkeys(body.default_disabled_tools))
    if body.default_research_depth is not None:
        if body.default_research_depth not in work_gate.DEPTH_ORDER:
            raise _invalid("Research depth must be quick, standard or deep.")
        cap = work_gate.max_research_depth(st, s, p)
        if work_gate.DEPTH_ORDER[body.default_research_depth] > work_gate.DEPTH_ORDER[cap]:
            raise _policy_err("Research depth exceeds your organisation's maximum allowed level.")
        prefs["default_research_depth"] = body.default_research_depth

    # Notifications
    if body.notifications is not None:
        notif = dict(prefs.get("notifications") or {})
        for nk, nv in body.notifications.items():
            if nk not in NOTIFICATION_KEYS or (nv is not None and not isinstance(nv, bool)):
                raise _invalid(f"Invalid notification option: {nk}.")
            if nv is None:
                notif.pop(nk, None)
            else:
                notif[nk] = nv
        prefs["notifications"] = notif

    # Shortcuts & spotlight_shortcut (validated and kept synchronised)
    if body.shortcuts is not None or body.spotlight_shortcut is not None:
        sc = dict(prefs.get("shortcuts") or {})
        if body.shortcuts is not None:
            for sk, sv in body.shortcuts.items():
                if sk not in SHORTCUT_ACTIONS:
                    raise _invalid(f"Unknown shortcut action: {sk}.")
                if sv is None or sv == "":
                    sc.pop(sk, None)
                    if sk == "spotlight" and body.spotlight_shortcut is None:
                        prefs.pop("spotlight_shortcut", None)
                else:
                    if not isinstance(sv, str) or not _SHORTCUT_RX.match(sv):
                        raise _invalid(f"Invalid shortcut combo for {sk}: {sv}.")
                    sc[sk] = sv
                    if sk == "spotlight" and body.spotlight_shortcut is None:
                        if sv not in SPOTLIGHT_SHORTCUTS:
                            raise _invalid(f"Spotlight shortcut must be one of {', '.join(SPOTLIGHT_SHORTCUTS)}.")
                        prefs["spotlight_shortcut"] = sv
        if body.spotlight_shortcut is not None:
            if body.spotlight_shortcut not in SPOTLIGHT_SHORTCUTS:
                raise _invalid(f"Spotlight shortcut must be one of {', '.join(SPOTLIGHT_SHORTCUTS)}.")
            prefs["spotlight_shortcut"] = body.spotlight_shortcut
            sc["spotlight"] = body.spotlight_shortcut
        eff_sc = {**DEFAULT_SHORTCUTS, **sc}
        if prefs.get("spotlight_shortcut"):
            eff_sc["spotlight"] = prefs["spotlight_shortcut"]
        seen_combos: dict[str, str] = {}
        for act, combo in eff_sc.items():
            norm_combo = combo.lower()
            if norm_combo in seen_combos:
                raise _invalid(f"Shortcut '{combo}' is already assigned to '{seen_combos[norm_combo]}'.", "duplicate_shortcut")
            seen_combos[norm_combo] = act
        if sc:
            prefs["shortcuts"] = sc
        else:
            prefs.pop("shortcuts", None)

    # Misc preferences
    if body.show_tech is not None:
        prefs["show_tech"] = bool(body.show_tech)
    for k in ("enter_sends", "prompt_history"):
        if getattr(body, k) is not None:
            prefs[k] = getattr(body, k)
    if body.picker is not None:
        pk = dict(prefs.get("picker") or {})
        for k, v in body.picker.items():
            if k not in PICKER_CHOICES or (v is not None and v not in PICKER_CHOICES[k]):
                raise _invalid(f"Unknown model picker option: {k}.")
            if v is None:
                pk.pop(k, None)
            else:
                pk[k] = v
        prefs["picker"] = pk
    if body.favourite_models is not None:  # model ids only; whether one may be used is decided at use, as always
        if any(not isinstance(x, str) or len(x) > 32 for x in body.favourite_models):
            raise _invalid("Favourites are model ids.")
        prefs["favourite_models"] = list(dict.fromkeys(body.favourite_models))
    if body.web_search is not None:
        if body.web_search not in ("auto", "on", "off"):
            raise _invalid("Web search is auto, on or off.")
        prefs["web_search"] = body.web_search

    ctx.user.prefs = prefs
    changed = sorted(fset - {"display_name"})
    if changed or body.display_name:
        audit.record(s, ctx.user.id, "account.prefs_update", ctx.user.id,
                     {"keys": changed, **({"display_name": True} if body.display_name else {})}, ctx.ip)
    return {"ok": True}


def _reset_prefs_impl(body: dict | None, ctx: Ctx) -> dict:
    prefs = dict(ctx.user.prefs or {})
    keys_arg = body.get("keys") if isinstance(body, dict) else None
    if keys_arg is not None:
        if not isinstance(keys_arg, list) or not all(isinstance(k, str) and k in PERSONALISATION_KEYS for k in keys_arg):
            raise _invalid("Unknown preference key in reset list.")
        targets = list(dict.fromkeys(keys_arg))
    else:
        targets = list(PERSONALISATION_KEYS)
    for k in targets:
        prefs.pop(k, None)
        if k == "spotlight_shortcut" and isinstance(prefs.get("shortcuts"), dict):
            sc = dict(prefs["shortcuts"])
            sc.pop("spotlight", None)
            if sc:
                prefs["shortcuts"] = sc
            else:
                prefs.pop("shortcuts", None)
        elif k == "shortcuts":
            prefs.pop("spotlight_shortcut", None)
    ctx.user.prefs = prefs
    audit.record(ctx.s, ctx.user.id, "account.prefs_reset", ctx.user.id,
                 {"keys": targets if keys_arg is not None else "all"}, ctx.ip)
    return me(ctx)


@router.post("/me/prefs/reset")
def reset_prefs(body: dict | None = Body(default=None), ctx: Ctx = Depends(current)):
    return _reset_prefs_impl(body, ctx)


@router.delete("/me/prefs")
def delete_prefs(body: dict | None = Body(default=None), ctx: Ctx = Depends(current)):
    return _reset_prefs_impl(body, ctx)


def _sniff_bg(data: bytes) -> tuple[str, str] | None:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    return None


@router.post("/me/backgrounds")
async def upload_background(file: UploadFile = File(...), ctx: Ctx = Depends(current)):
    if not ctx.st.settings.value_for(ctx.s, "theme.user_background_image", ctx.principal):
        raise _policy_err("Your organisation restricts custom background images.")
    data = await file.read(_BG_MAX + 1)
    if len(data) > _BG_MAX:
        raise HTTPException(413, {"code": "too_large", "message": "Background images are limited to 2 MB."})
    kind = _sniff_bg(data)
    if not kind:
        raise HTTPException(415, {"code": "unsupported_type", "message": "Use a PNG, WebP or JPEG image."})
    mime, ext = kind
    aid = hashlib.sha256(data).hexdigest()[:24]
    d = ctx.st.cfg.data_dir / "user_bg" / ctx.user.id
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    (d / f"{aid}.{ext}").write_bytes(data)
    await abegin_write(ctx)
    audit_ctx(ctx, "account.bg_upload", aid, {"type": mime, "bytes": len(data)})
    return {"id": f"{aid}.{ext}", "url": f"/api/me/backgrounds/{ctx.user.id}/{aid}.{ext}"}


@router.get("/me/backgrounds/{uid}/{name}")
def get_background(uid: str, name: str, ctx: Ctx = Depends(current)):
    if ctx.user.id != uid:
        raise HTTPException(403, {"code": "forbidden", "message": "You cannot access another user's background image."})
    if not _BG_NAME_RX.fullmatch(name):
        raise HTTPException(404, {"code": "not_found", "message": "Background not found."})
    p = ctx.st.cfg.data_dir / "user_bg" / uid / name
    if not p.is_file():
        raise HTTPException(404, {"code": "not_found", "message": "Background not found."})
    ext = name.rsplit(".", 1)[1]
    return Response(
        p.read_bytes(),
        media_type=_BG_MIME[ext],
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


@router.get("/usage")
def usage(ctx: Ctx = Depends(current)):
    import time

    from ..models import UsageEvent
    s = ctx.s
    since = time.time() - 30 * 86400
    rows = s.execute(select(UsageEvent).where(UsageEvent.user_id == ctx.user.id, UsageEvent.ts >= since)).scalars().all()
    quota = ctx.st.settings.value_for(s, "quota.daily_messages", ctx.principal)
    return {"messages_30d": len(rows), "messages_24h": services.messages_today(s, ctx.user.id),
            "daily_limit": quota or None,
            "tokens_30d": {"prompt": sum(r.prompt_tokens or 0 for r in rows), "completion": sum(r.completion_tokens or 0 for r in rows),
                           "note": "Counts only requests where the backend reported token usage."} if ctx.principal.can("tech.usage.tokens") else None}


CONTENT_ACCESS_ACTIONS = {
    "content.list": ("listed your conversations", "listed conversations that included yours"),
    "content.read": ("opened a conversation", "opened a conversation"),
    "media.admin.list": ("listed your generated pictures and videos", "listed generated pictures and videos that included yours"),
    "media.admin.view": ("opened one of your pictures, videos or generation records", "opened one of your pictures, videos or generation records"),
    "media.admin.download": ("downloaded one of your pictures, videos or attachments", "downloaded one of your pictures, videos or attachments"),
}


@router.get("/me/content-access")
def content_access(ctx: Ctx = Depends(current)):
    """Every time an administrator listed or opened this person's conversations or media, with who and why. Aggregate lists across several
    people name every owner whose items were shown (detail.owners), so each of them sees the access."""
    from ..models import AuditEvent, User
    rows = ctx.s.execute(select(AuditEvent).where(AuditEvent.action.in_(tuple(CONTENT_ACCESS_ACTIONS)))
                         .order_by(AuditEvent.id.desc()).limit(5000)).scalars().all()
    mine = [r for r in rows if (r.detail or {}).get("owner") == ctx.user.id or ctx.user.id in ((r.detail or {}).get("owners") or [])]
    names = {u.id: u.display_name for u in ctx.s.execute(select(User).where(User.id.in_({r.actor for r in mine}))).scalars()}
    return {"policy": ctx.st.settings.deployment(ctx.s, "privacy.admin_content_access"),
            "events": [{"ts": r.ts, "action": CONTENT_ACCESS_ACTIONS[r.action][0 if (r.detail or {}).get("owner") == ctx.user.id else 1], "kind": r.action,
                        "conversation_id": r.target if r.action == "content.read" else None,
                        "item": r.target if r.action in ("media.admin.view", "media.admin.download") else None,
                        "by": names.get(r.actor, "a deleted administrator"), "reason": (r.detail or {}).get("reason")}
                       for r in mine[:200]]}


@router.get("/me/export")
def export_my_data(ctx: Ctx = Depends(current)):
    """Personal data export: account, preferences, every conversation (all branches), folders, knowledge collections
    owned, generated-media records and usage. File contents of attachments and media are listed, not embedded;
    each can be downloaded from its own link."""
    import time

    from .. import audit, media_svc
    from ..media_models import MediaJob
    from ..models import (
        ChatAttachment,
        Conversation,
        ConversationFolder,
        Message,
        Model,
        UsageEvent,
    )
    s, st, u = ctx.s, ctx.st, ctx.user
    dec = st.vault.decrypt
    models = {m.id: m.alias for m in s.execute(select(Model)).scalars()}
    convs = []
    for c in s.execute(select(Conversation).where(Conversation.user_id == u.id).order_by(Conversation.created_at)).scalars():
        msgs = s.execute(select(Message).where(Message.conversation_id == c.id).order_by(Message.created_at, Message.id)).scalars()
        convs.append({"id": c.id, "title": dec(c.title_enc, "title"), "mode": c.mode, "created_at": c.created_at,
                      "updated_at": c.updated_at, "expires_at": c.expires_at, "pinned": c.pinned, "folder_id": c.folder_id,
                      "messages": [{"id": m.id, "parent_id": m.parent_id, "role": m.role, "kind": m.kind,
                                    "content": dec(m.content_enc, "content"), "model": models.get(m.model_id),
                                    "created_at": m.created_at, "status": m.status,
                                    "attachments": (m.meta or {}).get("attachments") or [],
                                    "media_job": (m.meta or {}).get("job_id")} for m in msgs]})
    atts = [{"id": a.id, "name": dec(a.name_enc, "attachment-name"), "kind": a.kind, "mime": a.mime, "size": a.size,
             "conversation_id": a.conversation_id, "download": f"/api/chat/attachments/{a.id}/content"}
            for a in s.execute(select(ChatAttachment).where(ChatAttachment.user_id == u.id)).scalars()]
    jobs = [media_svc.job_out(st, s, ctx.principal, j) for j in
            s.execute(select(MediaJob).where(MediaJob.user_id == u.id, MediaJob.save == True)).scalars()]  # noqa: E712
    usage = s.execute(select(UsageEvent).where(UsageEvent.user_id == u.id)).scalars().all()
    audit.record(s, u.id, "account.export", u.id, {"conversations": len(convs)}, ctx.ip)
    return {"schema": "semechka.personal-export/1", "exported_at": time.time(),
            "account": {"id": u.id, "email": u.email, "display_name": u.display_name, "created_at": u.created_at,
                        "last_login_at": u.last_login_at, "mfa": u.totp_enabled, "prefs": u.prefs or {}},
            "folders": [{"id": f.id, "name": dec(f.name_enc, "folder")} for f in
                        s.execute(select(ConversationFolder).where(ConversationFolder.user_id == u.id)).scalars()],
            "conversations": convs, "attachments": atts, "generated_media": jobs,
            "usage": {"events": len(usage), "note": "Usage rows hold counts and timings only, never text."}}
