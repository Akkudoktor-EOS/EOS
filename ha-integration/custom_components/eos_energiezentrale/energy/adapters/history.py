"""Small local cache for samples and modes, with optional InfluxQL history."""
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from zoneinfo import ZoneInfo

from ..model.domain import house_only
from ..sdk.values import instant, number
from .native_forecast import is_native, native_rows


def forecast_vehicle_resource(solution):
    """Resolve the owner of GENETIC's single EV curve from its recorded IDs."""
    if not isinstance(solution,dict):return None
    params=solution.get('parameters')
    params=params if isinstance(params,dict) else {}
    identifiers=[]
    for block in (params.get('ev'),params.get('eauto'),solution.get('ev_obj'),solution.get('eauto_obj')):
        if not isinstance(block,dict) or 'device_id' not in block:continue
        value=block['device_id']
        if not isinstance(value,str) or not value.strip():return None
        identifiers.append(value)
    owners=set(identifiers)
    return next(iter(owners)) if len(owners)==1 else None


def vehicle_forecast(rows,owner,resource):
    """Never expose a shared/foreign EV curve as this vehicle's prediction.

    The native solution has one curve per EOS resource (``vehicles``), GENETIC a single one.
    ``fleet_car`` is the planned power of all vehicles of a row, which share its grid exchange and PV."""
    include=bool(owner) and owner==resource
    result=[]
    for row in rows:
        curves=row.get('vehicles',{})
        fleet={'fleet_car':sum(number(curve.get('car')) or 0 for curve in curves.values())} if len(curves)>1 else {}
        result.append({**{key:value for key,value in row.items() if key!='vehicles' and (include or key not in {'car','car_soc'})},
                       **fleet,**curves.get(resource,{})})
    return result


def other_vehicles(rows,resource):
    """Forecast rows whose ``car`` is the planned power of all other vehicles (native solution only)."""
    result=[]
    for row in rows:
        if 'vehicles' in row:
            row={**row,'car':sum(number(curve.get('car')) or 0 for key,curve in row['vehicles'].items() if key!=resource)}
        result.append(row)
    return result


