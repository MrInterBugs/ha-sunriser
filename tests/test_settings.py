# SPDX-License-Identifier: GPL-3.0-or-later
"""When settings are read again, and what is read then.

State and weather are read with every poll. Everything here is about the third
and most expensive request, which reads the configuration.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import aiohttp
import msgpack
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.sunriser import settings
from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator
from custom_components.sunriser.maintenance import SunRiserMaintenanceConfigSwitch
from custom_components.sunriser.number import SunRiserPWMFixedNumber
from custom_components.sunriser.select import SunRiserPWMManagerSelect
from tests.http_mock import ControllerHttp, controller_http
from tests.typing import require_value

BASE = "http://192.168.0.99:80"
PROBE = "b6004d5152530228"


def _controller_config(version: str = "1.008") -> dict[str, Any]:
    """Ten channels, three in use: a day plan, a pump and a weekly plan."""
    return {
        "name": "Tank",
        "model": "SunRiser 10",
        "factory_version": version,
        "tz": "Europe/Berlin",
        "pwm#1#color": "4500k",
        "pwm#1#name": "Main",
        "pwm#1#manager": 1,
        "dayplanner#marker#1": [480, 0, 720, 80],
        "pwm#2#color": "pump",
        "pwm#2#onoff": True,
        "pwm#4#color": "6500k",
        "pwm#4#manager": 2,
        "weekplanner#programs#4": [0, 0, 0, 0, 0, 0, 0, 1],
        "programs#web": [{"id": 1, "name": "Daily"}, {"id": 2, "name": "Spare"}],
        "programs#setup#1#marker": [600, 50],
        "programs#setup#2#marker": [600, 70],
        f"sensors#sensor#{PROBE}#unit": 1,
        f"sensors#sensor#{PROBE}#unitcomma": 1,
    }


class Bench:
    """A coordinator with a controller whose clock runs along with the test."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MockConfigEntry,
        http: ControllerHttp,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.http = http
        self.freezer = freezer
        self.config = _controller_config()
        self.state: dict[str, Any] = {
            "sunriser": "10",
            "uptime": 5000,
            "service_mode": 0,
            "pwms": {str(channel): 0 for channel in range(1, 11)},
            "sensors": {PROBE: [1, 251]},
        }
        self.weather: list[Any] = [None] * 10
        self._seen = 0
        http.answer_config(self.config)
        http.answer_get(f"{BASE}/state", self.state)
        http.answer_get(f"{BASE}/weather", self.weather)

    @property
    def coordinator(self) -> SunRiserCoordinator:
        coordinator = self.entry.runtime_data
        assert isinstance(coordinator, SunRiserCoordinator)
        return coordinator

    async def start(self) -> None:
        self.entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()
        self.new_reads()

    def wait(self, seconds: float) -> None:
        self.freezer.tick(seconds)
        self.state["uptime"] += seconds

    async def poll(self, after: float = 60) -> list[list[str]]:
        """Poll some time later; returns the keys of each settings request."""
        self.wait(after)
        await self.coordinator.async_refresh()
        await self.hass.async_block_till_done()
        return self.new_reads()

    def new_reads(self) -> list[list[str]]:
        reads = self.http.config_reads[self._seen :]
        self._seen += len(reads)
        return reads

    def entity(self, platform: str, suffix: str) -> str | None:
        return entity_registry.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.entry.entry_id}_{suffix}"
        )

    async def call(self, platform: str, action: str, suffix: str, **data: Any) -> None:
        entity_id = require_value(self.entity(platform, suffix))
        await self.hass.services.async_call(
            platform, action, {"entity_id": entity_id, **data}, blocking=True
        )

    def commands(self) -> list[dict[str, Any]]:
        sent = self.http.requests[("PUT", URL(f"{BASE}/state"))]
        return [msgpack.unpackb(request.data, raw=False) for request in sent]


