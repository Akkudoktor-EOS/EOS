"""A partial update changes only the fields it names, however the device was set before."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_planningrequestthermal import SOURCE, THERMAL

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.core.pydantic import deep_merge
from akkudoktoreos.core.version import __version__
from akkudoktoreos.server.eos import app

BATTERY: dict[str, Any] = {
    "device_id": "dev",
    "min_soc_percentage": 20,
    "max_soc_percentage": 90,
    "charge_rates": [0.0, 0.5, 1.0],
    "grid_export_rates": [],
    "profile_adjustment": {
        "nominal_capacity_wh": 10000,
        "max_charge_power_w": 3000.0,
        "max_discharge_power_w": 2000.0,
    },
}
INVERTER: dict[str, Any] = {
    "device_id": "dev",
    "battery_id": "bat",
    "profile_adjustment": {
        "nominal_power_w": 8000.0,
        "max_power_w": 6000.0,
        "max_ac_charge_power_w": 0.0,  # locks charging from the grid
        "ac_to_dc_efficiency": 0.9,
    },
}
APPLIANCE: dict[str, Any] = {
    "device_id": "dev",
    "consumption_wh": 1200,
    "duration_h": 2,
    "num_cycles": 2,
    "min_cycle_gap_h": 3,
    "deadline_datetime": "2030-01-01T10:00:00+01:00",
    "deadline_policy": "STRICT",
}
# Group -> (a member, partial updates)
GROUPS: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {
    "devices/batteries": (
        BATTERY,
        [
            {"min_soc_percentage": 25},
            {"profile_adjustment": {"max_charge_power_w": 2500.0}},
            {"device_id": "dev"},
        ],
    ),
    "devices/electric_vehicles": (
        {**BATTERY, "min_soc_percentage": 40},
        [{"max_soc_percentage": 80}, {"profile_adjustment": {"max_charge_power_w": 2500.0}}],
    ),
    "devices/inverters": (
        INVERTER,
        [
            {"battery_id": "other"},
            {"profile_adjustment": {"nominal_power_w": 7000.0}},
            {"device_id": "dev"},
        ],
    ),
    "devices/home_appliances": (APPLIANCE, [{"consumption_wh": 1000}, {"min_cycle_gap_h": 4}]),
    "devices/heat_sources": (
        {**SOURCE, "device_id": "dev"},
        [{"max_electric_power_w": 2500.0}, {"heat_pump": {"delivery_temperature_c": 25.0}}],
    ),
    "thermal/zones": (
        THERMAL["thermal"]["zones"]["living"],
        [{"comfort": {"target_temperature_c": 21.5}}, {"enabled": False}],
    ),
    "measurement/channels": ({"quantity": "presence", "unit": "1"}, [{"quantity": "presence"}]),
}
# Settings the members refer to. They are in the file.
ZONE = THERMAL["thermal"]["zones"]["living"]
CONTEXT: dict[str, dict[str, Any]] = {
    "devices/heat_sources": {**THERMAL, "thermal": {"zones": {"living": ZONE, "second": ZONE}}},
    "thermal/zones": {key: THERMAL[key] for key in ("presence", "measurement")},
}
CASES = [(group, update) for group, (_, updates) in GROUPS.items() for update in updates]
# A client can send a heat source only as a whole, as it has required fields.
REST_CASES = [
    case for case in CASES if case[0].startswith("devices/") and not case[0].endswith("sources")
]


def nested(path: str, value: Any) -> dict[str, Any]:
    """Return the settings with the value at the path."""
    for key in reversed(path.split("/")):
        value = {key: value}
    return value


def values(config: ConfigEOS, path: str) -> dict[str, Any]:
    """Return all values of a member as plain data."""
    return config.get_nested_value(path).model_dump(exclude_computed_fields=True, mode="json")


def expected(config: ConfigEOS, path: str, update: dict[str, Any]) -> dict[str, Any]:
    """Return the current values with nothing but the update."""
    return deep_merge(values(config, path), update)


@pytest.fixture
def file(uncreated_config: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
    uncreated_config.write_text(json.dumps({"general": {"version": __version__}}), "utf-8")
    return uncreated_config


def create(way: str, group: str, members: dict[str, Any], file: Path, patch: Any) -> ConfigEOS:
    """Return a configuration with the members, set in one of the possible ways."""
    settings = nested(group, deepcopy(members))
    data = deep_merge({"general": {"version": __version__}}, CONTEXT.get(group, {}))
    if way == "file":
        data = deep_merge(data, settings)
    file.write_text(json.dumps(data), encoding="utf-8")
    if way == "environment":
        name, _, rest = group.partition("/")
        patch.setenv(f"EOS_{name.upper()}", json.dumps(nested(rest, members)))
    config = get_config(init=True)
    if way == "group":
        config.set_nested_value(group, deepcopy(members))
    elif way == "section":
        section = group.split("/")[0]
        config.set_nested_value(section, settings[section])
    elif way == "merge":
        config.merge_settings_from_dict(settings)
    return config


@pytest.mark.parametrize("way", ["group", "section", "merge", "file", "environment"])
@pytest.mark.parametrize("group, update", CASES)
def test_merge_changes_only_its_fields(
    group: str, update: dict[str, Any], way: str, file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = GROUPS[group][0]
    members = {"dev": member, "other": member_of(member, "other")}
    config = create(way, group, members, file, monkeypatch)
    after = expected(config, f"{group}/dev", update)
    other = values(config, f"{group}/other")
    config.merge_settings_from_dict(nested(f"{group}/dev", update))
    assert values(config, f"{group}/dev") == after
    assert values(config, f"{group}/other") == other
    # A rebuild of the configuration and a restart after saving keep them as well.
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert values(config, f"{group}/dev") == after
    if way != "environment":
        config.to_config_file()
        config.reset_settings()
        assert values(config, f"{group}/dev") == after
        assert values(config, f"{group}/other") == other


def member_of(member: dict[str, Any], device_id: str) -> dict[str, Any]:
    """Return the member with another device ID, if it has one, and with another zone."""
    changes = {"device_id": device_id, "zone_ids": ["second"]}
    return {**member, **{key: value for key, value in changes.items() if key in member}}


@pytest.mark.parametrize("group, update", REST_CASES)
def test_rest_changes_only_its_fields(
    group: str, update: dict[str, Any], config_eos: ConfigEOS
) -> None:
    """Two updates one after the other, each with one field."""
    client = TestClient(app)
    member = GROUPS[group][0]
    assert client.put(f"/v1/config/{group}", json={"dev": member}).status_code == 200
    for changes in (update, GROUPS[group][1][0]):
        after = expected(config_eos, f"{group}/dev", changes)
        answer = client.put("/v1/config", json=nested(f"{group}/dev", changes))
        assert answer.status_code == 200, answer.text
        assert values(config_eos, f"{group}/dev") == after


@pytest.mark.parametrize(
    "group, field, value",
    [
        ("batteries", "min_soc_percentage", 30),
        ("batteries", "profile_adjustment/max_charge_power_w", 2000.0),
        ("inverters", "battery_id", "other"),
        ("inverters", "profile_adjustment/nominal_power_w", 7000.0),
        ("home_appliances", "consumption_wh", 900),
        ("heat_sources", "max_electric_power_w", 2000.0),
    ],
)
def test_a_single_value_after_the_group(
    group: str, field: str, value: Any, file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other values also stay when the configuration is built again."""
    path = f"devices/{group}"
    config = create("group", path, {"dev": GROUPS[path][0]}, file, monkeypatch)
    after = expected(config, f"{path}/dev", nested(field, value))
    config.set_nested_value(f"{path}/dev/{field}", value)
    assert values(config, f"{path}/dev") == after
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert values(config, f"{path}/dev") == after
    config.merge_settings_from_dict(nested(f"{path}/dev", {"device_id": "dev"}))
    assert values(config, f"{path}/dev") == after


