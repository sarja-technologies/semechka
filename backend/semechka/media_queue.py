"""Shared server-side media generation queue (images and videos).

Designed for both Experiments video queueing (Phase 2) and future AI-native Video Studio projects (Phase 3):
- Persists pending jobs in ``media_jobs`` (``status='queued'``, ``remote_id=None``) with deterministic ``queue_order``,
  optional ``project_id``, ``origin``, ``retry_of`` lineage, and an encrypted dispatch payload (``request_enc``).
- Enforces configurable per-backend dispatch concurrency (``media.generation_concurrency``, default 1 on single-GPU
  hardware such as DGX Spark) so simultaneous model loads never exhaust unified memory.
- Checks backend liveness, GPU busyness (including other instances sharing the same Spark engine), and available memory
  before dispatching the next queued job.
- Recovers pending and active jobs cleanly across server restarts without duplicate engine submissions.
- Isolates per-job failures so one failed job never blocks unrelated jobs behind it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

from sqlalchemy import func, select

from . import media_post, media_svc, services
from .adapters import AdapterError
from .backends_svc import adapter_for
from .media_models import MediaJob
from .models import Backend, Model, User

log = logging.getLogger("semechka.media_queue")

MIN_FREE_MEMORY_MB = 4096  # conservative floor when backend reports memory while busy/loaded


class QueueError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _dispatch_lock(st) -> asyncio.Lock:
    lock = st.__dict__.get("media_queue_lock")
    if lock is None:
        lock = st.__dict__["media_queue_lock"] = asyncio.Lock()
    return lock


def _wake_event(st) -> asyncio.Event:
    ev = st.__dict__.get("media_queue_event")
    if ev is None:
        ev = st.__dict__["media_queue_event"] = asyncio.Event()
    return ev


def kick(st) -> None:
    """Wake the media pump so newly queued jobs or newly freed slots dispatch without waiting for the poll timer."""
    ev = st.__dict__.get("media_queue_event")
    if ev is not None:
        with contextlib.suppress(RuntimeError):
            ev.set()


async def wait_tick(st, timeout: float = 3.0) -> None:
    ev = _wake_event(st)
    try:
        await asyncio.wait_for(ev.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        ev.clear()


def _next_order(s) -> int:
    top = s.execute(select(func.max(MediaJob.queue_order))).scalar()
    return int(top or 0) + 1


def recalculate_positions(s, backend_id: str | None = None) -> None:
    """Assign 1-based queue_position for pending Semechka-queued jobs in exact dispatch order."""
    q = select(MediaJob).where(
        MediaJob.status == "queued",
        MediaJob.remote_id == None,  # noqa: E711
        MediaJob.cancel_requested == False,  # noqa: E712
    )
    if backend_id is not None:
        q = q.where(MediaJob.backend_id == backend_id)
    rows = list(s.execute(q.order_by(MediaJob.queue_order.asc(), MediaJob.created_at.asc(), MediaJob.id.asc())).scalars())
    by_backend: dict[str, int] = {}
    for j in rows:
        pos = by_backend.get(j.backend_id, 0) + 1
        by_backend[j.backend_id] = pos
        j.queue_position = pos


def _encode_request(st, *, params: dict, source_id: str | None = None, references: list[str] | None = None,
                    media_attachments: list[dict] | None = None, extra_params: dict | None = None) -> str:
    # Keep clean validated parameters (excluding transient engine upload ids) so dispatch & retry are lossless.
    clean_params = {k: v for k, v in params.items() if k not in ("reference_image", "start_image", "end_image", "extra_references", "mask_image", "media_attachments")}
    payload = {
        "v": 1,
        "params": clean_params,
        "source_id": source_id,
        "references": list(references or []),
        "media_attachments": list(media_attachments or []),
        "extra_params": extra_params or {},
    }
    return st.vault.encrypt(json.dumps(payload), "media")


def _decode_request(st, j: MediaJob) -> dict[str, Any]:
    if j.request_enc:
        try:
            d = json.loads(st.vault.decrypt(j.request_enc, "media"))
            if isinstance(d, dict) and isinstance(d.get("params"), dict):
                return d
        except (ValueError, TypeError):
            pass
    # Fallback for older pre-v12 jobs that have prompt_enc + params_enc but no request_enc
    prompt = st.vault.decrypt(j.prompt_enc, "media") if j.prompt_enc else ""
    params = json.loads(st.vault.decrypt(j.params_enc, "media")) if j.params_enc else {}
    if not isinstance(params, dict):
        params = {}
    refs = []
    if isinstance(params.get("references"), list):
        refs = [r["asset"] for r in params["references"] if isinstance(r, dict) and isinstance(r.get("asset"), str)]
    res = params.get("res") if isinstance(params.get("res"), dict) else None
    clean = {k: v for k, v in params.items() if k not in ("res", "applied", "references", "preset")}
    if prompt:
        clean["prompt"] = prompt
    if res and res.get("quality") and res.get("aspect"):
        clean["quality"] = res["quality"]
        clean["aspect"] = res["aspect"]
        clean["enhance_2k"] = bool(res.get("enhance_2k"))
    return {"v": 1, "params": clean, "source_id": params.get("source_id"), "references": refs, "extra_params": {}}


def enqueue(
    st,
    s,
    user: User,
    kind: str,
    m: Model,
    b: Backend,
    params: dict,
    save: bool,
    expires_at: float | None,
    *,
    job_id: str | None = None,
    source_id: str | None = None,
    references: list[str] | None = None,
    media_attachments: list[dict] | None = None,
    project_id: str | None = None,
    origin: str | None = None,
    retry_of: str | None = None,
    extra_params: dict | None = None,
    priority: int = 0,
    depends_on_job_id: str | None = None,
) -> str:
    """Persist a new job in Semechka's server-side queue (status='queued', remote_id=None) and signal the dispatcher."""
    job_id = job_id or media_svc.new_job_id()
    params = dict(params)
    res = params.get("_res")
    stored_extra = dict(extra_params or {})
    if priority:
        stored_extra["priority"] = int(priority)
    if depends_on_job_id:
        stored_extra["depends_on_job_id"] = depends_on_job_id
    if res:
        stored_extra["res"] = dict(res)
        media_svc._mem_res_set(st, job_id, dict(res))
    if source_id:
        stored_extra["source_id"] = source_id
    if references:
        stored_extra["references"] = [{"image": n + 1, "asset": rid} for n, rid in enumerate(references)]
    if media_attachments:
        stored_extra["media_attachments"] = list(media_attachments)
    visible_params = {k: v for k, v in params.items() if k not in ("prompt", "_res", "reference_image", "start_image", "end_image", "extra_references", "mask_image", "media_attachments")}
    visible_params.update(stored_extra)
    req_enc = _encode_request(st, params=params, source_id=source_id, references=references, media_attachments=media_attachments, extra_params=stored_extra)
    if int(priority or 0) > 0:
        # Place high-priority jobs ahead of normal-priority pending jobs without disturbing active ones
        low_order = s.execute(
            select(func.min(MediaJob.queue_order)).where(
                MediaJob.status == "queued",
                MediaJob.remote_id == None,  # noqa: E711
                MediaJob.cancel_requested == False,  # noqa: E712
            )
        ).scalar()
        order = int(low_order) - int(priority) if low_order is not None else _next_order(s)
    else:
        order = _next_order(s)
    j = MediaJob(
        id=job_id,
        user_id=user.id,
        kind=kind,
        model_id=m.id,
        backend_id=b.id,
        remote_id=None,
        status="queued",
        save=save,
        prompt_enc=st.vault.encrypt(params["prompt"], "media") if save else None,
        params_enc=st.vault.encrypt(json.dumps(visible_params), "media") if save else None,
        progress=None,
        progress_text="Pending in queue",
        queue_order=order,
        project_id=project_id,
        origin=origin,
        retry_of=retry_of,
        request_enc=req_enc if save else None,
        started_at=None,
        expires_at=expires_at if save else None,
    )
    if not save:
        st.__dict__.setdefault("media_ephemeral_req", {})[job_id] = req_enc
    s.add(j)
    s.flush()
    recalculate_positions(s, b.id)
    kick(st)
    return job_id


