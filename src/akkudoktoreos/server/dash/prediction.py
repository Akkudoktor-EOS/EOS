"""Compare daily forecasts on a common local time axis."""

import json
from bisect import bisect_right
from itertools import pairwise
from typing import Optional, Union

import numpy as np
import pandas as pd
import requests
from babel.core import get_global
from babel.numbers import format_decimal, get_territory_currencies
from bokeh.document import Document
from bokeh.embed import components
from bokeh.models import (
    BasicTicker,
    ColumnDataSource,
    CustomJS,
    CustomJSTickFormatter,
    LinearAxis,
    Range1d,
)
from bokeh.models.annotations import BoxAnnotation, Span
from bokeh.plotting import figure
from fasthtml.common import Input
from fasthtml.common import Label as FormLabel
from fasthtml.common import Span as TextSpan
from fasthtml.common import Style
from monsterui.franken import FT, Details, Div, Grid, NotStr, P, Strong, Summary

from akkudoktoreos.core.pydantic import PydanticDateTimeSeries
from akkudoktoreos.optimization.forecast import validity_seconds
from akkudoktoreos.server.dash.bokeh import (
    Bokeh,
    bokey_apply_theme_to_plot,
    create_figure,
)
from akkudoktoreos.server.dash.components import Error
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.plan import ChartTimeAxis
from akkudoktoreos.server.dash.translation import LANGUAGE
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.utils.datetimeutil import DateTime, start_of_day, to_datetime

# bar width for 15 minutes bars (time given in millseconds)
BAR_WIDTH_15MIN = 1000 * 60 * 15


def _next_day(day: DateTime) -> DateTime:
    """Start of the next local day, also if the clock skips midnight."""
    return start_of_day(day.set(hour=12).add(days=1))


