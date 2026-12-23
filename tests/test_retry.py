# SPDX-License-Identifier: GPL-3.0-or-later
"""What waits for a busy controller, what is repeated, and what never is."""

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import msgpack
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.translation import async_load_integrations
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.sunriser import retry
from custom_components.sunriser.config_flow import _test_connection
from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator
from custom_components.sunriser.responses import InvalidResponse
from custom_components.sunriser.retry import NotSentError
from tests.http_mock import ControllerHttp, controller_http
from tests.operations import SIDE_EFFECTS, Operation
from tests.typing import require_value

BASE = "http://192.168.0.99:80"
DELAYS = (0.5, 1.0, 1.5, 1.5, 1.5, 1.5, 1.5)

RESET = aiohttp.ClientOSError(54, "Connection reset by peer")
REFUSED = aiohttp.ClientConnectorError(MagicMock(), OSError(61, "refused"))
DROPPED = aiohttp.ServerDisconnectedError()
BUSY = [
    pytest.param({"exception": RESET}, id="reset"),
    pytest.param({"exception": REFUSED}, id="refused"),
    pytest.param({"exception": DROPPED}, id="dropped"),
    pytest.param({"status": 503}, id="503"),
]

READS: dict[str, tuple[str, str, Any, Operation]] = {
    "state": ("get", "state", {}, lambda c: c.async_get_state()),
    "weather": ("get", "weather", [], lambda c: c.async_get_weather()),
    "config": ("post", "", {}, lambda c: c.async_get_config(["name"])),
    "firmware": ("get", "firmware.mp", {}, lambda c: c.async_get_firmware()),
    "bootload": ("get", "bootload.mp", {}, lambda c: c.async_get_bootload()),
    "log": ("get", "log", "", lambda c: c.async_get_log()),
    "errors": ("get", "errors", "", lambda c: c.async_get_errors()),
    "old-log": (
        "get",
        "log/20261222",
        "",
        lambda c: c.async_get_log(date(2026, 12, 22)),
    ),
    "ok": ("get", "ok", "OK", lambda c: c.async_check_ok()),
}


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> AsyncIterator[SunRiserCoordinator]:
    """A coordinator that really sends its requests."""
    coordinator = SunRiserCoordinator(hass, mock_config_entry)
    coordinator.config = {"factory_version": "1.008"}
    yield coordinator
    await coordinator.async_close()


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The real delays, recorded instead of waited for."""
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(retry, "RETRY_DELAYS", DELAYS)
    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=sleep))
    return waits


def _reply(http: ControllerHttp, method: str, path: str, **reply: Any) -> None:
    getattr(http, method)(f"{BASE}/{path}", **reply)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("busy", BUSY)
@pytest.mark.parametrize("method,path,value,read", READS.values(), ids=READS)
async def test_reads_are_repeated_while_the_controller_is_busy(
    coordinator: SunRiserCoordinator,
    waits: list[float],
    method: str,
    path: str,
    value: Any,
    read: Operation,
    busy: dict[str, Any],
) -> None:
    body = value if isinstance(value, str) else msgpack.packb(value)
    with controller_http() as http:
        for _ in range(3):
            _reply(http, method, path, **busy)
        _reply(http, method, path, body=body)
        await read(coordinator)
        assert sum(map(len, http.requests.values())) == 4
    assert len(waits) == 3
    for wait, delay in zip(waits, DELAYS[:3], strict=True):
        assert 0.7 * delay <= wait <= 1.3 * delay


async def test_waits_differ_between_two_clients(waits: list[float]) -> None:
    for _ in range(2):
        with pytest.raises(aiohttp.ClientOSError):
            await retry.async_retry_read(
                AsyncMock(side_effect=RESET), retry.RetryBudget()
            )
    assert len(set(waits)) == 2 * len(DELAYS)


@pytest.mark.parametrize("busy", BUSY)
async def test_a_read_is_sent_eight_times_at_most(
    coordinator: SunRiserCoordinator, waits: list[float], busy: dict[str, Any]
) -> None:
    with controller_http() as http:
        for _ in range(10):
            http.get(f"{BASE}/state", **busy)
        with pytest.raises(aiohttp.ClientError):
            await coordinator.async_get_state()
        assert http.count("GET") == 8
    assert 0.7 * sum(DELAYS) <= sum(waits) <= 1.3 * sum(DELAYS)


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param({"exception": TimeoutError()}, id="timeout"),
        pytest.param({"exception": aiohttp.ServerTimeoutError()}, id="server-timeout"),
        pytest.param(
            {"exception": aiohttp.ConnectionTimeoutError()}, id="connect-timeout"
        ),
        pytest.param({"exception": aiohttp.ClientPayloadError()}, id="broken-off"),
        pytest.param({"body": b"\xc1"}, id="malformed"),
        pytest.param({"status": 404}, id="404"),
        pytest.param({"status": 500}, id="500"),
    ],
)
async def test_other_failures_are_not_repeated(
    coordinator: SunRiserCoordinator, waits: list[float], reply: dict[str, Any]
) -> None:
    """They took their time already, or would only fail in the same way."""
    with controller_http() as http:
        http.get(f"{BASE}/state", **reply)
        with pytest.raises((aiohttp.ClientError, TimeoutError, InvalidResponse)):
            await coordinator.async_get_state()
        assert http.count("GET") == 1
    assert waits == []


async def test_repeats_are_limited_over_all_reads(
    coordinator: SunRiserCoordinator,
    waits: list[float],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Dashboards and automations that ask during an outage share one budget."""
    with controller_http() as http:
        for _ in range(10):
            with pytest.raises(aiohttp.ClientConnectionError):
                await coordinator.async_get_weather()
        assert http.count("GET") == 10 + 14
        freezer.tick(59)
        with pytest.raises(aiohttp.ClientConnectionError):
            await coordinator.async_get_weather()
        assert http.count("GET") == 11 + 14
        freezer.tick(1)
        with pytest.raises(aiohttp.ClientConnectionError):
            await coordinator.async_get_weather()
        assert http.count("GET") == 12 + 14 + 7


