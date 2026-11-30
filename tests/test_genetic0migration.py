"""A whole configuration file of 0.4.0rc3 that uses GENETIC0 or direct marketing.

The revenues were measured with 0.4.0rc3 and GENETIC (400 generations, 300 individuals).
"""

import json
from pathlib import Path
from typing import Any, Optional

import pendulum
import pytest
from fastapi.testclient import TestClient
from loguru import logger
from test_formersettings import RC3_FILE, load
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_requestfixtures import (
    fake_measurement_fixture,  # noqa: F401  (registers the fixture)
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS, SettingsEOSDefaults
from akkudoktoreos.config.configmigrate import (
    migrate_config_data,
    migrate_config_file,
    migrate_file_data,
)
from akkudoktoreos.core import coreabc
from akkudoktoreos.core.version import __version__
from akkudoktoreos.server.eos import app
from akkudoktoreos.utils.datetimeutil import to_datetime

ZONE = "Europe/Berlin"


def former(optimization: dict[str, Any], **sections: Any) -> dict[str, Any]:
    data = load(RC3_FILE)
    data["optimization"] = optimization
    return {**data, **sections}


def simple_devices(**battery: Any) -> dict[str, Any]:
    """Return a battery that the grid can not charge, as 0.4.0rc3 saved it."""
    return {
        "batteries": {
            "battery1": {
                "device_id": "battery1",
                "capacity_wh": 10000,
                "max_charge_power_w": 5000,
                "min_soc_percentage": 5,
                **battery,
            }
        },
        "inverters": {
            "inverter1": {
                "device_id": "inverter1",
                "battery_id": "battery1",
                "max_power_w": 10000,
                "max_ac_charge_power_w": 0,
            }
        },
    }


@pytest.fixture
def clock(ems_world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """Set the time of a run. The fixture ems_world keeps its plan out of other tests."""

    def set_clock(hour: int) -> None:
        now = pendulum.datetime(2026, 6, 10, hour, tz=ZONE)
        monkeypatch.setattr(pendulum, "now", lambda tz=None: now.in_timezone(tz or ZONE))

    return set_clock


def optimize(
    soc: int, load_wh: float, prices: list[float], pv: Any = None, tariffs: Any = None
) -> dict[str, Any]:
    count = len(prices)
    forecasts = {
        "pv_forecast_wh": pv or [0.0] * count,
        "total_load": [load_wh] * count,
        "electricity_price_per_wh": prices,
        "feed_in_tariff_per_wh": tariffs or [0.00007] * count,
    }
    body = {"soc": {"battery1": soc}, "forecasts": forecasts}
    answer = TestClient(app).post("/v1/optimize", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


class TestGenetic0:
    GENETIC0 = {
        "algorithm": "GENETIC0",
        "genetic0": {"horizon_hours": 48, "individuals": 300, "penalties": {"ev_soc_miss": 9}},
        "genetic": {"horizon_hours": 36, "measurement_max_age_seconds": 600},
    }

    def test_whole_file(self, tmp_path: Path, config_eos: ConfigEOS) -> None:
        """Migrated once, with one understandable message. A restart changes nothing."""
        file, backup = tmp_path / "EOS.config.json", tmp_path / "backup"
        file.write_text(json.dumps(former(self.GENETIC0)), encoding="utf-8")
        messages: list[str] = []
        handler = logger.add(messages.append, level="WARNING", format="{message}")
        try:
            assert migrate_config_file(file, backup)
            saved = file.read_bytes()
            assert migrate_config_file(file, backup)
        finally:
            logger.remove(handler)
        assert file.read_bytes() == saved
        assert sum("genetic0.horizon_hours" in message for message in messages) == 1
        settings = SettingsEOSDefaults(**load(file))
        optimization = settings.optimization
        assert optimization.interval_sec == 3600
        assert (optimization.horizon_hours, optimization.tail_horizon_hours) == (24, 48)
        assert optimization.terminal_value_mode == "AUTO"
        assert optimization.measurement_max_age_seconds == 86400
        assert optimization.penalties["ev_soc_miss"] == 9
        devices = settings.devices
        assert devices.inverters and devices.batteries
        assert devices.inverters["inverter2"].effective_max_ac_charge_power_w == 0
        assert devices.batteries["battery1"].min_soc_percentage == 15

    @pytest.mark.parametrize(
        "new",
        [
            {"horizon_hours": 30},
            {"tail_horizon_hours": 0},
            {"terminal_value_mode": "FIXED", "terminal_value_euro_per_kwh": 0.2},
            {"measurement_max_age_seconds": 120},
        ],
    )
    def test_new_fields_take_precedence(self, new: dict[str, Any], config_eos: ConfigEOS) -> None:
        optimization = migrate_config_data(former({**self.GENETIC0, **new})).optimization
        assert {name: getattr(optimization, name) for name in new} == new

    @pytest.mark.parametrize("algorithm", ["GENETIC", None])
    def test_genetic_is_not_changed(
        self, algorithm: Optional[str], config_eos: ConfigEOS
    ) -> None:
        data: dict[str, Any] = {"genetic": {"horizon_hours": 36}, "genetic0": {"horizon_hours": 48}}
        if algorithm:
            data["algorithm"] = algorithm
        optimization = migrate_config_data(former(data)).optimization
        assert optimization.horizon_hours == 36
        assert optimization.measurement_max_age_seconds == 300

    @pytest.mark.parametrize("hour", [10, 23])
    @pytest.mark.parametrize("cost", [0.0, 0.1])
    @pytest.mark.parametrize("earlier", [None, 10])
    def test_the_battery_is_kept_for_the_expensive_hours(
        self, earlier: Optional[int], cost: float, hour: int, config_eos: ConfigEOS, clock: Any
    ) -> None:
        """25 ct, and 60 ct from 10:00 of the next day. The plan was empty after 24 h before.

        From 10:00 on, using the energy or keeping it is worth the same. An earlier plan decides
        (warm start), so only the hours before are checked.
        """
        devices = simple_devices(levelized_cost_of_storage_amt_kwh=cost)
        migrated = migrate_file_data(former(self.GENETIC0, devices=devices))
        config_eos.merge_settings_from_dict(
            {
                "general": {"latitude": 50.0, "longitude": 10.0},
                "prediction": {"hours": 48},
                **{section: migrated[section] for section in ("optimization", "devices")},
            }
        )
        prices = [0.00025] * 34 + [0.0006] * 14
        if earlier is not None:
            clock(earlier)
            optimize(80, 400.0, prices)
        clock(hour)
        soc = optimize(80, 400.0, prices)["battery_soc_per_hour"]
        assert len(soc) == 24
        assert soc[: 34 - hour + 1] == pytest.approx([80.0] * min(24, 34 - hour + 1))

    @pytest.mark.parametrize("hours", [24, 36, 48])
    @pytest.mark.parametrize("hour", [0, 10, 23])
    def test_short_forecasts_still_give_a_plan(
        self, hour: int, hours: int, config_eos: ConfigEOS, clock: Any
    ) -> None:
        clock(hour)
        migrated = migrate_file_data(former(self.GENETIC0, devices=simple_devices()))
        config_eos.merge_settings_from_dict(
            {
                "general": {"latitude": 50.0, "longitude": 10.0},
                "prediction": {"hours": hours},
                **{section: migrated[section] for section in ("optimization", "devices")},
            }
        )
        optimize(80, 400.0, [0.0003] * (hour + hours))

    @pytest.mark.parametrize(
        "algorithm, reports, expected",
        [
            ("GENETIC0", [(10, 0.63)], 63.0),
            ("GENETIC0", [(23 * 60, 0.63)], 63.0),
            ("GENETIC0", [(25 * 60, 0.63)], None),
            # The newest one counts, and a record without SoC does not hide it. Both were not
            # so in 0.4.0rc3, but are in c563043a.
            ("GENETIC0", [(45, 0.63), (5, 0.2)], 20.0),
            ("GENETIC0", [(40, 0.63), (5, None)], 63.0),
            ("GENETIC", [(10, 0.63)], None),
            ("GENETIC", [(4, 0.63)], 63.0),
        ],
    )
    @pytest.mark.asyncio
    async def test_age_of_the_soc(
        self,
        algorithm: str,
        reports: list[tuple[int, Optional[float]]],
        expected: Optional[float],
        config_eos: ConfigEOS,
        fake_measurement: Any,  # noqa: F811
    ) -> None:
        data = former({"algorithm": algorithm}, devices=simple_devices())
        migrated = migrate_config_data(data)
        age = migrated.optimization.measurement_max_age_seconds
        devices = migrated.devices.model_dump(exclude_unset=True, exclude_computed_fields=True)
        start = "2026-09-16T10:00:00+02:00"
        now = to_datetime(start, in_timezone=ZONE)
        fake_measurement.histories["battery1-soc-factor"] = [
            (now.subtract(minutes=minutes), value) for minutes, value in reports
        ]
        optimization = {"measurement_max_age_seconds": age, "tail_horizon_hours": 0}
        task = await resolve_task(
            config_eos, devices, {}, start=start, extra={"optimization": optimization}
        )
        assert task.problem.batteries[0].initial_soc_pct == pytest.approx(expected or 0.0)
        missing = [warning.code for warning in task.warnings]
        assert missing == ([] if expected else ["battery_soc_missing"])


class TestDirectMarketing:
    """With direct marketing, 0.4.0rc3 could sell PV first and charge later."""

    OPTIMIZATION = {
        "algorithm": "GENETIC",
        "genetic": {
            "interval_sec": 3600,
            "horizon_hours": 24,
            "tail_horizon_hours": 0,
            "terminal_value_mode": "FIXED",
            "terminal_value_euro_per_kwh": 0.0,
        },
    }

    def data(self, enabled: Optional[bool], **battery: Any) -> dict[str, Any]:
        devices = simple_devices(
            charging_efficiency=0.95,
            discharging_efficiency=0.95,
            charge_rates=[0, 0.5, 1.0],
            **battery,
        )
        tariff = {} if enabled is None else {"direct_marketing_enabled": enabled}
        return former(self.OPTIMIZATION, devices=devices, feedintariff=tariff)

    @pytest.mark.parametrize(
        "enabled, battery, expected",
        [
            (True, {}, True),
            (False, {}, False),
            (None, {}, False),
            (True, {"pv_charge_switchable": False}, False),
            (False, {"pv_charge_switchable": True}, True),
        ],
    )
    @pytest.mark.parametrize("way", ["file", "rest", "group"])
    def test_switch(
        self,
        way: str,
        enabled: Optional[bool],
        battery: dict[str, Any],
        expected: bool,
        config_eos: ConfigEOS,
    ) -> None:
        """An explicit value stays. It is the same for a file and for a former client."""
        data = self.data(enabled, **battery)
        devices: Any = None
        if way == "file":
            devices = migrate_config_data(data).devices
        else:
            client = TestClient(app)
            if way == "rest":
                sent = {key: data[key] for key in ("general", "devices", "feedintariff")}
                assert client.put("/v1/config", json=sent).status_code == 200
            else:
                config_eos.merge_settings_from_dict({"feedintariff": data["feedintariff"]})
                group = data["devices"]["batteries"]
                assert client.put("/v1/config/devices/batteries", json=group).status_code == 200
            devices = config_eos.devices
        assert devices.batteries["battery1"].pv_charge_switchable is expected

    @pytest.mark.parametrize("soc, balance", [(5, -3.1063), (40, -3.8213)])
    def test_revenue(
        self, soc: int, balance: float, config_eos: ConfigEOS, clock: Any
    ) -> None:
        clock(6)
        migrated = migrate_file_data(self.data(True))
        config_eos.merge_settings_from_dict(
            {
                "general": {"latitude": 50.0, "longitude": 10.0},
                "prediction": {"hours": 24},
                **{
                    section: migrated[section]
                    for section in ("optimization", "devices", "feedintariff")
                },
            }
        )
        hours = range(30)
        pv = [5000.0 if 7 <= hour % 24 < 17 else 0.0 for hour in hours]
        tariffs = [
            0.0002 if 6 <= hour % 24 < 10 else 0.00002 if 10 <= hour % 24 < 17 else 0.00005
            for hour in hours
        ]
        result = optimize(soc, 500.0, [0.0003] * 30, pv, tariffs)
        # Not worse than 0.4.0rc3, apart from rounding
        assert result["Gesamtbilanz_Euro"] <= balance + 0.0005


class TestUnsavedGenetic0:
    """The SoC age is not saved if only the environment selects GENETIC0.

    A value of the user is kept, also if it is the default of 300 s.
    """

    NAME = "measurement_max_age_seconds"

    def start(self, file: Path, monkeypatch: pytest.MonkeyPatch, **init: Any) -> ConfigEOS:
        """Return the configuration after a restart of EOS."""
        instances: dict[type, object] = ConfigEOS._instances
        monkeypatch.setattr(coreabc, "_config_eos", None)
        monkeypatch.delitem(instances, ConfigEOS, raising=False)
        monkeypatch.setattr(ConfigEOS, "_runtime_settings", {})
        if init:
            return ConfigEOS(**init)
        return coreabc.get_config(init=True)

    def write(self, file: Path, optimization: dict[str, Any], version: str = __version__) -> None:
        data = {"general": {"version": version}, "optimization": optimization}
        file.write_text(json.dumps(data), encoding="utf-8")

    @pytest.mark.parametrize(
        "in_file, single, merged, variable, saved, with_variable, without",
        [
            ({"horizon_hours": 6}, None, None, None, None, 86400, 300),
            ({NAME: 300}, None, None, None, 300, 300, 300),
            ({NAME: 120}, None, None, None, 120, 120, 120),
            ({NAME: 86400}, None, None, None, 86400, 86400, 86400),
            ({}, 300, None, None, 300, 300, 300),
            ({}, None, 300, None, 300, 300, 300),
            ({}, None, 86400, None, 86400, 86400, 86400),
            ({NAME: 120}, 300, None, None, 300, 300, 300),
            ({}, None, None, "300", None, 300, 300),
            ({NAME: 120}, None, None, "300", 120, 300, 120),
            ({"algorithm": "GENETIC"}, None, None, None, None, 86400, 300),
            # Here, the file selects GENETIC0
            ({"algorithm": "GENETIC0"}, None, None, None, 86400, 86400, 86400),
        ],
    )
    def test_save_and_restart(
        self,
        in_file: dict[str, Any],
        single: Optional[int],
        merged: Optional[int],
        variable: Optional[str],
        saved: Optional[int],
        with_variable: int,
        without: int,
        uncreated_config: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.write(uncreated_config, in_file)
        monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", "GENETIC0")
        if variable:
            monkeypatch.setenv("EOS_OPTIMIZATION__MEASUREMENT_MAX_AGE_SECONDS", variable)
        config = self.start(uncreated_config, monkeypatch)
        if single:
            config.set_nested_value(f"optimization/{self.NAME}", single)
        if merged:
            config.merge_settings_from_dict({"optimization": {self.NAME: merged}})
        for _ in range(2):
            config.to_config_file()
            stored = load(uncreated_config).get("optimization", {})
            assert stored.get(self.NAME) == saved
            assert stored.get("horizon_hours") == in_file.get("horizon_hours")
            config = self.start(uncreated_config, monkeypatch)
            assert config.optimization.measurement_max_age_seconds == with_variable
        monkeypatch.delenv("EOS_OPTIMIZATION__ALGORITHM")
        monkeypatch.delenv("EOS_OPTIMIZATION__MEASUREMENT_MAX_AGE_SECONDS", raising=False)
        config = self.start(uncreated_config, monkeypatch)
        assert config.optimization.measurement_max_age_seconds == without

    @pytest.mark.parametrize("age", [120, 300, 86400])
    def test_a_value_of_the_initialization_is_saved(
        self, age: int, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write(uncreated_config, {})
        monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", "GENETIC0")
        config = self.start(uncreated_config, monkeypatch, optimization={self.NAME: age})
        assert config.optimization.measurement_max_age_seconds == age
        stored = json.loads(config.to_config_json())["optimization"]
        assert stored == {self.NAME: age}
        uncreated_config.write_text(config.to_config_json(), encoding="utf-8")
        config = self.start(uncreated_config, monkeypatch)
        assert config.optimization.measurement_max_age_seconds == age

    @pytest.mark.parametrize("variable", [None, "GENETIC0"])
    def test_a_former_file_is_migrated(
        self,
        variable: Optional[str],
        uncreated_config: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.write(uncreated_config, {"algorithm": "GENETIC0"}, "0.4.0rc3")
        if variable:
            monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", variable)
        self.start(uncreated_config, monkeypatch).to_config_file()
        monkeypatch.delenv("EOS_OPTIMIZATION__ALGORITHM", raising=False)
        config = self.start(uncreated_config, monkeypatch)
        assert config.optimization.measurement_max_age_seconds == 86400

    def test_the_environment_can_deselect_it(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write(uncreated_config, {"horizon_hours": 6})
        monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", "GENETIC")
        config = self.start(uncreated_config, monkeypatch)
        config.to_config_file()
        assert load(uncreated_config)["optimization"] == {"horizon_hours": 6}
