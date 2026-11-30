"""One agent's loop (investigation 04 sections 3.3, 3.5, 3.7): gate -> load -> (run pending tool calls | model turn) -> record.

Journal-first: an assistant step and the tool calls it requested are inserted in ONE fenced transaction, each with its policy
decision (approved / awaiting_approval / denied). Tool calls are marked running before they start and completed in another
fenced transaction. A restart therefore finds every call in a definite state and replays it by the tool's effect class:
`rerun` (reads, full-content writes), `reattach` (commands: the exec handle and the idempotency key find the same process),
`interrupt` / `never` (tell the model it may or may not have happened).

The runner never holds a model slot while it waits: waiting for children, approvals, input, a retry backoff or a pause ends
the coroutine (the supervisor re-queues the agent when the condition holds).
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from dataclasses import dataclass, field

from sqlalchemy import select

from . import deps2, events, prompts, runs
from .contracts import ExecUnavailable, LLMEvent, ToolCtx, ToolResult, ToolSpec
from .gate import WorkError
from .journal import (CALL_TERMINAL, LeaseLost, args_hash, backoff, clip, dec, dec_json, enc, enc_json, est_tokens,
                      first_line, idem_key, in_db, limits, owned, read, reserve_tokens, run_in, settle_tokens, take, write)
from .models import WkAgent, WkRun, WkStep, WkTask, WkToolCall, WorkProfile, WorkProject
from .tools import core

log = logging.getLogger("semechka.work")

CANCEL_GRACE_S = 5.0
BUSY_POLL_S = 10.0
BUSY_WAIT_S = 900.0
STEP_RETRIES = 3
REPAIRS = 2
LOOP_NUDGE, LOOP_FAIL = 3, 5
MARGIN_TOKENS = 256


class ContextOverflow(Exception):
    pass


@dataclass
class Snap:
    run: WkRun
    agent: WkAgent
    user_id: str
    principal: object
    steps: list
    calls: list
    info: object                  # ModelInfo | None
    L: object
    workspace_id: str
    pending: list = field(default_factory=list)
    reasoning: str | None = None


@dataclass
class Turn:
    text: str = ""
    reasoning: str = ""
    calls: list = field(default_factory=list)
    usage: dict | None = None
    finish: str | None = None
    error: LLMEvent | None = None
    interrupted: bool = False
    cancelled: bool = False
    seconds: float = 0.0


def turn_speed(res: "Turn") -> dict:
    """The reply's speed for its saved step event (tokens_per_s, tps_source); empty when the model call gave none."""
    u = res.usage or {}
    return {k: u[k] for k in ("tokens_per_s", "tps_source") if u.get(k) is not None}


def call_done(c: WkToolCall) -> bool:
    return c.status in CALL_TERMINAL or (c.status == "interrupted" and c.finished_at is not None)


def call_runnable(c: WkToolCall) -> bool:
    return c.status in ("approved", "running") or (c.status == "interrupted" and c.finished_at is None)


# ---- transcript -> chat messages, fitted to the model's window -------------------------------------------------------------
def build_messages(st, run: WkRun, steps: list, calls: list) -> list[dict]:
    by_step: dict[int, list] = {}
    for c in calls:
        by_step.setdefault(c.step_n, []).append(c)
    msgs: list[dict] = []
    for x in steps:
        text = dec(st, run.org_id, x.content_enc)
        if x.kind == "system":
            msgs.append({"role": "system", "content": text})
        elif x.kind == "assistant":
            m: dict = {"role": "assistant", "content": text}
            cs = sorted(by_step.get(x.n, []), key=lambda c: c.idx)
            if cs:
                m["tool_calls"] = [{"id": c.call_id, "type": "function", "function": {
                    "name": c.tool, "arguments": json.dumps(dec_json(st, run.org_id, c.args_enc, {}), separators=(",", ":"))}}
                    for c in cs]
            msgs.append(m)
            for c in cs:
                body = dec(st, run.org_id, c.result_enc) or ("(no result)" if not call_done(c) else f"({c.status})")
                msgs.append({"role": "tool", "tool_call_id": c.call_id, "content": body})
        else:  # user, inbox, summary
            msgs.append({"role": "user", "content": text})
    return msgs


def _size(msgs: list[dict], extra: int) -> int:
    n = extra
    for m in msgs:
        n += est_tokens(m.get("content") or "") + 8
        for tc in m.get("tool_calls") or []:
            n += est_tokens(tc["function"]["arguments"]) + 12
    return n


def _digest(groups: list[list[dict]]) -> str:
    lines = []
    for g in groups:
        for m in g:
            if m["role"] == "assistant":
                names = ", ".join(tc["function"]["name"] for tc in m.get("tool_calls") or [])
                t = first_line(m.get("content") or "", 160)
                lines.append(f"- {t}" + (f" [called {names}]" if names else ""))
            elif m["role"] == "tool":
                lines.append(f"  -> {first_line(m.get('content') or '', 100)}")
            elif m["role"] == "user":
                lines.append(f"- message: {first_line(m.get('content') or '', 140)}")
    return clip("[Orchestrator] Earlier steps were summarised to fit the model's context window:\n" + "\n".join(lines), 3000)


def fit(msgs: list[dict], *, tools: list | None, context: int, max_tokens: int) -> list[dict]:
    """Never exceed caps.context: shorten old tool results, then summarise the oldest steps, then shorten the newest results.
    The system prompt and the task (first user message) are always kept; assistant/tool pairs are never split."""
    budget = context - max_tokens - MARGIN_TOKENS
    extra = est_tokens(json.dumps(tools)) if tools else 0
    if _size(msgs, extra) <= budget:
        return msgs
    head, rest = msgs[:2], msgs[2:]
    groups: list[list[dict]] = []
    for m in rest:
        if m["role"] == "assistant" or not groups:
            groups.append([])
        groups[-1].append(dict(m))

    def flat(dropped: list, gs: list) -> list[dict]:
        out = list(head)
        if dropped:
            out.append({"role": "user", "content": _digest(dropped)})
        for g in gs:
            out += g
        return out

    def cap_tools(gs: list, n: int, *, last: bool) -> None:
        for g in (gs if last else gs[:-1]):
            for m in g:
                if m["role"] == "tool":
                    m["content"] = clip(m["content"], n)
    for n in (1500, 600):
        cap_tools(groups, n, last=False)
        if _size(flat([], groups), extra) <= budget:
            return flat([], groups)
    dropped: list = []
    while len(groups) > 1:
        dropped.append(groups.pop(0))
        cand = flat(dropped, groups)
        if _size(cand, extra) <= budget:
            return cand
    for n in (2000, 600, 200):
        cap_tools(groups, n, last=True)
        cand = flat(dropped, groups)
        if _size(cand, extra) <= budget:
            return cand
    raise ContextOverflow("The task does not fit the model's context window.")


