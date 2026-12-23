# Proposal: a configuration revision in /state

Status: proposal for a later release of the Rust firmware. Not implemented, and
the integration does not look for it.

## Why

Home Assistant cannot tell whether a setting was changed in the controller's own
interface. It therefore reads all settings again about every five minutes. On a
SunRiser 10 this occupies the only WiFi connection for 1.3 to 1.8 seconds
(estimated from measurements on two controllers), and nearly always returns what
is already known. A change is also noticed up to five minutes late.

`GET /state` is read with every poll anyway. One number in it could say whether
the settings are still the same.

## Interface

One additional key in the map that `GET /state` returns:

| Key | Type | Meaning |
|---|---|---|
| `config_rev` | unsigned integer, 32 bits | Changes whenever a stored setting may have changed |

- Clients compare it with the last value for equality only. It has no order,
  does not count writes, and may wrap around.
- A missing key means that the firmware does not support it. No version check is
  needed, and no other request or answer changes.

## When it changes

After the change is in effect for readers, and before the request that caused it
is answered:

- `PUT /`: once per request, also if the values are the same.
- `PUT /state` with `pwms` on a channel with a fixed value, which stores it.
- `DELETE /` and formatting the SD card.
- Restoring a backup and installing a factory configuration.
- Any other write to the configuration, for example by the firmware itself.

If a write fails, the number changes unless it is certain that nothing was
stored. An unnecessary change costs one read. A missed one leaves clients with
wrong settings.

It must not change through reads, or with the clock, sensors, weather, direct
light control, maintenance, blackout, time-lapse or previews. Otherwise clients
read the settings with every poll, which is worse than today.

## After a restart

Keep the number in RAM and start it at a random value, or one derived from the
clock and a hardware counter. Do not store it on the SD card: that would add a
write to every change and could fail separately from it. Starting at 0 is not
enough, because a client could see the same small number before and after a
restart during which a backup was installed.

Clients still treat a restart as a reason to read everything. The random start
covers restarts they did not notice.

## What a client does

1. Read `/state` and remember `config_rev` as R.
2. If R differs from the value belonging to the settings it holds, read the
   settings.
3. Record R, the value from **before** that read, as belonging to them. A change
   during the read then shows up with the next `/state` and is read again.

Home Assistant would then read the settings only after a change, and once an hour
as a safeguard, instead of every five minutes. For an unattended controller this
means 1 settings read an hour instead of 12, and changes from the controller's
interface would appear with the next poll. The website could use the same number
to notice that another client changed something.

A client's own write changes the number too. It then reads the settings once
more, or skips that if it knows that nobody else wrote in between, which one
number cannot tell. Reading again is the safe choice.

## Compatibility

- Older integrations and the existing website ignore unknown keys in `/state`.
- The answer grows by 16 bytes. Its map already has more than 15 entries, so the
  encoding of its header does not change.
- Firmware 1.006, 1.007 and the C build of 1.008 never have the key. Clients keep
  their current behaviour for them.
- This is an intentional difference from the C firmware. It belongs behind its
  own feature switch, off in the builds that are compared with C, and in the list
  of intentional differences. Comparison tests need to expect the extra key, and
  one more map entry, only when it is on.

## Tests to ask for

- The number is the same after every kind of read, and after hours without a
  write.
- It changes once for each case listed above, including a failed write that
  stored something.
- A read that starts after the answer to a write returns the new settings, and
  `/state` from then on shows a new number.
- It differs after a restart in nearly all of many runs.
- With the switch off, `/state` is identical to the C firmware's.

## Alternatives considered

- **`savecount`**, described in the vendor's list of configuration keys as a
  count of saves. It is not maintained: neither of the two controllers checked
  has a value for it. It would also need a separate request and an SD card read.
- **`ETag` with `If-None-Match`** on `POST /`. HTTP defines a "not modified"
  answer only for `GET` and `HEAD`, and asking would add a request to every poll,
  which occupies the connection too.
- **The time of the last change.** The controller's clock can be set back, and
  two changes can fall into the same second.
- **A push channel.** It would hold the only WiFi connection open permanently.

## Related: the cost of reading settings

Independent of the revision number, each requested setting takes the controller
about 16 to 18 ms, and 22 to 26 ms if it is not stored, because it is looked up
on the SD card by itself. Going through the configuration directory once per
request, or remembering which settings do not exist, would shorten every settings
read, including those of the website.
