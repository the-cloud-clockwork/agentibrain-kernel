"""The server's own process over HTTP: who is answered, who is refused and what never leaves it."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from .conftest import UPSTREAM_TOKEN, Running, Upstream, command, server_environment

KEY = "inbound-key"
Serve = Callable[..., Running]


@pytest.mark.feature("mcp-inbound-auth")
@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({}, "MCP_PROXY_API_KEY"),
        ({"MCP_AUTH_MODE": "required", "MCP_PROXY_API_KEY": ""}, "MCP_PROXY_API_KEY"),
        ({"MCP_AUTH_MODE": "open", "MCP_PROXY_API_KEY": KEY}, "MCP_AUTH_MODE"),
        ({"MCP_AUTH_MODE": "", "MCP_PROXY_API_KEY": KEY}, "MCP_AUTH_MODE"),
    ],
)
def test_an_invalid_setting_refuses_the_start(settings: dict[str, str], named: str) -> None:
    done = subprocess.run(
        command(), env=server_environment(settings), capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 64
    assert named in done.stderr
    assert KEY not in done.stdout + done.stderr


@pytest.mark.feature("mcp-inbound-auth")
def test_only_the_key_in_its_own_header_is_answered(serve: Serve, upstream: Upstream) -> None:
    running = serve(MCP_PROXY_API_KEY=KEY)
    call = {"name": "brain_feed", "arguments": {}}
    refused = [
        {},
        {"X_API_Key": "wrong"},
        {"X_API_Key": "\xe9"},
        {"Authorization": f"Bearer {KEY}"},
    ]
    for headers in refused:
        assert running.rpc("initialize", **headers) == (401, None)
        assert running.rpc("tools/list", {}, **headers) == (401, None)
        assert running.rpc("tools/call", call, **headers) == (401, None)
        assert running.rpc("resources/read", {"uri": "brain://feed"}, **headers) == (401, None)
    assert upstream.asked == []
    status, listed = running.rpc("tools/list", {}, X_API_Key=KEY, Authorization="Bearer other")
    assert status == 200 and listed
    assert "brain_feed" in {tool["name"] for tool in listed["result"]["tools"]}


@pytest.mark.feature("mcp-inbound-auth")
def test_the_inbound_key_never_goes_upstream(serve: Serve, upstream: Upstream) -> None:
    running = serve(MCP_PROXY_API_KEY=KEY)
    call = {"name": "brain_feed", "arguments": {}}
    status, answer = running.rpc("tools/call", call, X_API_Key=KEY)
    assert status == 200 and answer
    assert '"id": "f1"' in answer["result"]["content"][0]["text"]
    ((path, _, headers),) = upstream.asked
    assert (path, headers["authorization"]) == ("/feed", f"Bearer {UPSTREAM_TOKEN}")
    assert not any(KEY in value for value in headers.values())


@pytest.mark.feature("mcp-inbound-auth")
def test_local_mode_asks_for_a_key_only_when_one_is_set(serve: Serve) -> None:
    assert serve(MCP_AUTH_MODE="local", MCP_PROXY_API_KEY="").rpc("tools/list", {})[0] == 200
    keyed = serve(MCP_AUTH_MODE="local", MCP_PROXY_API_KEY=KEY)
    assert keyed.rpc("tools/list", {})[0] == 401
    assert keyed.rpc("tools/list", {}, X_API_Key=KEY)[0] == 200


@pytest.mark.feature("mcp-inbound-auth")
def test_the_key_is_on_no_command_line(serve: Serve) -> None:
    running = serve(MCP_PROXY_API_KEY=KEY)
    assert KEY.encode() not in Path(f"/proc/{running.pid}/cmdline").read_bytes()


@pytest.mark.feature("mcp-http-transport")
def test_ping_is_open_and_the_old_stream_is_gone(serve: Serve) -> None:
    running = serve(MCP_PROXY_API_KEY=KEY)
    assert running.status("/ping") == 200
    assert running.status("/ping", Host="10.42.0.7:8080") == 200
    assert running.status("/sse") == 404


@pytest.mark.feature("mcp-http-transport")
def test_a_caller_inside_the_cluster_names_its_own_host(serve: Serve) -> None:
    running = serve(MCP_PROXY_API_KEY=KEY)
    named = "swarm-brain-mcp.swarm-brain.svc:8080"
    assert running.rpc("tools/list", {}, X_API_Key=KEY, Host=named)[0] == 200


@pytest.mark.feature("mcp-http-transport")
def test_a_whole_book_fits_in_one_call(serve: Serve, upstream: Upstream) -> None:
    upstream.answers["/ingest"] = {"errors": []}
    running = serve(MCP_PROXY_API_KEY=KEY)
    book = {"content": "x" * 5_000_000, "chunk_size": 2_500_000}
    status, answer = running.rpc(
        "tools/call", {"name": "brain_ingest", "arguments": book}, X_API_Key=KEY
    )
    assert status == 200 and answer
    assert '"chunks_sent": 2' in answer["result"]["content"][0]["text"]


@pytest.mark.feature("mcp-http-transport")
def test_sessions_are_kept_only_when_asked_for(serve: Serve) -> None:
    kept = serve(MCP_PROXY_API_KEY=KEY, MCP_PROXY_STATELESS="false")
    assert kept.rpc("tools/list", {}, X_API_Key=KEY)[0] == 400
