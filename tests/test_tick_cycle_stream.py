"""Tick cycle steps keep their child output for the request record and the run log."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
CYCLE = ROOT / "services/brain-ops/tick_cycle.py"


@pytest.fixture
def cycle_module() -> ModuleType:
    """Load the tick cycle module from its service directory."""
    spec = importlib.util.spec_from_file_location("tick_cycle_stream_test", CYCLE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_failing_step_keeps_its_output_and_error_text(cycle_module: ModuleType) -> None:
    step = cycle_module._run(
        [
            "-c",
            "import sys; print('out-line'); print('err-line', file=sys.stderr); sys.exit(3)",
        ]
    )

    assert not step.ok
    assert "out-line" in step.output
    assert "err-line" in step.output
