% SPDX-License-Identifier: Apache-2.0

# Automatic Optimization

## Introduction

EOS periodically retrieves forecasts and observations and uses OHMRAKEL42 to prepare the
energy management plan. To start a run with the stored configuration, use
POST /v1/energy-management/run. See [OHMRAKEL42 optimization](optimohmrakel42.md)
for the search, the objective and the instruction formats.

## Energy Management Plan

Whenever the optimization is run, the energy management plan is updated. The energy management plan
provides a list of energy management instructions in chronological order. The instructions lean on
to the [S2 standard](https://docs.s2standard.org/) to have maximum flexibility and stay completely
independent from any manufacturer.

### Battery Instructions

Stationary batteries can charge from PV, charge from the grid, discharge to cover demand,
or export under direct marketing. Each instruction carries a mode and its factor.
For SELF_CONSUMPTION, the factor caps discharge as a share of rated maximum
discharge power. EOS plans binary discharge unless the battery's adapter supports
the discharge ceiling and is configured accordingly. With an export limit and a battery adapter
that applies `pv_charge_limit_w`, EOS also limits the PV charge power; see
[PV charging under an export limit](optimohmrakel42.md).

### Electric Vehicle Instructions

An electric vehicle charges or stays idle. Its instructions use two operation modes:

| **Operation Mode ID**   | **Description**                                                         |
| ----------------------- | ----------------------------------------------------------------------- |
| **GRID_SUPPORT_IMPORT** | Charge with the planned charge level, from PV, battery or grid.         |
| **IDLE**                | Do not charge; the vehicle holds its state of charge.                   |

Despite its name, **GRID_SUPPORT_IMPORT** does not mean that the vehicle charges from the grid
only: the planning covers the charging like any other load, also with PV and the home battery.
For **GRID_SUPPORT_IMPORT** the **operation mode factor** (0.0–1.0) is the planned charge level
as a share of the vehicle's maximum charge power, one of its configured charge rates. For
**IDLE** the factor is 1.0.

### Home Appliance Instructions

A home appliance runs its power sequence or stays off. Its instructions use two operation modes:

| **Operation Mode ID** | **Description**                                                           |
| --------------------- | ------------------------------------------------------------------------- |
| **RUN**               | Start the appliance; it runs until the end of its power sequence.         |
| **OFF**               | Stop or prevent any operation of the appliance.                           |

The **operation mode factor** is always 1.0 and carries no information. The plan contains **OFF**
at the start when no run is planned then, and at the end of a period of runs. Consecutive or
overlapping cycles form one period with a single **OFF** at its end, and a period that ends at
the end of the planning horizon has no **OFF** in this plan. What an adapter sends is described
in [timing of an energy management run](../develop/async.md#timing-of-an-energy-management-run).

## Configuration

### Energy management configuration

The energy management is run on configured intervals with the interval configured in seconds.

:::{admonition} Note
:class: note
`ems.interval` is a number of seconds, at least 60 (default 300). There is no setting for a
single run at startup; to stop periodic runs, set `ems.mode` to `DISABLED`. A run can also be
started with `POST /v1/energy-management/run`.
:::

The energy management can be run in three modes:

- **OPTIMIZATION**: A full optimization is done. This includes update of predictions.
- **PREDICTION**: Only the predictions are updated.
- **DISABLED**: No energy management is run.

**Example:**

```json
{
    "ems": {
        "interval": 300.0,
        "mode": "OPTIMIZATION"
    }
}
```

### Optimization configuration

- **horizon_hours** sets the length of the control plan in hours.
- **interval_sec** sets the control slot to 3600 seconds (one hour) or 900 seconds (15 minutes).
- **tail_horizon_hours** sets the extra forecast lookahead for valuing stored energy.
- **penalties** sets the prices of missed vehicle and full-charge targets and unprofitable
  AC charging.
- **search** sets search effort and the optional time budget.

### Device simulation configuration

OHMRAKEL42 plans the configured inverters, stationary batteries, electric vehicles,
home appliances and heat sources together. An inverter models the PV and grid flows.
Each stationary battery needs an assigned inverter.

#### Inverter simulation configuration

**Example:**

```json
{
    "devices": {
        "max_inverters": 1,
        "inverters": {
            "inv1": {
                "inverter_profile": "generic-hybrid",
                "profile_adjustment": {
                    "nominal_power_w": 10000,
                    "max_ac_charge_power_w": 5000
                },
                "battery_id": "battery1"
            }
        }
    }
}
```

The technical data of the inverter comes from an **inverter profile** (see
[](#inverter-profiles)): the efficiency curves for battery discharge (DC→AC) and for charging
the battery from the grid (AC→DC), the AC charge power limit of the model and the power derating
over the ambient temperature. The inverter settings select the profile and describe how the unit
differs from it:

- `inverter_profile`: Name of the inverter profile. Default `generic-hybrid`.
- `profile_adjustment.nominal_power_w`: Nominal AC power of the installed inverter [W]. Replaces
  the nominal power of the profile; required for a generic profile such as `generic-hybrid`.
- `profile_adjustment.max_power_w`: AC power limit of the installation [W], e.g. a configured
  output limit. Can only lower the (derated) nominal power. Default `null`.
- `profile_adjustment.max_ac_charge_power_w`: AC charge power limit of the installation [W]. Can
  only lower the limit of the profile. Set to `0` to disable AC charging. Default `null`.
- `dc_to_ac_efficiency_reference_load_fraction`: Load fraction of the maximum power at which the
  DC→AC efficiency curve is evaluated where stored energy is valued without a specific discharge,
  e.g. the energy left in the battery at the end of the horizon and the AC charge break-even.
  Choose the typical load the battery serves. Default `0.06`.

The efficiency curves are over the load fraction, the AC power relative to the nominal power.
Real inverters are much less efficient at low load, e.g. when the battery serves a small
night-time base load. The efficiency is always the one at the AC power of the conversion: if the
battery limits a discharge (low state of charge or its power limit), the conversion is evaluated
at that lower load, not at the requested one; charging from the grid draws the AC energy at the
efficiency of the AC load actually drawn.

**Power derating:** inverters reduce their power when they get hot. EOS reads the ambient
temperature of the inverter from the measurement `<device_id>-temperature-degc` (e.g.
`inv1-temperature-degc`) at the start of each optimization and limits the maximum power and the
AC charge power by the derating of the profile at that temperature. Without a measurement in the
last hour EOS assumes 45 °C, where the `generic-hybrid` profile is not derated yet.

The resolved values are shown as read-only fields of the inverter configuration
(`effective_nominal_power_w`, `effective_max_power_w`, `effective_max_ac_charge_power_w`,
`effective_dc_to_ac_efficiency`, `effective_ac_to_dc_efficiency`), evaluated at 45 °C. If the
configured inverter profile does not exist or is invalid, the optimization uses `generic-hybrid`
with the profile adjustment instead and logs an error naming the inverter.

:::{admonition} Note
:class: note
Configurations of earlier versions are migrated automatically. `max_power_w` becomes
`profile_adjustment.nominal_power_w` and `max_ac_charge_power_w` moves into the profile
adjustment; an `ac_to_dc_efficiency` of `0` keeps AC charging disabled. The former fields
`ac_to_dc_efficiency`, `dc_to_ac_efficiency`, `dc_to_ac_efficiency_curve` and
`ac_charge_limits_total_charge` come from the inverter profile now and are dropped (logged as
error), so the efficiencies of the profile apply instead of the former default `1.0` (lossless).
To keep other values, save an own inverter profile and select it.
:::

#### Electric vehicle simulation configuration

**Example:**

```json
{
    "devices": {
        "max_electric_vehicles": 1,
        "electric_vehicles": {
            "ev11": {
                "device_id": "ev11",
                "battery_profile": "generic-ev",
                "profile_adjustment": {
                    "nominal_capacity_wh": 50000,
                    "max_charge_power_w": 10000
                },
                "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
                "min_soc_percentage": 10,
                "max_soc_percentage": 80
            }
        }
    }
}
```

EOS reads the state of charge from the measurement `<device_id>-soc-factor`, here `ev11-soc-factor`,
as a factor from 0 to 1. Without a recent value, the vehicle is planned as empty. See
[](#supplying-battery-and-ev-soc).

#### Battery simulation configuration

**Example:**

```json
{
    "devices": {
        "max_batteries": 1,
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "battery_profile": "generic-lfp",
                "profile_adjustment": {
                    "nominal_capacity_wh": 8000,
                    "max_charge_power_w": 8000
                },
                "levelized_cost_of_storage_amt_kwh": 0.12,
                "min_charge_power_w": 50,
                "charge_rates": null,
                "min_soc_percentage": 5,
                "max_soc_percentage": 95
            }
        }
    }
}
```

##### Periodic full charge

LFP batteries have an almost flat voltage curve in the middle of their range. The battery
management system can only recalibrate the state of charge close to full charge, so many
manufacturers expect a full charge every few weeks, and some batteries start one on their own
at an arbitrary time. A periodic full charge lets EOS plan it instead, preferably from PV
surplus or at a cheap price.

The feature is off by default . The interval and the detection threshold are
properties of the battery model and come from the battery profile; the `profile_adjustment` of a
stationary battery replaces them for this unit. The target and the use of the grid are battery
settings:

- `full_charge_interval_days` (battery profile or `profile_adjustment`): maximum number of days
  between two full charges. `null` disables the feature; the bundled `generic-lfp` profile sets
  none. For LFP batteries 21 to 25 days are a reasonable start; check what the manufacturer
  requires.
- `full_charge_detect_percentage` (battery profile or `profile_adjustment`, profile default `99`):
  the measured state of charge from which the battery counts as full. Many battery management
  systems never report exactly 100 %.
- `full_charge_soc_percentage` (default `100`): the target. It may be above `max_soc_percentage`,
  which keeps applying on all other days, but is capped by the technical maximum SoC of the
  battery profile.
- `full_charge_allow_grid` (default `false`): with `false`, EOS only raises the maximum state of
  charge while the full charge is due, so that PV surplus can fill the battery; the target is not
  enforced. With `true`, the optimizer has to reach the target and charges from the grid if
  needed, at the cheapest time before the deadline.

The effective values are available as `effective_full_charge_interval_days` and
`effective_full_charge_detect_percentage`. The cell chemistry is the `chemistry` of the battery
profile.

The last full charge is taken from the measured state of charge of the battery
(`<device_id>-soc-factor`), so a full charge from PV or one the battery started itself counts as
well. Nothing else is stored. Without a full charge in the last interval, the interval counts
from the oldest measurement, so a new installation is not forced into a full charge on its first
day. The next full charge is due one interval after the last one. EOS acts once that deadline
falls within the optimization horizon or has passed, and logs an INFO message for every run in
which the full charge is due. The optimizer always gets at least 24 hours to finish it, so that
a close or overdue full charge can still use the cheapest time.

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "battery_profile": "generic-lfp",
                "profile_adjustment": {
                    "nominal_capacity_wh": 10000,
                    "full_charge_interval_days": 21
                },
                "max_soc_percentage": 90,
                "full_charge_allow_grid": true
            }
        }
    }
}
```

###### Completion reported by your own script

Reaching the detection threshold once is enough to recalibrate the state of charge. Cell
balancing usually needs more: the battery management system balances only while the pack stays
near the top, often for hours, and when balancing is done depends on the battery management
system. One balances from a certain cell voltage at reduced current, another one only needs to
reach 100 % once. A script that talks to the battery management system can see the cell voltages
or the balancing state; EOS can't. So EOS can leave the decision to that script:

- `full_charge_completion` (default `soc`): `soc` keeps the behaviour described above.
  `measurement` waits for a completion counter instead.
- `full_charge_completed_measurement_key` (default `null`, i.e. `<device_id>-full-charge-completed`):
  the measurement key of the counter. Your script (Node-RED, ioBroker, a Home Assistant
  automation, ...) increments it whenever it considers the full charge done. EOS takes the time
  of the last increase as the last full charge; a counter that goes down, e.g. after a reset,
  counts as no full charge. Without any reading of the counter, the interval counts from the
  oldest state of charge sample and EOS logs a warning.
- `full_charge_hold_hours` (default `null`): how long you expect the battery to stay full until the
  script reports completion. It is only a planning estimate: the optimizer then plans the
  battery to stay at the target for that many hours before the deadline, so the full charge
  and the hold can be placed in cheap hours or under PV. Whether the full charge is done still
  comes only from the counter.
- `full_charge_max_hold_hours` (default `12`): a safety limit, see below.

While a full charge is due and enforced (`full_charge_allow_grid: true`), the counter has not
gone up yet, and the measured state of charge is at or above the detection threshold
(`effective_full_charge_detect_percentage`), EOS holds the battery full: the first slot of the
plan, and with `full_charge_hold_hours` the remaining estimated hold time, stays in
`FORCED_CHARGE` at the highest charge level without discharge (`NON_EXPORT`, PV charging only,
where the inverter cannot charge from the grid). The simulation assumes the same, so the planned
state of charge and cost match what happens. EOS checks this again in every run until the
counter goes up. Note that `FORCED_CHARGE` may mean that the house runs from the grid on some
inverters while the battery is held.

Once the battery has been at or above the detection threshold for `full_charge_max_hold_hours`
without an increase of the counter, EOS stops holding it and logs an ERROR in every run, so that
a script that never reports does not keep the battery full forever. Check the script in that
case.

Rules for the script, depending on what it can see:

- With cell voltages: e.g. count the full charge as done once the difference between the
  highest and the lowest cell voltage stays below a limit for some time, or once the battery
  management system reports that balancing has finished.
- With only the combined data of the battery management system (e.g. an inverter that gets the
  pack data over CAN): count the full charge as done once the state of charge has been at or
  above the detection threshold for N hours without interruption. This is a valid fallback.

Send the counter like any other measurement, e.g. with `PUT /v1/measurement/value` or the
`device_measurement_entity_ids` of the Home Assistant adapter:

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "full_charge_allow_grid": true,
                "full_charge_completion": "measurement",
                "full_charge_hold_hours": 4,
                "full_charge_max_hold_hours": 12
            }
        }
    }
}
```

##### Reserve for unplanned consumption

The optimizer plans the battery for the forecast load only. In winter, with little PV surplus, a
large battery therefore stays nearly empty, and consumption the forecast did not contain has to
come from the grid, often at the expensive evening price. A reserve keeps cheap energy in the
battery for such consumption during the hours in which it is likely.

The reserve is off by default and applies to OHMRAKEL42 only. It is operating policy of the
household, so it is a setting of a stationary battery (electric vehicles ignore it) and not part
of the battery profile:

- `reserve_soc_percentage` (default `null`): the reserve, between `min_soc_percentage` and
  `max_soc_percentage`. It is kept within the technical SoC bounds of the battery profile.
- `reserve_soc_time_windows` (default `null`, meaning 06:00-22:00 every day): the time windows in
  local time in which the reserve has to be available. They use the same format as the time
  windows of home appliances, so a window can be restricted to a weekday, a date or a month. A
  window may set its own reserve as `value` (between `min_soc_percentage` and
  `max_soc_percentage`), for example a larger one in winter than in summer; the first window that
  contains a slot applies, and windows without `value` use `reserve_soc_percentage`. With values
  in all windows, `reserve_soc_percentage` can stay `null`.

The plan then:

- reaches the reserve by the start of each window, charging from PV or from the grid in the
  cheapest slots before it. All limits stay: the AC charge power of the inverter (`0` means no
  grid charging, the reserve then only keeps what the battery has), the charge power of the
  battery and, for a battery that shaves peaks, the grid import limit;
- keeps the reserve for the planned consumption inside the window: planned discharge, battery
  export and peak shaving stop at the reserve.

The reserve only shapes the plan. The battery itself still discharges down to
`min_soc_percentage`, so consumption the forecast does not contain is covered from the reserve.
How the reserve is kept for that consumption depends on what controls the battery:

- With threshold peak shaving (`adapter_supports_peak_shaving`: the adapter or flow applies
  `peak_shaving_threshold_w` of the instructions), the instructions of the battery inside a reserve
  window carry the grid import the plan expects in that time step as the threshold (`reserve_mode`
  `"window"`). Where the reserve limits what the battery gives the house (the battery is at its
  reserve, or the plan discharges it down to the reserve in that time step), the instruction holds
  the battery (`NON_EXPORT`, or `IDLE` without PV charging) instead of letting it discharge for the
  house. Kept at the threshold, the battery delivers what the plan discharges, stops at the reserve
  by itself and covers from the reserve only what the house draws beyond the plan. The planned
  consumption does not use the reserve. The plan and the series of the solution stay as simulated;
  only the instructions differ.

  Every watt beyond the planned import is consumption the plan does not contain, the ordinary
  deviation of the load from its forecast included: where the instruction holds the battery, it
  comes from the reserve. Where the instruction lets the battery discharge for the house, the
  threshold changes nothing. Some time steps differ. In a time step in which the plan charges the
  battery from the grid, the reserve sets no threshold: what the house draws there comes from the
  grid, and the charge of the reserve is not cut for it. The same holds while a periodic full charge
  is held, in which the battery must not discharge. A battery that starts a run inside a window at
  its minimum SoC has no reserve left to keep: its time steps carry no threshold of the reserve
  until the plan has refilled the reserve.

  The threshold is a power, while the plan knows the energy of each time step. A vehicle that is
  full after a part of the time step counts with its rated charge power at the planned level for
  the whole time step. Whatever else changes its power within a time step counts with its mean:
  while a heat pump or an appliance draws more than that, or after another battery has run empty,
  a held battery covers the import above the threshold. Batteries with a reserve share the grid
  meter: each gets the planned import of the site as its threshold, and what controls them has to
  share the import above it. An export of the battery to the grid (direct marketing) is not held:
  it goes on below the reserve until its time step ends.
- Without it, an executor would ignore the threshold and could not use a held reserve at all. A
  slot in which the plan would only hold the battery at the reserve is therefore sent as
  "discharge allowed". The inverter cannot tell forecast from unplanned consumption, so in such a
  slot it covers all consumption from the reserve, also the part the plan expected from the grid;
  that is still cheap stored energy replacing expensive grid energy.

When a run starts inside a window below the reserve (the reserve was used), the plan keeps the
current state of charge and refills the reserve at the cheapest price: a later slot of the window
needs the reserve again as soon as an earlier slot of the window could refill it for less than the
later slot's import price, counting the round-trip losses of the battery (charging times discharging
efficiency). With a time-of-use tariff, for example a cheap zone around noon and an expensive one in
the evening, the reserve is refilled around noon for the evening; it is not refilled at the
expensive prices themselves. Without a cheaper slot the window keeps the current state of charge,
and the reserve is refilled for the next window.

