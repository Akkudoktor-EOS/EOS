from typing import Optional, Union, cast

import pandas as pd
import requests
from bokeh.models import (
    ColumnDataSource,
    DatetimeTicker,
    DatetimeTickFormatter,
    LinearAxis,
    Range1d,
)
from bokeh.models.annotations import Title
from bokeh.plotting import figure
from monsterui.franken import FT, Grid, P

from akkudoktoreos.core.pydantic import PydanticDateTimeSeries
from akkudoktoreos.server.dash.bokeh import (
    Bokeh,
    bokey_apply_theme_to_plot,
    create_figure,
)
from akkudoktoreos.server.dash.components import Error
from akkudoktoreos.server.dash.translation import translate as tr

# bar width for 15 minutes bars (time given in millseconds)
BAR_WIDTH_15MIN = 1000 * 60 * 15


def _forecast_card(plot: figure, dark: bool) -> FT:
    """Use wrapping HTML titles and compact legends outside the forecast data."""
    plot.xaxis.ticker = DatetimeTicker(desired_num_ticks=3)
    plot.xaxis.formatter = DatetimeTickFormatter(
        hours="%H:%M",
        minutes="%H:%M",
        days="%d.%m.",
        months="%m.%Y",
        context="%d.%m.%Y",
        context_location="below",
        hide_repeats=True,
    )
    for axis in plot.xaxis + plot.yaxis:
        axis.major_label_text_font_size = "10px"
        axis.axis_label_text_font_size = "11px"
    for legend in list(plot.legend):
        plot.center.remove(legend)
        legend.orientation = "vertical"
        legend.location = "top_left"
        legend.label_text_font_size = "11px"
        legend.label_text_color = "white" if dark else "black"
        legend.background_fill_color = "#1e1e1e" if dark else "white"
        legend.border_line_color = None
        legend.margin = 4
        legend.click_policy = "hide"
        plot.add_layout(legend, "below")
    return Bokeh(plot, header=str(cast(Title, plot.title).text))


def PVForecast(predictions: pd.DataFrame, config: dict, date_time_tz: str, dark: bool) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["pvforecast"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        title=tr("PV Power Prediction ({value0})", value0=provider),
        x_axis_label=tr("Time ({value0})", value0=date_time_tz),
        y_axis_label=tr("Power [W]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.vbar(
        x="date_time",
        top="pvforecast_ac_power",
        source=source,
        width=BAR_WIDTH_15MIN * 0.8,
        legend_label=tr("AC Power"),
        color="lightblue",
    )
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)

    return _forecast_card(plot, dark)


