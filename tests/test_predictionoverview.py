"""Test the forecast overview ``GET /v1/prediction/overview``.

The overview reads forecasts, meters and the plan from the containers of this process. Its
names come from the configuration, and a section without data is left out.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pandas as pd
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from loguru import logger
from pydantic import ValidationError
from test_eosdashplan import make_solution
from test_planningrequestthermal import SOURCE, THERMAL

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.coreabc import get_measurement, get_prediction
from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.measurement.measurement import MeasurementDataRecord
from akkudoktoreos.optimization.solutionmodel import PlanningWarning
from akkudoktoreos.prediction.presence import PresenceHistory
from akkudoktoreos.prediction.pvakkuadapt import PVForecastAdaptiveAkkudoktor
from akkudoktoreos.server.eos import app
from akkudoktoreos.server.rest import predictionoverview
from akkudoktoreos.server.rest.predictionoverview import (
    PredictionOverview,
    build_prediction_overview,
)
from akkudoktoreos.thermal.thermalabsences import AbsenceInput, AbsenceStore
from akkudoktoreos.thermal.thermalmodels import TemperatureInterval, ThermalPlan
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

ZONE = "Europe/Berlin"
# Winter time: Berlin is one hour ahead of UTC.
NOW = to_datetime("2026-12-17T14:30:00", in_timezone=ZONE)
HOUR = pd.Timedelta(hours=1)


def at(day: int, hour: int, minute: int = 0) -> DateTime:
    """A local time ``day`` days from today."""
    return NOW.start_of("day").add(days=day, hours=hour, minutes=minute)


def ms(moment: DateTime) -> int:
    """Unix milliseconds of a time."""
    return int(moment.timestamp() * 1000)


def dump(model: Optional[PydanticBaseModel]) -> Optional[dict[str, Any]]:
    """The fields of a model; two models of the same fields are not equal to each other."""
    return None if model is None else model.model_dump()


def stamp(moment: DateTime) -> pd.Timestamp:
    """A time as pandas timestamp in UTC."""
    return pd.Timestamp(moment.timestamp(), unit="s", tz="UTC")


def utc(moment: DateTime) -> str:
    """A time as ISO string in UTC."""
    return to_datetime(moment, in_timezone="UTC").isoformat()


def hourly(
    days: range, values: Callable[[int, int], float], stop: Optional[DateTime] = None
) -> pd.Series:
    """One value per hour of the given days: ``values(day, hour)``; no hour from ``stop`` on."""
    slots = [
        (day, hour) for day in days for hour in range(24) if stop is None or at(day, hour) < stop
    ]
    return pd.Series(
        [values(day, hour) for day, hour in slots],
        index=pd.DatetimeIndex([stamp(at(day, hour)) for day, hour in slots]),
    )


def sunny(power: float, night: float = 0.0) -> Callable[[int, int], float]:
    """``power`` from 09:00 to 15:59, ``night`` else."""
    return lambda day, hour: power if 9 <= hour < 16 else night


async def forecast(provider: str, key: str, series: pd.Series) -> None:
    """Store a forecast in the provider."""
    await get_prediction().provider_by_id(provider).key_from_series(key, series)


async def measure(series: dict[str, pd.Series]) -> None:
    """Store measured values; the keys of one time go into one record."""
    frame = pd.DataFrame(series)
    for moment, row in zip(frame.index, frame.to_dict("records")):
        values: dict[str, Any] = {
            str(key): float(value) for key, value in row.items() if pd.notna(value)
        }
        record = MeasurementDataRecord(date_time=to_datetime(moment.timestamp()), **values)
        await get_measurement().insert_by_datetime(record)


def readings(power: pd.Series) -> pd.Series:
    """Cumulative meter readings [kWh] that rise by the energy of each hour of ``power`` [W]."""
    energy = power / 1000.0
    before = energy.cumsum().shift(1, fill_value=0.0)
    last = pd.Series([float(energy.sum())], index=[energy.index[-1] + HOUR])
    return pd.concat([before, last])


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """The overview runs at 2026-12-17 14:30 local time."""
    real = predictionoverview.to_datetime

    def now_or(date_input: Any = None, *args: Any, **kwargs: Any) -> DateTime:
        return real(NOW if date_input is None else date_input, *args, **kwargs)

    monkeypatch.setattr(predictionoverview, "to_datetime", now_or)


@pytest_asyncio.fixture(name="eos_config")
async def eos_config_fixture(config_eos: ConfigEOS) -> ConfigEOS:
    """A location in Berlin and nothing else; the stores are empty."""
    config_eos.merge_settings_from_dict({"general": {"latitude": 52.52, "longitude": 13.405}})
    if config_eos.general.timezone != ZONE:
        raise RuntimeError(f"The location is in {config_eos.general.timezone}, not in {ZONE}.")
    await get_measurement().delete_by_datetime()
    for provider in get_prediction().providers:
        await provider.delete_by_datetime()
    presence = get_prediction().provider_by_id("PresenceHistory")
    assert isinstance(presence, PresenceHistory)
    presence._absence_store = None  # a store in the data folder of this test
    (Path(config_eos.general.data_folder_path) / "presence-absences.json").unlink(missing_ok=True)
    return config_eos


@pytest.fixture(autouse=True)
def no_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """No optimization has run."""
    monkeypatch.setattr(EnergyManagement, "_optimization_solution", None)
    monkeypatch.setattr(EnergyManagement, "_ohmrakel42_solution", None)
    monkeypatch.setattr(EnergyManagement, "_thermal_plans", [])


class TestMinimalConfig:
    """A system with little configured gets a small answer, never an invented one."""

    @pytest.mark.asyncio
    async def test_nothing_configured(self, eos_config: ConfigEOS) -> None:
        result = await build_prediction_overview()

        assert result.timezone == ZONE
        assert result.today == ms(at(0, 0))
        assert result.start == ms(at(-7, 0))
        assert result.end == ms(at(4, 0))
        assert result.generated_at == ms(NOW)
        for section in ("pv", "load", "price", "battery", "weather", "heat"):
            assert getattr(result, section) is None, section
        assert result.days == []

    @pytest.mark.asyncio
    async def test_only_a_load_forecast_and_a_price(self, eos_config: ConfigEOS) -> None:
        """Most sections are absent: no accuracy without a meter, no band, no heat."""
        eos_config.merge_settings_from_dict(
            {"load": {"provider": "LoadImport"}, "elecprice": {"provider": "ElecPriceImport"}}
        )
        await forecast(
            "LoadImport", "loadforecast_power_w", hourly(range(0, 3), lambda d, h: 400.0)
        )
        await forecast(
            "ElecPriceImport",
            "elecprice_marketprice_wh",
            hourly(range(0, 3), lambda d, h: (0.2 + h / 100) / 1000),
        )

        result = await build_prediction_overview()

        assert result.pv is None
        assert result.battery is None
        assert result.weather is None
        assert result.heat is None
        assert result.days == []
        assert result.load is not None
        assert result.load.accuracy is None
        assert result.load.measured is None
        assert result.load.band is None
        assert result.load.measured_today_kwh is None
        assert [d.forecast_kwh for d in result.load.daily] == [9.6, 9.6, 9.6]
        assert result.price is not None
        assert result.price.band is None
        assert result.price.estimated_from is None
        assert result.price.feed_in is None
        assert result.price.now == 34.0  # 14:00 is the hour of 14:30: 0.34 per kWh
        assert result.price.price[0] == (ms(at(0, 0)), 20.0)

    def test_the_model_rejects_a_series_point_that_is_not_a_number(self) -> None:
        with pytest.raises(ValidationError):
            PredictionOverview.model_validate(
                {
                    "generated_at": 1,
                    "timezone": ZONE,
                    "start": 1,
                    "end": 2,
                    "today": 1,
                    "pv": {"forecast": [["x", 1]], "daily": []},
                }
            )


class TestPV:
    """The PV forecast is compared with the meters named in the configuration."""

    PV = {"pvforecast": {"provider": "PVForecastImport"}}
    METERS = {"measurement": {"pv_production_emr_keys": ["roof_a_kwh", "roof_b_kwh"]}}

    async def store_sunny_day(self) -> None:
        """Forecast of 1000 W and two meters that add up to 800 W, 4 W at night."""
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(-2, 4), sunny(1000)))
        await measure(
            {
                "roof_a_kwh": readings(hourly(range(-2, 1), sunny(300, 2.0), stop=at(0, 14))),
                "roof_b_kwh": readings(hourly(range(-2, 1), sunny(500, 2.0), stop=at(0, 14))),
            }
        )

    @pytest.mark.asyncio
    async def test_meters_come_from_the_configuration(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict({**self.PV, **self.METERS})
        await self.store_sunny_day()

        result = await build_prediction_overview()

        assert result.pv is not None
        assert result.pv.measured is not None
        assert result.pv.measured[0] == (ms(at(-2, 0)), 4.0)
        assert result.pv.measured[-1] == (ms(at(0, 13)), 800.0)  # 14:00 is not over yet
        assert result.pv.measured_today_kwh == 4.04  # 5 sunny hours of 0.8 kWh and 9 of 4 Wh
        assert [(d.day, d.forecast_kwh, d.complete) for d in result.pv.daily] == [
            (ms(at(day, 0)), 7.0, True) for day in range(4)
        ]

    @pytest.mark.asyncio
    async def test_the_night_does_not_water_down_the_accuracy(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict({**self.PV, **self.METERS})
        await self.store_sunny_day()

        result = await build_prediction_overview()

        assert result.pv is not None
        # 7 sunny hours on each of the two days before and 5 of today so far.
        assert dump(result.pv.accuracy) == {
            "mean_abs_error": 200.0,
            "bias": 200.0,
            "samples": 19,
            "mean_measured": 800.0,
        }
        compared = [d.pv for d in result.days if d.pv]
        assert [(c.samples, c.forecast_kwh, c.measured_kwh) for c in compared] == [
            (7, 7.0, 5.6),
            (7, 7.0, 5.6),
            (5, 5.0, 4.0),
        ]
        assert [d.day for d in result.days] == [ms(at(day, 0)) for day in (-2, -1, 0)]
        assert all(d.load is None and d.temperature is None for d in result.days)

    @pytest.mark.asyncio
    async def test_an_hour_one_meter_does_not_cover_is_left_out(
        self, eos_config: ConfigEOS
    ) -> None:
        """The sum of two meters is only known where both have readings, never half of it."""
        eos_config.merge_settings_from_dict({**self.PV, **self.METERS})
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(-2, 4), sunny(1000)))
        await measure(
            {
                "roof_a_kwh": readings(hourly(range(-2, 1), sunny(300), stop=at(0, 14))),
                "roof_b_kwh": readings(hourly(range(-1, 1), sunny(500), stop=at(0, 14))),
            }
        )

        result = await build_prediction_overview()

        assert result.pv is not None
        assert result.pv.measured is not None
        assert result.pv.measured[0][0] == ms(at(-1, 0))

    @pytest.mark.asyncio
    async def test_no_learning_without_the_adaptive_forecast(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(self.PV)
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(0, 4), sunny(1000)))

        result = await build_prediction_overview()

        assert result.pv is not None
        assert result.pv.learning is None
        assert result.pv.forecast_without_learning is None
        assert result.pv.accuracy_without_learning is None
        assert result.pv.measured is None
        assert result.pv.accuracy is None

    @pytest.mark.asyncio
    async def test_learning_of_the_adaptive_forecast(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(
            {
                "pvforecast": {
                    "provider": "PVForecastAdaptiveAkkudoktor",
                    "adaptive": {
                        "regional_weather_model": None,
                        "weather_models": ["icon_seamless"],
                    },
                    "planes": [
                        {
                            "name": "South roof",
                            "peakpower": 3,
                            "surface_tilt": 20,
                            "surface_azimuth": 180,
                            "measurement_key": "roof_south",
                        }
                    ],
                },
                "measurement": {
                    "keys": ["roof_south"],
                    "channels": {
                        "roof_south": {
                            "quantity": "power",
                            "unit": "W",
                            "integration_method": "hold",
                            "max_gap_seconds": 600,
                        }
                    },
                    "pv_production_emr_keys": ["roof_total_kwh"],
                },
            }
        )
        provider = get_prediction().provider_by_id("PVForecastAdaptiveAkkudoktor")
        assert isinstance(provider, PVForecastAdaptiveAkkudoktor)
        await forecast(
            "PVForecastAdaptiveAkkudoktor", "pvforecast_ac_power", hourly(range(-2, 4), sunny(900))
        )
        await forecast(
            "PVForecastAdaptiveAkkudoktor",
            "pvforecast_adaptive_raw_ac_power",
            hourly(range(-2, 4), sunny(1200)),
        )
        await measure(
            {"roof_total_kwh": readings(hourly(range(-2, 1), sunny(800), stop=at(0, 14)))}
        )
        provider.store().metadata(
            "status",
            {
                "state": "active",
                "message": "Die Prognose lernt.",
                "training_days": 12.5,
                "minimum_training_days": 7,
                "metrics_window_days": 14,
                "gains": {
                    "roof_south": {"gain": 0.8134, "days": 12.0, "curtailed": True},
                    "unnamed_string": {"gain": 1.2},
                    "broken": {"gain": "n/a"},
                },
                "metrics": [
                    {"scope": "plant", "method": "raw", "horizon_minutes": 60, "mae_w": 210.4},
                    {"scope": "plant", "method": "adaptive", "horizon_minutes": 60, "mae_w": 150.2},
                    {"scope": "string", "method": "raw", "horizon_minutes": 60, "mae_w": 99.0},
                    {"scope": "plant", "method": "raw", "horizon_minutes": 1440, "mae_w": 300.0},
                    {
                        "scope": "plant",
                        "method": "adaptive",
                        "horizon_minutes": 1440,
                        "mae_w": None,
                    },
                ],
            },
        )

        result = await build_prediction_overview()

        assert result.pv is not None
        assert result.pv.forecast_without_learning is not None
        assert result.pv.forecast_without_learning[0][0] == ms(at(-2, 0))
        assert [d.without_learning_kwh for d in result.pv.daily] == [8.4] * 4
        assert [d.forecast_kwh for d in result.pv.daily] == [6.3] * 4
        assert result.pv.accuracy is not None
        assert result.pv.accuracy.bias == 100.0  # 900 forecast, 800 measured
        assert result.pv.accuracy_without_learning is not None
        assert result.pv.accuracy_without_learning.bias == 400.0
        learning = result.pv.learning
        assert learning is not None
        assert (learning.state, learning.training_days, learning.minimum_training_days) == (
            "active",
            12.5,
            7,
        )
        assert [(f.name, f.gain, f.days, f.curtailed) for f in learning.factors] == [
            ("South roof", 0.81, 12.0, True),
            ("unnamed_string", 1.2, None, False),
        ]
        assert [
            (x.lead_minutes, x.without_learning_w, x.with_learning_w) for x in learning.leads
        ] == [
            (60, 210, 150),
            (1440, 300, None),
        ]


class TestLoad:
    """The load forecast, its spread and the meters of the house."""

    @pytest.mark.asyncio
    async def test_accuracy_against_the_configured_meters(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(
            {"load": {"provider": "LoadImport"}, "measurement": {"load_emr_keys": ["house_kwh"]}}
        )
        await forecast(
            "LoadImport", "loadforecast_power_w", hourly(range(-2, 4), lambda d, h: 400.0)
        )
        await measure(
            {"house_kwh": readings(hourly(range(-2, 1), lambda d, h: 500.0, stop=at(0, 14)))}
        )

        result = await build_prediction_overview()

        assert result.load is not None
        # Every hour of the two days before and the 14 hours of today that are over count.
        assert dump(result.load.accuracy) == {
            "mean_abs_error": 100.0,
            "bias": -100.0,
            "samples": 62,
            "mean_measured": 500.0,
        }
        assert result.load.measured_today_kwh == 7.0
        assert [d.load.samples for d in result.days if d.load] == [24, 24, 14]

    @pytest.mark.asyncio
    async def test_spread_from_the_standard_deviation(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(
            {
                "load": {
                    "provider": "LoadAkkudoktor",
                    "provider_settings": {
                        "LoadAkkudoktor": {"loadakkudoktor_year_energy_kwh": 5000}
                    },
                }
            }
        )
        await forecast(
            "LoadAkkudoktor",
            "loadforecast_power_w",
            hourly(range(0, 2), lambda d, h: 400.0 if h >= 12 else 30.0),
        )
        await forecast(
            "LoadAkkudoktor", "loadakkudoktor_std_power_w", hourly(range(0, 2), lambda d, h: 50.0)
        )

        result = await build_prediction_overview()

        assert result.load is not None
        assert result.load.band is not None
        assert result.load.band[0] == (ms(at(0, 0)), 0, 80)  # never below zero
        assert result.load.band[12] == (ms(at(0, 12)), 350, 450)

    @pytest.mark.asyncio
    async def test_no_spread_when_the_forecast_has_none(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict({"load": {"provider": "LoadImport"}})
        await forecast(
            "LoadImport", "loadforecast_power_w", hourly(range(0, 2), lambda d, h: 400.0)
        )

        result = await build_prediction_overview()

        assert result.load is not None
        assert result.load.band is None


class TestPrice:
    """The price forecast with its fees, and the band of a price model."""

    PRICE = {"elecprice": {"provider": "ElecPriceImport"}}
    MODEL = {"elecprice": {"provider": "ElecPriceResidualLoad"}}
    LEVELS = (("0.1", 10.0), ("0.25", 12.0), ("0.5", 14.0), ("0.75", 16.0), ("0.9", 18.0))

    @classmethod
    def write_band(cls, config: ConfigEOS, **changes: Any) -> None:
        """The file the residual-load price model leaves next to its data."""
        count = 36
        document: dict[str, Any] = {
            "provider": "ElecPriceResidualLoad",
            "issued_at": utc(NOW.subtract(hours=1)),
            "reason": None,
            "hours_utc": [utc(at(1, 12).add(hours=i)) for i in range(count)],
            "point": [14.0] * count,
            "quantiles": {level: [net] * count for level, net in cls.LEVELS},
            **changes,
        }
        path = Path(config.general.data_folder_path) / "elecprice_residualload" / "uncertainty.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")

    @staticmethod
    async def store_prices(provider: str) -> None:
        """Published prices for today and tomorrow: 20 ct plus 1 ct per hour."""
        await forecast(
            provider,
            "elecprice_marketprice_wh",
            hourly(range(0, 2), lambda d, h: (0.2 + h / 100) / 1000),
        )

    @pytest.mark.asyncio
    async def test_cheapest_and_dearest_hour_of_each_day(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(self.PRICE)
        await self.store_prices("ElecPriceImport")

        result = await build_prediction_overview()

        assert result.price is not None
        days = [
            (d.day, d.lowest, d.lowest_at, d.highest, d.highest_at, d.mean)
            for d in result.price.daily
        ]
        assert days == [
            (ms(at(day, 0)), 20.0, ms(at(day, 0)), 43.0, ms(at(day, 23)), 31.5)
            for day in range(0, 2)
        ]
        assert result.price.unit == "ct/kWh"

    @pytest.mark.asyncio
    async def test_feed_in_tariff_and_fee_are_shown_in_cent(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(
            {
                **self.PRICE,
                "feedintariff": {"provider": "FeedInTariffImport"},
                "elecfee": {"provider": "ElecFeeImport"},
            }
        )
        await self.store_prices("ElecPriceImport")
        await forecast(
            "FeedInTariffImport",
            "feed_in_tariff_wh",
            hourly(range(0, 2), lambda d, h: 0.08 / 1000),
        )
        await forecast(
            "ElecFeeImport",
            "elecfee_consumption_amt_wh",
            hourly(range(0, 2), lambda d, h: 0.1 / 1000),
        )

        result = await build_prediction_overview()

        assert result.price is not None
        assert result.price.feed_in is not None
        assert result.price.feed_in[0] == (ms(at(0, 0)), 8.0)
        assert result.price.grid_fee is not None
        assert result.price.grid_fee[0] == (ms(at(0, 0)), 10.0)

    @pytest.mark.asyncio
    async def test_band_with_fees_and_the_estimate_beyond_the_published_prices(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict(
            {**self.MODEL, "elecfee": {"provider": "ElecFeeImport"}}
        )
        await self.store_prices("ElecPriceResidualLoad")
        # 10 ct per kWh and 19 % on top.
        await forecast(
            "ElecFeeImport",
            "elecfee_consumption_amt_wh",
            hourly(range(0, 4), lambda d, h: 0.1 / 1000),
        )
        await forecast(
            "ElecFeeImport",
            "elecfee_consumption_percent_amt",
            hourly(range(0, 4), lambda d, h: 19.0),
        )
        self.write_band(eos_config)

        result = await build_prediction_overview()

        assert result.price is not None
        assert result.price.estimated_from == ms(at(1, 12))
        assert result.price.band is not None
        assert dump(result.price.band[0]) == {
            "time": ms(at(1, 12)),
            "p10": 23.8,
            "p25": 26.18,
            "p50": 28.56,
            "p75": 30.94,
            "p90": 33.32,
            "point": 28.56,
        }
        assert result.price.estimate_beyond_horizon is not None
        assert result.price.estimate_beyond_horizon[0] == (ms(at(2, 0)), 28.56)
        # The estimated days have their cheapest and dearest hour too.
        assert [d.day for d in result.price.daily] == [ms(at(day, 0)) for day in (0, 1, 2)]
        assert (result.price.daily[-1].lowest, result.price.daily[-1].highest) == (28.56, 28.56)

    @pytest.mark.parametrize(
        ("provider", "changes"),
        [
            ("ElecPriceResidualLoad", {"issued_at": "2026-12-17T08:00:00Z"}),
            ("ElecPriceResidualLoad", {"reason": "no residual load forecast"}),
            ("ElecPriceResidualLoad", {"reason": "no residual load forecast", "quantiles": None}),
            ("ElecPriceResidualLoad", {"provider": "SomethingElse"}),
            ("ElecPriceResidualLoad", {"point": [14.0]}),
            ("ElecPriceImport", {}),
        ],
        ids=[
            "stale",
            "reason",
            "reason-without-quantiles",
            "other-provider-wrote-it",
            "incomplete",
            "price-model-not-in-use",
        ],
    )
    @pytest.mark.asyncio
    async def test_no_band_without_a_current_answer_of_the_price_model(
        self, eos_config: ConfigEOS, provider: str, changes: dict[str, Any]
    ) -> None:
        eos_config.merge_settings_from_dict({"elecprice": {"provider": provider}})
        await self.store_prices(provider)
        self.write_band(eos_config, **changes)

        result = await build_prediction_overview()

        assert result.price is not None
        assert result.price.band is None
        assert result.price.estimated_from is None
        assert result.price.estimate_beyond_horizon is None

    @pytest.mark.asyncio
    async def test_a_reason_without_quantiles_is_no_warning(self, eos_config: ConfigEOS) -> None:
        """The price model writes ``quantiles: null`` when it has a reason; that is not an error."""
        eos_config.merge_settings_from_dict(self.MODEL)
        await self.store_prices("ElecPriceResidualLoad")
        self.write_band(eos_config, reason="no residual load forecast", quantiles=None)
        messages: list[str] = []
        sink = logger.add(lambda message: messages.append(str(message)), level="WARNING")
        try:
            result = await build_prediction_overview()
        finally:
            logger.remove(sink)

        assert result.price is not None and result.price.band is None
        assert not [message for message in messages if "price quantiles" in message]

    @pytest.mark.asyncio
    async def test_the_price_of_the_current_hour_is_not_an_old_one(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict(self.PRICE)
        await forecast(
            "ElecPriceImport",
            "elecprice_marketprice_wh",
            hourly(range(-1, 0), lambda d, h: (0.2 + h / 100) / 1000),  # nothing since yesterday
        )

        result = await build_prediction_overview()

        assert result.price is not None
        assert result.price.price
        assert result.price.now is None


class TestBattery:
    """Charge level and plan of the batteries in the configuration."""

    BATTERY = {"devices": {"batteries": {"bat1": {"min_soc_percentage": 20}}}}

    @pytest.mark.asyncio
    async def test_a_battery_nobody_measures_or_plans_is_left_out(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict(self.BATTERY)

        result = await build_prediction_overview()

        assert result.battery is None

    @pytest.mark.asyncio
    async def test_measured_charge_level_before_the_first_plan(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(self.BATTERY)
        levels = pd.Series([0.4, 0.5, 0.6], index=[stamp(at(0, hour)) for hour in (12, 13, 14)])
        await measure({"bat1-soc-factor": levels})

        result = await build_prediction_overview()

        assert result.battery is not None
        assert result.battery.plan is None
        (battery,) = result.battery.batteries
        assert battery.battery_id == "bat1"
        assert battery.measured == [(ms(at(0, h)), 40.0 + 10 * (h - 12)) for h in (12, 13, 14)]
        assert battery.current == 60.0
        assert battery.min_soc == 20
        assert battery.planned is None
        assert battery.modes is None

    @pytest.mark.asyncio
    async def test_the_plan_gives_charge_level_modes_and_the_grid_charging_window(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(self.BATTERY)
        solution = make_solution(
            at(0, 15),
            {
                "bat1_soc_factor": [0.6, 0.7, 0.8, 0.9],
                "bat1_forced_charge_op_mode": [0.0, 1.0, 1.0, 0.0],
                "grid_consumption_energy_wh": [100.0, 2000.0, 2000.0, 0.0],
            },
        )
        monkeypatch.setattr(EnergyManagement, "_optimization_solution", solution)

        result = await build_prediction_overview()

        assert result.battery is not None
        (battery,) = result.battery.batteries
        assert battery.planned == [(ms(at(0, 15 + i)), 60.0 + 10 * i) for i in range(4)]
        assert battery.modes == [
            (ms(at(0, 15)), "self_consumption"),
            (ms(at(0, 16)), "forced_charge"),
            (ms(at(0, 17)), "forced_charge"),
            (ms(at(0, 18)), "self_consumption"),
        ]
        assert battery.grid_charge_from == ms(at(0, 16))
        assert battery.grid_charge_until == ms(at(0, 18))
        assert battery.measured is None
        plan = result.battery.plan
        assert plan is not None
        assert (plan.generated_at, plan.slot_seconds, plan.horizon_hours, plan.grid_import_kwh) == (
            ms(at(0, 15)),
            3600,
            4.0,
            4.1,
        )


class TestWeather:
    """The weather the planning is based on and how the temperature turned out."""

    @pytest.mark.asyncio
    async def test_forecast_only_without_an_outdoor_sensor(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict({"weather": {"provider": "WeatherImport"}})
        await forecast("WeatherImport", "weather_temp_air", hourly(range(0, 3), lambda d, h: 5.0))
        await forecast(
            "WeatherImport", "weather_total_clouds", hourly(range(0, 3), lambda d, h: 80.0)
        )

        result = await build_prediction_overview()

        assert result.weather is not None
        assert result.weather.temperature_forecast is not None
        assert result.weather.temperature_forecast[0] == (ms(at(0, 0)), 5.0)
        assert result.weather.clouds is not None
        assert result.weather.irradiation is None
        assert result.weather.temperature_measured is None
        assert result.weather.accuracy is None
        assert result.days == []

    @pytest.mark.asyncio
    async def test_accuracy_against_the_outdoor_sensor_of_a_zone(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict({**THERMAL, "weather": {"provider": "WeatherImport"}})
        temperature = hourly(range(-2, 4), lambda d, h: 5.0 + h / 10)
        await forecast("WeatherImport", "weather_temp_air", temperature)
        # The sensor read 1.5 K colder than the forecast, until the last full hour.
        await measure({"outdoor-temp": temperature[temperature.index < stamp(at(0, 14))] - 1.5})

        result = await build_prediction_overview()

        assert result.weather is not None
        accuracy = result.weather.accuracy
        assert accuracy is not None
        assert (accuracy.mean_abs_error, accuracy.bias, accuracy.samples) == (1.5, 1.5, 62)
        compared = [d.temperature for d in result.days if d.temperature]
        assert [(c.mean_abs_error_k, c.bias_k, c.samples) for c in compared] == [
            (1.5, 1.5, 24),
            (1.5, 1.5, 24),
            (1.5, 1.5, 14),
        ]


class TestHeat:
    """The heat plan of the zones and sources in the configuration."""

    HEAT = {**THERMAL, "devices": {"heat_sources": {"hp1": SOURCE}}}

    @staticmethod
    def thermal_plan(first: DateTime = at(0, 15), defrost: tuple[int, ...] = (0,)) -> ThermalPlan:
        """A plan for zone living and heat source hp1 over four hours; ``defrost``: the hours with one."""
        return ThermalPlan(
            zone_id="living",
            plan_id=f"hp1@{utc(first)}",
            source="eos",
            revision=1,
            basis_control_revision=0,
            issued_at=to_datetime(NOW, in_timezone="UTC"),
            valid_until=to_datetime(first.add(hours=4), in_timezone="UTC"),
            intervals=tuple(
                TemperatureInterval(
                    min_temperature_c=20.0,
                    target_temperature_c=21.0 + i / 2,
                    max_temperature_c=23.0,
                    start_datetime=to_datetime(first.add(hours=i), in_timezone="UTC"),
                    end_datetime=to_datetime(first.add(hours=i + 1), in_timezone="UTC"),
                    defrost_probability=0.3 if i in defrost else None,
                    defrost_extra_electric_w=150.0 if i in defrost else None,
                )
                for i in range(4)
            ),
        )

    @pytest.mark.asyncio
    async def test_heat_sources_without_a_plan_still_give_the_status(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict(self.HEAT)

        result = await build_prediction_overview()

        assert result.heat is not None
        assert result.heat.zones == []
        assert [(n.section, n.code) for n in result.notes if n.section == "heat"] == [
            ("heat", "no_plan")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("unit", "power"), [("W", 1500.0), ("kW", 1.5)])
    async def test_zone_source_room_power_presence_and_defrost(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch, unit: str, power: float
    ) -> None:
        eos_config.merge_settings_from_dict(self.HEAT)
        channel = {
            "quantity": "power",
            "unit": unit,
            "integration_method": "linear",
            "max_gap_seconds": 600,
        }
        eos_config.merge_settings_from_dict({"measurement": {"channels": {"hp-power": channel}}})
        monkeypatch.setattr(EnergyManagement, "_thermal_plans", [self.thermal_plan()])
        monkeypatch.setattr(
            EnergyManagement,
            "_optimization_solution",
            make_solution(
                at(0, 15),
                {"grid_consumption_energy_wh": [0.0] * 4},
                hp1_planned_electric_w=[0.0, 800.0, 1200.0, 0.0],
            ),
        )
        await forecast(
            "PresenceHistory", "presence_probability_living", hourly(range(0, 2), lambda d, h: 0.95)
        )
        # Measured every quarter hour of 13:00: the room warms from 20 °C, the pump draws 1500 W.
        quarters = pd.DatetimeIndex([stamp(at(0, 13, minute)) for minute in (0, 15, 30, 45)])
        await measure(
            {
                "living-temp": pd.Series([20.0, 20.2, 20.4, 20.6], index=quarters),
                "hp-power": pd.Series([power] * 4, index=quarters),
            }
        )

        result = await build_prediction_overview()

        assert result.heat is not None
        (zone,) = result.heat.zones
        assert (zone.zone_id, zone.source_id) == ("living", "hp1")
        assert zone.room_target == [(ms(at(0, 15 + i)), 21.0 + i / 2) for i in range(4)]
        assert zone.room_measured == [
            (ms(at(0, 13, minute)), temperature)
            for minute, temperature in ((0, 20.0), (15, 20.2), (30, 20.4), (45, 20.6))
        ]
        assert zone.power_planned == [
            (ms(at(0, 15 + i)), watt) for i, watt in enumerate((0.0, 800.0, 1200.0, 0.0))
        ]
        assert zone.power_measured == [(ms(at(0, 13, m)), 1500.0) for m in (0, 15, 30, 45)]
        assert zone.presence is not None
        assert zone.presence[0] == (ms(at(0, 0)), 95.0)
        assert zone.defrost == [(ms(at(0, 15)), 30.0, 150.0)]

    @pytest.mark.asyncio
    async def test_the_plan_alone_is_enough(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No sensors, no presence forecast and no solution: only the target curve is shown."""
        eos_config.merge_settings_from_dict(self.HEAT)
        monkeypatch.setattr(EnergyManagement, "_thermal_plans", [self.thermal_plan()])

        result = await build_prediction_overview()

        assert result.heat is not None
        (zone,) = result.heat.zones
        assert len(zone.room_target) == 4
        assert zone.room_measured is None
        assert zone.power_planned is None
        assert zone.power_measured is None
        assert zone.presence is None