@pytest.mark.parametrize(
    "group, member, value, update",
    [
        ("batteries", {}, {"nominal_capacity_wh": 5000}, {"max_soc_percentage": 90}),
        (
            "batteries",
            {},
            {"max_charge_power_w": 3000.0},
            {"profile_adjustment": {"nominal_capacity_wh": 5000}},
        ),
        ("inverters", {}, {"max_ac_charge_power_w": 0.0}, {"battery_id": "bat"}),
        (
            "inverters",
            {"battery_id": "bat"},
            {"max_power_w": 6000.0},
            {"profile_adjustment": {"nominal_power_w": 8000.0}},
        ),
    ],
)
def test_a_value_of_a_part_that_was_not_sent(
    group: str,
    member: dict[str, Any],
    value: dict[str, Any],
    update: dict[str, Any],
    file: Path,
) -> None:
    """The group was set without profile_adjustment, and then one value in it."""
    config = get_config(init=True)
    path = f"devices/{group}"
    config.set_nested_value(path, {"dev": {"device_id": "dev", **member}})
    for name, setting in value.items():
        config.set_nested_value(f"{path}/dev/profile_adjustment/{name}", setting)
    after = expected(config, f"{path}/dev", update)
    config.merge_settings_from_dict(nested(f"{path}/dev", update))
    assert values(config, f"{path}/dev") == after
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert values(config, f"{path}/dev") == after


