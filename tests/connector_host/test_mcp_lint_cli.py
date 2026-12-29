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


@pytest.mark.feature("mcp-lint-gate")
def test_the_installed_fastmcp_lint_command_rejects_a_service_private_manager(
    tmp_path: Path,
) -> None:
    source = tmp_path / "services/mcp/app/server.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        'from fastmcp import FastMCP\nmcp = FastMCP("probe")\nmcp._tool_manager\n',
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, "-m", "scripts.fastmcp_lint", "--root", "services/mcp"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode != 0, done.stdout + done.stderr
    assert "_tool_manager" in done.stdout + done.stderr
