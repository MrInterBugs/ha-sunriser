# Changelog

## [2.4.0-feature-firmware-1.008-beta.6] - 2026-12-28

Beta 6 includes beta 5. It distinguishes a scheduled moonlight check from a
change in the light, including at the controller's default location.

### Changed

- On both SunRiser boards, weather sensors now show `moon_next_check_at` when
  the controller advertises moonlight location support. A check can leave the
  light unchanged, even during a fade on another channel. Vendor and older
  Rust firmware keep `moon_next_change_at`.
- All channels share a cached firmware check with the optional WiFi MAC
  sensor. Home Assistant checks again after a detected restart or firmware
  change. The polling interval stays the same.

### Upgrade

- Entity IDs and `moon_active` stay the same. On capable controllers, update
  dashboards to label the new attribute as a check. For automations that react
  to moonlight starting or stopping, watch `moon_active` instead of the timer.
  For actual brightness, use the light's `raw_value`. You can keep your
  existing integration entry and location settings.

## [2.4.0-feature-firmware-1.008-beta.5] - 2026-12-23

Commands and changed settings now wait, instead of failing at once, while the
controller's website uses the only WiFi connection of a SunRiser 10. Everything
in beta 4 is included.

### Changed

- On a SunRiser 10, a command or changed setting waits for up to about ten seconds
  while another client, such as the controller's website, uses the only WiFi
  connection. It is still sent exactly once, and several keep their order. Before,
  it was turned away at once and reported an error.
- If the controller stays busy or cannot be reached, the error says that nothing
  was sent. With any other connection error the command may have been carried out.
- Reads that find the controller busy are repeated for up to about nine seconds
  instead of about four, because a page of the website takes six to eight seconds
  to load.

### Upgrade

- No settings to change. Entities, their identities and all actions stay the
  same.
- A command given while a page of the website is loading can take several seconds
  to arrive.

## [2.4.0-feature-firmware-1.008-beta.4] - 2026-12-23

Less traffic to the controller, and fewer failures when its website is open at
the same time. A SunRiser 10 on WiFi serves one connection at a time, and Home
Assistant used it for about two seconds of every minute. Everything in beta 3 is
included.

### Changed

- Settings are read about every five minutes instead of with every poll. State
  and weather still follow the poll interval. In a one-hour comparison with
  recorded data of two SunRiser 10, settings reads fell from 60 to 12, traffic
  by about 60% and the time the connection was in use, estimated from measured
  response times, by about 80%. No controller was used for this comparison.
- Settings are read earlier when they may have changed: after a change from Home
  Assistant, a restart, new firmware, a restored backup, a factory reset or an
  outage, and when a new temperature probe or another weather program appears.
- Unused channels cost one setting per read instead of ten.
- The Day Planner card reads only the schedules in use. Several cards share one
  read, and a dashboard in the background waits until it is visible again.
- Reads that find the controller busy are repeated up to three times, after about
  0.5, 1 and 2 seconds. A controller that is off is still reported as
  disconnected at the first failed poll and unavailable after three.

### Fixed

- A command, changed setting, reboot or factory reset could be sent a second time
  when the connection was lost before the answer, because the HTTP library
  repeats such requests by itself. They are now sent once, and report an error.
- A request could open its connection before the previous one was closed, and be
  turned away by the controller.
- A command to a channel that was changed from a light to a switch or the reverse,
  or is no longer in use, is refused instead of sent. The same applies to its
  manager, fixed value and maintenance settings. The channel is checked first if
  its settings are more than a minute old.

### Upgrade

- No settings to change. Entities, their identities and all actions stay the
  same.
- A change made in the controller's own interface can take about five minutes to
  appear, instead of one poll. Use the `homeassistant.update_entity` action on any
  entity of the controller to see it at once.
- An action can report a connection error where the automatic repeat used to hide
  it. The controller may have carried it out: check the state before repeating it.

## [2.4.0-feature-firmware-1.008-beta.3] - 2026-12-22

Support for the Rust build of firmware 1.008. Everything in beta 2 is included.

### Added

- The Rust build of 1.008 is shown as `1.008-rust` in Firmware Version and on
  the device page, as the controller names itself in its HTTP `Server` header. It
  has every 1.008 feature, as the C build does. Firmware Version falls back to the
  configuration's `factory_version` when the header does not name a version.
- The reported version is included in diagnostics.

### Upgrade

- Nothing changes for the C build of any supported firmware. No extra requests
  are made: the version comes from the state read of each poll.

## [2.4.0-feature-firmware-1.008-beta.2] - 2026-12-21

Display changes since beta 1. Everything else in beta 1 is included.

### Changed

- Weather sensors show Clear, Cloudy, Rain, Thunder or Moon, each with its own
  icon, and offer these states in the automation editor. The state values used
  by automations and templates are still `clear`, `cloudy`, `rain`, `thunder`
  and `moon`.
- Blackout Mode has its own icon, also used by Operating Mode during a blackout.
- Lighting Preview Ends At is disabled by default for new installations.
  Installations that already have it from beta 1 keep it enabled.

## [2.4.0-feature-firmware-1.008-beta.1] - 2026-12-21

Beta for controller firmware 1.008. Firmware 1.006 and 1.007 remain
supported.

### Added

- Lighting preview (firmware 1.008): actions `sunriser.start_lighting_preview`,
  which takes a `time`, and `sunriser.cancel_lighting_preview`; the Lighting
  Preview binary sensor with a `preview_time` attribute; the Lighting Preview
  Ends At sensor; and a `lighting_preview` state of Operating Mode.
- Firmware Update Available binary sensor (firmware 1.008), from the
  controller's own update check. It does not install anything.
- `clouds_dim` and `clouds_dim_max` attributes of the weather sensors (firmware
  1.008): dimming by the current cloud, now and at its darkest, in percent.
- Thunderstorm switch (firmware 1.006+) when a channel uses a weather profile
  with thunder. It starts and ends a storm and shows whether one is running.
- Optional `date` for the `get_log` and `get_errors` actions (firmware 1.007+),
  which keep one file per day since then.
- SunRiser 10 with firmware 1.008, disabled by default: Firmware Update LED
  switch, a Warning LED switch per temperature probe, and WiFi MAC Address
  sensor. The address is redacted in diagnostics.

### Changed

- Home Assistant still makes three requests per poll. The WiFi MAC address needs
  one more request, made only when its sensor is enabled and until it is known.

### Fixed

- A lighting preview started in the controller's interface was shown as a
  time-lapse.
- Weather sensors showed `rain`, and `rain_active` was true, whenever rain was
  planned for the day. They now follow the rain front that is running. The other
  attributes keep their names and values; `rain_duration_mins` is the day's plan.
- A temperature probe that was unplugged, a finished storm and other values the
  controller stopped reporting kept their last value. They are now cleared.
- Firmware 1.006 sometimes drops a configuration read without answering, which
  delayed setup or skipped a refresh. The read is now repeated once.
- A temperature probe could briefly show 0 degrees after the controller started
  or found the probe, before its first measurement. That reading is now skipped.
- Weather event times drifted by the age of the last poll, and were wrong after
  the controller had run for 49.7 days.
- `get_log` and `get_errors` failed on firmware 1.007+ on a day without entries.
  They now return empty content.
- Malformed values of optional state, weather and configuration fields no longer
  reach entities. Only the affected value becomes unknown.
- A timeout during an action is reported as an error message instead of an
  unhandled exception.

### Upgrade

