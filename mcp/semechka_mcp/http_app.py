"""Authenticated Streamable HTTP ASGI application for hosting the remote Semechka MCP Server.

Enforces Bearer token authentication on every /mcp request and forwards the caller's scoped
Semechka credential to Semechka's REST API via ContextVars so every agent inherits its exact
RBAC permissions, quotas, rate limits, job isolation, and audit trail."""
from __future__ import annotations

import json
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from . import SCHEMA_VERSION, __version__
from .client import SemechkaClient, current_bearer_token, current_transport_mode
from .server import build_mcp_server


class BearerAuthMCPMiddleware:
    """ASGI middleware enforcing Bearer auth on /mcp while keeping a clean /health probe."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in ("/health", "/healthz"):
            body = json.dumps({
                "ok": True,
                "service": "semechka-mcp",
                "version": __version__,
                "schema_version": SCHEMA_VERSION,
                "transport": "streamable-http",
            }).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
        auth = headers.get(b"authorization", b"").decode("latin-1").strip()
        if not auth.lower().startswith("bearer "):
            await self._deny(send, 401, "unauthenticated", "Missing Authorization: Bearer <semechka_token> header.")
            return
        raw_tok = auth[7:].strip()
        if not raw_tok.startswith("smk_") or len(raw_tok) < 16:
            await self._deny(send, 401, "invalid_token", "Invalid Semechka bearer token format.")
            return

        tok_reset = current_bearer_token.set(raw_tok)
        mode_reset = current_transport_mode.set("streamable-http")
        try:
            await self.app(scope, receive, send)
        finally:
            current_bearer_token.reset(tok_reset)
            current_transport_mode.reset(mode_reset)

    async def _deny(self, send: Send, status: int, code: str, message: str) -> None:
        body = json.dumps({"error": {"code": code, "message": message}}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"www-authenticate", b'Bearer realm="semechka-mcp"'),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def create_http_app(
    *,
    semechka_url: str | None = None,
    ca_bundle: str | None = None,
    host: str = "0.0.0.0",
    port: int = 8795,
) -> ASGIApp:
    """Create the authenticated Streamable HTTP ASGI app serving the official MCP endpoint at /mcp."""
    client = SemechkaClient(base_url=semechka_url, token="", ca_bundle=ca_bundle)
    mcp = build_mcp_server(client, host=host, port=port)
    inner: Any = mcp.streamable_http_app()
    return BearerAuthMCPMiddleware(inner)
