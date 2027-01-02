% SPDX-License-Identifier: Apache-2.0
(adapter-homeassistant-page)=

# Home Assistant Adapter

The Home Assistant adapter provides a **bidirectional interface** between
**Home Assistant (HA)** and the **Akkudoktor-EOS (EOS)** energy optimisation system.

It allows EOS to:

* **Read** entity states and attributes from Home Assistant
* **Write** optimisation results and control instructions back to Home Assistant

This enables EOS to integrate seamlessly with Home Assistant–managed devices,
sensors, and energy meters, while keeping EOS **device simulations and optimisation
logic decoupled from HA-specific implementations**.

## 1. Exchanging data between EOS and Home Assistant

### Basic concept

EOS **reads** configuration data and measurements from **Home Assistant entity states**
before each energy management run.

EOS **publishes results** by writing states and attributes to Home Assistant entities.
After each optimisation run, these values are available as standard Home Assistant entities
and can be used like any other sensor or state.

Typical use cases in Home Assistant:

* Dashboards and visualisation
* Automations and scripts
* Device or manufacturer integrations
* Debugging and validation

### Configuration steps in EOS

#### 1. Enable and configure the Home Assistant adapter

EOS must be configured with access to the Home Assistant API.

As a **Home Assistant add-on**, EOS uses the API of the add-on system and the access
Home Assistant grants the add-on. Leave `adapter.homeassistant.base_url` and
`adapter.homeassistant.token` empty.

If EOS runs **outside of an add-on**, e.g. in its own container next to Home Assistant
Container, set the address of Home Assistant and a long-lived access token
(Home Assistant: *Profile → Security → Long-lived access tokens*):

```json
{
  "adapter": {
    "provider": ["HomeAssistant"],
    "homeassistant": {
      "base_url": "http://homeassistant.local:8123"
    }
  }
}
```

Keep the token out of the configuration file by passing it in the environment
variable `EOS_ADAPTER__HOMEASSISTANT__TOKEN`. EOS can only write the entities the
token's user may write: a user without administrator rights can read states but
not write them, which is enough when no `solution_entity_ids` and
`device_instruction_entity_ids` are set and `publish_plan_status` is off.

If another integration also feeds EOS or controls the same devices, decide which system owns
each measurement, plan and control action. Avoid sending the same measurement twice or allowing
two controllers to command the same device. The optional EOS Energiezentrale integration can
read an independently supplied plan in its external-planning mode; availability of that option
depends on the installed integration version.

For automations, `adapter.homeassistant.publish_plan_status` optionally publishes
`sensor.akkudoktor_eos_plan_status`. Its attributes include the plan ID, generation and dispatch
times, plan bounds and the active instructions of the explicitly selected device
instruction entities. Each instruction carries its own exclusive end time, capped by
the next instruction and by the plan end. Only a bounded, currently valid plan has
instructions in this snapshot. This single entity lets an automation evaluate the
instruction and its plan together; do not combine its status with a separately updated
instruction entity. A consumer must check `last_dispatch_at`, both validity intervals,
and the expected resource before acting. It must also check these periodically when
updates stop and put devices into their appropriate safe state. The snapshot is disabled
by default. Its name is separate from the `sensor.eos_*` outputs used by the adapter and MQTT.
Before writing, EOS checks that the entity is absent or carries the ownership attribute
`eos_plan_status_source: akkudoktoreos`; if another entity occupies the name, EOS does not
overwrite it. The HA REST API does not provide an atomic reservation: do not configure another
publisher to create or rename an entity to this name concurrently, and use only one EOS instance
to publish this status to a Home Assistant installation.

#### 2. Define source entity IDs

Configure EOS to read configuration and measurement entities from Home Assistant.
Typical sources include:

* Configuration entities
* Measurement entities

#### 3. Define target entity IDs

Configure EOS to write the results back to Home Assistant.
Typical targets include:

* Device instruction entities
* Solution / optimisation result entities

#### 4. Run energy optimisation

* EOS reads the source entities before optimisation.
* After the run, EOS writes the device instruction and solution entities back to Home Assistant.

