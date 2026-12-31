"""The entry point: the connector with agentihooks as its host. Only agentihooks loads this module."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from hooks import config
from hooks.connectors.contract import Block, Cadence
from hooks.context.project_identity import resolve_project
from scripts.gates.brain import task_row
from scripts.swarm_ledger.repository.folder import ledger_folder
from scripts.swarm_ledger.storage import read_ledger

from agentibrain.connector.brain import Brain, connector
from agentibrain.connector.project import UNKNOWN, Project
from agentibrain.connector.recall import Task


class AgentiHooks:
    def block(self, text: str, title: str, severity: str) -> Block:
        return Block(text, title=title, severity=severity)

    def cadence(self, every: int | None, chars: int) -> Cadence:
        return Cadence(every=every, on_compact=False, max_chars=chars)

    def log(self, event: str, fields: dict[str, Any]) -> None:
        from hooks.common import log

        log(event, fields)

    def environment(self) -> Mapping[str, str]:
        """The environment after agentihooks read its settings files again, if one changed."""
        getattr(config, "reload_environment", config.reload_brain_env)()
        return os.environ

    def project(self, cwd: str) -> Project | None:
        found = resolve_project(cwd)
        return Project(found.project, found.project_id) if found else None

    def plan(self) -> str:
        swarm = os.environ.get("AGENTIHOOKS_SWARM")
        if not swarm:
            return ""
        ledger = read_ledger(ledger_folder(os.environ), swarm, "overview") or {}
        return str(ledger.get("overview", ""))

    def task(self, project: Project | None) -> Task | None:
        swarm, name = os.environ.get("AGENTIHOOKS_SWARM"), os.environ.get("AGENTIHOOKS_SWARM_TASK")
        row: dict[str, Any] = {}
        if swarm and name:
            row = task_row(ledger_folder(os.environ), swarm, name)
        if not row:
            return None
        named = [resolve_project(path, {}) for path in row.get("repositories") or []]
        known = {found.project_id for found in named if found} - {UNKNOWN}
        if not known and project and project.id != UNKNOWN:
            known = {project.id}
        return Task(str(row["id"]), str(row.get("title", "")), sorted(known))


def brain() -> Brain:
    return connector(AgentiHooks())
