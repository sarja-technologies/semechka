"""Test doubles for the two Spark services behind 3D Studio, speaking their real HTTP contracts.

* Studio3D (bearer token on every /api route except /api/health): uploads, jobs (queued -> running -> succeeded/failed/cancelled, a wait reason while the Spark has
  no memory), models and system, files, logs. Job records have the real shape; result.meshes carries statistics like the service's own validation.
* The photogrammetry service (no token, private network): projects, images, jobs with stages, the model of a finished run.

A double for the network protocol only: the tests drive its state through /__test/* (not part of either real service). Requests are recorded."""
from __future__ import annotations

import io
import json
import struct
import time

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response

TOKEN = "s3d-test-token-7d1f0c9b5a3e44f2"


def tiny_glb(textured: bool = False) -> bytes:
    """A real binary glTF 2.0: one triangle, optionally with a 2x2 PNG base colour texture."""
    pos = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    nrm = struct.pack("<9f", 0, 0, 1, 0, 0, 1, 0, 0, 1)
    uv = struct.pack("<6f", 0, 0, 1, 0, 0, 1)
    idx = struct.pack("<3H", 0, 1, 2) + b"\0\0"
    bin_ = pos + nrm + (uv if textured else b"") + idx
    png = b""
    if textured:
        import zlib
        raw = b"".join(b"\x00" + bytes([200, 40, 40, 40, 200, 40]) for _ in range(2))
        def chunk(t, d):
            c = struct.pack(">I", len(d)) + t + d
            return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
        png += b"\0" * (-len(png) % 4)
        bin_ += png
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": 36}, {"buffer": 0, "byteOffset": 36, "byteLength": 36}]
    acc = [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]}, {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"}]
    off = 72
    attrs = {"POSITION": 0, "NORMAL": 1}
    if textured:
        views.append({"buffer": 0, "byteOffset": off, "byteLength": 24}); acc.append({"bufferView": 2, "componentType": 5126, "count": 3, "type": "VEC2"}); attrs["TEXCOORD_0"] = 2; off += 24
    views.append({"buffer": 0, "byteOffset": off, "byteLength": 6}); acc.append({"bufferView": len(views) - 1, "componentType": 5123, "count": 3, "type": "SCALAR"}); iacc = len(acc) - 1; off += 8
    g = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}], "meshes": [{"primitives": [{"attributes": attrs, "indices": iacc, "material": 0}]}],
         "buffers": [{"byteLength": len(bin_)}], "bufferViews": views, "accessors": acc, "materials": [{"pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.8}}]}
    if textured:
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(png)})
        g["images"] = [{"bufferView": len(views) - 1, "mimeType": "image/png"}]
        g["textures"] = [{"source": 0}]
        g["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    js = json.dumps(g).encode()
    js += b" " * (-len(js) % 4)
    bin_ += b"\0" * (-len(bin_) % 4)
    return struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(bin_)) + struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(bin_), b"BIN\0") + bin_


def _model(textured: bool) -> bytes:
    if S.get("pretty"):
        from .glbmaker import torus_glb
        return torus_glb(textured=textured)
    return tiny_glb(textured)


MESH_STATS = {"readable": True, "objects": 1, "vertices": 3, "faces": 1, "finite": True, "watertight_objects": 0, "degenerate_faces": 0, "has_uv": False, "has_vertex_colors": False,
              "textured_objects": 0, "materials": 1, "textures": 0, "images": 0, "channels": ["baseColorFactor"], "problems": [], "valid": True, "size": [1.0, 1.0, 0.0]}

# ============================================================== Studio3D
app = FastAPI()
S: dict = {}


def reset():
    S.clear()
    S.update(calls=[], uploads={}, jobs={}, files={}, n=0, installed={"trellis2": True, "hunyuan21": True, "hunyuan2mv": True, "qwen3-vl": True}, admit=True,
             memory={"avail_gib": 52.0, "swap_used_frac": 0.1}, wait_reason="", down=False)


reset()


async def auth(request: Request):
    S["calls"].append({"method": request.method, "path": request.url.path, "query": request.url.query, "headers": {k.lower(): v for k, v in request.headers.items()}})
    if request.headers.get("authorization") != f"Bearer {TOKEN}":
        raise HTTPException(401, "missing or invalid bearer token")


@app.get("/api/health")
def health():
    return {"ok": True, "version": "0.1.0"}


