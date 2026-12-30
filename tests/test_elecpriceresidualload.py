# ruff: noqa: S101

"""Tests of the residual-load electricity price provider without network access."""

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import joblib
import numpy as np
import pandas as pd
import pytest

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.prediction import elecpriceresidualloadcore as core
from akkudoktoreos.prediction import elecpriceresidualloaddata as data
from akkudoktoreos.prediction import elecpricerevision as revision
from akkudoktoreos.prediction import elecpricerevisionlive as revision_live
from akkudoktoreos.prediction.elecprice import (
    ElecPriceCommonSettings,
    elecprice_provider_ids,
)
from akkudoktoreos.prediction.elecpriceenergycharts import EnergyChartsElecPrice
from akkudoktoreos.prediction.elecpriceresidualload import ElecPriceResidualLoad
from akkudoktoreos.prediction.elecpriceresidualloadengine import (
    ForecastOutcome,
    ResidualLoadEngine,
)
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")


@pytest.fixture
def smard_recording() -> dict[str, Any]:
    """Recorded SMARD index and weekly chunk (day-ahead price DE-LU, first 72 hours)."""
    return json.loads(
        DIR_TESTDATA.joinpath("elecpriceresidualload_smard.json").read_text(encoding="utf-8")
    )


@pytest.fixture
def provider(config_eos: ConfigEOS) -> ElecPriceResidualLoad:
    """Configure and return the residual-load provider singleton."""
    config_eos.elecprice = ElecPriceCommonSettings(provider="ElecPriceResidualLoad")
    get_ems().set_start_datetime(to_datetime("2026-11-23 00:00:00", in_timezone="Europe/Berlin"))
    provider = ElecPriceResidualLoad()
    provider.highest_orig_datetime = None
    assert provider.enabled()
    provider._db_reset_state()
    return provider


def test_provider_id_is_registered() -> None:
    """The provider id is valid for the configuration without a prediction instance."""
    assert ElecPriceResidualLoad.provider_id() == "ElecPriceResidualLoad"
    assert "ElecPriceResidualLoad" in elecprice_provider_ids()


def test_production_config_value_is_accepted() -> None:
    """The production configuration (provider only, no own settings) validates."""
    settings = ElecPriceCommonSettings.model_validate(
        {"provider": "ElecPriceResidualLoad", "smard": {"region": "DE-LU"}}
    )
    assert settings.provider == "ElecPriceResidualLoad"


def test_price_is_known_from_13_local_the_day_before() -> None:
    """Day-ahead prices of a local day are known at 13:00 local time of the previous day."""
    hours = pd.DatetimeIndex(["2026-11-24T00:00Z", "2026-11-24T22:00Z"])  # 01:00 and 23:00 CET
    available = core.price_available_at(hours)
    assert list(available) == [pd.Timestamp("2026-11-23T12:00Z")] * 2


@pytest.mark.parametrize(
    ("day", "expected_hours", "first_utc", "issue_utc"),
    [
        ("2026-03-29", 23, "2026-03-28T23:00Z", "2026-03-29T11:00Z"),
        ("2026-10-25", 25, "2026-10-24T22:00Z", "2026-10-25T12:00Z"),
        ("2026-11-23", 24, "2026-11-22T23:00Z", "2026-11-23T12:00Z"),
    ],
)
def test_local_day_hours_follow_daylight_saving(
    day: str, expected_hours: int, first_utc: str, issue_utc: str
) -> None:
    """A local day has 23, 24 or 25 hours."""
    date = to_datetime(day, in_timezone="Europe/Berlin").date()
    slots = core.local_day_hours(date)
    assert len(slots) == expected_hours
    assert slots[0] == pd.Timestamp(first_utc)
    assert slots.is_unique
    assert core.issue_time(date) == pd.Timestamp(issue_utc)
    assert revision.hours(day).equals(slots)
    persisted_slots = pd.to_datetime([slot.isoformat() for slot in slots], utc=True)
    assert persisted_slots.equals(slots)


class TestRevisionHours:
    """Verify the market day selected from pandas-compatible inputs."""

    @pytest.mark.parametrize(
        "day",
        [
            "10/25/2026",
            "2026-10-25T00:00:00+09:00",
            "2026-10-25T23:30:00-05:00",
            "20261025T233000-0500",
            "2026-10-25t23:30:00-05:00",
            "2026/10/25 23:30:00-05:00",
            " 2026-10-25T23:30:00-05:00 ",
        ],
    )
    def test_preserves_written_date_for_the_repeated_hour(self, day: str) -> None:
        """Select Berlin's 25-hour day even when an offset crosses midnight."""
        slots = revision.hours(day)

        assert len(slots) == 25
        assert slots[0] == pd.Timestamp("2026-10-24T22:00Z")
        assert slots[-1] == pd.Timestamp("2026-10-25T22:00Z")
        assert slots.is_unique


def test_german_holidays_include_moveable_feasts() -> None:
    """Easter-dependent holidays are derived."""
    holidays = core.german_holidays(2026)
    assert to_datetime("2026-04-03", in_timezone="UTC").date() in holidays  # Good Friday
    assert to_datetime("2026-12-25", in_timezone="UTC").date() in holidays


def test_known_hourly_price_keeps_only_complete_hours(provider: ElecPriceResidualLoad) -> None:
    """Quarter-hour prices become hourly means in ct/kWh, an incomplete last hour is dropped."""
    index = pd.date_range("2026-11-23T10:00Z", periods=6, freq="15min")  # 10:00 .. 11:15
    raw_wh = pd.Series([0.0001] * 4 + [0.0003, 0.0003], index=index)  # EUR/Wh
    hourly = provider._known_hourly_ct(raw_wh)
    assert list(hourly.index) == [pd.Timestamp("2026-11-23T10:00Z")]
    assert hourly.iloc[0] == pytest.approx(10.0)


def test_last_complete_local_day(provider: ElecPriceResidualLoad) -> None:
    """The latest local day with all hours known is found, a partial day is skipped."""
    complete_day = to_datetime("2026-11-22", in_timezone="Europe/Berlin").date()
    partial_day = to_datetime("2026-11-23", in_timezone="Europe/Berlin").date()
    complete = core.local_day_hours(complete_day)
    partial = core.local_day_hours(partial_day)[:10]
    hourly = pd.Series(8.0, index=complete.append(partial))
    assert provider._last_complete_local_day(hourly) == complete_day
    assert provider._last_complete_local_day(hourly.iloc[0:0]) is None


def test_fetch_smard_series_from_recorded_response(smard_recording: dict[str, Any]) -> None:
    """The weekly SMARD chunks are combined into an hourly float series."""
    calls: list[str] = []

    def getter(url: str, params: dict[str, str] | None = None) -> bytes:
        calls.append(url)
        if url.endswith("index_hour.json"):
            return json.dumps(smard_recording["index"]).encode()
        return json.dumps(smard_recording["chunk"]).encode()

    since = pd.Timestamp(smard_recording["chunk"]["series"][0][0], unit="ms", tz="UTC")
    series = data.fetch_smard_series(getter, "price_eur_mwh", since)

    assert len(calls) == 2
    assert series.index.is_monotonic_increasing
    assert isinstance(series.index, pd.DatetimeIndex)
    assert series.index.tz is not None
    assert series.dtype == float
    assert series.iloc[0] == pytest.approx(smard_recording["chunk"]["series"][0][1])


