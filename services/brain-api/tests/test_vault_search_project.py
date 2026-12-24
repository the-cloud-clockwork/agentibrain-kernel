"""Vault search with a project returns that project's text and the text no project claims."""

from __future__ import annotations

from pathlib import Path

import pytest

OWN = "github.com/org/alpha"
OTHER = "github.com/org/beta"
WORD = "saturated"

LESSONS = f"""---
id: lessons-2026-12-01
type: lesson-log
---

## 2026-12-01T10:00:00+00:00 — agent <!-- @provenance marker_id="mk-1" project_id="{OTHER}" -->

{WORD} beta lesson

## Heading inside the beta lesson

{WORD} beta tail

## 2026-12-01T11:00:00+00:00 — agent <!-- @provenance marker_id="mk-2" project_id="{OWN}" -->

{WORD} alpha lesson

## 2026-12-01T12:00:00+00:00 — agent

{WORD} unattributed lesson
"""


@pytest.fixture()
def search(vault: Path, client, monkeypatch: pytest.MonkeyPatch):
    from app import vault_reader

    monkeypatch.setattr(vault_reader, "VAULT_ROOT", vault.resolve())

    def run(**params) -> list[dict]:
        response = client.get("/vault/search", params={"q": WORD, "context_lines": 0, **params})
        assert response.status_code == 200
        return response.json()["results"]

    return run


def _note(vault: Path, rel: str, frontmatter: str = "", body: str = WORD) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: note\n{frontmatter}---\n\n{body}\n", encoding="utf-8")
    return rel


def _paths(results: list[dict]) -> set[str]:
    return {row["path"] for row in results}


def _text(results: list[dict]) -> str:
    return "\n".join(s["snippet"] for row in results for s in row["snippets"])


def test_a_search_without_a_project_returns_every_project(vault: Path, search):
    own = _note(vault, "left/own.md", f"project: {OWN}\n")
    other = _note(vault, "left/other.md", f"project: {OTHER}\n")
    digest = _note(vault, "brain-feed/lessons.md")

    results = search()

    assert _paths(results) == {own, other, digest}
    assert results[0]["snippets"] == [{"line": 5, "snippet": WORD}]


def test_a_project_search_returns_its_files_and_the_files_without_a_project(vault: Path, search):
    own = _note(vault, "left/own.md", f"project: {OWN}\n")
    free = _note(vault, "left/free.md")
    _note(vault, "left/other.md", f"project: {OTHER}\n")

    assert _paths(search(project=OWN)) == {own, free}


def test_a_project_search_reads_a_shared_log_entry_by_entry(vault: Path, search):
    log = vault / "left/reference/lessons-2026-12-01.md"
    log.write_text(LESSONS, encoding="utf-8")

    [row] = search(project=OWN)

    assert row["match_count"] == 2
    assert _text([row]) == f"{WORD} alpha lesson\n{WORD} unattributed lesson"


def test_context_lines_never_carry_a_neighbour_entry_of_another_project(vault: Path, search):
    log = vault / "left/reference/lessons-2026-12-01.md"
    log.write_text(LESSONS, encoding="utf-8")

    assert "beta" not in _text(search(project=OWN, context_lines=10))


def test_a_milestone_log_is_read_entry_by_entry(vault: Path, search):
    entry = (
        '- [x] 2026-12-01T1{n}:00:00+00:00 — agent <!-- @provenance project_id="{project}" -->\n'
    )
    body = "".join(
        entry.format(n=n, project=project) + f"  {WORD} {project}\n\n"
        for n, project in enumerate([OTHER, OWN])
    )
    _note(vault, "daily/2026-12-01.md", body=body)

    assert _text(search(project=OWN)).strip() == f"{WORD} {OWN}"


def test_the_filter_runs_before_the_limit(vault: Path, search):
    for n in range(3):
        _note(vault, f"left/{WORD}-{n}.md", f"project: {OTHER}\n")
    own = _note(vault, "left/own.md", f"project: {OWN}\n")

    assert _paths(search(project=OWN, limit=1)) == {own}


@pytest.mark.parametrize(
    "claim, visible",
    [
        (f"project_id: {OWN}\n", True),
        (f"project_id: {OTHER}\n", False),
        (f"projects: {OTHER},{OWN}\n", True),
        (f"project_id: {OTHER}\nproject: alpha\n", False),
        ("project: alpha\n", True),
        ("project: org/alpha\n", True),
        ("project: other/alpha\n", False),
        ("project: beta\n", False),
        ("project: unknown\n", True),
        ("project: unattributed\n", True),
        ("project_id: unknown\n", True),
    ],
)
def test_each_recorded_form_of_a_project_is_understood(vault: Path, search, claim, visible):
    rel = _note(vault, "amygdala/note.md", claim)

    assert _paths(search(project=OWN)) == ({rel} if visible else set())


def test_a_project_folder_names_its_project(vault: Path, search):
    own = _note(vault, "left/projects/my-repo/VISION.md")
    _note(vault, "left/projects/beta/VISION.md")
    _note(vault, "left/note.md", "project: my_repo\n")

    assert _paths(search(project="github.com/org/my.repo")) == {own}


def test_several_projects_are_searched_together(vault: Path, search):
    own = _note(vault, "left/own.md", f"project: {OWN}\n")
    other = _note(vault, "left/other.md", f"project: {OTHER}\n")
    _note(vault, "left/third.md", "project: github.com/org/gamma\n")

    assert _paths(search(project=f"{OWN},{OTHER}")) == {own, other}


def test_a_project_search_skips_the_fleet_digests(vault: Path, search):
    _note(vault, "brain-feed/lessons.md")
    _note(vault, "brain-feed/ticks/tick.md")

    assert search(project=OWN) == []
    assert search(project=OWN, prefix="brain-feed") == []


def test_a_file_name_of_another_project_is_not_a_hit(vault: Path, search):
    _note(vault, f"left/{WORD}.md", f"project: {OTHER}\n", body="nothing here")

    assert search(project=OWN) == []
