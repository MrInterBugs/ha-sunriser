# SPDX-License-Identifier: GPL-3.0-or-later
"""Firmware 1.006-1.008 semantics and the firmware 1.008 features.

``tests/fixtures/simulator_responses.json`` holds responses captured from the
host-compiled C firmware simulators. Everything else here is synthetic. Neither
is evidence from a physical controller.
"""

import json
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import msgpack
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry, entity_registry
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator, _server_version
from custom_components.sunriser.diagnostics import async_get_config_entry_diagnostics
from custom_components.sunriser.responses import (
    InvalidResponse,
    decode_config,
    decode_firmware,
    decode_state,
    decode_weather,
    decode_wifi_mac,
)
from custom_components.sunriser.schema import vol
from custom_components.sunriser.sensor import SunRiserWeatherChannelSensor
from tests.http_mock import ControllerHttp, controller_http
from tests.typing import as_async_mock, require_value

FIXTURES = Path(__file__).parent / "fixtures"
CAPTURED: dict[str, dict[str, Any]] = json.loads(
    (FIXTURES / "simulator_responses.json").read_text()
)["controllers"]
ROM = "b6004d5152530228"
MODES = {
    "normal": "normal",
    "thunderstorm": "normal",
    "time_lapse": "time_lapse",
    "lighting_preview": "lighting_preview",
    "maintenance": "maintenance",
    "blackout": "blackout",
}
SNAPSHOTS = [
    pytest.param(name, mode, id=f"{name}-{mode}")
    for name, controller in CAPTURED.items()
    for mode in MODES
    if mode in controller
]
BASE = "http://192.168.0.99:80"


def _url(path: str) -> URL:
    return URL(f"{BASE}/{path}")


def _config(version: str, **extra: Any) -> dict[str, Any]:
    """Configuration of one dimmable channel with a weather program (synthetic)."""
    config: dict[str, Any] = {
        "hostname": "sunriser",
        "factory_version": version,
        "save_version": None,
        "pwm_count": None,
        "pwm#1#name": "Main",
        "pwm#1#color": "4500k",
        "pwm#1#weather": 1,
        "weather#web": '[{"id":1,"name":"Storm"}]',
    }
    for rom in (ROM, "ef004d5152530128"):
        config.update(
            {
                f"sensors#sensor#{rom}#name": "Tank" if rom == ROM else None,
                f"sensors#sensor#{rom}#unit": 1,
                f"sensors#sensor#{rom}#unitcomma": 1,
            }
        )
    if version == "1.008":  # requested keys that were never saved are returned as nil
        config.update({"ignoreupgrade": None, "updateled": None})
        config[f"sensors#sensor#{ROM}#statusled"] = None
    return {**config, **extra}


def _snapshot(name: str, mode: str) -> dict[str, Any]:
    snapshot = CAPTURED[name][mode]
    return {**snapshot["state"], "weather": snapshot["weather"]}


def _reply(
    http: ControllerHttp,
    state: dict[str, Any],
    weather: list[Any],
    config: dict[str, Any],
    server: str | None = None,
) -> None:
    """Register the replies of one poll."""
    headers = None if server is None else {"Server": server}
    http.get(f"{BASE}/state", body=msgpack.packb(state), headers=headers)
    http.get(f"{BASE}/weather", body=msgpack.packb(weather))
    http.answer_config(config)


async def _load(
    hass: HomeAssistant,
    http: ControllerHttp,
    entry: MockConfigEntry,
    name: str = "1.008/SR10",
    mode: str = "normal",
    server: str | None = None,
    **config: Any,
) -> SunRiserCoordinator:
    """Set the integration up from one captured snapshot."""
    values = _config(name.split("/")[0], **config)
    snapshot = CAPTURED[name][mode]
    http.answer_get(f"{BASE}/firmware.mp", CAPTURED[name]["firmware_info"])
    _reply(http, snapshot["state"], snapshot["weather"], values, server)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert isinstance(coordinator, SunRiserCoordinator)
    return coordinator


async def _poll(
    hass: HomeAssistant,
    http: ControllerHttp,
    coordinator: SunRiserCoordinator,
    name: str,
    mode: str,
    server: str | None = None,
    **config: Any,
) -> None:
    snapshot = CAPTURED[name][mode]
    _reply(
        http,
        snapshot["state"],
        snapshot["weather"],
        _config(name.split("/")[0], **config),
        server,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _entity_id(hass: HomeAssistant, platform: str, suffix: str) -> str | None:
    return entity_registry.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"test_entry_id_{suffix}"
    )


def _state(hass: HomeAssistant, platform: str, suffix: str) -> State:
    return require_value(
        hass.states.get(require_value(_entity_id(hass, platform, suffix)))
    )


def _enable(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, suffix: str
) -> None:
    """Pre-register an entity that is disabled by default as enabled."""
    entry.add_to_hass(hass)
    entity_registry.async_get(hass).async_get_or_create(
        platform, DOMAIN, f"test_entry_id_{suffix}", config_entry=entry
    )


# ---------------------------------------------------------------------------
# Captured simulator responses, all three releases on both boards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,mode", SNAPSHOTS)
def test_captured_responses_are_accepted(name: str, mode: str) -> None:
    snapshot = CAPTURED[name][mode]
    assert decode_state(msgpack.packb(snapshot["state"])) == snapshot["state"]
    assert decode_weather(msgpack.packb(snapshot["weather"])) == snapshot["weather"]