- Entity IDs, unique IDs, existing actions and attribute names are unchanged. No
  configuration is needed.
- Automations triggered by `rain` or `rain_active` now run only during rain.
- Operating Mode has the additional state `lighting_preview`. Automations that
  relied on `time_lapse` for a preview need it.
- Saving any controller setting ends a running preview; this is how the firmware
  works. See the configuration guide for what else ends one.
- Tested with mocked responses and with SunRiser 8 and SunRiser 10 firmware
  simulators of 1.006, 1.007 and 1.008. Not tested on a physical controller. A
  newer firmware being available was tested with mocked responses only.

## [2.3.0] - 2026-11-12

### Changed

- **Breaking:** light brightness now uses the day planner's percent scale
  instead of a linear share of the raw PWM value (#17). A channel the planner
  runs at 94 % now shows 94 % (it showed 67 %), and setting a brightness
  writes the value the planner would drive at that percent. The raw readback
  is the new `raw_value` attribute.
- The default poll interval is now 60 seconds (was 30). Existing installs that
  saved a polling interval in the options keep their value.
- The integration icon now matches the sun-over-horizon mark used by the
  modern web app.
- Each release now has a `sunriser.zip` asset, which the Marketplace installs
  instead of the source archive and counts as a download.
- Home Assistant 2026.10 support: the firmware version on the device page is
  updated without the device lookup that HA 2026.10 deprecated (it stops
  working in 2027.8), and schemas use probatio, HA's new validation library,
  when it is available. Earlier HA releases keep using voluptuous.
- The Day Planner card, service descriptions and documentation use plain
  ASCII punctuation; a test keeps every text file ASCII.

### Upgrade

- Automations and scenes that set a light's brightness now mean a planner
  percent: `brightness: 128` (50 %) previously sent a PWM value of 502 and now
  sends 38. Review brightness values in automations, scripts and scenes; to
  keep an output, pick the planner percent that matches it.
- Update from **Settings > Updates** and restart Home Assistant, then refresh
  the dashboard to load the updated Day Planner card. Home Assistant 2025.2 or
  newer is required.
- The brightness conversion matches the readings reported from a SunRiser 10
  in #17. The release has not otherwise been validated on a live controller.

## [2.2.3] - 2026-10-13

### Changed

- Send `Connection: close` on every controller request and queue requests
  through a single connection. The SunRiser 10 serves one WiFi connection at a
  time and firmware 1.006 keeps it open after a response, so a reused
  connection held the controller's only slot until its 10-second idle timeout.
  Each poll now makes three short connections instead of reusing one.

### Upgrade

- Update through HACS and restart Home Assistant. No entities, options, or
  services change.
- This release has not been validated on a live controller. If entities become
  unavailable or the controller resets more often, return to 2.2.2.

## [2.2.2] - 2026-10-09

### Changed

- Rename the default Time-lapse switch label to Time Lapse Mode, matching
  Maintenance Mode and Blackout Mode. Preserve its unique ID and behavior.
- Link README guides to the published documentation site and update control
  names in the documentation.

### Upgrade

- Update through HACS and restart Home Assistant to load the new default label.
  Custom entity names remain unchanged.
- Includes the PWM readback fix from 2.2.1. No controller behavior or polling
  changes are introduced by this release.

## [2.2.1] - 2026-10-09

### Fixed

- Accept PWM readback values up to 1024, observed on firmware 1.006. The previous
  1000 limit rejected the entire state response and marked all entities
  unavailable after repeated polls, even while the controller kept operating.
- Keep the outgoing 0-1000 command scale unchanged; full-output readback displays
  as maximum brightness in Home Assistant.

### Upgrade

- Update through HACS and restart Home Assistant. If you disabled the integration
  while investigating unavailable entities, re-enable it after the update.
- This corrects state validation. Separately observed HTTP connection resets
  remain unexplained and are not claimed to be fixed by this release.

## [2.2.0] - 2026-10-08

### Added

- Display selected daily and weekly curves together in the compact, read-only
  Day Planner card. Resolve weekly programs using the controller timezone and
  fallback assignment; show planner and program details in legend hover labels.
- Optional per-channel Weather Profile selectors assign existing profiles or
  None, using stable profile IDs and checking availability before writes.
- Read-only planning snapshot action and offline browser checks for the graph
  and narrow dashboard layout.

### Upgrade and validation

- Download through HACS, restart Home Assistant, and refresh the dashboard.
  Enable Weather Profile selectors in the device entity settings if wanted.
- Edit schedules and weather effects in the controller interface. Existing
  day/week automation actions retain their behavior.
- No functional changes since the compact-graph build; this release adds the
  final documentation updates and stable version number.
- 536 mocked Python tests pass with 100% statement coverage, plus eight frontend
  unit tests and two Chromium browser tests. Automated validation does not
  establish long-duration controller stability.

## [2.2.0-feature-weather-schedule-editor-beta.2] - 2026-10-08

### Changed

- Keep the Day Planner card compact and read-only, with daily and weekly curves
  together and planner/program details in legend hover labels.
- Remove the beta schedule editor and its save action; edit schedules in the
  controller interface. Retain weather-profile selectors and existing day/week
  service actions.

### Install and validation

- Select this beta in HACS, restart Home Assistant, and refresh the dashboard to
  load the compact card. The graph still includes the active weekly program.
- Includes the latest changes from PR #15. Stable v2.1.2 remains available.
- 536 mocked Python tests pass with 100% statement coverage, plus eight frontend
  unit tests and two Chromium browser tests. Strict types, formatting, and the
  documentation build pass locally.
- Validation was offline; no real controller or Home Assistant was changed.
  Check that the graph retains the expected daily/weekly curves and the editing
  controls are gone. Weather-profile selectors remain optional.

## [2.2.0-feature-weather-schedule-editor-beta.1] - 2026-10-08

### Added

- Optional weather-profile assignment selectors using stable profile IDs.
- Named program curves and weekly assignments in the existing Day Planner card,
  with controller-timezone resolution and explicit planner labels.
- Table-based curve editing with preview, Save/Discard, retained drafts on errors,
  shared-program warnings, and stale-edit checks before writes.
- Offline browser tests for editor interaction and mobile layout in CI.

### Install and validation

- Enable beta versions in HACS, select this exact version, and restart Home
  Assistant. Refresh the dashboard to load the updated Day Planner card.
- Enable each optional Weather Profile select from the device's entity settings.
  This beta edits existing profiles' assignments and existing schedules; create
  profiles and programs in the controller interface.
- Includes all changes from PR #15, based on stable v2.1.2. Stable v2.1.2 remains
  available separately.
- 549 mocked Python tests pass with 100% statement coverage, plus 11 frontend unit
  tests and three Chromium browser tests. Strict types, formatting, documentation,
  HACS, and Hassfest checks pass.
- The implementation and validation were offline; no live HA or controller was
  changed. Hardware validation remains outstanding. Check profile selection,
  named weekly curves, Save/Discard, and persistence after restarting HA.
- Saving a shared program affects every channel using it. A timeout can leave
  the write outcome uncertain; reload current values before retrying. Revision
  checks cannot make writes atomic against simultaneous vendor-interface edits.

## [2.1.2] - 2026-10-08

### Fixed

- Remove obsolete PWM lights, switches, fixed-value numbers, and manager selects
  when the controller reports fewer channels, including after integration reloads.
  Preserve surviving entities and skip reconciliation after a failed refresh.
- Allow sensor setup when a temperature probe has a null reading, then discover
  it when readings return without creating duplicate entities.
- Remove obsolete maintenance entities after offline configuration changes and
  retain applicable entities and their settings across reloads.
- Keep legacy DST tracking disabled if its initial synchronisation write fails.
- Prevent queued commands from reopening an unloaded coordinator's connection,
  stop pending refreshes on close, and cancel scheduled reboot tasks on unload.

### Upgrade and validation

- Update through HACS and restart Home Assistant. Beta versions are not required.
- Includes all fixes from PR #14; no functional changes since the tested beta.
- The beta was reported to work in live Home Assistant. Edge-case failures and
  lifecycle behaviour were verified offline with mocked controller responses.
- 521 Python tests pass with 100% statement coverage, and all eight validation
  checks pass.

## [2.1.2-fix-channel-entity-reconciliation-beta.1] - 2026-10-08

### Fixed

- Remove obsolete PWM lights, switches, fixed-value numbers, and manager selects
  when the controller reports fewer channels, including after integration reloads.
  Preserve surviving entities and skip reconciliation after a failed refresh.
- Allow sensor setup when a temperature probe has a null reading, then discover
  it when readings return without creating duplicate entities.
- Remove obsolete maintenance entities after offline configuration changes and
  retain applicable entities and their settings across reloads.
- Keep legacy DST tracking disabled if its initial synchronisation write fails.
- Prevent queued commands from reopening an unloaded coordinator's connection,
  stop pending refreshes on close, and cancel scheduled reboot tasks on unload.

### Install and validation

- Enable beta versions in HACS, select this exact version, and restart Home
  Assistant. This prerelease includes all changes from PR #14; stable 2.1.1 remains
  available separately.
- 521 mocked Python tests pass with 100% statement coverage. Strict type,
  formatting, documentation, frontend, HACS, and Hassfest checks pass.
- The lifecycle audit was entirely offline. This build has not been deployed to
  live Home Assistant or tested by changing controller outputs or configuration.

## [2.1.1] - 2026-10-08

### Changed

- Rename the default Blackout control label to Blackout Mode to match Maintenance
  Mode. Preserve the entity unique ID and control behaviour.
- Refresh the README and installation guide for the HACS default catalogue,
  current maintenance features, and firmware guidance. Label the older screenshot.

### Upgrade notes

- Update through HACS and restart Home Assistant to load the new default label.
- No controller behaviour or configuration changes are included in this patch.

## [2.1.0] - 2026-10-08

### Added

- Add firmware 1.006+ blackout and operating mode entities, optional maintenance
  timeout, channel level/exclusion controls, and an optional estimated end sensor.
- Keep Maintenance Mode on during blackout; turning it off ends either session.
  Remove the redundant resume button/action from the initial maintenance beta.

### Reliability

- Validate controller responses before updating caches and preserve valid data on
  malformed responses. Allow optional and unknown firmware fields.
- Separate expected read failures from programming errors, retain tracebacks, and
  report persistent weather/configuration failures and recovery without warning spam.
- Correct factory-reset backup descriptions and expand troubleshooting guidance.

### Upgrade and validation

- Update through HACS and restart HA. Maintenance configuration and estimated-end
  entities default to disabled; existing enabled entities retain their settings.
- Replace the beta.1 resume action with `switch.turn_off` targeting Maintenance Mode.
- 477 mocked Python tests pass with 100% statement coverage; eight frontend tests
  and strict type, formatting, documentation, HACS, and Hassfest checks pass.
- The reliability beta was reported to work in real HA. Additional live tests of
  the combined build were not performed; physical transitions, exclusions, timeout
  expiry, and restart behaviour remain unverified together on hardware.

## [2.1.0-feature-maintenance-blackout-beta.3] - 2026-10-08

- Combine maintenance/blackout controls with response validation and failure
  handling from PRs #12 and #13 for integration testing before v2.1.0.
- Preserve the existing optional-entity defaults and maintenance switch semantics.

## [2.1.0-feature-maintenance-blackout-beta.2] - 2026-10-08

### Changed

- Remove the redundant Resume Normal Operation button and action. Turn off the
  Maintenance Mode switch to end maintenance or blackout. Remove the obsolete
  button from the entity registry when upgrading from beta.1.
- Disable Maintenance Ends At by default for newly discovered entities. Existing
  enabled sensors remain enabled and can be disabled in the device entity settings.
- Clarify that the default maintenance timeout is 24 hours and is configurable.

### Upgrade notes

- Select beta.2 in HACS and restart Home Assistant. The obsolete resume button is
  removed automatically. Existing Maintenance Ends At sensors stay enabled; disable
  yours in the device's entity settings if unwanted.
- Replace any beta.1 `sunriser.resume_normal_operation` actions with
  `switch.turn_off` targeting the controller's Maintenance Mode switch.

### Testing

- 421 mocked Python tests pass with 100% statement coverage.
- Strict Pyright, mypy, Black, and the strict documentation build pass.
- Regression checks cover removing the obsolete button, stopping blackout using
  Maintenance Mode, and preserving an explicitly enabled end-time sensor on reload.

## [2.1.0-feature-maintenance-blackout-beta.1] - 2026-10-08

### Added

- Add firmware 1.006+ blackout and resume controls, operating mode and estimated
  maintenance end sensors, and optional maintenance timeout, level and exclusion
  configuration entities.
- Preserve the existing maintenance switch's session semantics during blackout.
- Document the verified vendor maintenance protocol and remaining hardware checks.
- Correct factory-reset backup descriptions.

### Upgrade notes

- Enable beta versions in HACS, select this release, and restart Home Assistant.
- New maintenance and blackout controls require controller firmware 1.006 or newer.
- Maintenance timeout, per-channel level, and exclusion configuration entities are
  disabled by default; enable the ones you want from the device's entity list.
- The existing maintenance switch stays on during blackout because the maintenance
  session remains active. Use the operating mode sensor to distinguish the modes.
- Maintenance expiry remains controlled by the firmware. The estimated end sensor
  depends on the controller reporting a remaining duration.

### Testing

- 423 mocked Python tests pass with 100% statement coverage; eight frontend tests pass.
- Strict Pyright, mypy, Black, and the strict documentation build pass.
- Live controller testing is still needed for fades, exclusions, timeout expiry,
  changes during an active session, physical-button interaction, and HA restarts.

## [2.0.1-fix-report-controller-read-failures-beta.1] - 2026-10-08

### Changed

- Distinguish expected controller read failures from programming errors, retaining
  tracebacks for unexpected failures. Warn once after repeated weather/configuration
  read failures and log recovery, with independent read-freshness tracking.
- Validate controller state, configuration, and weather responses before publishing
  them. Invalid data preserves the last valid response; optional and unknown fields
  remain supported. Treat truncated weather data as a failed read.

### Testing and upgrade notes

- Includes response validation from PR #12 and failure handling from PR #13,
  based on v2.0.0. This beta does not include PR #11 maintenance/blackout features.
- Select this exact version in HACS with beta versions enabled, then restart HA.
  When switching from the 2.1.0 maintenance beta, its additional entities will no
  longer be provided by this version.
- 446 mocked Python tests pass with 100% statement coverage; eight frontend tests
  pass. Strict Pyright, mypy, Black, and the strict documentation build pass.
- Real controller testing is still needed to confirm valid firmware responses are
  accepted and polling, control, and recovery behave as expected.

## [2.0.0] - 2026-10-08

### Changed

- Promote the firmware 1.006 integration update to a stable release following real Home Assistant testing, including restarts, with no further crashes reported during that testing.
- Simplify polling to consecutive state, weather, and configuration reads. Remove request splitting, staged startup, rotating polls, deferred metadata queues, forced connection closure, and artificial request pacing.
- Load entities during setup and discover channel, probe, firmware, and weather configuration changes on subsequent polls. Keep configuration read/write ordering and the existing availability grace period.
- Make scheduled daily reboot opt-in; retain explicitly configured reboot settings.
- Add strict repository-wide Python type checks, frontend regression checks, editor setup, refreshed documentation, and copyright notices.

### Fixed

- Report running firmware correctly and stop legacy DST writes on firmware 1.006 and newer.
- Route service calls to the selected controller and create unique backup/export files without overwriting existing files.
- Update fixed-value and manager entities immediately after successful writes; preserve their old values after failed writes.
- Recover correctly after failed setup or polling, clear stale offline repairs, and update dynamically discovered entities.
- Preserve unassigned week-planner days and classify raw sensor readings correctly.
- Prevent overlapping or stale Day Planner card responses, including when changing controllers or reconnecting.
- Restore missing English UI labels and update reboot and recovery help text.

### Upgrade notes

- This release targets controller firmware 1.006. Compatibility with older firmware has not been verified for the simplified polling strategy.
- The poll interval remains configurable and defaults to 30 seconds. Each poll now reads state, weather, and configuration.
- Existing explicit scheduled-reboot settings remain effective; review them if you no longer need daily reboots.
- With multiple loaded controllers, supply `device_id` in service calls and Day Planner cards.
- Backup/export filenames include a controller identifier and unique suffix. Restore automations should use the returned `path` instead of constructing filenames.
- Restart Home Assistant after updating through HACS.

## [1.7.2-simplify-firmware-1006-requests-beta.3] - 2026-10-08

### Changed

- Add strict Python type checking across the integration, tests, and documentation hook, with a reproducible VS Code environment and CI check.
- Type the coordinator's initial empty state correctly and expose shared coordinator fields through public names.
- Refresh installation, configuration, service, and troubleshooting guides; add Day Planner card setup examples and remove obsolete firmware review notes.
- Synchronize English UI text for reconfiguration, scheduled reboot options, and offline repairs. Describe daily reboot as optional and remove the automatic-recovery guarantee.

### Testing

- Intended for testing on controller firmware 1.006; retains beta.2 polling and control behaviour.
- 390 mocked Python tests pass with 100% statement coverage; all eight frontend tests pass.
- Strict Pyright, mypy, formatting, and documentation checks pass.

## [1.7.2-simplify-firmware-1006-requests-beta.2] - 2026-10-08

### Fixed

- Publish acknowledged configuration changes to HA immediately so fixed-value sliders and manager selects do not display the old value until the next poll. Failed writes retain the previous value.
- Report raw sensor readings without a temperature device class or invented temperature unit.
- Clear controller-specific offline repairs after a successful reload and when removing the integration entry.
- Preserve unassigned (`null`) week-planner days instead of raising an error while decoding them.
- Keep Day Planner card responses tied to the selected controller, discard obsolete responses after reconfiguration/disconnection, and prevent overlapping refreshes. Refresh immediately on reconnect and apply changed refresh intervals safely.

### Notes

- Includes the request simplification from beta.1, which passed the user's initial real-HA smoke test. The fixes in this release still need hardware testing.
- The missing HACS listing icon is an upstream HACS issue; the bundled SunRiser icon is already valid. The troubleshooting documentation now explains this limitation.

### Validation

- Regression tests reproduce the failures against the previous code and pass with these fixes.
- 390 mocked Python tests pass with 100% statement coverage; eight card lifecycle tests pass in Node.
- Black, strict mypy, and the strict documentation build pass.
- These follow-up fixes have not been tested on a live controller.

## [1.7.2-simplify-firmware-1006-requests-beta.1] - 2026-10-08

### Changed

- Remove configuration request splitting, staged startup, rotating state/weather polls, deferred metadata queues, and queued DST ticks. Each poll now fetches state, weather, and full channel/sensor configuration.
- Allow normal HTTP connection reuse and remove the global request lock. Keep configuration read/write ordering and acknowledged-write caching.
- Load entity platforms during setup; discover channel and sensor changes on the next successful poll. Preserve firmware reporting, native DST handling, availability grace, per-controller repairs, service routing, and export protections.
- Reduce the coordinator from 1,028 to 702 lines.

### Upgrade notes

- This experimental release builds on `v1.7.2-1.006-beta.2` and is intended for testing with controller firmware 1.006.
- Daily reboot now defaults to off. Existing explicit reboot settings remain effective; disable it in the integration options if you want to test without scheduled reboots.
- The configured poll interval remains unchanged (30 seconds by default), but each poll now performs consecutive state, weather, and configuration reads.
- With multiple loaded controllers, service calls and Day Planner cards still require `device_id`. Export automations should still use the returned `path`.
- If the simplified request strategy causes controller instability, return to `v1.7.2-1.006-beta.2`.

### Validation

- 383 mocked tests pass with 100% statement coverage.
- Black, strict mypy, and the strict documentation build pass.
- No live controller validation has been performed for this change. Firmware 1.006 is assumed to tolerate larger requests and consecutive connections; controller stability and older firmware compatibility remain unverified.

## [1.7.2-1.006-beta.2] - 2026-10-08

### Fixed

- Give every backup and firmware export a unique filename and create it exclusively, preventing silent overwrites across controllers or repeated calls.
- Deduplicate manual and DHCP setup by endpoint, adopt MAC identity for discovered manual entries, and reject conflicting reconfiguration.
- Preserve acknowledged configuration writes when an older, multi-tick refresh finishes; failed writes leave the cache unchanged.
- Wait for sensor units and decimal scaling before creating new temperature entities or decoding readings.
- Track offline repairs per controller, so another controller's recovery cannot clear the warning.
- Reject invalid day-planner hours and minutes while retaining the `24:00` end-of-day marker.
- Remove stale channel registry entries at startup as well as during live configuration changes.
- Cancel scheduled reboot callbacks and close HTTP sessions when integration setup fails or is cancelled.
- Keep unavailable entities unavailable until a state request succeeds; auxiliary refreshes cannot report a false recovery.
- Poll state before retrying failed DST writes on older firmware, and cancel pending writes when DST Auto-Track is disabled.
- Fetch channel types and names alongside activation changes so newly activated pumps are created as switches immediately.
- Discover weather sensors after startup, including recovery from an initial weather request failure.
- Route services to an explicitly selected controller with `device_id` when multiple controllers are loaded, and ignore unloaded entries. Single-controller calls remain compatible; the Day Planner card supports the same selection.

### Upgrade notes

- With multiple loaded controllers, service calls and Day Planner cards must specify `device_id`. Calls with one loaded controller remain compatible.
- Backup and firmware exports now use unique filenames. Automations should use the returned `path` rather than constructing a filename.
- Newly connected temperature sensors appear after their metadata is fetched at the next periodic configuration refresh, preventing unscaled readings.

### Validation

- 399 mocked tests pass with 100% statement coverage, including 61 regression cases added since beta.1.
- Black, strict mypy, Hassfest, and the strict documentation build pass.
- No live controller requests were made during beta.2 validation; hardware testing is still required before a stable release.

## [1.7.2-1.006-beta.1] - 2026-10-08

### Fixed

- Report running `factory_version` in the firmware sensor and device info instead of the saved configuration version. Refresh it with the existing periodic configuration reads and update the HA device registry.
- Retire DST Auto-Track and remove its registry entry on firmware 1.006 or newer, where DST is handled by the firmware. Prevent restored or queued HA DST writes; retain the switch for older firmware.
- Retry failed startup configuration chunks instead of silently skipping their keys.
- Publish a separate connectivity result after a transient failed poll without mutating the previous coordinator snapshot. Existing three-poll availability grace remains unchanged.

### Validation

- 338 mocked tests pass with 100% statement coverage, including DST cleanup at startup and after a firmware upgrade without reloading HA.
- Integration formatting and strict type checks pass. Controller verification used read-only requests; real-device output tests were excluded.

## [1.7.1] - 2026-04-19

### Fixed

- **Reduced config chunk limit to 250 bytes** - the previous 450-byte cap did not account for HTTP request-line and header overhead; device logs showed `element N is not msgpack str` errors and watchdog resets with chunks above ~300 bytes, so the limit is lowered to keep the full TCP payload well within the WizFi360's AT+IPD single-event capacity

## [1.7.0] - 2026-04-07

### Added

- **Dynamic entity add/remove** - PWM light, switch, number, and select entities are added and removed at runtime when channels are activated or deactivated on the device, without requiring a full integration reload; DS1820 temperature sensors are also added dynamically as new probes appear
- **Scheduled daily reboot** - a configurable time (default 04:00) at which the coordinator automatically reboots the device, reducing WizFi360 temp-file accumulation crashes; can be disabled or rescheduled via the options flow
- **Time-lapse switch** - enables/disables the device's timewarp mode (~1800x planner speed); weather simulation is suspended while active
- **DST Auto-Track switch** - keeps the device's `summertime` config in sync with the HA timezone automatically; fires immediately on enable and replaces one poll tick on DST transitions so every tick still makes exactly one HTTP request

### Fixed

- **No watchdog resets during startup** - init PWM config chunks are now drained one per tick (one HTTP request per scan interval), preventing AT+IPD buffer overflow and WizFi360 watchdog crashes on first load
- **No double requests per tick** - new DS1820 sensor ROMs and weather program names discovered during state/weather ticks are queued and fetched on the next PWM config tick; no tick ever makes two back-to-back HTTP requests
- **Reset PWM config refresh counter on recovery** - prevents the large batch refresh from firing on the first tick immediately after a device reboot
- **Timelapse switch stuck ON** - the device omits `timewarp` from `/state` when inactive; the coordinator now resets it to `0` before merging each fresh state response
- **Device name falls back to model** - when `name` config key is `None` (factory default), the HA device name now uses the model string (e.g. "SunRiser 10") instead of the IP address

### Changed

- **Weather polled every 5th tick** - `/weather` is fetched once every 5 ticks (~2.5 min) instead of every other tick, reducing SD card writes without impacting state responsiveness
- **Chunk config POST bodies by msgpack size** - config read requests are split at a 450-byte cap (aligned with WizFi360 AT+IPD buffer limits) rather than a fixed key count
- **Weather sensor zero-tick labels** - when `*_next_state_tick` is 0, attributes now show a human-readable string (`no clouds today`, `no rain today`, etc.) instead of `Unknown`
- **Weather `*_active` attributes are now conditional** - only emitted when the firmware reports that subsystem as configured in the weather program
- **Listener notification deferred until final config chunk** - entity listeners are not fired mid-refresh while chunks are still being drained

## [1.6.4-dynamic-stale-devices-beta.7] - 2026-04-07

### Fixed

- **DST Auto-Track no longer goes unavailable after options change** - changing the scan interval (e.g. 60 s -> 30 s) triggered a redundant `PUT /` in `async_added_to_hass` even though the `hass.data` bridge had already restored `_dst_auto_track`. The extra request fired immediately after init, causing rapid back-to-back TCP connections that reset the WizFi360 and made the entity go unavailable. The recorder path is now skipped when the bridge has already restored the value.

## [1.6.4-dynamic-stale-devices-beta.6] - 2026-04-06

### Changed

- **Weather polled every 5th tick** - `/weather` is now fetched once every 5 ticks (~2.5 min at 30 s default) instead of every other tick. `/state` fills the remaining 4 ticks. This reduces SD card writes on the device (the firmware serialises the weather response to a temp file per request) while keeping state updates responsive.
- **Weather sensor zero-tick labels** - when `*_next_state_tick` is 0 (no event scheduled for today), attributes now show a human-readable string (`no clouds today`, `no rain today`, `no thunder today`, `no moon tonight`) instead of `Unknown`.
- **Weather `*_active` attributes are now conditional** - `clouds_active`, `thunder_active`, `moon_active`, and `rain_active` are only included in entity attributes when the firmware reports that subsystem as configured in the weather program. Previously all four were always emitted, showing `false` for subsystems not present in the program.

## [1.6.4-dynamic-stale-devices-beta.5] - 2026-04-06

### Changed

- **Default poll interval reverted to 30 s** (was 60 s) and PWM config refresh interval reverted to 30 min (60 ticks) - real-hardware testing showed the 60 s interval caused missed state transitions; 30 s provides a better balance between responsiveness and WizFi360 stability.

### Docs

- **Full MkDocs site** - README content migrated into structured pages (Installation, Configuration, Services, Troubleshooting); all values (port, poll interval, PWM max, init time, reboot time) are now pulled dynamically from `const.py` and `coordinator.py` so the docs are always in sync with the code.
- **Docker docs preview** - `Dockerfile.docs` added; run `docker build -f Dockerfile.docs -t sunriser-docs . && docker run -p 8000:8000 sunriser-docs` to preview locally.
- **CI docs validation** - validate workflow now builds the MkDocs site with `--strict` on every push; deploy workflow publishes to GitHub Pages on `main`.

## [1.6.4-dynamic-stale-devices-beta.4] - 2026-04-05

### Fixed

- **DST auto-track state survives reconfigure/options reload** - `_dst_auto_track` is now saved to a `hass.data` bridge on `async_unload_entry` and restored in the coordinator constructor, so the DST switch is not reset to `False` when the integration reloads within the same HA session. HA restarts continue to be handled by `RestoreEntity` via the recorder.

## [1.6.4-dynamic-stale-devices-beta.3] - 2026-04-04

### Fixed

- **Drain PWM config chunks one per tick during init** - init tick 2 now queues all PWM/sensor config key chunks into `_pending_refresh_chunks` on the first call, then drains exactly one chunk per tick. This prevents back-to-back TCP connections during startup from triggering WizFi360 AT+IPD corruption and watchdog resets.

## [1.6.4-dynamic-stale-devices-beta.2] - 2026-04-02

### Added

- **Scheduled daily reboot** - a user-configurable time (default 04:00) at which the coordinator automatically reboots the device, reducing the risk of the WizFi360 accumulating temp files and crashing. Enabled by default; can be disabled or rescheduled via the options flow.

### Changed

- **Default scan interval raised to 60 s** (was 30 s) to halve the HTTP request rate against the WizFi360 and reduce the chance of buffer-overflow crashes.
- **PWM config refresh interval raised to 4 h** (240 ticks at 60 s) from 30 min, reducing the frequency of large config POST requests that stress the WiFi module.

### Internal

- Dockerised CI: all six validate.yaml stages (tests, lint, mypy, docs) now run via `docker compose -f docker-compose.test.yml`.

## [1.6.4-dynamic-stale-devices-beta.1] - 2026-04-01

### Changed

- **Chunk config POST bodies by size instead of key count** - config read requests are now split by msgpack body size with a 450-byte cap, keeping batching tunable and better aligned with the WizFi360 buffer limits than the previous fixed 25-key chunks.

## [1.6.3] - 2026-03-31

### Changed

- Merged branch `dst-timelapse-modes-beta` into main to introduce day light saving time syncing as the controller is dumb when it comes to knowing if it should be on or off. Also includes a time lapse switch to enable or disable the time lapse feature of the controller.

## [1.6.3-dynamic-stale-devices-beta.7] - 2026-03-30

### Changed

- **Queue PWM config refresh chunks, drain one per tick** - replaced `async_refresh_pwm_config` with `_enqueue_pwm_refresh` + `_async_drain_one_refresh_chunk`. The full key list is split into <= 25-key chunks at enqueue time; each coordinator tick drains exactly one chunk, preserving the one-request-per-tick contract even when the key list spans multiple batches. Listener notification is deferred until the final chunk is applied.

## [1.6.3-dynamic-stale-devices-beta.6] - 2026-03-30

### Fixed

- **Chunk large config requests to <= 25 keys per POST** to avoid overflowing the WizFi360 AT+IPD buffer. Requests larger than ~600 bytes were being split across two AT+IPD events; the MCU firmware misread the second chunk as additional msgpack array elements, producing `!!! element N is not msgpack str` errors and eventual watchdog resets.
- **Reset PWM config refresh counter on device recovery** so the large batch refresh does not fire on the first tick immediately after a reboot, preventing cascading watchdog crashes.

## [1.6.3-dynamic-stale-devices-beta.5] - 2026-03-30

### Fixed

- **Only signal listeners when config actually changed** so the _check_entities callbacks in each platform don't run every tick.

## [1.6.3-dynamic-stale-devices-beta.4] - 2026-03-29

### Changed

- **Merged latest `main` into this beta line** - brings in the time-lapse switch, DST auto-track switch, device-name fallback to model, and the missing translation strings fix while keeping the dynamic entity polling changes from this branch

## [1.6.3-dynamic-stale-devices-beta.3] - 2026-03-29

### Tests

- Updated coordinator tests to reflect the new pwm_config tick trigger (`_ticks_since_pwm_refresh` counter instead of `_next_refresh_index = 2`); sensor and weather program name fetch tests rewritten as two-tick scenarios (state/weather tick queues keys, pwm_config tick drains them)

## [1.6.3-dynamic-stale-devices-beta.2] - 2026-03-29

### Fixed

- **Device instability with dynamic entities** - the `pwm_config` slot was added to `_REFRESH_SEQUENCE` in beta.1, which caused the WizFi360 TCP stack to become unresponsive for ~30-minute periods. The sequence is reverted to `(state, weather)` and PWM config is instead refreshed every 60 ticks (~30 min at the default 30 s interval), replacing one normal tick rather than adding an extra request
- **No more double requests per tick** - new DS1820 sensor ROMs and weather program names discovered during state/weather ticks are now queued in `_pending_config_keys` and fetched in bulk on the next pwm_config tick, so no tick ever makes two back-to-back HTTP requests

## [1.6.3-dynamic-stale-devices-beta.1] - 2026-03-28

### Added

- **Dynamic entity add/remove** - PWM light, switch, number, and select entities are now added and removed at runtime when channels are activated or deactivated on the device, without requiring a full integration reload; DS1820 temperature sensors are also added dynamically as new probes appear

### Changed

- **Staggered polling - one request per tick** - the coordinator round-robin now cycles through three slots (`state -> weather -> pwm_config`) so every poll tick sends exactly one HTTP request; previously the state tick fired a second `POST /` to re-check PWM config in the same interval, which could race the WizFi360 TCP teardown window

## [1.6.3-dst-timelapse-modes-beta.3] - 2026-03-29

### Fixed

- **en.json** - Was missing string names for the new devices as well resulting in still only showing the IP address rather than the name of the new tools.

## [1.6.3-dst-timelapse-modes-beta.2] - 2026-03-29

### Fixed

- **Device name falls back to model** - when the device's `name` config key is `None` (factory default), the HA device name now uses the model string (e.g. "SunRiser 10") instead of the IP address; all entities now show as "SunRiser 10 - Time-lapse" rather than "192.168.0.13 - Time-lapse"
- **Timelapse switch stuck ON** - the device omits `timewarp` from `/state` when inactive (confirmed on real hardware); the coordinator now resets `timewarp` to `0` before merging each fresh state response, so the switch correctly reflects off after being disabled

## [1.6.3-dst-timelapse-modes-beta.1] - 2026-03-29

### Added

- **Time-lapse switch** - enables/disables the device's timewarp mode (~1800x planner speed); weather simulation is suspended while active
- **DST Auto-Track switch** - keeps the device's `summertime` config in sync with the HA timezone automatically; fires immediately on enable and replaces one poll tick when a DST transition is detected, so every tick still makes exactly one HTTP request

## [1.6.2] - 2026-03-28

### Added

- **Diagnostics** - `diagnostics.py` implements `async_get_config_entry_diagnostics`; redacts the host but exposes coordinator config and state for HA diagnostic reports
- **Entity translations** - `strings.json` and `icons.json` added; all entity names and icons now use translation keys instead of hardcoded strings

### Fixed

- **Password field removed** - the SunRiser device has no authentication mechanism; the `password` field has been removed from the config flow, coordinator, and all tests

### Changed

- **DHCP discovery reloads on IP change** - if a known device is rediscovered with a new IP, the existing config entry is updated and reloaded instead of prompting the user again
- **Fixed value and manager entities disabled by default** - `SunRiserPWMFixedNumber` and `SunRiserPWMManagerSelect` now have `entity_registry_enabled_default = False`. Both are advanced config set once at install time.
- **Uptime sensor disabled by default** - `SunRiserUptimeSensor` changes on every poll and adds noise to history. Enable it manually if needed.

## [1.6.1-beta.1] - 2026-03-27

### Fixed

- **Service action error handling** - all service handlers now raise `HomeAssistantError` on device communication failures (`aiohttp.ClientError`) instead of propagating raw exceptions; file I/O failures in backup/restore/download handlers raise `HomeAssistantError` on `OSError`; `handle_get_weekplanner` also catches `msgpack.UnpackException` for malformed device responses
- **Day planner `None` guard** - `async_get_dayplanner` now skips marker pairs where either value is `None` (a known device quirk where unset config keys return `None`); previously `int(None)` would raise `TypeError`

### Changed

- **Strict type checking** - all Python source files now pass `mypy --strict`; bare `dict`/`list` annotations replaced with fully-typed generics; `DayplannerMarker` TypedDict added to coordinator; service handler response shapes documented as TypedDicts (`_FilePathResponse`, `_ContentResponse`, `_DayplannerScheduleResponse`, `_WeekplannerScheduleResponse`); `EntityCategory` imported from `homeassistant.const`; `ColorMode` imported from `homeassistant.components.light.const`

### Tests

- 18 new tests covering all service handler error paths (`aiohttp.ClientError`, `OSError`, `msgpack.UnpackException`), the day planner `None` guard, and the weekplanner msgpack error path; overall coverage remains at 100%

## [1.6.0] - 2026-03-27

### Fixed

- **Services registered in `async_setup`** - all service actions (`backup`, `restore`, `get_errors`, `get_log`, `get_dayplanner_schedule`, `set_dayplanner_schedule`, `get_weekplanner_schedule`, `set_weekplanner_schedule`, `download_factory_backup`, `download_firmware`, `download_bootload`, `factory_reset`) are now registered once in `async_setup` instead of `async_setup_entry`; prevents duplicate service registration errors when a config entry is reloaded

### Changed

- **4-step init state machine** - replaces `asyncio.sleep()` startup delays with a proper state machine; each of the four init ticks (base config, state, PWM config, weather) makes exactly one HTTP request so the WizFi360 has a full poll interval between connections
- **Deferred platform setup** - entity platforms are not loaded until all four init ticks complete, ensuring PWM names, colors, and weather data are fully populated before any entity is created
- **Sensor ROM discovery during init** - temperature sensor ROMs are discovered in tick 1 (state fetch) and their config keys are batched into the tick 2 request, eliminating a separate config round-trip
- **Request serialisation lock** - `asyncio.Lock` added to the coordinator so only one TCP connection is ever in-flight at a time; prevents concurrent entity writes from crashing the WizFi360 module
- **`PARALLEL_UPDATES`** declared at module level in all platform files - `0` for read-only platforms (`binary_sensor`, `sensor`), `1` for write platforms (`button`, `light`, `number`, `select`, `switch`)
- **Availability logging** - the coordinator now logs a `WARNING` once when the device becomes unavailable (after the grace period) and an `INFO` when it recovers; previously it raised `UpdateFailed` silently on every failed poll without a distinct recovery message
- **Runtime data** - coordinator instance now stored in `ConfigEntry.runtime_data` instead of `hass.data`

## [1.5.4-beta.1 & 1.5.4-beta.2] - 2026-03-26

### Changed

- **Request serialisation lock** - `asyncio.Lock` added to the coordinator so only one TCP connection is ever in-flight at a time; prevents concurrent entity writes from crashing the WizFi360 module

## [1.5.4-beta.0] - 2026-03-26

### Changed

- **4-step init state machine** - replaces `asyncio.sleep()` startup delays with a proper state machine; each of the four init ticks (base config, state, PWM config, weather) makes exactly one HTTP request so the WizFi360 has a full poll interval between connections
- **Deferred platform setup** - entity platforms are not loaded until all four init ticks complete, ensuring PWM names, colors, and weather data are fully populated before any entity is created
- **Sensor ROM discovery during init** - temperature sensor ROMs are discovered in tick 1 (state fetch) and their config keys are batched into the tick 2 request, eliminating a separate config round-trip

## [1.5.3] - 2026-03-26

### Changed

- **Dayplanner schedule caching** - `dayplanner#marker#N` keys are pre-fetched at startup alongside PWM config and served from the coordinator cache; the Lovelace card no longer hits the device on every page load

- **Startup inter-request delays** - 2-second pauses added between each HTTP request during startup (`async_load_device_config` and the initial full snapshot); prevents rapid back-to-back connections overwhelming the WizFi360 on first load

- **Staggered polling** - after the initial startup snapshot, the coordinator now alternates between `/state` and `/weather` refreshes; connectivity (`ok`) is derived from whether the last state fetch succeeded rather than a separate `/ok` ping; eliminates all back-to-back TCP reconnects on WizFi360-based devices

## [1.5.2] - 2026-03-25

### Changed

- **Staggered polling** - after the initial startup snapshot, the coordinator now refreshes only one endpoint per scan interval (`/ok`, `/weather`, `/state` in rotation) instead of hitting all three back-to-back every cycle; reduces rapid successive TCP reconnects on WizFi360-based devices while retaining the last successful values for the endpoints not refreshed on that tick

## [1.5.1] - 2026-03-25

### Added

- **Fixed value number entity** - one `number` entity per active PWM channel exposing `pwm#X#fixed`. Slider from 0-1000 sets the output level used when the channel manager is `fixed`. Writes to the device immediately via `PUT /`.

## [1.5.0] - 2026-03-25

### Added

- **Connectivity binary sensor** - diagnostic `BinarySensorDeviceClass.CONNECTIVITY` entity that reports `true` when `GET /ok` returns `OK` on the latest poll cycle; goes `false` when the device is unreachable
- **`sunriser.get_weekplanner_schedule` service** - reads the week planner program assignment for a PWM channel; returns a dict mapping day names (`sunday`-`saturday`, `default`) to program IDs
- **`sunriser.set_weekplanner_schedule` service** - writes a new week planner schedule for a PWM channel; accepts a dict of day -> program ID; missing days default to 0
- **`sunriser.download_factory_backup` service** - downloads the factory default configuration via `GET /factorybackup` and saves it as a timestamped `.msgpack` file in the HA config directory
- **`sunriser.download_firmware` service** - downloads firmware info via `GET /firmware.mp` and saves it as a timestamped `.msgpack` file
- **`sunriser.download_bootload` service** - downloads bootloader info via `GET /bootload.mp` and saves it as a timestamped `.msgpack` file
- **`sunriser.factory_reset` service** - calls `DELETE /` to reset the device to factory defaults; requires `confirm: true` to prevent accidental use

## [1.4.14] - 2026-03-25

### Fixed

- PWM manager option 3 corrected from `celestial` to `fixed` - the real device web UI shows "Fester Wert" (fixed value); `config_def.json` label was wrong

## [1.4.13] - 2026-03-25

### Added

- **PWM Manager select entity** - one `select` entity per active PWM channel exposing `pwm#X#manager`; options are `none`, `dayplanner`, `weekplanner`, `fixed`; changing the selection writes the new value to the device immediately via `PUT /`
- **Poll grace period** - the coordinator now tolerates up to 2 consecutive missed check-ins before marking entities unavailable; on the third consecutive failure entities go unknown as before; eliminates spurious unavailability caused by transient TCP drops on the ESP8266

### Changed

- `pwm#X#manager` is now fetched at startup alongside name, color, onoff, and max

## [1.4.12] - 2026-03-25

### Fixed

- Use `TCPConnector(force_close=True)` for all HTTP requests so the ESP8266 BEE module always receives a fresh single-use TCP connection; persistent keep-alive connections caused the ESP8266 to send the extended AT+IPD format which the MCU firmware cannot parse, hanging the main loop until the watchdog fired and resetting the device

## [1.4.11] - 2026-03-25

### Changed

- Weather sensor state is now a condition string (`thunder`, `rain`, `cloudy`, `moon`, `clear`) instead of the static program ID integer, enabling HA history recording

## [1.4.10] - 2026-03-25

### Changed

- Weather channel sensors now named after the PWM channel (e.g. "Cool White Weather") instead of the generic "Weather Channel X"
- Weather sensor attributes now include `weather_program_name` (resolved from device config) and `thunder_active`, `moon_active`, `clouds_active`, `rain_active` boolean flags; raw opaque state integers (`clouds_state`, `thunder_state`, `moon_state`) are no longer exposed
- Weather program names are lazy-loaded from the device the first time a program ID is seen

## [1.4.0 - 1.4.8] - 2026-03-24

### Added

- **Day Planner custom card** (`sunriser-dayplan-card.js`) - Lovelace card that renders all active PWM schedules as a 24-hour SVG chart using the same LED colours as the firmware web UI; channel names resolved from the device with no manual configuration required
- **`get_dayplanner_schedule`** now returns `name` and `color_id` alongside `pwm` and `markers`
- Unit tests for all dayplanner coordinator methods and service handlers (100% coverage, 145 tests)

### Fixed

- Card registers itself as a proper Lovelace resource via `lovelace.resources` / `ResourceStorageCollection` - visible in Settings -> Dashboards -> Resources; falls back to `add_extra_js_url` in YAML-mode Lovelace
- Card JS served from `custom_components/sunriser/www/` (picked up by HACS) and registered automatically on integration setup - no manual Lovelace resource entry required
- Card appears in the HA "Add card" picker via `ll-custom-cards-updated` dispatch
- Added `after_dependencies: [frontend, http, lovelace]` and `CONFIG_SCHEMA` to satisfy HACS and hassfest validation

### Changed

- Card refactored to use Lit 3 (`LitElement`, `html`, `css`, `unsafeSVG`) - efficient DOM diffing replaces full shadow DOM teardown on every render
- Card title uses `ha-card`'s native `.header` property; border and grid colours use `var(--divider-color)`; error state styled with `var(--error-color)`

## [1.3.1] - 2026-03-23

### Added

- **`sunriser.get_dayplanner_schedule` service** - reads the day planner schedule for a PWM channel; returns `{"pwm": N, "markers": [{"time": "HH:MM", "percent": N}, ...]}` sorted by time
- **`sunriser.set_dayplanner_schedule` service** - writes a new day planner schedule for a PWM channel; accepts a list of `{time, percent}` markers which the device interpolates linearly; changes persist across reboots (unlike direct PWM state writes which revert after ~1 minute)
- Both services documented in `services.yaml` with HA UI selectors

## [1.2.1] - 2026-03-23

### Fixed

- `sunriser.restore` now accepts backup files saved by `sunriser.backup` - HA's `allowlist_external_dirs` does not include the config directory by default, so the path check now also allows any file inside the HA config directory

## [1.2.0] - 2026-03-23

### Added

- **Reboot button** - new `button` entity (`Reboot`) that calls `GET /reboot` to restart the device directly from HA; uses `ButtonDeviceClass.RESTART` and `EntityCategory.CONFIG`
- **`sunriser.backup` service** - calls `GET /backup`, saves the full device configuration as a `.msgpack` file in `/config/`, and returns `{"path": "..."}` for use in automations
- **`sunriser.restore` service** - reads a `.msgpack` backup file and calls `PUT /restore`, which applies the config and triggers a deep device restart; requires `file_path` parameter
- **`sunriser.get_errors` service** - calls `GET /errors` and returns `{"content": "..."}` with the device error log
- **`sunriser.get_log` service** - calls `GET /log` and returns `{"content": "..."}` with the device diagnostic log
- `services.yaml` with descriptions and field selectors for all four new services

## [1.1.1] - 2026-03-23

### Added

- **DHCP discovery** - devices with a hostname matching `sunriser*` are automatically discovered when they join the network; HA shows a confirmation prompt before adding the entry
- MAC address used as unique ID so a device IP change is handled silently (existing entry updated, no user action needed)

### Fixed

- `DhcpServiceInfo` imported from `homeassistant.helpers.service_info.dhcp` instead of the full DHCP component, avoiding the `aiodhcpwatcher` dependency in tests

## [1.1.0] - 2026-03-23

### Changed

- **Weather channel attributes** now expose `*_next_change_at` / `*_next_at` as UTC ISO datetimes (e.g. `moon_next_change_at: 2026-03-24T00:27:39+00:00`) computed from device uptime ticks - usable directly in HA automations via `| as_datetime`
- Inactive tick fields (value = 0) render as `None` instead of a meaningless past datetime
- Renamed ambiguous raw keys: `cloudticks -> cloud_ticks`, `rainmins -> rain_duration_mins`, `rainfront_start/length -> *_tick`, `stormfront_start/length -> *_tick`, `daycount -> day_count`

## [1.0.6] - 2026-03-23

### Updated

- **Weather simulation sensor** now creates one entity per PWM channel that has a weather program assigned (e.g. `Weather Channel 2`), instead of a single aggregate count sensor
- Each weather channel sensor state = `weather_program_id`; all other fields (`clouds_state`, `cloudticks`, `rainfront_start`, `rainmins`, `moon_state`, etc.) exposed as entity attributes

## [1.0.5] - 2026-03-23

### Added

- **Weather simulation sensor** - new `SunRiserWeatherSensor` entity reading from `GET /weather`; reports the active weather program state per device (endpoint is still under development, failures are non-fatal)
- Expanded unit test coverage for coordinator weather fetching (`test_coordinator.py`), device helper (`test_device.py`), and sensor entities (`test_sensor.py`)

### Fixed

- `manifest.json` version bumped to match CHANGELOG (was stuck at 1.0.3 after the 1.0.4 release)

## [1.0.4] - 2026-03-23

### Added

- Unit test suite covering all integration modules (brightness, config flow, coordinator, init, light, sensor, switch)
- GitHub Actions CI job to run the test suite on every push

### Fixed

- Fixed unclosed `aiohttp.ClientSession` resource leak on entry unload

## [1.0.3] - 2026-03-23

### Fixed

- Fixed brightness scaling: only PWM 1000 reports 100%, and PWM 1-3 no longer reports 0% when on
- Fixed `manifest.json` key ordering (`quality_scale` before `requirements`) to pass hassfest

### Added

- `quality_scale: "bronze"` in `manifest.json`
- `single_config_entry: true` in `manifest.json` - prevents duplicate device entries

## [1.0.2] - 2026-03-23

### Changed

- Added `SPDX-License-Identifier: GPL-3.0-or-later` header to all Python source files
- Added `LICENSE` file (GNU GPL v3)
- Corrected README attribution - upstream source code is GPL v3, not CC BY 4.0
- Added `requirements.txt` for development dependencies (msgpack, aiohttp, pytest, black)
- Added `.gitignore`
- Removed `render_readme` from `hacs.json` (no longer a valid HACS field)
- Fixed `manifest.json` key ordering to satisfy hassfest (`domain`, `name`, then alphabetical)
- Added hassfest and Black formatting jobs to the GitHub Actions validation workflow
- Updated GitHub Actions to `actions/checkout@v5` and `actions/setup-python@v6` (Node.js 24)

## [1.0.1] - 2026-03-22

### Changed

- Added `issue_tracker` and `integration_type` fields to `manifest.json` for HACS compliance
- Added HACS validation GitHub Actions workflow (runs on push and pull request)
- Added brand icon (`custom_components/sunriser/brand/icon.png`) so HACS displays an icon
- Added attribution section to README for CC BY 4.0 compliance with the upstream SunRiser source

## [1.0.0] - 2026-03-22

Initial release.

### Added

- **Light** entities for dimmable PWM channels (`pwm#X#onoff = false`), with brightness control mapped from HA 0-255 to device 0-1000
- **Switch** entities for on/off PWM channels (`pwm#X#onoff = true`) and a **Maintenance Mode** switch
- **Sensor** entities: DS1820 temperature sensors (auto-discovered from state), plus diagnostic sensors for Uptime, Firmware Version, and Hostname
- **Config flow** - UI setup collecting host, port, and optional password
- **Options flow** - configurable poll interval (5-3600 s, default 30 s); changing the interval reloads the integration without re-adding it
- PWM channel names resolved from `pwm#X#color` via a built-in colour ID -> display name mapping (e.g. `4500k` -> "4500K White", `pump` -> "Pump")
- Unused channels (`pwm#X#color = ""`) are skipped - no entities created
- `configuration_url` in device info - HA shows a "Visit device" link to the SunRiser web UI
- Availability tracking - all entities go unavailable when the device is unreachable and recover automatically
- `save_version` (firmware version) included in every config write as required by the device
