"""Setup wizard for EOSdash.

The wizard walks a new user through the configuration EOS needs before it can predict and
optimize. Every step explains a small group of settings, gives an example, reports what is
still missing and shows the configuration cards of exactly these settings - the same cards as
on the Config page.

The steps are data: add a ``WizardStep`` to ``WIZARD_STEPS`` to add a step.

The wizard keeps no state of its own. The current step travels with the requests
(``wizard_step``). Whether a step is done is checked by the EOS server
(``GET /v1/config/readiness``, see ``akkudoktoreos.config.readiness``); the wizard only shows
the result. The configuration is read and written through the EOS server only.

The configuration cards send their updates to ``/eosdash/configuration``. The wizard content
is wrapped in an element that adds ``wizard_step`` to all requests from within (``hx-vals`` is
inherited), which makes that route answer with the wizard instead of the Config page.
"""

import json
from dataclasses import dataclass
from typing import Any, Optional, Union

import requests
from fasthtml.common import A, Button, Div, Form, Input, Label, Option, Select
from monsterui.franken import (
    H3,
    Card,
    DivHStacked,
    DivLAligned,
    P,
    UkIcon,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.readiness import (
    PLANE_REQUIREMENTS,
    PV_PLANES,
    ConfigReadiness,
)
from akkudoktoreos.server.dash.components import (
    Badge,
    ConfigButton,
    Error,
    Success,
)
from akkudoktoreos.server.dash.configuration import (
    config_card,
    config_entry_change,
    config_update,
    config_update_latest,
    create_config_details,
    get_config,
    remember_eos_server,
)
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.geocoding import (
    Location,
    LocationServiceError,
    search_locations,
)
from akkudoktoreos.server.dash.markdown import Markdown
from akkudoktoreos.server.dash.translation import LANGUAGE, LANGUAGES
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.server.dash.translation import translate_readiness
from akkudoktoreos.server.location import coordinates

WIZARD_PATH = "/eosdash/wizard"

# The lookup remains read-only. Assignments are applied through the regular configuration
# update path, including its concurrent-change check.
HA_SENSOR_TARGETS = {
    "load": ("energy", "adapter.homeassistant.load_emr_entity_ids"),
    "grid_import": ("energy", "adapter.homeassistant.grid_import_emr_entity_ids"),
    "grid_export": ("energy", "adapter.homeassistant.grid_export_emr_entity_ids"),
    "pv": ("energy", "adapter.homeassistant.pv_production_emr_entity_ids"),
    "soc": ("soc", "adapter.homeassistant.device_measurement_entity_ids"),
    "device_power": ("power", "adapter.homeassistant.device_measurement_entity_ids"),
    "device_temperature": ("temperature", "adapter.homeassistant.device_measurement_entity_ids"),
    "forecast": ("forecast", "pvforecast.homeassistant.entity_id"),
}
HA_DEVICE_KEY_SUFFIXES = {"soc": "-soc-factor", "device_power": "-w", "device_temperature": "-degc"}


# ---------------------------------------------------------------------------
# Step definition
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WizardChoice:
    """Configuration values a step shows depending on the value of another one.

    Typically the settings of the selected provider.

    Attributes:
        name: Dotted name of the configuration value that decides, e.g. ``load.provider``.
            Its value may also be a list of values.
        config_names: Dotted names of the configuration values to show, by value of ``name``.
            Values that need no further settings are left out.
    """

    name: str
    config_names: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class WizardStep:
    """A step of the setup wizard.

    Attributes:
        id: Identifier of the step, used in requests.
        title: Title of the step.
        intro: Explanation of the step (Markdown).
        example: Example for the settings of the step (Markdown).
        config_names: Dotted names of the configuration values to show.
        choices: Further configuration values to show depending on the value of another one.
            They are shown right after the configuration value that decides.
        checked: Whether EOS reports what is still to do in this step. The EOS server checks the
            configuration (``GET /v1/config/readiness``); its area of the same id is the step's.
    """

    id: str
    title: str
    intro: str
    example: str = ""
    config_names: tuple[str, ...] = ()
    choices: tuple[WizardChoice, ...] = ()
    checked: bool = False


def config_value(config_details: dict[str, dict], name: str, default: Any = None) -> Any:
    """Return the current value of a configuration value.

    Args:
        config_details: Configuration details, as created by ``create_config_details``.
        name: Dotted name of the configuration value.
        default: Value to return if the configuration value is unknown.
    """
    try:
        return json.loads(config_details[name]["value"])
    except (KeyError, TypeError, ValueError):
        return default


def step_config_names(step: WizardStep, config_details: dict[str, dict]) -> list[str]:
    """Return the names of the configuration values a step shows for this configuration."""
    names: list[str] = []
    for name in step.config_names:
        names.append(name)
        for choice in step.choices:
            if choice.name != name:
                continue
            value = config_value(config_details, name)
            for chosen in value if isinstance(value, list) else [value]:
                names.extend(choice.config_names.get(str(chosen), ()))
    # A configuration value is shown once, even if several choices name it
    return [name for name in dict.fromkeys(names) if name in config_details]


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

WIZARD_STEPS: tuple[WizardStep, ...] = (
    WizardStep(
        id="start",
        title="Start",
        intro="""
This assistant takes you through the settings EOS needs before it can predict and optimize.

Each step explains a few settings, gives an example and shows the configuration cards of
these settings. The cards are the same as on the **Config** page:

- Click a card to open it. It shows the description, the type and the default of the setting.
- Type the new value into the **update** field and press Enter, or choose a value and press
  **Set**. The value is checked by EOS; if EOS rejects it, the card shows why.
- A new value is used by EOS right away. By default EOS also saves it to the configuration
  file within a minute, so it survives a restart of EOS. If you switched the automatic saving
  off, save the configuration in the last step.

Above the explanation you see all steps. A check mark means EOS has what it needs from that
step, a warning sign means something is left to do. You can leave the assistant at any time
and come back later: it reads the state from the EOS configuration.

If EOS is already configured, save a copy of the configuration on the **Admin** page before
you change it.
""",
    ),
    WizardStep(
        id="location",
        title="Location",
        intro="""
EOS needs to know where your home is. The weather forecast and the PV forecast are made for
this location, and EOS looks up your **time zone** from it. All times in the predictions and
in the plan are local times of this time zone.

- `general.latitude` - decimal degrees, north is positive.
- `general.longitude` - decimal degrees, east is positive.
- `general.timezone_override` - only needed if the time zone EOS looks up is not the one you
  want. Leave it at `null` otherwise.
""",
        example="""
A house in Munich: latitude `48.137`, longitude `11.575`. EOS looks up the time zone
`Europe/Berlin`. Three decimal places are precise enough (about 100 m).

To set the time zone yourself use an IANA name such as `Europe/Vienna`.
""",
        config_names=("general.latitude", "general.longitude", "general.timezone_override"),
        checked=True,
    ),
    WizardStep(
        id="homeassistant_access",
        title="Home Assistant connection",
        intro=(
            "Set up access now if you want to select sensors from Home Assistant in the "
            "following steps. As an add-on, leave the address and token empty to use the "
            "Supervisor. On a separate server, enter the Home Assistant address and a "
            "long-lived access token. Save each setting before testing the connection. "
            "You can skip this step and configure it later."
        ),
        config_names=("adapter.homeassistant.base_url", "adapter.homeassistant.token"),
    ),
    WizardStep(
        id="horizon",
        title="Horizons and energy management",
        intro="""
Two horizons decide how far EOS looks ahead, and the energy management decides whether and
how often EOS works on its own.

- `prediction.hours` - how many hours into the future EOS predicts PV yield, load and prices.
- `optimization.horizon_hours` - how many hours the OHMRAKEL42 plan covers. The predictions
  must cover at least this horizon, otherwise the optimization fails.
- `ems.mode` - what the energy management does in each run: `DISABLED` nothing,
  `PREDICTION` updates the predictions, `OPTIMIZATION` updates the predictions and
  calculates a new plan. Outside of Home Assistant the default is `DISABLED`, so EOS stays
  idle until you change it.
- `ems.interval` - seconds between two energy management runs.
""",
        example="""
A common setup: `prediction.hours` = `48`, `horizon_hours` = `24`, `ems.mode` =
`OPTIMIZATION` and `ems.interval` = `300`. EOS then predicts two days ahead and calculates
a plan for the next 24 hours every five minutes.

Use `PREDICTION` while you are still setting up the forecasts and want to look at them on the
**Prediction** page before EOS optimizes.
""",
        config_names=(
            "prediction.hours",
            "optimization.horizon_hours",
            "ems.mode",
            "ems.interval",
        ),
        checked=True,
    ),
    WizardStep(
        id="pv",
        title="PV system",
        intro="""
EOS predicts the yield of your PV system. Select who makes the forecast with
`pvforecast.provider`; the settings the selected provider needs appear below it.

- `PVForecastAkkudoktor`, `PVForecastAdaptiveAkkudoktor`, `PVForecastForecastSolar` and
  `PVForecastPVLib` calculate the forecast from your location and the **planes** of your PV
  system. A plane is a group of modules with the same orientation, e.g. one side of the roof.
- `PVForecastSolcast`, `PVForecastPVNode`, `PVForecastVrm` and `PVForecastHomeAssistant` take
  the forecast from a service or system that already knows your PV system. They need the
  access data of that service.
- `PVForecastImport` takes a forecast you provide as a file or as JSON.

The most important settings of a plane:

- `peakpower` - nominal power of the modules of the plane in kW. **Peak power from modules**
  below the planes calculates it from the number of modules and the Wp of one module.
  `PVForecastPVLib` does not use it: there, set `module_model`, `modules_per_string` and
  `strings_per_inverter` instead.
- `surface_azimuth` - orientation, clockwise from north: north = 0, east = 90, south = 180,
  west = 270.
- `surface_tilt` - tilt from the horizontal in degrees: 0 is flat, 90 is vertical.
- `inverter_paco` - AC power rating of the inverter in W.

To read `surface_azimuth` from a map, open an aerial view with north at the top and find the side
of the roof with the modules. The direction from the ridge down to the gutter is the one you need:
to the right is 90, to the bottom 180, to the left 270, and halfway between right and bottom 135.
On a flat roof, take the direction the modules face. An estimate is enough: being off by 10° changes
the yield only by a few percent.

If you have no PV system, EOS needs a forecast of zeros: select `PVForecastImport` and set
`pvforecast.pvforecastimport.import_json` to `{"pvforecast_ac_power": [0, 0, 0]}`, with a zero
for every hour of `prediction.hours`. EOS also needs an inverter in the step **Devices** to plan
the energy flows of the grid.
""",
        example="""
A south-facing roof with 8 kWp, 30° tilt and an 8 kW inverter: select
`PVForecastAkkudoktor`, open `pvforecast.planes`, add a plane and set `peakpower` = `8`,
`surface_azimuth` = `180`, `surface_tilt` = `30` and `inverter_paco` = `8000`.

An east/west roof is two planes, one with `surface_azimuth` = `90` and one with `270`, each
with the peak power of its side.
""",
        config_names=("pvforecast.provider",),
        choices=(
            WizardChoice(
                "pvforecast.provider",
                {
                    "PVForecastAkkudoktor": ("pvforecast.planes",),
                    "PVForecastAdaptiveAkkudoktor": ("pvforecast.planes",),
                    "PVForecastForecastSolar": (
                        "pvforecast.planes",
                        "pvforecast.forecastsolar.api_key",
                    ),
                    "PVForecastPVLib": ("pvforecast.planes",),
                    "PVForecastPVNode": (
                        "pvforecast.pvnode.api_key",
                        "pvforecast.pvnode.site_id",
                        "pvforecast.planes",
                    ),
                    "PVForecastSolcast": (
                        "pvforecast.solcast.api_key",
                        "pvforecast.solcast.site_id",
                    ),
                    "PVForecastVrm": ("pvforecast.vrm.site_id", "pvforecast.vrm.token"),
                    "PVForecastHomeAssistant": (
                        "pvforecast.homeassistant.entity_id",
                        "pvforecast.homeassistant.base_url",
                        "pvforecast.homeassistant.token",
                        "pvforecast.homeassistant.attribute",
                        "pvforecast.homeassistant.datetime_key",
                        "pvforecast.homeassistant.value_key",
                        "pvforecast.homeassistant.value_unit",
                    ),
                    "PVForecastImport": (
                        "pvforecast.pvforecastimport.import_file_path",
                        "pvforecast.pvforecastimport.import_json",
                    ),
                },
            ),
        ),
        checked=True,
    ),
    WizardStep(
        id="weather",
        title="Weather",
        intro="""
The weather forecast gives EOS the outside temperature, the irradiance and the cloud cover
at your location. You see it on the **Prediction** page, and `PVForecastPVLib` calculates
the PV forecast from it.

Select the service with `weather.provider`: `BrightSky`, `ClearOutside` or `OpenMeteo`
retrieve the forecast for your location, `WeatherImport` takes a forecast you provide.
""",
        example="""
To use Open-Meteo, select `OpenMeteo` from the list and press **Set**. It uses the
location from the **Location** step.
""",
        config_names=("weather.provider",),
        choices=(
            WizardChoice(
                "weather.provider",
                {
                    "WeatherImport": (
                        "weather.weatherimport.import_file_path",
                        "weather.weatherimport.import_json",
                    ),
                },
            ),
        ),
        checked=True,
    ),
    WizardStep(
        id="prices",
        title="Prices and fees",
        intro="""
EOS optimizes costs, so it needs to know what electricity from the grid costs and what you
get for the energy you feed in. Three predictions work together:

- `elecprice.provider` - the electricity price. The market price providers
  (`ElecPriceAkkudoktor`, `ElecPriceEnergyCharts`, `ElecPriceResidualLoad`,
  `ElecPriceSMARD`) deliver the raw market price **without** fees. `ElecPriceTibber`
  delivers your Tibber price, which already includes taxes and grid fees.
  `ElecPriceResidualLoad` is for the bidding zone `DE-LU`: day-ahead prices from SMARD and
  Energy-Charts, plus a residual-load model for the days after the published ones (D+2 to D+5).
  `ElecPriceFixed` uses prices you set for time windows of the day.
- `elecfee.provider` - what is added to the raw price. With `ElecFeeFixed` you set a fee per
  kWh (grid fee, levies, the margin of your supplier) and a surcharge in percent (VAT). The
  price EOS uses is `(raw price + fee per kWh) * (100 + percent) / 100`.
- `feedintariff.provider` - what you get per kWh fed into the grid. `FeedInTariffFixed` uses
  the tariff you set; the other providers use market prices, for direct marketing.

Prices and fees are amounts of your currency per kWh, e.g. `0.30` for 30 ct/kWh.
""",
        example="""
A dynamic tariff in Germany: `elecprice.provider` = `ElecPriceEnergyCharts` with bidding zone
`DE-LU`, `elecfee.provider` = `ElecFeeFixed` with `consumption_amt_kwh` = `0.15` (all fees
per kWh without VAT) and `consumption_percent_amt` = `19` (VAT), each in one time window
that covers the whole day.

A fixed tariff of 32 ct/kWh including everything: `elecprice.provider` = `ElecPriceFixed`
with one time window of `0.32`, and no `elecfee.provider`.

A fixed feed-in tariff of 7.86 ct/kWh: `feedintariff.provider` = `FeedInTariffFixed` with one
time window of `0.0786`.
""",
        config_names=("elecprice.provider", "elecfee.provider", "feedintariff.provider"),
        choices=(
            WizardChoice(
                "elecprice.provider",
                {
                    "ElecPriceEnergyCharts": ("elecprice.energycharts.bidding_zone",),
                    "ElecPriceFixed": (
                        "elecprice.elecpricefixed.elecprice_marketprice_amt_kwh.windows",
                    ),
                    "ElecPriceImport": (
                        "elecprice.elecpriceimport.import_file_path",
                        "elecprice.elecpriceimport.import_json",
                    ),
                    "ElecPriceSMARD": ("elecprice.smard.region", "elecprice.smard.filter_id"),
                    "ElecPriceTibber": (
                        "elecprice.tibber.access_token",
                        "elecprice.tibber.home_id",
                    ),
                },
            ),
            WizardChoice(
                "elecfee.provider",
                {
                    "ElecFeeFixed": (
                        "elecfee.elecfeefixed.consumption_amt_kwh.windows",
                        "elecfee.elecfeefixed.consumption_percent_amt.windows",
                        "elecfee.elecfeefixed.feedin_amt_kwh.windows",
                        "elecfee.elecfeefixed.feedin_percent_amt.windows",
                    ),
                    "ElecFeeImport": (
                        "elecfee.elecfeeimport.import_file_path",
                        "elecfee.elecfeeimport.import_json",
                    ),
                },
            ),
            WizardChoice(
                "feedintariff.provider",
                {
                    "FeedInTariffDvhubOnline": ("feedintariff.dvhubonline.zone",),
                    "FeedInTariffEnergyCharts": ("feedintariff.energycharts.bidding_zone",),
                    "FeedInTariffFixed": (
                        "feedintariff.feedintarifffixed.feed_in_tariff_amt_kwh.windows",
                    ),
                    "FeedInTariffImport": (
                        "feedintariff.feedintariffimport.import_file_path",
                        "feedintariff.feedintariffimport.import_json",
                    ),
                    # Shares the access token of the electricity price
                    "FeedInTariffTibber": (
                        "elecprice.tibber.access_token",
                        "elecprice.tibber.home_id",
                    ),
                },
            ),
        ),
        checked=True,
    ),
    WizardStep(
        id="load",
        title="Load",
        intro="""
EOS needs a forecast of the electricity your household consumes. Select it with
`load.provider`:

- `LoadAkkudoktor` - a generic load profile, scaled to your yearly consumption.
- `LoadAkkudoktorAdjusted` - the same profile, refined with your measured consumption. It
  needs load measurements, see the **Measurements** step.
- `LoadVrm` - the forecast of the Victron Remote Management (VRM) portal.
- `LoadImport` - a forecast you provide as a file or as JSON.
""",
        example="""
A household that consumes 4500 kWh per year: `load.provider` = `LoadAkkudoktor` and
`load.loadakkudoktor.loadakkudoktor_year_energy_kwh` = `4500`. You find the yearly
consumption on your electricity bill.
""",
        config_names=("load.provider",),
        choices=(
            WizardChoice(
                "load.provider",
                {
                    "LoadAkkudoktor": ("load.loadakkudoktor.loadakkudoktor_year_energy_kwh",),
                    "LoadAkkudoktorAdjusted": (
                        "load.loadakkudoktor.loadakkudoktor_year_energy_kwh",
                    ),
                    "LoadVrm": ("load.vrm.site_id", "load.vrm.token"),
                    "LoadImport": (
                        "load.loadimport.import_file_path",
                        "load.loadimport.import_json",
                    ),
                },
            ),
        ),
        checked=True,
    ),
    WizardStep(
        id="devices",
        title="Devices",
        intro="""
Tell EOS which devices it plans for. Each kind of device has its own card; open it to add a
device or to change one.

- `devices.batteries` - stationary batteries.
- `devices.inverters` - inverters that connect PV and battery to the house.
- `devices.electric_vehicles` - the batteries of electric vehicles.
- `devices.home_appliances` - appliances EOS may shift in time, e.g. a dishwasher.

Every device has a `device_id`. Choose a short name and keep it: EOS names the measurements
of the device after it, e.g. `battery1-soc-factor` for the state of charge of `battery1`.

Batteries, electric vehicles and inverters take their technical data from a **profile**:
`battery_profile` defaults to `generic-lfp` for home batteries and `generic-ev` for electric
vehicles including the on-board charger. The default `inverter_profile` is `generic-hybrid`.
Its 13 W standby estimate can be set to zero in a copy of the profile if the load
forecast already includes it.
A profile holds the efficiency curves and the power limits of a model; the **Profiles** page
shows and edits them. Whatever differs for your unit goes into `profile_adjustment`. The
packaged profiles are generic and know no size, so set it there:

- battery and electric vehicle: `profile_adjustment.nominal_capacity_wh` - capacity in Wh,
  and optionally `profile_adjustment.max_charge_power_w` /
  `profile_adjustment.max_discharge_power_w` - the limits of your installation in W.
- inverter: `profile_adjustment.nominal_power_w` - nominal AC power in W.

Also important for a battery: `min_soc_percentage` and `max_soc_percentage` - the range of
the state of charge EOS may use.
""",
        example="""
**Battery** - a 10 kWh battery that charges with up to 5 kW and shall never go below 10 %:
add a battery with `device_id` = `battery1`, in `profile_adjustment`
`nominal_capacity_wh` = `10000` and `max_charge_power_w` = `5000`, and
`min_soc_percentage` = `10`, `max_soc_percentage` = `100`.

**Inverter** - a 10 kW inverter the battery is connected to: add an inverter with
`device_id` = `inverter1`, `profile_adjustment.nominal_power_w` = `10000` and
`battery_id` = `battery1`.

**Electric vehicle** - a car with a 60 kWh battery at an 11 kW wallbox that shall be charged
to 80 % by 7 o'clock in the morning: add an electric vehicle with `device_id` = `ev1`, in
`profile_adjustment` `nominal_capacity_wh` = `60000` and `max_charge_power_w` = `11000`, and
`min_soc_percentage` = `80` (for
an electric vehicle this is the state of charge to reach) and
`min_soc_deadline_datetime` = `2026-07-16T07:00:00` (the departure).

**Home appliance** - a dishwasher that needs 1.5 kWh in a run of 3 hours and may run once
between 10:00 and 16:00: add a home appliance with `device_id` = `dishwasher`,
`consumption_wh` = `1500`, `duration_h` = `3` and
`time_windows` = `{"windows": [{"start_time": "10:00", "duration": "6 hours"}]}`.
""",
        config_names=(
            "devices.batteries",
            "devices.inverters",
            "devices.electric_vehicles",
            "devices.home_appliances",
        ),
        checked=True,
    ),
    WizardStep(
        id="measurements",
        title="Measurements",
        intro="""
To plan a battery or an electric vehicle EOS must know its **current state of charge**. The
measurement is named `<device_id>-soc-factor` and is a factor from `0.0` (empty) to `1.0`
(full) - not a percentage. It must be fresh: OHMRAKEL42 does not use a state
of charge older than `optimization.measurement_max_age_seconds` and then assumes an
**empty** battery (0 %). The Home Assistant adapter converts an entity reported in percent
to this factor.

There are two ways to get measurements into EOS:

- An adapter, selected with `adapter.provider`. With `HomeAssistant` EOS reads the
  measurements from Home Assistant entities before each energy management run and writes
  its instructions back to Home Assistant. EOS can connect as an add-on or from another
  server; the next step explains it. With `NodeRED` EOS sends its instructions to a
  Node-RED flow; the measurements still have to come from your flow.
- Your own system sends each value to the EOS server with `PUT /v1/measurement/value`.

Energy meter readings are optional. They are meter readings in kWh that only count up, not
the current power. With `LoadAkkudoktorAdjusted` EOS uses the load meter readings to adapt
the load forecast to your household; list their measurement keys in
`measurement.load_emr_keys`. The Home Assistant adapter does this on its own for the
entities it reads.
""",
        example="""
Your own system, e.g. a Node-RED flow or a script, at least every five minutes:
`PUT /v1/measurement/value?datetime=2026-01-31T12:00:00&key=battery1-soc-factor&value=0.55`

Home Assistant: select `HomeAssistant` in `adapter.provider` and continue with the next
step.
""",
        config_names=(
            "adapter.provider",
            "measurement.load_emr_keys",
            "optimization.measurement_max_age_seconds",
        ),
        choices=(
            WizardChoice(
                "adapter.provider",
                {
                    "NodeRED": ("adapter.nodered.host", "adapter.nodered.port"),
                },
            ),
        ),
        checked=True,
    ),
    WizardStep(
        id="homeassistant",
        title="Home Assistant",
        intro="""
Skip this step if you do not use Home Assistant.

**As a Home Assistant add-on** EOS talks to Home Assistant through the API of the add-on
system, with the access Home Assistant grants the add-on: leave `base_url` and `token` empty.
**If EOS runs somewhere else**, e.g. next to Home Assistant Container, set `base_url` to the
address of Home Assistant, e.g. `http://homeassistant.local:8123`, and `token` to a long-lived
access token (Home Assistant: *Profile → Security → Long-lived access tokens*). Instead of the
configuration file, the token can also come from the environment variable
`EOS_ADAPTER__HOMEASSISTANT__TOKEN`.

Select `HomeAssistant` in `adapter.provider` (step **Measurements**). Before each energy
management run EOS then **reads** from Home Assistant:

- `device_measurement_entity_ids` - the current state of your devices, above all the state
  of charge: map `<device_id>-soc-factor` to an entity in percent or a factor from `0.0` to
  `1.0`. EOS converts an entity with unit `%` to a factor. Without a usable reading EOS plans
  with an empty battery.
- `load_emr_entity_ids`, `pv_production_emr_entity_ids`, `grid_import_emr_entity_ids`,
  `grid_export_emr_entity_ids` - optional energy meter readings in **kWh** that only count
  up (`state_class: total_increasing`), not power sensors in W. EOS uses the entity IDs as
  measurement keys and adds them to `measurement.*_emr_keys` on its own.
- `config_entity_ids` - optional: configuration values taken from entities, e.g. a battery
  capacity an integration reports. The key is the path of the setting with `/`, and devices
  are addressed by their `device_id`:
  `devices/batteries/battery1/profile_adjustment/nominal_capacity_wh`. For settings in W,
  Wh, kW or kWh, EOS converts the unit of the entity, e.g. from kW to W.

After each run EOS **writes** to Home Assistant:

- `device_instruction_entity_ids` - one entity per device, named `sensor.eos_<device_id>`,
  e.g. `sensor.eos_battery1`. The state is the operation mode EOS wants right now in lower
  case, e.g. `self_consumption`, `forced_charge` or `idle`; the attribute
  `operation_mode_factor` says how much, from `0.0` to `1.0`.
- `solution_entity_ids` - optional values of the current plan for dashboards and debugging,
  named `sensor.eos_<solution key>`, e.g. `sensor.eos_battery1_soc_factor`.

EOS only writes the entities you list. The **Config** page shows read-only lists to pick
from: `adapter.homeassistant.homeassistant_entity_ids` has the entities of Home Assistant,
`adapter.homeassistant.eos_device_instruction_entity_ids` and
`adapter.homeassistant.eos_solution_entity_ids` have the names EOS can write. The
instruction names appear after the first optimization.

**EOS does not switch anything itself.** Write an automation in Home Assistant that reacts to
`sensor.eos_<device_id>` and controls your inverter, wallbox or appliance. The entities EOS
writes have no unique ID: to use them in dashboards or the history, wrap them in template
sensors.
""",
        example="""
A battery `battery1` whose integration reports the state of charge in percent as
`sensor.battery_soc`. EOS can read it directly and convert percent to a factor. To reject readings
outside 0% to 100% in Home Assistant, you can optionally use this template sensor:

```yaml
template:
  - sensor:
      - name: "Battery1 SoC Factor"
        unique_id: "battery1_soc_factor"
        availability: "{{ states('sensor.battery_soc') | is_number and 0 <= (states('sensor.battery_soc') | float(-1)) <= 100 }}"
        state: "{{ (states('sensor.battery_soc') | float / 100) | round(3) }}"
```

The template sensor becomes unavailable if the reading is missing or outside the 0% to 100% range.
EOS skips the measurement and reports `battery_soc_missing` if it has no other valid SoC.

In EOS set:

- `device_measurement_entity_ids` = `{"battery1-soc-factor": "sensor.battery1_soc_factor"}`
- `load_emr_entity_ids` = `["sensor.house_consumption_total_kwh"]`
- `device_instruction_entity_ids` = `["sensor.eos_battery1"]`

Then let Home Assistant follow the instruction. The state is the operation mode, the attribute
`operation_mode_factor` is the share of the highest power EOS plans the battery with:

- `self_consumption` - the battery supplies the house with at most the factor of its power.
- `forced_charge` - charge from the grid with the factor of the charging power.
- `grid_support_export` - feed the battery into the grid with the factor of its power.
- `non_export` - charge from PV, but do **not** discharge.
- `idle` - neither charge nor discharge.

An automation must handle every mode: a battery that discharges while EOS asks for `idle` or
`non_export` is empty when EOS has planned to use it. Replace the actions with the ones of your
inverter integration, and `5000` with this power in W. It is the power of your battery in EOS. If
EOS gets the battery temperature, the power is lower in cold and heat: `5000` is then too much.

```yaml
automation:
  - alias: "EOS battery1 instruction"
    triggers:
      - trigger: state
        entity_id: sensor.eos_battery1
    actions:
      - choose:
          - conditions: "{{ trigger.to_state.state == 'forced_charge' }}"
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.inverter_grid_charge_power
                data:
                  value: "{{ 5000 * trigger.to_state.attributes.operation_mode_factor }}"
              - action: select.select_option
                target:
                  entity_id: select.inverter_battery_mode
                data:
                  option: "Charge from grid"
          - conditions: "{{ trigger.to_state.state == 'self_consumption' }}"
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.inverter_discharge_power
                data:
                  value: "{{ 5000 * trigger.to_state.attributes.operation_mode_factor }}"
              - action: select.select_option
                target:
                  entity_id: select.inverter_battery_mode
                data:
                  option: "Self consumption"
          - conditions: "{{ trigger.to_state.state == 'grid_support_export' }}"
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.inverter_discharge_power
                data:
                  value: "{{ 5000 * trigger.to_state.attributes.operation_mode_factor }}"
              - action: select.select_option
                target:
                  entity_id: select.inverter_battery_mode
                data:
                  option: "Feed into grid"
          - conditions: "{{ trigger.to_state.state == 'non_export' }}"
            sequence:
              - action: select.select_option
                target:
                  entity_id: select.inverter_battery_mode
                data:
                  option: "Charge from PV only"
          - conditions: "{{ trigger.to_state.state == 'idle' }}"
            sequence:
              - action: select.select_option
                target:
                  entity_id: select.inverter_battery_mode
                data:
                  option: "Stop"
        default:
          # The entity is unavailable or has a mode that you have not set up
          - action: persistent_notification.create
            data:
              title: "EOS battery1"
              message: "No action for the state {{ trigger.to_state.state }}"
```

This is only the basis of a control: also decide what your inverter shall do when EOS does not
send new instructions, e.g. because it is stopped.
""",
        config_names=(
            "adapter.homeassistant.base_url",
            "adapter.homeassistant.token",
            "adapter.homeassistant.device_measurement_entity_ids",
            "adapter.homeassistant.load_emr_entity_ids",
            "adapter.homeassistant.pv_production_emr_entity_ids",
            "adapter.homeassistant.grid_import_emr_entity_ids",
            "adapter.homeassistant.grid_export_emr_entity_ids",
            "adapter.homeassistant.config_entity_ids",
            "adapter.homeassistant.device_instruction_entity_ids",
            "adapter.homeassistant.publish_plan_status",
            "adapter.homeassistant.solution_entity_ids",
        ),
        checked=True,
    ),
    WizardStep(
        id="finish",
        title="Finish",
        intro="""
Below is what the steps of this assistant found. Go back to a step to complete it.

EOS saves changes of the configuration to the configuration file on its own if
`general.config_save_mode` is `AUTOMATIC`, which is the default. With `MANUAL` your settings
are lost when EOS restarts unless you save them. **Save configuration** writes the
configuration file right now in both modes.

All other settings of EOS are on the **Config** page.

Then look at the **Prediction** page to check the forecasts and at the **Plan** page for the
result of the optimization.
""",
        config_names=("general.config_save_mode",),
    ),
)


def wizard_step(step_id: Optional[str]) -> WizardStep:
    """Return the step with the given id, or the first step if there is no such step."""
    for step in WIZARD_STEPS:
        if step.id == step_id:
            return step
    return WIZARD_STEPS[0]


def step_todo(step: WizardStep, readiness: Optional[ConfigReadiness]) -> list[str]:
    """Return what is still to do in a step, as the EOS server reports it.

    Args:
        step: The step.
        readiness: The readiness the EOS server reports, or None if it is unknown.
    """
    if not step.checked or readiness is None:
        return []
    return readiness.areas.get(step.id, [])


def step_hints(step: WizardStep, readiness: Optional[ConfigReadiness]) -> list[str]:
    """Return the advice for optional settings of a step, as the EOS server reports it.

    Args:
        step: The step.
        readiness: The readiness the EOS server reports, or None if it is unknown.
    """
    if not step.checked or readiness is None:
        return []
    return readiness.hints.get(step.id, [])


def get_readiness(eos_host: str, eos_port: Union[str, int]) -> Optional[ConfigReadiness]:
    """Read from the EOS server what is still to do, by area.

    Returns:
        The readiness, or None if the EOS server does not answer.
    """
    server = f"http://{eos_host}:{eos_port}"
    try:
        result = requests.get(f"{server}/v1/config/readiness", timeout=10)
        result.raise_for_status()
        return ConfigReadiness.model_validate(result.json())
    except (requests.exceptions.RequestException, ValueError):
        # A pydantic ValidationError is a ValueError
        return None


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def save_config(eos_host: str, eos_port: Union[str, int]) -> Any:
    """Let the EOS server save the configuration to its configuration file.

    Returns:
        A success or an error message.
    """
    server = f"http://{eos_host}:{eos_port}"
    try:
        result = requests.put(f"{server}/v1/config/file", timeout=10)
        result.raise_for_status()
        config_file_path = result.json()["general"]["config_file_path"]
    except requests.exceptions.HTTPError as e:
        try:
            detail = result.json().get("detail", result.text)
        except ValueError:
            detail = result.text
        return Error(
            tr(
                "Can not save the configuration on '{host}': {error}, {detail}",
                host=eos_host,
                error=e,
                detail=detail,
            )
        )
    except Exception as e:
        return Error(
            tr("Can not save the configuration on '{host}': {error}", host=eos_host, error=e)
        )
    return Success(
        tr(
            "Saved the configuration to '{path}' on '{host}'.",
            path=config_file_path,
            host=eos_host,
        )
    )


def peakpower_from_modules(modules: Any, module_power: Any) -> float:
    """Return the peak power in kW of a number of modules of the same power.

    Args:
        modules: Number of modules, a positive integer.
        module_power: Peak power of one module in Wp, a positive number.

    Raises:
        ValueError: A value is missing or out of range.
    """
    try:
        count = int(str(modules))
        power = float(str(module_power).replace(",", "."))
    except ValueError:
        raise ValueError(tr("Enter the number of modules and the Wp of one module.")) from None
    if count < 1 or not 0.0 < power <= 2000.0:
        raise ValueError(
            tr(
                "The number of modules must be at least 1 and the Wp of one module between 0 and 2000."
            )
        )
    return round(count * power / 1000.0, 3)


def set_peakpower_from_modules(eos_host: str, eos_port: Union[str, int], data: dict) -> Any:
    """Set the peak power of a plane from its module count and the Wp of one module.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (dict): Request data with the index of the plane in ``plane``, the planes as the form
            showed them as JSON text in ``shown``, the number of modules in ``modules`` and the
            Wp of one module in ``module_power``.

    Returns:
        A success or an error message.
    """
    try:
        peakpower = peakpower_from_modules(data.get("modules"), data.get("module_power"))
    except ValueError as e:
        return Error(str(e))
    index = str(data.get("plane"))
    try:
        shown = json.loads(data["shown"])[int(index)]
    except (IndexError, KeyError, TypeError, ValueError):
        return Error(tr("Select a plane."))
    # EOS adds planes up to an index that does not exist, so the plane has to be the one shown.
    config_entry_change(
        eos_host,
        eos_port,
        {
            "key": PV_PLANES,
            "action": "change_entry",
            "entry_key": index,
            "entry": json.dumps(shown),
            "change": json.dumps({"peakpower": peakpower}),
        },
    )
    error = config_update_latest[PV_PLANES]["error"]
    if error:
        return Error(str(error))
    key = f"{PV_PLANES}.{index}.peakpower"
    # The card of the value would still show the error of an earlier change
    config_update_latest.pop(key, None)
    return Success(tr("Set {key} to {value} kW.", key=key, value=peakpower))


def location_search(
    data: dict, eos_host: str, eos_port: Union[str, int]
) -> tuple[list[Location], Any]:
    """Handle a search or apply a selected location through the EOS configuration API."""
    action = data.get("action")
    if action == "search_location":
        try:
            locations = search_locations(str(data.get("location_query", "")), LANGUAGE.get())
        except ValueError:
            return [], Error(
                tr("Enter a place or postal code with 2 to 120 characters, or try again.")
            )
        except (LocationServiceError, requests.RequestException):
            return [], Error(
                tr("Location search is unavailable. Try again or enter coordinates manually.")
            )
        if not locations:
            return [], P(tr("No places found. Try another search or enter coordinates manually."))
        return locations, None
    if action == "apply_location":
        try:
            lat, lon = coordinates(data.get("latitude"), data.get("longitude"))
            response = requests.put(
                f"http://{eos_host}:{eos_port}/v1/config",
                json={"general": {"latitude": lat, "longitude": lon}},
                timeout=10,
            )
            response.raise_for_status()
        except (ValueError, TypeError, OverflowError, requests.RequestException):
            return [], Error(
                tr(
                    "Could not confirm the location update. Check the displayed coordinates before trying again."
                )
            )
        return [], Success(tr("Location applied. You can adjust the coordinates below."))
    return [], None


def _apply_location_button(latitude: float, longitude: float) -> Button:
    """Apply a confirmed pair from either location source through the same wizard action."""
    return ConfigButton(
        tr("Use this location"),
        hx_post=request_url_for(WIZARD_PATH),
        hx_target="#page-content",
        hx_swap="innerHTML",
        hx_vals=json.dumps(
            {"action": "apply_location", "latitude": latitude, "longitude": longitude}
        ),
    )


def _homeassistant_location_preview(eos_host: str, eos_port: Union[str, int]) -> Div:
    """Ask the selected EOS server for a preview, leaving the rest of the form in place."""
    try:
        response = requests.get(
            f"http://{eos_host}:{eos_port}/v1/homeassistant/location", timeout=10
        )
        if response.status_code == 503:
            return Error(
                tr("Set up access in the Home Assistant step or enter coordinates manually.")
            )
        response.raise_for_status()
        location = response.json()
        if not isinstance(location, dict):
            raise ValueError("Invalid location")
        lat, lon = coordinates(location.get("latitude"), location.get("longitude"))
    except (ValueError, TypeError, OverflowError, requests.RequestException):
        return Error(
            tr(
                "Could not read the Home Assistant location. Try again or enter coordinates manually."
            )
        )

    return Div(
        P(tr("Latitude"), f" {lat}° · ", tr("Longitude"), f" {lon}°"),
        Div(
            _apply_location_button(lat, lon),
            Button(
                tr("Dismiss"),
                type="button",
                cls="px-4 py-2 rounded border",
                hx_post=request_url_for(WIZARD_PATH),
                hx_target="#wizard-ha-preview",
                hx_vals=json.dumps({"action": "dismiss_homeassistant_location"}),
            ),
            cls="flex flex-wrap gap-2",
        ),
        cls="space-y-2 mt-2",
    )


def _homeassistant_connection_status(eos_host: str, eos_port: Union[str, int]) -> Div:
    """Check the saved access without replacing in-progress form values."""
    try:
        response = requests.get(
            f"http://{eos_host}:{eos_port}/v1/homeassistant/connection", timeout=10
        )
        if response.status_code == 503:
            return Error(tr("Save the Home Assistant address and token first."))
        if response.status_code == 502:
            try:
                problem = response.json()
            except ValueError:
                problem = {}
            if (
                isinstance(problem, dict)
                and problem.get("title") == "Home Assistant authentication failed"
            ):
                return Error(tr("Home Assistant rejected the access token."))
        response.raise_for_status()
        if response.json() != {"connected": True}:
            raise ValueError("Invalid connection status")
    except (ValueError, requests.RequestException):
        return Error(tr("Could not connect to Home Assistant. Check the address and network."))
    return Success(tr("Connected to Home Assistant."))


def _homeassistant_forecast_preview(eos_host: str, eos_port: Union[str, int]) -> Div:
    """Display a bounded preview of the saved Home Assistant PV forecast."""
    try:
        response = requests.get(
            f"http://{eos_host}:{eos_port}/v1/homeassistant/forecast", timeout=15
        )
        response.raise_for_status()
        preview = response.json()
        if not isinstance(preview, dict) or not isinstance(preview.get("entries"), list):
            raise ValueError("Invalid forecast preview")
    except (ValueError, requests.RequestException):
        return Error(
            tr("Could not read the PV forecast. Check the entity, attribute and access settings.")
        )
    return Div(
        P(tr("Usable forecast entries: {count}", count=preview.get("usable_count", 0))),
        P(tr("Skipped entries: {count}", count=preview.get("skipped_count", 0))),
        *[
            P(f"{entry['datetime']} · {entry['watts']} W")
            for entry in preview["entries"]
            if isinstance(entry, dict) and "datetime" in entry and "watts" in entry
        ],
    )


def HomeAssistantSensorSearch(config_details: dict[str, dict], step_id: str) -> Card:
    """Offer an explicit sensor lookup and keep manual configuration available."""
    targets = [
        ("load", tr("Household or heat pump energy")),
        ("grid_import", tr("Grid import energy")),
        ("grid_export", tr("Grid export energy")),
        ("pv", tr("PV production energy")),
        ("soc", tr("Device state of charge")),
        ("device_power", tr("Device power")),
        ("device_temperature", tr("Device temperature")),
        ("forecast", tr("PV forecast entity")),
    ]
    default = {"load": "load", "pv": "pv", "devices": "soc"}.get(step_id, "load")
    measurement_keys = config_value(config_details, "devices.measurement_keys", []) or []
    device_keys = [
        key
        for key in measurement_keys
        if isinstance(key, str) and key.endswith(tuple(HA_DEVICE_KEY_SUFFIXES.values()))
    ]
    return Card(
        P(
            tr(
                "Choose a Home Assistant sensor for an EOS setting. Search does not change settings."
            )
        ),
        P(tr("Add separate consumption meters only if they do not count the same energy twice.")),
        P(
            tr(
                "A grid import meter alone may not include solar power used in the house. For the load forecast, select total consumption including self-consumption."
            )
        ),
        P(
            tr(
                "To read measurements during a run, select HomeAssistant in adapter.provider in the Measurements step."
            )
        ),
        P(
            tr(
                "Use a measured power value, not a setpoint. Check its direction and sign; EOS does not invert it."
            )
        ),
        P(
            tr(
                "For state of charge without a unit, select only a factor from 0 to 1; EOS converts values with unit % automatically."
            )
        ),
        Form(
            Input(type="hidden", name="action", value="search_homeassistant_sensors"),
            Label(tr("Purpose"), fr="wizard-ha-sensor-target", cls="block"),
            Select(
                *[
                    Option(label, value=target, selected=target == default)
                    for target, label in targets
                ],
                id="wizard-ha-sensor-target",
                name="ha_target",
                cls="w-full border rounded px-3 py-2",
            ),
            Label(tr("Device measurement"), fr="wizard-ha-device-key", cls="block"),
            Select(
                Option(tr("Select a device measurement"), value=""),
                *[Option(key, value=key) for key in device_keys],
                id="wizard-ha-device-key",
                name="ha_device_key",
                cls="w-full border rounded px-3 py-2",
            ),
            Label(tr("Name or entity ID"), fr="wizard-ha-sensor-query", cls="block"),
            Input(
                id="wizard-ha-sensor-query",
                name="ha_query",
                maxlength="100",
                cls="w-full border rounded px-3 py-2",
            ),
            Button(tr("Find sensors"), type="submit", cls="px-4 py-2 rounded border"),
            enctype="application/x-www-form-urlencoded",
            hx_post=request_url_for(WIZARD_PATH),
            hx_target="#wizard-ha-sensor-results",
            hx_swap="innerHTML",
            cls="space-y-2",
        ),
        Div(id="wizard-ha-sensor-results", aria_live="polite"),
        header=H3(tr("Find Home Assistant sensors")),
        cls="space-y-2",
    )


def _homeassistant_sensor_preview(eos_host: str, eos_port: Union[str, int], data: dict) -> Div:
    """Show compatible candidates without changing the EOS configuration."""
    target = data.get("ha_target")
    if target not in HA_SENSOR_TARGETS:
        return Error(tr("Select a sensor purpose."))
    role, config_name = HA_SENSOR_TARGETS[target]
    query = str(data.get("ha_query", "")).strip()
    if len(query) > 100:
        return Error(tr("The sensor search is too long."))
    try:
        config = get_config(eos_host, eos_port)
        if not config:
            raise ValueError("EOS configuration unavailable")
        details = create_config_details(ConfigEOS, config)
        current = config_value(details, config_name)
        device_key = str(data.get("ha_device_key") or data.get("ha_soc_key") or "")
        if target in HA_DEVICE_KEY_SUFFIXES:
            keys = config_value(details, "devices.measurement_keys", []) or []
            if device_key not in keys or not device_key.endswith(HA_DEVICE_KEY_SUFFIXES[target]):
                return Error(tr("Select a matching device measurement first."))
        response = requests.get(
            f"http://{eos_host}:{eos_port}/v1/homeassistant/entities",
            params={"role": role, "search": query},
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or not isinstance(result.get("entities"), list):
            raise ValueError("Invalid sensor list")
    except (ValueError, TypeError, requests.RequestException):
        return Error(
            tr("Could not read Home Assistant sensors. Check the connection and try again.")
        )

    entities = result["entities"]
    if not entities:
        return P(
            tr("No compatible sensors found. Try another search or enter the entity ID manually.")
        )
    rows = []
    for entity in entities:
        if not isinstance(entity, dict) or not isinstance(entity.get("entity_id"), str):
            continue
        entity_id = entity["entity_id"]
        label = f"{entity.get('name', entity_id)} · {entity_id}"
        if entity.get("state"):
            state = entity["state"]
            state_text = (
                tr("unknown")
                if state == "unknown"
                else (tr("unavailable") if state == "unavailable" else state)
            )
            label += f" · {state_text}"
            if entity.get("unit") and state not in ("unknown", "unavailable"):
                label += f" {entity['unit']}"
        rows.append(
            Div(
                P(label),
                P(tr("Last updated"), ": ", entity.get("last_updated") or tr("unknown")),
                Button(
                    tr("Use this sensor"),
                    type="button",
                    hx_post=request_url_for(WIZARD_PATH),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_vals=json.dumps(
                        {
                            "action": "assign_homeassistant_sensor",
                            "ha_target": target,
                            "ha_device_key": device_key,
                            "entity_id": entity_id,
                            "shown": json.dumps(current),
                        }
                    ),
                    cls="px-4 py-2 rounded border",
                ),
                cls="border-t py-2",
            )
        )
    return Div(
        P(tr("More sensors match. Refine the search.")) if result.get("truncated") else None,
        *rows,
    )


def _assign_homeassistant_sensor(eos_host: str, eos_port: Union[str, int], data: dict) -> None:
    """Assign a selected sensor using the existing optimistic-concurrency update path."""
    target = data.get("ha_target")
    if target not in HA_SENSOR_TARGETS:
        raise ValueError("Unknown Home Assistant sensor purpose")
    _, config_name = HA_SENSOR_TARGETS[target]
    entity_id = data.get("entity_id")
    if not isinstance(entity_id, str) or not entity_id.startswith("sensor."):
        raise ValueError("Invalid Home Assistant sensor")
    shown = data.get("shown")
    if not isinstance(shown, str):
        raise ValueError("Missing previously displayed configuration")
    current = json.loads(shown)
    if target == "forecast":
        updated = entity_id
    elif target in HA_DEVICE_KEY_SUFFIXES:
        device_key = data.get("ha_device_key") or data.get("ha_soc_key")
        config = get_config(eos_host, eos_port)
        if not config or (current is not None and not isinstance(current, dict)):
            raise ValueError("Invalid device measurement configuration")
        details = create_config_details(ConfigEOS, config)
        keys = config_value(details, "devices.measurement_keys", []) or []
        if (
            not isinstance(device_key, str)
            or device_key not in keys
            or not device_key.endswith(HA_DEVICE_KEY_SUFFIXES[target])
        ):
            raise ValueError("Unknown or incompatible device measurement")
        updated = {**(current or {}), device_key: entity_id}
    else:
        if current is not None and not isinstance(current, list):
            raise ValueError("Invalid energy meter configuration")
        updated = list(dict.fromkeys([*(current or []), entity_id]))
    config_update(
        eos_host,
        eos_port,
        {"key": config_name, "shown": shown, "value": json.dumps(updated)},
    )


def LocationSearch(locations: list[Location], status: Any, query: str = "") -> Card:
    """Render the explicit place search and the selectable results."""
    return Card(
        P(tr("Search for a town or postal code. The search term is sent to Open-Meteo.")),
        Form(
            Label(tr("Town or postal code"), fr="wizard-location-query"),
            Input(
                id="wizard-location-query",
                name="location_query",
                value=query,
                minlength="2",
                maxlength="120",
                required=True,
            ),
            Input(type="hidden", name="action", value="search_location"),
            Button(tr("Search"), type="submit", cls="px-4 py-2 rounded border"),
            # FastHTML can drop multipart fields when Ingress forwards a request without a length.
            enctype="application/x-www-form-urlencoded",
            hx_post=request_url_for(WIZARD_PATH),
            hx_target="#page-content",
            hx_swap="innerHTML",
        ),
        status,
        *[
            Div(
                P(f"{place['name']} ({place['latitude']:.4f}, {place['longitude']:.4f})"),
                _apply_location_button(place["latitude"], place["longitude"]),
            )
            for place in locations
        ],
        P(
            tr("Location data: GeoNames via Open-Meteo (CC BY 4.0)."),
            " ",
            A(
                "Open-Meteo",
                href="https://open-meteo.com/",
                target="_blank",
                rel="noopener noreferrer",
            ),
            " · ",
            A(
                "GeoNames",
                href="https://www.geonames.org/",
                target="_blank",
                rel="noopener noreferrer",
            ),
            " · ",
            A(
                "CC BY 4.0",
                href="https://creativecommons.org/licenses/by/4.0/",
                target="_blank",
                rel="noopener noreferrer",
            ),
        ),
        Div(
            Button(
                tr("Preview location from Home Assistant"),
                type="button",
                cls="px-4 py-2 rounded border",
                hx_post=request_url_for(WIZARD_PATH),
                hx_target="#wizard-ha-preview",
                hx_disabled_elt="this",
                hx_vals=json.dumps({"action": "preview_homeassistant_location"}),
            ),
            Div(id="wizard-ha-preview", aria_live="polite"),
            cls="border-t pt-4 mt-4",
        ),
        header=H3(tr("Find location")),
    )


# ---------------------------------------------------------------------------
# Visual representation
# ---------------------------------------------------------------------------


def _step_button(label: Any, step: WizardStep, **kwargs: Any) -> Any:
    """Button that opens a step."""
    return ConfigButton(
        label,
        hx_get=request_url_for(WIZARD_PATH),
        hx_target="#page-content",
        hx_swap="innerHTML",
        hx_vals=json.dumps({"wizard_step": step.id}),
        **kwargs,
    )


def _todo_list(step: WizardStep, readiness: Optional[ConfigReadiness]) -> Any:
    """What is still to do in a step, that nothing is left to do, or that it is unknown.

    Hints for optional settings follow; they do not make the step undone.
    """
    if readiness is None:
        return Error(tr("Can not read from EOS what is still to do."))
    todo = step_todo(step, readiness)
    items: list[Any] = [
        DivLAligned(UkIcon("triangle-alert", cls="shrink-0"), P(translate_readiness(item)))
        for item in todo
    ]
    if not todo:
        items.append(DivLAligned(UkIcon("circle-check"), P(tr("Nothing left to do in this step."))))
    items += [
        DivLAligned(UkIcon("info", cls="shrink-0"), P(translate_readiness(item)))
        for item in step_hints(step, readiness)
    ]
    return Div(*items, cls="space-y-2")


def PeakpowerHelper(config_details: dict[str, dict], status: Any = None) -> Card:
    """Card that sets the peak power of a plane from its modules."""
    planes = config_value(config_details, PV_PLANES) or []
    if not planes:
        return Card(
            P(
                tr(
                    "Add a plane in pvforecast.planes first, then come back to calculate its peak power."
                )
            ),
            header=H3(tr("Peak power from modules")),
        )
    options = [
        Option(
            f"{index + 1}: {plane.get('name') or tr('plane')}"
            if isinstance(plane, dict)
            else str(index + 1),
            value=str(index),
        )
        for index, plane in enumerate(planes)
    ]
    return Card(
        P(
            tr(
                "Enter the number of modules of a plane and the peak power of one module (Wp, on "
                "the module label or data sheet). The wizard sets the peakpower of the plane."
            )
        ),
        Form(
            Input(value="peakpower_from_modules", type="hidden", name="action"),
            Input(value=json.dumps(planes), type="hidden", name="shown"),
            DivHStacked(
                Select(
                    *options,
                    name="plane",
                    id="wizard-peakpower-plane",
                    cls="border rounded px-3 py-2",
                ),
                Input(
                    type="number",
                    name="modules",
                    id="wizard-peakpower-modules",
                    min="1",
                    step="1",
                    placeholder=tr("Modules"),
                    required=True,
                ),
                Input(
                    type="number",
                    name="module_power",
                    id="wizard-peakpower-module-power",
                    min="1",
                    step="any",
                    placeholder=tr("Wp per module"),
                    required=True,
                ),
                ConfigButton(tr("Set peakpower"), type="submit", id="wizard-peakpower-set"),
                cls="gap-2",
            ),
            # FastHTML can drop multipart fields when Ingress forwards a request without a length.
            enctype="application/x-www-form-urlencoded",
            hx_post=request_url_for(WIZARD_PATH),
            hx_target="#page-content",
            hx_swap="innerHTML",
        ),
        status,
        header=H3(tr("Peak power from modules")),
        cls="space-y-2",
    )


def WizardSteps(current: WizardStep, readiness: Optional[ConfigReadiness]) -> Card:
    """Overview of all steps with their state and the navigation between the steps."""
    index = WIZARD_STEPS.index(current)
    badges = []
    for number, step in enumerate(WIZARD_STEPS):
        if not step.checked or readiness is None:
            icon = "circle"
        elif step_todo(step, readiness):
            icon = "triangle-alert"
        else:
            icon = "circle-check"
        badges.append(
            Div(
                Badge(
                    icon,
                    f"{number + 1}. {tr(step.title)}",
                    "accent" if step is current else "muted",
                ),
                hx_get=request_url_for(WIZARD_PATH),
                hx_target="#page-content",
                hx_swap="innerHTML",
                hx_vals=json.dumps({"wizard_step": step.id}),
                id=f"wizard-step-{step.id}",
                cls="cursor-pointer",
            )
        )
    return Card(
        Div(*badges, cls="flex flex-wrap gap-2"),
        DivHStacked(
            _step_button(tr("Back"), WIZARD_STEPS[index - 1], id="wizard-back")
            if index > 0
            else None,
            _step_button(tr("Next"), WIZARD_STEPS[index + 1], id="wizard-next")
            if index + 1 < len(WIZARD_STEPS)
            else None,
            cls="gap-2 mt-4",
        ),
        header=H3(
            tr(
                "Step {step} of {total}: {title}",
                step=index + 1,
                total=len(WIZARD_STEPS),
                title=tr(current.title),
            )
        ),
    )


def Wizard(
    eos_host: str,
    eos_port: Union[str, int],
    data: Optional[dict] = None,
) -> Div:
    """Create the setup wizard page.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict], optional): Request data: the step to show in ``wizard_step`` and
            optionally an ``action`` (``update`` a configuration value, ``add_entry`` or
            ``delete_entry`` of a group, ``save_to_file``,
            ``peakpower_from_modules``).

    Returns:
        Div: The wizard page showing one step.
    """
    data = data or {}
    language = data.get("wizard_language", LANGUAGE.get())
    token = LANGUAGE.set(language if language in LANGUAGES else "en")
    try:
        return _wizard(eos_host, eos_port, data)
    finally:
        LANGUAGE.reset(token)


def _wizard(eos_host: str, eos_port: Union[str, int], data: dict) -> Div:
    """Render a wizard with its request-local language selected."""
    step = wizard_step(data.get("wizard_step"))

    # The lazily loaded options of some configuration cards are fetched from the EOS server
    remember_eos_server(eos_host, eos_port)

    save_status = None
    peakpower_status = None
    sensor_status = None
    action = data.get("action")
    # Only replace the preview so a lookup cannot overwrite unfinished manual edits.
    if step.id == "location":
        if action == "preview_homeassistant_location":
            return _homeassistant_location_preview(eos_host, eos_port)
        if action == "dismiss_homeassistant_location":
            return Div()
    if (
        step.id in ("homeassistant_access", "homeassistant")
        and action == "check_homeassistant_connection"
    ):
        return _homeassistant_connection_status(eos_host, eos_port)
    if action == "search_homeassistant_sensors":
        return _homeassistant_sensor_preview(eos_host, eos_port, data)
    if step.id == "pv" and action == "preview_homeassistant_forecast":
        return _homeassistant_forecast_preview(eos_host, eos_port)
    try:
        if action == "update":
            config_update(eos_host, eos_port, data)
        elif action in ("add_entry", "delete_entry"):
            config_entry_change(eos_host, eos_port, data)
        elif action == "save_to_file":
            save_status = save_config(eos_host, eos_port)
        elif action == "peakpower_from_modules":
            peakpower_status = set_peakpower_from_modules(eos_host, eos_port, data)
        elif action == "assign_homeassistant_sensor":
            try:
                _assign_homeassistant_sensor(eos_host, eos_port, data)
                target = HA_SENSOR_TARGETS[data["ha_target"]][1]
                if config_update_latest.get(target, {}).get("error"):
                    sensor_status = Error(
                        tr("The sensor could not be saved. Check the setting below.")
                    )
                else:
                    sensor_status = Success(
                        tr("Sensor saved. Review the assignment in Home Assistant settings.")
                    )
            except (TypeError, ValueError, KeyError):
                sensor_status = Error(tr("The sensor could not be saved. Search again and retry."))

        locations, location_status = (
            location_search(data, eos_host, eos_port) if step.id == "location" else ([], None)
        )

        # (Re-)read the configuration to show the actual state
        config = get_config(eos_host, eos_port)
        if not config:
            # get_config() logs the error of the server and returns nothing
            raise requests.exceptions.RequestException("no configuration")
    except requests.exceptions.RequestException as e:
        # The navigation stays, so the user can go on once EOS answers again
        return Div(
            WizardSteps(step, None),
            Error(
                tr("Can not read the configuration from '{eos_host}': {e}", eos_host=eos_host, e=e)
            ),
            hx_vals=json.dumps({"wizard_step": step.id}),
            id="wizard",
            cls="space-y-4",
        )
    config_details = create_config_details(ConfigEOS, config)
    readiness = get_readiness(eos_host, eos_port)

    content: list[Any] = [
        WizardSteps(step, readiness),
        Card(Markdown(tr(step.intro))),
    ]
    if step.example:
        content.append(Card(Markdown(tr(step.example)), header=H3(tr("Example"))))

    if step.id == "location":
        content.append(
            LocationSearch(locations, location_status, str(data.get("location_query", "")))
        )
    if step.id in ("homeassistant_access", "homeassistant"):
        content.append(
            Card(
                P(tr("Save the access settings before testing the connection.")),
                Button(
                    tr("Test Home Assistant connection"),
                    type="button",
                    cls="px-4 py-2 rounded border",
                    hx_post=request_url_for(WIZARD_PATH),
                    hx_target="#wizard-ha-connection-status",
                    hx_disabled_elt="this",
                    hx_vals=json.dumps({"action": "check_homeassistant_connection"}),
                ),
                Div(id="wizard-ha-connection-status", aria_live="polite"),
                cls="space-y-2",
            )
        )
    if step.checked:
        content.append(Card(_todo_list(step, readiness), header=H3(tr("Status"))))

    if step.id in ("load", "pv", "devices", "measurements", "homeassistant"):
        if sensor_status:
            content.append(sensor_status)
        content.append(HomeAssistantSensorSearch(config_details, step.id))

    if (
        step.id == "pv"
        and config_value(config_details, "pvforecast.provider") == "PVForecastHomeAssistant"
    ):
        content.append(
            Card(
                P(tr("Save the forecast entity and its attribute settings before previewing.")),
                Button(
                    tr("Preview Home Assistant forecast"),
                    type="button",
                    hx_post=request_url_for(WIZARD_PATH),
                    hx_target="#wizard-ha-forecast-preview",
                    hx_disabled_elt="this",
                    hx_vals=json.dumps({"action": "preview_homeassistant_forecast"}),
                    cls="px-4 py-2 rounded border",
                ),
                Div(id="wizard-ha-forecast-preview", aria_live="polite"),
                cls="space-y-2",
            )
        )

    for name in step_config_names(step, config_details):
        card = config_card(config_details[name], config_details)
        if card is not None:
            content.append(card)
        if name == PV_PLANES and "peakpower" in PLANE_REQUIREMENTS.get(
            config_value(config_details, "pvforecast.provider"), ("peakpower",)
        ):
            content.append(PeakpowerHelper(config_details, peakpower_status))

    if step is WIZARD_STEPS[-1]:
        summary = [
            Div(
                P(f"{WIZARD_STEPS.index(other) + 1}. {tr(other.title)}", cls="font-bold"),
                _todo_list(other, readiness),
                cls="space-y-2",
            )
            for other in WIZARD_STEPS
            if other.checked
        ]
        content.append(Card(*summary, header=H3(tr("Status")), cls="space-y-4"))
        content.append(
            Card(
                DivHStacked(
                    Div(
                        ConfigButton(
                            tr("Save configuration"),
                            hx_post=request_url_for(WIZARD_PATH),
                            hx_target="#page-content",
                            hx_swap="innerHTML",
                            hx_vals=json.dumps({"action": "save_to_file"}),
                            id="wizard-save",
                        ),
                        cls="shrink-0",
                    ),
                    save_status,
                    cls="gap-4",
                ),
            )
        )

    # hx-vals is inherited: all requests from within the wizard carry the current step
    return Div(
        *content,
        hx_vals=json.dumps({"wizard_step": step.id, "wizard_language": LANGUAGE.get()}),
        id="wizard",
        lang=LANGUAGE.get(),
        data_copy_label=tr("Copy"),
        data_copied_label=tr("Copied!"),
        data_copy_alert=tr("Copied to clipboard"),
        cls="space-y-4",
    )
