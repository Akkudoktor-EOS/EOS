"""Tests for the readiness of the configuration (what EOS still needs)."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS, GeneralSettings
from akkudoktoreos.config.readiness import (
    PROVIDER_REQUIREMENTS,
    PV_PLANES,
    check_devices,
    check_homeassistant,
    check_horizon,
    check_load,
    check_location,
    check_measurements,
    check_prices,
    check_pv,
    check_weather,
    config_readiness,
    config_value,
)
from akkudoktoreos.core.coreabc import get_adapter
from akkudoktoreos.server import eos
from akkudoktoreos.server.eos import app

DEFAULT_LOCATION = (
    GeneralSettings.model_fields["latitude"].default,
    GeneralSettings.model_fields["longitude"].default,
)


@pytest.fixture
def config(config_eos: ConfigEOS) -> dict[str, Any]:
    """The default EOS configuration as the EOS server reports it."""
    return json.loads(config_eos.model_dump_json())


def set_value(config: dict[str, Any], name: str, value: Any) -> None:
    """Set a value of the reported configuration, creating missing levels."""
    *path, key = name.split(".")
    level = config
    for part in path:
        if not isinstance(level.get(part), dict):
            level[part] = {}
        level = level[part]
    level[key] = value


# Orientation of a plane, needed by most PV providers
GEOMETRY = {"surface_tilt": 30, "surface_azimuth": 180}

# Prediction providers the readiness does not check, and why
NOT_CHECKED = {"PresenceHistory": "presence is optional and needs no setup"}


class TestProviderRequirements:
    """Every provider has its requirements decided."""

    @pytest.mark.parametrize("prediction", sorted(PROVIDER_REQUIREMENTS))
    def test_every_provider_is_listed(self, config, prediction):
        """A new provider must not silently pass the checks without a decision."""
        assert set(PROVIDER_REQUIREMENTS[prediction]) == set(
            config_value(config, f"{prediction}.providers")
        )

    def test_every_registered_provider_is_listed(self, config_eos):
        """Also a new kind of prediction must not bypass the table."""
        from akkudoktoreos.prediction.prediction import prediction_providers

        listed = {
            provider for providers in PROVIDER_REQUIREMENTS.values() for provider in providers
        }
        registered = {provider.provider_id() for provider in prediction_providers()}
        assert registered - set(NOT_CHECKED) == listed

    def test_every_prediction_with_providers_is_listed(self, config):
        """The settings sections that select a provider are the ones of the table."""
        sections = {
            name
            for name, section in config.items()
            if isinstance(section, dict) and "providers" in section
        }
        # The adapters are checked in measurements and homeassistant, the database is no setup
        assert sections - {"adapter", "database"} == set(PROVIDER_REQUIREMENTS)

    def test_required_settings_exist(self, config):
        """A renamed setting must not silently drop out of the checks."""
        for prediction, providers in PROVIDER_REQUIREMENTS.items():
            for provider, names in providers.items():
                for name in names:
                    if name == PV_PLANES:
                        continue
                    parent, key = name.rsplit(".", 1)
                    assert key in (config_value(config, parent) or {}), f"{provider}: {name}"


class TestChecks:
    """What the areas report as still to do."""

    def test_location_default(self, config):
        todo = check_location(config, DEFAULT_LOCATION)
        assert len(todo) == 1
        assert "default" in todo[0]

    def test_location_set(self, config):
        set_value(config, "general.latitude", 48.137)
        set_value(config, "general.longitude", 11.575)
        set_value(config, "general.timezone", "Europe/Berlin")
        assert check_location(config, DEFAULT_LOCATION) == []

    def test_location_missing(self, config):
        set_value(config, "general.latitude", None)
        todo = check_location(config, DEFAULT_LOCATION)
        assert len(todo) == 1
        assert "not set" in todo[0]

    def test_location_without_timezone(self, config):
        set_value(config, "general.latitude", 48.137)
        set_value(config, "general.timezone", None)
        todo = check_location(config, DEFAULT_LOCATION)
        assert len(todo) == 1
        assert "time zone" in todo[0]

    def test_horizon_done(self, config):
        set_value(config, "ems.mode", "OPTIMIZATION")
        assert check_horizon(config) == []

    def test_horizon_disabled(self, config):
        set_value(config, "ems.mode", "DISABLED")
        todo = check_horizon(config)
        assert len(todo) == 1
        assert "DISABLED" in todo[0]

    @pytest.mark.parametrize("hours", [None, 12])
    def test_horizon_prediction_too_short(self, config, hours):
        set_value(config, "ems.mode", "OPTIMIZATION")
        set_value(config, "optimization.horizon_hours", 24)
        set_value(config, "prediction.hours", hours)
        todo = check_horizon(config)
        assert len(todo) == 1
        assert "optimization.horizon_hours (24)" in todo[0]

    def test_pv(self, config):
        set_value(config, "pvforecast.provider", None)
        assert "can not plan without a PV forecast" in check_pv(config)[0]

        set_value(config, "pvforecast.provider", "PVForecastAkkudoktor")
        set_value(config, "pvforecast.planes", None)
        assert "at least one plane" in check_pv(config)[0]
        set_value(config, "pvforecast.planes", [{"peakpower": None}])
        assert "at least one plane" in check_pv(config)[0]
        set_value(
            config, "pvforecast.planes", [{**GEOMETRY, "peakpower": 8.0, "inverter_paco": 8000}]
        )
        assert check_pv(config) == []

        set_value(config, "pvforecast.provider", "PVForecastSolcast")
        set_value(config, "pvforecast.solcast.api_key", "")
        set_value(config, "pvforecast.solcast.site_id", "abcd")
        assert check_pv(config) == ["pvforecast.solcast.api_key is not set."]

        set_value(config, "pvforecast.provider", "PVForecastImport")
        assert check_pv(config) == []

    def test_pv_akkudoktor_needs_the_inverter_of_every_plane(self, config):
        set_value(config, "pvforecast.provider", "PVForecastAkkudoktor")
        set_value(config, "pvforecast.akkudoktor.backend", "remote")
        set_value(
            config,
            "pvforecast.planes",
            [
                {**GEOMETRY, "peakpower": 5.0, "inverter_paco": 5000},
                {**GEOMETRY, "peakpower": 3.0, "inverter_paco": None},
                {**GEOMETRY, "peakpower": None, "inverter_paco": 3000},
                {"peakpower": 3.0, "inverter_paco": 3000, "surface_tilt": None},
            ],
        )
        assert check_pv(config) == [
            "Plane 1 of pvforecast.planes has no inverter_paco.",
            "Plane 2 of pvforecast.planes has no peakpower.",
            "Plane 3 of pvforecast.planes has no surface_tilt, surface_azimuth.",
        ]
        set_value(config, "pvforecast.akkudoktor.backend", "local")
        assert check_pv(config) == []

    def test_pv_forecastsolar_needs_every_plane(self, config):
        set_value(config, "pvforecast.provider", "PVForecastForecastSolar")
        set_value(config, "pvforecast.planes", [{**GEOMETRY, "peakpower": 5.0}, {**GEOMETRY}])
        assert check_pv(config) == ["Plane 1 of pvforecast.planes has no peakpower."]

    def test_pv_pvlib_needs_the_models_of_every_plane(self, config):
        set_value(config, "pvforecast.provider", "PVForecastPVLib")
        set_value(config, "pvforecast.planes", None)
        assert check_pv(config) == [
            "PVForecastPVLib needs at least one plane in pvforecast.planes."
        ]
        plane = {
            "surface_tilt": 30,
            "surface_azimuth": 180,
            "module_model": "module",
            "inverter_model": "inverter",
            "modules_per_string": 10,
            "strings_per_inverter": 1,
        }
        # No peak power needed: PVLib calculates it from the models
        set_value(
            config,
            "pvforecast.planes",
            [plane, {**plane, "module_model": None}, {**plane, "inverter_model": " "}],
        )
        assert check_pv(config) == [
            "Plane 1 of pvforecast.planes has no module_model.",
            "Plane 2 of pvforecast.planes has no inverter_model.",
        ]

    def test_pv_adaptive_needs_measurement_keys(self, config):
        set_value(config, "pvforecast.provider", "PVForecastAdaptiveAkkudoktor")
        set_value(config, "pvforecast.adaptive.total_measurement_key", None)
        one = {"peakpower": 5.0, "measurement_key": "pv1"}
        set_value(config, "pvforecast.planes", [one, {"peakpower": 3.0}])
        assert "needs pvforecast.adaptive.total_measurement_key" in check_pv(config)[0]
        set_value(config, "pvforecast.planes", [one, {"peakpower": 3.0, "measurement_key": "pv1"}])
        assert "must be distinct" in check_pv(config)[0]
        set_value(config, "pvforecast.planes", [one, {"peakpower": 3.0, "measurement_key": "pv2"}])
        assert check_pv(config) == []
        # With the total the planes need no key, but no key may be the total
        set_value(config, "pvforecast.adaptive.total_measurement_key", "pv_total")
        set_value(config, "pvforecast.planes", [{"peakpower": 5.0}])
        assert check_pv(config) == []
        set_value(config, "pvforecast.adaptive.total_measurement_key", "pv1")
        set_value(config, "pvforecast.planes", [one])
        assert "must be distinct" in check_pv(config)[0]

    @pytest.mark.parametrize(
        ("area", "provider_name", "provider", "prefix"),
        [
            (check_pv, "pvforecast.provider", "PVForecastVrm", "pvforecast.vrm"),
            (check_load, "load.provider", "LoadVrm", "load.vrm"),
        ],
    )
    def test_vrm_needs_its_own_credentials(self, config, area, provider_name, provider, prefix):
        """The defaults of the VRM settings are examples, not a working setup."""
        set_value(config, provider_name, provider)
        set_value(config, f"{prefix}.token", "your-token")
        set_value(config, f"{prefix}.site_id", 12345)
        assert area(config) == [
            f"{prefix}.token is still the example value.",
            f"{prefix}.site_id is still the example value.",
        ]
        set_value(config, f"{prefix}.token", "token")
        set_value(config, f"{prefix}.site_id", 4711)
        assert area(config) == []

    def test_pv_pvnode_needs_a_site_or_a_plane(self, config):
        set_value(config, "pvforecast.provider", "PVForecastPVNode")
        set_value(config, "pvforecast.pvnode.api_key", "key")
        set_value(config, "pvforecast.pvnode.site_id", None)
        set_value(config, "pvforecast.planes", [{"peakpower": 5.0}])
        assert "pvforecast.pvnode.site_id, or a plane" in check_pv(config)[0]
        plane = {"peakpower": 5.0, "surface_tilt": 30, "surface_azimuth": 180}
        set_value(config, "pvforecast.planes", [plane])
        assert check_pv(config) == []
        set_value(config, "pvforecast.planes", None)
        set_value(config, "pvforecast.pvnode.site_id", "  ")
        assert "pvforecast.pvnode.site_id, or a plane" in check_pv(config)[0]
        set_value(config, "pvforecast.pvnode.site_id", "site")
        assert check_pv(config) == []

    def test_pv_homeassistant_outside_of_addon(self, config):
        set_value(config, "pvforecast.provider", "PVForecastHomeAssistant")
        set_value(config, "pvforecast.homeassistant.entity_id", "sensor.pv")
        set_value(config, "pvforecast.homeassistant.base_url", None)
        assert check_pv(config, addon=True) == []
        assert "base_url" in check_pv(config, addon=False)[0]
        set_value(config, "pvforecast.homeassistant.base_url", "http://homeassistant.local:8123")
        set_value(config, "pvforecast.homeassistant.token", None)
        assert check_pv(config, addon=False) == ["pvforecast.homeassistant.token is not set."]

    def test_weather(self, config):
        set_value(config, "weather.provider", None)
        assert len(check_weather(config)) == 1
        set_value(config, "weather.provider", "BrightSky")
        assert check_weather(config) == []

    def test_prices(self, config):
        set_value(config, "elecprice.provider", None)
        set_value(config, "elecfee.provider", None)
        set_value(config, "feedintariff.provider", None)
        todo = check_prices(config)
        assert len(todo) == 1
        assert "electricity price provider" in todo[0]

        set_value(config, "elecprice.provider", "ElecPriceEnergyCharts")
        set_value(config, "feedintariff.provider", "FeedInTariffEnergyCharts")
        assert check_prices(config) == []

        set_value(config, "elecprice.provider", "ElecPriceFixed")
        set_value(config, "elecfee.provider", "ElecFeeFixed")
        set_value(config, "feedintariff.provider", "FeedInTariffFixed")
        for name in (
            "elecprice.elecpricefixed.elecprice_marketprice_amt_kwh.windows",
            "elecfee.elecfeefixed.consumption_amt_kwh.windows",
            "elecfee.elecfeefixed.consumption_percent_amt.windows",
            "elecfee.elecfeefixed.feedin_amt_kwh.windows",
            "elecfee.elecfeefixed.feedin_percent_amt.windows",
            "feedintariff.feedintarifffixed.feed_in_tariff_amt_kwh.windows",
        ):
            set_value(config, name, [])
        assert len(check_prices(config)) == 3

        set_value(config, "elecfee.elecfeefixed.consumption_percent_amt.windows", [{}])
        assert len(check_prices(config)) == 2

        set_value(config, "elecprice.provider", "ElecPriceTibber")
        set_value(config, "elecprice.tibber.access_token", None)
        assert "elecprice.tibber.access_token is not set." in check_prices(config)

    def test_tibber_feed_in_needs_the_tibber_token(self, config):
        set_value(config, "elecprice.provider", "ElecPriceEnergyCharts")
        set_value(config, "feedintariff.provider", "FeedInTariffTibber")
        set_value(config, "elecprice.tibber.access_token", None)
        assert check_prices(config) == ["elecprice.tibber.access_token is not set."]
        # Reported once when price and feed-in come from Tibber
        set_value(config, "elecprice.provider", "ElecPriceTibber")
        assert check_prices(config) == ["elecprice.tibber.access_token is not set."]

    def test_load(self, config):
        set_value(config, "load.provider", None)
        assert len(check_load(config)) == 1

        set_value(config, "load.provider", "LoadAkkudoktor")
        set_value(config, "load.loadakkudoktor.loadakkudoktor_year_energy_kwh", None)
        assert len(check_load(config)) == 1
        set_value(config, "load.loadakkudoktor.loadakkudoktor_year_energy_kwh", 4500)
        assert check_load(config) == []

        set_value(config, "load.provider", "LoadAkkudoktorAdjusted")
        set_value(config, "measurement.load_emr_keys", None)
        assert check_load(config) == ["measurement.load_emr_keys is not set."]

    def test_devices(self, config):
        for kind in ("batteries", "electric_vehicles", "home_appliances"):
            set_value(config, f"devices.{kind}", None)
        assert len(check_devices(config)) == 1
        set_value(
            config,
            "devices.batteries",
            {"battery1": {"device_id": "battery1", "effective_nominal_capacity_wh": 10000}},
        )
        set_value(
            config,
            "devices.inverters",
            {"inverter1": {"battery_id": "battery1", "effective_nominal_power_w": 10000}},
        )
        assert check_devices(config) == []

    def test_devices_need_an_inverter_for_each_battery(self, config):
        """The planning refuses a battery without exactly one inverter, and no inverter."""
        battery = {"effective_nominal_capacity_wh": 10000}
        inverter = {"effective_nominal_power_w": 10000}
        set_value(config, "devices.batteries", {"battery1": battery, "battery2": battery})
        set_value(config, "devices.inverters", None)
        todo = check_devices(config)
        assert todo[0].startswith("No inverter is configured")
        assert "battery1 has no inverter" in todo[1]

        set_value(
            config,
            "devices.inverters",
            {
                "inverter1": {**inverter, "battery_id": "battery1"},
                "inverter2": {**inverter, "battery_id": "battery1"},
                "inverter3": {**inverter, "battery_id": "battery9"},
            },
        )
        todo = check_devices(config)
        assert todo == [
            "inverter3 refers to battery battery9, which is not configured in devices.batteries.",
            "battery1 has more than one inverter (inverter1, inverter2). "
            'See "Several inverters at one battery" in the documentation.',
            "battery2 has no inverter: set battery_id of an inverter to it.",
        ]

        # An appliance without a battery needs an inverter, but no battery link
        set_value(config, "devices.batteries", None)
        set_value(config, "devices.home_appliances", {"dishwasher": {}})
        set_value(config, "devices.inverters", {"inverter1": inverter})
        assert check_devices(config) == []

    def test_devices_without_size(self, config):
        """The packaged profiles are generic: each unit needs its size."""
        set_value(
            config,
            "devices.batteries",
            {"battery1": {"device_id": "battery1", "effective_nominal_capacity_wh": None}},
        )
        set_value(
            config,
            "devices.electric_vehicles",
            {"ev1": {"device_id": "ev1", "effective_nominal_capacity_wh": 60000}},
        )
        set_value(
            config,
            "devices.inverters",
            {"inverter1": {"device_id": "inverter1", "effective_nominal_power_w": None}},
        )
        todo = check_devices(config)
        assert "battery1 has no nominal_capacity_wh" in todo[0]
        assert "profile_adjustment.nominal_capacity_wh" in todo[0]
        assert "inverter1 has no nominal_power_w" in todo[1]
        assert not any("ev1 has no" in item for item in todo)

    def test_devices_size_of_a_configured_device(self, config_eos):
        """The check reads the effective size as the EOS server reports it."""
        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "max_batteries": 1,
                    "max_inverters": 1,
                    "batteries": {"battery1": {"device_id": "battery1"}},
                    "inverters": {
                        "inverter1": {
                            "device_id": "inverter1",
                            "profile_adjustment": {"nominal_power_w": 10000},
                        }
                    },
                }
            }
        )
        todo = check_devices(json.loads(config_eos.model_dump_json()))
        assert todo[0].startswith("battery1 has no nominal_capacity_wh")
        assert not any("inverter1 has no nominal_power_w" in item for item in todo)

    def test_measurements(self, config):
        set_value(config, "devices.batteries", {"battery1": {}})
        set_value(config, "devices.electric_vehicles", {"ev1": {}})

        # Without an adapter no source for the SoC is known
        set_value(config, "adapter.provider", None)
        todo = check_measurements(config)
        assert len(todo) == 1
        assert "No adapter is selected" in todo[0]
        assert "of battery1, ev1 is known" in todo[0]

        # The mapping of the Home Assistant adapter is checked in its own area
        for providers in (["NodeRED"], ["HomeAssistant"]):
            set_value(config, "adapter.provider", providers)
            assert check_measurements(config) == []

    def test_measurements_fresh_system(self, config):
        """A fresh system has no adapter and no devices: the area must not look done."""
        todo = check_measurements(config)
        assert len(todo) == 1
        assert "state of charge is known" in todo[0]

    def test_homeassistant_not_selected(self, config):
        set_value(config, "devices.batteries", {"battery1": {}})
        for providers in (None, ["NodeRED"]):
            set_value(config, "adapter.provider", providers)
            assert check_homeassistant(config, addon=False) == []

    def test_homeassistant(self, config):
        set_value(config, "devices.batteries", {"battery1": {}})
        set_value(config, "devices.electric_vehicles", {"ev1": {}})
        set_value(config, "adapter.provider", ["HomeAssistant"])
        measurements = "adapter.homeassistant.device_measurement_entity_ids"
        instructions = "adapter.homeassistant.device_instruction_entity_ids"

        set_value(config, measurements, None)
        set_value(config, instructions, None)
        todo = check_homeassistant(config, addon=True)
        assert len(todo) == 3
        assert "battery1-soc-factor" in todo[0]
        assert "ev1-soc-factor" in todo[1]
        assert instructions in todo[2]

        set_value(config, measurements, {"battery1-soc-factor": "sensor.battery_soc"})
        set_value(config, instructions, ["sensor.eos_battery1"])
        todo = check_homeassistant(config, addon=True)
        assert len(todo) == 1
        assert "ev1-soc-factor" in todo[0]

        set_value(
            config,
            measurements,
            {"battery1-soc-factor": "sensor.battery_soc", "ev1-soc-factor": "sensor.ev_soc"},
        )
        assert check_homeassistant(config, addon=True) == []

    def test_homeassistant_legacy_keys(self, config):
        """Keys with underscores are mapped to the device keys as the adapter does."""
        set_value(config, "devices.batteries", {"battery1": {}})
        set_value(config, "devices.electric_vehicles", {"ev1": {}})
        set_value(config, "devices.measurement_keys", ["battery1-soc-factor", "ev1-soc-factor"])
        set_value(config, "adapter.provider", ["HomeAssistant"])
        set_value(config, "adapter.homeassistant.device_instruction_entity_ids", ["x"])
        set_value(
            config,
            "adapter.homeassistant.device_measurement_entity_ids",
            {"battery1_soc_factor": "sensor.battery_soc", "ev1-soc-factor": "sensor.ev_soc"},
        )
        assert check_homeassistant(config, addon=True) == []
        # An alias of no registered key is not taken
        set_value(config, "devices.measurement_keys", ["ev1-soc-factor"])
        assert "battery1-soc-factor" in check_homeassistant(config, addon=True)[0]

    def test_homeassistant_legacy_keys_of_the_adapter(self, config_eos):
        """The aliases resolve as in the Home Assistant adapter."""
        from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
        from akkudoktoreos.config.readiness import _resolve_measurement_key

        registered = {"battery1-soc-factor", "bat-1_x", "bat_1-x"}
        for key in ("battery1_soc_factor", "battery1-soc-factor", "bat_1_x", "other"):
            assert _resolve_measurement_key(key, registered) == (
                HomeAssistantAdapter._resolve_device_measurement_key(key, registered)
            )

    def test_homeassistant_outside_of_addon(self, config):
        """Outside of an add-on the adapter needs base_url and token."""
        set_value(config, "adapter.provider", ["HomeAssistant"])
        set_value(config, "adapter.homeassistant.device_instruction_entity_ids", ["x"])
        todo = check_homeassistant(config, addon=False)
        assert len(todo) == 1
        assert "adapter.homeassistant.base_url" in todo[0]

    def test_homeassistant_base_url_without_token(self, config):
        """Outside of an add-on a base_url without a token is reported."""
        set_value(config, "adapter.provider", ["HomeAssistant"])
        set_value(config, "adapter.homeassistant.device_instruction_entity_ids", ["x"])
        set_value(config, "adapter.homeassistant.base_url", "http://homeassistant.local:8123")
        assert check_homeassistant(config, addon=False) == [
            "adapter.homeassistant.token is not set."
        ]

    @pytest.mark.parametrize(
        ("base_url", "token"),
        [("http://homeassistant.local:8123", None), (None, "secret"), ("http://ha:8123", "secret")],
    )
    def test_homeassistant_access_in_an_addon(self, config, base_url, token):
        """In an add-on a base_url or a token is not needed and would bypass the Supervisor."""
        for name in ("adapter.homeassistant", "pvforecast.homeassistant"):
            set_value(config, f"{name}.base_url", base_url)
            set_value(config, f"{name}.token", token)
        set_value(config, "adapter.provider", ["HomeAssistant"])
        set_value(config, "adapter.homeassistant.device_instruction_entity_ids", ["x"])
        assert check_homeassistant(config, addon=True) == [
            "EOS runs as a Home Assistant add-on and reaches Home Assistant through the "
            "Supervisor: remove adapter.homeassistant.base_url and adapter.homeassistant.token."
        ]
        set_value(config, "pvforecast.provider", "PVForecastHomeAssistant")
        set_value(config, "pvforecast.homeassistant.entity_id", "sensor.pv")
        assert check_pv(config, addon=True) == [
            "EOS runs as a Home Assistant add-on and reaches Home Assistant through the "
            "Supervisor: remove pvforecast.homeassistant.base_url and pvforecast.homeassistant.token."
        ]

    def test_homeassistant_base_url_and_token(self, config):
        """With base_url and token the adapter reaches Home Assistant outside of an add-on."""
        set_value(config, "adapter.provider", ["HomeAssistant"])
        set_value(config, "adapter.homeassistant.device_instruction_entity_ids", ["x"])
        set_value(config, "adapter.homeassistant.base_url", "http://homeassistant.local:8123")
        set_value(config, "adapter.homeassistant.token", "secret")
        assert check_homeassistant(config, addon=False) == []

    def test_checks_do_not_change_the_configuration(self, config):
        before = json.dumps(config, sort_keys=True)
        config_readiness(config, default_location=DEFAULT_LOCATION, addon=True)
        assert json.dumps(config, sort_keys=True) == before


class TestReadiness:
    """All areas together."""

    def test_fresh_system_is_not_ready(self, config):
        readiness = config_readiness(config, default_location=DEFAULT_LOCATION, addon=False)
        assert not readiness.ready
        assert readiness.areas["location"]
        assert readiness.areas["devices"]
        assert readiness.areas["homeassistant"] == []

    def test_ready_when_nothing_is_left(self, config):
        for name, value in (
            ("general.latitude", 48.137),
            ("general.longitude", 11.575),
            ("general.timezone", "Europe/Berlin"),
            ("ems.mode", "OPTIMIZATION"),
            ("optimization.horizon_hours", 24),
            ("prediction.hours", 48),
            ("pvforecast.provider", "PVForecastAkkudoktor"),
            ("pvforecast.akkudoktor.backend", "remote"),
            ("pvforecast.planes", [{**GEOMETRY, "peakpower": 8.0, "inverter_paco": 8000}]),
            ("weather.provider", "OpenMeteo"),
            ("elecprice.provider", "ElecPriceEnergyCharts"),
            ("elecfee.provider", None),
            ("feedintariff.provider", "FeedInTariffEnergyCharts"),
            ("load.provider", "LoadAkkudoktor"),
            ("load.loadakkudoktor.loadakkudoktor_year_energy_kwh", 4500),
            ("devices.batteries", {"battery1": {"effective_nominal_capacity_wh": 10000}}),
            (
                "devices.inverters",
                {"inverter1": {"battery_id": "battery1", "effective_nominal_power_w": 10000}},
            ),
            ("adapter.provider", ["NodeRED"]),
        ):
            set_value(config, name, value)
        readiness = config_readiness(config, default_location=DEFAULT_LOCATION, addon=False)
        assert readiness.areas == {area: [] for area in readiness.areas}
        assert readiness.ready

    def test_ready_without_feed_in_tariff(self, config):
        """A feed-in tariff is optional: a hint, but no reason to be not ready."""
        self.test_ready_when_nothing_is_left(config)
        set_value(config, "feedintariff.provider", None)
        readiness = config_readiness(config, default_location=DEFAULT_LOCATION, addon=False)
        assert readiness.ready
        assert readiness.areas["prices"] == []
        assert "feed-in tariff provider" in readiness.hints["prices"][0]
        # Since the planning takes 0 without a provider, the hint says so
        assert "feed-in tariff of 0" in readiness.hints["prices"][0]
        assert set(readiness.hints) == set(readiness.areas)
        set_value(config, "feedintariff.provider", "FeedInTariffEnergyCharts")
        hints = config_readiness(config, default_location=DEFAULT_LOCATION, addon=False).hints
        assert hints == {area: [] for area in hints}

    @pytest.mark.parametrize(
        ("pv_provider", "db_provider", "expected_hint"),
        [
            pytest.param("PVForecastAdaptiveAkkudoktor", None, True, id="adaptive-none"),
            pytest.param("PVForecastAdaptiveAkkudoktor", "NoDB", True, id="adaptive-nodb"),
            pytest.param("PVForecastAdaptiveAkkudoktor", "SQLite", False, id="adaptive-sqlite"),
            pytest.param("PVForecastAdaptiveAkkudoktor", "LMDB", False, id="adaptive-lmdb"),
            pytest.param("PVForecastAkkudoktor", None, False, id="other-provider"),
        ],
    )
    def test_adaptive_pv_database_hint(self, config, pv_provider, db_provider, expected_hint):
        """Volatile adaptive PV learning is reported as a hint without blocking readiness."""
        self.test_ready_when_nothing_is_left(config)
        set_value(config, "pvforecast.provider", pv_provider)
        set_value(config, "database.provider", db_provider)
        if pv_provider == "PVForecastAdaptiveAkkudoktor":
            set_value(config, "pvforecast.adaptive.total_measurement_key", "pv_total")
        readiness = config_readiness(config, default_location=DEFAULT_LOCATION, addon=False)
        assert readiness.ready
        assert readiness.areas["pv"] == []
        if expected_hint:
            assert len(readiness.hints["pv"]) == 1
            assert "database.provider" in readiness.hints["pv"][0]
            assert "SQLite" in readiness.hints["pv"][0]
            assert "LMDB" in readiness.hints["pv"][0]
            assert "future learning" in readiness.hints["pv"][0]
            assert "in-memory learning is lost when switching" in readiness.hints["pv"][0]
        else:
            assert readiness.hints["pv"] == []


class TestReadinessEndpoint:
    """GET /v1/config/readiness reports the checks of the server's configuration."""

    @pytest.fixture
    def client(self, config_eos: ConfigEOS) -> TestClient:
        return TestClient(app)

    def test_reports_the_areas(self, client, config_eos, monkeypatch):
        monkeypatch.setattr(eos, "is_home_assistant_addon", lambda: False)
        response = client.get("/v1/config/readiness")
        assert response.status_code == 200
        body = response.json()
        assert body["ready"] is False
        assert set(body["areas"]) == {
            "location",
            "horizon",
            "pv",
            "weather",
            "prices",
            "load",
            "devices",
            "measurements",
            "homeassistant",
        }
        assert "still the default values" in body["areas"]["location"][0]

    def test_follows_the_configuration(self, client, config_eos, monkeypatch):
        monkeypatch.setattr(eos, "is_home_assistant_addon", lambda: False)
        config_eos.merge_settings_from_dict({"general": {"latitude": 48.137, "longitude": 11.575}})
        assert client.get("/v1/config/readiness").json()["areas"]["location"] == []

    def test_does_not_ask_home_assistant(self, client, config_eos, monkeypatch):
        """The entity ids of Home Assistant are not needed for the checks."""
        from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter

        asked: list[bool] = []

        def entity_ids(self: Any) -> list[str]:
            asked.append(True)
            return []

        monkeypatch.setattr(HomeAssistantAdapter, "get_homeassistant_entity_ids", entity_ids)
        monkeypatch.setattr(eos, "is_home_assistant_addon", lambda: True)
        config_eos.merge_settings_from_dict({"adapter": {"provider": ["HomeAssistant"]}})
        # The adapter reuses the entity ids for a minute: start without a list from earlier tests
        adapter = get_adapter().provider_by_id("HomeAssistant")
        assert isinstance(adapter, HomeAssistantAdapter)
        adapter._entity_ids_cache = None
        assert client.get("/v1/config/readiness").status_code == 200
        assert asked == []
        # The full configuration does ask, which is why the checks leave it out
        client.get("/v1/config")
        assert asked

    def test_is_not_a_configuration_value(self, client):
        """The route is not taken for the configuration path ``readiness``."""
        assert "areas" in client.get("/v1/config/readiness").json()
