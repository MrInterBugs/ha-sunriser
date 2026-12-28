# SPDX-License-Identifier: GPL-3.0-or-later
"""The integration in Home Assistant against running firmware simulators.

Skipped unless SUNRISER_SIMULATORS names simulators that already run on this
machine, as ``<firmware>/<board>=<port>`` separated by commas:

    SUNRISER_SIMULATORS=1.008/SR8=8080,1.008/SR10=8081 \
        .venv/bin/pytest tests/test_simulator.py -v

The tests change the clock, configuration and outputs and restart the simulator. Use
simulators started for this purpose on their own SD card images. Only 127.0.0.1
is contacted; there is no option for another host. A pass is evidence from the
firmware built for the host, not from a physical controller.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
import msgpack
import pytest
import pytest_asyncio
import pytest_socket
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sunriser.const import DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator
from tests.typing import require_value, response_path

LOOPBACK = "127.0.0.1"
TARGETS = [
    (name.strip(), int(port))
    for name, port in (
        item.split("=")
        for item in os.environ.get("SUNRISER_SIMULATORS", "").split(",")
        if item.strip()
    )
]
pytestmark = pytest.mark.skipif(
    not TARGETS, reason="SUNRISER_SIMULATORS is not set; no simulator to test"
)

# One weather program with every effect; storms start only on demand.
CONFIG: dict[str, Any] = {
    "weather#web": '[{"id":1,"name":"Storm"}]',
    "weather#setup#1#name": "Storm",
    **{
        f"weather#setup#1#{key}": value
        for key, value in {
            "rain#activated": True,
            "rain#daychance": 100,
            "rain#minrainshare": 30,
            "rain#rainshare": 30,
            "rain#minrain": 60,
            "rain#randrain": 5,
            "rain#dropdarkness": 5,
            "clouds#activated": True,
            "clouds#daychance": 100,
            "clouds#mincloudshare": 90,
            "clouds#cloudshare": 90,
            "clouds#clouddarkness": 5,
            "clouds#mincloud": 20,
            "clouds#randcloud": 5,
            "thunder#activated": True,
            "thunder#daychance": 1,
            "thunder#daymax": 1,
            "thunder#minstorm": 3,
            "thunder#randstorm": 1,
            "thunder#flash": 10,
            "thunder#minflashpause": 5,
            "moon#activated": True,
            "moon#maximum": 20,
        }.items()
    },
    "pwm#1#name": "Main",
    "pwm#1#color": "4500k",
    "pwm#1#manager": 1,
    "pwm#1#weather": 1,
    "dayplanner#marker#1": [0, 10, 720, 90, 1439, 10],
    "pwm#2#name": "Sky",
    "pwm#2#color": "6500k",
    "pwm#2#manager": 1,
    "pwm#2#weather": 0,
    # Dark at midnight, full at noon, whatever the time of the test.
    "dayplanner#marker#2": [0, 0, 600, 100, 840, 100, 1439, 0],
    "updateled": False,
    "ignoreupgrade": False,
}


@dataclass
class Simulator:
    """A loaded config entry and direct access to its simulator."""

    hass: HomeAssistant
    firmware: tuple[int, ...]
    board: str
    base: str
    entry: MockConfigEntry
    coordinator: SunRiserCoordinator
    moon_checks: bool

    async def poll(self) -> None:
        await self.coordinator.async_refresh()
        await self.hass.async_block_till_done()
        assert self.coordinator.last_update_success

    def entity_id(self, platform: str, suffix: str) -> str | None:
        return entity_registry.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.entry.entry_id}_{suffix}"
        )

    def state(self, platform: str, suffix: str) -> State:
        entity_id = require_value(self.entity_id(platform, suffix))
        return require_value(self.hass.states.get(entity_id))

    async def switch(self, suffix: str, on: bool) -> None:
        await self.hass.services.async_call(
            "switch",
            "turn_on" if on else "turn_off",
            {"entity_id": self.entity_id("switch", suffix)},
            blocking=True,
        )
        await self.poll()

    async def action(self, name: str, response: bool = False, **data: Any) -> Any:
        return await self.hass.services.async_call(
            DOMAIN, name, data, blocking=True, return_response=response
        )

    async def eventually(self, condition: Callable[[], bool], seconds: float) -> None:
        """Poll until the controller's main loop has caught up with a command."""
        for _ in range(int(seconds * 2)):
            await self.poll()
            if condition():
                return
            await asyncio.sleep(0.5)
        raise AssertionError(f"Not reached within {seconds} s")

    async def read_config(self, *keys: str) -> dict[str, Any]:
        return msgpack.unpackb(await _request("POST", f"{self.base}/", list(keys)))


