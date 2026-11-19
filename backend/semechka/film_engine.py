"""Durable DAG execution engine, resource-aware scheduler, automated QC, last-frame chaining, and final MP4 assembly
for the Semechka Video Studio AI Film Orchestrator."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import time
import types
from pathlib import Path
from typing import Any

from sqlalchemy import select

from . import editor_render as er
from . import film_registry as freg
from . import media_lib, media_queue, media_svc
from .media_models import MediaAsset, MediaJob
from .models import Backend, Model, User
from .models_editor import EditorProject
from .models_film import FilmNode, FilmProduction

log = logging.getLogger("semechka.film_engine")

ACTIVE_FILM_STATUSES = ("running", "assembling")
ACTIVE_NODE_STATUSES = ("queued", "running")


def _wake_event(st) -> asyncio.Event:
    ev = st.__dict__.get("film_engine_event")
    if ev is None:
        ev = st.__dict__["film_engine_event"] = asyncio.Event()
    return ev


def kick(st) -> None:
    ev = st.__dict__.get("film_engine_event")
    if ev is not None:
        with contextlib.suppress(RuntimeError):
            ev.set()


def _enc(st, obj: Any) -> str:
    return st.vault.encrypt(json.dumps(obj), "media")


def _dec(st, blob: str | None, default: Any) -> Any:
    if not blob:
        return default
    try:
        return json.loads(st.vault.decrypt(blob, "media"))
    except (ValueError, TypeError):
        return default


def materialize_production(
    st,
    s,
    *,
    user_id: str,
    project_id: str,
    brief: str,
    plan: dict[str, Any],
    auto_start: bool = False,
) -> FilmProduction:
    """Persist a validated, normalized production plan as a FilmProduction + FilmNode DAG."""
    now = time.time()
    film = FilmProduction(
        user_id=user_id,
        project_id=project_id,
        title=str(plan.get("title") or "Untitled Film")[:160],
        status="running" if auto_start else "planned",
        target_duration_s=float(plan.get("target_duration_s") or 30.0),
        aspect=str(plan.get("aspect") or "16:9"),
        resolution=str(plan.get("resolution") or "768p"),
        speed_pref=str(plan.get("speed_pref") or "balanced"),
        model_policy=str(plan.get("model_policy") or "auto"),
        planner_model=str(plan.get("planner_model") or ""),
        brief_enc=st.vault.encrypt(brief.strip(), "media"),
        plan_enc=_enc(st, {
            "continuity_bible": plan.get("continuity_bible") or {},
            "user_references": plan.get("user_references") or {},
            "estimates": plan.get("estimates") or {},
            "validation_history": plan.get("validation_history") or [],
            "planned_duration_s": plan.get("planned_duration_s") or plan.get("target_duration_s") or 30.0,
        }),
        created_at=now,
        updated_at=now,
    )
    s.add(film)
    s.flush()

    seq = 0
    # 1. Reference image nodes
    for ref in plan.get("references") or []:
        seq += 1
        node = FilmNode(
            film_id=film.id,
            node_key=str(ref["id"]),
            node_type="reference_image",
            seq=seq,
            title=str(ref.get("label") or ref["id"])[:160],
            status="pending",
            model_id=ref.get("model_id"),
            model_real_id=ref.get("model_real_id"),
            mode=ref.get("mode") or "txt2img",
            depends_on_json=json.dumps(list(ref.get("depends_on") or [])),
            params_enc=_enc(st, {
                "prompt": ref.get("prompt") or "",
                "width": ref.get("width") or 1024,
                "height": ref.get("height") or 576,
                "model_alias": ref.get("model_alias") or ref.get("model_real_id") or "",
            }),
            resource_json=json.dumps({
                "est_vram_mb": int(ref.get("est_vram_mb") or 16000),
                "est_seconds": float(ref.get("est_seconds") or 20.0),
            }),
        )
        s.add(node)

    # 2. Video shot nodes (with automatic CPU extract_last_frame nodes when chained from previous shot)
    shot_keys: list[str] = []
    prev_shot_key: str | None = None
    for sh in plan.get("shots") or []:
        deps: list[str] = []
        src_ref = sh.get("source_ref")
        ref_ids = list(sh.get("reference_ids") or [])
        chain_prev = bool(sh.get("chain_from_prev_last_frame")) and prev_shot_key is not None

        if chain_prev and prev_shot_key:
            frame_key = f"frame_{prev_shot_key}"
            seq += 1
            s.add(FilmNode(
                film_id=film.id,
                node_key=frame_key,
                node_type="extract_last_frame",
                seq=seq,
                title=f"Extract last frame of {prev_shot_key}",
                status="pending",
                depends_on_json=json.dumps([prev_shot_key]),
                params_enc=_enc(st, {"source_shot_key": prev_shot_key}),
                resource_json=json.dumps({"est_vram_mb": 0, "est_seconds": 1.0}),
            ))
            src_ref = frame_key
            deps.append(frame_key)

        if src_ref and not str(src_ref).startswith("user_ref_") and src_ref not in deps:
            deps.append(str(src_ref))
        for rid in ref_ids:
            if not str(rid).startswith("user_ref_") and rid not in deps:
                deps.append(str(rid))

        seq += 1
        skey = str(sh["id"])
        shot_keys.append(skey)
        s.add(FilmNode(
            film_id=film.id,
            node_key=skey,
            node_type="video_shot",
            seq=seq,
            title=str(sh.get("title") or skey)[:160],
            status="pending",
            model_id=sh.get("model_id"),
            model_real_id=sh.get("model_real_id"),
            mode=sh.get("mode") or "t2v",
            depends_on_json=json.dumps(deps),
            params_enc=_enc(st, {
                "prompt": sh.get("prompt") or "",
                "negative_prompt": sh.get("negative_prompt") or "",
                "duration_s": float(sh.get("duration_s") or 5.0),
                "width": int(sh.get("width") or 864),
                "height": int(sh.get("height") or 480),
                "fps": int(sh.get("fps") or 24),
                "speed": sh.get("speed"),
                "camera": sh.get("camera") or "",
                "transition_in": sh.get("transition_in") or "cut",
                "source_ref": src_ref,
                "reference_ids": ref_ids,
                "chain_from_prev_last_frame": chain_prev,
                "rationale": sh.get("rationale") or "",
                "model_alias": sh.get("model_alias") or sh.get("model_real_id") or "",
            }),
            resource_json=json.dumps({
                "est_vram_mb": int(sh.get("est_vram_mb") or 24000),
                "est_seconds": float(sh.get("est_seconds") or 60.0),
            }),
        ))
        prev_shot_key = skey

    # 3. Final assembly node
    seq += 1
    s.add(FilmNode(
        film_id=film.id,
        node_key="assemble",
        node_type="assemble",
        seq=seq,
        title="Assemble Final Film MP4",
        status="pending",
        depends_on_json=json.dumps(shot_keys),
        params_enc=_enc(st, {"aspect": film.aspect, "resolution": film.resolution}),
        resource_json=json.dumps({"est_vram_mb": 0, "est_seconds": 5.0}),
    ))
    s.flush()
    if auto_start:
        kick(st)
    return film


def production_out(st, s, film: FilmProduction, *, include_nodes: bool = True) -> dict[str, Any]:
    meta = _dec(st, film.plan_enc, {})
    brief = ""
    if film.brief_enc:
        with contextlib.suppress(ValueError, TypeError):
            brief = st.vault.decrypt(film.brief_enc, "media")
    nodes = list(
        s.execute(select(FilmNode).where(FilmNode.film_id == film.id).order_by(FilmNode.seq.asc())).scalars()
    )
    job_ids = [n.media_job_id for n in nodes if n.media_job_id]
    jobs_by_id: dict[str, MediaJob] = {}
    if job_ids:
        for j in s.execute(select(MediaJob).where(MediaJob.id.in_(job_ids))).scalars():
            jobs_by_id[j.id] = j

    counts = {"total": len(nodes), "completed": 0, "running": 0, "queued": 0, "pending": 0, "failed": 0, "cancelled": 0}
    node_list: list[dict[str, Any]] = []
    for n in nodes:
        counts[n.status] = counts.get(n.status, 0) + 1
        if include_nodes:
            params = _dec(st, n.params_enc, {})
            res = {}
            with contextlib.suppress(ValueError, TypeError):
                res = json.loads(n.resource_json or "{}")
            qc = {}
            with contextlib.suppress(ValueError, TypeError):
                qc = json.loads(n.qc_json or "{}")
            deps = []
            with contextlib.suppress(ValueError, TypeError):
                deps = json.loads(n.depends_on_json or "[]")
            mj = jobs_by_id.get(n.media_job_id) if n.media_job_id else None
            node_list.append({
                "id": n.id,
                "node_key": n.node_key,
                "node_type": n.node_type,
                "seq": n.seq,
                "title": n.title,
                "status": n.status,
                "model_id": n.model_id,
                "model_real_id": n.model_real_id,
                "model_alias": params.get("model_alias") or n.model_real_id,
                "mode": n.mode,
                "depends_on": deps,
                "params": params,
                "resource": res,
                "media_job_id": n.media_job_id,
                "progress": mj.progress if mj else (1.0 if n.status == "completed" else None),
                "progress_text": mj.progress_text if mj else "",
                "output_asset_id": n.output_asset_id,
                "qc": qc,
                "retries": n.retries,
                "error": n.error,
                "started_at": n.started_at,
                "finished_at": n.finished_at,
            })

    out: dict[str, Any] = {
        "id": film.id,
        "project_id": film.project_id,
        "title": film.title,
        "brief": brief,
        "status": film.status,
        "target_duration_s": film.target_duration_s,
        "planned_duration_s": meta.get("planned_duration_s") or film.target_duration_s,
        "measured_duration_s": film.measured_duration_s,
        "aspect": film.aspect,
        "resolution": film.resolution,
        "speed_pref": film.speed_pref,
        "model_policy": film.model_policy,
        "planner_model": film.planner_model,
        "continuity_bible": meta.get("continuity_bible") or {},
        "estimates": meta.get("estimates") or {},
        "validation_history": meta.get("validation_history") or [],
        "output_asset_id": film.output_asset_id,
        "error": film.error,
        "counts": counts,
        "created_at": film.created_at,
        "updated_at": film.updated_at,
        "finished_at": film.finished_at,
    }
    if include_nodes:
        out["nodes"] = node_list
    return out


def recover_on_startup(st) -> int:
    """Resume interrupted films cleanly after a service restart without ever duplicating completed nodes."""
    recovered = 0
    with st.db.session(write=True) as s:
        # Any CPU node (extract_last_frame or assemble) left running when the server stopped resets to pending
        for n in s.execute(
            select(FilmNode).where(
                FilmNode.node_type.in_(("extract_last_frame", "assemble")),
                FilmNode.status == "running",
            )
        ).scalars().all():
            n.status = "pending"
            recovered += 1
        # Any film left in 'assembling' resumes
        for f in s.execute(select(FilmProduction).where(FilmProduction.status == "assembling")).scalars().all():
            f.status = "running"
            recovered += 1
    if recovered:
        log.info("film orchestrator startup recovery: resumed %d interrupted task(s)", recovered)
        kick(st)
    return recovered


def _run_node_qc(st, asset: MediaAsset, planned_dur: float | None = None) -> dict[str, Any]:
    """Automated lightweight quality control on a completed generated asset (duration, decode integrity, frame variance)."""
    flags: list[str] = []
    measured_dur = float(asset.duration or 0.0)
    w = int(asset.width or 0)
    h = int(asset.height or 0)
    if asset.size <= 0:
        flags.append("empty_file")
    if w < 128 or h < 128:
        flags.append(f"low_resolution:{w}x{h}")

    if asset.kind == "video":
        if measured_dur <= 0.15:
            flags.append("missing_or_zero_duration")
        elif planned_dur and planned_dur > 0:
            delta = abs(measured_dur - planned_dur)
            if delta > max(1.2, planned_dur * 0.35):
                flags.append(f"duration_mismatch:{measured_dur:.2f}s_vs_{planned_dur:.2f}s")

        # Quick black/corrupt frame check on midpoint frame via ffmpeg
        ff = media_lib.ffbin("ffmpeg")
        if ff:
            try:
                with media_lib.materialise(st, [asset]) as opened:
                    fh, *_ = opened[0]
                    fh.close()
                    mid_t = max(0.05, measured_dur * 0.5)
                    raw = subprocess.check_output(
                        [
                            ff, "-nostdin", "-v", "error", "-ss", f"{mid_t:.3f}", "-i", f"file:{fh.name}",
                            "-frames:v", "1", "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
                        ],
                        timeout=15,
                    )
                    if len(raw) >= 64 * 36:
                        mean = sum(raw) / len(raw)
                        var = sum((b - mean) ** 2 for b in raw) / len(raw)
                        if var < 4.0:
                            flags.append("near_blank_frame")
            except Exception as exc:  # noqa: BLE001
                flags.append(f"decode_probe_warn:{str(exc)[:80]}")

    return {
        "ok": len(flags) == 0,
        "width": w,
        "height": h,
        "measured_duration_s": round(measured_dur, 3) if asset.kind == "video" else None,
        "planned_duration_s": round(planned_dur, 3) if planned_dur else None,
        "flags": flags,
        "checked_at": time.time(),
    }


async def _exec_extract_last_frame(st, film_id: str, node_id: str) -> None:
    """CPU-only FFmpeg task: extract the final frame of a completed video shot into a Library image MediaAsset."""
    with st.db.session(write=True) as s:
        film = s.get(FilmProduction, film_id)
        node = s.get(FilmNode, node_id)
        if not film or not node or node.status != "pending":
            return
        params = _dec(st, node.params_enc, {})
        src_key = params.get("source_shot_key")
        parent = s.execute(select(FilmNode).where(FilmNode.film_id == film_id, FilmNode.node_key == src_key)).scalar_one_or_none()
        if not parent or not parent.output_asset_id:
            node.status, node.error = "failed", "Parent video shot output not found."
            return
        parent_asset = s.get(MediaAsset, parent.output_asset_id)
        if not parent_asset:
            node.status, node.error = "failed", "Parent video asset missing from Library."
            return
        s.expunge(parent_asset)
        node.status = "running"
        node.started_at = time.time()
        user_id = film.user_id

    try:
        ff, _ = media_lib.need_ffmpeg()
        with media_lib.scratch(st, False) as tmp, media_lib.materialise(st, [parent_asset]) as opened:
            fh, *_ = opened[0]
            fh.close()
            frame_png = tmp / "last_frame.png"
            cmd = [
                ff, "-nostdin", "-loglevel", "error",
                "-sseof", "-0.12", "-i", f"file:{fh.name}",
                "-update", "1", "-frames:v", "1", "-y", str(frame_png),
            ]
            code, err = await media_lib.run(cmd, timeout=30)
            if code != 0 or not frame_png.exists() or frame_png.stat().st_size == 0:
                raise RuntimeError(f"FFmpeg last-frame extract failed: {(err or '')[-200:]}")
            pr = await media_lib.probe(frame_png, media_lib.Sniffed("image", "image/png", "png_pipe"), b"")
            thumb = tmp / "thumb.jpg"
            has_thumb = await media_lib.make_thumb(st, pr, frame_png, thumb)
            asset = await media_lib._store(
                st,
                user_id=user_id,
                name=f"frame_{src_key}.png",
                pr=pr,
                src=frame_png,
                size=frame_png.stat().st_size,
                thumb=thumb if has_thumb else None,
                ephemeral=False,
                expires_at=None,
                origin="studio",
                extra={"film_id": film_id, "source_shot": src_key},
            )
        with st.db.session(write=True) as s:
            node = s.get(FilmNode, node_id)
            if node:
                node.status = "completed"
                node.output_asset_id = asset["id"]
                node.finished_at = time.time()
                node.qc_json = json.dumps({"ok": True, "width": asset.get("width"), "height": asset.get("height"), "flags": []})
    except Exception as exc:  # noqa: BLE001
        log.warning("extract_last_frame %s failed: %s", node_id, exc)
        with st.db.session(write=True) as s:
            node = s.get(FilmNode, node_id)
            if node:
                node.status = "failed"
                node.error = str(exc)[:480]
                node.finished_at = time.time()
    finally:
        kick(st)


async def _exec_assemble_film(st, film_id: str, node_id: str) -> None:
    """Sync all completed shots into the linked Video Studio EditorProject timeline and render the final MP4."""
    with st.db.session(write=True) as s:
        film = s.get(FilmProduction, film_id)
        node = s.get(FilmNode, node_id)
        if not film or not node:
            return
        nodes = list(s.execute(select(FilmNode).where(FilmNode.film_id == film_id).order_by(FilmNode.seq.asc())).scalars())
        shots = [n for n in nodes if n.node_type == "video_shot"]
        refs = [n for n in nodes if n.node_type == "reference_image" and n.output_asset_id]
        if not shots or any(sh.status != "completed" or not sh.output_asset_id for sh in shots):
            node.status, node.error = "failed", "Not all video shots are completed yet."
            film.status, film.error = "failed", node.error
            return

        film.status = "assembling"
        film.updated_at = time.time()
        node.status = "running"
        node.started_at = time.time()

        user_id = film.user_id
        project_id = film.project_id
        title = film.title
        aspect = film.aspect
        res_tier = film.resolution

        # Load actual MediaAsset rows for every shot so we use MEASURED durations, never assumed ones
        shot_entries: list[tuple[FilmNode, dict, MediaAsset]] = []
        ref_ids = [r.output_asset_id for r in refs if r.output_asset_id]
        for sh in shots:
            a = s.get(MediaAsset, sh.output_asset_id)
            if a is None:
                node.status, node.error = "failed", f"Shot {sh.node_key} asset is missing from Library."
                film.status, film.error = "failed", node.error
                return
            s.expunge(a)
            shot_entries.append((sh, _dec(st, sh.params_enc, {}), a))

    try:
        # Build v2 EditorProject document with straight cinematic cuts by default & measured clip durations
        clips_doc: list[dict[str, Any]] = []
        media_ids: list[str] = list(ref_ids)
        infos: dict[str, dict[str, Any]] = {}
        objs: dict[str, MediaAsset] = {}

        for idx, (sh, sh_params, asset) in enumerate(shot_entries):
            dur = round(max(0.2, float(asset.duration or sh_params.get("duration_s") or 3.0)), 3)
            tr_in = str(sh_params.get("transition_in") or "cut").lower()
            transition = None
            if idx > 0 and tr_in in ("crossfade", "fadeblack"):
                transition = {"type": tr_in, "duration": min(0.5, round(dur * 0.25, 2))}
            clips_doc.append({
                "id": sh.node_key,
                "asset": asset.id,
                "kind": "video",
                "track": 0,
                "at": None,
                "start": 0.0,
                "end": dur,
                "volume": 1.0,
                "mute": False,
                "crop": None,
                "rotate": 0,
                "flip": False,
                "scale": 1.0,
                "x": 0.0,
                "y": 0.0,
                "opacity": 1.0,
                "transition": transition,
                "label": sh.title,
                "prompt": sh_params.get("prompt"),
                "model": sh_params.get("model_alias") or sh.model_real_id,
            })
            if asset.id not in media_ids:
                media_ids.append(asset.id)
            m = media_lib.meta_of(st, asset)
            infos[asset.id] = {
                "kind": asset.kind,
                "mime": asset.mime,
                "width": asset.width,
                "height": asset.height,
                "duration": asset.duration,
                "media": m.get("media") or {},
                "name": media_lib.display_name(m, asset.kind, asset.id),
            }
            objs[asset.id] = asset

        target_h = 1080 if res_tier == "1080p" else 720
        doc = {
            "v": 2,
            "clips": clips_doc,
            "texts": [],
            "audio_clips": [],
            "canvas": {"aspect": aspect if aspect in er.ASPECTS else "16:9", "fit": "cover", "fps": 24, "bg": "#000000"},
            "volume": 1.0,
            "media_ids": media_ids,
            "export_preset": {"height": target_h, "format": "mp4", "quality": "standard", "fps": 24, "enhance_2k": False},
        }

        # Sync the assembled timeline directly into the linked Video Studio EditorProject
        with st.db.session(write=True) as s:
            ep = s.get(EditorProject, project_id)
            if ep and ep.user_id == user_id:
                ep.title = title[:120]
                ep.doc_enc = st.vault.encrypt(json.dumps(doc), "media")
                ep.version += 1
                ep.updated_at = time.time()

        # Render final MP4 using Video Studio's battle-tested FFmpeg pipeline
        ff, _ = media_lib.need_ffmpeg()
        req = types.SimpleNamespace(height=target_h, format="mp4", quality="standard", fps=24)
        plan = er.plan_timeline(doc, infos, req)
        order = list(objs)
        with media_lib.scratch(st, False) as tmp, media_lib.materialise(st, [objs[a] for a in order]) as opened:
            paths = {}
            for aid, (fh, *_r) in zip(order, opened):
                fh.close()
                paths[aid] = Path(fh.name)
            out_mp4 = tmp / "film_final.mp4"
            cmd = er.build_command(ff, plan, paths, req, out_mp4, tmp_dir=tmp)
            code, err = await media_lib.run(cmd, timeout=max(300, int(plan["total"] * 20)))
            if code != 0 or not out_mp4.exists() or out_mp4.stat().st_size == 0:
                raise RuntimeError(f"FFmpeg assembly failed: {(err or '')[-300:]}")
            pr = await media_lib.probe(out_mp4, media_lib.Sniffed("video", "video/mp4", "mov,mp4,m4a,3gp,3g2,mj2"), b"")
            thumb = tmp / "thumb.jpg"
            has_thumb = await media_lib.make_thumb(st, pr, out_mp4, thumb)
            asset = await media_lib._store(
                st,
                user_id=user_id,
                name=media_lib.clean_name(f"{title}.mp4", "video"),
                pr=pr,
                src=out_mp4,
                size=out_mp4.stat().st_size,
                thumb=thumb if has_thumb else None,
                ephemeral=False,
                expires_at=None,
                origin="export",
                extra={
                    "film_id": film_id,
                    "edit": {
                        "project": project_id,
                        "clips": len(clips_doc),
                        "size": [pr.width, pr.height],
                        "fps": 24,
                        "orchestrated_film": True,
                    },
                },
            )
            measured_final_dur = round(float(pr.duration or plan["total"]), 3)

        with st.db.session(write=True) as s:
            film = s.get(FilmProduction, film_id)
            node = s.get(FilmNode, node_id)
            if node:
                node.status = "completed"
                node.output_asset_id = asset["id"]
                node.finished_at = time.time()
                node.qc_json = json.dumps({
                    "ok": True,
                    "width": pr.width,
                    "height": pr.height,
                    "measured_duration_s": measured_final_dur,
                    "flags": [],
                })
            if film:
                film.status = "completed"
                film.output_asset_id = asset["id"]
                film.measured_duration_s = measured_final_dur
                film.error = None
                film.finished_at = time.time()
                film.updated_at = time.time()
    except Exception as exc:  # noqa: BLE001
        log.exception("Film assembly %s failed", film_id)
        with st.db.session(write=True) as s:
            film = s.get(FilmProduction, film_id)
            node = s.get(FilmNode, node_id)
            if node:
                node.status = "failed"
                node.error = str(exc)[:480]
                node.finished_at = time.time()
            if film:
                film.status = "failed"
                film.error = str(exc)[:480]
                film.updated_at = time.time()
    finally:
        kick(st)


def _sync_media_jobs_for_film(st, s, film: FilmProduction, nodes: list[FilmNode]) -> bool:
    """Sync linked MediaJob statuses into FilmNodes and run automated QC on newly completed outputs."""
    changed = False
    for n in nodes:
        if not n.media_job_id or n.status not in ACTIVE_NODE_STATUSES:
            continue
        mj = s.get(MediaJob, n.media_job_id)
        if mj is None:
            continue
        if mj.status == "running" and n.status != "running":
            n.status = "running"
            n.started_at = n.started_at or time.time()
            changed = True
        elif mj.status == "completed":
            asset = s.execute(
                select(MediaAsset).where(MediaAsset.job_id == mj.id).order_by(MediaAsset.created_at.desc()).limit(1)
            ).scalar_one_or_none()
            if asset is not None:
                n.output_asset_id = asset.id
                n.status = "completed"
                n.finished_at = time.time()
                n.error = None
                params = _dec(st, n.params_enc, {})
                s.expunge(asset)
                qc = _run_node_qc(st, asset, planned_dur=params.get("duration_s") if n.node_type == "video_shot" else None)
                n.qc_json = json.dumps(qc)
                changed = True
            else:
                n.status = "failed"
                n.error = "Generation completed without producing a media asset."
                n.finished_at = time.time()
                changed = True
        elif mj.status in ("failed", "cancelled"):
            err = mj.error or ("Cancelled" if mj.status == "cancelled" else "Generation failed.")
            if mj.status == "failed" and n.retries < 1:
                # Automatic single retry without discarding any completed shots
                n.retries += 1
                n.status = "pending"
                n.media_job_id = None
                n.error = f"Auto-retrying after error: {err[:300]}"
                changed = True
            else:
                n.status = "cancelled" if mj.status == "cancelled" else "failed"
                n.error = err[:480]
                n.finished_at = time.time()
                changed = True
    return changed


def _enqueue_gpu_node(st, s, film: FilmProduction, node: FilmNode, nodes_by_key: dict[str, FilmNode]) -> bool:
    """Resolve parent asset dependencies and enqueue one reference_image or video_shot into Semechka's media_queue."""
    user = s.get(User, film.user_id)
    m = s.get(Model, node.model_id) if node.model_id else None
    b = s.get(Backend, m.backend_id) if m else None
    if user is None or m is None or b is None:
        node.status = "failed"
        node.error = "Assigned model or backend is no longer available."
        return False

    meta = _dec(st, film.plan_enc, {})
    user_refs: dict[str, str] = meta.get("user_references") or {}
    params = _dec(st, node.params_enc, {})

    def _resolve_ref(key: str | None) -> str | None:
        if not key:
            return None
        if key in user_refs:
            return user_refs[key]
        parent = nodes_by_key.get(key)
        if parent and parent.output_asset_id:
            return parent.output_asset_id
        return None

    kind = "image" if node.node_type == "reference_image" else "video"
    source_id: str | None = None
    ref_asset_ids: list[str] = []

    if kind == "video":
        mode = (node.mode or "t2v").lower()
        if mode == "i2v":
            source_id = _resolve_ref(params.get("source_ref"))
        elif mode in ("r2v", "flf"):
            ref_asset_ids = [aid for rid in (params.get("reference_ids") or []) if (aid := _resolve_ref(rid))]
            if mode == "flf" and not ref_asset_ids:
                source_id = _resolve_ref(params.get("source_ref"))
    else:
        deps = json.loads(node.depends_on_json or "[]")
        if (node.mode or "txt2img") != "txt2img" and deps:
            resolved = [aid for d in deps if (aid := _resolve_ref(d))]
            if resolved:
                source_id = resolved[0]
                ref_asset_ids = resolved[1:]

    raw_body: dict[str, Any] = {
        "prompt": str(params.get("prompt") or film.title),
        "width": int(params.get("width") or (864 if kind == "video" else 1024)),
        "height": int(params.get("height") or (480 if kind == "video" else 576)),
    }
    if params.get("negative_prompt"):
        raw_body["negative_prompt"] = params["negative_prompt"]
    if kind == "video":
        raw_body["seconds"] = float(params.get("duration_s") or 5.0)
        if params.get("fps"):
            raw_body["fps"] = int(params["fps"])
        if params.get("speed") in ("fast", "quality"):
            raw_body["speed"] = params["speed"]
    if ref_asset_ids:
        raw_body["references"] = ref_asset_ids

    vmax = st.settings.deployment(s, "media.video_max_seconds")
    try:
        validated = media_svc.validate_params(kind, m, raw_body, vmax)
    except media_svc.ParamError as exc:
        # Relax width/height to model defaults if a resolution changed after model update
        raw_body.pop("width", None)
        raw_body.pop("height", None)
        try:
            validated = media_svc.validate_params(kind, m, raw_body, vmax)
        except media_svc.ParamError as exc2:
            node.status = "failed"
            node.error = f"Parameter validation failed: {exc2}"
            return False

    jid = media_queue.enqueue(
        st,
        s,
        user,
        kind,
        m,
        b,
        validated,
        save=True,
        expires_at=None,
        source_id=source_id,
        references=ref_asset_ids or None,
        project_id=film.project_id,
        origin="studio",
        extra_params={"film_id": film.id, "node_key": node.node_key},
    )
    node.media_job_id = jid
    node.status = "queued"
    node.error = None
    return True


