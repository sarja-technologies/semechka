"""3D Studio API (docs/STUDIO3D.md): the signed-in person's window onto the Spark's Studio3D service and photogrammetry service.

Session cookie + CSRF as every route. The services know nothing about people, so ownership lives in ``studio3d_jobs`` / ``studio3d_uploads`` /
``studio3d_projects``: someone else's id answers 404 exactly like a missing one (an administrator with ``admin.users.manage`` may read, and cancel, any job with
``scope=all``). Nothing a service returns is passed on unread: server paths are removed, statistics come from the service's own validation, and a status is
whatever it last reported. Downloads stream; the service credential never leaves the server."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from .. import studio3d_svc as svc
from ..deps import Ctx, abegin_write, current, mfa_required_for
from ..models import User, uid
from ..models_studio3d import Studio3DJob, Studio3DProject, Studio3DUpload
from ..studio3d_svc import Studio3DError

log = logging.getLogger("semechka.studio3d")
router = APIRouter(prefix="/api/studio3d")

JOBS_PER_HOUR = 24          # job creations per person per hour
UPLOADS_PER_HOUR = 80       # upload requests per person per hour
MAX_ACTIVE = 4              # queued or running jobs per person
MAX_PROJECT_PHOTOS = 200
RECON_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".heic", ".heif")
RECON_PRESETS = ("fast", "balanced", "maximum")
TYPE_LABEL = {"trellis2": "TRELLIS.2", "hunyuan21": "Hunyuan3D 2.1", "hunyuan2mv": "Hunyuan3D-2mv", "analyze_references": "Reference analysis", "refine": "Mesh clean-up",
              "export": "Mesh export", "uv": "UV unwrap", "scale": "Mesh scaling", "inspect": "Mesh inspection", "recon": "Photo reconstruction"}
MIME = {".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".obj": "text/plain; charset=utf-8", ".mtl": "text/plain; charset=utf-8", ".ply": "application/octet-stream",
        ".stl": "model/stl", ".fbx": "application/octet-stream", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
GENERATED = ("trellis2", "hunyuan21", "hunyuan2mv")
_status_cache: dict[str, Any] = {"t": 0.0, "v": None}


def _http(e: Studio3DError) -> HTTPException:
    return HTTPException(e.status, {"code": e.code, "message": e.message})


def _gate(ctx: Ctx) -> Ctx:
    a = svc.availability(ctx.st, ctx.s, ctx.principal)
    if not a["enabled"]:
        raise HTTPException(403, {"code": "studio3d_off", "message": a["reason"]})
    return ctx


def gated(ctx: Ctx = Depends(current)) -> Ctx:
    return _gate(ctx)


def _admin(ctx: Ctx) -> bool:
    """May this person read everyone's 3D jobs? Administrators who manage people, once MFA is in place where the organisation requires it."""
    return ctx.principal.can("admin.users.manage") and not (mfa_required_for(ctx) and not ctx.user.totp_enabled)


def _d(r: Studio3DJob) -> dict:
    return {c.name: getattr(r, c.name) for c in Studio3DJob.__table__.columns}


def _save(st, rid: str, fields: dict) -> None:
    with st.db.session(write=True) as s:
        r = s.get(Studio3DJob, rid)
        if r is not None:
            for k, v in fields.items():
                setattr(r, k, v)
            r.updated_at = time.time()


def _row(ctx: Ctx, rid: str, *, admin_ok: bool = True) -> dict:
    r = ctx.s.get(Studio3DJob, rid)
    if r is None or (r.person != ctx.user.id and not (admin_ok and _admin(ctx))) or (r.hidden and r.person == ctx.user.id):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    return _d(r)


def _own_upload(ctx: Ctx, uid_: str, kind: str) -> Studio3DUpload:
    u = ctx.s.get(Studio3DUpload, uid_) if isinstance(uid_, str) and len(uid_) < 64 else None
    if u is None or u.person != ctx.user.id or u.kind != kind:
        raise HTTPException(400, {"code": "unknown_upload", "message": "One of the files is not one of yours any more. Add it again."})
    return u


# ---- output ---------------------------------------------------------------------------------------------------------------------------------------------------------
def _provenance(d: dict) -> str:
    if d["kind"] == "recon":
        return "photos"
    if d["type"] in GENERATED:
        return "ai_estimate"
    if d["type"] == "analyze_references":
        return "ai_analysis"
    return "file"