def _session() -> aiohttp.ClientSession:
    """Close each connection, as the integration does; 1.006 has few to spare."""
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True))


async def _request(
    method: str, url: str, body: dict[str, Any] | list[str] | None = None
) -> bytes:
    """One direct request. All of them can be repeated, and 1.006 drops some."""
    for attempt in range(3):
        try:
            async with (
                _session() as session,
                session.request(
                    method, url, data=None if body is None else msgpack.packb(body)
                ) as reply,
            ):
                assert reply.status == 200, (method, url, body)
                return await reply.read()
        except aiohttp.ServerDisconnectedError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


async def _put(base: str, path: str, body: dict[str, Any]) -> None:
    await _request("PUT", f"{base}/{path}", body)


async def _get(base: str, path: str) -> Any:
    return msgpack.unpackb(await _request("GET", f"{base}/{path}"))


@pytest_asyncio.fixture(
    params=[pytest.param(target, id=target[0]) for target in TARGETS]
)
async def simulator(
    request: pytest.FixtureRequest, hass: HomeAssistant, socket_enabled: None
) -> AsyncIterator[Simulator]:
    pytest_socket.socket_allow_hosts([LOOPBACK])
    name, port = request.param
    firmware, board = name.split("/")
    base = f"http://{LOOPBACK}:{port}"
    await _put(base, "state", {"timewarp": 0, "service_mode": 0})
    await _put(base, "", CONFIG)
    await asyncio.sleep(3)  # the configuration is reloaded in the main loop

    # Check that the simulator is what the caller says it is.
    info = await _get(base, "firmware.mp")
    assert (info["version"], info["sunriser"]) == (firmware, f"SunRiser{board[2:]}")
    firmware = firmware.removesuffix("-rust")
    moon_location = info.get("capabilities", {}).get("moon_location")

    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=f"sim{port}",
        unique_id=f"{LOOPBACK}:{port}",
        data={CONF_HOST: LOOPBACK, CONF_PORT: port},
    )
    entry.add_to_hass(hass)
    registry = entity_registry.async_get(hass)
    probes = list((await _get(base, "state"))["sensors"])
    if firmware == "1.008":
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_lighting_preview_ends_at",
            config_entry=entry,
        )
    for platform, suffix in (
        ("sensor", "wifi_mac"),
        ("switch", "firmware_update_led"),
        *(("switch", f"sensor_{rom}_warning_led") for rom in probes),
    ):
        if board == "SR10" and firmware == "1.008":
            registry.async_get_or_create(
                platform, DOMAIN, f"{entry.entry_id}_{suffix}", config_entry=entry
            )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    controller = Simulator(
        hass,
        tuple(int(part) for part in firmware.split(".")),
        board,
        base,
        entry,
        entry.runtime_data,
        type(moon_location) is int and moon_location == 1,
    )
    yield controller
    await _put(base, "state", {"timewarp": 0, "service_mode": 0, "thunder": 0})
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_moon_timer_matches_firmware(simulator: Simulator) -> None:
    """The same release string can describe either timer contract."""
    attrs = simulator.state("sensor", "weather_1").attributes
    data = require_value(simulator.coordinator.data)
    channel = data["weather"][0]
    assert attrs["moon_active"] is bool(channel["moon_state"])
    assert "moon_next_state_tick" not in attrs
    tick = channel["moon_next_state_tick"]
    if simulator.moon_checks:
        assert "moon_next_change_at" not in attrs
        value = attrs["moon_next_check_at"]
        if not tick:
            assert value is None
            return
    else:
        assert "moon_next_check_at" not in attrs
        value = attrs["moon_next_change_at"]
        if not tick:
            assert value == "no moon tonight"
            return
    delta = (datetime.fromisoformat(value) - data["_state_received_at"]).total_seconds()
    # The simulator can be left running across the millisecond counter wrap.
    difference = (tick - data["tick"] - delta * 1000) % 2**32
    assert min(difference, 2**32 - difference) <= 500


