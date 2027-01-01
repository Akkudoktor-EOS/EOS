% SPDX-License-Identifier: Apache-2.0
(measurement-page)=

# Measurements

Measurements are utilized to refine predictions using real data from your system, thereby enhancing
accuracy.

- Household Load Measurement
- Grid Export Measurement
- Grid Import Measurement

## Storing Measurements

EOS stores measurements in a **key-value store**, where the term `measurement key` refers to the
unique identifier used to store and retrieve specific measurement data.

Several endpoints of the EOS REST server allow for the management and retrieval of these
measurements.

The measurement data must be or is provided in one of the following formats. Send it as JSON with the header
`Content-Type: application/json`.

### 1. DateTimeData

A dictionary with the following structure. `interval` must be positive, in whole
seconds, and divide an hour evenly, e.g. `15 minutes` or `20 seconds`, but not `22.5 seconds`:

```json
{
    "start_datetime": "2024-01-01 00:00:00",
    "interval": "1 hour",
    "<measurement key 1>": [value, value, ...],
    "<measurement key 2>": [value, value, ...],
    ...
}
```

A `null` is skipped: the other values are stored and an already stored value stays. A request with only
`null` is rejected.

### 2. DateTimeDataFrame

The values of one or more `measurement key`s by time:

```json
{
  "data": {
    "2024-01-01T00:00:00+01:00": {
      "<measurement key 1>": 1,
      "<measurement key 2>": 10
    },
    "2024-01-01T01:00:00+01:00": {
      "<measurement key 1>": 2,
      "<measurement key 2>": 20
    }
  }
}
```

Every time needs the same keys. Use `null` for a missing value: an already stored value stays.

