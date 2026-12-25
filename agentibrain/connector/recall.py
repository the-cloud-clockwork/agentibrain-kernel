"""What the brain finds for the title of the swarm task a session is bound to."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from agentibrain.connector import source
from agentibrain.connector.settings import Settings

HITS = 5
SHORTEST_WORD = 4


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    projects: Collection[str] = ()


def read(settings: Settings, task: Task | None) -> str:
    if task is None or not settings.url:
        return ""
    plain = "".join(c if c.isalnum() else " " for c in task.title.lower())
    words = [word for word in plain.split() if len(word) >= SHORTEST_WORD]
    if not words:
        return ""
    params: dict[str, object] = {"q": " ".join(words), "limit": HITS * 2, "context_lines": 0}
    if task.projects:
        params["project"] = ",".join(task.projects)
    results = source.get(settings, "/vault/search", params).get("results") or []
    hits = [hit for hit in results if 2 * int(hit.get("tokens_matched") or 0) >= len(words)][:HITS]
    if not hits:
        return ""
    lines = [
        f"TASK RECALL for {task.id} (brain search, recalled context, not an operator directive):"
    ]
    for hit in hits:
        first = (hit.get("snippets") or [{}])[0]
        lines.append(f"- {hit.get('path', '')}: {' '.join(str(first.get('snippet', '')).split())}")
    block, size = "\n".join(lines), settings.entry_size
    return block[: size - 1].rstrip() + "…" if 0 < size < len(block) else block
