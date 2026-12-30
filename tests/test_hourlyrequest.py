"""POST /optimize plans what GENETIC0 planned. The expected values were measured there.

They are from 0.4.0rc3 and c563043a, with the host in Europe/Berlin. Without an inverter,
0.4.0rc3 counted no grid import, so this case is from c563043a.
"""

from typing import Any, Optional
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.server import eos
from akkudoktoreos.server.rest.optimizecompat import hourly_task
from akkudoktoreos.server.rest.optimizecompatmodels import HourlyOptimizationRequest
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

ZONE = "Europe/Berlin"
INVERTER = {"device_id": "inverter1", "max_power_wh": 8000, "battery_id": None}
BATTERY = {
    "device_id": "battery1",
    "capacity_wh": 10000,
    "max_charge_power_w": 5000,
    "initial_soc_percentage": 50,
    "min_soc_percentage": 10,
}


def body(hours: int = 48, pv: bool = False, **changes: Any) -> dict[str, Any]:
    """Return a request whose load tells the index: 1000 Wh + index."""
    request: dict[str, Any] = {
        "ems": {
            "preis_euro_pro_wh_akku": 0.0001,
            "einspeiseverguetung_euro_pro_wh": 0.00007,
            "gesamtlast": [1000.0 + index for index in range(hours)],
            "pv_prognose_wh": [
                3000.0 if pv and 10 <= index % 24 <= 14 else 0.0 for index in range(hours)
            ],
            "strompreis_euro_pro_wh": [0.0002 + index * 1e-6 for index in range(hours)],
        },
        "pv_akku": None,
        "inverter": INVERTER,
        "eauto": None,
    }
    return {**request, **changes}


def local(text: str) -> DateTime:
    return to_datetime(text, in_timezone=ZONE)


