"""Official Semechka MCP Server built on the Python Model Context Protocol SDK (FastMCP).

Exposes all 18 public video & film production tools plus structured MCP resources over both
Local STDIO and Remote Streamable HTTP transports. Never spawns its own GPU runtime — always
orchestrates through Semechka's authenticated API and shared persistent media queue."""
from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from . import SCHEMA_VERSION, __version__
from .client import SemechkaAPIError, SemechkaClient, current_transport_mode, redact

MAX_UPLOAD_BYTES = 256 * 1024 * 1024  # 256 MiB safety cap for reference uploads
VALID_ROLES = ("first_frame", "last_frame", "subject", "style", "motion", "audio")
IMAGE_ROLES = {"first_frame", "last_frame", "subject", "style"}
VIDEO_ROLES = {"motion"}
AUDIO_ROLES = {"audio"}

_MAGIC_KINDS: list[tuple[bytes, int, str]] = [
    (b"\x89PNG\r\n\x1a\n", 0, "image"),
    (b"\xff\xd8\xff", 0, "image"),
    (b"RIFF", 0, "riff"),  # WEBP or WAV (checked below)
    (b"GIF87a", 0, "image"),
    (b"GIF89a", 0, "image"),
    (b"ftyp", 4, "mp4"),  # MP4/M4A/MOV
    (b"\x1a\x45\xdf\xa3", 0, "video"),  # WebM/MKV
    (b"ID3", 0, "audio"),  # MP3
    (b"\xff\xfb", 0, "audio"),  # MP3 frame
    (b"\xff\xf3", 0, "audio"),
    (b"\xff\xf2", 0, "audio"),
    (b"fLaC", 0, "audio"),
    (b"OggS", 0, "audio"),
]


class ReferenceInput(BaseModel):
    asset_id: str = Field(description="Reusable Semechka asset ID (ma_...) returned by semechka_upload_reference or semechka_list_assets.")
    role: Literal["first_frame", "last_frame", "subject", "style", "motion", "audio"] = Field(
        description="How the video model should use this reference."
    )


class BatchVideoItem(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)
    model: str | None = Field(default=None, description="Optional per-item model override (e.g. 'minimax-h3').")
    duration_seconds: float | None = Field(default=None, ge=4.0, le=15.0)
    fps: Literal[24, 30, 48, 60] | None = None
    resolution: Literal["768p", "1080p", "2K"] | None = None
    aspect_ratio: Literal["16:9", "9:16", "4:3", "1:1"] | None = None
    speed: Literal["fast", "quality"] | None = None
    seed: int | None = None
    prompt_override: bool | None = None
    references: list[ReferenceInput] | None = None
    priority: int | None = Field(default=None, ge=0, le=10)
    idempotency_key: str | None = Field(default=None, max_length=128)
    depends_on_index: int | None = Field(default=None, ge=0, le=49)


def _sniff_kind(header: bytes, filename: str) -> str | None:
    ext = Path(filename).suffix.lower()
    if len(header) >= 12 and header[:4] == b"RIFF":
        if header[8:12] == b"WEBP":
            return "image"
        if header[8:12] == b"WAVE":
            return "audio"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if ext in (".m4a", ".aac") or brand in (b"M4A ", b"M4B "):
            return "audio"
        return "video"
    for magic, offset, kind in _MAGIC_KINDS:
        if kind in ("riff", "mp4"):
            continue
        if len(header) >= offset + len(magic) and header[offset : offset + len(magic)] == magic:
            return kind
    guess, _ = mimetypes.guess_type(filename)
    if guess:
        if guess.startswith("image/"):
            return "image"
        if guess.startswith("video/"):
            return "video"
        if guess.startswith("audio/"):
            return "audio"
    return None


def _validate_role_kind(role: str, detected_kind: str) -> None:
    if role in IMAGE_ROLES and detected_kind != "image":
        raise SemechkaAPIError(422, "role_kind_mismatch", f"Role '{role}' requires an image file, got '{detected_kind}'.")
    if role in VIDEO_ROLES and detected_kind != "video":
        raise SemechkaAPIError(422, "role_kind_mismatch", f"Role '{role}' requires a video file, got '{detected_kind}'.")
    if role in AUDIO_ROLES and detected_kind != "audio":
        raise SemechkaAPIError(422, "role_kind_mismatch", f"Role '{role}' requires an audio file, got '{detected_kind}'.")


