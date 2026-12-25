"""The brain overlay: a short contract whose every named section can be read."""

from __future__ import annotations

import re

import pytest
import yaml

from agentibrain import cli

BRAIN = cli.PROFILES_ROOT / "brain"
CONTRACT = (BRAIN / "CLAUDE.md").read_text(encoding="utf-8")
NAMED = re.findall(r"`rule/([\w-]+)`", CONTRACT)


@pytest.mark.feature("overlay-contract")
def test_the_contract_is_short_and_one_section() -> None:
    assert len(CONTRACT) <= 800
    assert not re.search(r"^## ", CONTRACT, re.MULTILINE)


@pytest.mark.feature("overlay-contract")
def test_the_contract_names_every_section_and_each_can_be_read() -> None:
    shipped = {path.stem for path in (BRAIN / ".claude" / "rules").glob("*.md")}
    assert NAMED and set(NAMED) == shipped
    for name in NAMED:
        assert name.startswith("brain-"), "a rule of the same name in a bundle would replace it"
        text = (BRAIN / ".claude" / "rules" / f"{name}.md").read_text(encoding="utf-8")
        _, front, body = text.split("---\n", 2)
        assert yaml.safe_load(front)["description"] and body.strip()


@pytest.mark.feature("overlay-contract")
def test_the_contract_names_the_front_door_skill() -> None:
    assert "`brain-memory` skill" in CONTRACT
    assert (BRAIN / ".claude" / "skills" / "brain-memory" / "SKILL.md").is_file()


@pytest.mark.feature("overlay-contract")
def test_the_sidecar_describes_the_contract_and_every_section() -> None:
    sidecar = yaml.safe_load((BRAIN / "doctrine.yaml").read_text(encoding="utf-8"))
    assert sidecar["version"] == 1
    described = sidecar["sections"]
    assert set(described) == {"profile/brain/preamble", *(f"rule/{name}" for name in NAMED)}
    assert all(0 < len(row["digest"]) <= 400 for row in described.values())


@pytest.mark.feature("overlay-contract")
def test_the_overlay_turns_nothing_on_for_the_chain_that_wears_it() -> None:
    """Either key would change every home that wears the overlay, its other profiles included."""
    manifest = yaml.safe_load((BRAIN / "profile.yml").read_text(encoding="utf-8"))
    assert not {"disclosure", "connectors"} & set(manifest)


@pytest.mark.feature("overlay-contract")
def test_the_sections_state_the_client_defaults() -> None:
    from agentibrain import hooks_env

    text = (BRAIN / ".claude" / "rules" / "brain-session-context.md").read_text(encoding="utf-8")
    defaults = hooks_env.client_defaults(None)
    assert f"up to {defaults['BRAIN_HOT_ARCS_TOP_N']} hot arcs" in text
    assert f"every {defaults['BRAIN_REFRESH_TOOL_CALLS']} tool calls" in text
    assert f"{int(defaults['BRAIN_PAYLOAD_MAX_BYTES']):,} chars" in text