def reorder(s, user_id: str, job_ids: list[str]) -> list[str]:
    """Reorder pending, not-yet-dispatched jobs owned by ``user_id`` atomically in one transaction."""
    if not job_ids:
        raise QueueError(422, "invalid", "Provide at least one queued job to reorder.")
    if len(set(job_ids)) != len(job_ids):
        raise QueueError(422, "invalid", "Duplicate job ids in reorder request.")
    rows = {
        j.id: j
        for j in s.execute(select(MediaJob).where(MediaJob.user_id == user_id, MediaJob.id.in_(job_ids))).scalars()
    }
    if len(rows) != len(job_ids):
        raise QueueError(404, "not_found", "One or more queued jobs were not found.")
    for jid in job_ids:
        j = rows[jid]
        if j.status != "queued" or j.remote_id is not None or j.cancel_requested:
            raise QueueError(409, "not_pending", "Only pending jobs that have not started generating can be reordered.")
    # Preserve the exact set of queue_order slots these jobs occupy so other users' jobs keep their relative positions.
    existing_slots = sorted(
        int(rows[jid].queue_order if rows[jid].queue_order is not None else i + 1)
        for i, jid in enumerate(job_ids)
    )
    # Ensure strictly increasing slots even if legacy rows had null/duplicate orders.
    slots: list[int] = []
    for slot in existing_slots:
        if slots and slot <= slots[-1]:
            slot = slots[-1] + 1
        slots.append(slot)
    for jid, slot in zip(job_ids, slots):
        rows[jid].queue_order = slot
    s.flush()
    recalculate_positions(s)
    return list(job_ids)


