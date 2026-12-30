% SPDX-License-Identifier: Apache-2.0

# Upgrade to OHMRAKEL42

OHMRAKEL42 is the sole EOS planner. Scheduled runs and the optimization API use it to
plan configured batteries, electric vehicles, home appliances and heat sources on the same grid.

## Configuration migration

Keep a copy of your configuration and data before upgrading. EOS backs up the prior
configuration when it migrates the file. Existing GENETIC and GENETIC0
configurations start using OHMRAKEL42 automatically. The algorithm selector and the
two algorithm-specific sections are removed from newly written configuration.

<!-- pyml disable line-length -->
| Previous configuration | Current configuration |
| --- | --- |
| optimization.genetic.interval_sec | optimization.interval_sec |
| optimization.genetic.horizon_hours | optimization.horizon_hours |
| optimization.genetic0.horizon_hours | Not used, see below |
| optimization.genetic.tail_horizon_hours | optimization.tail_horizon_hours |
| optimization.genetic.terminal_value_mode and terminal_value_* | Same keys directly under optimization |
| optimization.genetic.measurement_max_age_seconds | optimization.measurement_max_age_seconds |
| optimization.genetic.penalties or optimization.genetic0.penalties | optimization.penalties |
| individuals, generations, seed, workers, pin_workers, fitness_cache_max_entries | No effect, see below. Use optimization.search for effort and the time budget. |
<!-- pyml enable line-length -->

When both old sections are present, EOS uses the section selected by the old
algorithm. Any explicitly configured new key takes priority.
For new integrations, use the current keys. The former GENETIC planning fields and
GENETIC0 penalties with a direct equivalent support both GET and PUT at their old paths.
For example,
`GET /v1/config/optimization/genetic/interval_sec` reads `optimization.interval_sec`.
Former per-device hardware fields accepted by PUT can also be read at their individual paths.
The full configuration and newly saved files use the current keys.

The old algorithm and the search settings (individuals, generations and seed of both sections, and
workers, pin_workers and fitness_cache_max_entries of genetic) have no effect. Configuration
files, environment variables and the REST API accept and check them as in 0.4.0rc3, and EOS logs
once per setting that it is ignored. An invalid value is refused, also from a file or the
environment. Reading `/v1/config/optimization/algorithm` returns `OHMRAKEL42`, and
`/v1/config/optimization/algorithms` lists that single choice. A client that sends only an
algorithm keeps the active planner. The defaults for GENETIC0 below apply when migrating an
installation. Reading a former search setting such as `optimization/genetic/seed` returns
HTTP 400.

Reading either former planning section returns its applicable settings. Writing a partial
section changes the supplied planning fields. A legacy hardware field returns its configured
profile adjustment when present, otherwise its value at the reference operating point.

### Systems that used GENETIC0

Configurations migrated from GENETIC0 keep hourly slots. The following differences can change
device schedules.

- GENETIC0 planned up to the end of the forecasts, e.g. 38 hours at 10:00 and 25 hours at
  23:00 with 48 hours from midnight. Without a value of yours, OHMRAKEL42 plans 24 hours, with
  a tail of up to 48 hours and the AUTO terminal value. Shorter forecasts shorten the tail. The
  forecasts still have to cover the 24 hours.
- Example with a battery at 80 % and 25 ct/kWh, and 60 ct/kWh from 10:00 of the next day:

  | Start | GENETIC0 of 0.4.0rc3 after 24 h | OHMRAKEL42 at the start of the 24th hour |
  | --- | --- | --- |
  | 10:00 | 70.9 % | 80 % |
  | 23:00 | 11.8 % | 25.5 % or 70.9 % |

  Here, OHMRAKEL42 uses no energy before 10:00 and keeps more for the time after the 24 hours. At
  23:00, both plans are worth the same: the energy that is left counts as much as its use at
  60 ct/kWh. The earlier plan decides which one is chosen: 70.9 % without an earlier plan, and
  25.5 % after the plan of 10:00.
- genetic0.horizon_hours only limited the charging of the vehicle. It does not become the
  planning horizon, and the migration logs this. Use optimization.horizon_hours instead. A
  horizon that the forecasts do not cover ends the run without a plan.
- GENETIC0 used the battery wear cost as the value of the energy left at the end. OHMRAKEL42
  counts it as a cost of each discharge, not as a terminal value.
- GENETIC0 used a state of charge of up to 24 hours ago, so measurement_max_age_seconds is 86400
  for these systems. The newest valid value counts. GENETIC used 300 seconds: without a value of
  yours, these systems now use the default of 900 seconds.

### Direct marketing

With direct marketing, GENETIC of 0.4.0rc3 could switch off PV charging, e.g. to sell PV at a
high tariff first. OHMRAKEL42 does this only with pv_charge_switchable. If direct marketing is
used, the conversion of an old battery sets it to true; an explicit value stays. This happens
only once. **If you switch direct marketing on or off later, set pv_charge_switchable as well.**
Otherwise PV is not sold first with direct marketing, or the plans can hold back PV charging
without it, which 0.4.0rc3 never did.

