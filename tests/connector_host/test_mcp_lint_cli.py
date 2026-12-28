from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.feature("mcp-lint-gate")
def test_the_installed_fastmcp_lint_command_accepts_the_brain_server() -> None:
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-m", "scripts.fastmcp_lint", "--root", "services/mcp"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
