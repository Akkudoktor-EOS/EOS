"""Grid load index: from stored measurements to the diagnosis, the load range and the planning."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from akkudoktoreos.core.coreabc import get_measurement
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.gridload import gridload as module
from akkudoktoreos.gridload.archive import QUARTER_S, GridLoadArchive
from akkudoktoreos.gridload.gridload import GridLoad
from akkudoktoreos.gridload.gridloadsettings import (
    GridLoadCommonSettings,
    MeasuredConnectionSettings,
)
from akkudoktoreos.measurement.measurement import MeasurementDataRecord
from akkudoktoreos.optimization.kernel.problem import PlanningProblem
from akkudoktoreos.optimization.objective import (
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.request.grid import Forecasts, build_time_grid
from akkudoktoreos.optimization.request.request import _grid_surcharge
from akkudoktoreos.optimization.request.task import GridSurcharge, PlanningTask
from akkudoktoreos.optimization.search.settings import SearchSettings, SearchSpace
from akkudoktoreos.server.rest.error import register_problem_handlers
from akkudoktoreos.server.rest.gridloadrest import router
from akkudoktoreos.utils.datetimeutil import to_datetime

NOW = to_datetime("2026-03-10T12:00:00Z").timestamp()
VOLT_PER_KW = 0.1
RATED_KVA = 100.0


def settings(**changes: object) -> dict:
    """Return settings with one house, a transformer of 100 kVA and its measurement."""
    return {
        "enabled": True,
        "connections": {"home": {"voltage_keys": ["u"], "import_power_keys": ["p"]}},
        "transformer": {
            "rated_power_kva": RATED_KVA,
            "households": 20,
            "pv_kwp": 80.0,
            "load_power_keys": ["t"],
        },
        **changes,
    }


@pytest_asyncio.fixture
async def grid_load(config_eos, monkeypatch: pytest.MonkeyPatch):
    """Return the service with its own clock and sun, and no measurements."""
    config_eos.general.latitude, config_eos.general.longitude = 50.0, 10.0
    config_eos.gridload = GridLoadCommonSettings.model_validate(settings())
    measurement = get_measurement()
    await measurement.delete_by_datetime(None, None)
    GridLoad.reset_instance()
    service = GridLoad()

    async def sun(first: int, count: int) -> np.ndarray:
        hours = (first + np.arange(count)) / 4.0 % 24.0
        return np.clip(np.sin((hours - 6.0) / 12.0 * np.pi), 0.0, None)

    monkeypatch.setattr(service, "_sun", sun)
    monkeypatch.setattr(module, "to_datetime", clock)
    yield service
    await measurement.delete_by_datetime(None, None)
    GridLoad.reset_instance()


def clock(value: Any = None, **kwargs: Any) -> Any:
    """Return the fixed time if none is given."""
    return to_datetime(NOW if value is None else value, **kwargs)


async def store(start_s: float, values: dict[str, np.ndarray], step_s: float = 60.0) -> None:
    """Store readings of several measurements with the same times."""
    measurement = get_measurement()
    for row in range(len(next(iter(values.values())))):
        record = MeasurementDataRecord(date_time=to_datetime(start_s + row * step_s))
        for key, readings in values.items():
            record.configured_data[key] = float(readings[row])
        await measurement.insert_by_datetime(record)


def one_day_of_minutes() -> dict[str, np.ndarray]:
    """Return a house that switches 4 kW every 10 minutes, and one tap change at 00:05 UTC."""
    minute = np.arange(1440)
    power = 300.0 + 4000.0 * (minute // 10 % 2)
    source = np.where(minute < 725, 236.0, 233.0)
    return {"u": source - VOLT_PER_KW * power / 1000.0, "p": power}


def test_a_silent_house_does_not_count_for_the_mean_voltage() -> None:
    nan = np.nan

    found = module._mean_of([np.array([1.0, nan, nan]), np.array([3.0, 3.0, nan])])

    np.testing.assert_array_equal(found, [2.0, 3.0, nan])


def test_the_usual_distance_of_readings() -> None:
    """A source that only sends changes waits before some of them, a slow one before all."""
    often = np.arange(40) * 30.0
    fast = (often, np.arange(40.0))
    idle = (np.arange(40) * 240.0, np.zeros(40))
    seldom = (np.arange(40) * 300.0, np.arange(40.0))
    waits = np.tile([30.0, 30.0, 200.0, 200.0, 200.0], 8)
    changes = (np.cumsum(waits), np.arange(40.0))
    # Eleven changes 10 s after another reading, and 240 s without one otherwise.
    times = np.cumsum(np.tile([240.0, 240.0, 240.0, 10.0], 11))
    rare = (times, np.repeat(np.arange(11.0), 4)[1:].tolist() + [11.0])

    assert module._usual_distance([fast, idle]) == 30.0
    assert module._usual_distance([(rare[0], np.array(rare[1]))]) == 10.0
    assert module._usual_distance([fast, changes], 0.25) == 30.0 < module.SLOW_SAMPLE_S
    assert module._usual_distance([fast, seldom], 0.25) == 300.0
    assert module._usual_distance([idle]) == module.MAX_SAMPLE_S
    # A run sees some hours only, so a meter that is read every hour has few readings.
    hourly = (np.arange(7) * 3600.0, np.arange(7.0))
    assert module._usual_distance([fast, hourly], 0.25) == 3600.0


class TestConnection:
    """Quarter-hour values, load steps and verdict of one connection."""

    @pytest.mark.parametrize(
        ("reference", "volt"), [("phase_neutral", 236.0), ("phase_phase", 408.0)]
    )
    def test_a_failed_reading_does_not_count(self, reference: str, volt: float) -> None:
        """The voltage comes faster than the power: 0 V among others would look like 195 V."""
        connection = MeasuredConnectionSettings.model_validate(
            {"voltage_keys": ["u"], "import_power_keys": ["p"], "voltage_reference": reference}
        )
        volts = np.full(360, volt)
        volts[100] = 0.0
        minutes = np.arange(60) * 60.0
        readings = {"u": (np.arange(360) * 10.0, volts), "p": (minutes, np.arange(60.0))}

        found = module.evaluate_connection(
            connection, readings, 0, 4, 300.0, np.zeros(8, dtype=bool), np.zeros((0, 3))
        )

        np.testing.assert_allclose(found[0], volt / (1.0 if volt < 300.0 else np.sqrt(3.0)))

    def test_a_failed_meter_makes_no_load_step(self) -> None:
        """All registers are 0 for a minute: the voltage must not hold while the power drops."""
        connection = MeasuredConnectionSettings.model_validate(
            {"voltage_keys": ["u"], "import_power_keys": ["p"]}
        )
        times, count = np.arange(720) * 10.0, np.arange(720)
        power, volts = 3000.0 + count % 7, 233.7 + count % 3 * 0.01
        power[402:408] = volts[402:408] = 0.0
        readings = {"u": (times, volts), "p": (times, power)}

        found = module.evaluate_connection(
            connection, readings, 2, 4, 300.0, np.ones(8, dtype=bool), np.zeros((0, 3))
        )

        assert len(found[2]) == 0
        np.testing.assert_allclose(found[0], 233.71, atol=0.01)

    def test_a_slow_connection_stays_slow_with_empty_rows_ahead(self) -> None:
        """A clock that was ahead for a moment leaves rows without a voltage."""
        archive = GridLoadArchive("keys")
        archive.add(0, {"voltage/home": np.full(96, 230.0), "slow/home": np.ones(96)}, {})
        archive.add(3000, {"sun": np.full(96, 0.1)}, {})

        assert module.diagnose(archive, "home").state == "too_slow"


class TestSettings:
    """Settings that make no sense are refused."""

    @pytest.mark.parametrize(
        "connections",
        [
            {"home": {"voltage_keys": ["a", "b"]}},
            {"home": {"voltage_keys": ["a"], "import_power_keys": ["a"]}},
            {"x": {"voltage_keys": ["a"]}, "y": {"import_power_keys": ["a"]}},
        ],
    )
    def test_keys_need_one_meaning(self, connections: dict) -> None:
        with pytest.raises(ValueError):
            GridLoadCommonSettings.model_validate({"connections": connections})

    @pytest.mark.parametrize(
        "transformer",
        [
            {"load_power_keys": ["t"], "feedback_power_keys": ["t"]},
            {"load_power_keys": ["t", "t"]},
            {"copper_loss_pct": 5.0, "impedance_voltage_pct": 4.0},
        ],
        ids=["both directions", "twice", "losses above the voltage"],
    )
    def test_a_transformer_that_can_not_be(self, transformer: dict) -> None:
        with pytest.raises(ValueError):
            GridLoadCommonSettings.model_validate({"transformer": transformer})

    def test_the_index_is_off_by_default(self) -> None:
        default = GridLoadCommonSettings()

        assert (default.enabled, default.planning.enabled) == (False, False)


class TestUpdate:
    """The periodic evaluation of the measurements."""

    @pytest.mark.asyncio
    async def test_switched_off_it_reads_nothing(self, grid_load: GridLoad, config_eos) -> None:
        config_eos.gridload.enabled = False
        grid_load._catch_up = AsyncMock()  # type: ignore[method-assign]

        await grid_load.update()

        grid_load._catch_up.assert_not_called()
        assert grid_load.status()["transformer"] is None

    @pytest.mark.asyncio
    async def test_missing_settings_are_named(self, grid_load: GridLoad, config_eos) -> None:
        config_eos.gridload = GridLoadCommonSettings.model_validate(
            settings(connections={"home": {"voltage_keys": ["u"]}})
        )

        await grid_load.update()

        assert grid_load.status()["missing_settings"] == [
            "gridload.connections.home.import_power_keys"
        ]

    def test_a_channel_of_another_quantity_is_named(self, grid_load: GridLoad, config_eos) -> None:
        config_eos.merge_settings_from_dict(
            {
                "measurement": {
                    "channels": {
                        "u": {
                            "quantity": "power",
                            "unit": "W",
                            "integration_method": "hold",
                            "max_gap_seconds": 60,
                        }
                    }
                }
            }
        )
        config_eos.gridload = GridLoadCommonSettings.model_validate(settings())

        assert grid_load.missing_settings() == ["measurement.channels.u.quantity = voltage"]

    def test_feedback_alone_is_no_load(self, grid_load: GridLoad, config_eos) -> None:
        config_eos.gridload.transformer.feedback_power_keys = ["f"]
        config_eos.gridload.transformer.load_power_keys = []

        assert grid_load.missing_settings() == ["gridload.transformer.load_power_keys"]

    @pytest.mark.asyncio
    async def test_a_day_of_readings_gives_the_diagnosis(self, grid_load: GridLoad) -> None:
        """Impedance and tap change come out as they were put in."""
        await store(NOW - 86400.0, one_day_of_minutes())

        await grid_load.update()

        home = grid_load.status()["connections"]["home"]
        assert home["volt_per_kw"] == pytest.approx(VOLT_PER_KW, abs=0.002)
        assert home["tap_change_size_v"] == pytest.approx(3.0, abs=0.1)
        assert home["last_tap_change_at"].startswith("2026-03-10T00:05")

    @pytest.mark.asyncio
    async def test_without_load_steps_there_are_no_tap_changes(self, grid_load: GridLoad) -> None:
        """The own share can not be removed then, so the own load would count as tap changes."""
        day = one_day_of_minutes()
        await store(NOW - 86400.0, {"u": day["u"], "p": np.full(1440, 300.0)})

        await grid_load.update()

        home = grid_load.status()["connections"]["home"]
        assert (home["state"], home["tap_changes_per_day"]) == ("collecting", None)

    @pytest.mark.asyncio
    async def test_a_second_run_changes_nothing(self, grid_load: GridLoad) -> None:
        """Evaluating the last quarter hours again must not count events twice."""
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.update()
        first = grid_load.status()["connections"]

        await grid_load.update()

        assert grid_load.status()["connections"] == first

    @pytest.mark.asyncio
    async def test_without_a_transformer_measurement_the_range_is_assumed(
        self, grid_load: GridLoad
    ) -> None:
        """An assumed range never claims an overload."""
        await store(NOW - 86400.0, one_day_of_minutes())

        await grid_load.update()

        transformer = grid_load.status()["transformer"]
        assert transformer["basis"] == "assumed"
        assert transformer["load_min_pct"] < -50.0 and transformer["load_max_pct"] > 80.0
        assert transformer["assessment"] == "unknown"
        assert grid_load.forecast() == []

    @pytest.mark.asyncio
    async def test_a_result_needs_no_writable_folder(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await store(NOW - 86400.0, one_day_of_minutes())
        monkeypatch.setattr(GridLoadArchive, "save", Mock(side_effect=OSError("disk full")))

        await grid_load.update()

        assert grid_load.status()["connections"]["home"]["volt_per_kw"] is not None

    def set_clock(self, monkeypatch: pytest.MonkeyPatch, now_s: float) -> None:
        monkeypatch.setattr(
            module, "to_datetime", lambda v=None, **k: clock(now_s if v is None else v, **k)
        )

    @pytest.mark.parametrize("days", [-20 * 365, -0.5, 30, 800])
    @pytest.mark.asyncio
    async def test_a_wrong_clock_deletes_nothing(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch, days: float
    ) -> None:
        """A computer without a clock battery has another time until it gets the right one.

        With the right time the evaluation goes on at once.
        """
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.update()
        archive = grid_load._archive
        assert archive is not None
        expected = {name: archive.column(name).copy() for name in archive.columns}
        if days < 0:
            archive.done_until = None  # the user has just asked for a rebuild
        steps = archive.events["steps/home"].tolist()
        if days < 0:
            unknown = AsyncMock(side_effect=lambda first, count: np.full(count, np.nan))
            monkeypatch.setattr(grid_load, "_sun", unknown)

        self.set_clock(monkeypatch, NOW + days * 86400.0)
        await grid_load.update()
        self.set_clock(monkeypatch, NOW)
        await grid_load.update()

        assert set(archive.columns) == set(expected)
        for name, values in expected.items():
            np.testing.assert_array_equal(archive.column(name)[: len(values)], values)
        assert archive.events["steps/home"].tolist() == steps
        assert grid_load.result is not None and grid_load.result.evaluated_s == NOW

    @pytest.mark.asyncio
    async def test_after_a_clock_that_was_ahead_it_goes_on(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The archive is further than the clock for a day, so the clock is right."""
        await store(NOW - 86400.0, one_day_of_minutes())
        ahead = NOW + 9 * 86400.0
        await store(ahead - 900.0, {"u": np.full(15, 230.0), "p": np.full(15, 0.0)})
        self.set_clock(monkeypatch, ahead)
        await grid_load.update()
        self.set_clock(monkeypatch, NOW + 3600.0)
        await store(NOW, {name: values[:60] for name, values in one_day_of_minutes().items()})
        passed = Mock(monotonic=Mock(return_value=1000.0))
        monkeypatch.setattr(module, "time", passed)
        await grid_load.update()
        archive = grid_load._archive
        assert archive is not None and archive.done_until == int(NOW // QUARTER_S) + 9 * 96

        passed.monotonic.return_value = 1000.0 + 86400.0
        with patch.object(archive, "save", side_effect=OSError("full")):
            await grid_load.update()
        assert archive.end() == int(NOW // QUARTER_S) + 9 * 96  # nothing goes without a copy
        await grid_load.update()

        now = int(NOW // QUARTER_S) + 4
        assert archive.done_until == now
        assert np.isfinite(archive.column("power/home")[archive.quarter < now]).all()
        assert grid_load.result is not None and grid_load.result.complete
        # If the clock was wrong only now, the user can take back what was removed.
        (kept,) = grid_load._path().parent.glob("gridload.npz.ahead-*")
        assert GridLoadArchive.load(kept).end() == int(NOW // QUARTER_S) + 9 * 96

    @pytest.mark.asyncio
    async def test_measurements_that_arrive_hours_later_count(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        day = one_day_of_minutes()
        await store(NOW - 86400.0, {"u": day["u"]})
        await store(NOW - 86400.0, {"p": day["p"][:-180]})
        await grid_load.update()
        await store(NOW - 3 * 3600.0, {"p": day["p"][-180:]})
        self.set_clock(monkeypatch, NOW + 900.0)

        await grid_load.update()

        archive = grid_load._archive
        assert archive is not None
        known = np.isfinite(archive.column("power/home"))
        assert known[archive.quarter < int(NOW // QUARTER_S)].all()

    @pytest.mark.asyncio
    async def test_the_irradiance_of_today_does_not_wait_for_a_long_evaluation(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """EOS keeps the prediction for two days only, older measurements can take longer."""
        monkeypatch.setattr(module, "MAX_DAYS_PER_RUN", 1)
        for day in (3, 2, 1):
            await store(NOW - day * 86400.0, {"u": np.full(200, 230.0), "p": np.zeros(200)})

        await grid_load.update()

        archive = grid_load._archive
        assert archive is not None and not grid_load.status()["complete"]
        today = archive.quarter >= int(NOW // QUARTER_S) - 96
        assert today.sum() == 96 and np.isfinite(archive.column("sun")[today]).all()

    @pytest.mark.parametrize("stored", [True, False])
    @pytest.mark.asyncio
    async def test_without_a_measured_house_there_is_the_assumed_range(
        self, grid_load: GridLoad, stored: bool
    ) -> None:
        if stored:
            await store(NOW - 3600.0, {"other": np.zeros(2)})

        await grid_load.update()

        transformer = grid_load.status()["transformer"]
        assert (transformer["basis"], transformer["load_measured_pct"]) == ("assumed", None)
        assert transformer["load_min_pct"] < 0.0 < transformer["load_max_pct"]

    def test_the_archive_does_not_need_a_subfolder(self, grid_load: GridLoad, config_eos) -> None:
        config_eos.set_nested_value("general/data_output_subpath", None)

        assert grid_load._path().parent == config_eos.general.data_output_path

    @pytest.mark.asyncio
    async def test_readings_every_five_minutes_give_no_impedance(self, grid_load: GridLoad) -> None:
        """A voltage that follows the power by minutes makes it far too low."""
        day = {name: values[::5] for name, values in one_day_of_minutes().items()}
        await store(NOW - 86400.0, day, 300.0)

        await grid_load.update()

        home = grid_load.status()["connections"]["home"]
        assert (home["state"], home["load_steps"]) == ("too_slow", 0)

    @pytest.mark.asyncio
    async def test_another_location_searches_the_load_steps_again(
        self, grid_load: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """At the wrong location the steps were searched in daylight."""
        await store(NOW - 86400.0, one_day_of_minutes())
        config_eos.general.longitude = -170.0
        await grid_load.update()
        config_eos.general.longitude = 10.0

        await grid_load.update()

        assert grid_load._archive is not None
        hours = grid_load._archive.events["steps/home"][:, 0] / 3600.0 % 24.0
        assert len(hours) > 20 and ((hours < 6.5) | (hours > 16.5)).all()

    @pytest.mark.asyncio
    async def test_old_readings_of_other_meters_do_not_delay_it(self, grid_load: GridLoad) -> None:
        """A meter stored for a year has nothing to do with the index."""
        await store(NOW - 365 * 86400.0, {"other": np.zeros(2)}, 86400.0)
        await store(NOW - 86400.0, one_day_of_minutes())

        await grid_load.update()

        assert grid_load.status()["complete"]
        assert grid_load.status()["connections"]["home"]["load_steps"] > 20

    @pytest.mark.asyncio
    async def test_a_stop_of_eos_keeps_the_irradiance(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The prediction only reads the weather from now on, so a restart can not get it back."""
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.save()
        assert not grid_load._path().exists()
        await grid_load.update()
        later = NOW + 1800.0
        monkeypatch.setattr(
            module, "to_datetime", lambda v=None, **k: clock(later if v is None else v, **k)
        )
        await grid_load.update()

        await grid_load.save()

        stored = GridLoadArchive.load(grid_load._path())
        assert stored.quarter[-1] == int(later // QUARTER_S) - 1
        assert np.isfinite(stored.column("sun")).all()

    @pytest.mark.asyncio
    async def test_a_stop_after_switching_it_off_keeps_the_irradiance(
        self, grid_load: GridLoad, config_eos
    ) -> None:
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.update()
        path = grid_load._path()
        path.unlink()
        await grid_load.save()
        assert not path.exists()  # there is nothing new
        grid_load._unsaved = True
        config_eos.gridload.enabled = False
        await grid_load.update()

        await grid_load.save()

        assert path.exists()

    @pytest.mark.asyncio
    async def test_a_file_that_can_not_be_read_now_is_not_overwritten(
        self, grid_load: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.update()
        content = grid_load._path().read_bytes()
        grid_load._archive = None
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", Mock(side_effect=PermissionError("root")))
            await grid_load.update()
        assert grid_load.result is None
        await grid_load.save()
        assert grid_load._path().read_bytes() == content

        await grid_load.update()

        assert grid_load.result is not None

    @pytest.mark.parametrize("rebuild", [True, False])
    @pytest.mark.asyncio
    async def test_old_readings_of_other_meters_delete_nothing(
        self, grid_load: GridLoad, config_eos, rebuild: bool
    ) -> None:
        """EOS keeps readings for 30 days, then the user imports an old energy meter."""
        await store(NOW - 86400.0, one_day_of_minutes())
        await grid_load.update()
        archive = grid_load._archive
        assert archive is not None
        expected, steps = archive.column("voltage/home").copy(), len(archive.events["steps/home"])
        await get_measurement().delete_by_datetime(None, None)
        await store(NOW - 20 * 86400.0, {"other": np.zeros(2)})
        if rebuild:
            grid_load.request_rebuild()
        else:
            config_eos.gridload.connections["neighbour"] = MeasuredConnectionSettings(
                voltage_keys=["u2"], import_power_keys=["p2"]
            )

        await grid_load.update()

        known = np.isfinite(archive.column("voltage/home"))
        np.testing.assert_array_equal(archive.column("voltage/home")[known], expected)
        assert len(archive.events["steps/home"]) == steps

    @pytest.mark.parametrize("changes", [False, True])
    @pytest.mark.asyncio
    async def test_an_export_meter_that_only_sends_changes_is_not_slow(
        self, grid_load: GridLoad, config_eos, changes: bool
    ) -> None:
        """It repeats its 0 every 4 minutes, or some W of export now and then."""
        config_eos.gridload.connections["home"].export_power_keys = ["e"]
        day = one_day_of_minutes()
        await store(NOW - 86400.0, day)
        if changes:
            for row, minute in enumerate(np.cumsum(np.tile([1, 1, 4, 4, 4], 102))):
                await store(NOW - 86400.0 + minute * 60.0, {"e": np.array([row % 7])})
        else:
            await store(NOW - 86400.0, {"e": np.zeros(360)}, 240.0)

        await grid_load.update()

        home = grid_load.status()["connections"]["home"]
        assert home["state"] != "too_slow" and home["load_steps"] > 20

    @pytest.mark.asyncio
    async def test_a_meter_that_counts_feeding_in_as_positive(
        self, grid_load: GridLoad, config_eos
    ) -> None:
        home = config_eos.gridload.connections["home"]
        home.import_power_keys, home.export_power_keys = [], ["p"]
        day = one_day_of_minutes()
        await store(NOW - 86400.0, {"u": day["u"], "p": -day["p"]})

        await grid_load.update()

        assert grid_load.missing_settings() == []
        assert grid_load._archive is not None
        assert np.nanmin(grid_load._archive.column("power/home")) > 0.0

    @pytest.mark.parametrize(
        ("keys", "volt", "max_gap_s", "state"),
        [("up", 230.0, 300.0, "too_slow"), ("u", 12.0, 900.0, "no_data")],
        ids=["too seldom", "not plausible"],
    )
    @pytest.mark.asyncio
    async def test_weeks_of_useless_readings_do_not_stop_the_evaluation(
        self,
        grid_load: GridLoad,
        config_eos,
        keys: str,
        volt: float,
        max_gap_s: float,
        state: str,
    ) -> None:
        """They give no value. Later ones every minute do."""
        config_eos.gridload.max_gap_seconds = max_gap_s
        readings = np.full(16 * 96, volt)
        await store(NOW - 17 * 86400.0, dict.fromkeys(keys, readings), 900.0)
        await grid_load.update()
        home = grid_load.status()["connections"]["home"]
        assert (home["state"], home["measured_until"]) == (state, None)
        await store(NOW - 86400.0, one_day_of_minutes())

        await grid_load.update()

        status = grid_load.status()
        home = status["connections"]["home"]
        assert status["complete"] and home["load_steps"] > 20
        assert home["measured_until"] == "2026-03-10T12:00:00Z"

    @pytest.mark.asyncio
    async def test_a_wrong_sign_is_named(self, grid_load: GridLoad) -> None:
        day = one_day_of_minutes()
        await store(NOW - 86400.0, {"u": day["u"], "p": -day["p"]})

        await grid_load.update()

        assert grid_load.status()["connections"]["home"]["state"] == "check_sign"

    @pytest.mark.asyncio
    async def test_a_failed_voltage_reading_does_not_count(self, grid_load: GridLoad) -> None:
        """A sensor that is offline often reports 0 V."""
        day = one_day_of_minutes()
        day["u"][600:615] = 0.0
        await store(NOW - 86400.0, day)

        await grid_load.update()

        assert grid_load._archive is not None
        voltage = grid_load._archive.column("voltage/home")
        assert np.nanmin(voltage) > 200.0 and np.isnan(voltage).sum() == 1

    @pytest.mark.asyncio
    async def test_a_slow_meter_at_the_transformer_keeps_its_values(
        self, grid_load: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A reading every 15 minutes: the run after the next must not lose it again."""
        config_eos.gridload.transformer.load_power_keys = ["t"]
        await store(NOW - 6 * 3600.0 + 600.0, {"t": np.full(24, 5000.0)}, step_s=900.0)
        for run in range(8, 0, -1):
            now = NOW - run * 900.0
            monkeypatch.setattr(
                module,
                "to_datetime",
                lambda value=None, now=now, **kwargs: to_datetime(
                    now if value is None else value, **kwargs
                ),
            )
            await grid_load.update()

        archive = grid_load._archive
        assert archive is not None
        measured = archive.quarter > int(NOW // QUARTER_S) - 24
        assert measured.sum() > 10
        assert np.isfinite(archive.column("transformer")[measured]).all()


class TestLearning:
    """A measurement at the transformer makes the range narrow."""

    @pytest.fixture
    def learned(self, grid_load: GridLoad, config_eos) -> GridLoad:
        """Return a service whose archive holds 30 days with a measurement at the transformer."""
        now = int(NOW // QUARTER_S)
        quarter = now - 30 * 96 + np.arange(30 * 96)
        hours = quarter / 4.0 % 24.0
        sun = np.clip(np.sin((hours - 6.0) / 12.0 * np.pi), 0.0, None)
        random = np.random.default_rng(1)
        hidden = random.normal(0.0, 15.0, len(quarter))
        load_kw = 40.0 - 130.0 * sun + hidden
        own_kw = random.uniform(-5.0, 5.0, len(quarter))
        archive = GridLoadArchive(grid_load._signature(config_eos.gridload))
        archive.add(
            int(quarter[0]),
            {
                "sun": sun,
                "voltage/home": 235.0 - 0.05 * load_kw - VOLT_PER_KW * own_kw,
                "power/home": own_kw * 1000.0,
                "transformer": load_kw * 1000.0,
            },
            {},
        )
        grid_load._archive, grid_load._archive_path = archive, grid_load._path()
        return grid_load

    @pytest.mark.asyncio
    async def test_the_house_tells_what_time_and_sun_do_not(self, learned: GridLoad) -> None:
        await learned.update()

        transformer = learned.status()["transformer"]
        assert transformer["model_state"] == "ready"
        assert transformer["houses"] == ["home"]
        assert transformer["range_width_pct"] < 5.0
        # The forecast only knows time and sun, so it has its own hit rate.
        assert transformer["forecast_coverage_pct"] >= 80.0
        assert transformer["forecast_coverage_pct"] != transformer["coverage_pct"]
        assert transformer["basis"] == "learned"
        assert transformer["assessment"] == "high_feedback"

    @pytest.mark.asyncio
    async def test_the_range_goes_on_after_the_measurement_ends(self, learned: GridLoad) -> None:
        """The meter at the transformer is usually there for some weeks only."""
        assert learned._archive is not None
        learned._archive.columns["transformer"][-96:] = np.nan

        await learned.update()

        transformer = learned.status()["transformer"]
        assert transformer["load_measured_pct"] is None
        assert transformer["basis"] == "learned"

    @pytest.mark.asyncio
    async def test_a_house_unlike_the_learned_days_is_left_out(self, learned: GridLoad) -> None:
        """Nobody was at home during the learning: the time and the sun have to do."""
        archive = learned._archive
        assert archive is not None
        archive.columns["transformer"][-96:] = np.nan
        archive.columns["power/home"][-4:] = 25_000.0

        await learned.update()

        assert learned.result is not None and learned.result.load is not None
        width = learned.result.load.high - learned.result.load.low
        assert width[-1] > 2.0 * width[-5]
        assert learned.status()["transformer"]["basis"] == "learned"

    @pytest.mark.asyncio
    async def test_unknown_hours_have_no_forecast(self, learned: GridLoad) -> None:
        """A meter that only ran around noon says nothing about the night."""
        archive = learned._archive
        assert archive is not None
        hours = archive.quarter // 4 % 24
        archive.columns["transformer"][(hours < 9) | (hours > 14)] = np.nan

        await learned.update()

        found = {row["time"][11:13] for row in learned.forecast()}
        assert found == {"09", "10", "11", "12", "13", "14"}

    @pytest.mark.parametrize("cause", ["season", "weather"])
    @pytest.mark.asyncio
    async def test_planning_without_a_forecast_is_not_active(
        self, learned: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch, cause: str
    ) -> None:
        config_eos.gridload.planning.enabled = True
        await learned.update()
        assert learned.status()["transformer"]["planning"] == "waiting"
        assert await surcharge() is not None
        assert learned.status()["transformer"]["planning"] == "active"
        config_eos.gridload.planning.enabled = False
        assert learned.status()["transformer"]["planning"] == "ending"
        assert await surcharge() is None
        assert learned.status()["transformer"]["planning"] == "off"
        config_eos.gridload.planning.enabled = True
        archive = learned._archive
        assert archive is not None
        if cause == "season":
            archive.columns["transformer"][-10 * 96 :] = np.nan
            archive.quarter[: 20 * 96] -= 120 * 96
        else:
            unknown = AsyncMock(side_effect=lambda first, count: np.full(count, np.nan))
            monkeypatch.setattr(learned, "_sun", unknown)

        await learned.update()
        warned = Mock()
        monkeypatch.setattr(module, "logger", Mock(warning=warned))

        assert await surcharge() is None
        assert await surcharge() is None
        assert learned.status()["transformer"]["planning"] == "no_forecast"
        warned.assert_called_once()

    @pytest.mark.parametrize("cause", ["threshold", "no surcharge"])
    @pytest.mark.asyncio
    async def test_a_plan_without_a_surcharge_is_not_called_changed(
        self, learned: GridLoad, config_eos, cause: str
    ) -> None:
        planning = config_eos.gridload.planning
        planning.enabled = True
        if cause == "threshold":
            planning.load_threshold_pct = planning.feedback_threshold_pct = 99.0
        else:
            planning.import_surcharge_eur_per_kwh = planning.export_surcharge_eur_per_kwh = 0.0

        assert await surcharge() is None

        assert learned.status()["transformer"]["planning"] == "calm"
        planning.enabled = False
        assert await surcharge() is None
        planning.enabled = True
        assert learned.status()["transformer"]["planning"] == "waiting"

    @pytest.mark.asyncio
    async def test_the_first_planning_waits_for_the_evaluation(
        self, learned: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_eos.gridload.planning.enabled = True
        learned.result = None

        assert await surcharge() is not None

        monkeypatch.setattr(module, "PLANNING_WAIT_S", 0.01)
        learned.result = None
        async with learned._update_lock:
            assert await surcharge() is None
        assert learned._evaluation is not None
        await learned._evaluation
        assert await surcharge() is not None
        # The load of a transformer with another rated power is not the one of this evaluation.
        config_eos.gridload.transformer.rated_power_kva = 0.9 * RATED_KVA
        async with learned._update_lock:
            assert await surcharge() is None
        await learned._evaluation
        assert await surcharge() is not None

    @pytest.mark.asyncio
    async def test_another_rated_power_is_used_at_once(self, learned: GridLoad, config_eos) -> None:
        config_eos.gridload.planning.enabled = True
        await learned.update()
        before = await surcharge()
        assert before is not None
        config_eos.gridload.transformer.rated_power_kva = 4.0 * RATED_KVA

        assert await surcharge() is None

        assert learned.result is not None and learned.result.rated_power_kva == 4.0 * RATED_KVA

    @pytest.mark.asyncio
    async def test_equal_settings_need_no_new_evaluation(
        self, learned: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every change of the configuration makes new settings objects."""
        config_eos.gridload.planning.enabled = True
        await learned.update()
        config_eos.gridload = GridLoadCommonSettings.model_validate(
            config_eos.gridload.model_dump()
        )
        evaluate = AsyncMock()
        monkeypatch.setattr(learned, "update", evaluate)

        assert await surcharge() is not None
        evaluate.assert_not_awaited()

    @pytest.mark.parametrize("cause", ["location", "connection", "error"])
    @pytest.mark.asyncio
    async def test_the_index_never_stops_the_planning(
        self, learned: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch, cause: str
    ) -> None:
        config_eos.gridload.planning.enabled = True
        await learned.update()
        if cause == "location":
            config_eos.general.latitude = None
        elif cause == "connection":
            config_eos.gridload.connections["home"].import_power_keys = []
        else:
            monkeypatch.setattr(learned, "_forecast_sun", AsyncMock(side_effect=OSError("disk")))

        assert await surcharge() is None

    @pytest.mark.asyncio
    async def test_the_forecast_covers_the_planning_horizon(
        self, learned: GridLoad, config_eos
    ) -> None:
        """Otherwise the planner moves the load into the hours it knows nothing about."""
        config_eos.optimization.horizon_hours = 48
        config_eos.optimization.tail_horizon_hours = 24

        await learned.update()

        assert len(learned.forecast()) >= 72 * 4

    @pytest.mark.asyncio
    async def test_a_planning_forecasts_with_the_weather_of_now(
        self, learned: GridLoad, config_eos, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After a start of EOS the index runs before the weather is there."""
        config_eos.gridload.planning.enabled = True
        known = learned._sun
        unknown = AsyncMock(side_effect=lambda first, count: np.full(count, np.nan))
        monkeypatch.setattr(learned, "_sun", unknown)
        await learned.update()
        assert learned.forecast() == []
        monkeypatch.setattr(learned, "_sun", known)

        assert await surcharge() is not None

        assert len(learned.forecast()) >= 48 * 4
        assert learned.status()["transformer"]["planning"] == "active"

    @pytest.mark.asyncio
    async def test_a_meter_that_can_not_be_right_gives_no_all_clear(
        self, learned: GridLoad
    ) -> None:
        assert learned._archive is not None
        learned._archive.columns["transformer"] *= 0.001

        await learned.update()

        transformer = learned.status()["transformer"]
        assert transformer["model_state"] == "check_measurement"
        assert (transformer["basis"], transformer["assessment"]) == ("assumed", "unknown")

    @pytest.mark.asyncio
    async def test_the_percentages_belong_to_the_shown_rated_power(
        self, learned: GridLoad, config_eos
    ) -> None:
        await learned.update()

        config_eos.gridload.transformer.rated_power_kva = 400.0

        assert learned.status()["transformer"]["rated_power_kva"] == RATED_KVA

    @pytest.mark.asyncio
    async def test_switched_off_there_is_no_old_result(self, learned: GridLoad, config_eos) -> None:
        await learned.update()
        config_eos.gridload.enabled = False

        assert (learned.history(48), learned.forecast()) == ([], [])

    @pytest.mark.asyncio
    async def test_a_meter_that_fails_later_keeps_what_was_learned(self, learned: GridLoad) -> None:
        archive = learned._archive
        assert archive is not None
        archive.columns["transformer"][-5 * 96 :] = 0.0

        await learned.update()

        transformer = learned.status()["transformer"]
        assert transformer["model_state"] == "check_measurement"
        assert (transformer["learned_days"], transformer["basis"]) == (26, "learned")
        assert min(row["load_expected_pct"] for row in learned.forecast()) < -50.0

    @pytest.mark.asyncio
    async def test_more_sun_than_learned_reaches_down_to_the_assumed_end(
        self, learned: GridLoad, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        known = learned._sun

        async def sun(first: int, count: int) -> np.ndarray:
            return 1.3 * await known(first, count)

        monkeypatch.setattr(learned, "_sun", sun)

        await learned.update()

        noon = min(learned.forecast(), key=lambda row: row["load_min_pct"])
        # 1.25 * 80 kWp * 1.3 at 100 kVA, and 5 %.
        assert noon["load_min_pct"] == pytest.approx(-135.0, abs=0.2)
        assert noon["load_expected_pct"] == pytest.approx(-90.0, abs=3.0)

    @pytest.mark.parametrize("zone", ["Atlantic/Azores", "America/Santiago", "Asia/Beirut"])
    @pytest.mark.asyncio
    async def test_a_clock_change_at_midnight(
        self, learned: GridLoad, config_eos, zone: str
    ) -> None:
        """In these time zones midnight is missing or comes twice on one day."""
        archive = learned._archive
        assert archive is not None
        place = module.Place(50.0, 10.0, zone)
        for start in ("2026-03-18", "2026-04-01", "2026-10-15"):
            archive.quarter = np.arange(30 * 96) + int(
                to_datetime(start, in_timezone="UTC").timestamp() // QUARTER_S
            )
            first = int(archive.quarter[-1]) + 1

            found = module.evaluate(
                config_eos.gridload, archive, place, first, np.zeros(4), first * QUARTER_S, True
            )

            assert found.learned_days in (30, 31)
            assert found.model_state == "ready"

    @pytest.mark.asyncio
    async def test_another_season_is_not_learned(self, learned: GridLoad) -> None:
        """A model from March says nothing about January."""
        archive = learned._archive
        assert archive is not None
        archive.columns["transformer"][-10 * 96 :] = np.nan
        archive.quarter[: 20 * 96] -= 120 * 96

        await learned.update()

        transformer = learned.status()["transformer"]
        assert transformer["model_state"] == "other_season"
        assert transformer["basis"] == "assumed"
        assert learned.forecast() == []

    @pytest.mark.asyncio
    async def test_surcharges_follow_the_expected_load(self, learned: GridLoad, config_eos) -> None:
        """At noon feeding in costs extra, in the evening nothing does."""
        await learned.update()
        starts = NOW + np.arange(12) * 3600.0
        assert learned.surcharges(starts, 3600.0) is None

        config_eos.gridload.planning.enabled = True
        found = learned.surcharges(starts, 3600.0)

        assert found is not None
        on_import, on_export = found
        assert 0.0 < on_export[0] <= 0.05 / 1000.0
        assert on_export[8] == 0.0
        assert not on_import.any()


async def surcharge(hours: int = 24) -> GridSurcharge | None:
    """Return the surcharges of a planning that starts now."""
    grid = build_time_grid(
        interval_seconds=3600,
        horizon_hours=hours,
        tail_horizon_hours=0,
        prediction_hours=hours,
        start=to_datetime(NOW),
        observation=to_datetime(NOW),
    )
    return await _grid_surcharge(grid, hours)


class TestPlanning:
    """The planner avoids a loaded transformer, and the reported costs stay those of the tariff."""

    def task(self, surcharge: GridSurcharge | None) -> PlanningTask:
        """Return a battery that can charge from the grid in one of two equally cheap slots."""
        return PlanningTask(
            problem=PlanningProblem(
                slot_duration_h=1.0,
                pv_wh=np.zeros(4),
                load_wh=np.array([0.0, 0.0, 0.0, 2000.0]),
                import_price_per_wh=np.array([10e-5, 10.1e-5, 40e-5, 40e-5]),
                feed_in_tariff_per_wh=np.zeros(4),
                batteries=(
                    StorageParams(
                        capacity_wh=5000.0,
                        initial_soc_pct=0.0,
                        max_charge_power_w=5000.0,
                        max_discharge_power_w=2500.0,
                    ),
                ),
                inverters=(InverterParams(max_power_w=5000.0, battery_index=0),),
            ),
            objective=ObjectiveSettings(),
            search=SearchSettings(),
            space=SearchSpace(),
            grid=build_time_grid(
                interval_seconds=3600,
                horizon_hours=4,
                tail_horizon_hours=0,
                prediction_hours=4,
                start=to_datetime(NOW),
                observation=to_datetime(NOW),
            ),
            forecasts=Forecasts(
                np.zeros(4),
                np.array([0.0, 0.0, 0.0, 2000.0]),
                np.array([10e-5, 10.1e-5, 40e-5, 40e-5]),
                np.zeros(4),
                4,
            ),
            battery_ids=("battery",),
            inverter_ids=("inverter",),
            surcharge=surcharge,
        )

    def test_charging_moves_out_of_the_loaded_hour(self, config_eos) -> None:
        on_import = np.array([5e-5, 0.0, 0.0, 0.0])
        plain = run_planning(self.task(None))
        calm = run_planning(self.task(GridSurcharge(on_import, np.zeros(4))))

        assert plain.result.grid_import_wh[0] > 0.0 == plain.result.grid_import_wh[1]
        assert calm.result.grid_import_wh[0] == 0.0 < calm.result.grid_import_wh[1]
        # 0.1 ct/kWh more for about 2 kWh, without the surcharge of 5 ct/kWh.
        extra = calm.breakdown.total_eur - plain.breakdown.total_eur
        assert extra == pytest.approx(calm.result.grid_import_wh[1] * 0.1e-5)

    def test_a_surcharge_never_makes_a_tariff_negative(self, config_eos) -> None:
        """A negative tariff would curtail PV. One that is negative already stays as it is."""
        problem = replace(
            self.task(None).problem,
            feed_in_tariff_per_wh=np.array([8e-5, 2e-5, 0.0, -1e-5]),
        )

        applied = GridSurcharge(np.zeros(4), np.full(4, 5e-5)).applied_to(problem)

        np.testing.assert_allclose(applied.feed_in_tariff_per_wh, [3e-5, 0.0, 0.0, -1e-5])

    def test_a_loaded_tail_keeps_energy_in_the_battery(self, config_eos) -> None:
        """At 10 ct/kWh now and 11 ct/kWh later the battery is not worth its losses."""
        left = []
        for surcharge in (None, GridSurcharge(np.repeat([0.0, 20e-5], [4, 2]), np.zeros(6))):
            task = self.task(surcharge)
            problem = replace(
                task.problem,
                import_price_per_wh=np.array([10e-5, 10e-5, 11e-5, 11e-5]),
                tail_pv_wh=np.zeros(2),
                tail_load_wh=np.full(2, 1000.0),
                tail_import_price_per_wh=np.full(2, 11e-5),
                tail_feed_in_tariff_per_wh=np.zeros(2),
            )
            terminal = TerminalValueSettings(mode="AUTO", lookahead=True, window_slots=4)
            objective = ObjectiveSettings(terminal_value=terminal)
            outcome = run_planning(replace(task, problem=problem, objective=objective))
            left.append(float(outcome.result.final_soc_wh[0]))

        assert left[0] == 0.0 and left[1] > 1900.0, left

    def test_the_tail_has_its_surcharges(self, config_eos) -> None:
        """Energy that is left at the end of the horizon is worth more before a loaded evening."""
        problem = replace(
            self.task(None).problem,
            tail_pv_wh=np.zeros(2),
            tail_load_wh=np.full(2, 1000.0),
            tail_import_price_per_wh=np.full(2, 30e-5),
            tail_feed_in_tariff_per_wh=np.array([8e-5, 2e-5]),
        )
        on_import = np.array([0.0, 0.0, 0.0, 1e-5, 2e-5, 3e-5])

        applied = GridSurcharge(on_import, np.full(6, 5e-5)).applied_to(problem)

        np.testing.assert_allclose(applied.import_price_per_wh, [10e-5, 10.1e-5, 40e-5, 41e-5])
        np.testing.assert_allclose(applied.tail_import_price_per_wh, [32e-5, 33e-5])
        np.testing.assert_allclose(applied.tail_feed_in_tariff_per_wh, [3e-5, 0.0])


class TestRest:
    """The endpoints answer with and without a result."""

    @pytest.fixture
    def client(self, grid_load: GridLoad) -> TestClient:
        app = FastAPI()
        app.include_router(router)
        register_problem_handlers(app)
        return TestClient(app)

    def test_before_the_first_run(self, client: TestClient) -> None:
        status = client.get("/v1/gridload/status").json()

        assert (status["enabled"], status["evaluated_at"]) == (True, None)
        assert client.get("/v1/gridload/history").json() == []
        assert client.get("/v1/gridload/forecast").json() == []

    def test_a_rebuild_needs_the_index(self, client: TestClient, config_eos) -> None:
        assert client.post("/v1/gridload/rebuild").status_code == 202

        home = config_eos.gridload.connections["home"]
        keys, home.import_power_keys = home.import_power_keys, []
        incomplete = client.post("/v1/gridload/rebuild")
        assert incomplete.status_code == 409
        assert "gridload.connections.home.import_power_keys" in incomplete.json()["detail"]
        home.import_power_keys = keys

        config_eos.gridload.enabled = False
        refused = client.post("/v1/gridload/rebuild")

        assert (refused.status_code, refused.headers["content-type"]) == (
            409,
            "application/problem+json",
        )


class TestArchive:
    """The file with the quarter-hour values."""

    def test_it_comes_back_as_it_was_saved(self, tmp_path: Path) -> None:
        archive = GridLoadArchive("keys")
        values = {"sun": np.array([0.1, 0.2]), "power/home": np.array([5.0, 6.0])}
        archive.add(10, values, {"taps/home": np.array([[9500.0, 2.9]])})

        archive.save(tmp_path / "a" / "gridload.npz")
        loaded = GridLoadArchive.load(tmp_path / "a" / "gridload.npz")

        assert (loaded.signature, loaded.done_until) == ("keys", 12)
        assert loaded.column("sun").tolist() == [0.1, 0.2]
        assert loaded.events["taps/home"].tolist() == [[9500.0, 2.9]]

    @pytest.mark.parametrize("content", [b"", b"no archive", b"PK\x03\x04broken"])
    def test_a_broken_file_starts_an_empty_archive(self, tmp_path: Path, content: bytes) -> None:
        path = tmp_path / "gridload.npz"
        path.write_bytes(content)

        assert GridLoadArchive.load(path).done_until is None

        assert not path.exists()
        assert [file.read_bytes() for file in tmp_path.glob("gridload.npz.invalid-*")] == [content]

    def test_no_damage_stops_the_index(self, tmp_path: Path) -> None:
        """Wherever bytes are lost, the file is read or an empty archive starts."""
        path = tmp_path / "gridload.npz"
        archive = GridLoadArchive("keys")
        archive.add(10, {"sun": np.linspace(0.0, 1.0, 300)}, {"taps/home": np.zeros((9, 2))})
        archive.save(path)
        content = path.read_bytes()

        for position in range(0, len(content) - 8, 40):
            path.write_bytes(content[:position] + b"\xff" * 8 + content[position + 8 :])
            GridLoadArchive.load(path)

    def test_a_foreign_file_starts_an_empty_archive(self, tmp_path: Path) -> None:
        path = tmp_path / "gridload.npz"
        with path.open("wb") as file:
            np.save(file, np.zeros(3))

        assert GridLoadArchive.load(path).done_until is None

    def test_values_older_than_the_readings_survive_a_restart(self) -> None:
        """EOS may keep the readings for days only. What they can not tell again must stay."""
        archive = GridLoadArchive("old")
        values = np.arange(10.0)
        columns = {name: values.copy() for name in ("power/home", "power/other", "transformer")}
        archive.add(100, columns, {})

        archive.restart("new", {"home"}, True)
        assert archive.done_until is None
        archive.add(100, {"power/home": np.full(4, np.nan), "transformer": np.full(4, np.nan)}, {})
        assert archive.done_until is None
        archive.add(106, {"power/home": np.array([50.0, 51.0]), "transformer": np.full(2, 9.0)}, {})

        assert archive.column("power/home").tolist() == [0, 1, 2, 3, 4, 5, 50, 51, 8, 9]
        assert archive.column("transformer").tolist() == [0, 1, 2, 3, 4, 5, 9, 9, 8, 9]
        assert "power/other" not in archive.columns
        assert (archive.done_until, archive.end()) == (108, 110)

    def test_the_irradiance_alone_is_no_evaluation(self) -> None:
        archive = GridLoadArchive("keys")

        archive.add(10, {"sun": np.ones(2), "power/home": np.array([1.0, np.nan])}, {})

        assert archive.done_until == 11

    def test_readings_without_a_value_are_evaluated_too(self) -> None:
        archive = GridLoadArchive("keys")
        nothing = {"voltage/home": np.full(4, np.nan)}

        archive.add(10, nothing, {}, read_until=12)
        assert archive.done_until == 12
        archive.add(12, nothing, {}, read_until=20)
        assert archive.done_until == 16
        archive.add(16, nothing, {}, read_until=16)
        assert archive.done_until == 16

        archive.drop_from(13)  # the clock was ahead
        assert archive.done_until == 13

    def test_events_stay_where_nothing_was_evaluated(self) -> None:
        """Load steps need the voltage, tap changes a search."""
        archive = GridLoadArchive("keys")
        old = np.array([[quarter * QUARTER_S + 1.0, 1.0] for quarter in (10, 11, 12, 13)])
        archive.add(
            10,
            {"voltage/home": np.full(4, 230.0), "searched/home": np.ones(4)},
            {"steps/home": old, "taps/home": old},
        )
        nan = np.nan

        new = np.array([[11 * QUARTER_S + 2.0, 2.0]])
        archive.add(
            10,
            {
                "voltage/home": np.array([nan, 231.0, 231.0, nan]),
                "searched/home": np.array([nan, 1.0, nan, nan]),
            },
            {"steps/home": new, "taps/home": new},
        )

        assert archive.events["steps/home"][:, 1].tolist() == [1.0, 2.0, 1.0]
        assert archive.events["taps/home"][:, 1].tolist() == [1.0, 2.0, 1.0, 1.0]

    def test_another_location_forgets_where_tap_changes_were_searched(self) -> None:
        archive = GridLoadArchive("old")
        archive.add(
            10,
            {"voltage/home": np.array([230.0]), "searched/home": np.array([1.0])},
            {"taps/home": np.array([[10 * QUARTER_S + 1.0, 2.0]])},
        )

        archive.restart("new", {"home"}, False, place=False)

        assert "voltage/home" in archive.columns and "searched/home" not in archive.columns
        assert archive.events == {}

    def test_it_does_not_grow_without_end(self) -> None:
        archive = GridLoadArchive("keys")
        events = np.array([[99.0 * QUARTER_S, 1.0], [103.5 * QUARTER_S, 2.0]])
        archive.add(98, {"power/home": np.arange(8.0)}, {"taps/home": events})

        archive.keep_newest(8)
        assert len(archive.quarter) == 8
        archive.keep_newest(4)

        assert archive.quarter.tolist() == [102, 103, 104, 105]
        assert archive.column("power/home").tolist() == [4.0, 5.0, 6.0, 7.0]
        assert archive.events["taps/home"].tolist() == [events[1].tolist()]

    def test_a_rebuild_keeps_the_irradiance(self) -> None:
        """Forecasts of the past are gone after two days, so they can not be read again."""
        archive = GridLoadArchive("old")
        archive.add(10, {"sun": np.array([0.3]), "power/home": np.array([5.0])}, {})

        archive.restart("new", set(), False)
        archive.add(10, {"sun": np.array([np.nan]), "power/home": np.array([6.0])}, {})

        assert archive.column("sun").tolist() == [0.3]
        assert archive.column("power/home").tolist() == [6.0]
