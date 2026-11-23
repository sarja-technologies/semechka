"""Scoped API credentials and durable idempotency/batch tracking for external MCP & API clients.

Additive unversioned tables created cleanly by Base.metadata.create_all so existing databases
upgrade seamlessly and remain rollback-safe."""
from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import now, uid


class ApiToken(Base):
    """Scoped, revocable bearer credential bound to a Semechka user and originating client."""
    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("tok_"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    client_name: Mapped[str] = mapped_column(String(80), default="API Client")
    token_prefix: Mapped[str] = mapped_column(String(20), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    # Valid scopes:
    # - media:read          (list models, capabilities, jobs, queue)
    # - media:write         (generate video, cancel, retry)
    # - film:read           (view film productions, timelines, manifests)
    # - film:write          (plan, create, pause, resume, cancel, regenerate shots, assemble)
    # - assets:read         (list/inspect/download assets)
    # - assets:write        (upload reference assets)
    # - autonomous:submit   (auto-start films and submit batch jobs without browser confirmation)
    quota_max_active: Mapped[int] = mapped_column(Integer, default=2)
    quota_max_queued: Mapped[int] = mapped_column(Integer, default=20)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, default=120)
    isolate_jobs: Mapped[bool] = mapped_column(Boolean, default=False)
    # When isolate_jobs=True, this token can only inspect/mutate jobs & films created with its own token_id.
    # The owning human user in the Semechka Web UI ALWAYS sees all their authorized jobs across all clients.
    created_at: Mapped[float] = mapped_column(Float, default=now)
    expires_at: Mapped[float | None] = mapped_column(Float)
    last_used_at: Mapped[float | None] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float)


class AgentJobRecord(Base):
    """Durable idempotency, batch grouping, and client-ownership index for media jobs and film productions."""
    __tablename__ = "agent_job_records"
    __table_args__ = (
        UniqueConstraint("user_id", "client_token_id", "idempotency_key", name="uq_agent_job_idempotency"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("ajr_"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    client_token_id: Mapped[str] = mapped_column(String(32), default="session", index=True)
    client_name: Mapped[str] = mapped_column(String(80), default="Semechka UI")
    job_type: Mapped[str] = mapped_column(String(16), index=True)  # video | image | film
    target_id: Mapped[str] = mapped_column(String(32), index=True)  # mj_... | fp_...
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    depends_on_id: Mapped[str | None] = mapped_column(String(32), index=True)
    created_at: Mapped[float] = mapped_column(Float, default=now, index=True)
