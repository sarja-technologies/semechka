"""Lazy access to the modules other Work workstreams own (workstream "engine").

The engine never imports `modelcaps`, `llm`, `profiles`, `context`, `memory`, `execution` or `tools.research` at module import
time: they are built in parallel and merged later, and a missing optional piece (no research client, no execution host) must
switch tools off instead of breaking startup. Tests inject fakes through `st.__dict__` (keys below); nothing in settings or the
environment can select a fake.

    st.__dict__["work2_model_client"]   ModelClient                 (else semechka.work.llm.get_client(st))
    st.__dict__["work2_modelcaps"]      object with list_models/get_model/choose/models_payload/probe
                                                                    (else the semechka.work.modelcaps module)
    st.__dict__["work2_profiles"]       object with get_conversation/append_message/save_artifact/propose_memory/propose_decision
                                                                    (else the semechka.work.profiles module)
    st.__dict__["work2_context"]        ContextBuilder              (else semechka.work.context.builder())
    st.__dict__["work2_memory"]         object with async propose_after_run(st, run_id)   (else semechka.work.memory, optional)
    st.__dict__["work2_exec"]           ExecBackend or None         (else semechka.work.execution.get_backend(st, s))
    st.__dict__["work2_research"]       ResearchClient or None      (else semechka.work.execution.get_research(st, s))
    st.__dict__["work2_research_tools"] list[ToolSpec]              (else semechka.work.tools.research.research_tools(), optional)
"""
from __future__ import annotations

import importlib
import logging
from typing import Any

from .gate import WorkError

log = logging.getLogger("semechka.work")

_MISSING = object()


def _injected(st, key: str) -> Any:
    return st.__dict__.get(key, _MISSING)


def _module(name: str, *, required: bool):
    """Import semechka.work.<name>; None when the module itself does not exist (yet). An import error INSIDE the module is
    a real bug and is raised, never hidden."""
    full = f"semechka.work.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as e:
        if e.name not in (full, full.rsplit(".", 1)[0]):
            raise
        if required:
            raise WorkError("unavailable", f"This server is missing a Work component ({name}).", 503) from None
        return None


def model_client(st):
    v = _injected(st, "work2_model_client")
    if v is not _MISSING:
        return v
    return _module("llm", required=True).get_client(st)


def modelcaps(st):
    v = _injected(st, "work2_modelcaps")
    if v is not _MISSING:
        return v
    return _module("modelcaps", required=True)


def profiles(st):
    v = _injected(st, "work2_profiles")
    if v is not _MISSING:
        return v
    return _module("profiles", required=True)


def context_builder(st):
    """None when the knowledge workstream is not installed: agents then work without a context pack (and say so)."""
    v = _injected(st, "work2_context")
    if v is not _MISSING:
        return v
    mod = _module("context", required=False)
    return mod.builder() if mod is not None else None


def memory(st):
    v = _injected(st, "work2_memory")
    if v is not _MISSING:
        return v
    return _module("memory", required=False)


def _execution():
    return _module("execution", required=False)


def exec_backend(st, s):
    """The execution host client, or None (no host configured / module not installed): exec and file tools are then not offered."""
    v = _injected(st, "work2_exec")
    if v is not _MISSING:
        return v
    mod = _execution()
    if mod is None:
        return None
    from .contracts import ExecUnavailable
    try:
        return mod.get_backend(st, s)
    except ExecUnavailable:             # not configured / turned off: the tools are simply not offered (status says why)
        return None


def research_client(st, s):
    v = _injected(st, "work2_research")
    if v is not _MISSING:
        return v
    mod = _execution()
    if mod is None:
        return None
    from .contracts import ExecUnavailable
    try:
        return mod.get_research(st, s)
    except ExecUnavailable:
        return None


def exec_status(st, s) -> dict:
    """execution.status() when installed; otherwise an honest 'not installed' answer."""
    if _injected(st, "work2_exec") is not _MISSING:
        be = st.__dict__["work2_exec"]
        return {"backend": getattr(be, "name", "") if be else "", "ready": be is not None,
                "detail": "Test execution backend." if be is not None else "No execution host is configured."}
    mod = _execution()
    if mod is None:
        return {"backend": "", "ready": False, "detail": "The execution component is not installed on this server."}
    raw = mod.status(st, s)             # {backend, configured, reachable, capabilities, capacity, problems, ...}
    problems = [str(p) for p in (raw.get("problems") or []) if p]
    ready = bool(raw.get("configured") and raw.get("reachable"))
    return {**raw, "backend": raw.get("backend") or "", "ready": ready,
            "detail": "; ".join(problems) if problems else ("Ready." if ready else "The execution host is not ready.")}


def research_tools(st) -> list:
    v = _injected(st, "work2_research_tools")
    if v is not _MISSING:
        return list(v or [])
    mod = _module("tools.research", required=False)
    return list(mod.research_tools()) if mod is not None else []


def research_playbook(role: str, *, depth: str = "standard", tools: set[str] | frozenset = frozenset()) -> str:
    """The research workstream's guidance for a role, only when research tools are offered to the agent (a playbook about
    web_search confuses an agent that has none). research_prompts (workstream "research"): lead_playbook(depth, academic=...),
    researcher_system(academic=, browser=), VERIFIER_SYSTEM. '' when the module or the tools are absent."""
    if not ({"web_search", "fetch_url"} & set(tools)):
        return ""
    mod = _module("research_prompts", required=False)
    if mod is None:
        return ""
    academic, browser = "academic_search" in tools, "browser_open" in tools
    try:
        if role == "lead" and callable(getattr(mod, "lead_playbook", None)):
            return str(mod.lead_playbook(depth if depth in ("quick", "standard", "deep") else "standard", academic=academic,
                                         list_files="list_files" in tools) or "")
        if role == "research" and callable(getattr(mod, "researcher_system", None)):
            return str(mod.researcher_system(academic=academic, browser=browser) or "")
        if role == "review" and isinstance(getattr(mod, "VERIFIER_SYSTEM", None), str):
            return mod.VERIFIER_SYSTEM
    except Exception:  # a broken playbook must not stop the agent; it only loses guidance
        log.exception("research playbook failed")
    return ""
