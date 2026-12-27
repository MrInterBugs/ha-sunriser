# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
"""Validate consumed firmware fields before publishing a response.

Missing optional fields and unknown fields are retained. A bad known field rejects
its entire response so callers can keep the last valid snapshot. A field that only
feeds one optional value is discarded instead, so that value becomes unknown and
the rest of the controller stays available.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, TypeGuard, cast

import msgpack


class InvalidResponse(ValueError):
    """The controller returned malformed MessagePack or an unusable field."""


def _decode(body: bytes, *, stream: bool = False) -> Any:
    try:
        return msgpack.unpackb(body, raw=False, strict_map_key=False)
    except msgpack.ExtraData as err:
        if stream:
            # /weather intentionally uses only the first object.
            return getattr(err, "unpacked")
        raise InvalidResponse("Unexpected trailing MessagePack data") from err
    except (ValueError, TypeError) as err:
        raise InvalidResponse("Malformed MessagePack response") from err


def _is_mapping(value: object) -> TypeGuard[dict[Any, Any]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[Any]]:
    return isinstance(value, list)


def _mapping(value: Any, field: str) -> dict[str, Any]:
    if not _is_mapping(value) or any(not isinstance(k, str) for k in value):
        raise InvalidResponse(f"{field} must be a mapping with text keys")
    return cast(dict[str, Any], value)


def _number(value: Any, field: str, *, integer: bool = False) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or (integer and not isinstance(value, int))
    ):
        raise InvalidResponse(
            f"{field} must be a finite {'integer' if integer else 'number'}"
        )


def _flag(value: Any, field: str) -> None:
    if type(value) not in (bool, int) or value not in (0, 1):
        raise InvalidResponse(f"{field} must be a boolean or 0/1")


def _percentage(value: Any, field: str) -> None:
    _number(value, field)
    if not 0 <= value <= 100:
        raise InvalidResponse(f"{field} must be a percentage")


def _activity(value: Any, field: str) -> None:
    if not isinstance(value, bool):
        _number(value, field)


def _discard_invalid(
    values: dict[str, Any], check: Callable[[Any, str], None], *fields: str
) -> None:
    for field in fields:
        if values.get(field) is not None:
            try:
                check(values[field], field)
            except InvalidResponse:
                del values[field]


def decode_state(body: bytes) -> dict[str, Any]:
    state = _mapping(_decode(body), "state")
    for field in ("uptime", "service_mode", "timewarp", "service_left"):
        if state.get(field) is not None:
            _number(state[field], field)
    if state.get("blackout") is not None:
        _flag(state["blackout"], "blackout")
    _discard_invalid(state, _number, "tick", "timewarp_at_left")
    _discard_invalid(state, _flag, "thunder", "firmware_new")
    # Rejected like the other mode fields: without it a preview looks like a
    # time-lapse.
    if state.get("timewarp_at") is not None:
        _number(state["timewarp_at"], "timewarp_at", integer=True)
        if not 0 <= state["timewarp_at"] < 1440:
            raise InvalidResponse("timewarp_at must be a minute of the day")
    if "pwms" in state:
        pwms = state["pwms"]
        if not _is_mapping(pwms) or len(pwms) > 10:
            raise InvalidResponse("pwms must be a channel mapping")
        normalized: dict[str, Any] = {}
        for key, value in pwms.items():
            if type(key) not in (str, int) or str(key) not in {
                str(i) for i in range(1, 11)
            }:
                raise InvalidResponse("Invalid PWM channel identifier")
            if str(key) in normalized:
                raise InvalidResponse("Duplicate PWM channel identifier")
            _number(value, f"pwms.{key}")
            # Firmware 1.006 can report 1024, observed on a running controller.
            # Readback is distinct from the 0-1000 command/brightness scale.
            if not 0 <= value <= 1024:
                raise InvalidResponse("PWM readback must be between 0 and 1024")
            normalized[str(key)] = value
        state["pwms"] = normalized
    if "sensors" in state:
        for rom, reading in _mapping(state["sensors"], "sensors").items():
            if reading is None:
                continue  # Disconnected probe.
            if not _is_list(reading) or len(reading) < 2:
                raise InvalidResponse(f"sensors.{rom} must contain type and reading")
            _number(reading[1], f"sensors.{rom}.reading")
    return state


def decode_config(body: bytes) -> dict[str, Any]:
    config = _mapping(_decode(body), "configuration")
    _discard_invalid(
        config,
        _flag,
        "ignoreupgrade",
        "updateled",
        *(key for key in list(config) if key.endswith("#statusled")),
    )
    for key, value in config.items():
        if value is None:
            continue  # Unset configuration values are normal.
        if key in ("weather#web", "programs#web"):
            from .planning import profiles

            profiles(value)
        elif key.startswith("programs#setup#") and key.endswith("#marker"):
            from .planning import markers

            markers(value)
        elif key == "pwm_count":
            _number(value, key, integer=True)
            if not 1 <= value <= 10:
                raise InvalidResponse("pwm_count must be between 1 and 10")
        elif key in (
            "name",
            "model",
            "hostname",
            "factory_version",
            "save_version",
        ) or (
            key.startswith(("pwm#", "sensors#sensor#", "weather#setup#"))
            and key.rsplit("#", 1)[-1] in ("name", "color")
        ):
            if not isinstance(value, str):
                raise InvalidResponse(f"{key} must be text")
        elif (
            key.startswith(("pwm#", "sensors#sensor#"))
            and key.rsplit("#", 1)[-1]
            in ("max", "manager", "fixed", "unit", "unitcomma", "service", "weather")
            or key in ("service_timeout", "service_value")
        ):
            _number(value, key, integer=True)
        elif (
            key.startswith("pwm#") and key.rsplit("#", 1)[-1] in ("onoff", "nomaint")
        ) or (key.startswith("programs#setup#") and key.endswith("#deleted")):
            _flag(value, key)
        elif key.startswith(("dayplanner#marker#", "weekplanner#programs#")):
            if not _is_list(value):
                raise InvalidResponse(f"{key} must be a list")
            for item in value:
                if item is not None:
                    _number(item, key, integer=True)
    return config


def decode_weather(body: bytes) -> list[dict[str, Any] | None]:
    weather = _decode(body, stream=True)
    if not _is_list(weather) or len(weather) > 10:
        raise InvalidResponse("weather must be a list of channels")
    for channel in weather:
        if channel is None:
            continue
        channel = _mapping(channel, "weather channel")
        for key in (
            "weather_program_id",
            "rainmins",
            "clouds_next_state_tick",
            "rain_next_tick",
            "thunder_next_state_tick",
            "moon_next_state_tick",
        ):
            if channel.get(key) is not None:
                _number(channel[key], key, integer=key == "weather_program_id")
        _discard_invalid(
            channel,
            _number,
            "rainfront_start",
            "rainfront_length",
            "stormfront_start",
            "stormfront_length",
            "cloudticks",
        )
        _discard_invalid(
            channel, _activity, "clouds_state", "thunder_state", "moon_state"
        )
        _discard_invalid(channel, _percentage, "clouds_dim", "clouds_dim_max")
    return cast(list[dict[str, Any] | None], weather)


def decode_firmware(body: bytes) -> dict[str, Any]:
    """Read the identity map shared by weather and WiFi diagnostics."""
    return _mapping(_decode(body), "firmware information")


def has_moon_location(info: dict[str, Any]) -> bool:
    """Only protocol version 1 gives moon_next_state_tick its check semantics."""
    capabilities = info.get("capabilities")
    if not _is_mapping(capabilities):
        return False
    version = capabilities.get("moon_location")
    return type(version) is int and version == 1


def decode_wifi_mac(info: dict[str, Any]) -> str | None:
    """The WiFi module's address from /firmware.mp, absent until it is known."""
    mac = info.get("wifi_mac")
    if mac is None:
        return None
    if (
        not _is_list(mac)
        or len(mac) != 6
        or any(type(part) is not int or not 0 <= part <= 255 for part in mac)
    ):
        raise InvalidResponse("wifi_mac must contain six bytes")
    return ":".join(f"{part:02x}" for part in mac)