def _day(overview: dict, day: DateTime, dark: bool) -> FT:
    start = day.int_timestamp * 1000
    end = _next_day(day).int_timestamp * 1000
    zone = overview["timezone"]
    window = Range1d(start=start, end=end)
    ink = "white" if dark else "black"
    marker = Span(dimension="height", line_color=ink, line_width=2)
    formatter = CustomJSTickFormatter(
        args=dict(zone=zone),
        code="""
        return new Intl.DateTimeFormat("en-GB", {
            timeZone: zone, hour: "2-digit", minute: "2-digit"
        }).format(tick);
        """,
    )
    totals = []
    headings = []
    plots = []
    power_min = 0.0
    power_max = 1.0
    boundaries = {start, end}
    readings = []
    for key, title, color in (
        ("pv", tr("PV power"), "#e9ac36" if dark else "#ae6c07"),
        ("load", tr("Household consumption"), "#62baf0" if dark else "#2576ac"),
        ("price", tr("Grid purchase price"), "#4ac6a3" if dark else "#087960"),
    ):
        series = overview.get(key) or {}
        points = series.get("price" if key == "price" else "forecast", [])
        times = []
        values = []
        stops = []
        if points:
            # Infer grid changes across midnight before selecting the local day.
            stamps = np.array([t for t, _ in points]) / 1000
            for (t, value), seconds in zip(points, validity_seconds(stamps, stamps)):
                stop = t + round(float(seconds) * 1000)
                if t < end and stop > start:
                    times.append(max(t, start))
                    values.append(value)
                    stops.append(min(stop, end))
        widths = [b - a for a, b in zip(times, stops)]
        boundaries.update(times)
        boundaries.update(stops)
        gaps = [(a, b) for a, b in zip([start, *stops], [*times, end]) if a < b]
        unit = series.get("unit", "ct/kWh") if key == "price" else "W"
        pattern = "#,##0.00" if key == "price" else "#,##0.#"
        labels = [format_decimal(v, pattern, locale=LANGUAGE.get()) + " " + unit for v in values]
        readings.append((title, times, stops, labels))
        complete = not gaps
        if key != "price":
            power_min = min(power_min, min(values, default=0))
            power_max = max(power_max, max(values, default=0))
            daily = next((row for row in series.get("daily", []) if row["day"] == start), None)
            complete = complete and bool(daily and daily["complete"])
            total = "—"
            if daily and times:
                total = (
                    format_decimal(daily["forecast_kwh"], "#,##0.00", locale=LANGUAGE.get())
                    + " kWh"
                )
                if not complete:
                    total += " (" + tr("partial") + ")"
            totals.append(
                Div(
                    P(tr("PV yield") if key == "pv" else title, cls="text-sm"),
                    Strong(total, cls="text-lg tabular-nums"),
                )
            )
        status = ""
        if not times:
            status = tr("No data")
        elif not complete:
            status = tr("Incomplete")
            if gaps and len(set(widths)) == 1 and (end - start) % widths[0] == 0:
                status += f" ({len(times)}/{(end - start) // widths[0]})"
            elif gaps:
                hours = format_decimal(sum(widths) / 3_600_000, "#,##0.##", locale=LANGUAGE.get())
                day_hours = format_decimal(
                    (end - start) / 3_600_000, "#,##0.##", locale=LANGUAGE.get()
                )
                status += f" ({hours}/{day_hours} h)"
        headings.append(
            Div(
                Strong(f"{title} [{unit}]"),
                TextSpan(status),
                cls="flex flex-wrap justify-between gap-x-2 text-sm",
            )
        )
        plot = create_figure(
            title="",
            x_range=window,
            sizing_mode="stretch_width",
            height=124,
            tools="",
            toolbar_location=None,
            min_border_left=54,
            min_border_right=22,
        )
        plot.xaxis.ticker = [day.set(hour=h).int_timestamp * 1000 for h in (0, 6, 12, 18)] + [end]
        plot.yaxis.minor_tick_line_color = None
        plot.yaxis.ticker = BasicTicker(desired_num_ticks=4)
        if not times:
            if key == "price":
                plot.y_range = Range1d(start=0, end=1)
            plot.yaxis.visible = False
            plot.ygrid.visible = False
        plot.xaxis.formatter = formatter
        plot.vbar(
            x=[(a + b) / 2 for a, b in zip(times, stops)],
            top=values,
            width=[width * 0.94 for width in widths],
            color=color,
        )
        for left, right in gaps:
            plot.add_layout(
                BoxAnnotation(
                    left=left,
                    right=right,
                    line_color=None,
                    fill_alpha=0,
                    hatch_pattern="/",
                    hatch_color=ink,
                    hatch_alpha=0.22,
                    hatch_scale=8,
                )
            )
        plot.add_layout(marker)
        bokey_apply_theme_to_plot(plot, dark)
        plots.append(plot)
    plots[0].y_range = plots[1].y_range = Range1d(start=power_min * 1.05, end=power_max * 1.05)

    # As in Bokeh(): BokehJS would add an element for messages to the page and never remove it.
    # The browser would then keep these charts in its memory after the page is gone.
    document = Document()
    document.config.notifications = None
    for plot in plots:
        document.add_root(plot)
    controls = _interval_controls(overview, sorted(boundaries), readings, marker, plots, document)
    script, divs = components(tuple(plots))
    return Div(
        Div(*totals, cls="flex flex-wrap gap-x-8 gap-y-1 mb-2"),
        controls,
        *(Div(heading, NotStr(div), cls="mb-2") for heading, div in zip(headings, divs)),
        NotStr(script),
    )


