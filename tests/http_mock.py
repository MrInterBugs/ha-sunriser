# SPDX-License-Identifier: GPL-3.0-or-later
"""Controller HTTP mock on top of Home Assistant's AiohttpClientMocker.

Home Assistant's mocker supplies the mocked session and responses, so the
tests follow the aiohttp version Home Assistant ships. This adapter adds what
the controller tests rely on:

- each registered reply is used once, and replies for the same request are
  served in the order they were registered;
- a request with no reply left fails like an unreachable controller
  (``aiohttp.ClientConnectionError``);
- without such a reply, ``answer_config`` and ``answer_get`` make the mock answer
  like a running controller: exactly the requested keys, as often as asked;
- ``GET /ok``, the check before a command, is answered and counted in ``checks``
  unless a reply was registered for it;
- ``requests`` records everything else that was sent, keyed by ``(METHOD, URL)``.
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

import aiohttp
import msgpack
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.sunriser.coordinator import SunRiserCoordinator


@dataclass(frozen=True)
class SentRequest:
    """The body of one request the integration sent."""

    data: Any


@dataclass(frozen=True)
class _Reply:
    status: int
    body: bytes
    headers: dict[str, str] | None
    exception: BaseException | None


class ControllerHttp:
    """Registered controller replies and the requests that consumed them."""

    def __init__(self) -> None:
        self._replies: defaultdict[tuple[str, URL], deque[_Reply]] = defaultdict(deque)
        self.requests: defaultdict[tuple[str, URL], list[SentRequest]] = defaultdict(
            list
        )
        self._config: dict[str, Any] | None = None
        self._get: dict[URL, Any] = {}
        self.checks = 0

    def answer_config(self, config: dict[str, Any]) -> None:
        """Answer configuration reads from ``config`` and store writes in it."""
        self._config = config

    def answer_get(self, url: str, value: Any) -> None:
        """Answer a path with the current content of ``value``, and accept a PUT."""
        self._get[URL(url)] = value

    def count(self, method: str) -> int:
        """How many requests of this kind were sent, to any path."""
        return sum(len(sent) for key, sent in self.requests.items() if key[0] == method)

    @property
    def config_reads(self) -> list[list[str]]:
        """The keys of each configuration read, in order."""
        return [
            msgpack.unpackb(sent.data, raw=False)
            for (method, _), requests in self.requests.items()
            if method == "POST"
            for sent in requests
        ]

    def _add(
        self,
        method: str,
        url: str,
        body: bytes | str,
        status: int,
        headers: dict[str, str] | None,
        exception: BaseException | None,
    ) -> None:
        raw = body.encode() if isinstance(body, str) else body
        self._replies[(method, URL(url))].append(
            _Reply(status, raw, headers, exception)
        )

    def get(
        self,
        url: str,
        *,
        body: bytes | str = b"",
        status: int = 200,
        headers: dict[str, str] | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self._add("GET", url, body, status, headers, exception)

    def put(
        self,
        url: str,
        *,
        body: bytes | str = b"",
        status: int = 200,
        headers: dict[str, str] | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self._add("PUT", url, body, status, headers, exception)

    def post(
        self,
        url: str,
        *,
        body: bytes | str = b"",
        status: int = 200,
        headers: dict[str, str] | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self._add("POST", url, body, status, headers, exception)

    def delete(
        self,
        url: str,
        *,
        body: bytes | str = b"",
        status: int = 200,
        headers: dict[str, str] | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self._add("DELETE", url, body, status, headers, exception)

    def _default(self, method: str, url: URL, data: Any) -> bytes | None:
        if url in self._get:
            return msgpack.packb(self._get[url]) if method == "GET" else b""
        if url.path == "/" and self._config is not None:
            if method == "POST":
                keys: list[str] = msgpack.unpackb(data, raw=False)
                return msgpack.packb({name: self._config.get(name) for name in keys})
            if method == "PUT":
                self._config.update(msgpack.unpackb(data, raw=False))
                return b""
        return None

    async def _answer(self, method: str, url: URL, data: Any) -> Any:
        key = (method.upper(), url)
        queue = self._replies.get(key)
        if key[0] == "GET" and url.path == "/ok" and not queue:
            self.checks += 1
            return AiohttpClientMockResponse(method, url, response=b"OK")
        self.requests[key].append(SentRequest(data))
        if not queue:
            body = self._default(key[0], url, data)
            if body is not None:
                return AiohttpClientMockResponse(method, url, response=body)
            raise aiohttp.ClientConnectionError(f"Connection refused: {method} {url}")
        reply = queue.popleft()
        if reply.exception is not None:
            raise reply.exception
        return AiohttpClientMockResponse(
            method,
            url,
            status=HTTPStatus(reply.status),
            response=reply.body,
            headers=reply.headers,
        )


# One mocked session answers from the innermost active block, so a coordinator
# that keeps its session across blocks still reaches the current replies.
_ACTIVE: list[ControllerHttp] = []
_MOCKER = AiohttpClientMocker()


async def _dispatch(method: str, url: URL, data: Any) -> Any:
    if not _ACTIVE:
        raise AssertionError(f"Controller request outside controller_http(): {url}")
    return await _ACTIVE[-1]._answer(method, url, data)


for _method in ("get", "put", "post", "delete"):
    _MOCKER.request(  # pyright: ignore[reportUnknownMemberType]  # Untyped HA test helper.
        _method, re.compile(".*"), side_effect=_dispatch
    )


def _mocked_session(_coordinator: SunRiserCoordinator) -> aiohttp.ClientSession:
    return _MOCKER.create_session(  # pyright: ignore[reportUnknownMemberType]  # Untyped HA test helper.
        None
    )


@contextmanager
def controller_http() -> Generator[ControllerHttp]:
    """Answer controller requests made inside the block from registered replies."""
    http = ControllerHttp()
    _ACTIVE.append(http)
    try:
        with patch.object(SunRiserCoordinator, "_create_session", _mocked_session):
            yield http
    finally:
        _ACTIVE.remove(http)
