"""Commissioning validation shared by configuration flow and setup."""
import json
import re
from zoneinfo import ZoneInfo

from ..const import LANGUAGES
from ..energy.sdk.states import ENTITY
from ..energy.adapters.eos_api import EOS, EOS_TIMEOUT_S, eos_timeout
from ..energy.adapters.influx import Influx
from ..energy.sdk.values import number
from ..energy.control.drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from ..energy.sdk.measurements import SENSOR_OPTIONS
from ..energy.control.resources import validate_resources


def validate_options(options):
    from ..energy.sdk.power_supply import validate_supply_options
    validate_supply_options(options)
    name = options.get("vehicle_name", "E-Auto")
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 60
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ValueError("Vehicle name must contain 1 to 60 printable characters")
    weather = options.get("weather_entity", "")
    if not isinstance(weather, str) or (weather and (not ENTITY.fullmatch(weather) or not weather.startswith("weather."))):
        raise ValueError("Invalid weather entity")
    env_name = options.get("influx_password_env", "")
    if not isinstance(env_name, str) or (env_name and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", env_name)):
        raise ValueError("Invalid external secret name")
    if env_name and options.get("influx_password"):
        raise ValueError("Choose either a password or an external secret")
    ZoneInfo(options["timezone"])
    EOS(options["eos_url"])
    eos_timeout(options.get("eos_timeout_s", EOS_TIMEOUT_S))
    Influx(options["influx_url"], options["influx_database"], options["influx_user"], options["influx_password"])
    for key in ("pv_entity", "grid_entity", "house_entity", "heat_entity", "price_entity", "co2_entity", "car_soc_entity", "car_range_entity", "heat_load_entity"):
        if key in SENSOR_OPTIONS and options.get(key, "") == "":
            continue
        if not isinstance(options[key], str) or not ENTITY.fullmatch(options[key]) or not options[key].startswith("sensor."):
            raise ValueError("Invalid source entity")
    if options["language"] not in LANGUAGES or options["car_soc_scale"] not in {"factor", "percent"}:
        raise ValueError("Invalid language or SoC unit")
    if options.get("heat_load_scale","percent") not in {"percent","factor"}:
        raise ValueError("Invalid heat pump load scale")
    peak = number(options.get("pv_peak_w",10000))
    if peak is None or not 1<=peak<=1000000:
        raise ValueError("Invalid PV reference power")
    if not 0 <= options["battery_min_soc"] < options["battery_max_soc"] <= 100:
        raise ValueError("Invalid battery limits")
    validate_resources(options)
    if type(options["allow_battery_export"]) is not bool:
        raise ValueError("Invalid export permission")
    for key, low, high in (("display_transition_s",0,120),("sensor_alignment_s",1,60),("command_settle_s",5,300),("display_hold_s",60,86400),("capacity_wh", 1000, 300000), ("charging_efficiency", .1, 1),
                           ("grid_limit_w", 1380, 100000), ("max_current_a", 6, 32),
                           ("phase_wait_s", 10, 600), ("regulation_interval_s", 5, 120),
                           ("battery_charge_w", 0, 50000), ("battery_discharge_w", 0, 50000),
                           ("vehicle_match_window_s", 30, 3600)):
        value = number(options.get(key, 300) if key == "vehicle_match_window_s" else options[key])
        if type(options.get(key)) is bool or value is None or not low <= value <= high:
            raise ValueError("Invalid technical limit")
    # 1 for a vehicle with a single-phase on-board charger, otherwise 3.
    if type(options.get("max_phases", 3)) is not int or options.get("max_phases", 3) not in (1, 3):
        raise ValueError("Invalid technical limit")
    from ..energy.control.devices import battery_driver
    battery_driver(options,None)
    for kind, registry in (("wallbox", WALLBOX_DRIVERS),):
        if options[kind + "_type"] not in registry:
            raise ValueError("Unsupported hardware")
        registry[options[kind + "_type"]](None, json.loads(options[kind + "_parameters"]))

    from ..energy.control.fleet import vehicle_options
    for _, values in vehicle_options(options):
        validate_options(values)
