"""The feed, an arc and a vault file by address, and the prompt that starts a recall."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import Upstream


@pytest.fixture
def client(upstream: Upstream, monkeypatch: pytest.MonkeyPatch) -> Any:
    from fastmcp import Client
    from server import build_server
    from tools import arcs, vault

    monkeypatch.setattr(arcs, "BRAIN_API_URL", upstream.url)
    monkeypatch.setattr(arcs, "EMBED_URL", upstream.url)
    monkeypatch.setattr(arcs, "EMBED_KEY", "embeddings-key")
    monkeypatch.setattr(vault, "BRAIN_API_URL", upstream.url)
    return Client(build_server())


async def _text(client: Any, uri: str) -> str:
    (content,) = await client.read_resource(uri)
    return content.text


@pytest.mark.feature("mcp-content")
async def test_the_feed_an_arc_and_a_vault_file_are_read_by_address(
    client: Any, upstream: Upstream
) -> None:
    upstream.answers["/by-key/2026-12-01-queue"] = {"chunks": [{"text_preview": "It stalled."}]}
    upstream.answers["/vault/read"] = {
        "path": "left/a b.md",
        "size_bytes": 5,
        "content": "Notes",
        "truncated": False,
    }
    async with client:
        assert {str(found.uri) for found in await client.list_resources()} == {"brain://feed"}
        templates = {found.uri_template for found in await client.list_resource_templates()}
        assert templates == {"brain://arc/{cluster_id}", "brain://vault/{path*}"}
        assert json.loads(await _text(client, "brain://feed"))["id"] == "f1"
        arc = json.loads(await _text(client, "brain://arc/2026-12-01-queue"))
        assert (arc["text_preview"], arc["complete"]) == ("It stalled.", False)
        assert await _text(client, "brain://vault/left/a%20b.md") == "Notes"
    assert upstream.asked[-1][:2] == (
        "/vault/read",
        {"path": ["left/a b.md"], "max_bytes": ["100000"]},
    )


@pytest.mark.feature("mcp-content")
async def test_a_cut_vault_file_says_so(client: Any, upstream: Upstream) -> None:
    upstream.answers["/vault/read"] = {
        "path": "big.md",
        "size_bytes": 900_000,
        "content": "Start",
        "truncated": True,
    }
    async with client:
        said = await _text(client, "brain://vault/big.md")
    assert said.startswith("Start\n\n[cut:") and "900000 bytes" in said


@pytest.mark.feature("mcp-content")
@pytest.mark.parametrize(
    ("uri", "step"),
    [
        ("brain://vault/none.md", "vault_list"),
        ("brain://arc/none", "brain_search_arcs"),
        ("brain://feed", "brain-api"),
    ],
)
async def test_a_refusal_is_an_error_with_a_next_step_and_never_content(
    client: Any, upstream: Upstream, uri: str, step: str
) -> None:
    upstream.answers.clear()
    async with client:
        with pytest.raises(Exception, match=step) as refused:
            await client.read_resource(uri)
    assert upstream.url not in str(refused.value)


@pytest.mark.feature("mcp-content")
@pytest.mark.parametrize(
    "path", ["../x", "..%2F..%2Fetc%2Fpasswd", "a/%2e%2e/%2e%2e/x", "%2Fetc%2Fpasswd"]
)
def test_a_path_out_of_the_vault_is_refused_before_brain_api_is_asked(
    serve: Any, upstream: Upstream, path: str
) -> None:
    upstream.answers["/vault/read"] = {"content": "leaked", "truncated": False}
    running = serve(MCP_AUTH_MODE="local")
    status, answer = running.rpc("resources/read", {"uri": f"brain://vault/{path}"})
    assert status == 200 and answer and "error" in answer
    assert upstream.asked == []


@pytest.mark.feature("mcp-content")
async def test_an_arc_id_stays_one_segment_of_the_address(client: Any, upstream: Upstream) -> None:
    async with client:
        await client.call_tool("brain_get_arc", {"cluster_id": "../search?x=1"})
    assert upstream.asked[0][0].startswith("/by-key/") and "x" not in upstream.asked[0][1]


@pytest.mark.feature("mcp-content")
async def test_the_recall_prompt_names_the_question_the_project_and_the_tools(client: Any) -> None:
    async with client:
        given = {"query": "queue stalls", "project": "github.com/example/widgets"}
        said = await client.get_prompt("recall", given)
        tools = {tool.name for tool in await client.list_tools()}
    (message,) = said.messages
    assert "queue stalls" in message.content.text and given["project"] in message.content.text
    named = {"brain_search_arcs", "kb_search", "brain_get_arc", "vault_read"}
    assert named <= tools and all(name in message.content.text for name in named)


@pytest.mark.feature("mcp-content")
async def test_an_unexpected_error_keeps_its_detail_in_the_log(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import vault

    async def broken(*_given: Any, **_named: Any) -> str:
        raise RuntimeError("detail for the log")

    monkeypatch.setattr(vault, "http_request", broken)
    async with client:
        result = await client.call_tool("brain_feed", raise_on_error=False)
    assert result.is_error and "detail for the log" not in str(result.content)
