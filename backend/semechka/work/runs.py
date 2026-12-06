"""State transitions of Work runs, tasks, agents, tool calls and the inbox (workstream "engine").

Every function here is synchronous, works inside the caller's ONE write transaction, does no network IO, and writes the
durable event of each change in that same transaction (events.add). Callers kick the supervisor after the commit.
Used by routers/work_v2.py (the person), engine.py (the supervisor), runner.py (an agent) and tools/core.py (orchestration
tools). State machines: investigation 04 section 3.2; tables: models.py wk_*.
"""
from __future__ import annotations

import hashlib
import re
import time

from sqlalchemy import func, or_, select

from .. import services
from ..models import User
from . import deps2, events, gate, proto
from .contracts import MODE_ORDER, ModelInfo
from .gate import WorkError
from .journal import (clock, closing, finish_plan, run_clock, stage, at_run_second, LEAD_SHARE_FRAC, NESTED_SLOTS, end_reserve, lead_protect, MIN_SHARE, AGENT_LIVE, AGENT_TERMINAL, CALL_TERMINAL, LEAD_KEY, RUN_TERMINAL, TASK_TERMINAL, Limits, agent_title,
                      clip, dec, dec_json, enc, enc_json, final_reserve, first_line, limits, run_closing, take)
from .models import (WkAgent, WkExecSession, WkInbox, WkPlanVersion, WkRun, WkSource, WkStep, WkTask, WkToolCall,
                     WorkConversation, WorkConversationMeta, WorkMessage, WorkProfile, WorkProject)
from . import policy
from .models import WkEvent

STRATEGIES = ("auto", "single_agent", "deep")
TASK_ROLES = ("subagent", "research", "coding", "review")
ROLE_PREF = {"lead": "orchestrator", "research": "research", "coding": "coding", "review": "review"}
FAN_IN_CHARS = 4000          # result of one child as its parent sees it (investigation 04 section 3.6)
RESULT_CHARS = 20000         # get_result / transcript bound
KEY_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def _ev(st, s, run: WkRun, type: str, payload: dict | None = None, *, agent_id=None, task_id=None) -> int:
    return events.add(st, s, run_id=run.id, org_id=run.org_id, type=type, payload=payload, agent_id=agent_id, task_id=task_id)


def _touch(run: WkRun) -> None:
    run.updated_at = clock()


# ---- serialisation -------------------------------------------------------------------------------------------------------
def agent_out(a: WkAgent) -> dict:
    return {"id": a.id, "run_id": a.run_id, "task_id": a.task_id, "parent_agent_id": a.parent_agent_id, "depth": a.depth,
            "attempt": a.attempt, "role": a.role, "title": a.title, "model_id": a.model_id, "model_fallbacks": a.model_fallbacks or [],
            "tools": a.tools or [], "mode": a.mode, "status": a.status, "step_n": a.step_n, "budget": a.budget or {},
            "used": {"tokens_in": a.used_tokens_in, "tokens_out": a.used_tokens_out, "model_calls": a.used_model_calls,
                     "tool_calls": a.used_tool_calls, "wall_ms": a.used_wall_ms},
            "waiting_on": a.waiting_on or {}, "result_summary": a.result_summary, "error": a.error, "crash_count": a.crash_count,
            "created_at": a.created_at, "started_at": a.started_at, "finished_at": a.finished_at,
            # the same counters under their column names (models.py), as the web reads them
            "used_tokens_in": a.used_tokens_in, "used_tokens_out": a.used_tokens_out, "used_model_calls": a.used_model_calls,
            "used_tool_calls": a.used_tool_calls, "used_wall_ms": a.used_wall_ms}


def task_out(st, t: WkTask, org_id: str) -> dict:
    return {"id": t.id, "key": t.key, "title": t.title, "brief": dec(st, org_id, t.brief_enc), "role": t.role, "depth": t.depth,
            "parent_task_id": t.parent_task_id, "spawned_by_agent_id": t.spawned_by_agent_id, "depends_on": t.depends_on or [],
            "model_pref": t.model_pref or {}, "tools": t.tools or [], "budget": t.budget or {}, "status": t.status,
            "attempt": t.attempt, "max_attempts": t.max_attempts, "last_error": t.last_error, "result_summary": t.result_summary,
            "result_kind": t.result_kind, "created_at": t.created_at, "started_at": t.started_at, "finished_at": t.finished_at}


def call_out(st, tc: WkToolCall, org_id: str) -> dict:
    return {"id": tc.id, "agent_id": tc.agent_id, "run_id": tc.run_id, "step_n": tc.step_n, "idx": tc.idx, "call_id": tc.call_id,
            "tool": tc.tool, "args": dec_json(st, org_id, tc.args_enc, {}), "effect": tc.effect, "risk": tc.risk, "status": tc.status,
            "approval_reason": tc.approval_reason, "decided_by": tc.decided_by, "decided_at": tc.decided_at,
            "exec_backend": tc.exec_backend, "result_summary": tc.result_summary, "error": tc.error, "sources": tc.sources or [],
            "artifacts": tc.artifacts or [], "seconds": tc.seconds, "created_at": tc.created_at, "started_at": tc.started_at,
            "finished_at": tc.finished_at}


def call_event(st, tc: WkToolCall, org_id: str) -> dict:
    """A tool_call event: the full record under `call`, and its main fields flat too (the web reads them at the top level)."""
    c = call_out(st, tc, org_id)
    return {"call": c, "tool_call_id": c["id"], "tool": c["tool"], "args": c["args"], "effect": c["effect"], "risk": c["risk"],
            "status": c["status"], "summary": c["result_summary"]}


def run_out(run: WkRun) -> dict:
    b = run.budget or {}
    return {"id": run.id, "org_id": run.org_id, "profile_id": run.profile_id, "project_id": run.project_id,
            "conversation_id": run.conversation_id, "trigger_message_id": run.trigger_message_id, "title": run.title,
            "mode": run.mode, "status": run.status, "strategy": b.get("strategy", "auto"), "plan_version": run.plan_version,
            "budget": {k: b[k] for k in ("tokens", "wall_s", "tool_calls", "agents", "depth") if k in b},
            "counters": {"tokens_in": run.used_tokens_in, "tokens_out": run.used_tokens_out, "tool_calls": run.used_tool_calls,
                         "agents": run.used_agents, "wall_ms": run.used_wall_ms},
            "max_parallel_agents": run.max_parallel_agents, "cancel_requested": run.cancel_requested,
            "cancel_mode": b.get("cancel_mode"), "graceful_stop": bool(b.get("graceful_stop")),
            "uncancellable_ops": list(b.get("uncancellable_ops") or []),
            "pause_requested": run.pause_requested, "last_event_id": run.last_event_id, "error": run.error,
            "created_at": run.created_at, "started_at": run.started_at, "finished_at": run.finished_at, "updated_at": run.updated_at,
            "used_tokens_in": run.used_tokens_in, "used_tokens_out": run.used_tokens_out, "used_tool_calls": run.used_tool_calls,
            "used_agents": run.used_agents, "used_wall_ms": run.used_wall_ms}


# ---- ownership (404 for everything a person does not own) ----------------------------------------------------------------
def _nf(what: str) -> WorkError:
    return WorkError("not_found", f"No such {what}.", 404)


def run_for(s, user_id: str, rid: str) -> WkRun:
    run = s.get(WkRun, rid)
    if run is None or run.user_id != user_id:
        raise _nf("run")
    return run


def agent_for(s, user_id: str, aid: str) -> tuple[WkAgent, WkRun]:
    a = s.get(WkAgent, aid)
    run = s.get(WkRun, a.run_id) if a else None
    if a is None or run is None or run.user_id != user_id:
        raise _nf("agent")
    return a, run


def call_for(s, user_id: str, tcid: str) -> tuple[WkToolCall, WkRun]:
    tc = s.get(WkToolCall, tcid)
    run = s.get(WkRun, tc.run_id) if tc else None
    if tc is None or run is None or run.user_id != user_id:
        raise _nf("tool call")
    return tc, run


def project_for(s, user_id: str, prj: str) -> WorkProject:
    p = s.get(WorkProject, prj)
    if p is None or p.owner_user_id != user_id:
        raise _nf("project")
    return p


def conversation_for(s, user_id: str, cid: str) -> WorkConversation:
    c = s.get(WorkConversation, cid)
    if c is None or c.owner_user_id != user_id:
        raise _nf("conversation")
    return c


def workspace_of(s, run_or_conv) -> str:
    """The exec-host workspace: the project's when there is one, else the conversation's own."""
    project_id = run_or_conv.project_id
    if project_id:
        p = s.get(WorkProject, project_id)
        if p is not None and p.workspace_id:
            return p.workspace_id
    conv = run_or_conv if isinstance(run_or_conv, WorkConversation) else s.get(WorkConversation, run_or_conv.conversation_id)
    return conv.workspace_id if conv is not None else ""


def principal_of(s, user_id: str):
    u = s.get(User, user_id)
    return (u, services.load_principal(s, u)) if u is not None else (None, None)


def still_allowed(st, s, run: WkRun) -> str | None:
    """None while the person who started the run may still use Work; else the reason it must stop (checked every turn)."""
    from ..models_tenancy import OrgMember
    u, principal = principal_of(s, run.user_id)
    if u is None or u.status != "active":
        return "The person who started this run is no longer an active user."
    m = s.get(OrgMember, (run.org_id, run.user_id))
    if m is None or m.status != "active":
        return "The person who started this run is no longer a member of the organisation."
    try:
        gate.check(st, s, principal)
    except WorkError as e:
        return e.message
    return None


# ---- models ----------------------------------------------------------------------------------------------------------------
def _prefs(s, run_or_conv) -> tuple[dict, list | None, WorkProfile | None, WorkProject | None, WorkConversation | None]:
    prof = s.get(WorkProfile, run_or_conv.profile_id)
    proj = s.get(WorkProject, run_or_conv.project_id) if run_or_conv.project_id else None
    conv = run_or_conv if isinstance(run_or_conv, WorkConversation) else s.get(WorkConversation, run_or_conv.conversation_id)
    prefs: dict = {}
    pool: list[str] | None = None
    for src in ((prof.model_prefs if prof else None), (proj.model_prefs if proj else None), (conv.model_overrides if conv else None)):
        if not isinstance(src, dict):
            continue
        for k in ("orchestrator", "subagent", "research", "coding", "review", "max_models_per_run"):
            v = src.get(k)
            if v not in (None, ""):
                prefs[k] = v
        raw_pool = src.get("pool")
        if isinstance(raw_pool, list):
            clean = [str(x) for x in raw_pool if isinstance(x, str) and x]
            if clean:
                pool = clean
    return prefs, pool, prof, proj, conv


EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
REASONING = ("on", "off", *EFFORTS)


def fit_reasoning(choice: str, levels: list[str]) -> str | None:
    """The person's choice in this model's own terms (helpers may run another model). None = the model's default.
    The web client's fitReasoning says the same."""
    if choice in levels:
        return choice
    eff_in_levels = [e for e in EFFORTS if e in levels]
    if choice == "off":                       # effort levels only: it always reasons, so "off" is its least
        return eff_in_levels[0] if eff_in_levels else None
    if choice in EFFORTS:
        if "on" in levels:
            return "on"
        if eff_in_levels:
            idx = EFFORTS.index(choice)
            return min(eff_in_levels, key=lambda e: (abs(EFFORTS.index(e) - idx), EFFORTS.index(e)))
    return None


def reasoning_for(s, run: WkRun, info: ModelInfo | None, *, st=None) -> str | None:
    """The reasoning choice for one model call: conversation -> project -> profile -> account -> None (model default).
    Read on every call, so a change applies at the next step."""
    if info is None:
        return None
    conv, proj, prof = (s.get(WorkConversation, run.conversation_id),
                        s.get(WorkProject, run.project_id) if run.project_id else None, s.get(WorkProfile, run.profile_id))
    for src in ((conv.model_overrides if conv else None), (proj.model_prefs if proj else None),
                (prof.model_prefs if prof else None)):
        v = (src or {}).get("reasoning")
        if v == "default":
            return None
        if v in REASONING:
            return fit_reasoning(v, info.caps.reasoning_levels)
    if st is not None:
        _, principal = principal_of(s, run.user_id)
        if principal is not None:
            v = gate.user_work_prefs(st, s, principal).get("default_reasoning")
            if v == "default":
                return None
            if v in REASONING:
                return fit_reasoning(v, info.caps.reasoning_levels)
    return None


