"""Semechka Work 0.22.0 tables (PLAN.md section 4). Additive only: created by `Base.metadata.create_all`, listed in
`migrations.UNVERSIONED_TABLES`, no schema-version bump, no change to an existing table. Rolling back to 0.21.0 leaves them unused.

Content columns (`*_enc`, Text) hold `st.vault.encrypt(...)` output:
  * org-owned content (runs, steps, tool calls, events, conversations, messages): purpose `org:<org_id>:content`
    (same as work_svc.enc, so existing key rotation / retention tooling applies);
  * profile-owned knowledge and memory (wp_sources text, wp_chunks, wp_memories, profile/project instructions): purpose
    `wp:<profile_id>:content`, so ciphertext of profile A can never be decrypted in profile B's scope.

No foreign keys to existing tables on purpose (a conversation/user delete must not fail on us; purge is explicit in profiles.py).
"""
from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import now, uid

# =========================================================================================================================
# Profiles, projects, knowledge, memory (wp_*)
# =========================================================================================================================


class WorkProfile(Base):
    __tablename__ = "wp_profiles"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wp_"))
    org_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_user_id: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500), default="")
    identity_enc: Mapped[str] = mapped_column(Text, default="")        # who the agent works for / as
    instructions_enc: Mapped[str] = mapped_column(Text, default="")    # persistent instructions
    background_enc: Mapped[str] = mapped_column(Text, default="")      # organisational background, personal context
    model_prefs: Mapped[dict] = mapped_column(JSON, default=dict)      # {orchestrator, subagent, research, coding, review, pool, max_models_per_run}
    research_prefs: Mapped[dict] = mapped_column(JSON, default=dict)   # {depth, max_sources, academic, recency_days, languages}
    exec_prefs: Mapped[dict] = mapped_column(JSON, default=dict)       # {network, mem_mb, cpus, browser}
    tool_prefs: Mapped[dict] = mapped_column(JSON, default=dict)       # {disabled: [tool names]}
    limits: Mapped[dict] = mapped_column(JSON, default=dict)           # {max_parallel_agents, max_depth, max_agents, tokens, wall_s}
    permission_mode: Mapped[str] = mapped_column(String(8), default="ask")   # ask | auto | full
    cross_profile_grants: Mapped[list] = mapped_column(JSON, default=list)   # profile ids allowed to READ this profile's knowledge
    color: Mapped[str] = mapped_column(String(16), default="")
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (UniqueConstraint("owner_user_id", "name", name="uq_wp_profiles_owner_name"),)


class WorkProject(Base):
    __tablename__ = "wp_projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpj_"))
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    org_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_user_id: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(160))
    brief_enc: Mapped[str] = mapped_column(Text, default="")
    objectives_enc: Mapped[str] = mapped_column(Text, default="")
    instructions_enc: Mapped[str] = mapped_column(Text, default="")
    permission_mode: Mapped[str | None] = mapped_column(String(8))     # None = inherit the profile's
    model_prefs: Mapped[dict | None] = mapped_column(JSON, default=dict)
    workspace_id: Mapped[str] = mapped_column(String(48), default=lambda: uid("ws_"))   # opaque id on the execution host
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | archived
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (UniqueConstraint("profile_id", "name", name="uq_wp_projects_profile_name"),)


class WorkSource(Base):
    """A knowledge document (uploaded file, note, saved URL) of a profile (project_id None) or a project."""
    __tablename__ = "wp_sources"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wps_"))
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(12), default="file")      # file | note | url | research
    title: Mapped[str] = mapped_column(String(300), default="")
    filename: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(120), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    blob_ref: Mapped[str] = mapped_column(String(200), default="")     # StorageProvider key
    text_chars: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | indexed | failed
    error: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WorkChunk(Base):
    __tablename__ = "wp_chunks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32))
    project_id: Mapped[str | None] = mapped_column(String(32))
    n: Mapped[int] = mapped_column(Integer, default=0)
    text_enc: Mapped[str] = mapped_column(Text, default="")
    loc_enc: Mapped[str] = mapped_column(Text, default="")            # work2:knowledge: citation location ("p. 3 · Heading > Sub")
    embedding_enc: Mapped[str | None] = mapped_column(Text)           # encrypted float32 vector (see knowledge.py)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (Index("ix_wp_chunks_scope", "profile_id", "project_id"),)


