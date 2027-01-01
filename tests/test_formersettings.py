"""Tests for settings of EOS 0.4.0rc3 and of PR #1531, see `formersettings`.

The test files were written by these versions, with invented values.
"""

import json
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.config import configmigrate
from akkudoktoreos.config.config import ConfigEOS, SettingsEOSDefaults
from akkudoktoreos.config.configmigrate import migrate_config_data, migrate_config_file
from akkudoktoreos.core.coreabc import get_config, get_ems
from akkudoktoreos.core.version import __version__
from akkudoktoreos.optimization.request.request import PlanningRequest
from akkudoktoreos.server.eos import app

TESTDATA = Path(__file__).absolute().parent / "testdata"
RC3_FILE = TESTDATA / "eos_config_0_4_0rc3.json"
IMPORT_LIMIT_FILE = TESTDATA / "eos_config_import_limit.json"


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_text(content: bytes) -> dict[str, Any]:
    return json.loads(content)


class TestMigration:
    """The migration keeps all settings of the devices."""

    @pytest.mark.parametrize("path", [RC3_FILE, IMPORT_LIMIT_FILE])
    def test_devices_take_effect_as_before(
        self, path: Path, tmp_path: Path, config_eos: Any
    ) -> None:
        config_file = tmp_path / "EOS.config.json"
        config_file.write_bytes(path.read_bytes())
        backup_file = tmp_path / "EOS.config.backup"

        assert migrate_config_file(config_file, backup_file)

        assert backup_file.read_bytes() == path.read_bytes()
        devices = SettingsEOSDefaults(**load(config_file)).devices
        assert devices.batteries and devices.electric_vehicles and devices.inverters
        battery = devices.batteries["battery1"]
        assert (battery.min_soc_percentage, battery.max_soc_percentage) == (15, 85)
        operating = battery.resolve_operating_parameters()
        assert operating.capacity_wh == 10000
        assert (operating.max_charge_power_w, operating.max_discharge_power_w) == (9000, 9000)
        assert (operating.charging_efficiency, operating.discharging_efficiency) == (0.95, 0.94)
        vehicle = devices.electric_vehicles["ev1"].resolve_operating_parameters()
        assert (vehicle.capacity_wh, vehicle.max_charge_power_w) == (60000, 11000)
        assert vehicle.charging_efficiency == 0.88  # the former default
        inverter = devices.inverters["inverter1"].resolve_operating_parameters()
        assert inverter.max_power_w == 10000
        assert devices.inverters["inverter1"].inverter_profile == "legacy-flat"
        assert inverter.standby_power_w == 0
        assert inverter.max_ac_charge_power_w == 0  # locked by the efficiency of 0
        assert inverter.ac_charge_limits_total_charge
        assert inverter.dc_to_ac_efficiency_curve == ((0.1, 0.9), (1.0, 0.97))
        adjustment = devices.inverters["inverter1"].profile_adjustment
        assert adjustment.max_ac_charge_power_w == 4000
        assert adjustment.dc_to_ac_efficiency == 0.96
        second = devices.inverters["inverter2"].resolve_operating_parameters()
        assert second.max_ac_charge_power_w == 0  # locked by the power limit
        assert (second.ac_to_dc_efficiency, second.dc_to_ac_efficiency) == (1.0, 1.0)

    def test_values_apply_without_an_inverter_profile(self, config_eos: Any) -> None:
        from akkudoktoreos.devices.settings.inverterresolution import (
            InverterOperatingPoint,
            resolve_inverter_parameters_without_profile,
        )

        devices = migrate_config_data(load(RC3_FILE)).devices
        assert devices.inverters
        inverter, _ = resolve_inverter_parameters_without_profile(
            devices.inverters["inverter1"], InverterOperatingPoint()
        )
        assert inverter.max_ac_charge_power_w == 0
        assert inverter.ac_charge_limits_total_charge
        assert inverter.dc_to_ac_efficiency_curve == ((0.1, 0.9), (1.0, 0.97))

    def test_upgrade_from_rc4_keeps_the_default_profile_and_binary_discharge(
        self, config_eos: ConfigEOS
    ) -> None:
        config_eos.set_nested_value(
            "devices/batteries",
            {
                "storage": {
                    "device_id": "storage",
                    "adapter_supports_discharge_limit": True,
                    "discharge_rates": [],
                }
            },
        )
        saved = json.loads(config_eos.to_config_json())
        saved["general"]["version"] = "0.4.0rc4"
        assert saved["devices"]["batteries"]["storage"]["discharge_rates"] == []
        migrated = configmigrate.migrate_file_data(saved)
        battery = migrated["devices"]["batteries"]["storage"]
        assert "battery_profile" not in battery
        assert "profile_adjustment" not in battery
        assert battery["discharge_rates"] == []

    def test_home_assistant_planning_paths(self) -> None:
        aliases = {
            "optimization/genetic/horizon_hours": "input_number.plan_hours",
            "optimization/genetic0/penalties/ev_soc_miss": "input_number.old_penalty",
            "optimization/penalties/ev_soc_miss": "input_number.current_penalty",
        }
        saved = {"adapter": {"homeassistant": {"config_entity_ids": aliases}}}
        mapped = configmigrate.migrate_file_data(saved)["adapter"]["homeassistant"][
            "config_entity_ids"
        ]
        assert mapped == {
            "optimization/horizon_hours": "input_number.plan_hours",
            "optimization/penalties/ev_soc_miss": "input_number.current_penalty",
        }

    def test_former_defaults_need_proof(self, config_eos: Any) -> None:
        """A file of this version also leaves out defaults. They are not the former ones."""
        profiles = {}
        for version in ("0.4.0rc3", "0.5.0"):
            data = {"general": {"version": version}, "devices": {"batteries": {"bat1": {}}}}
            batteries = migrate_config_data(data).devices.batteries
            assert batteries
            profiles[version] = batteries["bat1"].battery_profile
        assert profiles == {"0.4.0rc3": "legacy-flat", "0.5.0": "generic-lfp"}

    @pytest.mark.parametrize("general", ["invalid", ["invalid"]])
    def test_device_migration_without_a_usable_general_section(
        self, general: str | list[str], config_eos: ConfigEOS
    ) -> None:
        """Recover device defaults when the old general settings have the wrong shape."""
        data: dict[str, Any] = {"general": general, "devices": {"batteries": {"storage": {}}}}
        devices = SettingsEOSDefaults(**configmigrate.migrate_file_data(data)).devices
        assert devices.batteries
        storage = devices.batteries["storage"]
        assert storage.effective_nominal_capacity_wh == 8000
        assert storage.effective_max_charge_power_w == 5000.0

    @pytest.mark.parametrize("version", ["0.2.0", "0.3.0"])
    def test_stable_device_lists_keep_omitted_defaults(
        self, version: str, tmp_path: Path, config_eos: ConfigEOS
    ) -> None:
        saved = {
            "general": {"version": version},
            "devices": {
                "batteries": [{"device_id": "storage"}],
                "electric_vehicles": [{"device_id": "vehicle", "min_soc_percentage": 20}],
            },
        }
        source = tmp_path / "EOS.config.json"
        source.write_text(json.dumps(saved), encoding="utf-8")
        assert migrate_config_file(source, tmp_path / "original.json")
        devices = SettingsEOSDefaults(**load(source)).devices
        assert devices.batteries and devices.electric_vehicles
        for storage, minimum in (
            (devices.batteries["storage"], 0),
            (devices.electric_vehicles["vehicle"], 20),
        ):
            assert storage.battery_profile == "legacy-flat"
            assert storage.effective_nominal_capacity_wh == 8000
            assert storage.effective_max_charge_power_w == 5000
            assert storage.effective_max_discharge_power_w == 5000
            assert (
                storage.effective_charging_efficiency
                == storage.effective_discharging_efficiency
                == 0.88
            )
            assert (storage.effective_min_soc_percentage, storage.effective_max_soc_percentage) == (
                minimum,
                100,
            )
            assert storage.min_charge_power_w == 50
            assert storage.charge_rates == [i / 10 for i in range(11)]
            assert storage.levelized_cost_of_storage_amt_kwh == 0

    def test_unversioned_battery_with_required_capacity(self, config_eos: ConfigEOS) -> None:
        # EOS 0.1.0 required the device ID and capacity, so its battery can be identified
        # by the flat fields even without general.version.
        saved = {
            "devices": {
                "batteries": [
                    {"device_id": "storage", "capacity_wh": 7200, "initial_soc_percentage": 45}
                ]
            }
        }
        batteries = migrate_config_data(saved).devices.batteries
        assert batteries
        storage = batteries["storage"]
        assert storage.battery_profile == "legacy-flat"
        assert storage.effective_nominal_capacity_wh == 7200
        assert storage.effective_charging_efficiency == 0.88
        assert storage.effective_discharging_efficiency == 0.88

    @pytest.mark.parametrize(
        "limits, present, expected",
        [
            ([12000], None, 12000),
            ([12000, 9000], None, 9000),
            ([12000], 8000, 8000),
            ([12000], 20000, 12000),
            ([None, 9000], None, 9000),
            ([None], 8000, 8000),
        ],
    )
    def test_lowest_import_limit(
        self, limits: list[Any], present: Any, expected: int, config_eos: Any
    ) -> None:
        inverters = {
            f"inverter{n}": {"max_power_w": 8000, "max_grid_import_power_w": limit}
            for n, limit in enumerate(limits)
        }
        data: dict[str, Any] = {"devices": {"inverters": inverters}}
        if present is not None:
            data["devices"]["grid_connection"] = {"import_limit_w": present}
        assert migrate_config_data(data).devices.grid_connection.import_limit_w == expected

    def test_import_limit_of_file(self, config_eos: Any) -> None:
        devices = migrate_config_data(load(IMPORT_LIMIT_FILE)).devices
        assert devices.grid_connection.import_limit_w == 9000

    @pytest.mark.parametrize(
        "group, device, field, value",
        [
            ("inverters", "inverter1", "max_ac_charge_power_w", "invalid"),
            ("inverters", "inverter1", "max_grid_import_power_w", 0),
            ("batteries", "battery1", "min_soc_percentage", 95),
            ("batteries", "battery1", "capacity_wh", None),
        ],
    )
    def test_all_or_nothing(
        self, group: str, device: str, field: str, value: Any, tmp_path: Path, config_eos: Any
    ) -> None:
        """A value that can not be migrated does not drop other values: nothing is migrated."""
        data = load(RC3_FILE)
        data["devices"][group][device][field] = value
        config_file = tmp_path / "EOS.config.json"
        config_file.write_text(json.dumps(data), encoding="utf-8")
        content = config_file.read_bytes()

        assert not migrate_config_file(config_file, tmp_path / "backup")

        assert config_file.read_bytes() == content
        assert not (tmp_path / "backup").exists()

    def test_genetic_without_algorithm(self, config_eos: Any) -> None:
        """0.4.0rc3 leaves out the default algorithm GENETIC."""
        data = {"optimization": {"genetic0": {"horizon_hours": 20}}}
        optimization = migrate_config_data(data).optimization
        assert (optimization.terminal_value_mode, optimization.tail_horizon_hours) == ("AUTO", 48)
        assert optimization.horizon_hours == 24
        data["optimization"]["algorithm"] = "GENETIC0"  # type: ignore[assignment]
        optimization = migrate_config_data(data).optimization
        assert (optimization.terminal_value_mode, optimization.tail_horizon_hours) == ("AUTO", 48)
        assert optimization.horizon_hours == 24  # not the one of GENETIC0


