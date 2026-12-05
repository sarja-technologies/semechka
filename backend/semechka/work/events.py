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
import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from typing import AsyncIterator, Awaitable, Callable
from urllib.parse import quote, urlsplit

from sqlalchemy import event as sa_event, func, select, update

from ..models import Model
from .journal import RUN_TERMINAL, agent_title, dec, enc
from .models import WkAgent, WkEvent, WkRun, WkSource, WorkArtifact2
from .websafety import _host_ip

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
    "run_status", "plan_updated", "task_status", "task_progress",
    "agent_started", "agent_status", "agent_finished",
    "step", "reasoning_summary", "tool_call", "tool_result", "activity",
    "approval_request", "approval_resolved", "inbox_delivered", "budget",
    "source_added", "artifact_added", "artifact_created", "artifact_updated",
    "browser_update", "notice", "message", "message_start",
    "workspace_changed", "answer_section", "error", "cancelled",
})

_UI_STATUS = {
    "queued": "queued",
    "running": "working",
    "waiting_children": "working",
    "waiting_approval": "working",
    "paused": "working",
    "cancelling": "working",
    "succeeded": "done",
    "done": "done",
    "failed": "failed",
    "cancelled": "cancelled",
}

_DOMAIN_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_LOCAL_SUFFIXES = (
    ".localhost", ".local", ".internal", ".localdomain", ".lan",
    ".home", ".home.arpa", ".intranet", ".corp", ".private", ".onion",
)
_SOURCE_KINDS = ("web", "pdf", "academic", "file", "browser")


def agent_icon_key(agent_id: str | None) -> int:
    """Deterministic accent index (0..5) derived from agent_id."""
    if not agent_id:
        return 0
    return hashlib.sha256(str(agent_id).encode("utf-8")).digest()[0] % 6


def ui_status_for(status: str | None, *, event_type: str = "", error: str | None = None) -> str:
    """Normalize internal WkAgent status to UI status (queued | working | done | failed | cancelled)."""
    raw = str(status or "").strip().lower()
    if raw in _UI_STATUS:
        return _UI_STATUS[raw]
    if event_type == "agent_finished":
        return "failed" if error else "done"
    if event_type == "agent_started":
        return "working"
    return "queued"


