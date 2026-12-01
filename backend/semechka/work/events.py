"""Work run events (PLAN.md 5.1, investigation 04 section 3.12).

Durable events: one wk_events row per state change, inserted in the SAME transaction as the change (`add`), payload encrypted
with the org key; the row id is the SSE id (global autoincrement, strictly increasing per run). After that transaction commits
the session publishes the run to the in-process `EventHub`, which wakes the SSE streams of that run (no polling, except a 10 s
safety poll in case a wake-up is missed).

Ephemeral deltas (model text, reasoning, command stdout) are never stored: `EventHub.delta` coalesces them per agent to at most
10 frames per second and delivers them only to streams that focus that agent (`?focus=<agent_id>`). The `step` / `tool_result`
event that follows carries the complete text, so a client that missed deltas repairs itself from the durable stream.

Backpressure: each stream keeps at most MAX_FRAMES undelivered deltas and drops the oldest first; after RESYNC_DROPS dropped
deltas it sends `event: resync` and ends, and the client reloads (transcript + since=<last id>).
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from typing import AsyncIterator, Awaitable, Callable

from sqlalchemy import event as sa_event, select, update

from .journal import RUN_TERMINAL, dec, enc
from .models import WkEvent, WkRun

log = logging.getLogger("semechka.work")

DELTA_INTERVAL_S = 0.1      # <= 10 frames per second per agent
SAFETY_POLL_S = 10.0
PING_S = 15.0
BATCH = 500
MAX_FRAMES = 500
RESYNC_DROPS = 2000
CACHE_TTL_S = 0.5

# Durable event types (PLAN.md 5.1). 'delta' is ephemeral and never in this set.
TYPES = frozenset({
    "run_status", "plan_updated", "task_status", "agent_started", "agent_status", "agent_finished", "step", "tool_call",
    "tool_result", "approval_request", "approval_resolved", "inbox_delivered", "budget", "source_added", "artifact_added",
    "browser_update", "notice", "message", "activity", "workspace_changed", "answer_section",
})


# ---- durable events ------------------------------------------------------------------------------------------------------
def add(st, s, *, run_id: str, org_id: str, type: str, payload: dict | None = None, agent_id: str | None = None,
        task_id: str | None = None) -> int:
    """Insert one durable event in the caller's transaction; the run's streams are woken after that transaction commits."""
    ts = time.time()
    body = {"type": type, "run_id": run_id, "agent_id": agent_id, "task_id": task_id, "ts": ts, **(payload or {})}
    ev = WkEvent(run_id=run_id, agent_id=agent_id, task_id=task_id, type=type,
                 payload_enc=enc(st, org_id, json.dumps(body, separators=(",", ":"), default=str)), created_at=ts)
    s.add(ev)
    s.flush()
    s.execute(update(WkRun).where(WkRun.id == run_id, WkRun.last_event_id < ev.id).values(last_event_id=ev.id)
              .execution_options(synchronize_session=False))
    _publish_after_commit(st, s, run_id)
    return ev.id


def _publish_after_commit(st, s, run_id: str) -> None:
    s.info.setdefault("wk_publish", set()).add(run_id)
    _listen(st, s)


def on_commit(st, s, fn) -> None:
    """Run fn() once after this session's next commit, never on rollback: wake the supervisor only when what it should act
    on is visible to it (a kick before the commit can find nothing and let it sleep)."""
    s.info.setdefault("wk_after", []).append(fn)
    _listen(st, s)


def _listen(st, s) -> None:
    if s.info.get("wk_listening"):
        return
    s.info["wk_listening"] = True
    h = hub(st)

    def committed(sess):
        for rid in sess.info.pop("wk_publish", set()):
            h.publish(rid)
        for fn in sess.info.pop("wk_after", []):
            try:
                fn()
            except Exception:
                log.exception("work2: after-commit hook failed")

    def rolled_back(sess, _tx=None):
        sess.info.pop("wk_publish", None)
        sess.info.pop("wk_after", None)

    sa_event.listen(s, "after_commit", committed)
    sa_event.listen(s, "after_soft_rollback", rolled_back)


def _row(st, org_id: str, e: WkEvent) -> dict:
    try:
        body = json.loads(dec(st, org_id, e.payload_enc) or "{}")
    except ValueError:
        body = {}
    body.setdefault("type", e.type)
    body.setdefault("run_id", e.run_id)
    body.setdefault("agent_id", e.agent_id)
    body.setdefault("task_id", e.task_id)
    body.setdefault("ts", e.created_at)
    body["id"] = e.id
    return body


def since(st, s, run_id: str, org_id: str, after: int, limit: int = BATCH) -> list[dict]:
    rows = s.execute(select(WkEvent).where(WkEvent.run_id == run_id, WkEvent.id > after).order_by(WkEvent.id).limit(limit)).scalars()
    return [_row(st, org_id, e) for e in rows]


def frame(ev: dict) -> str:
    data = json.dumps(ev, separators=(",", ":"), default=str)
    if ev.get("type") == "delta" or "id" not in ev:
        return f"event: {ev.get('type', 'delta')}\ndata: {data}\n\n"
    return f"id: {ev['id']}\nevent: {ev['type']}\ndata: {data}\n\n"


# ---- in-process hub ------------------------------------------------------------------------------------------------------
ALL = "*"                    # focus: the deltas of every agent of the run
LIVE_PARTS = ("reasoning", "text", "args")


def units(text: str) -> int:
    """Length in UTF-16 code units: offsets are applied to the browser's strings, where an emoji counts as two."""
    return len(text) if text.isascii() else len(text) + sum(1 for c in text if c > "\uffff")