Old device lists become maps keyed by device ID. A device stored under another key than its
`device_id`, or a thermal zone under another key than its `zone_id`, moves to the key of its ID,
and the log names it. The configuration paths of the Home
Assistant adapter (`adapter.homeassistant.config_entity_ids`) follow the device IDs.
External configuration paths in automations and scripts do not. Check those paths and the
saved configuration after migration. Battery wear cost is named
`levelized_cost_of_storage_amt_kwh`.

## Requests and reports

- POST /v1/optimize keeps its configured devices, optional SoC and forecast requests,
  and its compatibility fields. Its discharge plan remains binary. Existing genome
  fields are accepted and the returned genome fields are null. The response still
  reports each slot, its duration, and the remaining fraction of the first slot.
  - As in 0.4.0rc3, the POST returns HTTP 503 before publishing or dispatching when there
    is more than one stationary battery, EV or inverter. The intervening version on `main`
    used the first eligible device of each kind and logged the others. Use `POST /v1/energy-management/run`
    to plan all configured devices. The configured compatibility POST supports multiple
    home appliances.
  - Missing or non-finite PV, load, import price or feed-in tariff within the control
    horizon also returns HTTP 503, as in 0.4.0rc3. The intervening version substituted
    energy values and filled price gaps from nearby slots. For either endpoint, provide complete
    forecasts for the control horizon or configure providers with sufficient coverage.
- POST /optimize still accepts hourly forecasts and request-local equipment, including
  the established German field aliases. The response contains midnight-indexed
  controls and results from the requested hour onward. The old genome, ngen, and
  temperature for display have no effect. Unsupported input yields a validation
  problem. The plan is not published, so GET /v1/energy-management/plan does not return it.
  - The first value is the one of the local start hour, and each further hour takes the
    next value, as before. Around a change of the clock, a value can therefore belong to
    another hour. Example for 2026-10-25: 00:00 of the next day has the index 25 with a
    start at 01:00, but 24 with a start at 09:00. Use POST /v1/optimize or
    POST /v1/energy-management/run instead, which plan with time stamps.
  - Without an inverter, the load is bought from the grid. PV and a battery are not used.
  - The run of a home appliance can end after midnight or start on the next day. If no
    run fits the forecasts, the earliest one counts up to their end. GENETIC0 counted
    it up to their end too, but could start it later, when less of it counted. Time
    windows that are shorter than the run are refused. GENETIC0 started such a run outside
    of them.
  Move to POST /v1/energy-management/run
  after configuring your equipment in EOS. The hourly endpoint is deprecated.
- GET /visualization_results.pdf provides a summary of the latest hourly request.
  Its replacement data is in the response from POST /optimize. After moving to
  configuration-based runs, use the replacement endpoints below.
- GET /v1/energy-management/optimization/solution/GENETIC/pdf provides a summary
  of the latest configuration-based OHMRAKEL42 run. Both PDF routes remain
  available during deprecation. Their removal version is pending and will be
  announced before removal.

Use GET /v1/energy-management/plan for device instructions, GET
/v1/energy-management/optimization/solution for aggregate totals and the
result and forecast series, and GET
/v1/energy-management/optimization/solution/OHMRAKEL42 for the native controls
and objective. The corresponding visual plan is available in EOSdash.

The historical solution URLs return stored OHMRAKEL42 results in the format their clients
expect. Reading these endpoints does not start another planning run. Search history and
genome fields that have no OHMRAKEL42 equivalent are null where the response allows them.

- `GET /v1/energy-management/optimization/solution/GENETIC` returns the published
  configuration-based run in 15- or 60-minute slots relative to its start.
  This endpoint and `POST /v1/optimize` share the configured response format.
  Its forecast arrays start at local midnight. If a forecast is missing for a slot
  before planning began, the numeric array contains zero and `missing_forecast_slots`
  lists the affected midnight-based index for that series. Those past slots have no
  effect on the plan. A zero outside the listed indices is the reported forecast value.
- With an adapter that supports a PV charge limit and a configured export limit, `dc_charge`
  contains values between 0 and 1: the limit as a share of the rated charge power. Otherwise it
  is 0 or 1. GENETIC0 cannot express a limit that changes within an hour and then returns an error.
- With a configured import limit and an adapter that supports battery peak shaving,
  the GENETIC and GENETIC0 responses also include `peak_shaving_threshold_w` in watts.
  The binary discharge array describes normal discharge. To implement peak shaving,
  read the threshold from the response JSON or from the battery instructions in
  `GET /v1/energy-management/plan`. The typed clients from 0.4.0rc3 and the intervening
  `main` ignore this additional field. The current Home Assistant and Node-RED adapters
  pass it to the battery. For a battery with a reserve (`reserve_soc_percentage`), only the
  instructions carry the threshold of the reserve, per time step inside the reserve windows;
  the response JSON has the import limit alone, and its discharge array allows discharging at
  the reserve as before.
