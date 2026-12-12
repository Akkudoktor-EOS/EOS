"""Test suite for the EOS Dash configuration module.

This module contains tests for utility functions related to retrieving and processing
configuration data using Pydantic models.
"""

import json
from pathlib import Path
from typing import Union

import pytest
from pydantic.fields import FieldInfo

from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.prediction.pvforecast import PVForecastPlaneSetting
from akkudoktoreos.server.dash.configuration import (
    create_config_details,
    get_default_value,
    get_nested_value,
    resolve_nested_types,
)

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")

FILE_TESTDATA_EOSSERVER_CONFIG_1 = DIR_TESTDATA.joinpath("eosserver_config_1.json")


class SampleModel(PydanticBaseModel):
    field1: str = "default_value"
    field2: int = 10


class TestEOSdashConfig:
    """Test case for EOS Dash configuration utility functions.

    This class tests functions for retrieving nested values, extracting default values,
    resolving nested types, and generating configuration details from Pydantic models.
    """

    def test_get_nested_value_from_dict(self):
        """Test retrieving a nested value from a dictionary using a sequence of keys."""
        data = {"a": {"b": {"c": 42}}}
        assert get_nested_value(data, ["a", "b", "c"]) == 42
        assert get_nested_value(data, ["a", "x"], default="not found") == "not found"
        with pytest.raises(TypeError):
            get_nested_value("not_a_dict", ["a"])  # type: ignore

    def test_get_nested_value_from_list(self):
        """Test retrieving a nested value from a list using a sequence of keys."""
        data = {"a": {"b": {"c": [42]}}}
        assert get_nested_value(data, ["a", "b", "c", 0]) == 42
        assert get_nested_value(data, ["a", "b", "c", "0"]) == 42

    def test_get_default_value(self):
        """Test retrieving the default value of a field based on FieldInfo metadata."""
        field_info = FieldInfo(default="test_value")
        assert get_default_value(field_info, True) == "test_value"
        field_info_no_default = FieldInfo()
        assert get_default_value(field_info_no_default, True) == ""
        assert get_default_value(field_info, False) == "N/A"

    def test_resolve_nested_types(self):
        """Test resolving nested types within a field, ensuring correct type extraction."""
        nested_types = resolve_nested_types(Union[int, str], [])
        assert (int, []) in nested_types
        assert (str, []) in nested_types

    def test_configuration(self):
        """Test extracting configuration details from a Pydantic model based on provided values."""
        values = {"field1": "custom_value", "field2": 20}
        config_details = create_config_details(SampleModel, values)

        assert any(
            item["name"] == "field1" and item["value"] == '"custom_value"'
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "field2" and item["value"] == "20"
            for key, item in config_details.items()
        )

    def test_configuration_eos(self, config_eos):
        """Test extracting EOS configuration details from EOS config based on provided values."""
        with FILE_TESTDATA_EOSSERVER_CONFIG_1.open("r", encoding="utf-8", newline=None) as fd:
            values = json.load(fd)
        config_details = create_config_details(type(config_eos), values)
        assert any(
            item["name"] == "server.eosdash_port" and item["value"] == "8504"
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "server.eosdash_host" and item["value"] == '"127.0.0.1"'
            for key, item in config_details.items()
        )

    def test_configuration_pvforecast_plane_settings(self):
        """Test extracting EOS PV forecast plane configuration details from EOS config based on provided values."""
        with FILE_TESTDATA_EOSSERVER_CONFIG_1.open("r", encoding="utf-8", newline=None) as fd:
            values = json.load(fd)
        config_details = create_config_details(
            PVForecastPlaneSetting, values, values_prefix=["pvforecast", "planes", "0"]
        )
        assert any(
            item["name"] == "pvforecast.planes.0.surface_azimuth" and item["value"] == "170"
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "pvforecast.planes.0.userhorizon"
            and item["value"] == "[20, 27, 22, 20]"
            for key, item in config_details.items()
        )