def job_out(d: dict, *, detail: bool = False, names: dict | None = None, down: bool = False) -> dict:
    params = json.loads(d["params_json"] or "{}")
    result = json.loads(d["result_json"]) if d["result_json"] else None
    meshes = (result or {}).get("meshes") or []
    first = next((m for m in meshes if m.get("valid")), meshes[0] if meshes else None)
    o = {"id": d["id"], "kind": d["kind"], "type": d["type"], "label": TYPE_LABEL.get(d["type"], d["type"]), "title": d["title"], "status": d["status"], "stage": d["stage"],
         "progress": d["progress"], "wait_reason": d["wait_reason"], "error": d["error"], "created_at": d["created_at"], "finished_at": d["finished_at"] or None,
         "provenance": _provenance(d), "inputs": params.get("inputs", []), "settings": params.get("settings", {}), "service_down": down,
         "summary": ({k: first.get(k) for k in ("vertices", "faces", "textured_objects", "valid")} if first else None), "has_analysis": bool((result or {}).get("analysis"))}
    if d["finished_at"] and d["created_at"]:
        o["elapsed_s"] = max(0.0, d["finished_at"] - d["created_at"])
    if names is not None:
        o["person"] = names.get(d["person"], "")
    if detail:
        o["result"] = result
        o["recon"] = (result or {}).get("recon")
        o["stages"] = params.get("stages")
        o["parent"] = params.get("parent")
        o["view_file"] = (result or {}).get("view_file")
    return o


async def _refresh(ctx: Ctx, rows: list[dict]) -> bool:
    """Bring the rows that are not finished (and finished ones whose result was never read) up to date from the services. Returns True when a service could not be
    reached: the rows then keep what was stored, which the screen says."""
    st, cfg, down = ctx.st, ctx.st.cfg, False
    want = [r for r in rows if r["status"] not in svc.TERMINAL or (r["status"] == "succeeded" and not r["result_json"])]
    if not want:
        return False
    live_gen: dict[str, dict] = {}
    if any(r["kind"] == "gen" for r in want):
        try:
            for j in await svc.call(cfg, "gen", "GET", "/api/jobs", params={"limit": 200}):
                live_gen[j["id"]] = j
        except Studio3DError:
            down = True

    async def one(r: dict) -> None:
        nonlocal down
        f: dict | None = None
        try:
            if r["kind"] == "gen":
                live = live_gen.get(r["studio_job_id"])
                if live is None and not down:
                    live = await svc.call(cfg, "gen", "GET", "/api/jobs/" + r["studio_job_id"])
                if live is None:
                    return
                f = svc.fresh_fields(live, "gen")
                if f["status"] in ("succeeded", "failed"):
                    res = live.get("result")
                    if res is None and f["status"] == "succeeded":
                        res = (await svc.call(cfg, "gen", "GET", "/api/jobs/" + r["studio_job_id"])).get("result")
                    out = svc.result_out(res)
                    if out is not None:
                        f["result_json"] = json.dumps(out)
            else:
                live = svc.recon_view(await svc.call(cfg, "recon", "GET", "/api/jobs/" + r["studio_job_id"]))
                f = svc.fresh_fields(live, "recon")
                params = json.loads(r["params_json"] or "{}")
                params["stages"], params["run_id"] = live["stages"], live.get("run_id")
                f["params_json"] = json.dumps(params)
                if f["status"] == "succeeded" and not r["result_json"]:
                    f["result_json"] = json.dumps(await _recon_result(cfg, r["project_id"], live.get("run_id")))
        except Studio3DError as e:
            if e.code in ("service_unreachable", "studio3d_not_configured", "recon_not_configured", "studio3d_auth"):
                down = True
            elif e.status == 404 and r["status"] not in svc.TERMINAL:
                f = {"status": "failed", "error": "The service no longer knows this job.", "finished_at": time.time(), "wait_reason": ""}
        if f:
            await asyncio.to_thread(_save, st, r["id"], f)
            r.update(f)

    await asyncio.gather(*[_guard(one, r) for r in want])
    return down


async def _guard(fn, r):
    try:
        await fn(r)
    except Exception:  # noqa: BLE001  (a single job that cannot be refreshed never breaks the list)
        log.exception("studio3d refresh failed for %s", r.get("id"))


async def _recon_result(cfg, pid: str, run_id: str | None) -> dict:
    """What a finished photo reconstruction says about itself, taken from the service's own validation of the model, never from a guess."""
    m = await svc.call(cfg, "recon", "GET", f"/api/projects/{pid}/model", params={"run": run_id} if run_id else None)
    meta, val = m.get("meta") or {}, m.get("validation") or {}
    summ, layers, scale = val.get("summary") or {}, val.get("geometry_layers") or {}, val.get("scale") or {}
    files = [{"path": n, "bytes": f.get("bytes")} for n, f in (m.get("files") or {}).items() if n.lower().endswith(svc.FILE_EXT) and svc.REL_RE.match(n)]
    names = {f["path"] for f in files}
    glb = (meta.get("files") or {}).get("glb") or "model.glb"
    view = "model_preview.glb" if "model_preview.glb" in names else glb
    tex = summ.get("texture_sizes") or []
    status = summ.get("scale_status") or scale.get("status") or "unscaled"
    unit = meta.get("unit") or "arbitrary"
    if status == "calibrated_validated":
        label = "Measured: the scale was checked against a real measurement."
    elif unit == "m":
        label = "Scaled from a distance you gave. Not independently checked."
    else:
        label = "Unscaled: sizes are in arbitrary model units, not metres."
    mesh = {"path": glb, "bytes": (m.get("files") or {}).get(glb, {}).get("bytes"), "faces": summ.get("faces"), "size": meta.get("extent"),
            "watertight_objects": 1 if summ.get("watertight") else 0, "has_uv": bool(tex), "textured_objects": 1 if tex else 0, "valid": not meta.get("glb_error"),
            "problems": [svc.clean(meta["glb_error"], 200)] if meta.get("glb_error") else [], "channels": ["baseColor"] if tex else []}
    frac = lambda k: (layers.get(k) or {}).get("fraction")  # noqa: E731
    recon = {"scale": {"status": status, "unit": unit, "label": label, "validated": status == "calibrated_validated"}, "extent": meta.get("extent"),
             "photos_total": summ.get("photos_total"), "photos_registered": summ.get("photos_registered"), "reprojection_error_px": summ.get("reprojection_error_px"),
             "sparse_points": summ.get("sparse_points"), "dense_points": summ.get("dense_points"), "texture_sizes": tex, "directly_reconstructed": frac("directly_reconstructed"),
             "inferred": frac("inferred"), "boundary_loops": (layers.get("missing") or {}).get("boundary_loops"),
             "warnings": [svc.clean(w, 240) for w in (val.get("warnings") or [])][:8], "revision": m.get("revision")}
    return {"meshes": [mesh], "files": files[:60], "view_file": view, "recon": recon}


