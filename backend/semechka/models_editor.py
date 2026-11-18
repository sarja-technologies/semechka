"""Video Editor projects (docs/VIDEO_EDITOR.md). A project is the person's own timeline over files already in their Library; the document is
encrypted like other media metadata. Only adds a table, so existing databases get it from ``create_all``."""
from __future__ import annotations

from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import now, uid


class EditorProject(Base):
    __tablename__ = "editor_projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("ep_"))
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(120), default="")
    doc_enc: Mapped[str] = mapped_column(Text, default="")   # the timeline, JSON, encrypted
    version: Mapped[int] = mapped_column(Integer, default=1)  # bumped on every save; a stale save is refused, never merged silently
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now, index=True)
