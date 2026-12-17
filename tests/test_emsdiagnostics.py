"""Local diagnostics for failed energy-management runs."""

import json
import os
from asyncio import CancelledError
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    SIMPLE_SOC,
    START,
    configure,
    request_for,
    running_clock,
)
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.emplan import EnergyManagementPlan
from akkudoktoreos.core.ems import EnergyManagement, EnergyManagementStage
from akkudoktoreos.core.emsdiagnostics import (
    DiagnosticEvent,
    DiagnosticReport,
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


class TestDiagnosticReport:
    """Restrict the shareable report to the approved schema."""

    @pytest.fixture
    def report_data(self) -> dict[str, object]:
        return {
            "report_id": REPORT_ID,
            "timestamp": START,
            "eos": "0.4.1",
            "python": "3.13",
            "os": "Linux",
            "os_release": "6.1",
            "stage": EnergyManagementStage.DATA_ACQUISITION,
            "error": "RuntimeError",
            "events": [DiagnosticEvent.RUN_STARTED],
            "config": {},
            "traceback": [],
        }

    @pytest.mark.parametrize(
        ("field", "value"),
        [("events", [PRIVATE_DETAIL]), ("password", "private"), ("forecast_slots", {"Berlin": 24})],
    )
    def test_rejects_unapproved_content(
        self, report_data: dict[str, object], field: str, value: object
    ) -> None:
        sut = DiagnosticReport.model_validate
        report_data[field] = value

        with pytest.raises(ValidationError) as caught:
            sut(report_data)

        assert [error["loc"][0] for error in caught.value.errors()] == [field]


class TestSaveReport:
    """Verify the files produced by the public report writer."""

    @pytest.fixture
    def ems(self, config_eos: ConfigEOS) -> Mock:
        ems = Mock(spec=EnergyManagement)
        ems.stage.return_value = EnergyManagementStage.DATA_ACQUISITION
        ems.config = config_eos
        return ems

    def test_acquisition_failure_omits_secrets_and_planning_data(
        self, ems: Mock, config_eos: ConfigEOS, tmp_path: Path
    ) -> None:
        data_folder = tmp_path / "private-data-folder"
        data_folder.mkdir()
        import_file = tmp_path / "private-input.json"
        import_file.write_text("{}")
        imports = {
            "import_file_path": import_file,
            "import_json": '{"password":"private-import-password","address":"private-address"}',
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
                    "eosdash_public_url": "https://private-proxy.local",
                    "mdns_host": "192.0.2.152",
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

        identifier = save_report(ems, RuntimeError(PRIVATE_DETAIL), [DiagnosticEvent.RUN_STARTED])

        content = (output / "ems-reports" / f"{identifier}.json").read_text()
        report = json.loads(content)
        assert report["report_id"] == str(identifier)
        assert report["error"] == "RuntimeError"
        assert report["timestamp"].endswith("Z")
        assert {"algorithm", "horizon_hours", "interval_seconds", "forecast_slots"}.isdisjoint(
            report
        )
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
            "a1b2" * 16,
        ):
            assert value not in content

    @pytest.mark.parametrize("explicit", [True, False], ids=["cause", "context"])
    def test_traceback_points_at_the_raising_functions(
        self, ems: Mock, report_dir: Path, explicit: bool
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
        identifier = save_report(ems, exception, [])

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

    def test_replaces_only_the_oldest_report(self, ems: Mock, report_dir: Path) -> None:
        sut = save_report
        directory = report_dir
        existing = []
        for index in range(1, 11):
            path = directory / f"{sut(ems, RuntimeError(), [])}.json"
            existing.append(path)
            os.utime(path, (index, index))
        unrelated = directory / "other.json"
        unrelated.write_text("{}")
        os.utime(unrelated, (0, 0))

        identifier = sut(ems, RuntimeError(), [DiagnosticEvent.RUN_STARTED])

        assert len(list(directory.glob("*.json"))) == 11
        assert set(directory.iterdir()) == {
            *existing[1:],
            unrelated,
            directory / f"{identifier}.json",
        }

    def test_failed_publish_leaves_no_partial_file(self, ems: Mock, report_dir: Path) -> None:
        sut = save_report

        with (
            patch.object(Path, "replace", side_effect=OSError("disk full")),
            pytest.raises(OSError),
        ):
            sut(ems, RuntimeError(), [])

        assert not list(report_dir.iterdir())

    def test_refuses_linked_report_directory(
        self, ems: Mock, report_dir: Path, tmp_path: Path
    ) -> None:
        sut = save_report
        target = tmp_path / "outside"
        target.mkdir()
        report_dir.parent.mkdir(exist_ok=True)
        report_dir.symlink_to(target, target_is_directory=True)

        with pytest.raises(OSError):
            sut(ems, RuntimeError(), [])

        assert not list(target.iterdir())


@pytest.mark.usefixtures("ems_world")
class TestEnergyManagementRun:
    """Capture unexpected failures without changing the outcome of the run."""

    @pytest.fixture
    def sut(self, config_eos: ConfigEOS) -> EnergyManagement:
        configure(config_eos, SIMPLE_DEVICES)
        return EnergyManagement()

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
        (failure,) = json.loads(path.read_text())["traceback"]
        assert failure["error"] == "RuntimeError"
        assert any(
            frame.get("file") == "optimization/request/grid.py"
            and frame["function"] == "read_series"
            for frame in failure["frames"]
        )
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

        with pytest.raises(ValueError):
            await sut.run(START, EnergyManagementMode.OPTIMIZATION, request)

        assert not report_dir.exists()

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
    @pytest.mark.parametrize(("error", "status"), [(RuntimeError, 500), (ValueError, 422)])
    def test_failed_run_links_to_local_report(
        self,
        error: type[Exception],
        status: int,
        sut: TestClient,
        config_eos: ConfigEOS,
        report_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        configure(config_eos, SIMPLE_DEVICES)
        monkeypatch.setattr(ems_module, "to_datetime", running_clock(ems_module.to_datetime))
        provider = Mock(key_to_raw_series=AsyncMock(side_effect=error(PRIVATE_DETAIL)))
        monkeypatch.setattr(PlanningRequest, "prediction", provider)

        response = sut.post("/v1/energy-management/run", json={})

        assert response.status_code == status
        identifier = response.json()["report_id"]
        report = json.loads((report_dir / f"{identifier}.json").read_text())
        assert report["report_id"] == identifier
        assert "hunter2" not in response.text

    @pytest.mark.usefixtures("ems_world")
    def test_explicit_prediction_failure_links_to_report(
        self, sut: TestClient, report_dir: Path
    ) -> None:
        error = RuntimeError(PRIVATE_DETAIL)
        with patch.object(EnergyManagement.prediction, "update_data", side_effect=error):
            response = sut.post("/v1/prediction/update")

        assert response.status_code == 503
        identifier = response.json()["report_id"]
        report = json.loads((report_dir / f"{identifier}.json").read_text())
        assert report["stage"] == "FORECAST_RETRIEVAL"
        assert [entry["error"] for entry in report["traceback"]] == [
            "PredictionUpdateError",
            "RuntimeError",
        ]
        assert PRIVATE_DETAIL not in json.dumps(report)
        assert "algorithm" not in report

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
        self, sut: TestClient, report_dir: Path, linked: bool
    ) -> None:
        if linked:
            report_dir.mkdir(parents=True)
            private = report_dir.parent / "private.json"
            private.write_text(PRIVATE_DETAIL)
            (report_dir / f"{REPORT_ID}.json").symlink_to(private)

        response = sut.get(f"/v1/energy-management/reports/{REPORT_ID}")

        assert response.status_code == 404
        assert PRIVATE_DETAIL not in response.text
