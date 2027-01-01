"""A partial update changes only the fields it names, however the device was set before."""

import json
from concurrent.futures import ThreadPoolExecutor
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
from akkudoktoreos.server.dash.configuration import create_config_details
from akkudoktoreos.server.eos import app
from akkudoktoreos.utils.datetimeutil import to_datetime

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
# Its import limit is the one of the grid connection now
FORMER_INVERTER: dict[str, Any] = {
    "device_id": "dev",
    "max_power_wh": 8000,
    "max_grid_import_power_w": 5000,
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
ZONE_WITHOUT_PRESENCE = {key: ZONE[key] for key in ZONE if key != "presence_area_id"}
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
    "path, value, items",
    [
        ("devices/batteries/dev/soc_value_steps/0", [40, 0.3], [(40.0, 0.3), (50.0, 0.1)]),
        # Its validator sorts the list, but the item keeps its index
        ("devices/batteries/dev/charge_rates/0", 0.7, [0.7, 0.5, 1.0]),
        ("devices/batteries/dev/charge_rates/1", 1, [0.0, 1.0, 1.0]),
        ("devices/home_appliances/dev/load_profile_power_w/3", 300, [100.0, 200.0, 0.0, 300.0]),
    ],
)
def test_an_item_of_a_list(path: str, value: Any, items: list[Any], config_eos: ConfigEOS) -> None:
    client = TestClient(app)
    washer = {"device_id": "dev", "load_profile_power_w": [100, 200]}
    battery = {**BATTERY, "soc_value_steps": [[20, 0.2], [50, 0.1]]}
    devices = {"batteries": {"dev": battery}, "home_appliances": {"dev": washer}}
    assert client.put("/v1/config/devices", json=devices).status_code == 200
    answer = client.put(f"/v1/config/{path}", json=value)
    assert answer.status_code == 200, answer.text
    # The types count, too: 300 == 300.0
    assert repr(config_eos.get_nested_value(path.rpartition("/")[0])) == repr(items)


def test_the_check_of_the_settings_above_changes_nothing(file: Path) -> None:
    """The adaptive PV forecast adds the regional weather model, but only as long as it is set."""
    config = get_config(init=True)
    config.set_nested_value("pvforecast/adaptive/weather_models/1", "gfs_seamless")
    config.set_nested_value("pvforecast/adaptive/regional_weather_model", None)
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    models = config.get_nested_value("pvforecast/adaptive/weather_models")
    assert models == ["best_match", "gfs_seamless"]


@pytest.mark.parametrize(
    "path, value",
    [
        ("devices/batteries/new/min_soc_percentage", 20),
        ("devices/batteries/1/charge_rates/0", 0.5),  # The whole group is remembered
        ("devices/electric_vehicles/new/profile_adjustment/nominal_capacity_wh", 50000.0),
        ("devices/inverters/new/battery_id", "bat"),
        ("devices/home_appliances/new/consumption_wh", 1000),
        ("thermal/zones/new/model_reference", "model"),
    ],
)
def test_a_value_of_a_new_member(path: str, value: Any, file: Path) -> None:
    """Setting a value of a device or zone that does not exist adds it with its key as ID."""
    config = get_config(init=True)
    config.set_nested_value(path, value)
    section, group, key = path.split("/")[:3]
    id_field = "zone_id" if section == "thermal" else "device_id"
    assert config.get_nested_value(f"{section}/{group}/{key}/{id_field}") == key
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert config.get_nested_value(path) == value


def test_the_last_item_of_a_list(file: Path) -> None:
    """An index of -1 is remembered as the whole list, like other indices."""
    config = get_config(init=True)
    config.merge_settings_from_dict(
        {"devices": {"batteries": {"dev": {**BATTERY, "charge_rates": [0.0, 0.5, 1.0]}}}}
    )
    config.set_nested_value("devices/batteries/dev/charge_rates/-1", 0.7)
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert config.get_nested_value("devices/batteries/dev/charge_rates") == [0.0, 0.5, 0.7]


@pytest.mark.parametrize(
    "path, value",
    [
        ("prediction/hours", "many"),
        ("measurement/load_emr_keys", 5),
        ("devices/batteries/dev/max_soc_percentage", 10),
        ("measurement/unknown", 1),
        # One member of a dictionary, which only the check of the whole field refuses
        ("optimization/penalties/ev_soc_miss", -7.5),
        # An item of a list, also one that would extend it
        ("devices/batteries/dev/charge_rates/1", 7.5),
        ("devices/batteries/dev/charge_rates/4", 7.5),
        # Only the battery knows that this is below its minimum
        ("devices/batteries/dev/reserve_soc_time_windows/windows/0/value", 5.0),
    ],
)
def test_a_refused_value_keeps_settings_that_are_in_no_source(
    path: str, value: Any, file: Path
) -> None:
    """The Home Assistant adapter sets measurement keys directly."""
    config = get_config(init=True)
    config.set_nested_value("devices/batteries", {"dev": deepcopy(BATTERY)})
    config.set_nested_value("devices/batteries/dev/min_soc_percentage", 30)
    window = {"start_time": "00:00", "duration": "6 hours", "value": 40.0}
    config.set_nested_value("devices/batteries/dev/reserve_soc_time_windows/windows", [window])
    config.measurement.load_emr_keys = ["load_emr"]
    assert config.devices.batteries
    config.devices.batteries["dev"].charge_rates = [0.0, 0.5, 1.0]
    before = config.model_dump()
    for _ in range(2):
        with pytest.raises((ValueError, TypeError)):
            config.set_nested_value(path, value)
        assert config.model_dump() == before
    assert config.measurement.load_emr_keys == ["load_emr"]
    # It is not remembered either: another change is accepted, and the saved file is valid.
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    config.to_config_file()
    config.reset_settings()
    assert config.prediction.hours == 40