@pytest.fixture
async def bench(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> AsyncIterator[Bench]:
    freezer.move_to("2026-12-23 12:00:00+00:00")
    with controller_http() as http:
        bench = Bench(hass, mock_config_entry, http, freezer)
        await bench.start()
        yield bench
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


def _is_everything(reads: list[list[str]]) -> bool:
    """One request with the settings of every entity."""
    if len(reads) != 1:
        return False
    return {"name", "oldfade", "pwm#1#name", "pwm#3#color", "weather#web"} <= set(
        reads[0]
    )


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------


async def test_state_with_every_poll_and_settings_every_five_minutes(
    bench: Bench,
) -> None:
    before = bench.http.count("GET")
    polls = [_is_everything(await bench.poll()) for _ in range(15)]
    assert polls == [number % 5 == 0 for number in range(1, 16)]
    assert bench.http.count("GET") - before == 15 * 2  # state and weather


@pytest.mark.parametrize(
    "scan_interval,polls",
    [(5, 60), (45, 6), (60, 5), (120, 2), (200, 1), (300, 1), (3600, 1)],
)
async def test_settings_never_get_much_older_than_five_minutes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    scan_interval: int,
    polls: int,
) -> None:
    """A poll timer may fire almost a second early and must not skip a turn."""
    with controller_http() as http:
        mock_config_entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            mock_config_entry, options={"scan_interval": scan_interval}
        )
        coordinator = SunRiserCoordinator(hass, mock_config_entry)
        http.answer_config(_controller_config())
        http.answer_get(f"{BASE}/state", {"pwms": {"1": 0}})
        http.answer_get(f"{BASE}/weather", [])
        await coordinator.async_refresh()
        for _ in range(2):
            read = len(http.config_reads)
            freezer.tick(-0.9)
            for _ in range(polls - 1):
                freezer.tick(scan_interval)
                await coordinator.async_refresh()
            assert len(http.config_reads) == read
            freezer.tick(scan_interval)
            await coordinator.async_refresh()
            assert len(http.config_reads) == read + 1
        await coordinator.async_close()


async def test_unused_channels_are_only_asked_for_their_color(bench: Bench) -> None:
    bench.wait(240)
    [keys] = await bench.poll()
    assert [key for key in keys if key.startswith("pwm#3#")] == ["pwm#3#color"]
    assert "dayplanner#marker#3" not in keys
    assert {"pwm#4#manager", "pwm#4#service", "dayplanner#marker#4"} <= set(keys)


async def test_first_poll_does_not_repeat_the_identity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    with controller_http() as http:
        bench = Bench(hass, mock_config_entry, http, freezer)
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        identity, rest = bench.new_reads()
        assert identity == list(settings.BASE_KEYS)
        assert not set(identity) & set(rest)
        await hass.config_entries.async_unload(mock_config_entry.entry_id)


# ---------------------------------------------------------------------------
# What brings a read forward
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "difference,reads_everything",
    [(-5000, True), (-16, True), (-14, False), (14, False), (16, True), (3600, True)],
)
async def test_a_restart_shows_in_the_uptime(
    bench: Bench, difference: int, reads_everything: bool
) -> None:
    """Restarted controller, small clock differences, and a suspended host."""
    bench.state["uptime"] += difference
    reads = await bench.poll()
    assert _is_everything(reads) if reads_everything else reads == []
    assert await bench.poll() == []


async def test_missing_uptime_is_not_a_restart(bench: Bench) -> None:
    uptime = bench.state.pop("uptime")
    bench.freezer.tick(60)
    await bench.coordinator.async_refresh()
    bench.state["uptime"] = uptime
    assert await bench.poll() == []


async def test_other_firmware_version_reads_everything(bench: Bench) -> None:
    for server, everything in [
        ("SunRiser10/1.008 (x)", False),  # First header; nothing to compare with.
        ("SunRiser10/1.008 (x)", False),
        ("SunRiser10/1.008-rust (x)", True),
        ("SunRiser10/1.008-rust (x)", False),
    ]:
        bench.http.get(
            f"{BASE}/state",
            body=msgpack.packb({**bench.state, "uptime": bench.state["uptime"] + 60}),
            headers={"Server": server},
        )
        assert _is_everything(await bench.poll()) is everything