def _interval_controls(
    overview: dict,
    edges: list[int],
    readings: list[tuple[str, list[int], list[int], list[str]]],
    marker: Span,
    plots: list[figure],
    document: Document,
) -> FT:
    # Combine interval edges so a single selection also works for mixed resolutions.
    if len(edges) == 2:
        return P(tr("No prediction data available."), cls="mb-3")
    start, end = edges[0], edges[-1]
    zone = overview["timezone"]
    now = to_datetime(overview["generated_at"] / 1000, in_timezone=zone)
    if start != overview["today"]:
        now = now.add(days=1)
    selected = max(0, min(len(edges) - 2, bisect_right(edges, now.int_timestamp * 1000) - 1))
    # Include both offsets across the clock change, including the repeated hour.
    pattern = "HH:mm Z" if end - start != 86_400_000 else "HH:mm"
    clocks = [to_datetime(t / 1000, in_timezone=zone, as_string=pattern) for t in edges]
    intervals = []
    for left, right in pairwise(clocks):
        first, _, offset = left.partition(" ")
        last, _, next_offset = right.partition(" ")
        if offset and offset == next_offset:
            intervals.append(f"{first}–{last} (UTC{offset})")
        else:
            intervals.append(f"{left} – {right}")
    columns = [intervals]
    for _, times, stops, labels in readings:
        column = []
        for t in edges[:-1]:
            i = bisect_right(times, t) - 1
            column.append(labels[i] if i >= 0 and t < stops[i] else tr("No data"))
        columns.append(column)
    marker.location = (edges[selected] + edges[selected + 1]) / 2
    slider_id = f"prediction-time-{start}"
    bind_slider = CustomJS(
        args=dict(marker=marker, edges=edges, columns=columns, sliderId=slider_id),
        code="""
        const slider = document.getElementById(sliderId);
        const outputs = slider.parentElement.querySelectorAll("[data-reading]");
        slider.oninput = () => {
            const i = slider.valueAsNumber;
            marker.location = (edges[i] + edges[i+1]) / 2;
            slider.setAttribute("aria-valuetext", columns[0][i]);
            outputs.forEach((el, j) => el.textContent = columns[j][i]);
        };
        """,
    )
    select = CustomJS(
        args=dict(edges=edges, sliderId=slider_id),
        code="""
        const x = Math.round(cb_obj.x);
        if (x < edges[0] || x >= edges.at(-1)) return;
        const slider = document.getElementById(sliderId);
        slider.value = edges.findIndex(t => t > x) - 1;
        slider.dispatchEvent(new Event("input"));
        """,
    )
    document.js_on_event("document_ready", bind_slider)
    for plot in plots:
        plot.js_on_event("tap", select)
    return Div(
        Div(
            *(
                Div(
                    P(title, cls="text-xs"),
                    Strong(values[selected], data_reading="value", cls="text-sm tabular-nums"),
                )
                for title, values in zip(
                    [tr("Time interval"), *(row[0] for row in readings)], columns
                )
            ),
            aria_live="polite",
            aria_atomic="true",
            cls="grid grid-cols-2 sm:grid-cols-4 gap-2",
        ),
        Input(
            type="range",
            id=slider_id,
            min=0,
            max=len(intervals) - 1,
            value=selected,
            autocomplete="off",
            aria_label=tr("Time interval"),
            aria_valuetext=intervals[selected],
            cls="w-full h-9 cursor-pointer accent-green-700 dark:accent-green-400",
        ),
        P(tr("Select a time on the slider or in a chart."), cls="text-xs"),
        cls="border-y py-2 mb-3",
    )


def _period(predictions: pd.DataFrame) -> Range1d:
    """One time axis for PV, price and load, although prices often end earlier."""
    margin = pd.Timedelta(minutes=15)
    forecasts = predictions.loc[:, ~predictions.columns.str.startswith("weather_")]
    times = forecasts.dropna(thresh=2)["date_time"]  # The time and a value
    return Range1d(start=times.min() - margin, end=times.max() + margin)


def _finish(plot: figure, time_axis: ChartTimeAxis, dark: bool) -> FT:
    """Fit the texts to a narrow screen, and keep the legend off the curves."""
    time_axis.apply(plot)
    for text, attribute in ((plot.title, "text"), (plot.xaxis[0], "axis_label")):
        for bracket in "([":
            wrapped = getattr(text, attribute).replace(f" {bracket}", f"\n{bracket}", 1)
            setattr(text, attribute, wrapped)
    # As on the Plan page, only a narrow chart gets fewer times than the usual 6.
    fewer_times = CustomJS(
        args=dict(ticker=plot.xaxis[0].ticker),
        code="""
        const width = cb_obj.inner_width;
        if (width) ticker.desired_num_ticks = Math.max(4, Math.min(6, Math.floor(width / 70)));
        """,
    )
    plot.js_on_change("inner_width", fewer_times)
    legend = plot.legend[0]
    plot.center.remove(legend)
    legend.update(
        location="top_left",
        margin=0,
        padding=4,
        label_text_font_size="11px",
    )
    plot.add_layout(legend, "below")
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)
    return Bokeh(plot)


def PVForecast(predictions: pd.DataFrame, config: dict, time_axis: ChartTimeAxis, dark: bool) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["pvforecast"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        x_range=_period(predictions),
        title=tr("PV Power Prediction ({provider})", provider=provider),
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=time_axis.timezone),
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
    return _finish(plot, time_axis, dark)


