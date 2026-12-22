# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any, Literal, TypedDict

import aiohttp
import msgpack
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import planning
from .responses import (
    InvalidResponse,
    decode_config,
    decode_state,
    decode_weather,
    decode_wifi_mac,
)

from .const import (
    COLOR_NAMES,
    CONF_REBOOT_TIME,
    CONF_SCAN_INTERVAL,
    CONF_SCHEDULED_REBOOT,
    DEFAULT_PORT,
    DEFAULT_REBOOT_TIME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PWM_MAX,
)

_LOGGER = logging.getLogger(__name__)
_READ_ERRORS = (aiohttp.ClientError, TimeoutError, InvalidResponse)


class DayplannerMarker(TypedDict):
    time: str
    percent: int


# The controller's HTTP agent names the running build, for example
# "SunRiser10/1.008-rust (https://github.com/LEDaquaristik/sunriser)".
_SERVER_VERSION = re.compile(r"SunRiser\d+/(\d+\.\d+(?:-[0-9A-Za-z.]{1,24})?)(?:\s|$)")


def _server_version(server: str | None) -> str | None:
    """The firmware version in a controller's Server header, if it has one."""
    match = _SERVER_VERSION.match(server or "")
    return match.group(1) if match else None


class SunRiserCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Coordinator that polls /state and holds device config."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.entry_id = entry.entry_id
        self.host: str = entry.data[CONF_HOST]
        self.port: int = entry.data.get(CONF_PORT, DEFAULT_PORT)

        # Device configuration refreshed alongside state and weather.
        self.config: dict[str, Any] = {}
        # Firmware version from the Server header of the last state read.
        self.reported_version: str | None = None

        # Number of consecutive poll failures. Entities only go unavailable
        # after this reaches _FAILURE_GRACE (3 missed check-ins).
        self._consecutive_failures: int = 0

        self._session: aiohttp.ClientSession | None = None
        self._closed = False
        # Serialize config reads through cache publication with config writes.
        # Other HTTP requests need no artificial spacing or global lock; the
        # session's connector sends them one at a time.
        self._config_lock = asyncio.Lock()
        self._last_state_refresh_succeeded = False
        self._last_successful_read: dict[str, datetime] = {}
        self._auxiliary_failures = {"weather": 0, "configuration": 0}

        # DST auto-tracking - when enabled the coordinator syncs the device's
        # summertime config key to the actual HA timezone DST state.
        #
        # Restored from hass.data bridge on same-session reloads (e.g. options
        # change).  RestoreEntity in switch.py handles HA restarts via recorder.
        _bridge: dict[str, Any] = hass.data.get(DOMAIN, {})
        self.dst_auto_track: bool = bool(
            _bridge.pop(f"{entry.entry_id}_dst_auto_track", False)
        )
        self._last_known_dst: bool | None = None

        # WiFi module address of a SunRiser 10. It never changes, so it is read
        # once, and only after the optional diagnostic entity asks for it.
        self.wifi_mac: str | None = None
        self.wifi_mac_requested = False
        self._wifi_mac_retry_at: datetime | None = None

        self._scheduled_reboot_cancel: Callable[[], None] | None = None
        self._setup_scheduled_reboot(entry)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.entry_id)},
            name=self.config.get("name") or self.config.get("model") or self.host,
            model=self.config.get("model"),
            sw_version=self.firmware_version,
            manufacturer="LEDaquaristik",
            configuration_url=self.base_url,
        )

    @property
    def firmware_version(self) -> str | None:
        """Running firmware as the controller names it, such as 1.008-rust.

        Only the HTTP agent tells the Rust build of 1.008 apart. Without it, the
        configuration's factory_version is shown.
        """
        return self.reported_version or self.config.get("factory_version") or None

    def _firmware_at_least(self, *minimum: int) -> bool:
        """Compare the running release; unknown versions fail closed.

        factory_version is the release, 1.008 for both builds of it, so the
        Rust build gets the same features.
        """
        release = self.config.get("factory_version") or ""
        try:
            return tuple(int(part) for part in release.split(".")) >= minimum
        except ValueError:
            return False

    @property
    def firmware_handles_dst(self) -> bool:
        """Firmware 1.006 and later handle DST without HA configuration writes."""
        return self._firmware_at_least(1, 6)

    @property
    def supports_maintenance_config(self) -> bool:
        """The maintenance configuration contract was introduced in 1.006."""
        return self._firmware_at_least(1, 6)

    @property
    def supports_daily_logs(self) -> bool:
        """Firmware 1.007 stores one log per day and serves earlier days."""
        return self._firmware_at_least(1, 7)

    @property
    def supports_lighting_preview(self) -> bool:
        """Fixed-time previews and the update check were introduced in 1.008."""
        return self._firmware_at_least(1, 8)

    @property
    def supports_status_led_options(self) -> bool:
        """Firmware 1.008 on a SunRiser 10, whose status LED shows warnings."""
        return self._is_sunriser_10(self.data) and self._firmware_at_least(1, 8)

    @staticmethod
    def _is_sunriser_10(state: dict[str, Any] | None) -> bool:
        return (state or {}).get("sunriser") == "10"

    @property
    def operating_mode(
        self,
    ) -> (
        Literal["normal", "maintenance", "blackout", "time_lapse", "lighting_preview"]
        | None
    ):
        """Interpret reported state; absent mode fields are not proof of normality.

        Maintenance and blackout come first: they also drive the outputs while a
        preview or time-lapse is running underneath.
        """
        state = self.data or {}
        if state.get("service_mode") is None:
            return None
        if state["service_mode"]:
            if state.get("blackout") is None:
                return None
            return "blackout" if state["blackout"] else "maintenance"
        if self.preview_minute is not None:
            return "lighting_preview"
        return "time_lapse" if self.time_lapse_active else "normal"

    @property
    def preview_minute(self) -> int | None:
        """Minute of the controller's day shown by a running fixed-time preview."""
        return (self.data or {}).get("timewarp_at")

    @property
    def time_lapse_active(self) -> bool:
        """A preview also reports ``timewarp``; only ``timewarp_at`` tells it apart."""
        return bool((self.data or {}).get("timewarp")) and self.preview_minute is None

    @property
    def preview_ends_at(self) -> datetime | None:
        """Estimated end of the preview; the controller stops it by itself."""
        if self.preview_minute is None:
            return None
        return self._countdown_end("timewarp_at_left")

    @property
    def maintenance_ends_at(self) -> datetime | None:
        """Estimate expiry from the firmware countdown at the last successful read."""
        if not (self.data or {}).get("service_mode"):
            return None
        return self._countdown_end("service_left")

    def _countdown_end(self, key: str) -> datetime | None:
        """Anchor a countdown to the state read that reported it."""
        state = self.data or {}
        remaining = state.get(key)
        received_at = state.get("_state_received_at")
        if (
            not isinstance(received_at, datetime)
            or not isinstance(remaining, (int, float))
            or not math.isfinite(remaining)
            or remaining <= 0
        ):
            return None
        return received_at + timedelta(seconds=remaining)

    @property
    def firmware_update_available(self) -> bool | None:
        """Result of the controller's own update check; None when it is switched off.

        The setting is first read on the poll after an upgrade to 1.008.
        """
        if self.config.get("ignoreupgrade", True):
            return None
        reported = (self.data or {}).get("firmware_new")
        return None if reported is None else bool(reported)

    @property
    def has_thunderstorm_program(self) -> bool:
        """An assigned weather program includes thunderstorms."""
        weather: list[dict[str, Any] | None] = (self.data or {}).get("weather") or []
        return any(
            channel is not None and "thunder_state" in channel for channel in weather
        )

    async def async_set_maintenance_config(self, key: str, value: int | bool) -> None:
        """Write one verified maintenance field, without replaying any state command."""
        self._require_maintenance_support()
        await self.async_set_config({key: value})

    def _require_maintenance_support(
        self, feature: str = "Maintenance configuration"
    ) -> None:
        if not self.supports_maintenance_config:
            raise HomeAssistantError(f"{feature} requires firmware 1.006 or later")

    async def async_set_blackout(self, enabled: bool) -> None:
        """Use the firmware's blackout command; it owns fades, exclusions and expiry."""
        self._require_maintenance_support()
        await self._async_put_state({"blackout": int(enabled)})
        await self.async_request_refresh()

    async def async_start_lighting_preview(self, minute: int) -> None:
        """Show the planners at one minute of today for the firmware's ten minutes.

        Starting again moves the preview and restarts its countdown.
        """
        self._require_lighting_preview()
        await self._async_put_state({"timewarp_at": minute})
        await self.async_request_refresh()

    async def async_cancel_lighting_preview(self) -> None:
        """End a running preview and leave a time-lapse alone.

        The firmware has one stop command for both, so the current state is read
        first instead of trusting the last poll.
        """
        self._require_lighting_preview()
        if (await self.async_get_state()).get("timewarp_at") is not None:
            await self._async_put_state({"timewarp": 0})
        await self.async_request_refresh()

    def _require_lighting_preview(self) -> None:
        if not self.supports_lighting_preview:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="lighting_preview_unsupported",
            )

    async def async_set_thunderstorm(self, enabled: bool) -> None:
        """Start or stop a storm in every program that includes thunderstorms."""
        self._require_maintenance_support("Thunderstorm control")
        # The firmware answers OK but ignores a start while its clock is warped.
        if enabled and (self.data or {}).get("timewarp"):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thunderstorm_suspended",
            )
        await self._async_put_state({"thunder": int(enabled)})
        await self.async_request_refresh()

    async def _async_put_state(self, command: dict[str, Any]) -> None:
        """PUT /state - send one immediate command.

        Flags must be integers 0/1; most reject a MessagePack boolean with a 500.
        """
        session = self._get_session()
        async with session.put(
            f"{self.base_url}/state",
            data=msgpack.packb(command, use_bin_type=True),
            headers={"Content-Type": "application/x-msgpack"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()

    # ------------------------------------------------------------------
    # Session
    # ------------------------------------------------------------------

    def _get_session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise HomeAssistantError("SunRiser coordinator is closed")
        if self._session is None or self._session.closed:
            self._session = self._create_session()
        return self._session

    def _create_session(self) -> aiohttp.ClientSession:
        # The controller serves one WiFi connection at a time. Send
        # "Connection: close" so each response frees it, and queue requests
        # through a single connection instead of opening a second one.
        return aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(force_close=True, limit=1)
        )

    async def async_close(self) -> None:
        """Stop refreshes and prevent old commands reopening a session after unload."""
        self._closed = True
        await self.async_shutdown()
        if self._scheduled_reboot_cancel is not None:
            self._scheduled_reboot_cancel()
            self._scheduled_reboot_cancel = None
        if self._session and not self._session.closed:
            await self._session.close()

    def _setup_scheduled_reboot(self, entry: ConfigEntry) -> None:
        """Register a daily time-based reboot if enabled in options."""
        if not entry.options.get(CONF_SCHEDULED_REBOOT, False):
            return
        time_str = entry.options.get(CONF_REBOOT_TIME, DEFAULT_REBOOT_TIME)
        try:
            hour, minute = (int(p) for p in time_str.split(":"))
        except (ValueError, AttributeError):
            _LOGGER.warning(
                "SunRiser: invalid scheduled reboot time %r - skipping", time_str
            )
            return

        @callback
        def _trigger(_now: datetime) -> None:
            _LOGGER.info("SunRiser: scheduled reboot at %s", time_str)
            entry.async_create_background_task(
                self.hass,
                self._async_do_scheduled_reboot(),
                "SunRiser scheduled reboot",
            )

        self._scheduled_reboot_cancel = async_track_time_change(
            self.hass, _trigger, hour=hour, minute=minute, second=0
        )

    async def _async_do_scheduled_reboot(self) -> None:
        try:
            await self.async_reboot()
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("SunRiser: scheduled reboot failed: %s", err)

    # ------------------------------------------------------------------
    # Low-level API helpers
    # ------------------------------------------------------------------

    async def async_get_config(self, keys: list[str]) -> dict[str, Any]:
        """POST / - read config values for a single batch of keys.

        Firmware 1.006 sometimes drops a new connection without answering when
        the previous one is still closing. Reading has no side effects, so it is
        repeated once; commands and writes are not.
        """
        try:
            return await self._async_read_config(keys)
        except aiohttp.ServerDisconnectedError:
            return await self._async_read_config(keys)

    async def _async_read_config(self, keys: list[str]) -> dict[str, Any]:
        session = self._get_session()
        body = msgpack.packb(keys, use_bin_type=True)
        async with session.post(
            f"{self.base_url}/",
            data=body,
            headers={"Content-Type": "application/x-msgpack"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            return decode_config(await resp.read())

    async def async_set_config(self, params: dict[str, Any]) -> None:
        """PUT / - write config key/value pairs.

        The device requires save_version (set to factory_version) on every write
        so it can track the config lineage. See sunriser_network.js line 120.
        """
        async with self._config_lock:
            await self._async_write_config(params)

    async def _async_write_config(self, params: dict[str, Any]) -> None:
        """Write and publish while the caller holds the configuration lock."""
        payload = dict(params)
        factory_version = self.config.get("factory_version")
        if factory_version:
            payload["save_version"] = factory_version
        session = self._get_session()
        body = msgpack.packb(payload, use_bin_type=True)
        async with session.put(
            f"{self.base_url}/",
            data=body,
            headers={"Content-Type": "application/x-msgpack"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()

        self.update_config_cache(payload)

    async def async_set_weather_profile(self, channel: int, profile_id: int) -> None:
        self._require_maintenance_support("Weather profile assignment")
        async with self._config_lock:
            fresh = await self.async_get_config(
                ["weather#web", "pwm_count", f"pwm#{channel}#color"]
            )
            if not 1 <= channel <= (
                fresh.get("pwm_count") or self.pwm_count
            ) or not fresh.get(f"pwm#{channel}#color"):
                raise HomeAssistantError("Channel is no longer configured")
            if profile_id and profile_id not in {
                p["id"] for p in planning.profiles(fresh.get("weather#web"))
            }:
                raise HomeAssistantError(
                    "Weather profile no longer exists; refresh and try again"
                )
            await self._async_write_config({f"pwm#{channel}#weather": profile_id})
            self.update_config_cache({"weather#web": fresh.get("weather#web")})

    async def _async_planning_snapshot(self) -> dict[str, Any]:
        """Read the program library only when the card needs it."""
        keys = ["pwm_count", "programs#web", "tz", "gmtoff", "summertime"]
        for channel in range(1, self.pwm_count + 1):
            keys.extend(
                [
                    f"pwm#{channel}#{field}"
                    for field in ("name", "color", "manager", "fixed")
                ]
            )
            keys.extend(
                [f"dayplanner#marker#{channel}", f"weekplanner#programs#{channel}"]
            )
        config = await self.async_get_config(keys)
        library = planning.profiles(config.get("programs#web"))
        program_keys = [
            f"programs#setup#{p['id']}#{field}"
            for p in library
            for field in ("marker", "deleted")
        ]
        details = await self.async_get_config(program_keys) if program_keys else {}
        programs: list[dict[str, Any]] = []
        for profile in library:
            pid = profile["id"]
            if details.get(f"programs#setup#{pid}#deleted"):
                continue
            curve = planning.markers(details.get(f"programs#setup#{pid}#marker"))
            programs.append(
                {
                    **profile,
                    "markers": curve,
                }
            )
        by_id = {p["id"]: p for p in programs}
        day = planning.weekday(config, dt_util.utcnow())
        channels: list[dict[str, Any]] = []
        for channel in range(
            1, min(config.get("pwm_count") or self.pwm_count, self.pwm_count) + 1
        ):
            if not config.get(f"pwm#{channel}#color"):
                continue
            manager = config.get(f"pwm#{channel}#manager") or 0
            daily = planning.markers(config.get(f"dayplanner#marker#{channel}"))
            week = planning.assignments(config.get(f"weekplanner#programs#{channel}"))
            active_id = (week[day] or week[7]) if day is not None else None
            active = by_id.get(active_id)
            name = config.get(f"pwm#{channel}#name") or self.pwm_name(channel)
            channels.append(
                {
                    "pwm": channel,
                    "name": name,
                    "color_id": config[f"pwm#{channel}#color"],
                    "manager": manager,
                    "markers": (
                        daily
                        if manager == 1
                        else (active["markers"] if manager == 2 and active else [])
                    ),
                    "program_id": active_id if manager == 2 else None,
                    "program_name": active["name"] if manager == 2 and active else None,
                    "fixed": config.get(f"pwm#{channel}#fixed") or 0,
                }
            )
        return {"channels": channels, "weekday": day}

    async def async_get_planning(self) -> dict[str, Any]:
        async with self._config_lock:
            return await self._async_planning_snapshot()

    @callback
    def update_config_cache(self, params: dict[str, Any]) -> None:
        """Apply a configuration write only after the controller acknowledges it."""
        self.config.update(params)
        self.async_update_listeners()

    async def async_get_state(self) -> dict[str, Any]:
        """GET /state - returns PWM values, sensor readings, uptime, etc."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/state",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            state = decode_state(await resp.read())
            self.reported_version = _server_version(resp.headers.get("Server"))
            return state

    async def async_get_weather(self) -> list[Any]:
        """GET /weather - returns per-channel weather simulation state.

        The response is a msgpack stream whose first object is a list with one
        entry per PWM channel.  Each entry is either None (no weather program
        assigned) or a dict with keys such as weather_program_id, clouds_state,
        cloudticks, clouds_next_state_tick, rainfront_start, rainfront_length,
        rainmins, rain_next_tick, moon_state, moon_next_state_tick. Firmware
        1.008 adds clouds_dim and clouds_dim_max.

        rainfront_start is non-zero exactly while a rain front is running.
        rainmins and cloudticks are the day's budget (the whole budget since
        1.007, what is left of it before) and say nothing about current weather.
        """
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/weather",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            return decode_weather(await resp.read())

    async def async_set_service_mode(self, enabled: bool) -> None:
        """PUT /state - enable or disable maintenance mode.

        When enabled the device stores the current timestamp in service_mode
        and applies configured maintenance levels on firmware 1.006+
        (except channels with pwm#X#nomaint = true).
        When disabled it stores 0.
        """
        await self._async_put_state({"service_mode": int(enabled)})

    async def async_set_timewarp(self, enabled: bool) -> None:
        """PUT /state - activate or deactivate time-lapse (timewarp) mode.

        When active the device runs the day/week planner at ~1800x speed.
        Weather simulation is suspended while time-lapse is active. Both
        commands also end a fixed-time preview.
        """
        await self._async_put_state({"timewarp": int(enabled)})

    async def async_set_dst_auto_track(self, enabled: bool) -> None:
        """Enable legacy DST tracking and synchronize immediately when enabled."""
        track = enabled and not self.firmware_handles_dst
        if track:
            is_dst = bool(dt_util.now().dst())
            await self.async_set_config({"summertime": 1 if is_dst else 0})
            self._last_known_dst = is_dst
        self.dst_auto_track = track

    async def _async_sync_dst(self) -> None:
        """Sync legacy firmware after a successful poll; retry failures next poll."""
        if self.firmware_handles_dst or not self.dst_auto_track:
            return
        is_dst = bool(dt_util.now().dst())
        if is_dst == self._last_known_dst:
            return
        try:
            await self.async_set_config({"summertime": 1 if is_dst else 0})
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Could not sync DST to device: %s", err)
        else:
            self._last_known_dst = is_dst

    async def async_set_pwms(self, pwm_values: dict[str, int]) -> None:
        """PUT /state - set PWM channels immediately.

        Values are 0-1000. Note: if a program is running, it will resume
        control after ~1 minute. Use async_set_config with dayplanner keys
        for persistent changes.
        """
        await self._async_put_state({"pwms": pwm_values})

    async def async_check_ok(self) -> bool:
        """GET /ok - returns True if device responds with 'OK'."""
        session = self._get_session()
        try:
            async with session.get(
                f"{self.base_url}/ok",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                return resp.status == 200 and (await resp.text()).strip() == "OK"
        except Exception:
            return False

    async def async_reboot(self) -> None:
        """GET /reboot - initiate a device reboot."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/reboot",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()

    async def async_get_factory_backup(self) -> bytes:
        """GET /factorybackup - download configuration preserved by a factory reset."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/factorybackup",
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            return await resp.read()

    async def async_get_firmware(self) -> bytes:
        """GET /firmware.mp - download firmware info as msgpack bytes."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/firmware.mp",
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            return await resp.read()

    async def async_get_bootload(self) -> bytes:
        """GET /bootload.mp - download bootloader info as msgpack bytes."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/bootload.mp",
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            return await resp.read()

    async def async_factory_reset(self) -> None:
        """DELETE / - reset all device configuration to factory defaults."""
        session = self._get_session()
        async with session.delete(
            f"{self.base_url}/",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()

    async def async_get_backup(self) -> bytes:
        """GET /backup - download complete device configuration as msgpack bytes."""
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/backup",
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            return await resp.read()

    async def async_restore(self, data: bytes) -> None:
        """PUT /restore - restore device configuration from msgpack backup bytes.

        Unlike PUT /, this triggers a deeper device restart after applying config.
        """
        session = self._get_session()
        async with session.put(
            f"{self.base_url}/restore",
            data=data,
            headers={"Content-Type": "application/x-msgpack"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()

    async def async_get_errors(self, day: date | None = None) -> str:
        """GET /errors - retrieve the error log, or an earlier day's (1.007+)."""
        return await self._async_get_log_text("errors", day)

    async def async_get_log(self, day: date | None = None) -> str:
        """GET /log - retrieve the diagnostic log, or an earlier day's (1.007+)."""
        return await self._async_get_log_text("log", day)

    async def _async_get_log_text(self, name: str, day: date | None) -> str:
        """Read a log; a file the controller has not created yet is an empty log.

        Since firmware 1.007 the plain paths return today's file only, so a day
        without errors answers 404.
        """
        path = name
        if day is not None:
            if not self.supports_daily_logs:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="daily_logs_unsupported",
                )
            path = f"{name}/{day:%Y%m%d}"
        session = self._get_session()
        async with session.get(
            f"{self.base_url}/{path}",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status == 404:
                return ""
            resp.raise_for_status()
            return await resp.text()

    async def async_get_dayplanner(self, pwm: int) -> list[DayplannerMarker]:
        """Read the dayplanner schedule for a PWM channel from the config cache.

        Returns a list of markers in the form [{"time": "HH:MM", "percent": N}, ...],
        sorted by time. Returns an empty list if no schedule is set.
        """
        flat: list[Any] = self.config.get(f"dayplanner#marker#{pwm}") or []
        markers: list[DayplannerMarker] = []
        for i in range(0, len(flat) - 1, 2):
            if flat[i] is None or flat[i + 1] is None:
                continue
            daymin = int(flat[i])
            markers.append(
                {
                    "time": f"{daymin // 60:02d}:{daymin % 60:02d}",
                    "percent": int(flat[i + 1]),
                }
            )
        markers.sort(key=lambda m: m["time"])
        return markers

    _WEEK_DAYS = [
        "sunday",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "default",
    ]

    async def async_get_weekplanner(self, pwm: int) -> dict[str, int | None]:
        """Read the weekplanner program assignment for a PWM channel.

        Returns a dict mapping day names to program IDs.
        Day order matches the device: sunday(0)..saturday(6), default(7).
        'default' is the fallback program used on days with no explicit assignment.
        """
        result = await self.async_get_config([f"weekplanner#programs#{pwm}"])
        flat: list[Any] = result.get(f"weekplanner#programs#{pwm}") or []
        return {
            day: (int(flat[i]) if i < len(flat) and flat[i] is not None else None)
            for i, day in enumerate(self._WEEK_DAYS)
        }

    async def async_set_weekplanner(self, pwm: int, schedule: dict[str, int]) -> None:
        """Write the weekplanner program assignment for a PWM channel.

        Accepts a dict with day names (sunday..saturday + default) mapped to program IDs.
        Missing days default to 0 (no program).
        """
        flat = [schedule.get(day, 0) for day in self._WEEK_DAYS]
        await self.async_set_config({f"weekplanner#programs#{pwm}": flat})

    async def async_set_dayplanner(
        self, pwm: int, markers: list[DayplannerMarker]
    ) -> None:
        """Write the dayplanner schedule for a PWM channel.

        Each marker must have "time" (HH:MM) and "percent" (0-100).
        The flat array sent to the device is [daymin, percent, daymin, percent, ...].
        """
        flat: list[int] = []
        for m in markers:
            h, mn = map(int, m["time"].split(":"))
            flat.extend([h * 60 + mn, int(m["percent"])])
        await self.async_set_config({f"dayplanner#marker#{pwm}": flat})

    _BASE_CONFIG_KEYS: list[str] = [
        "name",
        "model",
        "model_id",
        "pwm_count",
        "hostname",
        "factory_version",
        "save_version",
    ]

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    async def async_load_device_config(self) -> None:
        """Read the controller identity and channel count during setup."""
        async with self._config_lock:
            self._apply_config(await self.async_get_config(self._BASE_CONFIG_KEYS))

    @callback
    def _apply_config(self, fresh: dict[str, Any]) -> None:
        """Publish config and keep the firmware registry and DST helper current."""
        self.config.update(fresh)
        self._auxiliary_read_succeeded("configuration")
        registry = device_registry.async_get(self.hass)
        identifier = (DOMAIN, self.entry_id)
        if hasattr(registry, "async_get_device_by_identifier"):  # HA 2026.10+
            device = registry.async_get_device_by_identifier(identifier, self.entry_id)
        else:
            device = registry.async_get_device(identifiers={identifier})
        if device is not None and device.sw_version != self.firmware_version:
            registry.async_update_device(device.id, sw_version=self.firmware_version)
        if self.firmware_handles_dst:
            self.dst_auto_track = False

    async def _async_refresh_config(self, data: dict[str, Any]) -> None:
        """Read channel and sensor metadata in one request, then publish it."""
        pwm_count = self.config.get("pwm_count") or len(data.get("pwms", {})) or 8
        keys = [*self._BASE_CONFIG_KEYS, "oldfade"]
        if self.supports_maintenance_config:
            keys.extend(("service_timeout", "service_value", "weather#web"))
        if self._firmware_at_least(1, 8):
            keys.append("ignoreupgrade")
        status_led = self._is_sunriser_10(data) and self._firmware_at_least(1, 8)
        if status_led:
            keys.append("updateled")
        for channel in range(1, pwm_count + 1):
            keys.extend(
                f"pwm#{channel}#{key}"
                for key in ("name", "onoff", "max", "color", "manager", "fixed")
            )
            keys.append(f"dayplanner#marker#{channel}")
            if self.supports_maintenance_config:
                keys.extend(
                    (
                        f"pwm#{channel}#service",
                        f"pwm#{channel}#nomaint",
                        f"pwm#{channel}#weather",
                    )
                )
        for rom in data.get("sensors", {}):
            keys.extend(
                f"sensors#sensor#{rom}#{key}" for key in ("name", "unit", "unitcomma")
            )
            if status_led:
                keys.append(f"sensors#sensor#{rom}#statusled")
        program_ids = {
            channel["weather_program_id"]
            for channel in data.get("weather", [])
            if channel is not None and channel.get("weather_program_id") is not None
        }
        keys.extend(f"weather#setup#{pid}#name" for pid in sorted(program_ids))
        async with self._config_lock:
            fresh = await self.async_get_config(keys)
            # Some controllers omit their channel count from configuration.
            fresh["pwm_count"] = fresh.get("pwm_count") or pwm_count
            self._apply_config(fresh)

    # ------------------------------------------------------------------
    # Coordinator update
    # ------------------------------------------------------------------

    _FAILURE_GRACE = 3
    _WIFI_MAC_RETRY = timedelta(minutes=10)
    _OMITTED_STATE_KEYS = (
        "tick",
        "service_mode",
        "blackout",
        "service_left",
        "timewarp_at",
        "timewarp_at_left",
        "thunder",
        "firmware_new",
        "pwmloop_stopped",
        "sensors",
    )

    async def _async_refresh_state(self) -> dict[str, Any]:
        self._last_state_refresh_succeeded = False
        try:
            state = await self.async_get_state()
        except _READ_ERRORS as err:
            self._consecutive_failures += 1
            if (
                self.data is not None
                and self._consecutive_failures < self._FAILURE_GRACE
            ):
                _LOGGER.debug(
                    "SunRiser poll failed (%d/%d), returning stale data: %s",
                    self._consecutive_failures,
                    self._FAILURE_GRACE,
                    err,
                )
                return dict(self.data)
            if (
                self.data is not None
                and self._consecutive_failures == self._FAILURE_GRACE
            ):
                _LOGGER.warning(
                    "SunRiser at %s is unavailable after %d consecutive poll failures",
                    self.host,
                    self._FAILURE_GRACE,
                )
                async_create_issue(
                    self.hass,
                    DOMAIN,
                    f"device_unreachable_{self.entry_id}",
                    is_fixable=False,
                    severity=IssueSeverity.WARNING,
                    translation_key="device_unreachable",
                    translation_placeholders={"host": self.host},
                )
            raise UpdateFailed(
                f"Error communicating with SunRiser at {self.host}: {err}"
            ) from err

        if self._consecutive_failures >= self._FAILURE_GRACE:
            _LOGGER.info("SunRiser at %s is available again", self.host)
        # Repairs persist across coordinator reloads; the counter does not.
        async_delete_issue(self.hass, DOMAIN, f"device_unreachable_{self.entry_id}")
        self._consecutive_failures = 0
        self._last_state_refresh_succeeded = True
        self._last_successful_read["state"] = dt_util.utcnow()
        data = dict(self.data or {})
        # Keep the countdown and its timestamp in the same published snapshot.
        data["_state_received_at"] = dt_util.utcnow()
        # The controller omits these when they do not apply (for example, sensors
        # without any probe), so an earlier value must not outlive this read.
        for key in self._OMITTED_STATE_KEYS:
            data.pop(key, None)
        data["timewarp"] = 0  # reset before merge; device omits the key when inactive
        data.update(state)
        if "sensors" in state:
            data["sensors"] = self._measured_sensors(state)

        return data

    def _measured_sensors(self, state: dict[str, Any]) -> dict[str, Any]:
        """Hold back the zero a probe reports until its first conversion.

        The controller lists a probe about a second before it has measured, with
        a raw reading of 0. A real zero is accepted on the next poll.
        """
        previous = self.data or {}
        restarted = (state.get("uptime") or 0) < (previous.get("uptime") or 0)
        known: dict[str, Any] = {} if restarted else previous.get("sensors") or {}
        sensors: dict[str, Any] = state["sensors"]
        return {
            rom: (
                None
                if reading is not None and reading[1] == 0 and rom not in known
                else reading
            )
            for rom, reading in sensors.items()
        }

    def _auxiliary_read_failed(
        self, source: Literal["weather", "configuration"], err: Exception
    ) -> None:
        self._auxiliary_failures[source] += 1
        if self._auxiliary_failures[source] == self._FAILURE_GRACE:
            _LOGGER.warning(
                "SunRiser at %s: %s read failed %d consecutive times; "
                "retaining previous data: %s",
                self.host,
                source,
                self._FAILURE_GRACE,
                err,
            )
        else:
            _LOGGER.debug("Could not fetch %s data from %s: %s", source, self.host, err)

    def _auxiliary_read_succeeded(
        self, source: Literal["weather", "configuration"]
    ) -> None:
        if self._auxiliary_failures[source] >= self._FAILURE_GRACE:
            _LOGGER.info("SunRiser at %s: %s reads recovered", self.host, source)
        self._auxiliary_failures[source] = 0
        self._last_successful_read[source] = dt_util.utcnow()

    async def _async_refresh_weather(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            weather = await self.async_get_weather()
        except _READ_ERRORS as err:
            self._auxiliary_read_failed("weather", err)
            data.setdefault("weather", [])
        else:
            data["weather"] = weather
            self._auxiliary_read_succeeded("weather")
        return data

    async def _async_update_data(self) -> dict[str, Any]:
        data = await self._async_refresh_state()
        data["ok"] = self._last_state_refresh_succeeded
        if not self._last_state_refresh_succeeded:
            return data

        await self._async_refresh_weather(data)
        try:
            await self._async_refresh_config(data)
        except _READ_ERRORS as err:
            self._auxiliary_read_failed("configuration", err)
            if self.data is None:
                # Do not create entities from incomplete startup metadata.
                raise UpdateFailed(
                    f"Could not load SunRiser configuration: {err}"
                ) from err
        else:
            # Refresh firmware first so an upgrade cannot trigger a legacy DST write.
            await self._async_sync_dst()
        await self._async_refresh_wifi_mac(data)
        return data

    async def _async_refresh_wifi_mac(self, state: dict[str, Any]) -> None:
        """Read the WiFi address once; the module reports it some time after boot."""
        now = dt_util.utcnow()
        if (
            not self.wifi_mac_requested
            or self.wifi_mac is not None
            or not self._is_sunriser_10(state)
            or not self._firmware_at_least(1, 8)
            or (self._wifi_mac_retry_at is not None and now < self._wifi_mac_retry_at)
        ):
            return
        self._wifi_mac_retry_at = now + self._WIFI_MAC_RETRY
        try:
            self.wifi_mac = decode_wifi_mac(await self.async_get_firmware())
        except _READ_ERRORS as err:
            _LOGGER.debug("Could not read the WiFi MAC from %s: %s", self.host, err)

    # ------------------------------------------------------------------
    # Convenience helpers for entities
    # ------------------------------------------------------------------

    @property
    def pwm_count(self) -> int:
        return self.config.get("pwm_count") or 8

    def pwm_name(self, pwm_num: int) -> str:
        color_id = self.config.get(f"pwm#{pwm_num}#color") or ""
        return (
            self.config.get(f"pwm#{pwm_num}#name")
            or COLOR_NAMES.get(color_id)
            or f"PWM {pwm_num}"
        )

    def pwm_is_onoff(self, pwm_num: int) -> bool:
        return bool(self.config.get(f"pwm#{pwm_num}#onoff", False))

    def pwm_manager(self, pwm_num: int) -> int:
        """Return the manager integer for a PWM channel (0-3)."""
        return self.config.get(f"pwm#{pwm_num}#manager") or 0

    def pwm_max(self, pwm_num: int) -> int:
        """Channel maximum; 0 or unset means the full PWM range."""
        return self.config.get(f"pwm#{pwm_num}#max") or PWM_MAX

    @property
    def oldfade(self) -> bool:
        """The controller dims along its original fade curve."""
        return bool(self.config.get("oldfade"))

    def pwm_is_unused(self, pwm_num: int) -> bool:
        return not (self.config.get(f"pwm#{pwm_num}#color") or "")

    def pwm_value(self, pwm_num: int) -> int:
        """Current PWM value (0-1000) from latest state."""
        if self.data is None:
            return 0
        return self.data.get("pwms", {}).get(str(pwm_num)) or 0

    def weather_program_name(self, program_id: int | None) -> str | None:
        if program_id is None:
            return None
        return self.config.get(f"weather#setup#{program_id}#name") or None

    def sensor_name(self, rom: str) -> str:
        return self.config.get(f"sensors#sensor#{rom}#name") or rom

    def sensor_config_loaded(self, rom: str) -> bool:
        """Whether sensor naming, units and scaling have actually been fetched."""
        return all(
            f"sensors#sensor#{rom}#{key}" in self.config
            for key in ("name", "unit", "unitcomma")
        )

    def sensor_unit(self, rom: str) -> int:
        """0 = raw, 1 = celsius."""
        return self.config.get(f"sensors#sensor#{rom}#unit") or 0

    def sensor_unitcomma(self, rom: str) -> int:
        return self.config.get(f"sensors#sensor#{rom}#unitcomma") or 0

    def sensor_value(self, rom: str) -> float | None:
        """Decoded sensor reading, or None if unavailable."""
        if self.data is None or not self.sensor_config_loaded(rom):
            return None
        entry = self.data.get("sensors", {}).get(rom)
        if entry is None:
            return None
        raw = entry[1]
        comma = self.sensor_unitcomma(rom)
        return raw / (10**comma) if comma else float(raw)