@pytest.mark.parametrize("name,mode", SNAPSHOTS)
def test_captured_operating_modes(
    coordinator: SunRiserCoordinator, name: str, mode: str
) -> None:
    coordinator.config["factory_version"] = name.split("/")[0]
    coordinator.data = _snapshot(name, mode)
    assert coordinator.operating_mode == MODES[mode]
    assert coordinator.time_lapse_active is (mode == "time_lapse")
    assert (coordinator.preview_minute is not None) is (mode == "lighting_preview")


@pytest.mark.parametrize("name", CAPTURED)
def test_rain_follows_the_front_and_not_the_daily_budget(
    coordinator: SunRiserCoordinator, name: str
) -> None:
    """All releases report rainmins above 0 on a dry channel with rain planned."""
    coordinator.data = _snapshot(name, "normal")
    sensor = SunRiserWeatherChannelSensor(coordinator, 1)
    assert coordinator.data["weather"][0]["rainmins"] > 0
    assert sensor.native_value in ("clear", "cloudy")
    assert sensor.extra_state_attributes["rain_active"] is False

    coordinator.data = _snapshot(name, "thunderstorm")
    assert sensor.native_value == "thunder"
    assert sensor.extra_state_attributes["rain_active"] is True
    coordinator.data["weather"] = [
        {**coordinator.data["weather"][0], "thunder_state": 0}
    ]
    assert sensor.native_value == "rain"


def test_last_front_of_the_day_is_still_rain(coordinator: SunRiserCoordinator) -> None:
    """Firmware 1.006 has no budget left while the day's last front is running."""
    coordinator.data = {
        "weather": [
            {
                "weather_program_id": 1,
                "rainmins": 0,
                "rainfront_start": 1797850840,
                "rainfront_length": 12,
            }
        ]
    }
    sensor = SunRiserWeatherChannelSensor(coordinator, 1)
    assert sensor.native_value == "rain"
    assert sensor.extra_state_attributes["rain_active"] is True
    assert sensor.extra_state_attributes["rain_duration_mins"] == 0


@pytest.mark.parametrize("board", ["SR8", "SR10"])
def test_cloud_dimming_attributes(coordinator: SunRiserCoordinator, board: str) -> None:
    coordinator.data = _snapshot(f"1.008/{board}", "normal")
    channel = coordinator.data["weather"][0]
    attributes = SunRiserWeatherChannelSensor(coordinator, 1).extra_state_attributes
    assert attributes["clouds_dim"] == channel["clouds_dim"]
    assert attributes["clouds_dim_max"] == channel["clouds_dim_max"]
    coordinator.data = _snapshot(f"1.007/{board}", "normal")
    attributes = SunRiserWeatherChannelSensor(coordinator, 1).extra_state_attributes
    assert "clouds_dim" not in attributes


# ---------------------------------------------------------------------------
# Tick conversion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "clock,tick,seconds",
    [
        ({"tick": 1_000_000, "uptime": 990}, 1_060_000, 60),
        # Without a tick, uptime is the only reference.
        ({"uptime": 1000}, 1_060_000, 60),
        # The event lies just past the 32-bit wrap at 49.7 days.
        ({"tick": 2**32 - 10_000, "uptime": 4_294_957}, 50_000, 60),
        # Uptime keeps counting after the wrap, the ticks do not.
        ({"tick": 100_000, "uptime": 4_295_067}, 160_000, 60),
        ({"uptime": 4_295_067}, 159_704, 60),
        # An event that was due before the read stays in the past.
        ({"tick": 100_000, "uptime": 100}, 70_000, -30),
    ],
)
def test_ticks_are_relative_to_the_state_read(
    coordinator: SunRiserCoordinator,
    clock: dict[str, int],
    tick: int,
    seconds: int,
) -> None:
    read_at = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    coordinator.data = {
        **clock,
        "_state_received_at": read_at,
        "weather": [{"weather_program_id": 1, "rain_next_tick": tick}],
    }
    attributes = SunRiserWeatherChannelSensor(coordinator, 1).extra_state_attributes
    assert (
        attributes["rain_next_at"] == (read_at + timedelta(seconds=seconds)).isoformat()
    )


# ---------------------------------------------------------------------------
# Validation of new and newly interpreted fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "decode,value",
    [
        (decode_state, {"timewarp_at": 1440}),
        (decode_state, {"timewarp_at": -1}),
        (decode_state, {"timewarp_at": 10.5}),
        (decode_state, {"timewarp_at": True}),
        (decode_state, {"timewarp_at": "12:00"}),
        (decode_firmware, []),
    ],
)
def test_malformed_fields_are_rejected(
    decode: Callable[[bytes], Any], value: Any
) -> None:
    with pytest.raises(InvalidResponse):
        decode(msgpack.packb(value))


@pytest.mark.parametrize(
    "decode,value",
    [
        (decode_state, {"timewarp_at_left": "600"}),
        (decode_state, {"firmware_new": "false"}),
        (decode_state, {"firmware_new": 2}),
        (decode_state, {"thunder": "off"}),
        (decode_state, {"tick": "1"}),
        (decode_config, {"updateled": "true"}),
        (decode_config, {"ignoreupgrade": 2}),
        (decode_config, {f"sensors#sensor#{ROM}#statusled": "on"}),
    ],
)
def test_malformed_optional_field_is_discarded_alone(
    decode: Callable[[bytes], Any], value: dict[str, Any]
) -> None:
    good: dict[str, Any] = {"hostname": "tank"}
    assert decode(msgpack.packb({**good, **value})) == good