def retry(st, s, principal, user: User, orig: MediaJob) -> str:
    """Create a fresh queued job from a failed or cancelled job without risking duplicate generation."""
    if orig.status not in ("failed", "cancelled"):
        raise QueueError(409, "cannot_retry", "Only failed or cancelled jobs can be retried.")
    if not orig.save and orig.id not in st.__dict__.get("media_ephemeral_req", {}):
        raise QueueError(409, "no_saved_params", "No-save jobs cannot be retried after they finish.")
    # Prevent duplicate retries if an active retry of this job is already queued or running.
    existing = s.execute(
        select(MediaJob.id).where(
            MediaJob.user_id == user.id,
            MediaJob.retry_of == orig.id,
            MediaJob.status.in_(media_svc.ACTIVE),
        ).limit(1)
    ).scalar()
    if existing:
        raise QueueError(409, "already_retrying", "A retry for this job is already queued or running.")

    m = s.get(Model, orig.model_id)
    b = s.get(Backend, m.backend_id) if m else None
    if m is None or b is None:
        raise QueueError(404, "not_found", "The model used for this job is no longer available.")
    ok, why = services.model_access(s, principal, m, b, st, orig.kind)
    if not ok:
        raise QueueError(403, "model_forbidden", why)

    try:
        save = media_svc.admit(st, s, principal, user.id, orig.save, orig.kind, queued=True)
    except media_svc.AdmitError as e:
        raise QueueError(e.status, e.code, e.message) from None

    decoded = _decode_request(st, orig)
    raw_params = dict(decoded.get("params") or {})
    source_id = decoded.get("source_id")
    ref_ids = list(decoded.get("references") or [])
    media_atts = list(decoded.get("media_attachments") or [])
    extra_params = dict(decoded.get("extra_params") or {})
    if not raw_params.get("prompt"):
        raise QueueError(409, "no_saved_params", "The original prompt is no longer stored, so this job cannot be retried.")

    # Re-verify source/reference assets still exist and belong to this user.
    from . import chat_svc, video_attachments
    if media_atts and orig.kind == "video":
        try:
            media_atts, _ = video_attachments.validate_attachments(st, s, user.id, m, media_atts)
        except video_attachments.AttachmentRoleError as e:
            raise QueueError(e.status, e.code, e.message) from None
    elif source_id:
        got = chat_svc.load_source(st, s, user.id, source_id)
        if got is None or got[0]["kind"] != "image":
            raise QueueError(422, "asset_missing", "The starting picture for this job is no longer in your library.")
    for rid in ref_ids:
        got = chat_svc.load_source(st, s, user.id, rid)
        if got is None or got[0]["kind"] != "image":
            raise QueueError(422, "asset_missing", "A reference picture for this job is no longer in your library.")

    # Re-validate against current model/org limits (e.g., if max seconds changed since original submission).
    reval_body = dict(raw_params)
    res_prev = reval_body.pop("_res", None)
    if orig.kind == "video" and isinstance(res_prev, dict) and res_prev.get("quality") and res_prev.get("aspect"):   # a picture has no quality tier to carry over
        reval_body.setdefault("quality", res_prev["quality"])
        reval_body.setdefault("aspect", res_prev["aspect"])
        reval_body.setdefault("enhance_2k", bool(res_prev.get("enhance_2k")))
    if ref_ids:
        reval_body["references"] = ref_ids
    vmax = st.settings.value_for(s, "media.video_max_seconds", principal)
    try:
        validated = media_svc.validate_params(orig.kind, m, reval_body, vmax)
    except media_svc.ParamError as e:
        raise QueueError(422, "invalid", str(e)) from None

    days = st.settings.value_for(s, "privacy.chat_retention_days", principal)
    expires = time.time() + days * 86400 if days and days > 0 else None
    return enqueue(
        st, s, user, orig.kind, m, b, validated, save, expires,
        source_id=source_id, references=ref_ids, media_attachments=media_atts or None, project_id=orig.project_id,
        origin=orig.origin or "experiments", retry_of=orig.id,
        extra_params={k: v for k, v in extra_params.items() if k not in ("res", "references", "source_id", "media_attachments")} or None,
    )