async def test_disabled_moonlight_omits_timer(simulator: Simulator) -> None:
    await _put(simulator.base, "", {"weather#setup#1#moon#activated": False})
    await simulator.eventually(
        lambda: "moon_state"
        not in require_value(simulator.coordinator.data)["weather"][0],
        10,
    )
    attrs = simulator.state("sensor", "weather_1").attributes
    assert attrs["weather_program_id"] == 1
    assert (
        not {"moon_active", "moon_next_check_at", "moon_next_change_at"} & attrs.keys()
    )


async def test_periodic_moonlight(simulator: Simulator) -> None:
    """Observe the controller across a rise and at both poles on a private card."""
    if not simulator.moon_checks:
        pytest.skip("This controller has the legacy moonlight timer")

    def snapshot() -> dict[str, Any]:
        return require_value(simulator.coordinator.data)

    def channel() -> dict[str, Any]:
        return snapshot()["weather"][0]

    def check_time() -> int:
        attrs = simulator.state("sensor", "weather_1").attributes
        assert "moon_next_change_at" not in attrs
        assert attrs["moon_active"] is bool(channel()["moon_state"])
        check = datetime.fromisoformat(attrs["moon_next_check_at"])
        seconds = (check - snapshot()["_state_received_at"]).total_seconds()
        tick: int = channel()["moon_next_state_tick"]
        difference = (tick - snapshot()["tick"] - seconds * 1000) % 2**32
        assert min(difference, 2**32 - difference) <= 500
        return tick

    # These are direct simulator fixtures, never settings sent by the integration.
    # Run a single moon program against a zero planner to observe its actual PWM.
    original = await simulator.read_config("moon_location")
    original_time = (await _get(simulator.base, "state"))["time"]
    try:
        # Astronomy Engine reference rise at the default location, 2026-01-01.
        # Start shortly before it so the firmware performs the fade itself.
        await _put(simulator.base, "state", {"time": 1767272450 - 20})
        await _put(
            simulator.base,
            "",
            {
                "dayplanner#marker#1": [0, 0, 1439, 0],
                "weather#setup#1#clouds#activated": False,
                "weather#setup#1#rain#activated": False,
                "weather#setup#1#thunder#activated": False,
                "weather#setup#1#moon#maximum": 80,
                "moon_location": [],
            },
        )
        await simulator.eventually(
            lambda: "clouds_state" not in channel()
            and channel().get("moon_state") == 0
            and simulator.coordinator.pwm_value(1) == 0,
            10,
        )
        rest = check_time()
        assert 20_000 < (rest - snapshot()["tick"]) % 2**32 <= 30_100
        await simulator.eventually(lambda: channel().get("moon_state") == 1, 70)
        first = check_time()
        before = simulator.coordinator.pwm_value(1)
        await simulator.eventually(
            lambda: channel()["moon_next_state_tick"] != first, 8
        )
        assert 4000 <= (check_time() - first) % 2**32 < 4500
        assert simulator.coordinator.pwm_value(1) > before

        # On 2026-07-01 the Moon is up at the South Pole and down at the North.
        await _put(simulator.base, "state", {"time": 1782864000})
        for latitude, phase in [(-90_000_000, 2), (90_000_000, 0)]:
            await _put(simulator.base, "", {"moon_location": [latitude, 0]})
            await simulator.eventually(
                lambda: channel().get("moon_state") == phase
                and bool(simulator.coordinator.pwm_value(1)) is bool(phase),
                10,
            )
            assert (await simulator.read_config("moon_location"))["moon_location"] == [
                latitude,
                0,
            ]
            rest = check_time()
            level = simulator.coordinator.pwm_value(1)
            await simulator.eventually(
                lambda: channel()["moon_next_state_tick"] != rest, 35
            )
            assert 30_000 <= (check_time() - rest) % 2**32 < 30_500
            assert channel()["moon_state"] == phase
            assert simulator.coordinator.pwm_value(1) == level
    finally:
        await _put(simulator.base, "state", {"time": original_time})
        await _put(
            simulator.base,
            "",
            {**CONFIG, "moon_location": original["moon_location"] or []},
        )


