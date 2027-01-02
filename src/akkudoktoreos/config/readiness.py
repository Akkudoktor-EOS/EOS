"""Readiness of the configuration: what EOS still needs before it can predict and optimize.

The checks are pure functions of the configuration as the EOS server reports it
(``GET /v1/config``): a nested dictionary of JSON values, including the computed values such as
``general.timezone`` or the effective size of a device. They neither read nor change the
configuration object, so EOSdash, the REST API and the tests see the same result.

Each check reports what is still to do in one area, one sentence per item. An empty list means
the area is done. ``config_readiness`` runs all checks; the area ids are the ids of the steps of
the setup wizard in EOSdash. The configuration is ready when no area has anything left to do.
Hints are advice for optional settings, e.g. a feed-in tariff; they do not count against ready.

The settings a provider needs are listed in ``PROVIDER_REQUIREMENTS``. Every provider of a
prediction appears there, also the ones that need nothing: a test fails when a new provider is
not listed, so its requirements are decided when it is added. Requirements that depend on other
settings (the planes of some PV providers, the add-on) are checked in the area's function.

The checks find settings that are missing; they do not guarantee that a provider answers or
that a forecast succeeds.
"""

from typing import Any, Callable, Mapping, Optional

from pydantic import Field

from akkudoktoreos.core.pydantic import PydanticBaseModel

ConfigDict = Mapping[str, Any]

# Marker for the providers that calculate the PV forecast from the planes of the PV system
PV_PLANES = "pvforecast.planes"

# Default values of settings that are examples, not a working setup
PLACEHOLDERS: dict[str, Any] = {
    "pvforecast.vrm.token": "your-token",
    "pvforecast.vrm.site_id": 12345,
    "load.vrm.token": "your-token",
    "load.vrm.site_id": 12345,
}

# Settings every plane needs, by PV provider, see check_pv
PLANE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "PVForecastAkkudoktor": ("peakpower", "surface_tilt", "surface_azimuth", "inverter_paco"),
    "PVForecastForecastSolar": ("peakpower", "surface_tilt", "surface_azimuth"),
    "PVForecastPVLib": (
        "surface_tilt",
        "surface_azimuth",
        "module_model",
        "inverter_model",
        "modules_per_string",
        "strings_per_inverter",
    ),
}

# Settings each provider needs, by prediction. A provider without required settings has an
# empty tuple. PV_PLANES stands for at least one plane with a peak power.
PROVIDER_REQUIREMENTS: dict[str, dict[str, tuple[str, ...]]] = {
    "pvforecast": {
        "PVForecastAkkudoktor": (PV_PLANES,),
        "PVForecastAdaptiveAkkudoktor": (PV_PLANES,),
        "PVForecastForecastSolar": (PV_PLANES,),
        "PVForecastPVLib": (PV_PLANES,),
        "PVForecastSolcast": ("pvforecast.solcast.api_key", "pvforecast.solcast.site_id"),
        # Without a site_id PVNode needs the planes, see check_pv
        "PVForecastPVNode": ("pvforecast.pvnode.api_key",),
        "PVForecastVrm": ("pvforecast.vrm.token", "pvforecast.vrm.site_id"),
        # Outside of the add-on base_url and token are needed, see check_pv
        "PVForecastHomeAssistant": ("pvforecast.homeassistant.entity_id",),
        "PVForecastImport": (),
    },
    "weather": {
        "BrightSky": (),
        "ClearOutside": (),
        "OpenMeteo": (),
        "WeatherImport": (),
    },
    "elecprice": {
        "ElecPriceAkkudoktor": (),
        "ElecPriceEnergyCharts": (),
        "ElecPriceResidualLoad": (),
        "ElecPriceSMARD": (),
        "ElecPriceFixed": ("elecprice.elecpricefixed.elecprice_marketprice_amt_kwh.windows",),
        "ElecPriceTibber": ("elecprice.tibber.access_token",),
        "ElecPriceImport": (),
    },
    "elecfee": {
        # ElecFeeFixed needs at least one of its fees, see check_prices
        "ElecFeeFixed": (),
        "ElecFeeImport": (),
    },
    "feedintariff": {
        "FeedInTariffAkkudoktor": (),
        "FeedInTariffDvhubOnline": (),
        "FeedInTariffEnergyCharts": (),
        "FeedInTariffSMARD": (),
        # FeedInTariffTibber uses the access token of the electricity price
        "FeedInTariffTibber": ("elecprice.tibber.access_token",),
        "FeedInTariffFixed": ("feedintariff.feedintarifffixed.feed_in_tariff_amt_kwh.windows",),
        "FeedInTariffImport": (),
    },
    "load": {
        "LoadAkkudoktor": ("load.loadakkudoktor.loadakkudoktor_year_energy_kwh",),
        "LoadAkkudoktorAdjusted": (
            "load.loadakkudoktor.loadakkudoktor_year_energy_kwh",
            "measurement.load_emr_keys",
        ),
        "LoadVrm": ("load.vrm.token", "load.vrm.site_id"),
        "LoadImport": (),
    },
}

