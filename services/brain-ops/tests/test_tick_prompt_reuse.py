"""The brain tick builds its synthesis prompt from the scan of its first keeper tick."""

from __future__ import annotations

from pathlib import Path

import brain_keeper
import brain_tick
import brain_tick_prompt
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