class TestFailedMigration:
    """EOS keeps a file it can not migrate. It does not plan with the defaults."""

    @pytest.fixture(autouse=True)
    def autosave(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Forget the last automatic save and the state of another test.
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        monkeypatch.setattr(ConfigEOS, "_planning_block", None, raising=False)

    @pytest.mark.asyncio
    async def test_no_plan_until_the_file_is_corrected(self, uncreated_config: Path) -> None:
        data = load(RC3_FILE)
        data["devices"]["inverters"]["inverter1"]["max_grid_import_power_w"] = 0
        content = json.dumps(data).encode()
        uncreated_config.write_bytes(content)
        config = get_config(init=True)
        client = TestClient(app)

        for path, body in (
            ("/v1/config/devices/batteries", {"battery1": {"min_soc_percentage": 5}}),
            ("/v1/config", {"prediction": {"hours": 36}}),
        ):
            assert client.put(path, json=body).status_code == 200
        with pytest.raises(ValueError):
            config.set_nested_value("prediction/hours", -1)
        with pytest.raises(ValueError):
            config.merge_settings_from_dict({"prediction": {"hours": -1}})
        config.autosave()
        response = client.put("/v1/config/file")
        assert response.status_code == 409
        assert "could not be migrated" in response.json()["detail"]
        assert uncreated_config.read_bytes() == content
        assert list(uncreated_config.parent.glob("EOS.config.*")) == [uncreated_config]
        with pytest.raises(ValueError, match="could not be migrated"):
            await PlanningRequest().resolve()
        assert client.post("/v1/optimize", json={}).status_code == 503
        assert client.post("/v1/energy-management/run", json={}).status_code == 422
        assert get_ems().plan() is None

        uncreated_config.write_text("{", encoding="utf-8")
        config.reset_settings()
        assert client.put("/v1/config/file").status_code == 409

        uncreated_config.write_bytes(RC3_FILE.read_bytes())
        config.reset_settings()
        assert ConfigEOS.planning_block() is None
        assert config.devices.inverters and "inverter2" in config.devices.inverters

    def test_rejected_settings_do_not_end_the_block(self, uncreated_config: Path) -> None:
        """The settings stay the ones without the file, although it is correct now."""
        data = load(RC3_FILE)
        data["devices"]["batteries"]["battery1"]["min_soc_percentage"] = 95
        uncreated_config.write_text(json.dumps(data), encoding="utf-8")
        config = get_config(init=True)
        uncreated_config.write_bytes(RC3_FILE.read_bytes())
        with pytest.raises(ValueError):
            config.merge_settings_from_dict({"prediction": {"hours": -1}})
        assert not config.devices.batteries
        assert TestClient(app).put("/v1/config/file").status_code == 409

    def test_migrated_settings_are_used_if_they_can_not_be_written(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        content = RC3_FILE.read_bytes()
        uncreated_config.write_bytes(content)

        def fail(*args: Any) -> None:
            raise PermissionError("read-only folder")

        monkeypatch.setattr(configmigrate, "_replace_config_file", fail)
        config = get_config(init=True)

        assert config.devices.inverters
        assert config.devices.inverters["inverter2"].effective_max_ac_charge_power_w == 0
        assert ConfigEOS.planning_block() is None
        config.autosave()
        assert uncreated_config.read_bytes() == content

        config.set_nested_value("general/latitude", 12.5)
        config.reset_settings()
        assert config.general.latitude != 12.5
        assert config.devices.inverters
        assert ConfigEOS.planning_block() is None

    @pytest.mark.parametrize(
        "good_start, section, value, error",
        [
            (True, "optimization", {"horizon_hours": -5}, "optimization.horizon_hours: Input"),
            (False, "optimization", {"horizon_hours": -5}, "optimization.horizon_hours: Input"),
            (
                True,
                "devices",
                {"batteries": {"b": {"min_soc_percentage": 90, "max_soc_percentage": 10}}},
                "devices.batteries.b: Value error, min_soc_percentage must be <= max_soc_percentage",
            ),
            (
                True,
                "devices",
                {"inverters": {"i": {"max_grid_import_power_w": "x"}}},
                "'max_grid_import_power_w' must be a number.",
            ),
        ],
    )
    def test_reset_keeps_the_settings(
        self, uncreated_config: Path, good_start: bool, section: str, value: Any, error: str
    ) -> None:
        """The answer names the setting. Planning stays possible, or blocked, as before."""
        former = json.dumps({"general": {"version": "0.4.0", "latitude": 48.1}, section: value})
        if good_start:
            settings = {"general": {"version": __version__, "latitude": 50.0}}
            uncreated_config.write_text(json.dumps(settings), encoding="utf-8")
        else:
            uncreated_config.write_text(former, encoding="utf-8")
        config = get_config(init=True)
        config.set_nested_value("general/longitude", 11.5)
        latitude = config.general.latitude
        uncreated_config.write_text(former, encoding="utf-8")

        response = TestClient(app).post("/v1/config/reset")

        assert response.status_code == 400
        assert error in response.json()["detail"]
        assert (config.general.latitude, config.general.longitude) == (latitude, 11.5)
        assert (ConfigEOS.planning_block() is None) == good_start
        config.autosave()
        assert uncreated_config.read_text(encoding="utf-8") == former

    def test_settings_stay_in_use_after_a_refused_reset(self, uncreated_config: Path) -> None:
        """They are still the ones of the file: a later error must not replace them either."""
        general = {"version": __version__, "latitude": 50.0}
        uncreated_config.write_text(json.dumps({"general": general}), encoding="utf-8")
        config = get_config(init=True)
        former = {"general": {"version": "0.4.0"}, "optimization": {"horizon_hours": -5}}
        uncreated_config.write_text(json.dumps(former), encoding="utf-8")
        with pytest.raises(ValueError, match="optimization.horizon_hours"):
            config.reset_settings()

        invalid = {"general": general, "prediction": {"hours": -5}}
        uncreated_config.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(ValueError, match="prediction.hours"):
            config.merge_settings_from_dict({"general": {"longitude": 11.5}})

        assert config.general.latitude == 50.0
        assert ConfigEOS.planning_block() is None


DEVICES: dict[str, Any] = load(RC3_FILE)["devices"]


def limits(config: ConfigEOS) -> Any:
    """Return the power limits of inverter1, the charge power of battery1 and the import limit."""
    assert config.devices.inverters and config.devices.batteries
    inverter = config.devices.inverters["inverter1"].resolve_operating_parameters()
    battery = config.devices.batteries["battery1"].resolve_operating_parameters()
    return (
        inverter.max_power_w,
        inverter.max_ac_charge_power_w,
        battery.max_charge_power_w,
        battery.max_discharge_power_w,
        config.devices.grid_connection.import_limit_w,
    )


GRID = {"import_limit_w": 8000, "export_limit_w": 4000, "import_limit_penalty_eur_per_kwh": 20}


def connection(config: ConfigEOS) -> Any:
    """Return the import limit, the export limit and the penalty of the grid connection."""
    grid = config.devices.grid_connection
    return grid.import_limit_w, grid.export_limit_w, grid.import_limit_penalty_eur_per_kwh


class TestClients:
    """Former names of a client take effect, or the request fails and changes nothing."""

    @pytest.fixture
    def config(self, config_eos: ConfigEOS) -> ConfigEOS:
        for group in ("batteries", "inverters"):
            config_eos.set_nested_value(f"devices/{group}", DEVICES[group])
        return config_eos

    @pytest.fixture
    def client(self, config: ConfigEOS) -> TestClient:
        return TestClient(app)

    def test_groups(self, config: ConfigEOS) -> None:
        assert limits(config) == (10000, 0, 9000, 9000, None)
        assert config.devices.batteries
        assert config.devices.batteries["battery1"].battery_profile == "legacy-flat"

    def test_section(self, config: ConfigEOS) -> None:
        """A former client does not know the grid connection. Its limit is kept."""
        config.set_nested_value("devices/grid_connection/import_limit_w", 8000)
        config.set_nested_value("devices", DEVICES)
        assert limits(config) == (10000, 0, 9000, 9000, 8000)

    @pytest.mark.parametrize("rest", [True, False])
    @pytest.mark.parametrize(
        "sent, expected",
        [
            # The client does not send the grid connection: only the import limit changes.
            ({}, (6000, 4000, 20)),
            ({"grid_connection": None}, (6000, 4000, 20)),
            # It sends the grid connection: that replaces the current one, the lower limit applies.
            ({"grid_connection": {"import_limit_w": 7000}}, (6000, None, 10)),
            ({"grid_connection": {"import_limit_w": 5000}}, (5000, None, 10)),
            ({"grid_connection": {"export_limit_w": 3000}}, (6000, 3000, 10)),
        ],
    )
    @pytest.mark.parametrize("new_format", [False, True])
    def test_section_with_import_limit(
        self,
        new_format: bool,
        sent: dict[str, Any],
        expected: Any,
        rest: bool,
        client: TestClient,
        config: ConfigEOS,
    ) -> None:
        """The import limit of the client never removes another limit of the connection."""
        config.set_nested_value("devices/grid_connection", GRID)
        inverter: dict[str, Any] = {"max_power_w": 10000}
        if new_format:
            inverter = {"profile_adjustment": {"nominal_power_w": 10000}}
        devices = {"inverters": {"inverter1": {**inverter, "max_grid_import_power_w": 6000}}}
        if rest:
            answer = client.put("/v1/config/devices", json={**devices, **sent})
            assert answer.status_code == 200, answer.text
        else:
            config.set_nested_value("devices", {**devices, **sent})
        assert connection(config) == expected

    def test_section_without_former_fields(self, client: TestClient, config: ConfigEOS) -> None:
        """Replacing all devices with the new fields still replaces the grid connection."""
        config.set_nested_value("devices/grid_connection", GRID)
        devices = {"inverters": {"inverter1": {"profile_adjustment": {"nominal_power_w": 10000}}}}
        assert client.put("/v1/config/devices", json=devices).status_code == 200
        assert connection(config) == (None, None, 10)

    @pytest.mark.parametrize("section", [True, False])
    @pytest.mark.parametrize("rest", [True, False])
    def test_only_the_import_limit_keeps_own_limits(
        self, rest: bool, section: bool, client: TestClient, config: ConfigEOS
    ) -> None:
        """A former inverter with only the import limit can not remove a limit of its own."""
        config.set_nested_value("devices/grid_connection", GRID)
        path = "devices/inverters/inverter1"
        config.set_nested_value(f"{path}/profile_adjustment/max_power_w", 1000)
        before = config.devices.model_dump(exclude_computed_fields=True)
        inverters = {"inverter1": {"max_grid_import_power_w": 6000}}
        target, value = (
            ("devices", {"inverters": inverters}) if section else ("devices/inverters", inverters)
        )
        if rest:
            assert client.put(f"/v1/config/{target}", json=value).status_code == 400
        else:
            with pytest.raises(ValueError, match="need the new fields"):
                config.set_nested_value(target, value)
        assert config.devices.model_dump(exclude_computed_fields=True) == before
        # Merging and setting the single value change only the import limit.
        merged = {"devices": {"inverters": inverters}}
        assert client.put("/v1/config", json=merged).status_code == 200
        answer = client.put(f"/v1/config/{path}/max_grid_import_power_w", json=5000)
        assert answer.status_code == 200
        assert connection(config) == (5000, 4000, 20)
        assert config.devices.inverters
        assert config.devices.inverters["inverter1"].profile_adjustment.max_power_w == 1000

    @pytest.mark.parametrize(
        "path, value, expected",
        [
            ("inverters/inverter1/max_power_w", 6000, (6000, 0, 9000, 9000, None)),
            # The locks are independent: the efficiency of 0 still locks.
            ("inverters/inverter1/max_ac_charge_power_w", 3000, (10000, 0, 9000, 9000, None)),
            ("inverters/inverter1/max_ac_charge_power_w", None, (10000, 0, 9000, 9000, None)),
            ("inverters/inverter1/ac_to_dc_efficiency", 0.9, (10000, 4000, 9000, 9000, None)),
            # The charge power also limits discharging.
            ("batteries/battery1/max_charge_power_w", 3000, (10000, 0, 3000, 3000, None)),
            (
                "inverters/inverter1/max_grid_import_power_w",
                12000,
                (10000, 0, 9000, 9000, 12000),
            ),
        ],
    )
    def test_single_value(
        self, path: str, value: Any, expected: Any, client: TestClient, config: ConfigEOS
    ) -> None:
        assert client.put(f"/v1/config/devices/{path}", json=value).status_code == 200
        assert limits(config) == expected

    def test_new_vehicle_value_by_value(self, client: TestClient, config: ConfigEOS) -> None:
        """A vehicle that names no profile has no limits of its own."""
        path = "/v1/config/devices/electric_vehicles/car"
        assert client.put(f"{path}/capacity_wh", json=60000).status_code == 200
        assert client.put(f"{path}/max_charge_power_w", json=11000).status_code == 200
        assert client.get(f"{path}/max_charge_power_w").json() == 11000

    @pytest.mark.parametrize("profile, status", [("generic-ev", 200), ("generic-lfp", 400)])
    def test_own_profile_of_a_vehicle(
        self, profile: str, status: int, client: TestClient, config: ConfigEOS
    ) -> None:
        """The default profile of a vehicle is generic-ev, that of a home battery generic-lfp."""
        path = "/v1/config/devices/electric_vehicles"
        assert client.put(path, json={"car": {"battery_profile": profile}}).status_code == 200
        assert client.put(f"{path}/car/max_charge_power_w", json=7000).status_code == status
        assert client.get(f"{path}/car/battery_profile").json() == profile

    def test_lock(self, client: TestClient, config: ConfigEOS) -> None:
        unlocked = {"inverter1": {"max_power_w": 10000, "max_ac_charge_power_w": 4000}}
        for path, value in (
            ("devices/inverters", {"inverter1": {"max_power_w": 10000, "ac_to_dc_efficiency": 0}}),
            ("devices/inverters/inverter1/max_ac_charge_power_w", 0),
            ("devices/inverters/inverter1/ac_to_dc_efficiency", 0),
            ("", {"devices": {"inverters": {"inverter1": {"max_ac_charge_power_w": 0}}}}),
        ):
            config.set_nested_value("devices/inverters", unlocked)
            assert limits(config)[1] == 4000
            url = f"/v1/config/{path}".rstrip("/")
            assert client.put(url, json=value).status_code == 200
            assert config.devices.inverters
            adjustment = config.devices.inverters["inverter1"].profile_adjustment
            assert 0 in (adjustment.max_ac_charge_power_w, adjustment.ac_to_dc_efficiency)

    def test_import_of_former_configuration(self, config_eos: ConfigEOS) -> None:
        """EOSdash imports a configuration by merging it."""
        response = TestClient(app).put("/v1/config", json=load(RC3_FILE))
        assert response.status_code == 200
        assert limits(config_eos) == (10000, 0, 9000, 9000, None)
        assert config_eos.optimization.horizon_hours == 36

    def test_merge_keeps_other_values(self, client: TestClient, config_eos: ConfigEOS) -> None:
        config_eos.merge_settings_from_dict(
            {"devices": {"inverters": {"inverter1": {"profile_adjustment": {
                "nominal_power_w": 9000, "max_ac_charge_power_w": 0}}}}}
        )
        merged = {"devices": {"inverters": {"inverter1": {"max_power_w": 6000}}}}
        assert client.put("/v1/config", json=merged).status_code == 200
        assert config_eos.devices.inverters
        adjustment = config_eos.devices.inverters["inverter1"].profile_adjustment
        assert (adjustment.nominal_power_w, adjustment.max_ac_charge_power_w) == (6000, 0)

    @pytest.mark.parametrize(
        "path, value",
        [
            ("batteries/battery1/capacity_wh", None),
            ("batteries/battery1/max_charge_power_w", None),
            ("inverters/inverter1/ac_to_dc_efficiency", None),
            ("inverters/inverter1/max_ac_charge_power_w", -1),
            ("inverters/inverter1/max_grid_import_power_w", 0),
            ("inverters/inverter1/max_grid_import_power_w", 9000),  # would raise the limit
            ("inverters/inverter1/max_grid_import_power_w", None),
            (
                "inverters",
                {"inverter1": {"max_power_w": 10000, "max_grid_import_power_w": 9000}},
            ),
            (
                "inverters",
                {
                    "inverter1": {
                        "max_ac_charge_power_w": 0,
                        "profile_adjustment": {"max_ac_charge_power_w": 4000},
                    }
                },
            ),
        ],
    )
    def test_rejected(
        self, path: str, value: Any, client: TestClient, config: ConfigEOS
    ) -> None:
        config.set_nested_value("devices/grid_connection/import_limit_w", 8000)
        before = config.devices.model_dump(exclude_computed_fields=True)
        assert client.put(f"/v1/config/devices/{path}", json=value).status_code == 400
        assert config.devices.model_dump(exclude_computed_fields=True) == before

    @pytest.mark.parametrize(
        "setting", [{"max_discharge_power_w": 800}, {"battery_profile": "own"}]
    )
    def test_own_limits_are_kept(
        self, setting: dict[str, Any], client: TestClient, config: ConfigEOS
    ) -> None:
        for field, value in setting.items():
            name = field if field == "battery_profile" else f"profile_adjustment/{field}"
            config.set_nested_value(f"devices/batteries/battery1/{name}", value)
        battery = {"battery1": DEVICES["batteries"]["battery1"]}
        assert client.put("/v1/config/devices/batteries", json=battery).status_code == 400
        merged = {"devices": {"batteries": {"battery1": {"max_charge_power_w": 5000}}}}
        assert client.put("/v1/config", json=merged).status_code == 400

    @pytest.mark.parametrize(
        "content, content_type",
        [(b"", "application/json"), (b"text", "text/plain"), (b"\xff", "text/plain")],
    )
    def test_no_json(
        self, content: bytes, content_type: str, client: TestClient, config: ConfigEOS
    ) -> None:
        """A body without JSON is a client error and changes nothing."""
        before = config.model_dump_json()
        headers = {"Content-Type": content_type}
        assert client.put("/v1/config", content=content, headers=headers).status_code == 422
        assert config.model_dump_json() == before

    @pytest.mark.parametrize("rest", [True, False])
    def test_all_settings_of_0_4_0rc3(self, rest: bool, config_eos: ConfigEOS) -> None:
        """New devices get the same settings as from the file, also with defaults only."""
        data = load(RC3_FILE)
        assert data["general"]["version"].startswith("0.4.0rc")
        assert data["devices"]["batteries"]["battery2"] == {"device_id": "battery2"}
        data["devices"]["inverters"]["inverter3"] = {"device_id": "inverter3"}
        sent = {"general": data["general"], "devices": data["devices"]}
        migrated = migrate_config_data(load_text(json.dumps(data).encode())).devices
        if rest:
            assert TestClient(app).put("/v1/config", json=sent).status_code == 200
        else:
            config_eos.merge_settings_from_dict(sent)
        for group in ("batteries", "electric_vehicles", "inverters"):
            devices, expected = getattr(config_eos.devices, group), getattr(migrated, group)
            assert devices.keys() == expected.keys()
            for key, device in devices.items():
                name = "inverter_profile" if group == "inverters" else "battery_profile"
                assert getattr(device, name) == getattr(expected[key], name), key
                adjustment = device.profile_adjustment.model_dump()
                assert adjustment == expected[key].profile_adjustment.model_dump(), key

    @pytest.mark.parametrize("version", [None, __version__])
    def test_new_device_of_the_current_version(
        self, version: Optional[str], config_eos: ConfigEOS
    ) -> None:
        general = {"general": {"version": version}} if version else {}
        sent = {**general, "devices": {"batteries": {"new": {"device_id": "new"}}}}
        assert TestClient(app).put("/v1/config", json=sent).status_code == 200
        assert config_eos.devices.batteries
        assert config_eos.devices.batteries["new"].battery_profile == "generic-lfp"

    def test_a_current_device_is_not_reset(self, config_eos: ConfigEOS) -> None:
        """Merging a device without values keeps its values, as before."""
        devices = {group: DEVICES[group] for group in ("batteries", "inverters")}
        config_eos.merge_settings_from_dict({"devices": devices})
        adjustment = {"profile_adjustment": {"max_discharge_power_w": 800}}
        config_eos.merge_settings_from_dict({"devices": {"batteries": {"battery1": adjustment}}})
        before = config_eos.devices.model_dump(exclude_computed_fields=True)
        devices = {
            "batteries": {"battery1": {"device_id": "battery1"}},
            "inverters": {"inverter1": {"device_id": "inverter1"}},
        }
        sent = {"general": {"version": "0.4.0rc3"}, "devices": devices}
        assert TestClient(app).put("/v1/config", json=sent).status_code == 200
        assert config_eos.devices.model_dump(exclude_computed_fields=True) == before

    def test_read_former_device_fields(self, client: TestClient, config: ConfigEOS) -> None:
        path = "/v1/config/devices/batteries/storage"
        assert (
            client.put(
                "/v1/config/devices/batteries",
                json={"storage": {"device_id": "storage", "capacity_wh": 12000}},
            ).status_code
            == 200
        )
        assert client.get(f"{path}/capacity_wh").json() == 12000
        assert client.put(f"{path}/max_charge_power_w", json=3600).status_code == 200
        assert client.get(f"{path}/max_charge_power_w").json() == 3600
        assert client.get("/v1/config/devices/batteries/missing/capacity_wh").status_code == 404

    def test_genetic_planning(self, client: TestClient, config: ConfigEOS) -> None:
        path = "/v1/config/optimization/genetic"
        assert client.put(f"{path}/horizon_hours", json=30).status_code == 200
        assert client.put(f"{path}/penalties/ev_soc_miss", json=7.5).status_code == 200
        assert client.get(f"{path}/horizon_hours").json() == 30
        assert client.get(f"{path}/penalties/ev_soc_miss").json() == 7.5
        older = "/v1/config/optimization/genetic0/penalties/ev_soc_miss"
        assert client.put(older, json=8.0).status_code == 200
        assert client.put(older, json=-8.0).status_code == 400
        assert client.get(older).json() == 8.0
        assert client.get("/v1/config/optimization/algorithms").json() == ["OHMRAKEL42"]
        assert config.optimization.horizon_hours == 30
        assert config.optimization.penalties["ev_soc_miss"] == 8.0
        assert client.get(path).json()["horizon_hours"] == 30
        assert client.get("/v1/config/optimization/genetic0").json()["penalties"]["ev_soc_miss"] == 8
        assert client.put(path, json={"horizon_hours": 18}).status_code == 200
        assert config.optimization.horizon_hours == 18
        assert config.optimization.penalties["ev_soc_miss"] == 8
        assert client.put(f"{path}/unknown", json=400).status_code == 400


class TestEnvironment:
    """Former names of environment variables take precedence over the file."""

    @pytest.fixture
    def file(self, uncreated_config: Path) -> Path:
        configmigrate.migrate_config_file(uncreated_config, uncreated_config)
        data = configmigrate.migrate_file_data(load(RC3_FILE))
        adjustment = data["devices"]["inverters"]["inverter1"]["profile_adjustment"]
        adjustment["ac_to_dc_efficiency"] = 1.0
        data["devices"]["grid_connection"] = {"import_limit_w": 9000}
        uncreated_config.write_text(json.dumps(data), encoding="utf-8")
        return uncreated_config

    @pytest.mark.parametrize(
        "variable, value, expected",
        [
            ("MAX_AC_CHARGE_POWER_W", "0", (10000, 0, 9000, 9000, 9000)),
            ("AC_TO_DC_EFFICIENCY", "0", (10000, 0, 9000, 9000, 9000)),
            ("MAX_POWER_W", "6000", (6000, 4000, 9000, 9000, 9000)),
            ("MAX_GRID_IMPORT_POWER_W", "8000", (10000, 4000, 9000, 9000, 8000)),
            ("MAX_GRID_IMPORT_POWER_W", "20000", (10000, 4000, 9000, 9000, 9000)),
        ],
    )
    def test_value(
        self, variable: str, value: str, expected: Any, file: Path, monkeypatch: Any
    ) -> None:
        monkeypatch.setenv(f"EOS_DEVICES__INVERTERS__INVERTER1__{variable}", value)
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__HORIZON_HOURS", "30")
        config = get_config(init=True)
        assert limits(config) == expected
        assert config.optimization.horizon_hours == 30

    @pytest.mark.parametrize(
        "variables, dotenv, expected",
        [
            # The environment names GENETIC0, so the section of GENETIC does not count.
            ({"ALGORITHM": "GENETIC0", "GENETIC0__PENALTIES": "20"}, "GENETIC", 20),
            ({"GENETIC0__PENALTIES": "20"}, "GENETIC", 30),
            # The algorithm of a lower source counts if no higher source names one.
            ({"GENETIC__PENALTIES": "20"}, "GENETIC0", 30),
            # It is the source with the highest priority that counts, not any source.
            ({"ALGORITHM": "GENETIC", "GENETIC__PENALTIES": "20"}, "GENETIC0", 20),
            ({"PENALTIES": "20"}, "GENETIC0", 20),
        ],
    )
    def test_algorithm_of_all_sources(
        self,
        variables: dict[str, str],
        dotenv: str,
        expected: int,
        file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The algorithm of all sources selects the former section, also above the file."""
        data = load(file)
        data["optimization"] = {**data.get("optimization", {}), "penalties": {"ev_soc_miss": 12}}
        file.write_text(json.dumps(data), encoding="utf-8")
        prefix = "EOS_OPTIMIZATION__"
        lines = [f'{prefix}{dotenv}__PENALTIES={{"ev_soc_miss": 30}}']
        if dotenv == "GENETIC0":
            lines.append(f"{prefix}ALGORITHM=GENETIC0")
        (tmp_path / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
        monkeypatch.setitem(ConfigEOS.model_config, "env_file", tmp_path / ".env")
        for name, value in variables.items():
            if name.endswith("PENALTIES"):
                value = json.dumps({"ev_soc_miss": int(value)})
            monkeypatch.setenv(f"{prefix}{name}", value)
        config = get_config(init=True)
        assert config.optimization.penalties["ev_soc_miss"] == expected
        # The value is not from the file, so the file keeps its own one.
        config.to_config_file()
        assert load(file)["optimization"]["penalties"]["ev_soc_miss"] == 12

    @pytest.mark.parametrize("algorithm", ["GENETIC", "GENETIC0", None])
    @pytest.mark.parametrize("canonical", [True, False])
    def test_runtime_settings_take_precedence(
        self,
        canonical: bool,
        algorithm: Optional[str],
        file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Also with the former fields, which merge_settings_from_dict() accepts."""
        section = (algorithm or "GENETIC").lower()
        if algorithm:
            monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", algorithm)
        name = f"EOS_OPTIMIZATION__{section.upper()}__PENALTIES"
        monkeypatch.setenv(name, '{"ev_soc_miss": 20}')
        config = get_config(init=True)
        assert config.optimization.penalties["ev_soc_miss"] == 20
        value: dict[str, Any] = {"penalties": {"ev_soc_miss": 30}}
        config.merge_settings_from_dict({"optimization": value if canonical else {section: value}})
        assert config.optimization.penalties["ev_soc_miss"] == 30

    def test_horizon_of_genetic0_is_no_planning_horizon(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", "GENETIC0")
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC0__HORIZON_HOURS", "48")
        in_file = load(file)["optimization"]["horizon_hours"]
        assert in_file == 36
        assert get_config(init=True).optimization.horizon_hours == in_file
        monkeypatch.setenv("EOS_OPTIMIZATION__HORIZON_HOURS", "20")
        get_config().reset_settings()
        assert get_config().optimization.horizon_hours == 20

    def test_curve(self, file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        variable = "EOS_DEVICES__INVERTERS__INVERTER1__DC_TO_AC_EFFICIENCY_CURVE"
        monkeypatch.setenv(variable, "[[0.2, 0.8], [1.0, 0.9]]")
        inverters = get_config(init=True).devices.inverters
        assert inverters
        adjustment = inverters["inverter1"].profile_adjustment
        assert adjustment.dc_to_ac_efficiency_curve == [(0.2, 0.8), (1.0, 0.9)]

    @pytest.mark.parametrize("limit", ["6000", "20000"])
    def test_import_limit_is_not_saved(
        self, limit: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_DEVICES__INVERTERS__INVERTER1__MAX_GRID_IMPORT_POWER_W", limit)
        config = get_config(init=True)
        config.set_nested_value("prediction/hours", 36)
        config.to_config_file()
        assert load(file)["devices"]["grid_connection"]["import_limit_w"] == 9000

    def test_import_limit_set_at_runtime_is_saved(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        variable = "EOS_DEVICES__INVERTERS__INVERTER1__MAX_GRID_IMPORT_POWER_W"
        monkeypatch.setenv(variable, "6000")
        config = get_config(init=True)
        config.merge_settings_from_dict(
            {"devices": {"inverters": {"inverter1": {"max_grid_import_power_w": 3000}}}}
        )
        assert limits(config)[-1] == 3000
        config.to_config_file()
        assert load(file)["devices"]["grid_connection"]["import_limit_w"] == 3000

    def test_only_the_effective_import_limit_is_checked(
        self, file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        variable = "EOS_DEVICES__INVERTERS__INVERTER1__MAX_GRID_IMPORT_POWER_W"
        (tmp_path / ".env").write_text(f"{variable}=0\n", encoding="utf-8")
        monkeypatch.setitem(ConfigEOS.model_config, "env_file", tmp_path / ".env")
        monkeypatch.setenv(variable, "8000")
        assert limits(get_config(init=True))[-1] == 8000
        assert ConfigEOS._source_settings["dotenv"]["devices"]["inverters"]

    def test_ambiguous_value(self, file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("EOS_DEVICES__INVERTERS__INVERTER1__MAX_GRID_IMPORT_POWER_W", "0")
        with pytest.raises(ValueError, match="above 0"):
            get_config(init=True)


class TestRefusedUpdate:
    """After a refused update, the previous settings are in use and are saved as before."""

    HOST = "EOS_ADAPTER__NODERED__HOST"

    @pytest.fixture
    def file(self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        text = json.dumps({"general": {"version": __version__}})
        uncreated_config.write_text(text, encoding="utf-8")
        return uncreated_config

    @staticmethod
    def refuse(config: ConfigEOS, update: str, monkeypatch: pytest.MonkeyPatch) -> None:
        with monkeypatch.context() as patch:
            if update == "merge":
                with pytest.raises(ValueError):
                    config.merge_settings_from_dict({"prediction": {"hours": -1}})
                return
            patch.setenv("EOS_PREDICTION__HOURS", "-1")
            if update == "revert":
                path = config.general.config_file_path
                assert path is not None
                backup = {"general": {"version": __version__}, "server": {"port": 8555}}
                path.with_suffix(".backup1").write_text(json.dumps(backup), encoding="utf-8")
            with pytest.raises(ValueError):
                {
                    "reset": config.reset_settings,
                    "revert": lambda: config.revert_settings("backup1"),
                    "update": config.update,
                }[update]()

    @pytest.mark.parametrize("update", ["merge", "reset", "revert", "update"])
    @pytest.mark.parametrize("now", [None, "192.0.2.11"])
    @pytest.mark.parametrize("autosave", [True, False])
    def test_a_value_of_the_environment_is_not_saved(
        self,
        autosave: bool,
        now: Optional[str],
        update: str,
        file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Also if the variable was removed or changed in between."""
        monkeypatch.setenv(self.HOST, "192.0.2.12")
        config = get_config(init=True)
        assert config.adapter.nodered.host == "192.0.2.12"
        if now is None:
            monkeypatch.delenv(self.HOST)
        else:
            monkeypatch.setenv(self.HOST, now)
        self.refuse(config, update, monkeypatch)
        assert config.adapter.nodered.host == "192.0.2.12"
        if autosave:
            config.set_nested_value("prediction/hours", 36)
            config.autosave()
            assert load(file)["prediction"]["hours"] == 36
        else:
            config.to_config_file()
        assert "10.0.0" not in file.read_text(encoding="utf-8")

    @pytest.mark.parametrize("update", ["merge", "reset", "revert", "update"])
    @pytest.mark.parametrize("value", ["192.0.2.13", "192.0.2.12"])
    def test_a_value_set_on_purpose_is_saved(
        self, value: str, update: str, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Also if the environment has the same value."""
        monkeypatch.setenv(self.HOST, "192.0.2.12")
        config = get_config(init=True)
        config.merge_settings_from_dict({"adapter": {"nodered": {"host": value}}})
        self.refuse(config, update, monkeypatch)
        config.to_config_file()
        assert load(file)["adapter"]["nodered"]["host"] == value

    def test_the_file_keeps_its_own_value(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        data = {**load(file), "adapter": {"nodered": {"host": "192.0.2.14"}}}
        file.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setenv(self.HOST, "192.0.2.12")
        config = get_config(init=True)
        monkeypatch.delenv(self.HOST)
        self.refuse(config, "merge", monkeypatch)
        config.to_config_file()
        assert load(file)["adapter"]["nodered"]["host"] == "192.0.2.14"
        config.reset_settings()
        assert config.adapter.nodered.host == "192.0.2.14"

    def test_a_corrected_file_is_not_replaced_by_the_defaults(
        self, file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If the reload is refused, the defaults of the unreadable file are still in use."""
        content = file.read_bytes()
        file.write_text("{", encoding="utf-8")
        config = get_config(init=True)
        data = {**load_text(content), "adapter": {"nodered": {"host": "192.0.2.14"}}}
        file.write_text(json.dumps(data), encoding="utf-8")
        self.refuse(config, "reset", monkeypatch)
        config.autosave()
        assert load(file) == data


def test_disabled_grid_export_is_saved(uncreated_config: Path) -> None:
    """An empty list of grid export rates is a setting, also after a migration."""
    uncreated_config.write_bytes(RC3_FILE.read_bytes())
    config = get_config(init=True)
    config.set_nested_value("devices/batteries/battery1/grid_export_rates", [])
    config.to_config_file()
    for version in (None, "0.4.0"):
        if version:
            data = load(uncreated_config)
            data["general"]["version"] = version
            uncreated_config.write_text(json.dumps(data), encoding="utf-8")
        config.reset_settings()
        assert config.devices.batteries
        assert config.devices.batteries["battery1"].grid_export_rates == []
        assert config.devices.batteries["battery2"].grid_export_rates != []


@pytest.mark.parametrize(
    "lock, locked",
    [({}, False), ({"max_ac_charge_power_w": 0}, True), ({"ac_to_dc_efficiency": 0}, True)],
)
def test_former_lock_in_the_plan(
    lock: dict[str, Any], locked: bool, config_eos: ConfigEOS
) -> None:
    """A migrated lock keeps the battery from being charged from the grid."""
    data = load(RC3_FILE)
    del data["devices"]["batteries"]["battery2"], data["devices"]["inverters"]["inverter2"]
    del data["devices"]["electric_vehicles"]
    inverter = {"device_id": "inverter1", "battery_id": "battery1", "max_power_w": 10000}
    data["devices"]["inverters"]["inverter1"] = {**inverter, **lock}
    config_eos.set_nested_value("devices", configmigrate.migrate_file_data(data)["devices"])
    config_eos.set_nested_value("optimization/horizon_hours", 12)
    config_eos.set_nested_value("optimization/tail_horizon_hours", 0)
    count = 96
    # Whatever the current hour is, cheap hours are followed by expensive ones.
    prices = ([0.00005] * 4 + [0.0009] * 4) * (count // 8)
    body = {
        "soc": {"battery1": 20},
        "forecasts": {
            "pv_forecast_wh": [0.0] * count,
            "total_load": [1000.0] * count,
            "electricity_price_per_wh": prices,
            "feed_in_tariff_per_wh": [0.0] * count,
        },
    }
    response = TestClient(app).post("/v1/optimize", json=body)
    assert response.status_code == 200, response.text
    assert (max(response.json()["ac_charge"]) == 0) is locked