def test_an_incomplete_item_of_a_list_is_refused(file: Path) -> None:
    """The check of the household reads all values of an input, a new one has only the first."""
    config = get_config(init=True)
    inputs = [
        {"key": key, "branch": key, "role": role}
        for key, role in {"g": "grid", "p": "pv", "p2": "pv"}.items()
    ]
    keys = {"grid_import_emr_keys": ["g"], "pv_production_emr_keys": ["p", "p2"]}
    household = {"topology": "separate_ac", "inputs": inputs[:2]}
    config.merge_settings_from_dict({"measurement": {**keys, "household": household}})
    client = TestClient(app)
    path = "/v1/config/measurement/household/inputs"
    before = client.get(path).json()

    answer = client.put(f"{path}/2/key", json="p2")

    assert answer.status_code == 400
    assert "set the whole list" in answer.json()["detail"]
    assert client.get(path).json() == before
    assert client.put(path, json=inputs).status_code == 200


@pytest.mark.parametrize("item", ["0/value", "0/duration", "1/start_time"])
def test_a_new_time_window_without_its_start_is_refused(item: str, file: Path) -> None:
    """Saved with an incomplete window, EOS would start with the default configuration."""
    config = get_config(init=True)
    config.set_nested_value("devices/batteries", {"dev": {"device_id": "dev"}})
    client = TestClient(app)
    path = "/v1/config/devices/batteries/dev/reserve_soc_time_windows/windows"
    value = {"value": 40, "duration": "2 hours", "start_time": "10:00"}[item.split("/")[1]]

    answer = client.put(f"{path}/{item}", json=value)
    config.to_config_file()
    config.reset_settings()

    assert "dev" in config.get_nested_value("devices/batteries")
    assert answer.status_code == 400
    assert "set the whole list" in answer.json()["detail"]
    assert client.put(path, json=[{"start_time": "10:00", "value": 40}]).status_code == 200
    assert client.put(f"{path}/0/duration", json="2 hours").status_code == 200
    config.to_config_file()
    config.reset_settings()
    [window] = config.get_nested_value(path.removeprefix("/v1/config/"))
    assert (window.value, window.duration.total_hours()) == (40, 2)


@pytest.mark.parametrize("whole", [True, False])
def test_a_negative_duration_of_a_time_window_is_refused(whole: bool, file: Path) -> None:
    """It was saved as a text that EOS does not read."""
    window = {"start_time": "10:00", "duration": "2 hours", "value": 40}
    config = get_config(init=True)
    config.set_nested_value(
        "devices/batteries",
        {"dev": {"device_id": "dev", "reserve_soc_time_windows": {"windows": [window]}}},
    )
    path = "devices/batteries/dev/reserve_soc_time_windows/windows"
    with pytest.raises(ValueError, match="must not be negative"):
        if whole:
            config.set_nested_value(path, [{**window, "duration": -1}])
        else:
            config.set_nested_value(f"{path}/0/duration", -1)
    config.to_config_file()
    config.reset_settings()
    [saved] = config.get_nested_value(path)
    assert saved.duration.total_hours() == 2


def test_a_new_group_without_its_required_settings_is_refused(file: Path) -> None:
    """Saved without ``positive_power``, EOS would start with the default configuration."""
    config = get_config(init=True)
    config.set_nested_value("devices/batteries", {"dev": {"device_id": "dev"}})
    path = "devices/batteries/dev/capacity_estimation"
    with pytest.raises(ValueError, match="set the whole list or group"):
        config.set_nested_value(f"{path}/power_key", "p")
    config.set_nested_value(path, {"power_key": "p", "positive_power": "charging"})
    config.set_nested_value(f"{path}/power_key", "p2")
    config.update()


@pytest.mark.parametrize(
    "duration, end", [("P1M", "2027-01-01"), ("P1Y", "2027-12-01"), ("P1Y2M10DT4H", "2028-02-11")]
)
def test_a_duration_in_months_is_readable_after_saving(
    duration: str, end: str, file: Path
) -> None:
    """A month is a calendar month, also after saving: December has 31 days."""
    window = {"start_time": "00:00", "date": "2026-12-01", "duration": duration}
    config = get_config(init=True)
    path = "elecfee/elecfeefixed/consumption_amt_kwh/windows"
    config.set_nested_value(path, [window])
    config.to_config_file()
    config.reset_settings()
    saved = config.get_nested_value(path)[0]
    last_day = to_datetime(end, in_timezone="Europe/Berlin").subtract(minutes=1)
    assert saved.contains(last_day)
    assert not saved.contains(last_day.add(hours=5))


