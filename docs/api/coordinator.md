# Coordinator

The `SunRiserCoordinator` owns the HTTP session, maintains the device configuration cache, and drives polling.

## Polling strategy

Every poll performs these requests, one after another:

1. `GET /state` - current channel values, uptime, and temperature readings.
2. `GET /weather` - current weather simulation state.
3. `POST /`, only when settings are due - firmware identity, channel configuration, sensor metadata, and weather program names.

The first weather reading with a moonlight timer also needs `GET /firmware.mp`.
All channels and the optional SunRiser 10 WiFi address sensor share this read.
The coordinator caches both positive and negative answers until a detected
restart, firmware change, recovery from an outage or integration reload.
It reads no coordinate settings and schedules no extra polls.

Only an integer `1` at `capabilities.moon_location` selects the periodic timer.
Missing, malformed or unknown capabilities in a firmware map keep the legacy
behaviour. If the firmware map cannot be read, weather remains available and
the coordinator retries after ten minutes on a normal poll. It withholds the
moon time while the timer type is unknown or the weather read failed.
Diagnostics show the raw weather report and `_moon_checks` in
`coordinator_state` when a timer is present (`true` for periodic checks, `false`
for legacy timing, `null` for an unavailable reading).

The configured poll interval defaults to {{ cfg.default_scan_interval }} seconds.

## Settings

The coordinator remembers when it read each setting. All settings behind the entities are read together once they are about {{ cfg.settings_interval }} seconds old (a whole number of polls). Otherwise a poll reads only those without a time, usually none.

These events remove the time of settings, so that the next poll reads them:

| Event | Settings |
|---|---|
| Setting written, successfully or not | The written ones |
| Direct value for a channel with a fixed value, which the controller stores | Its fixed value |
| Another weather program in `GET /weather` | The channel's assignment and the profile list |
| New probe or weather program | Its name and scaling, never read before |
| Uptime that does not continue the last one, firmware change, recovery after {{ cfg.failure_grace }} failed polls, restore or factory reset by Home Assistant, `homeassistant.update_entity` | All |

If a channel's color changed, everything about that channel is read again before anything is published. A read that was already under way when such an event happened does not count as newer than the event.

Actions do not rely on old settings:

- A light or switch command, and a new manager, fixed value or maintenance setting of a channel, first reads the channel's type and use if they are more than a minute old, and is refused if they changed. If that read gets no answer, the last known values are used.
- `async_get_dayplanner()` does the same for the markers it returns.
- `async_get_weekplanner()` and weather profile assignment always read what they need.

Configuration reads through cache publication and configuration writes share a lock to preserve ordering. Successful configuration writes update the cache and notify entity listeners immediately.

## Requests

All requests share one lock and use one connection each, closed before the next one opens. Reads without side effects (`GET /ok`, `/state`, `/weather`, `/firmware.mp`, `/bootload.mp`, `/log`, `/errors`, and `POST /`) are repeated up to seven times, after 0.5, 1 and then every 1.5 seconds with 30% jitter, if the connection was refused or lost, or the controller answered 503. At most 14 repeats are made in 60 seconds over all reads. Timeouts, other HTTP errors and unusable answers are not repeated.

`PUT`, `DELETE`, `GET /reboot`, `GET /backup` and `GET /factorybackup` are sent once. On a SunRiser 10, `GET /ok` has to be answered first, unless a read was answered within the last 0.1 seconds. That check is repeated with the same waits, for about ten seconds from when the command was requested, also behind other commands. A command that follows within a second after one that waited in vain checks only once, so that a group of lights does not wait for each of them. It shares the request lock with the command, so that none of our own requests comes between the two, and commands are sent in the order in which they were requested. If the check fails, `NotSentError` is raised and nothing was sent. It is both a `HomeAssistantError` and an `aiohttp.ClientError`. aiohttp itself would send `GET`, `PUT` and `DELETE` a second time after a lost connection; the session prevents that.

## Schedule graph reads

`async_get_planning()` reads the channels in use and the schedule each of them follows today: day planner markers, a fixed value, or the weekly program for the day. Settings read within the last 10 seconds are not read again, so that several cards share one answer. The card calls it at its own refresh interval; these additional reads do not change the normal polling schedule. The response resolves today's weekly program using the controller timezone and fallback assignment. It performs no writes.

## Setup

Setup first reads the controller identity and channel count, then performs a complete poll. Platforms are loaded before setup returns, with no waits for later poll ticks. Missing required startup configuration causes Home Assistant to retry setup. Weather is optional and is retried on the next poll.

## Scheduled reboot

Daily reboot is opt-in (default: off). Existing explicit `scheduled_reboot` settings remain effective. When enabled, a daily listener calls `async_reboot()` at the configured `reboot_time` (default `{{ cfg.default_reboot_time }}`). The listener is cancelled in `async_close()` and re-registered on options reload.

## Failure handling

State failures retain the previous snapshot until the failure count reaches {{ cfg.failure_grace }}. The connectivity sensor reports the failed state request immediately; other entities become unavailable on the {{ cfg.failure_grace }}th failure, and a controller-specific repair issue is raised. Only a successful state read establishes recovery. Failed state reads skip weather, configuration, and DST requests for that poll.

After startup, failed weather or configuration reads retain their cached values and are retried next poll. A failed read of the settings publishes none of them. New temperature entities wait for their scaling metadata. Legacy DST synchronization runs after successful state and configuration reads; failed writes are retried on the next successful poll without replacing state polling. Firmware 1.006+ handles DST itself and receives no HA DST writes.

## Reference

::: custom_components.sunriser.coordinator
    options:
      members:
        - SunRiserCoordinator
        - DayplannerMarker