Unused reserve energy is not lost: it stays in the battery and is credited by the terminal value.
The penalty `optimization.penalties.battery_reserve_miss` (default `10`, in EUR per percent point
and hour below the reserve) weighs a missed reserve against the cost of the energy. Like the other
targets it outweighs the price of exceeding the import limit of a battery that does not shave
peaks (`import_limit_penalty_eur_per_kwh`) when the reserve cannot be reached otherwise. The
solution reports it as `reserve_penalty_eur` in `objective` when a battery has a reserve.

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "min_soc_percentage": 10,
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": {
                    "windows": [
                        {"start_time": "06:00", "duration": "16 hours"}
                    ]
                }
            }
        }
    }
}
```

A reserve by season needs one window per month. Here the reserve is 40 % in December and January,
20 % in March, and there is none in the months without a window:

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "min_soc_percentage": 10,
                "reserve_soc_time_windows": {
                    "windows": [
                        {
                            "start_time": "06:00",
                            "duration": "16 hours",
                            "month": 12,
                            "value": 40
                        },
                        {
                            "start_time": "06:00",
                            "duration": "16 hours",
                            "month": 1,
                            "value": 40
                        },
                        {
                            "start_time": "06:00",
                            "duration": "16 hours",
                            "month": 3,
                            "value": 20
                        }
                    ]
                }
            }
        }
    }
}
```

