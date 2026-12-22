"""Local diagnostics for failed energy-management runs."""

import json
import os
from asyncio import CancelledError
from collections.abc import Iterator
from pathlib import Path
from types import UnionType
from typing import Annotated, TypeVar, Union, get_args, get_origin
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    SIMPLE_SOC,
    START,
    configure,
    request_for,
    running_clock,
)
from test_optimizeresponse import body as optimize_body
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.emplan import EnergyManagementPlan, PlanningRejection
from akkudoktoreos.core.ems import EnergyManagement, EnergyManagementStage
from akkudoktoreos.core.emsdiagnostics import (
    _CONFIG_SNAPSHOT_EXCLUDE,
    DiagnosticEvent,
    report_directory,
    report_id_of,
    save_report,
)
from akkudoktoreos.core.emsettings import EnergyManagementMode
from akkudoktoreos.measurement.batterycapacity import BatteryCapacityEstimate
from akkudoktoreos.optimization.request import PlanningRequest
from akkudoktoreos.server.rest.secrets import is_secret_key

REPORT_ID = UUID("b3758592-d92e-4565-8360-57a6b3018330")
PRIVATE_DETAIL = "password=hunter2 token=abc123 location=Berlin"


# Record the review per settings model, independently of the schema, so new fields
# require a privacy decision.
_REPORTED_CONFIG_FIELDS = {
    "AdapterCommonSettings": "homeassistant mqtt nodered provider",
    "AirDistributionSettings": (
        "air_capacity_j_per_k air_temperature_bounds circulation_operation default_fan_level_id "
        "fan_levels kind"
    ),
    "AirFanLevel": "conductance_w_per_k electric_power_w electricity_included_in_cop level_id",
    "BatteriesCommonSettings": (
        "adapter_supports_discharge_limit adapter_supports_peak_shaving "
        "adapter_supports_pv_charge_limit battery_profile capacity_estimation charge_power_step_w "
        "charge_rates charge_start_datetime device_id discharge_rates full_charge_allow_grid "
        "full_charge_completed_measurement_key full_charge_completion full_charge_hold_hours "
        "full_charge_max_hold_hours full_charge_soc_percentage grid_export_rates "
        "levelized_cost_of_storage_amt_kwh max_soc_percentage min_charge_power_w "
        "min_soc_deadline_datetime min_soc_max_duration_h min_soc_percentage profile_adjustment "
        "pv_charge_switchable reserve_mode reserve_soc_percentage reserve_soc_time_windows "
        "soc_value_steps"
    ),
    "BatteryCapacityEstimationSettings": (
        "max_duration_hours measurement_boundary min_soc_change_percentage positive_power power_key"
    ),
    "BatteryProfileAdjustment": (
        "charge_efficiency discharge_efficiency full_charge_detect_percentage "
        "full_charge_interval_days max_charge_power_w max_discharge_power_w nominal_capacity_wh"
    ),
    "CacheCommonSettings": "cleanup_interval",
    "ConfigEOS": (
        "adapter cache database devices elecfee elecprice ems eosdash feedintariff general load "
        "logging measurement optimization prediction presence pvforecast server thermal utils "
        "weather"
    ),
    "CycleTimeWindowSequence": "windows",
    "DatabaseCommonSettings": (
        "autosave_interval_sec batch_size compaction_interval_sec compression_level "
        "initial_load_window_h keep_duration_h provider"
    ),
    "DevicesCommonSettings": (
        "batteries electric_vehicles grid_connection heat_sources home_appliances inverters "
        "max_batteries max_electric_vehicles max_home_appliances max_inverters"
    ),
    "DirectDistributionSettings": "kind",
    "DistributionTemperatureBounds": "max_temperature_c min_temperature_c",
    "EOSdashCommonSettings": "plan",
    "EOSdashPlanSettings": (
        "color energy_kwh factor_percent line_dash plan_table_open price_minor_unit style visible "
        "width"
    ),
    "ElecFeeCommonSettings": "elecfeefixed elecfeeimport provider",
    "ElecFeeFixedCommonSettings": (
        "consumption_amt_kwh consumption_percent_amt feedin_amt_kwh feedin_percent_amt"
    ),
    "ElecPriceCommonSettings": (
        "akkudoktor elecpricefixed elecpriceimport energycharts provider smard tibber"
    ),
    "ElecPriceFixedCommonSettings": "elecprice_marketprice_amt_kwh",
    "ElecPriceSMARDCommonSettings": "filter_id",
    "EnergyManagementCommonSettings": "interval mode startup_delay",
    "FeedInTariffCommonSettings": (
        "direct_marketing_enabled dvhubonline energycharts feedintarifffixed feedintariffimport "
        "provider smard"
    ),
    "FeedInTariffFixedCommonSettings": "feed_in_tariff_amt_kwh",
    "GeneralSettings": "config_save_interval_sec config_save_mode version",
    "GridConnectionSettings": "export_limit_w import_limit_penalty_eur_per_kwh import_limit_w",
    "HeatPumpCOPPoint": "cop delivery_temperature_c outdoor_temperature_c",
    "HeatPumpCapacityPoint": "delivery_temperature_c outdoor_temperature_c thermal_power_w",
    "HeatPumpConfiguration": (
        "custom_profile defrost delivery_temperature_c delivery_temperature_measurement_key "
        "electrical heating_curve preset source_temperature_c source_temperature_measurement_key"
    ),
    "HeatPumpDefrostSettings": (
        "allow_unknown_cop_basis frost_energy_per_defrost_kwh frost_humidity_gate_full_percent "
        "frost_humidity_gate_start_percent frost_rate_per_run_hour frost_zone_end_c "
        "frost_zone_full_below_c mode"
    ),
    "HeatPumpElectricalSettings": (
        "extras_are_outside_cop running_auxiliary_power_w standby_power_w startup_energy_wh "
        "startup_warmup_seconds"
    ),
    "HeatPumpOperatingPoint": (
        "delivery_temperature_c electric_power_w outdoor_temperature_c point_id quality_flags "
        "thermal_power_w"
    ),
    "HeatPumpProfile": (
        "cop_includes_defrost cop_points heat_pump_type maximum_operating_outdoor_temperature_c "
        "minimum_operating_outdoor_temperature_c operating_point_interpolation operating_points "
        "profile_id provenance thermal_max_points thermal_min_points"
    ),
    "HeatPumpProvenance": "electric_power_basis quality",
    "HeatSourceSettings": (
        "comfort_penalty_eur_per_kh device_id electric_power_measurement_key enabled heat_pump "
        "idle_power_tolerance_w kind max_electric_power_w min_electric_power_w "
        "protection_penalty_eur_per_kh shortfall_price_first_eur_per_kh "
        "shortfall_price_second_eur_per_kh thermal_power_idle_electric_threshold_w "
        "thermal_power_is_estimated thermal_power_measurement_key zone_ids"
    ),
    "HomeApplianceCommonSettings": (
        "consumption_wh cycle_time_windows cycles_completed_measurement_key deadline_datetime "
        "deadline_policy device_id duration_h earliest_start_datetime "
        "load_profile_interval_seconds load_profile_power_w min_cycle_gap_h num_cycles "
        "run_started_measurement_key schedule_mode time_windows"
    ),
    "HouseholdInput": "branch key polarity role",
    "HouseholdSettings": "inputs topology",
    "InverterCommonSettings": (
        "battery_id dc_to_ac_efficiency_reference_load_fraction device_id inverter_profile "
        "profile_adjustment"
    ),
    "InverterProfileAdjustment": (
        "ac_charge_limits_total_charge ac_to_dc_efficiency dc_to_ac_efficiency "
        "dc_to_ac_efficiency_curve max_ac_charge_power_w max_power_w nominal_power_w"
    ),
    "LoadAkkudoktorCommonSettings": "loadakkudoktor_year_energy_kwh",
    "LoadCommonSettings": "loadakkudoktor loadimport provider vrm",
    "LoggingCommonSettings": "api_level console_level file_level",
    "MQTTAdapterCommonSettings": "device_ids homeassistant_discovery solution_keys",
    "MeasurementChannelSettings": (
        "integration_method interval_seconds max_gap_seconds quantity timestamp_reference unit"
    ),
    "MeasurementCommonSettings": (
        "channels emr_max_gap_seconds energy_context_seconds grid_export_emr_keys "
        "grid_import_emr_keys historic_hours household load_emr_keys pv_production_emr_keys"
    ),
    "OptimizationCommonSettings": (
        "horizon_hours interval_sec measurement_max_age_seconds penalties search "
        "self_consumption_interpolator tail_horizon_hours terminal_value_euro_per_kwh "
        "terminal_value_mode terminal_value_window_hours"
    ),
    "PVForecastAdaptiveAkkudoktorCommonSettings": (
        "albedo apply_iam archive_retention_days backend calibration_azimuth_bin_degrees "
        "calibration_days calibration_enabled calibration_max_factor calibration_min_factor "
        "calibration_min_healthy_days calibration_outage_filter_enabled "
        "calibration_outage_threshold calibration_prior_kwh calibration_reference_days "
        "correction_mode diagnostics_days forecast_days inverter_efficiency learning_days "
        "max_ac_power_w min_training_days min_validation_days min_validation_improvement "
        "min_validation_samples nominal_total_peakpower_kw nowcast_enabled past_days "
        "regional_horizon_hours regional_weather_model resolution_minutes shift_to_interval_start "
        "snow_detection_ratio snow_enabled snow_feedback_enabled snow_feedback_gain "
        "snow_feedback_memory_hours snow_feedback_min_fraction snow_lookback_days "
        "snow_threshold_depth_cm snow_threshold_snowfall_cm_per_hour solar_response_enabled "
        "temperature_coefficient total_curtailment_key total_curtailment_sensitive "
        "total_learning_guard_key total_learning_guard_max total_learning_guard_max_gap_seconds "
        "total_measurement_key training_delay_minutes transposition_model trend_enabled "
        "validation_days weather_models weather_response_enabled"
    ),
    "PVForecastAkkudoktorLocalCommonSettings": (
        "albedo apply_iam backend calibration_azimuth_bin_degrees calibration_days "
        "calibration_enabled calibration_max_factor calibration_min_factor "
        "calibration_min_healthy_days calibration_outage_filter_enabled "
        "calibration_outage_threshold calibration_prior_kwh calibration_reference_days "
        "forecast_days inverter_efficiency past_days resolution_minutes shift_to_interval_start "
        "snow_detection_ratio snow_enabled snow_feedback_enabled snow_feedback_gain "
        "snow_feedback_memory_hours snow_feedback_min_fraction snow_lookback_days "
        "snow_threshold_depth_cm snow_threshold_snowfall_cm_per_hour temperature_coefficient "
        "transposition_model weather_models"
    ),
    "PVForecastCommonSettings": (
        "adaptive akkudoktor forecastsolar homeassistant max_planes planes provider "
        "pvforecastimport pvlib pvnode solcast vrm"
    ),
    "PVForecastHomeAssistantCommonSettings": "attribute datetime_key value_key value_unit",
    "PVForecastPVNodeCommonSettings": "forecast_days",
    "PVForecastPlaneSetting": (
        "albedo correction_group curtailment_key curtailment_sensitive inverter_model "
        "inverter_paco learning_guard_key learning_guard_max learning_guard_max_gap_seconds loss "
        "measurement_key module_model modules_per_string mountingplace nowcast_reference "
        "optimal_surface_tilt optimalangles parameters_estimated peakpower pvtechchoice "
        "strings_per_inverter surface_azimuth surface_tilt trackingtype"
    ),
    "PredictionCommonSettings": "historic_hours hours",
    "PresenceCommonSettings": (
        "absence_delay_seconds absence_probability_threshold absence_return_hold_minutes "
        "allow_provisional_setback history_days local_correction_seconds minimum_bucket_coverage "
        "minimum_support_days occupancy_hold_seconds provider recency_half_life_days "
        "sample_max_age_seconds zones"
    ),
    "PresenceZoneSettings": "ignore_windows measurement_key",
    "SearchCommonSettings": "effort time_budget_seconds",
    "ServerCommonSettings": (
        "eosdash_supervise_interval_sec mdns_enabled reload startup_eosdash verbose"
    ),
    "ThermalBuildingRC2Parameters": (
        "heat_gain_kelvin_per_kwh mass_capacity_ratio room_loss_per_hour "
        "room_mass_exchange_per_hour"
    ),
    "ThermalComfortBand": "max_temperature_c min_temperature_c target_temperature_c",
    "ThermalCommonSettings": (
        "absence_delay_seconds electric_power_block_seconds measurement_max_age_seconds mode "
        "pattern_polish_seconds plan_ttl_seconds planning_time_limit_seconds "
        "presence_max_age_seconds solver_process_grace_seconds solver_process_memory_limit_mb "
        "tracking zones"
    ),
    "ThermalDistributionMeasurementBindings": (
        "air_temperature_measurement_key buffer_temperature_measurement_key "
        "emitter_temperature_measurement_key water_temperature_measurement_key"
    ),
    "ThermalDistributionObserverSettings": "maximum_emitter_uncertainty_c maximum_steps",
    "ThermalRC2Parameters": (
        "electric_gain_kelvin_per_kwh mass_capacity_ratio room_loss_per_hour "
        "room_mass_exchange_per_hour"
    ),
    "ThermalTrackingSettings": (
        "absence_delay_seconds cold_guard_below_manual_c enabled lease_seconds max_decrease_c "
        "max_increase_c maximum_preheat_temperature_c measured_room_ceiling_above_manual_c "
        "minimum_temperature_c occupied_tolerance_c operation operator_max_age_seconds "
        "presence_max_age_seconds room_max_age_seconds source_max_age_seconds zone_id"
    ),
    "ThermalZoneSettings": (
        "absence_minimum_temperature_c allow_warm_coasting comfort distribution "
        "distribution_measurements distribution_observer enabled minimum_state_history_hours "
        "model_parameters model_reference outdoor_temperature_measurement_key presence_area_id "
        "presence_measurement_key recovery_max_heating_rate_kelvin_per_hour "
        "room_temperature_measurement_key state_history_hours "
        "state_room_observation_window_seconds target_max_age_seconds target_measurement_key "
        "unoccupied_comfort zone_id"
    ),
    "TimeWindow": "date day_of_week duration end_time month start_time",
    "TimeWindowSequence": "windows",
    "ValueTimeWindow": "date day_of_week duration end_time month start_time value",
    "ValueTimeWindowSequence": "windows",
    "WaterBufferSettings": (
        "capacity_j_per_k fluid_specific_heat_j_per_kg_k temperature_bounds "
        "transfer_conductance_w_per_k transfer_mass_flow_kg_per_s"
    ),
    "WaterDistributionSettings": (
        "buffer circulation_operation emitter_capacity_j_per_k emitter_temperature_bounds "
        "emitter_to_room_conductance_w_per_k emitter_type fluid_specific_heat_j_per_kg_k kind "
        "pump_electric_power_w pump_electricity_included_in_cop source_mass_flow_kg_per_s "
        "water_capacity_j_per_k water_temperature_bounds water_to_emitter_conductance_w_per_k"
    ),
    "WaterHeatingCurve": (
        "design_outdoor_temperature_c heating_limit_outdoor_temperature_c max_flow_temperature_c "
        "min_flow_temperature_c reference_room_temperature_c room_target_correction_gain"
    ),
    "WeatherCommonSettings": "provider weatherimport",
}

