"""Plain-language setup forms backed by the existing validated configuration draft."""

import copy
import json
import math
from typing import Any

from fasthtml.common import Form, Input, Label, Option, Select
from monsterui.franken import H3, Card, P

from akkudoktoreos.config.config import SettingsEOS
from akkudoktoreos.server.dash.components import ConfigButton
from akkudoktoreos.server.dash.configdraft import (
    draft_config,
    nested_get,
    nested_set,
    stage_change,
)
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.translation import translate as tr

# Only these fields can use the simplified input path. Other settings keep their schema editor.
FIELDS: dict[str, tuple[str, str, str]] = {
    "general.latitude": (
        "location",
        "Latitude",
        "Find your coordinates in a map app. Example: 52.52. No address is sent to a lookup service.",
    ),
    "general.longitude": (
        "location",
        "Longitude",
        "Example: 13.405. Weather and solar forecasts use this location.",
    ),
    "ems.mode": (
        "horizon",
        "What should EOS do?",
        "Calculating a plan and controlling devices are different. Existing integrations may use the resulting instructions.",
    ),
    "pvforecast.provider": (
        "pv",
        "Where should the solar forecast come from?",
        "For a new installation, calculate it from your panel data. Existing forecast services need their access details below.",
    ),
    "weather.provider": (
        "weather",
        "Where should the weather forecast come from?",
        "Choose a source available for your location. Keep a working source unless you want to change it.",
    ),
    "load.provider": (
        "load",
        "How should household consumption be predicted?",
        "Start with your annual electricity usage, or keep your existing measured forecast.",
    ),
    "load.loadakkudoktor.loadakkudoktor_year_energy_kwh": (
        "load",
        "Annual household consumption (kWh/year)",
        "Use the annual consumption on your electricity bill, not the current power in watts.",
    ),
    "elecprice.provider": (
        "prices",
        "Which electricity tariff do you have?",
        "For a fixed final price use the simple form below. For dynamic prices choose your source and complete its settings.",
    ),
}

CHOICES: dict[str, dict[str | None, str]] = {
    "ems.mode": {
        "DISABLED": "Paused",
        "PREDICTION": "Update forecasts only",
        "OPTIMIZATION": "Calculate energy plans automatically",
    },
    "pvforecast.provider": {
        None: "No solar forecast (for homes without solar)",
        "PVForecastAkkudoktor": "Calculate from my panel data (Akkudoktor)",
        "PVForecastForecastSolar": "Calculate from my panel data (Forecast.Solar)",
        "PVForecastAdaptiveAkkudoktor": "Panel data with measurement correction",
        "PVForecastHomeAssistant": "Forecast already available in Home Assistant",
        "PVForecastImport": "Import my own solar forecast",
    },
    "weather.provider": {
        "OpenMeteo": "Open-Meteo weather forecast",
        "BrightSky": "Bright Sky weather forecast",
        "WeatherImport": "Import my own weather forecast",
    },
    "load.provider": {
        "LoadAkkudoktor": "Estimate from annual consumption",
        "LoadAkkudoktorAdjusted": "Annual consumption refined by measurements",
        "LoadVrm": "Use my Victron forecast",
        "LoadImport": "Import my own consumption forecast",
    },
    "elecprice.provider": {
        "ElecPriceFixed": "Fixed electricity price",
        "ElecPriceTibber": "Dynamic tariff from Tibber",
        "ElecPriceEnergyCharts": "Market prices from Energy-Charts (fees set separately)",
        "ElecPriceSMARD": "Market prices from SMARD (fees set separately)",
        "ElecPriceImport": "Import my own electricity prices",
    },
}
PRICE_KEY = "elecprice.elecpricefixed.elecprice_marketprice_amt_kwh.windows"
PRICE_NOTE = "This sets one final price for every hour and replaces existing price schedules. Separate purchase fees are turned off to avoid adding them twice. Feed-in tariffs and feed-in fees are unchanged. Only use this for a fixed all-inclusive tariff."

