"""Who may use Semechka Work (0.22.0) right now. One gate for every /api/work/v2 route.

Same three switches as Work on Goose, with its own feature switch: `modes.work.enabled` (Modes), the `mode.work` permission
(roles), and the deployment setting `work2.enabled`. The older custom Work switch `work.enabled` is NOT required.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ..deps import Ctx, current
from ..models import User
from .contracts import MODE_ORDER, Mode, narrow

DEPTH_ORDER: dict[str, int] = {"quick": 0, "standard": 1, "deep": 2}
ALLOWED_DISABLED_TOOLS: frozenset[str] = frozenset({
    "web_search", "web_fetch", "browser", "files", "terminal", "image_gen", "python",
})
DISABLED_TOOL_MAP: dict[str, tuple[str, ...]] = {
    "web_search": ("web_search",),
    "web_fetch": ("fetch_url", "read_pdf", "academic_search"),
    "browser": (
        "browser_open", "browser_goto", "browser_click", "browser_type",
        "browser_press", "browser_scroll", "browser_screenshot", "browser_extract", "browser_close",
    ),
    "files": ("list_files", "search_files", "read_file", "write_file", "edit_file", "delete_file"),
    "terminal": ("run_command",),
    "image_gen": ("generate_image",),
    "python": ("run_python",),
}
_WORK_REASONING_CHOICES = frozenset({"default", "on", "off", "minimal", "low", "medium", "high", "xhigh", "max"})
_WORK_SUBAGENT_ROLES = ("subagent", "research", "coding", "review")


class WorkError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    def http(self) -> HTTPException:
        return HTTPException(self.status, {"code": self.code, "message": self.message})


def check(st, s, principal) -> None:
    if not st.settings.value_for(s, "modes.work.enabled", principal):
        raise WorkError("disabled", "Work is turned off by your administrator.", 403)
    if not principal.can("mode.work"):
        raise WorkError("forbidden", "Your group has no access to Work.", 403)
    if not st.settings.deployment(s, "work2.enabled"):
        raise WorkError("disabled", "Semechka Work is not switched on for this server.", 403)


def work2_gate(ctx: Ctx = Depends(current)) -> Ctx:
    """Router-level dependency: answers before the body is parsed."""
    try:
        check(ctx.st, ctx.s, ctx.principal)
    except WorkError as e:
        raise e.http() from None
    return ctx


def ceiling(st, s, principal) -> Mode:
    """The administrator's most permissive mode for this person (setting work2.max_mode, merge = min across scopes)."""
    v = st.settings.value_for(s, "work2.max_mode", principal)
    return v if v in MODE_ORDER else "ask"


def max_research_depth(st, s, principal) -> str:
    """Strictest research depth cap across deployment, roles and teams (quick < standard < deep)."""
    eff = st.settings.effective(
        s, "work2.max_research_depth",
        role_ids=getattr(principal, "role_ids", ()),
        team_ids=getattr(principal, "team_ids", ()),
        user_id=getattr(principal, "user_id", None),
    )
    vals = [layer["value"] for layer in (eff.get("layers") or []) if layer.get("value") in DEPTH_ORDER]
    if eff.get("value") in DEPTH_ORDER:
        vals.append(eff["value"])
    return min(vals, key=lambda v: DEPTH_ORDER[v]) if vals else "deep"


def cap_research_depth(depth: str | None, cap: str) -> str:
    d = depth if depth in DEPTH_ORDER else "standard"
    c = cap if cap in DEPTH_ORDER else "deep"
    return d if DEPTH_ORDER[d] <= DEPTH_ORDER[c] else c


def expand_disabled_tools(keys: list[str] | set[str] | tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for k in keys:
        if k not in out:
            out.append(k)
        for name in DISABLED_TOOL_MAP.get(k, ()):
            if name not in out:
                out.append(name)
    return out


def user_work_prefs(st, s, principal) -> dict:
    """Read User.prefs for principal.user_id and enforce org policies and ceilings."""
    uid_ = getattr(principal, "user_id", None)
    if not uid_:
        return {}
    u = s.get(User, uid_)
    if u is None or not isinstance(u.prefs, dict):
        return {}
    prefs = u.prefs
    out: dict = {}
    if st.settings.value_for(s, "models.user_defaults", principal) and st.settings.value_for(s, "ui.model_chooser", principal):
        dmw = prefs.get("default_model_work")
        if isinstance(dmw, str) and dmw.strip():
            out["default_model_work"] = dmw.strip()
        dsm = prefs.get("default_subagent_models")
        if isinstance(dsm, dict):
            sub = {k: v.strip() for k, v in dsm.items() if k in _WORK_SUBAGENT_ROLES and isinstance(v, str) and v.strip()}
            if sub:
                out["default_subagent_models"] = sub
    if st.settings.value_for(s, "work2.user_defaults", principal):
        dr = prefs.get("default_reasoning")
        if isinstance(dr, str) and dr in _WORK_REASONING_CHOICES:
            out["default_reasoning"] = dr
        dpm = prefs.get("default_permission_mode")
        if dpm in MODE_ORDER:
            out["default_permission_mode"] = narrow(ceiling(st, s, principal), dpm)
        ddt = prefs.get("default_disabled_tools")
        if isinstance(ddt, list):
            clean = [t for t in dict.fromkeys(ddt) if isinstance(t, str) and t in ALLOWED_DISABLED_TOOLS]
            if clean:
                out["default_disabled_tools"] = clean
                out["disabled_tool_names"] = expand_disabled_tools(clean)
        drd = prefs.get("default_research_depth")
        if drd in DEPTH_ORDER:
            out["default_research_depth"] = cap_research_depth(drd, max_research_depth(st, s, principal))
    return out


def effective_mode(st, s, principal, *, profile_mode: str | None, project_mode: str | None,
                   conversation_mode: str | None) -> Mode:
    """0.22.2+: most specific choice wins (conversation -> project -> profile -> user default -> Ask),
    clamped by the administrator's ceiling."""
    chosen = next((m for m in (conversation_mode, project_mode, profile_mode) if m in MODE_ORDER), None)
    if chosen is None:
        chosen = user_work_prefs(st, s, principal).get("default_permission_mode") or "ask"
    return narrow(ceiling(st, s, principal), chosen)