class Live:
    """What one agent's current model call has produced so far (in memory, for this call only; the saved step replaces it).
    A page opened in the middle of a thought gets it from the first word, whether or not anyone was watching before."""
    __slots__ = ("parts", "size", "tool", "index", "status")

    def __init__(self):
        self.parts: dict[str, list[str]] = {k: [] for k in LIVE_PARTS}
        self.size: dict[str, int] = dict.fromkeys(LIVE_PARTS, 0)
        self.tool, self.index, self.status = "", -1, ""

    def add(self, kind: str, text: str) -> int:
        """Append to a part; returns the offset the text starts at."""
        at = self.size[kind]
        if text:
            self.parts[kind].append(text)
            self.size[kind] = at + units(text)
        self.status = ""
        return at

    def tail(self, kind: str, n: int) -> str:
        out, have = [], 0
        for piece in reversed(self.parts[kind]):
            out.append(piece)
            have += len(piece)
            if have >= n:
                break
        return "".join(reversed(out))[-n:]

    def head(self, kind: str, n: int) -> str:
        out, have = [], 0
        for piece in self.parts[kind]:
            out.append(piece)
            have += len(piece)
            if have >= n:
                break
        return "".join(out)[:n]


class Sub:
    """One SSE stream. Lives on the loop that serves the request; producers on any thread reach it via call_soon_threadsafe."""

    def __init__(self, run_id: str, focus: set[str], *, include_reasoning: bool = True):
        self.loop = asyncio.get_running_loop()
        self.run_id = run_id
        self.focus = set(focus)
        self.include_reasoning = include_reasoning
        self.frames: deque[dict] = deque()
        self.dropped = 0
        self.wake = asyncio.Event()
        self.closed = False

    def wants(self, agent_id: str, kind: str = "") -> bool:
        if kind == "reasoning" and not self.include_reasoning:
            return False
        return agent_id in self.focus or ALL in self.focus

    def _threadsafe(self, fn, *a) -> None:
        if self.closed:
            return
        try:
            self.loop.call_soon_threadsafe(fn, *a)
        except RuntimeError:  # the loop is gone (client disconnected while closing)
            self.closed = True

    def notify(self) -> None:
        self._threadsafe(self.wake.set)

    def push(self, fr: dict) -> None:
        self._threadsafe(self._push, fr)

    def _push(self, fr: dict) -> None:
        if len(self.frames) >= MAX_FRAMES:
            self.frames.popleft()
            self.dropped += 1
        self.frames.append(fr)
        self.wake.set()

    def drain(self) -> list[dict]:
        out = list(self.frames)
        self.frames.clear()
        return out

    async def wait(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self.wake.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            self.wake.clear()


class EventHub:
    """Per-run wake-ups for durable events plus coalesced, focus-filtered ephemeral deltas. Thread-safe."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs: dict[str, set[Sub]] = {}
        self._buf: dict[tuple[str, str], list[list]] = {}    # (run, agent) -> [[kind, text, call id, extra fields], ...]
        self._live: dict[tuple[str, str], Live] = {}         # agents with a model call in progress
        self._last: dict[tuple[str, str], float] = {}
        self._timers: set[tuple[str, str]] = set()
        self._cache: dict[tuple[str, int], tuple[float, int, list, str]] = {}
        self._gen: dict[str, int] = {}     # bumped on every publish: a read that started before it is never cached
        self.stats = {"published": 0, "deltas_in": 0, "frames_out": 0}

    # -- subscriptions --
    def subscribe(self, run_id: str, focus: set[str] | None = None, *, include_reasoning: bool = True) -> Sub:
        sub = Sub(run_id, focus or set(), include_reasoning=include_reasoning)
        with self._lock:
            self._subs.setdefault(run_id, set()).add(sub)
            # the turns in progress, from their first word. Under the same lock: every later delta follows these frames, and
            # one that is still buffered names its offset, so text that is already in them is not shown twice.
            for (rid, aid), lv in self._live.items():
                if rid == run_id and sub.wants(aid):
                    sub.frames.extend(self._snapshot(rid, aid, lv, include_reasoning=include_reasoning))
            if sub.frames:
                sub.wake.set()
        return sub

    @staticmethod
    def _snapshot(run_id: str, agent_id: str, lv: Live, *, include_reasoning: bool = True) -> list[dict]:
        base = {"type": "delta", "run_id": run_id, "agent_id": agent_id, "ts": time.time()}
        out = [{**base, "kind": "begin", "text": lv.status}]
        for kind in LIVE_PARTS:
            if kind == "reasoning" and not include_reasoning:
                continue
            if kind == "args" and lv.index >= 0:
                out.append({**base, "kind": kind, "text": "".join(lv.parts[kind]), "offset": 0, "tool": lv.tool, "index": lv.index})
            elif kind != "args" and lv.parts[kind]:
                out.append({**base, "kind": kind, "text": "".join(lv.parts[kind]), "offset": 0})
        return out

    # -- the model call in progress --
    def _tell(self, run_id: str, agent_id: str, kind: str, text: str) -> None:
        with self._lock:
            subs = [sb for sb in self._subs.get(run_id, ()) if sb.wants(agent_id, kind)]
        fr = {"type": "delta", "run_id": run_id, "agent_id": agent_id, "kind": kind, "text": text, "ts": time.time()}
        for sb in subs:
            sb.push(fr)

    def begin(self, run_id: str, agent_id: str) -> None:
        """A model call starts: what an earlier attempt streamed is replaced, not continued."""
        with self._lock:
            self._live[(run_id, agent_id)] = Live()
            self._buf.pop((run_id, agent_id), None)
        self._tell(run_id, agent_id, "begin", "")

    def status(self, run_id: str, agent_id: str, text: str) -> None:
        """What the call waits for before it writes ("Loading <model> (30 s)"); the newest replaces the one before it."""
        with self._lock:
            lv = self._live.get((run_id, agent_id))
            if lv is None or lv.status == text:
                return
            lv.status = text
        self._tell(run_id, agent_id, "status", text)

    def end(self, run_id: str, agent_id: str) -> None:
        with self._lock:
            self._live.pop((run_id, agent_id), None)

    def peek(self, run_id: str, agent_id: str) -> dict | None:
        """A glance at the call in progress, for lists of running agents: the newest words, or the call being written."""
        with self._lock:
            lv = self._live.get((run_id, agent_id))
            if lv is None:
                return None
            return {"status": lv.status, "reasoning": lv.tail("reasoning", 400), "text": lv.tail("text", 400),
                    "tool": lv.tool, "args": lv.head("args", 600)}

    def unsubscribe(self, sub: Sub) -> None:
        sub.closed = True
        with self._lock:
            subs = self._subs.get(sub.run_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    del self._subs[sub.run_id]
                    for k in [k for k in self._last if k[0] == sub.run_id]:
                        self._last.pop(k, None)
                        self._buf.pop(k, None)

    def subscribers(self, run_id: str) -> int:
        with self._lock:
            return len(self._subs.get(run_id, ()))

    # -- durable wake-ups --
    def publish(self, run_id: str) -> None:
        with self._lock:
            subs = list(self._subs.get(run_id, ()))
            self._gen[run_id] = self._gen.get(run_id, 0) + 1
            for k in [k for k in self._cache if k[0] == run_id]:
                del self._cache[k]
            if len(self._gen) > 4096:
                self._gen = {k: v for k, v in self._gen.items() if k in self._subs}
            self.stats["published"] += 1
        for sub in subs:
            sub.notify()

    # -- shared read cache: N tabs on one run share one query per wake-up --
    def generation(self, run_id: str) -> int:
        with self._lock:
            return self._gen.get(run_id, 0)

    def cached(self, run_id: str, after: int) -> tuple[list, str] | None:
        with self._lock:
            hit = self._cache.get((run_id, after))
            if hit and hit[0] > time.monotonic() and hit[1] == self._gen.get(run_id, 0):
                return hit[2], hit[3]
        return None

    def remember(self, run_id: str, after: int, gen: int, rows: list, status: str) -> None:
        with self._lock:
            if gen != self._gen.get(run_id, 0):
                return  # something was published while we read: the next reader must query again
            if len(self._cache) > 128:
                self._cache.clear()
            self._cache[(run_id, after)] = (time.monotonic() + CACHE_TTL_S, gen, rows, status)

    # -- ephemeral deltas --
    def delta(self, run_id: str, agent_id: str, kind: str, text: str, tool_call_id: str | None = None, *,
              tool: str = "", index: int = 0) -> None:
        """Queue a text/reasoning/args/stdout fragment; sent at most every DELTA_INTERVAL_S per agent, only to focusing
        streams. A command's stdout names its tool call (`tool_call_id`), so a client appends it to that call's output. `args`
        is a tool call the model is still writing (`tool`, `index`), which is only ever shown: the complete call is what runs."""
        if not text and kind != "args":
            return
        key = (run_id, agent_id)
        with self._lock:
            extra: dict = {}
            lv = self._live.get(key) if kind in LIVE_PARTS else None
            if kind == "args":
                if lv is None:
                    return
                if index != lv.index or tool != lv.tool:
                    lv.parts["args"], lv.size["args"], lv.tool, lv.index = [], 0, tool, index
                elif not text:
                    return
                extra = {"tool": tool, "index": index}
            if lv is not None:
                extra["offset"] = lv.add(kind, text)
            subs = self._subs.get(run_id)
            if not subs or not any(sb.wants(agent_id, kind) for sb in subs):
                return  # nobody watches this agent: a page opened later gets the turn so far, then the saved step
            self.stats["deltas_in"] += 1
            buf = self._buf.setdefault(key, [])
            if (buf and buf[-1][0] == kind and buf[-1][2] == tool_call_id
                    and all(buf[-1][3].get(k) == extra.get(k) for k in ("tool", "index"))):
                buf[-1][1] += text   # the offset stays that of its first piece
            else:
                buf.append([kind, text, tool_call_id, extra])
            if key in self._timers:
                return
            wait = self._last.get(key, 0.0) + DELTA_INTERVAL_S - time.monotonic()
            if wait > 0:
                self._timers.add(key)
        if wait > 0:
            self._later(wait, key)
        else:
            self._flush_one(key)

    def _later(self, wait: float, key) -> None:
        try:
            asyncio.get_running_loop().call_later(wait, self._timer_fired, key)
        except RuntimeError:  # producer without a loop (a worker thread)
            t = threading.Timer(wait, self._timer_fired, args=(key,))
            t.daemon = True
            t.start()

    def _timer_fired(self, key) -> None:
        with self._lock:
            self._timers.discard(key)
        self._flush_one(key)

    def _flush_one(self, key) -> None:
        """Send ONE frame (the oldest kind segment); schedule the rest so the rate stays <= 10 frames/s."""
        with self._lock:
            buf = self._buf.get(key)
            if not buf:
                return
            kind, text, tcid, extra = buf.pop(0)
            if not buf:
                self._buf.pop(key, None)
            self._last[key] = time.monotonic()
            subs = [sb for sb in self._subs.get(key[0], ()) if sb.wants(key[1], kind)]
            more = key in self._buf and key not in self._timers
            if more:
                self._timers.add(key)
            self.stats["frames_out"] += 1
        fr = {"type": "delta", "run_id": key[0], "agent_id": key[1], "kind": kind, "text": text, "ts": time.time(), **extra}
        if tcid:
            fr["tool_call_id"] = tcid
        for sb in subs:
            sb.push(fr)
        if more:
            self._later(DELTA_INTERVAL_S, key)

    def flush(self, run_id: str, agent_id: str) -> None:
        """End of a model call or command: send what is buffered now (the durable event follows right after)."""
        key = (run_id, agent_id)
        with self._lock:
            buf = self._buf.pop(key, None)
            all_subs = list(self._subs.get(run_id, ())) if buf else []
            if buf:
                self._last[key] = time.monotonic()
        for kind, text, tcid, extra in buf or []:
            fr = {"type": "delta", "run_id": run_id, "agent_id": agent_id, "kind": kind, "text": text, "ts": time.time(), **extra}
            if tcid:
                fr["tool_call_id"] = tcid
            for sb in all_subs:
                if sb.wants(agent_id, kind):
                    sb.push(fr)


def hub(st) -> EventHub:
    h = st.__dict__.get("work2_hub")
    if h is None:
        h = st.__dict__.setdefault("work2_hub", EventHub())
    return h


# ---- SSE ------------------------------------------------------------------------------------------------------------------
def _read(st, run_id: str, org_id: str, after: int) -> tuple[list[dict], str]:
    h = hub(st)
    hit = h.cached(run_id, after)
    if hit is not None:
        return hit
    gen = h.generation(run_id)
    with st.db.session() as s:
        rows = since(st, s, run_id, org_id, after)
        run = s.get(WkRun, run_id)
        status = run.status if run else "cancelled"
    h.remember(run_id, after, gen, rows, status)
    return rows, status


async def sse(st, *, run_id: str, org_id: str, since_id: int, focus: set[str],
              is_disconnected: Callable[[], Awaitable[bool]], include_reasoning: bool = False) -> AsyncIterator[str]:
    """The run's event stream: durable events after `since_id` (then live), deltas of focused agents, 15 s ping, ends when
    the run is terminal and everything was sent."""
    h = hub(st)
    sub = h.subscribe(run_id, focus, include_reasoning=include_reasoning)
    try:
        yield "retry: 2000\n\n"
        pos, last_send = since_id, time.monotonic()
        while True:
            if await is_disconnected():
                return
            rows, status = await asyncio.to_thread(_read, st, run_id, org_id, pos)
            for ev in rows:
                pos = ev["id"]
                yield frame(ev)
                last_send = time.monotonic()
            if len(rows) >= BATCH:
                continue
            for fr in sub.drain():
                yield frame(fr)
                last_send = time.monotonic()
            if sub.dropped >= RESYNC_DROPS:
                yield frame({"type": "resync", "run_id": run_id, "last_id": pos, "reason": "too many live updates were dropped"})
                return
            if status in RUN_TERMINAL and not rows:
                yield ": end\n\n"
                return
            idle = time.monotonic() - last_send
            woke = await sub.wait(max(0.05, min(SAFETY_POLL_S, PING_S - idle)))
            if not woke and time.monotonic() - last_send >= PING_S:
                yield ": ping\n\n"
                last_send = time.monotonic()
    finally:
        h.unsubscribe(sub)
