# Diagnostics

Implements `async_get_config_entry_diagnostics` so HA can include integration state in diagnostic reports.

- `config_entry` contains the host and port.
- `coordinator_config` contains the cached device configuration.
- `coordinator_state` contains the latest state and weather snapshot. When a moonlight timer is present, [`_moon_checks`](coordinator.md#polling-strategy) tells you how Home Assistant interpreted the raw tick. The integration does not request the location for this check.
- `last_update_success` indicates whether the last update succeeded.

The WiFi MAC address is redacted. The integration does not redact the other fields. Review the downloaded file before sharing it; it includes local network details and device configuration.

## Reference

::: custom_components.sunriser.diagnostics