# Hint when adaptive PV learning runs without a persistent database.
ADAPTIVE_PV_NO_DATABASE_HINT = (
    "PVForecastAdaptiveAkkudoktor keeps its learning only in memory because "
    "database.provider is not set or is NoDB, so every restart of EOS loses it. "
    "Set database.provider to SQLite or LMDB to keep future learning; "
    "current in-memory learning is lost when switching."
)

# Fees of ElecFeeFixed; at least one of them has to be set
ELECFEE_FIXED_FEES = tuple(
    f"elecfee.elecfeefixed.{name}.windows"
    for name in (
        "consumption_amt_kwh",
        "consumption_percent_amt",
        "feedin_amt_kwh",
        "feedin_percent_amt",
    )
)


class ConfigReadiness(PydanticBaseModel):
    """What EOS still needs before it can predict and optimize."""

    ready: bool = Field(
        json_schema_extra={
            "description": (
                "Whether no area has anything left to do, so EOS can predict and optimize. "
                "Hints do not count."
            )
        }
    )
    areas: dict[str, list[str]] = Field(
        json_schema_extra={
            "description": (
                "What is still to do, by area (location, horizon, pv, weather, prices, load, "
                "devices, measurements, homeassistant), one sentence each. An empty list "
                "means the area is done."
            )
        }
    )
    hints: dict[str, list[str]] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": (
                "Advice for optional settings, by area, one sentence each. They do not count "
                "against ready."
            )
        },
    )


def config_value(config: ConfigDict, name: str, default: Any = None) -> Any:
    """Return a value of the configuration.

    Args:
        config: The configuration as the EOS server reports it.
        name: Dotted name of the configuration value, e.g. ``general.latitude``.
        default: Value to return if there is no such value.
    """
    value: Any = config
    for key in name.split("."):
        if not isinstance(value, Mapping) or key not in value:
            return default
        value = value[key]
    return value


def is_unused_example(config: ConfigDict, name: str) -> bool:
    """Whether a masked secret of a configuration can only be the example value.

    The mask hides whether it is one. It is if the settings next to it still are examples: a real
    token does not work with the example of the site. A configuration without these settings, e.g.
    an exported one that leaves out the defaults, holds no example.

    Args:
        config: The configuration, with masked secrets.
        name: Dotted name of the secret, e.g. ``load.vrm.token``.
    """
    if name not in PLACEHOLDERS:
        return False
    section = name.rpartition(".")[0]
    others = [
        other for other in PLACEHOLDERS if other != name and other.rpartition(".")[0] == section
    ]
    return bool(others) and all(
        config_value(config, other) == PLACEHOLDERS[other] for other in others
    )


