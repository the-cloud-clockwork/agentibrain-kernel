"""Which lines of a vault file a search for some projects may see.

Lesson and milestone logs hold entries of many projects in one file, so a line
belongs to the projects its entry header names, else to those of its file. Text
no project claims is visible to every project.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from .feed import BRAIN_FEED_DIR, _parse_frontmatter
from .markers import _PROVENANCE_ATTR_RE, _PROVENANCE_RE, _listed, _slugify, claimed_projects

UNATTRIBUTED = frozenset({"", "unknown", "unattributed"})
_ENTRY_HEADER_RE = re.compile(r"^(?:##|- \[x\])\s+\d{4}-\d{2}-\d{2}T")


def requested(project: str) -> frozenset[str]:
    return frozenset(_listed(project))


def _names(claim: str, project: str) -> bool:
    claim, project = claim.lower(), project.lower()
    if "/" in claim:
        return claim == project or project.endswith(f"/{claim}")
    return claim == project or _slugify(claim) == _slugify(project.rsplit("/", 1)[-1])


def _claims(attrs: dict[str, Any]) -> set[str]:
    return (claimed_projects(attrs) or {str(attrs.get("project") or "").strip()}) - UNATTRIBUTED


def _file_claims(rel: str, text: str) -> set[str]:
    claims = _claims(_parse_frontmatter(text)[0])
    parts = PurePosixPath(rel).parts
    if not claims and parts[:2] == ("left", "projects") and len(parts) > 3:
        return {parts[2]}
    return claims


def visible_lines(rel: str, lines: list[str], projects: frozenset[str]) -> list[bool]:
    """One flag per line. Fleet digests copy every project's text unnamed, so none of theirs show."""
    if PurePosixPath(rel).is_relative_to(BRAIN_FEED_DIR):
        return [False] * len(lines)

    def admitted(claims: set[str]) -> bool:
        return not claims or any(_names(claim, wanted) for claim in claims for wanted in projects)

    in_file = current = admitted(_file_claims(rel, "".join(lines)))
    flags = []
    for line in lines:
        if _ENTRY_HEADER_RE.match(line):
            named = _PROVENANCE_RE.search(line)
            claims = _claims(dict(_PROVENANCE_ATTR_RE.findall(named.group(1)))) if named else set()
            current = admitted(claims) if claims else in_file
        flags.append(current)
    return flags
