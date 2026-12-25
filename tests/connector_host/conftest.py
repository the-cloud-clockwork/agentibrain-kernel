"""These tests need agentihooks installed beside the kernel, which takes Python 3.12. CI runs them there."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def _own_hooks_home(tmp_path_factory: pytest.TempPathFactory) -> None:
    """agentihooks fixes its folder when it is first imported, so the folder is set before that."""
    home = tmp_path_factory.mktemp("agentihooks")
    for name in [name for name in os.environ if name.startswith(("AGENTIHOOKS_", "BRAIN_"))]:
        del os.environ[name]
    os.environ["AGENTIHOOKS_HOME"] = str(home)
    os.environ["HOME"] = str(home)