def recover_on_startup(st) -> dict[str, int]:
    """Reconcile persisted media queue rows after a server restart without ever re-submitting dispatched jobs."""
    cancelled = pending = active_dispatched = 0
    now = time.time()
    with st.db.session(write=True) as s:
        # Finalize any pending jobs whose cancellation was requested just before shutdown.
        for j in s.execute(
            select(MediaJob).where(
                MediaJob.status == "queued",
                MediaJob.remote_id == None,  # noqa: E711
                MediaJob.cancel_requested == True,  # noqa: E712
            )
        ).scalars().all():
            j.status, j.finished_at, j.progress_text, j.queue_position = "cancelled", now, "Cancelled", None
            cancelled += 1
        pending = s.execute(
            select(func.count()).select_from(MediaJob).where(
                MediaJob.status == "queued",
                MediaJob.remote_id == None,  # noqa: E711
            )
        ).scalar() or 0
        active_dispatched = s.execute(
            select(func.count()).select_from(MediaJob).where(
                MediaJob.status.in_(media_svc.ACTIVE),
                MediaJob.remote_id != None,  # noqa: E711
            )
        ).scalar() or 0
        recalculate_positions(s)
    if pending or active_dispatched or cancelled:
        log.info("media queue startup recovery: %d pending, %d active dispatched, %d cancelled",
                 pending, active_dispatched, cancelled)
    kick(st)
    return {"pending": pending, "active_dispatched": active_dispatched, "cancelled": cancelled}