def source_domain(url: str) -> str:
    """Extract normalized domain/host label for a source URL."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    sp = urlsplit(raw)
    if sp.scheme == "workspace":
        return "workspace"
    host = (sp.hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def valid_public_domain(raw: str | None) -> str | None:
    """Validate and normalize a public http/https hostname (never localhost, local suffixes, or IP literals)."""
    host = str(raw or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return None
    if _host_ip(host) is not None or not _DOMAIN_RX.match(host):
        return None
    return host[4:] if host.startswith("www.") else host


def safe_favicon_url(url: str) -> str | None:
    """Same-origin favicon endpoint URL ONLY for public http/https hostnames (eliminates CSP blocks and browser leaks)."""
    raw = str(url or "").strip()
    if not raw:
        return None
    sp = urlsplit(raw)
    if sp.scheme.lower() not in ("http", "https"):
        return None
    domain = valid_public_domain(sp.hostname)
    if not domain:
        return None
    return f"/api/work/v2/favicon?domain={quote(domain, safe='')}"


def enrich_agent_payload(s, body: dict, *, event_type: str, agent_id: str | None) -> dict:
    """Ensure agent_started / agent_status / agent_finished carry deterministic UI fields."""
    agent = body.get("agent") if isinstance(body.get("agent"), dict) else {}
    aid = str(agent.get("id") or agent_id or body.get("agent_id") or "")
    row = s.get(WkAgent, aid) if (s is not None and aid and not agent) else None
    role = str(body.get("role") or agent.get("role") or (row.role if row else "") or "subagent")
    raw_title = str(body.get("title") or agent.get("title") or (row.title if row else "") or "")
    name = str(body.get("name") or agent.get("name") or "").strip()
    if not name:
        if raw_title:
            name = agent_title(raw_title) or raw_title
        elif role == "lead":
            name = "Orchestrator"
        else:
            name = role.replace("_", " ").title()
    title = raw_title or name
    model_id = str(body.get("model_id") or agent.get("model_id") or (row.model_id if row else "") or "")
    model_label = str(body.get("model_label") or agent.get("model_label") or "")
    if not model_label and model_id:
        m = s.get(Model, model_id) if s is not None else None
        model_label = (m.alias or m.real_id) if m is not None else model_id
    raw_ik = body.get("icon_key") if body.get("icon_key") is not None else agent.get("icon_key")
    icon_key = raw_ik if isinstance(raw_ik, int) and not isinstance(raw_ik, bool) and 0 <= raw_ik <= 5 else agent_icon_key(aid)
    err = body.get("error") if body.get("error") is not None else (agent.get("error") or (row.error if row else None) or None)
    if err == "":
        err = None
    status_raw = str(agent.get("status") or (row.status if row else "") or body.get("status") or "")
    ui_status = str(body.get("ui_status") or "") or ui_status_for(status_raw, event_type=event_type, error=err)
    started_at = body.get("started_at") if body.get("started_at") is not None else (
        agent.get("started_at") if agent.get("started_at") is not None else (row.started_at if row else None))
    finished_at = body.get("finished_at") if body.get("finished_at") is not None else (
        agent.get("finished_at") if agent.get("finished_at") is not None else (row.finished_at if row else None))
    summary = body.get("summary") or agent.get("result_summary") or (row.result_summary if row else None) or None
    enriched = {
        "name": name, "role": role, "title": title, "model_id": model_id, "model_label": model_label,
        "icon_key": icon_key, "ui_status": ui_status, "started_at": started_at, "finished_at": finished_at,
        "error": err, "summary": summary,
    }
    body.update(enriched)
    if isinstance(body.get("agent"), dict):
        body["agent"] = {**body["agent"], **enriched}
    return body


def enrich_source_payload(body: dict, *, s=None, agent_id: str | None = None, tool_call_id: str | None = None,
                          query: str | None = None) -> dict:
    """Enrich source_added payload with domain, safe favicon_url, kind, query, snippet, tool_call_id, agent_id."""
    sid = body.get("source_id")
    row = s.get(WkSource, str(sid)) if (s is not None and sid) else None
    url = str(body.get("url") or body.get("final_url") or (row.final_url or row.url if row else "") or "")
    if url and not body.get("url"):
        body["url"] = url
    if row is not None and not body.get("title"):
        body["title"] = row.title
    if row is not None and body.get("retrieved_at") is None:
        body["retrieved_at"] = row.retrieved_at
    kind = str(body.get("kind") or (row.kind if row else "") or "")
    if kind not in _SOURCE_KINDS:
        kind = "file" if url.startswith("workspace://") else "web"
    body["kind"] = kind
    body["domain"] = body.get("domain") or source_domain(url)
    body["favicon_url"] = safe_favicon_url(url)
    if agent_id and not body.get("agent_id"):
        body["agent_id"] = agent_id
    if tool_call_id and not body.get("tool_call_id"):
        body["tool_call_id"] = tool_call_id
    else:
        body.setdefault("tool_call_id", body.get("tool_call_id"))
    q_val = body.get("query") or query or ((row.meta or {}).get("query") if row else None)
    body["query"] = str(q_val) if q_val else None
    body["snippet"] = str(body.get("snippet") or "")[:500]
    return body


def enrich_artifact_payload(s, body: dict, *, agent_id: str | None = None, tool_call_id: str | None = None) -> dict:
    """Enrich artifact_added / artifact_created / artifact_updated with version_n, created_at, mime, size, ids."""
    aid = str(body.get("id") or body.get("artifact_id") or "")
    if aid:
        body["id"] = aid
        body["artifact_id"] = aid
    if agent_id and not body.get("agent_id"):
        body["agent_id"] = agent_id
    if tool_call_id and not body.get("tool_call_id"):
        body["tool_call_id"] = tool_call_id
    body.setdefault("version_n", 1)
    if s is not None and aid and (not body.get("mime") or body.get("size") is None or body.get("created_at") is None):
        art = s.get(WorkArtifact2, aid)
        if art is not None:
            body.setdefault("title", art.title)
            body.setdefault("kind", art.kind)
            body.setdefault("mime", art.mime)
            body.setdefault("size", art.size)
            body.setdefault("workspace_path", art.workspace_path)
            body.setdefault("created_at", art.created_at)
    body.setdefault("created_at", body.get("ts"))
    return body


# ---- durable events ------------------------------------------------------------------------------------------------------
def add(st, s, *, run_id: str, org_id: str, type: str, payload: dict | None = None, agent_id: str | None = None,
        task_id: str | None = None) -> int:
    """Insert one durable event in the caller's transaction; the run's streams are woken after that transaction commits."""
    ts = time.time()
    h = hub(st)
    seq_map = s.info.setdefault("wk_seq", {})
    if run_id not in seq_map:
        existing = int(s.execute(select(func.count(WkEvent.id)).where(WkEvent.run_id == run_id)).scalar_one() or 0)
        seq = h.next_seq(run_id, floor=existing + 1)
    else:
        seq = h.next_seq(run_id, floor=seq_map[run_id] + 1)
    seq_map[run_id] = seq
    body = {"type": type, "run_id": run_id, "agent_id": agent_id, "task_id": task_id, "ts": ts,
            **(payload or {}), "seq": seq}
    if type in ("agent_started", "agent_status", "agent_finished"):
        enrich_agent_payload(s, body, event_type=type, agent_id=agent_id)
    elif type == "source_added":
        enrich_source_payload(body, s=s, agent_id=agent_id, tool_call_id=body.get("tool_call_id"))
    elif type in ("artifact_added", "artifact_created", "artifact_updated"):
        enrich_artifact_payload(s, body, agent_id=agent_id, tool_call_id=body.get("tool_call_id"))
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
        sess.info.pop("wk_seq", None)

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
    body.setdefault("seq", e.id)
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
LIVE_PARTS = ("reasoning", "text", "args", "stdout", "status")


def units(text: str) -> int:
    """Length in UTF-16 code units: offsets are applied to the browser's strings, where an emoji counts as two."""
    return len(text) if text.isascii() else len(text) + sum(1 for c in text if c > "\uffff")


