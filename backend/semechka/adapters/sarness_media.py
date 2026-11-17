"""Sarness Engine image/video jobs.

Audited against the engine source (api/jobs.py, jobs/service.py, workflow/templates.py, api/library.py):
  POST   /v1/jobs {kind, simple, title, client_key}   client_key makes submission idempotent
  GET    /v1/jobs/{id}                                 status, progress (0-1), progress_text, error, generations[]
  GET    /v1/jobs?status=queued                        queue_position per job
  POST   /v1/jobs/{id}/cancel
  GET    /v1/files/{file_id}                           bytes (Bearer)
  DELETE /v1/generations/{id}?permanent=true           removes the output file and its library row
"""
from __future__ import annotations

import re

import httpx

from .base import AdapterError
from .openai_compat import _short

_PATH = re.compile(r"(?:/[\w.@+\-]+){3,}")
_IMAGE_KEYS = ("model", "prompt", "negative_prompt", "width", "height", "steps", "guidance", "seed", "scheduler",
               "reference_image", "denoise", "extra_references", "mask_image", "loras", "upscale", "batch_size")
_VIDEO_KEYS = ("model", "prompt", "negative_prompt", "width", "height", "frames", "fps", "steps", "guidance", "seed",
               "flow_shift", "start_image", "extra_references")


def clean_error(text) -> str:
    """User-safe engine message: no server file paths, bounded length."""
    return " ".join(_PATH.sub("<path>", str(text)).split())[:300]


def _h(key):
    return {"Authorization": f"Bearer {key}"} if key else {}


