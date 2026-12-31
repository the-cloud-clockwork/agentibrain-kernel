"""The brain's MCP server under the real agentihooks: its FastMCP lint, and its proxy to the running process."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from brain_api import Api, fixture

APP = Path(__file__).resolve().parents[2] / "services" / "mcp" / "app"
KEY = "inbound-key"
CATEGORIES = ("tools.arcs", "tools.ingest", "tools.kb", "tools.tick", "tools.vault", "content")


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(APP))
    import server

    return server


@pytest.mark.feature("mcp-lint-gate")
async def test_the_brains_server_passes_the_lint_of_agentihooks(server: ModuleType) -> None:
    from scripts import mcp_lint

    found = mcp_lint.instruction_faults("the brain", server.INSTRUCTIONS)
    for path in sorted(APP.rglob("*.py")):
        found += mcp_lint.source_faults(path.name, path.read_text(encoding="utf-8"))
    for name in CATEGORIES:
        found += await mcp_lint.registration_faults(name, sys.modules[name].register)
    assert found + await mcp_lint.server_faults(server.build_server) == []


@pytest.mark.feature("mcp-lint-gate")
@pytest.mark.parametrize(
    ("line", "fault"),
    [
        ("from mcp.server.fastmcp import FastMCP", "imports the old server mcp.server.fastmcp"),
        ("mcp._tool_manager.list_tools()", "reaches into the private _tool_manager"),
    ],
)
def test_a_line_of_the_old_server_is_caught(line: str, fault: str) -> None:
    from scripts import mcp_lint

    text = (APP / "server.py").read_text(encoding="utf-8")
    assert mcp_lint.source_faults("server.py", f"{text}\n{line}\n") == [f"server.py {fault}"]


@pytest.mark.feature("mcp-lint-gate")
def test_instructions_past_their_limit_are_caught(server: ModuleType) -> None:
    from scripts import mcp_lint

    (fault,) = mcp_lint.instruction_faults("the brain", server.INSTRUCTIONS + "x" * 2_000)
    assert "characters of instructions, over 2000" in fault


@pytest.mark.feature("mcp-lint-gate")
async def test_a_blocking_tool_and_a_reader_without_its_hint_are_caught(
    server: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import mcp_lint

    def brain_feed() -> str:
        return ""

    monkeypatch.setattr(server.vault, "brain_feed", brain_feed)
    monkeypatch.setattr(server.vault, "READS", {})
    assert await mcp_lint.registration_faults("vault", server.vault.register) == [
        "vault registers brain_feed as a blocking function",
        "vault tool vault_read only reads by its name and carries no read only hint",
        "vault tool vault_list only reads by its name and carries no read only hint",
    ]


@pytest.mark.feature("mcp-lint-gate")
async def test_a_server_that_shows_errors_and_replaces_tools_is_caught(
    server: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import FastMCP

    from scripts import mcp_lint

    loose = {"mask_error_details": False, "on_duplicate": "replace"}
    monkeypatch.setattr(server, "FastMCP", lambda name, **given: FastMCP(name, **given | loose))
    assert await mcp_lint.server_faults(server.build_server) == [
        "the server shows a caller the detail of an unexpected error",
        "the server takes a second tool of one name without an error",
    ]


@pytest.fixture
def api() -> Iterator[Api]:
    running = Api()
    yield running
    running.close()


@pytest.fixture
def running_server(api: Api) -> Iterator[str]:
    """The brain's own MCP process with its key, in front of the recorded brain-api."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {
        "PATH": os.environ["PATH"],
        "BRAIN_API_URL": api.url,
        "MCP_PROXY_API_KEY": KEY,
        "MCP_PROXY_PORT": str(port),
    }
    process = subprocess.Popen([sys.executable, str(APP / "server.py")], env=env)
    try:
        _wait_for(f"http://127.0.0.1:{port}/ping", process)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(10)


def _wait_for(url: str, process: subprocess.Popen[bytes]) -> None:
    for _ in range(300):
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except (urllib.error.URLError, ConnectionError):
            pass
        if process.poll() is not None:
            break
        time.sleep(0.1)
    pytest.fail(f"the server never answered, exit code {process.poll()}")


@pytest.fixture
def shared(monkeypatch: pytest.MonkeyPatch, running_server: str) -> Iterator[Callable[..., Any]]:
    """The shared agentihooks server with the brain mounted by its address and key, for a home that names it."""
    from fastmcp import FastMCP
    from hooks.connectors import discovery
    from scripts.mcp_serving import connectors

    async def named(name: str) -> bool:
        return name == "brain"

    monkeypatch.setattr(connectors, "names_connector", named)

    def build(key: str) -> Any:
        monkeypatch.setenv("BRAIN_MCP_URL", running_server)
        monkeypatch.setenv("MCP_PROXY_API_KEY", key)
        discovery.load.cache_clear()
        outer: Any = FastMCP("shared")
        assert "brain" in connectors.mount(outer)
        return outer

    yield build
    discovery.load.cache_clear()


@pytest.mark.feature("mcp-shared-proxy")
async def test_the_shared_server_lists_reads_and_calls_the_running_brain(
    shared: Callable[..., Any], api: Api
) -> None:
    from fastmcp import Client

    async with Client(shared(KEY)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert len(names) == 10 and "brain_kb_search" in names
        assert {prompt.name for prompt in await client.list_prompts()} == {"brain_recall"}
        called = await client.call_tool("brain_brain_feed")
        assert json.loads(called.content[0].text) == fixture("feed.json")
        (read,) = await client.read_resource("brain://brain/feed")
        assert json.loads(read.text) == fixture("feed.json")
    assert [path for path, *_ in api.asked] == ["/feed", "/feed"]


@pytest.mark.feature("mcp-shared-proxy")
async def test_the_shared_server_gets_nothing_with_a_wrong_key(
    shared: Callable[..., Any], api: Api
) -> None:
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    async with Client(shared("wrong")) as client:
        assert await client.list_tools() == []
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("brain_brain_feed")
    assert api.asked == []


@pytest.mark.feature("mcp-daemon-only")
async def test_the_overlay_uses_only_the_daemon_for_search_and_arc_reads(
    shared: Callable[..., Any], api: Api
) -> None:
    from importlib.resources import files

    from fastmcp import Client

    overlay = files("agentibrain").joinpath("profiles", "brain")
    profile = yaml.safe_load(overlay.joinpath("profile.yml").read_text())
    assert "brain" in profile["connectors"]
    registration = json.loads(overlay.joinpath(".claude", ".mcp.json").read_text())
    assert registration["mcpServers"] == {}
    api.answers["/vault/search"] = {
        "results": [{"path": "arcs/queue.md", "title": "Queue", "score": 1}]
    }
    api.answers["/vault/read"] = {"content": "The queue drains in parallel."}

    async with Client(shared(KEY)) as client:
        result = await client.call_tool(
            "brain_kb_search", {"query": "queue", "include_artifact": False}
        )
        found = json.loads(result.content[0].text)
        assert found["count"] == 1
        assert found["results"][0]["ref"] == "arcs/queue.md"
        (read,) = await client.read_resource("brain://brain/arc/queue")
        arc = json.loads(read.text)
        assert arc["cluster_id"] == "queue"
        assert arc["content"] == "The queue drains in parallel."
    assert [path for path, *_ in api.asked] == ["/vault/search", "/vault/search", "/vault/read"]
