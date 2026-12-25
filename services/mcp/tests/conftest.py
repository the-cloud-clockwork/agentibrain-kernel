"""A brain-api that records what reaches it, and the server's own process in front of it."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

UPSTREAM_TOKEN = "upstream-token"


@dataclass
class Upstream:
    """A brain-api on loopback: a path answers its object, or 404."""

    url: str = ""
    answers: dict[str, Any] = field(default_factory=lambda: {"/feed": {"hot_arcs": [], "id": "f1"}})
    asked: list[tuple[str, dict[str, list[str]], dict[str, str]]] = field(default_factory=list)


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    found = Upstream()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            parts = urlsplit(self.path)
            headers = {name.lower(): value for name, value in self.headers.items()}
            found.asked.append((parts.path, parse_qs(parts.query), headers))
            answer = found.answers.get(parts.path)
            body = json.dumps({"detail": "not found"} if answer is None else answer).encode()
            self.send_response(404 if answer is None else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer  # noqa: N815

        def log_message(self, *_given: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    found.url = f"http://127.0.0.1:{server.server_port}"
    Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield found
    server.shutdown()
    server.server_close()


def server_environment(settings: Mapping[str, str]) -> dict[str, str]:
    """What the image gives the process: nothing of this machine but its paths."""
    kept = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    return {**kept, **settings}


def command() -> list[str]:
    return [sys.executable, str(APP / "server.py")]


@dataclass
class Running:
    base: str
    pid: int

    def rpc(
        self, method: str, params: dict[str, Any] | None = None, **headers: str
    ) -> tuple[int, dict[str, Any] | None]:
        """One request with no handshake before it: its status, and the answer unless it was refused."""
        message = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        sent = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **{name.replace("_", "-"): value for name, value in headers.items()},
        }
        request = urllib.request.Request(f"{self.base}/mcp", json.dumps(message).encode(), sent)
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                text = answer.read().decode()
        except urllib.error.HTTPError as refused:
            return refused.code, None
        data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
        return 200, json.loads(data[-1] if data else text)

    def status(self, path: str, **headers: str) -> int:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(self.base + path, headers=headers), timeout=10
            ) as answer:
                return answer.status
        except urllib.error.HTTPError as refused:
            return refused.code


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def serve(upstream: Upstream) -> Iterator[Callable[..., Running]]:
    """Starts the server the way its image does, with the settings given."""
    started: list[subprocess.Popen[bytes]] = []

    def start(**settings: str) -> Running:
        port = _free_port()
        given = {
            "BRAIN_API_URL": upstream.url,
            "KB_ROUTER_TOKEN": UPSTREAM_TOKEN,
            "MCP_PROXY_PORT": str(port),
            **settings,
        }
        process = subprocess.Popen(command(), env=server_environment(given))
        started.append(process)
        running = Running(f"http://127.0.0.1:{port}", process.pid)
        for _ in range(300):
            try:
                if running.status("/ping") == 200:
                    return running
            except (urllib.error.URLError, ConnectionError):
                pass
            if process.poll() is not None:
                break
            time.sleep(0.1)
        pytest.fail(f"the server never answered /ping, exit code {process.poll()}")

    yield start
    for process in started:
        process.terminate()
        process.wait(10)