def effective_research_depth(
    st, s, principal, conv: WorkConversation | None, prof: WorkProfile | None, *, run_strategy: str | None = None
) -> str:
    """conversation -> profile -> user default_research_depth -> 'standard', capped by work2.max_research_depth."""
    conv_meta = s.get(WorkConversationMeta, conv.id) if conv is not None else None
    conv_rp = ((conv_meta.tags_json if conv_meta is not None and isinstance(conv_meta.tags_json, dict) else {}).get("research_prefs") or {})
    prof_rp = (prof.research_prefs if prof is not None else None) or {}
    up = gate.user_work_prefs(st, s, principal) if principal is not None else {}
    raw = conv_rp.get("depth") or prof_rp.get("depth")
    if not raw and run_strategy == "deep":
        raw = "deep"
    if not raw:
        raw = up.get("default_research_depth") or "standard"
    if raw not in gate.DEPTH_ORDER:
        raw = "standard"
    cap = gate.max_research_depth(st, s, principal) if principal is not None else "deep"
    return gate.cap_research_depth(raw, cap)


def apply_mode(st, s, principal, conv: WorkConversation) -> None:
    """A permission change reaches the run that is already working. An agent that had the run's mode gets the new one; an
    agent deliberately started stricter is never made more permissive. Calls already waiting for an answer keep waiting."""
    run = active_run(s, conv.id)
    prof = s.get(WorkProfile, conv.profile_id)
    if run is None or prof is None:
        return
    proj = s.get(WorkProject, conv.project_id) if conv.project_id else None
    new = gate.effective_mode(st, s, principal, profile_mode=prof.permission_mode,
                              project_mode=proj.permission_mode if proj else None, conversation_mode=conv.permission_mode)
    old = run.mode
    if new == old:
        return
    run.mode = new
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalars():
        a.mode = new if a.mode == old else policy.narrow_mode(a.mode, new)
    _touch(run)
    _ev(st, s, run, "run_status", {"status": run.status, "mode": new})


def _ok_model(info: ModelInfo | None, pool: list | None) -> str | None:
    if info is None:
        return "That model does not exist or is not available to you."
    if pool and info.id not in pool and info.real_id not in pool:
        return "That model is not in this profile's model pool."
    if not info.caps.work_ready or info.caps.tools == "none":
        return "That model is not ready for Work (no tool calling or too little context)."
    return None


def _loads_context(s, run_or_conv, info: ModelInfo) -> bool:
    """Would an agent's own choice of this model make the router load a context preset (the same weights again, with a larger
    window)? Only the person chooses those; one that is loaded already, or that the run already works on, is fine."""
    if not isinstance(run_or_conv, WkRun) or "--" not in info.real_id or info.state in ("loaded", "loading"):
        return False
    lead = lead_of(s, run_or_conv.id)
    return lead is None or lead.model_id != info.id


def choose_model(st, s, principal, role: str, run_or_conv, *, requested: str | None = None,
                 exclude: frozenset = frozenset()) -> ModelInfo:
    """Conversation overrides -> project prefs -> profile prefs by role, through modelcaps.choose with the pool restriction.
    A model named by an agent (spawn_agent model=...) must be in the pool and work-ready."""
    mc = deps2.modelcaps(st)
    prefs, pool, _p, _j, _c = _prefs(s, run_or_conv)
    if requested:
        info = mc.get_model(st, s, principal, requested)
        listed = None
        if info is None:          # 0.22.1: the orchestrator often names a model by its router id or label, not its m_... id
            try:
                listed = list(mc.list_models(st, s, principal))
            except Exception:  # noqa: BLE001 - a registry without listing: keep the plain answer
                listed = []
            want = str(requested).strip().lower()
            info = next((i for i in listed if want in (str(i.real_id).lower(), str(i.label).lower())), None)
        why = _ok_model(info, pool)
        if why:
            if info is None and listed:
                ready = [f"{i.id} ({i.label})" for i in listed if i.caps.work_ready and i.caps.tools != "none"
                         and not _loads_context(s, run_or_conv, i)][:12]
                if ready:
                    why += " Models you can give a helper: " + ", ".join(ready) + "."
            raise WorkError("bad_model", why, 422)
        if _loads_context(s, run_or_conv, info):
            raise WorkError("bad_model", "That is a context size of a model, and it is not loaded. Only the person chooses to load "
                                         "one. Give the helper another model, or leave the model out.", 422)
        return info
    pref_role = ROLE_PREF.get(role, "subagent")
    up = gate.user_work_prefs(st, s, principal)
    if pref_role == "orchestrator":
        if "orchestrator" not in prefs and up.get("default_model_work"):
            prefs["orchestrator"] = up["default_model_work"]
    elif pref_role not in prefs and not prefs.get("subagent"):
        dsm = up.get("default_subagent_models") or {}
        if dsm.get(pref_role):
            prefs[pref_role] = dsm[pref_role]
        elif dsm.get("subagent"):
            prefs["subagent"] = dsm["subagent"]
    has_role_pref = bool(prefs.get(pref_role) or prefs.get("subagent"))
    if role != "lead" and pref_role not in prefs and prefs.get("subagent"):
        prefs[pref_role] = prefs["subagent"]
    if isinstance(run_or_conv, WkRun):
        prefs["in_run"] = sorted({m for (m,) in s.execute(select(WkAgent.model_id).where(WkAgent.run_id == run_or_conv.id)).all() if m})
    prefs.setdefault("org_id", run_or_conv.org_id)
    extra_exclude = set(exclude)
    info = None
    for _ in range(8):
        info = mc.choose(st, s, principal, pref_role, prefs=prefs, pool=pool, need=frozenset(),
                         prefer_loaded=True, exclude=frozenset(extra_exclude))
        if info is None or role == "lead" or has_role_pref or not _loads_context(s, run_or_conv, info):
            break
        extra_exclude.add(info.id)
    if _ok_model(info, pool):
        raise WorkError("no_model", "No work-ready model is available to you for this work. An administrator can enable one "
                                    "(it needs tool calling and enough context).", 409)
    return info


# ---- creation --------------------------------------------------------------------------------------------------------------
def used_of(a: WkAgent) -> int:
    """Tokens an agent has used: what its settled calls recorded, plus a reservation still held by a call that has not settled
    (a call in flight, or one interrupted by a restart: it is charged in full; 0.22.9)."""
    return int(a.used_tokens_in or 0) + int(a.used_tokens_out or 0) + int((a.budget or {}).get("res") or 0)


def children_commitment(s, run: WkRun, parent_id: str) -> int:
    """Tokens already promised to an agent's children (0.22.9, revised): a live child holds its whole share, which already
    covers its own children. A finished child counts everything used beneath it, at any depth, exactly once (its own use plus
    the use of each of its children, recursively). Usage is not added to any parent's own counters."""
    kids: dict[str, list] = {}
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.parent_agent_id.isnot(None))).scalars():
        kids.setdefault(a.parent_agent_id, []).append(a)

    def held(c, seen: set) -> int:
        if c.id in seen:                       # a cycle would count twice: never happens, but it must not loop
            return 0
        seen = seen | {c.id}
        if c.status not in AGENT_TERMINAL:
            return int((c.budget or {}).get("tokens") or 0)
        return used_of(c) + sum(held(k, seen) for k in kids.get(c.id, []))
    return sum(held(c, {parent_id}) for c in kids.get(parent_id, []))