# ---- the runner --------------------------------------------------------------------------------------------------------------
class AgentRunner:
    def __init__(self, sup, agent_id: str, epoch: int):
        self.sup, self.st, self.agent_id, self.epoch = sup, sup.st, agent_id, epoch
        self.task: asyncio.Task | None = None
        self.cancel_ev = asyncio.Event()
        self.model_cancel: asyncio.Event | None = None
        self.call_cancels: dict[str, asyncio.Event] = {}
        self._interruptible: dict[str, bool] = {}
        self._interrupted = False
        self._park: tuple[str, dict] | None = None
        self._finish: dict | None = None
        self._wrap_reason: str | None = None
        self._busy_since: float | None = None
        self._busy_note = 0.0
        self._repairs = 0
        self._emits: dict[str, list[asyncio.Task]] = {}
        self._src_seen: dict[str, set[str]] = {}         # sources a tool already announced itself (research tools do)

    # ---- control from the supervisor (same loop) -------------------------------------------------------------------------
    def request_cancel(self) -> None:
        self.cancel_ev.set()
        if self.model_cancel is not None:
            self.model_cancel.set()
        for ev in self.call_cancels.values():
            ev.set()
        try:
            asyncio.get_running_loop().call_later(CANCEL_GRACE_S, self._hard_cancel)
        except RuntimeError:
            pass

    def _hard_cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def interrupt(self) -> None:
        self._interrupted = True
        if self.model_cancel is not None:
            self.model_cancel.set()
        for cid, ev in self.call_cancels.items():
            if self._interruptible.get(cid):
                ev.set()

    # ---- entry -----------------------------------------------------------------------------------------------------------
    async def run(self) -> None:
        try:
            await self._main()
        except LeaseLost:
            log.info("work2: agent %s lease lost; another owner continues", self.agent_id)
        except asyncio.CancelledError:
            if not self.sup.draining:
                try:
                    await in_db(write, self.st, self._cancelled_tx)
                except Exception:
                    pass
        except Exception as e:
            log.exception("work2: agent %s failed", self.agent_id)
            try:
                fx = await in_db(write, self.st, lambda s: self._fail_tx(s, f"Internal error in the orchestrator "
                                                                            f"({type(e).__name__}).", retryable=True))
                await self.sup.after_run(fx or {})
            except Exception:
                pass
        finally:
            self.sup.kick()

    async def _main(self) -> None:
        await self._bootstrap()
        while True:
            gate = await in_db(write, self.st, self._gate_tx)
            if gate.get("stop"):
                if gate.get("effects"):
                    await self.sup.after_run(gate["effects"])
                return
            snap = await in_db(read, self.st, self._load)
            if snap.pending:
                await self._run_calls(snap)
                if self._park is not None:
                    await in_db(write, self.st, self._park_tx)
                    return
                if self._finish is not None:
                    fin = self._finish
                    fx = await in_db(write, self.st, lambda s: self._finish_tx(s, fin.get("result") or "", bool(fin.get("partial"))))
                    await self.sup.after_run(fx or {})
                    return
                continue
            reason = self._wrap_reason or self._budget_reason(snap)
            if reason:
                await self._wrap_up(snap, reason)
                return
            nxt = await self._turn(snap)
            if nxt == "stop":
                return

    # ---- first claim: system prompt + task as journal steps 0 and 1 ------------------------------------------------------
    async def _bootstrap(self) -> None:
        info = await in_db(read, self.st, self._boot_info)
        if info is None:
            return
        be, research = await self.sup.backend(), await self.sup.research()
        offered, unavailable = core.offer(self.st, role=info["role"], depth=info["depth"], strategy=info["strategy"],
                                          max_depth=info["max_depth"], caps=core.capabilities(be, research),
                                          disabled=info["disabled"], parent_tools=info["parent_tools"], requested=info["requested"])
        pack, pack_error = await run_in("tool", self._pack, info)
        playbook = deps2.research_playbook(info["role"], depth=info["research_depth"], tools={t.name for t in offered})
        if info["role"] == "lead":
            system = prompts.lead_system(pack=pack, person=info["person"], profile_name=info["profile_name"],
                                         project_name=info["project_name"], mode=info["mode"], strategy=info["strategy"],
                                         tools=offered, history=info["history"], limits=info["limits"], playbook=playbook)
        else:
            system = prompts.subagent_system(pack=pack, person=info["person"], role=info["role"], title=info["title"],
                                             parent_title=info["parent_title"], mode=info["mode"], tools=offered,
                                             depth=info["depth"], can_delegate="spawn_agent" in {t.name for t in offered},
                                             playbook=playbook)
        await in_db(write, self.st, lambda s: self._boot_tx(s, system, info["task_text"], [t.name for t in offered],
                                                              unavailable, pack_error))

    def _boot_info(self, s) -> dict | None:
        a = s.get(WkAgent, self.agent_id)
        if a is None or a.lease_epoch != self.epoch:
            raise LeaseLost(self.agent_id)
        if a.step_n > 0:
            return None
        run = s.get(WkRun, a.run_id)
        st = self.st
        L = limits(st, s)
        task = s.get(WkTask, a.task_id) if a.task_id else None
        parent = s.get(WkAgent, a.parent_agent_id) if a.parent_agent_id else None
        prof = s.get(WorkProfile, run.profile_id)
        proj = s.get(WorkProject, run.project_id) if run.project_id else None
        user, principal = runs.principal_of(s, run.user_id)
        info_model = deps2.modelcaps(st).get_model(st, s, principal, a.model_id) if principal is not None else None
        text = dec(st, run.org_id, task.brief_enc) if task is not None else dec(st, run.org_id, run.goal_enc)
        if task is not None and task.attempt > 0:
            text += "\n\n" + self._previous_attempt(s, run, task)
        if task is not None and task.depends_on:
            text += self._dependency_results(s, run, task, info_model.caps.context if info_model is not None else 0)
        b = run.budget or {}
        rdepth = "deep" if b.get("strategy") == "deep" else str(((prof.research_prefs if prof else None) or {}).get("depth") or "standard")
        return {"role": a.role, "depth": a.depth, "mode": a.mode, "title": a.title, "strategy": b.get("strategy", "auto"),
                "research_depth": rdepth,
                "max_depth": int(b.get("depth", L.max_depth)), "disabled": list((prof.tool_prefs or {}).get("disabled") or []) if prof else [],
                "parent_tools": list(parent.tools or []) if parent is not None else None,
                "requested": list(task.tools or []) if task is not None and task.tools else None,
                "person": (user.display_name if user is not None else "the person"), "profile_name": prof.name if prof else "",
                "project_name": proj.name if proj else None, "parent_title": parent.title if parent else "",
                "history": runs.conversation_history(st, s, run) if a.role == "lead" else [],
                "limits": {"agents": b.get("agents"), "depth": b.get("depth"), "parallel": run.max_parallel_agents},
                "task_text": text, "user_id": run.user_id, "profile_id": run.profile_id, "project_id": run.project_id,
                "conversation_id": run.conversation_id, "run_id": run.id, "agent_id": a.id,
                "context": (info_model.caps.context if info_model is not None else 0) or 16384,
                "query": dec(st, run.org_id, run.goal_enc) if a.role == "lead" else text}

    def _dependency_results(self, s, run: WkRun, task: WkTask, context: int) -> str:
        """A planned task starts when the tasks it depends on succeeded; it gets their results with its brief (the live run
        2026-11-30 showed a review task without them spawning helpers to go and look for the data). Clipped to a share of
        the model's window; get_result has the full text."""
        rows = [s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key == k)).scalar_one_or_none()
                for k in task.depends_on or []]
        rows = [r for r in rows if r is not None and r.status == "succeeded"]
        if not rows:
            return ""
        total = max(4000, min(24000, context or 16384))   # a quarter of the window: tokens * ~4 characters / 4
        each = max(1500, total // len(rows))
        parts = []
        for r in rows:
            body = dec(self.st, run.org_id, r.result_enc) or r.result_summary or "(no result text)"
            cut = clip(body, each)
            parts.append(f"### {r.key}: {r.title}\n{cut}" + ("\n[Clipped: get_result with this key gives the full text.]"
                                                             if len(cut) < len(body) else ""))
        return "\n\nResults of the tasks this one depends on:\n\n" + "\n\n".join(parts)

    def _previous_attempt(self, s, run: WkRun, task: WkTask) -> str:
        prev = s.execute(select(WkAgent).where(WkAgent.task_id == task.id, WkAgent.id != self.agent_id)
                         .order_by(WkAgent.created_at.desc()).limit(1)).scalar_one_or_none()
        if prev is None:
            return ""
        st = self.st
        last = s.execute(select(WkStep).where(WkStep.agent_id == prev.id, WkStep.kind == "assistant")
                         .order_by(WkStep.n.desc()).limit(1)).scalar_one_or_none()
        done = [c for c in s.execute(select(WkToolCall).where(WkToolCall.agent_id == prev.id, WkToolCall.status == "succeeded")
                                     .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars()]
        lines = [f"[Orchestrator] A previous attempt at this task failed ({prev.error or 'unknown error'}). Reuse its work:"]
        if last is not None:
            lines.append("Its last message: " + clip(dec(st, run.org_id, last.content_enc), 1500))
        if done:
            lines.append("Tool calls that succeeded: " + "; ".join(f"{c.tool}: {c.result_summary}" for c in done[-15:]))
        return "\n".join(lines)

    def _pack(self, info: dict):
        builder = deps2.context_builder(self.st)
        if builder is None:
            return None, "The knowledge component is not installed; the agent works without profile context."
        try:
            kw = dict(user_id=info["user_id"], profile_id=info["profile_id"], project_id=info["project_id"],
                      conversation_id=info["conversation_id"], query=info["query"][:4000])
            pre = builder.prefetch(self.st, **kw) if callable(getattr(builder, "prefetch", None)) else None   # network: no tx
            with self.st.db.session(write=True) as s:
                extra = {"prefetched": pre} if pre is not None else {}
                pack = builder.build(s, self.st, **kw, budget_tokens=max(1000, min(6000, info["context"] // 4)),
                                     run_id=info["run_id"], agent_id=info["agent_id"], **extra)
            return pack, None
        except Exception as e:
            log.exception("work2: building the context pack failed")
            return None, f"Profile context could not be loaded ({type(e).__name__})."

    def _boot_tx(self, s, system: str, task_text: str, tools: list[str], unavailable: list, pack_error: str | None) -> None:
        a = owned(s, self.agent_id, self.epoch)
        if a.step_n > 0:
            return
        run = s.get(WkRun, a.run_id)
        st = self.st
        s.add(WkStep(agent_id=a.id, n=0, kind="system", content_enc=enc(st, run.org_id, system)))
        s.add(WkStep(agent_id=a.id, n=1, kind="user", content_enc=enc(st, run.org_id, task_text)))
        a.step_n, a.tools = 2, tools
        if pack_error or unavailable:
            runs._ev(st, s, run, "notice", {"kind": "agent_setup", "text": pack_error or "",
                                            "tools_unavailable": unavailable}, agent_id=a.id, task_id=a.task_id)

    # ---- gate: cancel / authorisation / pause / inbox / approvals ----------------------------------------------------------
    def _gate_tx(self, s) -> dict:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if run.cancel_requested or a.cancel_requested or a.status == "cancelling" or self.cancel_ev.is_set():
            self._cancel_rows(s, run, a)
            return {"stop": True}
        why = runs.still_allowed(st, s, run)
        if why:
            return {"stop": True, "effects": runs.fail_agent(st, s, run, a, error=why)}
        if run.pause_requested:
            a.status, a.lease_owner, a.lease_until = "paused", "", 0.0
            runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
            return {"stop": True}
        runs.deliver_inbox(st, s, run, a)
        open_calls = [c for c in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id,
                                                                    WkToolCall.status.not_in(CALL_TERMINAL))).scalars()
                      if not call_done(c)]
        if not any(call_runnable(c) for c in open_calls):
            waiting = [c.id for c in open_calls if c.status == "awaiting_approval"]
            if waiting:
                a.status, a.waiting_on, a.lease_owner, a.lease_until = "waiting_approval", {"approval": waiting}, "", 0.0
                runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
                return {"stop": True}
        return {}

    @staticmethod
    def _stop_asked(run: WkRun, a: WkAgent) -> bool:
        """A stop was recorded since this turn began. Parking or requeueing the agent now would overwrite it."""
        return bool(run.cancel_requested or a.cancel_requested or a.status == "cancelling")

    def _cancel_rows(self, s, run: WkRun, a: WkAgent) -> None:
        st, handles = self.st, []
        runs._cancel_calls(st, s, run, a, handles)
        for h in handles:
            self.sup.background(self.sup.cancel_exec(h))
        a.status, a.finished_at, a.error, a.lease_owner = "cancelled", time.time(), a.error or "Cancelled.", ""
        runs._ev(st, s, run, "agent_finished", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
        t = s.get(WkTask, a.task_id) if a.task_id else None
        if t is not None and t.status not in ("succeeded", "failed", "cancelled", "skipped", "blocked"):
            t.status, t.finished_at, t.last_error = "cancelled", time.time(), "Cancelled."
            runs._ev(st, s, run, "task_status", {"task": runs.task_out(st, t, run.org_id)}, task_id=t.id)

    def _cancelled_tx(self, s) -> None:
        a = owned(s, self.agent_id, self.epoch)
        self._cancel_rows(s, s.get(WkRun, a.run_id), a)

    # ---- load ----------------------------------------------------------------------------------------------------------------
    def _load(self, s) -> Snap:
        a = s.get(WkAgent, self.agent_id)
        if a is None or a.lease_epoch != self.epoch:
            raise LeaseLost(self.agent_id)
        run = s.get(WkRun, a.run_id)
        user, principal = runs.principal_of(s, run.user_id)
        steps = list(s.execute(select(WkStep).where(WkStep.agent_id == a.id).order_by(WkStep.n)).scalars())
        calls = list(s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id).order_by(WkToolCall.step_n, WkToolCall.idx)).scalars())
        info = deps2.modelcaps(self.st).get_model(self.st, s, principal, a.model_id) if principal is not None else None
        snap = Snap(run=run, agent=a, user_id=run.user_id, principal=principal, steps=steps, calls=calls, info=info,
                    L=limits(self.st, s), workspace_id=runs.workspace_of(s, run))
        snap.pending = [c for c in calls if call_runnable(c)]
        snap.reasoning = runs.reasoning_for(s, run, info)
        return snap

    def _specs(self, snap: Snap) -> dict[str, ToolSpec]:
        reg = core.registry(self.st)
        return {n: reg[n] for n in (snap.agent.tools or []) if n in reg}

    def _budget_reason(self, snap: Snap) -> str | None:
        a, run = snap.agent, snap.run
        b, ab = run.budget or {}, a.budget or {}
        if a.used_model_calls >= int(ab.get("steps", snap.L.agent_steps)):
            return "model turns"
        if run.started_at and time.time() - run.started_at > int(b.get("wall_s", snap.L.wall_s)):
            return "time"
        if a.used_wall_ms / 1000 > int(ab.get("wall_s", snap.L.wall_s)):
            return "time"
        return None

    # ---- tool calls ------------------------------------------------------------------------------------------------------------
    async def _run_calls(self, snap: Snap) -> None:
        specs = self._specs(snap)
        be, research = await self.sup.backend(), await self.sup.research()
        sem = self.sup.tool_sem(snap.run.id, snap.L.max_parallel_tools)

        async def one(c):
            async with sem:
                await self._exec_call(snap, c, specs, be, research)
        res = await asyncio.gather(*(one(c) for c in snap.pending), return_exceptions=True)
        for r in res:
            if isinstance(r, BaseException):
                raise r

    async def _exec_call(self, snap: Snap, c: WkToolCall, specs: dict, be, research) -> None:
        st, run, a = self.st, snap.run, snap.agent
        spec = specs.get(c.tool)
        resumed = c.status in ("running", "interrupted")
        if spec is None:
            await in_db(write, st, lambda s: self._result_tx(s, c.id, ToolResult(
                content=f"Error: the tool {c.tool} is no longer available.", is_error=True), 0.0))
            return
        if resumed and spec.replay in ("interrupt", "never"):
            await in_db(write, st, lambda s: self._result_tx(s, c.id, ToolResult(content=prompts.INTERRUPTED_CALL,
                                                                               summary="Interrupted by a restart"), 0.0,
                                                           status="interrupted"))
            return
        if not resumed:
            got = await in_db(write, st, lambda s: self._start_tx(s, c.id))
            if got != "ok":
                if got == "budget":
                    self._wrap_reason = "tool calls"
                return
        args = dec_json(st, run.org_id, c.args_enc, {}) or {}
        ev = asyncio.Event()
        if self.cancel_ev.is_set():
            ev.set()
        self.call_cancels[c.id] = ev
        self._interruptible[c.id] = spec.effect == "read"   # an interrupt never kills a command or a write half-way
        self._emits[c.id] = []
        ctx = ToolCtx(st=st, run_id=run.id, agent_id=a.id, tool_call_id=c.id, idempotency_key=c.idempotency_key,
                      user_id=run.user_id, org_id=run.org_id, profile_id=run.profile_id, project_id=run.project_id,
                      conversation_id=run.conversation_id, workspace_id=snap.workspace_id, mode=a.mode, depth=a.depth,
                      exec=be, research=research, emit=self._emitter(run, a, c.id), cancel=ev, resumed=resumed,
                      exec_handle=c.exec_handle,
                      extra={"epoch": self.epoch, "sup": self.sup, "runner": self, "limits": snap.L, "role": a.role,
                             "set_handle": lambda h, cid=c.id: in_db(write, st, lambda s: self._handle_tx(s, cid, h))})
        t0 = time.monotonic()
        try:
            res = await asyncio.wait_for(spec.handler(ctx, args), timeout=max(5, spec.timeout_s) + 30)
            if not isinstance(res, ToolResult):
                res = ToolResult(content=str(res))
        except core.ToolError as e:
            res = ToolResult(content=f"Error: {e}", summary=clip(str(e), 200), is_error=True)
        except WorkError as e:
            res = ToolResult(content=f"Error: {e.message}", summary=clip(e.message, 200), is_error=True)
        except ExecUnavailable as e:
            res = ToolResult(content=f"Error: the execution host is unavailable: {e}", summary="Execution host unavailable",
                             is_error=True)
        except asyncio.TimeoutError:
            res = ToolResult(content=f"Error: {c.tool} took longer than {spec.timeout_s} s and was stopped.",
                             summary="Timed out", is_error=True)
        except (LeaseLost, asyncio.CancelledError):
            raise
        except Exception as e:
            log.exception("work2: tool %s failed", c.tool)
            res = ToolResult(content=f"Error: {c.tool} failed ({type(e).__name__}).", summary="Tool failed", is_error=True)
        finally:
            self.call_cancels.pop(c.id, None)
            self._interruptible.pop(c.id, None)
        await self._drain_emits(c.id, run.id)
        seconds = time.monotonic() - t0
        if ctx.extra.get("park"):
            self._park = (c.id, ctx.extra["park"])
            return
        if ctx.extra.get("finish"):
            self._finish = ctx.extra["finish"]
        await in_db(write, st, lambda s: self._result_tx(s, c.id, res, seconds))
        self._src_seen.pop(c.id, None)

    def _emitter(self, run: WkRun, a: WkAgent, call_id: str):
        h = events.hub(self.st)

        def emit(type_: str, payload: dict) -> None:
            payload = dict(payload or {})
            if type_ == "delta":
                kind = str(payload.get("kind") or "stdout")
                h.delta(run.id, a.id, kind, str(payload.get("text") or ""), call_id if kind == "stdout" else None)
                return
            kind = type_ if type_ in events.TYPES else "notice"
            payload.setdefault("tool_call_id", call_id)
            if kind == "source_added" and payload.get("source_id"):
                self._src_seen.setdefault(call_id, set()).add(str(payload["source_id"]))

            def tx(s):
                owned(s, self.agent_id, self.epoch)
                runs._ev(self.st, s, run, kind, payload, agent_id=a.id, task_id=a.task_id)
            t = asyncio.get_running_loop().create_task(in_db(write, self.st, tx))
            self._emits.setdefault(call_id, []).append(t)
        return emit

    async def _drain_emits(self, call_id: str, run_id: str) -> None:
        """Durable events a tool emitted are written before its result, so the timeline keeps their order."""
        events.hub(self.st).flush(run_id, self.agent_id)
        tasks = self._emits.pop(call_id, [])
        if tasks:
            res = await asyncio.gather(*tasks, return_exceptions=True)
            for r in res:
                if isinstance(r, LeaseLost):
                    raise r

    def _start_tx(self, s, cid: str) -> str:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tc = s.get(WkToolCall, cid)
        if tc is None or tc.status != "approved":
            return "skip"
        cap = int((run.budget or {}).get("tool_calls", 300))
        acap = int((a.budget or {}).get("tool_calls", cap))
        if a.used_tool_calls >= acap or not take(s, run.id, "tool_calls", cap):
            now = time.time()
            tc.status, tc.finished_at, tc.result_summary = "failed", now, "Tool-call budget used up"
            tc.error = "budget"
            tc.result_enc = enc(st, run.org_id, "The tool-call budget is used up; this call did not run. Write your answer from "
                                                "what you have.")
            runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                                 "summary": tc.result_summary, "is_error": True}, agent_id=a.id, task_id=a.task_id)
            return "budget"
        tc.status, tc.started_at = "running", time.time()
        runs._ev(st, s, run, "tool_call", runs.call_event(st, tc, run.org_id), agent_id=a.id, task_id=a.task_id)
        return "ok"

    def _handle_tx(self, s, cid: str, handle: str) -> None:
        owned(s, self.agent_id, self.epoch)
        tc = s.get(WkToolCall, cid)
        if tc is not None:
            tc.exec_handle = handle[:120]
            tc.exec_backend = handle.split(":", 1)[0][:12]

    def _result_tx(self, s, cid: str, res: ToolResult, seconds: float, status: str | None = None) -> None:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tc = s.get(WkToolCall, cid)
        if tc is None or tc.status in CALL_TERMINAL:
            return
        L = limits(st, s)
        content = clip(res.content or "", L.output_chars)
        tc.status = status or ("cancelled" if a.status == "cancelling" or a.cancel_requested
                               else "failed" if res.is_error else "succeeded")
        tc.result_enc = enc(st, run.org_id, content)
        tc.result_summary = clip(res.summary or first_line(content, 200), 590)
        tc.error = first_line(content, 300) if res.is_error else ""
        tc.sources = [dataclasses.asdict(x) for x in res.sources]
        tc.artifacts = [dataclasses.asdict(x) for x in res.artifacts]
        if res.exec_handle:
            tc.exec_handle = res.exec_handle[:120]
            tc.exec_backend = res.exec_handle.split(":", 1)[0][:12]
        tc.seconds, tc.finished_at = round(seconds, 3), time.time()
        a.used_tool_calls += 1
        a.used_wall_ms += int(seconds * 1000)
        data = res.data if len(json.dumps(res.data, default=str)) <= 16000 else {"truncated": True}
        ex = data.get("exit_code") if isinstance(data, dict) else None
        runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                             "summary": tc.result_summary, "is_error": res.is_error, "seconds": tc.seconds,
                                             "sources": tc.sources, "artifacts": tc.artifacts, "data": data,
                                             "exit_code": ex if isinstance(ex, int) else None, "error": tc.error or None},
                 agent_id=a.id, task_id=a.task_id)
        seen = self._src_seen.get(cid, set())
        for x in tc.sources:
            if str(x.get("source_id")) not in seen:
                runs._ev(st, s, run, "source_added", {**x, "tool_call_id": tc.id}, agent_id=a.id, task_id=a.task_id)
        for x in tc.artifacts:
            runs._ev(st, s, run, "artifact_added", {**x, "tool_call_id": tc.id}, agent_id=a.id, task_id=a.task_id)

    def _park_tx(self, s) -> None:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if self._stop_asked(run, a):
            return self._cancel_rows(s, run, a)
        cid, spec = self._park
        tc = s.get(WkToolCall, cid)
        if tc is not None:
            tc.exec_backend = "wait"
        a.status, a.waiting_on, a.lease_owner, a.lease_until = "waiting_children", {"call": cid, **spec}, "", 0.0
        runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)

    # ---- model turn ------------------------------------------------------------------------------------------------------------
    def _max_tokens(self, snap: Snap) -> int:
        ctx = (snap.info.caps.context if snap.info is not None else 0) or 16384
        return max(256, min(snap.L.max_tokens_per_call, ctx // 4))

    async def _turn(self, snap: Snap) -> str:
        if snap.info is None or not snap.info.caps.work_ready:
            return await self._fallback(snap, "The model of this agent is no longer available to you.")
        specs = self._specs(snap)
        tools = [sp.schema() for sp in specs.values()]
        max_tokens = self._max_tokens(snap)
        try:
            msgs = fit(build_messages(self.st, snap.run, snap.steps, snap.calls), tools=tools,
                       context=snap.info.caps.context or 16384, max_tokens=max_tokens)
        except ContextOverflow as e:
            return await self._fallback(snap, str(e), want_bigger=True)
        why = await in_db(write, self.st, lambda s: self._reserve_tx(s, max_tokens, wrap=False))
        if why:
            self._wrap_reason = why
            return "continue"
        res = await self._stream(snap, msgs, tools, max_tokens)
        if res.cancelled:
            await in_db(write, self.st, lambda s: self._settle_tx(s, max_tokens, res))
            return "continue"
        if res.error is not None and not res.interrupted:
            await in_db(write, self.st, lambda s: self._settle_tx(s, max_tokens, res))
            return await self._model_error(snap, res.error)
        self._busy_since = None
        out = await in_db(write, self.st, lambda s: self._record_tx(s, snap, res, max_tokens, specs))
        self._interrupted = False
        if out.get("effects") is not None:
            await self.sup.after_run(out["effects"])
            return "stop"
        return "continue"

    async def _stream(self, snap: Snap, msgs: list[dict], tools: list | None, max_tokens: int) -> Turn:
        client = deps2.model_client(self.st)
        h = events.hub(self.st)
        ev = asyncio.Event()
        if self.cancel_ev.is_set():
            ev.set()
        self.model_cancel = ev
        out = Turn()
        text, reasoning = [], []
        t0 = time.monotonic()
        h.begin(snap.run.id, self.agent_id)
        try:
            async for e in client.stream(model_id=snap.info.id, messages=msgs, tools=tools or None, max_tokens=max_tokens,
                                         user_id=snap.user_id, label=f"work2 {snap.agent.role}", rank=400, cancel=ev,
                                         reasoning=snap.reasoning):
                if e.kind == "text":
                    text.append(e.text)
                    h.delta(snap.run.id, self.agent_id, "text", e.text)
                elif e.kind == "reasoning":
                    reasoning.append(e.text)
                    h.delta(snap.run.id, self.agent_id, "reasoning", e.text)
                elif e.kind == "tool_delta":
                    tc = e.tool_call or {}
                    h.delta(snap.run.id, self.agent_id, "args", e.text, tool=str(tc.get("name") or ""), index=int(tc.get("index") or 0))
                elif e.kind == "status":
                    h.status(snap.run.id, self.agent_id, e.text)
                elif e.kind == "tool_call" and e.tool_call:
                    out.calls.append(dict(e.tool_call))
                elif e.kind == "usage" and e.usage:
                    out.usage = dict(e.usage)
                elif e.kind == "done":
                    out.finish = e.finish_reason or "stop"
                elif e.kind == "error":
                    out.error = e
                    break
                if ev.is_set():
                    break
        except (LeaseLost, asyncio.CancelledError):
            raise
        except Exception as e:  # an adapter bug or a broken connection: a transient step failure
            log.warning("work2: model stream failed for agent %s", self.agent_id, exc_info=True)
            out.error = LLMEvent(kind="error", text=f"The model call failed ({type(e).__name__}).", error_kind="transient")
        finally:
            h.flush(snap.run.id, self.agent_id)
            h.end(snap.run.id, self.agent_id)
            self.model_cancel = None
        out.text, out.reasoning = "".join(text), "".join(reasoning)
        out.seconds = time.monotonic() - t0
        out.cancelled = self.cancel_ev.is_set()
        out.interrupted = ev.is_set() and not out.cancelled
        if out.interrupted:
            out.finish = "interrupted"
        return out

    def _usage(self, res: Turn, msgs_tokens: int = 0) -> tuple[int, int]:
        u = res.usage or {}
        tin = int(u.get("prompt_tokens") or 0) or msgs_tokens
        tout = int(u.get("completion_tokens") or 0) or est_tokens(res.text + res.reasoning) + 4 * len(res.calls)
        return tin, tout

    def _reserve_tx(self, s, n: int, *, wrap: bool) -> str | None:
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        cap = int((run.budget or {}).get("tokens", 2_000_000))
        acap = int((a.budget or {}).get("tokens", cap))
        if not wrap:   # the run's budget first (shared by everyone; it decides 'wrapping_up'), then this agent's share
            run_left = run.used_tokens_in + run.used_tokens_out + n <= cap - wrap_allowance(cap)
            if run_left and a.used_tokens_in + a.used_tokens_out + n > acap - wrap_allowance(acap):
                return "this agent's tokens"
        if not reserve_tokens(s, run.id, n, cap if wrap else cap - wrap_allowance(cap)):
            return "tokens"
        return None

    def _settle_tx(self, s, reserved: int, res: Turn) -> None:
        a = owned(s, self.agent_id, self.epoch)
        tin, tout = self._usage(res)
        if res.error is not None and not res.usage:
            tin, tout = 0, 0
        settle_tokens(s, a.run_id, reserved, tin, tout)
        a.used_tokens_in += tin
        a.used_tokens_out += tout

    def _record_tx(self, s, snap: Snap, res: Turn, reserved: int, specs: dict) -> dict:
        """The journal step and its tool calls, in one transaction, with policy decisions and usage."""
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tin, tout = self._usage(res)
        settle_tokens(s, run.id, reserved, tin, tout)
        n = a.step_n
        calls = [] if res.interrupted else res.calls
        text = res.text
        if not calls and res.finish == "length" and text.strip():
            text += "\n\n[The answer was cut at the model's length limit.]"
        rows: list[WkToolCall] = []
        for idx, call in enumerate(calls):
            name = str(call.get("name") or "")[:64]
            raw = call.get("arguments")
            try:
                args = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, dict) else {})
                if not isinstance(args, dict):
                    raise ValueError("not an object")
            except ValueError:
                args = None
            tc = WkToolCall(run_id=run.id, agent_id=a.id, step_n=n, idx=idx, call_id=str(call.get("id") or f"call_{n}_{idx}")[:80],
                            idempotency_key=idem_key(a.id, n, idx), tool=name or "?",
                            args_enc=enc_json(st, run.org_id, args if args is not None else {"_raw": str(raw)[:2000]}),
                            args_hash=args_hash(name, args if args is not None else str(raw)))
            spec = specs.get(name)
            now = time.time()
            if args is None:
                tc.status, tc.finished_at, tc.result_summary = "failed", now, "Invalid arguments"
                tc.result_enc = enc(st, run.org_id, f"Error: the arguments for {name} were not a valid JSON object. Call it again "
                                                    "with valid JSON.")
            elif spec is None:
                tc.status, tc.finished_at, tc.result_summary = "failed", now, "Unknown tool"
                tc.result_enc = enc(st, run.org_id, f"Error: there is no tool named {name!r} available to you. Available: "
                                                    f"{', '.join(sorted(specs))}.")
            else:
                from . import policy
                effect, risk, d = policy.evaluate(spec, args, a.mode)
                tc.effect, tc.risk = effect, (risk or "")[:300]
                if d.decision == "auto":
                    tc.status = "approved"
                elif d.decision == "ask":
                    tc.status, tc.approval_reason = "awaiting_approval", (d.reason or "")[:300]
                else:
                    tc.status, tc.finished_at, tc.result_summary = "denied", now, "Not allowed"
                    tc.approval_reason = (d.reason or "")[:300]
                    tc.result_enc = enc(st, run.org_id, f"This action is not allowed in Work: {d.reason}")
            s.add(tc)
            rows.append(tc)
        s.add(WkStep(agent_id=a.id, n=n, kind="assistant", content_enc=enc(st, run.org_id, text),
                     reasoning_enc=enc(st, run.org_id, res.reasoning),
                     tool_calls=[{"call_id": t.call_id, "name": t.tool, "args_hash": t.args_hash} for t in rows],
                     tokens_in=tin, tokens_out=tout, finish_reason=(res.finish or "")[:24], model_id=snap.info.id[:32],
                     seconds=round(res.seconds, 3)))
        a.step_n = n + 1
        a.used_tokens_in += tin
        a.used_tokens_out += tout
        a.used_model_calls += 1
        a.used_wall_ms += int(res.seconds * 1000)
        if (a.waiting_on or {}).get("retries"):
            a.waiting_on = {}
        s.flush()
        runs._ev(st, s, run, "step", {"n": n, "text": clip(text, 20000), "finish_reason": res.finish, "tokens_in": tin,
                                      "tokens_out": tout, "model_id": snap.info.id, "seconds": round(res.seconds, 3), **turn_speed(res),
                                      "tool_calls": [{"id": t.id, "tool": t.tool, "status": t.status} for t in rows],
                                      "has_reasoning": bool(res.reasoning),
                                      "reasoning_units": events.units(res.reasoning)}, agent_id=a.id, task_id=a.task_id)
        for t in rows:
            runs._ev(st, s, run, "tool_call", runs.call_event(st, t, run.org_id), agent_id=a.id, task_id=a.task_id)
            if t.status == "awaiting_approval":
                runs._ev(st, s, run, "approval_request", {"tool_call_id": t.id, "tool": t.tool, "effect": t.effect,
                                                          "risk": t.risk, "reason": t.approval_reason,
                                                          "args": dec_json(st, run.org_id, t.args_enc, {})},
                         agent_id=a.id, task_id=a.task_id)
        s.refresh(run)
        runs._ev(st, s, run, "budget", {"run": {"tokens": run.used_tokens_in + run.used_tokens_out, "tool_calls": run.used_tool_calls,
                                                "agents": run.used_agents, "budget": {k: (run.budget or {}).get(k) for k in
                                                                                      ("tokens", "tool_calls", "agents", "wall_s")}},
                                        "agent": {"tokens": a.used_tokens_in + a.used_tokens_out, "model_calls": a.used_model_calls,
                                                  "tool_calls": a.used_tool_calls},
                                        # the agent's counters flat, under their column names (the web reads these)
                                        "used_tokens_in": a.used_tokens_in, "used_tokens_out": a.used_tokens_out,
                                        "used_model_calls": a.used_model_calls, "used_tool_calls": a.used_tool_calls,
                                        "step_n": a.step_n}, agent_id=a.id, task_id=a.task_id)
        self._warnings(s, run, a)
        if rows:
            loop_n = self._repeats(s, a, rows[-1])
            if loop_n >= LOOP_FAIL:
                return {"effects": runs.fail_agent(st, s, run, a, error=f"Stopped: {rows[-1].tool} was called with the same "
                                                                         f"arguments {loop_n} times in a row (loop_detected).",
                                                   partial_text=self._last_text(s, a))}
            if loop_n >= LOOP_NUDGE:
                self._note(s, run, a, prompts.loop_nudge(rows[-1].tool, loop_n))
            return {}
        if res.interrupted:
            return {}
        if text.strip():
            return {"effects": runs.finish_agent(st, s, run, a, text=text, partial=False)}
        if self._repairs < REPAIRS:
            self._repairs += 1
            self._note(s, run, a, prompts.repair("the reply was empty"))
            return {}
        return {"effects": runs.fail_agent(st, s, run, a, error="The model gave no usable answer.", retryable=True)}

    def _note(self, s, run: WkRun, a: WkAgent, text: str) -> None:
        s.add(WkStep(agent_id=a.id, n=a.step_n, kind="inbox", content_enc=enc(self.st, run.org_id, text)))
        a.step_n += 1

    def _warnings(self, s, run: WkRun, a: WkAgent) -> None:
        b, ab = run.budget or {}, dict(a.budget or {})
        warned = set(ab.get("warned") or [])
        checks = {"tokens": (run.used_tokens_in + run.used_tokens_out, int(b.get("tokens", 0) or 0)),
                  "tool calls": (run.used_tool_calls, int(b.get("tool_calls", 0) or 0)),
                  "model turns": (a.used_model_calls, int(ab.get("steps", 0) or 0))}
        for what, (used, cap) in checks.items():
            if cap and used >= 0.8 * cap and what not in warned:
                warned.add(what)
                self._note(s, run, a, prompts.budget_warning(what))
                runs._ev(self.st, s, run, "budget", {"warning": what, "used": used, "cap": cap}, agent_id=a.id, task_id=a.task_id)
        if warned != set(ab.get("warned") or []):
            ab["warned"] = sorted(warned)
            a.budget = ab

    def _repeats(self, s, a: WkAgent, last: WkToolCall) -> int:
        rows = list(s.execute(select(WkToolCall.tool, WkToolCall.args_hash).where(WkToolCall.agent_id == a.id)
                              .order_by(WkToolCall.step_n.desc(), WkToolCall.idx.desc()).limit(LOOP_FAIL + 1)).all())
        n = 0
        for tool, h in rows:
            if tool == last.tool and h == last.args_hash:
                n += 1
            else:
                break
        return n

    def _last_text(self, s, a: WkAgent) -> str:
        x = s.execute(select(WkStep).where(WkStep.agent_id == a.id, WkStep.kind == "assistant")
                      .order_by(WkStep.n.desc()).limit(1)).scalar_one_or_none()
        run = s.get(WkRun, a.run_id)
        return dec(self.st, run.org_id, x.content_enc) if x is not None else ""

    # ---- errors, fallbacks, retries --------------------------------------------------------------------------------------
    async def _model_error(self, snap: Snap, err: LLMEvent) -> str:
        kind = err.error_kind or "permanent"
        safe = clip(err.text or "the model call failed", 300)
        if kind == "busy":
            now = time.monotonic()
            self._busy_since = self._busy_since or now
            if now - self._busy_since > BUSY_WAIT_S:
                return await self._fail(f"The model engine stayed busy for {int(BUSY_WAIT_S // 60)} minutes: {safe}", retryable=True)
            if now - self._busy_note >= 60:
                self._busy_note = now
                await in_db(write, self.st, lambda s: self._notice_tx(s, "waiting_engine", f"Waiting for the model engine: {safe}"))
            try:
                await asyncio.wait_for(self.cancel_ev.wait(), BUSY_POLL_S)
            except asyncio.TimeoutError:
                pass
            return "continue"
        if kind == "transient":
            retries = int((snap.agent.waiting_on or {}).get("retries") or 0)
            if retries < STEP_RETRIES:
                until = time.time() + backoff(retries)
                await in_db(write, self.st, lambda s: self._retry_tx(s, until, retries + 1, safe))
                return "stop"
            return await self._fail(f"The model call failed {STEP_RETRIES + 1} times: {safe}", retryable=True)
        if kind in ("context_overflow", "unavailable"):
            return await self._fallback(snap, safe, want_bigger=kind == "context_overflow")
        if kind == "bad_output" and self._repairs < REPAIRS:
            self._repairs += 1
            await in_db(write, self.st, lambda s: self._note_tx(s, prompts.repair(safe)))
            return "continue"
        return await self._fail(f"The model call failed: {safe}", retryable=False)

    def _notice_tx(self, s, kind: str, text: str) -> None:
        a = owned(s, self.agent_id, self.epoch)
        runs._ev(self.st, s, s.get(WkRun, a.run_id), "notice", {"kind": kind, "text": text}, agent_id=a.id, task_id=a.task_id)

    def _note_tx(self, s, text: str) -> None:
        a = owned(s, self.agent_id, self.epoch)
        self._note(s, s.get(WkRun, a.run_id), a, text)

    def _retry_tx(self, s, until: float, retries: int, why: str) -> None:
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if self._stop_asked(run, a):
            return self._cancel_rows(s, run, a)
        a.status, a.lease_owner, a.lease_until = "queued", "", 0.0
        a.waiting_on = {"until": until, "retries": retries}
        runs._ev(self.st, s, run, "agent_status", {"agent": runs.agent_out(a), "reason": "retry",
                                                   "text": f"Retrying after a temporary model error: {why}"},
                 agent_id=a.id, task_id=a.task_id)

    async def _fallback(self, snap: Snap, why: str, want_bigger: bool = False) -> str:
        from . import engine
        await engine.warm_models(self.st)      # the transaction below chooses a model from the cache only

        def tx(s):
            a = owned(s, self.agent_id, self.epoch)
            run = s.get(WkRun, a.run_id)
            tried = set(a.model_fallbacks or []) | {a.model_id}
            try:
                info = runs.choose_model(self.st, s, snap.principal, a.role, run, exclude=frozenset(tried))
            except WorkError:
                return None
            cur = snap.info.caps.context if snap.info is not None else 0
            if want_bigger and info.caps.context and cur and info.caps.context <= cur:
                return None
            a.model_fallbacks = sorted(tried)
            a.model_id = info.id
            runs._ev(self.st, s, run, "notice", {"kind": "model_fallback", "model_id": info.id,
                                                 "text": f"Switched to another model: {why}"}, agent_id=a.id, task_id=a.task_id)
            return info.id
        new = await in_db(write, self.st, tx)
        if new:
            return "continue"
        return await self._fail(f"{why} No other suitable model is available.", retryable=False)

    async def _fail(self, error: str, *, retryable: bool) -> str:
        fx = await in_db(write, self.st, lambda s: self._fail_tx(s, error, retryable=retryable))
        await self.sup.after_run(fx or {})
        return "stop"

    def _fail_tx(self, s, error: str, *, retryable: bool) -> dict:
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        return runs.fail_agent(self.st, s, run, a, error=error, retryable=retryable, partial_text=self._last_text(s, a))

    def _finish_tx(self, s, result: str, partial: bool) -> dict:
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        return runs.finish_agent(self.st, s, run, a, text=result or self._last_text(s, a) or "(no result)", partial=partial)

    # ---- budget exhausted: one wrap-up turn without tools ------------------------------------------------------------------
    async def _wrap_up(self, snap: Snap, reason: str) -> None:
        st = self.st
        cap = int((snap.run.budget or {}).get("tokens", 2_000_000))
        n = min(self._max_tokens(snap), wrap_allowance(cap))
        res = Turn()
        why = await in_db(write, st, lambda s: self._reserve_tx(s, n, wrap=True))
        if why is None and snap.info is not None:
            msgs = build_messages(st, snap.run, snap.steps, snap.calls) + [{"role": "user", "content": prompts.wrapup(reason)}]
            try:
                msgs = fit(msgs, tools=None, context=snap.info.caps.context or 16384, max_tokens=n)
                res = await self._stream(snap, msgs, None, n)
            except ContextOverflow:
                res = Turn(error=LLMEvent(kind="error", text="context", error_kind="context_overflow"))
        fx = await in_db(write, st, lambda s: self._wrapup_tx(s, snap, res, n if why is None else 0, reason))
        await self.sup.after_run(fx or {})

    def _wrapup_tx(self, s, snap: Snap, res: Turn, reserved: int, reason: str) -> dict:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tin, tout = self._usage(res) if res.error is None and (res.text or res.usage) else (0, 0)
        if reserved:
            settle_tokens(s, run.id, reserved, tin, tout)
        text = res.text.strip() if res.error is None else ""
        if not text:
            last = self._last_text(s, a)
            done = [c.result_summary for c in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id,
                                                                                  WkToolCall.status == "succeeded")).scalars()]
            text = (f"The budget ran out ({reason}) before I could finish."
                    + (f"\n\nWhere I was: {clip(last, 3000)}" if last else "")
                    + (f"\n\nWhat was done: " + "; ".join(done[-12:]) if done else ""))
        n = a.step_n
        s.add(WkStep(agent_id=a.id, n=n, kind="assistant", content_enc=enc(st, run.org_id, text),
                     reasoning_enc=enc(st, run.org_id, res.reasoning), tokens_in=tin, tokens_out=tout, finish_reason="wrap_up",
                     model_id=(snap.info.id if snap.info else "")[:32], seconds=round(res.seconds, 3)))
        a.step_n = n + 1
        a.used_tokens_in += tin
        a.used_tokens_out += tout
        a.used_model_calls += 1 if res.text else 0
        if reason in ("tokens", "time", "tool calls") and run.status == "running":
            run.status = "wrapping_up"
            runs._ev(st, s, run, "run_status", {"status": "wrapping_up", "reason": f"The {reason} budget is used up."})
        runs._ev(st, s, run, "budget", {"exhausted": reason}, agent_id=a.id, task_id=a.task_id)
        runs._ev(st, s, run, "step", {"n": n, "text": clip(text, 20000), "finish_reason": "wrap_up", "tokens_in": tin,
                                      "tokens_out": tout, "tool_calls": [], **turn_speed(res), "has_reasoning": bool(res.reasoning),
                                      "reasoning_units": events.units(res.reasoning)}, agent_id=a.id, task_id=a.task_id)
        return runs.finish_agent(st, s, run, a, text=text, partial=True)


def wrap_allowance(cap: int) -> int:
    """Tokens kept back from normal turns so the wrap-up turn can still run when the budget is reached."""
    return int(min(4096, max(512, cap // 20)))
