"""What the brain remembers of the session's own project, and which feed entries another project's session never sees."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from agentibrain.connector import arcs, source
from agentibrain.connector.feed import FRAME, Entry
from agentibrain.connector.settings import Settings
from agentibrain.connector.source import Refused, Unavailable

UNKNOWN = "unknown"
HOT_ARCS, LESSONS, INTENT = "hot-arcs", "lessons", "operator-intent"


@dataclass(frozen=True)
class Project:
    name: str
    id: str = UNKNOWN


@dataclass(frozen=True)
class Memory:
    arcs: list[dict[str, Any]] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)
    as_of: float = 0.0

    @property
    def own(self) -> frozenset[str]:
        return frozenset(arc["id"] for arc in self.arcs)


def _rows(answer: dict[str, Any], kind: str, project_id: str) -> list[dict[str, Any]]:
    rows = answer.get(kind)
    found = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return [row for row in found if row.get("projects") == [project_id]]


def _fetch(settings: Settings, project_id: str) -> dict[str, Any]:
    answer = source.get(settings, "/feed", {"project": project_id})
    if "scope" not in answer:
        raise Unavailable("this brain-api gives no project feed")
    if answer["scope"] != "project" or answer.get("project_id") != project_id:
        raise Refused("the project feed answered for another project")
    found = [
        {"id": str(row["ref"])[4:], "status": row.get("status", ""), "title": row.get("title", "")}
        for row in _rows(answer, "arcs", project_id)
        if str(row.get("ref")).startswith("arc:")
    ]
    lessons = [str(row.get("content", "")).strip() for row in _rows(answer, "lessons", project_id)]
    return {"arcs": found, "lessons": [lesson for lesson in lessons if lesson]}


def read(settings: Settings, project: Project) -> Memory:
    """The memory of this project alone; nothing for a project without an identity or one the brain refuses."""
    if project.id == UNKNOWN or not settings.url:
        return Memory()
    try:
        found, at = source.last_good(
            settings, f"project {project.id}", lambda: _fetch(settings, project.id)
        )
    except Refused:
        return Memory()
    return Memory(found["arcs"], found["lessons"], at)


def rendered(name: str, memory: Memory, settings: Settings, plan: str = "") -> str:
    """The project's block, its title included."""
    shown = arcs.unique(memory.arcs, lambda arc: arc["title"] or arc["id"])
    shown = shown[: settings.arcs] if settings.arcs > 0 else shown
    notes = [f"Plan: {plan}"] if plan else []
    if memory.as_of:
        at = datetime.fromtimestamp(memory.as_of, timezone.utc).isoformat(timespec="seconds")
        notes.append(f"Stale project memory: the brain is unreachable; last refreshed {at}.")
    lines = [*notes]
    if shown:
        first = shown[0]
        status = first["status"] or UNKNOWN
        lines += [f"Focus: {first['title']} ({status}; last active unknown).", "Hot arcs:"]
        lines += [f"* {arc['title']} [{arc['id']}]" for arc in shown]
    if memory.lessons:
        lines += ["Recent lessons:", *(f"* {lesson}" for lesson in memory.lessons)]
    if not shown and not memory.lessons:
        lines.append("No project memory yet.")
    text = f"[Project memory: {name}]\n{FRAME}" + "\n".join(lines)
    size = settings.entry_size
    return text.encode()[:size].decode(errors="ignore") if size > 0 else text


def admits(project: Project, entry: Entry) -> bool:
    """Whether a session of this project may read the entry. The fleet's arcs and lessons name no project, so the
    session gets these from its project's memory only."""
    if entry.id == INTENT:
        word = rf"(?<![\w-]){re.escape(project.name)}(?![\w-])"
        return bool(re.search(word, entry.content, re.IGNORECASE))
    return entry.id != LESSONS and not entry.id.startswith(HOT_ARCS)