@pytest.mark.parametrize(
    "value",
    [
        {"clouds_dim": 101},
        {"clouds_dim_max": -1},
        {"clouds_dim": "5"},
        {"rainfront_start": "0"},
        {"thunder_state": "0"},
    ],
)
def test_malformed_weather_effect_is_discarded_alone(value: dict[str, Any]) -> None:
    good = {"weather_program_id": 1, "moon_state": True}
    assert decode_weather(msgpack.packb([{**good, **value}])) == [good]


def test_unset_fields_are_accepted() -> None:
    state = {"timewarp_at": None, "timewarp_at_left": None, "firmware_new": None}
    assert decode_state(msgpack.packb(state)) == state
    weather = [{"clouds_dim": None, "clouds_dim_max": None, "rainfront_start": None}]
    assert decode_weather(msgpack.packb(weather)) == weather
    config = {"updateled": None, "ignoreupgrade": None}
    assert decode_config(msgpack.packb(config)) == config


@pytest.mark.parametrize(
    "name,expected",
    [
        ("1.006/SR10", None),
        ("1.007/SR10", None),
        ("1.008/SR8", None),
        ("1.008/SR10", "02:53:52:a0:01:00"),
    ],
)
def test_wifi_mac_in_captured_firmware_information(
    name: str, expected: str | None
) -> None:
    body = msgpack.packb(CAPTURED[name]["firmware_info"])
    assert decode_wifi_mac(decode_firmware(body)) == expected


@pytest.mark.parametrize(
    "mac",
    ["02:53:52:a0:01:00", [1, 2, 3, 4, 5], [1, 2, 3, 4, 5, 256], [1, 2, 3, 4, 5, True]],
)
def test_invalid_wifi_mac(mac: Any) -> None:
    with pytest.raises(InvalidResponse):
        decode_wifi_mac({"wifi_mac": mac})


# ---------------------------------------------------------------------------
# Entities per release and board
# ---------------------------------------------------------------------------

NEW_BOTH_BOARDS = {
    ("binary_sensor", "lighting_preview"),
    ("binary_sensor", "firmware_update_available"),
    ("sensor", "lighting_preview_ends_at"),
}
NEW_SR10 = {
    ("sensor", "wifi_mac"),
    ("switch", "firmware_update_led"),
    ("switch", f"sensor_{ROM}_warning_led"),
    ("switch", "sensor_ef004d5152530128_warning_led"),
}
DISABLED_BY_DEFAULT = NEW_SR10 | {("sensor", "lighting_preview_ends_at")}


@pytest.mark.parametrize("name", CAPTURED)
async def test_entities_match_release_and_board(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, name: str
) -> None:
    version, board = name.split("/")
    with controller_http() as http:
        await _load(hass, http, mock_config_entry, name)
        expected: set[tuple[str, str]] = set()
        if version == "1.008":
            expected = NEW_BOTH_BOARDS | (NEW_SR10 if board == "SR10" else set())
        present = {key for key in NEW_BOTH_BOARDS | NEW_SR10 if _entity_id(hass, *key)}
        assert present == expected
        # Available since 1.006 because the assigned program has thunderstorms.
        assert _state(hass, "switch", "thunderstorm").state == "off"
        registry = entity_registry.async_get(hass)
        for platform, suffix in expected:
            entity = registry.async_get(
                require_value(_entity_id(hass, platform, suffix))
            )
            assert require_value(entity).disabled is (
                (platform, suffix) in DISABLED_BY_DEFAULT
            )
        # Each captured program has a moon timer. Check its meaning only once.
        assert len(http.requests[("GET", _url("state"))]) == 1
        assert len(http.requests[("GET", _url("weather"))]) == 1
        await _poll(hass, http, mock_config_entry.runtime_data, name, "normal")
        assert len(http.requests[("GET", _url("firmware.mp"))]) == 1
        attrs = _state(hass, "sensor", "weather_1").attributes
        assert "moon_next_change_at" in attrs
        assert "moon_next_check_at" not in attrs


@pytest.mark.parametrize("name", CAPTURED)
async def test_config_request_asks_only_for_known_keys(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, name: str
) -> None:
    version = name.split("/")[0]
    with controller_http() as http:
        await _load(hass, http, mock_config_entry, name)
        keys = msgpack.unpackb(http.requests[("POST", _url(""))][-1].data)
    assert ("ignoreupgrade" in keys) is (version == "1.008")
    has_led_options = name == "1.008/SR10"
    assert ("updateled" in keys) is has_led_options
    assert (f"sensors#sensor#{ROM}#statusled" in keys) is has_led_options


