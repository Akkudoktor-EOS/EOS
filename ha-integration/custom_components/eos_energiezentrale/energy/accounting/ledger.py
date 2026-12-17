"""Durable proportional energy allocation and weighted battery cost inventory.

Amounts are AC-side kWh/EUR. Attribution is an accounting model, not a physical
trace of electrons. Missing inputs never become free energy or zero consumption.
"""
import calendar
import json
import logging
import sqlite3
from copy import deepcopy
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone

from ..model.domain import energy_balance
from ..sdk.values import instant, number
from ..sdk.failures import BackendError, BatteryMissing
from .estimates import FIELDS, MAX_GAP_SECONDS, interpolate, repair, known_rate
from ..measurements.estimates import estimate_sources
from .base_prices import checked_history, fixed_grid_price, reprice_grid
from . import grid_inventory
from ..eos.efficiency_curves import CurveError, checked_curves, efficiency, summary
from . import savings
from . import co2

_LOGGER = logging.getLogger(__name__)
# Why the accounting uses constant EOS efficiencies or the battery curve without inverter.
CURVE_REASONS = frozenset({'no_battery_profile', 'profile_api_missing', 'battery_profile_unavailable',
                           'battery_profile_invalid', 'inverter_unassigned', 'inverter_profile_unavailable',
                           'inverter_profile_invalid', 'curves_invalid'})

DEFAULTS = {"pv_price_ct": 0.0, "pv_price_source": "eos", "efficiency_source": "eos",
            "charge_efficiency": .95, "discharge_efficiency": .95,
            "capacity_wh": 11000.0, "initial_price_ct": None, "base_price_eur_month": 0.0,
            "base_price_history": None,
            # CO2 intensity of grid electricity (g/kWh) for hours without a measured intensity.
            "co2_factor_g": 380.0}
SOURCES = ("pv", "battery", "grid", "unknown")
# Ledger rows besides consumers: grid export valued with the feed-in tariff, battery charging by origin.
EXPORT, STORAGE = "export", "storage"
# Origin of stored energy: the stock tracks how much of its content (and cost) came from
# PV or the grid; discharged energy passes these shares on to the battery source.
ORIGINS = ("pv", "grid")
ORIGIN_FIELDS = ("pv_kwh", "pv_cost_eur", "grid_kwh", "grid_cost_eur")
STOCK_ORIGIN = ("pv_kwh", "pv_cost", "grid_kwh", "grid_cost")


def checked_settings(values):
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise BackendError("Unknown accounting setting", reason='unknown_fields')
    result = {**DEFAULTS, **values}
    for key in ("pv_price_source", "efficiency_source"):
        if result[key] not in {"eos", "manual"}:
            raise BackendError("Invalid accounting source: " + key, reason='invalid_type', fields=(key,))
    result['base_price_history'] = checked_history(result['base_price_history'])
    for key, low, high in (("pv_price_ct", -1000, 1000),
                           ("charge_efficiency", .1, 1), ("discharge_efficiency", .1, 1),
                           ("capacity_wh", 100, 1000000), ("initial_price_ct", -1000, 1000),
                           ("base_price_eur_month", 0, 1000), ("co2_factor_g", 0, 2000)):
        value = result[key]
        if key == "initial_price_ct" and value is None:
            continue
        if isinstance(value, bool) or number(value) is None or not low <= float(value) <= high:
            raise BackendError("Invalid accounting value: " + key, reason='out_of_range', fields=(key,))
        result[key] = float(value)
    return result


def stored_effective(value):
    """Effective values persisted by this or an older version; unusable curves are dropped."""
    if not isinstance(value, dict) or 'curves' not in value:
        return value
    try:
        return {**value, 'curves': checked_curves(value['curves'])}
    except CurveError:
        return {key: item for key, item in value.items() if key != 'curves'}


def empty():
    result = {"kwh": 0., "cost_eur": 0., "cost_unknown_kwh": 0., "estimated_kwh":0., "seconds": 0., "estimated_seconds":0.,
              "sources": {key: {"kwh": 0., "cost_eur": 0., "cost_unknown_kwh": 0., "estimated_kwh":0.} for key in SOURCES}}
    result["sources"]["battery"].update(dict.fromkeys(ORIGIN_FIELDS, 0.))
    return result


def add(target, source):
    for key in ("kwh", "cost_eur", "cost_unknown_kwh", "seconds", "estimated_kwh", "estimated_seconds"):
        target[key] = target.get(key,0)+source.get(key,0)
    for name in SOURCES:
        for key in ("kwh", "cost_eur", "cost_unknown_kwh", "estimated_kwh"):
            target["sources"][name][key] = target['sources'][name].get(key,0)+source['sources'][name].get(key,0)
    # Ledger rows written before the origin split carry no origin; they count as unknown origin.
    for key in ORIGIN_FIELDS:
        target["sources"]["battery"][key] = (target["sources"]["battery"].get(key,0)
                                             + source["sources"]["battery"].get(key,0))
    if source['sources']['battery'].get('grid_charges'):
        grid_inventory.merge(target['sources']['battery'].setdefault('grid_charges', {}),
                             source['sources']['battery']['grid_charges'])
    if source['sources']['battery'].get('grid_charges_estimated'):
        target['sources']['battery']['grid_charges_estimated'] = True