def _is_empty(value: Any) -> bool:
    """Whether a configuration value is not set."""
    if isinstance(value, str):
        return value.strip() == ""
    return value is None or value == [] or value == {}


def _homeassistant_access(config: ConfigDict, name: str, addon: bool) -> list[str]:
    """Report what is still to do for reaching Home Assistant (``config.homeassistantaccess``).

    As an add-on EOS reaches Home Assistant through the Supervisor: a ``base_url`` or ``token``
    is not needed then and would bypass it. Outside of an add-on both are needed.

    Args:
        config: The configuration as the EOS server reports it.
        name: Dotted name of the access settings, e.g. ``adapter.homeassistant``.
        addon: Whether EOS runs as a Home Assistant add-on.
    """
    base_url = config_value(config, f"{name}.base_url")
    token = config_value(config, f"{name}.token")
    if addon:
        if _is_empty(base_url) and _is_empty(token):
            return []
        return [
            "EOS runs as a Home Assistant add-on and reaches Home Assistant through the "
            f"Supervisor: remove {name}.base_url and {name}.token."
        ]
    if _is_empty(base_url):
        return [
            f"EOS does not run as a Home Assistant add-on: set {name}.base_url and {name}.token."
        ]
    return _missing(config, f"{name}.token")


def _missing(config: ConfigDict, *names: str) -> list[str]:
    """Report the configuration values of the given names that are not set or examples."""
    todo = []
    for name in names:
        value = config_value(config, name)
        if _is_empty(value):
            todo.append(f"{name} is not set.")
        elif name in PLACEHOLDERS and value == PLACEHOLDERS[name]:
            todo.append(f"{name} is still the example value.")
    return todo


def _planes(config: ConfigDict) -> list[Mapping[str, Any]]:
    """Return the planes of the PV system."""
    planes = config_value(config, PV_PLANES) or []
    return [plane for plane in planes if isinstance(plane, Mapping)]


def _provider_requirements(config: ConfigDict, prediction: str, provider: str) -> list[str]:
    """Report the settings a provider needs that are not set."""
    todo = []
    for name in PROVIDER_REQUIREMENTS.get(prediction, {}).get(provider, ()):
        if name == PV_PLANES:
            planes = _planes(config)
            if "peakpower" not in PLANE_REQUIREMENTS.get(provider, ("peakpower",)):
                # PVLib calculates the power from the module and inverter models
                if not planes:
                    todo.append(f"{provider} needs at least one plane in {PV_PLANES}.")
            elif not any(plane.get("peakpower") for plane in planes):
                todo.append(f"{provider} needs at least one plane with a peakpower in {PV_PLANES}.")
        else:
            todo += _missing(config, name)
    return todo


def _device_ids(config: ConfigDict, kind: str) -> list[str]:
    """Return the ids of the configured devices of a kind, e.g. ``batteries``."""
    devices = config_value(config, f"devices.{kind}")
    return list(devices) if isinstance(devices, Mapping) else []


def check_location(config: ConfigDict, default_location: Optional[tuple[Any, Any]]) -> list[str]:
    """Report what is still to do for the location.

    Args:
        config: The configuration as the EOS server reports it.
        default_location: Default latitude and longitude; still having them is a todo.
    """
    latitude = config_value(config, "general.latitude")
    longitude = config_value(config, "general.longitude")
    if latitude is None or longitude is None:
        return ["Latitude and longitude are not set."]

    todo = []
    if default_location == (latitude, longitude):
        todo.append(
            f"Latitude and longitude are still the default values ({latitude}, {longitude}). "
            "Set the location of your home."
        )
    if not config_value(config, "general.timezone"):
        todo.append(
            "EOS has no time zone for this location. Check latitude and longitude or set "
            "general.timezone_override."
        )
    return todo