@app.get("/api/system", dependencies=[Depends(auth)])
def system():
    return {"version": "0.1.0", "memory": S["memory"], "reserve_gib": 16.0, "swap_limit": 0.85,
            "vlm": {"installed": True, "problem": "", "unit_active": False, "health": "down", "idle_s": 0, "idle_unload_s": 600},
            "jobs": {k: sum(1 for j in S["jobs"].values() if j["status"] == k) for k in ("queued", "running", "succeeded", "failed", "cancelled")}}


@app.get("/api/models", dependencies=[Depends(auth)])
def models():
    t = {"trellis2": "TRELLIS.2-4B", "hunyuan21": "Hunyuan3D 2.1 (shape + PBR paint)", "hunyuan2mv": "Hunyuan3D-2mv (multiview)", "qwen3-vl": "Qwen3-VL-32B-Thinking (Q4_K_M)"}
    return [{"id": k, "title": v, "kind": "image", "installed": S["installed"][k], "problem": "" if S["installed"][k] else "environment not installed (/home/fylume/ai3d/envs/" + k + "). Save a token at ~/.cache/huggingface/token then run /home/fylume/ai3d/fetch.sh",
             "est_gib": 30.0, "license": "MIT"} for k, v in t.items()]


def _dims(name: str, data: bytes) -> tuple[int, int]:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    if data[:3] == b"\xff\xd8\xff":
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    raise HTTPException(400, f"{name}: not a readable image")


@app.post("/api/uploads", dependencies=[Depends(auth)])
async def uploads(files: list[UploadFile] = File(...)):
    out = []
    for f in files:
        data = await f.read()
        name = f.filename or "file"
        ext = name.lower().rsplit(".", 1)[-1]
        w = h = 0
        if ext in ("png", "jpg", "jpeg", "webp"):
            w, h = _dims(name, data) if ext != "webp" else (512, 512)
            if min(w, h) < 256 or max(w, h) > 12000:
                raise HTTPException(400, f"{name}: image is {w}x{h}; sides must be between 256 and 12000 px")
        elif ext not in ("glb", "gltf", "obj", "ply", "stl"):
            raise HTTPException(400, f"{name}: unsupported file type .{ext}")
        S["n"] += 1
        uid = f"u_t{S['n']:04d}"
        S["uploads"][uid] = {"name": name, "data": data, "w": w, "h": h}
        out.append({"id": uid, "name": name, "width": w, "height": h, "bytes": len(data)})
    return {"uploads": out}


def _up(uid):
    if uid not in S["uploads"]:
        raise HTTPException(400, f"unknown upload '{uid}'")


@app.post("/api/jobs", dependencies=[Depends(auth)])
async def create(request: Request):
    body = await request.json()
    t, p = body.get("type"), body.get("params") or {}
    if t in ("trellis2", "hunyuan21"):
        _up(p.get("image"))
        if not S["installed"][t]:
            raise HTTPException(409, f"{t} is not available: environment not installed (/home/fylume/ai3d/envs/{t})")
        if t == "trellis2" and int(p.get("resolution", 1024)) not in (512, 1024, 1536):
            raise HTTPException(400, "resolution must be 512, 1024 or 1536")
    elif t == "hunyuan2mv":
        v = p.get("views") or {}
        if not all(v.get(k) for k in ("front", "back", "left", "right")):
            raise HTTPException(400, "'views' must give upload ids for front, back, left and right")
        for x in v.values():
            _up(x)
    elif t in ("refine", "export", "uv", "scale", "inspect"):
        src = p.get("source") or {}
        if "upload" in src:
            _up(src["upload"])
        elif "job" in src:
            if src["job"] not in S["jobs"] or src.get("path") not in S["files"].get(src["job"], {}):
                raise HTTPException(404, "no such file in that job's output")
        else:
            raise HTTPException(400, "mesh source must be {job,path} or {upload}")
    elif t in ("vlm", "analyze_references"):
        for x in p.get("images") or []:
            _up(x)
        if not S["installed"]["qwen3-vl"]:
            raise HTTPException(409, "Qwen3-VL is not available: model not installed")
    else:
        raise HTTPException(400, f"unknown job type '{t}'")
    S["n"] += 1
    jid = f"j_t{S['n']:04d}"
    gpu = t in ("trellis2", "hunyuan21", "hunyuan2mv", "analyze_references")
    waiting = gpu and not S["admit"]
    S["jobs"][jid] = {"id": jid, "type": t, "status": "queued", "params": {k: v for k, v in p.items()}, "created": time.time(), "started": None, "finished": None,
                      "progress": 0.0, "stage": "waiting for memory" if waiting else "queued", "wait_reason": S["wait_reason"] if waiting else None, "error": None, "result": None, "unit": None, "owner": ""}
    S["files"][jid] = {}
    return S["jobs"][jid]


