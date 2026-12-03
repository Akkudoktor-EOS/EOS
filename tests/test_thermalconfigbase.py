"""Loading and cross-reference validation of thermal, heat-source and presence settings."""

# ruff: noqa: S101 -- pytest assertions are the test contract.

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from akkudoktoreos.config import configmigrate
from akkudoktoreos.config.config import SettingsEOS, SettingsEOSDefaults
from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.core.version import __version__

SETTINGS: dict[str, Any] = {
    "measurement": {
        "channels": {
            "room_temperature": {"quantity": "temperature", "unit": "degC"},
            "presence_living": {"quantity": "presence", "unit": "1"},
        }
    },
    "thermal": {
        "mode": "shadow",
        "zones": {
            "living": {
                "zone_id": "living",
                "enabled": True,
                "room_temperature_measurement_key": "room_temperature",
                "model_reference": "model-v1",
                "presence_area_id": "living",
                "comfort": {
                    "min_temperature_c": 19.25,
                    "target_temperature_c": 20.45,
                    "max_temperature_c": 20.55,
                },
            }
        },
    },
    "devices": {
        "heat_sources": {
            "hp1": {
                "device_id": "hp1",
                "kind": "heat_pump",
                "enabled": True,
                "max_electric_power_w": 2000,
                "zone_ids": ["living"],
                "heat_pump": {"preset": "aira_8", "delivery_temperature_c": 35},
            }
        }
    },
    "presence": {
        "provider": "PresenceHistory",
        "zones": {"living": {"measurement_key": "presence_living"}},
    },
}


def settings(**changes: Any) -> dict[str, Any]:
    """Return a deep copy of the valid settings with top-level blocks replaced."""
    data = deepcopy(SETTINGS)
    data.update(changes)
    return data


