"""Which arcs are shown: one per normalized title, those of the session's repository before hotter ones, a few."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from typing import TypeVar

T = TypeVar("T")
WORD = re.compile(r"\w+")


def normalized(title: str) -> str:
    return " ".join(WORD.findall(title.casefold())) or title


def unique(items: Iterable[T], title: Callable[[T], str]) -> list[T]:
    """The first item of each normalized title, in the order given."""
    found: dict[str, T] = {}
    for item in items:
        found.setdefault(normalized(title(item)), item)
    return list(found.values())


def _cells(row: str) -> list[str]:
    return [cell.strip().strip("`") for cell in row.strip().strip("|").split("|")]


def _title(row: str) -> str:
    cells = _cells(row)
    return cells[4] if len(cells) > 4 and cells[4] else cells[0]


def _heat(row: str) -> int:
    cells = _cells(row)
    return int(cells[1]) if len(cells) > 1 and cells[1].isdigit() else 0


def shortened(content: str, limit: int, own: Collection[str] = ()) -> str:
    """The text with the rows of its arc table chosen and ordered; text without such a table as it is."""
    lines = content.splitlines()
    heads = (
        at for at, line in enumerate(lines) if line.strip().startswith("| Arc") and "Heat" in line
    )
    first = next(heads, len(lines)) + 2
    if limit <= 0 or first >= len(lines):
        return content
    last = first
    while last < len(lines) and lines[last].strip().startswith("|"):
        last += 1
    rows = sorted(lines[first:last], key=lambda row: (_cells(row)[0] not in own, -_heat(row)))
    kept = unique(rows, _title)[:limit]
    dropped = len(rows) - len(kept)
    more = [f"| ... | ... | ... | ... | *({dropped} more arcs trimmed)* |"] if dropped else []
    return "\n".join([*lines[:first], *kept, *more, *lines[last:]])
