"""The brain overlay: a short contract whose every named section can be read."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from agentibrain import cli

BRAIN = cli.PROFILES_ROOT / "brain"
RETIRED = re.compile(
    r"(?:(?<![A-Za-z0-9])(?:doctrine_read|doctrine_lookup|doctrine_index|doctrine_brief|resource_list|resource_read"
    r"|prompt_get|project_rules_read)|agentihooks doctrine (?:read|index|lookup))(?![A-Za-z0-9_])"
)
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
def test_the_overlay_names_the_brain_connector_and_turns_nothing_else_on() -> None:
    """Verdict 31 of 29 December 2026: his plan names the connector here; disclosure would change the whole home."""
    manifest = yaml.safe_load((BRAIN / "profile.yml").read_text(encoding="utf-8"))
    assert manifest.get("connectors") == {"brain": {}}
    assert "disclosure" not in manifest


def _retired_reads(root: Path) -> dict[str, list[str]]:
    found = {
        str(path.relative_to(root)): RETIRED.findall(
            path.read_text(encoding="utf-8", errors="replace")
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
    return {name: hits for name, hits in found.items() if hits}


@pytest.mark.feature("overlay-contract")
def test_no_text_of_the_overlay_names_a_reading_tool_or_command_that_left(tmp_path: Path) -> None:
    """Operator, 2 January 2027: no custom tools, the FastMCP way; a text reads a document at its address."""
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "planted.md").write_text(
        "Call doctrine_read(id) or mcp__agentihooks__resource_read, or run agentihooks doctrine read ID.\n"
    )
    (tmp_path / "clean.md").write_text(
        "Read resource doctrine://rule/brain-tools; resource_reader and agentihooks doctrine reader are none.\n"
    )
    assert _retired_reads(tmp_path) == {
        "rules/planted.md": ["doctrine_read", "resource_read", "agentihooks doctrine read"]
    }
    assert _retired_reads(BRAIN) == {}


@pytest.mark.feature("overlay-contract")
def test_the_sections_state_the_client_defaults() -> None:
    from agentibrain import hooks_env

    text = (BRAIN / ".claude" / "rules" / "brain-session-context.md").read_text(encoding="utf-8")
    defaults = hooks_env.client_defaults(None)
    assert f"up to {defaults['BRAIN_HOT_ARCS_TOP_N']} hot arcs" in text
    assert f"{int(defaults['BRAIN_PAYLOAD_MAX_BYTES']):,} chars" in text
