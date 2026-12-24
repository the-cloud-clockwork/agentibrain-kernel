"""Which lines of a vault file a search for some projects may see.

Lesson and milestone logs hold entries of many projects in one file, so a line
belongs to the projects its entry header names, else to those of its file. Text
no project claims is visible to every project.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

from .feed import BRAIN_FEED_DIR, _parse_frontmatter
from .markers import _PROVENANCE_ATTR_RE, _PROVENANCE_RE, _listed, _slugify, claimed_projects

Owners = list[tuple[int, frozenset[str]]]
UNATTRIBUTED = frozenset({"", "unknown", "unattributed"})
_ENTRY_HEADER_RE = re.compile(r"^(?:##|- \[x\])\s+\d{4}-\d{2}-\d{2}T")


def requested(project: str) -> frozenset[str]:
    return frozenset(_listed(project))


@lru_cache(maxsize=4096)
def _names(claim: str, project: str) -> bool:
    claim, project = claim.lower(), project.lower()
    folder = _slugify(project.rsplit("/", 1)[-1], max_len=80)
    return claim in (project, folder) or project.endswith(f"/{claim}")


def _claims(attrs: dict[str, Any]) -> set[str]:
    return (claimed_projects(attrs) or {str(attrs.get("project") or "").strip()}) - UNATTRIBUTED


def _file_claims(rel: str, text: str) -> set[str]:
    claims = _claims(_parse_frontmatter(text)[0])
    parts = PurePosixPath(rel).parts
    if not claims and parts[:2] == ("left", "projects") and len(parts) > 3:
        return {parts[2]}
    return claims


def line_owners(rel: str, lines: list[str]) -> Owners:
    """Each run of lines and its projects; none for a fleet digest, which names no project."""
    if PurePosixPath(rel).is_relative_to(BRAIN_FEED_DIR):
        return []
    in_file = frozenset(_file_claims(rel, "".join(lines)))
    owners = [(0, in_file)]
    for i, line in enumerate(lines):
        if _ENTRY_HEADER_RE.match(line):
            named = _PROVENANCE_RE.search(line)
            claims = _claims(dict(_PROVENANCE_ATTR_RE.findall(named.group(1)))) if named else set()
            owners.append((i, frozenset(claims) or in_file))
    return owners


def visible_lines(owners: Owners, count: int, projects: frozenset[str]) -> list[bool]:
    """One flag per line of a file of `count` lines."""
    flags = [False] * count
    ends = [start for start, _ in owners[1:]] + [count]
    for (start, claims), end in zip(owners, ends, strict=False):
        if not claims or any(_names(claim, wanted) for claim in claims for wanted in projects):
            flags[start:end] = [True] * (end - start)
    return flags