STEP_HELP: dict[str, str] = {
    "location": "Enter the coordinates of your home. EOS derives the time zone; only override it in special settings if necessary.",
    "horizon": "First choose whether EOS should be paused, produce forecasts or calculate plans. You can usually keep the existing planning intervals in special settings.",
    "pv": "Include roof panels and balcony solar. Add one panel group for each orientation: power in kW, direction and tilt in degrees. Do not count the same panels twice.",
    "weather": "Choose the weather source, then check the forecast page for data. Selecting a source does not prove that it is reachable.",
    "prices": "Use the price per kWh from your bill. Example: 32 cents is 0.32 in your currency per kWh. A monthly standing charge is not a per-kWh fee.",
    "load": "Your annual consumption gives EOS a starting profile. Measurement correction additionally needs a working consumption measurement source.",
    "devices": "Open the battery or device list below. Choose the matching model, then check capacity and charging limits against its data sheet. Adding a device to a plan does not by itself set up physical control.",
    "measurements": "Choose the system that supplies measurements. A battery level of 50% is a factor of 0.5 for a soc-factor input. Check units at the source; do not map a percent sensor directly to a factor input.",
    "homeassistant": "Under battery-level assignments, choose the device input and its Home Assistant sensor. Check that the sensor is available and has the expected unit. Instruction output is optional for planning; automatic execution also needs suitable automations.",
    "finish": "First apply your reviewed changes, then save them permanently. Finally open the overview and check for a current plan. Configuration checks alone do not prove that measurements or physical control work.",
}


def number(raw: Any) -> float:
    """Accept dot or comma decimals but reject ambiguous separators and nonfinite values."""
    value = float(str(raw).strip().replace(",", "."))
    if not math.isfinite(value):
        raise ValueError("A finite number is required")
    return value


def stage_simple(draft: dict[str, Any], live: dict[str, Any], data: dict[str, Any]) -> None:
    """Validate a whole simple-form submission before changing any pending draft values."""
    action = data.get("action")
    if action == "simple_field":
        key = str(data.get("key", ""))
        if key not in FIELDS:
            raise ValueError("Unsupported simple setting")
        raw = str(data.get("value", ""))
        value = json.loads(raw) if key in CHOICES else number(raw)
        effective = draft_config(draft, live)
        if key in CHOICES:
            allowed = (
                nested_get(effective, key + "s")
                if key.endswith(".provider")
                else list(CHOICES[key])
            )
            if value not in allowed and not (key == "pvforecast.provider" and value is None):
                raise ValueError("Unavailable choice")
        changes = {key: value}
    elif action == "fixed_price":
        if data.get("confirm_fixed") != "yes":
            raise ValueError("Confirm the all-inclusive tariff")
        changes = {
            PRICE_KEY: [
                {"start_time": "00:00:00", "duration": "1 day", "value": number(data.get("price"))}
            ],
            "elecprice.provider": "ElecPriceFixed",
        }
        effective = draft_config(draft, live)
        fee = effective["elecfee"]
        if fee["provider"] not in (None, "ElecFeeFixed"):
            raise ValueError("External fee source requires detailed tariff settings")
        fixed = fee["elecfeefixed"]
        if fee["provider"] == "ElecFeeFixed" and any(
            fixed[k]["windows"] for k in ("feedin_amt_kwh", "feedin_percent_amt")
        ):
            changes["elecfee.elecfeefixed.consumption_amt_kwh.windows"] = []
            changes["elecfee.elecfeefixed.consumption_percent_amt.windows"] = []
        else:
            changes["elecfee.provider"] = None
    else:
        raise ValueError("Unsupported simple action")
    candidate = draft_config(draft, live)
    for key, value in changes.items():
        nested_set(candidate, key, value)
    # Normalize nested windows exactly as the API will return them for reliable readback.
    normalized = SettingsEOS.model_validate(candidate).model_dump(mode="json")
    temporary = copy.deepcopy(draft)
    for key in changes:
        stage_change(temporary, live, key, json.dumps(nested_get(normalized, key)))
    draft["changes"] = temporary["changes"]
    draft["before"] = temporary["before"]


def _form(*children: Any, action: str) -> Any:
    """Submit a simple form to the session-isolated wizard draft."""
    return Form(
        Input(type="hidden", name="action", value=action),
        *children,
        ConfigButton(tr("Add to review"), type="submit"),
        hx_post=request_url_for("/eosdash/wizard"),
        hx_target="#page-content",
        hx_swap="innerHTML",
        cls="space-y-3",
    )