async def tick_once(st) -> int:
    """Advance every active FilmProduction by one scheduling step. Safe to call repeatedly."""
    dispatched = 0
    bg_tasks: list[asyncio.Task] = []

    with st.db.session(write=True) as s:
        films = list(
            s.execute(
                select(FilmProduction).where(FilmProduction.status.in_(ACTIVE_FILM_STATUSES)).order_by(FilmProduction.created_at.asc())
            ).scalars()
        )
        # Track currently loaded models for model-locality batching
        loaded_model_ids = {
            m.id for m in s.execute(select(Model).where(Model.available == True)).scalars()  # noqa: E712
            if isinstance(m.meta, dict) and m.meta.get("loaded")
        }

        for film in films:
            nodes = list(
                s.execute(select(FilmNode).where(FilmNode.film_id == film.id).order_by(FilmNode.seq.asc())).scalars()
            )
            nodes_by_key = {n.node_key: n for n in nodes}

            # 1. Sync completed/failed MediaJobs
            if _sync_media_jobs_for_film(st, s, film, nodes):
                film.updated_at = time.time()

            # 2. Check if any node is currently active (queued/running)
            active_gpu = [n for n in nodes if n.node_type in ("reference_image", "video_shot") and n.status in ACTIVE_NODE_STATUSES]
            active_cpu = [n for n in nodes if n.node_type in ("extract_last_frame", "assemble") and n.status == "running"]

            # 3. Compute ready pending nodes (all depends_on completed)
            ready_nodes: list[FilmNode] = []
            for n in nodes:
                if n.status != "pending":
                    continue
                deps = json.loads(n.depends_on_json or "[]")
                if all(nodes_by_key.get(d) and nodes_by_key[d].status == "completed" for d in deps):
                    ready_nodes.append(n)

            # 4. Run CPU-bound extract_last_frame nodes immediately (even while GPU is busy!)
            for n in ready_nodes:
                if n.node_type == "extract_last_frame" and not any(c.id == n.id for c in active_cpu):
                    t = asyncio.get_running_loop().create_task(_exec_extract_last_frame(st, film.id, n.id))
                    bg_tasks.append(t)
                    dispatched += 1

            # 5. Schedule GPU nodes with model-locality batching (1 active GPU node per film into Semechka's media_queue)
            if not active_gpu:
                ready_gpu = [n for n in ready_nodes if n.node_type in ("reference_image", "video_shot")]
                if ready_gpu:
                    # Find last completed GPU node's model_id to prefer staying on the warm model
                    last_done = [n for n in nodes if n.node_type in ("reference_image", "video_shot") and n.status == "completed"]
                    last_mid = last_done[-1].model_id if last_done else None

                    def _sched_priority(n: FilmNode) -> tuple[int, int, int, int]:
                        # 0: reference images first (they unblock downstream video shots)
                        is_ref = 0 if n.node_type == "reference_image" else 1
                        # 1: prefer model already loaded in ComfyUI or matching previous completed node
                        warm = 0 if (n.model_id in loaded_model_ids or (last_mid and n.model_id == last_mid)) else 1
                        return (is_ref, warm, n.seq, 0)

                    ready_gpu.sort(key=_sched_priority)
                    chosen = ready_gpu[0]
                    if _enqueue_gpu_node(st, s, film, chosen, nodes_by_key):
                        dispatched += 1
                        film.updated_at = time.time()

            # 6. Trigger final assembly once all shots are completed
            asm = nodes_by_key.get("assemble")
            if asm and asm in ready_nodes and not active_cpu:
                t = asyncio.get_running_loop().create_task(_exec_assemble_film(st, film.id, asm.id))
                bg_tasks.append(t)
                dispatched += 1

            # 7. If nothing is active, nothing is ready, and some nodes failed -> mark film failed (keeping all completed shots!)
            if not active_gpu and not active_cpu and not ready_nodes:
                if any(n.status == "failed" for n in nodes):
                    first_err = next((n.error for n in nodes if n.status == "failed" and n.error), "One or more shots failed.")
                    film.status = "failed"
                    film.error = first_err[:480]
                    film.updated_at = time.time()

    if bg_tasks:
        bucket = st.__dict__.setdefault("film_bg_tasks", set())
        for t in bg_tasks:
            bucket.add(t)
            t.add_done_callback(bucket.discard)

    return dispatched


async def pump(st) -> None:
    """Background DAG scheduler loop for active AI Film productions."""
    ev = _wake_event(st)
    while True:
        try:
            await tick_once(st)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("film orchestrator pump tick failed")
        try:
            await asyncio.wait_for(ev.wait(), timeout=2.5)
        except asyncio.TimeoutError:
            pass
        finally:
            ev.clear()