async def _names(ctx: Ctx, rows: list[dict]) -> dict:
    ids = {r["person"] for r in rows}
    if not ids:
        return {}
    return {u.id: u.display_name for u in ctx.s.execute(select(User).where(User.id.in_(ids))).scalars()}


# ---- status ---------------------------------------------------------------------------------------------------------------------------------------------------
@router.get("/status")
async def status(ctx: Ctx = Depends(gated)):
    """What the Spark can do right now, as the services report it: which models are installed (with the reason when not), and the memory that decides whether a
    GPU job runs or waits. When a service cannot be reached, it says so; nothing is filled in."""
    cfg = ctx.st.cfg
    if time.monotonic() - _status_cache["t"] < 4 and _status_cache["v"] is not None:
        v = dict(_status_cache["v"])
    else:
        v = {"service": {"reachable": True, "message": ""}, "models": [], "system": None, "recon": {"available": bool(cfg.recon3d_url), "reachable": False}}
        try:
            models, system = await asyncio.gather(svc.call(cfg, "gen", "GET", "/api/models"), svc.call(cfg, "gen", "GET", "/api/system"))
            v["models"] = [{"id": m["id"], "title": m["title"], "installed": bool(m["installed"]), "problem": svc.clean(m.get("problem"), 300), "est_gib": m.get("est_gib"), "license": svc.clean(m.get("license"), 200)}
                           for m in models if m.get("id") in ("trellis2", "hunyuan21", "hunyuan2mv", "qwen3-vl")]
            mem = system.get("memory") or {}
            vlm = system.get("vlm") or {}
            v["system"] = {"avail_gib": mem.get("avail_gib"), "swap_used_frac": mem.get("swap_used_frac"), "reserve_gib": system.get("reserve_gib"), "swap_limit": system.get("swap_limit"),
                           "vlm_loaded": bool(vlm.get("unit_active")), "jobs": system.get("jobs") or {}}
        except Studio3DError as e:
            v["service"] = {"reachable": False, "message": e.message}
        if cfg.recon3d_url:
            try:
                await svc.call(cfg, "recon", "GET", "/api/health", timeout=6)
                v["recon"]["reachable"] = True
            except Studio3DError:
                v["recon"]["reachable"] = False
        _status_cache.update(t=time.monotonic(), v=v)
    return {**v, "limits": {"max_active": MAX_ACTIVE, "jobs_per_hour": JOBS_PER_HOUR, "max_upload_mb": svc.MAX_UPLOAD // 2**20, "max_references": 16, "max_photo_mb": svc.MAX_PHOTO // 2**20,
                            "max_project_photos": MAX_PROJECT_PHOTOS, "min_photos": 8}, "can_see_all": _admin(ctx)}


# ---- uploads --------------------------------------------------------------------------------------------------------------------------------------------------
def _magic_ok(name: str, head: bytes) -> bool:
    n = name.lower()
    if n.endswith((".jpg", ".jpeg")):
        return head[:3] == b"\xff\xd8\xff"
    if n.endswith(".png"):
        return head[:8] == b"\x89PNG\r\n\x1a\n"
    if n.endswith(".webp"):
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if n.endswith(".glb"):
        return head[:4] == b"glTF"
    if n.endswith(".ply"):
        return head[:3] == b"ply"
    return True


def _safe_name(n: str | None) -> str:
    base = PurePosixPath((n or "file").replace("\\", "/")).name
    ok = "".join(c if c.isalnum() or c in "._- " else "_" for c in base).strip(" .")[:100]
    return ok or "file"