def simple_fields(step_id: str, config: dict[str, Any]) -> tuple[list[Any], set[str]]:
    """Render common fields directly; return their names to avoid duplicate schema editors."""
    cards: list[Any] = []
    handled: set[str] = set()
    for key, (step, label, help_text) in FIELDS.items():
        if step != step_id:
            continue
        if key.endswith("year_energy_kwh") and config["load"]["provider"] not in (
            "LoadAkkudoktor",
            "LoadAkkudoktorAdjusted",
        ):
            continue
        value = nested_get(config, key)
        input_id = "simple-" + key.replace(".", "-")
        if key in CHOICES:
            values = (
                nested_get(config, key + "s") if key.endswith(".provider") else list(CHOICES[key])
            )
            values = list(dict.fromkeys([value, *values]))
            if key == "pvforecast.provider" and None not in values:
                values.insert(0, None)
            editor = Select(
                *[
                    Option(
                        tr(CHOICES[key].get(v, "Choose a source" if v is None else str(v))),
                        value=json.dumps(v),
                        selected=v == value,
                    )
                    for v in values
                ],
                name="value",
                id=input_id,
                cls="uk-select w-full",
                style="max-width:100%",
            )
        else:
            editor = Input(
                type="text",
                inputmode="decimal",
                name="value",
                id=input_id,
                value="" if value is None else str(value),
                required=True,
                cls="uk-input w-full",
            )
        cards.append(
            Card(
                _form(
                    Label(tr(label), fr=input_id, cls="font-bold"),
                    P(tr(help_text)),
                    Input(type="hidden", name="key", value=key),
                    editor,
                    action="simple_field",
                )
            )
        )
        handled.add(key)
    if step_id == "prices" and config["elecfee"]["provider"] not in (None, "ElecFeeFixed"):
        cards.append(
            Card(
                P(
                    tr(
                        "Your fees come from an external source. Use the detailed tariff settings below to preserve that setup."
                    )
                )
            )
        )
    elif step_id == "prices":
        windows = nested_get(config, PRICE_KEY)
        # Never suggest an existing time-limited tariff as a constant all-day price.
        simple = (
            len(windows) == 1
            and not any(windows[0].get(k) for k in ("day_of_week", "date", "month", "end_time"))
            and str(windows[0].get("duration")) in ("1 day", "P1D", "24 hours")
            and str(windows[0].get("start_time", "")).startswith("00:00:00")
        )
        price = (
            windows[0]["value"]
            if simple and config["elecprice"]["provider"] == "ElecPriceFixed"
            else ""
        )
        cards.append(
            Card(
                _form(
                    H3(tr("Simple fixed-price tariff")),
                    P(tr(PRICE_NOTE)),
                    Label(tr("Final price per kWh (for example 0.32)"), fr="simple-final-price"),
                    Input(
                        id="simple-final-price",
                        name="price",
                        value=str(price),
                        inputmode="decimal",
                        required=True,
                        cls="uk-input w-full",
                    ),
                    Label(
                        Input(type="checkbox", name="confirm_fixed", value="yes", required=True),
                        " ",
                        tr("This is my fixed price including taxes and grid charges."),
                    ),
                    action="fixed_price",
                )
            )
        )
    return cards, handled


REVIEW_LABELS = {
    PRICE_KEY: "Electricity price schedule",
    "elecfee.provider": "Additional price charges",
    "elecfee.elecfeefixed.consumption_amt_kwh.windows": "Additional purchase charges per kWh",
    "elecfee.elecfeefixed.consumption_percent_amt.windows": "Additional purchase charges in percent",
}


def review_value(key: str, value: Any) -> str:
    """Describe common draft values without making users interpret configuration JSON."""
    if value is None:
        return tr("Not selected")
    if key in CHOICES and isinstance(value, str):
        return tr(CHOICES[key].get(value, value))
    if key == PRICE_KEY and isinstance(value, list) and len(value) == 1:
        window = value[0]
        if (
            isinstance(window, dict)
            and window.get("duration") in ("1 day", "P1D", "24 hours")
            and str(window.get("start_time", "")).startswith("00:00:00")
            and not any(window.get(k) for k in ("day_of_week", "date", "month", "end_time"))
        ):
            return tr("{value0} per kWh, all day", value0=window.get("value"))
    if isinstance(value, (dict, list)):
        return tr("{count} entries (details below)", count=len(value))
    return str(value)