async def test_unloading_ends_the_repeats(
    coordinator: SunRiserCoordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure is the connection's, not that the integration was closed."""

    async def unload_meanwhile(_seconds: float) -> None:
        await coordinator.async_close()

    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=unload_meanwhile))
    with controller_http() as http:
        http.get(f"{BASE}/state", exception=RESET)
        with pytest.raises(aiohttp.ClientOSError):
            await coordinator.async_get_state()
        assert http.count("GET") == 1


# ---------------------------------------------------------------------------
# Writes, commands and downloads with side effects
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure", [*BUSY, pytest.param({"exception": TimeoutError()})]
)
@pytest.mark.parametrize(
    "method,path,operation", SIDE_EFFECTS.values(), ids=SIDE_EFFECTS
)
async def test_operations_with_side_effects_are_sent_once(
    coordinator: SunRiserCoordinator,
    waits: list[float],
    method: str,
    path: str,
    operation: Operation,
    failure: dict[str, Any],
) -> None:
    """The check before it found the controller free, and then it got busy."""
    with controller_http() as http:
        _reply(http, method, path, **failure)
        _reply(http, method, path)  # A repeat would succeed.
        with pytest.raises((aiohttp.ClientError, TimeoutError)) as error:
            await operation(coordinator)
        assert sum(map(len, http.requests.values())) == 1
        assert http.checks == 1
    # It may have been carried out, so this must not claim that it was not sent.
    assert not isinstance(error.value, NotSentError)
    assert waits == []


@pytest.mark.parametrize("busy", BUSY)
@pytest.mark.parametrize(
    "method,path,operation", SIDE_EFFECTS.values(), ids=SIDE_EFFECTS
)
async def test_operations_wait_until_a_check_is_answered(
    coordinator: SunRiserCoordinator,
    waits: list[float],
    method: str,
    path: str,
    operation: Operation,
    busy: dict[str, Any],
) -> None:
    with controller_http() as http:
        for _ in range(7):
            http.get(f"{BASE}/ok", **busy)
        _reply(http, method, path)
        await operation(coordinator)
        sent = {key: len(requests) for key, requests in http.requests.items()}
    assert sent.pop(("GET", URL(f"{BASE}/ok"))) == 7
    assert sent.pop((method.upper(), URL(f"{BASE}/{path}"))) == 1
    # Some of them read the state as well.
    assert set(sent) <= {("GET", URL(f"{BASE}/state"))}