def child_share(s, run: WkRun, parent: WkAgent, L: Limits) -> int | None:
    """The token share for a new child of `parent` (0.22.9), or None when it would be below MIN_SHARE (do not start it).
    Lead: the run's tokens minus the lead's protected share, minus what helpers already hold. Other agents: their own share
    minus their own use and end reserve, minus what their children hold. Divided by the agent slots still free in the run."""
    cap = int((run.budget or {}).get("tokens") or L.tokens)
    max_agents = int((run.budget or {}).get("agents") or L.max_agents)
    if parent.parent_agent_id is None:
        total = cap - int(cap * LEAD_SHARE_FRAC)                   # what helpers may hold in all (the lead's part is kept)
        pool = cap - lead_protect(cap, used_of(parent))
    else:
        share_p = int((parent.budget or {}).get("tokens") or 0)
        total = share_p - end_reserve(share_p)
        pool = share_p - used_of(parent) - end_reserve(share_p)
    avail = pool - children_commitment(s, run, parent.id)
    agents_made = s.execute(select(func.count()).select_from(WkAgent).where(WkAgent.run_id == run.id)).scalar_one()
    if parent.parent_agent_id is None:
        slots = max(1, max_agents - int(agents_made))              # the lead's helpers share the run's free agent slots
        cap_child = 2 * (total // max(1, max_agents - 1))
    else:
        slots = max(1, min(max_agents - int(agents_made), NESTED_SLOTS))   # a helper's children share its own share
        cap_child = 2 * (total // NESTED_SLOTS)
    share = min(avail // slots, cap_child)
    return int(share) if share >= MIN_SHARE else None


def _grant(L: Limits, run: WkRun, parent: WkAgent | None, requested: dict | None, tokens: int | None = None) -> dict:
    b = run.budget or {}
    req = {k: v for k, v in (requested or {}).items() if isinstance(v, (int, float)) and v > 0}
    if parent is None:
        g = {"tokens": int(b.get("tokens", L.tokens)), "tool_calls": int(b.get("tool_calls", L.tool_calls)),
             "steps": L.agent_steps * 2, "wall_s": int(b.get("wall_s", L.wall_s))}
    else:
        pb = parent.budget or {}
        left = max(1000, int(pb.get("tokens", L.tokens)) - parent.used_tokens_in - parent.used_tokens_out)
        # 0.22.9: the share comes from child_share (computed in the same transaction); it is never more than the parent has left
        share = tokens if tokens is not None else max(MIN_SHARE, min(left, int(b.get("tokens", L.tokens))))
        g = {"tokens": int(share), "tool_calls": max(5, int(pb.get("tool_calls", L.tool_calls)) // 2),
             "steps": L.agent_steps, "wall_s": int(pb.get("wall_s", L.wall_s))}
    for k in g:
        if k in req:
            g[k] = int(min(g[k], req[k]))
    return g


def new_agent(st, s, run: WkRun, *, task: WkTask, parent: WkAgent | None, role: str, title: str, model_id: str, mode: str,
              budget: dict, depth: int, tools: list | None = None) -> WkAgent:
    a = WkAgent(run_id=run.id, task_id=task.id, parent_agent_id=parent.id if parent else None, depth=depth, attempt=task.attempt,
                role=role, title=title[:300], model_id=model_id, tools=list(tools or []), mode=mode, status="queued", budget=budget,
                waiting_on={})
    s.add(a)
    s.flush()
    _ev(st, s, run, "agent_status", {"agent": agent_out(a)}, agent_id=a.id, task_id=task.id)
    return a


def new_run(st, s, *, user, principal, conv: WorkConversation, goal: str, strategy: str | None = None,
            idempotency_key: str | None = None, trigger_message_id: str | None = None) -> WkRun:
    """A run with its lead task and lead agent (queued). Mode = gate.effective_mode."""
    L = limits(st, s)
    prof = s.get(WorkProfile, conv.profile_id)
    if prof is None or prof.owner_user_id != user.id:
        raise _nf("profile")
    proj = s.get(WorkProject, conv.project_id) if conv.project_id else None
    # 0.22.2: the person's choice again, limited only by the administrator (work2.max_mode). Host isolation, the network
    # policy and credential protection (policy.forbidden) apply in every mode.
    mode = gate.effective_mode(st, s, principal, profile_mode=prof.permission_mode,
                               project_mode=proj.permission_mode if proj else None, conversation_mode=conv.permission_mode)
    eff_depth = effective_research_depth(st, s, principal, conv, prof)
    if strategy not in STRATEGIES:
        strategy = "deep" if eff_depth == "deep" else "auto"
    elif strategy == "deep" and gate.max_research_depth(st, s, principal) != "deep":
        strategy = "auto"
    pl = prof.limits or {}

    def lim(key, default, ceiling):
        v = pl.get(key)
        return int(min(v, ceiling)) if isinstance(v, (int, float)) and v > 0 else int(default)
    budget = {"tokens": lim("tokens", L.tokens, L.tokens), "wall_s": lim("wall_s", L.wall_s, L.wall_s),
              "tool_calls": lim("tool_calls", L.tool_calls, L.tool_calls), "agents": lim("max_agents", L.max_agents, L.max_agents),
              "depth": lim("max_depth", L.max_depth, L.max_depth), "strategy": strategy,
              "plan_approval": mode == "ask" and strategy == "deep"}
    now = clock()
    run = WkRun(org_id=conv.org_id, user_id=user.id, profile_id=conv.profile_id, project_id=conv.project_id,
                conversation_id=conv.id, trigger_message_id=trigger_message_id, idempotency_key=idempotency_key,
                title=first_line(goal, 120) or "Work", goal_enc=enc(st, conv.org_id, goal), mode=mode, status="running",
                budget=budget, max_parallel_agents=max(1, min(lim("max_parallel_agents", L.max_parallel_agents, L.parallel_ceiling),
                                                               L.parallel_ceiling)),
                used_agents=1, started_at=now, created_at=now, updated_at=now)
    s.add(run)
    s.flush()
    info = choose_model(st, s, principal, "lead", conv)
    task = WkTask(run_id=run.id, key=LEAD_KEY, depth=0, title=run.title, brief_enc=enc(st, run.org_id, goal), role="lead",
                  status="ready", max_attempts=1)
    s.add(task)
    s.flush()
    _ev(st, s, run, "run_status", {"status": run.status, "mode": mode, "strategy": strategy, "title": run.title,
                                   "conversation_id": conv.id})
    new_agent(st, s, run, task=task, parent=None, role="lead", title=run.title, model_id=info.id, mode=mode,
              budget=_grant(L, run, None, None), depth=0)
    conv.last_run_id = run.id
    conv.last_active_at = now
    return run


def active_run(s, conversation_id: str, *, include_cancelling: bool = True) -> WkRun | None:
    rows = list(s.execute(select(WkRun).where(WkRun.conversation_id == conversation_id, WkRun.status.not_in(RUN_TERMINAL))
                          .order_by(WkRun.created_at.desc()).limit(5)).scalars())
    if include_cancelling:
        return rows[0] if rows else None
    for r in rows:
        b = r.budget or {}
        if not r.cancel_requested and r.status != "cancelling" and not b.get("graceful_stop"):
            return r
    return None


def lead_of(s, run_id: str) -> WkAgent | None:
    return s.execute(select(WkAgent).where(WkAgent.run_id == run_id, WkAgent.parent_agent_id.is_(None))
                     .order_by(WkAgent.created_at.desc()).limit(1)).scalar_one_or_none()


def add_inbox(st, s, run: WkRun, *, text: str, kind: str = "message", sender: str = "user", target_agent_id: str | None = None,
              client_msg_id: str | None = None, message_id: str | None = None) -> WkInbox:
    row = WkInbox(run_id=run.id, target_agent_id=target_agent_id, sender=sender, kind=kind, client_msg_id=client_msg_id,
                  body_enc=enc_json(st, run.org_id, {"text": text, "message_id": message_id}), status="pending")
    s.add(row)
    s.flush()
    return row


ATTACH_KEYS = ("workspace_path", "source_id", "artifact_id", "title")


def clean_attachments(attachments: list | None) -> list[dict]:
    """The person's attachments ({workspace_path | source_id | artifact_id, title}): known keys only, short strings."""
    out = []
    for a in attachments or []:
        if not isinstance(a, dict):
            continue
        x = {k: str(a[k]).strip()[:500] for k in ATTACH_KEYS if isinstance(a.get(k), str) and str(a[k]).strip()}
        if "workspace_path" in x:
            x["workspace_path"] = x["workspace_path"].removeprefix("/work/").lstrip("/")
        if any(k in x for k in ATTACH_KEYS[:3]):
            out.append(x)
    return out[:20]


def attachment_note(atts: list[dict]) -> str:
    """What the agent reads about the attachments (the stored message keeps the person's text as written)."""
    lines = []
    for a in atts:
        title = f" \"{a['title']}\"" if a.get("title") else ""
        if a.get("workspace_path"):
            lines.append(f"- workspace file /work/{a['workspace_path']}{title} (read it with read_file)")
        elif a.get("artifact_id"):
            lines.append(f"- artifact {a['artifact_id']}{title}")
        else:
            lines.append(f"- source {a['source_id']}{title}")
    return ("\n\n[The person attached]\n" + "\n".join(lines)) if lines else ""


def submit_message(st, s, *, user, principal, cid: str, text: str, kind: str | None = None, attachments: list | None = None,
                   client_msg_id: str | None = None, agent_id: str | None = None, strategy: str | None = None) -> dict:
    """POST /conversations/{cid}/messages: a new run when none is active, else the run's inbox (or its queue)."""
    prof_mod = deps2.profiles(st)
    conv = prof_mod.get_conversation(st, s, principal, cid)
    if conv is None:
        raise _nf("conversation")
    if client_msg_id:
        old = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id,
                                                  WorkMessage.client_msg_id == client_msg_id)).scalar_one_or_none()
        if old is not None:   # the same message sent twice (double click, a retried request): the first answer again
            run = s.execute(select(WkRun).where(WkRun.trigger_message_id == old.id)).scalar_one_or_none()
            if run is not None:
                return {"message_id": old.id, "run_id": run.id, "delivered": "new_run"}
            ib = s.execute(select(WkInbox).where(WkInbox.client_msg_id == client_msg_id, WkInbox.run_id == old.run_id)).scalars().first()
            return {"message_id": old.id, "run_id": old.run_id,
                    "delivered": "queued" if ib is not None and ib.kind == "queue" else "inbox"}
    kind = kind or "message"
    attachments = clean_attachments(attachments)
    agent_text = text + attachment_note(attachments)       # attachments reach the agent, not only the message list
    run = active_run(s, conv.id, include_cancelling=False)
    if run is None:
        idem = hashlib.sha1(f"{conv.id}:{client_msg_id}".encode()).hexdigest() if client_msg_id else None
        run = new_run(st, s, user=user, principal=principal, conv=conv, goal=agent_text, strategy=strategy, idempotency_key=idem)
        msg = prof_mod.append_message(st, s, conv, role="user", text=text, run_id=run.id, attachments=attachments,
                                      client_msg_id=client_msg_id)
        s.flush()
        run.trigger_message_id = msg.id
        return {"message_id": msg.id, "run_id": run.id, "delivered": "new_run", "interrupt": None}
    target = None
    if agent_id:
        a = s.get(WkAgent, agent_id)
        if a is None or a.run_id != run.id:
            raise _nf("agent")
        target = a.id
    msg = prof_mod.append_message(st, s, conv, role="user", text=text, run_id=run.id, attachments=attachments,
                                  client_msg_id=client_msg_id)
    s.flush()
    add_inbox(st, s, run, text=agent_text, kind=kind, target_agent_id=target, client_msg_id=client_msg_id, message_id=msg.id)
    interrupt = None
    if kind in ("interrupt", "redirect"):
        lead = lead_of(s, run.id)
        interrupt = target or (lead.id if lead else None)
        if kind == "redirect":
            for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.status == "pending")).scalars():
                t.status, t.last_error, t.finished_at = "skipped", "Replaced by the person's redirect.", clock()
                _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    _ev(st, s, run, "notice", {"kind": "message_received", "delivery": kind, "message_id": msg.id, "target_agent_id": target})
    _touch(run)
    return {"message_id": msg.id, "run_id": run.id, "delivered": "queued" if kind == "queue" else "inbox", "interrupt": interrupt}


def deliver_inbox(st, s, run: WkRun, a: WkAgent) -> int:
    """Insert pending inbox messages addressed to this agent (the lead gets untargeted ones) as journal steps."""
    from .prompts import inbox as inbox_text
    q = select(WkInbox).where(WkInbox.run_id == run.id, WkInbox.status == "pending", WkInbox.kind != "queue")
    rows = [r for r in s.execute(q.order_by(WkInbox.created_at, WkInbox.id)).scalars()
            if r.target_agent_id == a.id or (r.target_agent_id is None and a.parent_agent_id is None)]
    for r in rows:
        body = dec_json(st, run.org_id, r.body_enc, {}) or {}
        n = a.step_n
        s.add(WkStep(agent_id=a.id, n=n, kind="inbox", content_enc=enc(st, run.org_id,
                     inbox_text(body.get("text", ""), sender=r.sender, kind=r.kind))))
        a.step_n = n + 1
        r.status, r.delivered_agent_id, r.delivered_step, r.delivered_at = "delivered", a.id, n, clock()
        _ev(st, s, run, "inbox_delivered", {"inbox_id": r.id, "kind": r.kind, "sender": r.sender, "step_n": n,
                                            "message_id": body.get("message_id"), "client_msg_id": r.client_msg_id},
            agent_id=a.id, task_id=a.task_id)
    return len(rows)


# ---- conversation context for the lead -----------------------------------------------------------------------------------
def conversation_history(st, s, run: WkRun, *, limit: int = 12, chars: int = 8000) -> list[tuple[str, str]]:
    """The last turns before this run's trigger message (wp_messages, org content purpose per models.py)."""
    q = select(WorkMessage).where(WorkMessage.conversation_id == run.conversation_id, WorkMessage.created_at <= run.created_at)
    if run.trigger_message_id:
        q = q.where(WorkMessage.id != run.trigger_message_id)
    rows = list(s.execute(q.order_by(WorkMessage.created_at.desc()).limit(limit)).scalars())[::-1]
    out, total = [], 0
    for m in rows:
        try:
            text = dec(st, run.org_id, m.content_enc)
        except Exception:  # undecryptable row: leave it out rather than fail the run
            continue
        text = clip(text, 2000)
        total += len(text)
        out.append(("Person" if m.role == "user" else "Assistant" if m.role == "assistant" else "Note", text))
    while out and total > chars:
        total -= len(out.pop(0)[1])
    return out


# ---- plan ------------------------------------------------------------------------------------------------------------------
def plan_of(st, s, run: WkRun) -> dict | None:
    if not run.plan_version:
        return None
    pv = s.get(WkPlanVersion, (run.id, run.plan_version))
    if pv is None:
        return None
    plan = dec_json(st, run.org_id, pv.plan_enc, {}) or {}
    return {"version": pv.version, "author": pv.author, "created_at": pv.created_at, **plan}


def _acyclic(tasks: dict[str, list[str]]) -> str | None:
    state: dict[str, int] = {}

    def visit(k: str, path: list[str]) -> str | None:
        if state.get(k) == 1:
            return " -> ".join(path + [k])
        if state.get(k) == 2:
            return None
        state[k] = 1
        for d in tasks.get(k, []):
            r = visit(d, path + [k])
            if r:
                return r
        state[k] = 2
        return None
    for k in tasks:
        r = visit(k, [])
        if r:
            return r
    return None


