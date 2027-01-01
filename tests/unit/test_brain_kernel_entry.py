"""The brain contract is a kernel entry of the overlay: every start text holds it once, and no role text does."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentibrain import cli

OVERLAY = cli.PROFILES_ROOT / "brain"
CONTRACT = OVERLAY / "CLAUDE.md"
ENTRY = "profile/brain/preamble"

loader = pytest.importorskip("hooks.doctrine.loader", reason="agentihooks is not installed")
layers = pytest.importorskip("hooks.doctrine.layers", reason="agentihooks is not installed")
compiled = pytest.importorskip("scripts.profiles.compiled", reason="agentihooks is not installed")


@pytest.mark.feature("overlay-contract")
def test_the_overlay_names_its_contract_as_one_kernel_entry() -> None:
    kernel = loader.load([layers.Layer("brain", OVERLAY)]).kernel
    assert set(kernel) == {ENTRY}
    assert kernel[ENTRY].path.resolve() == CONTRACT.resolve()
    assert (kernel[ENTRY].heading, kernel[ENTRY].text) == ("", "")


@pytest.mark.feature("overlay-contract")
def test_a_compiled_chain_holds_the_contract_once_in_the_kernel_and_not_in_the_role(
    tmp_path: Path,
) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Reader\n\nReads on demand.\n", encoding="utf-8")
    rules = {path.stem: path for path in (OVERLAY / ".claude" / "rules").glob("*.md")}
    found = compiled.origins([layers.Layer("brain", OVERLAY)], rules)
    start = compiled.build(found, [("reader", tmp_path), ("brain", OVERLAY)])
    contract = CONTRACT.read_text(encoding="utf-8").strip()
    assert start.kernel.count(contract) == 1
    assert contract.splitlines()[0] not in start.role
    assert "Reads on demand." in start.role
