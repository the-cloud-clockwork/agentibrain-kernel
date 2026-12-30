"""A brain-api on loopback that answers the recorded feed, for the tests of the connector."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "brain_connector"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Api:
    """A brain-api on loopback: a path answers its object, or the status given in its place."""

    def __init__(self) -> None:
        self.answers: dict[str, dict[str, Any] | int] = {
            "/feed": fixture("feed.json"),
            "/signal": {"active": False},
        }
        self.projects: dict[str, dict[str, Any] | int] = {}
        self.asked: list[tuple[str, dict[str, list[str]], str]] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                api.asked.append((parts.path, query, self.headers.get("Authorization", "")))
                found = api.answers.get(parts.path, 404)
                if parts.path == "/feed" and "project" in query:
                    found = api.projects.get(query["project"][0], 403)
                status = found if isinstance(found, int) else 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({} if isinstance(found, int) else found).encode())

            def log_message(self, *given: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
