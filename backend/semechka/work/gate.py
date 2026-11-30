"""Who may use Semechka Work (0.22.0) right now. One gate for every /api/work/v2 route.

Same three switches as Work on Goose, with its own feature switch: `modes.work.enabled` (Modes), the `mode.work` permission
(roles), and the deployment setting `work2.enabled`. The older custom Work switch `work.enabled` is NOT required.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ..deps import Ctx, current
from .contracts import MODE_ORDER, Mode, narrow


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


def effective_mode(st, s, principal, *, profile_mode: str | None, project_mode: str | None,
                   conversation_mode: str | None) -> Mode:
    """0.22.2: the most specific choice wins (conversation, else project, else profile, else Ask), and only the
    administrator's ceiling limits it. Profile, project and conversation belong to the same person, so a profile left on Ask
    is a default, not a limit on what that person picks in a conversation."""
    chosen = next((m for m in (conversation_mode, project_mode, profile_mode) if m in MODE_ORDER), "ask")
    return narrow(ceiling(st, s, principal), chosen)