_MASKED_CONFIG_PATHS = {
    "adapter.homeassistant.token",
    "adapter.mqtt.password",
    "elecprice.tibber.access_token",
    "load.vrm.token",
    "pvforecast.forecastsolar.api_key",
    "pvforecast.homeassistant.token",
    "pvforecast.pvnode.api_key",
    "pvforecast.solcast.api_key",
    "pvforecast.vrm.token",
}


def _config_fields(annotation: object, prefix: str = "") -> Iterator[tuple[str, str, FieldInfo]]:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType, tuple):
        for item in args:
            yield from _config_fields(item, f"{prefix}.*" if origin is tuple else prefix)
    elif origin is Annotated:
        yield from _config_fields(args[0], prefix)
    elif origin in (dict, list) and args:
        yield from _config_fields(args[-1], f"{prefix}.*")
    elif isinstance(annotation, TypeVar) and annotation.__bound__ is not None:
        yield from _config_fields(annotation.__bound__, prefix)
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        for name, field in annotation.model_fields.items():
            path = f"{prefix}.{name}" if prefix else name
            yield path, annotation.__name__, field
            yield from _config_fields(field.annotation, path)


def _exclude_paths(exclude: object, prefix: str = "") -> Iterator[str]:
    if isinstance(exclude, set):
        for name in exclude:
            yield f"{prefix}{name}"
    elif isinstance(exclude, dict):
        for name, child in exclude.items():
            path = f"{prefix}{'*' if name == '__all__' else name}"
            if child is True:
                yield path
            else:
                yield from _exclude_paths(child, f"{path}.")