def check_horizon(config: ConfigDict) -> list[str]:
    """Report what is still to do for the horizons and the energy management."""
    todo = []
    horizon_name = "optimization.horizon_hours"
    horizon = config_value(config, horizon_name)
    prediction = config_value(config, "prediction.hours")
    if isinstance(horizon, (int, float)) and (prediction is None or prediction < horizon):
        todo.append(
            f"prediction.hours ({prediction}) is shorter than {horizon_name} ({horizon}). "
            "Optimization runs fail until the predictions cover the optimization horizon."
        )
    if config_value(config, "ems.mode") == "DISABLED":
        todo.append(
            "ems.mode is DISABLED: EOS does not run the energy management. Set it to "
            "OPTIMIZATION to get a plan, or to PREDICTION to only update the predictions."
        )
    return todo


def check_pv(config: ConfigDict, addon: bool = False) -> list[str]:
    """Report what is still to do for the PV system.

    Args:
        config: The configuration as the EOS server reports it.
        addon: Whether EOS runs as a Home Assistant add-on.
    """
    provider = config_value(config, "pvforecast.provider")
    if not provider:
        return [
            "No PV forecast provider is selected, but EOS can not plan without a PV forecast. "
            "If you have no PV system, select PVForecastImport and import a forecast of zeros."
        ]
    todo = _provider_requirements(config, "pvforecast", provider)
    plane_names = PLANE_REQUIREMENTS.get(provider, ())
    if provider == "PVForecastAkkudoktor" and (
        config_value(config, "pvforecast.akkudoktor.backend") == "local"
    ):
        plane_names = ()
    if plane_names:
        # The forecast is calculated for every plane
        for index, plane in enumerate(_planes(config)):
            missing = [name for name in plane_names if _is_empty(plane.get(name))]
            if missing:
                todo.append(f"Plane {index} of {PV_PLANES} has no {', '.join(missing)}.")
    if provider == "PVForecastAdaptiveAkkudoktor":
        # Each plane learns from its own measurement, or all from the total
        total = config_value(config, "pvforecast.adaptive.total_measurement_key")
        keys = [
            plane.get("measurement_key") or f"plane_{index}"
            for index, plane in enumerate(_planes(config))
        ]
        if _is_empty(total) and any(not plane.get("measurement_key") for plane in _planes(config)):
            todo.append(
                "PVForecastAdaptiveAkkudoktor needs pvforecast.adaptive.total_measurement_key, "
                f"or a measurement_key for each plane of {PV_PLANES}."
            )
        if len(keys) != len(set(keys)) or (not _is_empty(total) and total in keys):
            todo.append(
                f"The measurement keys of the planes in {PV_PLANES} and "
                "pvforecast.adaptive.total_measurement_key must be distinct."
            )
    if provider == "PVForecastPVNode" and _is_empty(
        config_value(config, "pvforecast.pvnode.site_id")
    ):
        if not any(
            all(
                plane.get(key) is not None
                for key in ("peakpower", "surface_tilt", "surface_azimuth")
            )
            for plane in _planes(config)
        ):
            todo.append(
                "PVForecastPVNode needs pvforecast.pvnode.site_id, or a plane with peakpower, "
                f"surface_tilt and surface_azimuth in {PV_PLANES}."
            )
    if provider == "PVForecastHomeAssistant":
        todo += _homeassistant_access(config, "pvforecast.homeassistant", addon)
    return todo


def check_weather(config: ConfigDict) -> list[str]:
    """Report what is still to do for the weather forecast."""
    provider = config_value(config, "weather.provider")
    if not provider:
        return ["No weather provider is selected."]
    return _provider_requirements(config, "weather", provider)