def revise_plan(st, s, run: WkRun, *, tasks: list, notes: str = "", author: str = "lead", by_agent: WkAgent | None = None) -> dict:
    """A new plan version. Pending tasks are updated / added / cancelled; running and finished tasks never change."""
    if run.status in RUN_TERMINAL or run.status == "cancelling":
        raise WorkError("finished", "This run has ended; its plan can no longer change.", 409)
    if not isinstance(tasks, list) or not tasks:
        raise WorkError("invalid", "A plan needs at least one task.", 422)
    L = limits(st, s)
    cap = int((run.budget or {}).get("agents", L.max_agents))
    if len(tasks) > cap:
        raise WorkError("invalid", f"A plan can have at most {cap} tasks in this run.", 422)
    existing = {t.key: t for t in s.execute(select(WkTask).where(WkTask.run_id == run.id)).scalars()}
    lead = lead_of(s, run.id)
    spawner = by_agent or lead
    depth = (spawner.depth if spawner else 0) + 1
    if depth > int((run.budget or {}).get("depth", L.max_depth)):
        raise WorkError("invalid", "Delegation depth limit reached: this agent cannot plan tasks for others.", 422)
    clean: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(tasks):
        if not isinstance(raw, dict):
            raise WorkError("invalid", f"Task {i + 1} must be an object.", 422)
        key = str(raw.get("key") or f"t{i + 1}").strip().lower()
        if not KEY_RX.match(key) or key == LEAD_KEY:
            raise WorkError("invalid", f"Task key '{key}' must be 1-40 characters of a-z, 0-9, '-' or '_'.", 422)
        if key in seen:
            raise WorkError("invalid", f"Task key '{key}' is used twice.", 422)
        seen.add(key)
        title = str(raw.get("title") or "").strip()[:300]
        brief = str(raw.get("brief") or "").strip()
        if not title or not brief:
            raise WorkError("invalid", f"Task '{key}' needs a title and a brief.", 422)
        if len(brief) > 8000:
            raise WorkError("invalid", f"The brief of task '{key}' is longer than 8000 characters.", 422)
        role = str(raw.get("role") or "subagent")
        if role not in TASK_ROLES:
            raise WorkError("invalid", f"Task '{key}': role must be one of {', '.join(TASK_ROLES)}.", 422)
        deps = [str(d).strip().lower() for d in (raw.get("depends_on") or []) if str(d).strip()]
        clean.append({"key": key, "title": agent_title(title, brief), "brief": brief, "role": role, "depends_on": deps,
                      "model": raw.get("model") or None, "tools": [str(t) for t in (raw.get("tools") or [])][:40],
                      "budget": {k: v for k, v in (raw.get("budget") or {}).items() if k in ("tokens", "tool_calls", "steps", "wall_s")}})
    keys = {c["key"] for c in clean} | {k for k, t in existing.items() if k != LEAD_KEY and t.status not in ("cancelled", "skipped")}
    for c in clean:
        for d in c["depends_on"]:
            if d not in keys:
                raise WorkError("invalid", f"Task '{c['key']}' depends on '{d}', which is not in the plan.", 422)
    graph = {c["key"]: c["depends_on"] for c in clean}
    for k, t in existing.items():
        if k not in graph and k != LEAD_KEY:
            graph[k] = list(t.depends_on or [])
    cyc = _acyclic(graph)
    if cyc:
        raise WorkError("invalid", f"The plan has a dependency cycle: {cyc}.", 422)
    now = clock()
    changed = {"added": [], "updated": [], "cancelled": [], "kept": []}
    for c in clean:
        t = existing.get(c["key"])
        if t is None:
            t = WkTask(run_id=run.id, key=c["key"], parent_task_id=spawner.task_id if spawner else None,
                       spawned_by_agent_id=spawner.id if spawner else None, depth=depth, title=c["title"],
                       brief_enc=enc(st, run.org_id, c["brief"]), role=c["role"], model_pref={"model": c["model"]} if c["model"] else {},
                       tools=c["tools"], budget=c["budget"], depends_on=c["depends_on"], status="pending", created_at=now)
            s.add(t)
            s.flush()
            changed["added"].append(c["key"])
        elif t.status == "pending":
            t.title, t.brief_enc, t.role, t.depends_on = c["title"], enc(st, run.org_id, c["brief"]), c["role"], c["depends_on"]
            t.tools, t.budget = c["tools"], c["budget"]
            t.model_pref = {"model": c["model"]} if c["model"] else {}
            changed["updated"].append(c["key"])
        else:
            changed["kept"].append(c["key"])
            continue
        _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    for k, t in existing.items():
        if k != LEAD_KEY and k not in seen and t.status == "pending":
            t.status, t.last_error, t.finished_at = "cancelled", "Removed from the plan.", now
            changed["cancelled"].append(k)
            _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    run.plan_version = (run.plan_version or 0) + 1
    plan = {"tasks": clean, "notes": str(notes or "")[:4000]}
    s.add(WkPlanVersion(run_id=run.id, version=run.plan_version, author=author, plan_enc=enc_json(st, run.org_id, plan), created_at=now))
    needs_approval = bool((run.budget or {}).get("plan_approval")) and author != "user" and run.status == "running" \
        and run.plan_version == 1
    if needs_approval:
        run.status = "planned"
        _ev(st, s, run, "run_status", {"status": "planned", "reason": "The plan waits for your approval."})
    _ev(st, s, run, "plan_updated", {"version": run.plan_version, "author": author, "plan": plan, "changes": changed,
                                     "needs_approval": run.status == "planned"})
    if author == "user" and lead is not None and lead.status not in AGENT_TERMINAL:
        add_inbox(st, s, run, text=f"The person changed the plan (version {run.plan_version}). Added: "
                                   f"{', '.join(changed['added']) or 'none'}; changed: {', '.join(changed['updated']) or 'none'}; "
                                   f"removed: {', '.join(changed['cancelled']) or 'none'}. Use plan_get to read it.",
                  sender="system", target_agent_id=lead.id)
    _touch(run)
    return {"version": run.plan_version, "changes": changed, "needs_approval": run.status == "planned"}


def approve_plan(st, s, run: WkRun, by: str) -> None:
    if run.status != "planned":
        raise WorkError("not_planned", "This run is not waiting for a plan approval.", 409)
    run.status = "running"
    _ev(st, s, run, "run_status", {"status": "running", "reason": "Plan approved.", "by": by})
    _touch(run)


# ---- delegation ------------------------------------------------------------------------------------------------------------
def spawn(st, s, run: WkRun, parent: WkAgent, *, principal, title: str, brief: str, role: str = "subagent",
          model: str | None = None, tools: list | None = None, budget: dict | None = None, mode: str | None = None,
          key: str | None = None, depends_on: list | None = None) -> tuple[WkTask, WkAgent | None]:
    """spawn_agent: a dynamic task and, when its dependencies are met, a queued agent. Never blocks the parent."""
    L = limits(st, s)
    b = run.budget or {}
    if run.status in RUN_TERMINAL or run.status in ("cancelling",) or run.cancel_requested:
        raise WorkError("finished", "The run is ending; no new agents can start.", 409)
    if role not in TASK_ROLES:
        raise WorkError("invalid", f"role must be one of {', '.join(TASK_ROLES)}.", 422)
    title, brief = (title or "").strip()[:300], (brief or "").strip()
    if not title or not brief:
        raise WorkError("invalid", "A new agent needs a title and a brief.", 422)
    title = agent_title(title, brief)
    depth = parent.depth + 1
    if depth > int(b.get("depth", L.max_depth)):
        raise WorkError("depth", f"Delegation depth limit ({b.get('depth', L.max_depth)}) reached: do this part yourself.", 422)
    plan = finish_plan(run)
    if plan is not None and depth > plan["D"]:       # 0.22.9 (B5): this run has no time for that depth of helpers
        raise WorkError("depth", "This run has no time left for another level of helpers: do this part yourself.", 422)
    if closing(run):                                  # 0.22.9 (A1): closing (any reason) starts no new helper, not even at its stage
        raise WorkError("budget", "The run is nearly out of time or tokens, so no new agent can start. Do this part yourself, "
                                  "briefly, or leave it out and say so in your answer.", 422)
    st_ = stage(run, depth)
    if st_ is not None and run_clock(run) >= st_[0]:   # 0.22.9: its finishing stage has begun: no helper may start now
        raise WorkError("budget", "The run is nearly out of time or tokens, so no new agent can start. Do this part yourself, "
                                  "briefly, or leave it out and say so in your answer.", 422)
    digest = hashlib.sha1(f"{role}:{brief}".encode()).hexdigest()[:12]
    norm_title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    for t in s.execute(select(WkTask).where(WkTask.run_id == run.id)).scalars():
        if t.key == LEAD_KEY or t.status in ("failed", "cancelled", "skipped", "blocked"):
            continue
        if t.spawned_by_agent_id == parent.id and (t.model_pref or {}).get("digest") == digest:
            raise WorkError("duplicate", f"An agent with the same role and brief already exists ({t.key}); wait for it or use "
                                         "get_result instead of starting it again.", 409)
        t_norm = re.sub(r"[^a-z0-9]+", " ", (t.title or "").lower()).strip()
        if t.spawned_by_agent_id is None and norm_title and (t_norm == norm_title or t.key == norm_title.replace(" ", "_")):
            raise WorkError("duplicate", f"Planned task '{t.key}' ({t.title}) already covers this work and runs automatically; "
                                         "call wait_for instead of spawning a duplicate agent.", 409)
    deps = [str(d) for d in (depends_on or [])]
    known = {t.key: t for t in s.execute(select(WkTask).where(WkTask.run_id == run.id)).scalars()}
    for d in deps:
        if d not in known:
            raise WorkError("invalid", f"depends_on names an unknown task '{d}'.", 422)
    if key:
        key = str(key).strip().lower()
        if not KEY_RX.match(key) or key in known:
            raise WorkError("invalid", f"Task key '{key}' is invalid or already used.", 422)
    else:
        n = s.execute(select(func.count()).select_from(WkTask).where(WkTask.run_id == run.id)).scalar_one()
        key = f"a{n}"
        while key in known:
            n += 1
            key = f"a{n}"
    info = choose_model(st, s, principal, role, run, requested=model) if model else None
    allowed = set(parent.tools or [])
    want = [t for t in (tools or []) if t in allowed] if tools else None
    if tools and not want:
        raise WorkError("invalid", "None of the requested tools are available to you, so the new agent could not use them. "
                                   f"Available: {', '.join(sorted(allowed))}.", 422)
    task = WkTask(run_id=run.id, key=key, parent_task_id=parent.task_id, spawned_by_agent_id=parent.id, depth=depth, title=title,
                  brief_enc=enc(st, run.org_id, brief), role=role,
                  model_pref={"digest": digest, **({"model": info.id} if info else {}), **({"mode": mode} if mode else {})},
                  tools=want or [], budget=dict(budget or {}), depends_on=deps, status="pending", max_attempts=2)
    s.add(task)
    s.flush()
    agent = materialize(st, s, run, task, principal=principal, L=L)
    _touch(run)
    return task, agent


def materialize(st, s, run: WkRun, task: WkTask, *, principal, L: Limits) -> WkAgent | None:
    """A pending task whose dependencies all succeeded gets a queued agent (or is blocked when one failed)."""
    if task.status not in ("pending", "retry_wait"):
        return None
    fresh = task.status == "pending"          # 0.22.9 (B2): a first start takes an agent slot; a retry does not (status is set below)
    deps = [s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key == d)).scalar_one_or_none()
            for d in (task.depends_on or [])]
    bad = [t for t in deps if t is not None and t.status in ("failed", "cancelled", "skipped", "blocked")]
    if bad:
        task.status, task.finished_at = "blocked", clock()
        task.last_error = f"Depends on '{bad[0].key}', which did not succeed."
        _ev(st, s, run, "task_status", {"task": task_out(st, task, run.org_id)}, task_id=task.id)
        return None
    if any(t is None or t.status != "succeeded" for t in deps):
        return None
    if task.status == "retry_wait" and (task.next_attempt_at or 0) > clock():
        return None
    parent = s.get(WkAgent, task.spawned_by_agent_id) if task.spawned_by_agent_id else lead_of(s, run.id)
    if parent is None:
        return None
    pref = task.model_pref or {}
    model_id = pref.get("model")
    if model_id and "digest" not in pref:   # named in a plan (spawn checked its own): the same rules, else the automatic choice
        try:
            model_id = choose_model(st, s, principal, task.role, run, requested=model_id).id
        except WorkError:
            model_id = None
    if not model_id:
        try:
            model_id = choose_model(st, s, principal, task.role, run).id
        except WorkError as e:
            task.status, task.finished_at, task.last_error = "failed", clock(), e.message
            _ev(st, s, run, "task_status", {"task": task_out(st, task, run.org_id)}, task_id=task.id)
            return None
    mode = policy.narrow_mode(parent.mode, pref.get("mode"))
    if task.status == "retry_wait":
        task.attempt += 1
    task.status = "ready"
    share = child_share(s, run, parent, L)
    if share is None:      # 0.22.9: too few tokens left for useful work plus saving: this helper does not start (its wait is woken)
        task.status, task.finished_at = "blocked", clock()      # 0.22.9: the server could not start it: blocked
        task.last_error = "Not started: the run has too few tokens left for another agent."
        _ev(st, s, run, "task_status", {"task": task_out(st, task, run.org_id)}, task_id=task.id)
        return None
    # 0.22.9 (B2): the agent slot is taken only now, when this helper can really start (same transaction as its agent row)
    if fresh and not take(s, run.id, "agents", int((run.budget or {}).get("agents", L.max_agents))):
        task.status, task.finished_at, task.last_error = "blocked", clock(), "The run's agent budget is used up."
        _ev(st, s, run, "task_status", {"task": task_out(st, task, run.org_id)}, task_id=task.id)
        return None
    a = new_agent(st, s, run, task=task, parent=parent, role=task.role, title=task.title, model_id=model_id, mode=mode,
                  budget=_grant(L, run, parent, task.budget, tokens=share), depth=task.depth, tools=None)
    _ev(st, s, run, "task_status", {"task": task_out(st, task, run.org_id)}, task_id=task.id)
    return a


def subtree(s, run_id: str, root_id: str | None) -> list[WkAgent]:
    agents = list(s.execute(select(WkAgent).where(WkAgent.run_id == run_id)).scalars())
    if root_id is None:
        return agents
    kids: dict[str, list[WkAgent]] = {}
    for a in agents:
        kids.setdefault(a.parent_agent_id or "", []).append(a)
    out, todo = [], [a for a in agents if a.id == root_id]
    while todo:
        a = todo.pop()
        out.append(a)
        todo += kids.get(a.id, [])
    return out