class TestAdapterFieldNote:
    """Keep connection explanations distinct from verified runtime status."""

    @pytest.mark.parametrize(
        ("providers", "value", "keys", "expected"),
        [
            (["HomeAssistant"], None, ["pv_main_kwh", "pv_balcony_kwh"], "does not prove"),
            (["HomeAssistant"], None, [], "No meter source assigned"),
            (["HomeAssistant"], ["sensor.pv"], [], "Direct meter import configured"),
            ([], ["sensor.pv"], ["pv_main_kwh"], "Inactive connection"),
        ],
    )
    def test_meter_paths(self, providers, value, keys, expected):
        """Explain direct, alternate, missing and disabled sources without changing values."""
        from akkudoktoreos.server.dash.configuration import adapter_field_note

        details = {
            "adapter.provider": {"value": json.dumps(providers)},
            "measurement.pv_production_emr_keys": {"value": json.dumps(keys)},
        }
        field = {
            "name": "adapter.homeassistant.pv_production_emr_entity_ids",
            "value": json.dumps(value),
        }
        before = json.dumps([field, details])
        assert expected in (adapter_field_note(field, details) or "")
        assert json.dumps([field, details]) == before

    @pytest.mark.parametrize(
        ("name", "providers", "expected"),
        [
            ("adapter.nodered.host", ["HomeAssistant"], "not used"),
            ("adapter.nodered.host", ["NodeRED"], "EOS environment itself"),
            (
                "adapter.homeassistant.solution_entity_ids",
                ["HomeAssistant"],
                "Not required for planning",
            ),
            (
                "adapter.homeassistant.device_instruction_entity_ids",
                ["HomeAssistant"],
                "Leave empty",
            ),
            ("adapter.homeassistant.device_measurement_entity_ids", ["HomeAssistant"], "0 to 1"),
        ],
    )
    def test_optional_and_inactive(self, name, providers, expected):
        """Do not confuse available providers with selected providers or output with control."""
        from akkudoktoreos.server.dash.configuration import adapter_field_note

        details = {
            "adapter.provider": {"value": json.dumps(providers)},
            "adapter.providers": {"value": '["HomeAssistant", "NodeRED"]'},
        }
        assert expected in (adapter_field_note({"name": name, "value": "null"}, details) or "")

    def test_missing_context(self):
        """Missing selection must not be reported as a verified disabled connection."""
        from akkudoktoreos.server.dash.configuration import adapter_field_note

        assert "unavailable" in (adapter_field_note({"name": "adapter.nodered.host"}, {}) or "")
        assert adapter_field_note({"name": "general.latitude"}, {}) is None

    def test_localized_search_and_note(self):
        """Search translated field labels while preserving technical-key search."""
        from akkudoktoreos.server.dash.configuration import (
            adapter_field_note,
            config_matches_search,
        )
        from akkudoktoreos.server.dash.translation import LANGUAGE

        token = LANGUAGE.set("de")
        try:
            field = {
                "name": "adapter.homeassistant.pv_production_emr_entity_ids",
                "value": "null",
                "description": "",
                "type": "list",
            }
            assert config_matches_search(field, "solarerzeugung")
            assert config_matches_search(field, "pv_production")
            assert "keine Zählerquelle" in (
                adapter_field_note(field, {"adapter.provider": {"value": '["HomeAssistant"]'}})
                or ""
            )
        finally:
            LANGUAGE.reset(token)


class TestConfigurationSearchRoute:
    """The read-only GET route must forward search, never mutation parameters."""

    def test_search_only(self, monkeypatch):
        """Preserve localized search and ignore a forged update action in the URL."""
        from starlette.requests import Request

        from akkudoktoreos.server import eosdash

        monkeypatch.setattr(eosdash, "eos_server", lambda: ("localhost", 8503))
        monkeypatch.setattr(eosdash, "Configuration", lambda host, port, data: data)
        request = Request(
            {
                "type": "http",
                "query_string": b"search=Solar&action=update&key=ems.mode&value=DISABLED",
            }
        )
        assert eosdash.get_eosdash_configuration(request) == {"search": "Solar"}