@pytest.fixture
def report_dir(config_eos: ConfigEOS) -> Path:
    output = config_eos.general.data_output_path
    assert output is not None
    return output / "ems-reports"


class TestSaveReport:
    """Verify the files produced by the public report writer."""

    stage = EnergyManagementStage.DATA_ACQUISITION

    def test_config_snapshot_classifies_every_settable_field(self) -> None:
        rows = list(_config_fields(ConfigEOS))
        fields = {path: field for path, _, field in rows}
        snapshot_exclusions = set(_exclude_paths(_CONFIG_SNAPSHOT_EXCLUDE))
        omitted_roots = snapshot_exclusions | {
            path for path, field in fields.items() if field.exclude
        }
        omitted_prefixes = tuple(f"{path}." for path in omitted_roots)
        omitted = {
            path for path in fields if path in omitted_roots or path.startswith(omitted_prefixes)
        }
        masked = {
            path for path in fields.keys() - omitted if is_secret_key(path.rpartition(".")[2])
        }
        reported = {
            (model, path.rpartition(".")[2])
            for path, model, _ in rows
            if path not in omitted and path not in masked
        }
        expected_reported = {
            (model, name)
            for model, names in _REPORTED_CONFIG_FIELDS.items()
            for name in names.split()
        }

        differences = [
            f"{label}: unexpected {sorted(actual - expected)}, missing {sorted(expected - actual)}"
            for label, actual, expected in (
                ("reported", reported, expected_reported),
                ("masked", masked, _MASKED_CONFIG_PATHS),
            )
            if actual != expected
        ]
        if stale := sorted(snapshot_exclusions - fields.keys()):
            differences.append(f"excluded paths missing from the schema: {stale}")
        # Redaction masks scalar values and walks into collections instead.
        non_text_secrets = sorted(
            path for path in masked if fields[path].annotation not in (str, str | None)
        )
        if non_text_secrets:
            differences.append(f"masked fields with changed types: {non_text_secrets}")
        assert not differences, (
            "Classify changed ConfigEOS fields for the EMS diagnostic snapshot and update "
            "docs/akkudoktoreos/logging.md.\n" + "\n".join(differences)
        )

    def test_config_snapshot_omits_private_settings(
        self, config_eos: ConfigEOS, tmp_path: Path
    ) -> None:
        data_folder = tmp_path / "private-data-folder"
        data_folder.mkdir()
        import_file = tmp_path / "private-input.json"
        import_file.write_text("{}")
        imports = {
            "import_file_path": import_file,
            "import_json": '{"password":"private-import-password","address":"private-address"}',
        }
        schedule_window = {
            "start_time": "15:00",
            "duration": "2 hours",
            "day_of_week": "Montag",
            "locale": "de_AT",
        }
        config_eos.merge_settings_from_dict(
            {
                "general": {
                    "data_folder_path": data_folder,
                    "data_output_subpath": "private-output",
                    "latitude": 52.520008,
                    "longitude": 13.404954,
                    "timezone_override": "Pacific/Chatham",
                },
                "cache": {"subpath": "private-cache"},
                "ems": {"notify_url": "https://private-hook.local"},
                "server": {
                    "host": "192.0.2.150",
                    "port": 42501,
                    "eosdash_host": "192.0.2.151",
                    "eosdash_port": 42502,
                    "eosdash_public_url": "https://private-proxy.local",
                    "mdns_host": "192.0.2.152",
                },
                "adapter": {
                    "homeassistant": {
                        "base_url": "https://private-ha.local",
                        "token": "private-ha-token",
                        "config_entity_ids": {"private-setting": "sensor.private-config"},
                        "load_emr_entity_ids": ["sensor.private-load"],
                        "grid_export_emr_entity_ids": ["sensor.private-export"],
                        "grid_import_emr_entity_ids": ["sensor.private-import"],
                        "pv_production_emr_entity_ids": ["sensor.private-pv"],
                        "device_measurement_entity_ids": {"private-device": "sensor.private-power"},
                        "device_instruction_entity_ids": ["sensor.eos_private-instruction"],
                        "solution_entity_ids": ["sensor.eos_private-solution"],
                    },
                    "mqtt": {
                        "host": "private-broker.local",
                        "port": 42503,
                        "username": "private-user",
                        "password": "private-mqtt-password",
                        "base_topic": "private-topic",
                        "discovery_prefix": "private-discovery",
                    },
                    "nodered": {"host": "192.0.2.153", "port": 42504},
                },
                "elecfee": {"elecfeeimport": imports},
                "elecprice": {
                    "elecpriceimport": imports,
                    "energycharts": {"bidding_zone": "SE4"},
                    "smard": {"region": "private-region"},
                    "tibber": {"access_token": "private-tibber-token", "home_id": "private-home"},
                },
                "feedintariff": {
                    "feedintariffimport": imports,
                    "energycharts": {"bidding_zone": "NO2"},
                    "dvhubonline": {
                        "base_url": "https://private-tariff.local",
                        "zone": "private-zone",
                    },
                },
                "eosdash": {
                    "plan": {
                        "alias": {"grid": "private-chart-location"},
                        "device_alias": {"bat1": "private-battery-location"},
                    }
                },
                "load": {
                    "loadimport": imports,
                    "vrm": {"site_id": 9152001, "token": "private-load-token"},
                },
                "presence": {
                    "absences": [
                        {
                            "start": "2037-03-12T09:13:28+12:45",
                            "end": "2037-03-19T12:36:25+12:45",
                            "label": "private-travel-destination",
                        }
                    ]
                },
                "pvforecast": {
                    "pvforecastimport": imports,
                    "homeassistant": {
                        "base_url": "https://private-forecast.local",
                        "token": "private-forecast-token",
                        "entity_id": "sensor.private-forecast",
                    },
                    "planes": [{"name": "private-pv-plane", "userhorizon": [22.765432]}],
                    "pvnode": {"api_key": "private-pvnode-key", "site_id": "private-pvnode-site"},
                    "solcast": {
                        "api_key": "private-solcast-key",
                        "site_id": "private-solcast-site",
                    },
                    "vrm": {"site_id": 9152002, "token": "private-pv-token"},
                    "forecastsolar": {"api_key": "private-forecastsolar-key"},
                },
                "weather": {"weatherimport": imports},
                "devices": {
                    "batteries": {
                        "bat1": {
                            **SIMPLE_DEVICES["batteries"]["bat1"],
                            "charge_start_datetime": "2037-03-11T09:00:00+12:45",
                            "min_soc_deadline_datetime": "2037-03-11T10:00:00+12:45",
                        }
                    },
                    "electric_vehicles": {
                        "ev1": {
                            **SIMPLE_DEVICES["electric_vehicles"]["ev1"],
                            "charge_start_datetime": "2037-03-11T11:00:00+12:45",
                            "min_soc_deadline_datetime": "2037-03-11T12:00:00+12:45",
                        }
                    },
                    "home_appliances": {
                        "dishwasher": {
                            **SIMPLE_DEVICES["home_appliances"]["dishwasher"],
                            "earliest_start_datetime": "2037-03-11T13:00:00+12:45",
                            "deadline_datetime": "2037-03-11T14:00:00+12:45",
                            "time_windows": {"windows": [schedule_window]},
                            "cycle_time_windows": {"windows": [{**schedule_window, "value": 0}]},
                        }
                    },
                    "heat_sources": {
                        "hp1": {
                            "kind": "heat_pump",
                            "max_electric_power_w": 3000,
                            "heat_pump": {
                                "custom_profile": {
                                    "profile_id": "test-profile",
                                    "heat_pump_type": "air_to_water",
                                    "thermal_max_points": [
                                        {
                                            "outdoor_temperature_c": 7,
                                            "delivery_temperature_c": 35,
                                            "thermal_power_w": 4000,
                                        }
                                    ],
                                    "operating_points": [
                                        {
                                            "outdoor_temperature_c": 7,
                                            "delivery_temperature_c": 35,
                                            "thermal_power_w": 4000,
                                            "electric_power_w": 1000,
                                            "point_id": "test",
                                            "source": "private-operating-source",
                                        }
                                    ],
                                    "provenance": {
                                        "source": "private-profile-source",
                                        "quality": "user_supplied",
                                        "source_sha256": "a1b2" * 16,
                                        "assumptions": ["private-profile-assumption"],
                                    },
                                },
                            },
                        },
                    },
                },
            }
        )
        config_eos.server = config_eos.server.model_copy(update={"run_as_user": "private-os-user"})
        assert config_eos.devices.batteries is not None
        assert config_eos.devices.electric_vehicles is not None
        for device in (
            config_eos.devices.batteries["bat1"],
            config_eos.devices.electric_vehicles["ev1"],
        ):
            device.capacity_estimate = BatteryCapacityEstimate(
                battery_id=device.device_id,
                start=START,
                end=START.add(hours=1),
                soc_reference="test",
                start_soc_percentage=25,
                end_soc_percentage=50,
                estimated_capacity_wh=8000,
                configured_capacity_wh=8000,
                capacity_change_percentage=0,
                model_end_soc_percentage_unclipped=50,
                model_soc_error_percentage_points=0,
                charge_energy_wh=2000,
                discharge_energy_wh=0,
                stored_energy_change_wh=2000,
                charging_efficiency=1,
                discharging_efficiency=1,
                power_key="test_power",
                positive_power="charge",
                integration_method="step",
                coverage_seconds=3600,
                samples_used=4,
                warnings=["private-capacity-measurement"],
            )
        output = data_folder / "private-output"

        identifier = save_report(
            RuntimeError(PRIVATE_DETAIL),
            [DiagnosticEvent.RUN_STARTED],
            stage=self.stage,
            config=config_eos,
        )

        content = (output / "ems-reports" / f"{identifier}.json").read_text()
        report = json.loads(content)
        assert report["report_id"] == str(identifier)
        assert report["error"] == "RuntimeError"
        assert report["timestamp"].endswith("Z")
        assert {"algorithm", "horizon_hours", "interval_seconds"}.isdisjoint(report)
        settings = report["config"]
        assert settings["adapter"]["homeassistant"]["token"] == "***"
        assert settings["adapter"]["mqtt"]["password"] == "***"
        assert settings["pvforecast"]["pvnode"]["api_key"] == "***"
        assert settings["devices"]["heat_sources"]["hp1"]["max_electric_power_w"] == 3000
        battery = settings["devices"]["batteries"]["bat1"]
        vehicle = settings["devices"]["electric_vehicles"]["ev1"]
        appliance = settings["devices"]["home_appliances"]["dishwasher"]
        assert battery["charge_start_datetime"] == "2037-03-10T20:15:00Z"
        assert battery["min_soc_deadline_datetime"] == "2037-03-10T21:15:00Z"
        assert vehicle["charge_start_datetime"] == "2037-03-10T22:15:00Z"
        assert vehicle["min_soc_deadline_datetime"] == "2037-03-10T23:15:00Z"
        assert appliance["earliest_start_datetime"] == "2037-03-11T00:15:00Z"
        assert appliance["deadline_datetime"] == "2037-03-11T01:15:00Z"
        window = appliance["time_windows"]["windows"][0]
        cycle_window = appliance["cycle_time_windows"]["windows"][0]
        assert window["day_of_week"] == 0
        assert cycle_window["value"] == 0
        assert "locale" not in window
        assert "locale" not in cycle_window
        assert "file_path" not in settings["logging"]
        assert {
            "latitude",
            "longitude",
            "timezone",
            "timezone_override",
            "data_folder_path",
            "data_output_subpath",
            "data_output_path",
            "config_folder_path",
            "config_file_path",
        }.isdisjoint(settings["general"])
        for value in (
            "private-",
            "private_",
            "hunter2",
            "abc123",
            "Berlin",
            "52.520008",
            "13.404954",
            "Pacific/Chatham",
            "192.0.2.150",
            "192.0.2.151",
            "192.0.2.152",
            "192.0.2.153",
            "42501",
            "42502",
            "42503",
            "42504",
            "9152001",
            "9152002",
            "22.765432",
            "2037-03-12",
            "2037-03-19",
            "+12:45",
            "SE4",
            "NO2",
            "de_AT",
            "a1b2" * 16,
        ):
            assert value not in content

    @pytest.mark.parametrize("explicit", [True, False], ids=["cause", "context"])
    def test_traceback_points_at_the_raising_functions(
        self, config_eos: ConfigEOS, report_dir: Path, explicit: bool
    ) -> None:
        def raise_with_cause() -> None:
            try:
                report_directory(None)
            except FileNotFoundError as cause:
                if explicit:
                    raise RuntimeError(PRIVATE_DETAIL) from cause
                raise RuntimeError(PRIVATE_DETAIL)

        with pytest.raises(RuntimeError) as caught:
            raise_with_cause()

        exception = caught.value
        cause = exception.__cause__ if explicit else exception.__context__
        assert cause is not None
        assert exception.__traceback__ is not None and exception.__traceback__.tb_next is not None
        assert cause.__traceback__ is not None and cause.__traceback__.tb_next is not None
        identifier = save_report(exception, [], stage=self.stage, config=config_eos)

        content = (report_dir / f"{identifier}.json").read_text()
        outer, inner = json.loads(content)["traceback"]
        assert outer["error"] == "RuntimeError"
        assert outer["frames"][-1] == {
            "function": "raise_with_cause",
            "line": exception.__traceback__.tb_next.tb_lineno,
        }
        assert inner["error"] == "FileNotFoundError"
        assert inner["frames"][-1] == {
            "file": "core/emsdiagnostics.py",
            "line": cause.__traceback__.tb_next.tb_lineno,
            "function": "report_directory",
        }
        assert PRIVATE_DETAIL not in content
        assert __file__ not in content

    def test_replaces_only_the_oldest_report(self, config_eos: ConfigEOS, report_dir: Path) -> None:
        sut = save_report
        directory = report_dir
        existing = []
        for index in range(1, 11):
            path = (
                directory / f"{sut(RuntimeError(), [], stage=self.stage, config=config_eos)}.json"
            )
            existing.append(path)
            os.utime(path, (index, index))
        unrelated = directory / "other.json"
        unrelated.write_text("{}")
        os.utime(unrelated, (0, 0))

        identifier = sut(
            RuntimeError(), [DiagnosticEvent.RUN_STARTED], stage=self.stage, config=config_eos
        )

        assert len(list(directory.glob("*.json"))) == 11
        assert set(directory.iterdir()) == {
            *existing[1:],
            unrelated,
            directory / f"{identifier}.json",
        }

    def test_refuses_linked_report_directory(
        self, config_eos: ConfigEOS, report_dir: Path, tmp_path: Path
    ) -> None:
        sut = save_report
        target = tmp_path / "outside"
        target.mkdir()
        report_dir.parent.mkdir(exist_ok=True)
        report_dir.symlink_to(target, target_is_directory=True)

        with pytest.raises(OSError):
            sut(RuntimeError(), [], stage=self.stage, config=config_eos)

        assert not list(target.iterdir())