def test_parse_weather_returns_all_lead_frames() -> None:
    """An Open-Meteo previous-runs response is split into one frame per lead day."""
    times = pd.date_range("2026-11-20", periods=3, freq="1h", tz="UTC").strftime("%Y-%m-%dT%H:%M")
    entries = []
    for _ in core.WEATHER_POINTS:
        hourly: dict[str, Any] = {"time": list(times)}
        for lead in core.WEATHER_LEADS:
            for variable in core.WEATHER_VARS:
                hourly[f"{variable}_previous_day{lead}"] = [1.0, 2.0, 3.0]
        entries.append({"hourly": hourly})
    frames = data.parse_weather(json.dumps(entries).encode())
    assert set(frames) == set(core.WEATHER_LEADS)
    for frame in frames.values():
        assert list(frame.columns) == core.weather_columns()
        assert len(frame) == 3

    with pytest.raises(ValueError, match="locations"):
        data.parse_weather(json.dumps(entries[:1]).encode())


def test_fetch_error_falls_back_to_smard(provider: ElecPriceResidualLoad) -> None:
    """Without usable Energy-Charts data the SMARD result is returned unchanged."""
    smard = EnergyChartsElecPrice(
        unix_seconds=[1_795_000_000],
        price=[80.0],
        license_info="SMARD",
        unit="EUR/MWh",
        deprecated=False,
    )
    with (
        patch(
            "akkudoktoreos.prediction.elecpriceresidualload.ElecPriceSMARD._request_forecast",
            return_value=smard,
        ),
        patch(
            "akkudoktoreos.prediction.elecpriceresidualload.ElecPriceEnergyCharts._request_forecast",
            side_effect=ValueError("down"),
        ),
    ):
        assert provider._request_forecast(start_date="2026-11-23") is smard


@pytest.mark.asyncio
async def test_model_prices_replace_extrapolation_and_uncertainty_is_written(
    provider: ElecPriceResidualLoad, tmp_path: Path
) -> None:
    """Model prices are stored for the missing days and the quantile file is written."""
    hours = core.local_day_hours(to_datetime("2026-11-24", in_timezone="Europe/Berlin").date())
    point = pd.Series(7.5, index=hours)
    quantiles = np.tile(np.array([[6.0], [7.0], [7.5], [8.0], [9.0]]), (1, len(hours)))
    outcome = ForecastOutcome(
        forecast=core.DayForecast(
            day=to_datetime("2026-11-22", in_timezone="Europe/Berlin").date(),
            point=point,
            resid_hat=pd.Series(0.0, index=hours),
            offset=0.5,
            anchor_hours=24,
        ),
        quantiles=quantiles,
        uncertainty_reason=None,
        model_month=to_datetime("2026-11-01", in_timezone="Europe/Berlin").date(),
        calibration=None,
        revision=None,
    )

    class StubEngine:
        """Return a known forecast in place of fitting models or fetching data."""

        def forecast(
            self, day: dt.date, known: pd.Series, today: dt.date
        ) -> tuple[ForecastOutcome, str]:
            """Provide the stub forecast for this test."""
            return outcome, "ok"

    provider.config.general.data_folder_path = tmp_path
    known = pd.Series(
        0.00008, index=pd.date_range("2026-11-22T23:00Z", "2026-11-23T22:45Z", freq="15min")
    )
    await provider.key_from_series("elecprice_marketprice_raw_wh", known)
    provider.highest_orig_datetime = to_datetime("2026-11-24 00:00:00", in_timezone="Europe/Berlin")

    with patch(
        "akkudoktoreos.prediction.elecpriceresidualload.get_engine", return_value=StubEngine()
    ):
        await provider._apply_model()

    stored = await provider.key_to_raw_series(
        key="elecprice_marketprice_raw_wh",
        start_datetime=to_datetime("2026-11-24 00:00:00", in_timezone="Europe/Berlin"),
        end_datetime=to_datetime("2026-11-24 23:59:00", in_timezone="Europe/Berlin"),
    )
    assert len(stored) >= len(hours)
    np.testing.assert_allclose(stored.to_numpy(), 7.5e-5)  # 7.5 ct/kWh in EUR/Wh
    written = json.loads((tmp_path / "elecprice_residualload" / "uncertainty.json").read_text())
    assert written["provider"] == "ElecPriceResidualLoad"
    assert written["unit"] == "ct/kWh"
    assert written["model_basis"] == core.BASIS_VERSION
    assert len(written["hours_utc"]) == len(hours)
    assert set(written["quantiles"]) == {"0.1", "0.25", "0.5", "0.75", "0.9"}


PREVIOUS_BASIS = "pv_nonnegative_u3_tail_load_error_v2"