async def test_weather_without_and_with_rain(simulator: Simulator) -> None:
    state = simulator.state("sensor", "weather_1")
    assert state.state in ("clear", "cloudy", "moon")
    assert state.attributes["rain_duration_mins"] > 0  # planned for the day
    assert state.attributes["rain_active"] is False
    assert ("clouds_dim" in state.attributes) is (simulator.firmware >= (1, 8))

    await simulator.switch("thunderstorm", True)
    state = simulator.state("sensor", "weather_1")
    assert state.state == "thunder"
    assert state.attributes["rain_active"] is True
    assert simulator.state("switch", "thunderstorm").state == "on"
    front_ends = datetime.fromisoformat(state.attributes["rain_next_at"])
    assert 0 < (front_ends - datetime.now(front_ends.tzinfo)).total_seconds() < 600

    await simulator.switch("thunderstorm", False)
    state = simulator.state("sensor", "weather_1")
    assert state.state in ("clear", "cloudy", "moon")
    assert state.attributes["rain_active"] is False


async def test_cloud_dimming_is_reported_while_a_cloud_passes(
    simulator: Simulator,
) -> None:
    if simulator.firmware < (1, 8):
        pytest.skip("clouds_dim was added in 1.008")

    def attributes() -> Any:
        return simulator.state("sensor", "weather_1").attributes

    await simulator.eventually(lambda: attributes()["clouds_dim"] > 0, 300)
    assert attributes()["clouds_dim"] <= attributes()["clouds_dim_max"] <= 100
    assert attributes()["clouds_active"] is True


async def test_modes_are_told_apart(simulator: Simulator) -> None:
    def mode() -> str:
        return simulator.state("sensor", "operating_mode").state

    assert mode() == "normal"
    await simulator.switch("timelapse", True)
    assert mode() == "time_lapse"
    assert simulator.state("switch", "timelapse").state == "on"
    await simulator.switch("timelapse", False)
    await simulator.eventually(lambda: mode() == "normal", 10)
    await simulator.switch("maintenance", True)
    assert mode() == "maintenance"
    await simulator.switch("blackout", True)
    assert mode() == "blackout"
    await simulator.switch("maintenance", False)
    assert mode() == "normal"


async def test_lighting_preview(simulator: Simulator) -> None:
    if simulator.firmware < (1, 8):
        assert simulator.entity_id("binary_sensor", "lighting_preview") is None
        with pytest.raises(HomeAssistantError):
            await simulator.action("start_lighting_preview", time="12:00")
        with pytest.raises(HomeAssistantError):
            await simulator.action("cancel_lighting_preview")
        return

    def level() -> int:
        return simulator.coordinator.pwm_value(2)

    def preview() -> State:
        return simulator.state("binary_sensor", "lighting_preview")

    for time, minute_level in (("12:00", True), ("00:00", False)):
        await simulator.action("start_lighting_preview", time=time)
        await simulator.eventually(lambda: (level() > 900) is minute_level, 10)
        assert preview().state == "on"
        assert preview().attributes["preview_time"] == time
        assert simulator.state("switch", "timelapse").state == "off"
        assert simulator.state("sensor", "operating_mode").state == "lighting_preview"
        ends_at = datetime.fromisoformat(
            simulator.state("sensor", "lighting_preview_ends_at").state
        )
        assert 580 < (ends_at - datetime.now(ends_at.tzinfo)).total_seconds() <= 601

    # The firmware would accept and ignore a storm now.
    with pytest.raises(HomeAssistantError):
        await simulator.switch("thunderstorm", True)

    await simulator.action("cancel_lighting_preview")
    await simulator.poll()
    assert preview().state == "off"
    assert simulator.state("sensor", "operating_mode").state == "normal"

    # Cancelling leaves a time-lapse alone, and a preview replaces one.
    await simulator.switch("timelapse", True)
    await simulator.action("cancel_lighting_preview")
    await simulator.poll()
    assert simulator.state("switch", "timelapse").state == "on"
    await simulator.action("start_lighting_preview", time="12:00")
    await simulator.poll()
    assert preview().state == "on"
    assert simulator.state("switch", "timelapse").state == "off"

    # Documented side effect: saving any configuration ends the preview.
    await simulator.coordinator.async_set_config({"pwm#2#name": "Sky"})
    await simulator.eventually(lambda: preview().state == "off", 10)


