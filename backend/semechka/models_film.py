"""Persistent tables for the AI Film Orchestrator (DAG-based multi-shot film production).

Additive tables only (created cleanly via Base.metadata.create_all without altering existing tables).
Prompts, continuity bibles, and production plans are encrypted at rest with Semechka's media vault."""
from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import now, uid


class FilmProduction(Base):
    """One orchestrated multi-shot film production linked to a Video Studio EditorProject."""
    __tablename__ = "film_productions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("fp_"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(160), default="Untitled Film")
    status: Mapped[str] = mapped_column(String(20), default="planned", index=True)
    # planning | planned | running | paused | assembling | completed | failed | cancelled
    target_duration_s: Mapped[float] = mapped_column(Float, default=30.0)
    aspect: Mapped[str] = mapped_column(String(12), default="16:9")
    resolution: Mapped[str] = mapped_column(String(16), default="768p")
    speed_pref: Mapped[str] = mapped_column(String(16), default="balanced")  # fast | balanced | quality
    model_policy: Mapped[str] = mapped_column(String(64), default="auto")  # auto | <model_id>
    planner_model: Mapped[str] = mapped_column(String(120), default="")
    brief_enc: Mapped[str] = mapped_column(Text, default="")
    plan_enc: Mapped[str] = mapped_column(Text, default="")  # encrypted continuity bible, settings, validation log
    output_asset_id: Mapped[str | None] = mapped_column(String(32), index=True)
    measured_duration_s: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[float] = mapped_column(Float, default=now, index=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now, index=True)
    finished_at: Mapped[float | None] = mapped_column(Float)


class FilmNode(Base):
    """One node in a FilmProduction's directed acyclic graph (reference image, video shot, last-frame extract, or assembly)."""
    __tablename__ = "film_nodes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("fn_"))
    film_id: Mapped[str] = mapped_column(ForeignKey("film_productions.id", ondelete="CASCADE"), index=True)
    node_key: Mapped[str] = mapped_column(String(48), index=True)  # e.g. ref_1, shot_1, frame_shot_1, assemble
    node_type: Mapped[str] = mapped_column(String(24), index=True)
    # reference_image | video_shot | extract_last_frame | assemble
    seq: Mapped[int] = mapped_column(Integer, default=0, index=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    # pending | queued | running | completed | failed | cancelled
    model_id: Mapped[str | None] = mapped_column(String(32))
    model_real_id: Mapped[str | None] = mapped_column(String(120))
    mode: Mapped[str | None] = mapped_column(String(24))  # txt2img | edit | t2v | i2v | r2v | flf
    depends_on_json: Mapped[str] = mapped_column(Text, default="[]")  # JSON list of parent node_keys
    params_enc: Mapped[str] = mapped_column(Text, default="")  # encrypted node parameters (prompt, duration_s, steps, etc.)
    resource_json: Mapped[str] = mapped_column(Text, default="{}")  # est_vram_mb, est_seconds
    media_job_id: Mapped[str | None] = mapped_column(String(32), index=True)
    output_asset_id: Mapped[str | None] = mapped_column(String(32), index=True)
    qc_json: Mapped[str] = mapped_column(Text, default="{}")  # automated QC check results
    retries: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[float] = mapped_column(Float, default=now)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
