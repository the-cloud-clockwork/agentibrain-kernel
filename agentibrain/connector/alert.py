"""The amygdala's open signal, asked for at every prompt."""

from __future__ import annotations

from dataclasses import dataclass

from agentibrain.connector import source
from agentibrain.connector.feed import front
from agentibrain.connector.settings import Settings

TITLE = "AMYGDALA ALERT"


@dataclass(frozen=True)
class Alert:
    title: str
    text: str
    severity: str


def read(settings: Settings) -> Alert | None:
    if not settings.alerts:
        return None
    if settings.url:
        found = source.get(settings, "/signal")
        body = str(found.get("content") or "")
        if not found.get("active"):
            return None
    elif settings.signal_file is not None and settings.signal_file.is_file():
        found, body = front(settings.signal_file.read_text(encoding="utf-8"))
        body = body.strip()
    else:
        return None
    severity = str(found.get("severity") or "critical")
    return Alert(str(found.get("title") or TITLE), f"\n{body}", severity)
