"""The connector itself: which text a session gets at each event, and what it was already told.

Everything goes to the session itself and nothing to a channel. A channel reaches the sessions of every project, and
one connector's blocks replace all others there, those of homes that still use the older adapter too.
"""

from __future__ import annotations

import hashlib
import logging
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Protocol, TypeVar
from urllib.parse import urlsplit

from agentibrain.connector import feed, project, recall, source
from agentibrain.connector import settings as configured
from agentibrain.connector.feed import Entry
from agentibrain.connector.project import Memory, Project
from agentibrain.connector.recall import Task
from agentibrain.connector.settings import Settings
from agentibrain.connector.source import Refused, Unavailable

LOG = logging.getLogger(__name__)
TOGETHER_S = 4.5
SEVERITIES = {
    "info": "info",
    "resolved": "info",
    "critical": "critical",
    "nuclear": "critical",
}
CWD, TOLD = "cwd", "told"
T = TypeVar("T")


class Event(Protocol):
    cwd: str
    state: dict[str, Any]


class Host(Protocol):
    """What the connector needs of the program that runs the session."""

    def block(self, text: str, title: str, severity: str) -> Any: ...

    def cadence(self, every: int | None, chars: int) -> Any: ...

    def environment(self) -> Mapping[str, str]: ...

    def project(self, cwd: str) -> Project | None: ...

    def plan(self) -> str: ...

    def task(self, project: Project | None) -> Task | None: ...


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _place(url: str) -> str:
    """The address without the user and password it may hold."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}" if url else ""


class Together:
    """Reads that run side by side, so that a slow brain costs one timeout and not one for each."""

    def __init__(self) -> None:
        self._until = time.monotonic() + TOGETHER_S
        self._pool = ThreadPoolExecutor(6, thread_name_prefix="brain")
        self._reads: dict[str, Any] = {}

    def ask(self, name: str, read: Callable[[], Any]) -> None:
        self._reads[name] = self._pool.submit(read)

    def close(self) -> None:
        wait(self._reads.values(), timeout=max(0.0, self._until - time.monotonic()))
        self._pool.shutdown(wait=False)

    def answer(self, name: str, otherwise: T) -> T:
        """The answer, or *otherwise* when the read failed or is not back."""
        read = self._reads.get(name)
        if read is None:
            return otherwise
        if not read.done():
            LOG.warning("brain %s: no answer in time", name)
            return otherwise
        failure = read.exception()
        if failure is not None:
            LOG.warning("brain %s: %s", name, failure)
            return otherwise
        return read.result()


class Brain:
    every = 0

    def __init__(self, host: Host) -> None:
        self._host = host
        self._last_settings: Settings | None = None

    def settings(self) -> dict[str, str | bool | int | float]:
        current = self._settings()
        self._last_settings = current
        return {
            **current.client,
            "BRAIN_URL": _place(current.url),
            "BRAIN_MCP_URL": _place(current.mcp_url),
        }

    def reload_settings(self, force: bool = False) -> dict[str, str | bool | int | float]:
        previous = self._last_settings
        current = self.settings()
        changed = force or (previous is not None and previous != self._last_settings)
        return {**current, "reloaded": changed}

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        surface_http_errors: bool = False,
    ) -> dict[str, Any] | None:
        logger = getattr(self._host, "log", None)
        return source.request(
            self._settings(),
            method,
            path,
            params=params,
            body=body,
            extra_headers=extra_headers,
            surface_http_errors=surface_http_errors,
            log=logger if callable(logger) else None,
        )

    def _settings(self) -> Settings:
        return configured.read(self._host.environment())

    def cadence(self) -> Any:
        settings = self._settings()
        return self._host.cadence(settings.pace, settings.entry_size or sys.maxsize)

    def start(self, event: Event) -> list[Any]:
        event.state.clear()
        event.state[CWD] = event.cwd
        return self._context(event, recalled=True)

    def refresh(self, event: Event) -> list[Any]:
        return self._context(event, recalled=False)

    def prompt(self, event: Event) -> list[Any]:
        return []

    def compact(self, event: Event) -> None:
        """Forget what was told, so that all of it is told again; the session stays in its project."""
        cwd = event.state.get(CWD)
        event.state.clear()
        if cwd:
            event.state[CWD] = cwd

    def status(self, event: Event) -> dict[str, Any]:
        settings = self._settings()
        faults: list[str] = []
        entries: list[Entry] = []
        if not settings.enabled:
            faults.append("BRAIN_ENABLED is false: no session is told anything")
        if settings.url and not settings.token:
            faults.append("BRAIN_URL is set and no BRAIN_HTTP_TOKEN: every request answers 401")
        try:
            entries = feed.fetch(settings)
        except (Unavailable, Refused) as exc:
            faults.append(f"the feed cannot be read: {exc}")
        return {
            "enabled": settings.enabled,
            "source": "http" if settings.url else "folder" if settings.folder else "none",
            "address": _place(settings.url) or str(settings.folder or ""),
            "entries": len(entries),
            "hot_arcs": settings.arcs,
            "project_scope": "strict" if settings.scoped else "off",
            "mcp": _place(settings.mcp_url),
            "faults": faults,
        }

    def _context(self, event: Event, recalled: bool) -> list[Any]:
        settings = self._settings()
        if not settings.enabled:
            return []
        reads = Together()
        reads.ask("feed", lambda: feed.read(settings))
        found = self._host.project(event.state.get(CWD) or event.cwd)
        if found:
            reads.ask("project", lambda: project.read(settings, found))
            reads.ask("plan", self._host.plan)
        if recalled:
            reads.ask("recall", lambda: recall.read(settings, self._host.task(found)))
        reads.close()
        blocks: list[Any] = []
        memory: Memory | None = reads.answer("project", None)
        if found and memory is not None and settings.scoped:
            text = project.rendered(found.name, memory, settings, reads.answer("plan", ""))
            blocks += self._changed(event, "project", text)
        blocks += self._changed(event, "recall", reads.answer("recall", ""))
        entries: list[Entry] = reads.answer("feed", [])
        if found and settings.scoped:
            entries = [entry for entry in entries if project.admits(found, entry)]
        own = memory.own if memory else frozenset()
        for entry in feed.shaped(entries, settings.arcs, settings.entry_size, own):
            if not entry.empty:
                name = f"entry {entry.id}"
                blocks += self._changed(event, name, entry.content, entry.title, entry.severity)
        return blocks

    def _changed(
        self, event: Event, name: str, text: str, title: str = "", severity: str = "info"
    ) -> list[Any]:
        """The block, unless the session was last told the same."""
        told = event.state.setdefault(TOLD, {})
        digest = _digest(title, text, severity)
        if not text or told.get(name) == digest:
            return []
        told[name] = digest
        return [self._host.block(text, title, SEVERITIES.get(severity.strip().lower(), "alert"))]


class MountedBrain(Brain):
    """The connector where the address of the brain's MCP server is known."""

    def proxy(self) -> dict[str, Any]:
        settings = self._settings()
        server: dict[str, Any] = {"url": settings.mcp_url, "transport": "http"}
        if settings.mcp_key:
            server["headers"] = {"X-API-Key": settings.mcp_key}
        return {"mcpServers": {"agentibrain": server}}


def connector(host: Host) -> Brain:
    mounted = configured.read(host.environment()).mcp_url
    return MountedBrain(host) if mounted else Brain(host)
