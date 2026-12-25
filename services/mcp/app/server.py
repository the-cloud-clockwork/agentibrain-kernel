#!/usr/bin/env python3
"""agentibrain-mcp — the brain's retrieval tools, content and recall prompt over streamable HTTP.

Tools query agentibrain-embeddings (pgvector), brain-api (vault text via /vault/search) and the
inference-gateway for LLM synthesis. All paths are HTTP — no filesystem coupling. `build_server`
composes the server and `main` runs it.
"""

from __future__ import annotations

import os
import sys

import content
import uvicorn
from auth import InboundKey, Refused, inbound_key
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from tools import arcs, ingest, kb, tick, vault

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


def build_server(key: str = "") -> FastMCP:
    """The server with every tool, resource and prompt; with a key, only a caller that sends it is answered."""
    mcp: FastMCP = FastMCP(
        "agentibrain",
        instructions=INSTRUCTIONS,
        auth=InboundKey(key) if key else None,
        on_duplicate="error",
        mask_error_details=True,
        list_page_size=PAGE,
    )
    for module in (arcs, ingest, kb, tick, vault, content):
        module.register(mcp)
    mcp.custom_route("/ping", methods=["GET"])(ping)
    return mcp


def main() -> None:
    try:
        key = inbound_key(os.environ)
    except Refused as exc:
        print(exc, file=sys.stderr)
        sys.exit(CONFIG_ERROR)
    app = build_server(key).http_app(
        stateless_http=(os.environ.get("MCP_PROXY_STATELESS") or "true") == "true",
        max_request_body_size=LARGEST_REQUEST,
    )
    port = int(os.environ.get("MCP_PROXY_PORT") or 8080)
    uvicorn.run(app, host="0.0.0.0", port=port, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