async def _backend_gate(ad, concurrency: int) -> tuple[bool, str]:
    """Check whether the backend/GPU can safely accept a new job right now (respecting DGX Spark memory & single-GPU)."""
    if not hasattr(ad, "status"):
        return True, ""
    try:
        info = await ad.status()
    except Exception:  # noqa: BLE001
        return True, ""
    if not isinstance(info, dict):
        return True, ""
    worker = info.get("worker") or {}
    if worker.get("alive") is False:
        return False, "Waiting for media engine (ComfyUI unreachable)"
    # On single-GPU (concurrency == 1), also respect work started by another instance sharing the same Spark engine.
    jobs = info.get("jobs") or {}
    running_remote = int(jobs.get("running") or 0)
    if concurrency <= 1 and (worker.get("busy") or running_remote >= 1):
        return False, "Waiting for GPU (another generation is running)"
    mem = info.get("memory") or {}
    avail_mb = mem.get("available_mb")
    if isinstance(avail_mb, (int, float)) and avail_mb > 0 and avail_mb < MIN_FREE_MEMORY_MB and worker.get("busy"):
        return False, f"Waiting for GPU memory ({int(avail_mb)} MB available)"
    return True, ""


def _set_waiting_text(st, backend_id: str, text: str) -> None:
    with st.db.session(write=True) as s:
        rows = s.execute(
            select(MediaJob).where(
                MediaJob.backend_id == backend_id,
                MediaJob.status == "queued",
                MediaJob.remote_id == None,  # noqa: E711
                MediaJob.cancel_requested == False,  # noqa: E712
            )
        ).scalars().all()
        for j in rows:
            j.progress_text = text[:300]
        recalculate_positions(s, backend_id)


