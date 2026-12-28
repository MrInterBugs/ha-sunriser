# Configuration

## Initial setup parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| Host | IP address or hostname of the SunRiser device | - |
| Port | HTTP port the device listens on | `{{ cfg.default_port }}` |

## Options

After setup, go to **Settings -> Devices & Services -> SunRiser -> Configure** to adjust:

| Option | Description | Range / Format | Default |
|--------|-------------|----------------|---------|
| Poll interval | How often HA refreshes state and weather; [settings](#how-polling-works) are read less often | {{ cfg.scan_interval_min }}-{{ cfg.scan_interval_max }} s | {{ cfg.default_scan_interval }} s |
| Scheduled daily reboot | Optionally reboot the controller once a day | on / off | off |
| Scheduled reboot time | Time of day to reboot (24-hour format) | HH:MM | {{ cfg.default_reboot_time }} |

Changing any option reloads the integration automatically - no restart required. Reboot times use Home Assistant's configured timezone. Existing explicit reboot settings are preserved when upgrading.

## How polling works

Each poll reads state and weather: outputs, temperatures, modes and current weather effects. These take the controller about a tenth of a second.

The settings behind the entities, such as channel names, types, managers and maintenance levels, take one to two seconds. A SunRiser 10 on WiFi serves one connection at a time, so its website has to wait meanwhile. Settings are therefore read about every {{ cfg.settings_interval // 60 }} minutes, or with every poll if the poll interval is longer. They are also read:

- with the next poll after Home Assistant changed them, restored a backup or reset the controller to factory settings
- with the next poll after the controller restarted, its firmware changed, or three or more polls in a row failed
- with the same poll that finds a new temperature probe or a channel with another weather program
- before a light or switch command, or a change to a channel's manager, fixed value or maintenance settings, for that channel, if they are older than a minute

A change made in the controller's own interface therefore appears within about {{ cfg.settings_interval // 60 }} minutes. To see it at once, use the `homeassistant.update_entity` action on any entity of the controller, or reload the integration.

If that check finds that the channel was turned from a light into a switch, or the reverse, or is no longer used, the command or change is refused with an error instead of being sent.

New temperature sensors appear only after their names, units, and decimal scaling have loaded; failed reads are retried on the next poll.

### When the controller is busy

If the website or another client is using the only connection, Home Assistant repeats a read for up to about nine seconds, which is longer than a page of the website takes to load. The number of repeats is limited, so a controller that is switched off is still reported as disconnected at the first failed poll and unavailable after {{ cfg.failure_grace }}.

Commands and changed settings are never repeated, because the controller may have carried them out even if its answer was lost. On a SunRiser 10 they wait for their turn instead: Home Assistant first asks the controller whether it has time, repeats that question for up to about ten seconds, and then sends the command once. Several commands keep their order.

- "Nothing was sent to it" means that the controller stayed busy or could not be reached. You can simply try again.
- With any other connection error the command may have been carried out. Check the state before trying again.

## Entity types

| Platform | Created when | Notes |
|---|---|---|
| `light` | PWM channel with `pwm#X#onoff = false` (dimmable) | |
| `switch` | PWM channel with `pwm#X#onoff = true` (on/off only) | Also creates Maintenance Mode and Time Lapse Mode; firmware 1.006+ adds Thunderstorm when a channel uses a weather profile with thunder; DST Auto-Track is only created for firmware older than 1.006 |
| `select` | Every active channel - controls the manager (`none` / `dayplanner` / `weekplanner` / `fixed`); firmware 1.006+ also provides existing weather-profile assignment | Disabled by default; enable in entity settings |
| `number` | Every active channel - sets the fixed brightness (0-{{ cfg.pwm_max }}) | Disabled by default; enable in entity settings |
| `sensor` | Uptime, Firmware Version, and Hostname are always created; probes and weather channels are discovered from device data | Uptime is disabled by default; weather states are `clear`, `cloudy`, `rain`, `thunder`, or `moon`; see [weather sensors](#weather-sensors) |
| `binary_sensor` | Always - device connectivity (derived from last state poll); firmware 1.008 adds Lighting Preview and Firmware Update Available | |
| `button` | Always - Reboot | |

Channels where `pwm#X#color` is empty are unused and produce no entities. To activate a channel, log into the SunRiser web UI and assign a colour to it - the integration will pick it up automatically within about {{ cfg.settings_interval // 60 }} minutes.

A temperature probe that the controller no longer reports becomes `unknown`. The
controller itself keeps the last reading for up to about two minutes after a probe
is unplugged. The entity recovers when the probe returns.

## Firmware versions

| Feature | 1.006 | 1.007 | 1.008 |
|---|---|---|---|
| Lights, planners, maintenance, blackout, time-lapse, weather, backup and restore | yes | yes | yes |
| Thunderstorm switch | yes | yes | yes |
| Log and error log of an earlier day (`date`) | - | yes | yes |
| Lighting preview: actions, status, end time and operating mode | - | - | yes |
| Firmware Update Available | - | - | yes |
| Cloud dimming attributes | - | - | yes |
| WiFi MAC address and status LED options (SunRiser 10) | - | - | yes |

Entities for a newer firmware are added on the first poll after the controller
has been updated and restarted. They become unavailable if it is downgraded.

Firmware Version and the device page show `1.008-rust` when the controller
reports that build in its HTTP `Server` header. Builds with the same version
can use different [moonlight timers](#weather-sensors).

## Day Planner card

The integration registers the card resource automatically. Edit a dashboard, add a **SunRiser Day Planner** card, or use a Manual card with this YAML:

```yaml
type: custom:sunriser-dayplan-card
title: Aquarium lighting
refresh_interval: 300
```

| Setting | Description | Default |
|---|---|---|
| `title` | Card heading | `Day Planner` |
| `refresh_interval` | Seconds between schedule reads and graph updates; at least 1. A dashboard in the background waits until it is visible again | `300` |
| `device_id` | HA device ID of the SunRiser controller; required when more than one is loaded | The only loaded controller |
| `channels` | Map of PWM channel numbers to display labels | Controller channel names |

For multiple controllers or custom labels:

```yaml
type: custom:sunriser-dayplan-card
device_id: YOUR_HOME_ASSISTANT_DEVICE_ID
channels:
  1: White LEDs
  2: Blue LEDs
```

To find the device ID, select the controller in **Developer Tools -> Actions** for a SunRiser action and switch to YAML to copy `data.device_id`.

The card is a compact, read-only graph of the selected daily/weekly schedules.
See [Schedule graph](#schedule-graph) below for details. Only the schedules in use
are read, separately from the regular polls. Cards that refresh within a few
seconds of each other share one read.

## Maintenance and blackout (firmware 1.006+)

Blackout uses the controller's own fading and timeout. Channels marked
**Maintenance Excluded** remain outside maintenance/blackout control; do not
assume that blackout switches every output off.

| Entity | Purpose |
|---|---|
| Blackout Mode switch | Start/end blackout |
| Existing Maintenance Mode switch | Start/end a maintenance session; remains **on during blackout** for compatibility |
| Operating Mode sensor | Distinguishes normal, maintenance, blackout, time-lapse and lighting preview; missing state is unknown |
| Maintenance Ends At sensor | Disabled by default; estimated expiry from the latest firmware countdown; unknown when inactive, indefinite, or not reported |
| Maintenance Timeout number | Persistent timeout for both modes, 0-10,080 minutes; **0 means never** |
| Per-channel Maintenance Level number | Dimmable channel's configured maintenance percentage, 0-100 |
| Per-channel Maintenance Output switch | On/off channel's configured maintenance state, not its immediate output |
| Per-channel Maintenance Excluded switch | Leave this channel outside maintenance/blackout control |

Configuration numbers, configuration switches, and Maintenance Ends At are disabled
by default. Enable them in the controller's entity settings. Existing enabled
end-time sensors retain their setting after an update; disable yours there if unwanted.
Channel controls appear only for configured channels, with a level number for
dimmable channels and an output switch for on/off channels.
Changing exclusions or levels preserves other settings and does not start a
session; firmware may apply saved changes to an already running session.
The timeout defaults to 1,440 minutes (24 hours). It is persistent configuration,
not a duration for one invocation. Turn Maintenance Mode off to end either
maintenance or blackout; no separate resume control is needed.

The controller owns expiration and output fades; these continue while HA is
stopped. HA reads state after commands and during normal polling, including
changes from the physical button. It never replays mode commands after restart.
If a command times out, its outcome can be uncertain: check state before retrying.
The estimated end time is anchored to a successful state read and is not moved
forward by failed polls. Exact timing and timeout changes during a session need
hardware validation.

## Weather profile assignment (firmware 1.006+)

Enable the optional **Weather Profile** select for each channel in the device's
entity settings. Select an existing profile or **None**. Names include the profile
ID so identically named profiles remain distinguishable. Renaming a profile does
not change the entity identity. Another profile assigned in the vendor interface
appears after a successful poll; renamed and new profiles within about
{{ cfg.settings_interval // 60 }} minutes. A missing assigned profile is shown explicitly until reassigned.

This changes only the channel assignment. Create profiles and edit their shared
cloud/rain/thunder/moon settings in the vendor interface; no storm commands are
sent when selecting a profile.

## Lighting preview (firmware 1.008+)

A preview shows the lights as the planners set them at a chosen time of day. Start
it with [`sunriser.start_lighting_preview`](services.md#lighting-preview) and end
it with `sunriser.cancel_lighting_preview`. The controller ends it by itself after
10 minutes. Nothing is saved.

| Entity | Purpose |
|---|---|
| Lighting Preview binary sensor | On during a preview; the `preview_time` attribute is the time shown |
| Lighting Preview Ends At sensor | Disabled by default; end time from the controller's countdown; unknown when no preview runs |
| Operating Mode sensor | Reports `lighting_preview`. Maintenance and blackout take priority: only excluded channels show the preview then |

A preview and a time-lapse replace each other. The Time Lapse Mode switch is off
during a preview, but turning it off also ends the preview, because the controller
has one command for both. These also end a preview early:

- Saving any controller setting, from Home Assistant or the controller's own
  interface. This includes the manager, fixed value, weather profile,
  maintenance settings, schedules and LED options.
- Setting a light or switch directly. The controller drops the preview when that
  manual control ends, after about a minute.
- Ending maintenance or blackout.

## Weather sensors

Each channel with a weather profile has one sensor. `rain` is reported only while
a rain front is passing. These attributes describe the plan and the current effect:

| Attribute | Meaning |
|---|---|
| `rain_active`, `clouds_active`, `thunder_active` | The effect is running now |
| `moon_active` | The controller reports a nonzero moonlight state, including fades. The channel can still be dark |
| `rain_next_at` | End of the current rain front, or start of the next |
| `clouds_next_change_at`, `thunder_next_change_at` | Next change of that effect |
| `moon_next_change_at` | Vendor and earlier Rust firmware only. The existing timer or `no moon tonight` for a zero tick |
| `moon_next_check_at` | Rust firmware with moonlight location support. Next scheduled check, or `null` if no check is scheduled |
| `rain_duration_mins` | Rain planned for the day in minutes. Firmware 1.006 reports the part not yet assigned to a front. It is not the remaining time of a front |
| `cloud_ticks` | Clouds planned for the day in milliseconds, with the same difference on firmware 1.006 |
| `clouds_dim`, `clouds_dim_max` | Firmware 1.008: dimming by the current cloud, now and at its darkest, in percent |

The controller calculates moonlight for both the default and custom locations.
On firmware with location support it checks every 30 seconds, or every 4 seconds
while any moonlight program is fading. All channels share the timer. A check can leave
the state and brightness unchanged. It predicts neither moonrise nor moonset.
The timestamp refers to the last poll and can pass before the next one.
Channels without moonlight have no moonlight attributes. If Home Assistant
cannot read the firmware identity, it omits the time until a normal poll
can confirm which timer the controller uses.

For dashboards, display `moon_next_check_at` as **Next moonlight check** when
available. An automation that needs the effect to start or stop should watch
`moon_active` on the same weather sensor. The sensor can show a higher priority
effect such as rain while moonlight is active. For actual output, use the
channel's light entity and its `raw_value` attribute.

The **Thunderstorm** switch starts a storm at once on every channel whose weather
profile has thunder, and ends it. Its state also shows storms the controller
started itself. The controller ignores storms during a time-lapse or a lighting
preview, so the switch reports an error then.

## Firmware update notice (firmware 1.008+)

**Firmware Update Available** repeats the result of the controller's own online
check. Home Assistant does not contact the vendor and does not install firmware;
update from the controller's interface. The sensor is off until the controller's
first successful check, and unknown when update checks are turned off in the
controller's settings.

## Status LED and WiFi address (SunRiser 10, firmware 1.008+)

These entities are disabled by default; enable them in the entity settings.

| Entity | Purpose |
|---|---|
| Firmware Update LED switch | Let the status LED signal that newer firmware was found |
| Per-probe Warning LED switch | Let the status LED signal a temperature outside the probe's minimum and maximum. Set those limits in the controller's interface |
| WiFi MAC Address sensor | Address of the WiFi module; read once, and hidden in diagnostics |

The switches are saved settings, not the present state of the LED.

## Schedule graph

The Day Planner card displays the daily or weekly curve selected by each channel's
planner. Weekly selection uses the controller's timezone (`tz`, or its legacy UTC
offset and summertime flag), not the browser timezone. If that information is
missing, no weekly curve is guessed. Unassigned weekdays use the fallback program.

Hover over a channel in the legend to see its planner and active weekly program
name, or its fixed/unassigned state. Fixed and unassigned channels have no schedule
curve. Curves describe scheduled output before weather, maintenance, manual
changes, and other overrides.

Edit schedules and programs in the controller's own interface. The card has no
editing controls and makes no writes. Changes appear on the next successful card
refresh. Program details are fetched on demand; normal polling does not fetch the
program library. Existing day/week service actions retain their previous semantics.
