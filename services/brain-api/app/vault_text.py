"""The text of the vault's files, kept in memory so a search reads only what changed.

A file is read again when its stat differs. Over NFS, an edit made on another
host shows once this client's attribute cache expires, a minute at most by default.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .search_scope import Owners, line_owners


@dataclass(frozen=True)
class VaultText:
    path: str
    stamp: tuple[int, int, int, int]
    lines: list[str]
    folded: str
    owners: Owners


_kept: dict[str, VaultText] = {}
_lock = threading.Lock()


def _fold(text: str) -> str:
    """Lower case, with the characters re.IGNORECASE also takes for an i or an s."""
    return text.replace("\u0130", "i").replace("\u0131", "i").replace("\u017f", "s").lower()


def _current(root: Path, file: str) -> VaultText | None:
    try:
        stat = os.stat(file)
        stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        kept = _kept.get(file)
        if kept and kept.stamp == stamp:
            return kept
        with open(file, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return None
    path = str(Path(file).relative_to(root))
    return VaultText(path, stamp, lines, _fold("".join(lines)), line_owners(path, lines))


def refresh(root: Path, base: Path, files: Iterable[str]) -> list[VaultText]:
    """The current text of `files`, which are all the files to search below `base`."""
    with _lock:
        found = {file: text for file in files if (text := _current(root, file))}
        for gone in [f for f in _kept if f.startswith(f"{base}{os.sep}") and f not in found]:
            del _kept[gone]
        _kept.update(found)
    return list(found.values())


def matching_lines(text: VaultText, word: str) -> set[int]:
    """Indices of the lines that hold a lower case word, in any letter case."""
    if any(not c.isascii() and c.lower() != c.upper() for c in word):
        pattern = re.compile(re.escape(word), re.IGNORECASE)
        return {i for i, line in enumerate(text.lines) if pattern.search(line)}
    found: set[int] = set()
    line = counted = 0
    at = text.folded.find(word)
    while at >= 0:
        line += text.folded.count("\n", counted, at)
        found.add(line)
        counted = text.folded.find("\n", at)
        if counted < 0:
            break
        at = text.folded.find(word, counted)
    return found
