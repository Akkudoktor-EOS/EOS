## Configuration for all controllable devices in the simulation

Every device collection is a ``dict[str, <Settings>]`` keyed by
``device_id``.  This makes config paths stable regardless of
declaration order and lets each device settings class build its own
config path from ``self.device_id`` without needing an external index.

<!-- pyml disable line-length -->
:::{table} devices
:widths: 10 20 10 5 5 30
:align: left

| Name | Environment Variable | Type | Read-Only | Default | Description |
| ---- | -------------------- | ---- | --------- | ------- | ----------- |
| batteries | `EOS_DEVICES__BATTERIES` | `Optional[dict[str, akkudoktoreos.devices.settings.batterysettings.BatteriesCommonSettings]]` | `rw` | `None` | Stationary battery storage devices, keyed by device_id. |
| electric_vehicles | `EOS_DEVICES__ELECTRIC_VEHICLES` | `Optional[dict[str, akkudoktoreos.devices.settings.batterysettings.BatteriesCommonSettings]]` | `rw` | `None` | Electric vehicle battery packs, keyed by device_id. |
| grid_connection | `EOS_DEVICES__GRID_CONNECTION` | `GridConnectionSettings` | `rw` | `required` | Limits of the grid connection point of the installation. |
| heat_sources | `EOS_DEVICES__HEAT_SOURCES` | `dict[str, akkudoktoreos.devices.settings.heatsourcesettings.HeatSourceSettings]` | `rw` | `required` | Heat sources keyed by device_id. The device by device optimizer plans each enabled heat source with a thermal zone as a device; nothing is actuated. |
| home_appliances | `EOS_DEVICES__HOME_APPLIANCES` | `dict[str, akkudoktoreos.devices.settings.homeappliancesettings.HomeApplianceCommonSettings]` | `rw` | `required` | Shiftable home appliance devices, keyed by device_id. |
| inverters | `EOS_DEVICES__INVERTERS` | `Optional[dict[str, akkudoktoreos.devices.settings.invertersettings.InverterCommonSettings]]` | `rw` | `None` | Inverter devices, keyed by device_id. |
| max_batteries | `EOS_DEVICES__MAX_BATTERIES` | `Optional[int]` | `rw` | `None` | Maximum number of batteries allowed. |
| max_electric_vehicles | `EOS_DEVICES__MAX_ELECTRIC_VEHICLES` | `Optional[int]` | `rw` | `None` | Maximum number of EVs allowed. |
| max_home_appliances | `EOS_DEVICES__MAX_HOME_APPLIANCES` | `Optional[int]` | `rw` | `None` | Maximum number of home appliances allowed. |
| max_inverters | `EOS_DEVICES__MAX_INVERTERS` | `Optional[int]` | `rw` | `None` | Maximum number of inverters allowed. |
| measurement_keys | | `list[str]` | `ro` | `N/A` | All measurement keys across all configured devices. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "bat0": {
                   "device_id": "bat0",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-lfp",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 8000,
                       "max_charge_power_w": null,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.0,
                   "min_charge_power_w": 50,
                   "charge_rates": [
                       0.0,
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 0,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null
               }
           },
           "max_batteries": 1,
           "electric_vehicles": {
               "ev0": {
                   "device_id": "ev0",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-ev",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 60000,
                       "max_charge_power_w": null,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.0,
                   "min_charge_power_w": 50,
                   "charge_rates": [
                       0.0,
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 0,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null
               }
           },
           "max_electric_vehicles": 1,
           "inverters": {},
           "max_inverters": 1,
           "home_appliances": {
               "dishwasher": {
                   "device_id": "dishwasher",
                   "consumption_wh": 1500,
                   "duration_h": 2,
                   "num_cycles": 1,
                   "cycle_time_windows": null,
                   "min_cycle_gap_h": 0,
                   "cycles_completed_measurement_key": null,
                   "run_started_measurement_key": null,
                   "load_profile_power_w": null,
                   "load_profile_interval_seconds": null,
                   "schedule_mode": "ONCE",
                   "time_windows": null,
                   "earliest_start_datetime": null,
                   "deadline_datetime": null,
                   "deadline_policy": "BEST_EFFORT"
               }
           },
           "max_home_appliances": 3,
           "heat_sources": {},
           "grid_connection": {
               "import_limit_w": 11000.0,
               "export_limit_w": 7000.0,
               "import_limit_penalty_eur_per_kwh": 10.0
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "bat0": {
                   "device_id": "bat0",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-lfp",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 8000,
                       "max_charge_power_w": null,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.0,
                   "min_charge_power_w": 50,
                   "charge_rates": [
                       0.0,
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 0,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null,
                   "effective_nominal_capacity_wh": 8000,
                   "effective_max_charge_power_w": 5000.0,
                   "effective_max_discharge_power_w": 4000.0,
                   "effective_charging_efficiency": 0.955,
                   "effective_discharging_efficiency": 0.96,
                   "effective_min_soc_percentage": 0,
                   "effective_max_soc_percentage": 100,
                   "effective_full_charge_interval_days": null,
                   "effective_full_charge_detect_percentage": 99,
                   "measurement_key_soc_factor": "bat0-soc-factor",
                   "measurement_key_temperature_degc": "bat0-temperature-degc",
                   "measurement_key_charge_power_w": "bat0-charge-power-w",
                   "measurement_key_discharge_power_w": "bat0-discharge-power-w",
                   "measurement_key_power_l1_w": "bat0-power-l1-w",
                   "measurement_key_power_l2_w": "bat0-power-l2-w",
                   "measurement_key_power_l3_w": "bat0-power-l3-w",
                   "measurement_key_power_3_phase_sym_w": "bat0-power-3-phase-sym-w",
                   "measurement_key_full_charge_completed": "bat0-full-charge-completed",
                   "measurement_keys": [
                       "bat0-soc-factor",
                       "bat0-temperature-degc",
                       "bat0-charge-power-w",
                       "bat0-discharge-power-w",
                       "bat0-power-l1-w",
                       "bat0-power-l2-w",
                       "bat0-power-l3-w",
                       "bat0-power-3-phase-sym-w"
                   ]
               }
           },
           "max_batteries": 1,
           "electric_vehicles": {
               "ev0": {
                   "device_id": "ev0",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-ev",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 60000,
                       "max_charge_power_w": null,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.0,
                   "min_charge_power_w": 50,
                   "charge_rates": [
                       0.0,
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 0,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null,
                   "effective_nominal_capacity_wh": 60000,
                   "effective_max_charge_power_w": 5000.0,
                   "effective_max_discharge_power_w": 0.0,
                   "effective_charging_efficiency": 0.9092608695652173,
                   "effective_discharging_efficiency": 1.0,
                   "effective_min_soc_percentage": 0,
                   "effective_max_soc_percentage": 100,
                   "effective_full_charge_interval_days": null,
                   "effective_full_charge_detect_percentage": 99,
                   "measurement_key_soc_factor": "ev0-soc-factor",
                   "measurement_key_temperature_degc": "ev0-temperature-degc",
                   "measurement_key_charge_power_w": "ev0-charge-power-w",
                   "measurement_key_discharge_power_w": "ev0-discharge-power-w",
                   "measurement_key_power_l1_w": "ev0-power-l1-w",
                   "measurement_key_power_l2_w": "ev0-power-l2-w",
                   "measurement_key_power_l3_w": "ev0-power-l3-w",
                   "measurement_key_power_3_phase_sym_w": "ev0-power-3-phase-sym-w",
                   "measurement_key_full_charge_completed": "ev0-full-charge-completed",
                   "measurement_keys": [
                       "ev0-soc-factor",
                       "ev0-temperature-degc",
                       "ev0-charge-power-w",
                       "ev0-discharge-power-w",
                       "ev0-power-l1-w",
                       "ev0-power-l2-w",
                       "ev0-power-l3-w",
                       "ev0-power-3-phase-sym-w"
                   ]
               }
           },
           "max_electric_vehicles": 1,
           "inverters": {},
           "max_inverters": 1,
           "home_appliances": {
               "dishwasher": {
                   "device_id": "dishwasher",
                   "consumption_wh": 1500,
                   "duration_h": 2,
                   "num_cycles": 1,
                   "cycle_time_windows": null,
                   "min_cycle_gap_h": 0,
                   "cycles_completed_measurement_key": null,
                   "run_started_measurement_key": null,
                   "load_profile_power_w": null,
                   "load_profile_interval_seconds": null,
                   "schedule_mode": "ONCE",
                   "time_windows": null,
                   "earliest_start_datetime": null,
                   "deadline_datetime": null,
                   "deadline_policy": "BEST_EFFORT",
                   "effective_num_cycles": 1,
                   "measurement_keys": [
                       "dishwasher.cycles_completed",
                       "dishwasher.run_started_at"
                   ]
               }
           },
           "max_home_appliances": 3,
           "heat_sources": {},
           "grid_connection": {
               "import_limit_w": 11000.0,
               "export_limit_w": 7000.0,
               "import_limit_penalty_eur_per_kwh": 10.0
           },
           "measurement_keys": [
               "bat0-soc-factor",
               "bat0-temperature-degc",
               "bat0-charge-power-w",
               "bat0-discharge-power-w",
               "bat0-power-l1-w",
               "bat0-power-l2-w",
               "bat0-power-l3-w",
               "bat0-power-3-phase-sym-w",
               "ev0-soc-factor",
               "ev0-temperature-degc",
               "ev0-charge-power-w",
               "ev0-discharge-power-w",
               "ev0-power-l1-w",
               "ev0-power-l2-w",
               "ev0-power-l3-w",
               "ev0-power-3-phase-sym-w",
               "dishwasher.cycles_completed",
               "dishwasher.run_started_at"
           ]
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.invertersettings.InverterProfileAdjustment begin -->

### How an inverter unit differs from its inverter profile

None keeps the profile value.

<!-- pyml disable line-length -->
:::{table} devices::inverters::{key}::profile_adjustment
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| ac_charge_limits_total_charge | `Optional[bool]` | `rw` | `None` | Whether the AC charge power limit also limits PV charging. None uses the profile. |
| ac_to_dc_efficiency | `Optional[float]` | `rw` | `None` | AC to DC efficiency at the configured maximum power when the profile scales efficiency curves, otherwise constant. 0 disables AC charging. None uses the profile. |
| dc_to_ac_efficiency | `Optional[float]` | `rw` | `None` | DC to AC efficiency at the configured maximum power when the profile scales efficiency curves, otherwise constant. None uses the profile. |
| dc_to_ac_efficiency_curve | `Optional[list[tuple[float, float]]]` | `rw` | `None` | DC to AC efficiency over the load fraction of the nominal power. Replaces 'dc_to_ac_efficiency' and the curve of the profile. None uses these. |
| max_ac_charge_power_w | `Optional[float]` | `rw` | `None` | AC charge power limit of the installation [W]. Can only lower the limit of the inverter profile. 0 disables AC charging. The effective value is available as 'effective_max_ac_charge_power_w'. |
| max_power_w | `Optional[float]` | `rw` | `None` | Maximum AC power of the installation [W], e.g. a configured output limit. Can only lower the (derated) nominal power. The effective value is available as 'effective_max_power_w'. |
| nominal_power_w | `Optional[float]` | `rw` | `None` | Nominal AC power of the installed inverter [W]. Replaces the nominal power of the inverter profile. Required if the profile is generic and provides no nominal power. The effective value is available as 'effective_nominal_power_w'. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "inverters": {
               "{key}": {
                   "profile_adjustment": {
                       "nominal_power_w": null,
                       "max_power_w": null,
                       "max_ac_charge_power_w": null,
                       "ac_to_dc_efficiency": null,
                       "dc_to_ac_efficiency": null,
                       "dc_to_ac_efficiency_curve": null,
                       "ac_charge_limits_total_charge": null
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.invertersettings.InverterProfileAdjustment end -->

<!-- config-table akkudoktoreos.devices.settings.invertersettings.InverterCommonSettings begin -->

### Inverter device settings

An inverter bridges a DC bus (PV / battery) and an AC bus (grid /
household). It must therefore have at least one DC port and one AC
port.

<!-- pyml disable line-length -->
:::{table} devices::inverters::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| battery_id | `Optional[str]` | `rw` | `None` | Device ID of the battery. |
| dc_to_ac_efficiency_reference_load_fraction | `float` | `rw` | `0.06` | Load fraction of the effective maximum power (0–1) at which the DC→AC efficiency curve is evaluated to value stored battery energy without a specific conversion (remaining energy at the end of the horizon, AC charge break-even). Should represent the typical load served by the battery, e.g. the night-time base load. Default 0.06. |
| device_id | `str` | `rw` | `required` | ID of device |
| effective_ac_to_dc_efficiency | `Optional[float]` | `ro` | `N/A` | AC→DC efficiency at the AC charge power limit. |
| effective_dc_to_ac_efficiency | `Optional[float]` | `ro` | `N/A` | DC→AC efficiency at the reference load fraction. |
| effective_max_ac_charge_power_w | `Optional[float]` | `ro` | `N/A` | AC charge power limit [W] at the reference temperature; 0 disables AC charging. |
| effective_max_power_w | `Optional[float]` | `ro` | `N/A` | Maximum AC power [W] at the reference temperature, derated and capped. |
| effective_nominal_power_w | `Optional[float]` | `ro` | `N/A` | Effective nominal AC power [W]: profile adjustment, else profile. |
| inverter_profile | `str` | `rw` | `generic-hybrid` | Name of the inverter profile (without '.json') providing the nominal power, efficiency curves, AC charge power limit and power derating. Differences of this unit go into 'profile_adjustment'. |
| measurement_key_temperature_degc | `str` | `ro` | `N/A` | Measurement key for the ambient temperature of the inverter [degC]. |
| measurement_keys | `list[str]` | `ro` | `N/A` | Measurement keys for this inverter: the ambient temperature. |
| profile_adjustment | `InverterProfileAdjustment` | `rw` | `required` | How this inverter unit differs from its inverter profile: nominal power and installation limits. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "inverters": {
               "{key}": {
                   "device_id": "battery1",
                   "inverter_profile": "generic-hybrid",
                   "profile_adjustment": {
                       "nominal_power_w": 10000.0,
                       "max_power_w": null,
                       "max_ac_charge_power_w": null,
                       "ac_to_dc_efficiency": null,
                       "dc_to_ac_efficiency": null,
                       "dc_to_ac_efficiency_curve": null,
                       "ac_charge_limits_total_charge": null
                   },
                   "dc_to_ac_efficiency_reference_load_fraction": 0.06,
                   "battery_id": null
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "inverters": {
               "{key}": {
                   "device_id": "battery1",
                   "inverter_profile": "generic-hybrid",
                   "profile_adjustment": {
                       "nominal_power_w": 10000.0,
                       "max_power_w": null,
                       "max_ac_charge_power_w": null,
                       "ac_to_dc_efficiency": null,
                       "dc_to_ac_efficiency": null,
                       "dc_to_ac_efficiency_curve": null,
                       "ac_charge_limits_total_charge": null
                   },
                   "dc_to_ac_efficiency_reference_load_fraction": 0.06,
                   "battery_id": null,
                   "effective_nominal_power_w": 10000.0,
                   "effective_max_power_w": 10000.0,
                   "effective_max_ac_charge_power_w": 10000.0,
                   "effective_dc_to_ac_efficiency": 0.89,
                   "effective_ac_to_dc_efficiency": 0.96,
                   "measurement_key_temperature_degc": "battery1-temperature-degc",
                   "measurement_keys": [
                       "battery1-temperature-degc"
                   ]
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.invertersettings.InverterCommonSettings end -->

<!-- config-table akkudoktoreos.config.configabc.TimeWindow begin -->

### Model defining a daily or date time window with optional localization support

Represents a time interval starting at `start_time` and lasting for `duration`.
Can restrict applicability to a specific day of the week or a specific calendar date.
Supports day names in multiple languages via locale-aware parsing.

<!-- pyml disable line-length -->
:::{table} devices::home_appliances::{key}::time_windows::windows::list
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| date | `Optional[pydantic_extra_types.pendulum_dt.Date]` | `rw` | `None` | Optional specific calendar date on which the time window must start. For overnight windows, this restriction applies to the start date, not the date of each datetime tested by contains(). |
| day_of_week | `Union[int, str, NoneType]` | `rw` | `None` | Optional day of the week on which the time window must start. Can be specified as integer (0=Monday to 6=Sunday) or localized weekday name. For overnight windows, the restriction applies to the start date. |
| duration | `Duration` | `rw` | `0 microseconds` | Duration of the time window starting from `start_time`. |
| end_time | `Optional[akkudoktoreos.utils.datetimeutil.Time]` | `rw` | `None` | Optional exclusive end time of the window. The effective end is the later of end_time and start_time + duration. End time follows local wall-clock time across daylight saving time changes. If None (the default), the window ends at start_time + duration. |
| locale | `Optional[str]` | `rw` | `None` | Locale used to parse weekday names in `day_of_week` when given as string. If not set, Pendulum's default locale is used. Examples: 'en', 'de', 'fr', etc. |
| month | `Optional[int]` | `rw` | `None` | Optional calendar month restriction (1=January to 12=December). The window's start date must fall in this month, including for overnight windows that extend into the following month. |
| start_time | `Time` | `rw` | `required` | Naive start time of the time window (time of day, no timezone). Interpreted in the timezone of the datetime passed to contains() or earliest_start_time(). |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "home_appliances": {
               "{key}": {
                   "time_windows": {
                       "windows": [
                           {
                               "start_time": "00:00:00.000000",
                               "duration": "2 hours",
                               "end_time": null,
                               "day_of_week": null,
                               "date": null,
                               "month": null,
                               "locale": null
                           }
                       ]
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.config.configabc.TimeWindow end -->

<!-- config-table akkudoktoreos.config.configabc.TimeWindowSequence begin -->

### Model representing a sequence of time windows with collective operations

Manages multiple TimeWindow objects and provides methods to work with them
as a cohesive unit for scheduling and availability checking.

<!-- pyml disable line-length -->
:::{table} devices::home_appliances::{key}::time_windows
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| windows | `list[akkudoktoreos.config.configabc.TimeWindow]` | `rw` | `required` | List of TimeWindow objects that make up this sequence. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "home_appliances": {
               "{key}": {
                   "time_windows": {
                       "windows": []
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.config.configabc.TimeWindowSequence end -->

<!-- config-table akkudoktoreos.config.configabc.CycleTimeWindowSequence begin -->

### Sequence of time windows associated to cycles

This model specializes ``ValueTimeWindowSequence`` so that the ``value``
field of each ``ValueTimeWindow`` encodes the **cycle index** (0-based
integer) the window belongs to.

<!-- pyml disable line-length -->
:::{table} devices::home_appliances::{key}::cycle_time_windows
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| windows | `list[akkudoktoreos.config.configabc.ValueTimeWindow]` | `rw` | `required` | Ordered list of value time windows. Each window defines a time interval and an associated value. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "home_appliances": {
               "{key}": {
                   "cycle_time_windows": {
                       "windows": []
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.config.configabc.CycleTimeWindowSequence end -->

<!-- config-table akkudoktoreos.devices.settings.homeappliancesettings.HomeApplianceCommonSettings begin -->

### Controllable home appliance device settings

Represents a shiftable load whose start time — and optionally the
start times for multiple sequential runs — can be deferred by the
optimiser within per-cycle allowed time windows.

<!-- pyml disable line-length -->
:::{table} devices::home_appliances::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| consumption_wh | `Optional[int]` | `rw` | `3000` | Energy consumption per run cycle [Wh]. |
| cycle_time_windows | `Optional[akkudoktoreos.config.configabc.CycleTimeWindowSequence]` | `rw` | `None` | Per-cycle allowed scheduling time windows. Each window's value field specifies the cycle index (0-based). When null, the appliance may start at any step and num_cycles must be set explicitly. |
| cycles_completed_measurement_key | `Optional[str]` | `rw` | `None` | Measurement store key holding the number of cycles already completed in the current planning day. Read by HomeApplianceDevice.setup_run via context.resolve_measurement. Defaults to '{device_id}.cycles_completed' when null. |
| deadline_datetime | `Optional[pydantic_extra_types.pendulum_dt.DateTime]` | `rw` | `None` | Absolute deadline: the complete run must have *finished* at or before this moment (e.g. end of the day, or 03:00 tonight). A date time without timezone is read as local time of the configured location ('general.timezone'). See 'deadline_policy' for what happens when no start can meet it. |
| deadline_policy | `<enum 'ConsumerDeadlinePolicy'>` | `rw` | `BEST_EFFORT` | What to do when 'deadline_datetime' cannot be met: BEST_EFFORT runs as early as possible instead (warning logged), STRICT keeps the deadline (an appliance that cannot meet it is left out of the plan or planned without a run, with a warning). |
| device_id | `str` | `rw` | `required` | ID of device |
| duration_h | `Optional[int]` | `rw` | `3` | Run duration per cycle [h] (1-24). |
| earliest_start_datetime | `Optional[pydantic_extra_types.pendulum_dt.DateTime]` | `rw` | `None` | Absolute earliest moment the run may start. Starts before it are dropped, in addition to 'time_windows' and the horizon. A date time without timezone is read as local time of the configured location ('general.timezone'). This bound is never relaxed. |
| effective_num_cycles | `int` | `ro` | `N/A` | Number of cycles as seen by the optimizer. Derived from cycle_time_windows.num_cycles() when windows are provided; falls back to the explicit num_cycles field otherwise. |
| load_profile_interval_seconds | `Optional[int]` | `rw` | `None` | Duration of one 'load_profile_power_w' step in seconds. Defaults to the configured optimization interval when a profile is given. |
| load_profile_power_w | `Optional[list[float]]` | `rw` | `None` | Explicit load profile describing a single complete run as a sequence of non-negative power values in watts. Each value covers 'load_profile_interval_seconds'. Mutually exclusive with consumption_wh/duration_h. |
| measurement_keys | `Optional[list[str]]` | `ro` | `N/A` | Measurement keys for the home appliance stati that are measurements. |
| min_cycle_gap_h | `int` | `rw` | `0` | Minimum idle time between the end of one cycle and the start of the next [h]. Applies uniformly between all consecutive cycles. 0 means back-to-back runs are permitted. |
| num_cycles | `int` | `rw` | `1` | Number of times the appliance must run within the horizon. Required when cycle_time_windows is null (unconstrained). Ignored when cycle_time_windows is provided -- the number of distinct cycle indices in the windows defines num_cycles. Defaults to 1. |
| run_started_measurement_key | `Optional[str]` | `rw` | `None` | Measurement store key holding the start of the run in progress as UNIX time in seconds, 0 when no run is in progress. The executor sets it when it switches the appliance on for a planned run and sets 0 when the device reports the run as finished (then it also increments the completed cycles). The OHMRAKEL42 optimizer keeps a run in progress until then. Defaults to '{device_id}.run_started_at' when null. |
| schedule_mode | `<enum 'ConsumerScheduleMode'>` | `rw` | `ONCE` | Scheduling mode: ONCE (a single run within the horizon) or DAILY (one run per local calendar day with a feasible full run). |
| time_windows | `Optional[akkudoktoreos.config.configabc.TimeWindowSequence]` | `rw` | `None` | List of allowed time windows. Defaults to optimization general time window. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "home_appliances": {
               "{key}": {
                   "device_id": "battery1",
                   "consumption_wh": 2000,
                   "duration_h": 2,
                   "num_cycles": 1,
                   "cycle_time_windows": null,
                   "min_cycle_gap_h": 0,
                   "cycles_completed_measurement_key": "dishwasher.cycles_completed",
                   "run_started_measurement_key": "dishwasher.run_started_at",
                   "load_profile_power_w": null,
                   "load_profile_interval_seconds": 900,
                   "schedule_mode": "ONCE",
                   "time_windows": {
                       "windows": [
                           {
                               "start_time": "10:00:00.000000",
                               "duration": "3 hours",
                               "end_time": null,
                               "day_of_week": null,
                               "date": null,
                               "month": null,
                               "locale": null
                           }
                       ]
                   },
                   "earliest_start_datetime": null,
                   "deadline_datetime": null,
                   "deadline_policy": "BEST_EFFORT"
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "home_appliances": {
               "{key}": {
                   "device_id": "battery1",
                   "consumption_wh": 2000,
                   "duration_h": 2,
                   "num_cycles": 1,
                   "cycle_time_windows": null,
                   "min_cycle_gap_h": 0,
                   "cycles_completed_measurement_key": "dishwasher.cycles_completed",
                   "run_started_measurement_key": "dishwasher.run_started_at",
                   "load_profile_power_w": null,
                   "load_profile_interval_seconds": 900,
                   "schedule_mode": "ONCE",
                   "time_windows": {
                       "windows": [
                           {
                               "start_time": "10:00:00.000000",
                               "duration": "3 hours",
                               "end_time": null,
                               "day_of_week": null,
                               "date": null,
                               "month": null,
                               "locale": null
                           }
                       ]
                   },
                   "earliest_start_datetime": null,
                   "deadline_datetime": null,
                   "deadline_policy": "BEST_EFFORT",
                   "effective_num_cycles": 1,
                   "measurement_keys": [
                       "dishwasher.cycles_completed",
                       "dishwasher.run_started_at"
                   ]
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.homeappliancesettings.HomeApplianceCommonSettings end -->

<!-- config-table akkudoktoreos.devices.settings.heatsourcesettings.HeatSourceSettings begin -->

### Describe electrical limits and zone bindings without controlling a heater

Power is electrical input in watts, not delivered heat. No efficiency, COP,
device protocol or learned-model defaults are inferred by this model.

<!-- pyml disable line-length -->
:::{table} devices::heat_sources::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| comfort_penalty_eur_per_kh | `float` | `rw` | `100.0` | Price of one Kelvin hour of room temperature below the comfort minimum or above the comfort maximum [EUR/Kh]. High enough that the band behaves as a hard one. With several sources the highest value applies. |
| device_id | `str` | `rw` | `required` | ID of device |
| electric_power_measurement_key | `str | None` | `rw` | `None` | Optional source electrical power measurement key, in watts. |
| enabled | `bool` | `rw` | `False` | None |
| heat_pump | `akkudoktoreos.devices.settings.heatsourcesettings.HeatPumpConfiguration | None` | `rw` | `None` | None |
| idle_power_tolerance_w | `float` | `rw` | `0` | Explicit negative idle-noise tolerance; raw observations are preserved. |
| kind | `Literal['electric_room', 'heat_pump']` | `rw` | `electric_room` | None |
| max_electric_power_w | `float` | `rw` | `required` | Explicit maximum electrical input power in watts. |
| min_electric_power_w | `float` | `rw` | `0` | Minimum active electrical input power in watts; zero leaves it unspecified. |
| protection_penalty_eur_per_kh | `float` | `rw` | `1000.0` | Additional price of one Kelvin hour below the protection minimum (frost, damp) [EUR/Kh]. With several sources the highest value applies. |
| shortfall_price_first_eur_per_kh | `float` | `rw` | `0.5` | Price of one Kelvin hour of room temperature up to 0.5 K below the comfort minimum [EUR/Kh], weighted with the presence probability of the slot (expected cost). |
| shortfall_price_second_eur_per_kh | `float` | `rw` | `2.0` | Price of one Kelvin hour 0.5 to 1.5 K below the comfort minimum [EUR/Kh], weighted with the presence probability of the slot. Beyond 1.5 K the comfort price applies. |
| thermal_power_idle_electric_threshold_w | `float | None` | `rw` | `None` | None |
| thermal_power_is_estimated | `bool` | `rw` | `False` | None |
| thermal_power_measurement_key | `str | None` | `rw` | `None` | None |
| zone_ids | `list[str]` | `rw` | `required` | Unique thermal zone IDs supplied by this source. |
:::
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.heatsourcesettings.HeatSourceSettings end -->

<!-- config-table akkudoktoreos.devices.settings.gridsettings.GridConnectionSettings begin -->

### Limits of the grid connection point, shared by all devices of the installation

Both limits are electrical power at the connection point. They stand next to the
inverter and battery settings because they are a physical property of the installation
(fuse, network operator limit), not of a tariff or of an algorithm.

<!-- pyml disable line-length -->
:::{table} devices::grid_connection
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| export_limit_w | `Optional[float]` | `rw` | `None` | Maximum power fed into the grid [W], for example a network operator limit. Surplus above it is curtailed and counts as a loss. None means no limit. |
| import_limit_penalty_eur_per_kwh | `float` | `rw` | `10.0` | Price of exceeding the import limit [EUR/kWh]. The default of 10 EUR/kWh lies above the highest price of the European intraday markets (9.99 EUR/kWh), so no price difference can pay for an excess. Penalties such as a missed vehicle target can still outweigh it. |
| import_limit_w | `Optional[float]` | `rw` | `None` | Maximum power drawn from the grid [W], for example a fuse or a peak limit. The optimizer prices every kWh above it with 'import_limit_penalty_eur_per_kwh'. The limit is not hard: a missed vehicle target or another penalty that weighs more per kWh can outweigh this price; raise it to keep the limit. None means no limit. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "grid_connection": {
               "import_limit_w": null,
               "export_limit_w": null,
               "import_limit_penalty_eur_per_kwh": 10.0
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.gridsettings.GridConnectionSettings end -->

<!-- config-table akkudoktoreos.config.configabc.ValueTimeWindow begin -->

### Value applicable during a specific time window

This model extends `TimeWindow` by associating a value with the defined time interval.

<!-- pyml disable line-length -->
:::{table} devices::batteries::{key}::reserve_soc_time_windows::windows::list
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| date | `Optional[pydantic_extra_types.pendulum_dt.Date]` | `rw` | `None` | Optional specific calendar date on which the time window must start. For overnight windows, this restriction applies to the start date, not the date of each datetime tested by contains(). |
| day_of_week | `Union[int, str, NoneType]` | `rw` | `None` | Optional day of the week on which the time window must start. Can be specified as integer (0=Monday to 6=Sunday) or localized weekday name. For overnight windows, the restriction applies to the start date. |
| duration | `Duration` | `rw` | `0 microseconds` | Duration of the time window starting from `start_time`. |
| end_time | `Optional[akkudoktoreos.utils.datetimeutil.Time]` | `rw` | `None` | Optional exclusive end time of the window. The effective end is the later of end_time and start_time + duration. End time follows local wall-clock time across daylight saving time changes. If None (the default), the window ends at start_time + duration. |
| locale | `Optional[str]` | `rw` | `None` | Locale used to parse weekday names in `day_of_week` when given as string. If not set, Pendulum's default locale is used. Examples: 'en', 'de', 'fr', etc. |
| month | `Optional[int]` | `rw` | `None` | Optional calendar month restriction (1=January to 12=December). The window's start date must fall in this month, including for overnight windows that extend into the following month. |
| start_time | `Time` | `rw` | `required` | Naive start time of the time window (time of day, no timezone). Interpreted in the timezone of the datetime passed to contains() or earliest_start_time(). |
| value | `Optional[float]` | `rw` | `None` | Value applicable during this time window. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "reserve_soc_time_windows": {
                       "windows": [
                           {
                               "start_time": "00:00:00.000000",
                               "duration": "2 hours",
                               "end_time": null,
                               "day_of_week": null,
                               "date": null,
                               "month": null,
                               "locale": null,
                               "value": 0.288
                           }
                       ]
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.config.configabc.ValueTimeWindow end -->

<!-- config-table akkudoktoreos.config.configabc.ValueTimeWindowSequence begin -->

### Sequence of value time windows

This model specializes `TimeWindowSequence` to ensure that all
contained windows are instances of `ValueTimeWindow`.
It provides the full set of sequence operations (containment checks,
availability, start time calculations) for value windows.

<!-- pyml disable line-length -->
:::{table} devices::batteries::{key}::reserve_soc_time_windows
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| windows | `list[akkudoktoreos.config.configabc.ValueTimeWindow]` | `rw` | `required` | Ordered list of value time windows. Each window defines a time interval and an associated value. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "reserve_soc_time_windows": {
                       "windows": []
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.config.configabc.ValueTimeWindowSequence end -->

<!-- config-table akkudoktoreos.devices.settings.batterysettings.BatteryProfileAdjustment begin -->

### How a battery unit differs from its battery profile

Each field is named after the profile field it adjusts. None keeps the
profile value.

<!-- pyml disable line-length -->
:::{table} devices::batteries::{key}::profile_adjustment
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| charge_efficiency | `Optional[float]` | `rw` | `None` | Charging efficiency at the configured maximum power when the profile scales efficiency curves, otherwise constant. None uses the profile. |
| discharge_efficiency | `Optional[float]` | `rw` | `None` | Discharging efficiency at the configured maximum power when the profile scales efficiency curves, otherwise constant. None uses the profile. |
| full_charge_detect_percentage | `Optional[int]` | `rw` | `None` | Measured state of charge from which the battery counts as fully charged [%]. Replaces the threshold of the battery profile. The effective value is available as 'effective_full_charge_detect_percentage'. |
| full_charge_interval_days | `Optional[float]` | `rw` | `None` | Maximum number of days between two full charges of a stationary battery [d]. Replaces the interval of the battery profile. When the next full charge falls due within the optimization horizon, the maximum state of charge is raised to 'full_charge_soc_percentage'. The periodic full charge is disabled if neither this nor the profile sets an interval. Ignored for electric vehicles. The effective value is available as 'effective_full_charge_interval_days'. |
| max_charge_power_w | `Optional[float]` | `rw` | `None` | Maximum charging power of the installation, e.g. the inverter limit [W]. Can only lower the limits of the battery profile. The effective value is available as 'effective_max_charge_power_w'. |
| max_discharge_power_w | `Optional[float]` | `rw` | `None` | Maximum discharging power of the installation, e.g. the inverter limit [W]. Can only lower the limits of the battery profile. The effective value is available as 'effective_max_discharge_power_w'. |
| nominal_capacity_wh | `Optional[int]` | `rw` | `None` | Nominal capacity of the installed battery [Wh]. Replaces the capacity of the battery profile. Required if the profile is generic and provides no capacity. The effective value is available as 'effective_nominal_capacity_wh'. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "profile_adjustment": {
                       "nominal_capacity_wh": null,
                       "max_charge_power_w": null,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.batterysettings.BatteryProfileAdjustment end -->

<!-- config-table akkudoktoreos.measurement.batterycapacity.BatteryCapacityEstimationSettings begin -->

### Only a battery-terminal DC power channel is supported, not inverter AC

<!-- pyml disable line-length -->
:::{table} devices::batteries::{key}::capacity_estimation
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| max_duration_hours | `float` | `rw` | `168` | None |
| measurement_boundary | `Literal['battery_dc']` | `rw` | `battery_dc` | None |
| min_soc_change_percentage | `float` | `rw` | `20` | None |
| positive_power | `Literal['charging', 'discharging']` | `rw` | `required` | Direction in which the measured power is positive. |
| power_key | `str` | `rw` | `required` | Measurement key of the DC power at the battery terminals (W or kW channel). |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "capacity_estimation": {
                       "power_key": "battery1_dc_power_w",
                       "positive_power": "charging",
                       "measurement_boundary": "battery_dc",
                       "min_soc_change_percentage": 20.0,
                       "max_duration_hours": 168.0
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.measurement.batterycapacity.BatteryCapacityEstimationSettings end -->

<!-- config-table akkudoktoreos.devices.settings.batterysettings.BatteriesCommonSettings begin -->

### Battery and electric vehicle device settings

Used for both stationary batteries and EV battery packs.

<!-- pyml disable line-length -->
:::{table} devices::batteries::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| adapter_supports_discharge_limit | `bool` | `rw` | `False` | Enable staged discharge only if the adapter or flow controlling this battery applies SELF_CONSUMPTION's operation_mode_factor as a discharge power ceiling. When false, the planner uses only on/off discharge. |
| adapter_supports_peak_shaving | `bool` | `rw` | `False` | Enable only if the adapter or flow controlling this battery applies peak_shaving_threshold_w of its instructions. With a grid import limit, the plan then expects that the battery, where the operation mode holds it, still covers the import above the limit, and that its grid charging is reduced to stay within the limit. Without a limit it changes nothing. Stationary batteries only. |
| battery_profile | `str` | `rw` | `generic-lfp` | Name of the battery profile (without '.json') providing the nominal capacity, power limits, efficiency curves and technical SOC bounds. Differences of this unit go into 'profile_adjustment'. |
| capacity_estimate | `Optional[akkudoktoreos.measurement.batterycapacity.BatteryCapacityEstimate]` | `rw` | `None` | Last explicitly stored capacity estimate; does not override the effective nominal capacity. |
| capacity_estimation | `Optional[akkudoktoreos.measurement.batterycapacity.BatteryCapacityEstimationSettings]` | `rw` | `None` | None |
| charge_power_step_w | `Optional[float]` | `rw` | `None` | Finest step in which the charge power of the device can be set [W]. With a grid import limit, the optimizer can then use every multiple of it between the smallest and the largest positive charge rate to fill the limit. Without a limit it changes nothing. Set it only if the adapter or flow applies the operation_mode_factor of grid charging in these steps. null means only the charge rates. |
| charge_rates | `Optional[list[float]]` | `rw` | `[0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]` | Charge rates as factor of maximum charging power [0.00 ... 1.00]. None triggers fallback to default charge-rates. |
| charge_start_datetime | `Optional[pydantic_extra_types.pendulum_dt.DateTime]` | `rw` | `None` | Earliest absolute moment from which the electric vehicle may charge (electric vehicles only; ignored for stationary batteries), e.g. the expected plug-in time of a vehicle that is not connected yet. A slot that begins before this moment is not used for charging; a moment already reached is no limit. 'min_soc_deadline_datetime' only sets when the target has to be reached. If the deadline is not after this moment, the target applies at the end of the optimization horizon, with a warning. A date time without timezone is read as local time of the configured location ('general.timezone'). None means the vehicle can charge from the start of the optimization. |
| device_id | `str` | `rw` | `required` | ID of device |
| discharge_rates | `Optional[list[float]]` | `rw` | `required` | Discharge ceilings the optimizer may choose per time step, as factor of the maximum discharge power ]0.00 ... 1.00]. The battery then covers at most this share of the maximum power of the load that is left, never more than the load. An empty list or [1.0] allows plain on/off discharging. None uses the default levels 0.1 ... 1.0. Stationary batteries only. |
| effective_charging_efficiency | `Optional[float]` | `ro` | `N/A` | Charging efficiency [0.01 ... 1.00] at the maximum charge power. |
| effective_discharging_efficiency | `Optional[float]` | `ro` | `N/A` | Discharging efficiency [0.01 ... 1.00] at the maximum discharge power. |
| effective_full_charge_detect_percentage | `int` | `ro` | `N/A` | Measured SoC from which the battery counts as fully charged [%]. |
| effective_full_charge_interval_days | `Optional[float]` | `ro` | `N/A` | Maximum days between two full charges [d]: profile adjustment, else profile. None if the periodic full charge is disabled. |
| effective_max_charge_power_w | `Optional[float]` | `ro` | `N/A` | Maximum charging power [W] at the reference operating point. |
| effective_max_discharge_power_w | `Optional[float]` | `ro` | `N/A` | Maximum discharging power [W] at the reference operating point. |
| effective_max_soc_percentage | `Optional[int]` | `ro` | `N/A` | Effective maximum SoC [%], within the technical bounds of the profile. |
| effective_min_soc_percentage | `Optional[int]` | `ro` | `N/A` | Effective minimum SoC [%], within the technical bounds of the profile. |
| effective_nominal_capacity_wh | `Optional[int]` | `ro` | `N/A` | Effective nominal capacity [Wh]: profile adjustment, else profile. None if the battery cannot be resolved. |
| full_charge_allow_grid | `bool` | `rw` | `False` | Enforce a due full charge, charging from the grid if needed. False only raises the maximum state of charge, so that PV surplus can fill the battery, without enforcing the target. |
| full_charge_completed_measurement_key | `Optional[str]` | `rw` | `None` | Measurement key of the full charge completion counter. Defaults to '<device_id>-full-charge-completed' when null. Only read if 'full_charge_completion' is 'measurement'. |
| full_charge_completion | `Literal['soc', 'measurement']` | `rw` | `soc` | When a periodic full charge counts as done. 'soc': as soon as the measured state of charge reaches the detection threshold once. 'measurement': when the completion counter 'measurement_key_full_charge_completed' goes up. Your own script increments it by whatever rule fits the battery management system (hold time, cell voltage difference, balancing finished). While the counter is pending and the measured state of charge is at or above the detection threshold, an enforced full charge ('full_charge_allow_grid') keeps the battery charging without discharge, see 'full_charge_max_hold_hours'. |
| full_charge_hold_hours | `Optional[float]` | `rw` | `None` | Expected time the battery has to stay at 'full_charge_soc_percentage' until your script reports the full charge as done [h]. Only a planning estimate for 'full_charge_completion' 'measurement': the optimizer places the full charge so that the battery can stay full this long before the deadline, e.g. in cheap hours or under PV. Whether the full charge is done still comes only from the completion counter. |
| full_charge_max_hold_hours | `float` | `rw` | `12.0` | Safety limit for 'full_charge_completion' 'measurement' [h]. If the battery has been at or above the detection threshold this long and the completion counter has still not gone up, the battery is no longer held full and an error is logged. |
| full_charge_soc_percentage | `int` | `rw` | `100` | State of charge a periodic full charge has to reach [%]. May be above 'max_soc_percentage', which then applies on the other days. Capped by the technical maximum SOC of the battery profile. The interval comes from the battery profile or 'profile_adjustment.full_charge_interval_days'. |
| grid_export_rates | `Optional[list[float]]` | `rw` | `[0.25, 0.5, 0.75, 1.0]` | Battery-to-grid export rates as factor of maximum discharge power ]0.00 ... 1.00]. Available to algorithms that explicitly enable battery-to-grid export; configuring rates alone does not enable export. [] disables battery export, [1.0] selects full-power export. None uses the default export rates. |
| levelized_cost_of_storage_amt_kwh | `float` | `rw` | `0.0` | Levelized cost of storage (LCOS), the average lifetime cost of delivering one kWh [€/kWh]. |
| max_soc_percentage | `int` | `rw` | `100` | Maximum state of charge (SOC) as percentage of capacity [%]. Lowered to the technical maximum SOC of the battery profile if that is lower. |
| measurement_key_charge_power_w | `str` | `ro` | `N/A` | Measurement key for the charge power [W], used to compute the charging efficiency. |
| measurement_key_discharge_power_w | `str` | `ro` | `N/A` | Measurement key for the discharge power [W], used for the discharging efficiency. |
| measurement_key_full_charge_completed | `str` | `ro` | `N/A` | Measurement key for the full charge completion counter. |
| measurement_key_power_3_phase_sym_w | `str` | `ro` | `N/A` | Measurement key for symmetric 3-phase power [W]. |
| measurement_key_power_l1_w | `str` | `ro` | `N/A` | Measurement key for L1 power [W]. |
| measurement_key_power_l2_w | `str` | `ro` | `N/A` | Measurement key for L2 power [W]. |
| measurement_key_power_l3_w | `str` | `ro` | `N/A` | Measurement key for L3 power [W]. |
| measurement_key_soc_factor | `str` | `ro` | `N/A` | Measurement key for SoC as factor of total capacity [0.0 ... 1.0]. |
| measurement_key_temperature_degc | `str` | `ro` | `N/A` | Measurement key for the battery temperature [degC]. |
| measurement_keys | `list[str]` | `ro` | `N/A` | All measurement keys for this battery. |
| min_charge_power_w | `Optional[float]` | `rw` | `50` | Minimum charging power [W]. Charge rates below it at the highest charging power are not planned. |
| min_soc_deadline_datetime | `Optional[pydantic_extra_types.pendulum_dt.DateTime]` | `rw` | `None` | Absolute moment by which 'min_soc_percentage' has to be reached (departure time). A date time without timezone is read as local time of the configured location ('general.timezone'). None means end of the optimization horizon. |
| min_soc_max_duration_h | `Optional[float]` | `rw` | `None` | Maximum time from the start of the optimization until 'min_soc_percentage' has to be reached [h]. Combined with 'min_soc_deadline_datetime' the earlier of the two applies. |
| min_soc_percentage | `int` | `rw` | `0` | Minimum state of charge (SOC) as percentage of capacity [%]. This is the target SoC for charging. Raised to the technical minimum SOC of the battery profile if that is higher. |
| profile_adjustment | `BatteryProfileAdjustment` | `rw` | `required` | How this battery unit differs from its battery profile: nominal capacity, installation power limits and periodic full charge. |
| pv_charge_switchable | `bool` | `rw` | `False` | Whether the optimizer may switch off charging from PV surplus per time step (for example to keep capacity for cheaper grid energy). A step without PV charging is a step without discharging, grid charging and export (operation mode IDLE). False keeps PV charging always on, as the former optimizers did when no direct marketing is active. Stationary batteries only. |
| reserve_soc_percentage | `Optional[int]` | `rw` | `None` | Reserve for unplanned consumption of a stationary battery [%] (ignored for electric vehicles). Within 'reserve_soc_time_windows' the plan keeps at least this state of charge for the planned consumption and reaches it by each window start, charging from the grid in the cheapest slots if needed. The battery may still discharge into the reserve down to 'min_soc_percentage' for consumption the forecast does not contain. Between 'min_soc_percentage' and 'max_soc_percentage'; kept within the technical SOC bounds of the battery profile. A window of 'reserve_soc_time_windows' with a 'value' uses that value instead. None disables the reserve in windows without a value. |
| reserve_soc_time_windows | `Optional[akkudoktoreos.config.configabc.ValueTimeWindowSequence]` | `rw` | `None` | Time windows in local time in which the reserve has to be available, e.g. different ones on weekends or only in winter months. A window may set its own reserve [%] as 'value' (e.g. more in winter than in summer); the first window that contains a slot applies. None means 06:00-22:00 every day. |
| soc_value_steps | `Optional[list[tuple[float, float]]]` | `rw` | `None` | Electric vehicles only; ignored for stationary batteries. Value of the energy stored in the vehicle above 'min_soc_percentage', as steps [[soc_percentage, amount_per_kwh], ...] with strictly ascending state of charge in ]0, 100] and finite amounts that are not negative and do not rise with the state of charge. Every kWh stored (after the charging losses) between the previous step (at first 'min_soc_percentage') and the state of charge of a step, at most 'max_soc_percentage', is credited with the amount of the step [€/kWh] at the moment the target is checked: the deadline, or else the end of the optimization horizon. The optimizer then charges beyond the target where that costs less than it is worth, e.g. in a cheap night or from PV surplus. Energy below the target earns nothing, so the target keeps its penalty. High amounts can outweigh the penalty of the grid import limit (10 per kWh by default), so the plan can exceed the limit: with 5 per kWh and a short time until the departure, a plan took 8.46 kW with a limit of 8 kW. None or an empty list: energy above the target is worth nothing. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "device_id": "battery1",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-lfp",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 8000,
                       "max_charge_power_w": 5000.0,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.12,
                   "min_charge_power_w": 50.0,
                   "charge_rates": [
                       0.0,
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 10,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "devices": {
           "batteries": {
               "{key}": {
                   "device_id": "battery1",
                   "capacity_estimation": null,
                   "capacity_estimate": null,
                   "battery_profile": "generic-lfp",
                   "profile_adjustment": {
                       "nominal_capacity_wh": 8000,
                       "max_charge_power_w": 5000.0,
                       "max_discharge_power_w": null,
                       "full_charge_interval_days": null,
                       "full_charge_detect_percentage": null,
                       "charge_efficiency": null,
                       "discharge_efficiency": null
                   },
                   "levelized_cost_of_storage_amt_kwh": 0.12,
                   "min_charge_power_w": 50.0,
                   "charge_rates": [
                       0.0,
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "charge_power_step_w": null,
                   "adapter_supports_discharge_limit": false,
                   "adapter_supports_peak_shaving": false,
                   "discharge_rates": [
                       0.1,
                       0.2,
                       0.3,
                       0.4,
                       0.5,
                       0.6,
                       0.7,
                       0.8,
                       0.9,
                       1.0
                   ],
                   "pv_charge_switchable": false,
                   "min_soc_percentage": 10,
                   "max_soc_percentage": 100,
                   "grid_export_rates": [
                       0.25,
                       0.5,
                       0.75,
                       1.0
                   ],
                   "min_soc_deadline_datetime": null,
                   "min_soc_max_duration_h": null,
                   "charge_start_datetime": null,
                   "soc_value_steps": null,
                   "full_charge_soc_percentage": 100,
                   "full_charge_allow_grid": false,
                   "full_charge_completion": "soc",
                   "full_charge_completed_measurement_key": null,
                   "full_charge_hold_hours": null,
                   "full_charge_max_hold_hours": 12.0,
                   "reserve_soc_percentage": null,
                   "reserve_soc_time_windows": null,
                   "effective_nominal_capacity_wh": 8000,
                   "effective_max_charge_power_w": 5000.0,
                   "effective_max_discharge_power_w": 4000.0,
                   "effective_charging_efficiency": 0.955,
                   "effective_discharging_efficiency": 0.96,
                   "effective_min_soc_percentage": 10,
                   "effective_max_soc_percentage": 100,
                   "effective_full_charge_interval_days": null,
                   "effective_full_charge_detect_percentage": 99,
                   "measurement_key_soc_factor": "battery1-soc-factor",
                   "measurement_key_temperature_degc": "battery1-temperature-degc",
                   "measurement_key_charge_power_w": "battery1-charge-power-w",
                   "measurement_key_discharge_power_w": "battery1-discharge-power-w",
                   "measurement_key_power_l1_w": "battery1-power-l1-w",
                   "measurement_key_power_l2_w": "battery1-power-l2-w",
                   "measurement_key_power_l3_w": "battery1-power-l3-w",
                   "measurement_key_power_3_phase_sym_w": "battery1-power-3-phase-sym-w",
                   "measurement_key_full_charge_completed": "battery1-full-charge-completed",
                   "measurement_keys": [
                       "battery1-soc-factor",
                       "battery1-temperature-degc",
                       "battery1-charge-power-w",
                       "battery1-discharge-power-w",
                       "battery1-power-l1-w",
                       "battery1-power-l2-w",
                       "battery1-power-l3-w",
                       "battery1-power-3-phase-sym-w"
                   ]
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.devices.settings.batterysettings.BatteriesCommonSettings end -->
