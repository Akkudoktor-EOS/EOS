"""Validated controller configuration and durable daily settings."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..sdk.states import ENTITY
from ..adapters.eos_api import EOS, EOS_TIMEOUT_S
from ..adapters.influx import Influx
from ..sdk.values import instant, number
from .drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from ..sdk.failures import BackendError
from .resources import validate_resources
from .charge_plans import validate_calendar, validate_plans
from ..adapters.storage import save_json

DAILY = {"schedule": "off", "departure": "", "departure_time": "07:30",
         "weekdays": [0, 1, 2, 3, 4], "target_soc": 80, "pv_target_soc": 80,
         "reserve_w": 0, "pv": False, "fast": False, "battery_pv_support": True,
         "phase_auto": True, "fixed_phases": None, "regulation_interval_s": None,
         "battery_min_soc": 20, "battery_max_soc": 100,
         "battery_pv_start": False, "battery_pv_min_soc": 50, "battery_pv_wait_s": 60,
         "battery_pv_surplus_w": 150, "charge_plans": None,
         "holiday_state": "", "holiday_locality": "", "holiday_catholic": False}


CONTROL_AREAS = ("battery", "vehicle")


def checked_control_scope(scope):
    if (not isinstance(scope, dict) or scope.keys() != set(CONTROL_AREAS)
            or any(type(value) is not bool for value in scope.values())):
        raise ValueError("Invalid persisted control setting")
    return dict(scope)


def load_control_scope(scope_file, control_file, enabled):
    """Areas enabled for control. ``control.json`` keeps the format of older
    versions (all controllable areas on/off); it is written first, so a newer
    ``control.json`` was changed by another version and wins."""
    if scope_file.exists() and (not control_file.exists()
                                or scope_file.stat().st_mtime_ns >= control_file.stat().st_mtime_ns):
        return checked_control_scope(json.loads(scope_file.read_text(encoding="utf-8")))
    return {area: enabled for area in CONTROL_AREAS}


def settings_payload(raw, zone):
    """Interpret form input in the installation zone; retain the native ISO API."""
    if isinstance(raw.get('charge_plans'), list):
        raw = {**raw, 'charge_plans': [settings_payload(row, zone) if isinstance(row, dict) else row
                                     for row in raw['charge_plans']]}
    if 'departure_local' not in raw:
        return raw
    result = dict(raw)
    local = result.pop('departure_local')
    if 'departure' in result or not isinstance(local, str):
        raise BackendError('Invalid local departure', reason='invalid_departure', fields=('departure',))
    if not local:
        result['departure'] = ''
        return result
    try:
        parsed = datetime.fromisoformat(local)
        if parsed.tzinfo is not None:
            raise ValueError('Local input must not contain a timezone')
        departure = parsed.replace(tzinfo=zone)
        if departure.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != parsed:
            raise ValueError('Local departure does not exist')
    except ValueError as error:
        raise BackendError('Invalid local departure', reason='invalid_departure', fields=('departure',)) from error
    result['departure'] = departure.isoformat()
    return result


def daily_settings(raw, interval):
    if not isinstance(raw, dict) or raw.keys() - DAILY.keys():
        raise BackendError("Unbekannte Alltagseinstellung", reason='unknown_fields')
    values = {**DAILY, "regulation_interval_s": interval, **raw}
    for key in ("pv", "fast", "battery_pv_support", "battery_pv_start", "phase_auto"):
        if type(values[key]) is not bool:
            raise BackendError(f"Ungültige Einstellung: {key}", reason='invalid_type', fields=(key,))
    # Phases held while automatic selection is off; None keeps the wallbox's current phases.
    if values["fixed_phases"] is not None and (type(values["fixed_phases"]) is not int or values["fixed_phases"] not in (1, 3)):
        raise BackendError("Ungültige Phasenzahl", reason='out_of_range', fields=('fixed_phases',))
    for key, low, high in (("target_soc", 1, 100), ("pv_target_soc", 1, 100),
                           ("reserve_w", 0, 500), ("regulation_interval_s", 5, 120),
                           ("battery_min_soc", 0, 99), ("battery_max_soc", 1, 100),
                           ("battery_pv_min_soc", 0, 98), ("battery_pv_wait_s", 10, 600),
                           ("battery_pv_surplus_w", 1, 5000)):
        if type(values[key]) is not int or not low <= values[key] <= high:
            raise BackendError(f"Ungültiger Bereich: {key}", reason='out_of_range', fields=(key,))
    if values["battery_min_soc"] >= values["battery_max_soc"]:
        raise BackendError("Battery minimum must be below maximum SoC", reason='battery_bounds', fields=('battery_min_soc','battery_max_soc'))
    if values["schedule"] not in ("off", "once", "weekly"):
        raise BackendError("Ungültiger Zeitplan", reason='invalid_schedule', fields=('schedule',))
    if (not isinstance(values["departure"], str)
            or (values["schedule"] == "once" and not instant(values["departure"]))):
        raise BackendError("Einmaliger Termin benötigt Datum und Zeitzone", reason='invalid_departure', fields=('departure',))
    if not isinstance(values["departure_time"], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", values["departure_time"]):
        raise BackendError("Ungültige Abfahrtszeit", reason='invalid_departure_time', fields=('departure_time',))
    days = values["weekdays"]
    if not isinstance(days, list) or any(type(day) is not int or not 0 <= day <= 6 for day in days):
        raise BackendError("Ungültige Wochentage", reason='invalid_weekdays', fields=('weekdays',))
    values["weekdays"] = sorted(set(days))
    if values["schedule"] == "weekly" and not days:
        raise BackendError("Mindestens einen Wochentag auswählen", reason='invalid_weekdays', fields=('weekdays',))
    validate_calendar(values)
    values['charge_plans'] = validate_plans(values['charge_plans'])
    return values


def changed_settings(previous, changes, interval):
    """Reject obsolete single-plan edits once the goal list is in use."""
    legacy = {'schedule', 'departure', 'departure_time', 'weekdays'}
    if previous.get('charge_plans') is not None and changes.keys() & legacy and 'charge_plans' not in changes:
        raise BackendError('Edit charging goals in the vehicle panel', reason='invalid_schedule',
                           fields=('charge_plans',))
    return daily_settings({**previous, **changes}, interval)


def save(path, value):
    save_json(path, value)


def influx_credential(options, environment=None):
    """Resolve the external secret only at runtime, without persisting its value."""
    env_name = options.get("influx_password_env", "")
    if not env_name:
        return options["influx_password"]
    if not isinstance(env_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", env_name):
        raise ValueError("Invalid external secret name")
    source = os.environ if environment is None else environment
    value = source.get(env_name)
    if not isinstance(value, str) or not value:
        raise ValueError("External InfluxDB secret is unavailable")
    return value


class Configuration:
    def __init__(self, options, ha, directory):
        from ..sdk.power_supply import validate_supply_options
        validate_supply_options(options)
        options={**options,'vehicle_resource':options.get('vehicle_resource','')}
        self.options = options
        self.zone = ZoneInfo(options["timezone"])
        for key in ("pv_entity", "house_entity", "grid_entity", "heat_entity", "price_entity", "co2_entity", "car_soc_entity", "car_range_entity", "heat_load_entity"):
            if options.get(key, "") == "":
                continue
            if not ENTITY.fullmatch(options[key]) or not options[key].startswith("sensor."):
                raise ValueError(f"Ungültige Sensorentität: {key}")
        if not 0 <= options["battery_min_soc"] < options["battery_max_soc"] <= 100:
            raise ValueError("Ungültige Speichergrenzen")
        validate_resources(options)
        for key, low, high in (("capacity_wh", 1000, 300000), ("charging_efficiency", 0.1, 1),
                               ("grid_limit_w", 1380, 100000), ("max_current_a", 6, 32),
                               ("phase_wait_s", 10, 600), ("regulation_interval_s", 5, 120)):
            value = number(options[key])
            if value is None or not low <= value <= high:
                raise ValueError("Ungültiger technischer Parameter")
        if options.get("max_phases", 3) not in (1, 3):
            raise ValueError("Ungültiger technischer Parameter")
        if options["battery_type"] not in BATTERY_DRIVERS or options["wallbox_type"] not in WALLBOX_DRIVERS:
            raise ValueError("Unbekannter Hardwaretyp")
        from .devices import DeviceSite, battery_driver
        self.battery = battery_driver(options,ha)
        if isinstance(self.battery,DeviceSite) and self.battery.requires_dispatch_context:
            # EOS plans a storage group as one battery: its power limits are the
            # sum of the configured devices, like its capacity, and replace the
            # single-storage basis for control, display and EOS alike. The legacy
            # Fronius group has no per-device power and keeps the basis.
            options = {**options, **{key: sum(row[name] for row, _ in self.battery.batteries)
                                     for key, name in (('battery_charge_w','charge_w'),
                                                       ('battery_discharge_w','discharge_w'))}}
            self.options = options
        self.wallbox = WALLBOX_DRIVERS[options["wallbox_type"]](ha, json.loads(options["wallbox_parameters"]))
        self.eos = EOS(options["eos_url"], options.get("eos_timeout_s", EOS_TIMEOUT_S))
        self.influx = Influx(options["influx_url"], options["influx_database"],
                             options["influx_user"], influx_credential(options))
        self.directory = Path(directory)
        setup_file = self.directory / 'eos_setup.json'
        self.eos_configured_at = instant(json.loads(setup_file.read_text(encoding='utf-8')).get('at')) if setup_file.exists() else None
        if setup_file.exists() and self.eos_configured_at is None:
            raise ValueError('Invalid EOS configuration plan boundary')
        self.control_file = self.directory / "control.json"
        control = json.loads(self.control_file.read_text(encoding="utf-8")) if self.control_file.exists() else {"enabled": False}
        if (not isinstance(control, dict) or control.keys() != {"enabled"}
                or type(control["enabled"]) is not bool):
            raise ValueError("Invalid persisted control setting")
        self.control_enabled = control["enabled"]
        self.control_scope_file = self.directory / "control_scope.json"
        self.control_scope = load_control_scope(self.control_scope_file, self.control_file, self.control_enabled)
        self.file = self.directory / "daily.json"
        raw = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self.battery_limits_managed = raw.pop("_battery_limits_managed", False)
        if type(self.battery_limits_managed) is not bool:
            raise ValueError("Invalid battery limits synchronization metadata")
        self.daily = daily_settings({"battery_min_soc": options["battery_min_soc"],
                                     "battery_max_soc": options["battery_max_soc"],
                                     **raw, "fast": False}, options["regulation_interval_s"])

    def update(self, values, *, manage_battery_limits=False):
        checked = daily_settings({"battery_min_soc": self.daily["battery_min_soc"],
                                  "battery_max_soc": self.daily["battery_max_soc"], **values},
                                 self.options["regulation_interval_s"])
        managed = self.battery_limits_managed or manage_battery_limits
        persisted = {**checked, "fast": False}
        if managed:
            persisted["_battery_limits_managed"] = True
        save(self.file, persisted)
        self.daily = checked
        self.battery_limits_managed = managed


    def set_control_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Explicit boolean required for control setting")
        self.set_control_scope({area: enabled for area in CONTROL_AREAS}, enabled)

    def set_control_scope(self, scope, enabled):
        """Persist the enabled areas. ``enabled`` is the legacy flag: true only
        when every controllable area is enabled, so an older version never
        takes over more devices than chosen here."""
        scope = checked_control_scope(scope)
        if type(enabled) is not bool:
            raise ValueError("Explicit boolean required for control setting")
        if enabled != self.control_enabled or not self.control_file.exists():
            save(self.control_file, {"enabled": enabled})
            self.control_enabled = enabled
        save(self.control_scope_file, scope)
        self.control_scope = scope