def wait_targets(s, run: WkRun, agent: WkAgent, ids: list | None) -> list[str]:
    """Agent ids or task keys -> task ids to wait on (default: every task this agent started that is not finished)."""
    tasks = list(s.execute(select(WkTask).where(WkTask.run_id == run.id)).scalars())
    by_key = {t.key: t for t in tasks}
    if not ids:
        # every task this agent started that is still open or finished since its last completed wait (nothing is missed,
        # nothing is reported twice)
        last = s.execute(select(func.max(WkToolCall.finished_at)).where(
            WkToolCall.agent_id == agent.id, WkToolCall.tool == "wait_for", WkToolCall.status == "succeeded")).scalar_one() or 0
        return [t.id for t in tasks if t.spawned_by_agent_id == agent.id
                and (t.status not in TASK_TERMINAL or (t.finished_at or 0) > last)]
    out = []
    for i in ids:
        i = str(i)
        if i in by_key and i != LEAD_KEY:
            out.append(by_key[i].id)
            continue
        a = s.get(WkAgent, i)
        if a is not None and a.run_id == run.id and a.task_id and a.id != agent.id:
            out.append(a.task_id)
            continue
        t = s.get(WkTask, i)
        if t is not None and t.run_id == run.id and t.key != LEAD_KEY:
            out.append(t.id)
            continue
        raise WorkError("invalid", f"wait_for: '{i}' is not an agent or task of this run.", 422)
    return list(dict.fromkeys(out))


def wait_state(s, spec: dict, frozen: bool = False) -> tuple[bool, list[tuple[WkTask, WkAgent | None]], bool]:
    """-> (condition met, [(task, latest agent)], timed out). 0.22.9 (A6): frozen (the run is paused or being paused): no expiry."""
    rows = []
    for tid in spec.get("tasks") or []:
        t = s.get(WkTask, tid)
        if t is None:
            continue
        a = s.execute(select(WkAgent).where(WkAgent.task_id == t.id).order_by(WkAgent.created_at.desc()).limit(1)).scalar_one_or_none()
        rows.append((t, a))
    done = [t for t, _ in rows if t.status in TASK_TERMINAL]
    met = (len(done) == len(rows)) if spec.get("mode", "all") == "all" else (bool(done) or not rows)
    timed_out = bool(not met and not frozen and float(spec.get("until") or 0) and clock() >= float(spec["until"]))
    return met or bool(timed_out), rows, bool(timed_out)


def fan_in(st, run: WkRun, rows: list[tuple[WkTask, WkAgent | None]], timed_out: bool) -> str:
    """What a waiting parent reads: <= 4 KB per child, the rest through get_result."""
    parts = []
    for t, a in rows:
        head = f"### {t.title} (task {t.key}, agent {a.id if a else '-'}, {t.status}{', partial' if t.result_kind == 'partial' else ''})"
        if t.status in TASK_TERMINAL:
            body = dec(st, run.org_id, t.result_enc) or t.last_error or "(no result)"
            if len(body) > FAN_IN_CHARS:
                body = body[:FAN_IN_CHARS - 100] + f"\n[... cut; the full result: get_result(agent_id='{a.id if a else t.key}') ...]"
        else:
            body = f"Still {t.status}."
        parts.append(f"{head}\n{body}")
    if timed_out:
        parts.append("(The wait timed out; unfinished agents keep running. Call wait_for again or continue without them.)")
    return "\n\n".join(parts) or "There was nothing to wait for."


# ---- cancel / pause / resume -----------------------------------------------------------------------------------------------
def _cancel_calls(st, s, run: WkRun, a: WkAgent, handles: list[str]) -> None:
    now = clock()
    for tc in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id, WkToolCall.status.not_in(CALL_TERMINAL))).scalars():
        if tc.exec_handle and tc.status in ("running", "interrupted") and tc.exec_backend != "wait":
            handles.append(tc.exec_handle)
        tc.status, tc.finished_at, tc.result_summary = "cancelled", now, "Cancelled"
        tc.result_enc = enc(st, run.org_id, "Cancelled.")


def record_uncancellable(st, s, run_id: str, tool: str, detail: str) -> None:
    """Record an external operation whose immediate termination could not be confirmed by the execution layer."""
    run = s.get(WkRun, run_id)
    if run is None:
        return
    b = dict(run.budget or {})
    ops = list(b.get("uncancellable_ops") or [])
    entry = {"tool": str(tool)[:64], "detail": str(detail)[:240], "ts": clock()}
    if not any(x.get("tool") == entry["tool"] and x.get("detail") == entry["detail"] for x in ops):
        ops.append(entry)
        b["uncancellable_ops"] = ops[:25]
        run.budget = b
        _ev(st, s, run, "notice", {"kind": "uncancellable_op", "level": "warn", "tool": entry["tool"],
                                   "text": f"Could not confirm immediate cancellation of {entry['tool']}: {entry['detail']}"})


def maybe_finish_cancelled(st, s, run: WkRun) -> dict:
    """Transition a cancelling run to 'cancelled' immediately once its last live agent exits (no supervisor tick delay)."""
    if run.status in RUN_TERMINAL or not (run.cancel_requested or run.status == "cancelling"):
        return {}
    left = s.execute(select(func.count()).select_from(WkAgent).where(
        WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalar_one()
    if left:
        return {}
    mode = (run.budget or {}).get("cancel_mode") or "normal"
    reason = "Hard-stopped by you." if mode == "hard" else "Cancelled."
    return finish_run(st, s, run, status="cancelled", error=reason)


def cancel_tree(st, s, run: WkRun, *, root_id: str | None = None, reason: str = "Cancelled.", by: str = "user",
                mode: str = "normal") -> dict:
    """Three-mode cancellation (normal | graceful | hard).
    - normal: interrupt active generation/tools, cancel queued/waiting subagents & exec handles, preserve completed work.
    - graceful: prevent new operations, allow current safe operations to finish, checkpoint subagents, write concise summary.
    - hard: immediately cancel all runner coroutines (0s grace), kill exec handles and immediately tear down run sessions."""
    mode = mode if mode in ("normal", "graceful", "hard") else "normal"
    now = clock()
    live, graceful_live, handles, close_sessions = [], [], [], []
    b = dict(run.budget or {})

    if mode == "graceful" and root_id is None and run.status not in RUN_TERMINAL and not run.cancel_requested:
        b["cancel_mode"] = "graceful"
        b["graceful_stop"] = True
        b["graceful_at"] = now
        if b.get("closing_at") is None:
            b["closing_at"] = run_clock(run, now)
        b["closing_reason"] = "graceful stop"
        run.budget = b
        run.pause_requested = False
        # Cancel unstarted pending tasks and queued/paused subagents that have not started work
        for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key != LEAD_KEY,
                                                WkTask.status.in_(("pending", "retry_wait", "ready")))).scalars():
            has_started_agent = s.execute(select(func.count()).select_from(WkAgent).where(
                WkAgent.task_id == t.id, WkAgent.started_at.isnot(None), WkAgent.status.not_in(AGENT_TERMINAL))).scalar_one()
            if not has_started_agent:
                t.status, t.finished_at, t.last_error = "cancelled", now, "Stopped gracefully before starting."
                _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
        for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalars():
            if a.parent_agent_id is not None and a.status not in AGENT_LIVE:
                _cancel_calls(st, s, run, a, handles)
                a.status, a.finished_at, a.error = "cancelled", now, "Stopped gracefully."
                _ev(st, s, run, "agent_finished", {"agent": agent_out(a), "reason": "graceful_stop"}, agent_id=a.id, task_id=a.task_id)
            elif a.status in AGENT_LIVE:
                graceful_live.append(a.id)
        # If lead was paused or waiting on approvals/children with no live children left, wake it for summary
        lead = lead_of(s, run.id)
        live_kids = [a for a in s.execute(select(WkAgent).where(
            WkAgent.run_id == run.id, WkAgent.parent_agent_id.isnot(None), WkAgent.status.not_in(AGENT_TERMINAL))).scalars()]
        if lead is not None and lead.status in ("paused", "waiting_approval", "waiting_input"):
            _cancel_calls(st, s, run, lead, handles)
            lead.status, lead.waiting_on = "queued", {}
            _ev(st, s, run, "agent_status", {"agent": agent_out(lead), "reason": "graceful_stop"}, agent_id=lead.id, task_id=lead.task_id)
        elif lead is not None and lead.status == "waiting_children" and not live_kids:
            tc_id = (lead.waiting_on or {}).get("call") or ""
            tc = s.get(WkToolCall, tc_id) if tc_id else None
            if tc is not None and tc.status not in CALL_TERMINAL:
                tc.status, tc.finished_at, tc.result_summary = "succeeded", now, "Graceful stop"
                tc.result_enc = enc(st, run.org_id, "Graceful stop requested; unstarted helpers were cancelled.")
            lead.status, lead.waiting_on = "queued", {}
            _ev(st, s, run, "agent_status", {"agent": agent_out(lead), "reason": "graceful_stop"}, agent_id=lead.id, task_id=lead.task_id)
        if run.status in ("running", "planned", "paused"):
            run.status = "wrapping_up"
        _ev(st, s, run, "run_status", {"status": run.status, "cancel_mode": "graceful", "graceful_stop": True,
                                       "by": by, "reason": "Stopping gracefully: finishing current operations safely."})
        _touch(run)
        return {"live": [], "graceful": graceful_live, "exec": handles, "close_sessions": [], "mode": "graceful"}

    hard = mode == "hard"
    if root_id is None:
        b["cancel_mode"] = mode
        b["cancel_at"] = now
        b.pop("graceful_stop", None)
        run.budget = b
    agents = subtree(s, run.id, root_id)
    for a in agents:
        if a.status in AGENT_TERMINAL:
            continue
        a.cancel_requested = True
        if a.status in AGENT_LIVE:
            a.status = "cancelling"
            live.append(a.id)
            _ev(st, s, run, "agent_status", {"agent": agent_out(a), "reason": reason, "cancel_mode": mode},
                agent_id=a.id, task_id=a.task_id)
        else:
            _cancel_calls(st, s, run, a, handles)
            a.status, a.finished_at, a.error = "cancelled", now, reason[:500]
            _ev(st, s, run, "agent_finished", {"agent": agent_out(a), "reason": reason}, agent_id=a.id, task_id=a.task_id)
        t = s.get(WkTask, a.task_id) if a.task_id else None
        if t is not None and t.status not in TASK_TERMINAL:
            t.status, t.finished_at, t.last_error = "cancelled", now, reason[:500]
            _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    ids = {a.id for a in agents}
    for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.status.not_in(TASK_TERMINAL))).scalars():
        if (root_id is None and t.key != LEAD_KEY) or (t.spawned_by_agent_id in ids and t.status in ("pending", "retry_wait")):
            t.status, t.finished_at, t.last_error = "cancelled", now, reason[:500]
            _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    if root_id is None and hard:
        for x in s.execute(select(WkExecSession).where(WkExecSession.run_id == run.id, WkExecSession.state == "open")).scalars():
            x.state = "closed"
            close_sessions.append((x.backend, x.remote_id))
    if root_id is None and run.status not in RUN_TERMINAL:
        run.cancel_requested = True
        if live:
            run.status = "cancelling"
            _ev(st, s, run, "run_status", {"status": "cancelling", "cancel_mode": mode, "by": by, "reason": reason})
        else:
            fx = finish_run(st, s, run, status="cancelled", error=reason)
            live += fx.get("cancel_live", [])
            handles += fx.get("exec", [])
    _touch(run)
    return {"live": live, "graceful": [], "exec": handles, "close_sessions": close_sessions, "hard": hard, "mode": mode, "run_id": run.id}


def mark_paused(run: WkRun, t: float) -> None:
    """The whole run is paused: its clock stops from now (0.22.9; stored in run.budget, no schema change)."""
    b = dict(run.budget or {})
    if not b.get("paused_at") and run.started_at:
        b["paused_at"] = t
        run.budget = b


def mark_resumed(s, run: WkRun, t: float, fallback: float | None = None) -> float:
    """The run resumes. Its clock starts again (the paused time is added to paused_s). Every waiting_children agent's deadline
    moves on by the time it was frozen (from the pause request, A6), once: the pause marks are removed here. Approvals keep their
    own settings. A run paused before 0.22.9 has no pause marks: `fallback` (its last change, i.e. the pause request) then stands
    for the start of the pause, so its clock does not count the paused time as working time. -> the seconds the clock was paused."""
    b = dict(run.budget or {})
    req = b.pop("pause_requested_at", None)
    paused_at = b.pop("paused_at", None)
    if paused_at is None and req is None and fallback is not None:
        paused_at = fallback
    if paused_at is None and req is None:
        run.budget = b
        return 0.0
    wait_from = float(req if req is not None else paused_at)
    delta = max(0.0, t - float(paused_at)) if paused_at is not None else 0.0
    if paused_at is not None:
        b["paused_s"] = float(b.get("paused_s") or 0.0) + delta
    run.budget = b
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status == "waiting_children")).scalars():
        w = dict(a.waiting_on or {})
        if w.get("until"):
            w["until"] = float(w["until"]) + max(0.0, t - wait_from)
            a.waiting_on = w
    return delta