### Configuration steps in Home Assistant

#### 1. Accept entities created by EOS

Entities written by EOS automatically appear in Home Assistant’s state machine.

#### 2. Make entities usable in the UI

* Entities created by EOS have **no unique ID**.
* To use them properly in dashboards, history, or automations, wrap them in **template sensors**.
* Alternatively, select the MQTT adapter as well, see the [MQTT adapter](#adapter-mqtt-page). It
  publishes the entities with MQTT discovery; they then have a unique ID. While it publishes to
  Home Assistant, the Home Assistant adapter does not write the entities the MQTT adapter
  publishes through the API. It still writes `date_time` and the solution keys and devices
  outside `adapter/mqtt/solution_keys` and `adapter/mqtt/device_ids` through the API.

#### 3. Use EOS data

EOS entities can be referenced in:

* Automations
* Scripts
* Dashboards
* Device control logic

:::{admonition} Warning
:class: warning
Entities created by EOS have **no unique ID**. The unique ID cannot be set by an add-on.
To use the entity information in the Home Assistant UI, a template sensor should be used.
:::

##### Example: UI-usable template sensor for an EOS entity

<!-- pyml disable line-length -->
```yaml
template:
  - sensor:
      # The state is a text: a state_class or unit would require a number.
      - name: "Battery1 Operation Mode"
        unique_id: "battery1_op_mode"
        state: >
          {% set battery1_op_mode = states('sensor.eos_battery1') -%}
          {{ battery1_op_mode }}
```
<!-- pyml enable line-length -->

## 2. Data obtained *from EOS*

### 2.1 Device instruction entity IDs

After each energy optimisation run, EOS produces **device instructions** for the
controlled resources. These instructions are written back to Home Assistant via
dedicated entities.

* The **entity state** represents the device's selected **operation mode**.
* **Entity attributes** provide additional parameters for the operation mode, such as:

  * `operation_mode_factor`
  * `peak_shaving_threshold_w` (battery with `adapter_supports_peak_shaving` only: with a grid
    import limit, and inside the reserve windows of a battery with a reserve, where it changes
    with every time step; without the attribute no threshold applies)
  * `pv_charge_limit_w` (battery with `adapter_supports_pv_charge_limit` only)
  * Power or rate limits
  * Mode-specific control parameters

> **Note:** Home Assistant automations or device integrations can react to these updates to execute control actions.

After a failed run EOS writes no new instructions, and the adapter does not reset the entities. EOS
does not report the failure to them either. Check `generated_at` of
`GET /v1/energy-management/plan` before an automation relies on the instructions.

### 2.2 Solution entity IDs

Each energy management run produces an **optimisation solution**.

EOS can publish solution-level details to dedicated Home Assistant entities for:

* Debugging and validation
* Visualisation and dashboards
* Gaining deeper insight into optimisation decisions

EOS updates these entities **after each energy management run**. An entity becomes `unknown` if the
solution has no value for it, e.g. a PV charge limit that does not apply. If no solution since the
start of EOS contained the value, EOS also logs one warning: check the name of the entity.

### 2.3 Plan status

With `adapter.homeassistant.publish_plan_status`, EOS writes `sensor.akkudoktor_eos_plan_status`
after each energy optimisation run. Its state was true at `last_dispatch_at`:

| State | Meaning |
|---|---|
| `active` | The plan is valid. `instructions` has the active instruction of each selected device. |
| `no_plan` | There is no plan. |
| `empty` | The plan has no instructions. |
| `pending` | The plan starts later. |
| `expired` | The plan has ended. |
| `unbounded` | The plan has no end. |
| `invalid` | The plan is newer than the clock of EOS, e.g. after the clock was set back. |

The state does not change by itself. It stays `active` if EOS stops, a run fails or the option is
switched off. After a restart of Home Assistant the entity is missing until the next run.

The `selected_resources` attribute lists the configured device instructions. An empty list means no
devices were selected. If devices are listed but `instructions` is empty, the plan has no active
instruction for those devices at the time of the snapshot.

An instruction can end before the next run, e.g. with a long `ems.interval`. Until that run there
is no valid instruction in the snapshot.

The snapshot describes the active plan. The `next_instruction_at` attribute shows the next start of a
selected instruction within the plan, if any. It is informational. Use only currently valid
instructions to control devices, and check the age and expiry as shown below.

This template sensor shows the mode of `battery1` only while it is valid, otherwise `expired`. Home
Assistant updates it every minute. Check the plan generation time as well as dispatch time,
because dispatch can continue even when new optimisation runs fail. Set the 90 minutes to more
than the time between two runs:

<!-- pyml disable line-length -->
```yaml
template:
  - sensor:
      - name: "Battery1 Plan Mode"
        unique_id: "battery1_plan_mode"
        state: >
          {% set status = 'sensor.akkudoktor_eos_plan_status' -%}
          {% set item = (state_attr(status, 'instructions') or {}).get('battery1') -%}
          {% set generated = state_attr(status, 'generated_at') | as_datetime(none) -%}
          {% set sent = state_attr(status, 'last_dispatch_at') | as_datetime(none) -%}
          {% set t = now() -%}
          {% if item and generated and sent and t - timedelta(minutes=90) < generated <= t
                and t - timedelta(minutes=90) < sent <= t
                and as_datetime(item.valid_from) <= t < as_datetime(item.valid_until) -%}
            {{ item.mode }}
          {%- else -%}
            expired
          {%- endif %}
```
<!-- pyml enable line-length -->

## 3. Data read by EOS from Home Assistant

Before starting an energy optimisation run, EOS retrieves several categories of
data from Home Assistant, including:

### 3.1 Configuration entity IDs

EOS can synchronise parts of its configuration from Home Assistant entity states.
This is particularly useful for **device (resource) parameters** already provided
by Home Assistant integrations, such as:

* Battery capacity
* Maximum charge or discharge power
* Nominal device ratings

These values are typically consumed by EOS **device simulations** during optimisation.

The configuration key is the `/`-separated path of the setting. Devices are addressed by their
`device_id`, e.g. `devices/batteries/battery1/profile_adjustment/nominal_capacity_wh`. Only
existing settings are updated: a path that names no setting, e.g. a device that is not configured,
is reported as an error in the EOS log. An entity that is unavailable or unknown leaves the configured value unchanged.

A state that stands for `True` or `False`, e.g. `on` or `closed` (see section 4), is only applied to a setting
that is on or off. For any other setting, e.g. a number, it is reported as an error in the EOS log and the
configured value stays. The numbers `0` and `1` are applied.

If the entity has a unit, EOS converts the value for these settings, also for an item of a list, e.g.
`load_profile_power_w/1`:

* `inverter_paco` and settings whose name ends with `_w`: from kW or MW.
* Settings whose name ends with `_wh`: from kWh or MWh, rounded to whole Wh.
* `peakpower` and `nominal_total_peakpower_kw`: from W or MW, also from Wp, kWp or MWp.
* `loadakkudoktor_year_energy_kwh`, `frost_energy_per_defrost_kwh` and `calibration_prior_kwh`: from Wh or MWh.

With any other unit, e.g. VA, the value is used unchanged, with one warning in the EOS log. For all other settings, e.g.
prices, and for entities without a unit, the value has to be in the unit of the setting.

### 3.2 Device measurement entity IDs

EOS retrieves **measurement values** that describe the *current state* of devices, such as:

* Battery state of charge (SoC)
* Current power or energy levels
* Device availability or readiness indicators

These measurements are used as input for EOS simulations and strongly influence
optimisation results.

A reading is converted from the unit of the entity only for keys that end in `-w` (to W),
`-degc` (to degC) or `-soc-factor` (to a 0–1 factor). For every other key the reading is stored
**unchanged**, so the entity must already report the unit in which EOS reads the key:

* the unit of its measurement channel (`measurement.channels.<key>.unit`), if there is one;
* otherwise W for the powers of heat sources, degC for the temperatures of heat sources and thermal
  zones, and kWh for the meters in `measurement.*_emr_keys`.

If the entity reports another unit (such as kW on a channel in W), EOS stores the value unconverted
and logs one warning: convert the value in Home Assistant, or set the unit of the channel to match if
the channel supports it (W or kW for power, Wh or kWh for energy). Keep the meters in kWh. EOS also
warns if the end of the key and the channel differ, e.g. a key that ends in `-w` with a channel in kW:
the value is stored in W, so set the channel to W or use a key with another end.

An entity that reports no unit is taken to be in the right unit already. EOS cannot check its values,
so make sure that they are in the unit above, or in the unit of the end of the key.

### 3.3 Energy meter entity IDs

**Energy Meter Readings (EMR)** are used to adapt and refine **predictions**.

* **Load** energy meter readings
* **Grid export** energy meter readings
* **Grid import** energy meter readings
* **PV production** energy meter readings

EOS retrieves these readings from Home Assistant **before each energy management run**
to align forecasts with actual consumption.

Each configured entity ID is also the measurement key of its readings. The adapter adds it to the
matching key list, e.g. `measurement.load_emr_keys` for `load_emr_entity_ids`, if it is not there
yet, at the start of each data acquisition and also if Home Assistant is not reachable, so the
readings of former runs stay usable. The added key is not stored as a setting of its own: a change
of the key list in the configuration file still takes effect, and the adapter adds its meters
again. The key therefore stays while the entity is configured: to stop using a meter, remove its
entity ID from the adapter settings, then from the key list. If a key cannot be added, e.g.
because a measurement channel of another unit uses it, the adapter logs an error and reads the
other entities.

### 3.4 Reading time

Each measurement and meter reading is stored with the time of the energy management run that reads
it. A meter is read once per run (`ems.interval`); the energy between two readings is interpolated.

### 3.5 Unreachable Home Assistant

The adapter waits for Home Assistant in a worker thread, so the REST API and EOSdash keep
answering meanwhile. If no connection to Home Assistant can be established, e.g. it is refused,
the host name is unknown or connecting takes longer than 10 seconds, the adapter logs one error
and skips the remaining entities of this stage of the run. The readings of the previous run stay
the newest. An entity whose request gets no answer within 10 seconds, or whose connection breaks
during the request, is logged as error, and the adapter goes on with the next entity.

The list of available Home Assistant entities in the configuration
(`adapter.homeassistant.homeassistant_entity_ids`) is reused for 60 seconds, and for
30 seconds after a failed request, counted from the end of the request.

## 4. Entity state and value conversion

When reading configuration values and measurements from entity states, the adapter
applies the following heuristics to convert the Home Assistant state into a suitable
EOS value:

* **Boolean `True`**: `["y", "yes", "on", "true", "home", "open", "opening", "locked", "detected", "active"]`
* **Boolean `False`**: `["n", "no", "off", "false", "closed", "closing", "unlocked", "not_home", "clear", "idle"]`
* **`None`**: `["unavailable", "unknown", "none"]`
* **`float`**: if the value can be converted to a floating-point number
* **`str`**: if none of the above apply

A measurement entity (device, load, grid export, grid import or PV production) that is
`None` (unavailable, unknown or none) is skipped for this run without an error. Any non-numeric
state, including the boolean ones, is reported as an error in the EOS log.

### Recommendation: value conversion in Home Assistant

To adapt, scale, or transform Home Assistant entity values to match EOS
expectations, it is recommended to use
[template sensors](https://www.home-assistant.io/integrations/template/#sensor).

This keeps value conversion fully within Home Assistant, ensuring a clean and
consistent EOS configuration.

### Example: Battery SoC conversion

Convert a battery state of charge from percentage `[0..100]` to a normalised factor
`[0.0..1.0]`:

<!-- pyml disable line-length -->
```yaml
template:
  - sensor:
      - name: "Battery1 SoC Factor"
        unique_id: "battery1_soc_factor"
        availability: "{{ states('sensor.battery1_soc_percent') | is_number and 0 <= (states('sensor.battery1_soc_percent') | float(-1)) <= 100 }}"
        state: "{{ (states('sensor.battery1_soc_percent') | float / 100) | round(3) }}"
        state_class: measurement
```
<!-- pyml enable line-length -->

The template sensor becomes unavailable if the reading is missing or outside the 0% to 100% range.
EOS skips the measurement and reports `battery_soc_missing` if it has no other valid SoC.

### Example: Presence conversion

The adapter reads the sensor once per energy management run and sees only the state of that moment.
A motion or radar sensor that is on for seconds is therefore mostly read as `0`, and EOS would learn
that nobody is at home. The first template sensor below keeps a detection for ten minutes
(`delay_off`); choose more than the time between two runs. A binary sensor cannot be read as a
measurement, so the second one converts it to `0` or `1`:

<!-- pyml disable line-length -->
```yaml
template:
  - binary_sensor:
      - name: "Living Room Presence Held"
        unique_id: "living_room_presence_held"
        device_class: occupancy
        availability: "{{ states('binary_sensor.living_room_presence') in ['on', 'off'] }}"
        state: "{{ is_state('binary_sensor.living_room_presence', 'on') }}"
        delay_off: "00:10:00"
  - sensor:
      - name: "Living Room Presence Value"
        unique_id: "living_room_presence_value"
        availability: "{{ states('binary_sensor.living_room_presence_held') in ['on', 'off'] }}"
        state: "{{ 1 if is_state('binary_sensor.living_room_presence_held', 'on') else 0 }}"
        state_class: measurement
```
<!-- pyml enable line-length -->

The presence forecast learns from this sensor through a presence area, which the thermal zone names:

```json
{
  "adapter": {
    "homeassistant": {
      "device_measurement_entity_ids": {
        "living_room_presence": "sensor.living_room_presence_value"
      }
    }
  },
  "measurement": {
    "channels": {"living_room_presence": {"quantity": "presence", "unit": "1"}}
  },
  "presence": {
    "provider": "PresenceHistory",
    "sample_max_age_seconds": 600,
    "zones": {"living_room": {"measurement_key": "living_room_presence"}}
  },
  "thermal": {
    "presence_max_age_seconds": 600,
    "zones": {"living_room": {"presence_area_id": "living_room"}}
  }
}
```

Once it has seven days of readings (`presence.minimum_support_days`), EOS plans less heating while
the sensor reports nobody. By default the room can cool down to 14 °C;
`thermal.zones.<id>.absence_minimum_temperature_c` sets a higher limit.

This needs the two maximum ages of the example. By default a reading counts for 90 seconds, less than
the time between two runs (`ems.interval` plus the duration of a run): EOS then recognizes no absence
and plans the full comfort. Set both to more than that time, `presence.sample_max_age_seconds` to at
most 3600. The lower one applies. Readings stored before count as well, so first check in Home
Assistant that the sensor stays on while somebody is there.

## 5. Further processing of EOS data in Home Assistant

Once published, EOS data behaves like any other Home Assistant entity and can be:

* Used as triggers or conditions in automations
* Mapped to device-specific services or integrations
* Visualised in dashboards
* Compared with measured values for monitoring and validation

EOS does **not** directly control devices.
It provides **structured optimisation results**, while Home Assistant remains
responsible for executing the actual control actions.

## 6. Data sent *to EOS* and how

All data sent to EOS is provided via **Home Assistant entity states and attributes**.

| Data type             | HA entity type  | Purpose in EOS       |
| --------------------- | --------------- | -------------------- |
| Configuration values  | Sensor / Number | Device modelling     |
| Measurements          | Sensor          | Initial device state |
| Energy meter readings | Sensor          | Forecast correction  |
| Presence              | Sensor (0 or 1) | Comfort of a zone    |

> EOS always **reads** this data; Home Assistant remains the authoritative source for measurements and configuration.

### Summary

* **EOS** focuses on **forecasting, simulation, and optimisation**
* **Home Assistant** focuses on **measurement, integration, and execution**

The Home Assistant adapter provides a clear, structured interface between both
systems, allowing flexible integration without coupling EOS to Home Assistant
device specifics.