class TestPriceBasisMigration:
    """Keep compatible fits and reject derived data from the earlier forecast basis."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("basis_matches", [False, True])
    async def test_stale_sidecar_is_retired_before_an_ets_only_update(
        self, provider: ElecPriceResidualLoad, tmp_path: Path, basis_matches: bool
    ) -> None:
        """Do not publish old-model data when the provider can only deliver ETS."""
        provider.config.general.data_folder_path = tmp_path
        folder = tmp_path / "elecprice_residualload"
        folder.mkdir()
        sidecar = folder / "uncertainty.json"
        basis = core.BASIS_VERSION if basis_matches else PREVIOUS_BASIS
        sidecar.write_text(json.dumps({"model_basis": basis}), encoding="utf-8")

        with (
            patch(
                "akkudoktoreos.prediction.elecpriceresidualload.ElecPriceSMARD._update_data",
                new_callable=AsyncMock,
            ),
            patch.object(type(provider), "_apply_model", new_callable=AsyncMock),
        ):
            await provider._update_data()

        assert sidecar.exists() is basis_matches

    def test_existing_installation_reuses_monthly_fit_and_rebuilds_history(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rebuild errors once from the new model while retaining unmodified Stage A weights."""
        local_day = to_datetime("2026-11-25", in_timezone="Europe/Berlin").date()
        month = core.month_start(local_day)
        engine = ResidualLoadEngine(tmp_path)
        month_file = engine._models_path(month)
        saved_model = {(month, core.WEATHER_LEADS[0], core.STAGE_A_TARGETS[0]): "known fit"}
        joblib.dump(saved_model, month_file)
        compatible_fit = month_file.read_bytes()

        sentinel = {"2026-11-17": {"day": "2026-11-17", "n": {}, "old_errors": True}}
        previous_history = {"basis_version": PREVIOUS_BASIS, "records": sentinel}
        old_history = tmp_path / f"error_records_{PREVIOUS_BASIS}.json"
        old_history.write_text(json.dumps(previous_history), encoding="utf-8")
        history = tmp_path / f"error_records_{core.BASIS_VERSION}.json"
        history.write_text(json.dumps(sentinel), encoding="utf-8")

        hrs = core.local_day_hours(local_day)
        base_prices = pd.Series(10.0, index=hrs)
        actuals = pd.DataFrame(25_000.0, index=hrs, columns=core.STAGE_A_TARGETS)
        inputs = core.Inputs(base_prices, actuals, {})
        monkeypatch.setattr(core, "WINDOW_DAYS", 7)
        monkeypatch.setattr(data.DataCache, "update_smard", lambda *args: actuals)
        monkeypatch.setattr(data.DataCache, "update_weather", lambda *args: {})
        monkeypatch.setattr(data, "to_inputs", lambda *args: inputs)
        monkeypatch.setattr(
            core,
            "forecast_day",
            lambda *args: core.DayForecast(args[1].day, base_prices, base_prices, 0.0, 24),
        )
        monkeypatch.setattr(
            core,
            "error_record",
            lambda inputs, curve, fc: {"day": fc.day.isoformat(), "n": {}},
        )
        with patch.object(core.StageA, "train_month", side_effect=AssertionError("retrained")):
            engine.run_once(local_day)
            assert engine.stage_a.export_month(month) == saved_model
            assert engine.records == {
                day: {"day": day, "n": {}} for day in ("2026-11-17", "2026-11-18")
            }
            assert json.loads(history.read_text(encoding="utf-8")) == {
                "basis_version": core.BASIS_VERSION,
                "records": engine.records,
            }

            warm = ResidualLoadEngine(tmp_path)
            with patch.object(core, "error_record", side_effect=AssertionError("rebuilt again")):
                warm.run_once(local_day)
            assert warm.records == engine.records

        assert month_file.read_bytes() == compatible_fit
        assert json.loads(old_history.read_text(encoding="utf-8")) == previous_history

    @pytest.mark.parametrize("suffix", ["", "_sklearn_1.9.1"])
    def test_incompatible_monthly_fit_is_left_for_older_installations(
        self, tmp_path: Path, suffix: str
    ) -> None:
        """Ignore cached fits from an earlier scikit-learn version."""
        month = to_datetime("2026-11-01", in_timezone="Europe/Berlin").date()
        old_fit = tmp_path / f"stage_a_{month:%Y-%m}{suffix}.joblib"
        model = {(month, core.WEATHER_LEADS[0], core.STAGE_A_TARGETS[0]): "old fit"}
        joblib.dump(model, old_fit)
        engine = ResidualLoadEngine(tmp_path)

        assert not engine._load_models(month)
        assert old_fit.is_file()

    def test_stale_calibration_policy_and_samples_are_ignored(self, tmp_path: Path) -> None:
        """Start a fresh raw archive even if old calibration is copied to the new path."""
        basis = PREVIOUS_BASIS
        prior_archive = {"schema_version": 1, "basis_version": basis, "entries": {"old": {}}}
        archive = tmp_path / f"calibration_raw_{core.BASIS_VERSION}.json"
        archive.write_text(json.dumps(prior_archive), encoding="utf-8")
        policy = tmp_path / f"calibration_policy_{core.BASIS_VERSION}.json"
        policy.write_text(
            json.dumps({"basis_version": basis, "mode": "additive", "window_days": 60}),
            encoding="utf-8",
        )
        raw_issue = to_datetime("2026-11-24T13:00:00+01:00", in_timezone="Europe/Berlin")
        day = raw_issue.date()
        quantile_days = [
            core.local_day_hours(day + to_duration((n, 0, 0, 0))) for n in core.TARGET_DAYS
        ]
        hrs = quantile_days[0].append(quantile_days[1:])
        price = pd.Series(10.0, index=hrs)
        forecast = core.DayForecast(day, price, price, 0.0, 24)
        inputs = core.Inputs(price, pd.DataFrame(index=hrs), {})
        quantiles = np.full((len(core.QUANTILES), len(hrs)), 10.0)
        engine = ResidualLoadEngine(tmp_path, clock=lambda: pd.Timestamp(raw_issue))
        engine._load_disk()

        output, diagnostic = engine._calibrate(quantiles, inputs, forecast, core.month_start(day))

        np.testing.assert_array_equal(output, quantiles)
        assert diagnostic == {"status": "unconfigured", "basis_version": core.BASIS_VERSION}
        written = json.loads(archive.read_text(encoding="utf-8"))
        assert written["basis_version"] == core.BASIS_VERSION
        assert set(written["entries"]) == {"2026-11-24"}


