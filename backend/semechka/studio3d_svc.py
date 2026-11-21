"""3D Studio: the part that talks to the Spark (docs/STUDIO3D.md).

Two private services sit behind it and the browser never talks to either: Studio3D (image/multiview to 3D, reference analysis, mesh tools; bearer token) and the
photogrammetry service (COLMAP/OpenMVS photo projects; private-network only). Everything here is plumbing that keeps three promises:

* the token is read from a file on every call, never stored, never returned, never logged;
* whatever the services say is cleaned of server paths before a person sees it;
* nothing is invented: a status is whatever the service last reported, and when the service cannot be reached the last stored status is shown as stored.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, AsyncIterator

import httpx

from . import media_extras

# Tests point this at a stub app (httpx.ASGITransport); in production it stays None and real HTTP is used.
TRANSPORT: httpx.AsyncBaseTransport | None = None

TERMINAL = ("succeeded", "failed", "cancelled")
GEN_TYPES = ("trellis2", "hunyuan21", "hunyuan2mv", "analyze_references", "refine", "export", "uv", "scale", "inspect")
GPU_TYPES = ("trellis2", "hunyuan21", "hunyuan2mv", "analyze_references")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
MESH_EXT = (".glb", ".obj", ".ply", ".stl")
FILE_EXT = (".glb", ".gltf", ".obj", ".mtl", ".ply", ".stl", ".fbx", ".png", ".jpg", ".jpeg")
MAX_UPLOAD = 40 * 1024 * 1024
MAX_PHOTO = 60 * 1024 * 1024
VIEW_SLOTS = ("front", "back", "left", "right", "top")
REL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(/[A-Za-z0-9][A-Za-z0-9._-]{0,80}){0,3}$")
PATH_RE = re.compile(r"(?:/home|/root|/tmp|/var|/opt|/usr|/mnt)/[^\s'\"|,;)\]]+")


class Studio3DError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def clean(text: Any, limit: int = 600) -> str:
    """A message from a service with every server path replaced, cut to a readable length."""
    t = PATH_RE.sub("(server path)", str(text or "")).replace("~/ai3d", "(server path)")
    return t[:limit]


def configured(cfg) -> bool:
    return bool(cfg.studio3d_url)


def availability(st, s, p, modes: dict | None = None) -> dict:
    """The 3D Studio navigation entry: {enabled, reason}. Offered only when this server has a Studio3D service set up and the person may use generated media
    (the same switch as the other Experiments); the routes check both again."""
    if not configured(st.cfg):
        return {"enabled": False, "reason": "3D Studio is not set up on this server."}
    if media_extras.media_on(s, p, st) is None:
        return {"enabled": False, "reason": "Pictures and videos are not available to you."}
    return {"enabled": True, "reason": ""}


def _token(cfg) -> str:
    try:
        t = cfg.studio3d_token_path.read_text().strip()
    except OSError:
        t = ""
    if not t:
        raise Studio3DError(503, "studio3d_not_configured", "3D Studio is not set up on this server: the service credential is missing. Tell your administrator.")
    return t


def _client(cfg, which: str, timeout: float) -> httpx.AsyncClient:
    if which == "recon":
        base, headers = cfg.recon3d_url, {}
        if not base:
            raise Studio3DError(503, "recon_not_configured", "Photo reconstruction is not set up on this server.")
    else:
        if not cfg.studio3d_url:
            raise Studio3DError(503, "studio3d_not_configured", "3D Studio is not set up on this server.")
        base, headers = cfg.studio3d_url, {"Authorization": "Bearer " + _token(cfg)}
    return httpx.AsyncClient(base_url=base, headers=headers, transport=TRANSPORT, timeout=httpx.Timeout(timeout, connect=5.0), follow_redirects=False)


def _fail(r: httpx.Response, which: str) -> Studio3DError:
    try:
        d = r.json().get("detail") or r.json().get("error")
    except Exception:  # noqa: BLE001
        d = r.text
    d = d if isinstance(d, str) else (d.get("message") if isinstance(d, dict) else json.dumps(d))
    name = "The photogrammetry service" if which == "recon" else "The 3D service"
    if r.status_code in (401, 403) and which != "recon":
        return Studio3DError(502, "studio3d_auth", "The 3D service did not accept this server's credential. Tell your administrator.")
    if r.status_code in (400, 404, 409, 413, 422):
        return Studio3DError(409 if r.status_code == 409 else (404 if r.status_code == 404 else 400), "rejected", clean(d) or f"{name} refused the request.")
    return Studio3DError(502, "service_error", f"{name} answered with an error ({r.status_code}). {clean(d, 200)}".strip())


async def call(cfg, which: str, method: str, path: str, *, body: Any = None, files: Any = None, data: dict | None = None, params: dict | None = None, timeout: float = 30) -> Any:
    try:
        async with _client(cfg, which, timeout) as c:
            r = await c.request(method, path, json=body, files=files, data=data, params=params)
    except Studio3DError:
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, httpx.RemoteProtocolError, httpx.ReadError):
        who = "The photogrammetry service" if which == "recon" else "The 3D service"
        raise Studio3DError(503, "service_unreachable", f"{who} on the Spark is not reachable right now. Your jobs are safe; try again in a moment.") from None
    if r.status_code >= 400:
        raise _fail(r, which)
    try:
        return r.json()
    except ValueError:
        raise Studio3DError(502, "service_error", "The service answered with something that is not JSON.") from None


async def open_stream(cfg, which: str, path: str) -> tuple[httpx.Response, httpx.AsyncClient]:
    """Start a download; the caller streams it and then closes both (see stream_response)."""
    c = _client(cfg, which, 600)
    try:
        r = await c.send(c.build_request("GET", path), stream=True)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
        await c.aclose()
        raise Studio3DError(503, "service_unreachable", "The 3D service on the Spark is not reachable right now.") from None
    if r.status_code >= 400:
        err = _fail(await _read(r), which)
        await c.aclose()
        raise err
    return r, c


async def _read(r: httpx.Response) -> httpx.Response:
    await r.aread()
    return r


async def iter_close(r: httpx.Response, c: httpx.AsyncClient) -> AsyncIterator[bytes]:
    try:
        async for chunk in r.aiter_bytes(1 << 16):
            yield chunk
    finally:
        await r.aclose()
        await c.aclose()


# ---- shaping what comes back --------------------------------------------------------------------------------------------------------------------------------------
MESH_KEYS = ("path", "bytes", "vertices", "faces", "size", "objects", "watertight_objects", "degenerate_faces", "has_uv", "has_vertex_colors", "textured_objects",
             "materials", "textures", "images", "channels", "problems", "valid", "readable", "error")


def mesh_out(m: dict) -> dict:
    o = {k: m.get(k) for k in MESH_KEYS if k in m}
    if isinstance(o.get("problems"), list):
        o["problems"] = [clean(x, 200) for x in o["problems"]][:8]
    if o.get("error"):
        o["error"] = clean(o["error"], 300)
    return o


def result_out(res: dict | None, files: list | None = None) -> dict | None:
    """The result of a finished generation job reduced to what the screen uses: validated mesh statistics, file names, and a reference analysis if there is one."""
    if not isinstance(res, dict):
        return None
    out: dict[str, Any] = {}
    if isinstance(res.get("meshes"), list):
        out["meshes"] = [mesh_out(m) for m in res["meshes"] if isinstance(m, dict)][:12]
    if isinstance(res.get("files"), list):
        out["files"] = [{"path": f.get("path"), "bytes": f.get("bytes")} for f in res["files"] if isinstance(f, dict) and isinstance(f.get("path"), str) and REL_RE.match(f["path"])][:60]
    if "text" in res:   # a reference analysis (Qwen3-VL): the model's answer, its reasoning if it gave any, and how long it took
        out["analysis"] = analysis_out(res)
    return out


def analysis_out(res: dict) -> dict:
    text = str(res.get("text") or "")[:60000]
    parsed = None
    try:
        v = json.loads(text)
        parsed = v if isinstance(v, dict) else None
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)   # the model sometimes wraps the JSON in prose; take the object if it parses, else show the text as it is
        if m:
            try:
                v = json.loads(m.group(0))
                parsed = v if isinstance(v, dict) else None
            except ValueError:
                parsed = None
    return {"text": text, "data": parsed, "reasoning": str(res.get("reasoning") or "")[:60000], "seconds": res.get("secs"), "finish": res.get("finish_reason")}


def fresh_fields(live: dict, kind: str) -> dict:
    """The columns of a stored job that a live record updates."""
    st = live.get("status") or "queued"
    if st == "interrupted":
        st = "failed"
    f = {"status": st if st in ("queued", "running", "succeeded", "failed", "cancelled") else "queued", "stage": clean(live.get("stage") or "", 80),
         "progress": float(live.get("progress") or 0.0), "wait_reason": clean(live.get("wait_reason") or "", 400), "error": clean(live.get("error") or "", 900) if live.get("error") else ""}
    if f["status"] == "failed" and not f["error"] and live.get("status") == "interrupted":
        f["error"] = "The photogrammetry job was interrupted (the service restarted). It can be started again."
    if f["status"] in TERMINAL:
        f["finished_at"] = float(live.get("finished") or time.time())
        f["wait_reason"] = ""
    return f


def recon_view(live: dict) -> dict:
    """A photogrammetry job in the shape of every other job: its own progress, the label of the stage that is running, and the real stage list."""
    stages = [{"key": x.get("key"), "label": x.get("label"), "status": x.get("status"), "progress": float(x.get("progress") or 0.0)} for x in (live.get("stages") or [])]
    run = next((x for x in stages if x["status"] == "running"), None)
    out = dict(live)
    out["stage"] = (run or {}).get("label") or live.get("stage") or ""
    out["stages"] = stages
    out["progress"] = 1.0 if live.get("status") == "succeeded" else min(0.99, float(live.get("progress") or 0.0))
    return out