def request_pause(st, s, run: WkRun, by: str) -> list[str]:
    if run.status in RUN_TERMINAL or run.status == "cancelling":
        raise WorkError("finished", "This run has ended.", 409)
    if not run.pause_requested:
        b = dict(run.budget or {})
        b["pause_requested_at"] = clock()     # 0.22.9 (A6): waits are frozen from the request, not only from the full pause
        run.budget = b
    run.pause_requested = True
    live = []
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalars():
        if a.status in ("queued", "interrupted"):
            a.status = "paused"
            _ev(st, s, run, "agent_status", {"agent": agent_out(a)}, agent_id=a.id, task_id=a.task_id)
        elif a.status == "running":
            live.append(a.id)
    if not live and run.status != "paused":
        run.status = "paused"
        mark_paused(run, clock())
    _ev(st, s, run, "run_status", {"status": run.status, "pause_requested": True, "by": by})
    _touch(run)
    return live


def resume(st, s, run: WkRun, by: str) -> None:
    if run.status in RUN_TERMINAL or run.status == "cancelling":
        raise WorkError("finished", "This run has ended.", 409)
    if not run.pause_requested and run.status != "paused":
        raise WorkError("not_paused", "This run is not paused.", 409)
    was_paused = run.status == "paused"
    run.pause_requested = False
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status == "paused")).scalars():
        a.status = "queued"
        _ev(st, s, run, "agent_status", {"agent": agent_out(a)}, agent_id=a.id, task_id=a.task_id)
    if run.status == "paused":
        run.status = "running"
    mark_resumed(s, run, clock(), fallback=run.updated_at if was_paused else None)
    _ev(st, s, run, "run_status", {"status": run.status, "by": by, "resumed": True})
    _touch(run)


# ---- approvals -------------------------------------------------------------------------------------------------------------
def decide_call(st, s, tc: WkToolCall, run: WkRun, *, approve: bool, note: str = "", by: str) -> None:
    if tc.status != "awaiting_approval":
        raise WorkError("not_waiting", "That tool call is not waiting for a decision.", 409)
    now = clock()
    tc.decided_by, tc.decided_at = by, now
    note = (note or "").strip()[:2000]
    if approve:
        tc.status = "approved"
    else:
        tc.status, tc.finished_at, tc.result_summary = "denied", now, "Denied by the person"
        tc.result_enc = enc(st, run.org_id, "The person denied this action." + (f" Their note: {note}" if note else "")
                            + " Do not try the same thing again in another form.")
    _ev(st, s, run, "approval_resolved", {"tool_call_id": tc.id, "tool": tc.tool, "decision": "approve" if approve else "deny",
                                          "by": by, "decided_by": by, "note": note}, agent_id=tc.agent_id)
    a = s.get(WkAgent, tc.agent_id)
    if approve and note and a is not None:
        add_inbox(st, s, run, text=f"The person approved {tc.tool} and added: {note}", sender="user", target_agent_id=a.id)
    wake_if_decided(st, s, run, a)
    _touch(run)


def wake_if_decided(st, s, run: WkRun, a: WkAgent | None) -> bool:
    if a is None or a.status != "waiting_approval":
        return False
    left = s.execute(select(func.count()).select_from(WkToolCall).where(WkToolCall.agent_id == a.id,
                                                                         WkToolCall.status == "awaiting_approval")).scalar_one()
    if left:
        return False
    a.status, a.waiting_on = ("paused" if run.pause_requested else "queued"), {}
    _ev(st, s, run, "agent_status", {"agent": agent_out(a)}, agent_id=a.id, task_id=a.task_id)
    return True


# ---- completion ------------------------------------------------------------------------------------------------------------
def citations(st, s, run: WkRun, text: str) -> list[dict]:
    """[n] in the answer -> the run's source number n (wk_sources.meta.n, the number list_sources shows; the research
    workstream assigns it). Markers are read the way compile_report reads them: [3], [2, 3], [2-5], [3, p. 7]; a model
    that cites a table cell as [5, 8] cites both sources (live run: a single-number pattern dropped 3 of 8 cited sources)."""
    from .tools.research import extract_citations     # lazy: the research tools import this module's neighbours
    nums = sorted({n for n in extract_citations(text or "") if 0 < n < 10000})
    if not nums:
        return []
    srcs = list(s.execute(select(WkSource).where(WkSource.run_id == run.id).order_by(WkSource.created_at, WkSource.id)).scalars())
    by_n = {int((x.meta or {})["n"]): x for x in srcs if isinstance((x.meta or {}).get("n"), int)}
    if not by_n:  # sources recorded without a number: the order list_sources falls back to
        by_n = {i + 1: x for i, x in enumerate(x for x in srcs if "skipped" not in (x.meta or {}))}
    return [{"n": n, "source_id": by_n[n].id, "url": by_n[n].final_url or by_n[n].url, "title": by_n[n].title}
            for n in nums if n in by_n]


def in_stage(run: WkRun, a: WkAgent, e: float) -> bool:
    """True while an agent's own finishing stage is running (its saving window)."""
    sg = stage(run, a.depth)
    return sg is not None and sg[0] <= e < sg[1]


SAVE_TOOL_NAMES = ("write_file", "edit_file", "delete_file")


def canon_path(p) -> str:
    """The full workspace path of a save, the same file for every spelling ('/work/a//b.md', 'a/./b.md', 'a\\b.md' -> 'a/b.md').
    Two different files with the same name in different folders stay different."""
    p = str(p or "").strip().replace("\\", "/")
    if p.startswith("/work/"):
        p = p[6:]
    return "/".join(x for x in p.split("/") if x not in ("", "."))[:400]


def _save_calls(st, s, run: WkRun, agent_id: str | None = None, *, status: str | None = None):
    """The save calls of the run in order (write_file, edit_file, delete_file), optionally one agent's, optionally one status.
    The path is the canonical full path (canon_path). 0.22.9 (B3): the order is the run's. A save's place is its event ID (the
    highest ID among its tool_call, tool_result and approval_resolved events); calls without events (saved before the upgrade)
    come first, by finish time, then step, then index. Only a path that more than one agent saved needs the events: they are
    read once, for this run, those agents and those types. An agent's own calls keep their step order."""
    q = select(WkToolCall).where(WkToolCall.run_id == run.id, WkToolCall.tool.in_(SAVE_TOOL_NAMES))
    q = q.where(WkToolCall.status == status) if status else q.where(WkToolCall.status.in_(("succeeded", "failed", "denied")))
    if agent_id:
        q = q.where(WkToolCall.agent_id == agent_id)
    pairs = [(c, canon_path((dec_json(st, run.org_id, c.args_enc, {}) or {}).get("path")))
             for c in s.execute(q.order_by(WkToolCall.step_n, WkToolCall.idx)).scalars()]
    agents_of: dict[str, set] = {}
    for c, p in pairs:
        if p:
            agents_of.setdefault(p, set()).add(c.agent_id)
    shared = {p for p, ags in agents_of.items() if len(ags) > 1}
    if shared:
        ev = _event_ids(st, s, run, {c.agent_id for c, p in pairs if p in shared})
        for path in shared:
            pos = [i for i, (c, p) in enumerate(pairs) if p == path]
            calls = [pairs[i][0] for i in pos]
            def key(c):
                e = ev.get(c.id)
                return (1, e, 0, 0) if e is not None else (0, c.finished_at or 0.0, c.step_n, c.idx)
            ordered = sorted(calls, key=key)
            # keep each agent's own calls in their step order: its slots, in the order of the run, take its calls in step order
            slots: dict[str, list[int]] = {}
            for k, c in enumerate(ordered):
                slots.setdefault(c.agent_id, []).append(k)
            mine: dict[str, list] = {}
            for c in calls:
                mine.setdefault(c.agent_id, []).append(c)
            fill = [None] * len(ordered)
            for aid, idxs in slots.items():
                for k, c in zip(idxs, mine[aid]):
                    fill[k] = c
            for i, c in zip(pos, fill):
                pairs[i] = (c, path)
    for c, p in pairs:
        yield c, p


def _event_ids(st, s, run: WkRun, agent_ids: set) -> dict[str, int]:
    """Tool call id -> the highest event id among its tool_call, tool_result and approval_resolved events. Read once per call."""
    out: dict[str, int] = {}
    if not agent_ids:
        return out
    q = select(WkEvent.id, WkEvent.payload_enc).where(WkEvent.run_id == run.id, WkEvent.agent_id.in_(list(agent_ids)),
                                                    WkEvent.type.in_(("tool_call", "tool_result", "approval_resolved")))
    for eid, blob in s.execute(q).all():
        tcid = (dec_json(st, run.org_id, blob, {}) or {}).get("tool_call_id")
        if tcid and eid > out.get(tcid, 0):
            out[tcid] = eid
    return out


def written_files(st, s, run: WkRun, agent_id: str | None = None) -> list[str]:
    """Files that still exist, in the run's save order (0.22.9): a delete by any agent removes the file, and a write or edit
    after it puts it back. With agent_id: the files that agent wrote or edited since the file was last deleted."""
    files: dict[str, set] = {}
    for c, p in _save_calls(st, s, run, None, status="succeeded"):
        if not p:
            continue
        if c.tool == "delete_file":
            files.pop(p, None)
        else:
            files.setdefault(p, set()).add(c.agent_id)
    return [p for p, writers in files.items() if agent_id is None or agent_id in writers][-40:]


def not_saved(st, s, run: WkRun, agent_id: str | None = None) -> list[str]:
    """Saves that did not happen, each with its reason (0.22.9, corrected 0.22.9). Only the attempts that matter are listed:
    a write_file that failed, was denied or expired, or was stopped by a limit; an edit_file that was denied or expired or
    stopped by a limit (an edit that failed on its arguments, such as old_text not found, is not listed: the saved fields do
    not tell it from a workspace failure, and the agent may have fixed it). delete_file is never listed. A path is listed
    while its latest listed attempt is not followed by a successful write or edit of the same path."""
    last: dict[str, object] = {}
    for c, p in _save_calls(st, s, run, None):
        if c.tool == "delete_file" or not p:
            continue                           # a delete (ok or failed) says nothing about whether a save happened
        if c.status == "succeeded":
            last.pop(p, None)                  # saved: the path is no longer listed
            continue
        if c.status == "denied" or (c.error or "") == "budget" or c.tool == "write_file":
            last.pop(p, None)                  # the latest listed attempt goes to the end of the order
            last[p] = c
    out: list[str] = []
    for p, c in last.items():
        if agent_id and c.agent_id != agent_id:
            continue
        why = (c.result_summary or ("not approved" if c.status == "denied" else "failed")).strip()[:160]
        out.append(f"{p}: {'denied' if c.status == 'denied' else 'failed'} ({why})")
    return out[-20:]


def file_owner(st, s, run: WkRun, path: str) -> str | None:
    """The agent whose successful write or edit holds this path now, or None when nobody does (a delete clears it)."""
    owner = None
    for c, p in _save_calls(st, s, run, None, status="succeeded"):
        if p != path:
            continue
        if c.tool == "delete_file":
            owner = None
        elif c.tool == "edit_file" and owner is not None and _task_key(st, s, owner) != _task_key(st, s, c.agent_id):
            continue                           # an edit keeps the owner's file: the owner stays the owner (0.22.9)
        else:
            owner = c.agent_id
    return owner


def _task_key(st, s, agent_id: str) -> str:
    a = s.get(WkAgent, agent_id)
    return (a.task_id or a.id) if a is not None else agent_id


def _tasks_above(s, a: WkAgent) -> set[str]:
    """The tasks above an agent, up to the lead's, so every attempt at them counts (an agent without a task counts as itself)."""
    above, cur = set(), a
    while cur is not None and cur.parent_agent_id:
        cur = s.get(WkAgent, cur.parent_agent_id)
        if cur is not None:
            above.add(cur.task_id or cur.id)
    return above


