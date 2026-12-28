# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import date, datetime, timedelta
from itertools import zip_longest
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

from . import planning, settings
from .responses import (
    InvalidResponse,
    decode_config,
    decode_firmware,
    decode_state,
    decode_weather,
    decode_wifi_mac,
    has_moon_location,
)
from .retry import (
    BusyError,
    NotSentError,
    RetryBudget,
    async_retry_read,
    async_send_when_free,
    is_transient,
    single_attempt,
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
    MANAGER_FIXED,
    PWM_MAX,
)

_LOGGER = logging.getLogger(__name__)
_READ_ERRORS = (aiohttp.ClientError, TimeoutError, InvalidResponse)
_MSGPACK = {"Content-Type": "application/x-msgpack"}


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


def _content[T](
    decode: Callable[[bytes], T],
) -> Callable[[aiohttp.ClientResponse], Awaitable[T]]:
    """Decode the body of a successful response."""

    async def read(response: aiohttp.ClientResponse) -> T:
        response.raise_for_status()
        return decode(await response.read())

    return read


async def _acknowledged(response: aiohttp.ClientResponse) -> None:
    """Accept a command or a write the controller confirmed."""
    response.raise_for_status()


class SunRiserCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Coordinator that polls /state and holds device config.

    State and weather are read with every poll. Settings are read again when
    they are about five minutes old, and earlier when something suggests that
    they changed: see _async_refresh_config().
    """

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

        # Last known device configuration, and when each setting was read.
        self.config: dict[str, Any] = {}
        self._read_times = settings.ReadTimes()
        # A whole number of polls, so that settings never outlive the interval by
        # one more poll. Timers may fire slightly early, hence the margin.
        polls = max(1, self._SETTINGS_INTERVAL // scan_interval)
        self._settings_max_age: float = polls * scan_interval - self._TIMER_MARGIN
        # Uptime and local time of the last state read, to notice a restart.
        self._last_uptime: tuple[float, float] | None = None
        # Firmware version from the Server header of the last state read.
        self.reported_version: str | None = None

        # Number of consecutive poll failures. Entities only go unavailable
        # after this reaches _FAILURE_GRACE (3 missed check-ins).
        self._consecutive_failures: int = 0

        self._session: aiohttp.ClientSession | None = None
        self._closed = False
        # Serialize config reads through cache publication with config writes.
        self._config_lock = asyncio.Lock()
        # The controller serves one WiFi connection at a time, so requests take
        # turns. Waiting here does not count towards a request's own timeout.
        self._request_lock = asyncio.Lock()
        # Commands keep their order while one waits for the controller.
        self._command_lock = asyncio.Lock()
        # When a read was last answered, and a command last given up unsent.
        self._last_answer = self._last_not_sent = -math.inf
        self._retry_budget = RetryBudget()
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

        # Both values come from /firmware.mp. Only the address survives a reboot.
        # None means we have no firmware answer yet, False a legacy timer.
        self._moon_checks: bool | None = None
        self.wifi_mac: str | None = None
        self.wifi_mac_requested = False
        self._firmware_retry_at: datetime | None = None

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

        Prefer the HTTP agent's build name over the configuration's
        factory_version. Neither identifies the moonlight timer contract.
        """
        return self.reported_version or self.config.get("factory_version") or None

    def _firmware_at_least(self, *minimum: int) -> bool:
        """Compare the running release; unknown versions fail closed."""
        return settings.firmware_at_least(self.config, *minimum)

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
        """Result of the controller's own update check; None when it is switched off."""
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
        await self.async_request_refresh(with_settings=False)

    async def async_start_lighting_preview(self, minute: int) -> None:
        """Show the planners at one minute of today for the firmware's ten minutes.

        Starting again moves the preview and restarts its countdown.
        """
        self._require_lighting_preview()
        await self._async_put_state({"timewarp_at": minute})
        await self.async_request_refresh(with_settings=False)

    async def async_cancel_lighting_preview(self) -> None:
        """End a running preview and leave a time-lapse alone.

        The firmware has one stop command for both, so the current state is read
        first instead of trusting the last poll.
        """
        self._require_lighting_preview()
        if (await self.async_get_state()).get("timewarp_at") is not None:
            await self._async_put_state({"timewarp": 0})
        await self.async_request_refresh(with_settings=False)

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
        await self.async_request_refresh(with_settings=False)

    async def _async_put_state(self, command: dict[str, Any]) -> None:
        """PUT /state - send one immediate command.

        Flags must be integers 0/1; most reject a MessagePack boolean with a 500.
        """
        await self._async_send_once(
            "PUT",
            "/state",
            _acknowledged,
            body=msgpack.packb(command, use_bin_type=True),
        )

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    async def _async_request[T](
        self,
        method: str,
        path: str,
        consume: Callable[[aiohttp.ClientResponse], Awaitable[T]],
        *,
        body: bytes | None = None,
        timeout: float = 10,
    ) -> T:
        """Send one request, once. The caller holds the request lock."""
        try:
            async with self._get_session().request(
                method,
                f"{self.base_url}{path}",
                data=body,
                headers=None if body is None else _MSGPACK,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                return await consume(response)
        finally:
            # The connection closes in the next cycle of the event loop. Let
            # it, or the next request connects first and is turned away.
            await asyncio.sleep(0)

    async def _async_send_once[T](
        self,
        method: str,
        path: str,
        consume: Callable[[aiohttp.ClientResponse], Awaitable[T]],
        *,
        body: bytes | None = None,
        timeout: float = 10,
    ) -> T:
        """Send a command, a write or a GET with side effects, exactly once.

        After a lost answer nobody knows whether the controller carried it out,
        so it must not be repeated. It is sent right after a read was answered
        instead, when no other client has the connection. Reads can be repeated
        until then; without an answer the command is not sent at all.
        """
        now = time.monotonic()
        # Home Assistant sends the commands of a group one after the other. When
        # one of them has waited in vain, the next ones only check once.
        waited_in_vain = now - self._last_not_sent < self._SAME_GROUP
        give_up_at = now if waited_in_vain else now + self._COMMAND_PATIENCE

        async def send() -> T:
            async with self._request_lock:
                await self._async_check_free()
                return await self._async_request(
                    method, path, consume, body=body, timeout=timeout
                )

        async with self._command_lock:
            try:
                return await async_send_when_free(
                    send, lambda: time.monotonic() >= give_up_at
                )
            except NotSentError:
                self._last_not_sent = time.monotonic()
                raise

    async def _async_check_free(self) -> None:
        """Raise NotSentError unless the controller has time for a command now.

        Only a SunRiser 10 can be on WiFi, where it serves one connection at a
        time. GET /ok is its ping, which answers at once and changes nothing.
        """
        if (self.data or {}).get("sunriser", "10") != "10":
            return
        if time.monotonic() - self._last_answer < self._JUST_ANSWERED:
            return
        try:
            await self._async_request("GET", "/ok", _content(bytes), timeout=5)
        except (aiohttp.ClientError, TimeoutError) as err:
            if isinstance(err, aiohttp.ClientError) and is_transient(err):
                raise BusyError from err
            if not isinstance(err, aiohttp.ClientResponseError):
                raise NotSentError from err

    async def _async_read[T](
        self,
        method: str,
        path: str,
        consume: Callable[[aiohttp.ClientResponse], Awaitable[T]],
        *,
        body: bytes | None = None,
        timeout: float = 10,
    ) -> T:
        """Send a request without side effects, repeated while the controller is busy.

        Only for /ok, /state, /weather, /firmware.mp, /bootload.mp, /log, /errors
        and POST /. Other GET paths restart the controller or write to its card.
        """

        async def read() -> T:
            async with self._request_lock:
                result = await self._async_request(
                    method, path, consume, body=body, timeout=timeout
                )
                self._last_answer = time.monotonic()
                return result

        return await async_retry_read(read, self._retry_budget, lambda: self._closed)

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
            connector=aiohttp.TCPConnector(force_close=True, limit=1),
            trace_configs=[single_attempt()],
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
        """POST / - read config values for a single batch of keys."""
        return await self._async_read(
            "POST",
            "/",
            _content(decode_config),
            body=msgpack.packb(keys, use_bin_type=True),
        )

    async def _async_read_settings(
        self,
        wanted: Callable[[dict[str, Any]], Iterable[str]],
        max_age: float,
    ) -> bool:
        """Read the wanted settings that are unread or too old, then publish them.

        Returns whether anything was read. The caller holds the config lock.

        ``wanted`` names the settings for a given configuration. It is asked again
        after each answer, because an answer can bring up more of them: a channel
        that was put into use, a newer firmware, another weekly program. All
        answers are published together, so no entity is created from a channel
        whose type is not known yet. After a failure nothing is published, and
        what was read counts as unread, so that the next poll reads it again.
        """
        revision = self._read_times.revision
        fresh: dict[str, Any] = {}
        read_at: dict[str, float] = {}
        while True:
            view = {**self.config, **fresh}
            candidates = [
                *self._read_times.due(wanted(view), max_age),
                *settings.reassigned_channel_keys(self.config, view, read_at),
            ]
            keys = [key for key in dict.fromkeys(candidates) if key not in read_at]
            if not keys:
                break
            started = time.monotonic()
            try:
                fresh.update(await self.async_get_config(keys))
            except _READ_ERRORS:
                self._read_times.forget(*read_at)
                raise
            read_at.update(dict.fromkeys(keys, started))
        if not read_at:
            return False
        if revision == self._read_times.revision:
            self._read_times.mark(read_at)
        self._publish_config(fresh)
        return True

    async def _async_read_settings_now(
        self, wanted: Callable[[dict[str, Any]], Iterable[str]], max_age: float
    ) -> None:
        """Read settings between two polls and show the entities what changed."""
        if not self._read_times.due(wanted(self.config), max_age):
            return
        async with self._config_lock:
            before = {**self.config, "time": None}  # The controller's clock.
            await self._async_read_settings(wanted, max_age)
            changed = {**self.config, "time": None} != before
        if changed:
            self.async_update_listeners()

    async def async_confirm_channel(
        self, channel: int, *, onoff: bool | None = None
    ) -> None:
        """Check a channel's settings before sending it something based on them.

        Someone may have connected something else to the channel, or changed how
        it dims, since they were read. Without an answer the last known settings
        are used, as they are for a command right after a poll. ``onoff`` is the
        type the caller needs; without it, the type must not have changed.
        """
        prefix = f"pwm#{channel}#"
        keys = (f"{prefix}color", f"{prefix}onoff", f"{prefix}manager", "oldfade")
        expected = self.pwm_is_onoff(channel) if onoff is None else onoff
        latest = self.config

        def wanted(view: dict[str, Any]) -> Iterable[str]:
            nonlocal latest
            latest = view  # Includes answers that are not published yet.
            return keys

        incomplete = False
        try:
            await self._async_read_settings_now(wanted, self._COMMAND_MAX_AGE)
        except _READ_ERRORS as err:
            _LOGGER.debug("Could not check channel %d before use: %s", channel, err)
            # The first answer may have shown a change whose details are missing.
            incomplete = any(latest.get(key) != self.config.get(key) for key in keys)
        if (
            incomplete
            or self.pwm_is_unused(channel)
            or self.pwm_is_onoff(channel) != expected
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="channel_changed",
                translation_placeholders={"channel": str(channel)},
            )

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
        try:
            await self._async_send_once(
                "PUT",
                "/",
                _acknowledged,
                body=msgpack.packb(payload, use_bin_type=True),
            )
        finally:
            # Read them back with the next poll. A write that failed on the way
            # may still have been stored, in part or completely.
            self._read_times.forget(*payload)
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

    def _planning_snapshot(self, day: int | None) -> dict[str, Any]:
        """Today's schedule of every channel in use, from the settings just read."""
        library = {
            profile["id"]: profile["name"]
            for profile in planning.profiles(self.config.get("programs#web"))
        }
        channels: list[dict[str, Any]] = []
        for channel in range(1, self.pwm_count + 1):
            if self.pwm_is_unused(channel):
                continue
            manager = self.pwm_manager(channel)
            program: int | None = None
            program_name: str | None = None
            curve: list[dict[str, Any]] = []
            if manager == 1:
                curve = planning.markers(
                    self.config.get(f"dayplanner#marker#{channel}")
                )
            elif manager == 2:
                program = planning.program_today(
                    self.config.get(f"weekplanner#programs#{channel}"), day
                )
                setup = f"programs#setup#{program}"
                if program in library and not self.config.get(f"{setup}#deleted"):
                    program_name = library[program]
                    curve = planning.markers(self.config.get(f"{setup}#marker"))
            channels.append(
                {
                    "pwm": channel,
                    "name": self.pwm_name(channel),
                    "color_id": self.config[f"pwm#{channel}#color"],
                    "manager": manager,
                    "markers": curve,
                    "program_id": program,
                    "program_name": program_name,
                    "fixed": self.config.get(f"pwm#{channel}#fixed") or 0,
                }
            )
        return {"channels": channels, "weekday": day}

    async def async_get_planning(self) -> dict[str, Any]:
        """Schedules for the Day Planner card, shared by cards that ask together."""
        now = dt_util.utcnow()
        await self._async_read_settings_now(
            lambda config: settings.planning_keys(config, self.pwm_count, now),
            self._PLANNING_MAX_AGE,
        )
        return self._planning_snapshot(planning.weekday(self.config, now))

    @callback
    def update_config_cache(self, params: dict[str, Any]) -> None:
        """Apply a configuration write only after the controller acknowledges it."""
        self.config.update(params)
        self.async_update_listeners()

    async def async_get_state(self) -> dict[str, Any]:
        """GET /state - returns PWM values, sensor readings, uptime, etc."""

        async def consume(response: aiohttp.ClientResponse) -> dict[str, Any]:
            state = await _content(decode_state)(response)
            version = _server_version(response.headers.get("Server"))
            if self.reported_version not in (None, version):
                self._forget_firmware()
            elif self.reported_version != version:
                self._forget_capabilities()
            self.reported_version = version
            return state

        return await self._async_read("GET", "/state", consume)

    async def async_get_weather(self) -> list[Any]:
        """GET /weather - returns per-channel weather simulation state.

        The response is a msgpack stream whose first object is a list with one
        entry per PWM channel.  Each entry is either None (no weather program
        assigned) or a dict with keys such as weather_program_id, clouds_state,
        cloudticks, clouds_next_state_tick, rainfront_start, rainfront_length,
        rainmins, rain_next_tick, moon_state, moon_next_state_tick. Firmware
        1.008 adds clouds_dim and clouds_dim_max. With moon_location version 1,
        moon_next_state_tick schedules a check that can leave moon_state unchanged.

        rainfront_start is non-zero exactly while a rain front is running.
        rainmins and cloudticks are the day's budget (the whole budget since
        1.007, what is left of it before) and say nothing about current weather.
        """
        return await self._async_read("GET", "/weather", _content(decode_weather))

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
            await self._async_read_settings_now(
                lambda _: ["factory_version"], self._COMMAND_MAX_AGE
            )
            if self.firmware_handles_dst:
                return
            await self.async_set_config({"summertime": 1 if is_dst else 0})
        except _READ_ERRORS as err:
            _LOGGER.warning("Could not sync DST to device: %s", err)
        else:
            self._last_known_dst = is_dst

    async def async_set_pwms(self, pwm_values: dict[str, int]) -> None:
        """PUT /state - set PWM channels immediately.

        Values are 0-1000. Note: if a program is running, it will resume
        control after ~1 minute. Use async_set_config with dayplanner keys
        for persistent changes.
        """
        try:
            await self._async_put_state({"pwms": pwm_values})
        finally:
            # In fixed mode the controller stores the value as pwm#X#fixed.
            self._read_times.forget(
                *(
                    f"pwm#{channel}#fixed"
                    for channel in pwm_values
                    if self.pwm_manager(int(channel)) == MANAGER_FIXED
                )
            )

    async def async_check_ok(self) -> bool:
        """GET /ok - returns True if device responds with 'OK'."""
        try:
            body = await self._async_read("GET", "/ok", _content(bytes), timeout=5)
            return body.strip() == b"OK"
        except Exception:
            return False

    async def async_reboot(self) -> None:
        """GET /reboot - initiate a device reboot."""
        await self._async_send_once("GET", "/reboot", _acknowledged)

    async def async_get_factory_backup(self) -> bytes:
        """GET /factorybackup - download configuration preserved by a factory reset.

        The controller writes the file before it sends it: not repeated.
        """
        return await self._async_send_once(
            "GET", "/factorybackup", _content(bytes), timeout=30
        )

    async def async_get_firmware(self) -> bytes:
        """GET /firmware.mp - download firmware info as msgpack bytes."""
        return await self._async_read(
            "GET", "/firmware.mp", _content(bytes), timeout=30
        )

    async def async_get_bootload(self) -> bytes:
        """GET /bootload.mp - download bootloader info as msgpack bytes."""
        return await self._async_read(
            "GET", "/bootload.mp", _content(bytes), timeout=30
        )

    async def async_factory_reset(self) -> None:
        """DELETE / - reset all device configuration to factory defaults.

        The controller keeps running, so nothing else tells that every setting
        changed.
        """
        try:
            await self._async_send_once("DELETE", "/", _acknowledged)
        finally:
            self._read_times.forget_all()

    async def async_get_backup(self) -> bytes:
        """GET /backup - download complete device configuration as msgpack bytes.

        The controller writes the file before it sends it: not repeated.
        """
        return await self._async_send_once(
            "GET", "/backup", _content(bytes), timeout=30
        )

    async def async_restore(self, data: bytes) -> None:
        """PUT /restore - restore device configuration from msgpack backup bytes.

        Since firmware 1.007 the controller restarts after applying it.
        """
        try:
            await self._async_send_once(
                "PUT", "/restore", _acknowledged, body=data, timeout=30
            )
        finally:
            self._read_times.forget_all()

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

        async def consume(response: aiohttp.ClientResponse) -> str:
            if response.status == 404:
                return ""
            response.raise_for_status()
            return await response.text()

        return await self._async_read("GET", f"/{path}", consume)

    async def async_get_dayplanner(self, pwm: int) -> list[DayplannerMarker]:
        """The dayplanner schedule of a PWM channel, read again if it is a minute old.

        Without an answer from the controller the last known schedule is returned.

        Returns a list of markers in the form [{"time": "HH:MM", "percent": N}, ...],
        sorted by time. Returns an empty list if no schedule is set.
        """
        keys = (f"dayplanner#marker#{pwm}", f"pwm#{pwm}#name", f"pwm#{pwm}#color")
        try:
            await self._async_read_settings_now(lambda _: keys, self._COMMAND_MAX_AGE)
        except _READ_ERRORS as err:
            _LOGGER.debug("Could not read the day planner of channel %d: %s", pwm, err)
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
        programs = f"weekplanner#programs#{pwm}"
        keys = (programs, f"pwm#{pwm}#name", f"pwm#{pwm}#color")
        await self._async_read_settings_now(lambda _: keys, 0)
        flat: list[Any] = self.config.get(programs) or []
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

    _BASE_CONFIG_KEYS: list[str] = list(settings.BASE_KEYS)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    async def async_load_device_config(self) -> None:
        """Read the controller identity and channel count during setup."""
        async with self._config_lock:
            await self._async_read_settings(lambda _: self._BASE_CONFIG_KEYS, 0)
        self._auxiliary_read_succeeded("configuration")

    @callback
    def _publish_config(self, fresh: dict[str, Any]) -> None:
        """Publish config and keep the firmware registry and DST helper current."""
        if not fresh.get("pwm_count"):
            # Some controllers omit their channel count from configuration; the
            # count found in their state must not be lost.
            fresh.pop("pwm_count", None)
        if "factory_version" in fresh and fresh["factory_version"] != self.config.get(
            "factory_version"
        ):
            self._forget_capabilities()
        self.config.update(fresh)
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
        """Read the settings behind the entities that are due with this poll.

        Mostly none are. All of them are read about every five minutes, and with
        the next poll after a restart, an outage, a restored backup or a factory
        reset. New probes and weather programs, and settings that Home Assistant
        just wrote, are read by themselves.
        """
        found = self.config.get("pwm_count") or len(data.get("pwms", {})) or 8
        async with self._config_lock:
            read = await self._async_read_settings(
                lambda config: settings.entity_keys(
                    config, data, config.get("pwm_count") or found
                ),
                self._settings_max_age,
            )
            self.config["pwm_count"] = self.config.get("pwm_count") or found
        if read:
            self._auxiliary_read_succeeded("configuration")

    async def async_request_refresh(self, *, with_settings: bool = True) -> None:
        """Poll soon, and read all settings again unless told otherwise.

        Home Assistant asks for this when a user or an automation updates an
        entity. Our own commands only change the state, so they leave settings out.
        """
        if with_settings:
            self._read_times.forget_all()
        await super().async_request_refresh()

    # ------------------------------------------------------------------
    # Coordinator update
    # ------------------------------------------------------------------

    _FAILURE_GRACE = 3
    # Ages in seconds after which settings are read again: with a poll, before a
    # command or an answer that depends on them, and for the Day Planner card.
    _SETTINGS_INTERVAL = 300
    _COMMAND_MAX_AGE = 60
    _PLANNING_MAX_AGE = 10
    # Seconds a command may wait for the controller, behind other commands too;
    # for how long after an answer nobody else can have connected; and how close
    # together the commands of one group are.
    _COMMAND_PATIENCE = 10
    _JUST_ANSWERED = 0.1
    _SAME_GROUP = 1
    _TIMER_MARGIN = 2
    # The controller's clock and ours may differ this much between two polls.
    _UPTIME_TOLERANCE = 15
    _FIRMWARE_RETRY = timedelta(minutes=10)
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
            self._forget_firmware()
        # Repairs persist across coordinator reloads; the counter does not.
        async_delete_issue(self.hass, DOMAIN, f"device_unreachable_{self.entry_id}")
        self._consecutive_failures = 0
        self._last_state_refresh_succeeded = True
        self._last_successful_read["state"] = dt_util.utcnow()
        self._check_uptime(state)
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

    def _check_uptime(self, state: dict[str, Any]) -> None:
        """Read all settings again when the uptime does not continue the last one.

        The controller restarted, perhaps with other firmware or a restored
        backup, or Home Assistant itself was suspended.
        """
        uptime = state.get("uptime")
        now = time.monotonic()
        if uptime is not None and self._last_uptime is not None:
            expected = self._last_uptime[0] + now - self._last_uptime[1]
            if (
                uptime < self._last_uptime[0]
                or abs(uptime - expected) > self._UPTIME_TOLERANCE
            ):
                self._forget_firmware()
        self._last_uptime = None if uptime is None else (uptime, now)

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
            self._check_weather_programs(data.get("weather") or [], weather)
            data["weather"] = weather
            self._auxiliary_read_succeeded("weather")
        return data

    def _check_weather_programs(self, before: list[Any], after: list[Any]) -> None:
        """Read the weather assignment again of channels that run another program."""
        programs = [
            [
                None if channel is None else channel.get("weather_program_id")
                for channel in weather
            ]
            for weather in (before, after)
        ]
        for channel, (old, new) in enumerate(zip_longest(*programs), 1):
            if old != new:
                self._read_times.forget("weather#web", f"pwm#{channel}#weather")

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
        await self._async_refresh_firmware(data)
        return data

    def _forget_capabilities(self) -> None:
        self._moon_checks = None
        self._firmware_retry_at = None

    def _forget_firmware(self) -> None:
        """A new build can report exactly the same version as its predecessor."""
        self._read_times.forget_all()
        self._forget_capabilities()

    async def _async_refresh_firmware(self, data: dict[str, Any]) -> None:
        """Share a single identity read across all weather channels and WiFi."""
        moon_timer = any(
            channel and "moon_next_state_tick" in channel for channel in data["weather"]
        )
        fresh_timer = moon_timer and not self._auxiliary_failures["weather"]
        need_mac = (
            self.wifi_mac_requested
            and self.wifi_mac is None
            and self._is_sunriser_10(data)
            and self._firmware_at_least(1, 8)
        )
        if need_mac or (fresh_timer and self._moon_checks is None):
            await self._async_read_firmware_info(data)

        # Publish the interpretation with the reading. Never use a retained tick
        # with a new boot's clock or a different firmware's capabilities.
        if moon_timer:
            data["_moon_checks"] = self._moon_checks if fresh_timer else None
        else:
            data.pop("_moon_checks", None)

    async def _async_read_firmware_info(self, data: dict[str, Any]) -> None:
        now = dt_util.utcnow()
        if self._firmware_retry_at is not None and now < self._firmware_retry_at:
            return
        self._firmware_retry_at = now + self._FIRMWARE_RETRY
        try:
            info = decode_firmware(await self.async_get_firmware())
            self._moon_checks = has_moon_location(info)
            if self._is_sunriser_10(data) and self.wifi_mac is None:
                self.wifi_mac = decode_wifi_mac(info)
        except _READ_ERRORS as err:
            _LOGGER.debug(
                "Could not read firmware information from %s: %s", self.host, err
            )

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
