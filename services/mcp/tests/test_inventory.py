"""The tools the server offers are those of the server it replaced, whose inventory is recorded beside this test."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

RECORDED = json.loads((Path(__file__).parent / "inventory.json").read_text(encoding="utf-8"))
WRITERS = {"brain_ingest", "brain_tick"}


def _bare(schema: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in schema.items() if name not in ("title", "description")}


async def _tools() -> dict[str, Any]:
    from fastmcp import Client
    from server import build_server

    async with Client(build_server()) as client:
        return {tool.name: tool for tool in await client.list_tools()}


@pytest.mark.feature("mcp-tool-inventory")
async def test_every_tool_keeps_its_name_arguments_defaults_and_output() -> None:
    served = {
        name: {
            "arguments": {a: _bare(s) for a, s in tool.input_schema["properties"].items()},
            "required": tool.input_schema.get("required", []),
            "output": {a: _bare(s) for a, s in tool.output_schema["properties"].items()},
        }
        for name, tool in (await _tools()).items()
    }
    assert served == RECORDED


@pytest.mark.feature("mcp-tool-inventory")
async def test_every_argument_is_described_and_only_the_writers_write() -> None:
    tools = await _tools()
    for tool in tools.values():
        for name, schema in tool.input_schema["properties"].items():
            assert schema.get("description"), f"{tool.name} says nothing of {name}"
    assert {name for name, tool in tools.items() if not tool.annotations.read_only_hint} == WRITERS


@pytest.mark.feature("mcp-tool-inventory")
async def test_an_argument_a_tool_does_not_know_is_an_error_that_names_it() -> None:
    from fastmcp import Client
    from server import build_server

    given = {"path": "a.md", "lines": 3}
    async with Client(build_server()) as client:
        result = await client.call_tool("vault_read", given, raise_on_error=False)
    assert result.is_error and "lines" in result.content[0].text
