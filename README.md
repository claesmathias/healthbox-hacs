<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/healthbox/brand/dark_logo.png">
  <img alt="Renson" src="custom_components/healthbox/brand/logo.png" height="64">
</picture>

# Renson Healthbox 3 for Home Assistant

[![GitHub Release][releases-shield]][releases]
[![HACS][hacs-shield]][hacs]
[![Tests][tests-shield]][tests]
[![License][license-shield]](LICENSE)

Monitor and control a [Renson Healthbox 3.0][renson] ventilation unit from Home Assistant, over your local network. The integration doesn't use the cloud.

- **Per-room air quality**: CO2, humidity, temperature, VOC and air quality index for every ventilated room.
- **Boost**: any room, or all rooms at once, from a fan card, a button, an automation or the bundled dashboard card.
- **Profiles**: switch each room between Eco, Health and Intense.
- **Device settings**: demand control, minimum ventilation, silent mode and Breeze night cooling.
- **Energy**: the unit's power draw and energy use, ready for the Energy dashboard.
- **Repairs**: Home Assistant tells you when the unit is unreachable, its API key stops working, it reports a fault, or its clock is wrong.
- **Easy setup**: the Healthbox is found on your network, and followed automatically when its IP address changes.

## Requirements

- A Renson Healthbox 3.0 on the same network as Home Assistant.
- Home Assistant 2026.6.0 or newer.
- Optional: an API key from Renson, for room sensors and device settings. See [API key](#api-key).

## Installation

### With HACS (recommended)

[![Open this repository in HACS][hacs-my-shield]][hacs-my]

Or add it by hand:

1. In HACS, open the three-dot menu at the top right and choose **Custom repositories**.
2. Enter `https://github.com/claesmathias/healthbox-hacs`, choose type **Integration**, and click **Add**.
3. Search for **Renson Healthbox**, open it and click **Download**.
4. Restart Home Assistant.

### By hand

Copy `custom_components/healthbox` from the [latest release][releases] into your Home Assistant `config/custom_components/` folder, then restart Home Assistant.

## Setup

[![Add the integration][config-my-shield]][config-my]

1. Go to **Settings → Devices & services → Add integration** and search for **Renson Healthbox**.
2. The integration looks for a Healthbox on your network. Confirm the one it finds, or pick one if it finds several. If it finds none (some networks block broadcasts), enter the unit's IP address or hostname.
3. Enter your API key, or leave the field blank to set up without one. You can add a key later with **Reconfigure**.

### API key

Without a key you get airflow, boost, profiles, the unit's fan and its diagnostics. A key adds the room sensors (CO2, humidity, temperature, VOC, air quality) and the device settings.

Renson support provides keys. Email [service@renson.be](mailto:service@renson.be) with your unit's serial number, which the setup step shows. See also [this forum thread][forum-key].

A key that was already activated on the device, for example by another tool, is detected automatically.

### Options

**Settings → Devices & services → Renson Healthbox → Configure** sets how often the unit is polled: every 5 to 300 seconds, 15 by default. Each poll makes about eight requests plus one per room, so very short intervals put noticeable load on the unit.

## Devices and entities

The unit is one device, and each ventilated room is its own device linked to it. Assign an area to a room device and its entities follow.

Entity names are available in English and Dutch.

### Without an API key

| Entity | Device | Notes |
| --- | --- | --- |
| Boost (fan), Stop boost (button), Boost status | room | See [Boost](#boost) |
| Default boost level, Default boost duration | room | What a plain tap on the boost fan uses |
| Boost level, Boost remaining, Boost end time | room | Boost end time is a timestamp, so dashboards count down live |
| Profile (select and sensor) | room | Eco, Health or Intense |
| Airflow ventilation rate | room | Live airflow as a % of the room's nominal airflow. Boost can push it above 100%. |
| Airflow | room | Live airflow in m³/h |
| Boost all rooms (fan), with its own defaults | unit | |
| Global air quality index, Global air quality | unit | The index, and the same as a level from *Very good* to *Very poor* |
| Fan flow, Fan power | unit | The unit's fan |
| Error count | unit | Faults the unit reports, with the latest as attributes |
| Nominal airflow, Fan pressure, Fan voltage, Fan RPM | diagnostic | |
| Firmware version, Connection type, Clock offset | diagnostic | |
| Wi-Fi status, Internet access, Wi-Fi connection error | diagnostic | Wi-Fi units only |
| Wi-Fi SSID | diagnostic | Disabled by default, because it names your network |
| Clear device errors (button) | diagnostic | Disabled by default. See [Device faults](#device-faults). |

### With an API key

| Entity | Device | Notes |
| --- | --- | --- |
| Temperature, Humidity, CO2, Volatile organic compounds | room | Whichever sensors the room has |
| Air quality index, Air quality | room | |
| CO2 threshold | room | The CO2 level (650-2000 ppm) at which demand control ramps up. Only on rooms that support it. |
| Ventilation level | unit | Live whole-house ventilation level in % |
| Power, Energy | unit | Electrical draw in W, and energy in kWh for the Energy dashboard |
| Demand control | unit | On: sensor-driven ventilation. Off: the fixed schedule. |
| Minimum ventilation level | unit | Device-wide floor, 10-30% |
| Breeze, Breeze temperature | unit | Night cooling, and the outdoor temperature that triggers it (15-35 °C) |
| Silent mode, Silent reduction, Silent start time, Silent stop time | unit | A reduced-noise period each day |
| Device state | diagnostic | `done` when idle; other values during calibration |

## Boost

Each room gets a **Boost** fan, and the unit gets a **Boost all rooms** fan. Boost all rooms is only *on* while every room is boosting.

- **Tap to boost.** Turning the fan on starts a boost at that room's *Default boost level* and *Default boost duration*. Set these once. They start from the unit's own defaults and are kept across restarts.
- **Adjust as you go.** The fan's speed slider and preset choose the level and duration of this boost only, without changing the defaults. Durations run from 5 minutes to 4 hours.
- **Level scale.** The fan's 1-100% maps onto the unit's 10-200% boost level. The real level is in the fan's `level` attribute, and the seconds left in `remaining`.
- **Turning boost off** returns the room to its profile's airflow. Ventilation doesn't stop.
- **Changing a running boost** restarts its countdown. That's how the unit works.
- **Boosts started elsewhere**, for example from Renson's app, show their real level and duration.

## Dashboard card

A `ventilation-boost-card` is bundled with the integration and registered automatically, so there is no resource to add. It shows the room's air quality, a level stepper, duration chips and a start/stop button.

```yaml
type: custom:ventilation-boost-card
entity: fan.living_boost                        # required
airflow_sensor: sensor.living_airflow_ventilation_rate
aq_sensor: sensor.living_co2_concentration      # or a VOC sensor; omit for humidity-only rooms
humidity_sensor: sensor.living_humidity
name: Living                                    # optional
default_level_entity: number.living_default_boost_level        # optional
default_duration_entity: select.living_default_boost_duration  # optional
default_preset: "30 min"                        # optional, used without default_duration_entity
default_level: 75                               # optional, 10-100, used without default_level_entity
```

## Actions

Each action takes a Healthbox **room device**. They work with several Healthboxes.

| Action | Fields |
| --- | --- |
| `healthbox.start_room_boost` | `device_id`; `boost_level`, 10-200 (%); `boost_timeout`, 5-720 (minutes) |
| `healthbox.stop_room_boost` | `device_id` |
| `healthbox.change_room_profile` | `device_id`; `profile_name`: Eco, Health or Intense |

```yaml
action: healthbox.start_room_boost
data:
  device_id: 1a2b3c4d5e6f...
  boost_level: 150
  boost_timeout: 30
```

## Repairs and troubleshooting

### Repairs

Problems that need your attention appear under **Settings → System → Repairs**. They disappear on their own once the problem is gone.

| Repair | When |
| --- | --- |
| Reauthentication required | The unit refuses the API key, for example after a reset. Basic features keep working. Follow the repair to enter a fresh key. |
| Unit cannot be reached | No answer for over 10 minutes. See [IP address changes](#ip-address-changes). |
| Unit sends answers Home Assistant cannot read | For over 10 minutes, for example after a firmware update. Please [open an issue][issues] with the diagnostics download attached. |
| A fault reported by the unit | The unit reports a fault, such as a valve or sensor problem. See [Device faults](#device-faults). |
| No internet access | A Wi-Fi unit has been offline from the internet for over 30 minutes. Ventilation and Home Assistant keep working, but the unit needs internet to activate an API key and for Renson's app. |
| Clock is wrong | The unit's clock has been more than 15 minutes off for over 30 minutes. Silent mode follows that clock. |

### IP address changes

The integration recognizes the unit by its serial number and follows it to a new address on its own. It notices the unit's DHCP requests, and broadcasts to find the unit when it stops answering. Neither is instant: DHCP is only seen at lease renewal, and some networks block broadcasts.

To change the address straight away, open **Settings → Devices & services → Renson Healthbox → ⋮ → Reconfigure**. Entities and automations keep working. A fixed IP address for the unit in your router avoids the problem altogether.

### Device faults

Faults the unit reports appear as repairs and in the *Error count* sensor. Check them in Renson's app or ask your installer. They clear once the unit stops reporting them.

The unit can only clear all of its faults at once, the same call Renson's app makes. That could dismiss faults you have not looked at, so the **Clear device errors** button is disabled by default. Faults that are still present come back on the next poll.

### Diagnostics

For a bug report, use **Settings → Devices & services → Renson Healthbox → ⋮ → Download diagnostics**. It holds every answer the unit gave, with the address, API key, serial and warranty numbers, MAC address and Wi-Fi network name removed.

**Settings → System → Repairs → ⋮ → System information** has a short *Renson Healthbox* summary with no addresses or serials, which is safe to paste into a forum post.

## Known limitations

- **Silent times apply to every day.** The unit can store a different period for each weekday, and Renson's app can set them. The time entities show Monday's period, with every day in their `days` attribute, and write one period to all seven days.
- **Energy is estimated** from one power reading per poll. A gap of more than 15 minutes between readings counts nothing, for example while Home Assistant is stopped.
- **The settings use undocumented endpoints.** Demand control, minimum ventilation, Breeze, CO2 threshold and silent mode use the endpoints of the unit's own web interface, and need an API key.
- **Air quality levels are not strictly comparable between rooms.** Renson builds each room's index from the sensors that room has.

## Removing the integration

Go to **Settings → Devices & services → Renson Healthbox**, open the ⋮ menu and choose **Delete**. To remove the files too, delete the integration in HACS, or delete `custom_components/healthbox` if you installed it by hand, then restart Home Assistant. The API key stays active on the unit.

## Credits

Maintained by [Mathias Claes](https://github.com/claesmathias). This project builds on the work of others:

- **[rmassch][upstream]** wrote the original integration (2023-2025): the room sensors, boost and profile actions, and the HACS packaging.
- **[KDRTT][kdrtt]** added the boost fans with their defaults and stop button, the profile select, the bundled dashboard card, the reconfigure and DHCP relocation flows, reauthentication and diagnostics.
- **[Mathias Claes][this]** (from v0.9.0) replaced `pyhealthbox3` with a built-in API client, and added:
  - the device settings and the power, energy and diagnostic sensors
  - discovery during setup and broadcast relocation
  - repairs and system health
  - the options flow
  - the test suite.
- **[TrojanHorsePower/ha-healthbox3][healthbox3]**: parts of the API client are adapted from it.

All of these are MIT licensed, as is this project. See the [releases page][releases] for what changed in each version.

This project is not affiliated with or endorsed by Renson.

[renson]: https://www.renson.eu/gd-gb/producten-zoeken/ventilatie/mechanische-ventilatie/units/healthbox-3-0
[upstream]: https://github.com/rmassch/healthbox-hacs
[kdrtt]: https://github.com/KDRTT/healthbox-hacs
[this]: https://github.com/claesmathias/healthbox-hacs
[healthbox3]: https://github.com/TrojanHorsePower/ha-healthbox3
[forum-key]: https://community.home-assistant.io/t/renson-healthbox-3-0/52983/57
[issues]: https://github.com/claesmathias/healthbox-hacs/issues
[releases]: https://github.com/claesmathias/healthbox-hacs/releases
[releases-shield]: https://img.shields.io/github/release/claesmathias/healthbox-hacs.svg?style=for-the-badge
[tests]: https://github.com/claesmathias/healthbox-hacs/actions/workflows/tests.yml
[tests-shield]: https://img.shields.io/github/actions/workflow/status/claesmathias/healthbox-hacs/tests.yml?branch=main&label=tests&style=for-the-badge
[license-shield]: https://img.shields.io/github/license/claesmathias/healthbox-hacs.svg?style=for-the-badge
[hacs]: https://hacs.xyz
[hacs-shield]: https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge
[hacs-my]: https://my.home-assistant.io/redirect/hacs_repository/?owner=claesmathias&repository=healthbox-hacs&category=integration
[hacs-my-shield]: https://my.home-assistant.io/badges/hacs_repository.svg
[config-my]: https://my.home-assistant.io/redirect/config_flow_start/?domain=healthbox
[config-my-shield]: https://my.home-assistant.io/badges/config_flow_start.svg