def ElectricityPriceForecast(
    predictions: pd.DataFrame, config: dict, time_axis: ChartTimeAxis, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["elecprice"]["provider"]
    # EOS has no setting for the currency, the Plan page takes it from the time zone too.
    territory = get_global("zone_territories").get(time_axis.timezone)
    currencies = get_territory_currencies(territory) if territory else []
    price_label = tr("Price [Amt./kWh]")
    if currencies:
        price_label = f"{tr('Grid purchase price')} [{currencies[0]}/kWh]"

    plot = create_figure(
        x_axis_type="datetime",
        x_range=_period(predictions),
        y_range=Range1d(
            predictions["elecprice_marketprice_kwh"].min() - 0.1,
            predictions["elecprice_marketprice_kwh"].max() + 0.1,
        ),
        title=tr("Electricity Price Prediction ({provider})", provider=provider),
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=time_axis.timezone),
        y_axis_label=price_label,
        sizing_mode="stretch_width",
        height=400,
    )
    plot.vbar(
        x="date_time",
        top="elecprice_marketprice_kwh",
        source=source,
        width=BAR_WIDTH_15MIN * 0.8,
        legend_label=tr("Grid purchase price"),
        color="lightblue",
    )
    return _finish(plot, time_axis, dark)


def WeatherTempAirHumidityForecast(
    predictions: pd.DataFrame, config: dict, time_axis: ChartTimeAxis, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["weather"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        title=tr("Air Temperature and Humidity Prediction ({provider})", provider=provider),
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=time_axis.timezone),
        y_axis_label=tr("Temperature [°C]"),
        sizing_mode="stretch_width",
        height=400,
    )
    # Add secondary y-axis for humidity
    plot.extra_y_ranges["humidity"] = Range1d(start=-5, end=105)
    y2_axis = LinearAxis(y_range_name="humidity", axis_label=tr("Relative Humidity [%]"))
    y2_axis.axis_label_text_color = "green"
    plot.add_layout(y2_axis, "left")

    plot.line(
        "date_time",
        "weather_temp_air",
        source=source,
        legend_label=tr("Air Temperature"),
        color="blue",
    )
    plot.line(
        "date_time",
        "weather_relative_humidity",
        source=source,
        legend_label=tr("Relative Humidity [%]"),
        color="green",
        y_range_name="humidity",
    )
    return _finish(plot, time_axis, dark)


def WeatherIrradianceForecast(
    predictions: pd.DataFrame, config: dict, time_axis: ChartTimeAxis, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["weather"]["provider"]

    plot = create_figure(
        x_axis_type="datetime",
        title=tr("Irradiance Prediction ({provider})", provider=provider),
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=time_axis.timezone),
        y_axis_label=tr("Irradiance [W/m2]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.line(
        "date_time",
        "weather_ghi",
        source=source,
        legend_label=tr("Global Horizontal Irradiance"),
        color="red",
    )
    plot.line(
        "date_time",
        "weather_dni",
        source=source,
        legend_label=tr("Direct Normal Irradiance"),
        color="green",
    )
    plot.line(
        "date_time",
        "weather_dhi",
        source=source,
        legend_label=tr("Diffuse Horizontal Irradiance"),
        color="blue",
    )
    return _finish(plot, time_axis, dark)


def LoadForecast(
    predictions: pd.DataFrame, config: dict, time_axis: ChartTimeAxis, dark: bool
) -> FT:
    source = ColumnDataSource(predictions)
    provider = config["load"]["provider"]
    if provider == "LoadAkkudoktorAdjusted":
        year_energy = config["load"]["loadakkudoktor"]["loadakkudoktor_year_energy_kwh"]
        provider = f"{provider}, {year_energy} kWh"

    plot = create_figure(
        x_range=_period(predictions),
        title=tr("Load Prediction ({provider})", provider=provider),
        x_axis_type="datetime",
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=time_axis.timezone),
        y_axis_label=tr("Load [W]"),
        sizing_mode="stretch_width",
        height=400,
    )
    plot.line(
        "date_time",
        "loadforecast_power_w",
        source=source,
        legend_label=tr("Load forecast value (adjusted by measurement)"),
        color="red",
    )
    if "loadakkudoktor_mean_power_w" in predictions:
        plot.line(
            "date_time",
            "loadakkudoktor_mean_power_w",
            source=source,
            legend_label=tr("Load mean value"),
            color="blue",
        )
    if "loadakkudoktor_std_power_w" in predictions:
        # Add secondary y-axis for stddev
        stddev_min = predictions["loadakkudoktor_std_power_w"].min()
        stddev_max = predictions["loadakkudoktor_std_power_w"].max()
        plot.extra_y_ranges["stddev"] = Range1d(start=stddev_min - 5, end=stddev_max + 5)
        y2_axis = LinearAxis(y_range_name="stddev", axis_label=tr("Load Standard Deviation [W]"))
        y2_axis.axis_label_text_color = "green"
        plot.add_layout(y2_axis, "left")

        plot.line(
            "date_time",
            "loadakkudoktor_std_power_w",
            source=source,
            legend_label=tr("Load standard deviation"),
            color="green",
            y_range_name="stddev",
        )
    return _finish(plot, time_axis, dark)


