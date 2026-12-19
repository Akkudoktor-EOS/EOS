## Optional thermal settings; live control remains reserved

Runtime measurements, presence state, manual overrides and actuator targets
are intentionally not persisted in this configuration model.

<!-- pyml disable line-length -->
:::{table} thermal
:widths: 10 20 10 5 5 30
:align: left

| Name | Environment Variable | Type | Read-Only | Default | Description |
| ---- | -------------------- | ---- | --------- | ------- | ----------- |
| absence_delay_seconds | `EOS_THERMAL__ABSENCE_DELAY_SECONDS` | `int` | `rw` | `1800` | Required continuous valid absence before an absence policy. |
| electric_power_block_seconds | `EOS_THERMAL__ELECTRIC_POWER_BLOCK_SECONDS` | `int | None` | `rw` | `1800` | Optional hard constant-electric-power blocks; null lets electricity follow the physical heat-pump map each slot. Not an actuator dwell time. |
| measurement_max_age_seconds | `EOS_THERMAL__MEASUREMENT_MAX_AGE_SECONDS` | `int` | `rw` | `180` | Maximum age of room measurements in seconds. |
| mode | `EOS_THERMAL__MODE` | `Literal['off', 'shadow', 'control']` | `rw` | `off` | Off preserves normal planning; shadow permits only the separate thermal API. Live control is not implemented. |
| pattern_polish_seconds | `EOS_THERMAL__PATTERN_POLISH_SECONDS` | `float` | `rw` | `0.0` | Seconds of the joint stage spent on exact local improvement of the heat-source on/off pattern (short pauses/bursts); 0 disables it (previous behaviour). |
| plan_ttl_seconds | `EOS_THERMAL__PLAN_TTL_SECONDS` | `int` | `rw` | `1800` | Configured future plan lease in seconds. |
| planning_time_limit_seconds | `EOS_THERMAL__PLANNING_TIME_LIMIT_SECONDS` | `float` | `rw` | `60.0` | Cooperative total optimization budget, including all thermal planning stages; not a hard process timeout or the native-data resolver duration. |
| presence_max_age_seconds | `EOS_THERMAL__PRESENCE_MAX_AGE_SECONDS` | `int` | `rw` | `90` | Maximum age of valid presence data in seconds. |
| solver_process_grace_seconds | `EOS_THERMAL__SOLVER_PROCESS_GRACE_SECONDS` | `float` | `rw` | `5.0` | Startup/transport allowance beyond the cooperative planning budget; then kill worker. |
| solver_process_memory_limit_mb | `EOS_THERMAL__SOLVER_PROCESS_MEMORY_LIMIT_MB` | `int` | `rw` | `1024` | Isolated solver memory limit; Linux address-space cap plus sampled process-tree RSS. |
| tracking | `EOS_THERMAL__TRACKING` | `ThermalTrackingSettings` | `rw` | `required` | Separate disabled-by-default room-target pilot; never executes the full plan. |
| zones | `EOS_THERMAL__ZONES` | `dict[str, akkudoktoreos.thermal.thermalsettings.ThermalZoneSettings]` | `rw` | `required` | None |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "thermal": {
           "mode": "off",
           "zones": {},
           "tracking": {
               "enabled": false,
               "operation": "pilot",
               "zone_id": null,
               "minimum_temperature_c": 18,
               "occupied_tolerance_c": 0.3,
               "max_increase_c": 0.5,
               "maximum_preheat_temperature_c": 30.0,
               "max_decrease_c": 0.5,
               "cold_guard_below_manual_c": 0.25,
               "measured_room_ceiling_above_manual_c": 0.5,
               "lease_seconds": 150,
               "operator_max_age_seconds": 90,
               "room_max_age_seconds": 180,
               "presence_max_age_seconds": 90,
               "source_max_age_seconds": 1800,
               "absence_delay_seconds": 1800
           },
           "planning_time_limit_seconds": 60.0,
           "electric_power_block_seconds": 1800,
           "solver_process_memory_limit_mb": 1024,
           "solver_process_grace_seconds": 5.0,
           "pattern_polish_seconds": 0.0,
           "plan_ttl_seconds": 1800,
           "absence_delay_seconds": 1800,
           "measurement_max_age_seconds": 180,
           "presence_max_age_seconds": 90
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.thermal.thermalsettings.ThermalDistributionMeasurementBindings begin -->

### Explicit temperature channels for physical distribution-state meanings

A water-loop state is not automatically a supply or return thermometer.
Bind a sensor only when its meaning matches the calibrated model node.

<!-- pyml disable line-length -->
:::{table} thermal::zones::{key}::distribution_measurements
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| air_temperature_measurement_key | `str | None` | `rw` | `None` | None |
| buffer_temperature_measurement_key | `str | None` | `rw` | `None` | None |
| emitter_temperature_measurement_key | `str | None` | `rw` | `None` | None |
| water_temperature_measurement_key | `str | None` | `rw` | `None` | None |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "thermal": {
           "zones": {
               "{key}": {
                   "distribution_measurements": {
                       "air_temperature_measurement_key": null,
                       "water_temperature_measurement_key": null,
                       "emitter_temperature_measurement_key": null,
                       "buffer_temperature_measurement_key": null
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.thermal.thermalsettings.ThermalDistributionMeasurementBindings end -->

<!-- config-table akkudoktoreos.thermal.thermalsettings.ThermalZoneSettings begin -->

### Describe a staged room zone and its measurement bindings

Enabling a zone requires an explicit comfort band, room measurement key and
model reference. It does not enable thermal planning or send a command.

<!-- pyml disable line-length -->
:::{table} thermal::zones::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| absence_minimum_temperature_c | `Optional[Annotated[float, FieldInfo(annotation=NoneType, required=True, metadata=[Strict(strict=True), AllowInfNan(allow_inf_nan=False)])]]` | `rw` | `None` | Optional: lowest room temperature while a REPORTED absence (presence.absences or the plan request) runs; always respected. Null uses unoccupied_comfort when configured, else 14 degrees. Does not change learned reductions. |
| allow_warm_coasting | `bool` | `rw` | `False` | Explicitly permit occupied-range warmth during absence, retaining the absence minimum and target. False keeps the configured absence upper bound hard. |
| comfort | `akkudoktoreos.thermal.thermalmodels.ThermalComfortBand | None` | `rw` | `None` | Explicit default room comfort band; no temperature is invented. |
| distribution | `Optional[Annotated[akkudoktoreos.thermal.thermaldistribution.DirectDistributionSettings | akkudoktoreos.thermal.thermaldistribution.AirDistributionSettings | akkudoktoreos.thermal.thermaldistribution.WaterDistributionSettings, FieldInfo(annotation=NoneType, required=True, discriminator='kind')]]` | `rw` | `None` | None |
| distribution_measurements | `ThermalDistributionMeasurementBindings` | `rw` | `required` | None |
| distribution_observer | `akkudoktoreos.thermal.thermalsettings.ThermalDistributionObserverSettings | None` | `rw` | `None` | None |
| enabled | `bool` | `rw` | `False` | Whether this staged zone is complete for use. |
| minimum_state_history_hours | `int` | `rw` | `12` | None |
| model_parameters | `akkudoktoreos.thermal.thermalmodels.ThermalBuildingRC2Parameters | akkudoktoreos.thermal.thermalmodels.ThermalRC2Parameters | None` | `rw` | `None` | Optional calibrated model; otherwise estimate from native history. |
| model_reference | `str | None` | `rw` | `None` | Opaque thermal model identifier; never imported or loaded here. |
| outdoor_temperature_measurement_key | `str | None` | `rw` | `None` | None |
| presence_area_id | `str | None` | `rw` | `None` | Optional area in the native learned presence provider. |
| presence_measurement_key | `str | None` | `rw` | `None` | Optional presence measurement key; missing data is not absence. |
| recovery_max_heating_rate_kelvin_per_hour | `Optional[Annotated[float, FieldInfo(annotation=NoneType, required=True, metadata=[Strict(strict=True), AllowInfNan(allow_inf_nan=False)])]]` | `rw` | `None` | Optional: when the room starts below the comfort minimum, the initial recovery aims at a rise of at most this many kelvin per hour (raised automatically if the minimum could not be reached in time). Null keeps the immediate-target recovery at full available power. |
| room_temperature_measurement_key | `str | None` | `rw` | `None` | Room temperature measurement key, in degrees Celsius. |
| state_history_hours | `int` | `rw` | `48` | None |
| state_room_observation_window_seconds | `int | None` | `rw` | `None` | Optional: use the mean of the measured room values over this window before the newest measurement as the room start value, instead of the single newest raw value (for sensors that report in coarse steps or bursts). Null keeps the raw value. Not available with an air/water distribution state model. |
| target_max_age_seconds | `int` | `rw` | `14400` | Maximum age of the room target measurement [s]. |
| target_measurement_key | `str | None` | `rw` | `None` | Optional measurement channel with the room target [degC] the user set at the controller. While a fresh value (not older than target_max_age_seconds, between the absence minimum and 24 degC) exists, the occupied comfort band moves with it: target = value, minimum shifted by the same difference, maximum at least the target. Without a fresh value the configured comfort band applies unchanged. |
| unoccupied_comfort | `akkudoktoreos.thermal.thermalmodels.ThermalComfortBand | None` | `rw` | `None` | Optional absence bounds; timing comes from runtime presence. |
| zone_id | `str` | `rw` | `required` | Stable ID matching the zones map key. |
:::
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.thermal.thermalsettings.ThermalZoneSettings end -->