def _format_video_job(job: dict[str, Any]) -> dict[str, Any]:
    params = job.get("params") or {}
    res = params.get("res") or {}
    return {
        "ok": True,
        "job_id": job["id"],
        "job_type": job.get("kind", "video"),
        "status": job.get("status"),
        "display_status": job.get("display_status"),
        "stage": job.get("stage") or job.get("display_status") or job.get("status"),
        "model": job.get("model"),
        "model_id": job.get("model_id"),
        "origin_client": job.get("origin_client") or "Semechka UI",
        "batch_id": job.get("batch_id"),
        "queue_position": job.get("queue_position"),
        "progress": job.get("progress"),
        "progress_text": job.get("progress_text"),
        "resolved_settings": {
            "seconds": params.get("seconds"),
            "output_fps": params.get("output_fps") or res.get("output_fps") or params.get("fps") or 24,
            "quality": res.get("quality"),
            "aspect": res.get("aspect"),
            "width": params.get("width"),
            "height": params.get("height"),
            "speed": params.get("speed"),
            "prompt_overrides": params.get("prompt_overrides"),
        },
        "completed": job.get("status") == "completed",
        "error": redact(job.get("error") or "") or None,
        "assets": [
            {
                "asset_id": a["id"],
                "kind": a.get("kind"),
                "mime": a.get("mime"),
                "width": a.get("width"),
                "height": a.get("height"),
                "duration": a.get("duration"),
                "size": a.get("size"),
                "resource_uri": f"semechka://assets/{a['id']}",
            }
            for a in (job.get("assets") or [])
        ],
        "deduplicated": bool(job.get("deduplicated")),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "resource_uri": f"semechka://jobs/{job['id']}",
    }


def _format_film_job(film: dict[str, Any]) -> dict[str, Any]:
    sp = film.get("shot_progress") or {}
    counts = film.get("counts") or {}
    total_shots = int(sp.get("total_shots") or 0)
    done_shots = int(sp.get("completed_shots") or 0)
    # Honest stage-derived progress (never fabricated): ratio of completed DAG nodes when total > 0
    total_nodes = int(counts.get("total") or 0)
    done_nodes = int(counts.get("completed") or 0)
    stage_progress = round(done_nodes / total_nodes, 3) if total_nodes > 0 else None
    out: dict[str, Any] = {
        "ok": True,
        "job_id": film["id"],
        "production_id": film["id"],
        "job_type": "film",
        "title": film.get("title"),
        "status": film.get("status"),
        "stage": film.get("stage") or film.get("status"),
        "origin_client": film.get("origin_client") or "Semechka UI",
        "planner_model": film.get("planner_model"),
        "model_policy": film.get("model_policy"),
        "resolved_settings": {
            "target_duration_s": film.get("target_duration_s"),
            "planned_duration_s": film.get("planned_duration_s"),
            "measured_duration_s": film.get("measured_duration_s"),
            "output_fps": film.get("output_fps", 24),
            "resolution": film.get("resolution"),
            "aspect": film.get("aspect"),
            "speed_pref": film.get("speed_pref"),
            "soundtrack_asset_id": film.get("soundtrack_asset_id"),
        },
        "shot_number": sp.get("current_shot"),
        "completed_shots": done_shots,
        "total_shots": total_shots,
        "progress": stage_progress,
        "counts": counts,
        "completed": film.get("status") == "completed",
        "output_asset_id": film.get("output_asset_id"),
        "final_probe": film.get("final_probe"),
        "error": redact(film.get("error") or "") or None,
        "deduplicated": bool(film.get("deduplicated")),
        "created_at": film.get("created_at"),
        "updated_at": film.get("updated_at"),
        "finished_at": film.get("finished_at"),
        "resource_uri": f"semechka://jobs/{film['id']}",
        "manifest_uri": f"semechka://films/{film['id']}/manifest",
    }
    if film.get("output_asset_id"):
        out["output_asset_uri"] = f"semechka://assets/{film['output_asset_id']}"
    if film.get("nodes") is not None:
        out["shots"] = [
            {
                "node_id": n["id"],
                "shot_key": n["node_key"],
                "seq": n["seq"],
                "title": n["title"],
                "status": n["status"],
                "mode": n["mode"],
                "model": n.get("model_alias") or n.get("model_real_id"),
                "duration_s": (n.get("params") or {}).get("duration_s"),
                "media_job_id": n.get("media_job_id"),
                "output_asset_id": n.get("output_asset_id"),
                "error": redact(n.get("error") or "") or None,
            }
            for n in film["nodes"]
            if n.get("node_type") == "video_shot"
        ]
    return out