class WorkMemory(Base):
    __tablename__ = "wp_memories"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpm_"))
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    scope: Mapped[str] = mapped_column(String(8), default="profile")   # profile | project
    kind: Mapped[str] = mapped_column(String(12), default="fact")      # fact | preference | context | lesson
    text_enc: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="proposed")  # proposed | active | rejected
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)       # {run_id, conversation_id, message_id, by: user|agent}
    embedding_enc: Mapped[str | None] = mapped_column(Text)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class WorkDecision(Base):
    __tablename__ = "wp_decisions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpd_"))
    project_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    decision_enc: Mapped[str] = mapped_column(Text, default="")
    rationale_enc: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(12), default="active")  # proposed | active | superseded | rejected
    supersedes: Mapped[str | None] = mapped_column(String(32))
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class WorkFinding(Base):
    __tablename__ = "wp_findings"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpf_"))
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    claim_enc: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(12), default="open")    # verified | conflicting | assumption | open
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source_ids: Mapped[list] = mapped_column(JSON, default=list)       # wk_sources ids
    notes_enc: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WorkArtifact2(Base):
    """A deliverable (report, document, chart, data, html, code bundle). Bytes live in the StorageProvider (encrypted)."""
    __tablename__ = "wp_artifacts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpa_"))
    org_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_user_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(12), default="other")     # report | document | chart | code | data | html | image | other
    mime: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    blob_ref: Mapped[str] = mapped_column(String(200), default="")
    workspace_path: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WorkConversation(Base):
    __tablename__ = "wp_conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wcv_"))
    org_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_user_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)   # None = standalone conversation
    title_enc: Mapped[str] = mapped_column(Text, default="")
    permission_mode: Mapped[str | None] = mapped_column(String(8))
    model_overrides: Mapped[dict | None] = mapped_column(JSON, default=dict)  # {orchestrator: model id, ...}
    workspace_id: Mapped[str] = mapped_column(String(48), default=lambda: uid("ws_"))  # used when project_id is None
    last_run_id: Mapped[str | None] = mapped_column(String(32))
    summary_enc: Mapped[str] = mapped_column(Text, default="")        # rolling summary of older turns
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)
    last_active_at: Mapped[float] = mapped_column(Float, default=now)


class WorkMessage(Base):
    __tablename__ = "wp_messages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wcm_"))
    conversation_id: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(10))                     # user | assistant | system
    content_enc: Mapped[str] = mapped_column(Text, default="")
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    attachments: Mapped[list] = mapped_column(JSON, default=list)      # [{source_id|artifact_id, title}]
    citations: Mapped[list] = mapped_column(JSON, default=list)        # [{n, source_id, url, title}]
    client_msg_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (UniqueConstraint("conversation_id", "client_msg_id", name="uq_wp_messages_client"),)


class WorkPackLog(Base):
    """What context was injected into which agent (audit for isolation tests)."""
    __tablename__ = "wp_pack_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(32))
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32))
    query_hash: Mapped[str] = mapped_column(String(64), default="")
    items: Mapped[list] = mapped_column(JSON, default=list)            # [{kind, ref, tokens}]
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[float] = mapped_column(Float, default=now)


# =========================================================================================================================
# Orchestrator (wk_*) — investigation 04 section 3
# =========================================================================================================================


class WkRun(Base):
    __tablename__ = "wk_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wr_"))
    org_id: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    conversation_id: Mapped[str] = mapped_column(String(32), index=True)
    trigger_message_id: Mapped[str | None] = mapped_column(String(32))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(300), default="")
    goal_enc: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(8), default="ask")
    status: Mapped[str] = mapped_column(String(16), default="planning", index=True)
    plan_version: Mapped[int] = mapped_column(Integer, default=0)
    budget: Mapped[dict] = mapped_column(JSON, default=dict)          # {tokens, wall_s, tool_calls, agents, depth, per_agent_tokens}
    used_tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    used_tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    used_tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    used_agents: Mapped[int] = mapped_column(Integer, default=0)
    used_wall_ms: Mapped[int] = mapped_column(Integer, default=0)
    max_parallel_agents: Mapped[int] = mapped_column(Integer, default=3)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    pause_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    boot_id: Mapped[str] = mapped_column(String(40), default="")
    lease_until: Mapped[float] = mapped_column(Float, default=0.0)
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0)
    last_event_id: Mapped[int] = mapped_column(Integer, default=0)
    result_enc: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key", name="uq_wk_runs_idem"),
                      Index("ix_wk_runs_status_updated", "status", "updated_at"))