@pytest.mark.usefixtures("ems_world")
class TestEnergyManagementRun:
    """Capture unexpected failures without changing the outcome of the run."""

    @pytest.fixture
    def sut(self, config_eos: ConfigEOS) -> EnergyManagement:
        configure(config_eos, SIMPLE_DEVICES)
        return EnergyManagement()

    @pytest.fixture
    def provider_error(self) -> RuntimeError:
        return RuntimeError(PRIVATE_DETAIL)

    @pytest.fixture
    def interrupted_request(
        self, monkeypatch: pytest.MonkeyPatch, provider_error: RuntimeError
    ) -> PlanningRequest:
        request = request_for(3600, SIMPLE_SOC)
        request.forecasts.total_load = None
        provider = Mock(key_to_raw_series=AsyncMock(side_effect=provider_error))
        monkeypatch.setattr(PlanningRequest, "prediction", provider)
        return request

    @pytest.mark.asyncio
    async def test_interrupted_forecast_records_traceback(
        self, sut: EnergyManagement, interrupted_request: PlanningRequest, report_dir: Path
    ) -> None:
        with pytest.raises(RuntimeError):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, interrupted_request)

        (path,) = report_dir.glob("*.json")
        (failure,) = json.loads(path.read_text())["traceback"]
        assert failure["error"] == "RuntimeError"
        assert failure["frames"]
        assert sut.stage() == EnergyManagementStage.IDLE

    @pytest.mark.asyncio
    async def test_unwritable_storage_preserves_original_error(
        self,
        sut: EnergyManagement,
        interrupted_request: PlanningRequest,
        report_dir: Path,
        provider_error: RuntimeError,
    ) -> None:
        report_dir.parent.mkdir(parents=True, exist_ok=True)
        report_dir.touch()

        with pytest.raises(RuntimeError) as caught:
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, interrupted_request)

        assert caught.value is provider_error
        assert report_id_of(caught.value) is None

    @pytest.mark.asyncio
    async def test_warm_start_failure_preserves_previous_plan_and_snapshots_config(
        self, sut: EnergyManagement, report_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        previous = Mock(spec=EnergyManagementPlan)
        monkeypatch.setattr(EnergyManagement, "_plan", previous)
        request = request_for(3600, SIMPLE_SOC)

        def fail_after_config_change(task: object, plan: object) -> None:
            sut.config.set_nested_value("optimization/horizon_hours", 12)
            sut.config.set_nested_value("optimization/interval_sec", 900)
            raise RuntimeError(PRIVATE_DETAIL)

        with (
            patch("akkudoktoreos.optimization.planner.run_planning"),
            patch(
                "akkudoktoreos.optimization.planner.warm_start_of",
                side_effect=fail_after_config_change,
            ),
            pytest.raises(RuntimeError),
        ):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, request)

        assert sut.plan() is previous
        (path,) = report_dir.glob("*.json")
        content = path.read_text()
        report = json.loads(content)
        assert report["stage"] == "OPTIMIZATION"
        assert report["algorithm"] == "OHMRAKEL42"
        assert report["horizon_hours"] == 12
        assert report["interval_seconds"] == 900
        assert report["config"]["optimization"]["horizon_hours"] == 12
        assert report["config"]["optimization"]["interval_sec"] == 900
        assert "bat1" in report["config"]["devices"]["batteries"]
        assert report["events"] == [
            DiagnosticEvent.RUN_STARTED,
            DiagnosticEvent.PREDICTION_STARTED,
            DiagnosticEvent.OPTIMIZATION_STARTED,
            DiagnosticEvent.TASK_RESOLVED,
            DiagnosticEvent.OPTIMIZATION_FAILED,
        ]
        for value in ("hunter2", "abc123", "Berlin", "latitude", "longitude"):
            assert value not in content

    @pytest.mark.asyncio
    async def test_recovered_prediction_error_creates_no_report(
        self, sut: EnergyManagement, report_dir: Path, config_eos: ConfigEOS
    ) -> None:
        config_eos.set_nested_value("ems/mode", "PREDICTION")

        with patch.object(sut.prediction, "update_data", side_effect=RuntimeError):
            await sut.run(START)

        assert not report_dir.exists()

    @pytest.mark.asyncio
    async def test_invalid_forecast_creates_no_report(
        self, sut: EnergyManagement, report_dir: Path
    ) -> None:
        request = request_for(3600, SIMPLE_SOC)
        request.forecasts.total_load = []

        with pytest.raises(ValueError):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, request)

        assert not report_dir.exists()

    @pytest.mark.asyncio
    async def test_rejection_after_task_resolution_creates_no_report(
        self, sut: EnergyManagement, report_dir: Path
    ) -> None:
        request = request_for(3600, SIMPLE_SOC)

        with pytest.raises(PlanningRejection, match="^Unknown devices in changed_devices"):
            await sut.run(
                START, EnergyManagementMode.OPTIMIZATION, request, changed_devices=["unknown"]
            )

        assert not report_dir.exists()

    @pytest.mark.asyncio
    async def test_value_error_after_task_resolution_creates_report(
        self, sut: EnergyManagement, report_dir: Path
    ) -> None:
        request = request_for(3600, SIMPLE_SOC)

        with (
            patch(
                "akkudoktoreos.optimization.planner.run_planning",
                side_effect=ValueError(PRIVATE_DETAIL),
            ),
            pytest.raises(ValueError) as caught,
        ):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, request)

        identifier = report_id_of(caught.value)
        assert identifier is not None
        assert (report_dir / f"{identifier}.json").is_file()

    @pytest.mark.asyncio
    async def test_cancelled_run_creates_no_report(
        self, sut: EnergyManagement, report_dir: Path
    ) -> None:
        with (
            patch.object(sut.adapter, "update_data", side_effect=CancelledError),
            pytest.raises(CancelledError),
        ):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION)

        assert not report_dir.exists()
        assert sut.stage() == EnergyManagementStage.IDLE