###### Reserve as a margin on the load forecast

`reserve_mode` (default `"window"`) selects how the reserve of a battery is planned. With
`"load_margin"` the reserve is not a state of charge the plan has to keep. The energy between
`min_soc_percentage` and the reserve is treated as consumption the forecast may miss: it is added
to the load forecast of the windows ahead, spread evenly over each window. A reserve of 50 % with
a minimum of 10 % of a 10 kWh battery is 4 kWh; in the default window of 16 hours the plan counts
250 W on top of the forecast load.

The reserve is set as a state of charge, so the energy it stands for changes with the minimum and
the capacity. To keep a given energy, set `reserve_soc_percentage` to the minimum plus that energy
as a share of the capacity: for 15 kWh in a 29.4 kWh battery with a minimum of 10 %, that is
10 % + 15 / 29.4 × 100 % ≈ 61 %.

The reserve is charged before a window and free to use inside it:

- Before a window the plan provides for the margin as for any other load. It charges for it
  where that is cheaper than importing later, for example in a cheap night. With a flat price it
  charges nothing for it, as buying earlier only adds the losses.
- A window that has begun carries no margin. The plan follows the forecast there and keeps no
  energy back for that window, so the battery covers the consumption as it comes, also
  consumption the forecast did not contain. What is not consumed stays in the battery for the
  plan to use.
