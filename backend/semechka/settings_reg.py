"""The typed settings registry: every product-choice setting has one contract here.

Each definition carries id, type/widget, default, valid scopes, merge rule, the permission needed to edit,
whether lowering it reduces privacy/security (confirmation + impact diff), whether it applies live or on
restart, an optional capability prerequisite, and a validator. The admin GUI, API, CLI and import/export
are all generated from this list, so a control can never exist without a server-side definition.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

SCOPE_ORDER = ["deployment", "role", "team", "user"]  # least -> most specific
ALL_SCOPES = ["deployment", "role", "team", "user"]


class SettingError(ValueError):
    pass


@dataclass
class Def:
    id: str
    category: str
    label: str
    description: str
    type: str  # bool int float string text enum list color secret json
    default: Any
    widget: str = ""
    choices: list[str] | None = None
    min: float | None = None
    max: float | None = None
    scopes: list[str] = field(default_factory=lambda: ["deployment"])
    merge: str = "specific"  # specific | min | max | false_wins | true_wins
    edit_perm: str = "admin.settings.edit"
    lowers_privacy: Callable[[Any, Any], bool] | None = None  # (old,new) -> True if it weakens protection
    apply: str = "live"  # live | restart
    requires: str | None = None  # capability key checked against runtime capabilities
    aliases: list[str] = field(default_factory=list)
    public: bool = False  # readable by signed-out visitors (branding, signup state)
    secret: bool = False
    validator: Callable[[Any], Any] | None = None
    effect: str = ""  # one-line security / behaviour consequence

    def to_public(self) -> dict:
        return {
            "id": self.id, "category": self.category, "label": self.label, "description": self.description,
            "type": self.type, "widget": self.widget or self.type, "default": None if self.secret else self.default,
            "choices": self.choices, "min": self.min, "max": self.max, "scopes": self.scopes, "merge": self.merge,
            "edit_perm": self.edit_perm, "apply": self.apply, "requires": self.requires, "aliases": self.aliases,
            "secret": self.secret, "effect": self.effect, "sensitive_change": self.lowers_privacy is not None,
        }


def _tool_budgets(v):
    if not isinstance(v, dict) or len(v) > 100:
        raise SettingError("Must be a map of tool name to a number of calls.")
    out = {}
    for k, n in v.items():
        if not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", k) or isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 2000:
            raise SettingError("Each entry is a tool name and a whole number from 0 to 2000.")
        out[k] = n
    return out


def _str_list(v):
    if not isinstance(v, list) or len(v) > 50 or not all(isinstance(x, str) and 1 <= len(x) <= 100 for x in v):
        raise SettingError("Must be a list of up to 50 short texts.")
    return [x.strip() for x in v if x.strip()]


_MCP_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def _goose_mcp(v):
    """Admin catalogue of MCP servers a Work Mode (Goose) session may be given. Commands run INSIDE the session container."""
    if not isinstance(v, dict) or len(v) > 30:
        raise SettingError("Must be a map of server id to its definition (up to 30).")
    out = {}
    for k, d in v.items():
        if not isinstance(k, str) or not _MCP_ID.match(k) or not isinstance(d, dict):
            raise SettingError("Server ids are 1-32 lowercase letters, digits, - or _; each definition is an object.")
        cmd, args, env = d.get("command"), d.get("args", []), d.get("env", {})
        if not isinstance(cmd, str) or not cmd.startswith("/") or len(cmd) > 200:
            raise SettingError(f"'{k}': command must be an absolute path inside the Work image.")
        if not isinstance(args, list) or len(args) > 20 or not all(isinstance(a, str) and len(a) <= 300 for a in args):
            raise SettingError(f"'{k}': args must be a list of up to 20 short texts.")
        if not isinstance(env, dict) or len(env) > 20 or not all(isinstance(a, str) and isinstance(b, str) and len(b) <= 300 for a, b in env.items()):
            raise SettingError(f"'{k}': env must be a map of text to text.")
        out[k] = {"label": str(d.get("label", k))[:80], "description": str(d.get("description", ""))[:300], "command": cmd, "args": args,
                  "env": env, "enabled": bool(d.get("enabled", True))}
    return out


def _goose_autonomy(v):
    if not isinstance(v, list) or not v or not all(x in ("ask", "smart", "auto") for x in v):
        raise SettingError("Choose from ask, smart, auto.")
    return list(dict.fromkeys(v))

# ---- validators ------------------------------------------------------------------------------------
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _lum(hexcol: str) -> float:
    def ch(i):
        c = int(hexcol[1 + 2 * i:3 + 2 * i], 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(0) + 0.7152 * ch(1) + 0.0722 * ch(2)


def contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _accent(*surfaces: str):
    """An accent is used as text and as a fill, so it must reach 4.5:1 on every surface it can sit on in those themes."""
    def v(value):
        if not isinstance(value, str) or not _HEX.match(value):
            raise SettingError("Use a #RRGGBB colour.")
        worst = min(surfaces, key=lambda sfc: contrast(value, sfc))
        ratio = contrast(value, worst)
        if ratio < 4.5:
            raise SettingError(f"Contrast against {worst} is {ratio:.2f}:1; WCAG AA needs 4.5:1 on every surface the theme uses.")
        return value.upper()
    return v


def _domains(value):
    out = []
    for d in value:
        d = str(d).strip().lower().lstrip("@")
        if not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", d):
            raise SettingError(f"'{d}' is not a valid domain.")
        out.append(d)
    return sorted(set(out))


def _url_or_blank(value):
    if value in ("", None):
        return ""
    if not re.match(r"^(https?://|mailto:)[^\s]+$", value):
        raise SettingError("Must start with https://, http:// or mailto:")
    return value


def _trinodal_url(value):
    """The address of the Trinodal AI service: an origin only (scheme, host, optional port). The service token is sent to
    this address, so nothing that could redirect it elsewhere (user info, a path, a query, a fragment) is accepted."""
    from urllib.parse import urlsplit
    if value in ("", None):
        return ""
    if not isinstance(value, str) or len(value) > 200 or re.search(r"[\s\x00-\x1f\x7f]", value):
        raise SettingError("Must be an address like http://127.0.0.1:8800")
    u = urlsplit(value.strip())
    try:
        port = u.port
    except ValueError:
        raise SettingError("The port is not valid.") from None
    if u.scheme not in ("http", "https") or not u.hostname:
        raise SettingError("Must start with http:// or https:// and name a host.")
    if u.username is not None or u.password is not None or u.query or u.fragment or u.path not in ("", "/"):
        raise SettingError("Give the address only (scheme, host and port): no user name, path, query or fragment.")
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme}://{host}" + (f":{port}" if port else "")


def _asset_id(value):
    if value in ("", None):
        return ""
    if not re.fullmatch(r"[0-9a-f]{24}\.(png|webp|jpg|svg)", str(value)):
        raise SettingError("Upload the image through the branding page; this is not a valid asset id.")
    return value


def _nav_items(value):
    allowed = {"chat", "code", "image", "video", "audio", "knowledge", "agents", "usage", "help"}
    seen = set()
    out = []
    for it in value:
        if not isinstance(it, dict) or it.get("id") not in allowed or it["id"] in seen:
            raise SettingError("Each navigation item needs a unique, known id.")
        seen.add(it["id"])
        label = str(it.get("label", "")).strip()[:40]
        out.append({"id": it["id"], "label": label, "enabled": bool(it.get("enabled", True))})
    return out


def _prompts(value):
    out = [str(x).strip()[:200] for x in value if str(x).strip()]
    if len(out) > 8:
        raise SettingError("At most 8 suggested prompts.")
    return out


def _lower_if_bool_true_to_false(old, new):
    return bool(old) and not bool(new)


def _raise_if_bool_false_to_true(old, new):
    return (not bool(old)) and bool(new)


def _retention_longer(old, new):
    # -1 = keep forever; 0 = do not keep. Longer retention weakens privacy.
    def rank(v):
        return 10**9 if v == -1 else v
    return rank(new) > rank(old)


_MFA_RANK = {"off": 0, "optional": 1, "roles": 2, "admins": 2, "everyone": 3}


def _schemra():
    # imported lazily: the proxy module has nothing to do with the registry itself
    from . import schemra_proxy
    return schemra_proxy


def _theme():
    from . import theme_svc  # imported lazily: theme_svc imports SettingError from here
    return theme_svc


_PRIVACY_ORDER = {"no_retention": 0, "standard": 1, "user_controlled": 1, "enterprise": 1}

TR = "Trinodal AI"
C = "Identity & Branding"
TH = "Theme & Layout"
UI = "Interface"
N = "Layout & Navigation"
M = "Modes"
S_ = "Registration & Sign-in"
P = "Privacy & Retention"
Q = "Quotas & Scheduling"
T = "Technical Visibility"
SYS = "System"
E = "Email"
U = "Chat & Composer"
SCH = "Schemra"
WK = "Work Mode"
GW = "Work Mode (Goose)"
W2 = "Semechka Work"

DEFS: list[Def] = [
    # ---- identity & branding ----
    Def("brand.org_name", C, "Organisation name", "Shown in legal footer, emails and the privacy notice.",
        "string", "My Organisation", scopes=["deployment"], edit_perm="admin.branding", public=True,
        aliases=["company", "organization"], validator=lambda v: _strlen(v, 1, 80)),
    Def("brand.app_name", C, "Application name", "The product name users see in the header and sign-in screen.",
        "string", "Semechka", scopes=["deployment"], edit_perm="admin.branding", public=True,
        aliases=["rename platform", "product name"], validator=lambda v: _strlen(v, 1, 60)),
    Def("brand.short_name", C, "Short name", "Used on narrow screens and as the wordmark fallback.",
        "string", "Semechka", scopes=["deployment"], edit_perm="admin.branding", public=True,
        validator=lambda v: _strlen(v, 1, 20)),
    Def("brand.tab_title", C, "Browser tab title", "The text on the browser tab.", "string", "Semechka",
        scopes=["deployment"], edit_perm="admin.branding", public=True, aliases=["title"],
        validator=lambda v: _strlen(v, 1, 60)),
    Def("brand.logo_asset", C, "Logo", "Uploaded logo asset id (SVG, PNG or WebP).", "string", "",
        scopes=["deployment"], edit_perm="admin.branding", public=True, widget="asset", validator=_asset_id),
    Def("brand.favicon_asset", C, "Favicon", "Uploaded favicon asset id.", "string", "",
        scopes=["deployment"], edit_perm="admin.branding", public=True, widget="asset", validator=_asset_id),
    Def("brand.theme_default", TH, "Default theme", "Light, Dark, Graphite, or the Custom theme built in the theme editor.",
        "enum", "light", choices=["light", "dark", "graphite", "custom"], scopes=["deployment", "role", "team"],
        edit_perm="admin.branding", public=True),
    Def("theme.follow_system", TH, "Follow the device's light or dark setting",
        "Light and Dark (and the two variants of Custom) switch with the operating system. Graphite is unaffected.",
        "bool", True, edit_perm="admin.branding", public=True),
    Def("theme.user_choice", TH, "Let people choose their own theme", "When off, everyone sees the default theme.",
        "bool", True, edit_perm="admin.branding", public=True),
    Def("theme.user_accent", TH, "Let people customise accent and message colours",
        "When off, accent colour, message bubble colour, alignment and appearance follow the organisation theme.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.branding", public=False),
    Def("theme.user_background", TH, "Let people choose chat and sidebar background colours",
        "When off, surface colours follow the organisation theme.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.branding", public=False),
    Def("theme.user_background_image", TH, "Let people set custom chat background images or presets",
        "When off, background image presets and uploads are disabled.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.branding", public=False),
    Def("theme.user_typography", TH, "Let people customise typography and density",
        "Governs user overrides for density, base text size and conversation width.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.branding", public=False),
    Def("theme.custom", TH, "Custom theme", "Every colour token for the light and dark variants. Edit it in the theme "
        "editor; publishing checks contrast.", "json", None, edit_perm="admin.branding", public=True, widget="theme",
        validator=lambda v: v if v is None else _theme().validate_custom(v)),
    Def("theme.draft", TH, "Theme draft", "Unpublished work from the theme editor. Visible only in the editor's preview.",
        "json", None, edit_perm="admin.branding", widget="theme"),
    Def("theme.font", TH, "Interface font", "Fonts are self-hosted or the device's own; nothing is loaded from elsewhere.",
        "enum", "system", choices=["plex", "system", "humanist", "serif"], edit_perm="admin.branding", public=True),
    Def("theme.font_size", TH, "Base text size (px)", "Message and interface text size.", "int", 14, min=13, max=18,
        edit_perm="admin.branding", public=True),
    Def("theme.custom_css", TH, "Custom CSS", "Applied to the chat interface only (never to administration pages or "
        "sign-in recovery). No imports, remote URLs or scripting; uploaded branding images may be referenced.", "text", "",
        edit_perm="admin.branding", public=True, widget="code", validator=lambda v: _theme().validate_css(v)),
    Def("layout.user_align", TH, "Your messages", "Where a person's own messages sit in the conversation.", "enum", "right",
        choices=["right", "left"], edit_perm="admin.branding", public=True),
    Def("layout.message_width", TH, "Conversation width", "Maximum width of the conversation column.", "enum", "normal",
        choices=["narrow", "normal", "wide"], edit_perm="admin.branding", public=True),
    Def("layout.sidebar_width", TH, "Sidebar width (px)", "Default width; people can drag it wider or narrower.", "int", 260,
        min=220, max=420, edit_perm="admin.branding", public=True),
    # ---- header and identity placement ----
    Def("brand.header_position", C, "Name and logo position", "Where the organisation's identity sits in the header.",
        "enum", "left", choices=["left", "center", "right"], edit_perm="admin.branding", public=True),
    Def("brand.header_content", C, "Header shows", "Logo, name, or both.", "enum", "both", choices=["both", "logo", "text"],
        edit_perm="admin.branding", public=True),
    Def("brand.header_text", C, "Header text", "Empty uses the application name.", "string", "", edit_perm="admin.branding",
        public=True, validator=lambda v: _strlen(v, 0, 60)),
    Def("brand.logo_dark_asset", C, "Logo for dark themes", "Optional. Used on Dark, Graphite and dark Custom.", "string", "",
        edit_perm="admin.branding", public=True, widget="asset", validator=_asset_id),
    Def("brand.logo_height", C, "Logo height (px)", "", "int", 24, min=12, max=64, edit_perm="admin.branding", public=True),
    Def("brand.header_height", C, "Header height (px)", "", "int", 48, min=40, max=88, edit_perm="admin.branding", public=True),
    Def("brand.header_padding", C, "Header side padding (px)", "", "int", 12, min=0, max=48, edit_perm="admin.branding",
        public=True),
    Def("brand.logo_gap", C, "Space between logo and name (px)", "", "int", 8, min=0, max=32, edit_perm="admin.branding",
        public=True),
    Def("brand.header_text_size", C, "Header text size (px)", "", "int", 15, min=12, max=28, edit_perm="admin.branding",
        public=True),
    Def("brand.header_text_weight", C, "Header text weight", "", "enum", "600", choices=["400", "500", "600"],
        edit_perm="admin.branding", public=True),
    Def("brand.sidebar_brand", C, "Show the name in the sidebar", "Repeats the identity at the top of the sidebar when the "
        "header identity is not on the left.", "bool", False, edit_perm="admin.branding", public=True),
    Def("brand.login_title", C, "Sign-in heading", "Empty uses the application name.", "string", "",
        edit_perm="admin.branding", public=True, validator=lambda v: _strlen(v, 0, 80)),
    Def("brand.login_logo", C, "Show the logo on the sign-in page", "", "bool", True, edit_perm="admin.branding", public=True),
    Def("brand.welcome_title", C, "Welcome heading", "Shown on a new, empty conversation. Empty uses a neutral default.",
        "string", "", scopes=["deployment", "role", "team"], edit_perm="admin.branding", public=True,
        validator=lambda v: _strlen(v, 0, 80)),
    Def("brand.welcome_text", C, "Welcome text", "A line under the welcome heading.", "text", "",
        scopes=["deployment", "role", "team"], edit_perm="admin.branding", public=True, validator=lambda v: _strlen(v, 0, 300)),
    Def("brand.radius", C, "Corner radius", "Control and card corner radius in pixels.", "int", 10,
        min=0, max=16, scopes=["deployment"], edit_perm="admin.branding", public=True),
    Def("brand.density", C, "Density", "Row height and spacing.", "enum", "comfortable",
        choices=["comfortable", "compact"], scopes=["deployment", "role", "user"], edit_perm="admin.branding",
        public=True),
    Def("brand.footer_text", C, "Footer text", "Legal or support text in the page footer.", "text", "",
        scopes=["deployment"], edit_perm="admin.branding", public=True, validator=lambda v: _strlen(v, 0, 400)),
    Def("brand.support_url", C, "Support link", "Where the Help link points.", "string", "",
        scopes=["deployment"], edit_perm="admin.branding", public=True, validator=_url_or_blank),
    Def("brand.powered_by", C, "Show 'Powered by Semechka'", "Optional attribution in the footer. Semechka's licence "
        "notices stay in the documentation and the About dialog either way.", "bool", False,
        scopes=["deployment"], edit_perm="admin.branding", public=True),
    Def("brand.signin_message", C, "Sign-in message", "Short text under the sign-in form.", "text", "",
        scopes=["deployment"], edit_perm="admin.branding", public=True, validator=lambda v: _strlen(v, 0, 300)),
    # ---- navigation ----
    Def("nav.home", N, "Start page", "Where users land after signing in.", "enum", "chat",
        choices=["chat", "work", "code", "image", "video", "audio", "knowledge", "usage"],
        scopes=["deployment", "role", "team", "user"], edit_perm="admin.navigation"),
    Def("nav.user_home", N, "Let people choose their start page",
        "When off, everyone lands on the organisation's configured start page.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.navigation", public=False),
    Def("nav.sidebar_collapsed", N, "Collapse sidebar by default", "", "bool", False,
        scopes=["deployment", "role", "team", "user"], edit_perm="admin.navigation"),
    Def("nav.items", N, "Navigation items", "Order, labels and visibility. Hiding an item never removes the "
        "permission check behind it.", "json", [
            {"id": i, "label": "", "enabled": True} for i in
            ["chat", "code", "image", "video", "audio", "knowledge", "agents", "usage", "help"]],
        scopes=["deployment", "role", "team"], edit_perm="admin.navigation", widget="nav-order",
        validator=_nav_items),
    Def("nav.suggested_prompts", N, "Suggested prompts", "Shown on an empty conversation.", "list", [],
        scopes=["deployment", "role", "team"], edit_perm="admin.navigation", validator=_prompts),
    # ---- modes ----
    *[Def(f"modes.{m}.enabled", M, f"Enable {lbl}", f"Turns {lbl} on or off. When off, navigation and the API "
          "both reject it.", "bool", m in ("chat", "image", "video"), scopes=["deployment", "role", "team", "user"],
          merge="false_wins", edit_perm="admin.settings.edit", aliases=[f"disable {m}"])
      for m, lbl in [("chat", "chat"), ("code", "code workspace"), ("image", "image generation"),
                     ("video", "video generation"), ("audio", "audio"), ("knowledge", "knowledge search"),
                     ("agents", "assistants (saved prompts; no tools)"),
                     ("work", "Work Mode (isolated container sessions)")]],
    # ---- composer ----
    Def("chat.attachments", U, "Allow attachments", "Images (for models that can see) and text files. Stored encrypted "
        "with the conversation and removed with it.", "bool", True,
        scopes=["deployment", "role", "team"], merge="false_wins"),
    Def("chat.branching", U, "Message editing and branching", "Edit a message or regenerate to create branches.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins"),
    Def("chat.export", U, "Allow export", "Users can export their own conversations.", "bool", True,
        scopes=["deployment", "role", "team"], merge="false_wins"),
    Def("chat.max_input_chars", U, "Maximum message length", "Characters per message.", "int", 32000,
        min=100, max=1000000, scopes=["deployment", "role", "team"], merge="min"),
    Def("chat.enter_sends", U, "Enter sends the message", "On: Enter sends and Shift+Enter starts a new line. Off: "
        "Enter starts a new line and Ctrl+Enter (Cmd+Enter on a Mac) sends. People can change it for themselves.",
        "bool", True, scopes=["deployment", "role", "team"]),
    Def("chat.prompt_history", U, "Recall earlier messages with Alt+Up", "Off by default. When on, Alt+Up and Alt+Down "
        "in an empty composer step through the messages you sent in this conversation. Plain Up and Down always move "
        "the cursor. People can change it for themselves.", "bool", False, scopes=["deployment", "role", "team"]),
    # ---- registration & sign-in ----
    Def("signup.mode", S_, "Registration mode", "How people get an account.", "enum", "admin",
        choices=["public", "domain", "invite", "admin", "sso"], scopes=["deployment"], edit_perm="admin.signup.edit",
        public=True, aliases=["registration", "turn registration off", "signup"],
        effect="Changing this immediately shows or hides the sign-up form and enables or rejects the "
               "account-creation endpoint. Existing sessions are not touched.",
        lowers_privacy=lambda o, n: n == "public" and o != "public"),
    Def("signup.default_role", S_, "Role for new accounts", "Lowest approved role. Never an administrator role.",
        "string", "member", scopes=["deployment"], edit_perm="admin.signup.edit",
        effect="New accounts receive this role only. Roles with admin permissions are rejected."),
    Def("signup.require_approval", S_, "Require admin approval", "New self-registered accounts wait for approval.",
        "bool", True, scopes=["deployment"], edit_perm="admin.signup.edit", public=True,
        lowers_privacy=_lower_if_bool_true_to_false),
    Def("signup.require_email_verification", S_, "Require verified email",
        "Self-registered accounts must confirm their address. Needs working email delivery.", "bool", False,
        scopes=["deployment"], edit_perm="admin.signup.edit", requires="smtp", public=True,
        lowers_privacy=_lower_if_bool_true_to_false),
    Def("signup.allowed_domains", S_, "Allowed email domains", "Domain mode: only these may register.", "list", [],
        scopes=["deployment"], edit_perm="admin.signup.edit", validator=_domains),
    Def("signup.blocked_domains", S_, "Blocked email domains", "Never allowed to register.", "list", [],
        scopes=["deployment"], edit_perm="admin.signup.edit", validator=_domains),
    Def("signup.rate_per_hour", S_, "Registrations per hour (per address)", "Abuse throttle for the sign-up "
        "endpoint.", "int", 10, min=1, max=1000, scopes=["deployment"], edit_perm="admin.signup.edit"),
    Def("signup.invite_expiry_hours", S_, "Invitation lifetime (hours)", "", "int", 72, min=1, max=24 * 90,
        scopes=["deployment"], edit_perm="admin.signup.edit"),
    Def("auth.password_min_length", S_, "Minimum password length", "", "int", 12, min=8, max=128,
        scopes=["deployment"], edit_perm="admin.signup.edit",
        lowers_privacy=lambda o, n: n < o),
    Def("auth.session_hours", S_, "Session lifetime (hours)", "", "int", 168, min=1, max=24 * 90,
        scopes=["deployment"], edit_perm="admin.signup.edit", lowers_privacy=lambda o, n: n > o),
    Def("auth.idle_minutes", S_, "Idle timeout (minutes)", "0 disables idle timeout.", "int", 0, min=0, max=1440,
        scopes=["deployment"], edit_perm="admin.signup.edit",
        lowers_privacy=lambda o, n: (n == 0 and o != 0) or (o != 0 and n > o)),
    Def("auth.mfa_policy", S_, "Multi-factor authentication",
        "off: not offered (factors people already set up keep working until they remove them). optional: anyone may "
        "turn it on. admins: required for anyone holding an administration permission. roles: required for the roles "
        "listed below. everyone: required for every account.", "enum", "optional",
        choices=["off", "optional", "admins", "roles", "everyone"], edit_perm="admin.signup.edit", public=True,
        aliases=["mfa", "2fa", "two-factor", "totp"], lowers_privacy=lambda o, n: _MFA_RANK[n] < _MFA_RANK[o],
        effect="People who must use MFA and have not set it up can only reach their account page until they do. "
               "Single sign-on accounts follow their identity provider's MFA."),
    Def("auth.mfa_roles", S_, "Roles that must use MFA", "Used when the policy is 'roles'.", "list", [],
        edit_perm="admin.signup.edit", lowers_privacy=lambda o, n: bool(set(o) - set(n))),
    Def("auth.allow_user_delete", S_, "Let people delete their own account", "", "bool", True,
        scopes=["deployment"], edit_perm="admin.signup.edit"),
    # ---- single sign-on (SSO slice) ----
    Def("sso.local_login", S_, "Allow password sign-in", "When off and a single sign-on provider is enabled, only owners can "
        "still sign in with a password (the break-glass path). Everyone else must use single sign-on.", "bool", True,
        scopes=["deployment"], edit_perm="admin.sso.manage",
        effect="Turning this off sends everyone except owners to the identity provider."),
    # ---- privacy & retention ----
    Def("privacy.mode", P, "Privacy mode", "Standard private (encrypted history, governed access), user-"
        "controlled history, or enterprise-managed. No-save conversations are a separate permission.", "enum",
        "standard", choices=["standard", "user_controlled", "enterprise"], scopes=["deployment"],
        edit_perm="admin.policy.edit", effect="Controls what the 'How is this chat protected?' panel states."),
    Def("privacy.chat_retention_days", P, "Chat history retention (days)",
        "-1 keeps history until the user deletes it. 0 stores nothing. Applies to conversations created after the "
        "change; existing ones keep the expiry they were created with.", "int", -1, min=-1, max=3650,
        scopes=["deployment", "role", "team"], merge="min_nonneg", edit_perm="admin.policy.edit",
        lowers_privacy=_retention_longer, aliases=["limit retention", "7-day history"]),
    Def("privacy.ephemeral_allowed", P, "Allow no-save conversations", "Users with the permission may start a "
        "conversation that is never written to the chat database.", "bool", True,
        scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.policy.edit"),
    Def("privacy.external_egress", P, "Allow external inference backends",
        "When off, requests are never sent to a backend marked external.", "bool", False, scopes=["deployment"],
        edit_perm="admin.policy.edit", lowers_privacy=_raise_if_bool_false_to_true,
        effect="Enforced in the request path, not only in the interface."),
    Def("privacy.notice", P, "Privacy notice text", "Extra text shown in the protection panel.", "text", "",
        scopes=["deployment"], edit_perm="admin.policy.edit", public=True, validator=lambda v: _strlen(v, 0, 2000)),
    Def("privacy.usage_retention_days", P, "Usage and metadata retention (days)", "", "int", 365, min=1, max=3650,
        scopes=["deployment"], edit_perm="admin.policy.edit", lowers_privacy=_retention_longer),
    # ---- quotas & scheduling ----
    Def("quota.daily_messages", Q, "Messages per day (per person)", "0 means unlimited.", "int", 0, min=0,
        max=100000, scopes=["deployment", "role", "team", "user"], merge="min_nonzero",
        edit_perm="admin.quotas.edit", aliases=["rate limit", "daily limit"]),
    Def("quota.concurrent_requests", Q, "Concurrent generations (per person)", "", "int", 2, min=1, max=64,
        scopes=["deployment", "role", "team", "user"], merge="min", edit_perm="admin.quotas.edit"),
    Def("quota.max_tokens", Q, "Maximum output tokens per reply", "", "int", 4096, min=16, max=131072,
        scopes=["deployment", "role", "team", "user"], merge="min", edit_perm="admin.quotas.edit"),
    # ---- technical visibility ----
    Def("tech.presets", T, "Technical visibility presets",
        "Which fields each preset grants. Presets are shortcuts, never fixed tiers.", "json",
        None, scopes=["deployment"], edit_perm="admin.roles.manage", widget="tech-presets"),
    Def("tech.drawer_enabled", T, "Offer the technical details drawer",
        "People who hold at least one tech.* permission see a toggle. It never grants more fields.", "bool", True,
        scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.settings.edit"),
    # ---- email ----
    Def("smtp.host", E, "SMTP host", "Email is sent only when this is configured.", "string", "",
        scopes=["deployment"], edit_perm="admin.settings.edit", public=False),
    Def("smtp.port", E, "SMTP port", "", "int", 587, min=1, max=65535, scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    Def("smtp.security", E, "SMTP security", "", "enum", "starttls", choices=["starttls", "ssl", "none"],
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("smtp.username", E, "SMTP username", "", "string", "", scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    Def("smtp.password", E, "SMTP password", "Write-only.", "secret", "", scopes=["deployment"],
        edit_perm="admin.settings.edit", secret=True),
    Def("smtp.from_address", E, "Sender address", "", "string", "", scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    # ---- system ----
    Def("access.exposure", SYS, "Network exposure", "loopback: this machine only. lan: other devices on your "
        "network. The service binds to this on next restart; nothing is exposed until then.", "enum", "loopback",
        choices=["loopback", "lan"], scopes=["deployment"], apply="restart", edit_perm="admin.settings.edit",
        lowers_privacy=lambda o, n: n == "lan" and o != "lan"),
    Def("access.public_url", SYS, "Public URL", "Used in emails and invitation links.", "string", "",
        scopes=["deployment"], edit_perm="admin.settings.edit", validator=_url_or_blank),
    Def("system.telemetry_opt_in", SYS, "Anonymous usage telemetry", "Off. Semechka has no telemetry sender; this "
        "setting records intent only and is shown as 'not implemented'.", "bool", False, scopes=["deployment"],
        edit_perm="admin.settings.edit", requires="telemetry_sender"),
    # ---- media (image and video generation) ----
    Def("media.max_concurrent_jobs", Q, "Concurrent image/video jobs (per person)",
        "How many direct generations one person may have running at once.", "int", 2, min=1, max=16,
        scopes=["deployment", "role", "team", "user"], merge="min", edit_perm="admin.quotas.edit"),
    Def("media.max_queued_jobs", Q, "Queued image/video jobs (per person)",
        "How many image or video generations one person may have pending or running in the queue at once.", "int", 20, min=1, max=100,
        scopes=["deployment", "role", "team", "user"], merge="min", edit_perm="admin.quotas.edit"),
    Def("media.generation_concurrency", Q, "Media engine dispatch concurrency",
        "How many queued media generations Semechka dispatches to a media backend simultaneously. Keep at 1 on single-GPU hardware (such as DGX Spark) to avoid simultaneous model loads.", "int", 1, min=1, max=4,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("media.daily_generations", Q, "Image/video generations per day (per person)", "0 means unlimited.", "int", 0,
        min=0, max=10000, scopes=["deployment", "role", "team", "user"], merge="min_nonzero",
        edit_perm="admin.quotas.edit"),
    Def("media.max_assets", Q, "Saved images and videos (per person)",
        "Maximum items in one person's gallery. New generations are refused when it is full. 0 means unlimited.",
        "int", 200, min=0, max=100000, scopes=["deployment", "role", "team", "user"], merge="min_nonzero",
        edit_perm="admin.quotas.edit"),
    Def("media.default_image_size", Q, "Default image size (pixels)",
        "Starting width and height in the image form, rounded and limited to what each model supports. 0 uses each "
        "model's own default.", "int", 0, min=0, max=2048, scopes=["deployment", "role", "team"],
        edit_perm="admin.settings.edit"),
    Def("media.video_max_seconds", Q, "Longest video clip (seconds)",
        "Requests whose duration exceeds this are refused.", "int", 15, min=1, max=60,
        scopes=["deployment", "role", "team"], merge="min", edit_perm="admin.quotas.edit"),
    Def("media.profile_upload_max_mb", Q, "Largest source file for video editing (MB)",
        "Source videos and reference pictures sent to an editing profile (for example OpenJutsu) may not exceed this.", "int", 512,
        min=1, max=2048, scopes=["deployment", "role", "team"], merge="min", edit_perm="admin.quotas.edit"),
    Def("media.upload_max_mb", Q, "Largest picture or video a person can upload (MB)",
        "Files added to the message box or the Library. Larger files are refused before they are stored. No-save uploads are held in memory "
        "and are limited to 256 MB whatever this says.", "int", 512, min=1, max=4096, scopes=["deployment", "role", "team"], merge="min",
        edit_perm="admin.quotas.edit"),
    # ---- cloud workspaces ----
    Def("cloud.rollout", SYS, "Who may use the cloud features",
        "Everyone: anyone the cloud switches and their organisation roles allow. Administrators only: workspaces, files, "
        "contexts and agents answer only people who may edit platform settings, even if they were added to an organisation; "
        "nobody else sees the Workspaces entry, reaches its API or can start an agent. Use this while testing in production.",
        "enum", "everyone", choices=["everyone", "admins"], scopes=["deployment"], edit_perm="admin.settings.edit", public=False,
        effect="Administrators only keeps the cloud features away from ordinary accounts whatever the switches say."),
    Def("cloud.workspaces.enabled", SYS, "Cloud workspaces",
        "Shows a Workspaces area to people who belong to an organisation: shared files, knowledge contexts and agents "
        "with their own access rules. Off until you turn it on; the API and the data are not affected by the switch.",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit", public=False,
        effect="Adds the Workspaces entry to navigation for organisation members."),
    # ---- cloud agents ----
    Def("cloud.agents.enabled", SYS, "Cloud agents",
        "Lets people with the right workspace role run configured agents that read their authorised documents, "
        "create files and remember things between runs. Off until you turn it on. Every tool call is checked "
        "against the person's current access; agents never get more than the person who started them.",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Agents send document passages to the chosen language model and can create files in workspaces."),
    Def("cloud.agents.models", SYS, "Models agents may use",
        "Model ids. When this list is not empty, agents can use only these models, whichever model is chosen on the agent and "
        "whatever else people may use for chat. Small models make arithmetic and reading mistakes, so list only models you have "
        "checked on your own documents. Empty means any chat model the person and the workspace may use.",
        "list", [], scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Agent runs and the agent editor offer and accept only these models."),
    # ---- Trinodal AI (same-origin management UI behind /trinodal/) ----
    Def("trinodal.url", TR, "Trinodal AI address",
        "Where this instance reaches the Trinodal AI service (for example http://127.0.0.1:8800). Empty turns the "
        "feature off: /trinodal/ answers 404 and the navigation entry is hidden. The service token is read from a "
        "file on this server (SEMECHKA_TRINODAL_TOKEN_FILE) and is sent to this address, so point it only at a "
        "service you operate.", "string", "", scopes=["deployment"], edit_perm="trinodal.admin", validator=_trinodal_url,
        lowers_privacy=lambda o, n: bool(n) and n != o,
        effect="Opens (or moves) the proxy that serves the Trinodal management UI to people holding trinodal.* permissions."),
    Def("trinodal.max_upload_mb", TR, "Largest upload to Trinodal (MB)",
        "Request bodies larger than this (datasets, for example) are refused by the proxy.", "int", 256, min=1, max=4096,
        scopes=["deployment"], edit_perm="trinodal.admin"),
    Def("trinodal.max_download_mb", TR, "Largest response from Trinodal (MB)",
        "Responses larger than this (other than live event streams) are refused or cut off by the proxy.", "int", 512,
        min=1, max=4096, scopes=["deployment"], edit_perm="trinodal.admin"),
    Def("cloud.agents.max_active_per_user", Q, "Agent runs at once (per person)",
        "How many agent runs one person may have queued, running or waiting for approval.", "int", 2, min=1, max=20,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    # ---- code execution sandbox ----
    Def("sandbox.enabled", SYS, "Code execution sandbox",
        "Lets agents that have the Python or command-line tools run code in a locked-down container: no network, "
        "read-only system, memory, process, CPU and time limits, thrown away after every call. Needs the sandbox "
        "runtime installed on this server (see sandbox/setup/README.md). Off until you turn it on.",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Agents can run code they or a language model wrote, on this machine, inside the sandbox."),
    Def("sandbox.docker_host", SYS, "Sandbox runtime address", "The socket of the unprivileged container runtime used for the sandbox.",
        "string", "unix:///home/semsbx/run/docker.sock", scopes=["deployment"], edit_perm="admin.settings.edit", apply="live"),
    Def("sandbox.image", SYS, "Sandbox image", "The container image every sandbox call starts from.", "string",
        "semechka-sandbox:1", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("sandbox.memory_mb", Q, "Sandbox memory per call (MB)", "Hard limit; a call that exceeds it is killed.", "int", 1024,
        min=128, max=16384, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("sandbox.cpus", Q, "Sandbox CPUs per call", "Hard limit.", "float", 2, min=0.5, max=16, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("sandbox.timeout_s", Q, "Sandbox time limit per call (seconds)", "A call still running after this is killed.", "int", 120,
        min=5, max=1800, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("sandbox.reserve_mb", Q, "Memory kept free for the model engines (MB)",
        "A sandbox call only starts when this much memory plus its own limit is free; otherwise it waits up to a minute "
        "and then reports that the server is busy. 0 turns the check off.", "int", 8192, min=0, max=65536,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("sandbox.max_concurrent", Q, "Sandbox calls at once (whole server)", "Others wait their turn.", "int", 2, min=1, max=16,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    # ---- Work Mode (docs/WORK_MODE.md section 7) ----
    Def("work.enabled", WK, "Work Mode",
        "Lets people with the Work Mode permission open sessions: each session is one isolated container with its own "
        "persistent workspace in which a language model runs commands and writes files. Needs the Work image (see "
        "scripts/spark/work_image.sh) and the sandbox runtime. Off until you turn it on; also turn on 'Enable Work Mode' under Modes.",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Language-model-written commands run on this machine, inside per-session containers with no network by default."),
    Def("work.image", WK, "Work image", "The container image every session starts from (never pulled at run time).", "string",
        "semechka-work:1", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("work.max_sessions_per_user", WK, "Sessions working at once (per person)",
        "How many of one person's sessions may have a run in progress at the same time.", "int", 2, min=1, max=20,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.max_running_total", WK, "Sessions working at once (whole server)",
        "Runs beyond this wait in the queue.", "int", 4, min=1, max=64, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.max_sessions_stored", WK, "Sessions kept per person",
        "Sessions (with their workspace volumes) one person may have before they must delete one.", "int", 20, min=1, max=500,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.memory_mb", WK, "Container memory ceiling (MB)", "Hard limit per session container; sessions may ask for less.", "int", 4096,
        min=256, max=65536, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.cpus", WK, "Container CPU ceiling", "Hard limit per session container.", "float", 2, min=0.25, max=32,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.pids", WK, "Container process limit", "Maximum processes per session container.", "int", 256, min=32, max=4096,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.workspace_max_mb", WK, "Workspace size ceiling (MB)",
        "Size of one session's /work volume. Checked before every write and command; a command that grows it past the limit "
        "is stopped.", "int", 2048, min=64, max=102400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.tool_timeout_s", WK, "Longest single command (seconds)", "A command still running after this is killed. Long commands run detached inside the container, so they survive a server restart and "
        "show progress on the timeline.", "int", 1800,
        min=5, max=3600, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.output_max_chars", WK, "Longest tool output shown to the model (characters)",
        "Longer output is cut and the cut is reported.", "int", 12000, min=1000, max=100000, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work.idle_stop_minutes", WK, "Stop idle containers after (minutes)",
        "A session's container is stopped after this long without activity; its workspace is kept and it starts again on demand.",
        "int", 30, min=1, max=10080, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.max_steps", WK, "Steps per run (ceiling)", "Model turns one run may take before it stops.", "int", 40, min=1, max=200,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.run_timeout_s", WK, "Longest run (seconds)", "Total model and tool time of one run.", "int", 7200, min=60, max=86400,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.artifact_max_mb", WK, "Largest artifact (MB)", "Published artifacts are copied outside the container; larger files are refused.",
        "int", 64, min=1, max=1024, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.upload_max_mb", WK, "Largest upload into a workspace (MB)", "", "int", 100, min=1, max=2048, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work.network_allowed", WK, "Allow internet access for sessions",
        "When on, people holding the Work network permission may start sessions whose container can reach the network. "
        "A rootless container runtime cannot keep such a container away from the local network. Off by default.",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        lowers_privacy=lambda o, n: bool(n) and not o,
        effect="Code run in a session can reach the network the server is on (including local addresses)."),
    Def("work.network_name", WK, "Container network used for internet sessions",
        "The Docker network a session joins when it has internet access. The unprivileged runtime installed for the sandbox has "
        "no such network; internet sessions then fail with the runtime's own message.", "string", "bridge", scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    Def("work.delegation_max_depth", WK, "Delegation depth", "How many levels of helper models one session may chain.", "int", 2, min=0, max=5,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.delegation_max_count", WK, "Delegations per run", "", "int", 8, min=0, max=50, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work.delegate_timeout_s", WK, "Longest delegated task (seconds)",
        "One delegation (including waiting for the engine to free memory for the other model) is given up after this long.", "int", 300,
        min=20, max=3600, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.delegate_max_tokens", WK, "Longest delegated answer (tokens)", "The helper model stops after this many tokens.", "int", 1024,
        min=64, max=8192, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.engine_wait_s", WK, "Longest wait for one image or video job (seconds)",
        "generate_image and generate_video wait this long for the engine to finish; after that the job keeps running and the agent can "
        "collect it with wait_job.", "int", 1800, min=30, max=14400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    # ---- Work Mode: budgets and models (task 6) ----
    Def("work.max_tool_calls", WK, "Tool calls per run (all tools)",
        "A run that has made this many tool calls gets a refusal for the next one and is told to finish with what it has.", "int", 150,
        min=1, max=2000, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.tool_budgets", WK, "Tool calls per run, per tool",
        "A map of tool name to the most calls one run may make of it (0 switches the tool off for Work Mode). Tools not listed are limited only by "
        "the total. Expensive generation tools are listed by default.", "json",
        {"generate_image": 12, "generate_video": 4, "delegate": 8, "wait_job": 80, "work_shell": 120, "work_python": 80, "work_git": 60},
        scopes=["deployment"], edit_perm="admin.quotas.edit", validator=lambda v: _tool_budgets(v)),
    Def("work.default_model", WK, "Preferred agent model",
        "The model a new session starts with when the person does not choose one: the first enabled chat model whose id or name contains this "
        "text and that the person may use. Empty means the first model the person may use.", "string", "qwen3-4b-instruct-2507",
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.helper_only_models", WK, "Helper-only models",
        "Models whose id or name contains one of these texts cannot be chosen as the agent of a session (too small to drive the tool loop); they can "
        "still be asked for a bounded answer through delegation, with the limits below.", "json", ["qwen3.5-0.8b"],
        scopes=["deployment"], edit_perm="admin.quotas.edit", validator=lambda v: _str_list(v)),
    Def("work.helper_max_tokens", WK, "Longest answer from a helper-only model (tokens)", "", "int", 384, min=32, max=4096,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work.helper_timeout_s", WK, "Longest task for a helper-only model (seconds)", "", "int", 90, min=10, max=900,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    # ---- semantic retrieval ----
    Def("embeddings.url", SYS, "Embedding service address",
        "Base address of an OpenAI-compatible embeddings endpoint (for example http://127.0.0.1:8760). Empty turns "
        "semantic search off and workspaces search by keyword only. Keep it on a loopback or private address: "
        "document text is sent to it.", "string", "", scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Passages of every indexed document are sent to this address to be embedded."),
    Def("embeddings.model", SYS, "Embedding model name",
        "The model name sent with each request, and recorded with every stored vector. Changing it makes existing "
        "vectors stale until they are recomputed.", "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("embeddings.query_instruction", SYS, "Query instruction",
        "Some embedding models want an instruction in front of the search question (Qwen3-Embedding does). Leave "
        "empty for models that do not.", "text",
        "Given a question, retrieve passages that answer it", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("embeddings.min_score", SYS, "Minimum semantic similarity",
        "Passages less similar than this to the question are not returned by semantic search. A heuristic calibrated "
        "on Qwen3-Embedding-0.6B (related text scored 0.50-0.75, unrelated 0.2-0.45); raise it if answers drift.",
        "float", 0.47, min=0, max=1, scopes=["deployment"], edit_perm="admin.settings.edit"),
    # ---- knowledge fork: generation queue, knowledge limits, code workspace ----
    Def("queue.backend_concurrency", Q, "Simultaneous generations per backend",
        "How many replies one backend works on at once; the rest wait in the queue. A backend's own "
        "'max_concurrency' option overrides this. Match it to what the backend really supports "
        "(for llama.cpp: its parallel slots).", "int", 2, min=1, max=64, edit_perm="admin.quotas.edit",
        effect="Lower values make people wait longer but protect the backend from overload."),
    Def("queue.user_slots_per_backend", Q, "Simultaneous generations per person on one backend",
        "Applies only while other people are waiting, so a single user can still use an idle backend.",
        "int", 1, min=1, max=64, edit_perm="admin.quotas.edit"),
    Def("queue.wait_timeout_seconds", Q, "Longest wait in the queue (seconds)",
        "A request that has not started by then is cancelled with a clear message. 0 means wait indefinitely.",
        "int", 300, min=0, max=3600, edit_perm="admin.quotas.edit"),
    Def("queue.max_depth", Q, "Maximum waiting requests per backend",
        "Further requests are refused immediately instead of queuing.", "int", 50, min=1, max=1000,
        edit_perm="admin.quotas.edit"),
    Def("knowledge.max_collections", M, "Knowledge collections per person", "Personal collections each person may own.",
        "int", 20, min=1, max=1000, scopes=["deployment", "role", "team", "user"], merge="min",
        edit_perm="admin.quotas.edit"),
    Def("knowledge.max_docs_per_collection", M, "Documents per collection", "", "int", 200, min=1, max=10000,
        edit_perm="admin.quotas.edit"),
    Def("knowledge.max_doc_kb", M, "Largest document (KB)", "Upload size limit for one document.", "int", 2048,
        min=16, max=65536, edit_perm="admin.quotas.edit"),
    Def("knowledge.max_chunks_per_collection", M, "Passages per collection",
        "Documents are split into passages of about 1,200 characters. Searching decrypts a collection's passages into "
        "memory, so this bounds memory use.", "int", 20000, min=100, max=200000, edit_perm="admin.quotas.edit"),
    Def("knowledge.top_k", M, "Passages given to the model per question",
        "Keyword search picks the best-matching passages; this many are added to the prompt.", "int", 5, min=1,
        max=20, scopes=["deployment", "role", "team"], merge="min"),
    Def("knowledge.context_chars", M, "Maximum characters of passages per question",
        "Caps how much retrieved text is added to the prompt.", "int", 6000, min=500, max=100000,
        scopes=["deployment", "role", "team"], merge="min"),
    Def("code.system_prompt", M, "Code workspace instructions",
        "Added to the model's instructions in the code workspace. Nothing is executed: the workspace has no "
        "sandbox or tools.", "text", "You are a careful programming assistant. Prefer correct, readable code. "
        "Put code in fenced blocks with the language named. State assumptions and say when you are unsure. "
        "You cannot run code or access files or the internet; do not claim to have tested anything.",
        edit_perm="admin.settings.edit", validator=lambda v: _strlen(v, 0, 4000)),
    # ---- interface visibility (display only: every permission check stays in force when something is hidden) ----
    *[Def(f"ui.{k}", UI, lbl, desc, "bool", dflt, scopes=["deployment", "role", "team"], edit_perm="admin.navigation",
          public=False) for k, lbl, desc, dflt in [
        ("sidebar", "Conversation sidebar", "The left panel with New conversation and history. People can still collapse it.", True),
        ("search", "Conversation search", "The search field above the conversation history.", True),
        ("folders", "Folders", "People can group their conversations into folders.", True),
        ("pinning", "Pinned conversations", "People can pin conversations to the top of the sidebar.", True),
        ("history_grouping", "Group history by date", "Today, Yesterday, Previous 7 days, Older.", True),
        ("model_chooser", "Model chooser", "When hidden, everyone uses their default model.", True),
        ("model_names", "Model names", "When hidden, replies are labelled with the application name instead of the model.", True),
        ("model_meta", "Model technical details in the chooser",
         "Provider, family and size. Each field also needs the matching technical-visibility permission.", False),
        ("quantization", "Quantisation in model details", "Needs 'See quantisation' as well.", True),
        ("context_size", "Context size in model details", "Needs 'See context window' as well.", True),
        ("gen_params", "Generation settings in the composer", "Only for people allowed to change generation parameters.", True),
        ("tool_indicators", "Source and tool indicators", "Shows which knowledge passages a reply used.", True),
        ("image_gen", "Image generation in the composer", "Also needs the image mode and permission.", True),
        ("video_gen", "Video generation in the composer", "Also needs the video mode and permission.", True),
        ("file_upload", "File and image attachments", "Also needs the attachment permission.", True),
        ("retention_notice", "Retention notice", "States how long conversations are kept, from the live policy.", False),
        ("help_links", "Help links", "Help and support entries in the account menu.", True),
        ("org_branding", "Organisation identity in the header", "Logo and name.", True),
        ("mode_selector", "Mode selector in the composer", "Chat, image and video as a compact switch. When hidden, "
         "chat only (image and video stay reachable for people who are allowed them through the API).", True),
        ("technical_drawer", "Technical details panel", "For people who hold technical-visibility permissions.", True),
    ]],
    Def("ui.retention_notice_place", UI, "Where the retention notice appears", "", "enum", "composer",
        choices=["composer", "header", "sidebar"], scopes=["deployment", "role", "team"], edit_perm="admin.navigation"),
    # ---- default models (by role, team and person; each must also be usable by them) ----
    *[Def(f"models.default.{op}", N, f"Default model: {lbl}", "Used when a person has not chosen one. A model they cannot "
          "use is skipped.", "string", "", scopes=["deployment", "role", "team", "user"], edit_perm="admin.models.defaults",
          validator=lambda v: _strlen(v, 0, 32)) for op, lbl in [
        ("chat", "chat"), ("vision", "image analysis"), ("code", "code"), ("image", "image generation"), ("video", "video generation")]],
    Def("models.user_defaults", N, "Let people set personal default models",
        "When off, default chat, Work and subagent models follow organisation defaults.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.models.defaults", public=False),
    # ---- how models are listed (presentation only; who may use a model is decided by access rules) ----
    Def("models.display.names", N, "Model names shown", "alias: the name an administrator gave it. real: the name the "
        "engine reports. both: the alias with the real name beneath it. A model without an alias always shows its real "
        "name. Aliases never replace the real identifier the engine is called with.", "enum", "both",
        choices=["alias", "real", "both"], scopes=["deployment", "role", "team"], edit_perm="admin.models.present",
        aliases=["model label", "raw model names", "friendly names"]),
    Def("models.display.group_by", N, "Group models by", "groups: the administrator's own headings. family: the "
        "developer (Qwen, OpenAI, ...). capability: what a model can do. engine: the server it runs on. size: parameter "
        "count. none: one list.", "enum", "groups", choices=["groups", "family", "capability", "engine", "size", "none"],
        scopes=["deployment", "role", "team"], edit_perm="admin.models.present"),
    Def("models.display.sort", N, "Sort models", "custom: the administrator's order. name: alphabetical. size_desc / "
        "size_asc: by parameter count where it is known (unknown sizes last). context: by context window. There is no "
        "automatic quality ranking: use custom order to rank.", "enum", "custom",
        choices=["custom", "name", "size_desc", "size_asc", "context"], scopes=["deployment", "role", "team"],
        edit_perm="admin.models.present"),
    Def("models.developer_logos", N, "Developer logos", "Show the logos of model developers whose published terms allow "
        "it (bundled with Semechka, never fetched from elsewhere). Off: lettermarks only. Uploaded icons are always "
        "shown.", "bool", True, edit_perm="admin.models.present"),
    Def("models.display.pinned_first", N, "Pinned models first", "Recommended (pinned) models are listed above the rest.",
        "bool", True, scopes=["deployment", "role", "team"], edit_perm="admin.models.present"),
    Def("models.display.view", N, "Model picker detail", "compact: name and developer. detailed: also size, "
        "quantisation, context and status, as far as the person may see them. People can switch for themselves.",
        "enum", "compact", choices=["compact", "detailed"], scopes=["deployment", "role", "team"],
        edit_perm="admin.models.present"),
    Def("deployment.preset", SYS, "Deployment preset", "The starting point chosen in the setup wizard (personal, "
        "business, managed or custom). Recorded for reference; changing it changes no other setting.", "enum", "",
        choices=["", "personal", "business", "managed", "custom"], edit_perm="admin.settings.edit"),
    Def("models.provider_icons", N, "Provider icons", "Uploaded icons that replace the lettermark for every model of a "
        "provider (for example, your licensed copy of a vendor logo). Edited on the Models page.", "json", {},
        edit_perm="admin.models.present", validator=lambda v: _provider_icons(v)),
    # ---- privacy additions ----
    Def("privacy.user_delete_conversations", P, "People may delete their own conversations", "When off, conversations "
        "are removed only by the retention policy.", "bool", True, scopes=["deployment", "role", "team"], merge="false_wins",
        edit_perm="admin.policy.edit"),
    Def("privacy.admin_content_access", P, "Administrator access to conversations",
        "off: no administrator can read anyone's conversations through Semechka. audited: people holding the "
        "'Read other people's conversations' permission (never included in any wildcard) may open one after stating a "
        "reason; every access is written to the audit log and the owner can see it in their account.",
        "enum", "off", choices=["off", "audited"], edit_perm="admin.policy.edit", public=True,
        lowers_privacy=lambda o, n: n == "audited" and o != "audited",
        effect="Changes what the 'How is this chat protected?' panel tells everyone."),
    Def("privacy.audit_retention_days", P, "Audit log retention (days)", "-1 keeps the audit log forever. Pruned entries "
        "leave an anchor so the remaining chain still verifies.", "int", -1, min=-1, max=3650, edit_perm="admin.policy.edit"),
    Def("privacy.attachment_max_mb", P, "Largest attachment (MB)", "Images and text files people attach to messages.",
        "int", 10, min=1, max=50, scopes=["deployment", "role", "team"], merge="min", edit_perm="admin.policy.edit"),
    # ---- Schemra proxy (docs/SCHEMRA_INTEGRATION.md) ----
    Def("schemra.enabled", SCH, "Schemra lab",
        "Serves the Schemra training lab under /schemra/ to people who hold a Schemra permission. Semechka signs in the "
        "person, maps their role and forwards signed identity headers to a Schemra running on this machine; Schemra's own "
        "port is never exposed. Off until you turn it on. Needs the shared secret file (SEMECHKA_SCHEMRA_SECRET_FILE).",
        "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit", lowers_privacy=_raise_if_bool_false_to_true,
        effect="Adds /schemra/ for people holding schemra.view, schemra.operate or schemra.admin. Off answers 404."),
    Def("schemra.upstream", SCH, "Schemra address",
        "Where Schemra listens on this machine. Only loopback addresses (127.0.0.0/8, ::1, localhost) are accepted, with "
        "no path.", "string", "http://127.0.0.1:8820", scopes=["deployment"], edit_perm="admin.settings.edit",
        validator=lambda v: _schemra().validate_upstream(v),
        effect="Requests for /schemra/ are forwarded here."),
    Def("schemra.max_upload_mb", SCH, "Largest upload (MB)", "Request bodies are streamed to Schemra; one larger than this "
        "is refused with 413 (and cut off if it only turns out to be too large while it is being sent).", "int", 200,
        min=1, max=2048, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("schemra.rate_per_minute", SCH, "Requests per minute (per person)",
        "Requests to Schemra one person may make per minute, live streams counted once when they open. Over it: 429.",
        "int", 1200, min=10, max=100000, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("schemra.read_timeout_s", SCH, "Schemra silence timeout (seconds)",
        "How long Semechka waits for Schemra to send the next byte before giving up with 504. Live streams carry a ping "
        "every 15 seconds, so keep this above 30.", "int", 120, min=35, max=3600, scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    Def("schemra.stream_max_seconds", SCH, "Longest live stream (seconds)",
        "A live (text/event-stream) connection is closed after this long and the browser reconnects, which checks the "
        "person's session and role again. 0 means no limit.", "int", 3600, min=0, max=86400, scopes=["deployment"],
        edit_perm="admin.settings.edit", lowers_privacy=lambda o, n: (n == 0 and o != 0) or (o != 0 and n > o),
        effect="After a sign-out or a role change, an already open stream ends within this time."),
    Def("schemra.audit", SCH, "What the audit log records",
        "writes: every request that changes something, every refusal and every error. api: also every read of Schemra's "
        "API. all: every request, including pages and files. Bodies and query strings are never recorded.", "enum", "api",
        choices=["writes", "api", "all"], scopes=["deployment"], edit_perm="admin.policy.edit",
        lowers_privacy=lambda o, n: ["writes", "api", "all"].index(n) < ["writes", "api", "all"].index(o)),
    Def("schemra.csrf", SCH, "Cross-site request protection for changes",
        "token_or_origin: a change is accepted with Semechka's CSRF token, or from a browser page on this same address "
        "(Origin and Sec-Fetch-Site checked), which is how Schemra's own pages call their API. token: only with the "
        "token; Schemra's pages cannot save anything unless they send it.", "enum", "token_or_origin",
        choices=["token_or_origin", "token"], scopes=["deployment"], edit_perm="admin.settings.edit",
        lowers_privacy=lambda o, n: o == "token" and n == "token_or_origin"),
    # ---- Work Mode on upstream Goose (docs/WORK_MODE_GOOSE.md) ----
    Def("goose.enabled", GW, "Work Mode on Goose",
        "Lets people with the Work Mode permission switch a conversation to Work: the unmodified upstream Goose agent runs in "
        "its own isolated container (no network, own workspace) and uses models of the llama.cpp router that are verified for coding agents. "
        "Needs the container runtime, the Goose image (scripts/spark/goose_image.sh) and the router. Off until you turn it on; "
        "also needs 'Enable Work Mode' under Modes.", "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Model-written shell commands and file edits run on this machine, inside per-conversation containers with no network."),
    Def("goose.docker_host", GW, "Container runtime address", "Socket of the unprivileged container runtime. Empty uses the sandbox runtime address.",
        "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.image", GW, "Goose image", "The container image sessions start from (never pulled at run time).", "string",
        "semechka-goose:1", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.router_url", GW, "Model router address", "Base address of the llama.cpp router (no /v1).", "string", "http://127.0.0.1:8080",
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.router_key_file", GW, "Router key file", "Path of a file holding the router API key. Semechka reads it; the session container never sees it.",
        "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.verified_file", GW, "Verified models file",
        "Path of models.verified.json from the router host. Only models marked coding_agent_compatible can be used for Work.", "string", "",
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.models", GW, "Allowed models (optional narrowing)",
        "Router model ids that may be used for Work Mode. Empty means every coding-verified model the person may otherwise use.", "json", [],
        scopes=["deployment"], edit_perm="admin.settings.edit", validator=lambda v: _str_list(v)),
    Def("goose.default_model", GW, "Preferred model", "Model id a new session starts with (must be allowed). Empty: the first allowed model.", "string", "",
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.autonomy_choices", GW, "Approval modes people may choose",
        "ask: Goose asks before every action. smart: only for sensitive actions (decided by the model). auto: never asks.", "json",
        ["ask", "smart", "auto"], scopes=["deployment"], edit_perm="admin.settings.edit", validator=lambda v: _goose_autonomy(v)),
    Def("goose.autonomy_default", GW, "Default approval mode", "", "enum", "ask", choices=["ask", "smart", "auto"], scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    Def("goose.mcp_servers", GW, "MCP servers sessions may use",
        "Allowlist: id -> {label, description, command, args, env, enabled}. The command runs inside the session container, so it must exist "
        "in the Goose image. Sessions can only choose from this list.", "json", {
            "repo-stats": {"label": "Repository statistics", "description": "Counts files and lines per extension in the workspace (read only).",
                           "command": "/usr/local/bin/python3", "args": ["-I", "/opt/semechka/mcp/repo_stats.py"], "env": {}, "enabled": True}},
        scopes=["deployment"], edit_perm="admin.settings.edit", validator=lambda v: _goose_mcp(v),
        effect="Each enabled server is code that runs inside the session container with the agent."),
    Def("goose.memory_mb", GW, "Container memory (MB)", "Hard limit per session container.", "int", 4096, min=512, max=65536,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.cpus", GW, "Container CPUs", "Hard limit per session container.", "float", 2, min=0.25, max=32, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("goose.pids", GW, "Container process limit", "", "int", 512, min=64, max=8192, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.workspace_max_mb", GW, "Workspace size ceiling (MB)", "Informational ceiling shown to people; enforced by the volume checks.", "int", 2048,
        min=64, max=102400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.upload_max_mb", GW, "Largest upload into a workspace (MB)", "", "int", 100, min=1, max=2048, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("goose.max_running_total", GW, "Goose sessions running at once (whole server)", "Others get a clear 'busy' answer.", "int", 4,
        min=1, max=64, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.max_stored_per_user", GW, "Work sessions kept per person", "", "int", 20, min=1, max=500, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("goose.idle_stop_minutes", GW, "Stop idle sessions after (minutes)", "Stops the Goose process and container; workspace and history stay.",
        "int", 30, min=1, max=1440, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.approval_timeout_s", GW, "Approval timeout (seconds)", "An unanswered approval is denied after this long.", "int", 900,
        min=10, max=86400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.max_turns", GW, "Goose steps per prompt", "Upper bound on model/tool rounds one prompt may take (GOOSE_MAX_TURNS).", "int", 60,
        min=1, max=1000, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.turn_timeout_s", GW, "Longest prompt (seconds)", "A prompt still running after this is cancelled.", "int", 3600, min=30, max=86400,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.model_load_timeout_s", GW, "Longest model load (seconds)", "How long Work waits for the router to load a model.", "int", 420,
        min=10, max=3600, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("goose.sock_root", GW, "Socket directory", "Host directory for per-session model sockets. Empty: /tmp/semechka-goose-<uid>.", "string", "",
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("goose.mirror_to_conversation", GW, "Mirror prompts and answers into the conversation",
        "Adds each Work prompt and Goose's final answer to the conversation as ordinary messages.", "bool", True, scopes=["deployment"],
        edit_perm="admin.settings.edit"),
    # ---- Semechka Work 0.22.0 (docs/work2/PLAN.md). Workstreams add their keys inside their own marked sub-block. ----------------
    Def("work2.enabled", W2, "Semechka Work",
        "Profiles, projects, multi-agent research and execution in isolated containers. Needs 'Enable Work Mode' under Modes and the "
        "Work Mode permission. Off until you turn it on.", "bool", False, scopes=["deployment"], edit_perm="admin.settings.edit",
        effect="Model-written code and commands run in containers on the execution host; research tools reach the public internet."),
    Def("work2.max_mode", W2, "Most permissive approval mode",
        "The most a person may choose in Work: Ask, Automatic, or full (shown as Skip permissions). A conversation's choice wins over its project's and profile's.",
        "enum", "auto", choices=["ask", "auto", "full"], scopes=["deployment", "role", "team", "user"], merge="min",
        edit_perm="admin.settings.edit"),
    Def("work2.user_defaults", W2, "Let people set personal Work defaults",
        "When off, Work reasoning, permission mode, disabled tools and research depth follow profile or organisation defaults.",
        "bool", True, scopes=["deployment", "role", "team"], merge="false_wins", edit_perm="admin.settings.edit", public=False),
    Def("work2.max_research_depth", W2, "Maximum research depth",
        "Caps the deepest research depth a person or run can use (quick < standard < deep).",
        "enum", "deep", choices=["quick", "standard", "deep"], scopes=["deployment", "role", "team"],
        edit_perm="admin.settings.edit", public=False),
    Def("work2.exec_url", W2, "Execution host address", "HTTPS address of the Work execution host (semechka-workhost), e.g. https://aurora:8871.",
        "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("work2.exec_key_file", W2, "Execution host key file", "File holding the request-signing key for the execution host (never shown).",
        "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("work2.exec_ca_file", W2, "Execution host certificate", "PEM file of the execution host's own certificate authority (pinned).",
        "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("work2.instance", W2, "Instance name on the execution host", "Separates this server's workspaces from other Semechka servers "
        "that share the execution host.", "string", "", scopes=["deployment"], edit_perm="admin.settings.edit"),
    # ---- work2:knowledge ---------------------------------------------------------------------------------------------------
    Def("work2.profiles.max_per_user", W2, "Work profiles per person", "", "int", 20, min=1, max=500, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.knowledge.max_source_mb", W2, "Largest knowledge file (MB)", "", "int", 25, min=1, max=200, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.knowledge.max_chunks_per_profile", W2, "Knowledge passages per profile", "Searchable passages one profile may hold.", "int",
        50000, min=100, max=1000000, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.memory.max_items", W2, "Memories per profile", "", "int", 2000, min=10, max=100000, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    # ---- end work2:knowledge -----------------------------------------------------------------------------------------------
    # ---- end of the shared Work block; workstream sub-blocks follow ----------------------------------------------------------
    # ---- work2:workhost ----
    Def("work2.exec_backend", W2, "Where Work runs commands",
        "Automatic: the execution host when its address is set, otherwise the Spark's no-network sandbox (Python and a few "
        "tools only, no files kept). Off: Work cannot run commands.", "enum", "auto", choices=["auto", "aurora", "spark", "off"],
        scopes=["deployment"], edit_perm="admin.settings.edit"),
    # ---- end work2:workhost ----
    # ---- work2:models ----
    Def("work2.min_context", W2, "Smallest context window for a Work agent",
        "Models whose per-request window (router ctx-size / parallel slots) is smaller are listed but not used as agents.",
        "int", 16384, min=2048, max=1_048_576, scopes=["deployment"], edit_perm="admin.settings.edit"),
    Def("work2.max_models_per_run", W2, "Different models per Work run",
        "Automatic model choice reuses models a run already uses once it has this many, so the model service does not keep "
        "loading and evicting models. An explicit model choice for a role is always honoured.",
        "int", 2, min=1, max=6, scopes=["deployment"], edit_perm="admin.settings.edit"),
    # ---- end work2:models ----
    # ---- work2:engine ----
    Def("work2.max_running_agents", W2, "Agents running at once (server)", "Work agents that may run at the same time on this "
        "server, all people together. More wait in the queue.", "int", 6, min=1, max=64, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.max_running_agents_per_user", W2, "Agents running at once (per person)", "Work agents one person may have running "
        "at the same time, across all their runs.", "int", 4, min=1, max=32, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.max_parallel_agents", W2, "Parallel agents per run (default)", "How many agents of one run work at the same time "
        "unless the profile asks for fewer or more (up to the ceiling below).", "int", 3, min=1, max=16, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.max_parallel_agents_ceiling", W2, "Parallel agents per run (ceiling)", "The most parallel agents a profile may "
        "ask for in one run.", "int", 8, min=1, max=16, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.max_depth", W2, "Delegation depth", "How deep agents may delegate (the lead is depth 0; 2 = helpers of helpers).",
        "int", 2, min=0, max=4, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.max_agents", W2, "Agents per run", "Agents one run may create in total, the lead included.", "int", 12, min=1,
        max=100, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.max_parallel_tools", W2, "Tool calls at once per run", "Tool calls of one run that run at the same time.", "int", 4,
        min=1, max=16, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.budget_tokens", W2, "Token budget per run", "Prompt plus output tokens one run may use; at the limit the agents "
        "write a partial answer from what they have.", "int", 7_000_000, min=10_000, max=50_000_000, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.budget_wall_s", W2, "Time budget per run (seconds)", "Longest a run may work before it wraps up with a partial "
        "answer.", "int", 7200, min=60, max=86400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.budget_tool_calls", W2, "Tool-call budget per run", "Tool calls one run may make in total.", "int", 750, min=1,
        max=10000, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.agent_max_steps", W2, "Model turns per agent", "Model turns one helper agent may take (the lead gets twice this).",
        "int", 40, min=1, max=500, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.approval_timeout_s", W2, "Approval timeout (seconds)", "An approval nobody answers is denied after this long; the "
        "agent continues without it.", "int", 3600, min=60, max=7 * 86400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.max_tokens_per_call", W2, "Output tokens per model call", "Upper bound on one model reply in Work (also limited "
        "to a quarter of the model's context).", "int", 4096, min=256, max=65536, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.exec_mem_mb", W2, "Container memory (MB)", "Memory limit of one Work container session.", "int", 2048, min=256,
        max=16384, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.exec_cpus", W2, "Container CPUs", "CPU limit of one Work container session.", "float", 2.0, min=0.25, max=16,
        scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.exec_ttl_s", W2, "Container lifetime (seconds)", "A Work container session ends after this long (the workspace "
        "files stay).", "int", 3600, min=60, max=86400, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.exec_timeout_s", W2, "Longest command (seconds)", "A command an agent or a person runs is stopped after this long.",
        "int", 900, min=5, max=3600, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.tool_output_chars", W2, "Tool output shown to a model (characters)", "Longest tool result an agent reads in one "
        "go; the rest stays available through ranges.", "int", 12000, min=1000, max=200000, scopes=["deployment"],
        edit_perm="admin.quotas.edit"),
    Def("work2.artifact_max_mb", W2, "Largest artifact (MB)", "Largest file an agent may publish as an artifact.", "int", 64,
        min=1, max=1024, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    Def("work2.upload_max_mb", W2, "Largest workspace upload (MB)", "Largest file a person may upload into or download from a "
        "workspace.", "int", 100, min=1, max=2048, scopes=["deployment"], edit_perm="admin.quotas.edit"),
    # ---- end work2:engine ----
]

BY_ID: dict[str, Def] = {d.id: d for d in DEFS}


def _provider_icons(v):
    if not isinstance(v, dict) or len(v) > 100:
        raise SettingError("Provider icons are a mapping of provider id to uploaded icon.")
    for k, a in v.items():
        if not isinstance(k, str) or len(k) > 40:
            raise SettingError("Unknown provider.")
        _asset_id(a)
    return v


def _strlen(v, lo, hi):
    if not isinstance(v, str):
        raise SettingError("Must be text.")
    v = v.strip()
    if not lo <= len(v) <= hi:
        raise SettingError(f"Must be {lo}–{hi} characters.")
    return v


def coerce(d: Def, value: Any) -> Any:
    t = d.type
    if t == "bool":
        if not isinstance(value, bool):
            raise SettingError("Must be true or false.")
    elif t == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise SettingError("Must be a whole number.")
        if d.min is not None and value < d.min or d.max is not None and value > d.max:
            raise SettingError(f"Must be between {d.min} and {d.max}.")
    elif t == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SettingError("Must be a number.")
        if d.min is not None and value < d.min or d.max is not None and value > d.max:
            raise SettingError(f"Must be between {d.min} and {d.max}.")
    elif t in ("string", "text", "color", "secret"):
        if not isinstance(value, str):
            raise SettingError("Must be text.")
    elif t == "enum":
        if value not in (d.choices or []):
            raise SettingError(f"Must be one of: {', '.join(d.choices or [])}.")
    elif t == "list":
        if not isinstance(value, list):
            raise SettingError("Must be a list.")
    elif t == "json":
        pass
    if d.validator:
        value = d.validator(value)
    return value