class TestReportApi:
    """Correlate failures with local reports and control file access."""

    @pytest.fixture
    def sut(self, config_eos: ConfigEOS) -> TestClient:
        from akkudoktoreos.server import eos

        return TestClient(eos.app, raise_server_exceptions=False)

    @pytest.mark.usefixtures("ems_world")
    @pytest.mark.parametrize(
        ("endpoint", "status", "body"),
        [
            (
                "/v1/energy-management/run",
                422,
                request_for(3600, SIMPLE_SOC).model_dump(mode="json", exclude_unset=True),
            ),
            ("/v1/optimize", 503, optimize_body()),
        ],
    )
    def test_planning_failure_detail(
        self,
        endpoint: str,
        status: int,
        body: dict[str, object],
        sut: TestClient,
        config_eos: ConfigEOS,
        report_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        configure(config_eos, SIMPLE_DEVICES)
        monkeypatch.setattr(ems_module, "to_datetime", running_clock(ems_module.to_datetime))
        config_error = "Flat appliance load requires duration and consumption."
        provider = Mock(key_to_raw_series=AsyncMock(side_effect=ValueError(config_error)))
        with monkeypatch.context() as resolving:
            resolving.setattr(PlanningRequest, "prediction", provider)
            response = sut.post(endpoint, json={})
        assert response.status_code == status
        assert response.json()["detail"] == config_error
        assert "report_id" not in response.json()
        assert not report_dir.exists()

        violation = "The plan violates the allowed values."
        with patch(
            "akkudoktoreos.optimization.planner.run_planning", side_effect=ValueError(violation)
        ):
            response = sut.post(endpoint, json=body)
        assert response.status_code == status
        assert response.json()["detail"] == violation
        identifier = response.json()["report_id"]
        assert (report_dir / f"{identifier}.json").is_file()

    @pytest.mark.usefixtures("ems_world")
    def test_failed_run_links_to_local_report(
        self,
        sut: TestClient,
        config_eos: ConfigEOS,
        report_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        configure(config_eos, SIMPLE_DEVICES)
        monkeypatch.setattr(ems_module, "to_datetime", running_clock(ems_module.to_datetime))
        provider = Mock(key_to_raw_series=AsyncMock(side_effect=RuntimeError(PRIVATE_DETAIL)))
        monkeypatch.setattr(PlanningRequest, "prediction", provider)

        response = sut.post("/v1/energy-management/run", json={})

        assert response.status_code == 500
        identifier = response.json()["report_id"]
        report = json.loads((report_dir / f"{identifier}.json").read_text())
        assert report["report_id"] == identifier
        assert "hunter2" not in response.text

    @pytest.mark.usefixtures("ems_world")
    def test_explicit_prediction_failure_creates_no_report(
        self, sut: TestClient, report_dir: Path
    ) -> None:
        error = RuntimeError(PRIVATE_DETAIL)
        with patch.object(EnergyManagement.prediction, "update_data", side_effect=error):
            response = sut.post("/v1/prediction/update")

        assert response.status_code == 503
        assert "report_id" not in response.json()
        assert PRIVATE_DETAIL not in response.text
        assert not report_dir.exists()

    @pytest.mark.parametrize("download", [False, True])
    def test_returns_exact_report_for_review_or_download(
        self, sut: TestClient, report_dir: Path, download: bool
    ) -> None:
        report_dir.mkdir(parents=True)
        content = json.dumps({"report_id": str(REPORT_ID)}).encode()
        (report_dir / f"{REPORT_ID}.json").write_bytes(content)

        response = sut.get(
            f"/v1/energy-management/reports/{REPORT_ID}",
            params={"download": True} if download else {},
        )

        assert response.status_code == 200
        assert response.content == content
        assert response.headers["cache-control"] == "no-store"
        expected = f'attachment; filename="{REPORT_ID}.json"' if download else None
        assert response.headers.get("content-disposition") == expected

    @pytest.mark.parametrize("linked", [False, True], ids=["missing", "symlink"])
    def test_refuses_unavailable_reports(
        self, sut: TestClient, report_dir: Path, linked: bool
    ) -> None:
        if linked:
            report_dir.mkdir(parents=True)
            private = report_dir.parent / "private.json"
            private.write_text(PRIVATE_DETAIL)
            (report_dir / f"{REPORT_ID}.json").symlink_to(private)

        response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 404
        assert PRIVATE_DETAIL not in response.text

    def test_rejects_linked_report_directory(
        self, sut: TestClient, report_dir: Path, tmp_path: Path
    ) -> None:
        target = tmp_path / "private-reports"
        target.mkdir()
        (target / f"{REPORT_ID}.json").write_text(PRIVATE_DETAIL)
        report_dir.parent.mkdir(parents=True, exist_ok=True)
        report_dir.symlink_to(target, target_is_directory=True)

        response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 500
        assert response.json()["title"] == "Internal Server Error"
        assert PRIVATE_DETAIL not in response.text

    def test_reports_permission_failure(self, sut: TestClient, report_dir: Path) -> None:
        report_dir.mkdir(parents=True)
        (report_dir / f"{REPORT_ID}.json").write_text("{}")

        with patch.object(Path, "read_bytes", side_effect=PermissionError(PRIVATE_DETAIL)):
            response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 500
        assert response.json()["title"] == "Internal Server Error"
        assert PRIVATE_DETAIL not in response.text
