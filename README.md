# Healthbox 3 Integration for Home Assistant

[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)

[![hacs][hacsbadge]][hacs]
![Project Maintenance][maintenance-shield]

[![Community Forum][forum-shield]][forum]

_Integration to integrate with [healthbox][healthbox]._

[![Renson][rensonimg]][resonurl]

## About this repository

This is an actively maintained continuation of [rmassch/healthbox-hacs][healthbox] (MIT licensed) - a separate repository sharing that project's history, not a GitHub-linked fork (it won't show up under rmassch's "Forks"). Install via HACS as a custom repository pointing at **this repo's URL**, not upstream's. See [What's New](#whats-new-in-this-repository) below for everything added on top of the original project.

## DISCLAIMER
This is still a work in progress.

## Changing the Host IP

If your Healthbox's IP address changes (e.g. a router restart with no static DHCP lease), you no longer need to delete and re-add the integration:

- **Automatic:** the integration recognizes your device by its serial number and follows it to a new address in two independent ways. When the device stops answering, the integration sends one network broadcast to look for it. Separately, Home Assistant notices when the device requests a new DHCP lease (Healthbox 3 units use the DHCP hostname `HEALTHBOX3<serial>`). Either way the new address is confirmed over HTTP, by serial, before the stored IP is updated. No action or notification is needed. Neither path is instant: broadcasts are blocked on some networks, and DHCP requests are only seen at lease renewal or after a reboot.
- **Manual (immediate fallback):** use **Settings → Devices & Services → Renson Healthbox → three-dot menu → Reconfigure** to update the host (and API key, if used) in place right away; your existing entities and automations keep working either way.

## If your API key stops working

If the Healthbox has forgotten the stored key (e.g. after a device reset), the integration uploads it again at startup. If the device rejects it, or a key stops working while running, the integration keeps going with the features that need no key (boost, airflow, profiles) and shows a **Re-authenticate** prompt on its entry in Settings → Devices & Services. Enter a fresh key there.

A key you activated on the device yourself (for example with Renson's documented `POST /v2/api/api_key`) is detected automatically, even if you never typed it into Home Assistant.

## Diagnostics

Each config entry supports **Download Diagnostics** (Settings → Devices & Services → Renson Healthbox → three-dot menu) for bug reports. It contains the parsed data and every answer exactly as the device sent it, including endpoints the integration does not use yet (`/v1/global`, `/v1/constellation`). The host, API key, serial and warranty numbers, device name, MAC address, IP and Wi-Fi network name are redacted.

**Settings → System → Repairs → three-dot menu → System information** has a *Renson Healthbox* section: whether Home Assistant can reach the device, firmware version, whether the API key is active, poll interval, whether the last poll succeeded, and the number of rooms. It shows no address or serial, so it is safe to paste into a forum post.

Faults the Healthbox reports itself (for example a valve or sensor fault) appear under **Settings → Repairs**, and in the `Error count` sensor. They disappear on their own once the device stops reporting them. Check the Renson app or ask your installer about them. A **Clear device errors** button exists but is **disabled by default**: the device can only clear all faults at once (the same call Renson's app makes), which could dismiss faults you have not looked at. Faults that are still present come back on the next poll.

## Installation

**Requires Home Assistant 2026.6.0 or newer** (raised from 2024.11.3 as of v0.7.0, to resolve security advisories affecting older HA Core releases - see [What's New](#whats-new-in-this-repository)).

### HACS

<!-- #### If published

1. Launch HACS
1. Navigate to the Integrations section
1. "+ Explore & Add Repositories" button in the bottom-right
1. Search for "Renson Healthbox"
1. Select "Install this repository"
1. Restart Home Assistant -->

#### HACS (Manual)

1. Launch HACS
1. Navigate to the Integrations section
1. Click the three dots at the top right
1. Custom Repositories
1. Enter the Repository URL: https://github.com/KDRTT/healthbox-hacs
1. Select Category -> Integration
1. Click Add
1. Close the modal
1. The integration should show up as a new repository, if not, search "Renson Healthbox" in "Explore & Download Repositories"
1. Click the integration & Download
1. Restart Home Assistant

### Home Assistant

1. Go to Settings -> Devices & Services
1. Click on the "+ Add Integration" button at the bottom-right
1. Search for the "Renson Healthbox" integration
1. The integration first looks for a Healthbox on your network. Confirm the one it finds, or pick one if it finds several. If it finds none (broadcasts are blocked on some networks), enter the IP address or hostname.
1. Optionally enter an API key, or leave it blank
1. Submit


## Configuration

### Setup

| field   | required | description |
| ------- | -------- | ----------- |
| host    | yes      | The IP address or hostname of the Healthbox 3. Found automatically when broadcasts reach it. |
| api_key | no       | Enables the sensors and settings marked *API key* below. |

### Options

**Settings → Devices & Services → Renson Healthbox → Configure** sets the **update interval**: how often the Healthbox is polled, 5-300 seconds (default 15). Each poll makes about eight requests to the device plus one per room, so very short intervals put noticeable load on it. Saving reloads the integration.

### API Key
The API key can be requested through the Renson support. They will give you the key if you send an e-mail to  service@renson.be
and mention your device serial number (the setup step shows it).

(See: https://community.home-assistant.io/t/renson-healthbox-3-0/52983/57)

## Entities

Each ventilated room is its own device, linked to the unit. Assign an area to a room device and its entities follow.

### Without an API key

| Entity | Device | Notes |
| ------ | ------ | ----- |
| Airflow ventilation rate | room | Live airflow as % of the room's nominal flow. Not capped at 100%: boost can push it higher. |
| Airflow | room | Live airflow in m³/h |
| Nominal airflow | room | Diagnostic; the room's rated airflow in m³/h, with any `offset` as an attribute |
| Profile (sensor and select) | room | Eco / Health / Intense |
| Boost (fan), Stop boost (button), Boost status | room | See **Boost Control** |
| Boost level, Boost remaining, Boost remaining (formatted) | room | |
| Boost end time | room | When the running boost ends, as a timestamp, so dashboards count down live. Unknown while no boost runs. |
| Default boost level, Default boost duration | room | See **Boost Control** |
| Boost all rooms (fan), with its own defaults | unit | |
| Global air quality index | unit | Attributes `main_pollutant`, `room` and `qualification` |
| Global air quality | unit | The same index as a level: Very good / Good / Moderate / Poor / Very poor |
| Fan flow, Fan power | unit | The unit's fan |
| Fan pressure, Fan voltage, Fan RPM | unit | Diagnostic |
| Error count | unit | Diagnostic; the most recent fault as attributes |
| Clear device errors | unit | Button, diagnostic, **disabled by default**. Clears all faults at once. |
| Firmware version, Connection type | unit | Diagnostic |
| Wi-Fi status, Internet access, Wi-Fi connection error | unit | Diagnostic, Wi-Fi units only. The error reads `none` when there is none. |
| Clock offset | unit | Diagnostic; seconds the unit's clock is ahead of Home Assistant (negative: behind), with its `timezone`. A clock far off can cause the "clock failure" fault. |
| Wi-Fi SSID | unit | Diagnostic, **disabled by default** because it names your network |

### With an API key

| Entity | Device | Notes |
| ------ | ------ | ----- |
| Temperature, Humidity, CO2 concentration, Volatile organic compounds | room | Whichever sensors the room has. A CO2 sensor that has not warmed up after a restart is unavailable rather than 0. VOC has the sensor's `raw` and `concentration_maximum` readings as attributes. |
| Air quality index, Air quality | room | Index with a `qualification` attribute, and the same as a level |
| CO2 threshold | room | The CO2 level (650-2000 ppm) at which demand control ramps up, with the lower end of the range as `minimum`. Only on rooms that support it. |
| Ventilation level | unit | Live whole-house ventilation level, % |
| Power | unit | The whole unit's electrical draw, W |
| Device state | unit | Diagnostic; the unit's process state, `done` when idle (other values during calibration), with `progress` and `remaining` |
| Energy | unit | kWh, integrated from Power, for the Energy dashboard. See **Known limitations**. |
| Demand control | unit | Switch: sensor-driven ventilation on, or the fixed schedule |
| Minimum ventilation level | unit | Device-wide floor, 10-30% |
| Breeze | unit | Switch: Breeze night cooling on or off, with the device's `min_hold_time` and `ramp_time` (seconds) |
| Breeze temperature | unit | Outdoor temperature that triggers Breeze night cooling, 15-35 °C |
| Silent mode, Silent reduction, Silent start time, Silent stop time | unit | Reduced-noise schedule. The times carry every weekday's schedule as `days`, and `uniform` (false when days differ). See **Known limitations**. |

Sensor names are translated (English and Dutch). Entity IDs created by earlier versions are kept.

### Known limitations

- **Silent start and stop times apply to every day.** The device can store a different pair per weekday (Renson's app can set that). These entities show Monday's pair, with all days in their `days` attribute and `uniform: false` when they differ, and write one pair to all seven days. Changing either time overwrites any per-day schedule.
- **Energy is estimated** from one power reading per poll. A gap of more than 15 minutes between readings, an outage, or time while Home Assistant is stopped counts nothing.
- **The settings endpoints are not in Renson's documentation.** Demand control, minimum ventilation, Breeze, CO2 threshold and the silent schedule use the endpoints the device's own web UI uses, and are only enabled with an API key.
- **The fault category is a best-effort label** derived from the error code. The raw code and the device's own description are always shown with it.
- **Air quality levels are not strictly comparable between rooms**: Renson builds each room's index from the sensors that room has.

## Ventilation Profile

Each room also gets a **Profile** Select entity (Eco/Health/Intense) - lets you change the room's ventilation profile directly from the dashboard, same effect as the `change_room_profile` service below.

## Boost Control

Each room with boost support gets a **Fan** entity (`Boost`), plus a **Boost All Rooms** fan that boosts every room at once at one shared level/duration (mirrors the Renson app's own "boost all"; it is on only while every room boosts). A plain tap of the toggle starts boost at that zone's configured defaults — no need to dial in the slider/preset every time:

- **Default Boost Level** (Number, 10-200%) and **Default Boost Duration** (Select) — one pair per room, plus one pair for "all rooms". Configure these once; the fan's toggle then uses them.
- **Stop Boost** (Button) — a one-tap way to stop a room's boost, same effect as turning its fan off.
- The fan's own percentage slider/preset dropdown still work as usual for a one-off adjustment to an already-running boost, without changing the configured default.
- The defaults start from the device's own per-room boost defaults the first time, and are kept across restarts.
- Durations: 5, 10, 15, 20, 30 and 45 min, 1, 2 and 4 hours.
- The fan's 1-100% maps onto the device's 10-200% boost level. The real level is in the fan's `level` attribute, and the remaining seconds in `remaining`. A boost started from Renson's app shows its real level.
- Turning boost off does not stop ventilation: the room goes back to its profile's rate.
- Changing the level or duration of a running boost restarts its countdown. This is how the device works.

## Ventilation Boost Card

A custom Lovelace card (`ventilation-boost-card`) is bundled with the integration and registers itself automatically on startup - no manual "Resources" step needed. Add it to a dashboard as:

```yaml
type: custom:ventilation-boost-card
entity: fan.keuken_living_boost              # required
airflow_sensor: sensor.living_airflow_ventilation_rate
aq_sensor: sensor.living_co2_concentration    # or a VOC sensor; omit for humidity-only rooms
humidity_sensor: sensor.living_humidity
name: Living                                  # optional override
default_preset: "30 min"                      # optional
default_level: 75                             # optional, 10-100
default_level_entity: number.living_default_boost_level        # optional
default_duration_entity: select.living_default_boost_duration  # optional
```

Shows live CO2/VOC/humidity severity, a boost level stepper and duration chips, and a start/stop button. When `default_level_entity`/`default_duration_entity` are set, the stepper/chips mirror those config entities live while the boost is off, instead of a fixed `default_level`/`default_preset`.

## Services
### Start Room Boost
| parameter       | type        | required | description                                     |
| --------- | -------------- | -------- | ----------------------------------------------- |
| device_id      | str      | yes      | The Healthbox 3 Room Device               |
| boost_level    | int           | yes      | The level you want to boost to. Between 10% and 200%  |
| boost_timeout    | int           | yes      | The boost duration in minutes, 5-720  |

### Change Room Profile
| parameter       | type        | required | description                                     |
| --------- | -------------- | -------- | ----------------------------------------------- |
| device_id      | str      | yes      | The Healthbox 3 Room Device               |
| profile_name    | str           | yes      | Eco, Health or Intense (any case)  |

The services work with several Healthboxes: each room device goes to its own unit.

### Stop Room Boost
| parameter       | type        | required | description                                     |
| --------- | -------------- | -------- | ----------------------------------------------- |
| device_id      | str      | yes      | The Healthbox 3 Room Device               |

## What's New in This Repository

Everything below was added on top of the original [rmassch/healthbox-hacs][healthbox] project. Full details for each release are on the [Releases page][releases].

- **Boost as Fan entities** - per-room `Boost` fan plus a `Boost All Rooms` fan, instead of only a service call.
- **Configurable boost defaults** - `Default Boost Level` (Number) and `Default Boost Duration` (Select) per room (and one pair for "all rooms"), so a plain toggle tap starts boost the way you actually want it, no slider/preset dialing needed.
- **Stop Boost button** - a one-tap, automation-friendly way to stop a room's boost.
- **Ventilation Profile select** - change a room's Eco/Health/Intense profile directly from the dashboard.
- **Automatic IP relocation** - the integration recognizes your Healthbox by serial number and updates its stored IP on its own when the device's DHCP lease changes, with a manual **Reconfigure** flow as an immediate fallback.
- **Re-authenticate flow** - if a stored API key stops working, Home Assistant prompts for a fresh one instead of failing silently.
- **Diagnostics download** - redacted config-entry diagnostics for bug reports (host/API key/serial numbers stripped).
- **Bundled brand icon** - proper Renson branding in the UI via Home Assistant's Brands Proxy API, no separate PR to the `home-assistant/brands` repo needed.
- **Bundled Lovelace card** - a custom `ventilation-boost-card` ships with the integration and registers itself as a dashboard resource automatically, no manual "Resources" setup.
- **Sensor polish** - rounded precision on numeric sensors, `Boost Remaining` split into a raw-seconds sensor and a human-formatted one (e.g. `1h 2m 3s`).
- **Security** - minimum supported Home Assistant version raised to `2026.6.0` (v0.7.0), fixing 4 known CVEs (1 critical) that affected the pinned test/dev dependency older releases relied on.
- **Built-in API client (v0.9.0)** - the integration talks to the device directly instead of through `pyhealthbox3`, retries failed reads once, and never repeats a boost command. Much of it is adapted from [TrojanHorsePower/ha-healthbox3][healthbox3] (MIT licensed).
- **Device settings (v0.9.0, API key)** - Demand control, Silent mode and Breeze switches; Minimum ventilation level, Breeze temperature, Silent reduction and per-room CO2 threshold numbers; Silent start/stop times.
- **More sensors (v0.9.0)** - air quality levels, Boost end time, Ventilation level, unit Power and Energy, Firmware version, Connection type and an Internet access binary sensor.
- **Device diagnostics (v0.9.0)** - Device state, Clock offset, Wi-Fi connection error, room Airflow (m³/h) and Nominal airflow; Breeze timing, CO2 range, per-day silent schedule and VOC readings as attributes; a running boost started elsewhere shows its own duration; raw device answers in the diagnostics download.
- **Repairs and system health (v0.9.0)** - device faults appear in Settings → Repairs; the System information page shows the unit's state.
- **Setup by discovery (v0.9.0)** - the Healthbox is found on the network; the API key is a separate, optional step. Changing the address follows the device automatically by broadcast as well as DHCP.
- **Options (v0.9.0)** - configurable update interval (default now 15 s, was 5 s).
- **Fixes (v0.9.0)** - services work with several Healthboxes and stay registered when one is removed; the serial-number migration of old entries now actually runs, and keeps room devices; config flow errors show their messages; controls update immediately after a change.
- **Tests (v0.9.0)** - a test suite against real device captures, run in CI on the minimum and newest Home Assistant.
- **Branding (v0.9.1)** - sharp icon and logo drawn from Renson's vector logo, with white versions for dark themes.

<!-- ## Contributions are welcome!

If you want to contribute to this please read the [Contribution guidelines](CONTRIBUTING.md) -->

<!-- *** -->

[healthbox]: https://github.com/rmassch/healthbox-hacs
[healthbox3]: https://github.com/TrojanHorsePower/ha-healthbox3
[buymecoffee]: https://www.buymeacoffee.com/ludeeus
[buymecoffeebadge]: https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow.svg?style=for-the-badge
[commits-shield]: https://img.shields.io/github/commit-activity/y/KDRTT/healthbox-hacs.svg?style=for-the-badge
[commits]: https://github.com/KDRTT/healthbox-hacs/commits/main
[hacs]: https://github.com/hacs/integration
[hacsbadge]: https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge
[rensonimg]: https://www.renson.eu/Renson/media/Renson-images/renson-logo.png?ext=.png
[resonurl]: https://www.renson.eu/gd-gb/producten-zoeken/ventilatie/mechanische-ventilatie/units/healthbox-3-0
[forum-shield]: https://img.shields.io/badge/community-forum-brightgreen.svg?style=for-the-badge
[forum]: https://community.home-assistant.io/
[license-shield]: https://img.shields.io/github/license/KDRTT/healthbox-hacs.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-@KDRTT-blue.svg?style=for-the-badge
[releases-shield]: https://img.shields.io/github/release/KDRTT/healthbox-hacs.svg?style=for-the-badge
[releases]: https://github.com/KDRTT/healthbox-hacs/releases
