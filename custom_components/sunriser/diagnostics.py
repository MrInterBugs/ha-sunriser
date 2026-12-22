# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .coordinator import SunRiserCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: SunRiserCoordinator = entry.runtime_data
    return {
        "config_entry": dict(entry.data),
        "coordinator_config": coordinator.config,
        "reported_version": coordinator.reported_version,
        "coordinator_state": coordinator.data,
        # Shows only whether the address was read; it identifies the device.
        "wifi_mac": REDACTED if coordinator.wifi_mac else None,
        "last_update_success": coordinator.last_update_success,
    }
