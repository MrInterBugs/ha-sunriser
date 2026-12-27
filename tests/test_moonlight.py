# SPDX-License-Identifier: GPL-3.0-or-later
"""Moonlight timing on the existing weather sensor, using synthetic HTTP."""

from datetime import datetime, timedelta, timezone
from typing import Any

import msgpack
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator
from custom_components.sunriser.diagnostics import async_get_config_entry_diagnostics
from custom_components.sunriser.sensor import SunRiserWeatherChannelSensor
from tests.http_mock import controller_http
from tests.typing import require_value

BASE = "http://192.168.0.99:80"
FIRMWARE = f"{BASE}/firmware.mp"
CAPABLE = {"capabilities": {"moon_location": 1}}
PROGRAM = {"weather_program_id": 1}
MOON = {**PROGRAM, "moon_state": 2, "moon_next_state_tick": 40_000}
CHECK = "moon_next_check_at"
CHANGE = "moon_next_change_at"


@pytest.mark.parametrize("board", ["8", "10"])
@pytest.mark.parametrize(
    "capabilities",
    [
        None,
        [],
        "moon_location",
        {},
        {"other": 1},
        *(
            {"moon_location": v}
            for v in (None, True, 1.0, "1", [1], {"version": 1}, -1, 0, 2)
        ),
    ],
)
async def test_only_integer_one_changes_the_timer(
    coordinator: SunRiserCoordinator, board: str, capabilities: Any
) -> None:
    with controller_http() as http:
        http.answer_config({"factory_version": "1.008"})
        http.answer_get(FIRMWARE, {"capabilities": capabilities})
        http.answer_get(f"{BASE}/weather", [{**MOON, "moon_next_state_tick": 0}])
        for uptime in (10, 11):
            http.get(
                f"{BASE}/state",
                body=msgpack.packb({"sunriser": board, "uptime": uptime}),
                headers={"Server": f"SunRiser{board}/1.008-rust"},
            )
            await coordinator.async_refresh()
            attrs = SunRiserWeatherChannelSensor(coordinator, 1).extra_state_attributes
            assert attrs[CHANGE] == "no moon tonight"
            assert CHECK not in attrs
        assert len(http.requests["GET", URL(FIRMWARE)]) == 1


@pytest.mark.parametrize("board", ["8", "10"])
async def test_same_version_upgrade_and_downgrade_on_one_entity(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, board: str
) -> None:
    """The firmware can change on a restart even a few seconds after boot."""
    with controller_http() as http:
        http.answer_config(
            {"factory_version": "1.008", "pwm#1#color": "4500k", "pwm#1#weather": 1}
        )
        weather = [dict(MOON)]
        http.answer_get(f"{BASE}/weather", weather)

        def state(uptime: int, version: str = "1.008-rust") -> None:
            http.get(
                f"{BASE}/state",
                body=msgpack.packb(
                    {"sunriser": board, "uptime": uptime, "pwms": {"1": 0}}
                ),
                headers={"Server": f"SunRiser{board}/{version}"},
            )

        state(10)
        http.get(FIRMWARE, body=msgpack.packb({"version": "1.008-rust"}))
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        coordinator: SunRiserCoordinator = mock_config_entry.runtime_data
        entity_id = require_value(
            entity_registry.async_get(hass).async_get_entity_id(
                "sensor", DOMAIN, f"{mock_config_entry.entry_id}_weather_1"
            )
        )
        assert CHANGE in require_value(hass.states.get(entity_id)).attributes

        for uptime, version, checks in [
            (4, "1.008-rust", True),
            (2, "1.008-rust", False),
            (3, "1.008", True),
        ]:
            state(uptime, version)
            weather[0]["moon_next_state_tick"] = uptime * 1000 + 30_000
            http.get(FIRMWARE, body=msgpack.packb(CAPABLE if checks else {}))
            await coordinator.async_refresh()
            current = require_value(hass.states.get(entity_id))
            assert current.state == "moon"
            assert current.attributes["moon_active"] is True
            assert (CHECK in current.attributes) is checks
            assert (CHANGE in current.attributes) is not checks
            assert datetime.fromisoformat(
                current.attributes[CHECK if checks else CHANGE]
            ) == (
                require_value(coordinator.data)["_state_received_at"]
                + timedelta(seconds=30)
            )
        assert len(http.requests["GET", URL(FIRMWARE)]) == 4
        assert all("moon_location" not in keys for keys in http.config_reads)
        diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
        assert diagnostics["coordinator_state"]["_moon_checks"] is True
        assert "capabilities" not in str(diagnostics)
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_shared_timer_tracks_the_report_not_brightness(
    coordinator: SunRiserCoordinator, freezer: FrozenDateTimeFactory
) -> None:
    with controller_http() as http:
        http.answer_config({"factory_version": "1.008"})
        # The second channel stays steady even during the first one's fades.
        weather: list[Any] = [PROGRAM, None]
        state: dict[str, Any] = {
            "sunriser": "10",
            "uptime": 4_294_966,
            "tick": 2**32 - 1500,
            "pwms": {"1": 0},
        }
        http.answer_get(f"{BASE}/state", state)
        http.answer_get(f"{BASE}/weather", weather)
        http.answer_get(
            FIRMWARE,
            {"capabilities": {"future": 2, "moon_location": 1}, "wifi_mac": "bad"},
        )
        first = SunRiserWeatherChannelSensor(coordinator, 1)
        second = SunRiserWeatherChannelSensor(coordinator, 2)
        await coordinator.async_refresh()
        assert "moon_active" not in first.extra_state_attributes
        assert ("GET", URL(FIRMWARE)) not in http.requests
        for phase, brightness, seconds in [
            (1, 1, 4),
            (2, 2, 30),
            (2, 2, 30),
            (3, 1, 4),
            (0, 0, 30),
        ]:
            tick = (state["tick"] + seconds * 1000) % 2**32
            state["pwms"]["1"] = brightness
            weather[:] = [
                {**MOON, "moon_state": phase, "moon_next_state_tick": tick},
                {**MOON, "moon_next_state_tick": tick},
            ]
            await coordinator.async_refresh()
            expected = (
                datetime.now(timezone.utc) + timedelta(seconds=seconds)
            ).isoformat()
            assert first.native_value == ("moon" if phase else "clear")
            assert first.extra_state_attributes["moon_active"] is bool(phase)
            assert second.native_value == "moon"
            for sensor in (first, second):
                attrs = sensor.extra_state_attributes
                assert attrs[CHECK] == expected
                assert CHANGE not in attrs and "moon_next_state_tick" not in attrs
            freezer.tick(seconds)
            state["tick"] = tick
            state["uptime"] += seconds
        weather[:] = [{**MOON, "moon_next_state_tick": 0}, PROGRAM]
        await coordinator.async_refresh()
        assert first.extra_state_attributes[CHECK] is None
        assert CHANGE not in first.extra_state_attributes
        assert "moon_active" not in second.extra_state_attributes
        assert CHECK not in second.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 1