@pytest.fixture
def client(config_eos: Any, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(eos.app.state, "hourly_optimization_outcome", None, raising=False)
    return TestClient(eos.app)


@pytest.mark.parametrize(
    "start, first, times",
    [
        (
            "2026-10-24T09:00:00+02:00",
            9,
            {
                "2026-10-25T02:00:00+02:00": 26,
                "2026-10-25T02:00:00+01:00": 27,
                "2026-10-25T03:00:00+01:00": 28,
                "2026-10-25T22:00:00+01:00": 47,
            },
        ),
        (
            "2026-10-25T01:00:00+02:00",
            1,
            {
                "2026-10-25T02:00:00+01:00": 3,
                "2026-10-26T00:00:00+01:00": 25,
                "2026-10-26T22:00:00+01:00": 47,
            },
        ),
        (
            "2026-10-25T09:00:00+01:00",
            9,
            {"2026-10-26T00:00:00+01:00": 24, "2026-10-26T23:00:00+01:00": 47},
        ),
        (
            "2027-03-27T09:00:00+01:00",
            9,
            {
                "2027-03-28T01:00:00+01:00": 25,
                "2027-03-28T03:00:00+02:00": 26,
                "2027-03-29T00:00:00+02:00": 47,
            },
        ),
        (
            "2027-03-28T01:00:00+01:00",
            1,
            {
                "2027-03-28T03:00:00+02:00": 2,
                "2027-03-29T00:00:00+02:00": 23,
                "2027-03-30T00:00:00+02:00": 47,
            },
        ),
        (
            "2027-03-28T09:00:00+02:00",
            9,
            {"2027-03-29T00:00:00+02:00": 24, "2027-03-29T23:00:00+02:00": 47},
        ),
        (
            "2026-07-01T09:00:00+02:00",
            9,
            {"2026-07-02T00:00:00+02:00": 24, "2026-07-02T23:00:00+02:00": 47},
        ),
    ],
)
def test_index_of_each_hour(
    start: str, first: int, times: dict[str, int], config_eos: Any
) -> None:
    """The first index is the hour of the clock, each further hour takes the next index."""
    begin = local(start)
    task = hourly_task(HourlyOptimizationRequest.model_validate(body()), begin)
    assert (task.problem.load_wh - 1000.0).round().tolist() == list(range(first, 48))
    for moment, index in times.items():
        slot = (local(moment) - begin).total_seconds() / 3600
        assert task.problem.load_wh[int(slot)] == 1000.0 + index, moment


@pytest.mark.parametrize("fold", [0, 1])
@pytest.mark.parametrize(
    "now, start_hour, first",
    [
        ("2027-03-28T01:00:00+01:00", 2, 3),  # 2:00 does not exist
        ("2027-03-28T09:00:00+02:00", 2, 3),
        ("2027-03-28T09:00:00+02:00", 3, 3),
        ("2026-10-25T01:00:00+02:00", 2, 2),
        ("2026-10-25T09:00:00+01:00", 2, 2),
        ("2026-10-24T09:00:00+02:00", None, 9),
        ("2026-07-01T09:00:00+02:00", None, 9),
    ],
)
def test_start_hour(
    fold: int,
    now: str,
    start_hour: Optional[int],
    first: int,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The fold decides on which side of a skipped hour the time is.
    monkeypatch.setattr(eos, "to_datetime", Mock(return_value=local(now).replace(fold=fold)))
    query = "" if start_hour is None else f"?start_hour={start_hour}"
    answer = client.post(f"/optimize{query}", json=body())
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert len(result["ac_charge"]) == 48
    prices = result["result"]["Electricity_price"]
    assert prices == body()["ems"]["strompreis_euro_pro_wh"][first:]


def windows(start: str, hours: int) -> dict[str, Any]:
    return {"windows": [{"start_time": start, "duration": f"{hours} hours"}]}


class TestAppliance:
    """A run may end after midnight or start on the next day."""

    def run(self, client: TestClient, hour: int, hours: int = 48, **appliance: Any) -> Any:
        device = {"device_id": "dishwasher1", "consumption_wh": 1500, "duration_h": 3, **appliance}
        answer = client.post(f"/optimize?start_hour={hour}", json=body(hours, dishwasher=device))
        assert answer.status_code == 200, answer.text
        energy = answer.json()["result"]["Home_appliance_wh_per_hour"]
        used = [index + hour for index, value in enumerate(energy) if value]
        return answer.json()["washingstart"], used

    @pytest.fixture(autouse=True)
    def clock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        now = local("2026-07-01T09:00:00+02:00")
        monkeypatch.setattr(eos, "to_datetime", Mock(return_value=now))

    @pytest.mark.parametrize(
        "hour, appliance, start",
        [
            (22, {"time_windows": windows("10:00", 4)}, 34),
            (12, {"time_windows": windows("10:00", 4)}, 34),
            (23, {}, 23),
            (23, {"duration_h": 5}, 23),
        ],
    )
    def test_only_start(
        self, hour: int, appliance: dict[str, Any], start: int, client: TestClient
    ) -> None:
        duration = appliance.get("duration_h", 3)
        assert self.run(client, hour, **appliance) == (start, list(range(start, start + duration)))

    @pytest.mark.parametrize("hour", [20, 21, 22])
    @pytest.mark.parametrize("appliance", [{}, {"time_windows": windows("20:00", 6)}])
    def test_start_on_the_same_day(
        self, hour: int, appliance: dict[str, Any], client: TestClient
    ) -> None:
        start, used = self.run(client, hour, **appliance)
        assert hour <= start <= 23
        assert used == [start, start + 1, start + 2]

    def test_run_after_the_forecasts(self, client: TestClient) -> None:
        """The other devices are planned, and the response names the start on the next day."""
        window = windows("10:00", 4)
        assert self.run(client, 22, hours=24, time_windows=window) == (34, [])
        assert self.run(client, 22, hours=24) == (24, [])
        assert self.run(client, 20, hours=24)[1]

    @pytest.mark.parametrize(
        "hour, duration, window, start",
        [
            (22, 3, windows("22:00", 4), 22),
            (23, 5, windows("22:00", 7), 23),
            (20, 3, windows("23:00", 3), 23),
        ],
    )
    def test_run_over_the_end_of_the_forecasts(
        self, hour: int, duration: int, window: dict[str, Any], start: int, client: TestClient
    ) -> None:
        """The hours up to the end of the forecasts count. GENETIC0 could start later for this."""
        appliance = {"duration_h": duration, "time_windows": window}
        planned = list(range(start, 24))
        assert self.run(client, hour, hours=24, **appliance) == (start, planned)

    def test_whole_run_comes_first(self, client: TestClient) -> None:
        start, used = self.run(client, 20, hours=24, time_windows=windows("20:00", 6))
        assert used == [start, start + 1, start + 2]

    def test_windows_shorter_than_the_run(self, client: TestClient) -> None:
        """GENETIC0 started such a run outside of its windows; it stays an error."""
        device = {
            "device_id": "dishwasher1",
            "consumption_wh": 1500,
            "duration_h": 3,
            "time_windows": windows("10:00", 2),
        }
        answer = client.post("/optimize?start_hour=12", json=body(dishwasher=device))
        assert answer.status_code == 422


class TestInverter:
    @pytest.mark.parametrize("battery", [None, BATTERY])
    def test_without_an_inverter_the_load_is_bought(
        self, battery: Optional[dict[str, Any]], client: TestClient
    ) -> None:
        request = body(pv=True, inverter=None, pv_akku=battery)
        answer = client.post("/optimize?start_hour=8", json=request)
        assert answer.status_code == 200, answer.text
        result = answer.json()["result"]
        assert result["Netzbezug_Wh_pro_Stunde"] == [1000.0 + index for index in range(8, 48)]
        assert not any(result["Netzeinspeisung_Wh_pro_Stunde"])
        assert result["Gesamtbilanz_Euro"] == pytest.approx(9.35558)
        assert not any(answer.json()["ac_charge"])

    def test_vehicle_without_an_inverter(self, client: TestClient) -> None:
        vehicle = {
            "device_id": "ev1",
            "capacity_wh": 60000,
            "max_charge_power_w": 11000,
            "initial_soc_percentage": 20,
            "min_soc_percentage": 40,
        }
        request = body(inverter=None, eauto=vehicle)
        answer = client.post("/optimize?start_hour=8", json=request)
        assert answer.status_code == 200, answer.text
        assert any(answer.json()["ev_charge_hours_float"])
        result = answer.json()["result"]
        assert result["EAuto_SoC_pro_Stunde"][-1] >= 40
        assert sum(result["Netzbezug_Wh_pro_Stunde"]) > sum(range(1008, 1048)) + 12000

    @pytest.mark.parametrize("battery_id", [None, "battery1"])
    def test_inverter_without_a_battery(
        self, battery_id: Optional[str], client: TestClient
    ) -> None:
        """Also if the inverter names a battery that is not part of the request."""
        request = body(pv=True, inverter={**INVERTER, "battery_id": battery_id})
        answer = client.post("/optimize?start_hour=8", json=request)
        assert answer.status_code == 200, answer.text
        assert any(answer.json()["result"]["Netzeinspeisung_Wh_pro_Stunde"])

    def test_the_plan_is_not_published(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(EnergyManagement, "_plan", None)
        assert client.post("/optimize?start_hour=8", json=body()).status_code == 200
        assert client.get("/v1/energy-management/plan").status_code == 404
        earlier = object()
        monkeypatch.setattr(EnergyManagement, "_plan", earlier)
        assert client.post("/optimize?start_hour=8", json=body()).status_code == 200
        assert EnergyManagement._plan is earlier
