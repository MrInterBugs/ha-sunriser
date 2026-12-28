# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
"""Bounded waiting for a controller that is busy with another client.

A SunRiser 10 on WiFi serves one connection at a time. While its website or
another client is connected, a further connection is refused or reset within
milliseconds. A short wait is usually enough; a page that loads for the first
time takes the connection for six to eight seconds.

Only requests that change nothing on the controller are repeated. A command or a
configuration write whose answer was lost may have been carried out, so those
are never sent twice. They wait for an answered read instead, and then go out
once: see SunRiserCoordinator._async_send_once().
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import aiohttp
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Seconds before each repeat, together about nine: longer than a page of the
# controller's website takes to load. The jitter keeps two clients that collided
# from meeting again.
RETRY_DELAYS = (0.5, 1.0, 1.5, 1.5, 1.5, 1.5, 1.5)
_JITTER = 0.3


class NotSentError(HomeAssistantError, aiohttp.ClientConnectionError):
    """The controller did not answer a check, so a command was not sent at all."""

    def __init__(self) -> None:
        super().__init__(translation_domain=DOMAIN, translation_key="not_sent")


class BusyError(NotSentError):
    """The same, because the controller was busy: checking again may help."""


def _pauses() -> Iterator[float]:
    """The waits between attempts."""
    for delay in RETRY_DELAYS:
        yield delay * random.uniform(1 - _JITTER, 1 + _JITTER)


def is_transient(err: aiohttp.ClientError) -> bool:
    """Whether the controller was busy rather than wrong or gone.

    A timeout is not repeated: it already waited for seconds, and the next
    attempt could hold the only connection just as long. Neither is a reply that
    broke off or could not be used, because reading it took the full time.
    """
    if isinstance(err, aiohttp.ClientResponseError):
        return err.status == 503  # All connections in use, firmware 1.007+.
    return isinstance(err, aiohttp.ClientConnectionError) and not isinstance(
        err, TimeoutError
    )


def single_attempt() -> aiohttp.TraceConfig:
    """Keep aiohttp from repeating requests on its own; for ``trace_configs``.

    It sends a GET, PUT or DELETE a second time when the connection is lost
    before the answer, which is right for HTTP in general. Here it would repeat
    commands, writes and /reboot, so a second connection for the same request is
    refused. Connections must not be reused, or there is nothing to refuse.
    """

    async def connecting(
        _session: aiohttp.ClientSession, request: Any, _params: Any
    ) -> None:
        if getattr(request, "was_sent", False):
            raise aiohttp.ServerDisconnectedError("Connection lost before an answer")
        request.was_sent = True

    trace = aiohttp.TraceConfig()
    trace.on_connection_create_start.append(connecting)
    return trace


class RetryBudget:
    """Limits repeats over all reads, so that an outage cannot multiply them."""

    def __init__(self, limit: int = 14, seconds: float = 60.0) -> None:
        self._limit = limit
        self._seconds = seconds
        self._spent: deque[float] = deque()

    def spend(self) -> bool:
        """Take one repeat, or return False when the recent ones used them up."""
        now = time.monotonic()
        while self._spent and now - self._spent[0] >= self._seconds:
            self._spent.popleft()
        if len(self._spent) >= self._limit:
            return False
        self._spent.append(now)
        return True


async def async_retry_read[T](
    read: Callable[[], Awaitable[T]],
    budget: RetryBudget,
    cancelled: Callable[[], bool] = lambda: False,
) -> T:
    """Send a read, and again after a short wait while the controller is busy."""
    for wait in _pauses():
        try:
            return await read()
        except aiohttp.ClientError as err:
            if cancelled() or not is_transient(err) or not budget.spend():
                raise
            _LOGGER.debug("Controller busy, reading again in %.1f s: %s", wait, err)
            await asyncio.sleep(wait)
            if cancelled():
                raise
    return await read()


async def async_send_when_free[T](
    send: Callable[[], Awaitable[T]], give_up: Callable[[], bool]
) -> T:
    """Call ``send`` until it finds the controller free.

    It has to raise BusyError before it sends anything. Every other outcome is
    final, a lost connection included: the command may have been carried out.
    """
    for wait in _pauses():
        try:
            return await send()
        except BusyError:
            if give_up():
                raise
            await asyncio.sleep(wait)
    return await send()
