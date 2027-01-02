"""EOSdash page of the grid load index: load of the transformer and the grid connections."""

from typing import Any, Optional, Union

import requests
from babel.dates import format_datetime
from babel.numbers import format_decimal
from bokeh.models import (
    ColumnDataSource,
    CustomJSTickFormatter,
    DatetimeTicker,
    Range1d,
)
from bokeh.models.annotations import Span
from fasthtml.common import FT, H3, Div, P, Strong, Table, Tbody, Td, Th, Thead, Tr
from monsterui.franken import Card

from akkudoktoreos.server.dash.bokeh import (
    Bokeh,
    bokey_apply_theme_to_plot,
    create_figure,
)
from akkudoktoreos.server.dash.components import Error, Info
from akkudoktoreos.server.dash.translation import LANGUAGE
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.utils.datetimeutil import to_datetime

HISTORY_HOURS = 72
# Distance of two values; a longer one leaves a gap in the chart [ms].
QUARTER_MS = 900_000


def _state_text(state: str) -> str:
    """Return what the state of a grid connection means."""
    return {
        "no_data": tr("No usable measurements yet"),
        "collecting": tr("Collecting load steps"),
        "too_slow": tr("Readings too seldom: every 60 seconds or faster is needed"),
        "check_sign": tr("Check the sign of the power: import has to be positive"),
        "uncertain": tr("Still uncertain"),
        "ready": tr("Ready"),
    }.get(state, state)


def _model_text(transformer: dict[str, Any]) -> str:
    """Return how far the learning from a measurement at the transformer is."""
    return {
        "no_measurement": tr(
            "No measurement at the transformer. The range is an assumption from your settings. It "
            "shows what is possible, not what is, and can not warn of an overload."
        ),
        "check_measurement": tr(
            "The measurement at the transformer can not be right: it hardly changes or is far too "
            "high. Check its unit (W or kW) and the meter. EOS does not learn from these days."
        ),
        "learning": tr(
            "Learning from the measurement at the transformer: {days} of {needed} days.",
            days=transformer["learned_days"],
            needed=transformer["needed_days"],
        ),
        "not_reliable": tr("The learned model missed the measured load too often. It is not used."),
        "other_season": tr(
            "The model has not seen this season yet. The range is an assumption from your settings."
        ),
        "ready": tr(
            "Learned from {days} days. On days it did not know, the range was right {coverage} % "
            "of the time.",
            days=transformer["learned_days"],
            coverage=round(transformer["coverage_pct"] or 0.0),
        ),
    }.get(transformer["model_state"], transformer["model_state"])


def _planning_text(transformer: dict[str, Any]) -> str:
    """Return whether the load changed the last plan."""
    return {
        "off": tr("Display only: your plan is unchanged."),
        "ending": tr("The planning is switched off. This takes effect with the next plan."),
        "waiting": tr("The planning is switched on and takes effect with the next plan."),
        "no_forecast": tr(
            "The planning is switched on, but there is no forecast. Your plan is unchanged."
        ),
        "calm": tr(
            "The planning is switched on, but no hour has a surcharge. Your plan is unchanged."
        ),
        "active": tr("The planning avoids hours with a high expected load or feedback."),
    }[transformer["planning"]]


def _assessment_text(assessment: str) -> Optional[str]:
    """Return the verdict on a learned range, None if there is none."""
    return {
        "high_load": tr("High load"),
        "high_feedback": tr("High feedback"),
        "normal": tr("Normal"),
        "possible": tr("High load or feedback possible"),
    }.get(assessment)


def _number(value: Optional[float], unit: str, digits: int = 1) -> str:
    if value is None:
        return "–"
    pattern = "#,##0." + "0" * digits
    return f"{format_decimal(value, pattern, locale=LANGUAGE.get())} {unit}"


def _transformer_card(transformer: dict[str, Any]) -> FT:
    if transformer["rated_power_kva"] is None:
        return Info(tr("Enter the rated power of the transformer to see its load."))
    low, high = transformer["load_min_pct"], transformer["load_max_pct"]
    if low is None or high is None:
        headline = tr("No range at the moment")
    else:
        headline = tr("Between {low} % and {high} %", low=round(low), high=round(high))
    lines = [P(Strong(headline), cls="text-2xl")]
    if transformer["basis"] == "assumed":
        lines.append(P(tr("Assumed from your settings, not measured")))
    if verdict := _assessment_text(transformer["assessment"]):
        lines.append(P(verdict))
    if transformer["load_expected_pct"] is not None:
        lines.append(P(tr("Expected: {value} %", value=round(transformer["load_expected_pct"]))))
    if transformer["load_measured_pct"] is not None:
        lines.append(P(tr("Measured: {value} %", value=round(transformer["load_measured_pct"]))))
    lines.append(P(_model_text(transformer), cls="text-sm"))
    if transformer["forecast_coverage_pct"] is not None:
        coverage = round(transformer["forecast_coverage_pct"])
        lines.append(
            P(
                tr(
                    "On days it did not know, the forecast was right {coverage} % of the time.",
                    coverage=coverage,
                ),
                cls="text-sm",
            )
        )
    lines.append(P(_planning_text(transformer), cls="text-sm"))
    return Card(
        H3(tr("Load of the local transformer")),
        P(
            tr(
                "In percent of the rated power ({power} kVA). Negative: the houses feed back.",
                power=format_decimal(transformer["rated_power_kva"], locale=LANGUAGE.get()),
            ),
            cls="text-sm",
        ),
        *lines,
    )


