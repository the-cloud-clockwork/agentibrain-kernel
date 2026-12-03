"""The brain tick builds its synthesis prompt from the scan of its first keeper tick."""

from __future__ import annotations

from pathlib import Path

import brain_keeper
import brain_tick
import brain_tick_prompt
import markers
import pytest

CREATED = "2026-10-09T00:00:00+00:00"


def _arc(root: Path, folder: str, cluster_id: str, body: str) -> None:
    path = root / folder / f"{cluster_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"cluster_id: {cluster_id}", f"title: {cluster_id}", "heat: 2"]
    lines += ["region: left", "status: active", f"created: {CREATED}"]
    lines += ["source_sessions:", "  - s-one", "  - s-two", "synthesized: false", "---", ""]
    path.write_text("\n".join([*lines, body, ""]), encoding="utf-8")


def _settled_vault(root: Path) -> tuple[Path, Path]:
    """Write a small vault with lessons, decisions, signals and edges, then tick it to rest."""
    _arc(
        root,
        "clusters/2026-10-09",
        "arc-alpha",
        "<!-- @lesson -->\nPin the brain ops chart to a floating tag.\n<!-- @/lesson -->\n"
        "<!-- @edge type=related target=arc-beta -->\n",
    )
    _arc(
        root,
        "clusters/2026-10-09",
        "arc-beta",
        "<!-- @decision -->\nKeep one vault scan per brain tick.\n<!-- @/decision -->\n",
    )
    _arc(
        root,
        "left",
        "arc-gamma",
        "<!-- @signal severity=warning source=deploy -->\n"
        "The brain ops job ran past its deadline.\n<!-- @/signal -->\n",
    )
    feed = root / "brain-feed"
    feed.mkdir(parents=True, exist_ok=True)
    brain_keeper.tick(root, feed)
    brain_keeper.tick(root, feed)
    return root, feed


def _brain_tick_prompt(monkeypatch: pytest.MonkeyPatch, vault: Path, feed: Path) -> str:
    """Run a brain tick with synthesis on and return the prompt it sends."""
    sent: list[str] = []

    def _synthesize(prompt: str, *_args: object, **_kwargs: object) -> str:
        sent.append(prompt)
        return "ERROR: the fixture stops the tick after its prompt"

    monkeypatch.setattr(brain_tick, "synthesize", _synthesize)
    monkeypatch.setattr(brain_tick, "CLICKHOUSE_URL", "")
    monkeypatch.setattr(brain_tick, "EVENT_BUS_REDIS_URL", "")
    brain_tick.run_tick(vault, feed, inference_url="http://inference.fixture")
    assert len(sent) == 1
    return sent[0]


def test_a_brain_tick_prompt_matches_a_standalone_prompt_on_a_settled_vault(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vault, feed = _settled_vault(tmp_path / "ticked")
    standalone_vault, standalone_feed = _settled_vault(tmp_path / "standalone")

    prompt = _brain_tick_prompt(monkeypatch, vault, feed)
    standalone, _ = brain_tick_prompt.build_prompt(standalone_vault, standalone_feed)

    assert prompt == standalone


def test_a_prompt_given_the_first_tick_counts_runs_no_second_tick(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vault, feed = _settled_vault(tmp_path)
    counts = brain_keeper.tick(vault, feed)

    def _no_tick(*_args: object, **_kwargs: object) -> dict:
        raise AssertionError("prompt building ran a second keeper tick")

    monkeypatch.setattr(brain_keeper, "tick", _no_tick)
    prompt, stats = brain_tick_prompt.build_prompt(vault, feed, stats=counts)

    assert stats == counts
    assert f"- {counts['arcs_scanned']} arcs scanned" in prompt


def test_a_prompt_from_given_counts_matches_the_prompt_of_its_own_tick(tmp_path: Path) -> None:
    vault, feed = _settled_vault(tmp_path)

    own, counts = brain_tick_prompt.build_prompt(vault, feed)
    reused, _ = brain_tick_prompt.build_prompt(vault, feed, stats=counts)

    assert reused == own


def test_a_prompt_from_the_first_tick_scan_parses_no_body_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vault, feed = _settled_vault(tmp_path)
    cache: dict[str, list[markers.Marker]] = {}
    counts = brain_keeper.tick(vault, feed, marker_cache=cache)
    fresh, _ = brain_tick_prompt.build_prompt(vault, feed, stats=counts)
    parses: list[str] = []
    find_markers = markers.find_markers

    def _counted(text: str, marker_type: str | None = None) -> list[markers.Marker]:
        parses.append(text)
        return find_markers(text, marker_type)

    monkeypatch.setattr(markers, "find_markers", _counted)
    cached, _ = brain_tick_prompt.build_prompt(vault, feed, stats=counts, marker_cache=cache)

    assert cache
    assert parses == []
    assert cached == fresh


def test_a_body_changed_after_the_first_tick_is_parsed_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vault, feed = _settled_vault(tmp_path)
    cache: dict[str, list[markers.Marker]] = {}
    counts = brain_keeper.tick(vault, feed, marker_cache=cache)
    for alpha in sorted(vault.rglob("arc-alpha.md")):
        alpha.write_text(alpha.read_text(encoding="utf-8").replace("heat: 2", "heat: 7"))
    for beta in sorted(vault.rglob("arc-beta.md")):
        beta.write_text(
            beta.read_text(encoding="utf-8")
            + "<!-- @lesson -->\nRead the phase lines while the run is live.\n<!-- @/lesson -->\n"
        )
    fresh, _ = brain_tick_prompt.build_prompt(vault, feed, stats=counts)
    parses: list[str] = []
    find_markers = markers.find_markers

    def _counted(text: str, marker_type: str | None = None) -> list[markers.Marker]:
        parses.append(text)
        return find_markers(text, marker_type)

    monkeypatch.setattr(markers, "find_markers", _counted)
    cached, _ = brain_tick_prompt.build_prompt(vault, feed, stats=counts, marker_cache=cache)

    assert len(parses) == 1
    assert "Read the phase lines while the run is live." in parses[0]
    assert cached == fresh


def test_a_brain_tick_runs_one_keeper_tick_and_no_parse_after_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vault, feed = _settled_vault(tmp_path)
    parses: list[str] = []
    parses_after_tick: list[int] = []
    tick = brain_keeper.tick
    find_markers = markers.find_markers

    def _counted_tick(*args: object, **kwargs: object) -> dict:
        stats = tick(*args, **kwargs)
        parses_after_tick.append(len(parses))
        return stats

    def _counted_parse(text: str, marker_type: str | None = None) -> list[markers.Marker]:
        parses.append(text)
        return find_markers(text, marker_type)

    monkeypatch.setattr(brain_keeper, "tick", _counted_tick)
    monkeypatch.setattr(markers, "find_markers", _counted_parse)
    _brain_tick_prompt(monkeypatch, vault, feed)

    assert parses_after_tick == [len(parses)]
