# SPDX-License-Identifier: GPL-3.0-or-later
"""Every request that changes something on the controller."""

from collections.abc import Awaitable, Callable
from typing import Any

from custom_components.sunriser.coordinator import SunRiserCoordinator

type Operation = Callable[[SunRiserCoordinator], Awaitable[Any]]

# Method, path and the call that sends it. Three of these are GET requests:
# /reboot restarts the controller, which also writes the backups to its SD card
# before it sends them.
SIDE_EFFECTS: dict[str, tuple[str, str, Operation]] = {
    "config": ("put", "", lambda c: c.async_set_config({"name": "x"})),
    "pwms": ("put", "state", lambda c: c.async_set_pwms({"1": 5})),
    "maintenance": ("put", "state", lambda c: c.async_set_service_mode(True)),
    "time-lapse": ("put", "state", lambda c: c.async_set_timewarp(True)),
    "blackout": ("put", "state", lambda c: c.async_set_blackout(True)),
    "thunderstorm": ("put", "state", lambda c: c.async_set_thunderstorm(True)),
    "preview": ("put", "state", lambda c: c.async_start_lighting_preview(5)),
    "restore": ("put", "restore", lambda c: c.async_restore(b"x")),
    "factory-reset": ("delete", "", lambda c: c.async_factory_reset()),
    "reboot": ("get", "reboot", lambda c: c.async_reboot()),
    "backup": ("get", "backup", lambda c: c.async_get_backup()),
    "factory-backup": (
        "get",
        "factorybackup",
        lambda c: c.async_get_factory_backup(),
    ),
}