def Prediction(eos_host: str, eos_port: Union[str, int], data: Optional[dict] = None) -> FT:
    """Show today, tomorrow or the entire forecast in the location's time zone."""
    server = f"http://{eos_host}:{eos_port}"
    dark = bool(data and data.get("dark") == "true")
    try:
        result = requests.get(
            f"{server}/v1/prediction/overview",
            params={"past_days": 1, "future_days": 1},
            timeout=10,
        )
        result.raise_for_status()
        overview = result.json()
    except requests.RequestException as err:
        error = Error(
            tr("Can not retrieve predictions from {server}: {err}", server=server, err=err)
        )
        if isinstance(err, requests.ConnectionError):
            # A reset can affect just the overview. Avoid repeating the error if EOS is offline.
            entire, details = _details(server, dark)
            if entire is details:
                return error
            return Div(error, entire, details, cls="space-y-4")
        # Only the overview failed: the entire forecast does not need it.
        return Div(error, _entire_forecast(), _details_section(dark, now=True), cls="space-y-4")

    today = to_datetime(overview["today"] / 1000, in_timezone=overview["timezone"])
    choices = []
    panels = []
    for index, (title, day) in enumerate(
        (
            (tr("Today"), today),
            (tr("Tomorrow"), _next_day(today)),
            (tr("Entire forecast"), None),
        )
    ):
        if day:
            title += to_datetime(day, as_string=" DD.MM.", in_timezone=overview["timezone"])
        choices.append(
            FormLabel(
                Input(
                    type="radio",
                    name="prediction-day",
                    value=str(index),
                    checked=index == 0,
                    # The browser would restore the selection, but not the day that shows.
                    autocomplete="off",
                    cls="sr-only",
                    onchange="document.querySelectorAll('[data-forecast-day]').forEach(p => p.hidden = p.dataset.forecastDay !== this.value)",
                ),
                TextSpan(title, cls="uk-btn uk-btn-default"),
                cls="cursor-pointer",
            )
        )
        panels.append(
            Div(
                _day(overview, day, dark) if day else _entire_forecast(),
                data_forecast_day=str(index),
                hidden=index != 0,
            )
        )
    return Div(
        Div(
            Style("""
            .prediction-days input:checked + span {background:#166534;color:white}
            .prediction-days input:focus-visible + span {outline:2px solid #16a34a;outline-offset:2px}
            .prediction-days span {padding:0 0.5rem;min-height:44px}
            """),
            Div(*choices, cls="prediction-days inline-flex flex-wrap"),
            P(overview["timezone"], cls="text-sm"),
            cls="flex flex-wrap items-center gap-x-4 mb-2",
        ),
        *panels,
        _details_section(dark),
        # htmx would save the days that show without the selection.
        hx_history="false",
        cls="min-w-0",
    )


def _entire_forecast(*charts: FT, **kwargs: str) -> FT:
    """Create the place of the entire forecast, which gets its charts with the details."""
    return Div(*charts, id="prediction-entire", cls="prediction-details", **kwargs)


