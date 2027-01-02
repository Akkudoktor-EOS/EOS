"""Privacy classification of the EMS diagnostic configuration snapshot.

A schema check, deliberately white-box: it walks the settings models and the private
snapshot exclusions so that every new setting needs a privacy decision.
"""

from collections.abc import Iterator
from types import UnionType
from typing import Annotated, TypeVar, Union, get_args, get_origin

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.emsdiagnostics import _CONFIG_SNAPSHOT_EXCLUDE
from akkudoktoreos.server.rest.secrets import is_secret_key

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
        "soc_value_steps supported_operation_modes"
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
        "adapter cache database devices elecfee elecprice ems eosdash feedintariff general "
        "gridload load logging measurement optimization prediction presence pvforecast server "
        "thermal utils weather"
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
    "GridLoadCommonSettings": (
        "enabled history_days interval_sec max_gap_seconds planning transformer"
    ),
    "GridLoadPlanningSettings": (
        "enabled export_surcharge_eur_per_kwh feedback_threshold_pct import_surcharge_eur_per_kwh "
        "load_threshold_pct"
    ),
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
    "LocalTransformerSettings": (
        "copper_loss_pct feedback_power_keys household_peak_kw households impedance_voltage_pct "
        "load_power_keys other_load_kw pv_kwp rated_power_kva supply_tolerance_pct "
        "supply_voltage_pct"
    ),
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


def test_config_snapshot_classifies_every_settable_field() -> None:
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