class TestRevisionBasisMigration:
    """Verify initial observation and activation of a compatible weekly fit."""

    @pytest.fixture
    def model(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ResidualLoadEngine:
        """Provide scalar forecasts and a deterministic price curve for weekly correction."""
        engine = ResidualLoadEngine(tmp_path)

        def fake_stage(k: core.Knowledge, inputs: core.Inputs, month: dt.date) -> pd.DataFrame:
            frames = [
                pd.DataFrame(
                    {
                        "n": n,
                        "resid_mw": 20_000.0,
                        "load_mw": 30_000.0,
                        "wind_on_mw": 5000.0,
                        "wind_off_mw": 3000.0,
                        "pv_mw": 2000.0,
                    },
                    index=k.target_hours(n),
                )
                for n in (1, *core.TARGET_DAYS)
            ]
            return pd.concat(frames)

        monkeypatch.setattr(engine.stage_a, "predict", fake_stage)
        monkeypatch.setattr(
            engine.curve, "price_from_resid", lambda inputs, day, resid: resid / 2000.0
        )
        return engine

    def issue(
        self, model: ResidualLoadEngine, date: str, adjustment_ct: list[float] | None = None
    ) -> tuple[core.DayForecast, np.ndarray | None, dict[str, Any]]:
        """Issue the stub baseline on a real Berlin market grid."""
        clock = to_datetime(f"{date}T13:00:00+01:00", in_timezone="Europe/Berlin")
        day = clock.date()
        model.clock = lambda: pd.Timestamp(clock).tz_convert("UTC")
        d1 = pd.Series(12.0, index=core.local_day_hours(day + to_duration("1 day")))
        inputs = core.Inputs(d1, pd.DataFrame(index=d1.index), {})
        knowledge = core.build_knowledge(inputs, day)
        hrs = knowledge.all_target_hours()
        adjustment = pd.Series(adjustment_ct, index=hrs) if adjustment_ct is not None else None
        result = core.DayForecast(
            day,
            pd.Series(10.0, index=hrs),
            pd.Series(20_000.0, index=hrs),
            0.0,
            24,
            adjustment=adjustment,
        )
        return revision_live.correct(
            model,
            inputs,
            knowledge,
            core.month_start(day),
            d1,
            result,
            np.full((5, len(hrs)), 10.0),
        )

    @pytest.mark.parametrize(
        ("basis", "expected"),
        [
            (None, "missing_weekly_fit"),
            (PREVIOUS_BASIS, "incompatible_weekly_fit"),
            (core.BASIS_VERSION, "invalid_weekly_fit"),
        ],
    )
    def test_records_first_issue_without_a_valid_fit_then_uses_new_weights_next_day(
        self, model: ResidualLoadEngine, basis: str | None, expected: str
    ) -> None:
        """Keep old forecasts and coefficients out of the active revision path."""
        old_folder = model.folder / f"revision_{PREVIOUS_BASIS}"
        old_folder.mkdir()
        old_weights = {"week": "2026-11-23", "models": {}, "basis_version": PREVIOUS_BASIS}
        filename = "weights-2026-11-23.json"
        (old_folder / filename).write_text(json.dumps(old_weights), encoding="utf-8")
        (old_folder / "issue-2026-11-24.json").write_text("{}", encoding="utf-8")
        folder = model.folder / revision.REVISION_DIRECTORY
        folder.mkdir()
        fitfile = folder / filename
        if basis is not None:
            fitfile.write_text(
                json.dumps({**old_weights, "basis_version": basis}), encoding="utf-8"
            )
        baseline, _, meta = self.issue(model, "2026-11-24")
        assert baseline.point.eq(10.0).all()
        assert meta["status"] == expected

        archive = folder / "issue-2026-11-24.json"
        first_observed = archive.read_bytes()
        issue = json.loads(first_observed)
        assert issue["basis_version"] == core.BASIS_VERSION
        assert issue["raw"]["point"] == issue["corrected"] == [10.0] * 96
        assert issue["anchor_adjustment_ct"] == [0.0] * 96
        assert issue["d1"]["actual"] == [12.0] * 24
        fit = {
            "week": "2026-11-23",
            "basis_version": core.BASIS_VERSION,
            "models": {
                "2": {"half": {"intercept": 4.0, "coef": [0.0] * len(revision.FEATURES["half"])}}
            },
        }
        fitfile.write_text(json.dumps(fit), encoding="utf-8")
        same_day, _, _ = self.issue(model, "2026-11-24")
        assert same_day.point.eq(10.0).all()
        assert archive.read_bytes() == first_observed

        adjustment_ct = [0.24, 1.37] * 48
        corrected, quantiles, meta = self.issue(model, "2026-11-25", adjustment_ct)
        assert meta["status"] == "revision"
        assert meta["had_previous"] is True
        assert corrected.point.iloc[:24].eq(12.0).all()
        assert corrected.point.iloc[24:].eq(10.0).all()
        assert quantiles is not None
        np.testing.assert_array_equal(quantiles[0], corrected.point.to_numpy())
        corrected_archive = json.loads(
            (folder / "issue-2026-11-25.json").read_text(encoding="utf-8")
        )
        assert corrected_archive["anchor_adjustment_ct"] == adjustment_ct
        assert json.loads((old_folder / filename).read_text(encoding="utf-8")) == old_weights

    def test_existing_issue_from_an_old_basis_is_never_served(
        self, model: ResidualLoadEngine
    ) -> None:
        """Do not apply an older corrected price array copied into the active directory."""
        folder = model.folder / revision.REVISION_DIRECTORY
        folder.mkdir()
        old_issue = {
            "issue": "2026-11-24",
            "basis_version": PREVIOUS_BASIS,
            "status": "revision",
            "corrected": [99.0] * 96,
        }
        path = folder / "issue-2026-11-24.json"
        path.write_text(json.dumps(old_issue), encoding="utf-8")

        forecast, _, diagnostic = self.issue(model, "2026-11-24")

        assert forecast.point.eq(10.0).all()
        assert diagnostic["status"] == "incompatible_issue"
        assert json.loads(path.read_text(encoding="utf-8")) == old_issue


# --------------------------------------------------------------------------------------------
# Upper branch of the price curve (scarcity)
# --------------------------------------------------------------------------------------------
MONDAY = to_datetime("2025-06-02", in_timezone=core.TZ_LOCAL).date()


@pytest.fixture(scope="module")
def tail_inputs() -> core.Inputs:
    """Synthetic hourly history (2024-01-01 .. 2025-06-01): the price rises convexly with the residual load."""
    index = pd.date_range("2024-01-01", "2025-06-01 23:00", freq="1h", tz="UTC")
    rng = np.random.default_rng(0)
    t = np.arange(len(index))
    resid_gw = (
        38.0
        + 9.0 * np.sin(2 * np.pi * t / (24 * 7))
        + 6.0 * np.sin(2 * np.pi * t / 24)
        + rng.normal(0, 2.0, len(t))
    )
    price = (
        6.0 + 0.2 * np.maximum(resid_gw - 30.0, 0.0) + 0.05 * np.maximum(resid_gw - 45.0, 0.0) ** 2
    )
    price = price + rng.normal(0, 0.5, len(t))
    meas = pd.DataFrame(
        {"load_mw": resid_gw * 1000.0, "wind_on_mw": 0.0, "wind_off_mw": 0.0, "pv_mw": 0.0},
        index=index,
    )
    return core.Inputs(price=pd.Series(price, index=index), meas=meas, weather={})


def _curve_grid(low: float, high: float) -> pd.DataFrame:
    """Every hour of the day, working day and weekend, residual load ``low`` .. ``high`` GW in 0.5 GW steps."""
    grid = np.arange(low, high + 0.25, 0.5)
    frames = [
        pd.DataFrame({"resid_gw": grid, "hour": hour, "weekend": weekend})
        for hour in range(24)
        for weekend in (0.0, 1.0)
    ]
    return pd.concat(frames, ignore_index=True)


def _exp_history(growth: float) -> tuple[pd.Series, pd.Series, dt.date]:
    """Hourly history of 61 weeks, the last week after the Monday: residual load 40 GW + exponential tail, price 10 ct/kWh * exp(growth * (r - 40 GW))."""
    index = pd.date_range("2024-01-01", "2025-03-02 23:00", freq="1h", tz="UTC")
    rng = np.random.default_rng(1)
    resid_gw = 40.0 + rng.exponential(3.0, len(index))
    price = 10.0 * np.exp(growth * (resid_gw - 40.0))
    return (
        pd.Series(resid_gw * 1000.0, index=index),
        pd.Series(price, index=index),
        to_datetime("2025-02-24", in_timezone=core.TZ_LOCAL).date(),
    )


class _StubStageA(core.StageA):
    """Stage A replacement: a fixed residual load for D+1 (n = 1) and the target days."""

    def __init__(self, day: dt.date) -> None:
        hours = core.local_day_hours(day + to_duration((1, 0, 0, 0)))
        n = [1] * len(hours)
        for target in core.TARGET_DAYS:
            target_hours = core.local_day_hours(day + to_duration((target, 0, 0, 0)))
            hours = pd.DatetimeIndex(hours.append(target_hours))
            n += [target] * len(target_hours)
        resid_gw = (
            30.0 + 36.0 * np.linspace(0.0, 1.0, len(hours)) ** 2
        )  # up to 66 GW, above the knee
        self.frame = pd.DataFrame({"resid_mw": resid_gw * 1000.0, "n": n}, index=hours)
        self.frame.loc[self.frame["n"] == 1, "resid_mw"] = np.linspace(35.0, 62.0, 24) * 1000.0

    def predict(
        self,
        k: core.Knowledge,
        inputs: core.Inputs | None = None,
        auto_train: bool = False,
        month: dt.date | None = None,
    ) -> pd.DataFrame:
        return self.frame


# --------------------------------------------------------------------------------------------
# Anchor from normal hours
# --------------------------------------------------------------------------------------------
ANCHOR_DAY = to_datetime("2025-05-20", in_timezone=core.TZ_LOCAL).date()
THRESHOLD_MW = 50_000.0


def _anchor_case(
    d1_resid_gw: np.ndarray,
    diff: np.ndarray,
    target_resid_gw: np.ndarray | None = None,
) -> tuple[core.Knowledge, pd.DataFrame, pd.Series, pd.Series]:
    """Knowledge, stage A frame, curve price of the target hours and curve forecast of D+1 with a known price offset ``diff`` per D+1 hour.

    The curve forecast of D+1 is 10 ct/kWh, the known D+1 price is ``10 + diff``; the target hours get 20 ct/kWh.
    """
    inputs = _anchor_inputs()
    k = core.build_knowledge(inputs, ANCHOR_DAY)
    h1 = core.local_day_hours(ANCHOR_DAY + to_duration((1, 0, 0, 0)))
    price = k.price.copy()
    price.loc[h1] = 10.0 + diff
    k = replace(k, price=price)
    frame = _StubStageA(ANCHOR_DAY).frame.copy()
    frame.loc[frame["n"] == 1, "resid_mw"] = d1_resid_gw * 1000.0
    if target_resid_gw is not None:
        frame.loc[frame["n"] >= 2, "resid_mw"] = target_resid_gw * 1000.0
    base = pd.Series(20.0, index=k.all_target_hours())
    return k, frame, base, pd.Series(10.0, index=h1)


def _anchor_inputs() -> core.Inputs:
    index = pd.date_range("2025-04-01", "2025-06-01 23:00", freq="1h", tz="UTC")
    meas = pd.DataFrame(
        {"load_mw": 40_000.0, "wind_on_mw": 0.0, "wind_off_mw": 0.0, "pv_mw": 0.0}, index=index
    )
    return core.Inputs(price=pd.Series(10.0, index=index), meas=meas, weather={})


def _damping(n_hours: int = 24) -> np.ndarray:
    return np.concatenate([[core.DAMPING[n]] * n_hours for n in core.TARGET_DAYS])


def test_anchor_normal_defaults_and_switch_off() -> None:
    """The rule has named defaults; switching it off leaves the curve without threshold."""
    assert core.ANCHOR_NORMAL_QUANTILE == 0.95
    assert core.ANCHOR_NORMAL_MIN_HOURS == 6
    assert core.PriceCurve().anchor_normal_quantile == core.ANCHOR_NORMAL_QUANTILE
    assert core.PriceCurve(anchor_normal_quantile=None).anchor_normal_quantile is None


def test_anchor_threshold_is_the_quantile_of_the_learning_window(tail_inputs) -> None:
    """The threshold is the quantile of the residual load of the rows the curve learns from; none when switched off."""
    day = to_datetime("2025-05-30", in_timezone=core.TZ_LOCAL).date()
    curve = core.PriceCurve()
    meas = tail_inputs.meas
    start = core.local_midnight_utc(
        core.week_start(day) - to_duration((7 * core.CURVE_WEEKS, 0, 0, 0))
    )
    cutoff = core.issue_time(core.week_start(day))
    known = meas[np.asarray(core.measurement_available_at(meas.index) <= cutoff)]
    window = known[known.index >= start]
    resid = window["load_mw"] - window["wind_on_mw"] - window["wind_off_mw"] - window["pv_mw"]
    quantile = core.ANCHOR_NORMAL_QUANTILE
    assert quantile is not None
    assert curve.anchor_threshold(tail_inputs, day) == pytest.approx(
        float(np.quantile(resid.to_numpy(), quantile)), abs=1e-9
    )
    assert core.PriceCurve(anchor_normal_quantile=None).anchor_threshold(tail_inputs, day) is None
    # no curve for the week (no history): no threshold
    empty = core.Inputs(
        price=tail_inputs.price.iloc[:0], meas=tail_inputs.meas.iloc[:0], weather={}
    )
    assert core.PriceCurve().anchor_threshold(empty, day) is None


def test_anchor_without_threshold_is_the_previous_behaviour() -> None:
    """Without threshold every target hour gets the damped offset over all hours, bit for bit as before."""
    diff = np.linspace(-2.0, 20.0, 24)
    k, frame, base, d1 = _anchor_case(np.linspace(35.0, 62.0, 24), diff)
    fc = core.anchor_forecast(k, frame, base, d1)
    offset = float(diff.mean())
    np.testing.assert_array_equal(fc.point.to_numpy(), base.to_numpy() + _damping() * offset)
    assert fc.offset == offset
    assert fc.anchor_hours == 24
    assert fc.offset_normal == offset
    assert fc.anchor_hours_normal == 24
    assert fc.threshold_mw is None
    assert fc.adjustment is not None
    np.testing.assert_array_equal(fc.adjustment.to_numpy(), _damping() * offset)
    # old call shape: positional arguments only
    again = core.anchor_forecast(k, frame, base, d1, None)
    pd.testing.assert_series_equal(again.point, fc.point)


def test_anchor_switched_off_curve_gives_the_previous_forecast(tail_inputs) -> None:
    """``PriceCurve(anchor_normal_quantile=None)`` makes ``forecast_day`` equal to the call without threshold."""
    day = to_datetime("2025-05-30", in_timezone=core.TZ_LOCAL).date()
    knowledge = core.build_knowledge(tail_inputs, day)
    stage_a = _StubStageA(day)
    curve = core.PriceCurve(anchor_normal_quantile=None)
    fc = core.forecast_day(tail_inputs, knowledge, stage_a, curve)
    assert fc.threshold_mw is None
    sa = stage_a.frame
    p = curve.price_from_resid(tail_inputs, day, sa["resid_mw"])
    d1 = curve.price_from_resid(tail_inputs, day, sa.loc[sa["n"] == 1, "resid_mw"], tail=False)
    old = core.anchor_forecast(knowledge, sa, p[sa["n"] >= 2], d1)
    pd.testing.assert_series_equal(fc.point, old.point)
    assert fc.offset == old.offset
    on = core.forecast_day(tail_inputs, knowledge, stage_a, core.PriceCurve())
    assert on.threshold_mw == pytest.approx(core.PriceCurve().anchor_threshold(tail_inputs, day))
    assert on.offset == fc.offset  # ``offset`` keeps its meaning: all D+1 hours


def test_anchor_with_only_normal_hours_has_one_offset() -> None:
    """When every D+1 hour is below the threshold both offsets are equal and the forecast is unchanged."""
    diff = np.linspace(-2.0, 20.0, 24)
    k, frame, base, d1 = _anchor_case(np.linspace(30.0, 49.0, 24), diff)
    plain = core.anchor_forecast(k, frame, base, d1)
    fc = core.anchor_forecast(k, frame, base, d1, threshold_mw=THRESHOLD_MW)
    assert fc.offset_normal == fc.offset == plain.offset
    assert fc.anchor_hours_normal == 24
    assert fc.threshold_mw == THRESHOLD_MW
    np.testing.assert_array_equal(fc.point.to_numpy(), plain.point.to_numpy())


def test_scarcity_hours_of_d1_do_not_change_the_normal_offset() -> None:
    """Hours of D+1 from the threshold on move the offset over all hours, not the offset of normal hours."""
    resid = np.concatenate([np.linspace(30.0, 49.0, 18), np.linspace(55.0, 65.0, 6)])
    low = np.concatenate([np.full(18, 1.0), np.full(6, 3.0)])
    high = np.concatenate([np.full(18, 1.0), np.full(6, 25.0)])
    k1, frame1, base, d1 = _anchor_case(resid, low)
    k2, frame2, _, _ = _anchor_case(resid, high)
    fc1 = core.anchor_forecast(k1, frame1, base, d1, threshold_mw=THRESHOLD_MW)
    fc2 = core.anchor_forecast(k2, frame2, base, d1, threshold_mw=THRESHOLD_MW)
    assert fc1.anchor_hours_normal == fc2.anchor_hours_normal == 18
    assert fc1.offset_normal == fc2.offset_normal == pytest.approx(1.0)
    assert fc1.offset == pytest.approx((18 * 1.0 + 6 * 3.0) / 24)
    assert fc2.offset == pytest.approx((18 * 1.0 + 6 * 25.0) / 24)
    assert fc2.offset > fc1.offset


def test_target_hours_above_the_threshold_get_the_offset_over_all_hours() -> None:
    """Target hours below the threshold get the damped normal offset, from the threshold on the damped offset of all hours."""
    resid = np.concatenate([np.linspace(30.0, 49.0, 18), np.linspace(55.0, 65.0, 6)])
    diff = np.concatenate([np.full(18, 1.0), np.full(6, 25.0)])
    target = np.tile(np.concatenate([np.full(12, 40.0), [49.999, 50.0], np.full(10, 60.0)]), 4)
    k, frame, base, d1 = _anchor_case(resid, diff, target)
    fc = core.anchor_forecast(k, frame, base, d1, threshold_mw=THRESHOLD_MW)
    scarcity = target * 1000.0 >= THRESHOLD_MW
    assert scarcity.sum() == 4 * 11
    assert fc.offset_normal is not None
    assert fc.adjustment is not None
    expected = _damping() * np.where(scarcity, fc.offset, fc.offset_normal)
    np.testing.assert_array_equal(fc.adjustment.to_numpy(), expected)
    np.testing.assert_array_equal(fc.point.to_numpy(), base.to_numpy() + expected)
    assert fc.offset_normal == pytest.approx(1.0)
    assert fc.offset == pytest.approx(7.0)
    assert fc.point.to_numpy()[0] == pytest.approx(20.0 + 0.8 * 1.0)
    assert fc.point.to_numpy()[23] == pytest.approx(20.0 + 0.8 * 7.0)


@pytest.mark.parametrize(("normal_hours", "expect_offset"), [(5, 0.0), (6, 2.0)])
def test_fewer_than_six_normal_hours_give_a_zero_normal_offset(
    normal_hours: int, expect_offset: float
) -> None:
    """With fewer than ``ANCHOR_NORMAL_MIN_HOURS`` normal D+1 hours the normal offset is 0.0."""
    resid = np.concatenate([np.full(normal_hours, 40.0), np.full(24 - normal_hours, 60.0)])
    diff = np.concatenate([np.full(normal_hours, 2.0), np.full(24 - normal_hours, 10.0)])
    k, frame, base, d1 = _anchor_case(resid, diff)
    fc = core.anchor_forecast(k, frame, base, d1, threshold_mw=THRESHOLD_MW)
    assert fc.anchor_hours_normal == normal_hours
    assert fc.offset_normal == expect_offset
    assert fc.offset == pytest.approx((normal_hours * 2.0 + (24 - normal_hours) * 10.0) / 24)


def test_anchor_is_off_when_the_known_d1_hours_are_too_few() -> None:
    """With fewer than 20 known D+1 hours neither offset applies."""
    diff = np.full(24, 5.0)
    k, frame, base, d1 = _anchor_case(np.full(24, 40.0), diff)
    price = k.price.copy()
    price.loc[d1.index[:6]] = np.nan
    fc = core.anchor_forecast(replace(k, price=price), frame, base, d1, threshold_mw=THRESHOLD_MW)
    assert fc.anchor_hours == 18
    assert fc.offset == fc.offset_normal == 0.0
    np.testing.assert_array_equal(fc.point.to_numpy(), base.to_numpy())


def test_error_record_matches_the_hourly_adjustment() -> None:
    """The record of price errors uses the hourly adjustment: ``e_p = actual - curve(actual load) - adjustment``."""
    inputs = _anchor_inputs()
    inputs.meas.loc[:, "load_mw"] = 38_000.0 + 12_000.0 * np.sin(np.arange(len(inputs.meas)) / 5.0)
    inputs.price.loc[:] = 8.0 + 0.2 * np.maximum(inputs.meas["load_mw"] / 1000.0 - 30.0, 0.0)
    knowledge = core.build_knowledge(inputs, ANCHOR_DAY)
    stage_a = _StubStageA(ANCHOR_DAY)
    stage_a.frame["resid_mw"] = stage_a.frame["resid_mw"] * 0.0 + np.where(
        np.arange(len(stage_a.frame)) % 2 == 0, 42_000.0, 58_000.0
    )
    curve = core.PriceCurve()
    fc = core.forecast_day(inputs, knowledge, stage_a, curve)
    assert fc.threshold_mw is not None
    below = (fc.resid_hat < fc.threshold_mw).to_numpy()
    assert below.any()
    assert (~below).any()
    assert fc.offset_normal != fc.offset
    delta = fc.point - curve.price_from_resid(inputs, ANCHOR_DAY, fc.resid_hat)
    assert fc.adjustment is not None
    np.testing.assert_allclose(delta.to_numpy(), fc.adjustment.to_numpy(), atol=1e-9)
    rec = core.error_record(inputs, curve, fc)
    assert rec is not None
    idx = fc.point.index
    actual = inputs.meas.reindex(idx)
    act_resid = actual["load_mw"] - actual["wind_on_mw"] - actual["wind_off_mw"] - actual["pv_mw"]
    expected = (
        inputs.price.reindex(idx)
        - curve.price_from_resid(inputs, ANCHOR_DAY, act_resid)
        - fc.adjustment
    )
    got = np.concatenate([rec["n"][str(n)]["e_p"] for n in core.TARGET_DAYS])
    np.testing.assert_allclose(got, expected.to_numpy(), atol=1e-9)


# --------------------------------------------------------------------------------------------
# Load correction (persistent load error of the last known day)
# --------------------------------------------------------------------------------------------
class _LoadModel:
    """Stage A model stub: load 50 GW for every hour, independent of the features."""

    def __init__(self, value: float) -> None:
        self.value = value

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.full(len(X), self.value)


LOAD_DAY = to_datetime("2026-11-25", in_timezone=core.TZ_LOCAL).date()
LOAD_MONTH = to_datetime("2026-11-01", in_timezone=core.TZ_LOCAL).date()


def _load_stage_a(load_error_weight: Any = core.LOAD_ERROR_WEIGHT) -> core.StageA:
    """Stage A with constant stub models (load 50, wind on 5, wind off 2, pv 1 GW)."""
    stage_a = core.StageA(load_error_weight=load_error_weight)
    for lead in core.WEATHER_LEADS:
        for target, value in zip(core.STAGE_A_TARGETS, (50000.0, 5000.0, 2000.0, 1000.0)):
            stage_a.models[(LOAD_MONTH, lead, target)] = _LoadModel(value)
    return stage_a


def _load_knowledge(offset_mw: float = 0.0, drop_last_days: int = 0) -> core.Knowledge:
    """Knowledge of ``LOAD_DAY`` with measured load 50 GW + ``offset_mw`` in the last 24 known hours, 50 GW before."""
    index = pd.date_range("2026-10-01", "2026-11-30 23:00", freq="1h", tz="UTC")
    meas = pd.DataFrame(
        {"load_mw": 50000.0, "wind_on_mw": 5000.0, "wind_off_mw": 2000.0, "pv_mw": 1000.0},
        index=index,
    )
    weather = {
        lead: pd.DataFrame(1.0, index=index, columns=core.weather_columns())
        for lead in core.WEATHER_LEADS
    }
    inputs = core.Inputs(price=pd.Series(8.0, index=index), meas=meas, weather=weather)
    knowledge = core.build_knowledge(inputs, LOAD_DAY)
    if drop_last_days:
        knowledge.meas = knowledge.meas.iloc[: -24 * drop_last_days]
    last = knowledge.meas.index[-24:]
    knowledge.meas.loc[last, "load_mw"] += offset_mw
    return knowledge


def test_weather_lead_rule() -> None:
    """D+1 uses the three-day-old run, every other target day n the run K = n + 1."""
    assert [core.weather_lead(n) for n in (1, 2, 3, 4, 5)] == [3, 3, 4, 5, 6]


class TestTailCurve:
    """Upper price branch and day-ahead anchor."""

    def test_tail_defaults_and_switch_off(self, tail_inputs: core.Inputs) -> None:
        """The parameters have defaults; without a knee the curve is the plain tree as before."""
        assert core.CURVE_TAIL_KNEE_QUANTILE == 0.985
        assert core.CURVE_TAIL_BASE_QUANTILE == 0.95
        assert core.CURVE_TAIL_GROWTH_MAX == 0.15
        default = core.PriceCurve()
        assert default.tail_knee_quantile == core.CURVE_TAIL_KNEE_QUANTILE
        assert default.tail_base_quantile == core.CURVE_TAIL_BASE_QUANTILE
        assert isinstance(default.curve(tail_inputs, MONDAY), core.TailCurve)
        plain = core.PriceCurve(tail_knee_quantile=None).curve(tail_inputs, MONDAY)
        assert not isinstance(plain, core.TailCurve)

    def test_tail_curve_formula_with_stub_tree(self) -> None:
        """Above the knee the curve is max(tree, base * exp(intercept + growth * (r - knee))) without hour dependence."""

        class Plateau:
            def predict(self, X: pd.DataFrame) -> np.ndarray:
                # rises to 31 ct at 62 GW, then flat; a small hour term shows that the line ignores the hour
                return (
                    0.5 * np.minimum(X["resid_gw"].to_numpy(), 62.0) + 0.01 * X["hour"].to_numpy()
                )

        curve = core.TailCurve(Plateau(), knee_gw=60.0, base=30.0, intercept=0.1, growth=0.1)
        assert (curve.knee_gw, curve.base, curve.intercept, curve.growth) == (60.0, 30.0, 0.1, 0.1)
        r = np.array([55.0, 60.0, 61.0, 62.0, 70.0])
        for hour in (0, 18):
            frame = pd.DataFrame({"resid_gw": r, "hour": hour, "weekend": 0.0})
            tree = 0.5 * np.minimum(r, 62.0) + 0.01 * hour
            np.testing.assert_allclose(curve.predict_tree(frame), tree)
            line = 30.0 * np.exp(0.1 + 0.1 * (r - 60.0))
            expected = np.where(r > 60.0, np.maximum(tree, line), tree)
            np.testing.assert_allclose(curve.predict(frame), expected)
        # no growth: the tree stays; the line never lowers the tree
        flat = core.TailCurve(Plateau(), 60.0, 30.0, 0.1, 0.0)
        np.testing.assert_allclose(flat.predict(frame), tree)
        low = core.TailCurve(Plateau(), 60.0, 1.0, -3.0, 0.1)
        np.testing.assert_allclose(low.predict(frame), tree)

    def test_tail_curve_is_unchanged_below_the_knee(self, tail_inputs: core.Inputs) -> None:
        """Up to the knee the curve equals the plain tree."""
        new = core.PriceCurve().curve(tail_inputs, MONDAY)
        old = core.PriceCurve(tail_knee_quantile=None).curve(tail_inputs, MONDAY)
        assert isinstance(new, core.TailCurve)
        grid = _curve_grid(10.0, new.knee_gw)
        grid = grid[grid["resid_gw"] <= new.knee_gw]
        np.testing.assert_array_equal(new.predict(grid), old.predict(grid))
        np.testing.assert_array_equal(new.predict_tree(grid), old.predict(grid))

    def test_tail_curve_continues_above_the_knee_on_its_own_line(
        self, tail_inputs: core.Inputs
    ) -> None:
        """The plain tree is flat above the learned range, the new curve follows its own line from the knee."""
        new = core.PriceCurve().curve(tail_inputs, MONDAY)
        old = core.PriceCurve(tail_knee_quantile=None).curve(tail_inputs, MONDAY)
        assert 0.0 < new.growth <= core.CURVE_TAIL_GROWTH_MAX
        assert new.base > 0.0
        knee = new.knee_gw
        at = lambda curve, r: curve.predict(
            pd.DataFrame({"resid_gw": [r], "hour": [18], "weekend": [0.0]})
        )[0]  # noqa: E731
        top = knee + 40.0
        assert at(old, top) == pytest.approx(at(old, knee + 20.0))  # flat: the defect
        for distance in (5.0, 20.0, 40.0):
            line = new.base * np.exp(new.intercept + new.growth * distance)
            assert at(new, knee + distance) >= line - 1e-9
            assert at(new, knee + distance) >= at(old, knee + distance) - 1e-9
        # far above the knee the line dominates the flat tree: the value is exact
        assert at(new, top) == pytest.approx(new.base * np.exp(new.intercept + new.growth * 40.0))

    @pytest.mark.parametrize("knee_quantile", [0.985, 0.95])
    def test_tail_curve_is_monotone_and_never_below_the_tree(
        self, tail_inputs: core.Inputs, knee_quantile: float
    ) -> None:
        """Monotone in the residual load for every hour and weekday type; nowhere below the plain tree."""
        new = core.PriceCurve(tail_knee_quantile=knee_quantile).curve(tail_inputs, MONDAY)
        old = core.PriceCurve(tail_knee_quantile=None).curve(tail_inputs, MONDAY)
        grid = _curve_grid(20.0, 90.0)
        features = grid.copy()
        grid["new"] = new.predict(features)
        grid["old"] = old.predict(features)
        assert (grid["new"] >= grid["old"] - 1e-9).all()
        for _, group in grid.groupby(["hour", "weekend"]):
            assert (np.diff(group.sort_values("resid_gw")["new"].to_numpy()) >= -1e-9).all()

    def test_tail_line_needs_history(self, tail_inputs: core.Inputs) -> None:
        """No line without a usable history, and no negative growth for a falling price/load relation."""
        meas = tail_inputs.meas
        resid = meas["load_mw"] - meas["wind_on_mw"] - meas["wind_off_mw"] - meas["pv_mw"]
        knee_q, base_q = core.CURVE_TAIL_KNEE_QUANTILE, core.CURVE_TAIL_BASE_QUANTILE
        assert knee_q is not None
        assert core.tail_line(
            resid.iloc[:200], tail_inputs.price.iloc[:200], MONDAY, knee_q, base_q
        ) == (0.0, 0.0)
        assert core.tail_line(
            resid.iloc[:0], tail_inputs.price.iloc[:0], MONDAY, knee_q, base_q
        ) == (
            0.0,
            0.0,
        )
        inverted = pd.Series(30.0 - 0.2 * (resid.to_numpy() / 1000.0), index=resid.index).clip(
            lower=5.0
        )
        assert core.tail_line(resid, inverted, MONDAY, knee_q, base_q)[1] == 0.0

    def test_tail_line_recovers_known_values(self) -> None:
        """On an exactly exponential price/load relation growth and intercept are the analytic ones."""
        growth = 0.08
        resid, price, w0 = _exp_history(growth)
        intercept, estimate = core.tail_line(resid, price, w0, 0.985, 0.95)
        assert estimate == pytest.approx(growth, rel=0.1)
        # y = growth * (x + knee - median of the base band): quantiles of the exponential load (scale 3 GW)
        knee = 40.0 + 3.0 * np.log(1.0 / 0.015)
        band_median = 40.0 + 3.0 * np.log(1.0 / 0.0325)
        assert intercept == pytest.approx(growth * (knee - band_median), abs=0.05)
        # only knowledge before the Monday counts: a later, wildly different price does not change the result
        later = price.copy()
        later.loc[later.index >= core.local_midnight_utc(w0)] = 1.0e3
        assert core.tail_line(resid, later, w0, 0.985, 0.95) == (intercept, estimate)

    def test_tail_line_is_capped(self) -> None:
        """A steeper relation than the safety limit gives exactly the limit."""
        resid, price, w0 = _exp_history(0.4)
        assert core.tail_line(resid, price, w0, 0.985, 0.95)[1] == core.CURVE_TAIL_GROWTH_MAX

    def test_knee_base_definition(self) -> None:
        """Knee is the knee quantile, base price the median price between the base quantile and the knee."""
        r = np.arange(1000.0)
        price = np.where(r >= 950.0, 10.0, 1.0) + 0.0 * r
        knee_base = core._knee_base(r, price, 0.985, 0.95)
        assert knee_base is not None
        knee, base = knee_base
        assert knee == pytest.approx(984.015)
        assert base == 10.0
        assert core._knee_base(r[:100], price[:100], 0.985, 0.95) is None  # band of 5 hours only
        assert core._knee_base(r, 0.0 * price, 0.985, 0.95) is None  # base price not positive

    def test_anchor_offset_and_hours_below_the_knee_ignore_the_tail(
        self, tail_inputs: core.Inputs
    ) -> None:
        """The branch never moves the anchor offset nor any hour at or below the knee; it only lifts hours above it."""
        day = to_datetime("2025-05-30", in_timezone=core.TZ_LOCAL).date()
        knowledge = core.build_knowledge(tail_inputs, day)
        stage_a = _StubStageA(day)
        with_tail = core.PriceCurve(anchor_normal_quantile=None)  # one offset for every hour
        without = core.PriceCurve(tail_knee_quantile=None, anchor_normal_quantile=None)
        tail_curve = with_tail.curve(tail_inputs, day)
        assert isinstance(tail_curve, core.TailCurve)
        fc_tail = core.forecast_day(tail_inputs, knowledge, stage_a, with_tail)
        fc_plain = core.forecast_day(tail_inputs, knowledge, stage_a, without)
        # the anchor offset is identical although D+1 reaches above the knee
        d1 = stage_a.frame.loc[stage_a.frame["n"] == 1, "resid_mw"]
        assert (d1 / 1000.0 > tail_curve.knee_gw).any()
        assert fc_tail.offset == fc_plain.offset
        assert fc_tail.anchor_hours == fc_plain.anchor_hours
        resid_gw = fc_tail.resid_hat / 1000.0
        below = (resid_gw <= tail_curve.knee_gw).to_numpy()
        above = (resid_gw > tail_curve.knee_gw).to_numpy()
        assert below.any()
        assert above.any()
        np.testing.assert_array_equal(
            fc_tail.point.to_numpy()[below], fc_plain.point.to_numpy()[below]
        )
        assert (fc_tail.point.to_numpy()[above] >= fc_plain.point.to_numpy()[above]).all()
        # the error records stay consistent: forecast minus the curve at the forecast residual load is the damped offset
        delta = fc_tail.point - with_tail.price_from_resid(tail_inputs, day, fc_tail.resid_hat)
        damping = np.concatenate([[core.DAMPING[n]] * 24 for n in core.TARGET_DAYS])
        np.testing.assert_allclose(delta.to_numpy(), damping * fc_tail.offset, atol=1e-9)
        # tail=False is the plain tree
        r = stage_a.frame["resid_mw"]
        np.testing.assert_array_equal(
            with_tail.price_from_resid(tail_inputs, day, r, tail=False).to_numpy(),
            without.price_from_resid(tail_inputs, day, r).to_numpy(),
        )


class TestLoadCorrection:
    """Recent load-error correction and its fallbacks."""

    def test_load_correction_off_gives_the_plain_forecast(self) -> None:
        """``load_error_weight=None`` leaves the load forecast untouched, a shifted measurement does not matter."""
        plain = _load_stage_a(None).predict(_load_knowledge(0.0), month=LOAD_MONTH)
        shifted = _load_stage_a(None).predict(_load_knowledge(3000.0), month=LOAD_MONTH)
        pd.testing.assert_frame_equal(plain, shifted)
        assert plain.attrs["load_error_mw"] == 0.0
        np.testing.assert_array_equal(plain["load_mw"].to_numpy(), 50000.0)

    def test_load_correction_shifts_load_and_residual_load_by_weight_times_error(self) -> None:
        """A load measurement 2 GW above the model for the last day shifts each target day by weight * 2 GW."""
        base = _load_stage_a().predict(_load_knowledge(0.0), month=LOAD_MONTH)
        corrected = _load_stage_a().predict(_load_knowledge(2000.0), month=LOAD_MONTH)
        assert corrected.attrs["load_error_mw"] == pytest.approx(2000.0)
        assert base.attrs["load_error_mw"] == 0.0
        for n, weight in core.LOAD_ERROR_WEIGHT.items():
            rows = corrected["n"] == n
            assert rows.any()
            np.testing.assert_allclose(
                (corrected.loc[rows, "load_mw"] - base.loc[rows, "load_mw"]).to_numpy(),
                weight * 2000.0,
            )
            np.testing.assert_allclose(
                (corrected.loc[rows, "resid_mw"] - base.loc[rows, "resid_mw"]).to_numpy(),
                weight * 2000.0,
            )
        for target in ("wind_on_mw", "wind_off_mw", "pv_mw"):
            pd.testing.assert_series_equal(corrected[target], base[target])

    def test_load_correction_ignores_stale_or_sparse_measurements(self) -> None:
        """Without enough recent hours with a measurement there is no correction."""
        stage_a = _load_stage_a()
        # newest measured hour more than 48 h before the issue time
        stale = _load_knowledge(2000.0, drop_last_days=3)
        assert stage_a.load_error(stale, LOAD_MONTH) == 0.0
        # only 19 hours with a measurement are known
        few = _load_knowledge(2000.0)
        few.meas = few.meas.iloc[-19:]
        assert stage_a.load_error(few, LOAD_MONTH) == 0.0
        # no monthly model
        assert (
            stage_a.load_error(
                _load_knowledge(2000.0), to_datetime("2026-10-01", in_timezone=core.TZ_LOCAL).date()
            )
            == 0.0
        )
        forecast = stage_a.predict(stale, month=LOAD_MONTH)
        assert forecast.attrs["load_error_mw"] == 0.0
        np.testing.assert_array_equal(forecast["load_mw"].to_numpy(), 50000.0)

    def test_load_correction_is_limited(self) -> None:
        """The reference error is limited to the configured bound in both directions."""
        stage_a = _load_stage_a()
        assert stage_a.load_error(_load_knowledge(20000.0), LOAD_MONTH) == core.LOAD_ERROR_LIMIT_MW
        assert (
            stage_a.load_error(_load_knowledge(-20000.0), LOAD_MONTH) == -core.LOAD_ERROR_LIMIT_MW
        )
        forecast = stage_a.predict(_load_knowledge(20000.0), month=LOAD_MONTH)
        rows = forecast["n"] == 3
        np.testing.assert_allclose(
            forecast.loc[rows, "load_mw"].to_numpy(),
            50000.0 + core.LOAD_ERROR_WEIGHT[3] * core.LOAD_ERROR_LIMIT_MW,
        )


def test_a_month_is_available_once_all_its_models_are_trained(monkeypatch) -> None:
    """A forecast during the training keeps using the previous month."""
    month = dt.date(2026, 12, 1)
    stage_a = core.StageA()
    available = []

    class Model:
        def fit(self, _x: Any, _y: Any) -> "Model":
            available.append(stage_a.has_month(month))
            return self

    monkeypatch.setattr(core, "_gbm", Model)
    index = pd.date_range("2026-07-01", "2026-12-10", freq="1h", tz="UTC")
    inputs = core.Inputs(
        price=pd.Series(1.0, index),
        meas=pd.DataFrame(1.0, index, list(core.STAGE_A_TARGETS)),
        weather={
            lead: pd.DataFrame(1.0, index, core.weather_columns()) for lead in core.WEATHER_LEADS
        },
    )
    stage_a.train_month(inputs, month)
    assert available and not any(available)
    assert stage_a.has_month(month)
