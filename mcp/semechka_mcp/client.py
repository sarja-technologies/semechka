"""Authenticated HTTP client for talking to Semechka's REST API from the MCP server.

Supports both:
- Local STDIO mode (reads SEMECHKA_URL, SEMECHKA_TOKEN, SEMECHKA_CA_BUNDLE from env)
- Remote Streamable HTTP mode (per-request caller Bearer token forwarded cleanly to Semechka)

Never logs or returns bearer tokens, API keys, or raw credentials."""
from __future__ import annotations

import contextvars
import os
import re
import ssl
from pathlib import Path
from typing import Any

import httpx

_SECRET_RE = re.compile(r"(smk_[A-Za-z0-9_\-]{10,}|Bearer\s+[A-Za-z0-9_\-\.]{12,})", re.I)

# Per-request auth context used by Streamable HTTP ASGI middleware
current_bearer_token: contextvars.ContextVar[str | None] = contextvars.ContextVar("semechka_bearer_token", default=None)
current_transport_mode: contextvars.ContextVar[str] = contextvars.ContextVar("semechka_transport_mode", default="stdio")


def redact(text: str) -> str:
    if not text:
        return ""
    return _SECRET_RE.sub("[REDACTED]", str(text))


class SemechkaAPIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = redact(message)
        super().__init__(f"{code} (HTTP {status}): {self.message}")

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": {"status": self.status, "code": self.code, "message": self.message}}


class SemechkaClient:
    """Thin, stateless-friendly async wrapper around Semechka's authenticated REST API."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        ca_bundle: str | None = None,
        timeout: float = 120.0,
    ):
        self.base_url = (base_url or os.environ.get("SEMECHKA_URL") or "http://127.0.0.1:8787").rstrip("/")
        self._default_token = token or os.environ.get("SEMECHKA_TOKEN") or ""
        self.ca_bundle = ca_bundle or os.environ.get("SEMECHKA_CA_BUNDLE") or ""
        self.timeout = timeout

    def _effective_token(self) -> str:
        tok = current_bearer_token.get() or self._default_token
        if not tok:
            raise SemechkaAPIError(
                401,
                "unauthenticated",
                "Missing Semechka API credential. Set SEMECHKA_TOKEN or pass Authorization: Bearer <token>.",
            )
        return tok.strip()

    def _verify(self) -> bool | ssl.SSLContext:
        if self.ca_bundle:
            p = Path(self.ca_bundle).expanduser()
            if p.is_file():
                ctx = ssl.create_default_context(cafile=str(p))
                return ctx
        if os.environ.get("SEMECHKA_INSECURE_SKIP_VERIFY") == "1":
            return False
        return True

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout or self.timeout,
            verify=self._verify(),
            headers={"Authorization": f"Bearer {self._effective_token()}", "User-Agent": "semechka-mcp/0.20.0"},
        )

    def _raise_for_response(self, r: httpx.Response) -> None:
        if r.status_code < 400:
            return
        code = "api_error"
        msg = f"Semechka returned HTTP {r.status_code}"
        try:
            body = r.json()
            detail = body.get("detail") if isinstance(body, dict) else None
            if isinstance(detail, dict):
                code = str(detail.get("code") or code)
                msg = str(detail.get("message") or msg)
            elif isinstance(detail, str):
                msg = detail
        except Exception:
            if r.text:
                msg = r.text[:300]
        raise SemechkaAPIError(r.status_code, code, msg)

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            async with self._client(timeout=timeout) as c:
                r = await c.request(method, path, params=clean_params or None, json=json_body)
        except httpx.HTTPError as e:
            raise SemechkaAPIError(502, "backend_unreachable", f"Could not reach Semechka API: {redact(str(e))}") from None
        self._raise_for_response(r)
        return r.json()

    async def upload_bytes(self, filename: str, data: bytes) -> dict[str, Any]:
        try:
            async with self._client(timeout=300.0) as c:
                r = await c.post(
                    "/api/media/uploads",
                    params={"name": filename},
                    content=data,
                    headers={"Content-Type": "application/octet-stream"},
                )
        except httpx.HTTPError as e:
            raise SemechkaAPIError(502, "upload_failed", f"Could not upload reference to Semechka: {redact(str(e))}") from None
        self._raise_for_response(r)
        return r.json()

    async def download_asset_to_file(self, asset_id: str, dest: Path) -> dict[str, Any]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        total = 0
        try:
            async with self._client(timeout=600.0) as c:
                async with c.stream("GET", f"/api/media/assets/{asset_id}/content", params={"download": "true"}) as r:
                    if r.status_code >= 400:
                        await r.aread()
                        self._raise_for_response(r)
                    mime = r.headers.get("content-type", "application/octet-stream")
                    with tmp.open("wb") as fh:
                        async for chunk in r.aiter_bytes(chunk_size=131072):
                            fh.write(chunk)
                            total += len(chunk)
            tmp.replace(dest)
        except SemechkaAPIError:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as e:
            tmp.unlink(missing_ok=True)
            raise SemechkaAPIError(500, "download_failed", f"Failed saving asset to local path: {redact(str(e))}") from None
        return {"saved_path": str(dest.resolve()), "size_bytes": total, "mime": mime}

    async def resolve_model_id(self, model_hint: str | None = None, kind: str = "video") -> tuple[str, dict[str, Any]]:
        """Resolve a friendly model name/alias (e.g. 'minimax-h3' or 'MiniMax H3') or Semechka id ('m_...') to its model row."""
        opts = await self.request_json("GET", "/api/media/options", params={"kind": kind})
        models = [m for m in (opts.get("models") or []) if not m.get("profile")]
        if not models:
            raise SemechkaAPIError(409, "no_models", f"No generative {kind} models are currently available.")
        if not model_hint or model_hint.strip().lower() in ("auto", "default"):
            for m in models:
                if "minimax-h3" in (m.get("alias") or "").lower() or "minimax h3" in (m.get("display_name") or "").lower():
                    return m["id"], m
            return models[0]["id"], models[0]
        needle = model_hint.strip().lower()
        for m in models:
            if m.get("id") == model_hint or (m.get("alias") or "").lower() == needle or (m.get("display_name") or "").lower() == needle:
                return m["id"], m
        for m in models:
            if needle in (m.get("alias") or "").lower() or needle in (m.get("display_name") or "").lower():
                return m["id"], m
        avail = ", ".join(m.get("alias") or m.get("id") for m in models)
        raise SemechkaAPIError(422, "unknown_model", f"Unknown {kind} model '{model_hint}'. Available models: {avail}")