async def test_entities_appear_after_a_firmware_upgrade_without_reload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    _enable(hass, mock_config_entry, "switch", "firmware_update_led")
    _enable(hass, mock_config_entry, "sensor", "lighting_preview_ends_at")
    dependent = (
        ("binary_sensor", "firmware_update_available"),
        ("switch", "firmware_update_led"),
    )
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry, "1.007/SR10")
        existing = {
            entity.unique_id: entity.entity_id
            for entity in entity_registry.async_entries_for_config_entry(
                entity_registry.async_get(hass), mock_config_entry.entry_id
            )
        }
        assert _entity_id(hass, "binary_sensor", "lighting_preview") is None
        # The restart shows in the uptime. The new settings are read in the poll
        # that finds the new release.
        snapshot = CAPTURED["1.008/SR10"]["normal"]
        state = {**snapshot["state"], "uptime": 5}
        _reply(http, state, snapshot["weather"], _config("1.008"))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert _state(hass, "binary_sensor", "lighting_preview").state == "off"
        for platform, suffix in dependent:
            assert _state(hass, platform, suffix).state == "off"
        # A second poll adds nothing twice.
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        after = {
            entity.unique_id: entity.entity_id
            for entity in entity_registry.async_entries_for_config_entry(
                entity_registry.async_get(hass), mock_config_entry.entry_id
            )
        }
        assert existing.items() <= after.items()
        # And a return to 1.007 leaves them unavailable instead of claiming "off".
        await _poll(hass, http, coordinator, "1.007/SR10", "normal")
        for platform, suffix in NEW_BOTH_BOARDS:
            assert _state(hass, platform, suffix).state == STATE_UNAVAILABLE


# ---------------------------------------------------------------------------
# Lighting preview
# ---------------------------------------------------------------------------


async def test_preview_is_not_reported_as_time_lapse(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    # Also what an installation of beta 1 has: enabled before the default changed.
    _enable(hass, mock_config_entry, "sensor", "lighting_preview_ends_at")
    with controller_http() as http:
        coordinator = await _load(
            hass, http, mock_config_entry, mode="lighting_preview"
        )
        preview = _state(hass, "binary_sensor", "lighting_preview")
        assert preview.state == "on"
        assert preview.attributes["preview_time"] == "18:30"
        assert _state(hass, "switch", "timelapse").state == "off"
        assert _state(hass, "sensor", "operating_mode").state == "lighting_preview"
        state = CAPTURED["1.008/SR10"]["lighting_preview"]["state"]
        ends_at = datetime.fromisoformat(
            _state(hass, "sensor", "lighting_preview_ends_at").state
        )
        read_at = require_value(coordinator.data)["_state_received_at"]
        assert abs((ends_at - read_at).total_seconds() - state["timewarp_at_left"]) <= 1

        await _poll(hass, http, coordinator, "1.008/SR10", "time_lapse")
        preview = _state(hass, "binary_sensor", "lighting_preview")
        assert preview.state == "off"
        assert preview.attributes["preview_time"] is None
        assert _state(hass, "switch", "timelapse").state == "on"
        assert _state(hass, "sensor", "lighting_preview_ends_at").state == STATE_UNKNOWN

        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert _state(hass, "sensor", "operating_mode").state == "normal"


def test_midnight_preview_is_a_preview(coordinator: SunRiserCoordinator) -> None:
    coordinator.data = {"service_mode": 0, "timewarp": 5, "timewarp_at": 0}
    assert coordinator.preview_minute == 0
    assert coordinator.operating_mode == "lighting_preview"
    assert not coordinator.time_lapse_active
    assert coordinator.preview_ends_at is None  # no countdown reported


def test_maintenance_hides_a_running_preview(coordinator: SunRiserCoordinator) -> None:
    coordinator.data = {
        "service_mode": 1,
        "blackout": False,
        "timewarp": 5,
        "timewarp_at": 600,
    }
    assert coordinator.operating_mode == "maintenance"
    assert coordinator.preview_minute == 600


async def test_failed_poll_does_not_move_the_preview_end(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    with controller_http() as http:
        coordinator = await _load(
            hass, http, mock_config_entry, mode="lighting_preview"
        )
        ends_at = coordinator.preview_ends_at
        await coordinator.async_refresh()  # no reply registered: unreachable
        assert coordinator.preview_ends_at == ends_at


@pytest.mark.parametrize(
    "value,minute",
    [("18:30", 1110), ("18:30:59", 1110), ("00:00", 0), ("23:59:00", 1439)],
)
async def test_start_preview_action(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, value: str, minute: int
) -> None:
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        http.put(f"{BASE}/state", body="OK")
        await hass.services.async_call(
            DOMAIN, "start_lighting_preview", {"time": value}, blocking=True
        )
        sent = msgpack.unpackb(http.requests[("PUT", _url("state"))][0].data)
    assert sent == {"timewarp_at": minute}
    assert type(sent["timewarp_at"]) is int
    as_async_mock(coordinator.async_request_refresh).assert_awaited_once()


@pytest.mark.parametrize(
    "data", [{}, {"time": "24:00"}, {"time": "noon"}, {"time": 1110}]
)
async def test_start_preview_action_rejects_invalid_times(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, data: dict[str, Any]
) -> None:
    with controller_http() as http:
        await _load(hass, http, mock_config_entry)
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "start_lighting_preview", data, blocking=True
            )
        assert ("PUT", _url("state")) not in http.requests


@pytest.mark.parametrize(
    "mode,commands",
    [("lighting_preview", [{"timewarp": 0}]), ("time_lapse", []), ("normal", [])],
)
async def test_cancel_action_ends_only_a_preview(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mode: str,
    commands: list[dict[str, int]],
) -> None:
    """The decision uses a fresh read; the last poll may show another mode."""
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        http.get(
            f"{BASE}/state",
            body=msgpack.packb(CAPTURED["1.008/SR10"][mode]["state"]),
        )
        http.put(f"{BASE}/state", body="OK")
        await hass.services.async_call(
            DOMAIN, "cancel_lighting_preview", {}, blocking=True
        )
        sent = [
            msgpack.unpackb(request.data)
            for request in http.requests[("PUT", _url("state"))]
        ]
    assert sent == commands
    as_async_mock(coordinator.async_request_refresh).assert_awaited_once()


@pytest.mark.parametrize("name", ["1.006/SR8", "1.007/SR10"])
@pytest.mark.parametrize(
    "action,data",
    [("start_lighting_preview", {"time": "12:00"}), ("cancel_lighting_preview", {})],
)
async def test_preview_actions_need_firmware_1008(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    name: str,
    action: str,
    data: dict[str, Any],
) -> None:
    with controller_http() as http:
        await _load(hass, http, mock_config_entry, name)
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(DOMAIN, action, data, blocking=True)
        assert ("PUT", _url("state")) not in http.requests
    assert error.value.translation_key == "lighting_preview_unsupported"


@pytest.mark.parametrize(
    "failure,reason",
    [(TimeoutError(), "TimeoutError"), (aiohttp.ClientError("down"), "down")],
)
@pytest.mark.parametrize(
    "action,method,data",
    [
        ("start_lighting_preview", "async_start_lighting_preview", {"time": "12:00"}),
        ("cancel_lighting_preview", "async_cancel_lighting_preview", {}),
    ],
)
async def test_preview_action_failures_are_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    action: str,
    method: str,
    data: dict[str, Any],
    failure: Exception,
    reason: str,
) -> None:
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry)
        setattr(coordinator, method, AsyncMock(side_effect=failure))
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(DOMAIN, action, data, blocking=True)
    assert error.value.translation_key == "lighting_preview_failed"
    assert error.value.translation_placeholders == {"error": reason}