def _details_section(dark: bool, now: bool = False) -> FT:
    """Create the closed section that loads the details and the entire forecast.

    They take longer than the rest of the page: many requests and further charts. One request
    loads both when a person opens the section or chooses the entire forecast. After a failure the
    next opening or choice loads them again, until there is a chart.

    Args:
        dark: Use the colors of the dark mode.
        now: Open the section and load without waiting for a person.
    """
    show_text = "document.querySelectorAll('.prediction-details').forEach(e => e.textContent = "
    missing = "!document.querySelector('.prediction-details [data-root-id]')"
    triggers = [
        f"toggle[this.open && {missing}]",
        # A click also comes from the keyboard and from a second choice after a failure
        f"click[{missing}] from:[name='prediction-day'][value='2']",
    ]
    if now:
        triggers.append(f"load[{missing}]")
    return Details(
        Summary(tr("Weather and forecast details"), cls="cursor-pointer font-semibold py-3"),
        Div(id="prediction-weather", cls="prediction-details"),
        data_loading=tr("Loading …"),
        data_failed=tr("Could not load the forecast. Select or open it again to retry."),
        hx_get=request_url_for("/eosdash/prediction/details"),
        hx_trigger=", ".join(triggers),
        hx_sync="this:drop",
        hx_target="#prediction-weather",
        hx_swap="innerHTML",
        hx_vals=json.dumps({"dark": str(dark).lower()}),
        open=now,
        **{
            "hx-on::before-request": f"{show_text}this.dataset.loading)",
            "hx-on::response-error": f"{show_text}this.dataset.failed)",
            "hx-on::send-error": f"{show_text}this.dataset.failed)",
        },
    )


def PredictionDetails(
    eos_host: str, eos_port: Union[str, int], data: Optional[dict] = None
) -> tuple[FT, FT]:
    """Show the charts of the weather and of the entire forecast.

    Args:
        eos_host: Host of the EOS server.
        eos_port: Port of the EOS server.
        data: Display parameters, ``dark`` is "true" for the dark mode.

    Returns:
        The weather, and the entire forecast that htmx puts into its own place. Each one is a
        message if there is nothing to show.
    """
    dark = bool(data and data.get("dark") == "true")
    entire, weather = _details(f"http://{eos_host}:{eos_port}", dark)
    return weather, _entire_forecast(entire, hx_swap_oob="innerHTML")


def _details(server: str, dark: bool) -> tuple[FT, FT]:
    """Charts of the entire forecast, and the providers with the weather."""
    try:
        result = requests.get(f"{server}/v1/config", timeout=10)
        result.raise_for_status()
    except requests.exceptions.HTTPError as err:
        detail = result.json()["detail"]
        error = P(
            tr(
                "Can not retrieve configuration from {server}: {err}, {detail}",
                server=server,
                err=err,
                detail=detail,
            ),
            cls="text-center",
        )
        return error, error
    except requests.exceptions.RequestException as err:
        error = Error(
            tr("Can not retrieve configuration from {value0}: {value1}", value0=server, value1=err)
        )
        return error, error
    config = result.json()

    providers = [
        Div(f"{title}: {provider}", cls="text-sm break-words")
        for key, title in (
            ("pvforecast", tr("PV power")),
            ("load", tr("Household consumption")),
            ("elecprice", tr("Grid purchase price")),
        )
        if (provider := config.get(key, {}).get("provider"))
    ]
    entire, weather = _detail_charts(server, config, dark)
    return entire, Div(*providers, weather)