def check_prices(config: ConfigDict) -> list[str]:
    """Report what is still to do for prices, fees and the feed-in tariff."""
    todo = []
    provider = config_value(config, "elecprice.provider")
    if not provider:
        todo.append(
            "No electricity price provider is selected. EOS needs the price of electricity "
            "from the grid to optimize."
        )
    else:
        todo += _provider_requirements(config, "elecprice", provider)

    provider = config_value(config, "elecfee.provider")
    if provider:
        todo += _provider_requirements(config, "elecfee", provider)
        if provider == "ElecFeeFixed" and all(
            _is_empty(config_value(config, name)) for name in ELECFEE_FIXED_FEES
        ):
            todo.append("ElecFeeFixed is selected, but no fee is set.")

    provider = config_value(config, "feedintariff.provider")
    if provider:
        todo += _provider_requirements(config, "feedintariff", provider)
    # Tibber prices and feed-in share their access token: report it once
    return list(dict.fromkeys(todo))


def hint_pv(config: ConfigDict) -> list[str]:
    """Advise enabling a persistent database when adaptive PV learning is volatile."""
    if config_value(config, "pvforecast.provider") != "PVForecastAdaptiveAkkudoktor":
        return []
    if config_value(config, "database.provider") not in (None, "NoDB"):
        return []
    return [ADAPTIVE_PV_NO_DATABASE_HINT]


def hint_prices(config: ConfigDict) -> list[str]:
    """Advise on the optional settings of prices: a feed-in tariff is not needed to plan."""
    if config_value(config, "feedintariff.provider"):
        return []
    return [
        "No feed-in tariff provider is selected, so EOS plans with a feed-in tariff of 0. "
        "Select one if you are paid for the energy you feed into the grid."
    ]


def check_load(config: ConfigDict) -> list[str]:
    """Report what is still to do for the load forecast."""
    provider = config_value(config, "load.provider")
    if not provider:
        return [
            "No load provider is selected. EOS needs a forecast of your consumption to optimize."
        ]
    return _provider_requirements(config, "load", provider)


def check_devices(config: ConfigDict) -> list[str]:
    """Report what is still to do for the devices."""
    if not any(
        _device_ids(config, kind) for kind in ("batteries", "electric_vehicles", "home_appliances")
    ):
        return [
            "No battery, electric vehicle or home appliance is configured, so there is "
            "nothing EOS can schedule."
        ]
    # The packaged profiles are generic: the unit has to give its size
    todo = []
    for kind, setting in (
        ("batteries", "nominal_capacity_wh"),
        ("electric_vehicles", "nominal_capacity_wh"),
        ("inverters", "nominal_power_w"),
    ):
        devices = config_value(config, f"devices.{kind}") or {}
        for device_id, device in devices.items():
            if isinstance(device, Mapping) and device.get(f"effective_{setting}") is None:
                todo.append(
                    f"{device_id} has no {setting}: its profile does not give one. Set "
                    f"profile_adjustment.{setting}, or select a profile that has it."
                )

    # The planning needs an inverter, and each battery exactly one inverter
    inverters = config_value(config, "devices.inverters")
    inverters = inverters if isinstance(inverters, Mapping) else {}
    if not inverters:
        todo.append(
            "No inverter is configured. EOS needs one to plan the energy flows of PV, "
            "battery and grid."
        )
    batteries = _device_ids(config, "batteries")
    attached: dict[str, list[str]] = {}
    for inverter_id, inverter in inverters.items():
        battery_id = inverter.get("battery_id") if isinstance(inverter, Mapping) else None
        if battery_id is None:
            continue
        if battery_id not in batteries:
            todo.append(
                f"{inverter_id} refers to battery {battery_id}, which is not configured in "
                "devices.batteries."
            )
        attached.setdefault(battery_id, []).append(inverter_id)
    for battery_id in batteries:
        if battery_id not in attached:
            todo.append(f"{battery_id} has no inverter: set battery_id of an inverter to it.")
        elif len(attached[battery_id]) > 1:
            todo.append(
                f"{battery_id} has more than one inverter ({', '.join(attached[battery_id])}). "
                'See "Several inverters at one battery" in the documentation.'
            )
    return todo