class WkPlanVersion(Base):
    __tablename__ = "wk_plan_versions"
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    author: Mapped[str] = mapped_column(String(12), default="planner")   # planner | user | lead
    plan_enc: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WkTask(Base):
    __tablename__ = "wk_tasks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wt_"))
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    key: Mapped[str] = mapped_column(String(80))
    parent_task_id: Mapped[str | None] = mapped_column(String(32))
    spawned_by_agent_id: Mapped[str | None] = mapped_column(String(32))
    depth: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(300), default="")
    brief_enc: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(24), default="subagent")
    model_pref: Mapped[dict] = mapped_column(JSON, default=dict)
    tools: Mapped[list] = mapped_column(JSON, default=list)
    budget: Mapped[dict] = mapped_column(JSON, default=dict)
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(14), default="pending")  # pending|ready|running|retry_wait|succeeded|failed|blocked|skipped|cancelled
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2)
    next_attempt_at: Mapped[float | None] = mapped_column(Float)
    last_error: Mapped[str] = mapped_column(String(500), default="")
    result_enc: Mapped[str] = mapped_column(Text, default="")
    result_summary: Mapped[str] = mapped_column(String(600), default="")
    result_kind: Mapped[str] = mapped_column(String(8), default="")   # final | partial
    created_at: Mapped[float] = mapped_column(Float, default=now)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    __table_args__ = (UniqueConstraint("run_id", "key", name="uq_wk_tasks_run_key"),
                      Index("ix_wk_tasks_run_status", "run_id", "status"))


class WkAgent(Base):
    __tablename__ = "wk_agents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wa_"))
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    task_id: Mapped[str | None] = mapped_column(String(32), index=True)
    parent_agent_id: Mapped[str | None] = mapped_column(String(32), index=True)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(24), default="lead")
    title: Mapped[str] = mapped_column(String(300), default="")       # objective shown in the agent tree
    model_id: Mapped[str] = mapped_column(String(32), default="")      # catalogue Model.id
    model_fallbacks: Mapped[list] = mapped_column(JSON, default=list)
    tools: Mapped[list] = mapped_column(JSON, default=list)
    mode: Mapped[str] = mapped_column(String(8), default="ask")
    status: Mapped[str] = mapped_column(String(18), default="queued")
    lease_owner: Mapped[str] = mapped_column(String(40), default="")
    lease_until: Mapped[float] = mapped_column(Float, default=0.0)
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0)
    step_n: Mapped[int] = mapped_column(Integer, default=0)
    budget: Mapped[dict] = mapped_column(JSON, default=dict)
    used_tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    used_tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    used_model_calls: Mapped[int] = mapped_column(Integer, default=0)
    used_tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    used_wall_ms: Mapped[int] = mapped_column(Integer, default=0)
    waiting_on: Mapped[dict | None] = mapped_column(JSON, default=dict)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    result_enc: Mapped[str] = mapped_column(Text, default="")
    result_summary: Mapped[str] = mapped_column(String(600), default="")
    error: Mapped[str] = mapped_column(String(500), default="")
    crash_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    __table_args__ = (Index("ix_wk_agents_status_lease", "status", "lease_until"),)


