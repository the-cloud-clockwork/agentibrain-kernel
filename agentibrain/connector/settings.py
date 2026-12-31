"""The connector's settings: the environment, and below it the client settings of ``~/.agentibrain/.env``.

agentihooks takes the brain's address out of the environment of a session it refuses the brain. Reading the file would
give such a session the address back, so the file stays closed where agentihooks decided the session's brain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agentibrain import hooks_env

LONGEST_REQUEST_S = 4.0
DECIDED = ("AGENTIHOOKS_SWARM_BRAIN", "AGENTIHOOKS_BRAIN_RECEIPT")


@dataclass(frozen=True)
class Settings:
    enabled: bool
    url: str
    token: str
    timeout: float
    folder: Path | None
    arcs: int
    entry_size: int
    pace: int | None
    scoped: bool
    stale_after: float
    mcp_url: str
    mcp_key: str
    kept: Path
    client: Mapping[str, str | bool | int | float]


def _on(value: str) -> bool:
    return value.strip().lower() in ("true", "1", "yes")


def _holds_feed(folder: Path | None) -> bool:
    return folder is not None and folder.is_dir() and any(folder.glob("*.md"))


def _client_file(env: Mapping[str, str]) -> Path:
    canonical = Path(env.get("AGENTIBRAIN_HOME") or Path.home() / ".agentibrain") / ".env"
    if canonical.is_file():
        return canonical
    legacy = Path(env.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / "agentibrain.env"
    try:
        with legacy.open(encoding="utf-8", errors="ignore") as stream:
            if "Managed by `agentibrain install`" in stream.read(256):
                return legacy
    except OSError:
        pass
    return canonical


def read(env: Mapping[str, str]) -> Settings:
    if not any(env.get(name) for name in DECIDED):
        env = {**hooks_env._parse_brain_env(env, path=_client_file(env)), **env}
    defaults = hooks_env.client_defaults(None)

    def value(name: str) -> str:
        return env.get(name) or defaults[name]

    home = Path(env.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks").expanduser()
    url = env.get("BRAIN_URL", "").strip().rstrip("/")
    folder = None
    if not url and value("BRAIN_SOURCE_TYPE") == "file":
        folder = Path(env.get("BRAIN_SOURCE_PATH") or home / "brain-feed").expanduser()
    enabled = env.get("BRAIN_ENABLED") or str(bool(url) or _holds_feed(folder))
    return Settings(
        enabled=_on(enabled),
        url=url,
        token=env.get("BRAIN_HTTP_TOKEN") or env.get("KB_ROUTER_TOKEN", ""),
        timeout=min(float(value("BRAIN_HTTP_TIMEOUT")), LONGEST_REQUEST_S),
        folder=folder,
        arcs=int(value("BRAIN_HOT_ARCS_TOP_N")),
        entry_size=int(value("BRAIN_PAYLOAD_MAX_BYTES")),
        pace=int(env.get("BRAIN_REFRESH_TOOL_CALLS") or 0) or None,
        scoped=env.get("BRAIN_PROJECT_SCOPE", "").strip().lower() != "off",
        stale_after=float(env.get("BRAIN_PROJECT_MEMORY_STALE_SECONDS") or 86_400),
        mcp_url=env.get("BRAIN_MCP_URL", "").strip(),
        mcp_key=env.get("MCP_PROXY_API_KEY", ""),
        kept=home / "brain" / "connector",
        client={
            "BRAIN_ENABLED": _on(enabled),
            "BRAIN_HTTP_TOKEN_ENV": "BRAIN_HTTP_TOKEN"
            if env.get("BRAIN_HTTP_TOKEN") or not env.get("KB_ROUTER_TOKEN")
            else "KB_ROUTER_TOKEN",
            "BRAIN_HTTP_TOKEN_SET": bool(env.get("BRAIN_HTTP_TOKEN") or env.get("KB_ROUTER_TOKEN")),
            "BRAIN_REFRESH_TOOL_CALLS": int(env.get("BRAIN_REFRESH_TOOL_CALLS") or 0),
            "BRAIN_PROJECT_SCOPE": "off"
            if env.get("BRAIN_PROJECT_SCOPE", "").strip().lower() == "off"
            else "strict",
            "BRAIN_PROJECT_MEMORY_STALE_SECONDS": float(
                env.get("BRAIN_PROJECT_MEMORY_STALE_SECONDS") or 86_400
            ),
            "BRAIN_SOURCE_TYPE": value("BRAIN_SOURCE_TYPE"),
            "BRAIN_SOURCE_PATH": env.get("BRAIN_SOURCE_PATH") or str(home / "brain-feed"),
            "BRAIN_CHANNEL": value("BRAIN_CHANNEL"),
            "BRAIN_WRITER_ENABLED": _on(env.get("BRAIN_WRITER_ENABLED") or str(bool(url))),
            "BRAIN_WRITER_OUTBOX": env.get("BRAIN_WRITER_OUTBOX") or str(home / "brain-outbox"),
            "BRAIN_WRITER_MAX_MARKERS": int(value("BRAIN_WRITER_MAX_MARKERS")),
            "BRAIN_HTTP_TIMEOUT": min(float(value("BRAIN_HTTP_TIMEOUT")), LONGEST_REQUEST_S),
            "BRAIN_PAYLOAD_MAX_BYTES": int(value("BRAIN_PAYLOAD_MAX_BYTES")),
            "BRAIN_HOT_ARCS_TOP_N": int(value("BRAIN_HOT_ARCS_TOP_N")),
        },
    )