@app.get("/api/jobs", dependencies=[Depends(auth)])
def jobs(limit: int = 50, status: str | None = None):
    rows = sorted(S["jobs"].values(), key=lambda j: -j["created"])
    return [j for j in rows if status in (None, j["status"])][:limit]


@app.get("/api/jobs/{jid}", dependencies=[Depends(auth)])
def job(jid: str):
    if jid not in S["jobs"]:
        raise HTTPException(404, "no such job")
    return {**S["jobs"][jid], "files": sorted(S["files"][jid])}


@app.post("/api/jobs/{jid}/cancel", dependencies=[Depends(auth)])
def cancel(jid: str):
    j = S["jobs"].get(jid) or (_ for _ in ()).throw(HTTPException(404, "no such job"))
    if j["status"] in ("queued", "running"):
        j.update(status="cancelled", finished=time.time(), stage="cancelled", wait_reason=None)
    return j


@app.get("/api/jobs/{jid}/log", dependencies=[Depends(auth)])
def log(jid: str, tail: int = 200):
    if jid not in S["jobs"]:
        raise HTTPException(404, "no such job")
    return {"lines": ["[0] start /home/fylume/ai3d/jobs/" + jid + "/input/image.png", "[0] done"][-tail:]}


@app.get("/api/jobs/{jid}/files/{rel:path}", dependencies=[Depends(auth)])
def jfile(jid: str, rel: str):
    f = S["files"].get(jid, {}).get(rel)
    if f is None:
        raise HTTPException(404, "no such file in that job's output")
    return Response(f, media_type="application/octet-stream", headers={"Content-Length": str(len(f))})


# ---- test controls ---------------------------------------------------------------------------------------------------------------------------------------------------
@app.post("/__test/state")
async def set_state(request: Request):
    b = await request.json()
    for k in ("admit", "wait_reason", "memory", "pretty"):
        if k in b:
            S[k] = b[k]
    for k, v in (b.get("installed") or {}).items():
        S["installed"][k] = v
    return {"ok": True}


@app.post("/__test/run/{jid}")
def run(jid: str, progress: float = 0.4, stage: str = "TRELLIS.2 image to 3D"):
    S["jobs"][jid].update(status="running", started=time.time(), progress=progress, stage=stage, wait_reason=None)
    return {"ok": True}


@app.post("/__test/finish/{jid}")
async def finish(jid: str, request: Request):
    b = await request.json()
    j = S["jobs"][jid]
    if j["type"] == "analyze_references":
        text = b.get("text") or json.dumps({"images": [{"index": 1, "view": "front", "confidence": 0.9, "visible_components": ["seat", "wheel"], "occlusion_or_clutter": "none",
                                                          "usable_for_photogrammetry": True, "notes": ""}],
                                              "overall": {"object": "a bike", "components_seen": ["seat"], "components_not_seen": ["chain"], "views_missing_for_full_coverage": ["back"],
                                                          "background_is_clean": True, "scale_reference_visible": False, "recommended_method": "multiview_generation",
                                                          "reasoning_summary": "Only the front is shown."}})
        j.update(status="succeeded", finished=time.time(), progress=1.0, stage="done", result={"text": text, "reasoning": b.get("reasoning", "The first photo shows a front view."), "usage": {}, "finish_reason": "stop", "secs": 41.2})
        return {"ok": True}
    glb = _model(bool(b.get("textured")))
    ext = "obj" if j["params"].get("format") == "obj" else "glb"
    files = {f"result.{ext}": glb if ext == "glb" else b"o tri\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"}
    if ext == "obj":
        files["result.mtl"] = b"newmtl m\n"
    S["files"][jid] = files
    meshes = [{"path": f"result.{ext}", "bytes": len(files[f"result.{ext}"]), **MESH_STATS, **({"has_uv": True, "textured_objects": 1, "textures": 1, "images": 1, "channels": ["baseColor"]} if b.get("textured") else {})}]
    j.update(status="succeeded", finished=time.time(), progress=1.0, stage="done", wait_reason=None, result={"files": [{"path": k, "bytes": len(v)} for k, v in files.items()], "meshes": meshes})
    return {"ok": True}