- `.../GENETIC0` returns the newer of a successful hourly `POST /optimize` result and a
  published configuration-based run. Its controls start at local midnight and its results at
  the run's start hour. Quarter-hour slots can be combined when their controls agree within
  each hour. Energy and costs are summed, SoC uses the start of the hour, and import prices
  are weighted by imported energy.
- An endpoint returns HTTP 404 until a result of the relevant kind exists. An hourly
  `POST /optimize` alone makes its result available at `.../GENETIC0`; it does not publish
  a configuration-based result or an energy management plan.
- A plan that cannot fit the requested format returns HTTP 409. Examples include multiple
  stationary batteries, vehicles or inverters, staged discharge ceilings, and a zero power
  limit that the historical model cannot express. GENETIC0 also cannot express conflicting
  commands within an hour or battery export to the grid. Use `.../OHMRAKEL42` for the
  native configuration-based result.

## First slot

A run that starts within a slot plans only the rest of it. At 10:51 with hourly slots and a load
of 800 Wh per hour, the first slot has 120 Wh; 0.4.0rc3 counted 800 Wh. Clients that calculate a
power from the energy of the first slot must use its remaining duration.

A new appliance cycle can start immediately if its complete load profile fits in the time
remaining in this slot and the configured constraints allow it. Otherwise the planner considers
later slot boundaries. A cycle already in progress keeps its reported start. For every planned
cycle the instruction plan uses its physical duration, including an `OFF` between slot
boundaries when the profile ends there. Each solution row reports the total energy in that slot.

## Operation modes

Check your automations and flows. Do not only replace the name of a mode: some modes mean
something else. The table compares the batteries of GENETIC in 0.4.0rc3 with OHMRAKEL42.

<!-- pyml disable line-length -->
| 0.4.0rc3 | Allowed in 0.4.0rc3 | OHMRAKEL42 | Same meaning? |
| --- | --- | --- | --- |
| IDLE | nothing | IDLE, only with pv_charge_switchable | yes |
| NON_EXPORT | only PV charging | NON_EXPORT | yes, the factor is always 1 |
| SELF_CONSUMPTION | PV charging and discharging for the load | SELF_CONSUMPTION | yes, **but the factor is now the limit of the discharge power**. It is 1 without adapter_supports_discharge_limit. It was the factor of the PV charging |
| PEAK_SHAVING | only discharging for the load, **no** PV charging | none | **no**. SELF_CONSUMPTION also allows PV charging |
| FORCED_CHARGE | grid and PV charging | FORCED_CHARGE | yes, the factor is the one of the grid charging |
| GRID_SUPPORT_IMPORT | only grid charging, **no** PV charging | none | **no**. FORCED_CHARGE also allows PV charging |
| GRID_SUPPORT_EXPORT | discharging to the grid | GRID_SUPPORT_EXPORT | yes, the factor is the export level |
<!-- pyml enable line-length -->

PEAK_SHAVING and GRID_SUPPORT_IMPORT are no longer used for batteries. Keep
GRID_SUPPORT_IMPORT for vehicles: it still means charging with its factor, and IDLE means no
charging. Home appliances still use RUN and OFF. GENETIC0 used the same names for batteries, but
not GRID_SUPPORT_EXPORT. With peak shaving (adapter_supports_peak_shaving), the mode stays and
the instruction has peak_shaving_threshold_w in addition. The exception is a battery with a
reserve: inside its reserve windows the instruction is NON_EXPORT (IDLE without PV charging)
instead of SELF_CONSUMPTION where the reserve limits the planned discharge, see
[Automatic Optimization](optimauto.md).

## Platforms

OHMRAKEL42 needs numba, llvmlite and scikit-learn. The locked versions have ready packages for
Linux with glibc on x86-64 and arm64, for Macs with Apple silicon and macOS 12 or later and for
Windows on x86-64. GitHub CI runs the server tests and Docker build on Linux x86-64. The optimizer
has also been tested on Linux arm64. Some packages are missing for 32-bit ARM (e.g. armv7), Linux
with musl (e.g. Alpine), Macs with an Intel processor and Windows on Arm. EOS is not verified
there and may need its own build of the packages.

## Discharge control

By default every stationary battery plans either no discharge or full discharge
permission. An adapter that accepts a power ceiling can set
`devices.batteries.<id>.adapter_supports_discharge_limit` to true for the battery.
The selected ceiling then reaches Node-RED as the battery's op_factor and
Home Assistant as the instruction's operation_mode_factor in SELF_CONSUMPTION.
A factor of 0.4 caps discharge at 40% of rated power. Actual discharge also depends
on demand, the battery and inverter limits, and state of charge. Configure the
downstream flow or automation to apply the ceiling before enabling this setting.

For single-battery and single-EV systems the old genetic_* solution columns are
still available, including the binary discharge flag. The column
genetic_battery_grid_export_allowed_factor holds the planned export level (0 for
no export). Use device-qualified
instruction fields for systems with several batteries or several EVs. The native
plan distinguishes grid charging with PV charging enabled as FORCED_CHARGE and
battery export as GRID_SUPPORT_EXPORT with PV charging disabled.