To create it from a [pandas](https://pandas.pydata.org/docs/index.html) dataframe with a `DatetimeIndex`,
name the columns like the `measurement key`s. If the times have no time zone, add it first with
[`tz_localize`](https://pandas.pydata.org/docs/reference/api/pandas.DataFrame.tz_localize.html), e.g.
`df = df.tz_localize("UTC")` for UTC. Otherwise, EOS reads them as local times of the configured location, and cannot
tell apart the two passes of the hour that is repeated at the end of daylight saving time.

`date_format="iso"` is required, EOS does not read times in milliseconds:

```python
body = '{"data": ' + df.to_json(orient="index", date_format="iso") + "}"
```

### 3. DateTimeSeries

The values of a single `measurement key` by time. `PUT /v1/measurement/series` takes the key as query
parameter `key`:

```json
{
  "data": {
    "2024-01-01T00:00:00+01:00": 1,
    "2024-01-02T00:00:00+01:00": 2,
    "2024-01-03T00:00:00+01:00": 3
  },
  "dtype": "float64",
  "tz": "Europe/Berlin"
}
```

`dtype` and `tz` are optional and do not change the stored values.

Here, a `null` **removes** the stored value of that time. pandas writes missing values and infinities as
`null`. To leave them out, replace infinities with `NaN` and use `dropna()`. To create it from a pandas
series with a `DatetimeIndex`, add a missing time zone to `series` as above, then:

```python
series = series.replace([float("inf"), float("-inf")], float("nan")).dropna()
data = series.to_json(orient="index", date_format="iso")
body = '{"data": ' + data + "}"
```

### Text values

Send the values as numbers. `PUT /v1/measurement/series`, `/dataframe` and `/data` convert numbers as
text, e.g. `"10"`. They skip other text, e.g. `"unavailable"`: the other values of the request are
stored and an already stored value stays. The log warns once per key until a request without such text
arrives. A request with text and no usable value at all is answered with 400. Infinite numbers are
handled like text. `PUT /v1/measurement/value` answers both with 400.

The `dtype` of `/series` and the `dtypes` of `/dataframe` do not change the values: `bool`, for example,
would turn every reading into `true`. An unsupported type in `dtypes` is answered with 422.

### Time zone

A time without a UTC offset, in the data as well as in the query parameters, is local time at the
configured location (`general.latitude`, `general.longitude`). The time zone of the computer or the
container that runs EOS does not matter. Add the offset to be independent of the location.

### Unknown keys

If only some of the keys in `DateTimeData` or `DateTimeDataFrame` are configured, EOS stores their values and
ignores the others. The log warns once per unknown key until EOS restarts. A request with only unknown keys
is answered with 400.

## Load Measurement

The EOS measurement store provides for storing energy meter readings of loads.

The associated `measurement key`s can be configured by:

```json
{
  "measurement": {
    "load_emr_keys": ["load0_emr", "my special load", ...]
  }
}
```

Load measurements can be stored for any datetime. The values between different meter readings are
linearly approximated. Storing values between optimization intervals is generally not useful.

The EOS measurement store automatically sums all given loads to create a total load value series
for specified intervals, usually one hour. This aggregated data can be used for load predictions.
An interval that the meters do not fully cover (before the first or after the last reading, a meter
reset, or a gap longer than the meter's gap limit) has no value instead of zero load; with
several load meters, all of them must cover it. The `LoadAkkudoktorAdjusted` provider skips hours
without a value.

### Meter gaps

The energy between two readings of a `*_emr_keys` meter (load, grid import/export, PV production)
is spread evenly over the time between them. A gap longer than `measurement.emr_max_gap_seconds`
(default 10800 s, 3 hours) has no energy value instead: an outage of EOS or of the meter does not
turn into invented, even consumption or production, nights included.

```json
{
  "measurement": {
    "emr_max_gap_seconds": 10800
  }
}
```

Set it to `null` to spread every gap evenly (the behaviour before the limit). A feeder that only
sends a reading when the meter value changes (e.g. a PV or export meter that stands still at night)
needs `null` or a value longer than its longest still period; the Home Assistant adapter reads
the meters on every energy management run and needs no change.

A single meter can get its own limit with a `channels` entry, which takes precedence:

```json
{
  "measurement": {
    "pv_production_emr_keys": ["pv1_emr"],
    "channels": {
      "pv1_emr": {
        "quantity": "cumulative_energy",
        "unit": "kWh",
        "max_gap_seconds": 43200
      }
    }
  }
}
```

The entry of a `*_emr_keys` meter must stay `cumulative_energy` in `kWh`.

:::{admonition} Warning
:class: warning
Only use **actual meter readings** in **kWh**, not energy consumption.
Example: `112345.77`, `112389.23`, `112412.55`, …
:::

## Grid Export/ Import Measurement

The EOS measurement store also allows for the storage of meter readings for grid import and export.

The associated `measurement key`s can be configured by:

```json
{
  "measurement": {
    "grid_export_emr_keys": ["grid_export_emr", ...],
    "grid_import_emr_keys": ["grid_import_emr", ...],
  }
}
```

:::{admonition} Todo
:class: note
Currently not used. Integrate grid meter readings into the respective predictions.
:::

## Battery/ Electric Vehicle State of Charge (SoC) Measurement

The state of charge (SoC) measurement of batteries and electric vehicle batteries can be stored.

The associated `measurement key` is pre-defined by the device configuration. It can be
determined from the device configuration by the read-only `measurement_key_soc_factor` configuration
option.

## Battery/ Electric Vehicle Power Measurement

The charge/ discharge power measurements of batteries and electric vehicle batteries can be stored.
Charging power is denoted by a negative value, discharging power by a positive value.

The associated `measurement key`s are pre-defined by the device configuration. They can be
determined from the device configuration by read-only configuration options:

- `measurement_key_power_l1_w`
- `measurement_key_power_l2_w`
- `measurement_key_power_l3_w`
- `measurement_key_power_3_phase_sym_w`

## Grid Voltage and Power

The [grid load index](#gridload-page) reads voltages in `V` and powers in `W` under the measurement
keys in `gridload.connections` and `gridload.transformer`. They need no `measurement.channels` entry.
A voltage channel has the quantity `voltage`.

## Heat Source and Thermal Zone Sensors

The sensors of heat sources (`devices.heat_sources`) and thermal zones (`thermal.zones`) are stored
under the measurement keys given in their settings, e.g. `room_temperature_measurement_key` or
`electric_power_measurement_key`. They need no `measurement.channels` entry: the setting says what
the sensor measures.

- Temperatures (room, outdoor, target, distribution, delivery and source temperature) are in `degC`.
- Presence (`presence_measurement_key`) is `0` (absent) or `1` (present).
- Powers (`electric_power_measurement_key`, `thermal_power_measurement_key`) are in `W`. A reading
  holds until the next one, for at most 600 s; a longer gap has no energy value.

A `measurement.channels` entry for the same key takes precedence, e.g. for a power sensor in `kW`
or with a longer gap:

```json
{
  "measurement": {
    "channels": {
      "heatpump_power_w": {
        "quantity": "power",
        "unit": "W",
        "integration_method": "linear",
        "max_gap_seconds": 1800
      }
    }
  }
}
```

## Energy Queries

`GET /v1/measurement/energy` converts one power or energy channel, `GET /v1/measurement/household`
the household balance, into energy per interval (`interval_seconds`, default 900 s). Missing data is
never counted as zero. Each interval reports:

- `coverage_status`: `complete`, `partial` (some of the interval has valid data), `missing` (no
  data) or `invalid` (no valid data, but data the conversion had to reject).
- `energy_wh`: the energy of a `complete` interval, otherwise `null`.
- `observed_energy_wh`: the energy of the valid part (`coverage_seconds`, `coverage_ranges`) of a
  `complete` or `partial` interval.
- `flags`: why data was rejected or what to know about it, for example `gap_too_large`,
  `invalid_sample`, `meter_reset`, `overlapping_samples`, the sample quality (`estimated`,
  `invalid`, `unavailable`) and, for the household balance, `negative_balance`.

### Overlapping interval energy

The source intervals of two readings of an `interval_energy` channel overlap when their times are
closer than its `interval_seconds`, for example 900 s readings at 00:00 and 00:07:30. Which of the
two totals is right is unknown, so both readings are left out in full, here from 00:00 to 00:22:30.
Intervals that they touch carry the flag `overlapping_samples`: `invalid` without other valid data,
`partial` with the energy of the remaining valid data in `observed_energy_wh`. Other intervals are
not affected, and EOS logs one warning per channel and query. To find an overlap at the edge of the
read context (`measurement.energy_context_seconds`), EOS reads up to two `interval_seconds` beyond the
queried period; readings outside the context add no energy or coverage.

Before, such a query failed with 422 for the whole period
([#1557](https://github.com/Akkudoktor-EOS/EOS/issues/1557)).