@pytest.mark.parametrize(
    "replies,checks",
    [
        pytest.param([{"exception": RESET}] * 8, 8, id="busy"),
        pytest.param([{"status": 503}] * 8, 8, id="503"),
        pytest.param([{"exception": TimeoutError()}], 1, id="timeout"),
        pytest.param([{"exception": aiohttp.ClientPayloadError()}], 1, id="broken-off"),
    ],
)
async def test_without_an_answer_nothing_is_sent(
    hass: HomeAssistant,
    coordinator: SunRiserCoordinator,
    waits: list[float],
    replies: list[dict[str, Any]],
    checks: int,
) -> None:
    hass.config.components.add(DOMAIN)
    await async_load_integrations(hass, {DOMAIN})
    with controller_http() as http:
        for reply in replies:
            http.get(f"{BASE}/ok", **reply)
        with pytest.raises(HomeAssistantError, match="Nothing was sent") as error:
            await coordinator.async_set_pwms({"1": 5})
        assert isinstance(error.value, aiohttp.ClientError)  # For existing callers.
        assert (http.count("GET"), http.count("PUT"), http.checks) == (checks, 0, 0)
    assert len(waits) == checks - 1


@pytest.mark.parametrize("status", [404, 500])
async def test_any_other_answer_means_the_controller_has_time(
    coordinator: SunRiserCoordinator, status: int
) -> None:
    with controller_http() as http:
        http.get(f"{BASE}/ok", status=status)
        http.put(f"{BASE}/state")
        await coordinator.async_set_pwms({"1": 5})
        assert http.count("PUT") == 1


async def test_no_check_when_one_was_just_answered(
    coordinator: SunRiserCoordinator, freezer: FrozenDateTimeFactory
) -> None:
    """After the read that belongs to a command."""
    with controller_http() as http:
        http.answer_config({"pwm#1#color": "4500k"})
        http.answer_get(f"{BASE}/state", {})
        await coordinator.async_get_config(["pwm#1#color"])
        await coordinator.async_set_pwms({"1": 5})
        assert http.checks == 0
        freezer.tick(0.2)
        await coordinator.async_set_pwms({"1": 6})
        assert http.checks == 1
        # The answer to a command is not read to its end, so it does not count.
        await coordinator.async_set_config({"name": "x"})
        assert http.checks == 2


@pytest.mark.parametrize("model,checks", [("8", 0), ("10", 1)])
async def test_only_a_sunriser_10_can_be_on_wifi(
    coordinator: SunRiserCoordinator, model: str, checks: int
) -> None:
    coordinator.data = {"sunriser": model}
    with controller_http() as http:
        http.put(f"{BASE}/state")
        await coordinator.async_set_pwms({"1": 5})
        assert http.checks == checks


async def test_commands_keep_their_order_while_one_waits(
    coordinator: SunRiserCoordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On and off again: the light must not end up on. Reads need not wait."""
    waiting, website_closed = asyncio.Event(), asyncio.Event()

    async def wait(_seconds: float) -> None:
        waiting.set()
        await website_closed.wait()

    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=wait))
    with controller_http() as http:
        http.get(f"{BASE}/ok", exception=RESET)
        http.answer_get(f"{BASE}/state", {})
        turn_on = asyncio.create_task(coordinator.async_set_pwms({"1": 1000}))
        await waiting.wait()
        turn_off = asyncio.create_task(coordinator.async_set_pwms({"1": 0}))
        await coordinator.async_get_state()
        assert http.count("PUT") == 0
        website_closed.set()
        await asyncio.gather(turn_on, turn_off)
        sent = http.requests[("PUT", URL(f"{BASE}/state"))]
    assert [msgpack.unpackb(put.data)["pwms"]["1"] for put in sent] == [1000, 0]


async def test_queued_commands_do_not_arrive_much_later(
    coordinator: SunRiserCoordinator,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """All of them wait about ten seconds, not each of them after the other."""

    async def wait(seconds: float) -> None:
        freezer.tick(seconds)

    monkeypatch.setattr(retry, "RETRY_DELAYS", DELAYS)
    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=wait))
    started = time.monotonic()
    with controller_http() as http:
        for _ in range(50):
            http.get(f"{BASE}/ok", exception=RESET)
        results = await asyncio.gather(
            *(coordinator.async_set_pwms({"1": level}) for level in range(20)),
            return_exceptions=True,
        )
        assert http.count("GET") <= 8 + 8 + 18
        assert http.count("PUT") == 0
    assert all(isinstance(result, NotSentError) for result in results)
    assert time.monotonic() - started < 2 * 12


async def test_a_group_waits_once(
    coordinator: SunRiserCoordinator,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Home Assistant sends its commands one after the other, not together."""

    async def wait(seconds: float) -> None:
        freezer.tick(seconds)

    monkeypatch.setattr(retry, "RETRY_DELAYS", DELAYS)
    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=wait))

    async def checks(channel: int) -> int:
        before = http.count("GET")
        with pytest.raises(NotSentError):
            await coordinator.async_set_pwms({str(channel): 0})
        return http.count("GET") - before

    with controller_http() as http:
        for _ in range(30):
            http.get(f"{BASE}/ok", exception=RESET)
        assert 7 <= await checks(1) <= 8
        assert [await checks(channel) for channel in range(2, 9)] == [1] * 7
        freezer.tick(1)
        assert 7 <= await checks(1) <= 8


