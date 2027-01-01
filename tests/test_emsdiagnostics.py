"""Local diagnostics for failed energy-management runs."""

import json
import os
from asyncio import CancelledError
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pandas as pd
import pytest
from fastapi.testclient import TestClient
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
from akkudoktoreos.core.ems import (
    EnergyManagement,
    EnergyManagementStage,
    ems_manage_energy,
)
from akkudoktoreos.core.emsdiagnostics import (
    REPORT_LIMIT,
    DiagnosticEvent,
    list_reports,
    report_directory,
    report_id_of,
    save_report,
)
from akkudoktoreos.core.emsettings import EnergyManagementMode
from akkudoktoreos.measurement.batterycapacity import BatteryCapacityEstimate
from akkudoktoreos.optimization.request import PlanningRequest

REPORT_ID = UUID("b3758592-d92e-4565-8360-57a6b3018330")
PRIVATE_DETAIL = "password=hunter2 token=abc123 location=Berlin"


@pytest.fixture
def report_dir(config_eos: ConfigEOS) -> Path:
    output = config_eos.general.data_output_path
    assert output is not None
    return output / "ems-reports"


class TestSaveReport:
    """Verify the files produced by the public report writer."""

    stage = EnergyManagementStage.DATA_ACQUISITION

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
                    "eos_public_url": "https://private-eos.local",
                    "eosdash_public_url": "https://private-proxy.local",
                    "mdns_host": "192.0.2.152",
                    "trusted_hosts": ["private-name.local"],
                    "frame_ancestors": ["https://private-frame.local"],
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
        self,
        config_eos: ConfigEOS,
        report_dir: Path,
        tmp_path: Path,
        symlink_or_skip: Callable[[Path, Path], None],
    ) -> None:
        sut = save_report
        target = tmp_path / "outside"
        target.mkdir()
        report_dir.parent.mkdir(exist_ok=True)
        symlink_or_skip(report_dir, target)

        with pytest.raises(OSError):
            sut(RuntimeError(), [], stage=self.stage, config=config_eos)

        assert not list(target.iterdir())


