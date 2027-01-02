from typing import Any
from unittest.mock import Mock, call

import pandas as pd
import pytest
import requests
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from akkudoktoreos.server.dash import prediction
from akkudoktoreos.server.dash.plan import ChartTimeAxis
from akkudoktoreos.utils.datetimeutil import to_datetime

PREDICTION_KEYS = [
    "pvforecast_ac_power",
    "elecprice_marketprice_kwh",
    "weather_relative_humidity",
    "weather_temp_air",
    "weather_ghi",
    "weather_dni",
    "weather_dhi",
    "loadforecast_power_w",
    "loadakkudoktor_std_power_w",
    "loadakkudoktor_mean_power_w",
]


@pytest.mark.parametrize("dark", [False, True])
def test_prediction_preserves_series_and_local_times_without_pandas_deprecations(monkeypatch, dark):
    # Across the autumn DST transition, two distinct instants share a local wall time.
    hours = pd.date_range("2026-10-25T00:30:00Z", periods=3, freq="h")
    quarters = pd.date_range("2026-10-25T00:30:00Z", periods=12, freq="15min")
    values = [1.0, 2.0, 3.0]
    quarter_values = [value for value in values for _ in range(4)]
    config = {"general": {"timezone": "Europe/Berlin"}}
    keys = []

    def get(url, **kwargs):
        if url.endswith("/v1/config"):
            return Mock(json=lambda: config)
        if url.endswith("/v1/prediction/keys"):
            return Mock(json=lambda: PREDICTION_KEYS)
        if url.endswith("/v1/health"):
            return Mock(json=lambda: {"energy-management": {"start_datetime": str(hours[0])}})
        assert url.endswith("/v1/prediction/series")
        keys.append(kwargs["params"]["key"])
        raw = kwargs["params"]["processing"] == "raw"
        data = zip(hours, values) if raw else zip(quarters, quarter_values)
        return Mock(
            json=lambda: {
                "data": {time.isoformat(): value for time, value in data},
                "dtype": "float64",
                "tz": "UTC",
            }
        )

    monkeypatch.setattr(prediction.requests, "get", get)
    plots = []
    for name in (
        "PVForecast",
        "ElectricityPriceForecast",
        "LoadForecast",
        "WeatherTempAirHumidityForecast",
        "WeatherIrradianceForecast",
    ):
        plot = Mock(return_value=name)
        monkeypatch.setattr(prediction, name, plot)
        plots.append(plot)
    grid = Mock(return_value="prediction grid")
    monkeypatch.setattr(prediction, "Grid", grid)

    assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", dark))

    expected = pd.DataFrame(
        {
            # The axis goes on without a jump, so the repeated hour has its own place.
            "date_time": pd.date_range("2026-10-25T02:30", periods=12, freq="15min"),
            **{key: quarter_values for key in keys},
        }
    )
    assert len(keys) == 10
    for plot in plots:
        plot.assert_called_once()
        actual, actual_config, time_axis, actual_dark = plot.call_args.args
        pd.testing.assert_frame_equal(actual, expected, check_index_type=False)
        assert actual_config == config
        assert time_axis.timezone == "Europe/Berlin"
        assert time_axis.label(actual["date_time"].iloc[-1]) == "25.10. 04:15 +01:00"
        assert actual_dark is dark
    names = [plot.return_value for plot in plots]
    assert grid.call_args_list == [call(*names[:3], cols_max=2), call(*names[3:], cols_max=2)]