async def dispatch_once(st) -> int:
    """Dispatch pending queued jobs up to each backend's configured concurrency limit. Safe to call concurrently."""
    lock = _dispatch_lock(st)
    if lock.locked():
        return 0
    # Nothing waiting to be dispatched (the usual case): no write transaction. The write below waits for the database's write
    # gate on the event loop, and a request handler that holds the gate needs the event loop to finish (see film_engine.tick_once).
    with st.db.session() as s:
        if s.execute(select(MediaJob.id).where(MediaJob.status == "queued", MediaJob.remote_id == None).limit(1)).first() is None:  # noqa: E711
            return 0
    dispatched = 0
    async with lock:
        # 1. Finalize any pending jobs that were cancelled before dispatch.
        with st.db.session(write=True) as s:
            for j in s.execute(
                select(MediaJob).where(
                    MediaJob.status == "queued",
                    MediaJob.remote_id == None,  # noqa: E711
                    MediaJob.cancel_requested == True,  # noqa: E712
                )
            ).scalars().all():
                j.status, j.finished_at, j.progress_text, j.queue_position = "cancelled", time.time(), "Cancelled", None
            backend_ids = list(
                dict.fromkeys(
                    s.execute(
                        select(MediaJob.backend_id).where(
                            MediaJob.status == "queued",
                            MediaJob.remote_id == None,  # noqa: E711
                            MediaJob.cancel_requested == False,  # noqa: E712
                        ).order_by(MediaJob.queue_order.asc(), MediaJob.created_at.asc())
                    ).scalars()
                )
            )
            concurrency = max(1, int(st.settings.deployment(s, "media.generation_concurrency") or 1))

        for bid in backend_ids:
            while True:
                with st.db.session() as s:
                    active_dispatched = s.execute(
                        select(func.count()).select_from(MediaJob).where(
                            MediaJob.backend_id == bid,
                            MediaJob.status.in_(media_svc.ACTIVE),
                            MediaJob.remote_id != None,  # noqa: E711
                        )
                    ).scalar() or 0
                    if active_dispatched >= concurrency:
                        recalculate_positions_in_tx = True
                        break
                    candidates = list(s.execute(
                        select(MediaJob).where(
                            MediaJob.backend_id == bid,
                            MediaJob.status == "queued",
                            MediaJob.remote_id == None,  # noqa: E711
                            MediaJob.cancel_requested == False,  # noqa: E712
                        ).order_by(MediaJob.queue_order.asc(), MediaJob.created_at.asc(), MediaJob.id.asc()).limit(25)
                    ).scalars())
                    nxt = None
                    failed_dep_ids: list[tuple[str, str]] = []
                    for cand in candidates:
                        c_dec = _decode_request(st, cand) if (cand.request_enc or cand.prompt_enc) else None
                        dep_id = ((c_dec or {}).get("extra_params") or {}).get("depends_on_job_id")
                        if dep_id:
                            parent = s.get(MediaJob, dep_id)
                            if parent is None or parent.status in ("failed", "cancelled"):
                                failed_dep_ids.append((cand.id, f"Dependency job {dep_id} did not complete ({parent.status if parent else 'missing'})."))
                                continue
                            if parent.status != "completed":
                                continue
                        nxt = cand
                        break
                    if failed_dep_ids:
                        pass
                    if nxt is None and not failed_dep_ids:
                        recalculate_positions_in_tx = False
                        break
                    if nxt is None:
                        recalculate_positions_in_tx = True
                        b = m = decoded = None
                        job_id = user_id = kind = origin = last_ok = None
                    else:
                        b = s.get(Backend, bid)
                        m = s.get(Model, nxt.model_id)
                        job_id, user_id, kind, origin, last_ok = nxt.id, nxt.user_id, nxt.kind, nxt.origin, nxt.last_ok
                        req_enc = nxt.request_enc or st.__dict__.get("media_ephemeral_req", {}).get(job_id)
                        decoded = _decode_request(st, nxt) if req_enc or nxt.prompt_enc else None
                for f_jid, f_msg in failed_dep_ids:
                    media_svc._finish(st, f_jid, "failed", f_msg)
                if nxt is None:
                    break
                if b is None or m is None:
                    media_svc._finish(st, job_id, "failed", "The model or inference backend was removed before this job could start.")
                    continue
                if concurrency <= 1 and media_post.any_active(st):
                    _set_waiting_text(st, bid, "Waiting for GPU (post-processing in progress)")
                    recalculate_positions_in_tx = False
                    break
                ad = adapter_for(b, st)
                ok_gate, gate_reason = await _backend_gate(ad, concurrency)
                if not ok_gate:
                    _set_waiting_text(st, bid, gate_reason)
                    recalculate_positions_in_tx = False
                    break
                if not decoded or not (decoded.get("params") or {}).get("prompt"):
                    media_svc._finish(st, job_id, "failed", "The queued request payload is missing and cannot be dispatched.")
                    continue

                ok_sub = await _dispatch_job(st, job_id, user_id, kind, m, b, ad, decoded, origin, last_ok)
                if ok_sub == "dispatched":
                    dispatched += 1
                    st.__dict__.get("media_ephemeral_req", {}).pop(job_id, None)
                    continue
                if ok_sub == "failed":
                    # Failure isolation: immediately try the next pending job in the queue!
                    st.__dict__.get("media_ephemeral_req", {}).pop(job_id, None)
                    continue
                # Transient wait (unreachable backend): stop dispatching to this backend until next tick.
                recalculate_positions_in_tx = False
                break
            if recalculate_positions_in_tx:
                with st.db.session(write=True) as s:
                    recalculate_positions(s, bid)
    return dispatched


