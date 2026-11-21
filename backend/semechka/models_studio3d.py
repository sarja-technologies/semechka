"""3D Studio ownership (docs/STUDIO3D.md). The Spark's Studio3D service has no notion of a person, so this is the only place that says whose a job, an upload or a
photo-reconstruction project is: every route checks the row first and answers 404 for anyone else's id, exactly like a missing one. Only adds tables, so existing
databases get them from ``create_all``."""
from __future__ import annotations

from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import now, uid


class Studio3DJob(Base):
    __tablename__ = "studio3d_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("s3_"))
    person: Mapped[str] = mapped_column(String(32), index=True)           # the Semechka user who started it
    studio_job_id: Mapped[str] = mapped_column(String(64), index=True)    # the id inside Studio3D (kind gen) or the photogrammetry service (kind recon)
    kind: Mapped[str] = mapped_column(String(8), default="gen")           # gen | recon
    type: Mapped[str] = mapped_column(String(24), default="")             # trellis2, hunyuan21, hunyuan2mv, analyze_references, refine, export, uv, scale, inspect, recon
    title: Mapped[str] = mapped_column(String(120), default="")
    project_id: Mapped[str] = mapped_column(String(64), default="")       # recon only: the photogrammetry project
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)   # the last status read from the service
    stage: Mapped[str] = mapped_column(String(80), default="")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    wait_reason: Mapped[str] = mapped_column(String(400), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    params_json: Mapped[str] = mapped_column(Text, default="{}")          # what the person asked for (ids of their own uploads, numbers), never a path
    result_json: Mapped[str] = mapped_column(Text, default="")            # the last result read from the service once the job ended (mesh statistics, file names)
    created_at: Mapped[float] = mapped_column(Float, default=now, index=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)
    finished_at: Mapped[float] = mapped_column(Float, default=0.0)
    hidden: Mapped[int] = mapped_column(Integer, default=0)               # removed from the person's history (the service keeps its own files)


class Studio3DUpload(Base):
    __tablename__ = "studio3d_uploads"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)         # the upload id inside Studio3D
    person: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    kind: Mapped[str] = mapped_column(String(8), default="image")         # image | mesh
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class Studio3DProject(Base):
    __tablename__ = "studio3d_projects"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)         # the project id inside the photogrammetry service
    person: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
