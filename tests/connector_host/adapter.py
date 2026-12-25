"""Runs the older brain adapter of agentihooks on the recorded feed and returns every block it publishes or injects."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "brain_connector"
SAID = ("message", "severity")


def answers(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _published(patch: Callable[[Any, str, Any], None], run: Callable[[], Any]) -> list[dict]:
    from hooks.context import broadcast

    rows: list[dict] = []

    def reconcile(channel: str, desired: list[dict]) -> dict:
        rows.extend({key: row[key] for key in SAID} for row in desired)
        return {"changed": True, "created": 0, "created_ids": [], "removed": 0, "active": 0}

    for module in (broadcast, __import__("hooks.context.amygdala_hook", fromlist=["x"])):
        patch(module, "reconcile_channel_broadcasts", reconcile)
        patch(module, "retire_channel_source", lambda *given: 0)
    run()
    return rows


def recorded(patch: Callable[[Any, str, Any], None]) -> dict[str, Any]:
    """The adapter's words with the ten arcs of its day; *patch* sets an attribute for the length of the caller."""
    from hooks import _brain_http, config
    from hooks.context import amygdala_hook, brain_adapter, project_memory, project_render
    from hooks.context.project_identity import ProjectIdentity

    patch(config, "BRAIN_URL", "http://brain.example")
    patch(config, "BRAIN_HOT_ARCS_TOP_N", 10)
    patch(config, "BRAIN_PAYLOAD_MAX_BYTES", 1536)
    replies = {"/feed": answers("feed.json"), "/signal": answers("signal.json")}
    patch(_brain_http, "get", lambda path, **given: replies[path])

    def feed(source: Any) -> list[dict]:
        entries = source.fetch()
        return _published(patch, lambda: brain_adapter._publish_entries(entries))

    http = feed(brain_adapter.HttpBrainSource())
    folder = feed(brain_adapter.FileBrainSource(FIXTURES / "folder"))
    alert = _published(patch, amygdala_hook._check_via_http)
    project = answers("project.json")
    identity = ProjectIdentity("widgets", "widgets", project_id=project["project_id"])
    memory = project_memory._kernel_memory(identity, project)
    block = project_render.render_project_block(memory, 1536)
    return {"http": http, "folder": folder, "alert": alert, "project": block}