- A reserve that was used is not refilled inside the window. The next window is charged for
  where the plan would charge for consumption anyway, never at a price above that of the import
  it replaces.
- The battery has no reserve floor and the objective no reserve penalty
  (`battery_reserve_miss` does not apply). Nothing is carried from one run to the next.

The same holds with threshold peak shaving (`adapter_supports_peak_shaving`): the instructions
carry no threshold of the reserve and do not hold the battery for it. The reserve is cheap energy
for the window, used for planned and unplanned consumption alike. Holding it for unplanned
consumption alone costs the difference between the day price and the refill price for every
kWh that stays in the battery while the house imports; to keep the reserve for unplanned
consumption, use `"window"` with threshold peak shaving.

The reserve of a window is bought before the window begins, so the cheap hours have to lie
before its start. With the default window from 06:00 a cheap night does. A window that contains
its cheapest hours gets less reserve or none: an all-day window, or a window from 06:00 when the
cheapest hours of the day come at noon. Choose the windows accordingly, or use `"window"`.

Every occurrence of a window that begins after the run stands for the reserve once, as far as it
lies in the horizon: two windows of eight hours plan twice the energy of one window of sixteen
hours. A window that does not start or end on a slot boundary gives a slot the share of the time
it covers. Where windows overlap, the first one applies for the time they share.

