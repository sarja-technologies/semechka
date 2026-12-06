"""The model and reasoning a Work run would use, read the way a run reads them (runs.choose_model, runs.reasoning_for).

Read-only: nothing is loaded, saved or changed. The chain is the run's: the conversation's choice, else the project's, else the
profile's. A choice that cannot be used (not work-ready, unavailable now, or no longer in the catalogue) makes the run use the
automatic pick instead of the next level, so that is what is reported, with the unusable choice named.
"""
from __future__ import annotations

from ..work import deps2
from .modelcaps import base_id
from ..work import profiles as P
from . import gate, runs
from .models import WorkProfile, WorkProject


def _model(info) -> dict | None:
    """The model, with its base identifier (the one the Work pages show, without a context size), so the page can name it."""
    if info is None:
        return None
    return {"id": info.id, "label": info.label, "icon": info.icon,
            "base": base_id(info.real_id) if info.backend_kind == "llamacpp" else info.real_id}


def reasoning_default(info) -> str | None:
    """What a run sends when no reasoning level is chosen: nothing, so the model does what it does by default. The server
    knows that only when the probe MEASURED it (its first call sends no thinking option): reasoning on or off, as a level the
    model has. A configured or unmeasured flag, or a name, is not evidence: None."""
    if info is None:
        return None
    ev = (info.caps.evidence or {}).get("reasoning") or {}
    if ev.get("source") != "probe":
        return None
    want = "on" if info.caps.reasoning else "off"
    return want if want in info.caps.reasoning_levels else None


def _reasoning(sources: list, levels: list[str], default: str | None) -> dict:
    """runs.reasoning_for, applied to the chain: 'default' stops the chain (the model's own setting)."""
    for name, src in sources:
        v = (src or {}).get("reasoning")
        if v == "default":
            return {"value": None, "from": name, "levels": levels, "default": default}
        if v in runs.REASONING:
            return {"value": runs.fit_reasoning(v, levels), "from": name, "levels": levels, "default": default}
    return {"value": None, "from": None, "levels": levels, "default": default}


def _resolve(st, s, principal, org_id: str, chain: list) -> dict:
    """chain: [(source name, prefs dict)] from the most specific level. The model as runs.choose_model picks it."""
    mc = deps2.modelcaps(st)
    named = None
    for name, src in chain:
        v = (src or {}).get("orchestrator")
        if v not in (None, ""):
            named = (name, v)
            break
    prefs = {"org_id": org_id}
    if named:
        prefs["orchestrator"] = named[1]
    info = mc.choose(st, s, principal, "orchestrator", prefs=prefs, pool=None, need=frozenset(), prefer_loaded=True)
    if named is None:
        frm, unusable = "automatic", None
    elif info is not None and named[1] in (info.id, info.real_id):
        frm, unusable = named[0], None
    else:
        frm, unusable = "automatic", {"from": named[0], "id": named[1]}
    levels = list(info.caps.reasoning_levels) if info is not None else []
    return {"model": _model(info), "from": frm, "unusable": unusable,
            "reasoning": _reasoning(chain, levels, reasoning_default(info))}


def resolve(st, s, principal, profile_id: str, project_id: str | None = None, choice: dict | None = None) -> dict:
    """{"setting": what a new run uses now, "inherited": the same without the conversation's choice}.

    choice: the conversation's own choice as the page holds it ({"orchestrator": id, "reasoning": value}); absent = none.
    Raises the Work 404 for a profile or project that is not the caller's (P.for_user)."""
    sc = P.for_user(st, s, principal, profile_id, project_id)
    prof = s.get(WorkProfile, profile_id)
    proj = s.get(WorkProject, project_id) if project_id else None
    own = {k: v for k, v in (choice or {}).items() if v not in (None, "")}
    p_prefs = (proj.model_prefs if proj else None) or {}
    f_prefs = (prof.model_prefs if prof else None) or {}
    up = gate.user_work_prefs(st, s, principal)
    acct_prefs: dict = {}
    if up.get("default_model_work"):
        acct_prefs["orchestrator"] = up["default_model_work"]
    if up.get("default_reasoning"):
        acct_prefs["reasoning"] = up["default_reasoning"]
    setting_chain = [("conversation", own), ("project", p_prefs), ("profile", f_prefs), ("account", acct_prefs)]
    inherited_chain = [("project", p_prefs), ("profile", f_prefs), ("account", acct_prefs)]
    return {"setting": _resolve(st, s, principal, sc.org_id, setting_chain),
            "inherited": _resolve(st, s, principal, sc.org_id, inherited_chain)}
