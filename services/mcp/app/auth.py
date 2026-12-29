"""Who may call the brain's tools: the settings of the inbound key and its check on each request."""

from __future__ import annotations

import secrets
from collections.abc import Mapping

from fastmcp.server.auth import AccessToken, TokenVerifier
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send

REQUIRED, LOCAL = "required", "local"


class Refused(ValueError):
    """A setting the server does not start with."""


def inbound_key(env: Mapping[str, str]) -> str:
    mode = env.get("MCP_AUTH_MODE", REQUIRED)
    if mode not in (REQUIRED, LOCAL):
        raise Refused(f"MCP_AUTH_MODE={mode} is not required or local, refusing to start")
    key = env.get("MCP_PROXY_API_KEY", "")
    if mode == REQUIRED:
        key = env.get("MCP_PROXY_API_KEY", env.get("KB_ROUTER_TOKEN", ""))
        if not key:
            raise Refused(
                "MCP_AUTH_MODE=required: KB_ROUTER_TOKEN or legacy MCP_PROXY_API_KEY "
                "is absent or empty, refusing to start"
            )
    return key


class _KeyHeader:
    """Hands FastMCP the X-API-Key header as the bearer it checks; the caller's own bearer counts for nothing."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = MutableHeaders(scope=scope)
            key = headers.get("x-api-key")
            del headers["authorization"]
            if key:
                headers["authorization"] = f"Bearer {key}"
        await self._app(scope, receive, send)


class InboundKey(TokenVerifier):
    def __init__(self, key: str, *, legacy: bool = True) -> None:
        super().__init__()
        self._key = key.encode()
        self._legacy = legacy

    def get_middleware(self) -> list[Middleware]:
        headers = [Middleware(_KeyHeader)] if self._legacy else []
        return [*headers, *super().get_middleware()]

    async def verify_token(self, token: str) -> AccessToken | None:
        if not self._key or not secrets.compare_digest(token.encode(), self._key):
            return None
        return AccessToken(
            token=token,
            client_id="mcp-proxy-api-key" if self._legacy else "brain-router",
            scopes=[],
        )