def test_a_part_of_the_household_after_the_household_was_set(file: Path) -> None:
    """Setting a part of the household keeps the fields the household was set with."""
    config = get_config(init=True)
    client = TestClient(app)
    root = "/v1/config"
    inputs = [
        {"key": key, "branch": key, "role": role}
        for key, role in {"g": "grid", "p": "pv", "p2": "pv"}.items()
    ]
    keys = {"grid_import_emr_keys": ["g"], "pv_production_emr_keys": ["p", "p2"]}
    household = {"topology": "separate_ac", "inputs": inputs[:2]}
    assert client.put(root, json={"measurement": keys}).status_code == 200
    assert client.put(f"{root}/measurement/household", json=household).status_code == 200
    path = f"{root}/measurement/household/inputs"
    assert client.put(path, json=inputs).status_code == 200

    answer = client.put(root, json={"prediction": {"hours": 42}})

    assert answer.status_code == 200, answer.text
    assert config.prediction.hours == 42
    assert config.measurement.household is not None
    assert config.measurement.household.topology == "separate_ac"
    assert [item.key for item in config.measurement.household.inputs] == ["g", "p", "p2"]


def test_a_part_of_the_household_in_a_whole_update(file: Path) -> None:
    """``PUT /v1/config`` with a part of the household keeps its other fields, too."""
    config = get_config(init=True)
    keys = {"grid_import_emr_keys": ["g"], "pv_production_emr_keys": ["p", "p2"]}
    inputs = [
        {"key": key, "branch": key, "role": role}
        for key, role in {"g": "grid", "p": "pv", "p2": "pv"}.items()
    ]
    config.merge_settings_from_dict({"measurement": keys})
    path = "measurement/household"
    config.set_nested_value(path, {"topology": "separate_ac", "inputs": inputs[:2]})
    config.merge_settings_from_dict(nested(f"{path}/inputs", inputs))
    before = config.get_nested_value(path)
    assert before.topology == "separate_ac"
    assert len(before.inputs) == 3

    with pytest.raises(ValueError, match="do not match the selected AC topology"):
        config.merge_settings_from_dict(nested(f"{path}/inputs", [{**inputs[1], "role": "site"}]))

    config.merge_settings_from_dict({"prediction": {"hours": 42}})
    assert config.get_nested_value(path) == before


@pytest.mark.parametrize(
    "path, whole, part, kept",
    [
        (
            "thermal/zones/z/comfort",
            {"min_temperature_c": 19, "target_temperature_c": 20, "max_temperature_c": 22},
            ("max_temperature_c", 23),
            ("min_temperature_c", 19),
        ),
        (
            "thermal/tracking",
            {"lease_seconds": 120, "max_increase_c": 0.4},
            ("max_increase_c", 0.3),
            ("lease_seconds", 120),
        ),
    ],
)
def test_a_part_of_another_plain_model_after_the_whole(
    path: str, whole: dict[str, Any], part: tuple[str, Any], kept: tuple[str, Any], file: Path
) -> None:
    """The other settings that are no setting model keep their fields like the household."""
    config = get_config(init=True)
    config.set_nested_value(path, whole)
    config.set_nested_value(f"{path}/{part[0]}", part[1])

    config.merge_settings_from_dict({"prediction": {"hours": 42}})

    assert config.get_nested_value(f"{path}/{part[0]}") == part[1]
    assert config.get_nested_value(f"{path}/{kept[0]}") == kept[1]


def test_another_kind_of_heat_distribution_replaces_the_former_one(file: Path) -> None:
    """The settings of the former kind do not fit the new one."""
    config = get_config(init=True)
    config.merge_settings_from_dict(deepcopy(THERMAL))
    path = "thermal/zones/living/distribution"
    air = {
        "kind": "air",
        "air_capacity_j_per_k": 100000.0,
        "air_temperature_bounds": {"min_temperature_c": 5.0, "max_temperature_c": 60.0},
        "fan_levels": [{"level_id": "low", "conductance_w_per_k": 100.0}],
        "default_fan_level_id": "low",
    }
    config.set_nested_value(path, air)
    config.merge_settings_from_dict(nested(path, {"kind": "direct"}))
    assert config.get_nested_value(path).kind == "direct"
    # The parameters of the building have no kind, only other names
    path = "thermal/zones/living/model_parameters"
    parameters = config.get_nested_value(path).model_dump()
    parameters["electric_gain_kelvin_per_kwh"] = parameters.pop("heat_gain_kelvin_per_kwh")
    config.set_nested_value(path, parameters)
    parameters["heat_gain_kelvin_per_kwh"] = parameters.pop("electric_gain_kelvin_per_kwh")
    config.merge_settings_from_dict(nested(path, parameters))
    assert config.get_nested_value(path).heat_gain_kelvin_per_kwh > 0
    # After the zones were set as a whole, another kind in a zone must not replace the zone
    zone = {**deepcopy(ZONE), "state_history_hours": 72, "distribution": air}
    config.set_nested_value("thermal/zones", {"living": zone})
    path = "thermal/zones/living"
    before = values(config, path)
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        config.merge_settings_from_dict(nested(f"{path}/distribution", {"kind": "direct"}))
    config.merge_settings_from_dict({"prediction": {"hours": 42}})
    assert values(config, path) == before


def test_eosdash_shows_one_card_for_the_whole_household() -> None:
    """Its fields depend on each other, so it can only be created or removed as a whole."""
    details = create_config_details(ConfigEOS, {"measurement": {"household": None}})
    household = [key for key in details if key.startswith("measurement.household")]
    assert household == ["measurement.household"]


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


