% SPDX-License-Identifier: Apache-2.0

# OHMRAKEL42 optimization

## Introduction

OHMRAKEL42 is the EOS optimizer. It plans batteries, electric vehicles, household
appliances and heat pumps. Set the time grid, horizon, forecast tail, value of stored
energy and penalty prices directly under optimization.

## How it works in short

The plan decides, per device and time slot, a few control values. The search improves the plan
device by device:

1. It starts from an empty plan, or from the plan of the last run moved by the slots that have
   passed (**warm start**).
2. For one device at a time it computes the best control values over the whole horizon with
   dynamic programming over the state of the device (a heat pump: the exact solution of a
   linear program over its heat power), against the current plans of all other devices. Two orders
   of the devices are tried from scratch, the better result counts. With two or more batteries
   whose PV charging may be switched off (`pv_charge_switchable`), two more starts are tried, see
   [Several batteries](#several-batteries). With a
   warm start the plan of the last run is one start next to the full set of searches from
   scratch (`warm_start_compare`, default on): it is kept, which keeps the plan calm, unless a
   search from scratch is cheaper by more than `warm_start_keep_margin_eur` (default 0.01 EUR).
   A plan that fails the check of the allowed values (including the electric power limit of a
   heat pump) never wins while another one passes it: the other candidate counts.
   The statistics of the solution name the winner (`winner`: `warm` or `cold`).
3. A new plan is accepted only if the exact objective of the whole house falls. The result is
   never worse than the start plan.

The objective is the cost balance (import cost, storage cost, minus feed-in revenue) minus the
value of the energy left in the batteries, plus penalties: missed vehicle charge target, missed
periodic full charge, a battery below its reserve for unplanned consumption, import above the grid
connection limit, and leaving the comfort band of a heat pump zone. The forecast tail that values
the stored energy uses the same import limit and price, and the levels the batteries may have. It
ends before the first slot with a missing value or with negative PV or load energy. The search is deterministic:
the same input gives the same plan.

```mermaid
flowchart TD
  A["Configuration, measurements, forecasts<br/>become the planning task"]
  B["Objective<br/>costs, penalties, value of stored energy"]
  C["Start plan<br/>empty or last plan (warm start)"]
  subgraph S["Device by device search"]
    D1["Battery, vehicle<br/>dynamic programming over the state of charge"]
    D2["Household appliance<br/>every allowed start slot"]
    D3["Heat pump<br/>linear program over the heat power"]
    G{"Exact simulation of the whole house:<br/>is the cost lower?"}
    N["Next device, until no move saves"]
    D1 --> G
    D2 --> G
    D3 --> G
    G -- "yes: take the move, no: drop it" --> N
  end
  O["Output: solution, instructions, thermal plan"]
  A --> B --> C --> S --> O
  classDef linear fill:#FAEEDA,stroke:#854F0B,color:#633806
  class D3 linear
```

## Linear and nonlinear parts

Almost nothing in a house is linear. One more kWh of load costs only the lost feed-in while
PV surplus lasts, and the full import price after that. The inverter efficiency depends on
the load. The battery efficiency and power limits depend on the power and the state of
charge. Direct PV consumption is the expected `min(load, pv)` over the load of each minute.
Grid and inverter limits cut the power off.

The simulation of a plan (`optimization/kernel`, compiled with numba) computes all of this
slot by slot, and the objective turns the result into EUR. Every plan is judged there. The
methods that build a plan differ by device:

<!-- pyml disable line-length -->
| Part | Method | Approximation |
| --- | --- | --- |
| Battery, vehicle | Dynamic programming over a grid of states of charge: backwards for the best value of each state, then forwards from the measured state. Every transition is one exactly simulated slot. | The grid of states. The later states of the other devices stay as planned. |
| Two storages together | Pair move: the same search over both grids, within a corridor around the current plan. | The corridor. |
| Household appliance | Every allowed start slot is simulated in full, the best counts. | None. |
| Heat pump | Linear program over the heat power of every slot, solved with HiGHS. | See below. |
| Value of stored energy | With `terminal_value_mode` `AUTO` (default), dynamic programming backwards over the forecast tail, once per run. | The grid of stored energy. |
| Guard | Exact simulation and objective of the whole house. A move is taken only if the cost falls. | None. |
<!-- pyml enable line-length -->

The heat pump is the only linear part. A zone has two or three temperature states, so a grid
over them would grow too fast, and the building model is linear in the heat anyway. The
electricity cost is not: for every slot EOS simulates about a dozen heat levels against the
current plan of the other devices, including the later battery states, and gives the program
the lower convex hull of that cost curve. Starts enter as a convex bound, the shortfall below
the comfort minimum as tiers with rising prices, and the electric power limit as linear rows.
HiGHS solves this model exactly. Where the hull lies below the true cost curve, the result can
look cheaper than it is. It is therefore only a candidate: the guard simulates it exactly and
drops it if the whole house gets more expensive.

## Control values

<!-- pyml disable line-length -->
| Device | Control value per time slot |
| --- | --- |
| Battery | Discharge ceiling on levels (`discharge_rates`), grid charge level (`charge_rates`), PV charging on or off, PV charge limit (with `adapter_supports_pv_charge_limit` and an export limit), export level (direct marketing only) |
| Electric vehicle | Charge level (`charge_rates`); a vehicle can be plugged in only part of the time (`vehicle_available`) and charge only from `charge_start_datetime` on |
| Household appliance | Start slot of every cycle, out of the slots its windows, deadline, cycles per day and gap allow |
| Heat pump | Heat power per slot, continuous from 0 to the maximum of the slot (the run share; below the first operating point the heat pump time-shares) |
<!-- pyml enable line-length -->

A discharge level is an **upper limit**: the battery covers at most this share of its rated
discharge power, never more than the load that is left. `discharge_rates: []` or `[1.0]` gives
plain on/off discharging. Charging from PV surplus is always on unless `pv_charge_switchable` or
`adapter_supports_pv_charge_limit` is set for the battery.

### Several batteries

The search plans one battery at a time. From the empty plan, in which every battery charges from
PV surplus, two batteries can block each other: one that leaves the surplus to the feed-in gains
nothing while the other one takes it, and the search takes no step that gains nothing. With two or
more batteries that have `pv_charge_switchable`, can be off (mode `IDLE`) and do not hold a full
charge all the time, the search from scratch therefore has two more starts:

- All these batteries are off, so the first one plans freely. Only a battery that charges from the
  grid to be full before its deadline keeps its actions, and a full charge is held to its end.
- A first search switches the PV charging of a battery off only while it exports, or where its PV
  charge limit is 0 (`adapter_supports_pv_charge_limit`). A battery that can neither hold its energy
  (mode `NON_EXPORT`) nor discharge may also be off. The second search continues from this plan
  with all controls. Without it, the search more often misses plans in which the batteries always
  charge from PV, although they are allowed.

If one of them leads, the best plan of the other starts is refined as well, so the result is never
worse than without them, unless `time_budget_seconds` ends the search early. A battery that is held
does not cover unplanned consumption. Therefore EOS lets the batteries of their plans charge from PV
and cover the house again where it finds that this costs nothing, as long as `time_budget_seconds`
is not over. A PV charge limit that feeds PV in stays, the battery then only covers the house. These
plans only win if they are then cheaper by more than 1 ct. A plan of another start, also the one of
the last run, can hold a battery without a gain. A single battery sees the whole surplus and needs
no further start.

The starts run in parallel. Planning takes up to about twice as long, and longer on a computer with
few cores.

### PV charging under an export limit

Without a PV charge limit a battery that charges takes the whole PV surplus. Under
`devices.grid_connection.export_limit_w` the feed-in then drops below the limit while the battery
charges, and the battery is full before the PV peak is over. With
`devices.batteries.<id>.adapter_supports_pv_charge_limit` the plan also sets the **power** the
battery takes from PV surplus per time slot. The search can then feed PV in up to the export
limit first and store only what would be curtailed.

For 10 kWp on a clear day, an export limit of 6 kW, a 10 kWh battery with 5 kW at 10 % and
500 W of load, quarter-hour slots and a fixed feed-in tariff:

| Plan | Curtailed |
| --- | --- |
| PV charging always on (default) | 14.6 kWh |
| `pv_charge_switchable` | 8.5 kWh |
| `adapter_supports_pv_charge_limit` | 5.7 kWh |
| Least possible with this battery | 5.7 kWh |

The limit is sent in watts as `pv_charge_limit_w`, in every instruction of the battery and in the
solution column `<id>_pv_charge_limit_w`. The rated charge power stands for "no limit", so a
controller can apply the value of each instruction as it is:

- The battery charges from PV surplus with at most this power and the rest is fed in. The
  inverter must be able to limit PV charging while discharging for the load stays possible
  (`SELF_CONSUMPTION` with a limit of 0 W covers the load and feeds all surplus in).
- The value comes from the PV and load forecast. If more PV arrives, it is curtailed at the export
  limit until the next planning run raises the value.
- Remove the limit when no current plan is available, e.g. after a lost connection to EOS.

If less PV arrives than forecast, the battery still charges with up to this power, also while the
feed-in is below the export limit. It may still end the day with less energy than a battery that
charges from sunrise on. The next planning run corrects the plan with the new forecast, and a
battery reserve (`reserve_soc_percentage`) keeps energy from planned discharge. Limits that do not
bind are lifted: a battery that is planned full, but had to discharge unexpectedly, charges again.

If the battery cannot store the whole excess of the following day, energy sold before the peak
makes room for it. EOS plans this only with `feedintariff.direct_marketing_enabled`, see
[Battery export to the grid](#battery-export-to-the-grid).

For the heat pump EOS sets temperature targets and limits. The planned electric power is a
forecast of consumption. The end-of-slot target uses the following slot's temperature band.
With a presence forecast, the current slot's protection minimum sets the lower control limit.
The optimizer uses the occupied comfort minimum to price a colder room. For example, with
14 °C protection and a 20 °C occupied minimum, a planned room temperature of 19 °C can be
sent as the target with a lower limit of 14 °C. When heating is available the target respects
the protection minima of the current and following slots. A blocked slot disables heating
and can report a target and lower limit below protection.

### Battery export to the grid

A battery discharges into the grid only with `feedintariff.direct_marketing_enabled`, which is off
by default. Despite its name, the setting also works with a fixed feed-in tariff. The search
then sells stored energy when the sale is worth more than keeping the energy for later. At a tariff
far below the electricity price, it therefore often sells nothing. An exception is energy that can be
replaced cheaply: the search can empty the battery before hours with a negative electricity price,
so that the battery can charge more in these hours.

- EOS exports a battery only in slots with a feed-in tariff above 0.
- With a tariff below 0, the setting also changes the plan for PV: EOS then expects that the surplus
  is curtailed and counts it as a loss. It sends no command for this. If your inverter still feeds
  in, you pay for it and the plan does not show these costs.
- The controller must carry out the mode `GRID_SUPPORT_EXPORT`, see
  [Operation modes](#operation-modes).
- With PV, also set `pv_charge_switchable` if PV charging can be switched off. EOS can then sell PV
  first instead of charging the battery.
- Battery wear counts only if you set `levelized_cost_of_storage_amt_kwh` of the battery, which is
  0 by default. Without it, EOS also cycles the battery for small gains.
- With EOS Connect, enable discharging the battery to the grid there. Recent versions overwrite
  `feedintariff.direct_marketing_enabled` with their own setting, see
  [EOS Connect](integration.md#eos-connect).
- EOS does not distinguish where the stored energy comes from. The plan can sell energy that was
  charged from the grid, also during the hours with a negative price. Check whether your feed-in
  contract allows this before you enable the setting.

With direct marketing enabled, each battery can sell stored energy at the power levels in
its `grid_export_rates`. An empty list disables sales from that battery. PV surplus can still
feed into the grid within the connection limit. Beyond the control horizon, EOS pools the
stored energy of all house batteries to estimate its future value. This preview uses only
export levels shared by all of them and limits each level to the combined output of the
individual battery and inverter pairs. If they share no level, the preview assigns no sale
value to stored energy. When PV and batteries feed in together, the pooled estimate can
differ from a per-inverter simulation. Within the control horizon, EOS simulates each pair
and uses each battery's own export levels.

## Settings

| Setting | Meaning |
| --- | --- |
| `devices.batteries.<id>.discharge_rates` | Available discharge levels with a capable adapter, default 0.1 … 1.0 |
| `feedintariff.direct_marketing_enabled` | Batteries may export to the grid, also at a fixed tariff, default off |
| `devices.batteries.<id>.grid_export_rates` | Available export levels, an empty list disables the export |
| `devices.batteries.<id>.pv_charge_switchable` | PV charging may be switched off per slot, default off |
| `devices.batteries.<id>.adapter_supports_pv_charge_limit` | PV charge power limited per slot, default off |
| `devices.batteries.<id>.supported_operation_modes` | Modes the battery can carry out, default all |
| `devices.batteries.<id>.reserve_soc_percentage` | Reserve for unplanned consumption, default off |
| `devices.batteries.<id>.reserve_soc_time_windows` | Active windows, see [Automatic Optimization](optimauto.md) |
| `devices.batteries.<id>.reserve_mode` | `window` (default): a state of charge to keep; `load_margin`: more load ahead |
| `optimization.penalties.battery_reserve_miss` | Price per percent point below the reserve and hour, default 10 |
| `devices.grid_connection.import_limit_w`, `export_limit_w` | Limits at the grid connection point |
| `devices.grid_connection.import_limit_penalty_eur_per_kwh` | Price of exceeding the import limit, default 10 |
| `devices.heat_sources.<id>.comfort_penalty_eur_per_kh`, `protection_penalty_eur_per_kh` | Default 100 and 1000 |
| `optimization.search.time_budget_seconds` | Stop starting new search moves after this time |
| `optimization.search.effort` | `LOW`, `NORMAL` (default) or `HIGH` |

After the time budget expires, the planner finishes a move in progress and may try a bounded
heat fallback for sources with no heat scheduled.

All settings are listed in the [configuration reference](../_generated/config.md) with their
scope label `OHMRAKEL42`.

### Every device is taken over

All configured batteries, vehicles and inverters take part; an inverter belongs to its battery by
`battery_id`, an inverter without `battery_id` serves PV only. Every battery needs exactly one
inverter, see [Several inverters at one battery](#several-inverters-at-one-battery).

The state of charge comes from the request or from a fresh measurement
(`optimization.measurement_max_age_seconds`, 900 s by default, so that a single energy management
run without a reading still uses the last one); without either, a storage starts at **0 %**
and a warning is logged and reported (`battery_soc_missing`, `vehicle_soc_missing`).

### Several inverters at one battery

If an inverter only serves PV, remove its `battery_id`: `PUT /v1/config/devices/inverters/<id>/battery_id` with `null`.

Otherwise, keep one of the inverters, remove the others, and give it the values of all of them. The plan then treats
them as one device and does not say how to split the power. If one of them has a temperature sensor, keep that one, its
temperature then applies to all of them.

Follow this order, otherwise old values can come back without a message:

1. If values come from Home Assistant, remove the entries of the removed inverters from `config_entity_ids` and
   `device_measurement_entity_ids`. Also remove the entries in `config_entity_ids` for every setting that you change in
   the next steps, including `inverter_profile` and `battery_profile`, because they replace your value at every fetch.
   `PUT /v1/config/adapter/homeassistant/config_entity_ids` and `.../device_measurement_entity_ids` replace all entries.
2. Calculate the values, see the three cases below. They belong in the `profile_adjustment` of the inverter and in its
   [profile](#inverter-profiles). Save an own profile under a new name and select it in the next step.
3. Set the inverters with `PUT /v1/config/devices/inverters`. This replaces all of them, so include the inverters of
   other batteries and those that only serve PV.
4. Check `effective_max_charge_power_w` and `effective_max_discharge_power_w` of the battery with
   `GET /v1/config/devices/batteries`. If they are lower than what the battery and the combined inverter can do, raise
   `max_charge_power_w` and `max_discharge_power_w` in its `profile_adjustment`. If its profile holds the limit, save
   an own profile with a higher one under a new name and select it. Without any limit, generic profiles like
   `generic-lfp` use 5000 W. A single `charge_efficiency` or `discharge_efficiency` can depend on this power, see
   [Using one known efficiency](#using-one-known-efficiency).

`PUT /v1/config` is not suitable for steps 1 and 3, it keeps the removed entries. Afterwards, Home Assistant can deliver
a combined value again, in W or kW with its unit, without a unit in the unit of the setting.

There are three cases:

#### Equal inverters

If all of them have the same profile and the same settings, multiply these values by their number, where they are set:

- `nominal_power_w`, `max_power_w` and `max_ac_charge_power_w` in the `profile_adjustment`,
- `nominal_power_w`, `max_ac_charge_power_w` and `standby_power_w` in the profile (`generic-hybrid` has 13 W of standby
  power).

Leave everything else as it is. Power and limits are then exact at every temperature, the efficiencies if the inverters
share the power equally.

#### Different inverters without a temperature sensor

EOS assumes 45 °C. Save an own profile with these values:

| Field | Value |
| --- | --- |
| `nominal_power_w` | Sum of the nominal powers (from the `profile_adjustment`, otherwise from the profile) |
| `standby_power_w` | Sum of the standby powers |
| `dc_to_ac_efficiency`, `ac_to_dc_efficiency` | See [Efficiencies](#efficiencies-of-different-inverters) |
| `ac_charge_limits_total_charge` | See [Charging from PV](#charging-from-pv-with-different-inverters) |
| `max_ac_charge_power_w`, `power_derating` | Leave them out |

Replace the `profile_adjustment` by `max_power_w`, the sum of `effective_max_power_w`, and `max_ac_charge_power_w`,
the sum of `effective_max_ac_charge_power_w`. `GET /v1/config/devices/inverters` returns the `effective_*` values, read
them before the change and count `null` as 0. The power and the limits are then exact.

#### Different inverters with a temperature sensor

Save the same profile, but with the limits at each temperature. Use 45 °C, which EOS assumes without a recent
measurement, the highest temperature that the sensor reaches, and every lower `temperature_degC` of the profiles.
`power_derating` needs at least two temperatures. Calculate for each inverter at each of them:

- Power: nominal power × `power_fraction` (1 without `power_derating`), but at most the `max_power_w` of its
  `profile_adjustment`.
- AC charge power: the smallest of this power, the `max_ac_charge_power_w` of its profile × `power_fraction`, and the
  `max_ac_charge_power_w` of its `profile_adjustment`. It is 0 if its `ac_to_dc_efficiency` is set to 0.

| Field | Value |
| --- | --- |
| `power_derating` | At each temperature the sum of the powers ÷ the new `nominal_power_w` |
| `max_ac_charge_power_w` | Sum of the AC charge powers ÷ the new `power_fraction`, the smallest over all temperatures |

Remove the `profile_adjustment`. If no inverter may charge from the grid, leave `max_ac_charge_power_w` out of the
profile and set it to 0 in the `profile_adjustment`. Otherwise leave out the temperatures at which the sum of the AC
charge powers is 0 for this limit.

The limit in the profile falls with the power in the heat. If the inverters have fixed limits in their
`profile_adjustment`, a fixed limit can fit better: leave `max_ac_charge_power_w` out of the profile and set it in the
`profile_adjustment` to the smallest of the sums that are not 0.

The power is then exact at the temperatures used. In between, the plan uses at most what the inverters can do together.
Charging from the grid is approximate, with both limits:

- The plan can charge with less than possible, at all temperatures.
- If the sum of the AC charge powers is 0 at a temperature, the plan can charge with more than possible there and up to
  the next temperature used. With the limit in the profile, this needs another inverter that still has power there.

(efficiencies-of-different-inverters)=

#### Efficiencies of different inverters

Use the average at each load fraction, weighted by the nominal power. For `ac_to_dc_efficiency`, use only the inverters
that may charge from the grid, and multiply the load fractions of the result by the sum of their nominal powers ÷ the
new `nominal_power_w`. If there are none, use the curve of any profile.

Start with the curve of the profile. If the `profile_adjustment` of an inverter sets own efficiencies, use for it:

- `dc_to_ac_efficiency_curve`: this curve.
- A single value, if its profile does not set `scale_efficiency_curves`: this value at each load fraction.
- A single value, if its profile sets `scale_efficiency_curves`: the curve of the profile with scaled losses, see
  [Using one known efficiency](#using-one-known-efficiency). The value applies at the nominal power, capped by
  `max_power_w`, and for charging also by both `max_ac_charge_power_w`, each without derating.

The average is an approximation, because the losses depend on how the inverters split the power.
`dc_to_ac_efficiency_reference_load_fraction` stays that of the inverter that you keep.

(charging-from-pv-with-different-inverters)=

#### Charging from PV with different inverters

`ac_charge_limits_total_charge` comes from the `profile_adjustment`, otherwise from the profile. If it differs, there is
no exact value: with `true`, PV and grid together charge with at most the planned grid charge power while the battery
charges from the grid, for all inverters. With `false`, PV can add to it.

### Heat pump

A heat source becomes a thermal device if it is `enabled`, of kind `heat_pump` with a performance
map, and bound to exactly one enabled zone in `thermal.zones`. The zone needs calibrated building
parameters (`model_parameters`), a comfort band (`comfort`) and the measurement keys of the room
and outdoor temperature; the heat source needs `electric_power_measurement_key`. The start state is
estimated from the measured histories. A negative delivered heat (the heat pump takes heat from the
room while it defrosts) counts as heat taken from the room, down to the size of the heat pump (the
largest heat of its performance map); a lower value is a sensor error and is rejected like a
non-finite one (the heat pump is then left out as below). With a presence area, the planner
weights the cost of falling below the occupied comfort minimum by the chance of someone being
home. The same probability interpolates the upper temperature limit and the final temperature
used to value stored heat. A reported absence uses its configured temperature band. Its minimum
comes from `absence_minimum_temperature_c`, then from `unoccupied_comfort`, and otherwise
defaults to 14 °C. Protection is priced independently of occupancy. The presence forecast is a two-state Markov chain
(rates of time of day and day type fitted on the measured history, started from the sensor state); a radar
detection counts as presence for `presence.occupancy_hold_seconds` (default 600) and a zone can ignore
detections in daily `ignore_windows` given as local clock times (for example a robot vacuum at night).
For a partially elapsed quarter-hour the forecast starts at the observation time. An hourly
slot uses the highest effective comfort weight of its quarters. The prediction frame includes
`<source_id>_presence_probability` (nullable) and `<source_id>_presence_comfort_weight` for
sources with a presence forecast. Unknown presence, a reported return and manual comfort
use full weight. Manual away or a reported absence uses zero weight. Provisional history uses
full weight unless `allow_provisional_setback` is enabled. The shortfall below the occupied
comfort minimum is priced by expected cost: three tiers (0 to 0.5 K, 0.5 to 1.5 K, beyond) with rising prices, the
first two `shortfall_price_first_eur_per_kh` (0.5) and `shortfall_price_second_eur_per_kh` (2.0) of
the heat source and the third the comfort price, each weighted with the presence probability of the
slot. With several heat sources the highest comfort price counts for all of them, the prices of the
first two tiers stay those of each source. The thermal plan then follows the planned room
temperature instead of lifting
its target to the minimum. The plan keeps to `max_electric_power_w`: the heat of a slot is limited
to what stays within it together with standby, circulation and auxiliaries, and a slot in which not
even the lowest operating point fits is barred. The energy of a start is continuous: it is the rise
of the run share (heat over the heat of the lowest operating point, at most 1) from one slot to the
next times the energy of one start. Example: a heat pump that modulates between 1 kW and 4 kW runs
the whole slot at 1 kW already. From a standstill, 1 kW and 4 kW both cost one full start, 0.5 kW
costs half of one, and modulating up from 1 kW to 4 kW costs none. Without a minimum heat in the
profile any heat counts as running the whole slot. The start energy counts against the limit on top
of the slot's own electricity, in the planning and in the check of the plan alike. A heat source
whose device
cannot be set up (stale or missing measurement, no outdoor forecast, incomplete configuration) is
left out: the batteries,
vehicles and appliances are planned anyway, the log carries a warning, and the solution carries a
`warnings` entry with the code `thermal_not_planned`, the heat source ids and the cause. Water and
buffer distributions are not supported yet.

The performance data must cover the outdoor (or source) temperature and the delivery temperature of
every slot of the control horizon. EOS does not extend them beyond their edges. If a slot is outside,
the heat pump is left out of the plan with the warning `thermal_not_planned`, which names the slot
and the covered temperatures. The packaged presets cover little:

| Preset | Delivery temperature | Outdoor temperature |
|---|---|---|
| `vaillant_105`, `viessmann_250A` | 35 °C | 2 to 7 °C |
| `panasonic_vz12ske` | 20 °C (room air) | only exactly -35, -25, -15, -10, -7, 2, 7 and 12 °C |
| All others | 35 °C | -7 to 7 °C |

A heating curve rarely gives exactly 35 °C. For a whole heating season use a `custom_profile` with
the data sheet values of the heat pump at the temperatures of your site.

#### Defrost: `frost_physics`

An air-source heat pump frosts up in cold, humid air and has to defrost. With
`heat_pump.defrost.mode` = `frost_physics` the planner counts the expected electricity of these
defrosts. Physics decides where frost can form at all: below a few degrees and in humid air. Inside
that zone the defrost control of the unit sets a roughly constant pace. The rule gives the expected
defrosts per run hour:

- `lambda = lambda0 * zone(T) * gate(RH)`
- `zone(T)`: 1 below `frost_zone_full_below_c`, falling linearly to 0 at `frost_zone_end_c`
  (outdoor temperature `T`)
- `gate(RH)`: 0 below `frost_humidity_gate_start_percent`, rising linearly to 1 at
  `frost_humidity_gate_full_percent` (relative humidity forecast `weather_relative_humidity`)

The rate does not depend on the load. Measured power rises shortly before a defrost because the
ice already throttles the unit. The higher load is a consequence of the ice, not its cause.

Each defrost costs the energy `E`; the heat output stays as rated (the unit keeps heating the room
on average). With paired `operating_points` every point of the slot gets `lambda * E` added to its
electric power. The planner then sees the extra electricity of cold, humid slots, and the program
stays linear. The fixed-COP path divides the COP by `(P + lambda * E) / P` at the assumed load.

<!-- pyml disable line-length -->
| Field of `heat_pump.defrost` | Rule | Default |
| --- | --- | --- |
| `frost_rate_per_run_hour` | lambda0 | 0.58 defrosts per run hour |
| `frost_zone_full_below_c` | zone complete below | 1 °C |
| `frost_zone_end_c` | no frost from | 5 °C |
| `frost_humidity_gate_start_percent` | no frost below | 80 % |
| `frost_humidity_gate_full_percent` | full rate from | 100 % |
| `frost_energy_per_defrost_kwh` | E | none: 0.08 kWh per kW of the largest heat of the profile |
<!-- pyml enable line-length -->

The defaults come from one split air conditioner (452 defrosts over 3.5 winters). It used 0.29 kWh
per defrost. For another unit, at least `frost_rate_per_run_hour` and
`frost_energy_per_defrost_kwh` should be adapted. The rule predicts how many defrosts happen, not
when. The humidity gate rests on few hours below 97 % (the sensor rarely reads less in the cold).

Nothing is added, and `defrost_flags` of the thermal plan says why, when:

- `cop_includes_defrost` is `true` (`defrost_correction_skipped_already_in_cop`). Rating points
  measured to EN 14511 at A2/W35 or A2 (indoor air) with 84 % RH already contain the defrosts;
  such a profile must not be corrected again. Operating points from steady runs without defrost
  are `false`.
- `cop_includes_defrost` is unset and `allow_unknown_cop_basis` is `false`
  (`defrost_correction_skipped_unknown_cop_basis`).
- the humidity forecast is missing for a slot of the horizon
  (`defrost_correction_skipped_missing_humidity`); no humidity is assumed.

`GET /v1/energy-management/thermal-plan` gives per interval (null without the mode):

<!-- pyml disable line-length -->
| Field | Meaning |
| --- | --- |
| `defrost_rate_per_run_hour` | Expected defrosts per run hour at the planned operating point |
| `defrost_extra_electric_w` | Slot mean of the electricity the defrosts add at the planned run share [W] |
| `defrost_probability` | Probability of at least one defrost in the interval, `1 - exp(-lambda * run share * hours)` |
<!-- pyml enable line-length -->

## Output

Run `POST /v1/energy-management/run` or `ems.run()`; the automatic
optimization uses the same code. A failed planning of the electrical devices raises an error with
its cause, no replacement
plan is made up; a heat pump that cannot be planned is reported in `warnings` of the solution.

The `warnings` of the solution (code, message, device ids) name what the planning left out or
adjusted; the log carries the same text.

<!-- pyml disable line-length -->
| Code | Meaning |
| --- | --- |
| `thermal_not_planned` | The listed heat sources are not planned, the electrical devices are. The message names the cause. |
| `thermal_heat_plan_failed` | The solver could not compute the heat plan of the listed heat sources during the search (see the log); the heat plan of the other results was kept. The message gives how often. |
| `thermal_protection_violated` | The planned room temperature of the zone of the listed heat source falls below its protection minimum, for example during a long heating block at frost. The block stays in force; the message names the zone, the first slot and the lowest temperature. |
| `vehicle_target_unreachable` | The plan charges the vehicle as much as it can but does not reach its target by the deadline (or the end of the horizon). The message gives the state of charge reached and the shortfall. |
| `vehicle_deadline_adjusted` | The deadline of the vehicle has passed or is shorter than one slot; the target is charged as early as possible. Or it is not after `charge_start_datetime`; the target then applies at the end of the horizon. |
| `battery_soc_missing`, `vehicle_soc_missing` | Neither the request nor a fresh measurement gave the state of charge; the device is planned as 0 % (not a measurement). The message names the cause. |
| `appliance_not_planned` | No run of the home appliance is planned, as none fits its windows, deadline and the horizon, or no window in `cycle_time_windows` has a `value`. |
| `appliance_cycles_reduced` | Not all cycles of the home appliance are planned, as the others do not fit or no window in `cycle_time_windows` has a `value`. A run in progress is kept. |
| `appliance_count_invalid` | A report of the completed cycles of the home appliance is invalid. A count above its cycles means that all are done; otherwise the last valid count of the day is used, and without one only a run in progress is planned. |
| `appliance_rule_strict` | The home appliance has too many cycles, or there are too many home appliances, for the exact rule. A cycle that may already have been served is not planned. |
| `inverter_no_power` | The profile of the inverter allows no power at its ambient temperature. The inverter is planned with 0 W AC power. |
| `prediction_update_failed` | A prediction provider failed on update; the plan uses the predictions held from earlier updates. Missing values in the control horizon still stop the planning. The message names the cause. |
<!-- pyml enable line-length -->

| Result | Where |
| --- | --- |
| Series per slot, forecasts and planned heat | `GET /v1/energy-management/optimization/solution` |
| Instructions (operation mode and factor) | `GET /v1/energy-management/plan` |
| Native solution (plan, objective, search effort) | `GET /v1/energy-management/optimization/solution/OHMRAKEL42` |
| Thermal plan per heat source: target and limits per slot | `GET /v1/energy-management/thermal-plan` |

`POST /v1/energy-management/run` takes optional runtime values: `soc` per device, `forecasts`,
`vehicle_available`, `heat_source_blocks` (periods in which a heat source must not run),
`absences` and `changed_devices` (ids of devices an event concerns; they are planned first,
starting from the last plan).

### Operation modes

The existing operation modes carry the control values, with the factor as given:

<!-- pyml disable line-length -->
| Mode | Controls | Factor |
| --- | --- | --- |
| `IDLE` | no PV charging, no discharging | 1.0 |
| `NON_EXPORT` | PV charging only | 1.0 |
| `SELF_CONSUMPTION` | discharge ceiling, PV charging on | ceiling |
| `FORCED_CHARGE` | battery grid charging with PV charging enabled | level |
| `GRID_SUPPORT_IMPORT` | vehicle charging | level |
| `GRID_SUPPORT_EXPORT` | export level, PV charging off, full discharge (PV surplus and battery feed in side by side) | level |
<!-- pyml enable line-length -->

A battery with `adapter_supports_pv_charge_limit` gets the PV charge limit next to the mode, as
`pv_charge_limit_w`. `SELF_CONSUMPTION` then carries any limit from 0 W on and `NON_EXPORT` any
limit above 0 W; 0 W without discharging is `IDLE`.

An appliance is `RUN` or `OFF`. Otherwise discharging without export and grid charging always come
with PV charging on; export comes with PV charging off and the full discharge ceiling, independent of
`pv_charge_switchable`, which only allows switching PV charging off without export (`IDLE`). The
search chooses no other combination, because no mode carries it; if
a plan with one ever reaches the solution, building it is an error. The columns `<id>_<mode>_op_mode` and
`<id>_<mode>_op_factor` of the solution and the instructions carry the active mode's factor, so the
Home Assistant and Node-RED adapters need no change.

#### Supported operation modes

Some batteries can follow only part of the modes. `devices.batteries.<id>.supported_operation_modes`
lists the ones a battery can carry out, and the plan uses no other. Without the list the plan uses
all of them. For a battery that can be charged from the grid, switched off or left to its own
control:

```json
{
  "pv_charge_switchable": true,
  "supported_operation_modes": ["IDLE", "SELF_CONSUMPTION", "FORCED_CHARGE"]
}
```

- The list only restricts. `IDLE` also needs `pv_charge_switchable`, and `GRID_SUPPORT_EXPORT`
  direct marketing. A list with `IDLE` but without `pv_charge_switchable` is rejected.
- At least one of `IDLE`, `SELF_CONSUMPTION` and `NON_EXPORT` is required. The other modes are not
  possible with a full or an empty battery.
- With only `SELF_CONSUMPTION` the battery runs on its own and the plan follows it.
- With `SELF_CONSUMPTION` and `FORCED_CHARGE` alone a full battery cannot be held for later: the plan
  does not charge a full battery from the grid only to keep it from discharging.
- With `adapter_supports_peak_shaving` a reserve (`reserve_mode` `window`) holds the battery where
  it limits the discharge. A battery with `SELF_CONSUMPTION` in its list then also needs
  `NON_EXPORT`, and `IDLE` with `adapter_supports_pv_charge_limit`.
- A periodic full charge is held with PV only if `FORCED_CHARGE` is not in the list. If
  `NON_EXPORT` is missing as well, a full charge from the grid (`full_charge_allow_grid`) that waits
  for its measurement (`full_charge_completion` `measurement`) is rejected. EOS only logs a warning
  if the interval comes from the battery profile. While such a full charge is held, and also with
  an inverter that cannot charge from the grid, runs fail with the battery, the time slot and the
  reason.
- If you change the list and the next run gives no new plan, EOS checks the rest of the last plan.
  If a battery needs a mode there that is no longer in its list, its instructions are removed from
  the plan. The instructions of the other devices stay. Without another device, you can still read
  the plan, but its `valid_until` is set to the time of that run. EOS does not take back the last
  command it already sent to a device.
- The value of the energy left at the end of the control horizon assumes that every battery can be
  held (`NON_EXPORT`) and that it saves grid import. In the mode `AUTO` it is zero if no battery has
  `SELF_CONSUMPTION` in its list, also if the battery can sell the energy or cap import peaks.

The electrical instruction plan expires at `valid_until`, the end of its control horizon.
An adapter that schedules instructions locally must also expire them at this time. The
built-in adapters stop publishing commands from an expired plan. A controller that holds
its last setpoint needs a local fallback if communication fails.

## Limits of the first version

- Heat pumps with a performance map and direct or air distribution only; the building model is
  not learned, it comes from the configuration.
- The heat pump is planned in time steps of the grid (900 or 3600 s), the comfort band is checked
  at the start of a step.
- After the control horizon a planned heat pump counts with a constant power when EOS values the
  energy left in the battery: the power that holds the target room temperature at the mean outdoor
  temperature of the last 24 hours of the horizon. With a presence area, the target is the mean
  of the same 24 hours; in each slot the presence probability interpolates it between the target
  during an absence and the occupied one. The outdoor temperature after the horizon is not used.
- Households with several heat sources plan each source with its own zone.
- Paired moves of a vehicle and a battery run after a pass of single devices found no better plan.
  Those of two batteries or two vehicles are off; they brought no gain in the measurements.
- When planning begins inside the first slot, a new appliance cycle can start immediately
  if its windows, earliest start, deadline (subject to the deadline policy) and the horizon allow
  the full run from the observation time on. Its `RUN` begins at the observation time, its `OFF`
  follows one full run later, and the next cycle keeps its minimum gap from that end. The built-in
  adapters dispatch a plan once, at the end of its run, so this start is how they start a
  cycle that the previous plan placed in the slot that has just begun. A start within the
  first two minutes of the slot counts as a start at the slot start: the windows, the earliest
  start and the deadline are then checked from the slot start. Its energy is placed
  from the start of the first slot on, ahead by the elapsed part of that slot, until the start
  is reported in `run_started_at`. A cycle that does not fit from the observation time on can
  start only on a future slot boundary. An already running cycle keeps its measured start and
  remaining load.
- The PV charge limit is planned within the control horizon. The forecast tail, which values the
  energy left at its end, does not know it: PV charging is always on there, or on and off with
  `pv_charge_switchable` on every battery.
- Windows and deadlines use the duration of the load profile. For a cycle lasting 20 minutes
  on a 15-minute grid, the last five minutes of energy belong to the second slot. Both slot
  rows show that the appliance runs during part of the interval. Use the timed instructions to
  control the appliance. Its `OFF` is due exactly 20 minutes after the start.
  If one cycle ends at exactly the start of the next, the operating mode stays `RUN`.
  Controllers that need each individual start can read `<device-id>_starts` in the native controls.
- For two cycles with overlapping windows the planner can try both orders. For more cycles
  it tries earliest openings and earliest closings. Some feasible orders may be missed.
- The results are published in columns that start with the device id. Ids that would overwrite each
  other or a column of the house stop the planning with an error, for example the battery `bat`
  next to the vehicle `bat_grid` (`bat_grid_charge`), or a vehicle named `grid_consumption`.
- Timing and quality were measured on generated days only, not yet on real ones.
