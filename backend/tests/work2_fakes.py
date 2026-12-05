"""Test doubles for the Work 0.22.0 engine tests (workstream "engine").

Fakes stand in ONLY for what other workstreams or external services provide: the model client and capability registry
(workstream "models"), profiles/messages/artifacts and the context builder (workstream "knowledge"), memory proposals, and the
execution host (workstream "workhost"). Everything of the engine itself (supervisor, runner, policy, events, tools, API) is the
real code. The fakes are injected through `st.__dict__` (semechka.work.deps2), never through settings.

FakeModel is scripted per agent: the agent's task text (its first user message) contains a tag like `[[lead]]`, and the
script for that tag decides each turn from the conversation so far (turn = number of assistant messages already in it).
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import threading
import time
from dataclasses import dataclass, field

import pytest
from sqlalchemy import select

from semechka.models_tenancy import Org, OrgMember
from semechka.work import engine
from semechka.work.contracts import ContextPack, ExecResult, ExecUnavailable, FileEntry, LLMEvent, ModelCaps, ModelInfo
from semechka.work.gate import WorkError
from semechka.work.journal import dec, enc
from semechka.work.models import WkAgent, WorkArtifact2, WorkConversation, WorkMessage, WorkProfile, WorkProject

from .work_helpers import setting


# ---- scripted model ------------------------------------------------------------------------------------------------------
@dataclass
class Reply:
    text: str = ""
    calls: list = field(default_factory=list)        # [(name, args)]
    delay: float = 0.0                               # seconds before the reply (cancellable)
    chunks: int = 1                                  # stream the text in this many deltas
    chunk_delay: float = 0.0
    usage: tuple | None = None                       # (prompt_tokens, completion_tokens)
    error: str | None = None                         # error_kind instead of a reply


def say(text: str, **kw) -> Reply:
    return Reply(text=text, **kw)


def call(name: str, **args) -> Reply:
    return Reply(calls=[(name, args)])


def calls(*pairs, **kw) -> Reply:
    return Reply(calls=list(pairs), **kw)


def tag_of(messages: list[dict]) -> str:
    for m in messages:
        if m["role"] == "user":
            c = m.get("content") or ""
            i = c.find("[[")
            if i >= 0:
                return c[i + 2:c.index("]]", i)]
            return ""
    return ""


def tool_results(messages: list[dict]) -> list[str]:
    return [m.get("content") or "" for m in messages if m["role"] == "tool"]


def last_user(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m["role"] == "user":
            return m.get("content") or ""
    return ""


class FakeModel:
    """ModelClient double. scripts: tag -> fn(turn, messages, tools) -> Reply."""

    def __init__(self):
        self.scripts: dict = {}
        self.log: list[dict] = []          # every call: tag, turn, start, end, tools offered, messages
        self.lock = threading.Lock()

    def script(self, tag: str, fn) -> None:
        self.scripts[tag] = fn

    def calls_for(self, tag: str) -> list[dict]:
        with self.lock:
            return [x for x in self.log if x["tag"] == tag]

    async def stream(self, *, model_id, messages, tools=None, response_format=None, max_tokens=None, temperature=None,
                     reasoning=None, user_id="", label="", rank=400, cancel=None):
        tag = tag_of(messages)
        turn = sum(1 for m in messages if m["role"] == "assistant")
        entry = {"tag": tag, "turn": turn, "start": time.time(), "end": None, "model_id": model_id, "max_tokens": max_tokens, "reasoning": reasoning,
                 "tools": [t["function"]["name"] for t in (tools or [])], "messages": json.loads(json.dumps(messages))}
        with self.lock:
            self.log.append(entry)
        fn = self.scripts.get(tag)
        r = fn(turn, messages, tools) if fn else say(f"(no script for {tag!r})")
        cancel = cancel or asyncio.Event()
        if r.delay:
            try:
                await asyncio.wait_for(cancel.wait(), r.delay)
                entry["end"] = time.time()
                return                          # cancelled / interrupted mid-turn: the stream just stops
            except asyncio.TimeoutError:
                pass
        if r.error:
            if r.text:                          # 0.22.9: an error after some output: the text arrives first
                yield LLMEvent(kind="text", text=r.text)
            entry["end"] = time.time()
            yield LLMEvent(kind="error", text=f"scripted {r.error}", error_kind=r.error)
            return
        if r.text:
            n = max(1, r.chunks)
            size = max(1, -(-len(r.text) // n))
            for i in range(0, len(r.text), size):
                if cancel.is_set():
                    entry["end"] = time.time()
                    return
                yield LLMEvent(kind="text", text=r.text[i:i + size])
                if r.chunk_delay:
                    await asyncio.sleep(r.chunk_delay)
        for i, (name, args) in enumerate(r.calls):
            yield LLMEvent(kind="tool_call", tool_call={"id": f"c{turn}_{i}", "name": name, "arguments": json.dumps(args)})
        if r.usage:
            yield LLMEvent(kind="usage", usage={"prompt_tokens": r.usage[0], "completion_tokens": r.usage[1]})
        entry["end"] = time.time()
        yield LLMEvent(kind="done", finish_reason="tool_calls" if r.calls else "stop")


# ---- model registry ------------------------------------------------------------------------------------------------------
def _info(mid: str, context: int = 32768, ready: bool = True) -> ModelInfo:
    return ModelInfo(id=mid, real_id=mid, label=mid, family="Fake", backend_id="b_fake", backend_kind="openai_compat",
                     state="loaded", caps=ModelCaps(tools="native", structured=True, context=context, parallel=4,
                                                    work_ready=ready, evidence={"test": "fake registry"}))


class FakeModelcaps:
    def __init__(self):
        self.models = [_info("m_main"), _info("m_alt", context=65536)]

    def list_models(self, st, s, principal, *, org_id=None):
        return list(self.models)

    def get_model(self, st, s, principal, model_id, *, org_id=None):
        return next((m for m in self.models if model_id in (m.id, m.real_id)), None)

    def choose(self, st, s, principal, role, *, prefs, pool=None, need=frozenset(), prefer_loaded=True, exclude=frozenset()):
        ok = [m for m in self.models if m.caps.work_ready and m.id not in exclude and (not pool or m.id in pool)]
        want = prefs.get(role)
        for m in ok:
            if m.id == want:
                return m
        return ok[0] if ok else None

    def models_payload(self, infos):
        return [{"id": i.id, "label": i.label, "context": i.caps.context, "work_ready": i.caps.work_ready} for i in infos]

    async def probe(self, st, s, model_id, *, allow_load, created_by=""):
        return self.get_model(st, s, None, model_id).caps


# ---- profiles / messages / artifacts / proposals (workstream "knowledge") -----------------------------------------------------
@dataclass
class _Row:
    id: str
    status: str = "proposed"


class FakeProfiles:
    def __init__(self):
        self.memories: list[dict] = []
        self.decisions: list[dict] = []
        self.n = itertools.count(1)

    def get_conversation(self, st, s, principal, cid):
        c = s.get(WorkConversation, cid)
        if c is None or c.owner_user_id != principal.user_id:
            raise WorkError("not_found", "No such conversation.", 404)
        return c

    def append_message(self, st, s, conv, *, role, text, run_id=None, citations=None, attachments=None, client_msg_id=None):
        if client_msg_id:
            old = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id,
                                                      WorkMessage.client_msg_id == client_msg_id)).scalar_one_or_none()
            if old is not None:
                return old
        m = WorkMessage(conversation_id=conv.id, role=role, content_enc=enc(st, conv.org_id, text), run_id=run_id,
                        citations=citations or [], attachments=attachments or [], client_msg_id=client_msg_id)
        s.add(m)
        s.flush()
        return m

    def save_artifact(self, st, s, *, org_id, owner_user_id, profile_id, project_id, run_id, conversation_id, title, kind, mime,
                      data, workspace_path=None, agent_id=None, tool_call_id=None, step_n=None, message_id=None,
                      user_id=None, note="Created"):
        a = WorkArtifact2(org_id=org_id, owner_user_id=owner_user_id, profile_id=profile_id, project_id=project_id, run_id=run_id,
                          conversation_id=conversation_id, title=title, kind=kind, mime=mime, size=len(data),
                          sha256=hashlib.sha256(data).hexdigest(), workspace_path=workspace_path)
        s.add(a)
        s.flush()
        return a

    def propose_memory(self, st, s, *, profile_id, project_id, scope, kind, text, provenance):
        r = _Row(id=f"wpm_{next(self.n)}")
        self.memories.append({"id": r.id, "profile_id": profile_id, "scope": scope, "kind": kind, "text": text, **provenance})
        return r

    def propose_decision(self, st, s, *, profile_id, project_id, title, decision, rationale="", provenance=None):
        r = _Row(id=f"wpd_{next(self.n)}")
        self.decisions.append({"id": r.id, "project_id": project_id, "title": title, "decision": decision})
        return r


class FakeContext:
    def __init__(self):
        self.calls = 0

    def build(self, s, st, *, user_id, profile_id, project_id, conversation_id, query, budget_tokens, run_id=None, agent_id=None):
        self.calls += 1
        return ContextPack(system="Profile context: a test profile for the engine tests.", items=[], tokens=12)


class FakeMemory:
    def __init__(self):
        self.runs: list[str] = []

    async def propose_after_run(self, st, run_id):
        self.runs.append(run_id)
        return {}


# ---- execution host (workstream "workhost"): time-based, survives a supervisor restart -----------------------------------------
class FakeExec:
    name = "fake"

    def __init__(self, capabilities=("exec", "network")):
        self.capabilities = set(capabilities)
        self.files: dict[str, dict[str, bytes]] = {}
        self.sessions: dict[str, dict] = {}
        self.execs: dict[str, dict] = {}
        self.by_key: dict[tuple, str] = {}
        self.exec_calls: list[dict] = []
        self.cancels: list[str] = []
        self.closed: list[str] = []
        self.n = itertools.count(1)
        self.lock = threading.Lock()

    async def capacity(self):
        return {"running": len(self.execs)}

    async def ensure_workspace(self, workspace_id, *, quota_mb=5120):
        self.files.setdefault(workspace_id, {})

    async def open_session(self, workspace_id, *, template="work", network="none", mem_mb=2048, cpus=2.0, ttl_s=3600, labels=None):
        sid = f"s-{next(self.n)}"
        self.sessions[sid] = {"workspace": workspace_id, "network": network, "labels": dict(labels or {}), "open": True}
        return sid

    async def close_session(self, session_id):
        if session_id in self.sessions:
            self.sessions[session_id]["open"] = False
        self.closed.append(session_id)

    async def exec(self, session_id, *, shell=None, argv=None, cwd="/work", env=None, timeout_s=600, idempotency_key=None):
        if session_id not in self.sessions or not self.sessions[session_id]["open"]:
            raise LookupError("no such session")
        with self.lock:
            self.exec_calls.append({"session": session_id, "shell": shell, "key": idempotency_key, "cwd": cwd})
            if idempotency_key and (session_id, idempotency_key) in self.by_key:
                return self.by_key[(session_id, idempotency_key)]
            xid = f"x-{next(self.n)}"
            secs = 0.0
            out = f"ran: {shell}\n"
            if shell and shell.startswith("sleep "):
                secs = float(shell.split()[1])
                out = "slept\n"
            elif shell and shell.startswith("echo "):
                out = shell[5:] + "\n"
            self.execs[xid] = {"shell": shell, "start": time.time(), "secs": secs, "out": out, "cancelled": False,
                               "session": session_id, "key": idempotency_key}
            if idempotency_key:
                self.by_key[(session_id, idempotency_key)] = xid
            return xid

    def _state(self, xid):
        x = self.execs.get(xid)
        if x is None:
            return None
        if x["cancelled"]:
            return "done", 137
        if time.time() - x["start"] >= x["secs"]:
            return "done", 0
        return "running", None

    async def exec_status(self, exec_id):
        x = self.execs.get(exec_id)
        if x is None:
            return ExecResult(exec_id=exec_id, state="lost")
        state, code = self._state(exec_id)
        return ExecResult(exec_id=exec_id, state=state, exit_code=code, stdout=x["out"] if state == "done" and code == 0 else "",
                          seconds=round(time.time() - x["start"], 3))

    async def exec_stream(self, exec_id, offset=0):
        sent = 0
        while self.execs.get(exec_id) is not None:
            state, code = self._state(exec_id)
            if state == "done":
                break
            yield "."
            sent += 1
            await asyncio.sleep(0.2)
        x = self.execs.get(exec_id)
        if x is not None and not x["cancelled"]:
            yield x["out"]

    async def exec_cancel(self, exec_id):
        self.cancels.append(exec_id)
        if exec_id in self.execs:
            self.execs[exec_id]["cancelled"] = True

    async def list_files(self, workspace_id, path="", depth=1):
        files = self.files.get(workspace_id, {})
        pre = (path + "/") if path else ""
        if path and not any(k.startswith(pre) for k in files):
            raise FileNotFoundError(path)
        return [FileEntry(path=k, kind="file", size=len(v)) for k, v in files.items() if k.startswith(pre)]

    async def read_file(self, workspace_id, path, max_bytes=2_000_000):
        files = self.files.get(workspace_id, {})
        if path not in files:
            raise FileNotFoundError(path)
        return files[path][:max_bytes]

    async def write_file(self, workspace_id, path, data):
        self.files.setdefault(workspace_id, {})[path] = bytes(data)

    async def delete_file(self, workspace_id, path):
        files = self.files.get(workspace_id, {})
        if path not in files:
            raise FileNotFoundError(path)
        del files[path]

    async def browser(self, session_id, action):
        raise ExecUnavailable("no browser in the fake host")


# ---- a long-lived event loop for the supervisor (the app lifespan is off in tests: cfg.background = False) ------------------
class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.t = threading.Thread(target=self.loop.run_forever, name="work2-test-loop", daemon=True)
        self.t.start()

    def run(self, coro, timeout: float = 60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.t.join(timeout=10)


def wait_until(fn, timeout: float = 20.0, interval: float = 0.05, what: str = "condition"):
    """Bounded wait for a test condition (never unbounded)."""
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout} s waiting for {what} (last value: {last!r})")


# ---- the install -----------------------------------------------------------------------------------------------------------
class W2:
    """Handles for one test: the signed-in owner, the fakes, the supervisor and helpers to read the database."""

    def __init__(self, api, st, loop):
        self.api, self.st, self.loop = api, st, loop
        self.model, self.caps, self.profiles = FakeModel(), FakeModelcaps(), FakeProfiles()
        self.context, self.memory, self.exec = FakeContext(), FakeMemory(), FakeExec()
        st.__dict__.update({"work2_model_client": self.model, "work2_modelcaps": self.caps, "work2_profiles": self.profiles,
                            "work2_context": self.context, "work2_memory": self.memory, "work2_exec": self.exec,
                            "work2_research": None, "work2_research_tools": []})
        self.user_id = api.get("/api/me").json()["user"]["id"]
        self.sup = None

    def start(self):
        self.sup = self.loop.run(engine.start(self.st))
        return self.sup

    def stop(self):
        if engine.get(self.st) is not None:
            self.loop.run(engine.stop(self.st))

    def crash(self):
        """A killed process: the old supervisor stops without the drain write; rows stay 'running' under its boot id."""
        sup = engine.get(self.st)
        self.loop.run(sup.crash())
        del self.st.__dict__["work2_supervisor"]
        return sup

    def org_id(self) -> str:
        with self.st.db.session(write=True) as s:
            m = s.execute(select(OrgMember).where(OrgMember.user_id == self.user_id)).scalars().first()
            if m is not None:
                return m.org_id
            org = s.execute(select(Org)).scalars().first()
            s.add(OrgMember(org_id=org.id, user_id=self.user_id, status="active", role_ids=[]))
            return org.id

    def conversation(self, *, mode="auto", project=False, limits=None, prefs=None, tool_prefs=None, name=None) -> str:
        # The administrator's limit and the profile's default, both: a test that raises one mid-run sets the limit itself.
        setting(self.api, "work2.max_mode", mode)
        org = self.org_id()
        with self.st.db.session(write=True) as s:
            p = WorkProfile(org_id=org, owner_user_id=self.user_id, name=name or f"P{time.time_ns()}", permission_mode=mode,
                            limits=limits or {}, model_prefs=prefs or {}, tool_prefs=tool_prefs or {})
            s.add(p)
            s.flush()
            pj = None
            if project:
                pj = WorkProject(profile_id=p.id, org_id=org, owner_user_id=self.user_id, name="Project", permission_mode=None)
                s.add(pj)
                s.flush()
            c = WorkConversation(org_id=org, owner_user_id=self.user_id, profile_id=p.id, project_id=pj.id if pj else None)
            s.add(c)
            s.flush()
            return c.id

    def send(self, cid: str, text: str, **kw) -> dict:
        r = self.api.post(f"/api/work/v2/conversations/{cid}/messages", json={"text": text, **kw})
        assert r.status_code == 200, r.text
        return r.json()

    def run(self, rid: str) -> dict:
        r = self.api.get(f"/api/work/v2/runs/{rid}")
        assert r.status_code == 200, r.text
        return r.json()

    def wait_run(self, rid: str, statuses=("succeeded", "partial_success", "failed", "cancelled"), timeout=30.0) -> dict:
        return wait_until(lambda: (lambda v: v if v["status"] in statuses else None)(self.run(rid)), timeout,
                          what=f"run {rid} in {statuses}")

    def agents(self, rid: str) -> list[WkAgent]:
        with self.st.db.session() as s:
            rows = list(s.execute(select(WkAgent).where(WkAgent.run_id == rid).order_by(WkAgent.created_at)).scalars())
            s.expunge_all()
            return rows

    def db(self, fn):
        with self.st.db.session() as s:
            return fn(s)

    def messages(self, cid: str) -> list[tuple[str, str]]:
        with self.st.db.session() as s:
            c = s.get(WorkConversation, cid)
            return [(m.role, dec(self.st, c.org_id, m.content_enc)) for m in s.execute(
                select(WorkMessage).where(WorkMessage.conversation_id == cid).order_by(WorkMessage.created_at)).scalars()]

    def events(self, rid: str, since: int = 0, focus: str = "", headers=None) -> list[dict]:
        """The run's SSE stream read to its end (the run must be finished)."""
        out = []
        url = f"/api/work/v2/runs/{rid}/events?since={since}" + (f"&focus={focus}" if focus else "")
        with self.api.c.stream("GET", url, headers=headers or {}) as r:
            assert r.status_code == 200, r.read()
            ev, data, eid = None, None, None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    ev = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                elif line.startswith("id: "):
                    eid = int(line[4:])
                elif line == "" and ev:
                    out.append({"event": ev, "id": eid, **(data or {})})
                    ev, data, eid = None, None, None
        return out


@pytest.fixture
def w2(owner, app, st):
    for k, v in (("modes.work.enabled", True), ("work2.enabled", True), ("work2.max_mode", "full")):
        setting(owner, k, v)
    loop = LoopThread()
    h = W2(owner, st, loop)
    h.start()
    try:
        yield h
    finally:
        try:
            h.stop()
        finally:
            loop.close()