class TestThermalConfigBlocks:
    @pytest.mark.parametrize("custom_profile", [False, True])
    def test_version_change_preserves_coupled_thermal_settings_on_reset(
        self, uncreated_config: Path, custom_profile: bool
    ) -> None:
        """A new process and subsequent configuration reset keep linked thermal settings."""
        source = settings(general={"version": "0.0.0-old", "config_save_mode": "MANUAL"})
        if custom_profile:
            from akkudoktoreos.devices.settings.heatsourcesettings import HeatPumpConfiguration

            pump = source["devices"]["heat_sources"]["hp1"]["heat_pump"]
            profile = HeatPumpConfiguration.model_validate(pump).resolve_profile()
            pump.pop("preset")
            pump["custom_profile"] = profile.model_dump(mode="json", exclude_computed_fields=True)
        expected = SettingsEOSDefaults.model_validate(source)
        uncreated_config.write_text(json.dumps(source), encoding="utf-8")

        config = get_config(init=True)

        assert config.general.version == __version__

        def linked_blocks(settings: SettingsEOSDefaults) -> tuple[dict[str, Any], ...]:
            dumped = settings.model_dump(mode="json", exclude_computed_fields=True)
            return (
                dumped["devices"]["heat_sources"],
                dumped["thermal"]["zones"],
                dumped["presence"]["zones"],
                dumped["measurement"]["channels"],
            )

        wanted = linked_blocks(expected)
        for _ in range(2):
            assert linked_blocks(config) == wanted
            config.reset_settings()

        persisted = SettingsEOSDefaults.model_validate_json(
            uncreated_config.read_text(encoding="utf-8")
        )
        assert linked_blocks(persisted) == wanted

    @pytest.mark.parametrize("invalid", ["heat_pump", "zone_ids"])
    def test_invalid_thermal_map_does_not_replace_configuration(
        self, tmp_path: Path, invalid: str
    ) -> None:
        """Missing required settings and invalid bindings must stop migration."""
        source = settings(general={"version": "0.0.0-old"})
        heat_source = source["devices"]["heat_sources"]["hp1"]
        if invalid == "heat_pump":
            heat_source.pop(invalid)
        else:
            heat_source[invalid] = ["unknown_zone"]
        tmp_config_file = tmp_path / "EOS.config.json"
        original = json.dumps(source)
        tmp_config_file.write_text(original, encoding="utf-8")
        backup = tmp_config_file.with_suffix(".bak")

        assert not configmigrate.migrate_config_file(tmp_config_file, backup)
        assert tmp_config_file.read_text(encoding="utf-8") == original
        assert not backup.exists()

    def test_defaults_leave_heat_features_off(self):
        config = SettingsEOSDefaults()
        assert config.thermal.mode == "off"
        assert config.thermal.zones == {}
        assert config.devices.heat_sources == {}
        assert config.presence.provider is None

    def test_full_configuration_loads(self):
        config = SettingsEOSDefaults.model_validate(SETTINGS)
        assert config.thermal.zones["living"].enabled
        source = config.devices.heat_sources["hp1"]
        assert source.kind == "heat_pump"
        assert source.heat_pump is not None
        assert source.heat_pump.resolve_profile() is not None
        assert config.presence.provider == "PresenceHistory"

    def test_optional_settings_model_accepts_the_blocks(self):
        config = SettingsEOS.model_validate(
            {"thermal": SETTINGS["thermal"], "presence": SETTINGS["presence"]}
        )
        assert config.thermal is not None and config.presence is not None

    def test_heat_source_with_unknown_zone_is_rejected(self):
        data = settings()
        data["devices"]["heat_sources"]["hp1"]["zone_ids"] = ["missing"]
        with pytest.raises(ValidationError, match="unknown thermal zones"):
            SettingsEOSDefaults.model_validate(data)

    def test_two_heat_sources_for_one_zone_are_rejected(self):
        """One zone has one room temperature; two sources would give it two heat plans."""
        data = settings()
        data["devices"]["heat_sources"]["hp2"] = {
            **data["devices"]["heat_sources"]["hp1"],
            "device_id": "hp2",
        }
        with pytest.raises(ValidationError) as caught:
            SettingsEOSDefaults.model_validate(data)
        message = str(caught.value)
        assert "'living'" in message and "'hp1'" in message and "'hp2'" in message

    def test_one_heat_source_per_zone_stays_valid(self):
        data = settings()
        data["thermal"]["zones"]["bedroom"] = {
            **data["thermal"]["zones"]["living"],
            "zone_id": "bedroom",
            "presence_area_id": None,
        }
        data["devices"]["heat_sources"]["hp2"] = {
            **data["devices"]["heat_sources"]["hp1"],
            "device_id": "hp2",
            "zone_ids": ["bedroom"],
        }
        config = SettingsEOSDefaults.model_validate(data)
        assert set(config.devices.heat_sources) == {"hp1", "hp2"}
        # A disabled source plans nothing and may name the zone of another one.
        data["devices"]["heat_sources"]["hp2"].update(zone_ids=["living"], enabled=False)
        assert SettingsEOSDefaults.model_validate(data).devices.heat_sources["hp2"].zone_ids == [
            "living"
        ]

    def test_zone_with_unknown_presence_area_is_rejected(self):
        data = settings()
        data["thermal"]["zones"]["living"]["presence_area_id"] = "elsewhere"
        with pytest.raises(ValidationError, match="unknown presence area"):
            SettingsEOSDefaults.model_validate(data)

    def test_presence_provider_requires_typed_presence_channel(self):
        data = settings()
        data["measurement"]["channels"]["presence_living"] = {
            "quantity": "temperature",
            "unit": "degC",
        }
        with pytest.raises(ValidationError, match="typed EOS presence measurement channel"):
            SettingsEOSDefaults.model_validate(data)

    def test_heat_source_id_must_not_clash_with_another_device(self):
        data = settings()
        data["devices"]["batteries"] = {"hp1": {"device_id": "hp1", "capacity_wh": 1000}}
        with pytest.raises(ValidationError, match="unique across device groups"):
            SettingsEOSDefaults.model_validate(data)