class SarnessMediaMixin:
    async def _call(self, method, path, *, json=None, timeout=20):
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.request(method, self.base_url + path, json=json, headers=_h(self.api_key))
        except httpx.HTTPError as e:
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e
        if r.status_code in (401, 403):
            raise AdapterError("Engine rejected the API token.", kind="auth")
        if r.status_code >= 400:
            try:
                d = r.json().get("detail", r.text)
            except ValueError:
                d = r.text
            if isinstance(d, dict):
                d = d.get("message") or d
            raise AdapterError(f"Sarness: {clean_error(d)}", status=422 if r.status_code == 422 else 502,
                               kind="rejected" if r.status_code < 500 else "backend_error")
        return r

    async def media_submit(self, kind: str, params: dict, client_key: str, title: str | None = None) -> str:
        keys = _IMAGE_KEYS if kind == "image" else _VIDEO_KEYS
        simple = {k: params[k] for k in keys if params.get(k) is not None}
        r = await self._call("POST", "/v1/jobs", json={"kind": kind, "simple": simple, "client_key": client_key,
                                                      "title": title or f"semechka {kind}"})
        return r.json()["id"]

    async def media_submit_profile(self, profile_id: str, inputs: dict, client_key: str, title: str | None = None) -> str:
        """Queue a composite-profile job (e.g. OpenJutsu). ``inputs`` holds plain values and engine file ids."""
        r = await self._call("POST", f"/v1/profiles/{profile_id}/jobs", json={"inputs": inputs, "client_key": client_key,
                                                                              "title": title or f"semechka {profile_id}"})
        return r.json()["id"]

    async def media_upload(self, data, mime: str, name: str) -> str:
        """Hand a source image to the engine (image editing, image-to-video). Returns the engine's file id.
        The engine keeps uploaded files in its own storage; it has no endpoint to delete them."""
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(900, connect=10)) as c:
                r = await c.post(self.base_url + "/v1/uploads", headers=_h(self.api_key),
                                 files={"file": (name, data, mime)})
        except httpx.HTTPError as e:
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e
        if r.status_code >= 400:
            raise AdapterError(f"Sarness refused the source file (HTTP {r.status_code}).", status=422, kind="rejected")
        return r.json()["id"]

    async def media_status(self, remote_id: str) -> dict:
        j = (await self._call("GET", f"/v1/jobs/{remote_id}")).json()
        status = j.get("status")
        pos = None
        if status == "queued":
            try:
                q = (await self._call("GET", "/v1/jobs?status=queued&limit=200")).json()
                pos = next((x.get("queue_position") for x in q if x.get("id") == remote_id), None)
            except AdapterError:
                pass
        err = j.get("error")
        if isinstance(err, dict):
            err = err.get("message")
        outs = []
        for g in j.get("generations") or []:
            outs.append({"ref": g.get("file_id") or (g.get("url") or "").rsplit("/", 1)[-1], "discard_id": g.get("id"),
                         "kind": g.get("type"), "width": g.get("width"), "height": g.get("height"),
                         "seed": g.get("seed"), "duration": g.get("duration"), "fps": g.get("fps"),
                         "frames": g.get("frames")})
        prog = j.get("progress")
        return {"status": status, "progress": float(prog) if isinstance(prog, (int, float)) else None,
                "text": clean_error(j.get("progress_text") or ""), "queue_position": pos,
                "error": clean_error(err) if err else None, "outputs": outs}

    async def media_cancel(self, remote_id: str) -> None:
        await self._call("POST", f"/v1/jobs/{remote_id}/cancel")

    async def media_fetch(self, ref: str, max_bytes: int) -> tuple[bytes, str]:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10)) as c:
                async with c.stream("GET", f"{self.base_url}/v1/files/{ref}", headers=_h(self.api_key)) as r:
                    if r.status_code >= 400:
                        raise AdapterError(f"Sarness could not return the file (HTTP {r.status_code}).")
                    if int(r.headers.get("content-length") or 0) > max_bytes:
                        raise AdapterError("The generated file is larger than this deployment allows.", kind="too_large")
                    buf = bytearray()
                    async for chunk in r.aiter_bytes():
                        buf += chunk
                        if len(buf) > max_bytes:
                            raise AdapterError("The generated file is larger than this deployment allows.", kind="too_large")
                    return bytes(buf), r.headers.get("content-type", "application/octet-stream").split(";")[0]
        except httpx.HTTPError as e:
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e

    async def media_fetch_to(self, ref: str, dest, max_bytes: int) -> str:
        """Stream a result file to ``dest`` (a path) without holding it in memory. Returns its content type. Removes ``dest`` on any failure."""
        import os
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(900, connect=10)) as c:
                async with c.stream("GET", f"{self.base_url}/v1/files/{ref}", headers=_h(self.api_key)) as r:
                    if r.status_code >= 400:
                        raise AdapterError(f"Sarness could not return the file (HTTP {r.status_code}).")
                    if int(r.headers.get("content-length") or 0) > max_bytes:
                        raise AdapterError("The generated file is larger than this deployment allows.", kind="too_large")
                    n = 0
                    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        async for chunk in r.aiter_bytes(1 << 20):
                            n += len(chunk)
                            if n > max_bytes:
                                raise AdapterError("The generated file is larger than this deployment allows.", kind="too_large")
                            f.write(chunk)
                    return r.headers.get("content-type", "application/octet-stream").split(";")[0]
        except httpx.HTTPError as e:
            os.path.exists(dest) and os.unlink(dest)
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e
        except BaseException:
            os.path.exists(dest) and os.unlink(dest)
            raise

    # ---- OpenJutsu Studio: the live trace of a profile job (engine contract 2.2). Read-only. ----------------------------------------------------
    async def _peek(self, path: str, *, timeout: float = 15, headers: dict | None = None):
        """GET that hands back the response whatever its status (the caller decides what a 404 means); network trouble and a refused token raise."""
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.get(self.base_url + path, headers={**_h(self.api_key), **(headers or {})})
        except httpx.HTTPError as e:
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e
        if r.status_code in (401, 403):
            raise AdapterError("Engine rejected the API token.", kind="auth")
        return r

    async def _peek_json(self, path: str, *, timeout: float = 15):
        """-> (status code, parsed JSON or None). 5xx raises as a hiccup (kind unreachable); 404 and other 4xx come back to the caller."""
        r = await self._peek(path, timeout=timeout)
        if r.status_code >= 500:
            raise AdapterError(f"Backend error: HTTP {r.status_code}", kind="unreachable")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    async def media_inspect(self, remote_id: str, after: int = 0):
        return await self._peek_json(f"/v1/jobs/{remote_id}/inspect?after={int(after)}")

    async def media_graph(self, remote_id: str):
        return await self._peek_json(f"/v1/jobs/{remote_id}/graph", timeout=30)

    async def media_history(self, remote_id: str):
        return await self._peek_json(f"/v1/jobs/{remote_id}/history", timeout=30)

    async def media_preview(self, remote_id: str, max_bytes: int = 4 * 1024 * 1024):
        """-> (status, jpeg bytes or None)."""
        r = await self._peek(f"/v1/jobs/{remote_id}/preview")
        if r.status_code >= 500:
            raise AdapterError(f"Backend error: HTTP {r.status_code}", kind="unreachable")
        if r.status_code != 200 or len(r.content) > max_bytes:
            return r.status_code, None
        return 200, r.content

    async def media_segment_open(self, remote_id: str, n: int, range_header: str | None):
        """Open (do not read) a completed segment of a profile job. -> (client, response) with the body unread: the caller streams it and then closes
        both. Nothing is buffered here, and the Range header is passed through so the browser can seek."""
        c = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10))
        try:
            req = c.build_request("GET", f"{self.base_url}/v1/jobs/{remote_id}/segments/{int(n)}",
                                  headers={**_h(self.api_key), **({"Range": range_header} if range_header else {})})
            r = await c.send(req, stream=True)
        except httpx.HTTPError as e:
            await c.aclose()
            raise AdapterError(f"Backend unreachable: {_short(e)}", kind="unreachable") from e
        if r.status_code in (401, 403):
            await r.aclose()
            await c.aclose()
            raise AdapterError("Engine rejected the API token.", kind="auth")
        return c, r

    async def media_estimate(self, profile_id: str, query: dict):
        from urllib.parse import urlencode
        q = urlencode({k: v for k, v in query.items() if v is not None})
        return await self._peek_json(f"/v1/profiles/{profile_id}/estimate?{q}", timeout=8)

    async def media_model_estimate(self, model_id: str, query: dict):
        """GET /v1/models/{id}/estimate?width=&height=&steps= : the engine's own recorded timings for an image model -> (status, JSON or None)."""
        from urllib.parse import quote, urlencode
        q = urlencode({k: v for k, v in query.items() if v is not None})
        return await self._peek_json(f"/v1/models/{quote(model_id, safe='')}/estimate?{q}", timeout=8)

    async def media_discard(self, discard_id: str) -> None:
        await self._call("DELETE", f"/v1/generations/{discard_id}?permanent=true")