@router.post("/uploads")
async def upload(request: Request, files: list[UploadFile], kind: Literal["image", "mesh"] = Query("image"), ctx: Ctx = Depends(gated)):
    """Images (to turn into 3D, or to analyse) or one mesh file (to clean up, convert or look at). Each file is checked here, then again by the service."""
    if not files or len(files) > 16:
        raise HTTPException(400, {"code": "invalid", "message": "Add between 1 and 16 files at a time."})
    if kind == "mesh" and len(files) != 1:
        raise HTTPException(400, {"code": "invalid", "message": "Open one mesh file at a time."})
    if not ctx.st.limiter.hit(f"s3d:up:{ctx.user.id}", UPLOADS_PER_HOUR, 3600):
        raise HTTPException(429, {"code": "rate_limited", "message": "You are adding files faster than this server allows. Wait a few minutes."})
    allowed = svc.IMAGE_EXT if kind == "image" else svc.MESH_EXT
    out, errors, made = [], [], []
    for f in files:
        name = _safe_name(f.filename)
        if not name.lower().endswith(allowed):
            errors.append({"name": name, "message": f"{name}: this kind of file is not accepted here. Use {', '.join(allowed)}."})
            continue
        f.file.seek(0, 2)
        size = f.file.tell()
        f.file.seek(0)
        if size == 0 or size > svc.MAX_UPLOAD:
            errors.append({"name": name, "message": f"{name}: {'it is empty' if size == 0 else 'larger than ' + str(svc.MAX_UPLOAD // 2**20) + ' MB'}."})
            continue
        if not _magic_ok(name, f.file.read(16)):
            errors.append({"name": name, "message": f"{name}: the content does not match the file type."})
            continue
        f.file.seek(0)
        try:
            r = await svc.call(ctx.st.cfg, "gen", "POST", "/api/uploads", files=[("files", (name, f.file, f.content_type or "application/octet-stream"))], timeout=180)
        except Studio3DError as e:
            if e.status >= 500 or e.code in ("service_unreachable", "studio3d_auth", "studio3d_not_configured"):
                raise _http(e) from None
            errors.append({"name": name, "message": e.message})
            continue
        for u in r.get("uploads") or []:
            made.append(Studio3DUpload(id=str(u["id"]), person=ctx.user.id, name=name, kind=kind, width=int(u.get("width") or 0), height=int(u.get("height") or 0), bytes=int(u.get("bytes") or size)))
            out.append({"id": str(u["id"]), "name": name, "kind": kind, "width": int(u.get("width") or 0), "height": int(u.get("height") or 0), "bytes": int(u.get("bytes") or size)})
    if made:
        await abegin_write(ctx)
        ctx.s.add_all(made)
    return {"uploads": out, "errors": errors}


# ---- jobs -----------------------------------------------------------------------------------------------------------------------------------------------------
class Source(BaseModel):
    upload: str | None = Field(default=None, max_length=64)
    job: str | None = Field(default=None, max_length=40)
    path: str | None = Field(default=None, max_length=200)


class JobIn(BaseModel):
    type: Literal["trellis2", "hunyuan21", "hunyuan2mv", "analyze_references", "refine", "export", "uv", "scale", "inspect"]
    title: str = Field(default="", max_length=80)
    image: str | None = Field(default=None, max_length=64)
    views: dict[str, str] | None = None
    images: list[str] | None = Field(default=None, max_length=16)
    seed: int = Field(default=0, ge=0, le=2**31 - 1)
    resolution: Literal[512, 1024, 1536] | None = None
    texture_size: Literal[1024, 2048, 4096] | None = None
    subject: str = Field(default="", max_length=120)
    question: str = Field(default="", max_length=600)
    source: Source | None = None
    format: Literal["glb", "obj", "ply", "stl"] = "glb"
    options: dict[str, float | int | bool | str] = Field(default_factory=dict)

    @field_validator("title", "subject", "question")
    @classmethod
    def _strip(cls, v: str) -> str:
        return " ".join(v.split())


