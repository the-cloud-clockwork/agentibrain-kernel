#!/usr/bin/env python3
"""agentibrain-mcp — the brain's retrieval tools, content and recall prompt over streamable HTTP.

Tools query agentibrain-embeddings (pgvector), brain-api (vault text via /vault/search) and the
inference-gateway for LLM synthesis. All paths are HTTP — no filesystem coupling. `build_server`
composes the server and `main` runs it.
"""

from __future__ import annotations

import argparse
import os
import sys

import content
import uvicorn
from auth import InboundKey, Refused, inbound_key
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from tools import arcs, ingest, kb, tick, vault

from agentibrain import __version__

INSTRUCTIONS = (
    "The brain holds what the fleet learned: work arcs, lessons, decisions, signals and the documents "
    "of its vault. Ask it before work that may have been done before.\n\n"
    "brain_feed tells what is current; kb_search and brain_search_arcs find; brain_get_arc and "
    "vault_read open what they found; brain_ingest keeps a document and brain_tick makes it searchable "
    "now. The vault is on another machine: only these tools reach it."
)
CONFIG_ERROR = 64
PAGE = 50
# brain_ingest takes a whole book in one call; the SDK stops at 4 MiB.
LARGEST_REQUEST = 16 * 1024 * 1024


async def ping(_request: Request) -> PlainTextResponse:
    return PlainTextResponse("pong")


def build_server(key: str = "", *, legacy: bool = True, required: bool = False) -> FastMCP:
    server = FastMCP(
        "agentibrain",
        instructions=INSTRUCTIONS,
        version=__version__,
        auth=InboundKey(key, legacy=legacy) if key or required else None,
        on_duplicate="error",
        mask_error_details=True,
        list_page_size=PAGE,
    )
    for module in (arcs, ingest, kb, tick, vault, content):
        module.register(server)
    server.custom_route("/ping", methods=["GET"])(ping)
    return server


def configured_server() -> FastMCP:
    try:
        key = inbound_key(os.environ)
    except Refused:
        key = ""
    return build_server(
        key,
        legacy="MCP_PROXY_API_KEY" in os.environ,
        required=os.environ.get("MCP_AUTH_MODE", "required") != "local",
    )


mcp = configured_server()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("http",), default="http")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MCP_PROXY_PORT") or 8080))
    args = parser.parse_args()
    try:
        key = inbound_key(os.environ)
    except Refused as exc:
        print(exc, file=sys.stderr)
        sys.exit(CONFIG_ERROR)
    app = build_server(key, legacy="MCP_PROXY_API_KEY" in os.environ).http_app(
        stateless_http=(os.environ.get("MCP_PROXY_STATELESS") or "true") == "true",
        max_request_body_size=LARGEST_REQUEST,
    )
    uvicorn.run(app, host="0.0.0.0", port=args.port, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