@pytest.mark.usefixtures("ems_world")
class TestEnergyManagementRun:
    """Capture unexpected failures without changing the outcome of the run."""

    @pytest.fixture
    def sut(self, config_eos: ConfigEOS, ems_world: EnergyManagement) -> EnergyManagement:
        configure(config_eos, SIMPLE_DEVICES)
        return ems_world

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
        report = json.loads(path.read_text())
        assert "forecast_coverage" not in report
        (failure,) = report["traceback"]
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

        with pytest.raises(ValueError, match="Forecast series must be nonempty."):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, request)

        assert not report_dir.exists()

    @pytest.fixture
    def scheduled_forecasts(
        self, sut: EnergyManagement, monkeypatch: pytest.MonkeyPatch
    ) -> dict[str, list[float]]:
        monkeypatch.setattr(EnergyManagement, "_reported_forecast_gap", None)
        sut.config.merge_settings_from_dict(
            {
                "ems": {"mode": "OPTIMIZATION"},
                "general": {"timezone_override": "Europe/Berlin"},
                "optimization": {"horizon_hours": 4, "tail_horizon_hours": 2},
                "feedintariff": {"provider": None},
            }
        )
        monkeypatch.setattr(ems_module, "to_datetime", running_clock(ems_module.to_datetime))
        series = {
            "pvforecast_ac_power": [9876.54321] * 6,
            "loadforecast_power_w": [100.0] * 6,
            "elecprice_marketprice_wh": [-0.00025] * 6,
        }

        def read(*, key: str, dropna: bool) -> pd.Series:
            if key not in series:
                raise KeyError(PRIVATE_DETAIL)
            values = series[key]
            return pd.Series(
                values, index=pd.date_range(start=START, periods=len(values), freq="h")
            )

        monkeypatch.setattr(sut.prediction, "key_to_raw_series", AsyncMock(side_effect=read))
        monkeypatch.setattr(PlanningRequest, "prediction", sut.prediction)
        return series

    @pytest.mark.asyncio
    async def test_scheduled_forecast_gap_records_counts_and_keeps_plan(
        self,
        sut: EnergyManagement,
        scheduled_forecasts: dict[str, list[float]],
        report_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        previous = Mock(spec=EnergyManagementPlan)
        monkeypatch.setattr(EnergyManagement, "_plan", previous)
        scheduled_forecasts["pvforecast_ac_power"][1] = float("nan")
        del scheduled_forecasts["loadforecast_power_w"][3:]
        with (
            patch.object(sut.prediction, "update_data", side_effect=RuntimeError(PRIVATE_DETAIL)),
            pytest.raises(ValueError, match="Missing or invalid PV") as caught,
        ):
            await ems_manage_energy()

        assert sut.plan() is previous
        assert sut.stage() == EnergyManagementStage.IDLE
        (path,) = report_dir.glob("*.json")
        content = path.read_text()
        report = json.loads(content)
        assert path.stem == report["report_id"] == str(report_id_of(caught.value))
        assert [item.report_id for item in list_reports(report_dir.parent)] == [
            report_id_of(caught.value)
        ]
        assert report["stage"] == "OPTIMIZATION"
        assert DiagnosticEvent.TASK_RESOLVED not in report["events"]
        assert report["forecast_coverage"] == {
            "control": {
                "requested_slots": 4,
                "pv": 3,
                "load": 3,
                "import_price": 4,
                "feed_in_tariff": 4,
            },
            "tail": {
                "requested_slots": 2,
                "pv": 2,
                "load": 0,
                "import_price": 2,
                "feed_in_tariff": 2,
            },
        }
        assert "9876.54321" not in content
        assert PRIVATE_DETAIL not in content
        assert str(caught.value) not in content

    @pytest.mark.asyncio
    async def test_repeated_scheduled_gap_preserves_unexpected_failure_report(
        self,
        sut: EnergyManagement,
        scheduled_forecasts: dict[str, list[float]],
        report_dir: Path,
    ) -> None:
        with (
            patch.object(sut.prediction, "key_to_raw_series", side_effect=RuntimeError()),
            pytest.raises(RuntimeError) as unexpected,
        ):
            await ems_manage_energy()
        unexpected_report = report_dir / f"{report_id_of(unexpected.value)}.json"
        assert unexpected_report.is_file()

        scheduled_forecasts["pvforecast_ac_power"][1] = float("nan")
        with pytest.raises(ValueError, match="Missing or invalid PV") as first_gap:
            await ems_manage_energy()
        gap_report = report_dir / f"{report_id_of(first_gap.value)}.json"

        for _ in range(REPORT_LIMIT):
            with pytest.raises(ValueError, match="Missing or invalid PV"):
                await ems_manage_energy()

        assert set(report_dir.glob("*.json")) == {unexpected_report, gap_report}

    @pytest.mark.asyncio
    async def test_changed_or_recurrent_scheduled_gap_creates_report(
        self, scheduled_forecasts: dict[str, list[float]], report_dir: Path
    ) -> None:
        pv = scheduled_forecasts["pvforecast_ac_power"]
        load = scheduled_forecasts["loadforecast_power_w"]
        pv[1] = float("nan")
        with pytest.raises(ValueError, match="Missing or invalid PV") as pv_gap:
            await ems_manage_energy()

        load[1] = float("nan")
        with pytest.raises(ValueError, match="Missing or invalid PV") as new_gap:
            await ems_manage_energy()

        pv[1], load[1] = pv[0], load[0]
        await ems_manage_energy()

        pv[1] = load[1] = float("nan")
        with pytest.raises(ValueError, match="Missing or invalid PV") as recurrent_gap:
            await ems_manage_energy()

        identifiers = {report_id_of(gap.value) for gap in (pv_gap, new_gap, recurrent_gap)}
        assert len(identifiers) == 3
        assert set(report_dir.glob("*.json")) == {
            report_dir / f"{identifier}.json" for identifier in identifiers
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("update_failed", [False, True], ids=["tail-gap", "held-data"])
    async def test_scheduled_run_with_usable_control_horizon_creates_no_report(
        self,
        sut: EnergyManagement,
        scheduled_forecasts: dict[str, list[float]],
        report_dir: Path,
        update_failed: bool,
    ) -> None:
        if not update_failed:
            scheduled_forecasts["pvforecast_ac_power"][4] = float("nan")

        failure = RuntimeError(PRIVATE_DETAIL) if update_failed else None
        with patch.object(sut.prediction, "update_data", side_effect=failure):
            await ems_manage_energy()

        assert sut.plan() is not None
        assert not report_dir.exists()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("scheduled_forecasts")
    async def test_other_scheduled_input_error_creates_no_report(
        self, sut: EnergyManagement, report_dir: Path
    ) -> None:
        error = ValueError("Missing or invalid PV within the control horizon.")
        with (
            patch.object(sut.prediction, "key_to_raw_series", side_effect=error),
            pytest.raises(ValueError) as caught,
        ):
            await ems_manage_energy()

        assert caught.value is error
        assert not report_dir.exists()

    @pytest.mark.asyncio
    async def test_unwritable_storage_preserves_scheduled_forecast_error(
        self, scheduled_forecasts: dict[str, list[float]], report_dir: Path
    ) -> None:
        scheduled_forecasts["pvforecast_ac_power"][1] = float("nan")
        report_dir.parent.mkdir(parents=True, exist_ok=True)
        report_dir.touch()

        with pytest.raises(ValueError, match="Missing or invalid PV") as caught:
            await ems_manage_energy()

        assert report_id_of(caught.value) is None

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

    def test_lists_only_metadata_by_failure_time(self, sut: TestClient, report_dir: Path) -> None:
        url = "/v1/energy-management/reports"
        assert sut.get(url).json() == []
        assert not report_dir.exists()
        report_dir.mkdir(parents=True)
        newest = {"report_id": str(REPORT_ID), "timestamp": "2026-12-24T12:00:00Z"}
        older = {"report_id": str(UUID(int=1)), "timestamp": "2026-12-23T12:00:00Z"}
        for item in (newest, older):
            path = report_dir / f"{item['report_id']}.json"
            path.write_text(json.dumps({**item, "config": PRIVATE_DETAIL}))
        (report_dir / f"{UUID(int=2)}.json").write_text("broken")
        incomplete = {"report_id": str(UUID(int=3)), "timestamp": "06:45"}
        (report_dir / f"{incomplete['report_id']}.json").write_text(json.dumps(incomplete))
        overflow = {"report_id": str(UUID(int=4)), "timestamp": "9999-12-31T23:59:59-01:00"}
        (report_dir / f"{overflow['report_id']}.json").write_text(json.dumps(overflow))

        response = sut.get(url)

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == [newest, older]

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
        self,
        sut: TestClient,
        report_dir: Path,
        linked: bool,
        symlink_or_skip: Callable[[Path, Path], None],
    ) -> None:
        if linked:
            report_dir.mkdir(parents=True)
            private = report_dir.parent / "private.json"
            private.write_text(
                json.dumps(
                    {
                        "report_id": str(REPORT_ID),
                        "timestamp": "2026-12-24T12:00:00Z",
                        "config": PRIVATE_DETAIL,
                    }
                )
            )
            symlink_or_skip(report_dir / f"{REPORT_ID}.json", private)

        assert sut.get("/v1/energy-management/reports").json() == []
        response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 404
        assert PRIVATE_DETAIL not in response.text

    def test_rejects_linked_report_directory(
        self,
        sut: TestClient,
        report_dir: Path,
        tmp_path: Path,
        symlink_or_skip: Callable[[Path, Path], None],
    ) -> None:
        target = tmp_path / "private-reports"
        target.mkdir()
        (target / f"{REPORT_ID}.json").write_text(PRIVATE_DETAIL)
        report_dir.parent.mkdir(parents=True, exist_ok=True)
        symlink_or_skip(report_dir, target)

        assert sut.get("/v1/energy-management/reports").status_code == 500
        response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 500
        assert response.json()["title"] == "Internal Server Error"
        assert PRIVATE_DETAIL not in response.text

    def test_reports_permission_failure(self, sut: TestClient, report_dir: Path) -> None:
        report_dir.mkdir(parents=True)
        unreadable = report_dir / f"{REPORT_ID}.json"
        unreadable.write_text(
            json.dumps({"report_id": str(REPORT_ID), "timestamp": "2026-12-24T12:00:00Z"})
        )
        readable = {"report_id": str(UUID(int=1)), "timestamp": "2026-12-23T12:00:00Z"}
        (report_dir / f"{readable['report_id']}.json").write_text(json.dumps(readable))
        read_bytes = Path.read_bytes

        def deny_unreadable(path: Path) -> bytes:
            if path == unreadable:
                raise PermissionError(PRIVATE_DETAIL)
            return read_bytes(path)

        with patch.object(Path, "read_bytes", deny_unreadable):
            listing = sut.get("/v1/energy-management/reports")
            response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert listing.status_code == 200
        assert listing.json() == [readable]
        assert response.status_code == 500
        assert response.json()["title"] == "Internal Server Error"
        assert PRIVATE_DETAIL not in response.text
