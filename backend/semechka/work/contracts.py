"""Shared contracts for Semechka Work (0.22.0 overhaul). Every Work workstream codes against these types.

Rules: changes after the first commit are ADDITIVE only (new optional fields, new methods with defaults). Nothing here imports
heavy modules; implementations live in their own modules:

    modelcaps.py / llm.py        -> ModelInfo, ModelCaps, ModelClient           (workstream "models")
    profiles.py / context.py     -> ProfileScope, ContextBuilder, ContextPack   (workstream "knowledge")
    execution.py                 -> ExecBackend, ExecResult, ...                (workstream "workhost" client side)
    tools/research.py            -> ResearchClient + research ToolSpecs         (workstream "research")
    engine.py / runner.py / policy.py / tools/core.py / events.py              (workstream "engine")

See docs/work2/PLAN.md for the architecture and API, and docs/work2/investigation/*.md for the evidence.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Protocol, runtime_checkable

# ---------------------------------------------------------------------------------------------------------------------------
# Permission modes and effect classes (PLAN.md section 7)
# ---------------------------------------------------------------------------------------------------------------------------

Mode = Literal["ask", "auto", "full"]
MODE_ORDER: dict[str, int] = {"ask": 0, "auto": 1, "full": 2}


def narrow(*modes: str | None) -> Mode:
    """The effective mode is the most restrictive of the levels that are set (None = not set at that level)."""
    set_ = [m for m in modes if m in MODE_ORDER]
    if not set_:
        return "ask"
    return min(set_, key=lambda m: MODE_ORDER[m])  # type: ignore[return-value]


Effect = Literal[
    "read",           # files, knowledge, web search/fetch, PDF, listings
    "orchestrate",    # plan, spawn_agent, wait_for, message_agent, cancel_agent, finish
    "propose",        # memory/decision/finding proposals (user reviews them)
    "write",          # create/edit files in the workspace
    "exec",           # run code/commands in the container without network
    "install",        # commands with network (pip/npm/git clone) or package installs
    "browser_read",   # goto, screenshot, extract
    "browser_act",    # click, type, press, submit
    "delete",         # delete or bulk-overwrite workspace files
    "record",         # write ACTIVE memory / decisions directly
    "external",       # any effect outside the workspace (none shipped in phase one)
]

Decision = Literal["auto", "ask", "deny"]


@dataclass
class PolicyDecision:
    decision: Decision
    reason: str = ""           # short human text shown on the approval card ("Runs a command in the project container")
    elevated: bool = False     # a deterministic risk rule matched (policy.risk)


# ---------------------------------------------------------------------------------------------------------------------------
# Models (workstream "models")
# ---------------------------------------------------------------------------------------------------------------------------

ToolMode = Literal["native", "json", "none"]


@dataclass
class ModelCaps:
    """Capabilities WITH evidence. A capability is only claimed when evidence exists; unknown is not 'yes'."""
    tools: ToolMode = "none"          # native = verified tool round trip; json = validated JSON-action fallback; none
    structured: bool = False          # honours response_format / JSON schema (or reliable JSON fallback)
    reasoning: bool = False           # emits reasoning_content / thinking
    reasoning_levels: list[str] = field(default_factory=list)   # choices the adapter really sends: on|off, or low|medium|high
    vision: bool = False
    streaming: bool = True
    context: int = 0                  # per-request window actually available (router ctx-size / parallel), tokens
    parallel: int = 1                 # concurrent requests the backend serves for this model
    memory_gib: float | None = None   # measured resident size when loaded
    work_ready: bool = False          # may be used as a Work agent at all (tools != none and context >= work2.min_context)
    limitations: list[str] = field(default_factory=list)   # human strings shown in the UI ("No tool calling: JSON fallback")
    evidence: dict[str, Any] = field(default_factory=dict) # {"tools": "models.verified.json 2026-11-22", "probe": {...}}


@dataclass
class ModelInfo:
    id: str                 # catalogue Model.id (m_...)
    real_id: str            # backend id (router alias)
    label: str              # friendly label (alias)
    family: str             # "Qwen", "Gemma", "gpt-oss", "Yaob", ...
    backend_id: str
    backend_kind: str       # "llamacpp" | "yaob" | "openai_compat" | ...
    state: Literal["loaded", "loading", "unloaded", "unavailable"]
    caps: ModelCaps
    icon: dict | None = None  # the icon Chat shows for this model (catalog_svc.profile_of), or None


@dataclass
class LLMEvent:
    kind: Literal["text", "reasoning", "tool_delta", "tool_call", "usage", "status", "done", "error"]
    text: str = ""                                   # text / reasoning delta, or status text ("Loading model")
    tool_call: dict | None = None                    # {"id", "name", "arguments": <json string>} (complete, not partial)
    #                                                  tool_delta (display only): {"index", "name"}, `text` = the next piece
    usage: dict | None = None                        # {"prompt_tokens", "completion_tokens"}
    finish_reason: str | None = None
    error_kind: str | None = None                    # "transient" | "busy" | "context_overflow" | "unavailable" | "bad_output" | "permanent"


@runtime_checkable
class ModelClient(Protocol):
    """Unified streaming client. Goes through st.scheduler (per-model concurrency) and the backend adapter.

    messages: OpenAI chat format, including {"role":"assistant","tool_calls":[...]} and {"role":"tool","tool_call_id","content"}.
    tools: OpenAI function tool schemas. With caps.tools == "json" the client converts tools into a JSON-action protocol and
    still yields LLMEvent(kind="tool_call") events, so callers never care which mode was used.
    """

    def stream(self, *, model_id: str, messages: list[dict], tools: list[dict] | None = None,
               response_format: dict | None = None, max_tokens: int | None = None, temperature: float | None = None,
               reasoning: str | None = None, user_id: str = "", label: str = "", rank: int = 400,
               cancel: asyncio.Event | None = None) -> AsyncIterator[LLMEvent]: ...


# ---------------------------------------------------------------------------------------------------------------------------
# Context (workstream "knowledge")
# ---------------------------------------------------------------------------------------------------------------------------

@dataclass
class ContextItem:
    kind: Literal["profile_instructions", "identity", "background", "project_brief", "project_instructions", "memory",
                  "decision", "finding", "knowledge", "summary", "artifact"]
    ref: str          # row id
    title: str
    text: str
    tokens: int
    score: float = 0.0


@dataclass
class ContextPack:
    system: str                       # assembled system-prompt section, stable-prefix first
    items: list[ContextItem] = field(default_factory=list)
    tokens: int = 0
    notes: list[str] = field(default_factory=list)   # work2:knowledge: honest flags, e.g. "keyword search only (embeddings unavailable)"


class ContextBuilder(Protocol):
    def build(self, s, st, *, user_id: str, profile_id: str, project_id: str | None, conversation_id: str | None,
              query: str, budget_tokens: int, run_id: str | None = None, agent_id: str | None = None) -> ContextPack: ...


# ---------------------------------------------------------------------------------------------------------------------------
# Execution (workstream "workhost"; Semechka side in execution.py)
# ---------------------------------------------------------------------------------------------------------------------------

@dataclass
class ExecResult:
    exec_id: str
    state: Literal["running", "done", "lost"]
    exit_code: int | None = None
    stdout: str = ""        # tail, bounded
    stderr: str = ""        # tail, bounded
    truncated: bool = False
    seconds: float = 0.0


@dataclass
class FileEntry:
    path: str               # relative to the workspace root, '/'-separated
    kind: Literal["file", "dir"]
    size: int = 0
    mtime: float = 0.0


class ExecUnavailable(Exception):
    """The execution host is down or refused (capacity, Spark Control admission). Message is safe to show."""


class ExecBackend(Protocol):
    name: str                         # "aurora" | "spark"
    capabilities: set[str]            # {"exec", "network", "browser", "search", "fetch", "persistent"}

    async def capacity(self) -> dict: ...
    async def ensure_workspace(self, workspace_id: str, *, quota_mb: int = 5120) -> None: ...
    async def open_session(self, workspace_id: str, *, template: Literal["work", "browser"] = "work",
                           network: Literal["none", "egress"] = "none", mem_mb: int = 2048, cpus: float = 2.0,
                           ttl_s: int = 3600, labels: dict | None = None) -> str: ...
    async def close_session(self, session_id: str) -> None: ...
    async def exec(self, session_id: str, *, shell: str | None = None, argv: list[str] | None = None, cwd: str = "/work",
                   env: dict | None = None, timeout_s: int = 600, idempotency_key: str | None = None) -> str: ...
    async def exec_status(self, exec_id: str) -> ExecResult: ...
    def exec_stream(self, exec_id: str, offset: int = 0) -> AsyncIterator[str]: ...
    async def exec_cancel(self, exec_id: str) -> None: ...
    async def list_files(self, workspace_id: str, path: str = "", depth: int = 1) -> list[FileEntry]: ...
    async def read_file(self, workspace_id: str, path: str, max_bytes: int = 2_000_000) -> bytes: ...
    async def write_file(self, workspace_id: str, path: str, data: bytes) -> None: ...
    async def delete_file(self, workspace_id: str, path: str) -> None: ...
    async def browser(self, session_id: str, action: dict) -> dict: ...


class ResearchClient(Protocol):
    async def search(self, q: str, *, categories: str | None = None, time_range: str | None = None,
                     language: str | None = None, page: int = 1) -> dict: ...
    async def fetch(self, url: str, *, max_bytes: int = 5_000_000, render: bool = False) -> dict: ...


# ---------------------------------------------------------------------------------------------------------------------------
# Tools (framework owned by "engine"; research tools by "research")
# ---------------------------------------------------------------------------------------------------------------------------

@dataclass
class SourceRef:
    source_id: str          # wk_sources.id
    url: str
    title: str = ""


@dataclass
class ArtifactRef:
    artifact_id: str        # wp_artifacts.id
    title: str
    kind: str


@dataclass
class ToolResult:
    content: str                            # what the model sees (bounded; untrusted web text already wrapped)
    summary: str = ""                       # one line for the timeline ("Read 3 pages of report.pdf")
    data: dict = field(default_factory=dict)  # structured payload for the UI (never sent to the model)
    sources: list[SourceRef] = field(default_factory=list)
    artifacts: list[ArtifactRef] = field(default_factory=list)
    is_error: bool = False
    exec_handle: str | None = None          # "<backend>:<exec_id>" for re-attach after a restart


@dataclass
class ToolCtx:
    st: Any                                 # AppState
    run_id: str
    agent_id: str
    tool_call_id: str
    idempotency_key: str
    user_id: str
    org_id: str
    profile_id: str
    project_id: str | None
    conversation_id: str | None
    workspace_id: str                       # exec-host workspace for this project (or "conv-<cid>")
    mode: Mode
    depth: int
    exec: ExecBackend | None
    research: ResearchClient | None
    emit: Callable[[str, dict], None]       # emit(event_type, payload): durable event (engine decides) or 'delta'
    cancel: asyncio.Event
    resumed: bool = False                   # True when replaying after a restart (re-attach, do not start twice)
    exec_handle: str | None = None          # previous handle when resumed
    extra: dict = field(default_factory=dict)


ToolHandler = Callable[[ToolCtx, dict], Awaitable[ToolResult]]


@dataclass
class ToolSpec:
    name: str                               # stable snake_case
    description: str                        # what the model reads
    parameters: dict                        # JSON schema (object)
    effect: Effect
    handler: ToolHandler
    risk: Callable[[dict], str | None] | None = None   # returns a reason string when the call is elevated
    replay: Literal["rerun", "reattach", "interrupt", "never"] = "rerun"
    requires: set[str] = field(default_factory=set)    # {"exec"}, {"browser"}, {"search"} ... (backend capabilities)
    roles: set[str] | None = None           # None = every role; e.g. {"lead"} for plan tools
    timeout_s: int = 600

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                  "parameters": self.parameters}}


# ---------------------------------------------------------------------------------------------------------------------------
# Roles used for model preferences (profile.model_prefs keys)
# ---------------------------------------------------------------------------------------------------------------------------

ROLES = ("orchestrator", "subagent", "research", "coding", "review")
