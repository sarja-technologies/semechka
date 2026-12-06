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
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from sqlalchemy import func, select

from . import deps2, events, gate, prompts, proto, runs
from .contracts import ExecUnavailable, LLMEvent, ToolCtx, ToolResult, ToolSpec
from .gate import WorkError
from .journal import (ANSWER_EST_S, agent_closing_at, agent_keep, lead_save_keep, run_closing_at, run_keep, clock, AGENT_TERMINAL, at_run_second, end_reserve, finish_plan, lead_end_reserve, run_clock, stage, CALL_TERMINAL, RUN_TOOL_RESERVE, SAVE_CALLS, SAVE_TOOLS, SAVE_TURNS, LeaseLost, args_hash, backoff, clip,
                      dec, dec_json, enc, enc_json, est_tokens, final_reserve, first_line, idem_key, in_db, limits, owned, read,
                      reserve_tokens, run_in, settle_tokens, take, wrap_time_s, write)
from .models import WkAgent, WkRun, WkStep, WkTask, WkToolCall, WorkConversation, WorkProfile, WorkProject
from .tools import core

log = logging.getLogger("semechka.work")

CANCEL_GRACE_S = 3.0
BUSY_POLL_S = 10.0
BUSY_WAIT_S = 900.0
STEP_RETRIES = 3
REPAIRS = 2
LOOP_NUDGE, LOOP_FAIL = 3, 5
MARGIN_TOKENS = 256
STEP_TEXT_LIMIT = 120_000
_REASONING_SUMMARY_MAX = 240

_THINK_TAG_RX = re.compile(r"</?think(?:ing)?>", re.I)
_FENCE_RX = re.compile(r"```[a-z0-9_-]*\n?|```", re.I)
_MD_LINK_RX = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_LINE_PREFIX_RX = re.compile(r"^\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s+)", re.M)
_EMPHASIS_RX = re.compile(r"(\*\*|__|\*|_|`)")


