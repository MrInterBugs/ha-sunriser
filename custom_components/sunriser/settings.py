# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
"""Which controller settings are read, and how long ago that was.

Reading all settings keeps the only connection of a SunRiser 10 busy for about
two seconds, against a tenth of a second for its state and weather. Settings are
therefore kept and read again by age, not with every poll.
"""

from __future__ import annotations

import math
import time
from collections.abc import Container, Iterable
from datetime import datetime
from typing import Any

from . import planning
from .responses import InvalidResponse

MAX_CHANNELS = 10

BASE_KEYS = (
    "name",
    "model",
    "model_id",
    "pwm_count",
    "hostname",
    "factory_version",
    "save_version",
)


class ReadTimes:
    """When each setting was last read. A setting without a time is unread."""

    def __init__(self) -> None:
        self._read_at: dict[str, float] = {}
        # Changes whenever settings are declared unread, so that a read that was
        # already under way does not count as newer than the reason for it.
        self.revision = 0

    def mark(self, read_at: dict[str, float]) -> None:
        self._read_at.update(read_at)

    def forget(self, *keys: str) -> None:
        if keys:
            self.revision += 1
        for key in keys:
            self._read_at.pop(key, None)

    def forget_all(self) -> None:
        self.revision += 1
        self._read_at.clear()

    def due(self, keys: Iterable[str], max_age: float) -> list[str]:
        """The keys to read: all once one is ``max_age`` seconds old, else unread ones.

        Reading all of them together keeps settings that were read at different
        times from falling due one after another, each with its own request.
        """
        now = time.monotonic()
        ages = {key: now - self._read_at.get(key, -math.inf) for key in keys}
        if any(max_age <= age < math.inf for age in ages.values()):
            return list(ages)
        return [key for key, age in ages.items() if age == math.inf]


def firmware_at_least(config: dict[str, Any], *minimum: int) -> bool:
    """Compare the configured release; unknown versions fail closed.

    factory_version is the release, 1.008 for both builds of it, so the Rust
    build gets the same features.
    """
    release = config.get("factory_version") or ""
    try:
        return tuple(int(part) for part in release.split(".")) >= minimum
    except ValueError:
        return False


def channel_keys(config: dict[str, Any], channel: int) -> list[str]:
    """Everything the entities of one channel need.

    A channel without a color is unused and has no entities, so only its color
    is read, which tells when it is put into use.
    """
    color = f"pwm#{channel}#color"
    if color in config and not config[color]:
        return [color]
    keys = [
        f"pwm#{channel}#{key}"
        for key in ("name", "onoff", "max", "color", "manager", "fixed")
    ]
    keys.append(f"dayplanner#marker#{channel}")
    if firmware_at_least(config, 1, 6):
        keys.extend(f"pwm#{channel}#{key}" for key in ("service", "nomaint", "weather"))
    return keys


def reassigned_channel_keys(
    old: dict[str, Any], new: dict[str, Any], read: Container[str]
) -> list[str]:
    """Everything about the channels that the settings just read put to another use.

    A color says what is connected. When it changes, nothing else known about
    the channel can be trusted, least of all whether it is a light or a switch.
    """
    keys: list[str] = []
    for channel in range(1, MAX_CHANNELS + 1):
        color = f"pwm#{channel}#color"
        if color in read and new.get(color) and new[color] != old.get(color):
            keys.extend(channel_keys(new, channel))
    return keys


def entity_keys(
    config: dict[str, Any], state: dict[str, Any], pwm_count: int
) -> list[str]:
    """All settings behind the entities, as far as ``config`` tells them."""
    keys = [*BASE_KEYS, "oldfade"]
    if firmware_at_least(config, 1, 6):
        keys.extend(("service_timeout", "service_value", "weather#web"))
    if firmware_at_least(config, 1, 8):
        keys.append("ignoreupgrade")
    status_led = state.get("sunriser") == "10" and firmware_at_least(config, 1, 8)
    if status_led:
        keys.append("updateled")
    for channel in range(1, pwm_count + 1):
        keys.extend(channel_keys(config, channel))
    probes: dict[str, Any] = state.get("sensors") or {}
    for rom in probes:
        keys.extend(
            f"sensors#sensor#{rom}#{key}" for key in ("name", "unit", "unitcomma")
        )
        if status_led:
            keys.append(f"sensors#sensor#{rom}#statusled")
    weather: list[dict[str, Any] | None] = state.get("weather") or []
    program_ids: set[int] = {
        channel["weather_program_id"]
        for channel in weather
        if channel is not None and channel.get("weather_program_id") is not None
    }
    keys.extend(f"weather#setup#{pid}#name" for pid in sorted(program_ids))
    return keys


def planning_keys(config: dict[str, Any], pwm_count: int, now: datetime) -> list[str]:
    """What the Day Planner card shows: today's schedule of each used channel."""
    keys = ["tz"]
    if not config.get("tz"):
        keys.extend(("gmtoff", "summertime"))
    weekly = False
    today = planning.weekday(config, now)
    for channel in range(1, pwm_count + 1):
        color, manager = f"pwm#{channel}#color", f"pwm#{channel}#manager"
        keys.append(color)
        if color in config and not config[color]:
            continue
        keys.extend((f"pwm#{channel}#name", manager))
        mode = (config[manager] or 0) if manager in config else None
        if mode in (1, None):
            keys.append(f"dayplanner#marker#{channel}")
        if mode in (3, None):
            keys.append(f"pwm#{channel}#fixed")
        if mode in (2, None):
            weekly = True
            week = f"weekplanner#programs#{channel}"
            keys.append(week)
            try:
                program = planning.program_today(config.get(week), today)
            except InvalidResponse:
                program = None  # Read again below; reported if still invalid.
            if program:
                keys.extend(
                    f"programs#setup#{program}#{key}" for key in ("marker", "deleted")
                )
    if weekly:
        keys.append("programs#web")
    return list(dict.fromkeys(keys))