class WkStep(Base):
    __tablename__ = "wk_steps"
    agent_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    n: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))                     # system | user | assistant | tool | inbox | summary
    content_enc: Mapped[str] = mapped_column(Text, default="")
    reasoning_enc: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)       # [{call_id, name, args_hash}]
    tool_call_id: Mapped[str | None] = mapped_column(String(80))       # for kind=tool: which call this result answers
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    finish_reason: Mapped[str] = mapped_column(String(24), default="")
    model_id: Mapped[str] = mapped_column(String(32), default="")
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WkToolCall(Base):
    __tablename__ = "wk_tool_calls"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wtc_"))
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    agent_id: Mapped[str] = mapped_column(String(32), index=True)
    step_n: Mapped[int] = mapped_column(Integer)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    call_id: Mapped[str] = mapped_column(String(80), default="")       # the model's tool_call id
    idempotency_key: Mapped[str] = mapped_column(String(40), default="")
    tool: Mapped[str] = mapped_column(String(64))
    args_enc: Mapped[str] = mapped_column(Text, default="")
    args_hash: Mapped[str] = mapped_column(String(40), default="")
    effect: Mapped[str] = mapped_column(String(14), default="read")
    risk: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(18), default="requested")
    approval_reason: Mapped[str] = mapped_column(String(300), default="")
    decided_by: Mapped[str | None] = mapped_column(String(32))
    decided_at: Mapped[float | None] = mapped_column(Float)
    exec_backend: Mapped[str] = mapped_column(String(12), default="")
    exec_handle: Mapped[str | None] = mapped_column(String(120))
    result_enc: Mapped[str] = mapped_column(Text, default="")
    result_summary: Mapped[str] = mapped_column(String(600), default="")
    error: Mapped[str] = mapped_column(String(500), default="")
    sources: Mapped[list] = mapped_column(JSON, default=list)
    artifacts: Mapped[list] = mapped_column(JSON, default=list)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (UniqueConstraint("agent_id", "step_n", "idx", name="uq_wk_tool_calls_step"),)


class WkInbox(Base):
    __tablename__ = "wk_inbox"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wi_"))
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    target_agent_id: Mapped[str | None] = mapped_column(String(32))
    sender: Mapped[str] = mapped_column(String(8), default="user")     # user | agent | system
    kind: Mapped[str] = mapped_column(String(10), default="message")  # message | interrupt | redirect | queue
    body_enc: Mapped[str] = mapped_column(Text, default="")
    client_msg_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | delivered | dropped
    delivered_agent_id: Mapped[str | None] = mapped_column(String(32))
    delivered_step: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    delivered_at: Mapped[float | None] = mapped_column(Float)


class WkEvent(Base):
    __tablename__ = "wk_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str | None] = mapped_column(String(32))
    task_id: Mapped[str | None] = mapped_column(String(32))
    type: Mapped[str] = mapped_column(String(24))
    payload_enc: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (Index("ix_wk_events_run_id", "run_id", "id"),)


class WkSource(Base):
    """A research source with provenance. Owned by the research tools; cited by findings and final reports."""
    __tablename__ = "wk_sources"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wks_"))
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    project_id: Mapped[str | None] = mapped_column(String(32), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(String(2000))
    final_url: Mapped[str] = mapped_column(String(2000), default="")
    title: Mapped[str] = mapped_column(String(500), default="")
    site: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(10), default="web")       # web | pdf | academic | file | browser
    retrieved_at: Mapped[float] = mapped_column(Float, default=now)
    status_code: Mapped[int | None] = mapped_column(Integer)
    content_sha256: Mapped[str] = mapped_column(String(64), default="")
    snippet_enc: Mapped[str] = mapped_column(Text, default="")         # short excerpt (<= 2 KB)
    text_ref: Mapped[str | None] = mapped_column(String(200))          # StorageProvider key of the extracted text, if kept
    meta: Mapped[dict] = mapped_column(JSON, default=dict)             # {doi, authors, published, engine, query}
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WkRunCache(Base):
    __tablename__ = "wk_run_cache"
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_enc: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)


class WkExecSession(Base):
    __tablename__ = "wk_exec_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wxs_"))
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(32))
    workspace_id: Mapped[str] = mapped_column(String(48), index=True)
    backend: Mapped[str] = mapped_column(String(12), default="aurora")
    remote_id: Mapped[str] = mapped_column(String(80), default="")
    kind: Mapped[str] = mapped_column(String(10), default="work")      # work | browser
    state: Mapped[str] = mapped_column(String(12), default="open")     # open | closed | lost
    url: Mapped[str] = mapped_column(String(2000), default="")         # browser: current page
    title: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_used_at: Mapped[float] = mapped_column(Float, default=now)


