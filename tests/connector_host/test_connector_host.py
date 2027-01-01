"""The installed package under the real agentihooks: its host runs the connector, its renderer reads the overlay."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from brain_api import Api, fixture

from agentibrain import cli

PROJECT = "github.com/example/widgets"
OVERLAY = cli.PROFILES_ROOT / "brain"
READER = """\
name: reader
description: A role that wears the overlay and reads it on demand.
extends: [package:engineer, brain]
disclosure:
  start: [profile/brain]
  skills: [brain-memory]
connectors:
  brain:
    max_bytes: 12288
"""


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    from hooks.connectors import discovery

    running = Api()
    running.projects[PROJECT] = fixture("project.json")
    monkeypatch.setenv("BRAIN_URL", running.url)
    monkeypatch.setenv("AMYGDALA_ENABLED", "true")
    discovery.load.cache_clear()
    yield running
    discovery.load.cache_clear()
    running.close()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    folder = tmp_path / "widgets"
    remote = f"https://{PROJECT}.git"
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", remote], check=True)
    return folder


def _caller(tmp_path: Path, session: str, cwd: Path) -> Any:
    from hooks.connectors.host import Caller

    home = tmp_path / "home"
    (home / "doctrine").mkdir(parents=True, exist_ok=True)
    named = {"docs": [], "connectors": {"brain": {"max_bytes": 12_288}}}
    (home / "doctrine" / "index.json").write_text(json.dumps(named))
    return Caller(home, session, str(cwd), "claude")


@pytest.mark.feature("connector-hosted")
def test_the_installed_package_is_discovered_and_serves_the_home(
    api: Api, tmp_path: Path, repository: Path
) -> None:
    from hooks.connectors import brain, discovery

    assert discovery.installed()["brain"].value == "agentibrain.connector.entry:brain"
    assert discovery.load("brain").every == 0
    assert brain.served(_caller(tmp_path, "one", repository))


@pytest.mark.feature("connector-hosted")
def test_the_host_tells_a_session_its_context_through_every_event(
    api: Api, tmp_path: Path, repository: Path
) -> None:
    from hooks.connectors import contract, host

    caller = _caller(tmp_path, "two", repository)

    def said(method: str) -> list[tuple[str, str]]:
        found = host.ask(caller, method, ["brain"])
        assert found.faults == {}
        return [
            (kind, text.removeprefix("=== CONNECTOR: brain ===\n")) for kind, text in found.texts
        ]

    host.begin(caller)
    first = said(contract.START)
    assert first[0][1].startswith("[Project memory: widgets]\n")
    assert "Queue drain stalls" not in "\n".join(text for _, text in first)
    assert ("alert", "[Deploy window]") in [(kind, text.partition("\n")[0]) for kind, text in first]
    assert said(contract.REFRESH) == []
    api.answers["/signal"] = fixture("signal.json")
    assert said(contract.PROMPT) == []
    host.compact(caller)
    assert "brain" not in host.due(caller)
    assert said(contract.START) == first
    status = host.status(caller, "brain")
    assert status["loaded"] and status["status"]["faults"] == [
        "BRAIN_URL is set and no BRAIN_HTTP_TOKEN: every request answers 401"
    ]


@pytest.mark.feature("connector-start-only")
def test_a_session_and_its_sub_agent_read_the_brain_at_their_start_alone(
    api: Api, tmp_path: Path, repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.connectors import lifecycle
    from hooks.context import doctrine_triggers

    home = _caller(tmp_path, "three", repository).home
    monkeypatch.setattr(doctrine_triggers, "session_home", lambda: home)
    cwd = str(repository)

    def asked(step: Callable[[], object]) -> list[str]:
        api.asked.clear()
        step()
        return [path for path, _, _ in api.asked]

    def forty_calls(**of: str) -> None:
        for _ in range(40):
            lifecycle.tool_call({"cwd": cwd, **of}, "three")

    assert "/feed" in asked(lambda: lifecycle.start("three", cwd))
    assert asked(forty_calls) == []
    assert "/feed" in asked(lambda: lifecycle.start("helper", cwd))
    assert asked(lambda: forty_calls(agent_id="helper")) == []
    assert asked(lambda: lifecycle.compact("three", cwd)) == []
    assert asked(forty_calls) == []
    assert "/feed" in asked(lambda: lifecycle.start("three", cwd))


@pytest.mark.feature("connector-status-proxy")
def test_the_shared_server_mounts_the_brains_mcp_server(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import FastMCP
    from fastmcp.server.providers.proxy import ProxyClient
    from hooks.connectors import discovery
    from scripts.mcp_serving.connectors import mount

    assert "brain" not in mount(FastMCP("without an address"))
    monkeypatch.setenv("BRAIN_MCP_URL", "http://127.0.0.1:9/mcp")
    discovery.load.cache_clear()
    assert "brain" in mount(FastMCP("with an address"))
    assert ProxyClient(discovery.load("brain").proxy())


def _agentihooks(folder: Path, *command: str) -> str:
    env = {
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]),
        "HOME": str(folder / "user"),
        "AGENTIHOOKS_HOME": str(folder / "hooks"),
        "AGENTIHOOKS_BUNDLE_PATH": str(folder / "bundle"),
    }
    done = subprocess.run(
        ["agentihooks", *command], env=env, cwd=folder, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.mark.feature("overlay-contract")
def test_a_home_with_the_overlay_passes_the_doctrine_check_and_reads_every_section(
    tmp_path: Path,
) -> None:
    reader = tmp_path / "bundle" / "profiles" / "reader"
    for folder in (reader, tmp_path / "user", tmp_path / "hooks"):
        folder.mkdir(parents=True)
    (reader / "profile.yml").write_text(READER)
    (reader / "CLAUDE.md").write_text("# Reader\n")
    (tmp_path / "bundle" / "doctrine.yaml").write_text(
        "version: 1\ndocuments:\n  ci: {path: CI-MANIFESTO.md}\n"
    )
    (tmp_path / "bundle" / "CI-MANIFESTO.md").write_text("# A bundle's own CI Manifesto\n")
    linked = {"linked_profiles": [{"name": "brain", "path": str(OVERLAY)}]}
    (tmp_path / "hooks" / "state.json").write_text(json.dumps(linked))
    _agentihooks(tmp_path, "profile", "render", "reader")
    (index,) = (tmp_path / "hooks" / "profiles").rglob("claude/doctrine/index.json")
    home = index.parent.parent
    assert "0 faults" in _agentihooks(tmp_path, "doctrine", "check", "--home", str(home))
    record = json.loads(index.read_text())
    placed = {row["id"]: row["place"] for row in record["docs"]}
    assert placed["profile/brain/preamble"] == "start"
    assert placed["skill/brain-memory"] == "front"
    assert list(record["connectors"]) == ["brain"]
    for path in sorted((OVERLAY / ".claude" / "rules").glob("*.md")):
        assert placed[f"rule/{path.stem}"] == "demand"
        text = _agentihooks(tmp_path, "doctrine", "read", f"rule/{path.stem}", "--home", str(home))
        assert path.read_text(encoding="utf-8").strip() in text


@pytest.mark.feature("connector-hosted")
def test_a_plain_home_gets_brain_context_from_the_overlay(
    api: Api, tmp_path: Path, repository: Path
) -> None:
    from hooks.connectors import contract, discovery, host, metadata

    reader = tmp_path / "bundle" / "profiles" / "reader"
    for folder in (reader, tmp_path / "user", tmp_path / "hooks"):
        folder.mkdir(parents=True)
    (reader / "profile.yml").write_text(
        "name: reader\ndescription: A plain role.\nextends: [package:engineer, brain]\n"
    )
    (reader / "CLAUDE.md").write_text("# Reader\n")
    linked = {"linked_profiles": [{"name": "brain", "path": str(OVERLAY)}]}
    (tmp_path / "hooks" / "state.json").write_text(json.dumps(linked))
    _agentihooks(tmp_path, "profile", "render", "reader")
    (carrier,) = (tmp_path / "hooks" / "profiles").rglob(f"claude/{metadata.FILE}")
    assert "brain" in metadata.read(carrier.parent)
    assert not (carrier.parent / "doctrine" / "index.json").exists()
    caller = host.Caller(carrier.parent, "plain", str(repository), "claude")
    host.begin(caller)
    first = host.ask(caller, contract.START, ["brain"])
    assert first.faults == {}
    text = "\n".join(block for _, block in first.texts)
    assert "[Project memory: widgets]" in text
    assert "Oil the hinge before the load test." in text
    assert "Queue drain stalls" not in text
    chars = sum(len(block) for _, block in first.texts)
    size = sum(len(block.encode("utf-8")) for _, block in first.texts)
    cap = discovery.load("brain").cadence().max_chars
    assert cap == 1536
    assert 0 < chars <= cap
    print(
        f"Plain home start: {len(first.texts)} blocks, {chars} characters, {size} UTF-8 bytes, cap {cap}"
    )
    host.compact(caller)
    assert "brain" not in host.due(caller)
    assert host.ask(caller, contract.START, ["brain"]).texts == first.texts


@pytest.mark.feature("connector-public-settings")
def test_settings_refresh_does_not_reenter_the_connector(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from unittest.mock import Mock

    from hooks import config

    from agentibrain.connector.entry import AgentiHooks

    refreshed = Mock()
    recursive = Mock(side_effect=AssertionError("connector settings must not reload themselves"))
    monkeypatch.setattr(config, "reload_environment", refreshed, raising=False)
    monkeypatch.setattr(config, "reload_brain_env", recursive)
    assert AgentiHooks().environment() is os.environ
    refreshed.assert_called_once_with()
    recursive.assert_not_called()
