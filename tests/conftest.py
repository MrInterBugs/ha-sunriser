# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared fixtures for SunRiser HA integration unit tests."""

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sunriser.const import DEFAULT_PORT, DOMAIN
from custom_components.sunriser.coordinator import SunRiserCoordinator

# Point hass at our project root so it finds custom_components/sunriser/
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def hass_config_dir() -> str:
    return _PROJECT_ROOT


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow HA to load custom integrations from custom_components/ in this repo."""


@pytest.fixture(autouse=True)
def immediate_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeat busy reads without waiting; test_retry.py covers the delays."""
    monkeypatch.setattr("custom_components.sunriser.retry.RETRY_DELAYS", (0, 0, 0))


ENTRY_ID = "test_entry_id"
HOST = "192.168.0.99"

# Fake config matching what async_load_device_config populates
FAKE_CONFIG: dict[str, Any] = {
    "hostname": "testunit",
    "save_version": "1.005",
    "factory_version": "1.005",
    "model": "SunRiser 10",
    "pwm_count": 4,
    # pwm1 = dimmable light, dayplanner
    "pwm#1#color": "4500k",
    "pwm#1#onoff": False,
    "pwm#1#max": None,
    "pwm#1#manager": 1,
    "pwm#1#fixed": 500,
    # pwm2 = on/off switch (pump), no manager
    "pwm#2#color": "pump",
    "pwm#2#onoff": True,
    "pwm#2#max": None,
    "pwm#2#manager": 0,
    "pwm#2#fixed": None,
    # pwm3 = unused (empty color)
    "pwm#3#color": "",
    "pwm#3#onoff": False,
    "pwm#3#max": None,
    "pwm#3#manager": 0,
    "pwm#3#fixed": None,
    # pwm4 = dimmable light, weekplanner
    "pwm#4#color": "6500k",
    "pwm#4#onoff": False,
    "pwm#4#max": None,
    "pwm#4#manager": 2,
    "pwm#4#fixed": 0,
    # DS1820 temp sensor
    "sensors#sensor#AABBCCDDEEFF#name": "Water Temp",
    "sensors#sensor#AABBCCDDEEFF#unit": 1,
    "sensors#sensor#AABBCCDDEEFF#unitcomma": 1,
}

# Fake state matching what /state returns
FAKE_STATE: dict[str, Any] = {
    "pwms": {"1": 500, "2": 1000, "3": 0, "4": 0},
    "uptime": 12345,
    "service_mode": 0,
    "sensors": {"AABBCCDDEEFF": [1, 211]},
}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id=f"{HOST}:{DEFAULT_PORT}",
        data={
            CONF_HOST: HOST,
            CONF_PORT: DEFAULT_PORT,
        },
        options={},
    )


@pytest.fixture(autouse=True)
def mock_http_frontend(hass: HomeAssistant) -> Iterator[MagicMock]:
    """Mock the HTTP static-path registration and add_extra_js_url called by
    async_setup so all tests that trigger component load don't need a real
    HTTP server."""
    from unittest.mock import (
        AsyncMock as _AsyncMock,
    )
    from unittest.mock import (
        MagicMock as _MagicMock,
    )
    from unittest.mock import (
        patch as _patch,
    )

    mock_http = _MagicMock()
    mock_http.async_register_static_paths = _AsyncMock()
    hass.http = mock_http
    with _patch("custom_components.sunriser.add_extra_js_url"):
        yield mock_http


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> AsyncIterator[SunRiserCoordinator]:
    """Real SunRiserCoordinator pre-populated with fake data; network calls mocked.

    Closed after the test so no polling timer outlives it.
    """
    coord = SunRiserCoordinator(hass, mock_config_entry)
    coord.config = dict(FAKE_CONFIG)
    coord.data = dict(FAKE_STATE)

    coord.async_confirm_channel = AsyncMock()
    coord.async_set_pwms = AsyncMock()
    coord.async_set_service_mode = AsyncMock()
    coord.async_request_refresh = AsyncMock()
    coord.async_set_config = AsyncMock(side_effect=coord.update_config_cache)
    yield coord
    await coord.async_close()
