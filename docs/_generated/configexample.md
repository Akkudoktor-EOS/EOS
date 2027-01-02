## Full example Config

<!-- pyml disable line-length -->
```json
   {
       "adapter": {
           "provider": [
               "HomeAssistant"
           ],
           "homeassistant": {
               "base_url": null,
               "token": null,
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
           },
           "mqtt": {
               "host": null,
               "port": null,
               "username": null,
               "password": null,
               "discovery_prefix": "homeassistant",
               "base_topic": "eos",
               "homeassistant_discovery": true,
               "solution_keys": null,
               "device_ids": null
           }
       },
       "cache": {
           "subpath": "cache",
           "cleanup_interval": 300.0
       },
       "database": {
           "provider": "LMDB",
           "compression_level": 0,
           "initial_load_window_h": 48,
           "keep_duration_h": 48,
           "autosave_interval_sec": 5,
           "compaction_interval_sec": 3600,
           "batch_size": 100
       },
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
                   "adapter_supports_pv_charge_limit": false,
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
                   "supported_operation_modes": null,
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
                   "reserve_mode": "window"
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
                   "adapter_supports_pv_charge_limit": false,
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
                   "supported_operation_modes": null,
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
                   "reserve_mode": "window"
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
       },
       "elecfee": {
           "provider": "ElecFeeFixed",
           "elecfeefixed": {
               "consumption_amt_kwh": {
                   "windows": []
               },
               "consumption_percent_amt": {
                   "windows": []
               },
               "feedin_amt_kwh": {
                   "windows": []
               },
               "feedin_percent_amt": {
                   "windows": []
               }
           },
           "elecfeeimport": {
               "import_file_path": null,
               "import_json": null
           }
       },
       "elecprice": {
           "provider": "ElecPriceAkkudoktor",
           "akkudoktor": {},
           "elecpricefixed": {
               "elecprice_marketprice_amt_kwh": {
                   "windows": []
               }
           },
           "elecpriceimport": {
               "import_file_path": null,
               "import_json": null
           },
           "energycharts": {
               "bidding_zone": "DE-LU"
           },
           "smard": {
               "filter_id": 4169,
               "region": "DE"
           },
           "tibber": {
               "access_token": null,
               "home_id": null
           }
       },
       "ems": {
           "startup_delay": 5.0,
           "interval": 300.0,
           "mode": "OPTIMIZATION",
           "notify_url": null
       },
       "eosdash": {
           "plan": {
               "visible": {},
               "alias": {},
               "color": {},
               "style": {},
               "width": {},
               "line_dash": {},
               "device_alias": {},
               "plan_table_open": false,
               "energy_kwh": true,
               "factor_percent": true,
               "price_minor_unit": true
           }
       },
       "feedintariff": {
           "direct_marketing_enabled": false,
           "provider": "FeedInTariffFixed",
           "feedintarifffixed": {
               "feed_in_tariff_amt_kwh": {
                   "windows": []
               }
           },
           "feedintariffimport": {
               "import_file_path": null,
               "import_json": null
           },
           "dvhubonline": {
               "base_url": "https://dvhub.online",
               "zone": "DE-LU"
           },
           "energycharts": {
               "bidding_zone": "DE-LU"
           },
           "smard": {}
       },
       "general": {
           "config_save_mode": "AUTOMATIC",
           "config_save_interval_sec": 60,
           "version": "0.0.0",
           "data_folder_path": "/home/user/.local/share/net.akkudoktoreos.net",
           "data_output_subpath": "output",
           "latitude": 52.52,
           "longitude": 13.405,
           "timezone_override": null
       },
       "gridload": {
           "enabled": false,
           "interval_sec": 900,
           "history_days": 730,
           "max_gap_seconds": 300,
           "connections": {
               "home": {
                   "voltage_keys": [
                       "grid_voltage_l1",
                       "grid_voltage_l2",
                       "grid_voltage_l3"
                   ],
                   "voltage_reference": "phase_neutral",
                   "import_power_keys": [
                       "grid_power"
                   ],
                   "export_power_keys": []
               }
           },
           "transformer": {
               "rated_power_kva": null,
               "households": 0,
               "pv_kwp": 0.0,
               "household_peak_kw": 30.0,
               "other_load_kw": 0.0,
               "impedance_voltage_pct": 4.0,
               "copper_loss_pct": 1.2,
               "supply_voltage_pct": null,
               "supply_tolerance_pct": 3.0,
               "load_power_keys": [],
               "feedback_power_keys": []
           },
           "planning": {
               "enabled": false,
               "load_threshold_pct": 80.0,
               "feedback_threshold_pct": 50.0,
               "import_surcharge_eur_per_kwh": 0.05,
               "export_surcharge_eur_per_kwh": 0.05
           }
       },
       "load": {
           "provider": "LoadAkkudoktor",
           "loadakkudoktor": {
               "loadakkudoktor_year_energy_kwh": null
           },
           "loadimport": {
               "import_file_path": null,
               "import_json": null
           },
           "vrm": {
               "token": "your-token",
               "site_id": 12345
           }
       },
       "logging": {
           "api_level": "TRACE",
           "console_level": "TRACE",
           "file_level": "TRACE"
       },
       "measurement": {
           "historic_hours": 17520,
           "channels": {},
           "household": null,
           "energy_context_seconds": 86400,
           "load_emr_keys": [
               "load0_emr"
           ],
           "grid_export_emr_keys": [
               "grid_export_emr"
           ],
           "grid_import_emr_keys": [
               "grid_import_emr"
           ],
           "pv_production_emr_keys": [
               "pv1_emr"
           ],
           "emr_max_gap_seconds": 10800
       },
       "optimization": {
           "interval_sec": 3600,
           "horizon_hours": 24,
           "measurement_max_age_seconds": 900,
           "tail_horizon_hours": 48,
           "terminal_value_mode": "AUTO",
           "terminal_value_euro_per_kwh": 0.0,
           "terminal_value_window_hours": 24,
           "penalties": {
               "ev_soc_miss": 10
           },
           "search": {
               "time_budget_seconds": 30.0,
               "effort": "NORMAL"
           },
           "self_consumption_interpolator": "scipy"
       },
       "prediction": {
           "hours": 48,
           "historic_hours": 48
       },
       "presence": {
           "provider": null,
           "zones": {},
           "history_days": 56,
           "minimum_support_days": 7,
           "allow_provisional_setback": false,
           "sample_max_age_seconds": 90,
           "occupancy_hold_seconds": 600,
           "absence_delay_seconds": 1800,
           "local_correction_seconds": 3600,
           "recency_half_life_days": 21.0,
           "minimum_bucket_coverage": 0.8,
           "absence_probability_threshold": 0.2,
           "absences": [],
           "absence_return_hold_minutes": 120
       },
       "pvforecast": {
           "provider": "PVForecastAkkudoktor",
           "akkudoktor": {
               "backend": "local",
               "resolution_minutes": 15,
               "forecast_days": null,
               "past_days": null,
               "weather_models": [
                   "best_match"
               ],
               "transposition_model": "perez",
               "albedo": 0.25,
               "inverter_efficiency": 0.96,
               "temperature_coefficient": -0.36,
               "apply_iam": true,
               "shift_to_interval_start": true,
               "calibration_enabled": false,
               "calibration_days": 30,
               "calibration_reference_days": 30,
               "calibration_outage_filter_enabled": true,
               "calibration_outage_threshold": 0.55,
               "calibration_min_healthy_days": 3,
               "calibration_azimuth_bin_degrees": 45,
               "calibration_prior_kwh": 5.0,
               "calibration_min_factor": 0.5,
               "calibration_max_factor": 1.5,
               "snow_enabled": false,
               "snow_lookback_days": 7,
               "snow_threshold_snowfall_cm_per_hour": 0.5,
               "snow_threshold_depth_cm": 1.0,
               "snow_feedback_enabled": true,
               "snow_feedback_gain": 0.8,
               "snow_feedback_min_fraction": 0.05,
               "snow_feedback_memory_hours": 12.0,
               "snow_detection_ratio": 0.5
           },
           "adaptive": {
               "backend": "local",
               "resolution_minutes": 15,
               "forecast_days": null,
               "past_days": null,
               "weather_models": [
                   "best_match",
                   "icon_d2"
               ],
               "transposition_model": "perez",
               "albedo": 0.25,
               "inverter_efficiency": 0.96,
               "temperature_coefficient": -0.36,
               "apply_iam": true,
               "shift_to_interval_start": true,
               "calibration_enabled": false,
               "calibration_days": 30,
               "calibration_reference_days": 30,
               "calibration_outage_filter_enabled": true,
               "calibration_outage_threshold": 0.55,
               "calibration_min_healthy_days": 3,
               "calibration_azimuth_bin_degrees": 45,
               "calibration_prior_kwh": 5.0,
               "calibration_min_factor": 0.5,
               "calibration_max_factor": 1.5,
               "snow_enabled": false,
               "snow_lookback_days": 7,
               "snow_threshold_snowfall_cm_per_hour": 0.5,
               "snow_threshold_depth_cm": 1.0,
               "snow_feedback_enabled": true,
               "snow_feedback_gain": 0.8,
               "snow_feedback_min_fraction": 0.05,
               "snow_feedback_memory_hours": 12.0,
               "snow_detection_ratio": 0.5,
               "regional_weather_model": "icon_d2",
               "regional_horizon_hours": 6,
               "learning_days": 21,
               "min_training_days": 5,
               "max_ac_power_w": 0,
               "nominal_total_peakpower_kw": null,
               "diagnostics_days": 7,
               "archive_retention_days": 60,
               "nowcast_enabled": true,
               "trend_enabled": true,
               "solar_response_enabled": true,
               "weather_response_enabled": true,
               "correction_mode": "auto",
               "validation_days": 7,
               "min_validation_days": 3,
               "min_validation_samples": 32,
               "min_validation_improvement": 0.02,
               "training_delay_minutes": 15,
               "total_measurement_key": null,
               "total_curtailment_sensitive": false,
               "total_curtailment_key": null,
               "total_learning_guard_key": null,
               "total_learning_guard_max": null,
               "total_learning_guard_max_gap_seconds": 600
           },
           "pvforecastimport": {
               "import_file_path": null,
               "import_json": null
           },
           "vrm": {
               "token": "your-token",
               "site_id": 12345
           },
           "homeassistant": {
               "base_url": null,
               "token": null,
               "entity_id": "sensor.pv_forecast",
               "attribute": "forecast",
               "datetime_key": "datetime",
               "value_key": "watts",
               "value_unit": "W"
           },
           "pvlib": {},
           "pvnode": {
               "api_key": "",
               "site_id": null,
               "forecast_days": 2
           },
           "forecastsolar": {
               "api_key": null
           },
           "solcast": {
               "api_key": "",
               "site_id": ""
           },
           "planes": [
               {
                   "name": null,
                   "measurement_key": null,
                   "nowcast_reference": false,
                   "curtailment_sensitive": false,
                   "parameters_estimated": false,
                   "correction_group": null,
                   "curtailment_key": null,
                   "learning_guard_key": null,
                   "learning_guard_max": null,
                   "learning_guard_max_gap_seconds": 600,
                   "surface_tilt": 10.0,
                   "surface_azimuth": 180.0,
                   "userhorizon": [
                       10.0,
                       20.0,
                       30.0
                   ],
                   "peakpower": 5.0,
                   "pvtechchoice": "crystSi",
                   "mountingplace": "free",
                   "loss": 14.0,
                   "trackingtype": 0,
                   "optimal_surface_tilt": false,
                   "optimalangles": false,
                   "albedo": null,
                   "module_model": null,
                   "inverter_model": null,
                   "inverter_paco": 6000,
                   "modules_per_string": 20,
                   "strings_per_inverter": 2
               },
               {
                   "name": null,
                   "measurement_key": null,
                   "nowcast_reference": false,
                   "curtailment_sensitive": false,
                   "parameters_estimated": false,
                   "correction_group": null,
                   "curtailment_key": null,
                   "learning_guard_key": null,
                   "learning_guard_max": null,
                   "learning_guard_max_gap_seconds": 600,
                   "surface_tilt": 20.0,
                   "surface_azimuth": 90.0,
                   "userhorizon": [
                       5.0,
                       15.0,
                       25.0
                   ],
                   "peakpower": 3.5,
                   "pvtechchoice": "crystSi",
                   "mountingplace": "free",
                   "loss": 14.0,
                   "trackingtype": 1,
                   "optimal_surface_tilt": false,
                   "optimalangles": false,
                   "albedo": null,
                   "module_model": null,
                   "inverter_model": null,
                   "inverter_paco": 4000,
                   "modules_per_string": 20,
                   "strings_per_inverter": 2
               }
           ],
           "max_planes": 1
       },
       "server": {
           "host": "127.0.0.1",
           "port": 8503,
           "verbose": false,
           "eos_public_url": "https://eos.example.com",
           "startup_eosdash": true,
           "eosdash_host": "127.0.0.1",
           "eosdash_port": 8504,
           "eosdash_public_url": "https://energy.example.com/dashboard",
           "trusted_hosts": null,
           "frame_ancestors": null,
           "eosdash_supervise_interval_sec": 10,
           "run_as_user": null,
           "mdns_enabled": true,
           "mdns_host": null,
           "reload": true
       },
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
           "measurement_max_age_seconds": 600,
           "presence_max_age_seconds": 90
       },
       "utils": {},
       "weather": {
           "provider": "WeatherImport",
           "weatherimport": {
               "import_file_path": null,
               "import_json": null
           }
       }
   }
```
<!-- pyml enable line-length -->
