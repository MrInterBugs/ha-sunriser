# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Aedan Lawrence <aedan@mrinterbugs.uk>
# HA entity mixins override cached_property descriptors.
# pyright: reportIncompatibleVariableOverride=false
"""Firmware 1.008 entities shared by the entity platforms.

Both boards report a fixed-time lighting preview and the result of the
controller's own update check. The status LED options and the WiFi address exist
on the SunRiser 10 only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor import BinarySensorDeviceClass  # type: ignore[attr-defined]  # Not re-exported since HA 2026.10; kept for older releases.
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import SunRiserCoordinator

Firmware1008Platform = Literal["binary_sensor", "sensor", "switch"]


class Firmware1008Entity(CoordinatorEntity[SunRiserCoordinator]):
    """Stable identity, unavailable while the controller lacks the feature."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: SunRiserCoordinator, key: str, unique_suffix: str
    ) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.entry_id}_{unique_suffix}"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.supports_lighting_preview


class SunRiserLightingPreviewSensor(Firmware1008Entity, BinarySensorEntity):
    """A fixed-time preview is running; the previewed time is an attribute."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: SunRiserCoordinator) -> None:
        super().__init__(coordinator, "lighting_preview", "lighting_preview")

    @property
    def is_on(self) -> bool:
        return self.coordinator.preview_minute is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        minute = self.coordinator.preview_minute
        return {
            "preview_time": (
                None if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"
            )
        }


class SunRiserPreviewEndSensor(Firmware1008Entity, SensorEntity):
    """Estimated end of the preview from the last reported countdown."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    # Unknown except during a preview; disabled like the maintenance end time.
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: SunRiserCoordinator) -> None:
        super().__init__(
            coordinator, "lighting_preview_ends_at", "lighting_preview_ends_at"
        )

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.preview_ends_at


class SunRiserFirmwareUpdateSensor(Firmware1008Entity, BinarySensorEntity):
    """The controller found newer firmware; it never installs anything itself."""

    _attr_device_class = BinarySensorDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SunRiserCoordinator) -> None:
        super().__init__(
            coordinator, "firmware_update_available", "firmware_update_available"
        )

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.firmware_update_available


class SunRiser10Entity(Firmware1008Entity):
    """Optional SunRiser 10 entity, disabled until the user wants it."""

    _attr_entity_registry_enabled_default = False

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.supports_status_led_options


class SunRiserWifiMacSensor(SunRiser10Entity, SensorEntity):
    """Address of the WiFi module, cached from the shared firmware information."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SunRiserCoordinator) -> None:
        super().__init__(coordinator, "wifi_mac", "wifi_mac")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.wifi_mac_requested = True

    @property
    def native_value(self) -> str | None:
        return self.coordinator.wifi_mac


class SunRiserStatusLedSwitch(SunRiser10Entity, SwitchEntity):
    """A saved option that lets the status LED blink for one kind of warning."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: SunRiserCoordinator,
        key: str,
        unique_suffix: str,
        config_key: str,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        super().__init__(coordinator, key, unique_suffix)
        self._config_key = config_key
        self._attr_translation_placeholders = placeholders or {}

    @property
    def is_on(self) -> bool | None:
        # An option that was never saved is reported as None and is off. The key
        # is missing when the controller only ever sent an unusable value.
        if self._config_key not in self.coordinator.config:
            return None
        return bool(self.coordinator.config[self._config_key])

    async def async_turn_on(self, **kwargs: object) -> None:
        await self.coordinator.async_set_config({self._config_key: True})

    async def async_turn_off(self, **kwargs: object) -> None:
        await self.coordinator.async_set_config({self._config_key: False})


def _firmware_update_led(coordinator: SunRiserCoordinator) -> SunRiserStatusLedSwitch:
    return SunRiserStatusLedSwitch(
        coordinator, "firmware_update_led", "firmware_update_led", "updateled"
    )


def _temperature_warning_led(
    coordinator: SunRiserCoordinator, rom: str
) -> SunRiserStatusLedSwitch:
    return SunRiserStatusLedSwitch(
        coordinator,
        "temperature_warning_led",
        f"sensor_{rom}_warning_led",
        f"sensors#sensor#{rom}#statusled",
        {"sensor": coordinator.sensor_name(rom)},
    )


def setup_firmware_1008_entities(
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: Firmware1008Platform,
) -> None:
    """Add each entity once, as soon as the controller supports it."""
    coordinator: SunRiserCoordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def discover() -> None:
        candidates: list[Firmware1008Entity] = []
        if coordinator.supports_lighting_preview:
            if platform == "binary_sensor":
                candidates += [
                    SunRiserLightingPreviewSensor(coordinator),
                    SunRiserFirmwareUpdateSensor(coordinator),
                ]
            elif platform == "sensor":
                candidates.append(SunRiserPreviewEndSensor(coordinator))
        if coordinator.supports_status_led_options:
            if platform == "sensor":
                candidates.append(SunRiserWifiMacSensor(coordinator))
            elif platform == "switch":
                candidates.append(_firmware_update_led(coordinator))
                probes: dict[str, Any] = (coordinator.data or {}).get("sensors") or {}
                candidates += [
                    _temperature_warning_led(coordinator, rom)
                    for rom, reading in probes.items()
                    if reading is not None and coordinator.sensor_config_loaded(rom)
                ]
        new = [entity for entity in candidates if str(entity.unique_id) not in added]
        if new:
            added.update(str(entity.unique_id) for entity in new)
            async_add_entities(new)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))
