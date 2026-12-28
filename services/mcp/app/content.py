"""The brain's content with an address, and the prompt that starts a recall."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any

from fastmcp.exceptions import ResourceError
from pydantic import Field
from tools import arcs, vault

if TYPE_CHECKING:
    from fastmcp import FastMCP


def _answer(raw: str, named: str, step: str) -> dict[str, Any]:
    """What brain-api answered; its refusal arrives as text and must not read as content."""
    try:
        answer = json.loads(raw)
    except json.JSONDecodeError:
        answer = {"error": "the answer is not JSON"}
    if "error" in answer:
        raise ResourceError(f"{named} was not read: {answer['error']}. {step}")
    return answer


async def feed() -> str:
    """The live feed: hot arcs, inject blocks, lessons, signals and operator intent."""
    raw = await vault.brain_feed()
    _answer(raw, "The feed", "Check that brain-api is up and holds its token.")
    return raw


async def arc(cluster_id: str) -> str:
    """The preview and metadata of one arc, by its cluster_id."""
    raw = await arcs.brain_get_arc(cluster_id)
    _answer(raw, f"Arc {cluster_id}", "Find its cluster_id with brain_search_arcs.")
    return raw


async def vault_file(path: str) -> str:
    """One file of the vault, by its path from the vault root."""
    raw = await vault.vault_read(path)
    found = _answer(raw, f"Vault file {path}", "Find its path with vault_list.")
    if not found["truncated"]:
        return found["content"]
    return f"{found['content']}\n\n[cut: the file has {found['size_bytes']} bytes, vault_read takes a larger max_bytes]"


async def recall(
    query: Annotated[str, Field(description="What to remember: a task, an error, a decision.")],
    project: Annotated[
        str, Field(description='Canonical project id, such as "github.com/owner/repo".')
    ] = "",
) -> str:
    """Ask the brain what is known about something before working on it."""
    scope = f' with project="{project}"' if project else ""
    return (
        f"Recall what the brain knows about: {query}\n\n"
        f"1. Search past work with brain_search_arcs{scope}, and lessons and documents with kb_search{scope}.\n"
        "2. Open the hits that match with brain_get_arc or vault_read. A preview is not the whole text.\n"
        "3. Say what was decided, what failed and what is still open, each with the path or cluster_id it comes from.\n"
        "4. Say so when the brain holds nothing on it. Never fill the gap with a guess."
    )


def register(mcp: FastMCP) -> None:
    mcp.resource("brain://feed", mime_type="application/json", tags={"brain"})(feed)
    mcp.resource("brain://arc/{cluster_id}", mime_type="application/json", tags={"brain"})(arc)
    mcp.resource("brain://vault/{path*}", mime_type="text/markdown", tags={"brain"})(vault_file)
    mcp.prompt(tags={"brain"})(recall)