def check_measurements(config: ConfigDict) -> list[str]:
    """Report what is still to do for measurements and the home automation."""
    providers = config_value(config, "adapter.provider") or []
    device_ids = [
        device_id
        for kind in ("batteries", "electric_vehicles")
        for device_id in _device_ids(config, kind)
    ]
    if not providers:
        devices = f" of {', '.join(device_ids)}" if device_ids else ""
        return [
            "No adapter is selected, so no source for the state of charge"
            f"{devices} is known. Select an adapter, or make sure your own system sends the "
            "state of charge with PUT /v1/measurement/value."
        ]
    # The mapping of the Home Assistant adapter is checked in its own area
    return []


def _resolve_measurement_key(key: str, registered: set[str]) -> str:
    """Resolve a legacy key with underscores to one registered device measurement key.

    The same as the Home Assistant adapter does, see
    ``HomeAssistantAdapter._resolve_device_measurement_key``.
    """
    if key in registered:
        return key
    aliases = {name for name in registered if name.replace("-", "_") == key}
    return next(iter(aliases)) if len(aliases) == 1 else key


def check_homeassistant(config: ConfigDict, addon: bool) -> list[str]:
    """Report what is still to do for the Home Assistant adapter.

    Nothing is to do if the Home Assistant adapter is not selected.

    Args:
        config: The configuration as the EOS server reports it.
        addon: Whether EOS runs as a Home Assistant add-on.
    """
    providers = config_value(config, "adapter.provider") or []
    if "HomeAssistant" not in providers:
        return []

    todo = _homeassistant_access(config, "adapter.homeassistant", addon)

    entity_ids = config_value(config, "adapter.homeassistant.device_measurement_entity_ids")
    entity_ids = entity_ids if isinstance(entity_ids, Mapping) else {}
    registered = set(config_value(config, "devices.measurement_keys") or [])
    # Legacy keys with underscores are mapped as the adapter does
    mapped = {
        _resolve_measurement_key(key, registered)
        for key, entity_id in entity_ids.items()
        if entity_id
    }
    for kind in ("batteries", "electric_vehicles"):
        for device_id in _device_ids(config, kind):
            key = f"{device_id}-soc-factor"
            if key not in mapped:
                todo.append(
                    f"No Home Assistant entity is set for the state of charge of {device_id} "
                    f"({key}) in adapter.homeassistant.device_measurement_entity_ids."
                )

    if _is_empty(config_value(config, "adapter.homeassistant.device_instruction_entity_ids")):
        todo.append(
            "adapter.homeassistant.device_instruction_entity_ids is not set, so EOS writes "
            "no instructions to Home Assistant and your automations get nothing to act on."
        )
    return todo


def config_readiness(
    config: ConfigDict,
    *,
    default_location: Optional[tuple[Any, Any]],
    addon: bool,
) -> ConfigReadiness:
    """Report what EOS still needs, by area.

    Args:
        config: The configuration as the EOS server reports it.
        default_location: Default latitude and longitude of the configuration.
        addon: Whether EOS runs as a Home Assistant add-on.
    """
    checks: dict[str, Callable[[], list[str]]] = {
        "location": lambda: check_location(config, default_location),
        "horizon": lambda: check_horizon(config),
        "pv": lambda: check_pv(config, addon),
        "weather": lambda: check_weather(config),
        "prices": lambda: check_prices(config),
        "load": lambda: check_load(config),
        "devices": lambda: check_devices(config),
        "measurements": lambda: check_measurements(config),
        "homeassistant": lambda: check_homeassistant(config, addon),
    }
    areas = {area: check() for area, check in checks.items()}
    hints: dict[str, list[str]] = {area: [] for area in areas}
    hints["pv"] = hint_pv(config)
    hints["prices"] = hint_prices(config)
    return ConfigReadiness(ready=not any(areas.values()), areas=areas, hints=hints)