def _options(t: str, o: dict) -> dict:
    """Only the options the Blender operations read, with their ranges; anything else is refused rather than passed along."""
    def num(k, lo, hi, default):
        v = o.get(k, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
            raise HTTPException(400, {"code": "invalid", "message": f"Option '{k}' must be a number from {lo} to {hi}."})
        return v
    known: dict[str, tuple] = {"refine": ("merge_distance", "fill_holes", "max_hole_sides", "smooth_shading", "decimate_ratio"), "uv": ("angle_limit_deg", "island_margin"),
                               "scale": ("axis", "target"), "export": (), "inspect": ()}
    extra = set(o) - set(known.get(t, ()))
    if extra:
        raise HTTPException(400, {"code": "invalid", "message": f"Unknown option for this operation: {sorted(extra)[0]}."})
    out: dict[str, Any] = {}
    if t == "refine":
        if "merge_distance" in o: out["merge_distance"] = num("merge_distance", 0, 0.1, 1e-5)
        if "fill_holes" in o: out["fill_holes"] = bool(o["fill_holes"])
        if "max_hole_sides" in o: out["max_hole_sides"] = int(num("max_hole_sides", 3, 200, 32))
        if "smooth_shading" in o: out["smooth_shading"] = bool(o["smooth_shading"])
        if "decimate_ratio" in o: out["decimate_ratio"] = num("decimate_ratio", 0.02, 1.0, 1.0)
    elif t == "uv":
        if "angle_limit_deg" in o: out["angle_limit_deg"] = num("angle_limit_deg", 1, 89, 66)
        if "island_margin" in o: out["island_margin"] = num("island_margin", 0, 0.1, 0.003)
    elif t == "scale":
        if o.get("axis") not in ("x", "y", "z", "longest"):
            raise HTTPException(400, {"code": "invalid", "message": "Say which side to measure: x, y, z or the longest."})
        out["axis"] = o["axis"]
        if "target" not in o:
            raise HTTPException(400, {"code": "invalid", "message": "Give the real length of that side."})
        out["target"] = num("target", 1e-6, 1e6, None)
    return out


def _mesh_source(ctx: Ctx, src: Source | None) -> tuple[dict, str]:
    """-> (what the service gets, the name shown). The source is one of the person's own mesh uploads, or a file of one of their own finished jobs."""
    if src is None or bool(src.upload) == bool(src.job):
        raise HTTPException(400, {"code": "invalid", "message": "Choose the mesh to work on: a file you opened, or the result of an earlier job."})
    if src.upload:
        u = _own_upload(ctx, src.upload, "mesh")
        return {"upload": u.id}, u.name
    try:
        r = _row(ctx, src.job, admin_ok=False)
    except HTTPException:
        raise HTTPException(400, {"code": "invalid", "message": "That file is not a finished mesh of yours."}) from None
    path = src.path or ""
    names = {f["path"] for f in ((json.loads(r["result_json"]) if r["result_json"] else {}) or {}).get("files", [])}
    if r["kind"] != "gen" or r["status"] != "succeeded" or path not in names or not path.lower().endswith(svc.MESH_EXT):
        raise HTTPException(400, {"code": "invalid", "message": "That file is not a finished mesh of yours."})
    return {"job": r["studio_job_id"], "path": path}, r["title"] or path


def _build(ctx: Ctx, b: JobIn) -> tuple[dict, dict, str]:
    """-> (params for the service, what the screen remembers, a default title)."""
    t = b.type
    if t in ("trellis2", "hunyuan21"):
        if not b.image:
            raise HTTPException(400, {"code": "invalid", "message": "Choose the picture to turn into 3D."})
        u = _own_upload(ctx, b.image, "image")
        p: dict[str, Any] = {"image": u.id, "seed": b.seed}
        if t == "trellis2":
            if b.resolution: p["resolution"] = b.resolution
            if b.texture_size: p["texture_size"] = b.texture_size
        settings = {k: p[k] for k in ("seed", "resolution", "texture_size") if k in p}
        return p, {"inputs": [{"id": u.id, "name": u.name, "width": u.width, "height": u.height}], "settings": settings}, u.name.rsplit(".", 1)[0]
    if t == "hunyuan2mv":
        views = b.views or {}
        if set(views) - set(svc.VIEW_SLOTS) or not all(views.get(k) for k in ("front", "back", "left", "right")):
            raise HTTPException(400, {"code": "invalid", "message": "Hunyuan3D-2mv takes a fixed set of views: front, back, left and right (top is optional). Fill every slot."})
        ups = {k: _own_upload(ctx, v, "image") for k, v in views.items()}
        if len({u.id for u in ups.values()}) != len(ups):
            raise HTTPException(400, {"code": "invalid", "message": "Each view needs its own picture. The same file is in two slots."})
        return ({"views": {k: u.id for k, u in ups.items()}, "seed": b.seed},
                {"inputs": [{"id": u.id, "name": u.name, "width": u.width, "height": u.height, "slot": k} for k, u in ups.items()], "settings": {"seed": b.seed}},
                ups["front"].name.rsplit(".", 1)[0])
    if t == "analyze_references":
        ids = list(dict.fromkeys(b.images or []))
        if not ids or len(ids) > 16:
            raise HTTPException(400, {"code": "invalid", "message": "Choose from 1 to 16 photos to analyse."})
        ups = [_own_upload(ctx, i, "image") for i in ids]
        return ({"images": [u.id for u in ups], "subject": b.subject, "question": b.question},
                {"inputs": [{"id": u.id, "name": u.name, "width": u.width, "height": u.height} for u in ups], "settings": {"subject": b.subject, "question": b.question}},
                f"{len(ups)} photos" + (f" of {b.subject}" if b.subject else ""))
    src, name = _mesh_source(ctx, b.source)
    opts = _options(t, b.options)
    p = {"source": src, "format": b.format, "options": opts}
    return p, {"inputs": [{"name": name}], "settings": {"format": b.format, **opts}, **({"parent": b.source.job} if b.source and b.source.job else {})}, name.rsplit(".", 1)[0]


@router.post("/jobs")
async def create_job(b: JobIn, ctx: Ctx = Depends(gated)):
    p, mem, default_title = _build(ctx, b)
    active = ctx.s.execute(select(Studio3DJob).where(Studio3DJob.person == ctx.user.id, Studio3DJob.status.in_(("queued", "running")), Studio3DJob.hidden == 0)).scalars().all()
    if len(active) >= MAX_ACTIVE:
        raise HTTPException(429, {"code": "too_many_active", "message": f"You already have {len(active)} jobs queued or running. Wait for one to finish, or cancel one."})
    if not ctx.st.limiter.hit(f"s3d:job:{ctx.user.id}", JOBS_PER_HOUR, 3600):
        raise HTTPException(429, {"code": "rate_limited", "message": f"You can start up to {JOBS_PER_HOUR} jobs an hour. Try again later."})
    try:
        live = await svc.call(ctx.st.cfg, "gen", "POST", "/api/jobs", body={"type": b.type, "params": p})
    except Studio3DError as e:
        raise _http(e) from None
    f = svc.fresh_fields(live, "gen")
    await abegin_write(ctx)
    r = Studio3DJob(id=uid("s3_"), person=ctx.user.id, studio_job_id=str(live["id"]), kind="gen", type=b.type, title=(b.title or default_title)[:120] or TYPE_LABEL[b.type],
                    params_json=json.dumps(mem), status=f["status"], stage=f["stage"], progress=f["progress"], wait_reason=f["wait_reason"], error=f["error"])
    ctx.s.add(r)
    ctx.s.flush()
    return job_out(_d(r), detail=True)


@router.get("/jobs")
async def list_jobs(scope: Literal["mine", "all"] = "mine", limit: int = Query(20, ge=1, le=40), before: float | None = None, ctx: Ctx = Depends(gated)):
    q = select(Studio3DJob).where(Studio3DJob.hidden == 0)
    if scope == "all":
        if not _admin(ctx):
            raise HTTPException(403, {"code": "forbidden", "message": "You do not have access to this."})
    else:
        q = q.where(Studio3DJob.person == ctx.user.id)
    if before is not None:
        q = q.where(Studio3DJob.created_at < before)
    rows = [_d(r) for r in ctx.s.execute(q.order_by(Studio3DJob.created_at.desc()).limit(limit + 1)).scalars()]
    more = len(rows) > limit
    rows = rows[:limit]
    down = await _refresh(ctx, rows)
    names = await _names(ctx, rows) if scope == "all" else None
    return {"items": [job_out(r, names=names, down=down) for r in rows], "next": rows[-1]["created_at"] if more and rows else None, "service_down": down}


@router.get("/jobs/{jid}")
async def get_job(jid: str, ctx: Ctx = Depends(gated)):
    r = _row(ctx, jid)
    down = await _refresh(ctx, [r])
    names = await _names(ctx, [r]) if r["person"] != ctx.user.id else None
    return job_out(r, detail=True, names=names, down=down)


@router.post("/jobs/{jid}/cancel")
async def cancel_job(jid: str, ctx: Ctx = Depends(gated)):
    r = _row(ctx, jid)
    if r["status"] in svc.TERMINAL:
        return job_out(r, detail=True)
    try:
        live = await svc.call(ctx.st.cfg, "recon" if r["kind"] == "recon" else "gen", "POST", f"/api/jobs/{r['studio_job_id']}/cancel")
    except Studio3DError as e:
        raise _http(e) from None
    f = svc.fresh_fields(svc.recon_view(live) if r["kind"] == "recon" else live, r["kind"])
    await asyncio.to_thread(_save, ctx.st, r["id"], f)
    r.update(f)
    return job_out(r, detail=True)


@router.delete("/jobs/{jid}")
def remove_job(jid: str, ctx: Ctx = Depends(gated)):
    """Take a job out of the person's history. Running jobs are cancelled first (the service keeps its own files either way)."""
    r = ctx.s.get(Studio3DJob, jid)
    if r is None or r.person != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    if r.status in ("queued", "running"):
        raise HTTPException(409, {"code": "active", "message": "Cancel the job first, then remove it."})
    r.hidden = 1
    return {"ok": True}


@router.get("/jobs/{jid}/log")
async def job_log(jid: str, ctx: Ctx = Depends(gated)):
    r = _row(ctx, jid)
    try:
        d = await svc.call(ctx.st.cfg, "recon" if r["kind"] == "recon" else "gen", "GET", f"/api/jobs/{r['studio_job_id']}/log", params={"tail": 120})
    except Studio3DError as e:
        raise _http(e) from None
    return {"lines": [svc.clean(x, 400) for x in (d.get("lines") or [])][-120:]}


async def _recon_file_path(ctx: Ctx, r: dict, rel: str) -> str:
    try:
        run = json.loads(r["params_json"] or "{}").get("run_id")
        m = await svc.call(ctx.st.cfg, "recon", "GET", f"/api/projects/{r['project_id']}/model", params={"run": run} if run else None)
    except Studio3DError as e:
        raise _http(e) from None
    if rel not in (m.get("files") or {}):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    return m["files"][rel]["url"]


@router.get("/jobs/{jid}/files/{rel:path}")
async def job_file(jid: str, rel: str, download: bool = False, ctx: Ctx = Depends(gated)):
    r = _row(ctx, jid)
    if not svc.REL_RE.match(rel) or ".." in rel or not rel.lower().endswith(svc.FILE_EXT):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    names = {f["path"] for f in ((json.loads(r["result_json"]) if r["result_json"] else {}) or {}).get("files", [])}
    if rel not in names:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    try:
        if r["kind"] == "recon":
            path = await _recon_file_path(ctx, r, rel)
            up, cl = await svc.open_stream(ctx.st.cfg, "recon", path)
        else:
            up, cl = await svc.open_stream(ctx.st.cfg, "gen", f"/api/jobs/{r['studio_job_id']}/files/{rel}")
    except Studio3DError as e:
        raise _http(e) from None
    base = PurePosixPath(rel).name
    ext = PurePosixPath(rel).suffix.lower()
    h = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": f'{"attachment" if download else "inline"}; filename="{base}"'}
    if up.headers.get("content-length"):
        h["Content-Length"] = up.headers["content-length"]
    return StreamingResponse(svc.iter_close(up, cl), media_type=MIME.get(ext, "application/octet-stream"), headers=h)


# ---- photo reconstruction -----------------------------------------------------------------------------------------------------------------------------------
def _project(ctx: Ctx, pid: str) -> Studio3DProject:
    p = ctx.s.get(Studio3DProject, pid)
    if p is None or p.person != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    return p


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@router.get("/recon/presets")
async def recon_presets(ctx: Ctx = Depends(gated)):
    try:
        d = await svc.call(ctx.st.cfg, "recon", "GET", "/api/presets")
    except Studio3DError as e:
        raise _http(e) from None
    return {"presets": [{"id": k, "label": v.get("label"), "summary": v.get("summary")} for k, v in (d.get("presets") or {}).items() if k in RECON_PRESETS]}


@router.post("/recon/projects")
async def recon_create(b: ProjectIn, ctx: Ctx = Depends(gated)):
    name = " ".join(b.name.split())
    n = len(ctx.s.execute(select(Studio3DProject.id).where(Studio3DProject.person == ctx.user.id)).all())
    if n >= 30:
        raise HTTPException(409, {"code": "limit", "message": "You have 30 photo projects. Remove one before starting another."})
    try:
        p = await svc.call(ctx.st.cfg, "recon", "POST", "/api/projects", body={"name": name, "object_kind": "generic"})
    except Studio3DError as e:
        raise _http(e) from None
    await abegin_write(ctx)
    ctx.s.add(Studio3DProject(id=str(p["id"]), person=ctx.user.id, name=name))
    return {"id": str(p["id"]), "name": name, "image_count": 0}


@router.get("/recon/projects")
async def recon_list(ctx: Ctx = Depends(gated)):
    mine = ctx.s.execute(select(Studio3DProject).where(Studio3DProject.person == ctx.user.id).order_by(Studio3DProject.created_at.desc()).limit(30)).scalars().all()
    live: dict[str, dict] = {}
    try:
        for p in await svc.call(ctx.st.cfg, "recon", "GET", "/api/projects"):
            live[p["id"]] = p
    except Studio3DError:
        pass
    return {"items": [{"id": p.id, "name": p.name, "created_at": p.created_at, "image_count": (live.get(p.id) or {}).get("image_count"),
                       "has_model": (live.get(p.id) or {}).get("has_model")} for p in mine]}


@router.get("/recon/projects/{pid}")
async def recon_get(pid: str, ctx: Ctx = Depends(gated)):
    p = _project(ctx, pid)
    try:
        proj, imgs = await asyncio.gather(svc.call(ctx.st.cfg, "recon", "GET", f"/api/projects/{pid}"), svc.call(ctx.st.cfg, "recon", "GET", f"/api/projects/{pid}/images"))
    except Studio3DError as e:
        raise _http(e) from None
    jobs = [_d(r) for r in ctx.s.execute(select(Studio3DJob).where(Studio3DJob.person == ctx.user.id, Studio3DJob.project_id == pid, Studio3DJob.hidden == 0).order_by(Studio3DJob.created_at.desc()).limit(5)).scalars()]
    return {"id": p.id, "name": p.name, "image_count": len(imgs),
            "images": [{"id": i["id"], "name": svc.clean(i.get("filename") or i.get("name"), 100), "width": i.get("width"), "height": i.get("height"), "excluded": bool(i.get("excluded")),
                        "warnings": [svc.clean(w, 160) for w in (i.get("warnings") or [])][:3] if isinstance(i.get("warnings"), list) else []} for i in imgs][:MAX_PROJECT_PHOTOS],
            "jobs": [job_out(j) for j in jobs], "has_model": bool(proj.get("has_model"))}


@router.post("/recon/projects/{pid}/images")
async def recon_upload(pid: str, files: list[UploadFile], ctx: Ctx = Depends(gated)):
    _project(ctx, pid)
    if not files or len(files) > 40:
        raise HTTPException(400, {"code": "invalid", "message": "Add up to 40 photos at a time."})
    if not ctx.st.limiter.hit(f"s3d:up:{ctx.user.id}", UPLOADS_PER_HOUR, 3600):
        raise HTTPException(429, {"code": "rate_limited", "message": "You are adding files faster than this server allows. Wait a few minutes."})
    try:
        have = len(await svc.call(ctx.st.cfg, "recon", "GET", f"/api/projects/{pid}/images"))
    except Studio3DError as e:
        raise _http(e) from None
    if have + len(files) > MAX_PROJECT_PHOTOS:
        raise HTTPException(400, {"code": "limit", "message": f"A project holds at most {MAX_PROJECT_PHOTOS} photos ({have} are in it)."})
    parts, errors = [], []
    for f in files:
        name = _safe_name(f.filename)
        f.file.seek(0, 2)
        size = f.file.tell()
        f.file.seek(0)
        if not name.lower().endswith(RECON_IMAGE_EXT):
            errors.append({"name": name, "message": f"{name}: not a photo type this accepts ({', '.join(RECON_IMAGE_EXT)})."})
        elif size == 0 or size > svc.MAX_PHOTO:
            errors.append({"name": name, "message": f"{name}: {'it is empty' if size == 0 else 'larger than ' + str(svc.MAX_PHOTO // 2**20) + ' MB'}."})
        else:
            parts.append(("files", (name, f.file, f.content_type or "application/octet-stream")))
    added = []
    if parts:
        try:
            r = await svc.call(ctx.st.cfg, "recon", "POST", f"/api/projects/{pid}/images", files=parts, timeout=600)
        except Studio3DError as e:
            raise _http(e) from None
        added = [{"id": a.get("id"), "name": svc.clean(a.get("filename") or a.get("name"), 100)} for a in (r.get("added") or [])]
        errors += [{"name": svc.clean(e.get("filename"), 100), "message": svc.clean(e.get("error"), 240)} for e in (r.get("errors") or [])]
    return {"added": added, "errors": errors}


@router.get("/recon/projects/{pid}/images/{iid}/thumb")
async def recon_thumb(pid: str, iid: str, ctx: Ctx = Depends(gated)):
    _project(ctx, pid)
    if not svc.REL_RE.match(iid):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    try:
        up, cl = await svc.open_stream(ctx.st.cfg, "recon", f"/api/projects/{pid}/images/{iid}/thumb")
    except Studio3DError as e:
        raise _http(e) from None
    return StreamingResponse(svc.iter_close(up, cl), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


class ExcludeIn(BaseModel):
    excluded: bool


@router.patch("/recon/projects/{pid}/images/{iid}")
async def recon_exclude(pid: str, iid: str, b: ExcludeIn, ctx: Ctx = Depends(gated)):
    _project(ctx, pid)
    if not svc.REL_RE.match(iid):
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})
    try:
        return await svc.call(ctx.st.cfg, "recon", "PATCH", f"/api/projects/{pid}/images/{iid}", body={"excluded": b.excluded})
    except Studio3DError as e:
        raise _http(e) from None