class TestNotes:
    """A section the system does not have is left out, and the notes say why in one line."""

    @staticmethod
    def codes(result: PredictionOverview) -> set[tuple[str, str]]:
        """Section and code of every note."""
        return {(note.section, note.code) for note in result.notes}

    @pytest.mark.asyncio
    async def test_a_minimal_setup_with_only_a_pv_forecast(self, eos_config: ConfigEOS) -> None:
        """PV only: no battery, no heat, no weather, no price, no load and no meters."""
        eos_config.merge_settings_from_dict({"pvforecast": {"provider": "PVForecastImport"}})
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(0, 2), sunny(1000)))

        result = await build_prediction_overview()

        assert result.pv is not None
        assert result.pv.measured is None
        assert result.pv.learning is None
        for section in ("load", "price", "battery", "weather", "heat"):
            assert getattr(result, section) is None, section
        assert result.days == []
        assert self.codes(result) == {
            ("load", "not_configured"),
            ("price", "not_configured"),
            ("battery", "not_configured"),
            ("weather", "not_configured"),
            ("heat", "not_configured"),
            ("pv", "measurement_not_configured"),
            ("days", "measurement_not_configured"),
        }

    @pytest.mark.asyncio
    async def test_set_up_but_without_data_is_not_the_same_as_not_set_up(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict(
            {
                "load": {"provider": "LoadImport"},
                "pvforecast": {"provider": "PVForecastImport"},
                "measurement": {"pv_production_emr_keys": ["roof_kwh"]},
                "devices": {"batteries": {"bat1": {"min_soc_percentage": 20}}},
            }
        )
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(0, 2), sunny(1000)))

        result = await build_prediction_overview()

        assert self.codes(result) == {
            ("load", "no_data"),
            ("price", "not_configured"),
            ("battery", "no_plan"),
            ("weather", "not_configured"),
            ("heat", "not_configured"),
            ("pv", "no_measurements"),
            ("days", "no_measurements"),
        }

    @pytest.mark.asyncio
    async def test_a_battery_with_a_reading_but_no_plan_yet(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(TestBattery.BATTERY)
        levels = pd.Series([0.4, 0.5], index=[stamp(at(0, hour)) for hour in (12, 13)])
        await measure({"bat1-soc-factor": levels})

        result = await build_prediction_overview()

        assert result.battery is not None
        assert ("battery", "no_plan") in self.codes(result)

    @pytest.mark.asyncio
    async def test_the_last_run_says_why_it_planned_no_heat(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        warning = PlanningWarning(
            code="thermal_not_planned",
            message="The room temperature of zone living is older than 300 s.",
            devices=["hp1"],
        )
        monkeypatch.setattr(
            EnergyManagement, "_ohmrakel42_solution", SimpleNamespace(warnings=[warning])
        )

        result = await build_prediction_overview()

        assert result.heat is not None
        assert result.heat.zones == []
        assert [(n.code, n.message) for n in result.notes if n.section == "heat"] == [
            ("thermal_not_planned", "The room temperature of zone living is older than 300 s.")
        ]

    @pytest.mark.asyncio
    async def test_a_failed_heat_plan_is_reported_with_its_text(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        warning = PlanningWarning(code="thermal_heat_plan_failed", message="3 of 40 searches")
        monkeypatch.setattr(
            EnergyManagement, "_ohmrakel42_solution", SimpleNamespace(warnings=[warning])
        )

        result = await build_prediction_overview()

        assert [(n.code, n.message) for n in result.notes if n.section == "heat"] == [
            ("thermal_heat_plan_failed", "3 of 40 searches")
        ]

    @pytest.mark.asyncio
    async def test_a_heat_plan_with_a_warning_keeps_the_zones_and_the_warning(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        monkeypatch.setattr(EnergyManagement, "_thermal_plans", [TestHeat.thermal_plan()])
        warning = PlanningWarning(code="thermal_protection_violated", message="living 14.2 °C")
        other = PlanningWarning(code="vehicle_target_unreachable", message="not heat")
        monkeypatch.setattr(
            EnergyManagement, "_ohmrakel42_solution", SimpleNamespace(warnings=[other, warning])
        )

        result = await build_prediction_overview()

        assert result.heat is not None
        assert len(result.heat.zones) == 1
        assert [(n.section, n.code) for n in result.notes if n.section == "heat"] == [
            ("heat", "thermal_protection_violated")
        ]


class TestAbsences:
    """The stored absences of the presence store, next to the heat plan."""

    @staticmethod
    def store(*bodies: AbsenceInput) -> None:
        provider = get_prediction().provider_by_id("PresenceHistory")
        assert isinstance(provider, PresenceHistory)
        for body in bodies:
            provider.absence_store().add(body, NOW)

    @pytest.mark.asyncio
    async def test_the_running_and_the_next_absence(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        self.store(
            AbsenceInput(start=at(-1, 18), end=at(1, 18), label="Skiurlaub"),
            AbsenceInput(start=at(3, 8), end=at(3, 20), zone_ids=["living"]),
            AbsenceInput(start=at(6, 8), end=at(6, 20)),
        )

        result = await build_prediction_overview()

        assert result.heat is not None
        assert result.heat.absences is not None
        active, upcoming = result.heat.absences.active, result.heat.absences.next
        assert active is not None and upcoming is not None
        assert (active.label, active.start, active.end) == (
            "Skiurlaub",
            ms(at(-1, 18)),
            ms(at(1, 18)),
        )
        assert (upcoming.start, upcoming.end, upcoming.zone_ids) == (
            ms(at(3, 8)),
            ms(at(3, 20)),
            ["living"],
        )

    @pytest.mark.asyncio
    async def test_an_absence_until_back_home_has_no_end(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        self.store(AbsenceInput(start=at(0, 8)))

        result = await build_prediction_overview()

        assert result.heat is not None and result.heat.absences is not None
        assert result.heat.absences.active is not None
        assert result.heat.absences.active.end is None
        assert result.heat.absences.next is None

    @pytest.mark.asyncio
    async def test_no_absence_stored(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)

        result = await build_prediction_overview()

        assert result.heat is not None
        assert dump(result.heat.absences) == {"active": None, "next": None}

    @pytest.mark.asyncio
    async def test_a_system_without_heat_has_no_heat_section_whatever_is_stored(
        self, eos_config: ConfigEOS
    ) -> None:
        self.store(AbsenceInput(start=at(0, 8)))

        result = await build_prediction_overview()

        assert result.heat is None

    @pytest.mark.asyncio
    async def test_absences_are_not_shown_without_the_presence_forecast(
        self, eos_config: ConfigEOS
    ) -> None:
        """The planner ignores them then, so a stored absence must not look as if it counted."""
        eos_config.merge_settings_from_dict(
            {**TestHeat.HEAT, "presence": {"zones": THERMAL["presence"]["zones"]}}
        )
        self.store(AbsenceInput(start=at(0, 8)))

        result = await build_prediction_overview()

        assert result.heat is not None
        assert result.heat.absences is None

    @pytest.mark.asyncio
    async def test_an_unreadable_store_leaves_the_absences_out_and_the_rest_in(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)

        def refuse(*args: Any, **kwargs: Any) -> Any:
            raise OSError("disk is gone")

        monkeypatch.setattr(AbsenceStore, "summary", refuse)

        result = await build_prediction_overview()

        assert result.heat is not None
        assert result.heat.absences is None
        assert result.notes


class TestFullSetup:
    """Everything configured and delivered: nothing is missing and no note is needed."""

    @pytest.mark.asyncio
    async def test_every_section_and_no_note(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(
            {
                **TestHeat.HEAT,
                "pvforecast": {"provider": "PVForecastImport"},
                "load": {"provider": "LoadImport"},
                "elecprice": {"provider": "ElecPriceImport"},
                "weather": {"provider": "WeatherImport"},
                "measurement": {
                    **THERMAL["measurement"],
                    "pv_production_emr_keys": ["roof_kwh"],
                    "load_emr_keys": ["house_kwh"],
                },
                "devices": {
                    "batteries": {"bat1": {"min_soc_percentage": 20}},
                    "heat_sources": {"hp1": SOURCE},
                },
            }
        )
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(-2, 4), sunny(1000)))
        await forecast(
            "LoadImport", "loadforecast_power_w", hourly(range(-2, 4), lambda d, h: 400.0)
        )
        await forecast(
            "ElecPriceImport",
            "elecprice_marketprice_wh",
            hourly(range(0, 2), lambda d, h: (0.2 + h / 100) / 1000),
        )
        await forecast("WeatherImport", "weather_temp_air", hourly(range(-2, 4), lambda d, h: 5.0))
        await measure(
            {
                "roof_kwh": readings(hourly(range(-2, 1), sunny(800), stop=at(0, 14))),
                "house_kwh": readings(hourly(range(-2, 1), lambda d, h: 500.0, stop=at(0, 14))),
            }
        )
        monkeypatch.setattr(EnergyManagement, "_thermal_plans", [TestHeat.thermal_plan()])
        monkeypatch.setattr(
            EnergyManagement,
            "_optimization_solution",
            make_solution(
                at(0, 15),
                {
                    "bat1_soc_factor": [0.6, 0.7, 0.8, 0.9],
                    "grid_consumption_energy_wh": [0.0] * 4,
                },
                hp1_planned_electric_w=[0.0, 800.0, 1200.0, 0.0],
            ),
        )
        TestAbsences.store(AbsenceInput(start=at(0, 8), end=at(1, 18)))

        result = await build_prediction_overview()

        for section in ("pv", "load", "price", "battery", "weather", "heat"):
            assert getattr(result, section) is not None, section
        assert result.days
        assert result.heat is not None and result.heat.absences is not None
        assert result.heat.absences.active is not None
        assert result.notes == []


class TestWindow:
    """What the window of the answer cuts off, and what it counts from."""

    @pytest.mark.asyncio
    async def test_the_plans_end_with_the_window(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(
            {
                **TestHeat.HEAT,
                "devices": {
                    "batteries": {"bat1": {"min_soc_percentage": 20}},
                    "heat_sources": {"hp1": SOURCE},
                },
            }
        )
        # Four hours from 22:00 of tomorrow, the last with a defrost: two lie behind the window of one day.
        monkeypatch.setattr(
            EnergyManagement, "_thermal_plans", [TestHeat.thermal_plan(at(1, 22), defrost=(0, 3))]
        )
        monkeypatch.setattr(
            EnergyManagement,
            "_optimization_solution",
            make_solution(
                at(1, 22),
                {
                    "bat1_soc_factor": [0.5, 0.6, 0.7, 0.8],
                    "bat1_forced_charge_op_mode": [0.0, 1.0, 0.0, 1.0],
                    "grid_consumption_energy_wh": [0.0] * 4,
                },
                hp1_planned_electric_w=[100.0, 200.0, 300.0, 400.0],
            ),
        )

        result = await build_prediction_overview(past_days=1, future_days=1)

        assert result.end == ms(at(2, 0))
        assert result.battery is not None and result.heat is not None
        (battery,) = result.battery.batteries
        assert battery.planned == [(ms(at(1, 22)), 50.0), (ms(at(1, 23)), 60.0)]
        assert battery.modes == [
            (ms(at(1, 22)), "self_consumption"),
            (ms(at(1, 23)), "forced_charge"),
        ]
        assert (battery.grid_charge_from, battery.grid_charge_until) == (
            ms(at(1, 23)),
            ms(at(2, 0)),
        )
        assert result.battery.plan is not None
        assert result.battery.plan.horizon_hours == 4.0  # the plan is as long as it is
        (zone,) = result.heat.zones
        assert [time for time, _ in zone.room_target] == [ms(at(1, 22)), ms(at(1, 23))]
        assert zone.power_planned == [(ms(at(1, 22)), 100.0), (ms(at(1, 23)), 200.0)]
        assert zone.defrost == [(ms(at(1, 22)), 30.0, 150.0)]

    @pytest.mark.asyncio
    async def test_the_band_ends_with_the_window(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict(TestPrice.MODEL)
        await TestPrice.store_prices("ElecPriceResidualLoad")
        TestPrice.write_band(eos_config)  # 36 hours from 12:00 of tomorrow, up to the day after

        result = await build_prediction_overview(past_days=1, future_days=1)

        assert result.price is not None and result.price.band is not None
        assert result.price.band[-1].time == ms(at(1, 23))
        assert result.price.estimate_beyond_horizon is None

    def test_hours_count_from_the_start_of_the_local_day(self) -> None:
        """A zone that is half an hour off UTC has its hours at :30, like its meters."""
        origin = pd.Timestamp("2026-12-16T18:30:00", tz="UTC")  # midnight in India
        series = pd.Series(
            [1.0, 3.0, 5.0],
            index=pd.DatetimeIndex(
                ["2026-12-16T18:30:00Z", "2026-12-16T19:00:00Z", "2026-12-16T19:30:00Z"]
            ),
        )

        result = predictionoverview._hourly(series, origin)

        assert list(result.index) == [origin, origin + HOUR]
        assert list(result) == [2.0, 5.0]
        mean = predictionoverview._mean(series, "1h", origin)
        assert mean is not None and list(mean.index) == [origin, origin + HOUR]

    def test_a_plan_without_a_slot_has_an_index_that_can_be_shown(self) -> None:
        frame = SimpleNamespace(to_dataframe=lambda: pd.DataFrame({"bat1_soc_factor": []}))

        result = predictionoverview._plan_frame(frame)

        assert predictionoverview._millis(pd.DatetimeIndex(result.index)) == []


class TestDaylightSaving:
    """The day of the clock change has 25 hours; windows and sums follow the local day."""

    LOCAL_START = "2026-10-18"  # seven days before the day of the change, 2026-10-25

    @staticmethod
    def local(day: str) -> int:
        """Unix milliseconds of the start of a local day."""
        return ms(to_datetime(f"{day}T00:00:00", in_timezone=ZONE))

    @pytest.mark.parametrize("host_zone", ["Europe/Berlin", "Asia/Singapore"])
    @pytest.mark.asyncio
    async def test_the_day_of_the_change(
        self,
        eos_config: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        set_other_timezone: Callable[[Optional[str]], str],
        host_zone: str,
    ) -> None:
        set_other_timezone(host_zone)
        now = to_datetime("2026-10-25T14:30:00", in_timezone=ZONE)  # winter time again
        monkeypatch.setattr(
            predictionoverview,
            "to_datetime",
            lambda date_input=None, *args, **kwargs: to_datetime(
                now if date_input is None else date_input, *args, **kwargs
            ),
        )
        eos_config.merge_settings_from_dict({**TestPV.PV, **TestPV.METERS})
        first = to_datetime(f"{self.LOCAL_START}T00:00:00", in_timezone=ZONE)
        last = to_datetime("2026-10-29T00:00:00", in_timezone=ZONE)
        hours = pd.date_range(stamp(first), stamp(last), freq="1h", inclusive="left")
        await forecast("PVForecastImport", "pvforecast_ac_power", pd.Series(1000.0, index=hours))
        over = hours[hours < stamp(now)]  # the meters have read up to now
        await measure(
            {
                "roof_a_kwh": readings(pd.Series(500.0, index=over)),
                "roof_b_kwh": readings(pd.Series(300.0, index=over)),
            }
        )

        result = await build_prediction_overview()

        assert result.timezone == ZONE
        assert (result.start, result.today, result.end) == (
            self.local(self.LOCAL_START),
            self.local("2026-10-25"),
            self.local("2026-10-29"),
        )
        assert result.pv is not None
        assert [(d.day, d.forecast_kwh, d.complete) for d in result.pv.daily] == [
            (self.local(day), kwh, True)
            for day, kwh in (
                ("2026-10-25", 25.0),  # the day with the extra hour
                ("2026-10-26", 24.0),
                ("2026-10-27", 24.0),
                ("2026-10-28", 24.0),
            )
        ]
        samples = {day.day: day.pv.samples for day in result.days if day.pv is not None}
        assert samples[self.local("2026-10-24")] == 24
        # Today so far: from 00:00 summer time to 13:00 winter time, 15 hours that are over.
        assert samples[self.local("2026-10-25")] == 15
        assert len(samples) == 8


class TestEndpoint:
    """The route of the REST API."""

    def test_the_route_is_documented(self) -> None:
        operation = app.openapi()["paths"]["/v1/prediction/overview"]["get"]

        assert {p["name"] for p in operation["parameters"]} == {"past_days", "future_days"}

    @pytest.mark.asyncio
    async def test_answer_is_json_with_milliseconds(self, eos_config: ConfigEOS) -> None:
        eos_config.merge_settings_from_dict({"load": {"provider": "LoadImport"}})
        await forecast(
            "LoadImport", "loadforecast_power_w", hourly(range(0, 2), lambda d, h: 400.0)
        )

        response = TestClient(app).get("/v1/prediction/overview")

        assert response.status_code == 200
        body = response.json()
        assert body["timezone"] == ZONE
        assert body["load"]["forecast"][0] == [ms(at(0, 0)), 400.0]
        assert body["pv"] is None
        assert body["start"] == ms(at(-7, 0))

    @pytest.mark.asyncio
    async def test_a_minimal_setup_over_http_gives_notes_and_no_heat(
        self, eos_config: ConfigEOS
    ) -> None:
        eos_config.merge_settings_from_dict({"pvforecast": {"provider": "PVForecastImport"}})
        await forecast("PVForecastImport", "pvforecast_ac_power", hourly(range(0, 2), sunny(1000)))

        body = TestClient(app).get("/v1/prediction/overview").json()

        assert [ms(at(0, 12)), 1000.0] in body["pv"]["forecast"]
        assert all(body[section] is None for section in ("load", "price", "battery", "heat"))
        assert {(n["section"], n["code"]) for n in body["notes"]} >= {
            ("heat", "not_configured"),
            ("battery", "not_configured"),
            ("pv", "measurement_not_configured"),
        }

    @pytest.mark.asyncio
    async def test_absences_and_the_heat_status_over_http(
        self, eos_config: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eos_config.merge_settings_from_dict(TestHeat.HEAT)
        TestAbsences.store(AbsenceInput(start=at(-1, 18), end=at(1, 18), label="Skiurlaub"))
        warning = PlanningWarning(code="thermal_not_planned", message="Room temperature is old.")
        monkeypatch.setattr(
            EnergyManagement, "_ohmrakel42_solution", SimpleNamespace(warnings=[warning])
        )

        body = TestClient(app).get("/v1/prediction/overview").json()

        assert body["heat"]["zones"] == []
        assert body["heat"]["absences"]["active"]["label"] == "Skiurlaub"
        assert body["heat"]["absences"]["active"]["end"] == ms(at(1, 18))
        assert body["heat"]["absences"]["next"] is None
        assert {
            "section": "heat",
            "code": "thermal_not_planned",
            "message": "Room temperature is old.",
        } in body["notes"]

    @pytest.mark.asyncio
    async def test_the_window_can_be_chosen(self, eos_config: ConfigEOS) -> None:
        response = TestClient(app).get(
            "/v1/prediction/overview", params={"past_days": 2, "future_days": 1}
        )

        body = response.json()
        assert (body["start"], body["end"]) == (ms(at(-2, 0)), ms(at(2, 0)))

    @pytest.mark.parametrize(
        "params",
        [{"past_days": 0}, {"past_days": 15}, {"future_days": 0}, {"future_days": 8}],
    )
    def test_a_window_out_of_range_is_refused(self, params: dict[str, int]) -> None:
        response = TestClient(app).get("/v1/prediction/overview", params=params)

        assert response.status_code == 422
