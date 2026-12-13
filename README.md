# homeassistant-phyn

Home Assistant custom component for interfacing with [Phyn](https://www.phyn.com) Smart Water Assistant and Kohler H2Wise+ by Phyn.

This fork keeps Phyn cloud controls and MQTT updates, adds optional local Phyn Plus readings, and summarizes completed water events by fixture. Setup and restart still require Phyn account access. Existing entity IDs stay in place.

## Local Phyn Plus readings

In **Settings → Devices & services → Phyn → Configure**, enter the reserved private IPv4 address of one selected Phyn Plus per account. Leave the field blank to disable local polling. The integration checks the model and MAC address before each read. Tested with a PP1 running 4.9.5.5. PP2 uses the same [community-documented JNAP protocol](https://github.com/rplankenhorn/ha-phyn-local/blob/main/PROTOCOL.md).

Allow TCP port 80 from Home Assistant to the device only. Phyn uses an unencrypted LAN protocol with a shared login. Keep the device isolated from untrusted clients. The integration only reads device identity and telemetry. Valve commands, leak tests and settings still use Phyn's cloud service.

- Every 10 seconds, local sensors report flow, temperature, pressure, normal pressure limits, cumulative gallons, offline protection settings, alert states, valve position and diagnostics. Unset states and conflicting valve readings remain unknown.
- Existing flow, flow state, pressure and temperature sensors use fresh MQTT readings for 15 seconds per field, then use the latest successful LAN reading. If a poll fails, **Local connection** turns off, local sensors become unavailable and cloud readings continue. The cloud and local cumulative meters cover the same water. Add only one to the Energy dashboard.
- Local polling operates independently once loaded. Reloading the entry or restarting Home Assistant needs cloud access.

## Fixture history

Phyn Plus and Classic query yesterday and today every five minutes using the account's cloud API. Home Assistant's time zone determines the day. Predictions may arrive after water stops. Recognized user labels and matching fixture IDs take precedence over predictions.

- **Last fixture** shows the latest completed use in the window. Attributes include the source, confidence from 0 to 1, gallons, average flow in GPM, start and end times, duration in seconds and the ten most recent events. A missing or zero-confidence prediction is unclassified.
- **Fixture usage today** sums completed events by end time. Its `gallons_by_fixture` and `event_count` attributes are recalculated every refresh so corrections replace old labels. Event totals can lag the meter. A cloud error makes only these event sensors unavailable.

# Installation via HACS

This custom component can be integrated into [HACS](https://github.com/hacs/integration), so you can track future updates. If you have do not have have HACS installed, please see [their installation guide](https://hacs.xyz/docs/installation/manual).

1. Select HACS from the left-hand navigation menu.

2. Click _Integrations_.

3. Click the three dots in the upper right-hand corner and select _Custom Repositories_.

4. Paste "https://github.com/hmsmart/homeassistant-phyn" into _Repository_, select "Integration" as _Category_, and click Add.

5. Close the Custom repositories dialog after it updates with the new integration.

6. "Phyn Smart Water Assistant" will appear in your list of repositories. Click to open, click the following Download buttons.

# Configuration

Configuration is done via the UI. Add the "Phyn" integration via the Integration settings and provide existing Phyn username and password.

* In the Home Assistant UI, go to Settings > Devices & services, go to the Devices tab, and click "+ Add Device" on the bottom right.

* Search for and select "Phyn".

* A prompt will appear for you to enter your Phyn Account username and password. (This could sometimes take 2-3 minutes, or longer).

# Translations

[![Translation status](https://hosted.weblate.org/widget/homeassistant-phyn/homeassistant-phyn/svg-badge.svg)](https://hosted.weblate.org/engage/homeassistant-phyn/)

Translations for this integration are managed with [Weblate](https://weblate.org/), a
libre web-based continuous localization platform. Weblate generously provides free
hosting for this project under its [Libre plan](https://weblate.org/hosting/).

Want to help translate Phyn into your language? No GitHub account or coding required —
just head to the [Phyn project on Hosted Weblate](https://hosted.weblate.org/engage/homeassistant-phyn/)
and start translating. Contributions are batched into pull requests automatically.

[![Translation status](https://hosted.weblate.org/widget/homeassistant-phyn/homeassistant-phyn/multi-auto.svg)](https://hosted.weblate.org/engage/homeassistant-phyn/)

For contributors: `strings.json` is the source of truth for the integration's English
strings (config flow, entity names, service names) and may reference Home Assistant's
shared strings via `[%key:...%]`. `translations/en.json` is the literal-English template
Weblate translates from — it's generated, not hand-edited. After changing `strings.json`,
regenerate it with:

```
python3 scripts/sync_translations.py
```

CI runs `scripts/sync_translations.py --check` to make sure the two never drift. The
other `translations/*.json` files are owned by Weblate; hand edits to them get
overwritten on the next Weblate sync.

# Tracking usage since a date (e.g. cistern fills)

If you draw water from a cistern (or any fixed-capacity tank) and need to know how much has been used since the last fill — so you can trigger a "refill needed" notification — you can do this entirely with built-in Home Assistant helpers. No extra integration code is required.

## Which sensor to use

**Phyn Plus (PP1/PP2) devices** expose a **"Total Water Usage"** sensor
(`sensor.<device>_total_water_usage`) that is a cumulative, ever-increasing meter sourced
from the device's real-time MQTT feed. This is the best source for this use-case.

**Phyn Classic (PC1) devices** do not have a cumulative meter; use the **"Daily water usage"**
sensor (`sensor.<device>_daily_consumption`) instead. The `utility_meter` will accumulate
daily totals across days without resetting automatically.

## Step 1 — Create a utility_meter helper

Add the following to your `configuration.yaml` (adjust the `source` entity ID to match
your actual device):

```yaml
utility_meter:
  cistern_usage_since_fill:
    source: sensor.phyn_total_water_usage   # adjust to your entity id
    # No "cycle:" key → meter accumulates indefinitely until manually reset
```

Restart Home Assistant. A new sensor `sensor.cistern_usage_since_fill` will appear,
showing gallons used since the meter was last reset.

> **Tip:** Find your exact entity ID in **Settings → Devices & services → Phyn → entities**.

## Step 2 — Record the fill date (optional)

Create an **Input Datetime** helper to log when each fill happened
(**Settings → Devices & services → Helpers → + Create helper → Date and/or time**),
e.g. named `Cistern fill date` → entity `input_datetime.cistern_fill_date`.

## Step 3 — Reset the meter on each fill

When you refill the cistern, reset the `utility_meter` via **Developer Tools → Actions**:

| Field | Value |
|-------|-------|
| Action | `utility_meter.reset` |
| Targets (entity) | `sensor.cistern_usage_since_fill` |

Or, in an automation triggered by a dashboard button, a physical button helper, etc.:

```yaml
action:
  - service: utility_meter.reset
    target:
      entity_id: sensor.cistern_usage_since_fill
  - service: input_datetime.set_datetime
    target:
      entity_id: input_datetime.cistern_fill_date
    data:
      datetime: "{{ now().isoformat() }}"
```

## Step 4 — Automate the refill alert

```yaml
automation:
  - alias: "Cistern refill needed"
    trigger:
      - platform: numeric_state
        entity_id: sensor.cistern_usage_since_fill
        above: 900        # gallons used since fill; adjust to your cistern capacity
    action:
      - service: notify.notify
        data:
          title: "Cistern refill needed"
          message: >
            {{ states('sensor.cistern_usage_since_fill') }} gal used since the
            last fill on {{ states('input_datetime.cistern_fill_date') }}.
```

For longer-term trends, the **"Daily water usage"** sensor is already compatible with the
Home Assistant **Energy / Water** dashboard.

**Further reading:**
- [utility_meter integration](https://www.home-assistant.io/integrations/utility_meter/)
- [input_datetime integration](https://www.home-assistant.io/integrations/input_datetime/)

# Viewing PW1 environmental history (temperature / humidity / battery)

The PW1 water sensor imports authoritative hourly statistics (mean, min, max) for
its Air Temperature, Humidity, and Battery sensors directly from the Phyn cloud API.
These statistics are stored under external `phyn:` statistic IDs, separate from the
sensors' own recorder-compiled statistics, so the two never conflict.

The standard more-info popup graph for each sensor shows the recorder's short-term
history. To view the richer Phyn-imported hourly history, use a **Statistics Graph
card** and point it at the `phyn:` statistic IDs. You can find the exact IDs for your
device in **Developer Tools → Statistics**; they follow the pattern
`phyn:<device_id>_<metric>` (e.g. `phyn:deviceid_humidity`).

```yaml
type: statistics-graph
title: PW1 Environmental History (Phyn API)
entities:
  - phyn:<your_device_id>_air_temperature
  - phyn:<your_device_id>_humidity
  - phyn:<your_device_id>_battery
stat_types:
  - mean
  - min
  - max
period: hour
```

Replace `<your_device_id>` with your device's ID slug from **Developer Tools →
Statistics**.

# Known Issues

* Phyn home name (in the Phyn App > Settings > Home > Address > Home Name) cannot be set to "Home" or integration configuration and setup will fail.

* If get an (API) error when trying to first initialize saying "User Not Found" then take note that Phyn username e-mail address is case sensitive.

## Developer note

The base entity classes have been consolidated into a single canonical location: `custom_components/phyn/entities/base.py`. The legacy `custom_components/phyn/entity.py` file has been completely removed to eliminate duplicate class definitions. If you maintain local forks or external code that imports from the old path, please update imports to use `..entities.base` (for internal package imports) or `custom_components.phyn.entities.base` as appropriate.

## Development and Testing

This integration includes automated tests to ensure quality and reliability.

### Running Tests Locally

```bash
# Install test dependencies
pip install -r requirements_test.txt

# Run all tests
pytest tests/

# Run with coverage report
pytest tests/ --cov=custom_components.phyn --cov-report=term-missing -v

# Run specific test file
pytest tests/test_config_flow_helpers.py -v
```

### Continuous Integration

Tests run automatically on every pull request via GitHub Actions. The test suite validates:
- Config flow (user setup, authentication, error handling)
- Integration setup and teardown
- Configuration migration
- Reauth and reconfigure flows

This ensures compatibility with Home Assistant 2026.6.4+ and helps maintain Bronze tier quality standards.
