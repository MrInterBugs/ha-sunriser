# SPDX-License-Identifier: GPL-3.0-or-later
"""The integration next to another client on a controller with one connection.

The server here behaves as a SunRiser 10 did on WiFi: while one client is
connected, a further connection is accepted and reset at once. It runs on
127.0.0.1. A pass shows how the integration reacts, not what a controller does.
"""

import asyncio
import socket
import struct
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import aiohttp
import msgpack
import pytest
import pytest_socket
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sunriser import retry
from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator
from tests.operations import SIDE_EFFECTS, Operation
from tests.typing import require_value

LOOPBACK = "127.0.0.1"


class OneConnectionServer:
    """Serves one client at a time and resets the others."""

    def __init__(self) -> None:
        self.config: dict[str, Any] = {
            "factory_version": "1.008",
            "pwm#1#color": "4500k",
            "pwm#1#manager": 1,
            "dayplanner#marker#1": [0, 0, 720, 80],
        }
        self.requests: list[str] = []
        self.overlaps = 0  # connections that met another request in progress
        self.resets = 0
        self.port = 0
        self.lose_answers = False
        self._serving = False
        self._website = False
        self._website_leaves_after: int | None = None
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, LOOPBACK, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        server = require_value(self._server)
        server.close()
        await server.wait_closed()

    @asynccontextmanager
    async def website(self, leaves_after: int | None = None) -> AsyncGenerator[None]:
        """Another client holds the connection, if wanted until some attempts failed."""
        self._website, self._website_leaves_after = True, leaves_after
        yield
        self._website = False

    def take(self) -> list[str]:
        requests, self.requests = self.requests, []
        return requests

    async def _accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._serving or self._website:
            self.overlaps += self._serving
            self.resets += 1
            if self._website_leaves_after is not None:
                self._website_leaves_after -= 1
                self._website = self._website_leaves_after > 0
            # Closing with a linger time of 0 sends a reset.
            writer.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
            writer.transport.abort()
            return
        self._serving = True
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = next(
                (
                    int(line.split(b":")[1])
                    for line in head.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                ),
                0,
            )
            body = await reader.readexactly(length)
            method, path, _ = head.decode().split(" ", 2)
            self.requests.append(f"{method} {path}")
            # Let everything else that is ready try to get in between.
            await asyncio.sleep(0.01)
            if self.lose_answers and path != "/ok":
                writer.transport.abort()
                return
            answer = self._answer(method, path, body)
            writer.write(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
                b"Content-Length: %d\r\n\r\n%b" % (len(answer), answer)
            )
            await writer.drain()
        finally:
            # Free before the client sees the end, as it may connect at once.
            self._serving = False
            writer.close()

    def _answer(self, method: str, path: str, body: bytes) -> bytes:
        if method in ("PUT", "DELETE"):
            return b""
        if path == "/state":
            return msgpack.packb({"uptime": 100, "pwms": {"1": 0}, "service_mode": 0})
        if path == "/weather":
            return msgpack.packb([None])
        if path == "/":
            return msgpack.packb({k: self.config.get(k) for k in msgpack.unpackb(body)})
        return b"text"