# ---------------------------------------------------------------------------
# Update check, probes and stale optional fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reported,ignored,expected",
    [
        (False, False, "off"),
        (True, False, "on"),
        (1, None, "on"),
        (None, False, STATE_UNKNOWN),
        # The firmware reports false while its check is switched off.
        (False, True, STATE_UNKNOWN),
    ],
)
async def test_firmware_update_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    reported: Any,
    ignored: bool | None,
    expected: str,
) -> None:
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry, ignoreupgrade=ignored)
        state = {**CAPTURED["1.008/SR10"]["normal"]["state"], "firmware_new": reported}
        _reply(http, state, [], _config("1.008", ignoreupgrade=ignored))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert (
            _state(hass, "binary_sensor", "firmware_update_available").state == expected
        )


async def test_omitted_state_fields_do_not_keep_old_values(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """The firmware omits "sensors" when the last probe is gone (all releases)."""
    with controller_http() as http:
        coordinator = await _load(
            hass, http, mock_config_entry, mode="lighting_preview"
        )
        assert _state(hass, "sensor", f"sensor_{ROM}").state == "26.1"
        state = {
            key: value
            for key, value in CAPTURED["1.008/SR10"]["normal"]["state"].items()
            if key not in ("sensors", "firmware_new", "thunder")
        }
        _reply(http, state, [], _config("1.008"))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert _state(hass, "sensor", f"sensor_{ROM}").state == STATE_UNKNOWN
        assert _state(hass, "binary_sensor", "lighting_preview").state == "off"
        assert (
            _state(hass, "binary_sensor", "firmware_update_available").state
            == STATE_UNKNOWN
        )
        # Outputs are always reported and stay as they are.
        assert require_value(coordinator.data)["pwms"] == state["pwms"]


# ---------------------------------------------------------------------------
# SunRiser 10 options
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "suffix,key",
    [
        ("firmware_update_led", "updateled"),
        (f"sensor_{ROM}_warning_led", f"sensors#sensor#{ROM}#statusled"),
    ],
)
async def test_status_led_switches(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, suffix: str, key: str
) -> None:
    _enable(hass, mock_config_entry, "switch", suffix)
    with controller_http() as http:
        await _load(hass, http, mock_config_entry)
        assert _state(hass, "switch", suffix).state == "off"
        entity_id = _entity_id(hass, "switch", suffix)
        for action, value, state in (
            ("turn_on", True, "on"),
            ("turn_off", False, "off"),
        ):
            http.put(f"{BASE}/", body="OK")
            await hass.services.async_call(
                "switch", action, {"entity_id": entity_id}, blocking=True
            )
            sent = msgpack.unpackb(http.requests[("PUT", _url(""))][-1].data)
            assert sent == {key: value, "save_version": "1.008"}
            assert _state(hass, "switch", suffix).state == state
    names = {
        "firmware_update_led": "Firmware Update LED",
        f"sensor_{ROM}_warning_led": "Tank Warning LED",
    }
    assert _state(hass, "switch", suffix).name.endswith(names[suffix])


async def test_unusable_status_led_option_is_unknown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    _enable(hass, mock_config_entry, "switch", "firmware_update_led")
    with controller_http() as http:
        await _load(hass, http, mock_config_entry, updateled="on")
        assert _state(hass, "switch", "firmware_update_led").state == STATE_UNKNOWN