@app.post("/__test/fail/{jid}")
async def fail(jid: str, request: Request):
    b = await request.json()
    S["jobs"][jid].update(status="failed", finished=time.time(), stage="failed", error=b.get("error", "Step 'TRELLIS.2 image to 3D' failed (exit 1). CUDA out of memory at /home/fylume/ai3d/envs/trellis2/lib/x.py"))
    return {"ok": True}


# ============================================================== photogrammetry service
recon = FastAPI()
R: dict = {}
STAGES = [("validation", "Image validation"), ("registration", "Camera registration"), ("sparse", "Sparse geometry"), ("dense", "Dense geometry"), ("meshing", "Meshing"),
          ("refine", "Mesh refinement"), ("texturing", "Texture generation"), ("scale", "Scale calibration"), ("validate_model", "Validation"), ("export", "Export")]


def reset_recon():
    R.clear()
    R.update(calls=[], projects={}, jobs={}, n=0, scale_status="unscaled", unit="arbitrary", pretty=False)


reset_recon()


@recon.middleware("http")
async def rec(request: Request, call_next):
    R["calls"].append({"method": request.method, "path": request.url.path, "headers": {k.lower(): v for k, v in request.headers.items()}})
    return await call_next(request)


@recon.get("/api/health")
def rh():
    return {"ok": True, "service": "recon3d", "version": "0.1"}


@recon.get("/api/presets")
def presets():
    return {"presets": {"fast": {"label": "Fast Preview", "summary": "Rough check."}, "balanced": {"label": "Balanced", "summary": "Practical quality."}, "maximum": {"label": "Maximum Fidelity", "summary": "Slowest."}}}


@recon.post("/api/projects")
async def rp(request: Request):
    b = await request.json()
    R["n"] += 1
    pid = f"p_t{R['n']:04d}"
    R["projects"][pid] = {"id": pid, "name": b["name"], "object_kind": "generic", "images": {}, "has_model": False}
    return {"id": pid, "name": b["name"], "image_count": 0}


@recon.get("/api/projects")
def rpl():
    return [{"id": p["id"], "name": p["name"], "image_count": len(p["images"]), "has_model": p["has_model"]} for p in R["projects"].values()]


@recon.get("/api/projects/{pid}")
def rpg(pid: str):
    p = R["projects"].get(pid) or (_ for _ in ()).throw(HTTPException(404))
    return {"id": pid, "name": p["name"], "image_count": len(p["images"]), "has_model": p["has_model"]}


@recon.get("/api/projects/{pid}/images")
def rimgs(pid: str):
    return [{"id": i, "filename": v["name"], "width": 640, "height": 480, "excluded": v["excluded"]} for i, v in R["projects"][pid]["images"].items()]


@recon.post("/api/projects/{pid}/images")
async def rup(pid: str, files: list[UploadFile] = File(...)):
    added, errors = [], []
    for f in files:
        d = await f.read()
        if d[:3] != b"\xff\xd8\xff" and d[:4] != b"\x89PNG":
            errors.append({"filename": f.filename, "error": "not a readable image"})
            continue
        iid = f"i_{len(R['projects'][pid]['images']) + 1:03d}"
        R["projects"][pid]["images"][iid] = {"name": f.filename, "data": d, "excluded": False}
        added.append({"id": iid, "filename": f.filename})
    return {"added": added, "errors": errors}


@recon.get("/api/projects/{pid}/images/{iid}/thumb")
def rthumb(pid: str, iid: str):
    return Response(R["projects"][pid]["images"][iid]["data"], media_type="image/jpeg")


@recon.patch("/api/projects/{pid}/images/{iid}")
async def rex(pid: str, iid: str, request: Request):
    R["projects"][pid]["images"][iid]["excluded"] = (await request.json())["excluded"]
    return {"id": iid, "excluded": R["projects"][pid]["images"][iid]["excluded"]}