@pytest.mark.parametrize("failures,everything", [(2, False), (3, True)])
async def test_recovery_from_an_outage_reads_everything(
    bench: Bench, failures: int, everything: bool
) -> None:
    for _ in range(failures):
        bench.http.get(f"{BASE}/state", exception=TimeoutError())
        assert await bench.poll(20) == []
    assert _is_everything(await bench.poll(20)) is everything
    assert bench.coordinator.last_update_success


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("action", ["restore", "factory_reset"])
async def test_replaced_configuration_is_read_with_the_next_poll(
    bench: Bench, action: str, status: int
) -> None:
    """Firmware 1.006 does not restart after either, and a failure may be partial."""
    bench.http.put(f"{BASE}/restore", status=status)
    bench.http.delete(f"{BASE}/", status=status)
    replace = (
        bench.coordinator.async_restore(b"backup")
        if action == "restore"
        else bench.coordinator.async_factory_reset()
    )
    if status == 500:
        with pytest.raises(aiohttp.ClientResponseError):
            await replace
    else:
        await replace
    assert _is_everything(await bench.poll())


async def test_updating_an_entity_reads_everything(bench: Bench) -> None:
    """homeassistant.update_entity asks for current values, whatever their age."""
    bench.config["name"] = "Renamed"
    bench.wait(30)
    await bench.coordinator.async_request_refresh()
    await bench.hass.async_block_till_done()
    assert _is_everything(bench.new_reads())
    assert bench.coordinator.config["name"] == "Renamed"


async def test_new_probe_is_read_by_itself(bench: Bench) -> None:
    bench.state["sensors"]["ef01"] = [1, 200]
    bench.config["sensors#sensor#ef01#name"] = "Sump"
    [keys] = await bench.poll()
    assert keys == [
        f"sensors#sensor#ef01#{key}" for key in ("name", "unit", "unitcomma")
    ] + ["sensors#sensor#ef01#statusled"]
    assert bench.entity("sensor", "sensor_ef01") is not None
    assert await bench.poll() == []


async def test_new_weather_program_is_read_by_itself(bench: Bench) -> None:
    bench.config.update(
        {
            "pwm#1#weather": 3,
            "weather#web": [{"id": 3, "name": "Storm"}],
            "weather#setup#3#name": "Storm",
        }
    )
    bench.weather[0] = {"weather_program_id": 3}
    [keys] = await bench.poll()
    assert sorted(keys) == ["pwm#1#weather", "weather#setup#3#name", "weather#web"]
    assert bench.coordinator.weather_program_name(3) == "Storm"
    assert await bench.poll() == []
    # The weather itself changing is no reason to read anything.
    bench.weather[0] = {"weather_program_id": 3, "clouds_state": 2}
    assert await bench.poll() == []


# ---------------------------------------------------------------------------
# Answers that bring up more settings, and failures
# ---------------------------------------------------------------------------


async def test_channel_put_into_use_appears_with_its_type(bench: Bench) -> None:
    """The color comes first; a light must not appear for a new on/off channel."""
    bench.config.update({"pwm#3#color": "co", "pwm#3#onoff": True})
    bench.wait(240)
    first, second = await bench.poll()
    assert "pwm#3#color" in first and "pwm#3#onoff" not in first
    assert second == [
        key for key in settings.channel_keys(bench.config, 3) if key != "pwm#3#color"
    ]
    assert bench.entity("switch", "pwm_3") is not None
    assert bench.entity("light", "pwm_3") is None

    # Taken out of use and reused as something else: nothing old is trusted.
    bench.config["pwm#3#color"] = ""
    bench.wait(240)
    await bench.poll()
    assert bench.entity("switch", "pwm_3") is None
    bench.config.update({"pwm#3#color": "4500k", "pwm#3#onoff": False})
    bench.wait(240)
    await bench.poll()
    assert bench.entity("switch", "pwm_3") is None
    assert bench.entity("light", "pwm_3") is not None


