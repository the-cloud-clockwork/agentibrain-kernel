"""Asks brain-api, and keeps the last good answer for the time the brain is away."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from agentibrain.connector.settings import Settings


class Unavailable(RuntimeError):
    """The brain gave no usable answer."""


class Refused(RuntimeError):
    """The brain answered and does not give this caller the text."""


def get(settings: Settings, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
    query = f"?{urlencode(params)}" if params else ""
    headers = {"Accept": "application/json"}
    if settings.token:
        headers["Authorization"] = f"Bearer {settings.token}"
    request = Request(f"{settings.url}{path}{query}", headers=headers)
    try:
        with urlopen(request, timeout=settings.timeout) as reply:
            found = json.loads(reply.read().decode("utf-8"))
    except HTTPError as exc:
        kind = Refused if exc.code in (401, 403) else Unavailable
        raise kind(f"{path} answered {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise Unavailable(f"{path} gave no answer: {type(exc).__name__}") from exc
    if not isinstance(found, dict):
        raise Unavailable(f"{path} answered something else than an object")
    return found


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    params: Mapping[str, Any] | None = None
    body: Mapping[str, Any] | None = None
    extra_headers: Mapping[str, str] | None = None
    surface_http_errors: bool = False


def _prepared(settings: Settings, call: HttpRequest) -> Request:
    query = f"?{urlencode(call.params)}" if call.params else ""
    headers = {"Accept": "application/json"}
    if call.extra_headers:
        headers.update(
            {
                key: value
                for key, value in call.extra_headers.items()
                if key.lower() != "authorization"
            }
        )
    if settings.token:
        headers["Authorization"] = f"Bearer {settings.token}"
    data = None
    if call.body is not None:
        data = json.dumps(call.body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    return Request(
        f"{settings.url}/{call.path.lstrip('/')}{query}",
        data=data,
        method=call.method.upper(),
        headers=headers,
    )


def request(
    settings: Settings,
    call: HttpRequest,
    log: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any] | None:
    if not settings.url or urlsplit(call.path).scheme or urlsplit(call.path).netloc:
        return None
    asked = _prepared(settings, call)
    parts = urlsplit(settings.url)
    address = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path.rstrip('/')}/{call.path.lstrip('/')}"

    def report(event: str, fields: dict[str, Any]) -> None:
        if log is not None:
            log(event, {"method": call.method.upper(), "url": address, **fields})

    try:
        with urlopen(asked, timeout=settings.timeout) as reply:
            raw = reply.read()
        found = json.loads(raw.decode("utf-8")) if raw else {}
        return found if isinstance(found, dict) else None
    except HTTPError as exc:
        report("brain_http: http error", {"status": exc.code})
        return {"__http_status__": exc.code} if call.surface_http_errors else None
    except URLError as exc:
        reason = str(exc.reason).replace(settings.url, address)
        for secret in (settings.token, settings.mcp_key):
            if secret:
                reason = reason.replace(secret, "[redacted]")
        report("brain_http: url error", {"error": reason})
    except (OSError, ValueError) as exc:
        report("brain_http: decode error", {"error": type(exc).__name__})
    except Exception as exc:
        report("brain_http: unexpected error", {"error": type(exc).__name__})
    return None


def _file(settings: Settings, name: str) -> Path:
    brain = settings.url or str(settings.folder)
    return settings.kept / f"{hashlib.sha256(json.dumps([brain, name]).encode()).hexdigest()}.json"


def _load(path: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and {"at", "answer"} <= set(found) else None


def _save(path: Path, answer: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_suffix(f".{os.getpid()}.tmp")
    draft.write_text(json.dumps({"at": time.time(), "answer": answer}), encoding="utf-8")
    draft.replace(path)


def last_good(settings: Settings, name: str, read: Callable[[], Any]) -> tuple[Any, float]:
    """The answer and 0, or while the brain is away the last good one and when it was given."""
    path = _file(settings, name)
    try:
        answer = read()
    except Unavailable:
        kept = _load(path)
        if kept is None or time.time() - kept["at"] > settings.stale_after:
            raise
        return kept["answer"], kept["at"]
    try:
        _save(path, answer)
    except OSError:
        pass
    return answer, 0.0
