"""The connector's settings, read from the environment alone.

agentihooks has already put the values of ``~/.agentibrain/.env`` there and taken the brain's address out again for a
session it refuses the brain. Reading the file here would give such a session the address back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agentibrain import hooks_env

LONGEST_REQUEST_S = 4.0


@dataclass(frozen=True)
class Settings:
    enabled: bool
    url: str
    token: str
    timeout: float
    folder: Path | None
    arcs: int
    entry_size: int
    every: int
    alerts: bool
    signal_file: Path | None
    scoped: bool
    stale_after: float
    mcp_url: str
    mcp_key: str
    kept: Path


def _on(value: str) -> bool:
    return value.strip().lower() in ("true", "1", "yes")


def _holds_feed(folder: Path | None) -> bool:
    return folder is not None and folder.is_dir() and any(folder.glob("*.md"))


def read(env: Mapping[str, str]) -> Settings:
    defaults = hooks_env.client_defaults(None)

    def value(name: str) -> str:
        return env.get(name) or defaults[name]

    home = Path(env.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks").expanduser()
    url = env.get("BRAIN_URL", "").strip().rstrip("/")
    folder = None
    if not url and value("BRAIN_SOURCE_TYPE") == "file":
        folder = Path(env.get("BRAIN_SOURCE_PATH") or home / "brain-feed").expanduser()
    signal = env.get("AMYGDALA_SIGNAL_PATH", "")
    enabled = env.get("BRAIN_ENABLED") or str(bool(url) or _holds_feed(folder))
    return Settings(
        enabled=_on(enabled),
        url=url,
        token=env.get("BRAIN_HTTP_TOKEN") or env.get("KB_ROUTER_TOKEN", ""),
        timeout=min(float(value("BRAIN_HTTP_TIMEOUT")), LONGEST_REQUEST_S),
        folder=folder,
        arcs=int(value("BRAIN_HOT_ARCS_TOP_N")),
        entry_size=int(value("BRAIN_PAYLOAD_MAX_BYTES")),
        every=max(1, int(value("BRAIN_REFRESH_TOOL_CALLS"))),
        alerts=_on(env.get("AMYGDALA_ENABLED", "false")),
        signal_file=Path(signal).expanduser() if signal else None,
        scoped=env.get("BRAIN_PROJECT_SCOPE", "").strip().lower() != "off",
        stale_after=float(env.get("BRAIN_PROJECT_MEMORY_STALE_SECONDS") or 86_400),
        mcp_url=env.get("BRAIN_MCP_URL", "").strip(),
        mcp_key=env.get("MCP_PROXY_API_KEY", ""),
        kept=home / "brain" / "connector",
    )