async def test_firmware_upgrade_reads_its_settings_in_the_same_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    with controller_http() as http:
        bench = Bench(hass, mock_config_entry, http, freezer)
        bench.config["factory_version"] = "1.005"
        await bench.start()
        assert "weather#web" not in bench.coordinator.config
        bench.config["factory_version"] = "1.008"
        bench.state["uptime"] = 0
        first, second = await bench.poll()
        assert "weather#web" not in first
        assert {"weather#web", "ignoreupgrade", "updateled", "pwm#1#nomaint"} <= set(
            second
        )
        assert bench.coordinator.supports_lighting_preview
        await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_nothing_is_published_until_everything_arrived(bench: Bench) -> None:
    before = dict(bench.coordinator.config)
    bench.config.update({"name": "New", "pwm#3#color": "co", "pwm#3#onoff": True})
    answer = {key: bench.config.get(key) for key in ("name", "pwm#3#color")}
    bench.http.post(f"{BASE}/", body=msgpack.packb(answer))
    bench.http.post(f"{BASE}/", exception=TimeoutError())
    bench.wait(240)
    assert len(await bench.poll()) == 2
    assert bench.coordinator.config == before
    assert bench.coordinator.last_update_success
    assert bench.entity("light", "pwm_3") is bench.entity("switch", "pwm_3") is None
    # Still due, so the next poll reads all of it again.
    assert len(await bench.poll()) == 2
    assert bench.coordinator.config["name"] == "New"
    assert bench.entity("switch", "pwm_3") is not None


async def test_missing_channel_count_keeps_the_last_known_one(bench: Bench) -> None:
    """The controllers seen so far do not store pwm_count; /state has 10 channels."""
    assert "pwm_count" not in bench.config
    assert bench.coordinator.pwm_count == 10
    await bench.coordinator.async_get_planning()
    bench.new_reads()
    bench.wait(240)
    assert _is_everything(await bench.poll())
    assert bench.coordinator.pwm_count == 10


async def test_change_during_a_read_makes_it_count_as_unread(bench: Bench) -> None:
    """Values from before a factory reset must not pass for fresh ones."""
    coordinator = bench.coordinator
    read = coordinator.async_get_config

    async def reset_meanwhile(keys: list[str]) -> dict[str, Any]:
        answer = await read(keys)
        bench.http.delete(f"{BASE}/")
        await coordinator.async_factory_reset()
        return answer

    coordinator.async_get_config = reset_meanwhile
    bench.wait(240)
    assert _is_everything(await bench.poll())
    coordinator.async_get_config = read
    assert _is_everything(await bench.poll())
    assert await bench.poll() == []


# ---------------------------------------------------------------------------
# Writes and commands
# ---------------------------------------------------------------------------


async def test_write_shows_at_once_and_is_read_back_with_the_next_poll(
    bench: Bench,
) -> None:
    coordinator = bench.coordinator
    await coordinator.async_set_config({"pwm#1#manager": 3})
    assert coordinator.pwm_manager(1) == 3
    assert bench.new_reads() == []
    [keys] = await bench.poll()
    assert sorted(keys) == ["pwm#1#manager", "save_version"]
    assert await bench.poll() == []


@pytest.mark.parametrize(
    "error", [TimeoutError(), aiohttp.ServerDisconnectedError(), None]
)
async def test_failed_write_is_checked_and_not_repeated(
    bench: Bench, error: Exception | None
) -> None:
    """After a lost answer only the controller knows what it stored."""
    coordinator = bench.coordinator
    bench.http.put(f"{BASE}/", exception=error, status=500)
    with pytest.raises((aiohttp.ClientError, TimeoutError)):
        await coordinator.async_set_config({"pwm#1#manager": 3})
    assert bench.http.count("PUT") == 1
    assert coordinator.pwm_manager(1) == 1
    bench.config["pwm#1#manager"] = 3  # It had been stored after all.
    [keys] = await bench.poll()
    assert "pwm#1#manager" in keys
    assert coordinator.pwm_manager(1) == 3


async def test_commands_do_not_read_all_settings(bench: Bench) -> None:
    """The refresh after a command shows the new state, not the configuration."""
    await bench.call("light", "turn_on", "pwm_1", brightness=128)
    await bench.call("switch", "turn_on", "maintenance")
    await bench.call("switch", "turn_on", "timelapse")
    await bench.call("switch", "turn_on", "blackout")
    await bench.hass.async_block_till_done()
    assert len(bench.commands()) == 4
    assert bench.new_reads() == []