@pytest.fixture
async def server(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> AsyncIterator[OneConnectionServer]:
    pytest_socket.socket_allow_hosts([LOOPBACK])
    monkeypatch.setattr(retry, "RETRY_DELAYS", (0.01,) * 7)
    # Whether a command needs a check must not depend on how fast a test runs.
    monkeypatch.setattr(SunRiserCoordinator, "_JUST_ANSWERED", 0)
    server = OneConnectionServer()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, server: OneConnectionServer
) -> AsyncIterator[SunRiserCoordinator]:
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="contention",
        data={CONF_HOST: LOOPBACK, CONF_PORT: server.port},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    server.take()
    coordinator = entry.runtime_data
    assert isinstance(coordinator, SunRiserCoordinator)
    yield coordinator
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_waits_for_the_website(
    hass: HomeAssistant, server: OneConnectionServer
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: LOOPBACK, CONF_PORT: server.port}
    )
    entry.add_to_hass(hass)
    async with server.website(leaves_after=3):
        assert await hass.config_entries.async_setup(entry.entry_id)
    assert server.resets == 3
    assert server.take() == ["POST /", "GET /state", "GET /weather", "POST /"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_poll_succeeds_once_the_website_is_done(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    async with server.website(leaves_after=2):
        await coordinator.async_refresh()
    assert server.resets == 2
    assert server.take() == ["GET /state", "GET /weather"]
    assert require_value(coordinator.data)["ok"]
    assert coordinator._consecutive_failures == 0


async def test_website_that_stays_costs_one_poll_and_no_flood(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    """The last values stay; the next poll after the website closed is normal."""
    async with server.website():
        await coordinator.async_refresh()
        assert server.resets == 8
        await coordinator.async_refresh()
        assert server.resets == 8 + 8
        with pytest.raises(aiohttp.ClientConnectionError):
            await coordinator.async_get_weather()
        # The repeats of this minute are used up.
        assert server.resets == 8 + 8 + 1
        assert coordinator.last_update_success
        assert not require_value(coordinator.data)["ok"]
    assert server.take() == []
    await coordinator.async_refresh()
    assert require_value(coordinator.data)["ok"]


async def test_our_own_requests_never_compete(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    """Poll, dashboard, actions and commands at the same moment take turns."""
    await asyncio.gather(
        coordinator.async_refresh(),
        coordinator.async_get_planning(),
        coordinator.async_get_planning(),
        coordinator.async_get_log(),
        coordinator.async_get_errors(),
        coordinator.async_get_weekplanner(1),
        coordinator.async_set_pwms({"1": 500}),
        coordinator.async_set_config({"pwm#1#name": "Main"}),
        coordinator.async_get_backup(),
    )
    assert (server.overlaps, server.resets) == (0, 0)
    sent = server.take()
    assert sent.count("GET /backup") == sent.count("PUT /state") == 1
    assert sent.count("PUT /") == 1


async def test_each_connection_is_closed_before_the_next_one_opens(
    server: OneConnectionServer,
    coordinator: SunRiserCoordinator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Firmware 1.006 dropped a few percent of our requests for this reason."""
    sockets: list[socket.socket] = []
    still_open: list[int] = []

    def connect(address: Any) -> socket.socket:
        still_open.append(sum(known.fileno() != -1 for known in sockets))
        family, kind, protocol, _, _ = address
        sockets.append(socket.socket(family, kind, protocol))
        sockets[-1].setblocking(False)
        return sockets[-1]

    await coordinator._get_session().close()
    connector = partial(aiohttp.TCPConnector, socket_factory=connect)
    monkeypatch.setattr(aiohttp, "TCPConnector", connector)
    await coordinator.async_refresh()
    await asyncio.gather(*(coordinator.async_get_state() for _ in range(3)))
    server.lose_answers = True
    with pytest.raises(aiohttp.ClientConnectionError):
        await coordinator.async_get_state()
    assert still_open == [0] * (2 + 3 + 8)


@pytest.mark.parametrize(
    "method,path,operation", SIDE_EFFECTS.values(), ids=SIDE_EFFECTS
)
async def test_operation_without_an_answer_reached_the_controller_once(
    server: OneConnectionServer,
    coordinator: SunRiserCoordinator,
    method: str,
    path: str,
    operation: Operation,
) -> None:
    """aiohttp would send all of these again, including /reboot, by itself."""
    server.lose_answers = True
    with pytest.raises(aiohttp.ClientConnectionError):
        await operation(coordinator)
    assert server.take() == ["GET /ok", f"{method.upper()} /{path}"]


async def test_read_without_an_answer_is_repeated(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    server.lose_answers = True
    with pytest.raises(aiohttp.ClientConnectionError):
        await coordinator.async_get_state()
    assert server.take() == ["GET /state"] * 8


@pytest.mark.parametrize(
    "method,path,operation", SIDE_EFFECTS.values(), ids=SIDE_EFFECTS
)
async def test_operation_waits_for_the_website_and_is_sent_once(
    server: OneConnectionServer,
    coordinator: SunRiserCoordinator,
    method: str,
    path: str,
    operation: Operation,
) -> None:
    async with server.website(leaves_after=5):
        await operation(coordinator)
    assert server.resets == 5
    check, sent, *then = server.take()
    assert (check, sent) == ("GET /ok", f"{method.upper()} /{path}")
    # Some of them update the state afterwards.
    assert set(then) <= {"GET /state", "GET /weather", "POST /"}


async def test_nothing_of_ours_comes_between_the_check_and_the_command(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    """The longer the gap, the more likely the website is back in it."""
    await asyncio.gather(
        coordinator.async_get_weather(),
        coordinator.async_set_pwms({"1": 500}),
        coordinator.async_get_weather(),
        coordinator.async_reboot(),
        coordinator.async_get_weather(),
    )
    sent = server.take()
    for command in ("PUT /state", "GET /reboot"):
        assert sent[sent.index(command) - 1] == "GET /ok"


async def test_nothing_is_sent_while_the_website_stays(
    server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    before = dict(coordinator.config)
    async with server.website():
        for number, operation in enumerate(
            (
                coordinator.async_set_config({"pwm#1#manager": 0}),
                coordinator.async_set_pwms({"1": 500}),
                coordinator.async_reboot(),
                coordinator.async_get_backup(),
                coordinator.async_factory_reset(),
            ),
            1,
        ):
            with pytest.raises(retry.NotSentError):
                await operation
            # The first one waits for all of them.
            assert server.resets == 8 + number - 1
    assert coordinator.config == before
    await coordinator.async_refresh()
    assert not {"PUT /", "PUT /state", "GET /reboot", "DELETE /"} & set(server.take())


async def test_light_command_follows_a_check_that_waited(
    hass: HomeAssistant,
    server: OneConnectionServer,
    coordinator: SunRiserCoordinator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading the channel's settings is all the check the command needs."""
    monkeypatch.setattr(coordinator, "_COMMAND_MAX_AGE", 0)
    monkeypatch.setattr(coordinator, "_JUST_ANSWERED", 1)
    light = entity_registry.async_get(hass).async_get_entity_id(
        "light", DOMAIN, "contention_pwm_1"
    )
    async with server.website(leaves_after=2):
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": light}, blocking=True
        )
    assert server.take()[:2] == ["POST /", "PUT /state"]


async def test_controller_that_is_gone_becomes_unavailable(
    hass: HomeAssistant, server: OneConnectionServer, coordinator: SunRiserCoordinator
) -> None:
    await server.stop()
    for poll in (1, 2, 3):
        await coordinator.async_refresh()
        assert coordinator.last_update_success is (poll < 3)
    await hass.async_block_till_done()
    light = entity_registry.async_get(hass).async_get_entity_id(
        "light", DOMAIN, "contention_pwm_1"
    )
    assert require_value(hass.states.get(require_value(light))).state == "unavailable"
    with pytest.raises((aiohttp.ClientError, HomeAssistantError)):
        await coordinator.async_set_pwms({"1": 1})

    await server.start()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert require_value(hass.states.get(require_value(light))).state == "off"
    # After an outage all settings are read again.
    assert server.take() == ["GET /state", "GET /weather", "POST /"]
