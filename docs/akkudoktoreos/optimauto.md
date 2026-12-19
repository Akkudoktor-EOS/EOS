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
the discharge ceiling and is configured accordingly.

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
                "battery_id": "bat1"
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
            "ev1": {
                "device_id": "ev1",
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
    },
    "measurement": {
        "electric_vehicle_soc_keys": ["ev1_soc"]
    }
}
```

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
`min_soc_percentage`, so consumption the forecast does not contain is covered from the reserve. A
slot in which the plan would only hold the battery at the reserve is sent as "discharge allowed"
for that reason. The inverter cannot tell forecast from unplanned consumption, so in such a slot
it covers all consumption from the reserve, also the part the plan expected from the grid; that is
still cheap stored energy replacing expensive grid energy. When a run starts inside a window below
the reserve (the reserve was used), the plan keeps the current state of charge and refills the
reserve at the cheapest price: a later slot of the window needs the reserve again as soon as an
earlier slot of the window could refill it for less than the later slot's import price, counting
the round-trip losses of the battery (charging times discharging efficiency). With a time-of-use
tariff, for example a cheap zone around noon and an expensive one in the evening, the reserve is
refilled around noon for the evening; it is not refilled at the expensive prices themselves.
Without a cheaper slot the window keeps the current state of charge, and the reserve is refilled
for the next window.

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

###### Soft reserve (planning floor)

With `reserve_mode` `"planning_floor"` (default `"window"`, the reserve described above) the
reserve is a price instead of a target. It answers "how much buffer do I want at the lowest point
of the day, after all planned consumption, and what is one kWh of it worth to me":

- Each occurrence of a reserve window (for example 06:00-22:00 of one day) is one period. The plan
  should keep its lowest planned state of charge in that period at or above the reserve. A
  shortfall costs `optimization.penalties.battery_reserve_value` (EUR per stored kWh) times the
  largest shortfall of the period, once per period and not per slot. Overlapping windows count once
  where they overlap: the first window of the list that contains a time applies, as for the
  window reserve.
- Periods with no chance to refill the battery between them form one refill group: one stored
  kWh covers all of them, so the group counts its largest shortfall once, at the full value. A
  chance to refill is a slot where grid energy for the reserve pays (see the value below), or a
  slot with PV surplus that reaches the battery (batteries before it that cannot switch their PV
  charge off take the surplus first); together they must be able to charge more than one
  percentage point (a few watts of PV surplus do not count). Two short windows before the cheap
  night (for example 08:00-09:00 and 12:00-13:00) therefore do not buy energy at the expensive
  price that neither of them is worth alone, and a second window does not weaken the first one.
  A window every day with a cheap night or PV in between keeps the full value each day.
- The reserve is capped at what the refill chances can charge. Energy bought at the expensive
  price before a window and used after it costs only the battery losses, so the value would make
  the plan buy it just to hold it through the window. The reserve of each slot boundary is
  therefore capped at the state of charge the battery reaches by holding what it has, PV surplus
  and grid charging in the refill slots. Grid charging outside the refill slots can still be
  planned where it pays as such: a battery held at its reserve has less of its own charge for
  later, more expensive slots, so the plan may buy more for them than without a reserve (for
  example at 23.6 ct for slots at 30 and 34.8 ct). That energy is used in those slots, not held
  for the reserve. Each battery gets its own course: other batteries that may switch
  their PV charge off (`pv_charge_switchable`) leave the PV to it, those that cannot keep taking it
  first. A night charge that failed is refilled in the next cheap slot,
  not at 06:00 at the day price. Grid charging that pays without the reserve (a cheaper slot
  before a peak) is planned as before.
- Planned discharge is not limited, so no slot is held at the reserve by the battery itself. The
  plan refills the reserve where that is cheaper than the value: in cheap slots (counting the
  round-trip losses) or from PV surplus that arrives before the lowest point of the period. It does
  not refill it at a price above the value, and before a sunny day it leaves room for the PV
  instead of charging from the grid.
- Each run compares the measured state of charge with two forecasts from the last run. One
  assumes the controller follows the planned modes. The other assumes it also covers forecast
  demand during holds with `discharge_allowed`. A reading inside this range is as planned. Below
  it, the distance to its lower end is a deviation; above it, the distance to its upper end counts
  as negative. The deviations of a window add up from run to run and are never reset; once their
  sum is more than one percentage point away from zero it counts in full. So consumption of a
  fraction of a point per run (a short `ems.interval`, a large battery) still uses the reserve,
  while reading errors and the rounding of whole-percent readings cancel out over the runs.
- Only consumption that reaches the reserve uses it. The last plan may have kept charge above
  the reserve: its spare is the smallest distance between its planned state of charge and the
  reserve, from now for as long as the reserve would be lowered. Unexpected consumption takes
  that charge first and only the rest lowers the reserve, so the plan can go on as it was. For
  example, the plan expects 60 % now and 55 % at its lowest point, and the battery reports 50 %:
  10 points are missing, 5 of them from charge above the reserve, so the reserve drops from 50 %
  to 45 %. With a plan that never goes below 80 %, a reading of 60 % leaves the reserve at 50 %.
- When planned discharge already takes the battery below the reserve and extra consumption
  occurs, the remaining reserve is capped at the measured charge. Extra charge counts like
  consumption: where the plan ran at the reserve, it restores the reserve up to the configured
  value, and charge beyond it is kept as a credit against later consumption in the same window.
  On top of charge the plan kept above the reserve it is room for the next plan instead.
- A lowered reserve stays lowered only until the battery can be refilled at a price that pays:
  until the end of the next refill period, a run of refill slots (see above) that can charge what
  is missing. From then on the configured reserve applies again. A cheap band at noon inside one
  long window therefore refills the reserve for the evening, as it does between two windows. The
  end is set when the reserve is lowered; later runs can move it earlier, not later, so it does
  not move away while the battery is being refilled. When it is reached, the window goes on with
  its full reserve and a new sum of deviations. Without such a period before the window ends,
  the reserve stays lowered until the window ends.
- Each new window starts with its full reserve, even if an earlier charge fell short. A window
  interrupted by a higher-priority one keeps its own remaining reserve and the end of its
  lowering. After a restart EOS has no previous plan. It caps the running reserve at the measured
  charge, respecting the battery minimum, again until the end of the next refill period. A
  planned hold may still appear in the instructions, so controllers should check
  `discharge_allowed` for self-consumption.

`battery_reserve_value` defaults to `"auto"`. If the price spread covers round-trip losses, EOS
uses the midpoint between the lowest import price divided by round-trip efficiency and the
highest import price. A negative midpoint gives a zero penalty. The round trip is the whole way
from the grid into the battery and to the load: the AC to DC conversion of the inverter, charging,
discharging and the DC to AC conversion of the inverter (at
`dc_to_ac_efficiency_reference_load_fraction`). With `"auto"` a slot is a refill slot where its
price divided by that round trip lies below the value, so energy is not bought for the reserve at
a price that no later price of the run pays for. Without
enough spread, EOS compares the cost of storing PV surplus (lost feed-in revenue) with the cost of
storing grid energy. It divides the feed-in tariff by the charging efficiency, the import price
also by the AC to DC efficiency of the inverter, and uses their midpoint if PV is cheaper.
If PV storage costs as much as grid storage or more, the value is zero. With a flat import
price there is no spread, so `"auto"` gives a low value (for example 0.196 EUR/kWh at 30 ct)
and the plan uses the reserve for planned consumption like any other charge: the soft reserve then
keeps nothing. With a flat tariff set a fixed value above the import price to keep the reserve. A number sets a fixed
value in EUR per stored kWh, the unit of the shortfall: a slot is then a refill slot where its
price divided by the efficiency from the grid into the battery (the AC to DC conversion of the
inverter and charging) lies below the value. For example 0.20 EUR/kWh refills at 16.5 ct through
an inverter of 0.96 into a battery of 0.97 (17.7 ct per stored kWh). A refill group counts its
largest shortfall once with either value (see above). Both values count the way into the battery
at the power of a refill, as the simulation charges: the highest charge level the inverter can
execute within its AC charge limit, on the efficiency curves of the inverter and the battery where
they have one. A small battery on a large inverter therefore counts the conversion at part load.
A battery whose inverter cannot charge it from the grid (an AC charge limit of 0) has no refill
slots; only PV surplus refills it.

The window decides where the lowest point is
looked for: a window that starts after the cheap night (for example 05:00 for 19 hours) checks the
day after the night charge. A window that would start at midnight would count the hours before the
night charge as well.

Every battery with a reserve (either mode) gets the solution column `<id>_discharge_allowed` (1.0 or
0.0 per slot), and the Home Assistant battery instruction entity gets the attribute
`discharge_allowed`. It is true where the plan lets the battery discharge, and also where the plan
holds it (`NON_EXPORT` or `IDLE`) only for its reserve, i.e. where discharging in that slot would
not cost more without the reserve (the battery's discharge floor of the window reserve left out).
Equal cost counts only where the slot really discharges; a held slot without load to serve stays
false. The slots are checked together, in time order, each with the slots before it already
released, so following every flag does not use energy the plan keeps for a more expensive slot.
It stays false in the slots of a full charge hold. An executor that follows only the operation mode blocks
discharge in such a slot. Enabling self-consumption can supply both forecast and additional load.
The actual charge can therefore fall below the planned reserve even if the reserve setting stays
unchanged.

The column exists only in runs whose control horizon contains an occurrence of a reserve window:
a window limited to some weekdays or months gives no column (and no Home Assistant attribute) in
runs that do not reach it. An executor should treat a missing flag like a battery without a
reserve. The `discharge_allowed` of the GENETIC compatibility response of `/v1/optimize` and the
solution column `genetic_discharge_allowed_factor` do not know the soft reserve: they stay 0 in a
slot the plan holds for it, while `<id>_discharge_allowed` is 1. An executor of a battery with
`reserve_mode = "planning_floor"` should read `<id>_discharge_allowed`, or it blocks the battery
where the plan would let it cover unplanned consumption. In window mode all three agree.

```json
{
    "devices": {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "min_soc_percentage": 10,
                "reserve_mode": "planning_floor",
                "reserve_soc_percentage": 50,
                "reserve_soc_time_windows": {
                    "windows": [
                        {"start_time": "05:00", "duration": "19 hours"}
                    ]
                }
            }
        }
    },
    "optimization": {
        "penalties": {"battery_reserve_value": "auto"}
    }
}
```

#### Home appliance simulation configuration

**Example:**

```json
{
    "devices": {
        "max_home_appliances": 1,
        "home_appliances": [
            {
                "device_id": "washing machine",
                "consumption_wh": 600,
                "duration_h": 3,
                "time_windows": null,
            }
        ]
    }
}
```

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

### Example: Supplying Load Data

To provide your actual load measurements in Akkudoktor-EOS:

1. **Configure the measurement keys** for your load energy meters. For example:

    ```json
    {
        "measurements": {
            "load_emr_keys": ["my_load_meter_reading", "my_other_load_meter_reading"]
        }
    }
    ```

2. **Record your meter readings** to these keys.

   - Enter the values exactly as your energy meters report them, in **kWh**.
   - Use the same approach as when supplying battery or EV SoC data.
