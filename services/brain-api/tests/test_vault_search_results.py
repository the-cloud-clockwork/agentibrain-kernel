"""GET /vault/search: what a search returns, and which vault files it reads for it."""

from __future__ import annotations

import builtins
import io
import re
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

Search = Callable[..., list[dict[str, Any]]]


@pytest.fixture()
def search(vault: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Search:
    from app import vault_reader

    monkeypatch.setattr(vault_reader, "VAULT_ROOT", vault.resolve())

    def run(q: str, **params: Any) -> list[dict[str, Any]]:
        response = client.get("/vault/search", params={"q": q, "context_lines": 0, **params})
        assert response.status_code == 200
        return response.json()["results"]

    return run


@pytest.fixture()
def opened(vault: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []
    root = vault.resolve()
    real = io.open

    def record(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, (str, Path)) and Path(file).is_relative_to(root):
            names.append(str(Path(file).relative_to(root)))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", record)
    monkeypatch.setattr(io, "open", record)
    return names


def _note(vault: Path, rel: str, body: str) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return rel


def _paths(results: list[dict[str, Any]]) -> list[str]:
    return [row["path"] for row in results]


def test_a_second_search_opens_no_unchanged_file(
    vault: Path, search: Search, opened: list[str]
) -> None:
    _note(vault, "left/one.md", "quokka\n")
    _note(vault, "left/two.md", "wombat\n")
    first = search("quokka")
    opened.clear()

    assert search("quokka") == first
    assert _paths(search("wombat")) == ["left/two.md"]
    assert opened == []


def test_only_the_edited_file_is_read_again(vault: Path, search: Search, opened: list[str]) -> None:
    edited = _note(vault, "left/one.md", "quokka\n")
    _note(vault, "left/two.md", "quokka\n")
    search("quokka")
    _note(vault, edited, "quokka and a wombat\n")
    opened.clear()

    assert _paths(search("wombat")) == [edited]
    assert opened == [edited]


def test_startup_reads_the_vault_before_the_first_search(
    vault: Path, search: Search, opened: list[str]
) -> None:
    from app.main import app

    _note(vault, "left/one.md", "quokka\n")
    with TestClient(app):
        for thread in threading.enumerate():
            if thread.name == "vault-load":
                thread.join(timeout=30)
        opened.clear()

        assert _paths(search("quokka")) == ["left/one.md"]
        assert opened == []


def test_an_edited_an_added_and_a_removed_file_show_in_the_next_search(
    vault: Path, search: Search
) -> None:
    edited = _note(vault, "left/edited.md", "nothing\n")
    removed = _note(vault, "left/removed.md", "quokka\n")
    assert _paths(search("quokka")) == [removed]

    _note(vault, edited, "a quokka\n")
    added = _note(vault, "left/added.md", "quokka\n")
    (vault / removed).unlink()

    assert _paths(search("quokka")) == [added, edited]


def test_a_search_below_a_folder_keeps_the_rest_of_the_vault(vault: Path, search: Search) -> None:
    left = _note(vault, "left/one.md", "quokka\n")
    right = _note(vault, "right/one.md", "quokka\n")

    assert _paths(search("quokka")) == [left, right]
    assert _paths(search("quokka", prefix="right")) == [right]
    assert _paths(search("quokka", prefix="absent")) == []
    assert _paths(search("quokka")) == [left, right]


def test_the_best_match_comes_first_and_equal_scores_go_by_path(
    vault: Path, search: Search
) -> None:
    _note(vault, "left/b.md", "wombat\n")
    _note(vault, "left/a.md", "wombat\n")
    _note(vault, "left/both.md", "quokka\nwombat\n")
    _note(vault, "left/many.md", "quokka\n" * 40)
    _note(vault, "left/Quokka-name.md", "nothing\n")

    rows = search("quokka wombat")

    fields = ("path", "score", "match_count", "tokens_matched", "tokens_total", "filename_match")
    assert [tuple(row[f] for f in fields) for row in rows] == [
        ("left/many.md", 30, 40, 1, 2, False),
        ("left/both.md", 22, 2, 2, 2, False),
        ("left/Quokka-name.md", 10, 0, 0, 2, True),
        ("left/a.md", 1, 1, 1, 2, False),
        ("left/b.md", 1, 1, 1, 2, False),
    ]
    assert [s["line"] for s in rows[0]["snippets"]] == [1, 2, 3]
    assert rows[2]["title"] == "Quokka-name"
    assert search("quokka wombat", limit=2) == rows[:2]


def test_a_line_with_several_words_is_one_match_and_carries_its_context(
    vault: Path, search: Search
) -> None:
    _note(vault, "left/one.md", "first\nbefore\nquokka wombat quokka\nafter\nlast")

    [row] = search("quokka wombat", context_lines=1)

    assert row["match_count"] == 1
    assert row["snippets"] == [{"line": 3, "snippet": "before\nquokka wombat quokka\nafter"}]


def test_only_text_files_outside_the_skipped_folders_are_searched(
    vault: Path, search: Search
) -> None:
    kept = [_note(vault, f"left/one{suffix}", "quokka\n") for suffix in (".MD", ".txt")]
    _note(vault, "left/one.json", "quokka\n")
    _note(vault, ".trash/one.md", "quokka\n")
    (vault / "left/broken.md").write_bytes(b"\xff quokka\r\n")

    assert _paths(search("quokka")) == sorted([*kept, "left/broken.md"])


@pytest.mark.parametrize("word", ["—", "日本", "x—1", "café"])
def test_a_word_outside_ascii_is_found(vault: Path, search: Search, word: str) -> None:
    hit = _note(vault, "words/one.md", "first\nX—1 日本語 CAFÉ\n")
    _note(vault, "words/two.md", "x-1 cafe\n")

    [row] = search(word, prefix="words")

    assert (row["path"], row["snippets"][0]["line"]) == (hit, 2)


@pytest.mark.parametrize("word", [*"abcdefghijklmnopqrstuvwxyz", "é", "ß", "σ", "µ", "ı"])
def test_a_letter_matches_every_character_its_ignorecase_pattern_matches(
    vault: Path, search: Search, word: str
) -> None:
    cased = [c for c in map(chr, range(sys.maxunicode + 1)) if {c.lower(), c.upper()} != {c}]
    _note(vault, "left/cased.md", "\n".join(cased))
    expected = [i for i, c in enumerate(cased, 1) if re.search(re.escape(word), c, re.IGNORECASE)]

    [row] = [r for r in search(word, prefix="left", limit=200) if r["path"] == "left/cased.md"]

    assert row["match_count"] == len(expected)
    assert [s["line"] for s in row["snippets"]] == expected[:3]