@pytest.mark.parametrize("failure", [b"\xc1", msgpack.packb([]), None])
async def test_identity_failure_retries_without_guessing_or_failing_weather(
    coordinator: SunRiserCoordinator,
    failure: bytes | None,
    freezer: FrozenDateTimeFactory,
) -> None:
    with controller_http() as http:
        http.answer_config({"factory_version": "1.008"})
        state = {"uptime": 10}
        http.answer_get(f"{BASE}/state", state)
        http.answer_get(f"{BASE}/weather", [MOON])
        if failure is None:
            http.get(FIRMWARE, exception=TimeoutError())
        else:
            http.get(FIRMWARE, body=failure)
        http.answer_get(FIRMWARE, CAPABLE)
        sensor = SunRiserWeatherChannelSensor(coordinator, 1)
        for seconds in (0, 599):
            state["uptime"] += seconds
            freezer.tick(seconds)
            await coordinator.async_refresh()
            assert coordinator.last_update_success
            assert sensor.native_value == "moon"
            assert CHANGE not in sensor.extra_state_attributes
            assert CHECK not in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 1
        state["uptime"] += 1
        freezer.tick(1)
        await coordinator.async_refresh()
        assert CHECK in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 2

        # Do not interpret the previous boot's stale timer after a restart.
        state["uptime"] = 1
        http.get(f"{BASE}/weather", exception=TimeoutError())
        await coordinator.async_refresh()
        assert CHECK not in sensor.extra_state_attributes
        assert CHANGE not in sensor.extra_state_attributes
        http.answer_get(FIRMWARE, {})
        await coordinator.async_refresh()
        assert CHANGE in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 3


async def test_wifi_read_reused_until_outage_or_configuration_version_change(
    coordinator: SunRiserCoordinator, freezer: FrozenDateTimeFactory
) -> None:
    with controller_http() as http:
        config = {"factory_version": "1.008"}
        state: dict[str, Any] = {"sunriser": "10", "uptime": 100}
        weather: list[Any] = [PROGRAM]
        http.answer_config(config)
        http.answer_get(f"{BASE}/state", state)
        http.answer_get(f"{BASE}/weather", weather)
        http.answer_get(FIRMWARE, {**CAPABLE, "wifi_mac": [2, 3, 4, 5, 6, 7]})
        coordinator.wifi_mac_requested = True
        await coordinator.async_refresh()
        assert coordinator.wifi_mac == "02:03:04:05:06:07"
        weather[0] = MOON
        sensor = SunRiserWeatherChannelSensor(coordinator, 1)
        for seconds in (1, 900):
            freezer.tick(seconds)
            state["uptime"] += seconds
            await coordinator.async_refresh()
            assert CHECK in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 1

        # No usable version header and no apparent jump in uptime.
        config["factory_version"] = "1.007"
        http.answer_get(FIRMWARE, {})
        freezer.tick(300)
        state["uptime"] += 300
        await coordinator.async_refresh()
        assert CHANGE in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 2

        for _ in range(3):
            http.get(f"{BASE}/state", exception=TimeoutError())
            await coordinator.async_refresh()
        assert not coordinator.last_update_success
        http.answer_get(FIRMWARE, CAPABLE)
        await coordinator.async_refresh()
        assert CHECK in sensor.extra_state_attributes
        assert len(http.requests["GET", URL(FIRMWARE)]) == 3