async def test_firmware_version_names_the_running_build(simulator: Simulator) -> None:
    """The firmware sensor uses the build name from the Server header."""
    server = ""
    for attempt in range(3):
        try:
            async with (
                _session() as session,
                session.get(f"{simulator.base}/ok") as reply,
            ):
                server = reply.headers["Server"]
            break
        except aiohttp.ServerDisconnectedError:
            if attempt == 2:
                raise
    build = server.split("/", 1)[1].split()[0]
    major, minor = simulator.firmware
    assert build.split("-")[0] == f"{major}.{minor:03d}"
    assert simulator.state("sensor", "firmware").state == build


async def test_update_check_and_probes(simulator: Simulator) -> None:
    probes = {
        rom: reading[1] / 10
        for rom, reading in (await _get(simulator.base, "state"))["sensors"].items()
    }
    assert probes
    for rom in probes:
        assert simulator.entity_id("sensor", f"sensor_{rom}") is not None
    if simulator.firmware < (1, 8):
        assert simulator.entity_id("binary_sensor", "firmware_update_available") is None
        return
    # Offline, the controller's check cannot find anything newer.
    assert simulator.state("binary_sensor", "firmware_update_available").state == "off"
    await simulator.coordinator.async_set_config({"ignoreupgrade": True})
    await simulator.poll()
    assert (
        simulator.state("binary_sensor", "firmware_update_available").state == "unknown"
    )


async def test_sunriser_10_options(simulator: Simulator) -> None:
    if simulator.firmware < (1, 8) or simulator.board != "SR10":
        for platform, suffix in (
            ("switch", "firmware_update_led"),
            ("sensor", "wifi_mac"),
        ):
            assert simulator.entity_id(platform, suffix) is None
        return
    rom = next(iter(require_value(simulator.coordinator.data)["sensors"]))
    for suffix, key in (
        ("firmware_update_led", "updateled"),
        (f"sensor_{rom}_warning_led", f"sensors#sensor#{rom}#statusled"),
    ):
        for on in (True, False):
            await simulator.switch(suffix, on)
            assert (await simulator.read_config(key))[key] is on
            assert simulator.state("switch", suffix).state == ("on" if on else "off")
    info = await _get(simulator.base, "firmware.mp")
    assert simulator.state("sensor", "wifi_mac").state == ":".join(
        f"{part:02x}" for part in info["wifi_mac"]
    )


async def test_logs(simulator: Simulator) -> None:
    result = await simulator.action("get_log", response=True)
    assert "SunRiser" in result["content"]
    state = await _get(simulator.base, "state")
    today = state["localtime"][:10]
    if simulator.firmware < (1, 7):
        with pytest.raises(HomeAssistantError):
            await simulator.action("get_log", response=True, date=today)
        return
    result = await simulator.action("get_log", response=True, date=today)
    assert "SunRiser" in result["content"]
    result = await simulator.action("get_errors", response=True, date="2020-01-01")
    assert result == {"content": ""}


async def test_backup_and_restore(simulator: Simulator, tmp_path: Path) -> None:
    simulator.hass.config.config_dir = str(tmp_path)
    result = await simulator.action("backup", response=True)
    path = response_path(result)
    keys = ("pwm#1#name", "dayplanner#marker#1", "weather#web", "updateled")
    before = await simulator.read_config(*keys)
    await simulator.coordinator.async_set_config({"pwm#1#name": "Changed"})
    assert (await simulator.read_config("pwm#1#name"))["pwm#1#name"] == "Changed"
    uptime = (await _get(simulator.base, "state"))["uptime"]

    await simulator.action("restore", file_path=path)

    async def restarted() -> bool:
        try:
            return (await _get(simulator.base, "state"))["uptime"] < uptime
        except (aiohttp.ClientError, TimeoutError):
            return False

    async def restored() -> bool:
        return (await simulator.read_config("pwm#1#name"))["pwm#1#name"] == "Main"

    if simulator.firmware >= (1, 7):  # 1.006 restores without a restart
        await _wait(restarted, 90)
    await _wait(restored, 30)
    after = await simulator.read_config(*keys)
    assert {key: after[key] for key in keys} == {key: before[key] for key in keys}
    await simulator.poll()
    assert simulator.coordinator.pwm_name(1) == "Main"


async def _wait(condition: Callable[[], Awaitable[bool]], seconds: int) -> None:
    for _ in range(seconds):
        await asyncio.sleep(1)
        if await condition():
            return
    raise AssertionError(f"Not reached within {seconds} s")