async def _dispatch_job(st, job_id: str, user_id: str, kind: str, m: Model, b: Backend, ad, decoded: dict,
                        origin: str | None, last_ok: float) -> str:
    """Upload any referenced assets and submit one queued job to its backend. Returns 'dispatched' | 'failed' | 'wait'."""
    params = dict(decoded.get("params") or {})
    res = params.pop("_res", None)
    source_id = decoded.get("source_id")
    ref_ids = list(decoded.get("references") or [])
    media_atts = list(decoded.get("media_attachments") or [])
    real = m.real_id.split(":", 1)[1] if ":" in m.real_id else m.real_id

    # Mark visibly that dispatch has started (still remote_id=None until submit succeeds).
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is None or j.status != "queued" or j.cancel_requested:
            return "failed"
        j.progress_text = "Starting on media engine…"

    try:
        from . import chat_svc, video_attachments
        if media_atts and kind == "video":
            eng_fields = await video_attachments.upload_for_engine(st, user_id, m, ad, media_atts, res_block=res)
            if res and res.get("source_fit"):
                media_post.update_res(st, job_id, source_fit=res["source_fit"])
            params.update(eng_fields)
        elif source_id:
            with st.db.session() as s:
                src = chat_svc.load_source(st, s, user_id, source_id)
            if src is None or src[0]["kind"] != "image":
                media_svc._finish(st, job_id, "failed", "The starting picture was removed from your library before this job started.")
                return "failed"
            sdata, smime = src[1], src[0]["mime"]
            if res and res.get("aspect"):
                sdata, smime, fit = await media_post.fit_source(st, sdata, smime, res["aspect"], res.get("native"))
                res["source_fit"] = fit
                media_post.update_res(st, job_id, source_fit=fit)
            up_id = await ad.media_upload(sdata, smime, "source." + smime.split("/")[-1])
            params["reference_image" if kind == "image" else "start_image"] = up_id

        if ref_ids:
            uploaded: list[str] = []
            for n, rid in enumerate(ref_ids):
                with st.db.session() as s:
                    got = chat_svc.load_source(st, s, user_id, rid)
                if got is None or got[0]["kind"] != "image":
                    media_svc._finish(st, job_id, "failed", "A reference picture was removed from your library before this job started.")
                    return "failed"
                uploaded.append(await ad.media_upload(got[1], got[0]["mime"], f"reference-{n + 1}." + got[0]["mime"].split("/")[-1]))
            params["extra_references"] = uploaded

        # Check cancellation right before submitting to the engine.
        with st.db.session() as s:
            j = s.get(MediaJob, job_id)
            if j is None or j.status != "queued" or j.cancel_requested:
                media_svc._finish(st, job_id, "cancelled")
                return "failed"

        remote = await ad.media_submit(
            kind,
            {**params, "model": real},
            job_id,
            **({"title": f"{origin} {kind}"} if origin else {}),
        )
    except AdapterError as e:
        if e.kind == "unreachable":
            if time.time() - last_ok > media_svc.UNREACHABLE_GIVE_UP_S:
                media_svc._finish(st, job_id, "failed", f"The inference backend has not answered for {media_svc.UNREACHABLE_GIVE_UP_S // 60} minutes.")
                return "failed"
            with st.db.session(write=True) as s:
                j = s.get(MediaJob, job_id)
                if j and j.status == "queued":
                    j.progress_text = "Waiting for media engine"
            return "wait"
        media_svc._finish(st, job_id, "failed", str(e))
        return "failed"
    except Exception as e:  # noqa: BLE001
        log.exception("failed to dispatch queued media job %s", job_id)
        media_svc._finish(st, job_id, "failed", f"Could not start generation: {e}")
        return "failed"

    cancel_remote = False
    with st.db.session(write=True) as s:
        j = s.get(MediaJob, job_id)
        if j is None or j.status != "queued" or j.cancel_requested:
            cancel_remote = True
        else:
            j.remote_id = remote
            j.queue_position = None
            j.last_ok = time.time()
            j.progress_text = "Queued on media engine"
            recalculate_positions(s, b.id)

    if cancel_remote:
        with contextlib.suppress(AdapterError):
            await ad.media_cancel(remote)
        media_svc._finish(st, job_id, "cancelled")
        return "failed"

    return "dispatched"