@pytest.mark.parametrize("single", [True, False])
def test_a_refused_value_is_not_remembered(single: bool, file: Path) -> None:
    """The settings can be built again after a value was refused."""
    config = get_config(init=True)
    group = "devices/batteries"
    config.set_nested_value(group, {"dev": deepcopy(BATTERY)})
    if single:
        config.set_nested_value(f"{group}/dev/min_soc_percentage", 30)
    before = values(config, f"{group}/dev")
    with pytest.raises(ValueError):
        config.set_nested_value(f"{group}/dev/max_soc_percentage", 10)
    assert values(config, f"{group}/dev") == before
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert values(config, f"{group}/dev") == before


@pytest.mark.parametrize(
    "path, value",
    [
        ("prediction/hours", "many"),
        ("measurement/load_emr_keys", 5),
        ("devices/batteries/dev/max_soc_percentage", 10),
        ("measurement/unknown", 1),
    ],
)
def test_a_refused_value_keeps_settings_that_are_in_no_source(
    path: str, value: Any, file: Path
) -> None:
    """The Home Assistant adapter sets measurement keys directly."""
    config = get_config(init=True)
    config.set_nested_value("devices/batteries", {"dev": deepcopy(BATTERY)})
    config.set_nested_value("devices/batteries/dev/min_soc_percentage", 30)
    config.measurement.load_emr_keys = ["load_emr"]
    assert config.devices.batteries
    config.devices.batteries["dev"].charge_rates = [0.0, 0.5, 1.0]
    before = config.model_dump()
    for _ in range(2):
        with pytest.raises((ValueError, TypeError)):
            config.set_nested_value(path, value)
        assert config.model_dump() == before
    assert config.measurement.load_emr_keys == ["load_emr"]


@pytest.mark.parametrize(
    "group, former, changed",
    [
        ("batteries", {"capacity_wh": 9000}, {"nominal_capacity_wh": 9000}),
        (
            "batteries",
            {"max_charge_power_w": 1500.0},
            {"max_charge_power_w": 1500.0, "max_discharge_power_w": 1500.0},
        ),
        ("inverters", {"max_power_w": 7000.0}, {"nominal_power_w": 7000.0}),
    ],
)
def test_former_fields(
    group: str, former: dict[str, Any], changed: dict[str, Any], config_eos: ConfigEOS
) -> None:
    client = TestClient(app)
    path = f"devices/{group}"
    member = deepcopy(GROUPS[path][0])
    if group == "batteries":  # Former clients can not change different limits
        member["grid_export_rates"] = None
        member["battery_profile"] = "legacy-flat"
        member["profile_adjustment"]["max_discharge_power_w"] = 3000.0
    assert client.put(f"/v1/config/{path}", json={"dev": member}).status_code == 200
    after = expected(config_eos, f"{path}/dev", {"profile_adjustment": changed})
    answer = client.put("/v1/config", json=nested(f"{path}/dev", former))
    assert answer.status_code == 200, answer.text
    assert values(config_eos, f"{path}/dev") == after


def test_grid_connection(config_eos: ConfigEOS) -> None:
    client = TestClient(app)
    grid = {"import_limit_w": 8000.0, "export_limit_w": 4000.0}
    path = "devices/grid_connection"
    assert client.put(f"/v1/config/{path}", json=grid).status_code == 200
    after = expected(config_eos, path, {"import_limit_w": 7000.0})
    assert client.put("/v1/config", json=nested(path, {"import_limit_w": 7000.0})).is_success
    assert values(config_eos, path) == after