async def test_wifi_mac_is_read_once_while_enabled(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    _enable(hass, mock_config_entry, "sensor", "wifi_mac")
    known = CAPTURED["1.008/SR10"]["firmware_info"]
    unknown = {key: value for key, value in known.items() if key != "wifi_mac"}
    requests = ("GET", _url("firmware.mp"))
    with controller_http() as http:
        # Moonlight already needs firmware information during setup. The
        # module has not answered yet, so the next polls do not insist.
        http.get(f"{BASE}/firmware.mp", body=msgpack.packb(unknown))
        coordinator = await _load(hass, http, mock_config_entry)
        assert _state(hass, "sensor", "wifi_mac").state == STATE_UNKNOWN
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert len(http.requests[requests]) == 1

        # A failed read is retried later and does not fail the poll.
        for _ in range(8):
            http.get(f"{BASE}/firmware.mp", exception=aiohttp.ClientConnectionError())
        coordinator._firmware_retry_at = None
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert len(http.requests[requests]) == 1 + 8  # with its repeats
        assert coordinator.last_update_success

        coordinator._firmware_retry_at = None
        http.get(f"{BASE}/firmware.mp", body=msgpack.packb(known))
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert _state(hass, "sensor", "wifi_mac").state == "02:53:52:a0:01:00"

        coordinator._firmware_retry_at = None
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert len(http.requests[requests]) == 1 + 8 + 1

    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert diagnostics["wifi_mac"] == "**REDACTED**"
    assert "02:53:52:a0:01:00" not in str(diagnostics)


# ---------------------------------------------------------------------------
# Thunderstorm on demand (firmware 1.006+)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CAPTURED)
async def test_thunderstorm_switch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, name: str
) -> None:
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry, name, "thunderstorm")
        entity_id = _entity_id(hass, "switch", "thunderstorm")
        assert _state(hass, "switch", "thunderstorm").state == "on"
        coordinator.async_request_refresh = AsyncMock()
        for action, value in (("turn_off", 0), ("turn_on", 1)):
            http.put(f"{BASE}/state", body="OK")
            await hass.services.async_call(
                "switch", action, {"entity_id": entity_id}, blocking=True
            )
            sent = msgpack.unpackb(http.requests[("PUT", _url("state"))][-1].data)
            assert sent == {"thunder": value}
            assert type(sent["thunder"]) is int
        # Not a second entity on the next poll; unavailable without a program.
        await _poll(hass, http, coordinator, name, "normal")
        assert _state(hass, "switch", "thunderstorm").state == "off"
        snapshot = CAPTURED[name]["normal"]["state"]
        _reply(http, snapshot, [None], _config(name.split("/")[0]))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert _state(hass, "switch", "thunderstorm").state == STATE_UNAVAILABLE


@pytest.mark.parametrize("mode", ["lighting_preview", "time_lapse"])
async def test_thunderstorm_is_refused_while_the_firmware_would_ignore_it(
    coordinator: SunRiserCoordinator, mode: str
) -> None:
    coordinator.config["factory_version"] = "1.008"
    coordinator.data = _snapshot("1.008/SR10", mode)
    with controller_http() as http:
        with pytest.raises(HomeAssistantError) as error:
            await coordinator.async_set_thunderstorm(True)
        assert error.value.translation_key == "thunderstorm_suspended"
        http.put(f"{BASE}/state", body="OK")
        await coordinator.async_set_thunderstorm(False)
        assert len(http.requests[("PUT", _url("state"))]) == 1


async def test_thunderstorm_switch_needs_a_program_and_firmware(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    with controller_http() as http:
        values = _config("1.005")
        snapshot = CAPTURED["1.006/SR8"]["normal"]
        http.answer_get(f"{BASE}/firmware.mp", CAPTURED["1.006/SR8"]["firmware_info"])
        _reply(http, snapshot["state"], snapshot["weather"], values)
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        assert _entity_id(hass, "switch", "thunderstorm") is None
        coordinator: SunRiserCoordinator = mock_config_entry.runtime_data
        with pytest.raises(HomeAssistantError, match="1.006"):
            await coordinator.async_set_thunderstorm(True)
        # Upgrade, first without a program that has thunderstorms.
        _reply(
            http,
            {**snapshot["state"], "uptime": 5},
            [{"weather_program_id": 1, "clouds_state": 0}],
            _config("1.006"),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert _entity_id(hass, "switch", "thunderstorm") is None
        await _poll(hass, http, coordinator, "1.006/SR8", "normal")
        assert _state(hass, "switch", "thunderstorm").state == "off"


# ---------------------------------------------------------------------------
# Daily logs and action errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["get_log", "get_errors"])
async def test_log_actions(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, name: str
) -> None:
    path = name.removeprefix("get_")

    async def call(**data: Any) -> Any:
        return await hass.services.async_call(
            DOMAIN, name, data, blocking=True, return_response=True
        )

    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry, "1.007/SR8")
        http.get(f"{BASE}/{path}", body="today")
        assert await call() == {"content": "today"}
        # A healthy controller has no error file for today.
        http.get(f"{BASE}/{path}", body="NOT FOUND", status=404)
        assert await call() == {"content": ""}
        http.get(f"{BASE}/{path}/20261220", body="yesterday")
        assert await call(date="2026-12-20") == {"content": "yesterday"}
        http.get(f"{BASE}/{path}", status=500)
        with pytest.raises(HomeAssistantError):
            await call()
        with pytest.raises(vol.Invalid):
            await call(date="yesterday")
        coordinator.config["factory_version"] = "1.006"
        with pytest.raises(HomeAssistantError) as error:
            await call(date=date(2026, 12, 20))
        assert error.value.translation_key == "daily_logs_unsupported"


@pytest.mark.parametrize(
    "action,method,data,response",
    [
        ("backup", "async_get_backup", {}, True),
        ("get_log", "async_get_log", {}, True),
        ("get_errors", "async_get_errors", {}, True),
        (
            "set_dayplanner_schedule",
            "async_set_dayplanner",
            {"pwm": 1, "markers": [{"time": "08:00", "percent": 50}]},
            False,
        ),
        ("get_weekplanner_schedule", "async_get_weekplanner", {"pwm": 1}, True),
        (
            "set_weekplanner_schedule",
            "async_set_weekplanner",
            {"pwm": 1, "schedule": {"monday": 2}},
            False,
        ),
        ("download_factory_backup", "async_get_factory_backup", {}, True),
        ("download_firmware", "async_get_firmware", {}, True),
        ("download_bootload", "async_get_bootload", {}, True),
        ("factory_reset", "async_factory_reset", {"confirm": True}, False),
    ],
)
async def test_action_timeouts_are_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    action: str,
    method: str,
    data: dict[str, Any],
    response: bool,
) -> None:
    """aiohttp's total timeout raises TimeoutError, not a ClientError."""
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry)
        setattr(coordinator, method, AsyncMock(side_effect=TimeoutError()))
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(
                DOMAIN, action, data, blocking=True, return_response=response
            )
    assert error.value.translation_placeholders == {"error": "TimeoutError"}