def ElectricityPriceForecast(
    predictions: pd.DataFrame, config: dict, date_time_tz: str, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["elecprice"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        y_range=Range1d(
            predictions["elecprice_marketprice_kwh"].min() - 0.1,
            predictions["elecprice_marketprice_kwh"].max() + 0.1,
        ),
        title=tr("Electricity Price Prediction ({value0})", value0=provider),
        x_axis_label=tr("Time ({value0})", value0=date_time_tz),
        y_axis_label=tr("Price [Amt./kWh]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.vbar(
        x="date_time",
        top="elecprice_marketprice_kwh",
        source=source,
        width=BAR_WIDTH_15MIN * 0.8,
        legend_label=tr("Market Price"),
        color="lightblue",
    )
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)

    return _forecast_card(plot, dark)


def WeatherTempAirHumidityForecast(
    predictions: pd.DataFrame, config: dict, date_time_tz: str, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["weather"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        title=tr("Air Temperature and Humidity Prediction ({value0})", value0=provider),
        x_axis_label=tr("Time ({value0})", value0=date_time_tz),
        y_axis_label=tr("Temperature [°C]"),
        sizing_mode="stretch_width",
        height=400,
    )
    # Add secondary y-axis for humidity
    plot.extra_y_ranges["humidity"] = Range1d(start=-5, end=105)
    y2_axis = LinearAxis(y_range_name="humidity", axis_label=tr("Relative Humidity [%]"))
    y2_axis.axis_label_text_color = "green"
    plot.add_layout(y2_axis, "right")

    plot.line(
        "date_time",
        "weather_temp_air",
        source=source,
        legend_label=tr("Air Temperature"),
        color="#60a5fa" if dark else "#1d4ed8",
        line_width=2,
    )
    plot.line(
        "date_time",
        "weather_relative_humidity",
        source=source,
        legend_label=tr("Relative Humidity [%]"),
        color="#4ade80" if dark else "#15803d",
        line_width=2,
        y_range_name="humidity",
    )
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)

    return _forecast_card(plot, dark)


def WeatherIrradianceForecast(
    predictions: pd.DataFrame, config: dict, date_time_tz: str, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["weather"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        title=tr("Irradiance Prediction ({value0})", value0=provider),
        x_axis_label=tr("Time ({value0})", value0=date_time_tz),
        y_axis_label=tr("Irradiance [W/m2]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.line(
        "date_time",
        "weather_ghi",
        source=source,
        legend_label=tr("Global irradiance"),
        color="#fb7185" if dark else "#be123c",
        line_width=2,
    )
    plot.line(
        "date_time",
        "weather_dni",
        source=source,
        legend_label=tr("Direct irradiance"),
        color="#4ade80" if dark else "#15803d",
        line_width=2,
    )
    plot.line(
        "date_time",
        "weather_dhi",
        source=source,
        legend_label=tr("Diffuse irradiance"),
        color="#60a5fa" if dark else "#1d4ed8",
        line_width=2,
    )
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)

    return _forecast_card(plot, dark)


def LoadForecast(predictions: pd.DataFrame, config: dict, date_time_tz: str, dark: bool) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["load"]["provider"]
    if provider == "LoadAkkudoktorAdjusted":
        year_energy = config["load"]["loadakkudoktor"]["loadakkudoktor_year_energy_kwh"]
        provider = f"{provider}, {year_energy} kWh"

    plot = create_figure(
        title=tr("Load Prediction ({value0})", value0=provider),
        x_axis_type="datetime",
        x_axis_label=tr("Time ({value0})", value0=date_time_tz),
        y_axis_label=tr("Load [W]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.line(
        "date_time",
        "loadforecast_power_w",
        source=source,
        legend_label=tr("Expected consumption"),
        color="#fb7185" if dark else "#be123c",
        line_width=2,
    )
    if "loadakkudoktor_mean_power_w" in predictions:
        plot.line(
            "date_time",
            "loadakkudoktor_mean_power_w",
            source=source,
            legend_label=tr("Typical consumption"),
            color="#60a5fa" if dark else "#1d4ed8",
            line_width=2,
        )
    if "loadakkudoktor_std_power_w" in predictions:
        # Add secondary y-axis for stddev
        stddev_min = predictions["loadakkudoktor_std_power_w"].min()
        stddev_max = predictions["loadakkudoktor_std_power_w"].max()
        plot.extra_y_ranges["stddev"] = Range1d(start=stddev_min - 5, end=stddev_max + 5)
        y2_axis = LinearAxis(y_range_name="stddev", axis_label=tr("Uncertainty [W]"))
        y2_axis.axis_label_text_color = "green"
        plot.add_layout(y2_axis, "right")

        plot.line(
            "date_time",
            "loadakkudoktor_std_power_w",
            source=source,
            legend_label=tr("Consumption uncertainty"),
            color="#4ade80" if dark else "#15803d",
            line_width=2,
            y_range_name="stddev",
        )
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)

    return _forecast_card(plot, dark)


def Prediction(eos_host: str, eos_port: Union[str, int], data: Optional[dict] = None) -> str:
    server = f"http://{eos_host}:{eos_port}"

    dark = False
    if data and data.get("dark", None) == "true":
        dark = True

    # ---------------------------------------------------------------------
    # Get configuration
    # ---------------------------------------------------------------------
    try:
        result = requests.get(f"{server}/v1/config", timeout=10)
        result.raise_for_status()
    except requests.exceptions.HTTPError as err:
        detail = result.json()["detail"]
        return P(
            tr(
                "Can not retrieve configuration from {value0}: {value1}, {value2}",
                value0=server,
                value1=err,
                value2=detail,
            ),
            cls="text-center",
        )
    except requests.exceptions.RequestException:
        return Error(
            tr(
                "Forecasts cannot be loaded because EOS is unreachable. Check the connection and try again."
            )
        )
    config = result.json()

    # ---------------------------------------------------------------------
    # Describe how every prediction should be retrieved.
    # ---------------------------------------------------------------------
    prediction_requests = [
        ("pvforecast_ac_power", "first", "ffill"),
        ("elecprice_marketprice_kwh", "first", "ffill"),
        ("weather_relative_humidity", "mean", "linear"),
        ("weather_temp_air", "mean", "linear"),
        ("weather_ghi", "mean", "linear"),
        ("weather_dni", "mean", "linear"),
        ("weather_dhi", "mean", "linear"),
        ("loadforecast_power_w", "first", "ffill"),
        ("loadakkudoktor_std_power_w", "first", "ffill"),
        ("loadakkudoktor_mean_power_w", "first", "ffill"),
    ]

    # ---------------------------------------------------------------------
    # Fetch all series
    # ---------------------------------------------------------------------
    series_list = []

    try:
        result = requests.get(f"{server}/v1/prediction/keys", timeout=10)
        result.raise_for_status()
        available_keys = set(result.json())

        for options in prediction_requests:
            key = options[0]
            if key not in available_keys:
                continue
            resample_method = options[1]
            fill_method = options[2]

            params = {
                "key": key,
                "interval": "15 minutes",
                "processing": "resampled",
                "resample_method": resample_method,
                "fill_method": fill_method,
            }

            result = requests.get(
                f"{server}/v1/prediction/series",
                params=params,
                timeout=10,
            )
            # The provider may have changed since the keys were retrieved.
            if result.status_code == 404:
                continue
            result.raise_for_status()

            series = PydanticDateTimeSeries(**result.json()).to_series().rename(key)
            if not series.dropna().empty:
                series_list.append(series)

    except requests.exceptions.HTTPError as err:
        detail = result.json()["detail"]
        return Error(
            tr(
                "Can not retrieve predictions from {value0}: {value1}, {value2}",
                value0=server,
                value1=err,
                value2=detail,
            )
        )
    except Exception as err:
        return Error(
            tr("Can not retrieve predictions from {value0}: {value1}", value0=server, value1=err)
        )

    # ---------------------------------------------------------------------
    # Merge into dataframe
    # ---------------------------------------------------------------------
    if not series_list:
        return P(tr("No prediction data available."), cls="text-center")

    predictions = pd.concat(series_list, axis=1).reset_index()
    predictions = predictions.rename(columns={"index": "date_time"})

    # Remove time offset from UTC to get naive local time and make bokeh plot in local time
    date_time_tz = config.get("general", {}).get("timezone") or str(predictions["date_time"].dt.tz)
    predictions["date_time"] = (
        pd.to_datetime(predictions["date_time"], utc=True)
        .dt.tz_convert(date_time_tz)
        .dt.tz_localize(None)
    )

    plots = []
    for forecast, required_keys in (
        (PVForecast, {"pvforecast_ac_power"}),
        (ElectricityPriceForecast, {"elecprice_marketprice_kwh"}),
        (WeatherTempAirHumidityForecast, {"weather_temp_air", "weather_relative_humidity"}),
        (WeatherIrradianceForecast, {"weather_ghi", "weather_dni", "weather_dhi"}),
        (LoadForecast, {"loadforecast_power_w"}),
    ):
        if required_keys.issubset(predictions.columns):
            plots.append(forecast(predictions, config, date_time_tz, dark))

    if not plots:
        return P(tr("No prediction data available."), cls="text-center")
    return Grid(*plots, cols_max=2)