class ReconJobIn(BaseModel):
    preset: Literal["fast", "balanced", "maximum"] = "balanced"


@router.post("/recon/projects/{pid}/jobs")
async def recon_start(pid: str, b: ReconJobIn, ctx: Ctx = Depends(gated)):
    p = _project(ctx, pid)
    active = ctx.s.execute(select(Studio3DJob).where(Studio3DJob.person == ctx.user.id, Studio3DJob.status.in_(("queued", "running")), Studio3DJob.hidden == 0)).scalars().all()
    if len(active) >= MAX_ACTIVE:
        raise HTTPException(429, {"code": "too_many_active", "message": f"You already have {len(active)} jobs queued or running. Wait for one to finish, or cancel one."})
    if not ctx.st.limiter.hit(f"s3d:job:{ctx.user.id}", JOBS_PER_HOUR, 3600):
        raise HTTPException(429, {"code": "rate_limited", "message": f"You can start up to {JOBS_PER_HOUR} jobs an hour. Try again later."})
    try:
        live = svc.recon_view(await svc.call(ctx.st.cfg, "recon", "POST", f"/api/projects/{pid}/jobs", body={"preset": b.preset, "advanced": {}}))
    except Studio3DError as e:
        raise _http(e) from None
    f = svc.fresh_fields(live, "recon")
    await abegin_write(ctx)
    r = Studio3DJob(id=uid("s3_"), person=ctx.user.id, studio_job_id=str(live["id"]), kind="recon", type="recon", title=p.name[:120], project_id=pid, status=f["status"], stage=f["stage"],
                    progress=f["progress"], wait_reason=f["wait_reason"], error=f["error"], params_json=json.dumps({"inputs": [], "settings": {"preset": b.preset}, "stages": live["stages"]}))
    ctx.s.add(r)
    ctx.s.flush()
    return job_out(_d(r), detail=True)