def _reasoning_summary(reasoning: str | None, max_chars: int = _REASONING_SUMMARY_MAX) -> str | None:
    """Extract a concise 1-2 sentence summary from genuine model reasoning, stripped of markup.
    Returns None when reasoning is empty or whitespace-only (never fabricates)."""
    raw = str(reasoning or "")
    if not raw.strip():
        return None
    cleaned = _THINK_TAG_RX.sub(" ", raw)
    cleaned = _FENCE_RX.sub(" ", cleaned)
    cleaned = _MD_LINK_RX.sub(r"\1", cleaned)
    cleaned = _LINE_PREFIX_RX.sub("", cleaned)
    cleaned = _EMPHASIS_RX.sub("", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return None
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    out = ""
    for sent in sentences[:2]:
        cand = f"{out} {sent}".strip() if out else sent
        if len(cand) <= max_chars:
            out = cand
        elif not out:
            cut = sent[: max_chars - 1].rsplit(" ", 1)[0]
            out = (cut if len(cut) >= max_chars // 2 else sent[: max_chars - 1]).rstrip(" ,;:-") + "\u2026"
            break
        else:
            break
    if not out:
        cut = cleaned[: max_chars - 1].rsplit(" ", 1)[0]
        out = (cut if len(cut) >= max_chars // 2 else cleaned[: max_chars - 1]).rstrip(" ,;:-") + "\u2026"
    return out


class _RunEmitQueue:
    """Per-run ordered asyncio.Queue writer coroutine so tool-emitted durable events always persist & stream
    in exact causal execution order without unordered create_task races."""

    def __init__(self, st):
        self.st = st
        self.queue: asyncio.Queue[tuple[Callable, asyncio.Future]] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._running = False

    def enqueue(self, tx: Callable) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.queue.put_nowait((tx, fut))
        if not self._running:
            self._running = True
            self._task = loop.create_task(self._drain())
        return fut

    async def _drain(self) -> None:
        try:
            while not self.queue.empty():
                tx, fut = self.queue.get_nowait()
                try:
                    await in_db(write, self.st, tx)
                except asyncio.CancelledError as exc:
                    if not fut.done():
                        fut.set_exception(exc)
                    while not self.queue.empty():
                        _, rem_fut = self.queue.get_nowait()
                        if not rem_fut.done():
                            rem_fut.set_exception(exc)
                        self.queue.task_done()
                    raise
                except BaseException as exc:
                    if not fut.done():
                        fut.set_exception(exc)
                else:
                    if not fut.done():
                        fut.set_result(None)
                finally:
                    self.queue.task_done()
        finally:
            self._running = False
            if not self.queue.empty():
                try:
                    self._running = True
                    self._task = asyncio.get_running_loop().create_task(self._drain())
                except RuntimeError:
                    self._running = False

    async def flush(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)


def _emit_queue(st, run_id: str) -> _RunEmitQueue:
    loop_id = id(asyncio.get_running_loop())
    reg = st.__dict__.setdefault("work2_emit_queues", {})
    key = (run_id, loop_id)
    q = reg.get(key)
    if q is None:
        if len(reg) > 512:
            for k in [k for k, v in reg.items() if not v._running and v.queue.empty()]:
                reg.pop(k, None)
        q = reg[key] = _RunEmitQueue(st)
    return q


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
    cut_off: bool = False                    # 0.22.9: stopped at the agent's deadline (text kept, tool calls dropped)
    prompt_est: int = 0                      # 0.22.9: the prompt's size as sent (for a call cut off without usage)
    live_text: list = field(default_factory=list)       # text as it streamed in, kept even when the call is cut off
    live_reasoning: list = field(default_factory=list)
    sent: bool = False                       # 0.22.9 (round 5): the request reached the model (False: the call never started)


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
        self._end_wait: float | None = None            # since when a saving or answer call has been refused (0.22.9)
        self._repairs = 0
        self._emits: dict[str, list[asyncio.Future]] = {}
        self._src_seen: dict[str, set[str]] = {}         # sources a tool already announced itself (research tools do)
        self._art_seen: dict[str, set[str]] = {}         # artifacts a tool already announced itself
        self._url_queries: dict[str, str] = {}           # url -> search query discovered in this runner

    # ---- control from the supervisor (same loop) -------------------------------------------------------------------------
    def request_cancel(self, *, hard: bool = False) -> None:
        self.cancel_ev.set()
        if self.model_cancel is not None:
            self.model_cancel.set()
        for ev in self.call_cancels.values():
            ev.set()
        if hard:
            self._hard_cancel()
            return
        try:
            asyncio.get_running_loop().call_later(CANCEL_GRACE_S, self._hard_cancel)
        except RuntimeError:
            pass

    def _hard_cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def request_graceful_stop(self) -> None:
        self._interrupted = True
        if self.model_cancel is not None:
            self.model_cancel.set()
        for cid, ev in self.call_cancels.items():
            if self._interruptible.get(cid):
                ev.set()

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
                    fx = await in_db(write, self.st, self._cancelled_tx)
                    if fx:
                        await self.sup.after_run(fx)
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
            for cid in list(self._emits):
                futs = self._emits.pop(cid, [])
                if futs:
                    await asyncio.gather(*futs, return_exceptions=True)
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
            if (snap.run.budget or {}).get("graceful_stop") and not snap.run.cancel_requested:
                if await in_db(write, self.st, lambda s: self._park_for_children_tx(s, "graceful stop")):
                    return
                await self._graceful_wrap_up(snap)
                return
            reason = self._wrap_reason or self._budget_reason(snap)
            if reason and await in_db(write, self.st, lambda s: self._park_for_children_tx(s, reason)):
                return      # 0.22.9 (A1): waiting for live helpers, no model turn, until they end or this agent's stage starts
            if reason:
                saved = await self._save_phase(snap, reason)   # 0.22.9: saving turns first, then the answer
                if saved == "stop":
                    return
                if saved == "continue":
                    continue
                if await self._wrap_up(snap, reason):
                    continue                       # 0.22.9: the engine refused the answer call: it is made again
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
        conv = s.get(WorkConversation, run.conversation_id)
        rdepth = runs.effective_research_depth(st, s, principal, conv, prof, run_strategy=b.get("strategy"))
        prof_disabled = list((prof.tool_prefs or {}).get("disabled") or []) if prof else []
        user_disabled = list((gate.user_work_prefs(st, s, principal) if principal is not None else {}).get("disabled_tool_names") or [])
        disabled = list(dict.fromkeys([*prof_disabled, *user_disabled]))
        return {"role": a.role, "depth": a.depth, "mode": a.mode, "title": a.title, "strategy": b.get("strategy", "auto"),
                "research_depth": rdepth,
                "max_depth": int(b.get("depth", L.max_depth)), "disabled": disabled,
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
            fx = self._cancel_rows(s, run, a)
            return {"stop": True, "effects": fx}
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

    def _park_for_children_tx(self, s, reason: str) -> bool:
        """0.22.9 (A1): a parent whose budget is used up, or closing, with helpers still live waits for them, without a model
        turn. The wait ends when they have all ended, or at the start of its own finishing stage (never later)."""
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if self._stop_asked(run, a):
            return False
        kids = [c for c in s.execute(select(WkAgent).where(WkAgent.run_id == run.id, WkAgent.parent_agent_id == a.id)).scalars()
                if c.status not in AGENT_TERMINAL and c.task_id]
        if not kids:
            return False
        sg = stage(run, a.depth)
        if sg is not None and run_clock(run) >= sg[0]:
            return False                                   # its own stage has begun: it saves now
        until = at_run_second(run, sg[0]) if sg is not None else 0.0
        # R3: the reason this agent stopped working (its own budget, or the run's closing), so its answer is told the truth
        a.status, a.waiting_on = "waiting_children", {"tasks": [c.task_id for c in kids], "mode": "all", "until": until,
                                                      "closing": str(reason)[:40]}
        a.lease_owner, a.lease_until = "", 0.0
        runs._ev(self.st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
        return True

    @staticmethod
    def _stop_asked(run: WkRun, a: WkAgent) -> bool:
        """A stop was recorded since this turn began. Parking or requeueing the agent now would overwrite it."""
        return bool(run.cancel_requested or a.cancel_requested or a.status == "cancelling")

    def _cancel_rows(self, s, run: WkRun, a: WkAgent) -> dict:
        st, handles = self.st, []
        runs._cancel_calls(st, s, run, a, handles)
        for h in handles:
            self.sup.background(self.sup.cancel_exec(h, run_id=run.id))
        a.status, a.finished_at, a.error, a.lease_owner = "cancelled", clock(), a.error or "Cancelled.", ""
        runs._ev(st, s, run, "agent_finished", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
        t = s.get(WkTask, a.task_id) if a.task_id else None
        if t is not None and t.status not in ("succeeded", "failed", "cancelled", "skipped", "blocked"):
            t.status, t.finished_at, t.last_error = "cancelled", clock(), "Cancelled."
            runs._ev(st, s, run, "task_status", {"task": runs.task_out(st, t, run.org_id)}, task_id=t.id)
        return runs.maybe_finish_cancelled(st, s, run)

    def _cancelled_tx(self, s) -> dict:
        a = owned(s, self.agent_id, self.epoch)
        return self._cancel_rows(s, s.get(WkRun, a.run_id), a)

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
        snap.reasoning = runs.reasoning_for(s, run, info, st=self.st)
        return snap

    def _specs(self, snap: Snap) -> dict[str, ToolSpec]:
        reg = core.registry(self.st)
        return {n: reg[n] for n in (snap.agent.tools or []) if n in reg}

    def _budget_reason(self, snap: Snap) -> str | None:
        a, run = snap.agent, snap.run
        b, ab = run.budget or {}, a.budget or {}
        if b.get("closing_at") is not None and b.get("closing_reason"):
            return str(b["closing_reason"])       # 0.22.9 (A1): closing by tokens or tool calls stops all ordinary work now
        steps = int(ab.get("steps", snap.L.agent_steps))
        if a.used_model_calls >= steps - steps_kept(steps):      # 0.22.9: the saving turns and the answer fit in the limit
            return "model turns"
        # 0.22.9: the tool calls kept back for saving count as used up for ordinary work. Deciding it here (not only when a
        # call fails) means a restarted agent goes to its saving turns too.
        tcap = int(b.get("tool_calls", snap.L.tool_calls))
        atcap = int(ab.get("tool_calls", tcap))
        if a.used_tool_calls >= agent_closing_at(atcap) or run.used_tool_calls >= run_closing_at(tcap):
            return "tool calls"
        # 0.22.9: the last eighth of a wall budget (at most 900 s) is kept back for saving and the answer
        sg = stage(run, a.depth)    # 0.22.9: each agent's own finishing stage (the lead's is the last one)
        if sg is not None and run_clock(run) >= sg[0]:
            return "time"
        awall = int(ab.get("wall_s", snap.L.wall_s))
        if a.used_wall_ms / 1000 > awall - wrap_time_s(awall):
            return "time"
        return None

    async def _save_phase(self, snap: Snap, reason: str) -> str | None:
        """0.22.9: a budget is used up. The agent gets up to SAVE_TURNS model turns that offer only the saving tools
        (write_file, edit_file, finish), run on the tool calls and tokens kept back for them. Returns "continue" when a saving
        turn ran and the loop goes on, "stop" when the agent ended in it, None when there is no saving turn left (wrap up)."""
        if not (set(snap.agent.tools or []) & SAVE_TOOLS) or snap.info is None or not snap.info.caps.work_ready:
            return None
        st = self.st

        def tx(s) -> bool:
            a = owned(s, self.agent_id, self.epoch)
            run = s.get(WkRun, a.run_id)
            ab = dict(a.budget or {})
            left = int(ab.get("save_left", SAVE_TURNS))
            steps = int(ab.get("steps", snap.L.agent_steps))
            if left <= 0 or run.cancel_requested or a.cancel_requested or a.status == "cancelling":
                return False
            if a.used_model_calls >= steps - 1:       # 0.22.9: the last model turn of the limit is kept for the answer
                return False
            again = bool(ab.pop("save_again", False))      # the engine refused this turn: its note is already in the prompt
            ab.update(save_left=left - 1, saving=True, save_reason=reason[:40])
            a.budget = ab
            if not again:
                self._note(s, run, a, prompts.save_phase(reason, left - 1))
                runs._ev(st, s, run, "budget", {"saving": reason, "turns_left": left - 1}, agent_id=a.id, task_id=a.task_id)
            return True

        if not await in_db(write, st, tx):
            return None
        snap = await in_db(read, st, self._load)       # the note just written belongs to the saving turn's prompt
        nxt = await self._turn(snap, save=True)
        return "stop" if nxt == "stop" else "continue"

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
            left = self._time_left(snap.run, a)
            if left <= 0:
                raise asyncio.TimeoutError()
            res = await asyncio.wait_for(spec.handler(ctx, args), timeout=min(max(5, spec.timeout_s) + 30, left))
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
            res = ToolResult(content=f"Error: {c.tool} took longer than its time allows and was stopped.",
                             summary="Timed out", is_error=True)
            if ctx.exec_handle or c.exec_handle:       # the command must really end on the host
                await self._stop_host(ctx.exec_handle or c.exec_handle)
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
            self._src_seen.pop(c.id, None)
            self._art_seen.pop(c.id, None)
            return
        if ctx.extra.get("finish"):
            self._finish = ctx.extra["finish"]
        await in_db(write, st, lambda s: self._result_tx(s, c.id, res, seconds))
        events.hub(st).end_call(run.id, a.id, c.id)
        self._src_seen.pop(c.id, None)
        self._art_seen.pop(c.id, None)

    @staticmethod
    def _time_left(run, agent=None) -> float:
        """Seconds until this agent's own deadline (0.22.9, B1): the end of its finishing stage (the lead's is the hard end);
        without an agent, the run's hard end. A large number without a wall budget."""
        p = finish_plan(run)
        if p is None:
            return 1e9
        end = p["block_end"]
        if agent is not None:
            sg = stage(run, int(getattr(agent, "depth", 0) or 0))
            if sg is not None:
                end = min(end, sg[1])
        return max(0.0, end - run_clock(run))

    async def _stop_host(self, handle: str | None) -> None:
        try:
            await self.sup.cancel_exec(handle)
        except Exception:  # noqa: BLE001 - reported below as not confirmed
            log.warning("work2: could not confirm that a stopped command ended (%s)", handle)

    def _emitter(self, run: WkRun, a: WkAgent, call_id: str):
        h = events.hub(self.st)
        q = _emit_queue(self.st, run.id)

        def emit(type_: str, payload: dict) -> None:
            payload = dict(payload or {})
            if type_ == "delta":
                kind = str(payload.get("kind") or "stdout")
                h.delta(run.id, a.id, kind, str(payload.get("text") or ""), call_id if kind == "stdout" else None)
                return
            kind = type_ if type_ in events.TYPES else "notice"
            payload.setdefault("tool_call_id", call_id)
            if kind == "source_added":
                if payload.get("source_id"):
                    self._src_seen.setdefault(call_id, set()).add(str(payload["source_id"]))
                if not payload.get("query"):
                    q_hit = self._url_queries.get(str(payload.get("url") or ""))
                    if q_hit:
                        payload["query"] = q_hit
                events.enrich_source_payload(payload, agent_id=a.id, tool_call_id=call_id)
            elif kind in ("artifact_added", "artifact_created", "artifact_updated"):
                aid = payload.get("id") or payload.get("artifact_id")
                if aid:
                    self._art_seen.setdefault(call_id, set()).add(str(aid))

            def tx(s):
                owned(s, self.agent_id, self.epoch)
                runs._ev(self.st, s, run, kind, payload, agent_id=a.id, task_id=a.task_id)
            fut = q.enqueue(tx)
            self._emits.setdefault(call_id, []).append(fut)
        return emit

    async def _drain_emits(self, call_id: str, run_id: str) -> None:
        """Durable events a tool emitted are written before its result, so the timeline keeps their exact causal order."""
        events.hub(self.st).flush(run_id, self.agent_id)
        futs = self._emits.pop(call_id, [])
        if futs:
            res = await asyncio.gather(*futs, return_exceptions=True)
            for r in res:
                if isinstance(r, LeaseLost):
                    raise r

    def _start_tx(self, s, cid: str) -> str:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if past_hard_end(run):     # 0.22.9: no tool starts at or after the run's hard end
            return "budget"
        tc = s.get(WkToolCall, cid)
        if tc is None or tc.status != "approved":
            return "skip"
        if (run.budget or {}).get("graceful_stop"):
            tc.status, tc.finished_at = "cancelled", clock()
            tc.result_summary = "Stopped gracefully before starting"
            tc.result_enc = enc(st, run.org_id, "Graceful stop requested: no new operations are starting.")
            runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                                 "summary": tc.result_summary, "is_error": False}, agent_id=a.id, task_id=a.task_id)
            return "skip"
        cap = int((run.budget or {}).get("tool_calls", 300))
        acap = int((a.budget or {}).get("tool_calls", cap))
        ab = dict(a.budget or {})
        # 0.22.9: the calls already started by this agent count against its limit too (a turn may start several at once).
        started = s.execute(select(func.count(WkToolCall.id)).where(WkToolCall.agent_id == a.id,
                                                                  WkToolCall.status == "running")).scalar_one()
        used = a.used_tool_calls + int(started)
        saver = tc.tool in SAVE_TOOLS
        saving = bool(ab.get("saving"))
        lead = a.parent_agent_id is None
        why = None
        room = False
        if saving and saver:
            # Saving phase: each agent starts at most SAVE_CALLS saving calls (counted in its budget, in this transaction).
            # A helper's saving stops short of the lead's last calls; the lead's saving may use the run's whole limit.
            done = int(ab.get("save_calls", 0) or 0)
            if done >= SAVE_CALLS:
                why = "save"
            else:
                save_cap = cap if lead else cap - lead_save_keep(cap)
                room = used < acap and take(s, run.id, "tool_calls", save_cap)
                if room:
                    ab["save_calls"] = done + 1
                    a.budget = ab
        elif tc.tool == "finish" and not saving:
            # 0.22.9: a finished answer is not ordinary work, so it may use the calls kept back for saving (the lead up to cap, a
            # helper up to cap - lead_save_keep). It is not counted in save_calls: it is not a save.
            save_cap = cap if lead else cap - lead_save_keep(cap)
            room = used < acap and take(s, run.id, "tool_calls", save_cap)
        else:
            # ordinary calls keep the agent's and the run's saving reserves back (0.22.9, R2: the same rule as the closing checks)
            room = (not saving) and used < acap - agent_keep(acap) and take(s, run.id, "tool_calls", cap - run_keep(cap))
        if not room:
            now = clock()
            tc.status, tc.finished_at = "failed", now
            tc.error = "budget"
            if why == "save":
                tc.result_summary = (f"Saving calls used up: this agent has used its {SAVE_CALLS} saving calls; "
                                     "this save did not run.")
                tc.result_enc = enc(st, run.org_id, tc.result_summary + " Write your answer from what is saved.")
            elif saving and not saver:
                tc.result_summary = "Saving phase: only saving tools run now"
                tc.result_enc = enc(st, run.org_id, "The budget is used up and this is the last turn to save: only write_file, "
                                                    "edit_file and finish run now. This call did not run.")
            else:
                tc.result_summary = "Tool-call budget used up"
                tc.result_enc = enc(st, run.org_id, "The tool-call budget is used up; this call did not run. Write your answer from "
                                                    "what you have.")
            runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                                 "summary": tc.result_summary, "is_error": True}, agent_id=a.id, task_id=a.task_id)
            return "budget"
        tc.status, tc.started_at = "running", clock()
        ev_body = runs.call_event(st, tc, run.org_id)
        runs._ev(st, s, run, "tool_call", ev_body, agent_id=a.id, task_id=a.task_id)
        act = _activity_payload(tc.tool, ev_body.get("args") if isinstance(ev_body.get("args"), dict) else {})
        if act:
            runs._ev(st, s, run, "activity", {**act, "tool_call_id": tc.id, "tool": tc.tool}, agent_id=a.id, task_id=a.task_id)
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
        tc.seconds, tc.finished_at = round(seconds, 3), clock()
        a.used_tool_calls += 1
        a.used_wall_ms += int(seconds * 1000)
        data = res.data if len(json.dumps(res.data, default=str)) <= 16000 else {"truncated": True}
        ex = data.get("exit_code") if isinstance(data, dict) else None
        runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                             "summary": tc.result_summary, "is_error": res.is_error, "seconds": tc.seconds,
                                             "sources": tc.sources, "artifacts": tc.artifacts, "data": data,
                                             "exit_code": ex if isinstance(ex, int) else None, "error": tc.error or None},
                 agent_id=a.id, task_id=a.task_id)
        if tc.tool in ("web_search", "academic_search") and isinstance(data, dict) and data.get("query"):
            q_str = str(data["query"])
            for item in (data.get("results") or data.get("records") or []):
                if isinstance(item, dict) and item.get("url"):
                    self._url_queries[str(item["url"])] = q_str
        seen = self._src_seen.get(cid, set())
        for x in tc.sources:
            if str(x.get("source_id")) not in seen:
                src_payload = {**x, "tool_call_id": tc.id}
                if not src_payload.get("query"):
                    q_hit = self._url_queries.get(str(x.get("url") or ""))
                    if q_hit:
                        src_payload["query"] = q_hit
                events.enrich_source_payload(src_payload, s=s, agent_id=a.id, tool_call_id=tc.id)
                runs._ev(st, s, run, "source_added", src_payload, agent_id=a.id, task_id=a.task_id)
        seen_art = self._art_seen.get(cid, set())
        for x in tc.artifacts:
            if str(x.get("artifact_id")) not in seen_art:
                runs._ev(st, s, run, "artifact_added", {**x, "tool_call_id": tc.id, "agent_id": a.id},
                         agent_id=a.id, task_id=a.task_id)
        if tc.status == "succeeded" and isinstance(data, dict) and data.get("path"):
            wact = {"write_file": "write", "edit_file": "edit", "delete_file": "delete",
                    "create_document": "write", "create_spreadsheet": "write", "create_presentation": "write"}.get(tc.tool)
            if wact:
                runs._ev(st, s, run, "workspace_changed", {
                    "action": wact, "path": data["path"], "origin": "generated",
                    "size": data.get("bytes"), "tool_call_id": tc.id,
                }, agent_id=a.id, task_id=a.task_id)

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

    async def _turn(self, snap: Snap, save: bool = False) -> str:
        if snap.info is None or not snap.info.caps.work_ready:
            return await self._fallback(snap, "The model of this agent is no longer available to you.", fail=not save)
        specs = self._specs(snap)
        if save:                                   # a saving turn offers only the saving tools (0.22.9)
            specs = {n: sp for n, sp in specs.items() if n in SAVE_TOOLS}
        tools = [sp.schema() for sp in specs.values()]
        max_tokens = self._max_tokens(snap)
        try:
            msgs = fit(build_messages(self.st, snap.run, snap.steps, snap.calls), tools=tools,
                       context=snap.info.caps.context or 16384, max_tokens=max_tokens)
        except ContextOverflow as e:
            return await self._fallback(snap, str(e), want_bigger=True, fail=not save)
        # 0.22.9: the reservation covers the prompt as well as the reply; it is trued up with the real usage after the call
        reserved = _size(msgs, est_tokens(json.dumps(tools, default=str))) + max_tokens
        why = await in_db(write, self.st, lambda s: self._reserve_tx(s, reserved, wrap=save))
        if why:
            self._wrap_reason = why
            return "continue"
        res = await self._bounded_stream(snap, msgs, tools, max_tokens)
        if res.cancelled:
            await in_db(write, self.st, lambda s: self._settle_tx(s, reserved, res))
            return "continue"
        if res.error is not None and not res.interrupted:
            again = save and self._again(snap, res)
            await in_db(write, self.st, lambda s: self._settle_tx(s, reserved, res, keep_save=again))
            if again:
                await self._engine_pause(res.error)
                return "continue"
            if save:      # 0.22.9: this saving turn is used, but the agent never fails here: the answer step always gives a result
                if res.error.error_kind in ("context_overflow", "unavailable"):
                    return await self._fallback(snap, clip(res.error.text or "the model call failed", 300),
                                                want_bigger=res.error.error_kind == "context_overflow", fail=False)
                return "continue"
            return await self._model_error(snap, res.error)
        self._busy_since = self._end_wait = None
        out = await in_db(write, self.st, lambda s: self._record_tx(s, snap, res, reserved, specs))
        self._interrupted = False
        if out.get("effects") is not None:
            await self.sup.after_run(out["effects"])
            return "stop"
        return "continue"

    async def _bounded_stream(self, snap: Snap, msgs: list[dict], tools: list | None, max_tokens: int) -> Turn:
        """A model call that ends by this agent's deadline (0.22.9). At the deadline it is cancelled: the text and reasoning it
        already streamed are kept and marked cut off; its tool calls are dropped, never run. Charged by _charged."""
        prompt = _size(msgs, 0)
        left = self._time_left(snap.run, snap.agent)
        if left <= 0:
            return Turn(interrupted=True, cut_off=True, prompt_est=prompt, sent=False)
        into = Turn()
        try:
            res = await asyncio.wait_for(self._stream(snap, msgs, tools, max_tokens, into), timeout=left)
            res.prompt_est = prompt
            return res
        except asyncio.TimeoutError:
            into.text, into.reasoning = "".join(into.live_text), "".join(into.live_reasoning)
            into.calls, into.interrupted, into.cut_off = [], True, True
            into.prompt_est, into.seconds = prompt, left
            return into

    async def _stream(self, snap: Snap, msgs: list[dict], tools: list | None, max_tokens: int, into: Turn | None = None) -> Turn:
        client = deps2.model_client(self.st)
        h = events.hub(self.st)
        ev = asyncio.Event()
        if self.cancel_ev.is_set():
            ev.set()
        self.model_cancel = ev
        out = into if into is not None else Turn()
        text, reasoning = out.live_text, out.live_reasoning
        t0 = time.monotonic()
        out.sent = True                        # the request is on its way from here on (0.22.9, round 5)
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
        if past_hard_end(run):     # 0.22.9: no model call starts at or after the run's hard end
            return "time"
        cap = int((run.budget or {}).get("tokens", 7_000_000))
        b = dict(a.budget or {})
        stale = int(b.get("res") or 0)      # a call of an earlier attempt that never settled: charged in full (never less)
        if stale:
            a.used_tokens_out += stale
            b["res"] = 0
        # 0.22.10: closing may have been saved after this turn was chosen: no ordinary turn starts then (see _budget_reason)
        closed = run.budget or {}
        if not wrap and closed.get("closing_at") is not None and closed.get("closing_reason"):
            a.budget = b
            return str(closed["closing_reason"])
        # 0.22.9: a turn may use what is left of the agent's own share: the lead's share is the run minus what helpers hold;
        # ordinary turns also leave the agent's own end reserve (saving and answer). n is prompt plus reply.
        room = self._room(s, a, run, wrap)
        if n > room:
            a.budget = b
            # the lead works from the run's own tokens: when those are what ran out, that is the reason (as before 0.22.9)
            run_out = (a.parent_agent_id is None
                       and run.used_tokens_in + run.used_tokens_out + n > cap - lead_end_reserve(cap))
            return "tokens" if wrap or run_out else "this agent's tokens"
        if not reserve_tokens(s, run.id, n, cap):
            a.budget = b
            return "tokens"
        b["res"] = n
        a.budget = b
        return None

    @staticmethod
    def _room(s, a: WkAgent, run: WkRun, wrap: bool) -> int:
        """Tokens this agent may still reserve (0.22.9): the lead's room is the run minus what helpers hold; a helper's is its own
        share minus what it used and what its children hold. Ordinary turns also leave the agent's end reserve."""
        cap = int((run.budget or {}).get("tokens", 7_000_000))
        used = a.used_tokens_in + a.used_tokens_out
        held = runs.children_commitment(s, run, a.id)
        if a.parent_agent_id is None:
            return cap - used - held - (0 if wrap else lead_end_reserve(cap))
        share = int((a.budget or {}).get("tokens") or cap)
        return share - used - held - (0 if wrap else end_reserve(share))

    async def _room_now(self) -> int:
        def tx(s) -> int:
            a = s.get(WkAgent, self.agent_id)
            return self._room(s, a, s.get(WkRun, a.run_id), wrap=True)
        return await in_db(read, self.st, tx)

    def _settle_tx(self, s, reserved: int, res: Turn, keep_save: bool = False) -> None:
        a = owned(s, self.agent_id, self.epoch)
        tin, tout = self._charged(res, reserved)
        settle_tokens(s, a.run_id, reserved, tin, tout)
        self._release(a, tin, tout)
        if keep_save:                          # 0.22.9: the refused call gives its saving turn back (in this transaction)
            b = dict(a.budget or {})
            b.update(save_left=int(b.get("save_left", 0)) + 1, save_again=True)
            a.budget = b

    @staticmethod
    def _charged(res: Turn, reserved: int) -> tuple[int, int]:
        """What a call cost (0.22.9, round 5). Reported usage is recorded exactly, even above the reservation. Without usage:
        a call cut off at the deadline after its request was sent is charged its whole reservation; a call that never started
        costs nothing; a call that failed costs nothing when nothing came back, and what an interruption costs (its prompt and
        its output so far, up to the reservation) when some output came back; a call the person interrupted is charged the
        same way."""
        if res.usage:
            return _usage_of(res)
        if res.cut_off:
            return (0, int(reserved)) if res.sent else (0, 0)
        output = bool(res.text or res.reasoning or res.calls)
        if res.error is not None and not output:
            return 0, 0
        if res.error is not None or res.interrupted:
            tin = min(int(res.prompt_est), int(reserved))
            tout = min(est_tokens(res.text + res.reasoning) + 4 * len(res.calls), int(reserved) - tin)
            return tin, max(0, tout)
        return _usage_of(res)

    @staticmethod
    def _release(a: WkAgent, tin: int, tout: int) -> None:
        b = dict(a.budget or {})
        b["res"] = 0
        a.budget = b
        a.used_tokens_in += tin
        a.used_tokens_out += tout

    def _record_tx(self, s, snap: Snap, res: Turn, reserved: int, specs: dict) -> dict:
        """The journal step and its tool calls, in one transaction, with policy decisions and usage."""
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tin, tout = self._charged(res, reserved)
        settle_tokens(s, run.id, reserved, tin, tout)
        n = a.step_n
        calls = [] if res.interrupted else res.calls
        text = proto.strip_thinking(res.text)
        for c in calls:
            if isinstance(c, dict) and "rescued_clean_text" in c:
                text = proto.strip_thinking(str(c.pop("rescued_clean_text") or ""))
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
            now = clock()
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
                saving_now = bool((a.budget or {}).get("saving"))
                if d.decision == "auto":
                    tc.status = "approved"
                elif d.decision == "ask" and not saving_now:      # 0.22.9: a saving turn never waits for an approval
                    tc.status, tc.approval_reason = "awaiting_approval", (d.reason or "")[:300]
                else:
                    tc.status, tc.finished_at, tc.result_summary = "denied", now, "Not allowed"
                    tc.approval_reason = (d.reason or "")[:300]
                    why = d.reason or ("it needs an approval and no time is left to ask for one" if saving_now else "")
                    tc.result_enc = enc(st, run.org_id, f"This action is not allowed in Work: {why}")
            s.add(tc)
            rows.append(tc)
        s.add(WkStep(agent_id=a.id, n=n, kind="assistant", content_enc=enc(st, run.org_id, text),
                     reasoning_enc=enc(st, run.org_id, res.reasoning),
                     tool_calls=[{"call_id": t.call_id, "name": t.tool, "args_hash": t.args_hash} for t in rows],
                     tokens_in=tin, tokens_out=tout, finish_reason=(res.finish or "")[:24], model_id=snap.info.id[:32],
                     seconds=round(res.seconds, 3)))
        a.step_n = n + 1
        self._release(a, tin, tout)
        a.used_model_calls += 1
        a.used_wall_ms += int(res.seconds * 1000)
        if (a.waiting_on or {}).get("retries"):
            a.waiting_on = {}
        s.flush()
        self._emit_step_events(
            s, run, a, n=n, text=text, res=res, finish_reason=res.finish, tin=tin, tout=tout,
            model_id=snap.info.id, tool_calls=[{"id": t.id, "tool": t.tool, "status": t.status} for t in rows],
        )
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
        if text.strip():   # an answer given in a saving turn (or after a budget ran out) is a partial result
            saving = bool((a.budget or {}).get("saving"))
            final = text + (self._saved_line(s, a) if saving else "")
            return {"effects": runs.finish_agent(st, s, run, a, text=final, partial=saving)}
        if self._repairs < REPAIRS:
            self._repairs += 1
            self._note(s, run, a, prompts.repair("the reply was empty"))
            return {}
        return {"effects": runs.fail_agent(st, s, run, a, error="The model gave no usable answer.", retryable=True)}

    def _emit_step_events(self, s, run: WkRun, a: WkAgent, *, n: int, text: str, res: Turn,
                          finish_reason: str | None, tin: int, tout: int, model_id: str,
                          tool_calls: list[dict]) -> None:
        raw_r = res.reasoning or ""
        has_r = bool(raw_r.strip())
        r_units = events.units(raw_r) if has_r else 0
        rsum = _reasoning_summary(raw_r) if has_r else None
        if rsum:
            runs._ev(self.st, s, run, "reasoning_summary", {
                "n": n, "summary": rsum, "text": rsum, "reasoning_units": r_units, "seconds": round(res.seconds, 3),
            }, agent_id=a.id, task_id=a.task_id)
        payload = {
            "n": n, "kind": "assistant", "text": clip(text, STEP_TEXT_LIMIT), "finish_reason": finish_reason,
            "tokens_in": tin, "tokens_out": tout, "model_id": model_id, "seconds": round(res.seconds, 3),
            **turn_speed(res), "tool_calls": tool_calls, "has_reasoning": has_r, "reasoning_units": r_units,
        }
        if rsum:
            payload["reasoning_summary"] = rsum
        runs._ev(self.st, s, run, "step", payload, agent_id=a.id, task_id=a.task_id)

    def _note(self, s, run: WkRun, a: WkAgent, text: str) -> None:
        s.add(WkStep(agent_id=a.id, n=a.step_n, kind="inbox", content_enc=enc(self.st, run.org_id, text)))
        a.step_n += 1

    def _warnings(self, s, run: WkRun, a: WkAgent) -> None:
        b, ab = run.budget or {}, dict(a.budget or {})
        warned = set(ab.get("warned") or [])
        elapsed = run_clock(run)      # 0.22.9: agents were never told about time
        checks = {"tokens": (run.used_tokens_in + run.used_tokens_out, int(b.get("tokens", 0) or 0)),
                  "tool calls": (run.used_tool_calls, int(b.get("tool_calls", 0) or 0)),
                  "model turns": (a.used_model_calls, int(ab.get("steps", 0) or 0)),
                  "time": (elapsed, int(b.get("wall_s", 0) or 0))}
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
    def _again(self, snap: Snap, res: Turn) -> bool:
        """0.22.9: whether a saving or answer call is made again. Only a call the engine refused (busy, or a temporary error) that
        brought nothing back: for up to BUSY_WAIT_S in all, and only while one more call fits before this agent's deadline."""
        if res.error is None or res.error.error_kind not in ("busy", "transient"):
            return False
        if res.usage or res.text or res.reasoning or res.calls:
            return False
        now = time.monotonic()
        if self._end_wait is None:
            self._end_wait = now
        return now - self._end_wait <= BUSY_WAIT_S and self._time_left(snap.run, snap.agent) > BUSY_POLL_S + ANSWER_EST_S

    async def _engine_pause(self, err: LLMEvent) -> None:
        """Wait BUSY_POLL_S before the next try (a stop ends the wait), with a notice at most once a minute."""
        now = time.monotonic()
        if now - self._busy_note >= 60:
            self._busy_note = now
            safe = clip(err.text or "the model call failed", 300)
            await in_db(write, self.st, lambda s: self._notice_tx(s, "waiting_engine", f"Waiting for the model engine: {safe}"))
        try:
            await asyncio.wait_for(self.cancel_ev.wait(), BUSY_POLL_S)
        except asyncio.TimeoutError:
            pass

    async def _model_error(self, snap: Snap, err: LLMEvent) -> str:
        kind = err.error_kind or "permanent"
        safe = clip(err.text or "the model call failed", 300)
        if kind == "busy":
            now = time.monotonic()
            self._busy_since = self._busy_since or now
            if now - self._busy_since > BUSY_WAIT_S:
                return await self._fail(f"The model engine stayed busy for {int(BUSY_WAIT_S // 60)} minutes: {safe}", retryable=True)
            await self._engine_pause(err)
            return "continue"
        if kind == "transient":
            retries = int((snap.agent.waiting_on or {}).get("retries") or 0)
            if retries < STEP_RETRIES:
                until = clock() + backoff(retries)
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

    async def _fallback(self, snap: Snap, why: str, want_bigger: bool = False, fail: bool = True) -> str:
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
        if new or not fail:                    # fail=False (a saving turn): the loop goes on to the answer instead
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
    async def _wrap_up(self, snap: Snap, reason: str) -> bool:
        """The answer. -> True when the engine refused the call and it is to be made again (nothing was recorded)."""
        st = self.st
        cap = int((snap.run.budget or {}).get("tokens", 7_000_000))
        n = min(self._max_tokens(snap), wrap_allowance(cap))
        res = Turn()
        reserved = 0
        plan = finish_plan(snap.run)
        # 0.22.9 (B6): too little time for a model turn: no call; the last-resort text is the answer
        model_ok = snap.info is not None and (plan is None or plan["answer_model"])
        if model_ok:
            msgs = build_messages(st, snap.run, snap.steps, snap.calls) + [{"role": "user", "content": prompts.wrapup(reason)}]
            try:
                # 0.22.9: the answer must fit in what the run and this agent have left: the prompt is shortened to that room
                room = await self._room_now()
                msgs = fit(msgs, tools=None, context=min(snap.info.caps.context or 16384, max(0, room)), max_tokens=n)
            except ContextOverflow:
                msgs = None
                res = Turn(error=LLMEvent(kind="error", text="context", error_kind="context_overflow"))
            if msgs is not None:
                # 0.22.9: the final answer's reservation covers the prompt too (it was reserved as reply tokens only, so a run
                # at its token limit gave the agent no model turn for its answer)
                reserved = _size(msgs, 0) + n
                why = await in_db(write, st, lambda s: self._reserve_tx(s, reserved, wrap=True))
                if why is None:
                    res = await self._bounded_stream(snap, msgs, None, n)
                    if not res.interrupted and not res.cancelled and self._again(snap, res):
                        await in_db(write, st, lambda s: self._settle_tx(s, reserved, res))
                        await self._engine_pause(res.error)
                        return True
                else:
                    reserved = 0
        fx = await in_db(write, st, lambda s: self._wrapup_tx(s, snap, res, reserved, reason))
        await self.sup.after_run(fx or {})
        return False

    def _saved_line(self, s, a: WkAgent) -> str:
        """0.22.9: the files this agent saved that still exist, by the same rules as every other list (runs.written_files)."""
        saved = runs.written_files(self.st, s, s.get(WkRun, a.run_id), a.id)
        return ("\n\nFiles saved in the workspace: " + ", ".join(saved) + ".") if saved else ""

    def _wrapup_tx(self, s, snap: Snap, res: Turn, reserved: int, reason: str) -> dict:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tin, tout = self._charged(res, reserved) if reserved else (0, 0)
        if reserved:
            settle_tokens(s, run.id, reserved, tin, tout)
        text = res.text.strip() if res.error is None else ""
        if text and res.cut_off:
            text += "\n\n(Cut off at the time limit: the rest of this answer was not written.)"
        if not text:
            last = self._last_text(s, a)
            done = [c.result_summary for c in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id,
                                                                                  WkToolCall.status == "succeeded")
                                                        .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars()]
            text = (f"The budget ran out ({reason}) before I could finish."
                    + (f"\n\nWhere I was: {clip(last, 3000)}" if last else "")
                    + (f"\n\nWhat was done: " + "; ".join(done[-12:]) if done else ""))
        text += self._saved_line(s, a)
        n = a.step_n
        s.add(WkStep(agent_id=a.id, n=n, kind="assistant", content_enc=enc(st, run.org_id, text),
                     reasoning_enc=enc(st, run.org_id, res.reasoning), tokens_in=tin, tokens_out=tout, finish_reason="wrap_up",
                     model_id=(snap.info.id if snap.info else "")[:32], seconds=round(res.seconds, 3)))
        a.step_n = n + 1
        self._release(a, tin, tout)
        a.used_model_calls += 1 if res.text else 0
        if reason in ("tokens", "time", "tool calls") and run.status == "running":
            run.status = "wrapping_up"
            runs._ev(st, s, run, "run_status", {"status": "wrapping_up", "reason": f"The {reason} budget is used up."})
        runs._ev(st, s, run, "budget", {"exhausted": reason}, agent_id=a.id, task_id=a.task_id)
        self._emit_step_events(
            s, run, a, n=n, text=text, res=res, finish_reason="wrap_up", tin=tin, tout=tout,
            model_id=(snap.info.id if snap.info else ""), tool_calls=[],
        )
        return runs.finish_agent(st, s, run, a, text=text, partial=True)

    # ---- graceful stop: safe checkpoint + concise summary ---------------------------------------------------------------
    async def _graceful_wrap_up(self, snap: Snap) -> None:
        """Finish current work cleanly after a Graceful Stop request: subagents save a concise checkpoint; the primary
        orchestrator produces a concise summary of completed and unfinished work and marks the run cancelled."""
        st = self.st
        if snap.agent.parent_agent_id is not None:
            fx = await in_db(write, st, self._graceful_subagent_tx)
            await self.sup.after_run(fx or {})
            return

        def gather_info(s):
            run = s.get(WkRun, snap.run.id)
            done_calls = [c.result_summary for c in s.execute(
                select(WkToolCall).where(WkToolCall.run_id == run.id, WkToolCall.status == "succeeded")
                .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars() if c.result_summary]
            done_tasks = [f"{t.title}: {t.result_summary or 'completed'}" for t in s.execute(
                select(WkTask).where(WkTask.run_id == run.id, WkTask.key != "__lead__", WkTask.status == "succeeded")).scalars()]
            todo_tasks = [t.title for t in s.execute(
                select(WkTask).where(WkTask.run_id == run.id, WkTask.key != "__lead__", WkTask.status != "succeeded")).scalars()]
            return (done_tasks + done_calls[-10:]), todo_tasks

        completed, unfinished = await in_db(read, st, gather_info)
        res = Turn()
        reserved = 0
        if snap.info is not None and not snap.run.cancel_requested:
            prompt_msg = prompts.graceful_stop_wrapup(completed, unfinished)
            msgs = build_messages(st, snap.run, snap.steps, snap.calls) + [{"role": "user", "content": prompt_msg}]
            n = min(self._max_tokens(snap), 1024)
            try:
                room = await self._room_now()
                msgs = fit(msgs, tools=None, context=min(snap.info.caps.context or 16384, max(2048, room)), max_tokens=n)
                reserved = _size(msgs, 0) + n
                why = await in_db(write, st, lambda s: self._reserve_tx(s, reserved, wrap=True))
                if why is None:
                    res = await self._bounded_stream(snap, msgs, None, n)
                else:
                    reserved = 0
            except ContextOverflow:
                reserved = 0
        fx = await in_db(write, st, lambda s: self._graceful_lead_tx(s, snap, res, reserved, completed, unfinished))
        await self.sup.after_run(fx or {})

    def _graceful_subagent_tx(self, s) -> dict:
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        if run.cancel_requested:
            return self._cancel_rows(s, run, a)
        last = self._last_text(s, a)
        done = [c.result_summary for c in s.execute(select(WkToolCall).where(
            WkToolCall.agent_id == a.id, WkToolCall.status == "succeeded")).scalars() if c.result_summary]
        summary = last or ("; ".join(done[-6:]) if done else "Stopped gracefully before completion.")
        return runs.finish_agent(self.st, s, run, a, text=summary, partial=True)

    def _graceful_lead_tx(self, s, snap: Snap, res: Turn, reserved: int, completed: list[str], unfinished: list[str]) -> dict:
        st = self.st
        a = owned(s, self.agent_id, self.epoch)
        run = s.get(WkRun, a.run_id)
        tin, tout = self._charged(res, reserved) if reserved else (0, 0)
        if reserved:
            settle_tokens(s, run.id, reserved, tin, tout)
        if run.cancel_requested:
            self._release(a, tin, tout)
            return self._cancel_rows(s, run, a)
        text = proto.strip_thinking(res.text).strip() if res.error is None else ""
        if not text:
            parts = ["**Stopped gracefully.**"]
            if completed:
                parts.append("\n**Completed:**\n" + "\n".join(f"- {x}" for x in completed[:8]))
            else:
                last = self._last_text(s, a)
                if last:
                    parts.append("\n" + clip(last, 1500))
            if unfinished:
                parts.append("\n**Unfinished:**\n" + "\n".join(f"- {x}" for x in unfinished[:8]))
            text = "\n".join(parts)
        n = a.step_n
        s.add(WkStep(agent_id=a.id, n=n, kind="assistant", content_enc=enc(st, run.org_id, text),
                     reasoning_enc=enc(st, run.org_id, res.reasoning), tokens_in=tin, tokens_out=tout,
                     finish_reason="graceful_stop", model_id=(snap.info.id if snap.info else "")[:32], seconds=round(res.seconds, 3)))
        a.step_n = n + 1
        self._release(a, tin, tout)
        a.used_model_calls += 1 if res.text else 0
        now = clock()
        a.status, a.finished_at = "cancelled", now
        a.result_enc, a.result_summary = enc(st, run.org_id, text), clip(text, 590)
        self._emit_step_events(
            s, run, a, n=n, text=text, res=res, finish_reason="graceful_stop", tin=tin, tout=tout,
            model_id=(snap.info.id if snap.info else ""), tool_calls=[],
        )
        runs._ev(st, s, run, "agent_finished", {"agent": runs.agent_out(a), "reason": "graceful_stop"}, agent_id=a.id, task_id=a.task_id)
        return runs.finish_run(st, s, run, status="cancelled", result=text, error="Stopped gracefully.", lead=a)


def _activity_payload(tool: str, args: dict) -> dict | None:
    """Structured user-facing activity metadata corresponding to actual tool execution events."""
    p = str(args.get("path") or "").strip()
    cmd = str(args.get("command") or "").strip()
    q = str(args.get("q") or args.get("query") or "").strip()
    if tool in ("list_files", "search_files"):
        return {"category": "inspect", "label": f"Inspecting {p or 'workspace files'}"}
    if tool == "read_file":
        return {"category": "read_file", "label": f"Reading {p or 'workspace file'}", "path": p}
    if tool == "write_file":
        return {"category": "edit", "label": f"Writing {p or 'file'}", "path": p}
    if tool == "edit_file":
        return {"category": "edit", "label": f"Editing {p or 'file'}", "path": p}
    if tool == "delete_file":
        return {"category": "edit", "label": f"Deleting {p or 'file'}", "path": p}
    if tool in ("run_command", "run_python", "run_code"):
        low = cmd.lower()
        if any(k in low for k in ("pytest", "npm test", "pnpm test", "vitest", "playwright", "cargo test", "go test", "unittest")):
            return {"category": "test", "label": "Running automated tests"}
        if any(k in low for k in ("git status", "git log", "git diff", "gh ")):
            return {"category": "git", "label": "Inspecting repository and Git state"}
        if any(k in low for k in ("deploy", "systemctl", "/api/health", "curl ")):
            return {"category": "deploy", "label": "Checking deployment status"}
        return {"category": "exec", "label": "Running workspace script" if tool != "run_command" else "Running command in workspace"}
    if tool in ("web_search", "academic_search"):
        return {"category": "search", "label": f"Searching websites for \"{q[:60]}\"" if q else "Searching websites"}
    if tool in ("fetch_url", "read_pdf"):
        return {"category": "read_doc", "label": "Reading web document" if tool == "fetch_url" else "Reading PDF document"}
    if tool == "search_knowledge":
        return {"category": "library", "label": "Searching your library"}
    if tool in ("record_finding", "cross_reference"):
        return {"category": "compare", "label": "Comparing research findings"}
    if tool == "compile_report":
        return {"category": "report", "label": "Compiling structured report"}
    if tool in ("publish_artifact", "create_document", "create_spreadsheet", "create_presentation"):
        t = str(args.get("title") or "").strip()
        return {"category": "artifact", "label": f"Generating deliverable \"{t[:50]}\"" if t else "Generating deliverable"}
    if tool in ("generate_image", "generate_video"):
        return {"category": "media", "label": "Generating image" if tool == "generate_image" else "Generating video"}
    if tool in ("browser_open", "browser_goto", "browser_click", "browser_type", "browser_extract", "browser_screenshot"):
        return {"category": "browser", "label": "Inspecting page in browser"}
    if tool == "spawn_agent":
        t = str(args.get("title") or "").strip()
        return {"category": "delegate", "label": f"Starting subagent: {t[:60]}" if t else "Starting specialised subagent"}
    if tool == "plan_revise":
        return {"category": "plan", "label": "Structuring execution plan"}
    return None


def _usage_of(res: Turn) -> tuple[int, int]:
    """The usage a model call reported (prompt and reply tokens), estimated when the server reported none."""
    u = res.usage or {}
    tin = int(u.get("prompt_tokens") or 0)
    tout = int(u.get("completion_tokens") or 0) or est_tokens(res.text + res.reasoning) + 4 * len(res.calls)
    return tin, tout


def steps_kept(steps: int) -> int:
    """Model turns of an agent's limit kept back for its saving turns and its answer (0.22.9): at most SAVE_TURNS + 1,
    and at least one of a limit of two or more."""
    if steps < 2:
        return 0
    return max(1, min(SAVE_TURNS + 1, steps // 4))


def past_hard_end(run) -> bool:
    """True once the run has reached its hard end (the end of its last stage), counting no paused time."""
    p = finish_plan(run)
    return p is not None and run_clock(run) >= p["block_end"]


def wrap_allowance(cap: int) -> int:
    """Tokens kept back from normal turns so the wrap-up turn can still run when the budget is reached."""
    return int(min(4096, max(512, cap // 20)))
