# Sensor

Several sensor types are created at startup and dynamically as new data appears.

## Diagnostic sensors (static)

| Entity | Source key | Notes |
|---|---|---|
| Uptime | `state.uptime` | Seconds since last boot |
| Firmware Version | HTTP `Server` header, else `config.factory_version` | Running firmware; refreshed with every poll |
| Hostname | `config.hostname` | Device hostname |

These use `EntityCategory.DIAGNOSTIC`.

## DS1820 temperature sensors (dynamic)

One sensor per ROM address found in `GET /state -> sensors`. New probes are added without a reload once their names, units, and decimal scaling have been loaded.

- Name comes from `sensors#sensor#{rom}#name`
- Unit: `sensors#sensor#{rom}#unit` (0 = raw, 1 = degrees Celsius). Raw readings have no HA unit or temperature device class; Celsius readings use both.
- Decimal places: `sensors#sensor#{rom}#unitcomma`

## Weather simulation sensors (dynamic)

One sensor per channel present in the weather response. Its state is `thunder`, `rain`, `cloudy`, `moon`, or `clear`, in that precedence order. Attributes include the weather program name, activity flags, and timing details. Timestamps use the matching state reading and account for the 32-bit millisecond counter wrapping.

The controller supplies `moon_state` and `moon_next_state_tick` only for programs with moonlight. A nonzero state sets `moon_active`. The timer becomes `moon_next_check_at` when the controller advertises moonlight location support and `moon_next_change_at` on legacy firmware. Only one name applies to a reading. The meaning of each attribute is in the [configuration guide](../configuration.md#weather-sensors).

## Reference

::: custom_components.sunriser.sensor
