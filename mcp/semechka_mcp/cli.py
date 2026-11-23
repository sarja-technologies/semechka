"""CLI entrypoint for Semechka MCP Server (both Local STDIO bridge and Remote Streamable HTTP server)."""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .client import SemechkaClient, current_transport_mode
from .http_app import create_http_app
from .server import build_mcp_server


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="semechka-mcp",
        description="Official Semechka Model Context Protocol (MCP) server (STDIO bridge & Remote Streamable HTTP).",
    )
    ap.add_argument("--version", action="version", version=f"semechka-mcp {__version__}")
    ap.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=os.environ.get("SEMECHKA_MCP_TRANSPORT", "stdio"),
        help="MCP transport mode (default: stdio).",
    )
    ap.add_argument(
        "--semechka-url",
        default=os.environ.get("SEMECHKA_URL", "http://127.0.0.1:8787"),
        help="Base URL of the target Semechka server (env: SEMECHKA_URL).",
    )
    ap.add_argument(
        "--ca-bundle",
        default=os.environ.get("SEMECHKA_CA_BUNDLE", ""),
        help="Optional custom CA bundle path for verifying TLS certificates (env: SEMECHKA_CA_BUNDLE).",
    )
    ap.add_argument("--host", default=os.environ.get("SEMECHKA_MCP_HOST", "0.0.0.0"), help="Bind host for streamable-http.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("SEMECHKA_MCP_PORT", "8795")), help="Bind port for streamable-http.")
    ap.add_argument("--ssl-certfile", default=os.environ.get("SEMECHKA_MCP_SSL_CERT", ""), help="TLS certificate path for HTTPS.")
    ap.add_argument("--ssl-keyfile", default=os.environ.get("SEMECHKA_MCP_SSL_KEY", ""), help="TLS private key path for HTTPS.")

    args = ap.parse_args(argv)

    if args.transport == "stdio":
        current_transport_mode.set("stdio")
        client = SemechkaClient(base_url=args.semechka_url, ca_bundle=args.ca_bundle or None)
        mcp = build_mcp_server(client)
        mcp.run(transport="stdio")
        return

    import uvicorn

    app = create_http_app(
        semechka_url=args.semechka_url,
        ca_bundle=args.ca_bundle or None,
        host=args.host,
        port=args.port,
    )
    kwargs = {}
    if args.ssl_certfile and args.ssl_keyfile:
        kwargs["ssl_certfile"] = args.ssl_certfile
        kwargs["ssl_keyfile"] = args.ssl_keyfile
    elif args.ssl_certfile or args.ssl_keyfile:
        sys.exit("Both --ssl-certfile and --ssl-keyfile must be provided together.")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", **kwargs)


if __name__ == "__main__":
    main()
