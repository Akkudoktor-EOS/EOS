## Adapter Configuration

<!-- pyml disable line-length -->
:::{table} adapter
:widths: 10 20 10 5 5 30
:align: left

| Name | Environment Variable | Type | Read-Only | Default | Description |
| ---- | -------------------- | ---- | --------- | ------- | ----------- |
| control | `EOS_ADAPTER__CONTROL` | `ControlAdapterCommonSettings` | `rw` | `required` | Device control adapter settings. |
| homeassistant | `EOS_ADAPTER__HOMEASSISTANT` | `HomeAssistantAdapterCommonSettings` | `rw` | `required` | Home Assistant adapter settings. |
| nodered | `EOS_ADAPTER__NODERED` | `NodeREDAdapterCommonSettings` | `rw` | `required` | NodeRED adapter settings. |
| provider | `EOS_ADAPTER__PROVIDER` | `Optional[list[str]]` | `rw` | `None` | List of adapter provider id(s) of provider(s) to be used. |
| providers | | `list[str]` | `ro` | `N/A` | Available adapter provider ids. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "provider": [
               "HomeAssistant"
           ],
           "control": {
               "controllers": {},
               "load_emr_data_keys": null,
               "grid_export_emr_data_keys": null,
               "grid_import_emr_data_keys": null,
               "pv_production_emr_data_keys": null,
               "device_measurement_data_keys": null
           },
           "homeassistant": {
               "config_entity_ids": null,
               "load_emr_entity_ids": null,
               "grid_export_emr_entity_ids": null,
               "grid_import_emr_entity_ids": null,
               "pv_production_emr_entity_ids": null,
               "device_measurement_entity_ids": null,
               "device_instruction_entity_ids": null,
               "solution_entity_ids": null
           },
           "nodered": {
               "host": "127.0.0.1",
               "port": 1880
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
       "adapter": {
           "provider": [
               "HomeAssistant"
           ],
           "control": {
               "controllers": {},
               "load_emr_data_keys": null,
               "grid_export_emr_data_keys": null,
               "grid_import_emr_data_keys": null,
               "pv_production_emr_data_keys": null,
               "device_measurement_data_keys": null,
               "shared_data_keys": []
           },
           "homeassistant": {
               "config_entity_ids": null,
               "load_emr_entity_ids": null,
               "grid_export_emr_entity_ids": null,
               "grid_import_emr_entity_ids": null,
               "pv_production_emr_entity_ids": null,
               "device_measurement_entity_ids": null,
               "device_instruction_entity_ids": null,
               "solution_entity_ids": null,
               "homeassistant_entity_ids": [],
               "eos_solution_entity_ids": [],
               "eos_device_instruction_entity_ids": []
           },
           "nodered": {
               "host": "127.0.0.1",
               "port": 1880
           },
           "providers": [
               "Control",
               "HomeAssistant",
               "NodeRED"
           ]
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.nodered.NodeREDAdapterCommonSettings begin -->

### Common settings for the NodeRED adapter

The Node-RED adapter sends to HTTP IN nodes.

<!-- pyml disable line-length -->
:::{table} adapter::nodered
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| host | `Optional[str]` | `rw` | `127.0.0.1` | Node-RED server IP address. Defaults to 127.0.0.1. |
| port | `Optional[int]` | `rw` | `1880` | Node-RED server IP port number. Defaults to 1880. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "nodered": {
               "host": "127.0.0.1",
               "port": 1880
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.nodered.NodeREDAdapterCommonSettings end -->

<!-- config-table akkudoktoreos.adapter.homeassistant.HomeAssistantAdapterCommonSettings begin -->

### Common settings for the home assistant adapter

<!-- pyml disable line-length -->
:::{table} adapter::homeassistant
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| config_entity_ids | `Optional[dict[str, str]]` | `rw` | `None` | Mapping of EOS config keys to Home Assistant entity IDs. The config key has to be given by a ‘/’-separated path e.g. devices/batteries/battery1/profile_adjustment/nominal_capacity_wh Devices are addressed by their device_id. The setting must exist. |
| device_instruction_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity IDs for device (resource) instructions to be updated by EOS. The device ids (resource ids) have to be prepended by 'sensor.eos_' to build the entity_id. E.g. The instruction for device id 'battery1' becomes the entity_id 'sensor.eos_battery1'. |
| device_measurement_entity_ids | `Optional[dict[str, str]]` | `rw` | `None` | Mapping of EOS device measurement keys to Home Assistant entity IDs. Registered keys such as 'battery1-soc-factor' are accepted; legacy underscore spellings are resolved when they uniquely match a registered key. |
| eos_device_instruction_entity_ids | `list[str]` | `ro` | `N/A` | Entity IDs for energy management instructions available at EOS. |
| eos_solution_entity_ids | `list[str]` | `ro` | `N/A` | Entity IDs for optimization solution available at EOS. |
| grid_export_emr_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity ID(s) of export to grid energy meter readings [kWh] |
| grid_import_emr_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity ID(s) of import from grid energy meter readings [kWh] |
| homeassistant_entity_ids | `list[str]` | `ro` | `N/A` | Entity IDs available at Home Assistant. |
| load_emr_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity ID(s) of load energy meter readings [kWh] |
| pv_production_emr_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity ID(s) of PV production energy meter readings [kWh] |
| solution_entity_ids | `Optional[list[str]]` | `rw` | `None` | Entity IDs for optimization solution keys to be updated by EOS. The solution keys have to be prepended by 'sensor.eos_' to build the entity_id. E.g. solution key 'battery1_idle_op_mode' becomes the entity_id 'sensor.eos_battery1_idle_op_mode'. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "homeassistant": {
               "config_entity_ids": {
                   "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": "sensor.battery1_capacity"
               },
               "load_emr_entity_ids": [
                   "sensor.load_energy_total_kwh"
               ],
               "grid_export_emr_entity_ids": [
                   "sensor.grid_export_energy_total_kwh"
               ],
               "grid_import_emr_entity_ids": [
                   "sensor.grid_import_energy_total_kwh"
               ],
               "pv_production_emr_entity_ids": [
                   "sensor.pv_energy_total_kwh"
               ],
               "device_measurement_entity_ids": {
                   "ev11-soc-factor": "sensor.ev11_soc_factor",
                   "battery1-soc-factor": "sensor.battery1_soc_factor"
               },
               "device_instruction_entity_ids": [
                   "sensor.eos_battery1"
               ],
               "solution_entity_ids": [
                   "sensor.eos_battery1_idle_mode_mode"
               ]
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
       "adapter": {
           "homeassistant": {
               "config_entity_ids": {
                   "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": "sensor.battery1_capacity"
               },
               "load_emr_entity_ids": [
                   "sensor.load_energy_total_kwh"
               ],
               "grid_export_emr_entity_ids": [
                   "sensor.grid_export_energy_total_kwh"
               ],
               "grid_import_emr_entity_ids": [
                   "sensor.grid_import_energy_total_kwh"
               ],
               "pv_production_emr_entity_ids": [
                   "sensor.pv_energy_total_kwh"
               ],
               "device_measurement_entity_ids": {
                   "ev11-soc-factor": "sensor.ev11_soc_factor",
                   "battery1-soc-factor": "sensor.battery1_soc_factor"
               },
               "device_instruction_entity_ids": [
                   "sensor.eos_battery1"
               ],
               "solution_entity_ids": [
                   "sensor.eos_battery1_idle_mode_mode"
               ],
               "homeassistant_entity_ids": [],
               "eos_solution_entity_ids": [],
               "eos_device_instruction_entity_ids": []
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.homeassistant.HomeAssistantAdapterCommonSettings end -->

<!-- config-table akkudoktoreos.adapter.controllers.byd.bydbatterybox.BydBatteryBoxSettings begin -->

### Settings of the BYD Battery-Box Premium (HVS, HVM, HVL) monitor

<!-- pyml disable line-length -->
:::{table} adapter::control::controllers::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| bms_info_interval_s | `float` | `rw` | `600.0` | Seconds between two requests of the BMS information (cells, warnings, faults) of a tower. |
| controller_type | `Literal['byd:battery-box-premium']` | `rw` | `required` | Controller type: selects the device and the settings of the controller. |
| diagnostic_log_capacity | `int` | `rw` | `0` | Maximum number of controller diagnostic events retained in memory. Zero disables diagnostic collection. |
| event_log_interval_s | `float` | `rw` | `600.0` | Seconds between two requests of the newest event log page of the BMU and of each tower. The event log is only read while the diagnostic log is enabled. |
| host | `str` | `rw` | `required` | Host name or IP address of the battery management unit (BMU). Its fixed Ethernet address is 192.168.16.254; EOS needs a route to 192.168.16.0/24 or a forwarded address. |
| measurement_max_age_s | `float` | `rw` | `60.0` | Maximum age in seconds of a reading of this controller to be written to the measurement store (see `adapter.control.*_data_keys`). Older values are skipped. |
| model | `Optional[Literal['HVS', 'HVM', 'HVL']]` | `rw` | `None` | Model of the towers. Empty: detected from the cell count (32 cells per module: HVS, 16: HVM), else from the BMU configuration, which is not always right. |
| port | `int` | `rw` | `8080` | TCP port of the BMU (Modbus RTU over TCP). |
| shared_data_keys | `tuple[str, ...]` | `ro` | `N/A` | Read-only: key suffixes (without the '<device_id>:' prefix) this controller provides in the device control shared data store. |
| status_interval_s | `float` | `rw` | `30.0` | Seconds between two reads of the BMU status. |
| timeout_s | `float` | `rw` | `5.0` | Timeout of one Modbus transaction and of a mailbox request [s]. |
| unit_id | `int` | `rw` | `1` | Modbus unit id of the BMU. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "byd:battery-box-premium",
                       "host": "192.168.16.254",
                       "port": 8080,
                       "unit_id": 1,
                       "timeout_s": 5.0,
                       "status_interval_s": 30.0,
                       "bms_info_interval_s": 600.0,
                       "event_log_interval_s": 600.0,
                       "model": null
                   }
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
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "byd:battery-box-premium",
                       "host": "192.168.16.254",
                       "port": 8080,
                       "unit_id": 1,
                       "timeout_s": 5.0,
                       "status_interval_s": 30.0,
                       "bms_info_interval_s": 600.0,
                       "event_log_interval_s": 600.0,
                       "model": null,
                       "shared_data_keys": [
                           "soc_factor",
                           "soh_percent",
                           "battery_voltage_v",
                           "output_voltage_v",
                           "current_a",
                           "power_w",
                           "cell_voltage_max_v",
                           "cell_voltage_min_v",
                           "cell_temperature_max_c",
                           "cell_temperature_min_c",
                           "bmu_temperature_c",
                           "charged_energy_kwh",
                           "discharged_energy_kwh",
                           "bmu_error_bits",
                           "tower_count",
                           "module_count",
                           "bms1_soc_percent",
                           "bms1_cell_voltage_max_v",
                           "bms1_cell_voltage_min_v",
                           "bms1_cell_temperature_max_c",
                           "bms1_cell_temperature_min_c",
                           "bms1_warning1_bits",
                           "bms1_warning2_bits",
                           "bms1_warning3_bits",
                           "bms1_error_bits",
                           "bms1_balancing_cells",
                           "bms2_soc_percent",
                           "bms2_cell_voltage_max_v",
                           "bms2_cell_voltage_min_v",
                           "bms2_cell_temperature_max_c",
                           "bms2_cell_temperature_min_c",
                           "bms2_warning1_bits",
                           "bms2_warning2_bits",
                           "bms2_warning3_bits",
                           "bms2_error_bits",
                           "bms2_balancing_cells",
                           "bms3_soc_percent",
                           "bms3_cell_voltage_max_v",
                           "bms3_cell_voltage_min_v",
                           "bms3_cell_temperature_max_c",
                           "bms3_cell_temperature_min_c",
                           "bms3_warning1_bits",
                           "bms3_warning2_bits",
                           "bms3_warning3_bits",
                           "bms3_error_bits",
                           "bms3_balancing_cells"
                       ]
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.controllers.byd.bydbatterybox.BydBatteryBoxSettings end -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaPvCurtailmentSettings begin -->

### PV curtailment of the mode NON_EXPORT. Configuring it enables the feature

The limit is a persistent parameter of the inverter, so the defaults write rarely.

<!-- pyml disable line-length -->
:::{table} adapter::control::controllers::{key}::pv_curtailment
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| deadband_w | `float` | `rw` | `50.0` | Export in W that is tolerated without limiting the PV production. |
| headroom_w | `float` | `rw` | `100.0` | Export in W that is left on purpose while the PV production is limited, so that the grid power controller keeps charging the battery at its maximum power. |
| hold_s | `float` | `rw` | `60.0` | Seconds the export must last, with the battery unable to take it, before the PV limit is changed. |
| keepalive_s | `Optional[float]` | `rw` | `None` | Write an unchanged PV limit this often while limiting. Needed if the inverter falls back from the plant control limit without regular communication (event 'Timeout in communication for active power limitation'). None: off. |
| min_write_interval_s | `float` | `rw` | `60.0` | Minimum seconds between two writes of the PV limit to the inverter. |
| rated_power_w | `Optional[float]` | `rw` | `None` | Rated AC power of the inverter in W, the 100 % of the power limit. None: the nominal power of the battery's inverter device (the inverter device whose 'battery_id' is the battery of this controller). |
| step_percent | `int` | `rw` | `2` | Smallest change of the PV limit in percent that is written. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "pv_curtailment": {
                           "rated_power_w": null,
                           "deadband_w": 50.0,
                           "hold_s": 60.0,
                           "min_write_interval_s": 60.0,
                           "step_percent": 2,
                           "headroom_w": 100.0,
                           "keepalive_s": null
                       }
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaPvCurtailmentSettings end -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaStpeSettings begin -->

### Settings of one SMA Sunny Tripower Smart Energy

<!-- pyml disable line-length -->
:::{table} adapter::control::controllers::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| battery_id | `str` | `rw` | `required` | Resource id of the battery in the energy management plan whose instructions this inverter executes. The battery device 'devices/batteries/<battery_id>' and its inverter device (the inverter device with this 'battery_id') limit the battery power. |
| controller_type | `Literal['sma:sunny-tripower-smart-energy']` | `rw` | `required` | Controller type: selects the device and the settings of the controller. |
| diagnostic_log_capacity | `int` | `rw` | `0` | Maximum number of controller diagnostic events retained in memory. Zero disables diagnostic collection. |
| grid_power_key | `str` | `rw` | `required` | Shared data key `<device_id>:<key>` of the grid power in W, positive when drawing from the grid. Used by the grid power controller, typically the 'grid_net_w' value of an SMA Energy Meter device. |
| grid_power_max_age_s | `float` | `rw` | `3.0` | Maximum age in seconds of the grid power. Older values are not used for control, the battery is held at 0 W. |
| host | `str` | `rw` | `required` | Host name or IP address of the inverter (Modbus TCP). |
| inverter_grid_meter | `Literal['auto', 'present', 'absent']` | `rw` | `auto` | Grid connection point meter registered in the inverter, which the modes the inverter regulates itself need. 'auto': detected on every connect from the grid power the inverter reports (a heuristic, not yet verified on a real STP-SE). 'present' or 'absent' overrides the detection. Without a meter the grid power controller and battery setpoints take over. |
| measurement_max_age_s | `float` | `rw` | `60.0` | Maximum age in seconds of a reading of this controller to be written to the measurement store (see `adapter.control.*_data_keys`). Older values are skipped. |
| port | `int` | `rw` | `502` | Modbus TCP port. |
| pv_curtailment | `Optional[akkudoktoreos.adapter.controllers.sma.smastpe.SmaPvCurtailmentSettings]` | `rw` | `None` | Let the mode NON_EXPORT curtail PV production when the battery cannot take the surplus. Needs the inverter parameter 'active power limitation mode' (register 40210) set to plant control (1079). None: no PV curtailment. |
| shared_data_keys | `tuple[str, ...]` | `ro` | `N/A` | Read-only: key suffixes (without the '<device_id>:' prefix) this controller provides in the device control shared data store. |
| unit_id | `int` | `rw` | `3` | Modbus unit id of the SMA Modbus register profile. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:sunny-tripower-smart-energy",
                       "host": "192.168.178.6",
                       "port": 502,
                       "unit_id": 3,
                       "battery_id": "battery1",
                       "grid_power_key": "meter1:grid_net_w",
                       "grid_power_max_age_s": 3.0,
                       "inverter_grid_meter": "auto",
                       "pv_curtailment": null
                   }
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
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:sunny-tripower-smart-energy",
                       "host": "192.168.178.6",
                       "port": 502,
                       "unit_id": 3,
                       "battery_id": "battery1",
                       "grid_power_key": "meter1:grid_net_w",
                       "grid_power_max_age_s": 3.0,
                       "inverter_grid_meter": "auto",
                       "pv_curtailment": null,
                       "shared_data_keys": [
                           "ac_power_w",
                           "dc_pv_power_w",
                           "bat_power_w",
                           "bat_soc_percent",
                           "bat_soc_factor",
                           "bat_temperature_c"
                       ]
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaStpeSettings end -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smaenergymeter.SmaEnergyMeterSettings begin -->

### Settings of the SMA Energy Meter controller

<!-- pyml disable line-length -->
:::{table} adapter::control::controllers::{key}
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| controller_type | `Literal['sma:energy-meter']` | `rw` | `required` | Controller type: selects the device and the settings of the controller. |
| diagnostic_log_capacity | `int` | `rw` | `0` | Maximum number of controller diagnostic events retained in memory. Zero disables diagnostic collection. |
| interface_ip | `str` | `rw` | `0.0.0.0` | Local IPv4 address of the network interface that joins the Speedwire multicast group. 0.0.0.0 selects the default interface of the operating system. |
| measurement_max_age_s | `float` | `rw` | `60.0` | Maximum age in seconds of a reading of this controller to be written to the measurement store (see `adapter.control.*_data_keys`). Older values are skipped. |
| rejoin_after | `float` | `rw` | `60.0` | Seconds without any telegram after which the multicast group is re-joined. |
| serial | `int` | `rw` | `required` | Serial number of the SMA Energy Meter. Telegrams of other meters are ignored. |
| shared_data_keys | `tuple[str, ...]` | `ro` | `N/A` | Read-only: key suffixes (without the '<device_id>:' prefix) this controller provides in the device control shared data store. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:energy-meter",
                       "serial": 1900123456,
                       "interface_ip": "0.0.0.0",
                       "rejoin_after": 60.0
                   }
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
       "adapter": {
           "control": {
               "controllers": {
                   "{key}": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:energy-meter",
                       "serial": 1900123456,
                       "interface_ip": "0.0.0.0",
                       "rejoin_after": 60.0,
                       "shared_data_keys": [
                           "grid_import_kwh",
                           "grid_export_kwh",
                           "grid_import_w",
                           "grid_export_w",
                           "grid_net_w"
                       ]
                   }
               }
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.controllers.sma.smaenergymeter.SmaEnergyMeterSettings end -->

<!-- config-table akkudoktoreos.adapter.control.ControlAdapterCommonSettings begin -->

### Common settings for the device control adapter

<!-- pyml disable line-length -->
:::{table} adapter::control
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| controllers | `dict[str, Annotated[Union[akkudoktoreos.adapter.controllers.sma.smaenergymeter.SmaEnergyMeterSettings, akkudoktoreos.adapter.controllers.sma.smastpe.SmaStpeSettings, akkudoktoreos.adapter.controllers.byd.bydbatterybox.BydBatteryBoxSettings], FieldInfo(annotation=NoneType, required=True, discriminator='controller_type')]]` | `rw` | `required` | Device controller settings, keyed by device_id. |
| device_measurement_data_keys | `Optional[dict[str, str]]` | `rw` | `None` | Measurements of devices fed by the controllers: maps the measurement key of a device (see `devices.measurement_keys`, e.g. the SoC of a battery) to the shared data key `<device_id>:<key>` of the reading. |
| grid_export_emr_data_keys | `Optional[list[str]]` | `rw` | `None` | Shared data keys `<device_id>:<key>` of the energy meter readings of energy export to grid [kWh] the controllers provide. Each is stored as measurement `<device_id>_<key>` and counts as a grid export energy meter reading. |
| grid_import_emr_data_keys | `Optional[list[str]]` | `rw` | `None` | Shared data keys `<device_id>:<key>` of the energy meter readings of energy import from grid [kWh] the controllers provide. Each is stored as measurement `<device_id>_<key>` and counts as a grid import energy meter reading. |
| load_emr_data_keys | `Optional[list[str]]` | `rw` | `None` | Shared data keys `<device_id>:<key>` of the load energy meter readings [kWh] the controllers provide. Each is stored as measurement `<device_id>_<key>` and counts as a load energy meter reading. |
| pv_production_emr_data_keys | `Optional[list[str]]` | `rw` | `None` | Shared data keys `<device_id>:<key>` of the PV production energy meter readings [kWh] the controllers provide. Each is stored as measurement `<device_id>_<key>` and counts as a PV production energy meter reading. |
| shared_data_keys | `list[str]` | `ro` | `N/A` | Read-only: shared data keys `<device_id>:<key>` the configured controllers provide in the device control shared data store, sorted. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "control": {
               "controllers": {
                   "meter1": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:energy-meter",
                       "serial": 1900123456,
                       "interface_ip": "0.0.0.0",
                       "rejoin_after": 60.0
                   }
               },
               "load_emr_data_keys": [
                   "meter2:load_kwh"
               ],
               "grid_export_emr_data_keys": [
                   "meter1:grid_export_kwh"
               ],
               "grid_import_emr_data_keys": [
                   "meter1:grid_import_kwh"
               ],
               "pv_production_emr_data_keys": [
                   "meter3:pv_production_kwh"
               ],
               "device_measurement_data_keys": {
                   "battery1-soc-factor": "inverter1:bat_soc_factor"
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
       "adapter": {
           "control": {
               "controllers": {
                   "meter1": {
                       "measurement_max_age_s": 60.0,
                       "diagnostic_log_capacity": 0,
                       "controller_type": "sma:energy-meter",
                       "serial": 1900123456,
                       "interface_ip": "0.0.0.0",
                       "rejoin_after": 60.0,
                       "shared_data_keys": [
                           "grid_import_kwh",
                           "grid_export_kwh",
                           "grid_import_w",
                           "grid_export_w",
                           "grid_net_w"
                       ]
                   }
               },
               "load_emr_data_keys": [
                   "meter2:load_kwh"
               ],
               "grid_export_emr_data_keys": [
                   "meter1:grid_export_kwh"
               ],
               "grid_import_emr_data_keys": [
                   "meter1:grid_import_kwh"
               ],
               "pv_production_emr_data_keys": [
                   "meter3:pv_production_kwh"
               ],
               "device_measurement_data_keys": {
                   "battery1-soc-factor": "inverter1:bat_soc_factor"
               },
               "shared_data_keys": [
                   "meter1:grid_export_kwh",
                   "meter1:grid_export_w",
                   "meter1:grid_import_kwh",
                   "meter1:grid_import_w",
                   "meter1:grid_net_w"
               ]
           }
       }
   }
```
<!-- pyml enable line-length -->

<!-- config-table akkudoktoreos.adapter.control.ControlAdapterCommonSettings end -->
