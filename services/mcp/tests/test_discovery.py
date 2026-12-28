from __future__ import annotations

import inspect
import json
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from .conftest import APP, UPSTREAM_TOKEN, Running, Upstream, server_environment
from .test_inventory import RECORDED


@pytest.mark.feature("mcp-discovery")
async def test_the_importable_server_has_the_package_version_and_module_level_tools() -> None:
    import server
    from fastmcp import Client
    from tools import arcs, ingest, kb, tick, vault

    async with Client(server.mcp) as client:
        initialized = await client.initialize()
        assert initialized.server_info.version == version("agentibrain")
        assert {tool.name for tool in await client.list_tools()} == set(RECORDED)
    functions = {
        name: getattr(module, name)
        for module in (arcs, ingest, kb, tick, vault)
        for name in RECORDED
        if hasattr(module, name)
    }
    assert set(functions) == set(RECORDED)
    assert all(
        inspect.iscoroutinefunction(fn) and ".<locals>." not in fn.__qualname__
        for fn in functions.values()
    )


@pytest.mark.feature("mcp-discovery")
async def test_brain_tags_and_only_search_and_feed_always_load() -> None:
    import server
    from fastmcp import Client

    async with Client(server.mcp) as client:
        tools = await client.list_tools()
        components = [
            *tools,
            *await client.list_resources(),
            *await client.list_resource_templates(),
            *await client.list_prompts(),
        ]
    assert all(
        "brain" in (part.meta or {}).get("fastmcp", {}).get("tags", []) for part in components
    )
    assert {tool.name for tool in tools if (tool.meta or {}).get("anthropic/alwaysLoad")} == {
        "kb_search",
        "brain_feed",
    }


@pytest.mark.feature("mcp-discovery")
def test_inspect_lists_the_complete_server_without_runtime_credentials() -> None:
    done = subprocess.run(
        [
            str(Path(sys.executable).with_name("fastmcp")),
            "inspect",
            f"{APP / 'server.py'}:mcp",
            "--format",
            "mcp",
            "--skip-env",
        ],
        env=server_environment({}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert {tool["name"] for tool in report["tools"]} == set(RECORDED)
    assert "brain://feed" in done.stdout
    assert "brain://arc/{cluster_id}" in done.stdout
    assert "brain://vault/{path*}" in done.stdout
    assert "recall" in done.stdout


@pytest.mark.feature("mcp-inbound-auth")
def test_required_mode_reads_the_router_token_and_refuses_a_missing_caller_token(
    serve: Any,
) -> None:
    running: Running = serve(MCP_AUTH_MODE="required")
    assert running.rpc("tools/list", {}) == (401, None)
    assert running.rpc("tools/list", {}, Authorization="Bearer wrong") == (401, None)
    status, listed = running.rpc("tools/list", {}, Authorization=f"Bearer {UPSTREAM_TOKEN}")
    assert status == 200 and listed
    assert {tool["name"] for tool in listed["result"]["tools"]} == set(RECORDED)


@pytest.mark.feature("mcp-inbound-auth")
def test_missing_router_configuration_refuses_required_mode_without_exposing_values() -> None:
    from auth import Refused, inbound_key

    with pytest.raises(Refused, match="KB_ROUTER_TOKEN"):
        inbound_key({"MCP_AUTH_MODE": "required"})
    assert (
        inbound_key({"MCP_AUTH_MODE": "required", "KB_ROUTER_TOKEN": "fixture-router"})
        == "fixture-router"
    )


@pytest.mark.feature("mcp-discovery")
async def test_every_tool_answers_its_recorded_fixture_through_the_client(
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import server
    from fastmcp import Client
    from tools import arcs, ingest, kb, tick, vault

    answers = {
        "/feed": {"hot_arcs": [], "id": "f1"},
        "/vault/read": {"content": "Notes", "truncated": False, "size_bytes": 5},
        "/vault/list": {"files": ["a.md"]},
        "/knowledge/detail": {"entity_id": "arc:a", "sections": []},
        "/search": {"results": []},
        "/by-key/a": {"chunks": [{"text_preview": "Preview"}]},
        "/tick": {"job_id": "job1", "status": "queued"},
    }

    async def request(_method: str, url: str, **_kwargs: Any) -> str:
        return json.dumps(answers[url.removeprefix(upstream.url)])

    for module in (arcs, ingest, tick, vault):
        monkeypatch.setattr(module, "BRAIN_API_URL", upstream.url)
    for module in (arcs, tick, vault):
        monkeypatch.setattr(module, "http_request", request)
    monkeypatch.setattr(arcs, "EMBED_URL", upstream.url)
    monkeypatch.setattr(arcs, "EMBED_KEY", "fixture-embeddings")
    monkeypatch.setattr(kb, "_search_embeddings", AsyncMock(return_value=[]))
    monkeypatch.setattr(kb, "_search_vault", AsyncMock(return_value=[]))
    upstream.answers["/ingest"] = {"errors": []}
    cases = {
        "brain_feed": ({}, answers["/feed"]),
        "vault_read": ({"path": "a.md"}, answers["/vault/read"]),
        "vault_list": ({}, answers["/vault/list"]),
        "brain_read_detail": ({"entity_id": "arc:a"}, answers["/knowledge/detail"]),
        "brain_get_arc": (
            {"cluster_id": "a"},
            {
                "cluster_id": "a",
                "source": "embeddings",
                "complete": False,
                "representation": "preview",
                "metadata": {},
                "text_preview": "Preview",
            },
        ),
        "brain_search_arcs": ({"query": "queue"}, {"query": "queue", "count": 0, "arcs": []}),
        "kb_search": (
            {"query": "queue"},
            {
                "query": "queue",
                "count": 0,
                "results": [],
                "sources_searched": ["artifact", "obsidian"],
            },
        ),
        "kb_brief": (
            {"query": "queue"},
            {
                "query": "queue",
                "hits": [],
                "brief": "Nothing found in the knowledge base for this query.",
                "candidate_refs": [],
            },
        ),
        "brain_ingest": (
            {"content": "Notes"},
            {
                "chunks_sent": 1,
                "total_chunks": 1,
                "title": None,
                "producer": "agent",
                "results": [{"chunk": 1, "ok": True, "status": 200, "detail": {"errors": []}}],
            },
        ),
        "brain_tick": (
            {"wait": False},
            {
                "job_id": "job1",
                "status": "queued",
                "no_ai": False,
                "waited": False,
                "note": "enqueued job job1; poll GET /tick/job1 for status",
            },
        ),
    }
    assert set(cases) == set(RECORDED)
    async with Client(server.mcp) as client:
        for name, (arguments, expected) in cases.items():
            result = await client.call_tool(name, arguments)
            assert json.loads(result.content[0].text) == expected, name
        (content,) = await client.read_resource("brain://arc/a")
        assert json.loads(content.text) == cases["brain_get_arc"][1]


@pytest.mark.feature("mcp-discovery")
def test_container_uses_the_module_http_entrypoint() -> None:
    dockerfile = (APP.parent / "Dockerfile").read_text()
    assert '"-m", "services.mcp", "--transport", "http", "--port", "8080"' in dockerfile
    assert (APP.parent / "__main__.py").is_file()