async def test_unloading_ends_the_wait_of_a_command(
    coordinator: SunRiserCoordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unload_meanwhile(_seconds: float) -> None:
        await coordinator.async_close()

    monkeypatch.setattr(retry, "asyncio", MagicMock(sleep=unload_meanwhile))
    with controller_http() as http:
        http.get(f"{BASE}/ok", exception=RESET)
        with pytest.raises(HomeAssistantError):
            await coordinator.async_reboot()
        assert (http.count("GET"), http.checks) == (1, 0)


async def test_read_before_a_write_is_repeated_but_not_the_write(
    coordinator: SunRiserCoordinator,
) -> None:
    config = {"weather#web": [{"id": 2, "name": "Storm"}], "pwm#1#color": "4500k"}
    with controller_http() as http:
        http.answer_config(config)
        http.post(f"{BASE}/", exception=RESET)
        http.put(f"{BASE}/", exception=RESET)
        with pytest.raises(aiohttp.ClientOSError):
            await coordinator.async_set_weather_profile(1, 2)
        assert (http.count("POST"), http.count("PUT")) == (2, 1)
    assert "pwm#1#weather" not in coordinator.config


# ---------------------------------------------------------------------------
# Availability and setup
# ---------------------------------------------------------------------------


async def test_a_disconnected_controller_is_still_noticed(
    coordinator: SunRiserCoordinator, freezer: FrozenDateTimeFactory
) -> None:
    """Repeats ride out a busy moment; three failed polls still mean it is gone."""
    with controller_http() as http:
        http.answer_config({})
        http.answer_get(f"{BASE}/weather", [])
        http.get(f"{BASE}/state", exception=RESET)
        http.get(f"{BASE}/state", exception=RESET)
        http.get(f"{BASE}/state", body=msgpack.packb({"uptime": 1}))
        await coordinator.async_refresh()
        assert require_value(coordinator.data)["ok"]
        assert coordinator._consecutive_failures == 0

        sent = http.count("GET")
        for poll in (1, 2, 3):
            freezer.tick(60)
            await coordinator.async_refresh()
            assert not require_value(coordinator.data)["ok"]
            assert coordinator._consecutive_failures == poll
            assert coordinator.last_update_success is (poll < 3)
        assert http.count("GET") - sent == 3 * 8
        freezer.tick(60)
        http.answer_get(f"{BASE}/state", {"uptime": 300})
        await coordinator.async_refresh()
        assert coordinator.last_update_success


def _session(*results: Any) -> MagicMock:
    responses: list[Any] = []
    for result in results:
        if isinstance(result, Exception):
            responses.append(result)
            continue
        status, text = result
        response = AsyncMock(status=status, text=AsyncMock(return_value=text))
        response.raise_for_status = MagicMock(
            side_effect=aiohttp.ClientResponseError(MagicMock(), (), status=status)
        )
        response.__aenter__.return_value = response
        response.__aexit__.return_value = False
        responses.append(response)
    session = MagicMock(get=MagicMock(side_effect=responses))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session


@pytest.mark.parametrize(
    "results,error,attempts",
    [
        ([RESET, (503, ""), (200, "OK")], None, 3),
        ([RESET] * 8, "cannot_connect", 8),
        ([(503, "")] * 8, "cannot_connect", 8),
        ([DROPPED] * 8, "cannot_connect", 8),
        ([(500, "")], "cannot_connect", 1),
        ([aiohttp.ConnectionTimeoutError()], "timeout", 1),
    ],
)
async def test_config_flow_waits_for_a_busy_controller(
    results: list[Any], error: str | None, attempts: int
) -> None:
    """Its website is often open while someone sets the integration up."""
    session = _session(*results)
    with patch("aiohttp.ClientSession", return_value=session):
        assert await _test_connection("192.168.0.99", 80) == error
    assert session.get.call_count == attempts