async def test_command_checks_settings_older_than_a_minute(bench: Bench) -> None:
    """The original dimming curve needs another value for the same brightness."""
    await bench.call("light", "turn_on", "pwm_1", brightness=128)
    assert bench.new_reads() == []
    await bench.poll(70)
    bench.config["oldfade"] = True
    await bench.call("light", "turn_on", "pwm_1", brightness=128)
    assert bench.new_reads() == [
        ["pwm#1#color", "pwm#1#onoff", "pwm#1#manager", "oldfade"]
    ]
    assert bench.commands() == [{"pwms": {"1": 38}}, {"pwms": {"1": 31}}]
    await bench.call("light", "turn_off", "pwm_1")
    assert bench.new_reads() == []


@pytest.mark.parametrize(
    "change",
    [
        {"pwm#1#color": ""},
        {"pwm#1#onoff": True},
        {"pwm#1#color": "co", "pwm#1#onoff": True},
    ],
)
@pytest.mark.parametrize("action", ["turn_on", "turn_off"])
async def test_command_is_refused_when_the_channel_has_another_use(
    bench: Bench, change: dict[str, Any], action: str
) -> None:
    """A dimming command would fully open a valve that replaced the lamp."""
    bench.config.update(change)
    await bench.poll(70)
    with pytest.raises(HomeAssistantError) as raised:
        await bench.call("light", action, "pwm_1")
    assert raised.value.translation_key == "channel_changed"
    assert bench.commands() == []
    await bench.hass.async_block_till_done()
    assert bench.entity("light", "pwm_1") is None
    is_switch = bool(change.get("pwm#1#onoff"))
    assert (bench.entity("switch", "pwm_1") is not None) is is_switch


async def test_switch_command_is_refused_for_a_new_light(bench: Bench) -> None:
    bench.config.update({"pwm#2#color": "4500k", "pwm#2#onoff": False})
    await bench.poll(70)
    with pytest.raises(HomeAssistantError):
        await bench.call("switch", "turn_on", "pwm_2")
    assert bench.commands() == []


async def test_command_is_sent_when_the_check_gets_no_answer(bench: Bench) -> None:
    """As before, the last known settings are good enough for a command."""
    await bench.poll(70)
    bench.http.post(f"{BASE}/", exception=TimeoutError())
    await bench.call("light", "turn_on", "pwm_1", brightness=128)
    assert bench.commands() == [{"pwms": {"1": 38}}]


async def test_command_is_refused_when_only_part_of_a_change_was_read(
    bench: Bench,
) -> None:
    """The first answer shows a new use, the read of its details fails."""
    await bench.poll(70)
    bench.config.update({"pwm#1#color": "co", "pwm#1#onoff": True})
    first = {key: bench.config.get(key) for key in ("pwm#1#color", "pwm#1#onoff")}
    bench.http.post(f"{BASE}/", body=msgpack.packb(first))
    bench.http.post(f"{BASE}/", exception=TimeoutError())
    with pytest.raises(HomeAssistantError) as raised:
        await bench.call("light", "turn_on", "pwm_1", brightness=128)
    assert raised.value.translation_key == "channel_changed"
    assert bench.commands() == []
    assert not bench.coordinator.pwm_is_onoff(1)
    # The next poll does not wait for the five minutes.
    bench.new_reads()
    assert "pwm#1#color" in (await bench.poll())[0]
    assert bench.entity("switch", "pwm_1") is not None


async def _set_fixed_value(bench: Bench) -> None:
    entity = SunRiserPWMFixedNumber(bench.coordinator, bench.entry, 1)
    await entity.async_set_native_value(300)


async def _set_manager(bench: Bench) -> None:
    entity = SunRiserPWMManagerSelect(bench.coordinator, bench.entry, 1)
    await entity.async_select_option("fixed")


async def _exclude_from_maintenance(bench: Bench) -> None:
    entity = SunRiserMaintenanceConfigSwitch(bench.coordinator, 1, exclusion=True)
    await entity.async_turn_on()