class Accounting:
    def __init__(self, directory, zone):
        self.path = directory / "accounting.sqlite3"
        self.zone = zone
        self.previous = None
        self.last_eos_attempt = None
        self.eos_battery = None
        self.curves_reason = None
        self.capacity_override = None
        self.eos_error = None
        self.eos_failure_details = {}
        self.pv_tariff = None
        self.pv_error = None
        self.pv_failure_details = {}
        self.last_pv_attempt = None
        # Battery limits and vehicle goals of the comparison home, set with each observation.
        self.savings_context = {}
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS energy (hour INTEGER, day TEXT, consumer TEXT, payload TEXT NOT NULL, PRIMARY KEY(hour,day,consumer))")
            db.execute("CREATE INDEX IF NOT EXISTS energy_day ON energy(day)")
            db.execute("CREATE TABLE IF NOT EXISTS savings (hour INTEGER, day TEXT, payload TEXT NOT NULL, PRIMARY KEY(hour,day))")
            # Hourly mean of the optional grid CO2 intensity sensor (sum and count of readings).
            db.execute("CREATE TABLE IF NOT EXISTS co2 (hour INTEGER PRIMARY KEY, total REAL NOT NULL, samples INTEGER NOT NULL)")
            rows = dict(db.execute("SELECT key,value FROM meta"))
        raw = json.loads(rows.get("settings", "{}"))
        raw = raw if isinstance(raw, dict) else {}
        # Settings written by a newer version (e.g. a beta) are kept unchanged but not
        # interpreted, so a downgrade keeps working and an upgrade finds them again.
        self.foreign_settings = {key: value for key, value in raw.items() if key not in DEFAULTS}
        raw = {key: value for key, value in raw.items() if key in DEFAULTS}
        # Preserve earlier nonzero manual prices; migrate the former zero default to EOS.
        if "pv_price_source" not in raw and raw.get("pv_price_ct",0) != 0:
            raw["pv_price_source"] = "manual"
        self.settings = checked_settings(raw)
        self.stock = json.loads(rows.get("stock", "null"))
        self.started = rows.get("started")
        self.reconcile = self.stock is not None
        self.initial_pv_valued = rows.get("initial_pv_valued") == "true"
        saved=json.loads(rows.get('previous','null'))
        if isinstance(saved,dict) and instant(saved.get('at')) is not None and isinstance(saved.get('row'),dict):
            self.previous=(instant(saved['at']),saved['row'])
        self.restored=self.previous is not None
        self.last_rate=json.loads(rows.get('last_rate','null'))
        self.cached_effective=stored_effective(json.loads(rows.get('effective','null')))
        state=json.loads(rows.get('savings','null'))
        if state is not None and (not isinstance(state,dict) or state.get('version')!=savings.VERSION):
            # A comparison booked by another version would mix incompatible amounts.
            with closing(self.connect()) as db, db:
                db.execute('DELETE FROM savings')
                db.execute("DELETE FROM meta WHERE key='savings'")
            state=None
        self.savings=savings.SavingsModel(state)
        self.restore_session_slots()

    def connect(self):
        return sqlite3.connect(self.path)

    def record_co2(self, now, value):
        """Add one reading of the grid CO2 intensity to the mean of its hour."""
        value = co2.intensity(value)
        if value is None or not hasattr(self, 'path'):
            return
        hour = int(now.timestamp()) // 3600 * 3600
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO co2 VALUES (?,?,1) ON CONFLICT(hour) DO UPDATE SET total=total+excluded.total, samples=samples+1",
                       (hour, value))

    def co2_report(self, own_by_hour):
        if not own_by_hour:
            return co2.summary({}, {}, self.settings['co2_factor_g'])
        with closing(self.connect()) as db:
            rows = db.execute("SELECT hour,total,samples FROM co2 WHERE hour>=? AND hour<=?",
                              (min(own_by_hour), max(own_by_hour))).fetchall()
        intensities = {hour: total / samples for hour, total, samples in rows if samples > 0}
        return co2.summary(own_by_hour, intensities, self.settings['co2_factor_g'])

    def configure(self, values):
        if not isinstance(values, dict):
            raise ValueError("Accounting settings must be an object")
        settings = checked_settings({**self.settings, **values})
        stock = deepcopy(self.stock)
        if stock is not None and settings['base_price_history'] != self.settings['base_price_history']:
            self.ensure_grid_lots(stock, self.effective())
            grid_inventory.revalue(stock, settings)
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('settings',?)", (json.dumps({**getattr(self, 'foreign_settings', {}), **settings}),))
            if stock is not None:
                db.execute("INSERT OR REPLACE INTO meta VALUES ('stock',?)", (json.dumps(stock),))
        self.settings = settings
        self.stock = stock

    def ensure_grid_lots(self, stock, effective):
        if 'grid_lots' in stock:
            return
        rows = []
        if stock.get('grid_kwh', 0.) > 0 and hasattr(self, 'path'):
            with closing(self.connect()) as db:
                rows = [(hour, day, consumer, json.loads(payload)) for hour, day, consumer, payload in
                        db.execute('SELECT hour,day,consumer,payload FROM energy ORDER BY hour,day,consumer')]
        grid_inventory.recover(stock, rows, effective or self.settings)

    def report_amount(self, hour, day, consumer, payload):
        amount = json.loads(payload)
        source = amount['sources']['battery']
        untracked = source.get('grid_kwh', 0.) - sum(lot['kwh'] for lot in source.get('grid_charges', {}).values())
        if (consumer not in (EXPORT, STORAGE) and untracked > 1e-9
                and any(row.get('grid_price_source') == 'fixed' for row in self.settings.get('base_price_history') or [])):
            effective = self.effective() or self.settings
            key = (effective['charge_efficiency'], effective['discharge_efficiency'])
            cached_key, cached = getattr(self, '_grid_history', (None, {}))
            if key != cached_key:
                with closing(self.connect()) as db:
                    rows = [(stamp, date, name, json.loads(value)) for stamp, date, name, value in
                            db.execute('SELECT hour,day,consumer,payload FROM energy ORDER BY hour,day,consumer')]
                cached = {}
                grid_inventory.legacy_lots(rows, effective, cached)
                self._grid_history = (key, cached)
            legacy = cached.get((hour, day, consumer))
            if legacy is not None:
                grid_inventory.merge(source.setdefault('grid_charges', {}), legacy['grid_charges'])
                source['grid_cost_eur'] = source.get('grid_cost_eur', 0.) + legacy['origin_cost_correction']
                source['grid_charges_estimated'] = True
        return amount

    def refresh_eos(self, eos, resource, now, storage=True):
        """Update tariff and battery data from EOS; a site without ``storage`` needs no battery there."""
        self.refresh_tariff(eos,now)
        if self.last_eos_attempt is not None and (now-self.last_eos_attempt).total_seconds() < (60 if self.eos_error else 3600):
            return
        self.last_eos_attempt = now
        try:
            values = eos.battery_accounting(resource)
            if not isinstance(values, dict) or values.keys() - {"curves", "curves_reason"} != {"capacity_wh", "charge_efficiency", "discharge_efficiency"}:
                raise ValueError("Incomplete EOS battery data")
            curves, reason = values.pop("curves", None), values.pop("curves_reason", None)
            validated = checked_settings({**self.settings, **values})
            battery = {key: validated[key] for key in ("capacity_wh", "charge_efficiency", "discharge_efficiency")}
            if curves is not None:
                try:
                    battery["curves"] = checked_curves(curves)
                except CurveError:
                    reason = "curves_invalid"
                else:
                    if battery["curves"]["inverter"] is None and reason is None:
                        reason = "inverter_unassigned"
            self.record_curves(battery.get("curves"), reason if reason in CURVE_REASONS else None)
            self.eos_battery = battery
            self.eos_error = None
        except BatteryMissing as error:
            from ..sdk.issues import failure_details
            self.eos_error = "unavailable" if storage else None
            self.eos_failure_details = failure_details(error)
        except (ValueError, OSError, TimeoutError, KeyError, TypeError) as error:
            self.eos_error = "unavailable"
            from ..sdk.issues import failure_details
            self.eos_failure_details = failure_details(error)

    def record_curves(self, curves, reason):
        """Log which efficiency model the accounting uses, once per change."""
        model = 'constant' if curves is None else 'battery_inverter' if curves['inverter'] else 'battery'
        previous = getattr(self, '_curve_state', None)
        self.curves_reason = reason
        if previous == (model, reason):
            return
        self._curve_state = (model, reason)
        if reason in (None, 'no_battery_profile'):
            _LOGGER.info('EOS efficiency model for accounting: %s', model)
        else:
            _LOGGER.warning('EOS efficiency curves incomplete for accounting: model=%s reason=%s', model, reason)

    def refresh_tariff(self, eos, now):
        if self.settings["pv_price_source"] != "eos":
            return
        if self.last_pv_attempt is not None and (now-self.last_pv_attempt).total_seconds() < (60 if self.pv_error else 300):
            return
        self.last_pv_attempt = now
        try:
            tariff = eos.feedin_accounting(now)
            if not isinstance(tariff,dict) or tariff.keys() not in ({"constant_ct"},{"series"}):
                raise ValueError("Invalid tariff response")
            if "constant_ct" in tariff and (number(tariff["constant_ct"]) is None or not -1000<=tariff["constant_ct"]<=1000):
                raise ValueError("Invalid feed-in price")
            self.pv_tariff = tariff
            self.pv_error = None
        except (ValueError, OSError, TimeoutError, KeyError, TypeError) as error:
            self.pv_error = "unavailable"
            from ..sdk.issues import failure_details
            self.pv_failure_details = failure_details(error)

    def pv_price(self, when=None):
        if self.settings["pv_price_source"] == "manual":
            return self.settings["pv_price_ct"]
        tariff = getattr(self,"pv_tariff",None)
        if not isinstance(tariff,dict):
            return None
        if "constant_ct" in tariff:
            return number(tariff["constant_ct"])
        stamp = instant(when)
        for row in tariff.get("series",[]):
            start,end = instant(row.get("time")),instant(row.get("end"))
            if stamp is not None and start is not None and end is not None and start<=stamp<end:
                return number(row.get("price_ct"))
        return None

    def effective(self):
        values=(self.eos_battery or self.cached_effective) if self.settings['efficiency_source']=='eos' else self.settings
        if values is not None and self.capacity_override is not None:
            return {**values,'capacity_wh':self.capacity_override}
        return values

    def curves_reason_view(self):
        return self.curves_reason if self.settings['efficiency_source'] == 'eos' else None

    def fallback_rate(self,row,effective):
        # Preserve the established initial-stock convention when migrating old data.
        if self.stock is not None and self.stock['unknown']>0 and not getattr(self,'initial_pv_valued',False):
            initial=self.settings['initial_price_ct']
            if initial is not None: return initial/100
            price=self.pv_price(row.get('time'))
            if price is not None and effective is not None: return price/100/effective['charge_efficiency']
        rate=known_rate(self.stock)
        if rate is not None: return rate
        if number(getattr(self,'last_rate',None)) is not None: return self.last_rate
        initial=self.settings['initial_price_ct']
        if initial is not None: return initial/100
        price=self.pv_price(row.get('time'))
        return price/100/effective['charge_efficiency'] if price is not None and effective is not None else None

    def value_unknown(self,row,effective):
        if self.stock is None: return
        self.stock.setdefault('estimated',0.)
        rate=self.fallback_rate(row,effective)
        if rate is not None and self.stock['unknown']>0:
            grid_inventory.value_unknown(self.stock, rate)
            self.stock['cost']+=self.stock['unknown']*rate
            self.stock['estimated']=min(self.stock['kwh'],self.stock['estimated']+self.stock['unknown'])
            self.stock['unknown']=0.
            self.initial_pv_valued=True
        rate=known_rate(self.stock)
        if rate is not None:
            self.last_rate=rate
            if self.stock['unknown']==0: self.initial_pv_valued=True

    def reconcile_stock(self,row,effective,estimated=True):
        soc=number(row.get('battery_soc'))
        if effective is None or soc is None: return
        energy=max(0,min(100,soc))*effective['capacity_wh']/100000
        if self.stock is None:
            self.stock={'kwh':energy,'cost':0.,'unknown':energy,'estimated':0.}
        elif energy<self.stock['kwh'] and self.stock['kwh']>0:
            ratio=energy/self.stock['kwh']
            for key in ('cost','unknown','estimated',*STOCK_ORIGIN): self.stock[key]=self.stock.get(key,0)*ratio
            grid_inventory.scale(self.stock, ratio)
            self.stock['kwh']=energy
        elif energy>self.stock['kwh']:
            self.stock['unknown']+=energy-self.stock['kwh']
            self.stock['kwh']=energy
        self.value_unknown(row,effective)
        if estimated: self.stock['estimated']=energy

    def _persist(self,db,now,sample):
        values={'stock':self.stock,'previous':{'at':now.isoformat(),'row':sample},'savings':self.savings.state(),
                'initial_pv_valued':self.initial_pv_valued,'last_rate':getattr(self,'last_rate',None),
                'effective':self.effective()}
        for key,value in values.items():
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(key,json.dumps(value)))
        if self.started is not None:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('started',?)",(self.started,))

    def observe(self, live, vehicles=(), context=None):
        """Book the interval since the previous observation.

        ``context`` carries the battery limits and the single vehicle's goal for the
        savings comparison; without it the comparison home has no battery limits.
        """
        if context is not None:
            self.savings_context=context
        now=instant(live.get('time'))
        if now is None or (self.previous is not None and now<=self.previous[0]): return
        self.record_co2(now, live.get('co2_intensity'))
        # The AC balance defines consumption and its split; raw readings are the fallback.
        balance=live.get('balance') if isinstance(live.get('balance'),dict) else {}
        fitted=balance.get('consumers') or {}
        consumers={key:fitted.get(key,live.get(key)) for key in ('house','heat','car')}
        consumers.update({'car/'+vehicle['id']:fitted.get('car/'+vehicle['id'],vehicle.get('live',{}).get('car')) for vehicle in vehicles})
        sample={key:number(balance.get(key,live.get(key))) for key in FIELDS}
        sample.update(time=now.isoformat(),consumers={key:number(value) for key,value in consumers.items()})
        if balance.get('estimated'): sample['estimated']=True
        effective=self.effective()
        previous=self.previous
        backup=deepcopy((self.stock,self.last_rate,self.initial_pv_valued,self.started,self.reconcile,self.restored,
                         self.savings.state()))
        try:
            with closing(self.connect()) as db, db:
                if previous is None:
                    if self.stock is None: self.reconcile_stock(sample,effective,False)
                    self.value_unknown(sample,effective)
                else:
                    elapsed=(now-previous[0]).total_seconds()
                    if self.stock is None or self.reconcile:
                        self.reconcile_stock(previous[1],effective,self.reconcile)
                        self.reconcile=False
                    self.value_unknown(previous[1],effective)
                    estimated=elapsed>120 or self.restored or any(number(previous[1].get(key)) is None
                        for key in ('solar','grid','battery_charge','battery_discharge','house_total'))
                    estimated = estimated or self.grid_price(previous[1]) is None
                    estimated=estimated or any(number(previous[1].get('consumers',{}).get(key)) is None and number(value) is not None
                        for key,value in sample['consumers'].items() if key in previous[1].get('consumers',{}))
                    if elapsed>MAX_GAP_SECONDS:
                        # Do not extrapolate days of consumption from two power readings.
                        # The book price survives; the measured SoC anchors the new stock.
                        self.reconcile_stock(sample,effective)
                    else:
                        cursor=previous[0]
                        while cursor<now:
                            hour=int(cursor.timestamp())//3600*3600
                            next_hour=datetime.fromtimestamp(hour+3600,timezone.utc)
                            midnight=datetime.combine(cursor.astimezone(self.zone).date()+timedelta(days=1),time(),self.zone).astimezone(timezone.utc)
                            end=min(now,next_hour,midnight,cursor+timedelta(minutes=5))
                            fraction=((cursor-previous[0]).total_seconds()+(end-cursor).total_seconds()/2)/elapsed
                            row=(interpolate(previous[1],sample,fraction) if estimated else repair(dict(previous[1])))
                            row['time']=cursor.isoformat()
                            if effective is not None and self.settings['efficiency_source']=='eos' and self.eos_battery is None:
                                row['estimated']=True
                            amounts=self.allocate(row,(end-cursor).total_seconds()/3600000,effective)
                            day=cursor.astimezone(self.zone).date().isoformat()
                            self.book_savings(db,row,(end-cursor).total_seconds()/3600,effective,vehicles,hour,day)
                            for consumer,amount in amounts.items():
                                old=db.execute('SELECT payload FROM energy WHERE hour=? AND day=? AND consumer=?',(hour,day,consumer)).fetchone()
                                total=json.loads(old[0]) if old else empty()
                                add(total,amount)
                                db.execute('INSERT OR REPLACE INTO energy VALUES (?,?,?,?)',(hour,day,consumer,json.dumps(total)))
                            cursor=end
                        if self.started is None: self.started=previous[0].isoformat()
                        if estimated or any(number(previous[1].get(key)) is None for key in ('battery_charge','battery_discharge')):
                            self.reconcile_stock(sample,effective)
                self._persist(db,now,sample)
        except Exception:
            (self.stock,self.last_rate,self.initial_pv_valued,self.started,self.reconcile,self.restored,state)=backup
            self.savings=savings.SavingsModel(state)
            raise
        self.previous=(now,sample)
        self.restored=False

    def restore_session_slots(self):
        """Give a vehicle session of an earlier release its hourly slots from the stored hours.

        Its hours are the latest stored hours that book this vehicle; an hour without it
        ends the search. Without slots its excess could only be credited when unplugged.
        """
        open_sessions=[key for key,value in self.savings.sessions.items() if 'slots' not in value]
        if not open_sessions: return
        with closing(self.connect()) as db:
            rows=db.execute('SELECT hour,day,payload FROM savings ORDER BY hour DESC').fetchall()
        for key in open_sessions:
            slots=[]
            for hour,day,payload in rows:
                entry=(json.loads(payload).get('vehicles') or {}).get(key)
                if entry is None: break
                slots.append((f'{hour}|{day}',savings.Slot(number(entry.get('kwh')) or 0.,number(entry.get('eur')) or 0.)))
            self.savings.sessions[key]['slots']=dict(reversed(slots))
            _LOGGER.info('Savings comparison vehicle session restored: vehicle=%s hours=%d',key,len(slots))

    def vehicle_contexts(self, row, vehicles):
        """Charging power and goal of each vehicle in this interval, keyed like the ledger."""
        consumers=row.get('consumers',{})
        result={}
        for vehicle in vehicles or ():
            key='car/'+str(vehicle.get('id'))
            if key not in consumers: continue
            live=vehicle.get('live') if isinstance(vehicle.get('live'),dict) else {}
            limits=vehicle.get('charge_limits') if isinstance(vehicle.get('charge_limits'),dict) else {}
            result[key]=(number(consumers.get(key)),{'connected':live.get('car_connected'),'soc':live.get('car_soc'),
                'target_soc':vehicle.get('charge_target_soc'),'goal_active':vehicle.get('charge_goal_active'),
                'capacity_wh':limits.get('capacity_wh'),
                'efficiency':limits.get('efficiency'),'max_power_w':live.get('max_charge_power_w')})
        # A missing charging power does not end an open session: it counts as no charging.
        if not result and 'car' in consumers and (number(consumers.get('car')) is not None or 'car' in self.savings.sessions):
            result['car']=(number(consumers.get('car')),dict(self.savings_context.get('vehicle') or {}))
        return result

    def book_savings(self,db,row,hours,effective,vehicles,hour,day):
        window=savings.battery_window(effective,self.savings_context.get('battery'))
        amount=self.savings.interval(row,hours,self.grid_price(row),self.pv_price(row.get('time')),window,
                                     self.vehicle_contexts(row,vehicles),f'{hour}|{day}')
        if amount is None: return
        corrections=amount.pop('corrections',[])
        old=db.execute('SELECT payload FROM savings WHERE hour=? AND day=?',(hour,day)).fetchone()
        total=savings.add(json.loads(old[0]) if old else savings.empty(),amount)
        db.execute('INSERT OR REPLACE INTO savings VALUES (?,?,?)',(hour,day,json.dumps(total)))
        # A finished vehicle session corrects the hours it charged too much in.
        for item in corrections:
            slot_hour,slot_day=item['slot'].split('|',1)
            key=(int(slot_hour),slot_day)
            stored=db.execute('SELECT payload FROM savings WHERE hour=? AND day=?',key).fetchone()
            if stored is None:
                # The hour is gone (e.g. cleared): book the correction now, as a credit.
                key,payload=(hour,day),savings.correct(json.loads(db.execute(
                    'SELECT payload FROM savings WHERE hour=? AND day=?',(hour,day)).fetchone()[0]),
                    {**item,'sim_soc':None},energy=False)
            else:
                payload=savings.correct(json.loads(stored[0]),item)
            db.execute('INSERT OR REPLACE INTO savings VALUES (?,?,?)',(*key,json.dumps(payload)))

    def savings_report(self, start, end, period, hourly, booked, now):
        """Savings of the report period, in total and per chart bin.

        ``hourly`` maps (hour, day) to the report's repaired and repriced ledger amounts
        per consumer; only hours with a booked comparison count, so both homes cover the
        same time and the real costs match the ledger's net cost without the base fee.
        ``booked`` maps them to the real direct grid import before repricing (BookedImport).
        """
        first=int(datetime.combine(start,time(),self.zone).timestamp())//3600*3600-MAX_GAP_SECONDS
        last=int(datetime.combine(end,time(),self.zone).timestamp())+MAX_GAP_SECONDS
        with closing(self.connect()) as db:
            rows=db.execute('SELECT hour,day,payload FROM savings WHERE hour>=? AND hour<? AND day>=? AND day<? ORDER BY hour',
                            (first,last,start.isoformat(),end.isoformat())).fetchall()
        if not rows:
            return None
        total,bins=savings.empty(),{}
        for hour,day,payload in rows:
            key=datetime.fromtimestamp(hour,timezone.utc).isoformat() if period=='day' else day if period=='month' else day[:7]
            amount=json.loads(payload)
            grid=booked.get((hour,day)) or savings.BookedImport()
            # Without own grid import in the hour only the stored comparison can tell its price;
            # the price of another hour of a changing tariff would be a guess.
            booked_ct=grid.price_ct()
            if booked_ct is None:
                booked_ct=savings.import_price(amount)
            if grid.kwh>1e-9 and grid.kwh-grid.priced_kwh>1e-9:
                # Import without a price was booked as free, also in the comparison. With a price
                # for a part of the hour it is unknown which part the comparison covers.
                booked_ct=None if grid.priced_kwh>1e-9 else 0.
            if not savings.reprice(amount,fixed_grid_price(self.settings,day),booked_ct):
                continue
            consumers={}
            for name,value in (hourly.get((hour,day)) or {}).items():
                value=deepcopy(value)
                if name not in (EXPORT,STORAGE): self.estimate_unpriced_battery(value,now)
                consumers[name]=value
            export=consumers.pop(EXPORT,None)
            consumers.pop(STORAGE,None)
            # Only the part of the ledger hour that the comparison covers counts.
            savings.add(amount,savings.ledger_amounts(consumers,export,savings.coverage(amount,consumers)))
            savings.add(total,amount)
            savings.add(bins.setdefault(key,savings.empty()),amount)
        if not bins:
            return None
        def compact(value):
            return {key:item for key,item in value.items() if key!='consumers'}
        result=[]
        cumulative=0.
        for key,value in sorted(bins.items()):
            entry=compact(savings.report(value))
            # Running saving of the period up to the end of this bin, for the comparison chart.
            cumulative+=entry['saving_eur']
            result.append({'time':key,**entry,'cumulative_saving_eur':cumulative})
        # An open vehicle session that charged more than reality still gets corrected.
        pending=any(value['baseline_kwh']>value['actual_kwh']+1e-3
                    and any(slot.split('|',1)[1]<end.isoformat() for slot in value.get('slots') or ())
                    for value in self.savings.sessions.values())
        return {**savings.report(total),'bins':result,'vehicle_pending':pending}

    def grid_price(self, row):
        stamp = instant(row.get('time'))
        fixed = fixed_grid_price(self.settings, stamp.astimezone(self.zone).date().isoformat()) if stamp else None
        return fixed if fixed is not None else number(row.get('price'))

    def allocate(self, row, hours_per_thousand, effective):
        if self.stock is not None:
            self.ensure_grid_lots(self.stock, effective)
        def positive(key):
            value = number(row.get(key))
            return max(0, value) if value is not None else None
        pv, grid, discharge, charge = positive("solar"), number(row.get("grid")), positive("battery_discharge"), positive("battery_charge")
        outputs = {}
        sources_ok = all(value is not None for value in (pv, grid, discharge, charge))
        # At most 10%/300W balance residual is tolerated. Larger residuals are
        # visible as unknown rather than assigning async meter jumps to PV/grid.
        balance = energy_balance(pv, grid, discharge, charge, positive("house_total"))
        supplied = balance["supplied_w"] if balance else 0
        ratios = ({"pv": pv/supplied, "grid": max(0,grid)/supplied, "battery": discharge/supplied}
                  if balance and balance["balanced"] and supplied > 0 else {})
        self.value_unknown(row,effective)
        battery_rate, battery_unknown, battery_estimated = 0., 1., 0.
        # Per delivered kWh: the share from PV-/grid-charged stock and its cost.
        origin = dict.fromkeys(ORIGIN_FIELDS, 0.)
        grid_charges = {}
        discharge_efficiency = efficiency(effective, 'discharge', discharge) if effective is not None else None
        charge_efficiency = efficiency(effective, 'charge', charge) if effective is not None else None
        if discharge is not None and discharge > 0 and effective is not None and self.stock is not None:
            needed = discharge*hours_per_thousand/discharge_efficiency
            available = min(needed, self.stock["kwh"])
            fraction = available/self.stock["kwh"] if self.stock["kwh"] > 0 else 0
            delivered = discharge*hours_per_thousand
            for kind in ORIGINS:
                origin[kind+"_kwh"] = min(1., self.stock.get(kind+"_kwh",0)*fraction/needed)
                origin[kind+"_cost_eur"] = self.stock.get(kind+"_cost",0)*fraction/delivered
            cost = self.stock["cost"]*fraction
            unknown = self.stock["unknown"]*fraction + needed-available
            estimated=self.stock.get('estimated',0)*fraction
            fallback=self.fallback_rate(row,effective)
            if fallback is not None and needed>available:
                cost+=(needed-available)*fallback
                unknown-=needed-available
                estimated+=needed-available
            battery_rate = cost/(discharge*hours_per_thousand)
            battery_unknown = min(1., unknown/needed)
            battery_estimated=min(1.,estimated/needed)
            grid_charges = grid_inventory.withdrawals(self.stock, fraction, discharge_efficiency, delivered)
            grid_inventory.scale(self.stock, 1-fraction)
            for key in ("kwh", "cost", "unknown", "estimated", *STOCK_ORIGIN):
                self.stock[key] = self.stock.get(key,0)*(1-fraction)
        elif discharge is None or charge is None:
            # Preserve the known book price; flag uncertainty instead of erasing it.
            if self.stock is not None:
                self.stock['estimated']=self.stock['kwh']
        elif discharge>0 and effective is not None:
            rate=self.fallback_rate(row,effective)
            if rate is not None:
                battery_rate=rate/discharge_efficiency
                battery_unknown,battery_estimated=0.,1.
        price = self.grid_price(row)  # configured fixed tariff or live ct/kWh
        pv_price = self.pv_price(row.get("time"))
        rates = {"pv": pv_price/100 if pv_price is not None else 0., "grid": price/100 if price is not None else 0., "battery": battery_rate}
        unknowns = {"pv": 1. if pv_price is None else 0., "grid": 1. if price is None else 0., "battery": battery_unknown}
        for name, watts in row["consumers"].items():
            if number(watts) is None:
                continue
            amount = empty()
            energy = max(0, float(watts))*hours_per_thousand
            amount["kwh"] = energy
            amount["seconds"] = hours_per_thousand*3600000
            if row.get('estimated'): amount['estimated_seconds']=amount['seconds']
            for source in SOURCES:
                part = energy*(ratios.get(source,0) if ratios else (1 if source=="unknown" else 0))
                cost = part*rates.get(source,0)
                unknown = part*unknowns.get(source,1)
                estimated=part*(1 if row.get('estimated') else battery_estimated if source=='battery' else 0)
                amount["sources"][source] = {"kwh":part,"cost_eur":cost,"cost_unknown_kwh":unknown,'estimated_kwh':estimated}
                if source == "battery":
                    amount["sources"][source].update({key: part*share for key, share in origin.items()})
                    if grid_charges and part > 0:
                        amount['sources'][source]['grid_charges'] = {}
                        grid_inventory.merge(amount['sources'][source]['grid_charges'], grid_charges, part)
                amount["cost_eur"] += cost
                amount["cost_unknown_kwh"] += unknown
                amount['estimated_kwh']+=estimated
            outputs[name] = amount
        seconds = hours_per_thousand*3600000
        if grid is not None and grid < 0:
            # Export earns the feed-in tariff; its origin follows the local sources that were delivering.
            energy = -grid*hours_per_thousand
            amount = empty()
            amount.update(kwh=energy, seconds=seconds, cost_eur=energy*rates["pv"],
                          cost_unknown_kwh=energy*unknowns["pv"])
            if row.get('estimated'): amount.update(estimated_seconds=seconds, estimated_kwh=energy)
            local = (pv or 0) + (discharge or 0)
            shares = {"pv": pv/local, "battery": discharge/local} if sources_ok and local > 0 else {"unknown": 1.}
            for source, share in shares.items():
                amount["sources"][source] = {"kwh":energy*share, "cost_eur":energy*share*rates["pv"],
                    "cost_unknown_kwh":energy*share*unknowns["pv"], "estimated_kwh":energy*share if row.get('estimated') else 0.}
            outputs[EXPORT] = amount
        if charge is not None and charge > 0:
            energy = charge*hours_per_thousand
            amount = empty()
            amount.update(kwh=energy, seconds=seconds)
            if row.get('estimated'): amount.update(estimated_seconds=seconds, estimated_kwh=energy)
            known = {source: ratios.get(source, 0) for source in ("pv", "grid")} if ratios else {}
            shares = {**known, "unknown": max(0., 1-sum(known.values()))} if known else {"unknown": 1.}
            for source, share in shares.items():
                part = energy*share
                cost = part*rates.get(source, 0)
                unknown = part*unknowns.get(source, 1)
                amount["sources"][source] = {"kwh":part, "cost_eur":cost, "cost_unknown_kwh":unknown,
                                             "estimated_kwh":part if row.get('estimated') else 0.}
                amount["cost_eur"] += cost
                amount["cost_unknown_kwh"] += unknown
            outputs[STORAGE] = amount
        if charge is not None and charge > 0 and self.stock is not None and effective is not None:
            energy = charge*hours_per_thousand
            # A charging battery cannot be its own energy source.
            pv_ratio, grid_ratio = ratios.get("pv",0), ratios.get("grid",0)
            known_ratio = pv_ratio+grid_ratio
            self.stock["kwh"] += energy*charge_efficiency
            self.stock["cost"] += energy*(pv_ratio*rates["pv"]+grid_ratio*rates["grid"])
            for kind, share in (("pv", pv_ratio), ("grid", grid_ratio)):
                self.stock[kind+"_kwh"] = self.stock.get(kind+"_kwh",0) + energy*charge_efficiency*share
                self.stock[kind+"_cost"] = self.stock.get(kind+"_cost",0) + energy*share*rates[kind]
            stamp = instant(row.get('time'))
            day = stamp.astimezone(self.zone).date().isoformat() if stamp else ''
            grid_inventory.merge(self.stock.setdefault('grid_lots', {}), grid_inventory.charging_lot(
                day, energy*grid_ratio, charge_efficiency, price))
            self.stock["unknown"] += energy*charge_efficiency*min(1.,1-known_ratio+grid_ratio*unknowns["grid"]+pv_ratio*unknowns["pv"])
            if row.get('estimated'): self.stock['estimated']=min(self.stock['kwh'],self.stock.get('estimated',0)+energy*charge_efficiency)
            self.value_unknown(row,effective)
        return outputs

    def estimate_unpriced_battery(self,amount,now):
        """Repair only unpriced battery shares in report copies, never stored history."""
        source=amount['sources']['battery']
        unknown=source['cost_unknown_kwh']
        effective=self.effective()
        rate=self.fallback_rate({'time':now.isoformat()},effective)
        if unknown<=0 or effective is None or rate is None: return
        cost=unknown*rate/effective['discharge_efficiency']
        source['cost_eur']+=cost
        source['cost_unknown_kwh']=0.
        source['estimated_kwh']=min(source['kwh'],source.get('estimated_kwh',0)+unknown)
        amount['cost_eur']+=cost
        amount['cost_unknown_kwh']=max(0,amount['cost_unknown_kwh']-unknown)
        amount['estimated_kwh']=min(amount['kwh'],amount.get('estimated_kwh',0)+unknown)

    def report(self, values, now):
        if not isinstance(values, dict) or values.keys()-{"period", "date"}:
            raise ValueError("Invalid report request")
        period = values.get("period", "month")
        if period not in {"day", "month", "year"}:
            raise ValueError("Invalid report period")
        try:
            selected = date.fromisoformat(values.get("date", now.astimezone(self.zone).date().isoformat()))
        except (ValueError, TypeError) as error:
            raise ValueError("Invalid report date") from error
        if not 2000 <= selected.year <= 2100:
            raise ValueError("Report date outside supported range")
        start = selected if period=="day" else selected.replace(day=1) if period=="month" else selected.replace(month=1,day=1)
        end = start+timedelta(days=1) if period=="day" else start+timedelta(days=calendar.monthrange(start.year,start.month)[1]) if period=="month" else start.replace(year=start.year+1)
        first_hour = int(datetime.combine(start,time(),self.zone).timestamp())
        last_hour = int(datetime.combine(end,time(),self.zone).timestamp())
        with closing(self.connect()) as db:
            rows = db.execute("SELECT hour,day,consumer,payload FROM energy WHERE hour>=? AND hour<? ORDER BY hour",
                              (first_hour//3600*3600-MAX_GAP_SECONDS,last_hour+MAX_GAP_SECONDS)).fetchall()
        hourly = {}
        for hour, day, consumer, payload in rows:
            if consumer in (EXPORT, STORAGE):
                continue
            hourly.setdefault(consumer, []).append({**self.report_amount(hour, day, consumer, payload), 'day':day,
                                                     'time':datetime.fromtimestamp(hour,timezone.utc).isoformat()})
        for amounts in hourly.values():
            estimate_sources(amounts)
        repaired = {(consumer,amount['time'],amount['day']):amount for consumer,amounts in hourly.items() for amount in amounts}
        consumers = {}
        # The same repaired and repriced amounts per hour, for the real costs of the savings.
        ledger_hours = {}
        booked_grid = {}
        # Self-supplied energy of the whole home per hour, for the avoided CO2.
        own_by_hour = {}
        for hour, day, consumer, payload in rows:
            if not start.isoformat() <= day < end.isoformat():
                continue
            entry = consumers.setdefault(consumer, {"total":empty(),"bins":{}})
            key = datetime.fromtimestamp(hour,timezone.utc).isoformat() if period=="day" else day if period=="month" else day[:7]
            amount = repaired.get((consumer,datetime.fromtimestamp(hour,timezone.utc).isoformat(),day))
            if amount is None:
                amount = json.loads(payload)
            if consumer in ('house', 'heat', 'car'):
                booked_grid.setdefault((hour, day), savings.BookedImport()).add(amount['sources']['grid'])
            if consumer != EXPORT:
                reprice_grid(amount, fixed_grid_price(self.settings, day))
                grid_inventory.reprice_battery(amount, self.settings)
            add(entry["total"],amount)
            add(entry["bins"].setdefault(key,empty()),amount)
            ledger_hours.setdefault((hour,day),{})[consumer] = amount
            if consumer in ('house', 'heat', 'car'):
                own_by_hour[hour//3600*3600] = own_by_hour.get(hour//3600*3600, 0.) + co2.own_kwh(amount)
        for entry in consumers.values():
            entry["bins"]=[{"time":key,**value} for key,value in entry["bins"].items()]
            self.estimate_unpriced_battery(entry['total'],now)
            for amount in entry['bins']: self.estimate_unpriced_battery(amount,now)
        hours = []
        if period == "day":
            cursor = datetime.combine(start,time(),self.zone).astimezone(timezone.utc)
            stop = datetime.combine(end,time(),self.zone).astimezone(timezone.utc)
            stamp = int(cursor.timestamp())//3600*3600
            while stamp < stop.timestamp():
                hours.append(datetime.fromtimestamp(stamp,timezone.utc).isoformat())
                stamp += 3600
        today = now.astimezone(self.zone).date()
        first = max(start, (instant(self.started).astimezone(self.zone).date() if instant(self.started) else start))
        last = min(end, today+timedelta(days=1))
        base_days = max(0, (last-first).days)
        return {"period":period,"date":start.isoformat(),"end":end.isoformat(),"hours":hours,"consumers":consumers,
                "base_days":base_days,"base_start":first.isoformat(),
                "started":self.started,"settings":self.settings,"effective":self.effective(),
                "efficiency_curves":summary(self.effective()),"efficiency_curves_reason":self.curves_reason_view(),
                "eos_error":self.eos_error,"pv_tariff":self.pv_tariff,"pv_price_ct":self.pv_price(now.isoformat()),"pv_error":self.pv_error,"stock":self.stock,"method":"proportional",
                "savings":self.savings_report(start,end,period,ledger_hours,booked_grid,now),
                "co2":self.co2_report(own_by_hour)}