def _local_time(time: Optional[str], timezone: str) -> str:
    """Return a time with its day in a time zone."""
    if time is None:
        return "–"
    local = to_datetime(time, in_timezone=timezone)
    return format_datetime(local, "short", tzinfo=local.tzinfo, locale=LANGUAGE.get())


def _connections_card(connections: dict[str, dict[str, Any]], timezone: str) -> FT:
    header = (
        tr("Grid connection"),
        tr("State"),
        tr("Voltage drop"),
        tr("Load steps"),
        tr("Tap changes per day"),
        tr("Size of a tap change"),
        tr("Last tap change"),
        tr("Last measurement"),
    )
    rows = []
    for name, values in connections.items():
        drop = _number(values["volt_per_kw"], "V/kW", 3)
        if values["volt_per_kw_error"] is not None:
            drop += " ± " + _number(values["volt_per_kw_error"], "", 3).strip()
        cells = (
            name,
            _state_text(values["state"]),
            drop,
            str(values["load_steps"]),
            _number(values["tap_changes_per_day"], "").strip(),
            _number(values["tap_change_size_v"], "V"),
            _local_time(values["last_tap_change_at"], timezone),
            _local_time(values["measured_until"], timezone),
        )
        rows.append(Tr(*(Td(cell, cls="pr-4 py-1") for cell in cells)))
    return Card(
        H3(tr("Grid connections")),
        P(
            tr(
                "The voltage drop tells how much your own load changes the voltage at your meter. "
                "Tap changes are steps of the voltage that come from the grid."
            ),
            cls="text-sm",
        ),
        Div(
            Table(Thead(Tr(*(Th(title, cls="pr-4 text-left") for title in header))), Tbody(*rows)),
            cls="overflow-x-auto",
        ),
    )


def _offset_ms(time: str, timezone: str) -> float:
    """Return the UTC offset of a time zone at a time [ms]."""
    offset = to_datetime(time, in_timezone=timezone).utcoffset()
    return offset.total_seconds() * 1000.0 if offset else 0.0


def _columns(rows: list[dict[str, Any]], offset_ms: float = 0.0) -> dict[str, Any]:
    """Return the rows as columns with a gap where quarter hours are missing.

    Args:
        rows: Quarter hours of the history or the forecast.
        offset_ms: Shift of the times. Bokeh has no time zones and sets the ticks in UTC, with the
            UTC offset they are at local midnight.
    """
    columns: dict[str, Any] = {
        key: [] for key in ("time", "load_min_pct", "load_max_pct", "expected", "measured")
    }
    last: Optional[float] = None
    for row in rows:
        time = to_datetime(row["time"]).timestamp() * 1000.0 + offset_ms
        if last is not None and time - last > QUARTER_MS:
            for key, values in columns.items():
                values.append(last + QUARTER_MS if key == "time" else float("nan"))
        last = time
        columns["time"].append(time)
        columns["load_min_pct"].append(row["load_min_pct"])
        columns["load_max_pct"].append(row["load_max_pct"])
        for key in ("expected", "measured"):
            value = row.get(f"load_{key}_pct")
            columns[key].append(float("nan") if value is None else value)
    return columns


