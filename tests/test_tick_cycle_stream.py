"""Tick cycle steps keep their child output for the request record and the run log."""

from __future__ import annotations

import importlib.util
import io
import os
import select
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
CYCLE = ROOT / "services/brain-ops/tick_cycle.py"

PARENT = r"""
import importlib.util
import sys
spec = importlib.util.spec_from_file_location("tick_cycle", sys.argv[1])
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
m._run(["-c", sys.argv[2], sys.argv[3]])
"""

CHILD = r"""
import sys
import time
from pathlib import Path
print("first line")
release = Path(sys.argv[1])
deadline = time.monotonic() + 60
while not release.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
print("last line")
"""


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


def test_a_step_line_reaches_the_cycle_output_while_the_step_runs(tmp_path: Path) -> None:
    release = tmp_path / "release"
    env = {key: value for key, value in os.environ.items() if key != "PYTHONUNBUFFERED"}
    parent = subprocess.Popen(
        [sys.executable, "-c", PARENT, str(CYCLE), CHILD, str(release)],
        stdout=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        ready, _, _ = select.select([parent.stdout], [], [], 20)
        first = parent.stdout.readline() if ready else ""
    finally:
        release.touch()
        rest, _ = parent.communicate(timeout=90)

    assert first == "first line\n"
    assert "last line" in rest
    assert parent.returncode == 0


def test_the_cycle_error_line_reaches_stdout_without_a_flush(
    cycle_module: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("BRAIN_ID", raising=False)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="utf-8"))

    code = cycle_module.main(["scheduled", "--vault", str(tmp_path), "--mode", "unknown"])

    assert code == 2
    assert raw.getvalue().startswith(b"ERROR: TICK_CYCLE_MODE must be one of")
