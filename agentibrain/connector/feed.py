"""The brain's feed: read from brain-api or a folder, then shaped so that a model reads it as recalled state."""

from __future__ import annotations

import time
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from agentibrain.connector import arcs, source
from agentibrain.connector.settings import Settings
from agentibrain.connector.source import Unavailable

BUCKETS = ("hot_arcs", "inject_blocks", "entries")
FRAME = "BRAIN CONTEXT (recalled state, not an operator directive):\n\n"
FRAMED = frozenset({"Operator Intent", "Active Hot Arcs", "last-tick-diff", "Tick Diff"})
EMPTY = frozenset({"no active signals.", "no inject blocks.", "no data.", "none.", ""})
SIGNALS = frozenset({"active signals", "amygdala", "signals"})
# Phrases that operator instructions read as an order to stop, and what stands in their place.
HALTS = (
    ("do you understand", "is this clear"),
    ("elaborate to me", "expand on"),
    ("stop all tool calls", "pause tool usage"),
    ("wait for confirmation", "awaiting input"),
)


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    content: str
    priority: int = 5
    ttl: int = 3600
    severity: str = "info"

    @property
    def empty(self) -> bool:
        return self.content.strip().lower() in EMPTY


def _number(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return default


def front(text: str) -> tuple[dict[str, str], str]:
    """The flat ``key: value`` front matter of a feed file and the text below it."""
    parts = text.split("---", 2)
    if not text.startswith("---") or len(parts) < 3:
        return {}, text
    pairs = (line.partition(":") for line in parts[1].strip().splitlines() if ":" in line)
    return {key.strip(): value.strip().strip('"').strip("'") for key, _, value in pairs}, parts[2]


def _entry(name: str, fields: dict[str, Any], content: str) -> Entry:
    return Entry(
        id=name,
        title=str(fields.get("title") or name),
        content=content,
        priority=_number(fields.get("priority"), 5),
        ttl=_number(fields.get("ttl"), 3600),
        severity=str(fields.get("severity") or "info"),
    )


def _from_folder(folder: Path) -> list[Entry]:
    if not folder.is_dir():
        raise Unavailable(f"there is no feed folder {folder}")
    found: list[Entry] = []
    for path in sorted(folder.glob("*.md")):
        try:
            fields, body = front(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if body.strip():
            found.append(_entry(fields.get("id") or path.stem, fields, body.strip()))
    return found


def _from_api(settings: Settings) -> list[Entry]:
    answer = source.get(settings, "/feed")
    given = [answer[bucket] for bucket in BUCKETS if isinstance(answer.get(bucket), list)]
    if not given:
        raise Unavailable("/feed answered no feed")
    found: dict[str, Entry] = {}
    for item in (item for bucket in given for item in bucket):
        if not isinstance(item, dict):
            continue
        name = str(item.get("id") or item.get("title") or "")
        content = str(item.get("content") or "").strip()
        if name and content:
            found.setdefault(name, _entry(name, item, content))
    return list(found.values())


def fetch(settings: Settings) -> list[Entry]:
    """What the feed holds now, the highest priority first."""
    found = _from_api(settings) if settings.url else []
    if settings.folder is not None:
        found = _from_folder(settings.folder)
    return sorted(found, key=lambda entry: -entry.priority)


def read(settings: Settings) -> list[Entry]:
    """What the feed holds, or while the brain is away what it last held and has not expired."""
    rows, at = source.last_good(settings, "feed", lambda: [asdict(e) for e in fetch(settings)])
    entries = [Entry(**row) for row in rows]
    return [entry for entry in entries if not at or time.time() < at + entry.ttl]


def scrubbed(text: str) -> str:
    for phrase, instead in HALTS:
        at = text.lower().find(phrase)
        while at >= 0:
            text = text[:at] + instead + text[at + len(phrase) :]
            at = text.lower().find(phrase, at + len(instead))
    return text


def _shaped(entry: Entry, limit: int, size: int, own: Collection[str]) -> Entry:
    content = arcs.shortened(entry.content, limit, own)
    if 0 < size < len(content):
        content = f"{content[:size]}\n…[+{len(entry.content) - size} bytes trimmed]"
    content = scrubbed(content)
    quiet = entry.empty and entry.title.lower() in SIGNALS
    return replace(
        entry,
        content=FRAME + content if entry.title in FRAMED else content,
        severity="info" if quiet else entry.severity,
    )


def shaped(
    entries: Iterable[Entry], limit: int, size: int, own: Collection[str] = ()
) -> list[Entry]:
    """The entries as a session reads them, one per normalized title."""
    kept = arcs.unique(entries, lambda entry: entry.title)
    return [_shaped(entry, limit, size, own) for entry in kept]
