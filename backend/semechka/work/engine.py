"""The Work supervisor: one per process, event-driven (investigation 04 sections 3.3, 3.4, 3.8, 3.9).

Each wake-up (a `kick` after any state change, or the safety tick) runs ONE short write transaction with no IO inside that:
reaps expired leases, finishes cancelled agents that have no runner, denies approvals that timed out, wakes waiting agents
whose condition holds (children finished, approvals decided), completes pauses and cancels, materializes plan tasks whose
dependencies are done, and claims queued agents within the concurrency gates (whole server, per person, per run). Each claimed
agent gets one `AgentRunner` coroutine on this loop; a parked agent (approval, children, input, pause) has no coroutine, no
thread and no model slot.

Durability: `boot_id` + `lease_epoch` fencing; one batched heartbeat on its own thread; boot reconcile re-queues agents a
previous process left running (crash_count, never attempt) and marks their unfinished tool calls interrupted (the runner then
replays them by effect class: rerun, re-attach by exec handle, or tell the model); graceful drain on shutdown marks running
agents interrupted in one transaction and leaves container jobs running for re-attach.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
import uuid

from sqlalchemy import func, select, update

from . import deps2, hostgc, runs
from .journal import (clock, closing, run_closing_at, AGENT_LIVE, AGENT_TERMINAL, CALL_TERMINAL, HEARTBEAT_S, LEAD_KEY, LEASE_S, RUN_TERMINAL,
                      RUN_TOOL_RESERVE, TASK_TERMINAL, Limits, MIN_SHARE, dec, enc, end_reserve, finish_plan, in_db, lead_end_reserve,
                      limits, read, run_clock, run_in, stage, write)
from .models import WkAgent, WkExecSession, WkInbox, WkRun, WkTask, WkToolCall

log = logging.getLogger("semechka.work")

ACTIVE_TICK_S = 2.0
NOT_STARTED = "Not started: the run was nearly out of time."
IDLE_TICK_S = 30.0
REAP_S = 30.0
CANCEL_GRACE_S = 5.0
MAX_CRASHES = 3
CLAIMABLE_RUN = ("running", "planned", "wrapping_up")
CAPACITY_S = 60.0                                   # how often the execution host is asked what it offers


class Supervisor:
    def __init__(self, st):
        self.st = st
        self.boot_id = uuid.uuid4().hex
        self.loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self.runners: dict = {}                       # agent_id -> AgentRunner (live coroutines of THIS process)
        self.draining = False
        self._tasks: list[asyncio.Task] = []
        self._bg_tasks: set[asyncio.Task] = set()
        self._last_reap = 0.0
        self._idle = False
        self._tool_sems: dict[str, asyncio.Semaphore] = {}
        self.stats = {"ticks": 0, "claimed": 0, "reaped": 0}
        self._capacity_at: dict[int, float] = {}

    # ---- lifecycle -------------------------------------------------------------------------------------------------------
    async def start(self, *, reconcile: bool = True) -> None:
        self.loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        if reconcile:
            handles = await in_db(write, self.st, self._reconcile)
            for h in handles:
                self.background(self.cancel_exec(h))
        self._tasks = [self.loop.create_task(self._pump(), name="work2-supervisor"),
                       self.loop.create_task(self._heartbeat(), name="work2-heartbeat")]
        hostgc.maybe_drain(self)        # host workspaces of removed Work data still waiting (work/hostgc.py)
        self.kick()

    async def stop(self, timeout: float = 20.0) -> None:
        """Graceful drain: running agents -> interrupted in ONE transaction (the next start resumes them at once), runner
        coroutines cancelled, detached container jobs left running for re-attach."""
        self.draining = True
        for t in self._tasks:
            t.cancel()
        try:
            await run_in("hb", write, self.st, self._drain_tx)
        except Exception:
            log.exception("work2: marking agents interrupted on shutdown failed")
        await self._cancel_runners(timeout)

    async def crash(self) -> None:
        """Tests only: stop like a killed process would (no drain write). The rows stay 'running' under this boot id."""
        self.draining = True
        for t in self._tasks:
            t.cancel()
        await self._cancel_runners(10.0)

    async def _cancel_runners(self, timeout: float) -> None:
        tasks = [r.task for r in list(self.runners.values()) if r.task is not None]
        for t in tasks:
            t.cancel()
        tasks += list(self._bg_tasks)
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)

    def kick(self) -> None:
        """Wake the supervisor. Safe from any thread and any event loop."""
        loop, ev = self.loop, self._wake
        if loop is None or ev is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass

    def background(self, coro) -> None:
        t = self.loop.create_task(coro)
        self._bg_tasks.add(t)
        t.add_done_callback(self._bg_tasks.discard)

    def tool_sem(self, run_id: str, n: int) -> asyncio.Semaphore:
        sem = self._tool_sems.get(run_id)
        if sem is None:
            sem = self._tool_sems[run_id] = asyncio.Semaphore(max(1, n))
        return sem

    # ---- in-process control (callable from any thread) -------------------------------------------------------------------
    def cancel_agents(self, ids, *, hard: bool = False) -> None:
        ids = list(ids or [])
        if ids and self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._cancel_local, ids, hard)

    def _cancel_local(self, ids, hard: bool = False) -> None:
        for aid in ids:
            r = self.runners.get(aid)
            if r is not None:
                r.request_cancel(hard=hard)
        self.kick()

    def graceful_agents(self, ids) -> None:
        ids = list(ids or [])
        if ids and self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._graceful_local, ids)

    def _graceful_local(self, ids) -> None:
        for aid in ids:
            r = self.runners.get(aid)
            if r is not None:
                r.request_graceful_stop()
        self.kick()

    def interrupt(self, agent_id: str | None) -> None:
        if agent_id and self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._interrupt_local, agent_id)

    def _interrupt_local(self, agent_id: str) -> None:
        r = self.runners.get(agent_id)
        if r is not None:
            r.interrupt()

    async def backend(self):
        be = await in_db(read, self.st, lambda s: deps2.exec_backend(self.st, s))
        await self._refresh_capacity(be)
        return be

    async def _refresh_capacity(self, be) -> None:
        """What the host offers (browser, search, network...) changes with its configuration: ask it at most once a minute,
        outside any transaction, so the tools offered match what is there."""
        if be is None or not callable(getattr(be, "capacity", None)) or not hasattr(be, "base"):   # the workhost client only
            return
        now = time.monotonic()
        if now - self._capacity_at.get(id(be), -1e9) < CAPACITY_S:
            return
        self._capacity_at[id(be)] = now
        try:
            await asyncio.wait_for(be.capacity(), 10.0)
        except Exception:  # noqa: BLE001 - unreachable now: keep the last known capabilities; the call itself will say why
            log.debug("work2: capacity check failed", exc_info=True)

    async def research(self):
        return await in_db(read, self.st, lambda s: deps2.research_client(self.st, s))

    async def cancel_exec(self, handle: str, *, run_id: str | None = None) -> None:
        """Kill a command through its exec handle '<backend>:<exec id>' (the workhost kills the process group)."""
        try:
            be = await self.backend()
            if be is None or not handle or ":" not in handle:
                return
            name, exec_id = handle.split(":", 1)
            if name != be.name:
                return
            await be.exec_cancel(exec_id)
        except Exception as e:
            log.warning("work2: cancelling command %s failed", handle, exc_info=True)
            if run_id:
                try:
                    await in_db(write, self.st, lambda s: runs.record_uncancellable(
                        self.st, s, run_id, "run_command", f"Exec handle {handle[:40]} could not be cancelled ({type(e).__name__})"))
                except Exception:
                    pass

    async def after_run(self, effects: dict) -> None:
        """Side effects of a finished run: stop leftover agents and commands, schedule memory proposals (best effort)."""
        if effects.get("cancel_live"):
            self._cancel_local(effects["cancel_live"])
        for h in effects.get("exec") or []:
            await self.cancel_exec(h)
        run_id = effects.get("closed_run")
        if run_id:
            self._tool_sems.pop(run_id, None)
            mem = deps2.memory(self.st)
            fn = getattr(mem, "propose_after_run", None) if mem is not None else None
            if fn is not None:
                try:
                    kw = {}
                    if "client" in inspect.signature(fn).parameters:   # the real module: the same model client as the agents
                        kw["client"] = deps2.model_client(self.st)
                    await fn(self.st, run_id, **kw)
                except Exception:
                    log.warning("work2: memory proposals after run %s failed", run_id, exc_info=True)
        self.kick()

    # ---- the pump ----------------------------------------------------------------------------------------------------------
    async def _pump(self) -> None:
        while not self.draining:
            try:
                await asyncio.wait_for(self._wake.wait(), IDLE_TICK_S if self._idle else ACTIVE_TICK_S)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            if self.draining:
                return
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("work2 supervisor tick failed")

    async def tick(self) -> None:
        self.stats["ticks"] += 1
        now = clock()
        hostgc.maybe_drain(self)
        active = await in_db(read, self.st, _anything_to_do)
        self._idle = not active and not self.runners
        if self._idle:
            return
        reap = now - self._last_reap >= REAP_S
        if reap:
            self._last_reap = now
        await warm_models(self.st)          # network first, then the write transaction (which may choose models)
        live = set(self.runners)
        out = await in_db(write, self.st, lambda s: self._tick_tx(s, now, live, reap))
        for aid, epoch in out["start"]:
            self._spawn(aid, epoch)
        if out["cancel_live"]:
            self._cancel_local(out["cancel_live"])
        for h in out["exec"]:
            self.background(self.cancel_exec(h))
        if out["close"]:
            self.background(self._close_sessions(out["close"]))
        for fx in out["effects"]:
            self.background(self.after_run(fx))

    def _spawn(self, agent_id: str, epoch: int) -> None:
        from .runner import AgentRunner
        if agent_id in self.runners:
            return
        r = AgentRunner(self, agent_id, epoch)
        self.runners[agent_id] = r
        r.task = self.loop.create_task(r.run(), name=f"work2-agent-{agent_id}")

        def done(_t, r=r, aid=agent_id):
            if self.runners.get(aid) is r:
                del self.runners[aid]
            self.kick()
        r.task.add_done_callback(done)
        self.stats["claimed"] += 1

    async def _close_sessions(self, rows: list[tuple[str, str]]) -> None:
        be = await self.backend()
        if be is None:
            return
        for backend_name, remote_id in rows:
            if backend_name != be.name or not remote_id:
                continue
            try:
                await be.close_session(remote_id)
            except Exception:
                log.warning("work2: closing exec session %s failed", remote_id, exc_info=True)

    # ---- heartbeat (own thread; a saturated pool can never expire our leases) ---------------------------------------------
    async def _heartbeat(self) -> None:
        while not self.draining:
            await asyncio.sleep(HEARTBEAT_S)
            if not self.runners:
                continue
            try:
                await run_in("hb", write, self.st, self._beat)
            except Exception:
                log.warning("work2 heartbeat failed", exc_info=True)

    def _beat(self, s) -> None:
        until = clock() + LEASE_S
        s.execute(update(WkAgent).where(WkAgent.lease_owner == self.boot_id, WkAgent.status.in_(AGENT_LIVE))
                  .values(lease_until=until).execution_options(synchronize_session=False))
        s.execute(update(WkRun).where(WkRun.boot_id == self.boot_id, WkRun.status.not_in(RUN_TERMINAL))
                  .values(lease_until=until).execution_options(synchronize_session=False))

    # ---- boot reconcile and drain ------------------------------------------------------------------------------------------
    def _requeue(self, s, run: WkRun, a: WkAgent, *, crashed: bool, reason: str, handles: list[str]) -> dict:
        st = self.st
        if a.status == "cancelling" or run.cancel_requested or a.cancel_requested:
            runs._cancel_calls(st, s, run, a, handles)
            a.status, a.finished_at, a.error, a.lease_owner = "cancelled", clock(), "Cancelled.", ""
            runs._ev(st, s, run, "agent_finished", {"agent": runs.agent_out(a), "reason": "cancelled"}, agent_id=a.id, task_id=a.task_id)
            t = s.get(WkTask, a.task_id) if a.task_id else None
            if t is not None and t.status not in ("succeeded", "failed", "cancelled", "skipped", "blocked"):
                t.status, t.finished_at = "cancelled", clock()
            return {}
        for tc in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id, WkToolCall.status == "running",
                                                     WkToolCall.exec_backend != "wait")).scalars():
            tc.status = "interrupted"
        if crashed:
            a.crash_count += 1
        a.lease_owner, a.lease_until = "", 0.0
        if a.crash_count >= MAX_CRASHES:
            return runs.fail_agent(st, s, run, a, error="The service stopped repeatedly while this agent was working.")
        a.status = "paused" if run.pause_requested else "queued"
        runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a), "reason": reason}, agent_id=a.id, task_id=a.task_id)
        return {}

    def _reconcile(self, s) -> list[str]:
        st, handles, touched = self.st, [], set()
        rows = list(s.execute(select(WkAgent).where(WkAgent.status.in_(("running", "cancelling", "interrupted")))).scalars())
        for a in rows:
            if a.status in AGENT_LIVE and a.lease_owner == self.boot_id:
                continue
            run = s.get(WkRun, a.run_id)
            if run is None or run.status in RUN_TERMINAL:
                a.status, a.finished_at = "cancelled", clock()
                continue
            self._requeue(s, run, a, crashed=a.status == "running", reason="restart", handles=handles)
            touched.add(run.id)
        for rid in touched:
            run = s.get(WkRun, rid)
            runs._ev(st, s, run, "notice", {"kind": "service_restarted",
                                            "text": "The service restarted; the work continues where it stopped."})
        for run in s.execute(select(WkRun).where(WkRun.status == "cancelling")).scalars():
            left = s.execute(select(func.count()).select_from(WkAgent).where(
                WkAgent.run_id == run.id, WkAgent.status.not_in(AGENT_TERMINAL))).scalar_one()
            if not left:
                runs.finish_run(st, s, run, status="cancelled", error="Cancelled.")
        return handles

    def _drain_tx(self, s) -> None:
        st = self.st
        for a in s.execute(select(WkAgent).where(WkAgent.lease_owner == self.boot_id, WkAgent.status == "running")).scalars():
            run = s.get(WkRun, a.run_id)
            for tc in s.execute(select(WkToolCall).where(WkToolCall.agent_id == a.id, WkToolCall.status == "running",
                                                         WkToolCall.exec_backend != "wait")).scalars():
                tc.status = "interrupted"
            a.status, a.lease_owner, a.lease_until, a.lease_epoch = "interrupted", "", 0.0, a.lease_epoch + 1
            if run is not None:
                runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a), "reason": "shutdown",
                                                      "text": "The service is restarting; this agent continues afterwards."},
                         agent_id=a.id, task_id=a.task_id)

    # ---- one tick ------------------------------------------------------------------------------------------------------------
    def _tick_tx(self, s, now: float, live: set[str], reap: bool) -> dict:
        st = self.st
        L = limits(st, s)
        out: dict = {"start": [], "cancel_live": [], "exec": [], "close": [], "effects": []}
        for x in s.execute(select(WkExecSession).join(WkRun, WkRun.id == WkExecSession.run_id)
                           .where(WkExecSession.state == "open", WkRun.status.in_(RUN_TERMINAL))).scalars():
            x.state = "closed"
            out["close"].append((x.backend, x.remote_id))
        active = {r.id: r for r in s.execute(select(WkRun).where(WkRun.status.not_in(RUN_TERMINAL))).scalars()}
        if not active:
            return out
        agents = list(s.execute(select(WkAgent).where(WkAgent.run_id.in_(list(active)),
                                                      WkAgent.status.not_in(AGENT_TERMINAL))).scalars())
        # 0. finishing stages (0.22.9): closing by tool calls, a helper stopped at its stage end, the lead stopped at the run's end,
        #    helpers that can no longer start end at once (their parents are woken by step 4 of this same check)
        self._stage_tx(s, now, active, agents, out)
        # 1. expired leases whose runner is gone (a wedged or vanished owner)
        if reap:
            for a in agents:
                if a.status in AGENT_LIVE and a.lease_until < now and a.id not in live:
                    self.stats["reaped"] += 1
                    fx = self._requeue(s, active[a.run_id], a, crashed=True, reason="lease_expired", handles=out["exec"])
                    if fx:
                        out["effects"].append(fx)
        # 2. agents that were asked to stop and have no runner in this process, whatever state they are in: one that was
        #    queued or parked after the stop is never claimed, so without this its run stays in 'cancelling'
        for a in agents:
            if a.id not in live and a.status not in AGENT_TERMINAL and (
                    a.status == "cancelling" or a.cancel_requested or active[a.run_id].cancel_requested):
                self._requeue(s, active[a.run_id], a, crashed=False, reason="cancelled", handles=out["exec"])
        # 3. approvals nobody answered
        cutoff = now - L.approval_timeout_s
        for tc in s.execute(select(WkToolCall).where(WkToolCall.run_id.in_(list(active)), WkToolCall.status == "awaiting_approval",
                                                     WkToolCall.created_at < cutoff)).scalars():
            run = active[tc.run_id]
            tc.status, tc.decided_by, tc.decided_at, tc.finished_at = "denied", "timeout", now, now
            tc.result_summary = "No decision in time"
            tc.result_enc = enc(st, run.org_id, f"Nobody approved this action within {L.approval_timeout_s // 60} minutes, so it "
                                                "did not run. Continue without it or explain what you need.")
            runs._ev(st, s, run, "approval_resolved", {"tool_call_id": tc.id, "tool": tc.tool, "decision": "deny", "by": "timeout",
                                                       "decided_by": "timeout"}, agent_id=tc.agent_id)
        # 4. wake parked agents whose condition holds
        for a in agents:
            run = active[a.run_id]
            if a.status == "waiting_approval":
                runs.wake_if_decided(st, s, run, a)
            elif a.status == "waiting_children":
                frozen = bool(run.pause_requested or run.status == "paused")
                met, rows, timed_out = runs.wait_state(s, a.waiting_on or {}, frozen=frozen)
                # 0.22.10: a waiting helper wakes when its own finishing stage starts and can save, also when closing moved the
                # stage after the wait began (step 0 has already ended the deeper helpers, so their results are in)
                if not met and not frozen and a.parent_agent_id is not None and runs.in_stage(run, a, run_clock(run, now)):
                    met = timed_out = True
                if met or run.cancel_requested:
                    self._deliver_wait(s, run, a, rows, timed_out)
                elif _urgent_inbox(s, run, a):   # an interrupt / redirect does not wait for the children
                    self._deliver_wait(s, run, a, rows, False, interrupted=True)
            elif a.status == "waiting_input":
                has = s.execute(select(func.count()).select_from(WkInbox).where(
                    WkInbox.run_id == run.id, WkInbox.status == "pending", WkInbox.kind != "queue")).scalar_one()
                if has:
                    a.status, a.waiting_on = "queued", {}
            elif a.status == "queued" and run.pause_requested:
                a.status = "paused"
                runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
        # 5. pauses that are complete, cancels with nothing left, leads that ended without closing the run
        for run in active.values():
            mine = [a for a in agents if a.run_id == run.id]
            if run.pause_requested and run.status in ("running", "wrapping_up", "planned") and not any(a.status in AGENT_LIVE for a in mine):
                run.status = "paused"
                runs.mark_paused(run, now)
                runs._ev(st, s, run, "run_status", {"status": "paused"})
            if run.status == "cancelling" and not any(a.status not in AGENT_TERMINAL for a in mine):
                out["effects"].append(runs.finish_run(st, s, run, status="cancelled", error="Cancelled."))
            elif run.status not in ("cancelling",) and not any(a.parent_agent_id is None for a in mine):
                lead = runs.lead_of(s, run.id)
                if lead is not None and lead.status in AGENT_TERMINAL:   # safety net: the lead's own transaction closes the run
                    out["effects"].append(runs.finish_run(
                        st, s, run, status={"succeeded": None, "failed": "failed", "cancelled": "cancelled"}[lead.status],
                        error=lead.error, lead=lead, result=dec(st, run.org_id, lead.result_enc) if lead.status == "succeeded" else ""))
        # 6. plan tasks whose dependencies are done, task retries that are due
        principals: dict[str, object] = {}
        for run in active.values():
            if run.status not in ("running", "wrapping_up") or run.pause_requested or run.cancel_requested:
                continue
            pending = list(s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key != LEAD_KEY,
                                                          WkTask.status.in_(("pending", "retry_wait")))).scalars())
            if not pending:
                continue
            if run.user_id not in principals:
                principals[run.user_id] = runs.principal_of(s, run.user_id)[1]
            for t in pending:
                a = runs.materialize(st, s, run, t, principal=principals[run.user_id], L=L)
                if a is not None:
                    agents.append(a)
        # 7. claim queued agents within the gates
        #    (not one whose last runner is still ending: _spawn would not start another, and the heartbeat would keep the
        #    lease of an agent that does nothing; its end wakes the pump, and it is claimed then)
        out["start"] = self._claim(s, now, L, active, [a for a in agents if a.id not in live])
        return out

    def _tool_closing(self, s, run: WkRun, b: dict, now: float) -> None:
        """Closing by tool calls (R2): the run's used calls reached run_closing_at (journal: the same rule as the runner's)."""
        tcap = int(b.get("tool_calls") or 0)
        if tcap and run.used_tool_calls >= run_closing_at(tcap):
            b.update(closing_at=run_clock(run, now), closing_reason="tool calls")
            run.budget = b
            runs._ev(self.st, s, run, "budget", {"closing": "tool calls"})

    def _stage_tx(self, s, now: float, active: dict, agents: list, out: dict) -> None:
        """0.22.9: the finishing stages of every run (see journal.finish_plan)."""
        st = self.st
        for run in active.values():
            if not run.started_at or not (run.budget or {}).get("wall_s"):
                continue
            if run.status in RUN_TERMINAL or run.status == "cancelling":
                continue
            b = dict(run.budget or {})
            if b.get("closing_at") is None:
                self._tool_closing(s, run, b, now)
            mine = [a for a in agents if a.run_id == run.id]
            if b.get("closing_at") is None:
                self._token_closing(s, run, b, mine, now)
            plan = finish_plan(run)
            if plan is None:
                continue
            e = run_clock(run, now)
            for a in mine:
                if a.status in AGENT_TERMINAL:
                    continue
                if a.parent_agent_id is None:
                    if e >= plan["block_end"]:
                        got = runs.stop_unfinished(st, s, run, a, "the run's time limit")
                        self._merge_stop(out, got)
                    continue
                sg = stage(run, a.depth)
                if sg is None:
                    continue
                if e >= sg[1]:
                    got = runs.stop_unfinished(st, s, run, a, "this stage's time limit")
                    self._merge_stop(out, got)
                elif a.started_at is None and e >= sg[0]:
                    self._not_started(s, run, a)
                elif a.started_at is None and closing(run):        # 0.22.9 (A1): closing starts no new helper
                    self._not_started(s, run, a)
            for t in s.execute(select(WkTask).where(WkTask.run_id == run.id, WkTask.key != LEAD_KEY,
                                                    WkTask.status.in_(("pending", "retry_wait", "ready")))).scalars():
                sg = stage(run, t.depth)
                if (sg is not None and e >= sg[0] or closing(run)) and not any(a.task_id == t.id and a.started_at for a in mine):
                    t.status, t.finished_at = "blocked", now      # 0.22.9: a task the server could not start is blocked
                    t.last_error = NOT_STARTED
                    runs._ev(st, s, run, "task_status", {"task": runs.task_out(st, t, run.org_id)}, task_id=t.id)

    def _token_closing(self, s, run: WkRun, b: dict, mine: list, now: float) -> None:
        """Closing by tokens (0.22.9): settled use leaves too little for useful work, or no live agent can start another normal
        turn while no model call is running. A reservation that is still in flight never starts it."""
        cap = int(b.get("tokens") or 0)
        if not cap:
            return
        in_flight = sum(int((a.budget or {}).get("res") or 0) for a in mine)
        settled = int(run.used_tokens_in or 0) + int(run.used_tokens_out or 0) - in_flight
        left = cap - settled
        # the room a run needs for normal work: the lead's end reserve, plus a helper's share only when it has helpers (A1 fix:
        # a lead-only run of under ~66 000 tokens was "starved" at its first turn by the share it never needed)
        has_helpers = any(a.parent_agent_id is not None for a in mine)
        starved = left < lead_end_reserve(cap) + (MIN_SHARE if has_helpers else 0)
        if not starved and in_flight == 0:
            live = [a for a in mine if a.status not in AGENT_TERMINAL]
            starved = bool(live) and all(self._no_turn_room(s, run, a, cap) for a in live)
        if starved:
            b.update(closing_at=run_clock(run, now), closing_reason="tokens")
            run.budget = b
            runs._ev(self.st, s, run, "budget", {"closing": "tokens"})

    @staticmethod
    def _no_turn_room(s, run: WkRun, a: WkAgent, cap: int) -> bool:
        used = int(a.used_tokens_in or 0) + int(a.used_tokens_out or 0)
        held = runs.children_commitment(s, run, a.id)
        if a.parent_agent_id is None:
            # a small run never has MIN_SHARE // 3 to spare, so its mark is a tenth of its own limit (at 25 000 tokens the fixed
            # mark closed the run before its first turn); the runner still refuses any turn that does not fit
            return cap - used - held - lead_end_reserve(cap) < min(MIN_SHARE // 3, cap // 10)
        share = int((a.budget or {}).get("tokens") or 0)
        return share - used - held - end_reserve(share) < MIN_SHARE // 3

    def _not_started(self, s, run: WkRun, a: WkAgent) -> None:
        if a.status not in ("queued", "paused"):
            return
        a.status, a.finished_at, a.error = "cancelled", clock(), NOT_STARTED
        t = s.get(WkTask, a.task_id) if a.task_id else None
        if t is not None and t.status not in TASK_TERMINAL:
            t.status, t.finished_at, t.last_error = "blocked", clock(), NOT_STARTED      # 0.22.9: could not start: blocked
        runs._ev(self.st, s, run, "agent_finished", {"agent": runs.agent_out(a), "reason": NOT_STARTED}, agent_id=a.id,
                 task_id=a.task_id)

    @staticmethod
    def _merge_stop(out: dict, got: dict) -> None:
        out["cancel_live"] += got.get("cancel_live", [])
        out["exec"] += got.get("exec", [])
        rest = {k: v for k, v in got.items() if k not in ("cancel_live", "exec")}
        if rest:
            out["effects"].append(rest)

    def _deliver_wait(self, s, run: WkRun, a: WkAgent, rows, timed_out: bool, interrupted: bool = False) -> None:
        st = self.st
        if (a.waiting_on or {}).get("held"):
            # the lead's held answer: its helpers have finished (or stopped); it gets one more turn with their results (0.22.9)
            runs.add_inbox(st, s, run, text="The helpers you were waiting for have finished or stopped at their time limit. "
                                            "Update your answer with their results if they change it, then give the final "
                                            "answer.\n\n" + runs.fan_in(st, run, rows, timed_out), sender="system", kind="message",
                           target_agent_id=a.id)
            a.status, a.waiting_on = "queued", {}
            runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)
            return
        tc = s.get(WkToolCall, (a.waiting_on or {}).get("call") or "")
        if tc is None and (a.waiting_on or {}).get("closing"):
            why = str((a.waiting_on or {}).get("closing"))
            says = {"tokens": "the run's token limit is nearly used up", "tool calls": "the run's tool-call limit is nearly used up",
                    "time": "the time for this part is nearly used up"}.get(why, f"your budget is used up ({why})")
            runs.add_inbox(st, s, run, text=f"Your helpers have finished or stopped, and {says}. Give your answer now from "
                                            "their results.\n\n" + runs.fan_in(st, run, rows, timed_out),
                           sender="system", kind="message", target_agent_id=a.id)
        if tc is not None and tc.status not in CALL_TERMINAL:
            text = runs.fan_in(st, run, rows, timed_out)
            if interrupted:
                text += ("\n\n(The wait was interrupted by a new message from the person; unfinished agents keep running. "
                         "Call wait_for again when you want their results.)")
            now = clock()
            tc.status, tc.finished_at, tc.result_enc = "succeeded", now, enc(st, run.org_id, text)
            tc.seconds = round(now - (tc.started_at or now), 3)
            tc.result_summary = (f"{sum(1 for t, _ in rows if t.status in ('succeeded',))} of {len(rows)} finished"
                                 + (" (timed out)" if timed_out else ""))
            runs._ev(st, s, run, "tool_result", {"tool_call_id": tc.id, "tool": tc.tool, "status": tc.status,
                                                 "summary": tc.result_summary, "seconds": tc.seconds}, agent_id=a.id, task_id=a.task_id)
        a.status, a.waiting_on = ("paused" if run.pause_requested else "queued"), {}
        runs._ev(st, s, run, "agent_status", {"agent": runs.agent_out(a)}, agent_id=a.id, task_id=a.task_id)

    def _claim(self, s, now: float, L: Limits, active: dict, agents: list) -> list[tuple[str, int]]:
        live_rows = s.execute(select(WkAgent.run_id, WkRun.user_id).join(WkRun, WkRun.id == WkAgent.run_id)
                              .where(WkAgent.status.in_(AGENT_LIVE))).all()
        total = len(live_rows)
        per_user: dict[str, int] = {}
        per_run: dict[str, int] = {}
        for rid, uid_ in live_rows:
            per_user[uid_] = per_user.get(uid_, 0) + 1
            per_run[rid] = per_run.get(rid, 0) + 1
        cands = [a for a in agents if a.status == "queued" and float((a.waiting_on or {}).get("until") or 0) <= now]
        def order(a):
            # R1: agents that already started come first, the one whose stage ends soonest first (a helper that only needs to
            # save is not kept out by agents whose stage ends later); then the old fairness rule (per user, then age)
            run = active[a.run_id]
            own = stage(run, a.depth) if a.started_at is not None else None
            return (0 if a.started_at is not None else 1, own[1] if own is not None else float("inf"),
                    per_user.get(run.user_id, 0), a.created_at)
        cands.sort(key=order)
        started = []
        for a in cands:
            run = active[a.run_id]
            if total >= L.max_running_agents:
                break
            if run.status not in CLAIMABLE_RUN or run.pause_requested or run.cancel_requested:
                continue
            # R1: a helper that has NEVER started cannot start while its run is closing (it would only write a wrap-up).
            # A helper that has started (after an approval, its children, a restart or its own retry-less requeue) is claimed
            # again until the end of its own stage: its runner then does normal work before its stage, saving after it.
            if a.parent_agent_id is not None and a.started_at is None and closing(run):
                continue
            if a.parent_agent_id is not None and a.started_at is not None:
                own = stage(run, a.depth)
                if own is not None and run_clock(run, now) >= own[1]:
                    continue                              # its own stage has ended: it is finished there
            # 0.22.9: a helper that has not started by the time its run is closing would only write its wrap-up (no work):
            # it stays queued and ends with the run. Agents that already started may still save and report.
            sg = stage(run, a.depth) if a.started_at is None else None
            if sg is not None and run_clock(run, now) >= sg[0]:
                continue
            if per_user.get(run.user_id, 0) >= L.per_user or per_run.get(run.id, 0) >= max(1, run.max_parallel_agents):
                continue
            first = a.started_at is None
            n = s.execute(update(WkAgent).where(WkAgent.id == a.id, WkAgent.status == "queued").values(
                status="running", lease_owner=self.boot_id, lease_until=now + LEASE_S, lease_epoch=WkAgent.lease_epoch + 1,
                started_at=func.coalesce(WkAgent.started_at, now)).execution_options(synchronize_session=False)).rowcount
            if n != 1:
                continue
            s.refresh(a)
            run.boot_id, run.lease_until = self.boot_id, now + LEASE_S
            t = s.get(WkTask, a.task_id) if a.task_id else None
            if t is not None and t.status in ("ready", "pending", "retry_wait"):
                t.status, t.started_at = "running", t.started_at or now
                runs._ev(self.st, s, run, "task_status", {"task": runs.task_out(self.st, t, run.org_id)}, task_id=t.id)
            runs._ev(self.st, s, run, "agent_started" if first else "agent_status", {"agent": runs.agent_out(a)},
                     agent_id=a.id, task_id=a.task_id)
            total += 1
            per_user[run.user_id] = per_user.get(run.user_id, 0) + 1
            per_run[run.id] = per_run.get(run.id, 0) + 1
            started.append((a.id, a.lease_epoch))
        return started


def _urgent_inbox(s, run: WkRun, a: WkAgent) -> bool:
    for r in s.execute(select(WkInbox).where(WkInbox.run_id == run.id, WkInbox.status == "pending",
                                             WkInbox.kind.in_(("interrupt", "redirect")))).scalars():
        if r.target_agent_id == a.id or (r.target_agent_id is None and a.parent_agent_id is None):
            return True
    return False


def _anything_to_do(s) -> bool:
    if s.execute(select(WkRun.id).where(WkRun.status.not_in(RUN_TERMINAL)).limit(1)).first():
        return True
    return bool(s.execute(select(WkExecSession.id).join(WkRun, WkRun.id == WkExecSession.run_id)
                          .where(WkExecSession.state == "open", WkRun.status.in_(RUN_TERMINAL)).limit(1)).first())


# ---- module API --------------------------------------------------------------------------------------------------------------
def get(st) -> Supervisor | None:
    return st.__dict__.get("work2_supervisor")


async def start(st) -> Supervisor:
    sup = Supervisor(st)
    st.__dict__["work2_supervisor"] = sup
    await sup.start()
    return sup


async def stop(st) -> None:
    sup = get(st)
    if sup is not None:
        await sup.stop()
        if st.__dict__.get("work2_supervisor") is sup:
            del st.__dict__["work2_supervisor"]


def kick(st) -> None:
    sup = get(st)
    if sup is not None:
        sup.kick()


def cancel_agents(st, ids) -> None:
    sup = get(st)
    if sup is not None:
        sup.cancel_agents(ids)


def interrupt(st, agent_id: str | None) -> None:
    sup = get(st)
    if sup is not None:
        sup.interrupt(agent_id)


def after_api_cancel(st, out: dict) -> None:
    """After a cancel committed: stop live runners, kill their commands, and close containers immediately on hard stop."""
    sup = get(st)
    if sup is None:
        return
    hard = bool(out.get("hard"))
    rid = out.get("run_id")
    if out.get("live"):
        sup.cancel_agents(out["live"], hard=hard)
    if out.get("graceful"):
        sup.graceful_agents(out["graceful"])
    if sup.loop is not None and not sup.loop.is_closed():
        for h in out.get("exec") or []:
            asyncio.run_coroutine_threadsafe(sup.cancel_exec(h, run_id=rid), sup.loop)
        if out.get("close_sessions"):
            asyncio.run_coroutine_threadsafe(sup._close_sessions(out["close_sessions"]), sup.loop)
    sup.kick()


# ---- exec sessions: one per (run, workspace, network), opened lazily, closed when the run ends ------------------------------
_sess_locks: dict[tuple, asyncio.Lock] = {}
_sess_guard = threading.Lock()


def _lock_for(key: tuple) -> asyncio.Lock:
    k = (id(asyncio.get_running_loop()),) + key
    with _sess_guard:
        lk = _sess_locks.get(k)
        if lk is None:
            if len(_sess_locks) > 2048:
                _sess_locks.clear()
            lk = _sess_locks[k] = asyncio.Lock()
        return lk


async def warm_models(st) -> None:
    """Refresh the model runtime-state cache, outside any transaction, when it is older than its TTL. The write transactions
    that choose a model (materialize, spawn, fallback, follow-up runs) then read only the cache (modelcaps.residency never
    calls the network inside a write transaction)."""
    mc = deps2.modelcaps(st)
    fn = getattr(mc, "refresh_residency", None)
    if fn is None:
        return
    try:
        await asyncio.wait_for(fn(st, max_age=getattr(mc, "RESIDENCY_TTL", 5.0)), 8.0)
    except Exception:  # noqa: BLE001 - a stale state only changes which model is preferred
        log.debug("work2: refreshing model residency failed", exc_info=True)


async def exec_session(st, be, *, run_id: str | None, agent_id: str | None, project_id: str | None, workspace_id: str,
                       network: bool, labels: dict, L: Limits, fresh: bool = False) -> str:
    """The remote session id for (run, workspace, network); run_id None = the person's own terminal for that workspace.
    kind 'work' (no network) or 'work_net' (egress). fresh=True marks the stored one lost and opens a new one."""
    kind = "work_net" if network else "work"
    async with _lock_for((run_id or "", workspace_id, kind)):
        def find(s):
            q = select(WkExecSession).where(WkExecSession.workspace_id == workspace_id, WkExecSession.kind == kind,
                                            WkExecSession.backend == be.name, WkExecSession.state == "open")
            q = q.where(WkExecSession.run_id == run_id) if run_id else q.where(WkExecSession.run_id.is_(None))
            row = s.execute(q.order_by(WkExecSession.created_at.desc()).limit(1)).scalar_one_or_none()
            if row is not None and fresh:
                row.state = "lost"
                return None
            if row is not None:
                row.last_used_at = clock()
                return row.remote_id
            return None
        rid = await in_db(write, st, find)
        if rid:
            return rid
        await be.ensure_workspace(workspace_id)
        rid = await be.open_session(workspace_id, template="work", network="egress" if network else "none", mem_mb=L.exec_mem_mb,
                                    cpus=L.exec_cpus, ttl_s=L.exec_ttl_s, labels=labels)
        await in_db(write, st, lambda s: s.add(WkExecSession(run_id=run_id, agent_id=agent_id, workspace_id=workspace_id,
                                                             backend=be.name, remote_id=rid, kind=kind, state="open")))
        return rid