class TestAvailablePredictionSeries:
    @pytest.fixture(autouse=True)
    def dashboard(self, monkeypatch):
        self.config: dict = {
            "general": {"timezone": "Europe/Berlin"},
            "prediction": {"hours": 48},
            "load": {
                "provider": "LoadImport",
                "loadakkudoktor": {"loadakkudoktor_year_energy_kwh": 4000},
            },
            "pvforecast": {"provider": "PVForecastImport"},
            "elecprice": {"provider": "ElecPriceImport"},
            "weather": {"provider": "WeatherImport"},
        }
        self.available = PREDICTION_KEYS[:-2]
        self.requested: list[str] = []
        self.failures: dict[str, int] = {}
        self.empty_keys: set[str] = set()
        self.null_keys: set[str] = set()
        self.keys_status = 200
        self.health_status = 200
        self.start: str | None = "2026-10-30T00:00:00+00:00"
        self.stored: dict[str, dict[str, float | None]] = {}
        self.params: dict[str, dict[str, str]] = {}

        def response(payload, status=200):
            result = Mock(status_code=status, json=lambda: payload)
            if status >= 400:
                result.raise_for_status.side_effect = requests.HTTPError(
                    str(status), response=result
                )
            return result

        def get(url, **kwargs):
            if url.endswith("/v1/config"):
                return response(self.config)
            if url.endswith("/v1/prediction/keys"):
                if self.keys_status != 200:
                    return response({"detail": "Cannot list keys"}, self.keys_status)
                return response(self.available)
            if url.endswith("/v1/health"):
                health = {"energy-management": {"start_datetime": self.start}}
                return response(health, self.health_status)
            assert url.endswith("/v1/prediction/series")
            key = kwargs["params"]["key"]
            self.requested.append(key)
            self.params[key] = kwargs["params"]
            assert key in self.available
            if key in self.failures:
                return response({"detail": f"Cannot retrieve {key}"}, self.failures[key])
            if key in self.stored:
                window = [
                    pd.Timestamp(self.params[key].get(name, default))
                    for name, default in (
                        ("start_datetime", "2000-01-01T00:00Z"),
                        ("end_datetime", "2100-01-01T00:00Z"),
                    )
                ]
                stored = {
                    time: value
                    for time, value in self.stored[key].items()
                    if window[0] <= pd.Timestamp(time) < window[1]
                }
                return response({"data": stored, "dtype": "float64", "tz": "UTC"})
            values = (
                {}
                if key in self.empty_keys
                else {
                    "2026-10-30T00:00:00Z": None if key in self.null_keys else 100.0,
                    "2026-10-30T00:15:00Z": None if key in self.null_keys else 200.0,
                }
            )
            return response({"data": values, "dtype": "float64", "tz": "UTC"})

        monkeypatch.setattr(prediction.requests, "get", get)
        # Keep real Bokeh plotting: missing columns must not be hidden by plot mocks.
        monkeypatch.setattr(prediction, "Bokeh", lambda plot: plot)
        self.grid = Mock(return_value="prediction grid")
        self.error = Mock(return_value="prediction error")
        self.message = Mock(return_value="prediction message")
        monkeypatch.setattr(prediction, "Grid", self.grid)
        monkeypatch.setattr(prediction, "Error", self.error)
        monkeypatch.setattr(prediction, "P", self.message)

    def test_loadimport_preserves_all_five_charts_without_optional_statistics(self) -> None:
        details = to_xml(prediction._details("http://localhost:8503", False))
        assert "prediction grid" in details
        assert (
            "PVForecastImport" in details
            and "LoadImport" in details
            and "ElecPriceImport" in details
        )
        assert self.requested == PREDICTION_KEYS[:-2]
        assert [len(grid.args) for grid in self.grid.call_args_list] == [3, 2]
        self.error.assert_not_called()

    @pytest.mark.parametrize("provider", ["LoadAkkudoktor", "LoadAkkudoktorAdjusted"])
    def test_akkudoktor_statistics_are_preserved(self, provider):
        self.config["load"]["provider"] = provider
        self.available = PREDICTION_KEYS
        assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", False))
        load = self.grid.call_args_list[0].args[-1]
        assert [renderer.glyph.y for renderer in load.renderers] == [
            "loadforecast_power_w",
            "loadakkudoktor_mean_power_w",
            "loadakkudoktor_std_power_w",
        ]
        assert "stddev" in load.extra_y_ranges
        if provider == "LoadAkkudoktorAdjusted":
            assert "4000 kWh" in load.title.text

    @pytest.mark.parametrize(
        "optional_key",
        ["loadakkudoktor_mean_power_w", "loadakkudoktor_std_power_w"],
    )
    def test_optional_statistics_can_be_available_independently(self, optional_key):
        self.available = [*PREDICTION_KEYS[:-2], optional_key]
        assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", False))
        load = self.grid.call_args_list[0].args[-1]
        assert [renderer.glyph.y for renderer in load.renderers] == [
            "loadforecast_power_w",
            optional_key,
        ]
        assert ("stddev" in load.extra_y_ranges) == optional_key.endswith("std_power_w")

    def test_series_disappearing_after_key_discovery_does_not_abort_other_charts(self):
        self.available = PREDICTION_KEYS
        self.failures = {
            "weather_ghi": 404,
            "loadakkudoktor_std_power_w": 404,
        }
        assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", False))
        assert self.requested == PREDICTION_KEYS
        entire, weather = (grid.args for grid in self.grid.call_args_list)
        assert len(entire) == 3 and len(weather) == 1
        assert "stddev" not in entire[-1].extra_y_ranges
        self.error.assert_not_called()

    @pytest.mark.parametrize("status", [400, 500])
    def test_other_http_errors_remain_visible(self, status):
        self.failures = {"weather_temp_air": status}
        assert "prediction error" in to_xml(prediction._details("http://localhost:8503", False))
        assert "Cannot retrieve weather_temp_air" in self.error.call_args.args[0]
        self.grid.assert_not_called()

    def test_key_discovery_errors_remain_visible(self):
        self.keys_status = 500
        assert "prediction error" in to_xml(prediction._details("http://localhost:8503", False))
        assert "Cannot list keys" in self.error.call_args.args[0]
        assert self.requested == []

    def test_the_charts_of_the_entire_forecast_have_the_same_period(self) -> None:
        """The older weather is not part of these charts."""
        times = pd.date_range("2026-10-30", periods=5, freq="h")
        frame = pd.DataFrame(
            {
                "date_time": times,
                "pvforecast_ac_power": [None, 1.0, 1.0, 1.0, 1.0],
                "elecprice_marketprice_kwh": [None, 1.0, 1.0, None, None],
                "loadforecast_power_w": [None, 1.0, 1.0, 1.0, None],
                "weather_ghi": [1.0] * 5,
            }
        )
        time_axis = ChartTimeAxis.from_times(frame["date_time"], "UTC")
        for forecast in (
            prediction.PVForecast,
            prediction.ElectricityPriceForecast,
            prediction.LoadForecast,
        ):
            period = forecast(frame, self.config, time_axis, False).x_range
            assert period.start == pd.Timestamp("2026-10-30T00:45")
            assert period.end == pd.Timestamp("2026-10-30T04:15")

    @pytest.mark.parametrize(
        ("zone", "label"),
        [
            ("Europe/Berlin", "Grid purchase price [EUR/kWh]"),
            ("Europe/Zurich", "Grid purchase price [CHF/kWh]"),
            ("UTC", "Price [Amt./kWh]"),
        ],
    )
    def test_the_price_axis_names_the_price_and_the_currency(self, zone: str, label: str) -> None:
        times = pd.date_range("2026-10-30", periods=2, freq="h")
        frame = pd.DataFrame({"date_time": times, "elecprice_marketprice_kwh": [0.1, 0.2]})
        time_axis = ChartTimeAxis.from_times(frame["date_time"], zone)
        chart = prediction.ElectricityPriceForecast(frame, self.config, time_axis, False)
        assert chart.yaxis[0].axis_label == label
        assert chart.legend[0].items[0].label.value == "Grid purchase price"

    def test_hours_without_a_forecast_stay_empty(self) -> None:
        """EOS answers in UTC, and the first stored value may begin before the period."""
        self.start = "2026-10-30T00:15:00+00:00"
        self.available = ["pvforecast_ac_power", "elecprice_marketprice_kwh", "weather_ghi"]
        hours = pd.date_range("2026-10-30T00:00Z", periods=6, freq="h")
        self.stored = {
            "pvforecast_ac_power": {str(hours[i]): float(i) for i in (0, 1, 2, 5)},
            "elecprice_marketprice_kwh": {str(hour): 0.3 for hour in hours},
            "weather_ghi": {str(hours[1]): 1.0},
        }
        prediction._details("http://localhost:8503", False)
        pv, price = self.grid.call_args_list[0].args
        shown = pd.DataFrame(pv.renderers[0].data_source.data).set_index("date_time")
        power = shown["pvforecast_ac_power"]
        assert power.index[0] == pd.Timestamp("2026-10-30T01:15")
        assert power[:"2026-10-30T03:45"].tolist() == [0.0] * 3 + [1.0] * 4 + [2.0] * 4
        assert power["2026-10-30T04:00":"2026-10-30T05:45"].isna().all()
        assert power["2026-10-30T06:00":].tolist() == [5.0] * 4
        assert pv.xaxis[0].axis_label == "Datetime\n[localtime Europe/Berlin]"
        assert price.yaxis[0].axis_label == "Grid purchase price [EUR/kWh]"
        params = self.params["pvforecast_ac_power"]
        assert params["processing"] == "raw"
        assert params["start_datetime"] == "2026-10-29T18:15:00+00:00"
        assert params["end_datetime"] == "2026-11-01T06:15:00+00:00"
        assert self.params["weather_ghi"]["processing"] == "resampled"

    @pytest.mark.parametrize(
        ("zone", "start", "hours", "end"),
        [
            ("Europe/Berlin", "2026-10-24T12:15:00+02:00", 48, "2026-10-26T12:15:00+01:00"),
            ("Europe/Berlin", "2027-03-27T12:15:00+01:00", 48, "2027-03-29T12:15:00+02:00"),
            # The repeated hour in autumn
            ("Europe/Berlin", "2026-10-25T02:30:00+02:00", 24, "2026-10-26T02:30:00+01:00"),
            # EOS does not correct a change by half an hour
            ("Australia/Lord_Howe", "2026-10-03T12:15+10:30", 24, "2026-10-04T12:45+11:00"),
            # Without an end
            ("Europe/Berlin", "2026-10-30T12:15:00+01:00", 0, None),
            ("Europe/Berlin", "2026-10-30T12:15:00+01:00", None, None),
        ],
    )
    def test_the_period_is_the_one_of_eos(
        self, zone: str, start: str, hours: int | None, end: str | None
    ) -> None:
        self.start = start
        self.config["general"]["timezone"] = zone
        self.config["prediction"]["hours"] = hours
        period = prediction._forecast_period("http://localhost:8503", self.config)
        assert period == (pd.Timestamp(start), None if end is None else pd.Timestamp(end))
        prediction._details("http://localhost:8503", False)
        params = self.params["pvforecast_ac_power"]
        assert "start_datetime" in params and ("end_datetime" in params) == (end is not None)

    @pytest.mark.parametrize("change", ["hours first", "quarter-hours first"])
    def test_a_new_time_grid_at_the_edge_of_the_period_is_no_gap(self, change: str) -> None:
        """EOS tells a new grid from a gap by the values around it, also outside the period."""
        self.start, end = "2026-10-30T12:15:00+00:00", "2026-11-01T12:15:00+00:00"
        switch, freqs = {
            "hours first": ("2026-10-30T14:00Z", ("h", "15min")),
            "quarter-hours first": ("2026-11-01T10:00Z", ("15min", "h")),
        }[change]
        times = pd.date_range("2026-10-30T00:00Z", switch, freq=freqs[0], inclusive="left").append(
            pd.date_range(switch, "2026-11-02T00:00Z", freq=freqs[1])
        )
        self.available = ["pvforecast_ac_power"]
        self.stored = {"pvforecast_ac_power": {str(time): 1.0 for time in times}}
        prediction._details("http://localhost:8503", False)
        data = self.grid.call_args_list[0].args[0].renderers[0].data_source.data
        expected = pd.date_range(self.start, end, freq="15min", inclusive="left")
        assert list(pd.to_datetime(data["date_time"])) == list(
            expected.tz_convert("Europe/Berlin").tz_localize(None)
        )
        assert not pd.isna(data["pvforecast_ac_power"]).any()

    def test_a_failed_health_request_does_not_hide_the_forecast(self) -> None:
        self.health_status = 500
        prediction._details("http://localhost:8503", False)
        assert len(self.grid.call_args_list[0].args) == 3
        assert "start_datetime" not in self.params["pvforecast_ac_power"]

    def test_the_entire_forecast_without_the_start_of_the_period_and_a_location(self) -> None:
        self.start = None
        del self.config["general"]
        prediction._details("http://localhost:8503", False)
        assert "start_datetime" not in self.params["pvforecast_ac_power"]
        chart = self.grid.call_args_list[0].args[0]
        assert chart.xaxis[0].axis_label == "Datetime\n[localtime UTC]"
        assert chart.renderers[0].data_source.data["date_time"][0] == pd.Timestamp("2026-10-30")

    @pytest.mark.parametrize(
        ("minutes", "period", "expected"),
        [
            # Finer values: the first one of each quarter-hour
            ([0, 5, 10, 15, 20, 25], (None, None), {0: 0, 15: 15}),
            # Values off the quarter-hours do not get lost
            ([7, 22], (None, None), {0: 7, 15: 7, 30: 22}),
            # The grid changes from quarter-hours to hours, as the planner reads it
            (
                [0, 15, *range(60, 420, 60)],
                (None, None),
                {0: 0, 15: 15, 30: 15, 45: 15} | {m: m // 60 * 60 for m in range(60, 420, 15)},
            ),
            # A period that starts later, also after the last value
            ([0, 60], (75, None), {75: 60, 90: 60, 105: 60}),
            ([0, 60], (120, None), {}),
            # A period that ends earlier
            ([0, 60], (30, 75), {30: 0, 45: 0, 60: 60}),
            # A single value counts for an hour
            ([0], (None, None), {0: 0, 15: 0, 30: 0, 45: 0}),
        ],
    )
    def test_stored_values_per_quarter_hour(
        self,
        minutes: list[int],
        period: tuple[int | None, int | None],
        expected: dict[int, int],
    ) -> None:
        day = pd.Timestamp("2026-10-30", tz="UTC")
        index = pd.DatetimeIndex([day + pd.Timedelta(minutes=m) for m in minutes])
        shown = prediction._quarter_hours(
            pd.Series([float(m) for m in minutes], index=index),
            *(None if edge is None else day + pd.Timedelta(minutes=edge) for edge in period),
        )
        offsets = [(time - day) // pd.Timedelta(minutes=1) for time in shown.index]
        assert dict(zip(offsets, shown.tolist())) == expected

    def test_unavailable_charts_are_skipped(self):
        self.available = ["loadforecast_power_w", "loadakkudoktor_mean_power_w"]
        assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", False))
        assert len(self.grid.call_args.args) == 1
        assert self.grid.call_args.args[0].title.text == "Load Prediction\n(LoadImport)"
        assert self.grid.call_args.args[0].below[-1] is self.grid.call_args.args[0].legend[0]

    @pytest.mark.parametrize("scenario", ["no_keys", "empty", "null", "disappeared"])
    def test_no_usable_series_shows_a_message(self, scenario):
        self.available = ["loadforecast_power_w", "loadakkudoktor_mean_power_w"]
        if scenario == "no_keys":
            self.available = []
        elif scenario == "empty":
            self.empty_keys = {"loadforecast_power_w"}
        elif scenario == "null":
            self.null_keys = {"loadforecast_power_w"}
        else:
            self.failures = {"loadforecast_power_w": 404}
        assert "prediction message" in to_xml(prediction._details("http://localhost:8503", False))
        self.message.assert_called_once_with("No prediction data available.", cls="text-center")
        self.grid.assert_not_called()
        self.error.assert_not_called()

    def test_empty_statistics_do_not_create_an_invalid_axis(self):
        self.available = PREDICTION_KEYS
        self.null_keys = set(PREDICTION_KEYS[-2:])
        assert "prediction grid" in to_xml(prediction._details("http://localhost:8503", False))
        load = self.grid.call_args_list[0].args[-1]
        assert [renderer.glyph.y for renderer in load.renderers] == ["loadforecast_power_w"]
        assert "stddev" not in load.extra_y_ranges


class TestPrediction:
    @pytest.mark.parametrize("overview_status", [200, 500, None])
    def test_the_entire_forecast_can_be_shown(
        self, monkeypatch: pytest.MonkeyPatch, overview_status: int | None
    ) -> None:
        """People choose the prediction hours on purpose, so no day of them may be missing.

        The page only has the place of the charts. The details bring them when they are needed.
        """
        start = to_datetime("2026-05-01", in_timezone="Europe/Berlin")
        times = [start.add(hours=hour) for hour in range(10 * 24)]
        answers: dict[str, Any] = {
            "overview": {
                "timezone": "Europe/Berlin",
                "today": start.int_timestamp * 1000,
                "generated_at": start.int_timestamp * 1000,
            },
            "config": {
                "general": {"timezone": "Europe/Berlin"},
                **{key: {"provider": key} for key in ("pvforecast", "load", "elecprice")},
            },
            "health": {"energy-management": {"start_datetime": str(start)}},
            "keys": ["pvforecast_ac_power", "loadforecast_power_w", "elecprice_marketprice_kwh"],
            "series": {
                "data": {str(time): 1.0 for time in times},
                "dtype": "float64",
                "tz": "Europe/Berlin",
            },
        }

        def get(url: str, **kwargs: object) -> Mock | requests.Response:
            asked.append(url.split("/")[-1])
            if url.endswith("/overview") and overview_status != 200:
                if overview_status is None:
                    raise requests.ConnectionError("Connection reset by peer")
                failed = requests.Response()
                failed.status_code = overview_status
                return failed
            return Mock(status_code=200, json=lambda: answers[url.split("/")[-1]])

        asked: list[str] = []
        monkeypatch.setattr(prediction.requests, "get", get)
        draw = Mock(side_effect=lambda plot: plot.title.text)
        monkeypatch.setattr(prediction, "Bokeh", draw)
        page = BeautifulSoup(to_xml(prediction.Prediction("localhost", 8503)), "html.parser")

        if overview_status is None:
            # EOS may be offline: the page asks right away instead of repeating the error.
            assert "Can not retrieve predictions" in page.text
            assert draw.call_count == 3
            assert all(call.args[0].title.text in page.text for call in draw.call_args_list)
            return
        assert asked == ["overview"]
        details = page.select_one("details[hx-get='/eosdash/prediction/details']")
        assert details is not None
        if overview_status == 200:
            assert page.select(".prediction-days label")[2].text.strip() == "Entire forecast"
            assert page.select_one("[data-forecast-day='2'][hidden] > #prediction-entire")
            assert "load[" not in details["hx-trigger"]
            assert not details.has_attr("open")
        else:
            assert "Can not retrieve predictions" in page.text
            assert page.select_one("#prediction-entire")
            assert "load[" in details["hx-trigger"]
            assert details.has_attr("open")
        answer = to_xml(prediction.PredictionDetails("localhost", 8503))
        entire = BeautifulSoup(answer, "html.parser").select_one(
            "#prediction-entire[hx-swap-oob='innerHTML']"
        )
        assert entire is not None
        assert draw.call_count == 3
        for chart in (drawn.args[0] for drawn in draw.call_args_list):
            assert chart.title.text in entire.text
            shown = chart.renderers[0].data_source.data["date_time"]
            assert len(shown) == 960 and pd.Timestamp(shown[-1]) == pd.Timestamp("2026-05-10T23:45")

    @pytest.mark.parametrize("missing", [False, True])
    def test_mixed_intervals_within_a_day(
        self, monkeypatch: pytest.MonkeyPatch, missing: bool
    ) -> None:
        day = to_datetime("2026-10-24", in_timezone="Europe/Berlin")
        start = day.int_timestamp * 1000
        quarter = 900_000
        quarters = [*range(48), *range(48, 96, 4)]
        if missing:
            quarters.remove(20)
        overview: dict[str, Any] = {
            "timezone": "Europe/Berlin",
            "today": start,
            "generated_at": start + 57 * quarter,
            "load": {
                "forecast": [[start + q * quarter, 400] for q in quarters],
                "daily": [{"day": start, "forecast_kwh": 9.6, "complete": True}],
            },
            "price": {
                "price": [[start + q * quarter, 10] for q in [*range(-14, 2, 4), *range(2, 96)]]
            },
        }
        if missing:
            overview["load"]["forecast"][0][1] = -300
        render = Mock(wraps=prediction.components)
        monkeypatch.setattr(prediction, "components", render)
        panel = BeautifulSoup(to_xml(prediction._day(overview, day, False)), "html.parser")
        assert (render.call_args.args[0][1].y_range.start <= -300) == missing
        if missing:
            assert "Incomplete (23.75/24 h)" in panel.text
        else:
            assert "9.60 kWh" in panel.text and "partial" not in panel.text
            assert "Incomplete" not in panel.text
        assert panel.select("[data-reading]")[2].text == "400 W"

    @pytest.mark.parametrize(("date", "hours"), [("2026-03-29", 23), ("2026-10-25", 25)])
    def test_local_days_and_coverage(
        self, monkeypatch: pytest.MonkeyPatch, date: str, hours: int
    ) -> None:
        zone = "Europe/Berlin"
        start = to_datetime(date, in_timezone=zone).int_timestamp * 1000
        tomorrow = start + hours * 3600000
        points = [[start + i * 3600000, i] for i in range(hours + 1)]
        overview = {
            "timezone": zone,
            "today": start,
            "generated_at": start + 4 * 3_600_000 + 60_000,
            "pv": {
                "forecast": [[start - 900_000, 0], *points],
                "daily": [
                    {"day": start, "forecast_kwh": 23.45, "complete": True},
                    {"day": tomorrow, "forecast_kwh": 0, "complete": False},
                ],
            },
            "load": None,
            "price": {"unit": "ct/kWh", "price": points[:4] + points[5:hours]},
        }

        def get(url: str, **kwargs: object) -> Mock:
            # The page must not wait for the details, which it loads when they are opened
            assert url.endswith("/overview")
            return Mock(json=lambda: overview)

        monkeypatch.setattr(prediction.requests, "get", get)
        render = Mock(wraps=prediction.components)
        monkeypatch.setattr(prediction, "components", render)
        page = to_xml(prediction.Prediction("localhost", 8503))
        assert "Today" in page and "Tomorrow" in page
        details = BeautifulSoup(page, "html.parser").select_one("details[hx-get]")
        assert details is not None
        assert details["hx-get"] == "/eosdash/prediction/details"
        assert "23.45 kWh" in page and "0.00 kWh (partial)" in page
        today = render.call_args_list[0].args[0]
        assert today[0].x_range.start == start and today[0].x_range.end == tomorrow
        assert all(plot.x_range is today[0].x_range for plot in today)
        assert len(today[0].renderers[0].data_source.data["top"]) == hours
        assert today[0].y_range is today[1].y_range
        assert today[0].y_range.end >= hours - 1
        panels = BeautifulSoup(page, "html.parser").select("[data-forecast-day]")
        assert "PV power [W]" in panels[0].text
        assert "Grid purchase price [ct/kWh]" in panels[0].text
        assert f"Incomplete ({hours - 1}/{hours})" in panels[0].text
        assert "No data" in panels[1].text
        slider = panels[0].select_one("input[type=range]")
        assert slider is not None and slider["value"] == "4"
        assert [item.text for item in panels[0].select("[data-reading]")][1:] == [
            "4 W",
            "No data",
            "No data",
        ]
        assert any(
            gap.left == start + 4 * 3_600_000 and gap.right == start + 5 * 3_600_000
            for gap in today[2].select(type=prediction.BoxAnnotation)
        )

    @pytest.mark.parametrize(("date", "hours"), [("2026-09-05", (24, 23)), ("2026-09-06", (23, 24))])
    def test_the_clock_skips_midnight(
        self, monkeypatch: pytest.MonkeyPatch, date: str, hours: tuple[int, int]
    ) -> None:
        """In Santiago, 2026-09-06 starts at 01:00."""
        zone = "America/Santiago"
        noon = to_datetime(f"{date}T12:00:00", in_timezone=zone).int_timestamp * 1000
        today = noon - (hours[0] - 12) * 3_600_000
        tomorrow = today + hours[0] * 3_600_000
        overview = {
            "timezone": zone,
            "today": today,
            "generated_at": noon,
            "load": {
                "forecast": [[today + i * 3_600_000, 1000] for i in range(47)],
                "daily": [
                    {"day": day, "forecast_kwh": count, "complete": True}
                    for day, count in zip((today, tomorrow), hours)
                ],
            },
        }
        monkeypatch.setattr(
            prediction.requests,
            "get",
            lambda url, **kwargs: Mock(json=lambda: overview if url.endswith("/overview") else {}),
        )
        page = BeautifulSoup(to_xml(prediction.Prediction("localhost", 8503)), "html.parser")
        for panel, count in zip(page.select("[data-forecast-day]"), hours):
            assert f"{count}.00 kWh" in panel.text and "partial" not in panel.text

    def test_coverage_on_a_day_with_a_half_hour_clock_change(self) -> None:
        zone = "Australia/Lord_Howe"
        day = to_datetime("2026-10-04", in_timezone=zone)
        start = day.int_timestamp * 1000
        overview = {
            "timezone": zone,
            "today": start,
            "generated_at": start,
            "price": {"price": [[start + i * 3_600_000, 10] for i in range(23)]},
        }
        panel = BeautifulSoup(to_xml(prediction._day(overview, day, False)), "html.parser")
        assert "Incomplete (23/23.5 h)" in panel.text

    def test_hours_across_midnight_are_cut(self) -> None:
        """In Kathmandu, a full hour of UTC starts 45 minutes after a local hour."""
        day = to_datetime("2026-05-01", in_timezone="Asia/Kathmandu")
        start = day.int_timestamp * 1000
        hours = [start - 900_000 + i * 3_600_000 for i in range(26)]
        overview = {
            "timezone": "Asia/Kathmandu",
            "today": start,
            "generated_at": start,
            "price": {"price": [[t, 10] for t in hours]},
        }
        panel = BeautifulSoup(to_xml(prediction._day(overview, day, False)), "html.parser")
        slider = panel.select_one("input[type=range]")
        assert slider is not None and slider["max"] == "24"
        assert slider["aria-valuetext"] == "00:00 – 00:45"
        assert "Incomplete" not in panel.text

    @pytest.mark.parametrize("tomorrow_count", [1, 2])
    def test_quarter_hour_price_with_hourly_power(
        self, monkeypatch: pytest.MonkeyPatch, tomorrow_count: int
    ) -> None:
        start = to_datetime("2026-10-25", in_timezone="Europe/Berlin").int_timestamp * 1000
        quarter = 900_000
        repeated = start + 12 * quarter
        overview = {
            "timezone": "Europe/Berlin",
            "today": start,
            "generated_at": repeated + quarter + 1,
            "pv": {"forecast": [[repeated, 0]]},
            "load": {"forecast": [[repeated, 800]]},
            "price": {
                "price": [
                    [repeated, 5],
                    [repeated + quarter, -1.25],
                    *[[start + (100 + 2 * i) * quarter, 2] for i in range(tomorrow_count)],
                ]
            },
        }

        def get(url: str, **kwargs: object) -> Mock:
            return Mock(json=lambda: overview if url.endswith("/overview") else {})

        monkeypatch.setattr(prediction.requests, "get", get)
        page = BeautifulSoup(to_xml(prediction.Prediction("localhost", 8503)), "html.parser")
        today, tomorrow, _ = page.select("[data-forecast-day]")
        assert f"Incomplete ({tomorrow_count}/96)" in tomorrow.text
        assert tomorrow.select("[data-reading]")[-1].text == "No data"
        assert [item.text for item in today.select("[data-reading]")] == [
            "02:15–02:30 (UTC+01:00)",
            "0 W",
            "800 W",
            "-1.25 ct/kWh",
        ]