def file_refusal(st, s, run: WkRun, caller: WkAgent, path: str, op: str) -> str | None:
    """0.22.9: who may change a file another agent saved (op: write, edit or delete). Ownership belongs to the TASK: every attempt
    at the task may change its files. An agent below the owner's task, at any depth, may always change them. While the owner's
    task is open (waiting for a retry included), no other task changes them, the lead included. Once it has ended, any agent
    may edit (the rest of the file is kept); write and delete are only for the tasks above the owner's (the lead's included)
    and for tasks that depend on it, directly or through other tasks. Above and below go by task, so every attempt counts. Returns the refusal message, or None when the call may go on."""
    oid = file_owner(st, s, run, path)
    owner = s.get(WkAgent, oid) if oid else None
    if owner is None or caller is None:
        return None
    mine, its = caller.task_id or caller.id, owner.task_id or owner.id
    if mine == its or its in _tasks_above(s, caller):      # the same task, or below the owner's task (at any depth)
        return None
    ot = s.get(WkTask, owner.task_id) if owner.task_id else None
    title = (ot.title if ot is not None else owner.title) or "another task"
    is_open = (ot.status not in TASK_TERMINAL) if ot is not None else (owner.status not in AGENT_TERMINAL)
    if is_open:
        return (f"{path} was saved by another agent in this run and belongs to the unfinished task '{title}'. Another agent does "
                "not change it until that task ends; "
                "save your part under a new name (the next number of your topic, such as topic-02.md).")
    if op == "edit":
        return None
    if mine in _tasks_above(s, owner):
        return None
    if ot is not None and caller.task_id and _depends_on_key(s, run, caller.task_id, ot.key):
        return None
    return (f"{path} was saved by another agent in this run, so it is not replaced here. Save your part under a new name "
            "(the next number of your topic, such as topic-02.md).")


def _depends_on_key(s, run: WkRun, task_id: str, key: str) -> bool:
    """Whether the task depends on the task with this key, directly or through other tasks of the run."""
    tasks = {t.key: t for t in s.execute(select(WkTask).where(WkTask.run_id == run.id)).scalars()}
    me = s.get(WkTask, task_id)
    seen, todo = set(), list(me.depends_on or []) if me is not None else []
    while todo:
        k = todo.pop()
        if k == key:
            return True
        if k in seen or k not in tasks:
            continue
        seen.add(k)
        todo.extend(tasks[k].depends_on or [])
    return False


def hold_lead(st, s, run: WkRun, a: WkAgent, text: str) -> bool:
    """The lead tries to finish while helpers are in their finishing stage: its answer is kept, the run stays open, and the lead
    waits for the helpers until its own deadline (once per run). Then it gets one more turn with their results. -> held."""
    e = run_clock(run)
    live = [d for d in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.parent_agent_id.isnot(None),
                                                      WkAgent.status.not_in(AGENT_TERMINAL))).scalars()]
    if (run.budget or {}).get("held_once") or not any(in_stage(run, d, e) for d in live):
        return False
    sg = stage(run, 0)
    b = dict(run.budget or {})
    b["held_once"], b["held_at"] = True, clock()
    run.budget = b
    a.result_enc, a.result_summary = enc(st, run.org_id, text), clip(text, 590)
    a.status = "waiting_children"
    a.waiting_on = {"tasks": [d.task_id for d in live if d.task_id], "mode": "all",
                    "until": at_run_second(run, sg[1]) if sg else clock(), "call": "", "held": True}
    _ev(st, s, run, "agent_status", {"agent": agent_out(a), "reason": "held until the helpers finish"}, agent_id=a.id,
        task_id=a.task_id)
    _touch(run)
    return True


def partial_text(st, s, run: WkRun, a: WkAgent, reason: str) -> str:
    """The result of an agent that is stopped at its deadline: why, what it did not finish, what it wrote, its last words."""
    t = s.get(WkTask, a.task_id) if a.task_id else None
    lines = [f"Stopped at the time limit ({reason}). Not finished: {t.title if t else a.id}."]
    files = written_files(st, s, run, a.id)
    lines.append("Files written: " + ", ".join(files) + "." if files else "No files written.")
    missed = not_saved(st, s, run, a.id)
    if missed:
        lines.append("Not saved: " + "; ".join(missed) + ".")
    said = _said(st, s, run, a.id)
    if said:
        lines.append("Last words: " + said)
    return "\n".join(lines)


def stop_unfinished(st, s, run: WkRun, a: WkAgent, reason: str) -> dict:
    """An agent reaches its stage end (or the run its hard end): its running commands are stopped, its result is what it has,
    marked partial, and its parent is woken by the same check. The lead uses its held answer when it has one. -> effects."""
    fx: dict = {"cancel_live": [], "exec": []}
    if a.status in AGENT_TERMINAL:
        return fx
    _cancel_calls(st, s, run, a, fx["exec"])
    if a.status in AGENT_LIVE or a.status in ("queued", "paused", "waiting_children", "waiting_input", "waiting_approval"):
        fx["cancel_live"].append(a.id)
    a.cancel_requested = True
    text = partial_text(st, s, run, a, reason)
    if a.parent_agent_id is None:
        held = dec(st, run.org_id, a.result_enc) if a.result_enc else ""
        since = float((run.budget or {}).get("held_at") or 0)
        others = [t for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key != LEAD_KEY,
                                                            WkTask.status == "succeeded")).scalars()
                  if t.finished_at and t.finished_at >= since]
        if held:
            late = [t.title for t in others]
            text = held + ("\n\nResults that arrived later (not in the answer above): " + "; ".join(late) + "."
                           if late else "")
        else:
            text = "Stopped at the time limit (" + reason + "): the answer could not be written in time.\n" + text
            unfinished = [t.title for t in s.execute(select(WkTask).where(
                WkTask.run_id == run.id, WkTask.key != LEAD_KEY, WkTask.status.not_in(TASK_TERMINAL))).scalars()]
            if unfinished:
                text += "\nUnfinished tasks: " + "; ".join(unfinished) + "."
        text += "\n" + "Files written in this run: " + (", ".join(written_files(st, s, run)) or "none") + "."
        missed = not_saved(st, s, run)
        if missed:
            text += "\nNot saved: " + "; ".join(missed) + "."
    got = finish_agent(st, s, run, a, text=text, partial=True) or {}
    fx["cancel_live"] += got.get("cancel_live", [])
    fx["exec"] += got.get("exec", [])
    for k, v in got.items():
        fx.setdefault(k, v)
    return fx


def finish_agent(st, s, run: WkRun, a: WkAgent, *, text: str, partial: bool = False) -> dict:
    """An agent's final result. The lead's result ends the run (see finish_run)."""
    if a.parent_agent_id is None and not partial and hold_lead(st, s, run, a, text):
        return {"held": True}
    missed = not_saved(st, s, run, a.id)
    if missed and "Not saved:" not in (text or ""):
        text = (text or "") + "\nNot saved: " + "; ".join(missed) + "."
    now = clock()
    a.status, a.finished_at = "succeeded", now
    a.result_enc, a.result_summary = enc(st, run.org_id, text), clip(text, 590)
    a.waiting_on = {}
    t = s.get(WkTask, a.task_id) if a.task_id else None
    if t is not None:
        t.status, t.finished_at = "succeeded", now
        t.result_enc, t.result_summary, t.result_kind = a.result_enc, a.result_summary, "partial" if partial else "final"
        _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    _ev(st, s, run, "agent_finished", {"agent": agent_out(a), "partial": partial}, agent_id=a.id, task_id=a.task_id)
    if a.parent_agent_id is None:
        return finish_run(st, s, run, status="partial_success" if partial else None, result=text, lead=a)
    _touch(run)
    return {}


def fail_agent(st, s, run: WkRun, a: WkAgent, *, error: str, retryable: bool = False, partial_text: str = "") -> dict:
    now = clock()
    a.status, a.finished_at, a.error, a.waiting_on = "failed", now, error[:500], {}
    if partial_text:
        a.result_enc, a.result_summary = enc(st, run.org_id, partial_text), clip(partial_text, 590)
    t = s.get(WkTask, a.task_id) if a.task_id else None
    _ev(st, s, run, "agent_finished", {"agent": agent_out(a)}, agent_id=a.id, task_id=a.task_id)
    if t is not None and t.status not in TASK_TERMINAL:
        t.last_error = error[:500]
        if partial_text:
            t.result_enc, t.result_summary, t.result_kind = a.result_enc, a.result_summary, "partial"
        if retryable and a.parent_agent_id is not None and t.attempt + 1 < t.max_attempts and not run.cancel_requested:
            from .journal import backoff
            t.status, t.next_attempt_at = "retry_wait", now + backoff(t.attempt)
        else:
            t.status, t.finished_at = "failed", now
        _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    if a.parent_agent_id is None:
        return finish_run(st, s, run, status="failed", error=error, lead=a, result=partial_text)
    _touch(run)
    return {}


def finish_run(st, s, run: WkRun, *, status: str | None = None, result: str = "", error: str = "",
               lead: WkAgent | None = None) -> dict:
    """Terminal run: status, final answer mirrored into the conversation (role assistant, citations) + 'message' event, the
    rest of the tree cancelled, queued messages turned into a follow-up run. -> side effects for the supervisor."""
    if run.status in RUN_TERMINAL:
        return {}
    now = clock()
    effects: dict = {"closed_run": run.id, "cancel_live": [], "exec": []}
    # 0.22.9: the tasks still open when the run finishes (counted before they are closed below); a task that was skipped,
    # redirected, removed from the plan or cancelled on purpose is not unfinished.
    open_at_end = s.execute(select(func.count()).select_from(WkTask).where(
        WkTask.run_id == run.id, WkTask.key != LEAD_KEY, WkTask.status.not_in(TASK_TERMINAL))).scalar_one()
    for a in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalars():
        if lead is not None and a.id == lead.id:
            continue
        a.cancel_requested = True
        if a.status in AGENT_LIVE:
            a.status = "cancelling"
            effects["cancel_live"].append(a.id)
        else:
            _cancel_calls(st, s, run, a, effects["exec"])
            a.status, a.finished_at, a.error = "cancelled", now, "The run ended."
            _ev(st, s, run, "agent_finished", {"agent": agent_out(a), "reason": "The run ended."}, agent_id=a.id, task_id=a.task_id)
    for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.status.not_in(TASK_TERMINAL))).scalars():
        t.status, t.finished_at, t.last_error = ("skipped" if t.status == "pending" else "cancelled"), now, "The run ended."
        _ev(st, s, run, "task_status", {"task": task_out(st, t, run.org_id)}, task_id=t.id)
    if status is None:
        failed = s.execute(select(func.count()).select_from(WkTask).where(
            WkTask.run_id == run.id, WkTask.key != LEAD_KEY, WkTask.status.in_(("failed", "blocked")))).scalar_one()
        # A task's last result is partial when it stopped at its deadline (a later attempt that finished properly makes it final).
        partial_results = s.execute(select(func.count()).select_from(WkTask).where(
            WkTask.run_id == run.id, WkTask.key != LEAD_KEY, WkTask.result_kind == "partial")).scalar_one()
        # 0.22.9 (restored, round 5): once the run is closing, a call refused by a limit, or a failed spawn, plan_revise or
        # propose_plan, makes the result partial. Before closing these do not, and neither does a refused save alone.
        closed_refused = 0
        if closing(run):
            closed_refused = s.execute(select(func.count()).select_from(WkToolCall).where(
                WkToolCall.run_id == run.id, WkToolCall.status == "failed",
                or_(WkToolCall.error == "budget", WkToolCall.tool.in_(("spawn_agent", "plan_revise", "propose_plan"))))).scalar_one()
        # Partial: a task failed or was blocked (the server could not start it included), a task was still open when the lead
        # finished, a task's last result is partial, a limit refused a call while closing, or the run is wrapping up.
        status = ("partial_success" if failed or open_at_end or partial_results or closed_refused
                  or run.status == "wrapping_up" else "succeeded")
    run.status, run.finished_at, run.updated_at = status, now, now
    run.used_wall_ms = int((now - (run.started_at or run.created_at)) * 1000)
    if result:
        run.result_enc = enc(st, run.org_id, result)
    if error:
        run.error = error[:500]
    rb = run.budget or {}
    _ev(st, s, run, "run_status", {"status": status, "error": run.error,
                                   "cancel_mode": rb.get("cancel_mode"),
                                   "uncancellable_ops": list(rb.get("uncancellable_ops") or [])})
    _mirror(st, s, run, status=status, result=result, error=error)
    for x in s.execute(select(WkExecSession).where(WkExecSession.run_id == run.id, WkExecSession.state == "open")).scalars():
        effects.setdefault("close_sessions", []).append(x.id)
    effects["follow_up"] = _follow_up(st, s, run)
    return effects