async def test_restore_timeout_is_reported(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, tmp_path: Path
) -> None:
    backup = tmp_path / "backup.msgpack"
    backup.write_bytes(b"\x80")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry)
        coordinator.async_restore = AsyncMock(side_effect=TimeoutError())
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(
                DOMAIN, "restore", {"file_path": str(backup)}, blocking=True
            )
    assert error.value.translation_key == "restore_failed"


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


async def test_new_entities_share_the_existing_device(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    with controller_http() as http:
        await _load(hass, http, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    devices = device_registry.async_entries_for_config_entry(
        device_registry.async_get(hass), mock_config_entry.entry_id
    )
    assert len(devices) == 1


def test_translations_cover_every_new_entity_and_error(
    coordinator: SunRiserCoordinator,
) -> None:
    root = Path(__file__).parent.parent / "custom_components" / "sunriser"
    strings = json.loads((root / "strings.json").read_text())
    assert strings == json.loads((root / "translations" / "en.json").read_text())
    entity = strings["entity"]
    assert {"lighting_preview", "firmware_update_available"} <= set(
        entity["binary_sensor"]
    )
    assert {"lighting_preview_ends_at", "wifi_mac"} <= set(entity["sensor"])
    assert "lighting_preview" in entity["sensor"]["operating_mode"]["state"]
    icons = json.loads((root / "icons.json").read_text())["entity"]
    options = set(require_value(SunRiserWeatherChannelSensor(coordinator, 1).options))
    assert set(entity["sensor"]["weather_channel"]["state"]) == options
    assert set(icons["sensor"]["weather_channel"]["state"]) == options
    assert set(icons["switch"]["blackout"]["state"]) == {"on", "off"}
    assert {
        "thunderstorm",
        "firmware_update_led",
        "temperature_warning_led",
    } <= set(entity["switch"])
    assert {
        "lighting_preview_unsupported",
        "lighting_preview_failed",
        "thunderstorm_suspended",
        "daily_logs_unsupported",
    } <= set(strings["exceptions"])


# ---------------------------------------------------------------------------
# The Rust build of 1.008
# ---------------------------------------------------------------------------

AGENT = "SunRiser{board}/{version} (https://github.com/LEDaquaristik/sunriser)"


def _device(hass: HomeAssistant, entry: MockConfigEntry) -> device_registry.DeviceEntry:
    (device,) = device_registry.async_entries_for_config_entry(
        device_registry.async_get(hass), entry.entry_id
    )
    return device


@pytest.mark.parametrize(
    "server,expected",
    [
        (AGENT.format(board=10, version="1.008-rust"), "1.008-rust"),
        (AGENT.format(board=8, version="1.008-rust"), "1.008-rust"),
        (AGENT.format(board=10, version="1.008"), "1.008"),
        (AGENT.format(board=8, version="1.006"), "1.006"),
        ("SunRiser10/1.008-rust", "1.008-rust"),
        (None, None),
        ("", None),
        ("nginx/1.25.3", None),
        ("SunRiser10/rust (x)", None),
        ("Proxy SunRiser10/1.008-rust", None),
        ("SunRiser10/1.008-" + "x" * 25, None),
    ],
)
def test_version_from_the_server_header(
    server: str | None, expected: str | None
) -> None:
    assert _server_version(server) == expected


@pytest.mark.parametrize("board", ["SR8", "SR10"])
async def test_rust_build_is_named_and_has_every_feature(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, board: str
) -> None:
    server = AGENT.format(board=board[2:], version="1.008-rust")
    with controller_http() as http:
        coordinator = await _load(
            hass, http, mock_config_entry, f"1.008/{board}", server=server
        )
        assert coordinator.firmware_version == "1.008-rust"
        assert _state(hass, "sensor", "firmware").state == "1.008-rust"
        assert _device(hass, mock_config_entry).sw_version == "1.008-rust"
        # The same entities as the C build of 1.008.
        expected: set[tuple[str, str]] = NEW_BOTH_BOARDS | (
            NEW_SR10 if board == "SR10" else set()
        )
        assert {k for k in NEW_BOTH_BOARDS | NEW_SR10 if _entity_id(hass, *k)} == (
            expected
        )
        assert _state(hass, "binary_sensor", "lighting_preview").state == "off"
        assert _state(hass, "switch", "thunderstorm").state == "off"
        # Writes still carry the release as save_version.
        http.put(f"{BASE}/", body="OK")
        await coordinator.async_set_config({"pwm#1#fixed": 5})
        sent = msgpack.unpackb(http.requests[("PUT", _url(""))][-1].data)
        assert sent["save_version"] == "1.008"
        diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
        assert diagnostics["reported_version"] == "1.008-rust"


async def test_switching_between_the_c_and_rust_builds(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    c_build = AGENT.format(board=10, version="1.008")
    rust_build = AGENT.format(board=10, version="1.008-rust")

    def shown() -> tuple[str, str | None]:
        device = _device(hass, mock_config_entry)
        return _state(hass, "sensor", "firmware").state, device.sw_version

    with controller_http() as http:
        coordinator = await _load(hass, http, mock_config_entry, server=c_build)
        assert shown() == ("1.008", "1.008")
        await _poll(hass, http, coordinator, "1.008/SR10", "normal", rust_build)
        assert shown() == ("1.008-rust", "1.008-rust")
        # Without a usable header the configuration's version is shown.
        await _poll(hass, http, coordinator, "1.008/SR10", "normal")
        assert shown() == ("1.008", "1.008")
        await _poll(hass, http, coordinator, "1.008/SR10", "normal", rust_build)
        # A failed state read keeps the last name.
        http.get(f"{BASE}/state", exception=aiohttp.ClientConnectionError())
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.firmware_version == "1.008-rust"


# ---------------------------------------------------------------------------
# Firmware 1.006 drops some connections
# ---------------------------------------------------------------------------


@pytest.fixture
async def direct_coordinator(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> AsyncIterator[SunRiserCoordinator]:
    """Exercise the real coordinator methods without loading a config entry."""
    coordinator = SunRiserCoordinator(hass, mock_config_entry)
    yield coordinator
    await coordinator.async_close()


async def test_dropped_configuration_read_is_repeated(
    direct_coordinator: SunRiserCoordinator,
) -> None:
    """Firmware 1.006 drops a new connection while the last one is closing."""
    with controller_http() as http:
        http.post(f"{BASE}/", exception=aiohttp.ServerDisconnectedError())
        http.post(f"{BASE}/", body=msgpack.packb({"name": "Tank"}))
        assert await direct_coordinator.async_get_config(["name"]) == {"name": "Tank"}


async def test_dropped_write_is_not_repeated(
    direct_coordinator: SunRiserCoordinator,
) -> None:
    with controller_http() as http:
        http.put(f"{BASE}/", exception=aiohttp.ServerDisconnectedError())
        http.put(f"{BASE}/", status=200)
        with pytest.raises(aiohttp.ServerDisconnectedError):
            await direct_coordinator.async_set_config({"name": "Tank"})
        assert len(http.requests[("PUT", _url(""))]) == 1


# ---------------------------------------------------------------------------
# First reading of a probe
# ---------------------------------------------------------------------------


NO_PROBE: dict[str, int | None] = {}


@pytest.mark.parametrize(
    ("polls", "expected"),
    [
        # Found by the controller, listed with 0 before its first conversion.
        ([(100, NO_PROBE), (160, {"p": 0}), (220, {"p": 245})], [None, None, 245]),
        # A real zero is only delayed by one poll.
        ([(100, NO_PROBE), (160, {"p": 0}), (220, {"p": 0})], [None, None, 0]),
        # A known probe may reach zero at any time.
        ([(100, {"p": 5}), (160, {"p": 0})], [5, 0]),
        # The controller restarted, so the probe has not been measured again yet.
        ([(100, {"p": 245}), (5, {"p": 0}), (65, {"p": 245})], [245, None, 245]),
        # A probe that the controller lists without any reading stays unknown.
        ([(100, {"p": None})], [None]),
    ],
)
async def test_zero_before_the_first_conversion_is_not_a_temperature(
    direct_coordinator: SunRiserCoordinator,
    polls: list[tuple[int, dict[str, int | None]]],
    expected: list[int | None],
) -> None:
    config = _config(
        "1.008",
        **{f"sensors#sensor#p#{key}": None for key in ("name", "unit", "unitcomma")},
    )
    readings: list[float | None] = []
    for uptime, probes in polls:
        state: dict[str, Any] = {
            "uptime": uptime,
            "service_mode": 0,
            "pwms": {"1": 0},
            "sensors": {
                rom: None if raw is None else [1, raw] for rom, raw in probes.items()
            },
        }
        with controller_http() as http:
            _reply(http, state, [], config)
            await direct_coordinator.async_refresh()
        assert direct_coordinator.last_update_success
        readings.append(direct_coordinator.sensor_value("p"))
    assert readings == expected
