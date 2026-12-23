# Troubleshooting

## Cannot connect to the device

**Symptom:** Integration setup fails or the connectivity binary sensor stays `Off`.

Check that the SunRiser is on the same network as HA and is reachable from HA. Open `http://<host>:<port>/` in a browser - you should see the device web UI. Ensure no firewall or VLAN is blocking the configured HTTP port (default {{ cfg.default_port }}) between HA and the device.

## No entities appear after setup

**Symptom:** The device is found but no light, switch, number, or select entities are created.

Entities are created as part of successful setup. Check the HA logs for failed state or configuration reads if setup is retrying. Each active PWM channel must have a `color` field set in the device configuration; an empty `color` means the channel is unused. Assign a colour in the device web UI and the integration will discover the channel within about {{ cfg.settings_interval // 60 }} minutes, or at once when you reload it.

## State values stop updating

**Symptom:** Entity states are stale or show as unavailable.

Check the poll interval under **Settings -> Devices & Services -> SunRiser -> Configure** - a very long interval means infrequent updates. Confirm nothing is blocking HTTP between HA and the device. The connectivity sensor turns off after the first failed state poll. Other entities retain their last values until {{ cfg.failure_grace }} consecutive state failures make the controller unavailable. A successful state poll restores availability and clears the repair notification.

State, configuration, and weather reads can fail independently. After three
consecutive weather or configuration failures, the integration logs one warning
and retains the previous values. It logs recovery after a successful read; a
successful state read alone does not mean configuration or weather is fresh.
These failures do not change the existing state-read availability grace period.
Unexpected programming errors are logged by Home Assistant with a traceback,
rather than being classified as a controller connection failure.

## A setting changed in the controller's interface does not appear

Home Assistant reads settings such as names, managers and channel types about
every {{ cfg.settings_interval // 60 }} minutes. To see a change at once, use the
`homeassistant.update_entity` action on any entity of the controller. See
[how polling works](configuration.md#how-polling-works).

## An action fails although the controller works

**Symptom:** A light, switch or setting reports a connection error now and then.

A SunRiser 10 on WiFi serves one connection at a time. If its website is loading
at that moment, a command waits for up to about ten seconds. If the message says
that nothing was sent, the connection stayed in use for longer; repeat the action.
Otherwise the connection was lost after the command was sent. Home Assistant
never sends it again by itself, because it may have been carried out: check the
state first. Close browser tabs with the controller's website that you do not
need; Ethernet does not have this limit.

If an action reports that the channel's use changed, the channel was changed from
a light to a switch or the reverse, or is no longer in use. Its entities are
updated with the same check.

## Reporting connection problems

If resets persist, include the integration version, controller firmware version, poll interval, and relevant HA/controller logs in an issue.

## Light brightness reverts after ~60 seconds

**Symptom:** Setting a light to a specific brightness from HA works, but then it changes back on its own.

This is expected device behaviour. A direct PWM write from HA overrides the running program for approximately one minute, after which the device's own dayplanner or weekplanner schedule resumes. For persistent output, enable the channel's **Manager** select and **Fixed Value** number in its entity settings. Set Manager to `fixed` and choose a Fixed Value between 0 and {{ cfg.pwm_max }}. Switch back to `dayplanner` or `weekplanner` to resume a schedule.

## Weather sensor showed rain that was not running

Releases before 2.4.0 took the rain planned for the day as current rain. The
sensor could show `rain`, and `rain_active` could be true, for most of the day.
Update the integration. Automations that use `rain_duration_mins` to detect rain
should use the sensor state or `rain_active` instead.

## Lighting preview ends early or is refused

A preview needs firmware 1.008. It ends early when a controller setting is saved,
when a light was set directly, or when maintenance or blackout ends; see
[lighting preview](configuration.md#lighting-preview-firmware-1008). Home Assistant
shows a preview started or ended elsewhere after the next poll.

## Day Planner card is missing or empty

If the card type is missing after installation or an update, reload the dashboard page. The browser must be able to reach `unpkg.com`, which supplies the card's Lit dependency. Check the browser console for a failed module load if it still does not appear.

An empty chart can mean that no configured channel has an active daily or weekly curve. Check the selected planner and its markers in the controller interface. Fixed and unassigned channels have no schedule curve. Weekly channels need a program for today or a fallback, plus valid controller timezone settings. Hover over the legend for planner/program details. If multiple controllers are loaded, set the card's `device_id`; see [card configuration](configuration.md#day-planner-card).

The card is read-only. If it still shows an older layout after an update, restart Home Assistant and hard-refresh the dashboard.

## Missing manager, fixed-value, or weather-profile controls

Manager selects, Fixed Value sliders, and Weather Profile selects are disabled by default. Weather Profile selects require firmware 1.006 or newer. Open the controller's entity list, choose the relevant entity, and enable it in the entity settings.