def _mirror(st, s, run: WkRun, *, status: str, result: str, error: str) -> None:
    u, principal = principal_of(s, run.user_id)
    if principal is None:
        return
    prof_mod = deps2.profiles(st)
    try:
        conv = prof_mod.get_conversation(st, s, principal, run.conversation_id)
    except WorkError:
        return  # the conversation was deleted while the run worked: nothing to mirror into
    if status == "cancelled" and not result:
        return
    if result:
        cites = citations(st, s, run, result)
        msg = prof_mod.append_message(st, s, conv, role="assistant", text=result, run_id=run.id, citations=cites)
        body = clip(result, 20000)
        sp = answer_speed(st, s, run, result)   # the reply that wrote the answer, when it had a measured speed
        _ev(st, s, run, "message", {"message_id": getattr(msg, "id", None), "role": "assistant", "text": body, "content": body,
                                    "citations": cites, "partial": status == "partial_success",
                                    **({"answer_speed": sp} if sp else {})})
    else:
        text = f"The run did not finish: {error or 'unknown error'}"
        msg = prof_mod.append_message(st, s, conv, role="system", text=text, run_id=run.id)
        _ev(st, s, run, "message", {"message_id": getattr(msg, "id", None), "role": "system", "text": text, "content": text})


def _follow_up(st, s, run: WkRun) -> str | None:
    """Messages queued (or sent too late to be delivered) start the next run (investigation 04 section 3.10)."""
    rows = list(s.execute(select(WkInbox).where(WkInbox.run_id == run.id, WkInbox.status == "pending", WkInbox.sender == "user")
                          .order_by(WkInbox.created_at, WkInbox.id)).scalars())
    for r in s.execute(select(WkInbox).where(WkInbox.run_id == run.id, WkInbox.status == "pending", WkInbox.sender != "user")).scalars():
        r.status = "dropped"
    if not rows:
        return None
    if run.status == "cancelled":
        for r in rows:
            r.status = "dropped"
        _ev(st, s, run, "notice", {"kind": "queue_dropped", "count": len(rows),
                                   "text": "Queued messages were not started because the run was cancelled."})
        return None
    u, principal = principal_of(s, run.user_id)
    conv = s.get(WorkConversation, run.conversation_id)
    if u is None or conv is None or still_allowed(st, s, run):
        for r in rows:
            r.status = "dropped"
        return None
    bodies = [dec_json(st, run.org_id, r.body_enc, {}) or {} for r in rows]
    text = "\n\n".join(b.get("text", "") for b in bodies if b.get("text"))
    try:
        nxt = new_run(st, s, user=u, principal=principal, conv=conv, goal=text,
                      strategy=(run.budget or {}).get("strategy"), trigger_message_id=bodies[0].get("message_id"))
    except WorkError as e:
        for r in rows:
            r.status = "dropped"
        _ev(st, s, run, "notice", {"kind": "follow_up_failed", "text": e.message})
        return None
    for r in rows:
        r.status, r.delivered_at = "delivered", clock()
        mid = (dec_json(st, run.org_id, r.body_enc, {}) or {}).get("message_id")
        m = s.get(WorkMessage, mid) if mid else None
        if m is not None:
            m.run_id = nxt.id
    # next_run_id, not run_id: a durable event's run_id is the run whose stream carries it (events._row)
    _ev(st, s, run, "notice", {"kind": "follow_up", "next_run_id": nxt.id, "text": "Your queued message started a new run."})
    return nxt.id


# ---- views -----------------------------------------------------------------------------------------------------------------
def artifact_records(s, run_ids: list[str] | None = None, *, run: WkRun | None = None) -> list[tuple[str, str, dict]]:
    """The artifact records the tool calls of runs saved: (run_id, agent_id, record) in call order. One query for the given
    runs (or for one run); the records are the ones the tool_result and artifact_added events carry, so the chat and the
    event stream agree. Reads only the three columns it needs (no arguments or results)."""
    q = select(WkToolCall.run_id, WkToolCall.agent_id, WkToolCall.artifacts).where(WkToolCall.artifacts.isnot(None))
    if run is not None:
        q = q.where(WkToolCall.run_id == run.id)
    elif run_ids is not None:
        if not run_ids:
            return []
        q = q.where(WkToolCall.run_id.in_(run_ids))
    q = q.order_by(WkToolCall.step_n, WkToolCall.idx)
    out: list[tuple[str, str, dict]] = []
    for rid, aid, arts in s.execute(q).all():
        for x in arts if isinstance(arts, list) else []:
            if isinstance(x, dict):
                out.append((rid, aid or "", x))
    return out


def run_view(st, s, run: WkRun) -> dict:
    tasks = list(s.execute(select(WkTask).where(WkTask.run_id == run.id).order_by(WkTask.created_at)).scalars())
    agents = list(s.execute(select(WkAgent).where(WkAgent.run_id == run.id).order_by(WkAgent.created_at)).scalars())
    pending = s.execute(select(func.count()).select_from(WkToolCall).where(WkToolCall.run_id == run.id,
                                                                           WkToolCall.status == "awaiting_approval")).scalar_one()
    approvals = [call_out(st, tc, run.org_id) for tc in s.execute(
        select(WkToolCall).where(WkToolCall.run_id == run.id, WkToolCall.status == "awaiting_approval")).scalars()]
    # the run's saved artifacts ride with its snapshot, so the panel can list them without replaying the run's events
    saved = [{**x, "agent_id": aid, "run_id": rid} for rid, aid, x in artifact_records(s, run=run)]
    return {**run_out(run), "plan": plan_of(st, s, run), "tasks": [task_out(st, t, run.org_id) for t in tasks],
            "agents": [agent_out(a) for a in agents],
            "running_agents": running_agents(st, s, run) if run.status not in RUN_TERMINAL else [],
            "pending_approvals": pending, "approvals": approvals,
            "answer_speed": answer_speed(st, s, run) if run.result_enc else None,
            "artifact_count": len(saved), "artifacts": saved}


def list_runs(st, s, user_id: str, *, active: bool, limit: int = 50, project_id: str | None = None) -> list[dict]:
    q = select(WkRun).where(WkRun.user_id == user_id)
    if project_id is not None:
        q = q.where(WkRun.project_id == project_id)
    if active:
        q = q.where(WkRun.status.not_in(RUN_TERMINAL))
    out = []
    # no artifact count here: the web reads it from a run's snapshot (run_view), and the active list is polled every few seconds
    for run in s.execute(q.order_by(WkRun.updated_at.desc()).limit(limit)).scalars():
        n = s.execute(select(func.count()).select_from(WkToolCall).where(WkToolCall.run_id == run.id,
                                                                         WkToolCall.status == "awaiting_approval")).scalar_one()
        out.append({**run_out(run), "pending_approvals": n, **({"agents": running_agents(st, s, run)} if active else {})})
    return out


def _said(st, s, run: WkRun, agent_id: str) -> str:
    """The newest public words of an agent's saved steps (never internal reasoning)."""
    for x in s.execute(select(WkStep).where(WkStep.agent_id == agent_id, WkStep.kind == "assistant")
                       .order_by(WkStep.n.desc()).limit(5)).scalars():
        words = proto.strip_thinking(dec(st, run.org_id, x.content_enc) or "").strip()
        if words:
            return words[-400:]
    return ""


def running_agents(st, s, run: WkRun) -> list[dict]:
    """The unfinished agents of a run and what each is doing now (public activity only; never private reasoning)."""
    agents = list(s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))
                            .order_by(WkAgent.created_at)).scalars())
    calls: dict[str, WkToolCall] = {}
    for tc in s.execute(select(WkToolCall).where(WkToolCall.run_id == run.id, WkToolCall.status == "running")
                        .order_by(WkToolCall.started_at)).scalars():
        calls[tc.agent_id] = tc
    h, out = events.hub(st), []
    for a in agents:
        tc = calls.get(a.id)
        args = dec_json(st, run.org_id, tc.args_enc, {}) if tc else {}
        brief = {k: v[:200] for k, v in args.items() if isinstance(v, str)} if isinstance(args, dict) else {}
        raw_live = h.peek(run.id, a.id)
        live = {**raw_live, "reasoning": ""} if raw_live else None
        said = "" if live and live.get("text") else _said(st, s, run, a.id)
        out.append({"id": a.id, "parent_agent_id": a.parent_agent_id, "role": a.role, "title": a.title, "status": a.status,
                    "model_id": a.model_id, "started_at": a.started_at,
                    "doing": {"call": {"tool": tc.tool, "args": brief} if tc else None, "live": live, "said": said}})
    return out


def step_speeds(st, s, run: WkRun, agent_id: str) -> dict[int, dict]:
    """The speed of each saved model reply of one agent, read from its step events (the steps table has no column for it):
    {step n: {tokens_per_s, tps_source}}. Steps recorded before speeds existed have no entry."""
    out: dict[int, dict] = {}
    for blob in s.execute(select(WkEvent.payload_enc).where(WkEvent.run_id == run.id, WkEvent.agent_id == agent_id,
                                                            WkEvent.type == "step")).scalars():
        body = dec_json(st, run.org_id, blob, {})
        if isinstance(body, dict) and isinstance(body.get("n"), int) and isinstance(body.get("tokens_per_s"), (int, float)) \
                and not isinstance(body.get("tokens_per_s"), bool):
            out[body["n"]] = {"tokens_per_s": body["tokens_per_s"], "tps_source": str(body.get("tps_source") or "")}
    return out


def answer_speed(st, s, run: WkRun, text: str | None = None) -> dict | None:
    try:
        return _answer_speed(st, s, run, text)
    except Exception:   # a speed is extra: it never fails the caller
        return None


def _answer_speed(st, s, run: WkRun, text: str | None = None) -> dict | None:
    """The speed of the model reply that wrote the run's final answer: the lead's last reply whose words are that answer.
    None when no reply matches (an answer put together without a model reply) or that reply had no measured speed."""
    want = (dec(st, run.org_id, run.result_enc) if text is None else text).strip()
    if not want:
        return None
    lead = s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.parent_agent_id.is_(None))
                     .order_by(WkAgent.created_at)).scalars().first()
    if lead is None:
        return None
    # the answer given with the finish tool is written in the arguments of the reply that made that call
    for tc in s.execute(select(WkToolCall).where(WkToolCall.agent_id == lead.id, WkToolCall.tool == "finish")
                        .order_by(WkToolCall.step_n.desc()).limit(50)).scalars():
        args = dec_json(st, run.org_id, tc.args_enc, {})
        if isinstance(args, dict) and str(args.get("result") or "").strip() == want:
            return step_speeds(st, s, run, lead.id).get(tc.step_n)
    for x in s.execute(select(WkStep).where(WkStep.agent_id == lead.id, WkStep.kind == "assistant")
                       .order_by(WkStep.n.desc()).limit(200)).scalars():
        if dec(st, run.org_id, x.content_enc).strip() == want:
            return step_speeds(st, s, run, lead.id).get(x.n)
    return None


def transcript(st, s, run: WkRun, a: WkAgent) -> dict:
    steps = list(s.execute(select(WkStep).where(WkStep.agent_id == a.id).order_by(WkStep.n)).scalars())
    calls = list(s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id).order_by(WkToolCall.step_n, WkToolCall.idx)).scalars())
    try:
        speeds = step_speeds(st, s, run, a.id)
    except Exception:   # extra data: the transcript still loads without it
        speeds = {}
    return {"agent": agent_out(a), "last_event_id": run.last_event_id,
            "steps": [{"n": x.n, "kind": x.kind, "content": clip(dec(st, run.org_id, x.content_enc), RESULT_CHARS * 2),
                       "reasoning": clip(dec(st, run.org_id, x.reasoning_enc), RESULT_CHARS), "tool_calls": x.tool_calls or [],
                       "tokens_in": x.tokens_in, "tokens_out": x.tokens_out, "finish_reason": x.finish_reason,
                       "model_id": x.model_id, "seconds": x.seconds, "created_at": x.created_at, **speeds.get(x.n, {})} for x in steps],
            "tool_calls": [call_out(st, tc, run.org_id) for tc in calls]}


def call_result(st, tc: WkToolCall, run: WkRun) -> dict:
    return {**call_out(st, tc, run.org_id), "content": clip(dec(st, run.org_id, tc.result_enc), RESULT_CHARS * 5)}


def mode_allows(ceiling: str, mode: str) -> bool:
    return MODE_ORDER.get(mode, 0) <= MODE_ORDER.get(ceiling, 0)