@pytest.mark.parametrize(
    "path, body",
    [
        ("pvforecast/planes/0/peakpower", "Infinity"),
        ("server/port", "Infinity"),
        ("pvforecast/planes", '[{"peakpower": "-inf"}]'),
        ("pvforecast", '{"planes": [{"peakpower": 1e999}]}'),
        ("", '{"pvforecast": {"planes": [{"peakpower": Infinity}]}}'),
        # A masked key: only the other values are merged
        ("pvforecast", '{"planes": [{"peakpower": "nan"}], "solcast": {"api_key": "***"}}'),
        (  # Valid only with the present maximum
            "pvforecast",
            '{"planes": [{"peakpower": "inf"}], "akkudoktor": {"calibration_min_factor": 4}, '
            '"solcast": {"api_key": "***"}}',
        ),
        (  # A former name
            "pvforecast",
            '{"provider_settings": {"PVForecastAkkudoktorLocal": {"temperature_coefficient": '
            'Infinity}}, "solcast": {"api_key": "***"}}',
        ),
    ],
)
def test_refuses_a_number_that_is_not_finite(path: str, body: str, file: Path) -> None:
    config = get_config(init=True)
    pvforecast = {
        "planes": [{"peakpower": 9.9}],
        "akkudoktor": {"calibration_max_factor": 9.0},
        "solcast": {"api_key": "key"},
    }
    config.merge_settings_from_dict({"pvforecast": pvforecast})
    url = f"/v1/config/{path}".rstrip("/")
    client = TestClient(app)
    answer = client.put(url, content=body, headers={"Content-Type": "application/json"})
    assert answer.status_code == 400, answer.text
    assert (path or "pvforecast") in answer.json()["detail"]
    assert client.get("/v1/config").status_code == 200
    # The file keeps the value, too
    config.to_config_file()
    config.reset_settings()
    assert config.get_nested_value("pvforecast/planes/0/peakpower") == 9.9


@pytest.mark.parametrize("way", ["restore", "revert"])
@pytest.mark.parametrize("number", [float("inf"), float("nan"), "inf"])
def test_refuses_a_file_with_a_number_that_is_not_finite(way: str, number: Any, file: Path) -> None:
    config = get_config(init=True)
    power = "pvforecast/planes/0/peakpower"
    config.merge_settings_from_dict({"pvforecast": {"planes": [{"peakpower": 9.9}]}})
    config.to_config_file()
    saved = file.read_text(encoding="utf-8")
    data = {
        "general": {"version": __version__},
        "pvforecast": {"planes": [{"peakpower": number}]},
    }
    client = TestClient(app)
    if way == "restore":
        headers = {"Content-Type": "application/json"}
        answer = client.put("/v1/config/restore", content=json.dumps(data), headers=headers)
    else:
        file.with_suffix(".edited").write_text(json.dumps(data), encoding="utf-8")
        answer = client.put("/v1/config/revert", params={"backup_id": "edited"})
    assert answer.status_code == 400, answer.text
    assert power in answer.json()["detail"]
    assert client.get("/v1/config").status_code == 200
    assert config.get_nested_value(power) == 9.9
    assert file.read_text(encoding="utf-8") == saved