@pytest.mark.parametrize(
    "change", [_set_fixed_value, _set_manager, _exclude_from_maintenance]
)
async def test_setting_is_refused_once_when_the_channel_has_another_use(
    bench: Bench, change: Callable[[Bench], Awaitable[None]]
) -> None:
    """These settings exist for lights and switches, so only the change counts."""
    writes = bench.http.requests[("PUT", URL(f"{BASE}/"))]
    bench.http.put(f"{BASE}/", status=200)
    await bench.poll(70)
    bench.config["pwm#1#onoff"] = True
    with pytest.raises(HomeAssistantError) as raised:
        await change(bench)
    assert raised.value.translation_key == "channel_changed"
    assert writes == []
    await change(bench)
    assert len(writes) == 1


async def test_fixed_value_changed_by_a_command_is_read_again(bench: Bench) -> None:
    """The controller stores a command to a channel in fixed mode."""
    bench.config.update({"pwm#1#manager": 3, "pwm#1#fixed": 100})
    bench.wait(240)
    await bench.poll()
    await bench.coordinator.async_set_pwms({"1": 200, "4": 300})
    bench.config["pwm#1#fixed"] = 200
    assert await bench.poll() == [["pwm#1#fixed"]]
    assert bench.coordinator.config["pwm#1#fixed"] == 200