class TestAsBefore:
    """What a partial update does not change."""

    @pytest.mark.parametrize("in_file", [True, False])
    def test_setting_the_group_replaces_the_whole_device(self, in_file: bool, file: Path) -> None:
        """Values of the file do not come back, also after a partial update."""
        if in_file:
            data = {"general": {"version": __version__}, "devices": {"batteries": {"dev": BATTERY}}}
            file.write_text(json.dumps(data), encoding="utf-8")
        config = get_config(init=True)
        group = "devices/batteries"
        config.set_nested_value(group, {"dev": deepcopy(BATTERY)})
        new = {"device_id": "dev", "profile_adjustment": {"nominal_capacity_wh": 5000}}
        config.set_nested_value(group, {"dev": new})
        after = values(config, f"{group}/dev")
        assert after["min_soc_percentage"] == 0
        assert after["profile_adjustment"]["max_charge_power_w"] is None
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert values(config, f"{group}/dev") == after

    def test_replaced_values_stay_away_after_a_partial_update(self, file: Path) -> None:
        data = {"general": {"version": __version__}, "devices": {"batteries": {"dev": BATTERY}}}
        file.write_text(json.dumps(data), encoding="utf-8")
        config = get_config(init=True)
        group = "devices/batteries"
        new = {"device_id": "dev", "profile_adjustment": {"nominal_capacity_wh": 5000}}
        config.set_nested_value(group, {"dev": new})
        after = expected(config, f"{group}/dev", {"max_soc_percentage": 95})
        config.merge_settings_from_dict(nested(f"{group}/dev", {"max_soc_percentage": 95}))
        assert values(config, f"{group}/dev") == after

    def test_replacing_a_part_of_a_device(self, config_eos: ConfigEOS) -> None:
        """Setting profile_adjustment replaces it as a whole, also when it is built again."""
        group = "devices/batteries"
        config_eos.set_nested_value(group, {"dev": deepcopy(BATTERY)})
        path = f"{group}/dev/profile_adjustment"
        config_eos.set_nested_value(path, {"nominal_capacity_wh": 5000})
        after = values(config_eos, f"{group}/dev")
        assert after["profile_adjustment"]["max_charge_power_w"] is None
        assert after["min_soc_percentage"] == 20
        config_eos.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert values(config_eos, f"{group}/dev") == after

    @pytest.mark.parametrize("way", ["group", "merge"])
    def test_none_still_clears_a_value(self, way: str, file: Path, monkeypatch: Any) -> None:
        group = "devices/batteries"
        config = create(way, group, {"dev": BATTERY}, file, monkeypatch)
        update = {"profile_adjustment": {"max_charge_power_w": None}}
        after = expected(config, f"{group}/dev", update)
        config.merge_settings_from_dict(nested(f"{group}/dev", update))
        assert values(config, f"{group}/dev") == after

    @pytest.mark.parametrize("way", ["group", "merge"])
    @pytest.mark.parametrize("rest", [True, False])
    def test_a_refused_update_changes_nothing(
        self, rest: bool, way: str, file: Path, monkeypatch: Any
    ) -> None:
        group = "devices/batteries"
        config = create(way, group, {"dev": BATTERY}, file, monkeypatch)
        config.to_config_file()
        saved, before = file.read_bytes(), values(config, f"{group}/dev")
        runtime = deepcopy(ConfigEOS._runtime_settings)
        update = {"min_soc_percentage": 30, "max_soc_percentage": 300}
        if rest:
            answer = TestClient(app).put("/v1/config", json=nested(f"{group}/dev", update))
            assert answer.status_code == 422
        else:
            with pytest.raises(ValueError):
                config.merge_settings_from_dict(nested(f"{group}/dev", update))
        assert values(config, f"{group}/dev") == before
        assert ConfigEOS._runtime_settings == runtime
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert values(config, f"{group}/dev") == before
        config.reset_settings()
        config.to_config_file()
        assert file.read_bytes() == saved

    def test_reset_drops_the_runtime_settings(self, file: Path) -> None:
        data = {"general": {"version": __version__}, "devices": {"batteries": {"dev": BATTERY}}}
        file.write_text(json.dumps(data), encoding="utf-8")
        config = get_config(init=True)
        group = "devices/batteries"
        before = values(config, f"{group}/dev")
        config.set_nested_value(group, {"dev": {"device_id": "dev"}})
        config.merge_settings_from_dict(nested(f"{group}/dev", {"min_soc_percentage": 50}))
        config.reset_settings()
        assert values(config, f"{group}/dev") == before