def forecast_offset(solution, ems, result, start, step):
    """Index of slot 0 in the forecast inputs.

    Older EOS versions start the inputs at slot 0. EOS 0.4.0rc4 (``first_slot_fraction``) starts
    them at midnight of its timezone (``start_timezone``), whatever offset ``start`` carries. Without
    that timezone the planned prices show the hour to use on a clock change day.
    """
    if "first_slot_fraction" not in solution:
        return 0
    zone = solution.get("start_timezone")
    if zone:
        start = start.astimezone(ZoneInfo(zone))
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    # Real time since midnight: a day with a clock change has 23 or 25 hours.
    wall, per_hour = int((start.timestamp() - midnight.timestamp()) // step), round(3600 / step)
    inputs, planned = ems.get("electricity_price_per_wh"), result.get("electricity_price")
    if isinstance(inputs, list) and isinstance(planned, list) and planned:
        for offset in (wall, wall - per_hour, wall + per_hour, 0):
            if offset >= 0 and inputs[offset:offset + len(planned)] == planned:
                return offset
    return wall


def forecast_rows(solution, now, battery=None):
    """Chart rows from the current interval on; ``battery`` is the EOS resource of the storage."""
    if not isinstance(solution, dict):
        return []
    if is_native(solution):
        return native_rows(solution, now, battery)
    start = instant(solution.get("start_solution_datetime"))
    step = number(solution.get("interval_seconds"))
    if not start or not step or not 60 <= step <= 3600 or not 0 <= (now - start).total_seconds() < 3600:
        return []
    params, result = solution.get("parameters") or {}, solution.get("result") or {}
    ems = params.get("ems") or {}
    battery, ev = params.get("pv_battery") or {}, params.get("ev") or {}
    hours = step / 3600
    offset = forecast_offset(solution, ems, result, start, step)
    # EOS 0.4.0rc4: the first result slot covers only this share of its interval.
    fraction = number(solution.get("first_slot_fraction"))
    fraction = fraction if fraction is not None and 0 < fraction <= 1 else 1

    def at(mapping, key, index):
        series = mapping.get(key)
        if mapping is ems:
            index += offset
        return number(series[index]) if isinstance(series, list) and index < len(series) else None

    def duration(index):
        """Hours a result slot covers."""
        return hours * fraction if index == 0 else hours

    def soc_at(key,index):
        value=at(result,key,index)
        return value if value is not None and 0<=value<=100 else None

    def power_from_soc(settings, key, index, bidirectional=False):
        start_soc, end_soc = soc_at(key,index), soc_at(key,index+1)
        capacity = number(settings.get("capacity_wh"))
        if start_soc is None or end_soc is None or capacity is None or capacity<=0:
            return None
        delta = (end_soc - start_soc) * capacity / 100 / duration(index)
        efficiency = number(settings.get("charging_efficiency"))
        if delta >= 0:
            return delta / efficiency if efficiency is not None and 0<efficiency<=1 else None
        return delta * (number(settings.get("discharging_efficiency")) or 1) if bidirectional else 0

    rows = []
    for i in range(min(4321, int(73 * 3600 / step))):
        time = start + timedelta(seconds=step * i)
        if time + timedelta(seconds=step) <= now or time > now + timedelta(hours=72):
            continue
        solar = at(ems, "pv_forecast_wh", i)
        load = at(ems, "total_load", i)
        price = at(ems, "electricity_price_per_wh", i)
        export = at(result, "grid_feed_in_wh_per_hour", i)
        grid_import = at(result, "grid_consumption_wh_per_hour", i)
        row = {"time": max(now, time).isoformat(), "end": (time + timedelta(seconds=step)).isoformat(),
               "solar": solar / hours if solar is not None else None,
               "house_total": load / hours if load is not None else None,
               "price": price * 100000 if price is not None else None,
               "grid": (grid_import - export) / duration(i) if grid_import is not None and export is not None else None,
               "battery": power_from_soc(battery, "battery_soc_per_hour", i, True),
               "battery_soc": soc_at("battery_soc_per_hour",i),
               "car": power_from_soc(ev, "ev_soc_per_hour", i),
               "car_soc": soc_at("ev_soc_per_hour",i)}
        if any(value is not None for key, value in row.items() if key not in {"time", "end"}):
            rows.append(row)
    return rows


class History:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS samples (stamp INTEGER PRIMARY KEY, payload TEXT NOT NULL)")

    def connect(self):
        return sqlite3.connect(self.path)

    def write(self, now, values):
        minute = int(now.timestamp()) // 60 * 60
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO samples VALUES (?, ?)", (minute, json.dumps(values)))
            db.execute("DELETE FROM samples WHERE stamp < ?", (minute - 172800,))

    def read_range(self, start, end):
        """Samples with start <= minute < end (UTC datetimes), oldest first."""
        with closing(self.connect()) as db:
            rows = db.execute("SELECT payload FROM samples WHERE stamp >= ? AND stamp < ? ORDER BY stamp",
                              (int(start.timestamp()), int(end.timestamp()))).fetchall()
        return [json.loads(row[0]) for row in rows]

    def read(self, now):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT payload FROM samples WHERE stamp >= ? ORDER BY stamp",
                              (int(now.timestamp()) - 86400,)).fetchall()
        return [json.loads(row[0]) for row in rows]


def influx_series(config):
    options = config.options
    units = [("W", 1), ("kW", 1000)]
    sources = {key: (options[key + "_entity"], units) for key in ("pv", "house", "grid", "heat")}
    sources["price"] = (options["price_entity"], [("EUR/kWh", 100), ("€/kWh", 100), ("ct/kWh", 1)])
    # Existing drivers expose optional entity mappings for external history.
    battery, wallbox = getattr(config.battery, "ids", {}), getattr(config.wallbox, "ids", {})
    sources.update({"car": (wallbox.get("power", ""), units),
                    "battery_charge": (battery.get("charge_power", ""), units),
                    "battery_discharge": (battery.get("discharge_power", ""), units),
                    "battery_soc": (battery.get("soc", ""), [("%", 1)]),
                    "car_soc": (options["car_soc_entity"], [("state", 100)] if options["car_soc_scale"] == "factor" else [("%", 1)])})
    rows = {}
    for key, (entity, measurements) in sources.items():
        if not entity:
            continue
        for stamp, value in config.influx.history(entity, measurements):
            rows.setdefault(stamp, {"time": stamp})[key] = value
    for row in rows.values():
        row["solar"] = row.get("pv")
        row["house_total"] = row.get("house")
        row["house"] = house_only(row.get("house_total"), row.get("car") if options.get("wallbox_type") != "none" else 0,
                                   row.get("heat") if options.get("heat_entity") else 0)
        if "battery_charge" in row and "battery_discharge" in row:
            row["battery"] = row["battery_charge"] - row["battery_discharge"]
    return [rows[key] for key in sorted(rows)]