# ---- work2:models ---------------------------------------------------------------------------------------------------------
class WkModelProbe(Base):
    """A measured capability probe of one model (semechka/work/proto.py battery), from Semechka's own probe or imported from
    scripts/spark/work2_probe.py. Valid only while `fingerprint` (router id + configured window + slots + server build) still
    matches the live configuration; a stale row is shown as stale and claims nothing new."""
    __tablename__ = "wk_model_probes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backend_id: Mapped[str] = mapped_column(String(32), index=True)
    model_id: Mapped[str] = mapped_column(String(32), default="")       # catalogue Model.id when known (imports match by real_id)
    real_id: Mapped[str] = mapped_column(String(300))
    fingerprint: Mapped[str] = mapped_column(String(64))
    ctx_size: Mapped[int] = mapped_column(Integer, default=0)            # configured total window (models.ini ctx-size)
    parallel: Mapped[int] = mapped_column(Integer, default=0)
    build: Mapped[str] = mapped_column(String(80), default="")
    verdict: Mapped[str] = mapped_column(String(16), default="")         # native | json_fallback | chat_only | failed | error
    results: Mapped[dict] = mapped_column(JSON, default=dict)            # {"battery", "tests", "summary", "n_ctx", "memory", ...}
    source: Mapped[str] = mapped_column(String(12), default="probe")     # probe | import
    created_by: Mapped[str] = mapped_column(String(32), default="")
    probed_at: Mapped[float] = mapped_column(Float, default=now)
    __table_args__ = (Index("ix_wk_model_probes_lookup", "backend_id", "real_id", "fingerprint"),)
# ---- end work2:models -----------------------------------------------------------------------------------------------------


class WorkConversationMeta(Base):
    """Additive metadata for Work conversations (pinning, archive sync, tags/prefs)."""
    __tablename__ = "wp_conversation_meta"
    conversation_id: Mapped[str] = mapped_column(String(32), ForeignKey("wp_conversations.id", ondelete="CASCADE"), primary_key=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    pinned_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    tags_json: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class WorkProjectMeta(Base):
    """Additive metadata for Work projects (pinning)."""
    __tablename__ = "wp_project_meta"
    project_id: Mapped[str] = mapped_column(String(32), ForeignKey("wp_projects.id", ondelete="CASCADE"), primary_key=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    pinned_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class ChatConversationProject(Base):
    """Links a Chat/Code conversation to a WorkProject (additive membership)."""
    __tablename__ = "chat_conversation_projects"
    conversation_id: Mapped[str] = mapped_column(String(32), ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(32), index=True)
    profile_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class WorkArtifactMeta(Base):
    """Additive provenance and version tracking metadata for Work artifacts."""
    __tablename__ = "wp_artifact_meta"
    artifact_id: Mapped[str] = mapped_column(String(32), ForeignKey("wp_artifacts.id", ondelete="CASCADE"), primary_key=True)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    agent_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    step_n: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version_n: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class WorkArtifactVersion(Base):
    """Immutable version snapshot of a Work artifact."""
    __tablename__ = "wp_artifact_versions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("wpv_"))
    artifact_id: Mapped[str] = mapped_column(String(32), ForeignKey("wp_artifacts.id", ondelete="CASCADE"), index=True)
    profile_id: Mapped[str] = mapped_column(String(32), index=True)
    version_n: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(12), default="other")
    mime: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    blob_path: Mapped[str] = mapped_column(String(200), default="")
    workspace_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by_user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by_agent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)


WORK2_TABLES = [
    "wp_conversation_meta", "wp_project_meta", "chat_conversation_projects", "wp_artifact_meta", "wp_artifact_versions",
    "wp_profiles", "wp_projects", "wp_sources", "wp_chunks", "wp_memories", "wp_decisions", "wp_findings", "wp_artifacts",
    "wp_conversations", "wp_messages", "wp_pack_log",
    "wk_runs", "wk_plan_versions", "wk_tasks", "wk_agents", "wk_steps", "wk_tool_calls", "wk_inbox", "wk_events",
    "wk_sources", "wk_run_cache", "wk_exec_sessions",
    "wk_model_probes",  # work2:models
]