def _forecast_period(
    server: str, config: dict
) -> tuple[Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Start and end of the prediction period, None for what EOS does not tell or limit."""
    try:
        result = requests.get(f"{server}/v1/health", timeout=10)
        result.raise_for_status()
        start = pd.Timestamp(result.json()["energy-management"]["start_datetime"])
        if pd.isna(start):
            return None, None
        start = start.tz_convert("UTC").floor("15min")
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None, None
    hours = (config.get("prediction") or {}).get("hours")
    if not hours:
        return start, None
    local = start.tz_convert(_timezone(config))
    end = local + pd.Timedelta(hours=hours)
    # As in EOS, the period ends at the same local time if the clock changes by whole hours.
    change = (local.utcoffset() - end.utcoffset()) / pd.Timedelta(hours=1)
    return start, (end + pd.Timedelta(hours=int(change))).tz_convert("UTC")


def _timezone(config: dict) -> str:
    """Zone of the location, as for today and tomorrow. EOS answers in UTC."""
    return (config.get("general") or {}).get("timezone") or "UTC"


def _quarter_hours(
    series: pd.Series, start: Optional[pd.Timestamp], end: Optional[pd.Timestamp]
) -> pd.Series:
    """Values per quarter-hour as long as the stored ones are valid, without the gaps.

    Args:
        series: The stored values.
        start: First quarter-hour that may be shown, None for the one of the first value.
        end: End of the quarter-hours that may be shown, None for the one of the last value.

    Returns:
        The values at the start of each quarter-hour that has one, in UTC.
    """
    series = series.dropna().sort_index()
    if series.empty:
        return series
    slot = BAR_WIDTH_15MIN / 1000
    stamps = np.array([time.timestamp() for time in series.index])
    stops = stamps + validity_seconds(stamps, stamps)
    first = stamps[0] // slot * slot
    if start is not None:
        first = max(first, start.timestamp())
    last = stops[-1] if end is None else min(stops[-1], end.timestamp())
    slots = np.arange(first, last, slot)
    # The value that is valid at the start of the quarter-hour, otherwise the first one in it
    before = np.searchsorted(stamps, slots, side="right") - 1
    valid = (before >= 0) & (slots < stops[before])
    after = np.searchsorted(stamps, slots)
    within = np.append(stamps, np.inf)[after] < slots + slot
    shown = valid | within
    values = series.to_numpy()[np.where(valid, before, after)[shown]]
    return pd.Series(values, index=pd.to_datetime(slots[shown], unit="s", utc=True))


def _detail_charts(server: str, config: dict, dark: bool) -> tuple[FT, FT]:
    # Only the weather is interpolated. In the forecasts an hour without a value stays empty.
    prediction_requests = [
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

    series_list = []

    try:
        result = requests.get(f"{server}/v1/prediction/keys", timeout=10)
        result.raise_for_status()
        available_keys = set(result.json())

        start, end = _forecast_period(server, config)
        for key in prediction_requests:
            if key not in available_keys:
                continue

            params = {"key": key, "processing": "raw"}
            if key.startswith("weather_"):
                params |= {
                    "interval": "15 minutes",
                    "processing": "resampled",
                    "resample_method": "mean",
                    "fill_method": "linear",
                }
            else:
                # How long a value is valid depends on the values around it, at most an hour each.
                if start is not None:
                    params["start_datetime"] = (start - pd.Timedelta(hours=6)).isoformat()
                if end is not None:
                    params["end_datetime"] = (end + pd.Timedelta(hours=6)).isoformat()

            result = requests.get(
                f"{server}/v1/prediction/series",
                params=params,
                timeout=10,
            )
            # The provider may have changed since the keys were retrieved.
            if result.status_code == 404:
                continue
            result.raise_for_status()

            series = PydanticDateTimeSeries(**result.json()).to_series()
            if series.dropna().empty:
                continue
            series = series.tz_convert("UTC")
            if not key.startswith("weather_"):
                series = _quarter_hours(series, start, end)
            if not series.empty:
                series_list.append(series.rename(key))

    except requests.exceptions.HTTPError as err:
        detail = result.json()["detail"]
        error = Error(
            tr(
                "Can not retrieve predictions from {server}: {err}, {detail}",
                server=server,
                err=err,
                detail=detail,
            )
        )
        return error, error
    except Exception as err:
        error = Error(
            tr("Can not retrieve predictions from {server}: {err}", server=server, err=err)
        )
        return error, error

    message = P(tr("No prediction data available."), cls="text-center")
    if not series_list:
        return message, message

    predictions = pd.concat(series_list, axis=1, sort=True).reset_index()
    predictions = predictions.rename(columns={"index": "date_time"})

    time_axis = ChartTimeAxis.from_times(predictions["date_time"], _timezone(config))
    predictions["date_time"] = predictions["date_time"].map(time_axis.place)

    entire, weather = (
        [
            forecast(predictions, config, time_axis, dark)
            for forecast, required_keys in charts
            if required_keys.issubset(predictions.columns)
        ]
        for charts in (
            (
                (PVForecast, {"pvforecast_ac_power"}),
                (ElectricityPriceForecast, {"elecprice_marketprice_kwh"}),
                (LoadForecast, {"loadforecast_power_w"}),
            ),
            (
                (WeatherTempAirHumidityForecast, {"weather_temp_air", "weather_relative_humidity"}),
                (WeatherIrradianceForecast, {"weather_ghi", "weather_dni", "weather_dhi"}),
            ),
        )
    )
    return (
        Grid(*entire, cols_max=2) if entire else message,
        Grid(*weather, cols_max=2) if weather else message,
    )