def _drop_utf16(text: str, n: int) -> str:
    """Drop the leading `n` UTF-16 code units from `text`."""
    if n <= 0:
        return text
    if text.isascii():
        return text[n:]
    seen = 0
    for i, ch in enumerate(text):
        if seen >= n:
            return text[i:]
        seen += 2 if ch > "\uffff" else 1
    return ""


class Live:
    """What one agent's current model call or command has produced so far (in memory, for this call only; the saved step
    or tool_result replaces it). A page opened mid-call or mid-command gets it from the first word/byte."""
    __slots__ = ("parts", "size", "tool", "index", "status", "stdout_calls", "stdout_sizes")

    def __init__(self):
        self.parts: dict[str, list[str]] = {k: [] for k in LIVE_PARTS}
        self.size: dict[str, int] = dict.fromkeys(LIVE_PARTS, 0)
        self.tool, self.index, self.status = "", -1, ""
        self.stdout_calls: dict[str, list[str]] = {}
        self.stdout_sizes: dict[str, int] = {}

    def add(self, kind: str, text: str, *, tool_call_id: str | None = None) -> int:
        """Append to a part (or replace status); returns the UTF-16 offset the text starts at."""
        if kind == "status":
            self.status = text
            self.parts["status"] = [text] if text else []
            self.size["status"] = units(text) if text else 0
            return 0
        if kind == "stdout" and tool_call_id:
            at = self.stdout_sizes.get(tool_call_id, 0)
            if text:
                self.stdout_calls.setdefault(tool_call_id, []).append(text)
                self.stdout_sizes[tool_call_id] = at + units(text)
                self.parts["stdout"].append(text)
                self.size["stdout"] += units(text)
            return at
        at = self.size[kind]
        if text:
            self.parts[kind].append(text)
            self.size[kind] = at + units(text)
        if kind in ("reasoning", "text", "args"):
            self.status = ""
            self.parts["status"].clear()
            self.size["status"] = 0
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
        self._live: dict[tuple[str, str], Live] = {}         # agents with a model call or command in progress
        self._last: dict[tuple[str, str], float] = {}
        self._timers: set[tuple[str, str]] = set()
        self._cache: dict[tuple[str, int], tuple[float, int, list, str]] = {}
        self._gen: dict[str, int] = {}     # bumped on every publish: a read that started before it is never cached
        self._seq: dict[str, int] = {}     # monotonic per-run durable event seq counter
        self.stats = {"published": 0, "deltas_in": 0, "frames_out": 0}

    def next_seq(self, run_id: str, *, floor: int = 1) -> int:
        with self._lock:
            nxt = max(self._seq.get(run_id, 0) + 1, floor)
            self._seq[run_id] = nxt
            if len(self._seq) > 4096:
                self._seq = {k: v for k, v in self._seq.items() if k in self._subs or k == run_id}
            return nxt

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
            if kind == "status":
                st_text = lv.status or "".join(lv.parts["status"])
                if st_text:
                    out.append({**base, "kind": "status", "text": st_text, "offset": 0})
            elif kind == "stdout":
                if lv.stdout_calls:
                    for tcid, chunks in lv.stdout_calls.items():
                        if chunks:
                            out.append({**base, "kind": "stdout", "text": "".join(chunks), "offset": 0, "tool_call_id": tcid})
                elif lv.parts["stdout"]:
                    out.append({**base, "kind": "stdout", "text": "".join(lv.parts["stdout"]), "offset": 0})
            elif kind == "args" and lv.index >= 0:
                out.append({**base, "kind": kind, "text": "".join(lv.parts[kind]), "offset": 0, "tool": lv.tool, "index": lv.index})
            elif kind not in ("args", "stdout", "status") and lv.parts[kind]:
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
            if lv is None:
                lv = Live()
                self._live[(run_id, agent_id)] = lv
            if lv.status == text:
                return
            lv.add("status", text)
        self._tell(run_id, agent_id, "status", text)

    def end(self, run_id: str, agent_id: str) -> None:
        with self._lock:
            self._live.pop((run_id, agent_id), None)

    def end_call(self, run_id: str, agent_id: str, tool_call_id: str | None = None) -> None:
        """Clear live stdout state after a tool call commits its durable tool_result."""
        with self._lock:
            lv = self._live.get((run_id, agent_id))
            if lv is None:
                return
            if tool_call_id:
                lv.stdout_calls.pop(tool_call_id, None)
                lv.stdout_sizes.pop(tool_call_id, None)
                if not lv.stdout_calls and not lv.parts["text"] and not lv.parts["reasoning"] and not lv.status:
                    self._live.pop((run_id, agent_id), None)
            else:
                self._live.pop((run_id, agent_id), None)

    def peek(self, run_id: str, agent_id: str) -> dict | None:
        """A glance at the call in progress, for lists of running agents: the newest words, or the call being written."""
        with self._lock:
            lv = self._live.get((run_id, agent_id))
            if lv is None:
                return None
            return {"status": lv.status, "reasoning": lv.tail("reasoning", 400), "text": lv.tail("text", 400),
                    "tool": lv.tool, "args": lv.head("args", 600), "stdout": lv.tail("stdout", 400)}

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
            if kind in ("stdout", "status") and lv is None:
                lv = Live()
                self._live[key] = lv
            if kind == "args":
                if lv is None:
                    return
                if index != lv.index or tool != lv.tool:
                    lv.parts["args"], lv.size["args"], lv.tool, lv.index = [], 0, tool, index
                elif not text:
                    return
                extra = {"tool": tool, "index": index}
            if lv is not None:
                extra["offset"] = lv.add(kind, text, tool_call_id=tool_call_id)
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
    """The run's event stream: live snapshot/deltas drained BEFORE newly read durable events on each wake-up,
    15 s ping, ends when the run is terminal and everything was sent."""
    h = hub(st)
    sub = h.subscribe(run_id, focus, include_reasoning=include_reasoning)
    high_water: dict[tuple[str, str, str], int] = {}
    last_status: dict[str, str] = {}
    finished_agents: set[str] = set()

    def _emit_live(frames: list[dict]) -> list[dict]:
        out: list[dict] = []
        for fr in frames:
            aid = str(fr.get("agent_id") or "")
            if aid and aid in finished_agents:
                continue
            kind = str(fr.get("kind") or "")
            if kind == "begin":
                for k in ("text", "reasoning", "args"):
                    high_water.pop((aid, k, ""), None)
                last_status.pop(aid, None)
                out.append(fr)
                continue
            if kind == "status":
                txt = str(fr.get("text") or "")
                if last_status.get(aid) == txt:
                    continue
                last_status[aid] = txt
                out.append(fr)
                continue
            if kind in ("text", "reasoning", "stdout") and isinstance(fr.get("offset"), int):
                tcid = str(fr.get("tool_call_id") or "") if kind == "stdout" else ""
                hw_key = (aid, kind, tcid)
                off = fr["offset"]
                txt = str(fr.get("text") or "")
                end = off + units(txt)
                hw = high_water.get(hw_key, 0)
                if end <= hw:
                    continue
                if off < hw < end:
                    trimmed = _drop_utf16(txt, hw - off)
                    if not trimmed:
                        continue
                    fr = {**fr, "text": trimmed, "offset": hw}
                high_water[hw_key] = end
            out.append(fr)
        return out

    try:
        yield "retry: 2000\n\n"
        pos, last_send = since_id, time.monotonic()
        catching_up = False
        while True:
            if await is_disconnected():
                return
            # Snapshot/drain live frames BEFORE reading DB durable events so live deltas never replay after
            # the durable step/tool_result that persisted them.
            live_frames = [] if catching_up else sub.drain()
            rows, status = await asyncio.to_thread(_read, st, run_id, org_id, pos)
            if len(rows) >= BATCH:
                catching_up = True
                for ev in rows:
                    if ev["id"] <= pos:
                        continue
                    pos = ev["id"]
                    if ev.get("type") == "agent_finished" and ev.get("agent_id"):
                        finished_agents.add(str(ev["agent_id"]))
                    yield frame(ev)
                    last_send = time.monotonic()
                continue
            if catching_up:
                catching_up = False
                for ev in rows:
                    if ev["id"] <= pos:
                        continue
                    pos = ev["id"]
                    if ev.get("type") == "agent_finished" and ev.get("agent_id"):
                        finished_agents.add(str(ev["agent_id"]))
                    yield frame(ev)
                    last_send = time.monotonic()
                for fr in _emit_live(sub.drain()):
                    yield frame(fr)
                    last_send = time.monotonic()
            else:
                for fr in _emit_live(live_frames):
                    yield frame(fr)
                    last_send = time.monotonic()
                for ev in rows:
                    if ev["id"] <= pos:
                        continue
                    pos = ev["id"]
                    if ev.get("type") == "agent_finished" and ev.get("agent_id"):
                        finished_agents.add(str(ev["agent_id"]))
                    if ev.get("type") == "step" and ev.get("agent_id"):
                        last_status.pop(str(ev["agent_id"]), None)
                    yield frame(ev)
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