def test_a_number_that_is_already_not_finite_blocks_no_other_change(
    file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EOS_OPTIMIZATION__TERMINAL_VALUE_EURO_PER_KWH", "inf")
    power = "devices/batteries/dev/profile_adjustment/max_charge_power_w"
    settings = {"general": {"version": __version__}, **nested(power, float("inf"))}
    file.write_text(json.dumps(settings), encoding="utf-8")
    config = get_config(init=True)
    assert config.get_nested_value(power) == float("inf")
    assert config.optimization.terminal_value_euro_per_kwh == float("inf")
    # The former path sets the whole group with the limit from the file
    config.set_nested_value("devices/batteries/dev/charging_efficiency", 0.91)
    # Written back together with the limit
    update = {
        "min_soc_percentage": 25,
        "profile_adjustment": {"max_charge_power_w": float("inf")},
    }
    config.merge_settings_from_dict(nested("devices/batteries/dev", update))
    assert values(config, "devices/batteries/dev")["min_soc_percentage"] == 25
    assert config.get_nested_value(power.replace("max_charge_power_w", "charge_efficiency")) == 0.91
    # A limit that was corrected is not accepted again, although the file still holds it
    config.set_nested_value(power, 3000.0)
    with pytest.raises(ValueError, match="Not a finite number"):
        config.merge_settings_from_dict(nested(power, float("inf")))
    # Also if the file was edited meanwhile
    settings["ems"] = {"interval": "inf"}
    file.write_text(json.dumps(settings), encoding="utf-8")
    config.merge_settings_from_dict({"prediction": {"hours": 40}})
    assert config.prediction.hours == 40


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

    @pytest.mark.parametrize("rest", [True, False])
    def test_a_refused_reference_changes_nothing(self, rest: bool, config_eos: ConfigEOS) -> None:
        """The check of the whole configuration refuses an update as a whole."""
        config_eos.merge_settings_from_dict({"prediction": {"hours": 40}})
        before = config_eos.model_dump(mode="json")
        heat_source = {
            "device_id": "hp1",
            "kind": "heat_pump",
            "max_electric_power_w": 2000,
            "heat_pump": {"preset": "aira_8", "delivery_temperature_c": 35},
            "zone_ids": ["missing"],
        }
        update = {
            "prediction": {"hours": 96},
            "devices": {"heat_sources": {"hp1": heat_source}},
        }
        if rest:
            assert TestClient(app).put("/v1/config", json=update).status_code == 400
        else:
            with pytest.raises(ValueError, match="unknown thermal zones"):
                config_eos.merge_settings_from_dict(update)
        assert config_eos.model_dump(mode="json") == before
        config_eos.merge_settings_from_dict({"prediction": {"hours": 41}})
        assert config_eos.prediction.hours == 41

    @pytest.mark.parametrize("item", [True, False])
    def test_a_heat_source_zone_change_keeps_references_valid(self, item: bool, file: Path) -> None:
        config = get_config(init=True)
        config.merge_settings_from_dict(
            {**CONTEXT["devices/heat_sources"], **nested("devices/heat_sources/hp1", SOURCE)}
        )
        path = "devices/heat_sources/hp1/zone_ids"
        request_path = f"{path}/0" if item else path
        client = TestClient(app)
        valid = client.put(f"/v1/config/{request_path}", json="second" if item else ["second"])
        assert valid.status_code == 200, valid.text

        rejected = client.put(f"/v1/config/{request_path}", json="missing" if item else ["missing"])
        assert rejected.status_code == 400
        assert "unknown thermal zones" in rejected.json()["detail"]
        assert config.get_nested_value(path) == ["second"]

        config.to_config_file()
        saved = json.loads(file.read_text("utf-8"))
        assert saved["devices"]["heat_sources"]["hp1"]["zone_ids"] == ["second"]
        config.reset_settings()
        assert config.get_nested_value(path) == ["second"]

    def test_a_zone_list_change_preserves_an_existing_staged_reference(self, file: Path) -> None:
        config = get_config(init=True)
        config.merge_settings_from_dict(CONTEXT["devices/heat_sources"])
        group = "devices/heat_sources"
        path = f"{group}/hp1/zone_ids"
        client = TestClient(app)

        staged = client.put(f"/v1/config/{group}", json={"hp1": {**SOURCE, "zone_ids": ["later"]}})
        assert staged.status_code == 200, staged.text

        accepted = client.put(f"/v1/config/{path}", json=["later", "living"])
        assert accepted.status_code == 200, accepted.text
        assert config.get_nested_value(path) == ["later", "living"]

        rejected = client.put(f"/v1/config/{path}", json=["later", "missing"])
        assert rejected.status_code == 400
        assert "unknown thermal zones: ['missing']" in rejected.json()["detail"]
        assert config.get_nested_value(path) == ["later", "living"]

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


class TestRemovedMembers:
    """A member that a new value of its group does not hold stays removed."""

    @pytest.mark.parametrize(
        "group, way, remaining",
        [(group, "file", ["dev"]) for group in GROUPS]
        + [
            ("devices/home_appliances", way, remaining)
            for way, remaining in (
                ("group", ["dev"]),
                ("section", []),
                ("merge", ["dev"]),
                ("environment", []),
            )
        ],
    )
    def test_removed_member_stays_removed(
        self,
        group: str,
        way: str,
        remaining: list[str],
        file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        member = GROUPS[group][0]
        members = {"dev": member, "other": member_of(member, "other")}
        config = create(way, group, members, file, monkeypatch)
        config.set_nested_value(group, {key: deepcopy(members[key]) for key in remaining})
        assert list(config.get_nested_value(group)) == remaining
        # The configuration is built again, before the file was saved and after it.
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.get_nested_value(group)) == remaining
        config.to_config_file()
        config.update()
        assert list(config.get_nested_value(group)) == remaining
        if way != "environment":
            config.reset_settings()
            # An empty group is not saved, so it may have its default None again.
            assert list(config.get_nested_value(group) or {}) == remaining

    def test_rest_update_does_not_bring_it_back(self, config_eos: ConfigEOS) -> None:
        client = TestClient(app)
        path = "/v1/config/devices/home_appliances"
        both = {"dev": APPLIANCE, "other": member_of(APPLIANCE, "other")}
        assert client.put(path, json=both).status_code == 200
        assert client.put(path, json={"dev": APPLIANCE}).status_code == 200
        answer = client.put("/v1/config", json={"prediction": {"hours": 40}})
        assert answer.status_code == 200, answer.text
        assert list(answer.json()["devices"]["home_appliances"]) == ["dev"]

    def test_removed_in_a_section(self, file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Only a group that was sent loses members, the others fall back to the file."""
        both = {"dev": BATTERY, "other": member_of(BATTERY, "other")}
        config = create("file", "devices/batteries", both, file, monkeypatch)
        config.set_nested_value("devices", {"batteries": {"dev": BATTERY}})
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.get_nested_value("devices/batteries")) == ["dev"]
        config.set_nested_value("devices", {"home_appliances": {"dev": APPLIANCE}})
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.get_nested_value("devices/batteries")) == ["dev"]

    @pytest.mark.parametrize(
        "way, merge", [("file", True), ("file", False), ("environment", True), ("group", True)]
    )
    def test_added_again_without_its_former_values(
        self, merge: bool, way: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        group = "devices/batteries"
        config = create(way, group, {"dev": BATTERY}, file, monkeypatch)
        config.set_nested_value(group, {})
        new = {"dev": {"device_id": "dev", "max_soc_percentage": 80}}
        if merge:
            config.merge_settings_from_dict(nested(group, new))
        else:
            config.set_nested_value(group, new)
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        after = values(config, f"{group}/dev")
        assert after["max_soc_percentage"] == 80
        assert after["min_soc_percentage"] == 0

    def test_reset_brings_back_the_member_of_the_file(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        group = "devices/batteries"
        config = create("file", group, {"dev": BATTERY}, file, monkeypatch)
        config.set_nested_value(group, {})
        config.reset_settings()
        assert list(config.get_nested_value(group)) == ["dev"]

    def test_a_refused_group_removes_nothing(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        group = "devices/batteries"
        both = {"dev": BATTERY, "other": member_of(BATTERY, "other")}
        config = create("file", group, both, file, monkeypatch)
        with pytest.raises(ValueError):
            config.set_nested_value(group, {"dev": {**BATTERY, "max_soc_percentage": 300}})
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert set(config.get_nested_value(group)) == {"dev", "other"}

    @pytest.mark.parametrize("way", ["file", "environment", "group"])
    def test_a_replacement_is_saved(
        self, way: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The configuration file holds the new member, also if the former one was not saved."""
        group = "devices/batteries"
        config = create(way, group, {"dev": BATTERY}, file, monkeypatch)
        config.set_nested_value(group, {"other": member_of(BATTERY, "other")})
        config.update()
        saved = json.loads(config.to_config_json())
        assert list(saved["devices"]["batteries"]) == ["other"]

    @pytest.mark.parametrize(
        "way, hidden_by",
        [("file", ("devices", {"home_appliances": {}})), ("environment", (None, None))],
    )
    def test_members_the_current_settings_do_not_show(
        self,
        hidden_by: tuple[str | None, Any],
        way: str,
        file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The group was cleared or hidden before, but a source still defines the member."""
        group = "devices/batteries"
        config = create(way, group, {"dev": BATTERY}, file, monkeypatch)
        config.set_nested_value(hidden_by[0] or group, hidden_by[1])
        config.set_nested_value(group, {"other": member_of(BATTERY, "other")})
        config.update()
        assert list(config.get_nested_value(group)) == ["other"]

    def test_a_group_below_a_default_section(self, file: Path) -> None:
        config = get_config(init=True)
        group = "adapter/homeassistant/config_entity_ids"
        entity_ids = {"devices/batteries/dev/min_soc_percentage": "sensor.a", "x": "sensor.x"}
        config.set_nested_value(group, entity_ids)
        config.set_nested_value(group, {"x": "sensor.x"})
        config.update()
        assert config.get_nested_value(group) == {"x": "sensor.x"}

    @pytest.mark.parametrize(
        "way, inverters",
        [("file", {}), ("environment", {}), ("file", {"dev": {"device_id": "dev"}})],
    )
    def test_the_former_import_limit_of_a_replaced_inverter_stays(
        self,
        way: str,
        inverters: dict[str, Any],
        file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """It limits the grid connection, not only the inverter."""
        group = "devices/inverters"
        config = create(way, group, {"dev": FORMER_INVERTER}, file, monkeypatch)
        assert config.devices.grid_connection.import_limit_w == 5000
        config.set_nested_value(group, deepcopy(inverters))
        config.update()
        assert list(config.devices.inverters or {}) == list(inverters)
        assert config.devices.grid_connection.import_limit_w == 5000
        config.to_config_file()
        config.reset_settings()
        assert config.devices.grid_connection.import_limit_w == 5000

    def test_a_member_in_use_is_not_removed(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every later update would be refused otherwise."""
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create("file", "devices/heat_sources", source, file, monkeypatch)
        zones = list(config.thermal.zones)
        with pytest.raises(ValueError, match="unknown thermal zones"):
            config.set_nested_value("thermal/zones", {})
        assert list(config.thermal.zones) == zones
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.thermal.zones) == zones
        # Without the heat source they can go.
        config.set_nested_value("devices/heat_sources", {})
        config.set_nested_value("thermal/zones", {})
        config.merge_settings_from_dict({"prediction": {"hours": 41}})
        assert config.thermal.zones == {}

    @pytest.mark.parametrize("way", ["merge", "file"])
    def test_a_member_in_use_is_not_removed_while_the_file_is_unreadable(
        self, way: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every later update would be refused otherwise, also after the file is corrected."""
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create(way, "devices/heat_sources", source, file, monkeypatch)
        if way == "merge":  # The zones too
            file.write_text(json.dumps({"general": {"version": __version__}}))
            config.reset_settings()
            config.merge_settings_from_dict({**THERMAL, "devices": {"heat_sources": source}})
        zones = list(config.thermal.zones)
        valid = file.read_text()
        file.write_text(valid + ",")
        with pytest.raises(ValueError, match="unknown thermal zones"):
            config.set_nested_value("thermal/zones", {})
        assert list(config.thermal.zones) == zones
        with pytest.raises(ValueError, match="could not be loaded"):
            config.merge_settings_from_dict({"prediction": {"hours": 40}})
        file.write_text(valid)
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.thermal.zones) == zones
        # Without the heat source they can go, also while the file is unreadable.
        file.write_text(valid + ",")
        config.set_nested_value("devices/heat_sources", {})
        config.set_nested_value("thermal/zones", {})
        assert config.thermal.zones == {}

    def test_a_member_in_use_by_a_hidden_setting_is_not_removed(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The heat source comes back from the file when the configuration is built again."""
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create("file", "devices/heat_sources", source, file, monkeypatch)
        config.set_nested_value("devices", {"home_appliances": {}})
        with pytest.raises(ValueError, match="unknown thermal zones"):
            config.set_nested_value("thermal/zones", {})
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert list(config.devices.heat_sources) == ["dev"]

    def test_the_lowest_import_limit_stays(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It does not matter which source has it."""
        group = "devices/inverters"
        config = create("environment", group, {"dev": FORMER_INVERTER}, file, monkeypatch)
        config.set_nested_value("devices/grid_connection/import_limit_w", 3000)
        config.set_nested_value("devices/inverters", {"dev2": {"device_id": "dev2"}})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 3000
        config.reset_settings()
        config.set_nested_value("devices/grid_connection/import_limit_w", 9000)
        config.set_nested_value("devices/inverters", {})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 5000

    def test_a_member_saved_since_the_last_setup(self, file: Path) -> None:
        config = get_config(init=True)
        group = "devices/batteries"
        config.set_nested_value(group, {"dev": BATTERY})
        config.to_config_file()
        config.set_nested_value(group, None)
        config.set_nested_value(group, {"other": member_of(BATTERY, "other")})
        config.update()
        assert list(config.get_nested_value(group)) == ["other"]

    def test_a_reference_to_a_member_that_follows_is_accepted(self, file: Path) -> None:
        """Settings can be given in any order, as before."""
        config = get_config(init=True)
        config.set_nested_value("devices/heat_sources", {"dev": {**SOURCE, "device_id": "dev"}})
        config.set_nested_value("thermal/zones", {"living": ZONE_WITHOUT_PRESENCE})
        config.update()
        assert list(config.devices.heat_sources) == ["dev"]

    def test_the_import_limit_stays_while_a_zone_is_missing(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The configuration is not valid when the inverter is removed, but later."""
        config = create("file", "devices/inverters", {"dev": FORMER_INVERTER}, file, monkeypatch)
        config.set_nested_value("devices/heat_sources", {"hp": {**SOURCE, "device_id": "hp"}})
        config.set_nested_value("devices/inverters", {})
        config.merge_settings_from_dict({"thermal": {"zones": {"living": ZONE_WITHOUT_PRESENCE}}})
        assert config.devices.grid_connection.import_limit_w == 5000

    @pytest.mark.parametrize("group", ["devices/batteries", "devices/inverters"])
    def test_the_limit_of_the_environment_stays_effective(
        self, group: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It can change later, and is not saved."""
        name = "EOS_DEVICES__GRID_CONNECTION__IMPORT_LIMIT_W"
        monkeypatch.setenv(name, "5000")
        config = get_config(init=True)
        monkeypatch.setenv(name, "9000")
        config.set_nested_value(group, {"dev": deepcopy(GROUPS[group][0])})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 9000
        assert "grid_connection" not in json.loads(config.to_config_json())["devices"]

    def test_the_limit_of_the_file_below_one_of_the_environment_is_saved(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_DEVICES__GRID_CONNECTION__IMPORT_LIMIT_W", "3000")
        config = create("file", "devices/inverters", {"dev": FORMER_INVERTER}, file, monkeypatch)
        config.set_nested_value("devices/inverters", {})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 3000
        saved = json.loads(config.to_config_json())
        assert saved["devices"]["grid_connection"]["import_limit_w"] == 5000

    def test_a_member_in_use_is_not_removed_along_with_another_error(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The new zone needs a presence area that may follow, the heat source the former zone."""
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create("file", "devices/heat_sources", source, file, monkeypatch)
        new = {**ZONE, "zone_id": "new", "presence_area_id": "later"}
        with pytest.raises(ValueError, match="unknown thermal zones"):
            config.set_nested_value("thermal/zones", {"new": new})
        config.merge_settings_from_dict({"prediction": {"hours": 40}})
        assert "living" in config.thermal.zones

    def test_the_trial_keeps_the_configuration_file(
        self, file: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        config = get_config(init=True)
        path = ConfigEOS._config_file_path
        other = tmp_path / "other.json"
        other.write_text(file.read_text("utf-8"), encoding="utf-8")
        monkeypatch.setattr(ConfigEOS, "_get_config_file_path", lambda: (other, True))
        config.set_nested_value("devices/batteries", {"dev": BATTERY})
        assert ConfigEOS._config_file_path == path

    def test_changes_at_the_same_time(self, config_eos: ConfigEOS) -> None:
        """A change during the trial of another one is not lost."""

        def change(number: int) -> None:
            if number % 2:
                config_eos.set_nested_value("devices/batteries", {"dev": deepcopy(BATTERY)})
            else:
                key = f"key{number}"
                config_eos.merge_settings_from_dict({"optimization": {"penalties": {key: 1.0}}})

        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(change, range(40)))
        config_eos.update()
        assert {f"key{i}" for i in range(0, 40, 2)} <= set(config_eos.optimization.penalties or {})

    def test_one_of_two_missing_zones(self, file: Path) -> None:
        """A heat source can be removed while another one still needs a zone that follows."""
        config = get_config(init=True)
        group = "devices/heat_sources"
        sources = {
            key: {**SOURCE, "device_id": key, "zone_ids": [f"zone_{key}"]} for key in ("a", "b")
        }
        config.set_nested_value(group, deepcopy(sources))
        config.set_nested_value(group, {"b": deepcopy(sources["b"])})
        assert list(config.get_nested_value(group)) == ["b"]

    def test_a_zone_in_use_next_to_a_missing_one(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create("file", "devices/heat_sources", source, file, monkeypatch)
        first = {**SOURCE, "device_id": "a", "zone_ids": ["later"]}
        config.set_nested_value("devices/heat_sources", {"a": first, **deepcopy(source)})
        with pytest.raises(ValueError, match="unknown thermal zones"):
            config.set_nested_value("thermal/zones", {})
        assert "living" in config.thermal.zones

    def test_a_refused_group_leaves_no_import_limit(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = get_config(init=True)

        remember = ConfigEOS._remember

        def refuse_groups(setting: dict[str, Any], groups: set[tuple[str, ...]]) -> None:
            if groups:
                raise ValueError("refused")
            remember(setting, groups)

        with monkeypatch.context() as patch:
            patch.setattr(ConfigEOS, "_remember", staticmethod(refuse_groups))
            with pytest.raises(ValueError, match="refused"):
                config.set_nested_value("devices/inverters", {"dev": deepcopy(FORMER_INVERTER)})
        config.update()
        assert config.devices.grid_connection.import_limit_w is None

    @pytest.mark.parametrize(
        "path, value",
        [
            ("devices/grid_connection/import_limit_w", 9000),
            ("devices/grid_connection", {"import_limit_w": 9000}),
            ("devices", {"grid_connection": {"import_limit_w": 9000}}),
            (None, {"devices": {"grid_connection": {"import_limit_w": 9000}}}),
        ],
    )
    def test_a_higher_import_limit_after_the_inverter_was_replaced(
        self, path: str | None, value: Any, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        group = "devices/inverters"
        config = create("environment", group, {"dev": FORMER_INVERTER}, file, monkeypatch)
        config.set_nested_value(group, {"dev": {"device_id": "dev"}})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 5000
        if path is None:
            config.merge_settings_from_dict(value)
        else:
            config.set_nested_value(path, value)
        config.update()
        assert config.devices.grid_connection.import_limit_w == 9000

    @pytest.mark.parametrize("limit", [None, 9000])
    def test_the_former_import_limit_after_another_one(
        self, limit: float | None, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only a limit set after the inverters replaces the former one."""
        group = "devices/inverters"
        config = create("environment", group, {"dev": FORMER_INVERTER}, file, monkeypatch)
        config.set_nested_value("devices/grid_connection/import_limit_w", limit)
        config.set_nested_value(group, {})
        config.update()
        assert config.devices.grid_connection.import_limit_w == 5000

    def test_a_replaced_heat_source_next_to_a_missing_zone(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With the former heat source, the zone would be heated by two of them."""
        group = "devices/heat_sources"
        source = {"dev": {**SOURCE, "device_id": "dev"}}
        config = create("file", group, source, file, monkeypatch)
        sources = {
            "a": {**SOURCE, "device_id": "a"},
            "b": {**SOURCE, "device_id": "b", "zone_ids": ["later"]},
        }
        config.set_nested_value(group, sources)
        assert list(config.get_nested_value(group)) == ["a", "b"]

    def test_a_channel_in_use_is_not_removed(self, file: Path) -> None:
        file.write_text(json.dumps({"general": {"version": __version__}, **THERMAL}), "utf-8")
        config = get_config(init=True)
        channels = list(config.measurement.channels)
        with pytest.raises(ValueError, match="presence measurement channel"):
            config.set_nested_value("measurement/channels", {})
        assert list(config.measurement.channels) == channels


def test_get_of_a_value_that_cannot_be_resolved_is_400(config_eos: ConfigEOS) -> None:
    """A generic profile without nominal power is the user's to complete, not a server error."""
    config_eos.merge_settings_from_dict(
        {"devices": {"inverters": {"inv1": {"inverter_profile": "generic-hybrid"}}}}
    )
    response = TestClient(app).get("/v1/config/devices/inverters/inv1/max_power_w")
    assert response.status_code == 400
    assert "nominal_power_w" in response.json()["detail"]


@pytest.mark.parametrize("kind", ["direct", "air", "water"])
def test_a_saved_heat_distribution_can_be_read(kind: str, file: Path) -> None:
    """Without its kind, EOS would refuse the file and start with the default configuration."""
    bounds = {"min_temperature_c": 5.0, "max_temperature_c": 60.0}
    kinds: dict[str, dict[str, Any]] = {
        "direct": {},
        "air": {
            "air_capacity_j_per_k": 100000.0,
            "air_temperature_bounds": bounds,
            "fan_levels": [{"level_id": "low", "conductance_w_per_k": 100.0}],
            "default_fan_level_id": "low",
        },
        "water": {
            "emitter_type": "radiator",
            "water_capacity_j_per_k": 100000.0,
            "emitter_capacity_j_per_k": 100000.0,
            "water_to_emitter_conductance_w_per_k": 100.0,
            "emitter_to_room_conductance_w_per_k": 100.0,
            "water_temperature_bounds": bounds,
            "emitter_temperature_bounds": bounds,
        },
    }
    config = get_config(init=True)
    zone = {"zone_id": "living", "distribution": {"kind": kind, **kinds[kind]}}
    config.merge_settings_from_dict({"thermal": {"zones": {"living": zone}}})
    before = config.get_nested_value("thermal/zones/living/distribution")
    config.to_config_file()
    config.reset_settings()
    assert config.get_nested_value("thermal/zones/living/distribution") == before