def _stretches(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split the rows where quarter hours are missing or the basis changes.

    Bokeh fills an area across a gap.
    """
    stretches: list[list[dict[str, Any]]] = []
    last: Optional[float] = None
    for row in rows:
        time = to_datetime(row["time"]).timestamp() * 1000.0
        if last is None or time - last > QUARTER_MS:
            stretches.append([])
        elif row.get("basis") != stretches[-1][-1].get("basis"):
            stretches[-1].append({**row, "basis": stretches[-1][-1].get("basis")})
            stretches.append([])
        stretches[-1].append(row)
        last = time
    return stretches


def _chart(
    history: list[dict[str, Any]],
    forecast: list[dict[str, Any]],
    evaluated_at: str,
    timezone: str,
    dark: bool,
) -> FT:
    offset_ms = _offset_ms((history or forecast)[0]["time"], timezone)
    past = ColumnDataSource(_columns(history, offset_ms))
    future = ColumnDataSource(_columns(forecast, offset_ms))
    times = [*past.data["time"], *future.data["time"]]
    plot = create_figure(
        title=tr("Load of the local transformer"),
        x_range=Range1d(start=min(times), end=max(times) + QUARTER_MS),
        y_axis_label=tr("Load [%]"),
        x_axis_label=tr("Datetime [localtime {date_time_tz}]", date_time_tz=timezone),
        sizing_mode="stretch_width",
        height=420,
        tools="xpan,xwheel_zoom,reset,save",
    )
    plot.xaxis.ticker = DatetimeTicker(desired_num_ticks=4)
    plot.xaxis.formatter = CustomJSTickFormatter(
        args={"zone": timezone, "language": LANGUAGE.get(), "offset": offset_ms},
        code="""
        const show = (time, options) => new Intl.DateTimeFormat(language, options).format(time);
        // The day is that of the axis: after a clock change its midnight is an hour off.
        return tick % 86400000 == 0
            ? show(tick, {timeZone: "UTC", day: "2-digit", month: "2-digit"})
            : show(tick - offset, {timeZone: zone, hour: "2-digit", minute: "2-digit"});
        """,
    )
    range_color = "#62baf0" if dark else "#2576ac"
    line_color = "#e9ac36" if dark else "#ae6c07"
    ink = "white" if dark else "black"
    for rows, source, alpha, label in (
        (history, past, 0.35, tr("Learned range")),
        (forecast, future, 0.18, tr("Forecast")),
    ):
        if not rows:
            continue
        for stretch in _stretches(rows):
            assumed = stretch[0].get("basis") == "assumed"
            plot.varea(
                x="time",
                y1="load_min_pct",
                y2="load_max_pct",
                source=ColumnDataSource(_columns(stretch, offset_ms)),
                fill_color="#888888" if assumed else range_color,
                fill_alpha=alpha,
                legend_label=tr("Assumed range") if assumed else label,
            )
        plot.line(
            x="time",
            y="expected",
            source=source,
            line_color=range_color,
            line_width=2,
            legend_label=tr("Expected"),
        )
    if any(row["load_measured_pct"] is not None for row in history):
        plot.line(
            x="time",
            y="measured",
            source=past,
            line_color=line_color,
            line_width=2,
            legend_label=tr("Measured"),
        )
    for value in (-100, 0, 100):
        plot.add_layout(
            Span(
                location=value,
                dimension="width",
                line_color=ink,
                line_dash="solid" if value == 0 else "dashed",
            )
        )
    plot.add_layout(
        Span(
            location=to_datetime(evaluated_at).timestamp() * 1000.0 + offset_ms,
            dimension="height",
            line_color=ink,
        )
    )
    plot.add_layout(plot.legend[0], "below")
    plot.legend[0].orientation = "horizontal"
    # One entry per row: two are too wide for a phone.
    plot.legend[0].ncols = 1
    plot.toolbar.autohide = True
    bokey_apply_theme_to_plot(plot, dark)
    if dark:
        plot.legend[0].background_fill_color = "#1e1e1e"
        plot.legend[0].label_text_color = "white"
    return Bokeh(plot)


def GridLoad(eos_host: str, eos_port: Union[str, int], data: Optional[dict] = None) -> FT:
    """Show the load of the transformer as a range and the diagnosis of the connections."""
    server = f"http://{eos_host}:{eos_port}"
    dark = bool(data and data.get("dark") == "true")

    def read(path: str, **params: int) -> Any:
        answer = requests.get(f"{server}/v1/gridload/{path}", params=params, timeout=10)
        answer.raise_for_status()
        return answer.json()

    try:
        status = read("status")
        if not status["enabled"]:
            return Info(
                tr(
                    "The grid load index is switched off. Switch on gridload.enabled in the "
                    "configuration and enter your measurements."
                )
            )
        if status["missing_settings"]:
            return Info(
                tr(
                    "These settings are missing: {names}",
                    names=", ".join(status["missing_settings"]),
                )
            )
        if status["evaluated_at"] is None:
            return Info(tr("The measurements are not evaluated yet. This takes some minutes."))
        history, forecast = read("history", hours=HISTORY_HOURS), read("forecast")
    except requests.RequestException as error:
        return Error(
            tr("Can not retrieve the grid load from {server}: {err}", server=server, err=error)
        )
    parts = [_transformer_card(status["transformer"])] if status["transformer"] else []
    if not status["complete"]:
        parts.insert(0, Info(tr("Older measurements are still being evaluated.")))
    if history or forecast:
        parts.append(_chart(history, forecast, status["evaluated_at"], status["timezone"], dark))
    parts.append(_connections_card(status["connections"], status["timezone"]))
    # The page content is as wide as its widest element, so a long line would not wrap on a phone.
    return Div(*parts, cls="space-y-4", style="contain:inline-size")