def build_mcp_server(client: SemechkaClient | None = None, *, host: str = "0.0.0.0", port: int = 8795) -> FastMCP:
    """Build the FastMCP server registering all 18 Semechka tools and 3 structured resources."""
    api = client or SemechkaClient()
    mcp = FastMCP(
        name="semechka",
        instructions=(
            "Semechka AI Video & Long-Form Film Production MCP Server. "
            "Use semechka_list_models / semechka_get_capabilities first to inspect limits, "
            "semechka_generate_video for 4-15s single clips, semechka_plan_film / semechka_generate_film "
            "for 16-180s multi-shot films, semechka_queue_jobs for batches, and semechka_get_job / "
            "semechka_get_asset to monitor and retrieve finished MP4 files."
        ),
        host=host,
        port=port,
        stateless_http=True,
    )

    # ------------------------------------------------------------------ 1. semechka_list_models
    @mcp.tool()
    async def semechka_list_models(kind: Literal["video", "image"] = "video") -> dict[str, Any]:
        """Return available Semechka generation models and their live supported capabilities, duration limits, resolutions, aspect ratios, FPS options, and attachment limits."""
        try:
            opts = await api.request_json("GET", "/api/media/options", params={"kind": kind})
            out_models = []
            for m in opts.get("models") or []:
                if m.get("profile"):
                    continue
                lim = m.get("limits") or {}
                out_models.append({
                    "id": m["id"],
                    "alias": m.get("alias"),
                    "display_name": m.get("display_name") or m.get("alias"),
                    "modes": m.get("modes") or [],
                    "audio": bool(m.get("audio")),
                    "loaded": bool(m.get("loaded")),
                    "speed_switch": bool(m.get("speed_switch")),
                    "duration": m.get("duration"),
                    "output_fps_options": m.get("output_fps_options") or ([24, 30, 48, 60] if kind == "video" else []),
                    "resolutions": ["768p", "1080p", "2K"] if kind == "video" else ["768p", "1080p", "2K"],
                    "aspect_ratios": ["16:9", "9:16", "4:3", "1:1"],
                    "attachment_roles": m.get("attachment_roles") or lim.get("attachment_roles") or [],
                    "attachment_limits": m.get("attachment_limits") or lim.get("attachment_limits") or {},
                    "ref_cap": m.get("ref_cap", 0),
                    "controls_note": m.get("controls_note"),
                })
            return {
                "ok": True,
                "kind": kind,
                "video_max_seconds": opts.get("video_max_seconds"),
                "film_duration_range_s": [16, 180] if kind == "video" else None,
                "models": out_models,
                "caps": opts.get("caps"),
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 2. semechka_generate_video
    @mcp.tool()
    async def semechka_generate_video(
        prompt: str,
        model: str = "minimax-h3",
        duration_seconds: float = 5.0,
        fps: Literal[24, 30, 48, 60] = 24,
        resolution: Literal["768p", "1080p", "2K"] = "768p",
        aspect_ratio: Literal["16:9", "9:16", "4:3", "1:1"] = "16:9",
        speed: Literal["fast", "quality"] = "fast",
        references: list[ReferenceInput] | None = None,
        prompt_override: bool = False,
        priority: int = 0,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Submit an asynchronous single-clip video generation job (4-15s) to Semechka's persistent queue. Returns immediately with a persistent job_id; poll with semechka_get_job."""
        try:
            model_id, _ = await api.resolve_model_id(model, kind="video")
            body: dict[str, Any] = {
                "kind": "video",
                "model_id": model_id,
                "prompt": prompt,
                "seconds": duration_seconds,
                "output_fps": fps,
                "quality": resolution,
                "aspect": aspect_ratio,
                "speed": speed,
                "prompt_override": prompt_override,
                "priority": max(0, min(int(priority), 10)),
                "origin": "mcp",
                "enqueue": True,
                "save": True,
            }
            if idempotency_key:
                body["idempotency_key"] = idempotency_key
            if references:
                body["media_attachments"] = [{"id": r.asset_id, "role": r.role} for r in references]
            job = await api.request_json("POST", "/api/media/jobs", json_body=body)
            return _format_video_job(job)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 3. semechka_plan_film
    @mcp.tool()
    async def semechka_plan_film(
        prompt: str,
        duration_seconds: float = 30.0,
        fps: Literal[24, 30, 48, 60] = 24,
        resolution: Literal["768p", "1080p", "2K"] = "768p",
        aspect_ratio: Literal["16:9", "9:16", "1:1", "4:3"] = "16:9",
        speed: Literal["fast", "balanced", "quality"] = "balanced",
        model: str = "auto",
        references: list[ReferenceInput] | None = None,
        soundtrack_asset_id: str | None = None,
    ) -> dict[str, Any]:
        """Generate and validate a structured multi-shot film plan (16-180s) using Semechka's local <=4B planner without starting GPU generation."""
        try:
            body: dict[str, Any] = {
                "brief": prompt,
                "target_duration_s": duration_seconds,
                "aspect": aspect_ratio,
                "resolution": resolution,
                "output_fps": fps,
                "speed_pref": speed,
                "model_policy": model,
                "media_attachments": [{"id": r.asset_id, "role": r.role} for r in (references or [])],
                "soundtrack_asset_id": soundtrack_asset_id,
            }
            res = await api.request_json("POST", "/api/film/plan", json_body=body, timeout=120.0)
            return {"ok": True, "plan": res.get("plan")}
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 4. semechka_generate_film
    @mcp.tool()
    async def semechka_generate_film(
        prompt: str,
        duration_seconds: float = 30.0,
        fps: Literal[24, 30, 48, 60] = 24,
        resolution: Literal["768p", "1080p", "2K"] = "768p",
        aspect_ratio: Literal["16:9", "9:16", "1:1", "4:3"] = "16:9",
        speed: Literal["fast", "balanced", "quality"] = "fast",
        model: str = "auto",
        references: list[ReferenceInput] | None = None,
        soundtrack_asset_id: str | None = None,
        plan: dict[str, Any] | None = None,
        auto_start: bool = True,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Create a persistent multi-shot AI film production (16-180s). Set auto_start=True for autonomous execution or auto_start=False to create an inspectable draft plan."""
        try:
            body: dict[str, Any] = {
                "brief": prompt,
                "target_duration_s": duration_seconds,
                "aspect": aspect_ratio,
                "resolution": resolution,
                "output_fps": fps,
                "speed_pref": speed,
                "model_policy": model,
                "media_attachments": [{"id": r.asset_id, "role": r.role} for r in (references or [])],
                "soundtrack_asset_id": soundtrack_asset_id,
                "plan": plan,
                "auto_start": auto_start,
                "idempotency_key": idempotency_key,
            }
            film = await api.request_json("POST", "/api/film/productions", json_body=body, timeout=120.0)
            return _format_film_job(film)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 5. semechka_queue_jobs
    @mcp.tool()
    async def semechka_queue_jobs(
        items: list[BatchVideoItem],
        model: str = "minimax-h3",
        duration_seconds: float = 5.0,
        fps: Literal[24, 30, 48, 60] = 24,
        resolution: Literal["768p", "1080p", "2K"] = "768p",
        aspect_ratio: Literal["16:9", "9:16", "4:3", "1:1"] = "16:9",
        speed: Literal["fast", "quality"] = "fast",
        references: list[ReferenceInput] | None = None,
        prompt_override: bool = False,
        ordered: bool = False,
        batch_idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently submit a batch of multiple video generation jobs with shared defaults, per-item overrides, references, and optional ordered dependency chains."""
        try:
            default_mid, _ = await api.resolve_model_id(model, kind="video")
            wire_items: list[dict[str, Any]] = []
            for it in items:
                it_mid = None
                if it.model:
                    it_mid, _ = await api.resolve_model_id(it.model, kind="video")
                wire_items.append({
                    "prompt": it.prompt,
                    "model_id": it_mid,
                    "seconds": it.duration_seconds,
                    "output_fps": it.fps,
                    "quality": it.resolution,
                    "aspect": it.aspect_ratio,
                    "speed": it.speed,
                    "seed": it.seed,
                    "prompt_override": it.prompt_override,
                    "media_attachments": [{"id": r.asset_id, "role": r.role} for r in it.references] if it.references is not None else None,
                    "priority": it.priority,
                    "idempotency_key": it.idempotency_key,
                    "depends_on_index": it.depends_on_index,
                })
            body: dict[str, Any] = {
                "kind": "video",
                "model_id": default_mid,
                "items": wire_items,
                "seconds": duration_seconds,
                "output_fps": fps,
                "quality": resolution,
                "aspect": aspect_ratio,
                "speed": speed,
                "prompt_override": prompt_override,
                "media_attachments": [{"id": r.asset_id, "role": r.role} for r in (references or [])],
                "ordered": ordered,
                "batch_idempotency_key": batch_idempotency_key,
                "origin": "mcp",
            }
            res = await api.request_json("POST", "/api/media/batch", json_body=body)
            return {
                "ok": True,
                "batch_id": res["batch_id"],
                "count": res["count"],
                "deduplicated_count": res.get("deduplicated_count", 0),
                "job_ids": res["job_ids"],
                "jobs": [_format_video_job(j) for j in (res.get("jobs") or [])],
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 6. semechka_list_jobs
    @mcp.tool()
    async def semechka_list_jobs(
        job_type: Literal["all", "video", "image", "film"] = "all",
        status: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List recent, active, queued, failed, and completed jobs visible to the authenticated client."""
        try:
            limit = max(1, min(int(limit), 100))
            offset = max(0, int(offset))
            results: list[dict[str, Any]] = []
            if job_type in ("all", "video", "image"):
                kind = None if job_type == "all" else job_type
                mjobs = await api.request_json("GET", "/api/media/jobs", params={"kind": kind, "status": status, "limit": limit, "offset": offset})
                results.extend(_format_video_job(j) for j in mjobs)
            if job_type in ("all", "film"):
                fres = await api.request_json("GET", "/api/film/productions", params={"status": status, "limit": limit})
                results.extend(_format_film_job(f) for f in (fres.get("productions") or []))
            results.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
            return {"ok": True, "count": len(results[:limit]), "jobs": results[:limit]}
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 7. semechka_get_job
    @mcp.tool()
    async def semechka_get_job(job_id: str) -> dict[str, Any]:
        """Return detailed live status, stage, queue position, shot progress, error details, and output assets for a single video job (mj_...) or film production (fp_...)."""
        try:
            jid = job_id.strip()
            if jid.startswith("fp_"):
                film = await api.request_json("GET", f"/api/film/productions/{jid}")
                return _format_film_job(film)
            job = await api.request_json("GET", f"/api/media/jobs/{jid}")
            return _format_video_job(job)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 8. semechka_get_queue
    @mcp.tool()
    async def semechka_get_queue(kind: Literal["video", "image"] | None = None, limit: int = 30) -> dict[str, Any]:
        """Return an overview of the shared Semechka generation queue, GPU concurrency, and active film productions scoped to the client's permissions."""
        try:
            q = await api.request_json("GET", "/api/media/queue", params={"kind": kind, "limit": max(1, min(limit, 100))})
            films = await api.request_json("GET", "/api/film/productions", params={"limit": 20})
            active_films = [
                _format_film_job(f)
                for f in (films.get("productions") or [])
                if f.get("status") in ("running", "assembling", "paused", "planned")
            ]
            return {
                "ok": True,
                "concurrency": q.get("concurrency"),
                "max_queued": q.get("max_queued"),
                "counts": q.get("counts"),
                "active": [_format_video_job(j) for j in (q.get("active") or [])],
                "pending": [_format_video_job(j) for j in (q.get("pending") or [])],
                "recent_finished": [_format_video_job(j) for j in (q.get("finished") or [])[:15]],
                "active_films": active_films,
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 9. semechka_cancel_job
    @mcp.tool()
    async def semechka_cancel_job(job_id: str) -> dict[str, Any]:
        """Safely cancel a queued or running video job (mj_...) or film production (fp_...), releasing GPU resources and preserving any completed film shots."""
        try:
            jid = job_id.strip()
            if jid.startswith("fp_"):
                film = await api.request_json("POST", f"/api/film/productions/{jid}/cancel")
                return _format_film_job(film)
            job = await api.request_json("POST", f"/api/media/jobs/{jid}/cancel")
            return _format_video_job(job)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 10. semechka_pause_job
    @mcp.tool()
    async def semechka_pause_job(job_id: str) -> dict[str, Any]:
        """Pause a multi-shot film production (fp_...) at a safe checkpoint between shots. Single-clip diffusion jobs cannot be paused mid-step and will return 'not_pausable'."""
        try:
            jid = job_id.strip()
            if not jid.startswith("fp_"):
                return {
                    "ok": False,
                    "error": {
                        "code": "not_pausable",
                        "message": "Only multi-shot film productions (fp_...) can be paused at shot checkpoints. Single video jobs (mj_...) can be cancelled with semechka_cancel_job.",
                    },
                }
            film = await api.request_json("POST", f"/api/film/productions/{jid}/pause")
            return _format_film_job(film)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 11. semechka_resume_job
    @mcp.tool()
    async def semechka_resume_job(job_id: str) -> dict[str, Any]:
        """Resume a paused or failed multi-shot film production (fp_...) without regenerating already-completed shots."""
        try:
            jid = job_id.strip()
            if not jid.startswith("fp_"):
                return {
                    "ok": False,
                    "error": {
                        "code": "not_resumable",
                        "message": "Only film productions (fp_...) can be resumed. Use semechka_retry_job to retry a failed single video job (mj_...).",
                    },
                }
            film = await api.request_json("POST", f"/api/film/productions/{jid}/resume")
            return _format_film_job(film)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 12. semechka_retry_job
    @mcp.tool()
    async def semechka_retry_job(
        job_id: str,
        shot_id: str | None = None,
        cascade_downstream: bool = True,
    ) -> dict[str, Any]:
        """Retry a failed/cancelled single video job (mj_...) or a film production / specific film shot (fp_...) with dependency-aware downstream reset."""
        try:
            jid = job_id.strip()
            if jid.startswith("fp_"):
                if shot_id:
                    film = await api.request_json("GET", f"/api/film/productions/{jid}")
                    target = next(
                        (n for n in (film.get("nodes") or []) if n["id"] == shot_id or n["node_key"] == shot_id),
                        None,
                    )
                    if target is None:
                        raise SemechkaAPIError(404, "shot_not_found", f"Shot '{shot_id}' not found in film {jid}.")
                    res = await api.request_json(
                        "POST",
                        f"/api/film/productions/{jid}/nodes/{target['id']}/retry",
                        params={"cascade_downstream": str(cascade_downstream).lower()},
                    )
                    return _format_film_job(res)
                res = await api.request_json("POST", f"/api/film/productions/{jid}/resume")
                return _format_film_job(res)
            job = await api.request_json("POST", f"/api/media/jobs/{jid}/retry")
            return _format_video_job(job)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 13. semechka_upload_reference
    @mcp.tool()
    async def semechka_upload_reference(
        role: Literal["first_frame", "last_frame", "subject", "style", "motion", "audio"],
        file_path: str | None = None,
        content_base64: str | None = None,
        filename: str | None = None,
    ) -> dict[str, Any]:
        """Upload an image, video, or audio reference to Semechka and return a reusable asset_id (ma_...).
        In local STDIO mode, pass file_path OR content_base64+filename. In remote HTTP mode, pass content_base64+filename (local server file paths are blocked for security)."""
        try:
            if role not in VALID_ROLES:
                raise SemechkaAPIError(422, "invalid_role", f"Unknown role '{role}'. Valid roles: {', '.join(VALID_ROLES)}")
            mode = current_transport_mode.get()
            raw: bytes
            clean_name: str
            if file_path:
                if mode != "stdio":
                    raise SemechkaAPIError(
                        403,
                        "local_path_forbidden",
                        "Local file_path uploads are only permitted through the local STDIO bridge. For remote HTTP connections, pass content_base64 and filename.",
                    )
                if file_path.startswith(("http://", "https://", "file://", "ftp://")):
                    raise SemechkaAPIError(422, "ssrf_blocked", "Remote URLs are not allowed in file_path; supply a local file path.")
                p = Path(file_path).expanduser().resolve()
                if not p.is_file():
                    raise SemechkaAPIError(404, "file_not_found", f"Local file not found: {p.name}")
                size = p.stat().st_size
                if size <= 0 or size > MAX_UPLOAD_BYTES:
                    raise SemechkaAPIError(413, "invalid_size", f"File size ({size} bytes) must be between 1 byte and {MAX_UPLOAD_BYTES // (1024*1024)} MiB.")
                raw = p.read_bytes()
                clean_name = Path(filename or p.name).name
            elif content_base64:
                if not filename:
                    raise SemechkaAPIError(422, "missing_filename", "filename is required when uploading content_base64.")
                try:
                    raw = base64.b64decode(content_base64, validate=True)
                except Exception:
                    raise SemechkaAPIError(422, "invalid_base64", "content_base64 is not valid base64 data.") from None
                if len(raw) <= 0 or len(raw) > MAX_UPLOAD_BYTES:
                    raise SemechkaAPIError(413, "invalid_size", f"Decoded payload size ({len(raw)} bytes) exceeds limit.")
                clean_name = Path(filename).name
            else:
                raise SemechkaAPIError(422, "missing_source", "Provide either file_path (local STDIO) or content_base64 + filename.")

            detected = _sniff_kind(raw[:32], clean_name)
            if detected is None:
                raise SemechkaAPIError(422, "unsupported_format", f"Could not verify a supported image, video, or audio format for '{clean_name}'.")
            _validate_role_kind(role, detected)

            asset = await api.upload_bytes(clean_name, raw)
            if asset.get("kind") and asset["kind"] != detected:
                _validate_role_kind(role, asset["kind"])
            return {
                "ok": True,
                "asset_id": asset["id"],
                "role": role,
                "kind": asset.get("kind") or detected,
                "mime": asset.get("mime"),
                "width": asset.get("width"),
                "height": asset.get("height"),
                "duration": asset.get("duration"),
                "size": asset.get("size"),
                "filename": clean_name,
                "resource_uri": f"semechka://assets/{asset['id']}",
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 14. semechka_list_assets
    @mcp.tool()
    async def semechka_list_assets(
        kind: Literal["image", "video", "audio", "3d"] | None = None,
        origin: str | None = None,
        limit: int = 40,
        before: float | None = None,
    ) -> dict[str, Any]:
        """List completed media assets and metadata owned by the authenticated user."""
        try:
            items = await api.request_json(
                "GET",
                "/api/media/assets",
                params={"kind": kind, "origin": origin, "limit": max(1, min(limit, 200)), "before": before},
            )
            return {
                "ok": True,
                "count": len(items),
                "assets": [
                    {
                        "asset_id": a["id"],
                        "kind": a.get("kind"),
                        "origin": a.get("origin"),
                        "name": a.get("name"),
                        "mime": a.get("mime"),
                        "width": a.get("width"),
                        "height": a.get("height"),
                        "duration": a.get("duration"),
                        "size": a.get("size"),
                        "created_at": a.get("created_at"),
                        "resource_uri": f"semechka://assets/{a['id']}",
                    }
                    for a in items
                ],
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 15. semechka_get_asset
    @mcp.tool()
    async def semechka_get_asset(
        asset_id: str,
        include_download_url: bool = True,
        save_to_path: str | None = None,
        url_ttl_seconds: int = 900,
    ) -> dict[str, Any]:
        """Retrieve completed asset metadata, a short-lived authorized download URL, and optionally save the finished file directly to a local path (STDIO mode)."""
        try:
            aid = asset_id.strip()
            meta = await api.request_json("GET", f"/api/media/assets/{aid}")
            out: dict[str, Any] = {
                "ok": True,
                "asset_id": meta["id"],
                "kind": meta.get("kind"),
                "origin": meta.get("origin"),
                "name": meta.get("name"),
                "mime": meta.get("mime"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "duration": meta.get("duration"),
                "size": meta.get("size"),
                "created_at": meta.get("created_at"),
                "meta": meta.get("meta") or meta.get("params"),
                "resource_uri": f"semechka://assets/{meta['id']}",
            }
            if include_download_url:
                dl = await api.request_json(
                    "GET",
                    f"/api/media/assets/{aid}/download-url",
                    params={"ttl_seconds": max(60, min(int(url_ttl_seconds), 3600))},
                )
                out["download_url"] = api.base_url + dl["download_path"]
                out["download_expires_at"] = dl["expires_at"]
                out["filename"] = dl["filename"]
            if save_to_path:
                if current_transport_mode.get() != "stdio":
                    raise SemechkaAPIError(
                        403,
                        "local_path_forbidden",
                        "save_to_path is only available in local STDIO mode. Use the short-lived download_url to fetch the file directly.",
                    )
                dest = Path(save_to_path).expanduser().resolve()
                saved = await api.download_asset_to_file(aid, dest)
                out["saved"] = saved
            return out
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 16. semechka_get_film_timeline
    @mcp.tool()
    async def semechka_get_film_timeline(film_id: str) -> dict[str, Any]:
        """Return a film production's complete shot sequence, durations, references, transitions, QC checks, and assembly status."""
        try:
            fid = film_id.strip()
            manifest = await api.request_json("GET", f"/api/film/productions/{fid}/manifest")
            return {"ok": True, "manifest": manifest}
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 17. semechka_regenerate_shot
    @mcp.tool()
    async def semechka_regenerate_shot(
        film_id: str,
        shot_id: str,
        prompt: str | None = None,
        duration_seconds: float | None = None,
        transition_in: Literal["cut", "crossfade", "fadeblack"] | None = None,
        cascade_downstream: bool = True,
    ) -> dict[str, Any]:
        """Regenerate one individual film shot (and optionally edit its prompt/duration/transition) without rebuilding unrelated completed shots."""
        try:
            fid = film_id.strip()
            film = await api.request_json("GET", f"/api/film/productions/{fid}")
            target = next(
                (n for n in (film.get("nodes") or []) if n["id"] == shot_id or n["node_key"] == shot_id),
                None,
            )
            if target is None:
                raise SemechkaAPIError(404, "shot_not_found", f"Shot '{shot_id}' not found in film {fid}.")
            patch: dict[str, Any] = {}
            if prompt is not None:
                patch["prompt"] = prompt
            if duration_seconds is not None:
                patch["duration_s"] = duration_seconds
            if transition_in is not None:
                patch["transition_in"] = transition_in
            if patch:
                await api.request_json("PATCH", f"/api/film/productions/{fid}/nodes/{target['id']}", json_body=patch)
            updated = await api.request_json(
                "POST",
                f"/api/film/productions/{fid}/nodes/{target['id']}/regenerate",
                params={"cascade_downstream": str(cascade_downstream).lower()},
            )
            return _format_film_job(updated)
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ 18. semechka_get_capabilities
    @mcp.tool()
    async def semechka_get_capabilities() -> dict[str, Any]:
        """Expose live Semechka backend/engine feature availability, MCP schema version, caller scopes/quotas, and genuine hardware/model limitations."""
        try:
            me = await api.request_json("GET", "/api/tokens/me")
            vopts = await api.request_json("GET", "/api/media/options", params={"kind": "video"})
            fcaps = await api.request_json("GET", "/api/film/capabilities")
            return {
                "ok": True,
                "mcp_server_version": __version__,
                "schema_version": SCHEMA_VERSION,
                "transport": current_transport_mode.get(),
                "client": {
                    "auth_type": me.get("auth_type"),
                    "client_name": me.get("client_name"),
                    "scopes": me.get("scopes"),
                    "isolate_jobs": me.get("isolate_jobs"),
                    "quota_max_active": me.get("quota_max_active"),
                    "quota_max_queued": me.get("quota_max_queued"),
                    "rate_limit_rpm": me.get("rate_limit_rpm"),
                },
                "single_clip": {
                    "duration_range_s": [4, vopts.get("video_max_seconds") or 15],
                    "output_fps_options": [24, 30, 48, 60],
                    "resolutions": ["768p", "1080p", "2K"],
                    "aspect_ratios": ["16:9", "9:16", "4:3", "1:1"],
                    "native_h3_max_resolution": "768p",
                    "upscaling_note": "1080p and 2K outputs use SeedVR2 AI video upscaling (not native 2K H3 generation).",
                    "interpolation_engine": "RIFE v4.26 arbitrary-timestamp optical-flow GPU interpolation",
                },
                "long_form_film": {
                    "duration_range_s": fcaps.get("duration_range_s") or [16, 180],
                    "planner_model": fcaps.get("planner_model"),
                    "planner_ready": fcaps.get("planner_ready"),
                    "planner_zero_gpu": fcaps.get("planner_zero_gpu"),
                    "output_fps_options": fcaps.get("output_fps_options") or [24, 30, 48, 60],
                    "resolution_options": fcaps.get("resolution_options") or ["768p", "1080p", "2K"],
                    "supports_pause_resume": True,
                    "supports_per_shot_retry": True,
                    "supports_partial_assembly": True,
                },
                "queue": {
                    "generation_concurrency": (vopts.get("caps") or {}).get("generation_concurrency", 1),
                    "single_gpu_serialized": True,
                },
                "limitations": [
                    "Single shared GPU (DGX Spark GB10): generation jobs execute sequentially in queue order.",
                    "Single-clip diffusion jobs (mj_...) cannot be paused mid-inference; only multi-shot film productions (fp_...) support pause/resume checkpoints.",
                    "MiniMax H3 generates natively up to 768p at 24 FPS; 1080p/2K uses SeedVR2 AI upscaling and 30/48/60 FPS uses per-shot RIFE v4.26 interpolation.",
                ],
            }
        except SemechkaAPIError as e:
            return e.to_dict()

    # ------------------------------------------------------------------ MCP Resources
    @mcp.resource("semechka://jobs/{job_id}")
    async def resource_job(job_id: str) -> str:
        """Live structured status JSON for a single media job (mj_...) or film production (fp_...)."""
        data = await semechka_get_job(job_id)
        return json.dumps(data, indent=2)

    @mcp.resource("semechka://films/{film_id}/manifest")
    async def resource_film_manifest(film_id: str) -> str:
        """Structured production and shot manifest for a long-form film production."""
        data = await semechka_get_film_timeline(film_id)
        return json.dumps(data, indent=2)

    @mcp.resource("semechka://assets/{asset_id}")
    async def resource_asset(asset_id: str) -> str:
        """Completed media asset metadata and short-lived download descriptor."""
        data = await semechka_get_asset(asset_id, include_download_url=True)
        return json.dumps(data, indent=2)

    return mcp