Ahead of a window the plan includes the margin: its load, grid import and costs are higher and
its state of charge is lower in the slots of that window than what is to be expected. The value
of the energy left at the end of the horizon and the tail after it follow the forecast without
the margin.

No state of charge is kept for a given time:

- Inside a window nothing keeps the energy for the reserve. The plan may use it for planned
  consumption and, with direct marketing, export it.
- A battery that enters a window with less than the reserve is not held for that window.
- The margin of the next window is in the plan as soon as that window is in the horizon. Where
  no cheaper hour lies before it, the plan can keep energy for it and hold the battery in hours
  of the running window.

For a reserve the plan must not touch, for example for backup power, use `"window"`.

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "min_soc_percentage": 10,
                "reserve_soc_percentage": 50,
                "reserve_mode": "load_margin",
                "adapter_supports_peak_shaving": true
            }
        }
    }
}
```

#### Home appliance simulation configuration

**Example:**

```json
{
    "devices": {
        "home_appliances": {
            "washing_machine1": {
                "device_id": "washing_machine1",
                "consumption_wh": 600,
                "duration_h": 3,
                "time_windows": null
            }
        }
    }
}
```

`max_home_appliances` is optional. If it is set, raise it when you add an appliance, otherwise the
planning fails.

The time windows the home appliance may run can be [configured](#configtimewindow-page) in several
ways. See the [time window configuration](#configtimewindow-page) for details.

## Predictions configuration

The device simulation may rely on predictions to simulate proper behaviour. E.g. the inverter needs
to know the PV forecast.

Configure the [predictions](#prediction-page) as described on the [prediction page](#prediction-page).

### Providing your own prediction data

If EOS does not have a suitable prediction provider you can provide your own data for a prediction.
Configure the respective import provider (ElecPriceImport, LoadImport, PVForecastImport,
WeatherImport) and use one of the following endpoints to provide your own data:

- **PUT** `/v1/prediction/import/ElecPriceImport`
- **PUT** `/v1/prediction/import/LoadImport`
- **PUT** `/v1/prediction/import/PVForecastImport`
- **PUT** `/v1/prediction/import/WeatherImport`

## Measurement configuration

Predictions and device simulations often rely on **measurement data** to produce accurate results.
For example:

- A **load forecast** requires past energy meter readings.
- A **battery simulation** needs the current **state of charge (SoC)** to start from the correct
  condition.

Before using these features, make sure to configure the [measurement](#measurement-page) as
described on the [measurement page](#measurement-page).

### Providing your own measurement data

You can provide your own measurement data to the prediction and simulation engine through the
following REST endpoints (see the [measurement page](#measurement-page) for details on the data
format):

- **PUT** `/v1/measurement/data`
- **PUT** `/v1/measurement/dataframe`
- **PUT** `/v1/measurement/series`
- **PUT** `/v1/measurement/value`

(supplying-battery-and-ev-soc)=

### Example: Supplying Battery and EV SoC

For **batteries** and **electric vehicles**, it is strongly recommended to provide
**current SoC**. This ensures that simulations start with the correct state.

The simplest way is to use the `/v1/measurement/value` endpoint.
Assuming the battery is named `battery1` and the EV is named `ev11`:

1. **Use the measurement keys** that are pre-configured for your **devices**. For example:

    ```json
    {
        "devices": {
            "batteries": {
                "battery1": {
                "device_id": "battery1",
                "profile_adjustment": {"nominal_capacity_wh": 8000},  ...
                "measurement_key_soc_factor": "battery1-soc-factor", ...
                }
            },
            "electric_vehicles": {
                "ev11": {
                "device_id": "ev11",
                "profile_adjustment": {"nominal_capacity_wh": 8000},  ...
                "measurement_key_soc_factor": "ev11-soc-factor", ...
                }
            }
        }
    }
    ```

2. **Record your SoC readings** to these keys.

   - Enter the values as **factor of total capacity** of the respective **battery**.

In these examples:

- datetime specifies the timestamp of the measurement.
- key is the measurement key (e.g. battery1-soc-factor).
- value is the numeric measurement value (e.g. SoC as factor of total capacity).

#### Raw HTTP request

```http
PUT http://127.0.0.1:8503/v1/measurement/value?datetime=2025-09-26T16%3A39&key=battery1-soc-factor&value=0.57
PUT http://127.0.0.1:8503/v1/measurement/value?datetime=2025-09-26T16%3A39&key=ev11-soc-factor&value=0.22
```

#### Equivalent curl commands

```bash
curl -X PUT "http://127.0.0.1:8503/v1/measurement/value?datetime=2025-09-26T16%3A39&key=battery1-soc-factor&value=0.57"
curl -X PUT "http://127.0.0.1:8503/v1/measurement/value?datetime=2025-09-26T16%3A39&key=ev11-soc-factor&value=0.22"
```

#### Frequent measurements

`PUT /v1/measurement/value` answers with all stored values of the key, which takes longer the more
values are stored. If you send measurements often, use `PUT /v1/measurement/data`. It answers without
the stored values and takes several keys in one request:

```bash
curl -X PUT "http://127.0.0.1:8503/v1/measurement/data" \
  -H "Content-Type: application/json" \
  -d '{
    "start_datetime": "2025-09-26T16:39",
    "battery1-soc-factor": [0.57],
    "ev11-soc-factor": [0.22]
  }'
```

The endpoint ignores a key that is not configured, as long as another key of the request is.

### Example: Supplying Load Data

To provide your actual load measurements in Akkudoktor-EOS:

1. **Configure the measurement keys** for your load energy meters. For example:

    ```json
    {
        "measurement": {
            "load_emr_keys": ["my_load_meter_reading", "my_other_load_meter_reading"]
        }
    }
    ```

2. **Record your meter readings** to these keys.

   - Enter the values exactly as your energy meters report them, in **kWh**.
   - Use the same approach as when supplying battery or EV SoC data.
