# <img src="custom_components/sunriser/brand/icon.png" alt="SunRiser logo" height="32" style="vertical-align:middle"> SunRiser Home Assistant Integration

[![Release](https://img.shields.io/github/v/release/MrInterBugs/ha-sunriser?label=release)](https://github.com/MrInterBugs/ha-sunriser/releases/latest)
[![Open in the Marketplace](https://img.shields.io/badge/Marketplace-open-41BDF5?logo=home-assistant&logoColor=white)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MrInterBugs&repository=ha-sunriser&category=integration)
[![Active installs](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.sunriser.total&label=active%20installs&color=41BDF5&logo=home-assistant&logoColor=white&cacheSeconds=21600)](https://analytics.home-assistant.io/)
[![Downloads](https://img.shields.io/github/downloads/MrInterBugs/ha-sunriser/total?label=downloads)](https://github.com/MrInterBugs/ha-sunriser/releases)
[![Minimum Home Assistant version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FMrInterBugs%2Fha-sunriser%2Fmain%2Fhacs.json&query=%24.homeassistant&label=Home%20Assistant&suffix=%2B&color=41BDF5&logo=home-assistant&logoColor=white)](https://github.com/MrInterBugs/ha-sunriser/blob/main/hacs.json)
[![CI](https://img.shields.io/github/actions/workflow/status/MrInterBugs/ha-sunriser/validate.yaml?branch=main&label=CI)](https://github.com/MrInterBugs/ha-sunriser/actions/workflows/validate.yaml)
[![License](https://img.shields.io/github/license/MrInterBugs/ha-sunriser)](https://github.com/MrInterBugs/ha-sunriser/blob/main/LICENSE)

A community-made Home Assistant custom integration for the [SunRiser 8/10](https://www.ledaquaristik.de/SunRiser-10-Dimmsteuerung-und-Tagessimulation-mit-WLAN/150-00) LED aquarium controller by LEDaquaristik.

Connects HA to the controller over HTTP using the [MessagePack](https://msgpack.org/) binary protocol. Each active PWM channel gets one or more entities (light, switch, select, number), and there are service actions for backup, restore, scheduling, and diagnostics.

The current release targets **controller firmware 1.006 to 1.008**; compatibility with older firmware is unverified. Home Assistant must be able to reach the controller over your local network.

- Control channel outputs and day/week planners, and monitor temperature, weather simulation, and connectivity.
- Use Maintenance Mode and Blackout Mode, with optional timeout, per-channel level, and exclusion settings. Turning Maintenance Mode off ends either session.
- Assign existing weather profiles through optional per-channel selectors, and view daily and weekly curves together in the compact, read-only Day Planner card.
- On firmware 1.008, preview the lighting of any time of day, and see when the controller has found a firmware update.
- View the operating mode and optionally enable Maintenance Ends At. Maintenance configuration entities and the end-time sensor are disabled by default; enable them from the device's entity settings.

On Rust firmware with moonlight location support, the [weather sensor](docs/configuration.md#weather-sensors) shows `moon_next_check_at` even at the default location. A check can leave the light unchanged. Vendor and older Rust firmware keep `moon_next_change_at`. Use `moon_active` for automations that follow the effect starting or stopping.

See the [configuration guide](https://mrinterbugs.github.io/ha-sunriser/configuration/) for weather-profile selectors and the read-only daily/weekly schedule graph.

See the [maintenance guide](https://mrinterbugs.github.io/ha-sunriser/configuration/#maintenance-and-blackout-firmware-1006) for details. Channels excluded from maintenance/blackout continue normal operation.

**Full documentation:** [mrinterbugs.github.io/ha-sunriser](https://mrinterbugs.github.io/ha-sunriser/)

Use the [service action guide](https://mrinterbugs.github.io/ha-sunriser/services/) for backups, schedules, and diagnostics, or the [troubleshooting guide](https://mrinterbugs.github.io/ha-sunriser/troubleshooting/) for connection and setup issues.

![Earlier SunRiser device page on firmware 1.005](docs/images/device_page.png)

*Earlier firmware 1.005 example; current releases include additional controls and firmware 1.006 handles DST itself.*

## Quick install

SunRiser is in the Home Assistant Marketplace (Home Assistant 2026.11 or newer).

1. Go to **Settings > Marketplace** and search for **SunRiser**
2. Open its page and select **Install**; the SunRiser setup starts straight away

For an existing installation, update to the [latest stable release](https://github.com/MrInterBugs/ha-sunriser/releases/latest) from **Settings > Updates**, restart Home Assistant, and refresh the dashboard. See the [changelog](CHANGELOG.md) for upgrade notes.

See the [installation docs](https://mrinterbugs.github.io/ha-sunriser/installation/) for the full walkthrough.

## Development

See the [API reference](https://mrinterbugs.github.io/ha-sunriser/api/) for integration internals and the [contribution guide](CONTRIBUTING.md) for the Python environment, Pylance setup, type checks and tests.

## License

Copyright (c) 2026 Aedan Lawrence. Original contributions to this integration are licensed under [GNU GPLv3 or later](LICENSE). Third-party material retains its respective copyright and licence, as noted below.

## Attribution

This integration was built using the [SunRiser source code](https://github.com/LEDaquaristik/sunriser) by [LEDaquaristik](https://www.ledaquaristik.de/) as reference material. The source code and configuration files from that project are licensed under the [GNU GPL v3](http://www.gnu.org/licenses/gpl-3.0). Other assets (graphics etc.) are licensed under [CC BY 4.0](http://creativecommons.org/licenses/by/4.0/).

Integration icon derived from the [Feather Icons sun SVG](https://github.com/feathericons/feather/blob/main/icons/sun.svg) (MIT).