async def test_legacy_dst_write_checks_the_firmware_first(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Firmware 1.006 changes the time itself; a second change would be wrong."""
    with controller_http() as http:
        bench = Bench(hass, mock_config_entry, http, freezer)
        bench.config["factory_version"] = "1.005"
        await bench.start()
        coordinator = bench.coordinator
        coordinator.dst_auto_track = True
        coordinator._last_known_dst = None
        assert len(await bench.poll(70)) == 1  # factory_version, for the first write
        assert http.count("PUT") == 1
        # Upgraded without a visible restart.
        coordinator._last_known_dst = None
        bench.config["factory_version"] = "1.006"
        await bench.poll(70)
        assert http.count("PUT") == 1
        assert not coordinator.dst_auto_track
        await hass.config_entries.async_unload(mock_config_entry.entry_id)


# ---------------------------------------------------------------------------
# Day planner action and card
# ---------------------------------------------------------------------------


async def test_day_planner_action_reads_old_markers_again(bench: Bench) -> None:
    coordinator = bench.coordinator
    await coordinator.async_get_dayplanner(1)
    assert bench.new_reads() == []
    bench.config["dayplanner#marker#1"] = [60, 5]
    await bench.poll(70)
    assert await coordinator.async_get_dayplanner(1) == [
        {"time": "01:00", "percent": 5}
    ]
    assert bench.new_reads() == [["dayplanner#marker#1", "pwm#1#name", "pwm#1#color"]]
    # An automation that ran without an answer before still runs.
    bench.config["dayplanner#marker#1"] = [120, 5]
    await bench.poll(70)
    bench.http.post(f"{BASE}/", exception=TimeoutError())
    assert await coordinator.async_get_dayplanner(1) == [
        {"time": "01:00", "percent": 5}
    ]


async def test_week_planner_action_always_reads(bench: Bench) -> None:
    bench.config.update({"weekplanner#programs#1": [2] * 8, "pwm#1#name": "New"})
    answer = await bench.hass.services.async_call(
        DOMAIN,
        "get_weekplanner_schedule",
        {"pwm": 1},
        blocking=True,
        return_response=True,
    )
    assert bench.new_reads() == [
        ["weekplanner#programs#1", "pwm#1#name", "pwm#1#color"]
    ]
    assert answer is not None
    assert answer["name"] == "New"
    schedule = answer["schedule"]
    assert isinstance(schedule, dict)
    assert set(schedule.values()) == {2}


async def test_card_reads_only_what_it_shows(bench: Bench) -> None:
    snapshot = await bench.coordinator.async_get_planning()
    assert [channel["pwm"] for channel in snapshot["channels"]] == [1, 2, 4]
    assert snapshot["channels"][2]["program_name"] == "Daily"
    first, second = bench.new_reads()  # The weekly plan names the program to read.
    assert second == ["programs#setup#1#marker", "programs#setup#1#deleted"]
    assert "weekplanner#programs#4" in first and "programs#web" in first
    # The channels were read a moment ago when the integration started.
    assert "pwm#1#name" not in first

    bench.wait(300)
    assert await bench.coordinator.async_get_planning() == snapshot
    [keys] = bench.new_reads()
    assert "dayplanner#marker#1" in keys and "weekplanner#programs#1" not in keys
    assert [key for key in keys if "#3" in key] == ["pwm#3#color"]
    assert not any("setup#2" in key for key in keys)


async def test_card_reads_the_time_offset_without_a_time_zone(bench: Bench) -> None:
    """Older settings carry an offset in minutes instead of a zone name."""
    del bench.config["tz"]
    bench.config.update({"gmtoff": 60, "summertime": 0})
    snapshot = await bench.coordinator.async_get_planning()
    assert snapshot["weekday"] == 3  # Wednesday
    assert {"tz", "gmtoff", "summertime"} <= set(bench.new_reads()[0])


async def test_cards_that_ask_together_share_one_read(bench: Bench) -> None:
    await bench.coordinator.async_get_planning()
    bench.wait(30)
    bench.new_reads()
    snapshots = await asyncio.gather(
        *(bench.coordinator.async_get_planning() for _ in range(4))
    )
    assert all(snapshot == snapshots[0] for snapshot in snapshots)
    assert len(bench.new_reads()) == 1
    bench.wait(9)
    await bench.coordinator.async_get_planning()
    assert bench.new_reads() == []
    bench.wait(1)
    await bench.coordinator.async_get_planning()
    assert len(bench.new_reads()) == 1


async def test_card_shows_an_edit_at_once_and_updates_the_entities(
    bench: Bench,
) -> None:
    await bench.coordinator.async_get_planning()
    bench.wait(30)
    bench.new_reads()
    bench.config.update(
        {
            "weekplanner#programs#4": [0, 0, 0, 0, 0, 0, 0, 2],
            "pwm#3#color": "co",
            "pwm#3#onoff": True,
        }
    )
    snapshot = await bench.coordinator.async_get_planning()
    assert [channel["pwm"] for channel in snapshot["channels"]] == [1, 2, 3, 4]
    assert snapshot["channels"][3]["markers"] == [{"time": "10:00", "percent": 70}]
    _, second = bench.new_reads()
    assert "pwm#3#onoff" in second and "programs#setup#2#marker" in second
    await bench.hass.async_block_till_done()
    assert bench.entity("switch", "pwm_3") is not None
    assert bench.entity("light", "pwm_3") is None


async def test_card_follows_a_channel_to_its_new_mode(bench: Bench) -> None:
    """What each mode needs is read as soon as the mode is known."""
    bench.config.update({"pwm#1#manager": 3, "pwm#1#fixed": 400})
    bench.wait(30)
    snapshot = await bench.coordinator.async_get_planning()
    assert (snapshot["channels"][0]["manager"], snapshot["channels"][0]["fixed"]) == (
        3,
        400,
    )
    assert snapshot["channels"][0]["markers"] == []
    bench.config["pwm#1#fixed"] = 500
    bench.wait(30)
    snapshot = await bench.coordinator.async_get_planning()
    assert snapshot["channels"][0]["fixed"] == 500


async def test_deleted_program_and_malformed_week(bench: Bench) -> None:
    bench.config["programs#setup#1#deleted"] = True
    snapshot = await bench.coordinator.async_get_planning()
    assert snapshot["channels"][2]["markers"] == []
    assert snapshot["channels"][2]["program_name"] is None
    assert snapshot["channels"][2]["program_id"] == 1
    # A week with the wrong length is reported, and does not stick.
    bench.config["weekplanner#programs#4"] = [1, 2]
    bench.wait(30)
    with pytest.raises(ValueError, match="eight"):
        await bench.coordinator.async_get_planning()
    bench.config["weekplanner#programs#4"] = [2] * 8
    bench.wait(30)
    snapshot = await bench.coordinator.async_get_planning()
    assert snapshot["channels"][2]["program_name"] == "Spare"