def _jv(j):
    return {**{k: v for k, v in j.items() if not k.startswith("_")}, "stages": [{"key": k, "label": l, "status": ("done" if i < j["_done"] else "running" if i == j["_done"] and j["status"] == "running" else "pending"),
                                                                                  "progress": j["_frac"] if i == j["_done"] else (1 if i < j["_done"] else 0)} for i, (k, l) in enumerate(STAGES)]}


@recon.post("/api/projects/{pid}/jobs")
async def rjob(pid: str, request: Request):
    b = await request.json()
    p = R["projects"][pid]
    if len(p["images"]) < 8:
        raise HTTPException(400, f"Only {len(p['images'])} usable images; at least 8 are needed")
    R["n"] += 1
    jid = f"j_r{R['n']:04d}"
    R["jobs"][jid] = {"id": jid, "project_id": pid, "run_id": "r_20261121-000001", "kind": "reconstruct", "status": "queued", "progress": 0.0, "stage": None, "error": None, "finished": None,
                      "config": {"preset": b.get("preset")}, "_done": 0, "_frac": 0.0}
    return _jv(R["jobs"][jid])


@recon.get("/api/jobs/{jid}")
def rjg(jid: str):
    if jid not in R["jobs"]:
        raise HTTPException(404)
    return _jv(R["jobs"][jid])


@recon.post("/api/jobs/{jid}/cancel")
def rjc(jid: str):
    j = R["jobs"][jid]
    if j["status"] in ("queued", "running"):
        j.update(status="cancelled", finished=time.time())
    return _jv(j)


@recon.get("/api/jobs/{jid}/log")
def rjl(jid: str):
    return {"lines": ["stage validation ok"]}


@recon.get("/api/projects/{pid}/model")
def rmodel(pid: str, run: str | None = None):
    p = R["projects"][pid]
    if not p["has_model"]:
        raise HTTPException(404, "no finished model yet")
    base = f"/api/projects/{pid}/files/r_20261121-000001/exports/rev001"
    files = {"model.glb": {"bytes": len(p["glb"]), "url": f"{base}/model.glb"}, "model_preview.glb": {"bytes": len(p["glb"]), "url": f"{base}/model_preview.glb"}, "model.obj": {"bytes": 20, "url": f"{base}/model.obj"},
             "report.md": {"bytes": 5, "url": f"{base}/report.md"}}
    return {"project_id": pid, "run_id": "r_20261121-000001", "revision": "rev001", "files": files,
            "meta": {"unit": R["unit"], "extent": [17.19, 15.9, 11.8], "scale_status": R["scale_status"], "glb_error": None, "files": {"glb": "model.glb"}},
            "validation": {"summary": {"photos_total": 31, "photos_registered": 30, "reprojection_error_px": 0.32, "sparse_points": 14577, "dense_points": 451548, "faces": 345685,
                                       "watertight": False, "texture_sizes": [[2048, 2048]], "scale_status": R["scale_status"]},
                           "geometry_layers": {"directly_reconstructed": {"fraction": 0.9652}, "inferred": {"fraction": 0.0348}, "missing": {"boundary_loops": 6}},
                           "warnings": ["6 open boundary loops (holes/missing regions) at /home/fylume/fylume3d/data/projects/x"], "scale": {"status": R["scale_status"]}}}


@recon.get("/api/projects/{pid}/files/{run}/exports/{rev}/{name}")
def rfile(pid: str, run: str, rev: str, name: str):
    p = R["projects"][pid]
    data = p["glb"] if name.endswith(".glb") else b"o x\n" * 5
    return Response(data, media_type="application/octet-stream", headers={"Content-Length": str(len(data))})


@recon.get("/__test/jobs")
def rjobs():
    return {"ids": list(R["jobs"])}


@recon.post("/__test/state")
async def rstate(request: Request):
    R.update(await request.json())
    return {"ok": True}


@recon.post("/__test/run/{jid}")
def rrun(jid: str, done: int = 3, frac: float = 0.5):
    R["jobs"][jid].update(status="running", _done=done, _frac=frac, progress=(done + frac) / len(STAGES))
    return {"ok": True}


@recon.post("/__test/finish/{jid}")
def rfin(jid: str):
    j = R["jobs"][jid]
    j.update(status="succeeded", _done=len(STAGES), _frac=1.0, progress=1.0, finished=time.time())
    from .glbmaker import torus_glb
    R["projects"][j["project_id"]].update(has_model=True, glb=torus_glb() if R.get("pretty") else tiny_glb(True))
    return {"ok": True}
