"""Estimated savings against a home without EOS Energiezentrale.

The comparison home takes only the real load curve of all consumers and the real PV
generation; everything else is simulated. PV covers the load first, its surplus charges
a virtual battery up to its charging power and the rest is exported; a deficit
discharges the virtual battery down to its minimum SoC and up to its discharging power,
and the rest comes from the grid. Nobody controls it: it never charges from the grid and
never exports from the battery. The virtual battery starts empty at its minimum SoC.

A vehicle in the comparison home charges at full power from plug-in until it holds
the energy needed for its target SoC, and at least as much as it actually received.
The need follows the current goal: the SoC at plug-in stays, a later or changed charge
plan and the vehicle's capacity apply at once. The session is settled when the vehicle
is unplugged, when its charge goal is removed (deleted or expired) and when its real SoC
reaches the goal: if the comparison home charged more than reality, the excess is removed
from the latest simulated charging hours of that session, energy and cost, so both homes
deliver the same energy in every period and day. A vehicle that stays plugged in then
starts a new session at its current SoC; without an active goal it follows the energy
it really receives. The virtual battery is not simulated again for
those hours; the removed energy lowers the grid import by the vehicle's share of it in
that hour. An hour of an earlier release lacks that share: there all of it counts as grid
import, as a vehicle charging at full power on plug-in draws far more than the battery's
discharging power. While a session
is open, its comparison is provisional.

Costs are valued like the ledger values consumption: grid import at the grid price,
PV used directly at the feed-in tariff, battery energy at the cost of its charge and
export credited with the feed-in tariff. The virtual battery only holds PV surplus, so
its energy costs the feed-in tariff of the PV that charged it, divided by the charging
and discharging efficiencies at the power of the moment. The real costs come from the
ledger report of the same hours, so they match its net cost without the grid base fee,
which is the same in both homes. Amounts are kWh/EUR on the AC side.
"""
import logging
from dataclasses import dataclass

from ..sdk.values import number
from ..eos.efficiency_curves import efficiency

_LOGGER = logging.getLogger(__name__)
# A vehicle reported unplugged keeps its session this long, so a brief wallbox outage
# does not end it, correct it and start the charge to its target again.
UNPLUG_CONFIRM_S = 300


def percent_value(value):
    value = number(value)
    return value if value is not None and 0 <= value <= 100 else None

# Two scenarios: 'rest' runs house and heat pump only, 'full' adds the vehicles that
# charge at once. Their difference is the vehicles' share of the comparison cost.
SCENARIOS = ('rest', 'full')
FIELDS = ('actual_eur', 'rest_eur', 'full_eur', 'car_actual_kwh', 'car_baseline_kwh', 'estimated_seconds', 'seconds')
# Energy flows of the real home (measured) and of the simulated home ('full' scenario) for the
# comparison view, in kWh on the AC side; sim_battery_eur is the value of the virtual battery's energy.
FLOWS = ('pv_kwh', 'real_load_kwh', 'real_import_kwh', 'real_export_kwh', 'real_charge_kwh', 'real_discharge_kwh',
         'sim_load_kwh', 'sim_import_kwh', 'sim_export_kwh', 'sim_direct_kwh', 'sim_charge_kwh', 'sim_discharge_kwh',
         'sim_battery_eur')
# Grid import of both scenarios with its booked cost, for a tariff changed afterwards (see reprice).
# Every vehicle keeps its part of the difference under the same two names without the scenario.
IMPORTS = ('full_import_kwh', 'full_import_eur', 'rest_import_kwh', 'rest_import_eur')
VEHICLE_IMPORTS = ('import_kwh', 'import_eur')
# Real costs and consumption of the ledger consumers in the same hours, added by the report.
SPLITS = ('costs', 'energy')


# Stored comparisons of another version are discarded and started again.
VERSION = 4
# Below this comparison cost a percentage would mislead, e.g. a home that mostly exports.
MIN_COMPARISON_EUR = .01


@dataclass
class BookedImport:
    """Real direct grid import of an hour as the ledger booked it, before repricing."""
    kwh: float = 0.
    # The part of ``kwh`` with a known price, and its cost.
    priced_kwh: float = 0.
    eur: float = 0.

    def add(self, grid):
        """Add the grid source of one consumer of the hour."""
        self.kwh += grid['kwh']
        self.priced_kwh += grid['kwh'] - grid.get('cost_unknown_kwh', 0.)
        self.eur += grid['cost_eur']

    def price_ct(self):
        """Booked price [ct/kWh] of the priced import; None without one."""
        return self.eur / self.priced_kwh * 100 if self.priced_kwh > 1e-9 else None


@dataclass
class Slot:
    """What the comparison vehicle of a session charged in one hour.

    Stored as a list, ``[kwh, eur, session_kwh, import_kwh, import_eur]``, as earlier releases
    read it. Hours of an earlier release lack the later fields: ``None`` means unknown.
    """
    kwh: float = 0.
    eur: float = 0.
    # Session energy at the end of the hour, for the simulated SoC.
    session_kwh: float | None = None
    # Grid import of the vehicle and its booked cost, for a tariff changed afterwards.
    import_kwh: float | None = None
    import_eur: float | None = None

    @classmethod
    def load(cls, value):
        """A stored slot; anything else than a list of numbers is an empty hour."""
        values = [number(item) for item in value[:5]] if isinstance(value, list) else []
        values += [None] * (5 - len(values))
        return cls(values[0] or 0., values[1] or 0., *values[2:])

    def dump(self):
        values = [self.kwh, self.eur, self.session_kwh, self.import_kwh, self.import_eur]
        while values[-1] is None:
            values.pop()
        # A gap before a known field is stored as 0 like before.
        return [0. if value is None else value for value in values]

    def imports(self):
        """The booked import fields, or none for an hour of an earlier release."""
        if self.import_kwh is None or self.import_eur is None:
            return {}
        return {'import_kwh': self.import_kwh, 'import_eur': self.import_eur}


def _sessions(sessions, convert):
    """Copy of the sessions with their slots converted between list and Slot."""
    return {key: {**value, **({'slots': {slot: convert(entry) for slot, entry in value['slots'].items()}}
                              if isinstance(value.get('slots'), dict) else {})}
            for key, value in sessions.items()}


def empty():
    return {**dict.fromkeys(FIELDS + FLOWS + IMPORTS, 0.), 'vehicles': {}, **{key: {} for key in SPLITS}, 'soc': {}}


def add(target, source):
    """Add ``source`` to ``target``; amounts are summed, the battery SoCs keep the latest value."""
    for key in FIELDS + FLOWS:
        target[key] = target.get(key, 0.) + source.get(key, 0.)
    # An hour begun by an earlier release has no import costs; a part of them would mislead.
    for key in IMPORTS:
        if key in target:
            target[key] += source.get(key, 0.)
    soc = target.setdefault('soc', {})
    soc.update({key: value for key, value in (source.get('soc') or {}).items() if value is not None})
    for split in SPLITS:
        values = target.setdefault(split, {})
        for key, value in (source.get(split) or {}).items():
            values[key] = values.get(key, 0.) + value
    vehicles = target.setdefault('vehicles', {})
    for key, value in (source.get('vehicles') or {}).items():
        entry = vehicles.setdefault(key, {'eur': 0., 'kwh': 0.})
        entry['eur'] += value.get('eur', 0.)
        entry['kwh'] += value.get('kwh', 0.)
        for name in VEHICLE_IMPORTS:
            if name in value:
                entry[name] = entry.get(name, 0.) + value[name]
    return target


def battery_window(effective, limits):
    """Usable content of the virtual battery in kWh and its power limits in W, or None."""
    if not isinstance(effective, dict) or not isinstance(limits, dict):
        return None
    capacity = number(effective.get('capacity_wh'))
    low, high = number(limits.get('min_soc')), number(limits.get('max_soc'))
    charge, discharge = number(limits.get('charge_w')), number(limits.get('discharge_w'))
    if (capacity is None or capacity <= 0 or low is None or high is None or not 0 <= low < high <= 100
            or charge is None or discharge is None or charge < 0 or discharge < 0):
        return None
    return {'capacity_kwh': capacity / 1000, 'min_kwh': capacity * low / 100000, 'max_kwh': capacity * high / 100000,
            'charge_w': charge, 'discharge_w': discharge, 'effective': effective}


def step(battery, pv_w, load_w, hours, window, price_ct, feed_in_ct):
    """One interval of the comparison home.

    ``battery`` is the virtual battery's stored energy in kWh and the value of the part
    above its minimum in EUR, or None without a battery. Returns the energy flows, the
    energy cost of the interval and the new battery.
    """
    pv, load = max(0., pv_w), max(0., load_w)
    feed = (feed_in_ct or 0.) / 100
    direct = min(pv, load) * hours / 1000
    surplus = (pv - load) * hours / 1000
    result = {'direct_kwh': direct, 'import_kwh': max(0., -surplus), 'export_kwh': max(0., surplus),
              'charge_kwh': 0., 'battery_kwh': 0., 'battery_eur': 0., 'battery': battery}
    if window is not None and battery is not None and hours > 0:
        content, value = battery
        effective = window['effective']
        if surplus > 0:
            power = min(window['charge_w'], surplus * 1000 / hours)
            rate = efficiency(effective, 'charge', power)
            room = max(0., window['max_kwh'] - content)
            stored = min(power * hours / 1000, room / rate if rate > 0 else 0.)
            # The stored PV would otherwise have earned the feed-in tariff.
            result.update(export_kwh=surplus - stored, charge_kwh=stored,
                          battery=(content + stored * rate, value + stored * feed))
        elif surplus < 0:
            deficit = -surplus
            power = min(window['discharge_w'], deficit * 1000 / hours)
            rate = efficiency(effective, 'discharge', power)
            available = max(0., content - window['min_kwh'])
            delivered = min(power * hours / 1000, available * rate)
            withdrawn = delivered / rate if rate > 0 else 0.
            cost = value * withdrawn / available if available > 0 else 0.
            result.update(import_kwh=deficit - delivered, battery_kwh=delivered, battery_eur=cost,
                          battery=(content - withdrawn, value - cost))
    result['cost_eur'] = (result['import_kwh'] * (price_ct or 0.) / 100 + direct * feed + result['battery_eur']
                          - result['export_kwh'] * feed)
    return result


class SavingsModel:
    """Incremental comparison home; its state is a JSON-compatible dict."""

    def __init__(self, state=None):
        state = state if isinstance(state, dict) else {}
        self.content = {key: number((state.get('content') or {}).get(key)) for key in SCENARIOS}
        self.value = {key: number((state.get('value') or {}).get(key)) or 0. for key in SCENARIOS}
        sessions = state.get('sessions')
        self.sessions = _sessions({key: value for key, value in sessions.items()
                                   if isinstance(key, str) and isinstance(value, dict)}, Slot.load) \
            if isinstance(sessions, dict) else {}
        # Corrections of sessions settled while their vehicle stays plugged in, for interval().
        self.pending = []

    def state(self):
        return {'version': VERSION, 'content': dict(self.content), 'value': dict(self.value),
                'sessions': _sessions(self.sessions, Slot.dump)}

    def start(self, window):
        """Begin both virtual batteries empty, at their minimum SoC."""
        for key in SCENARIOS:
            if self.content[key] is None:
                self.content[key], self.value[key] = window['min_kwh'], 0.

    def vehicle(self, key, context, actual_w, hours, slot=None):
        """Energy the comparison vehicle takes in this interval in kWh, or None when its
        session has ended (unplugged for UNPLUG_CONFIRM_S)."""
        session = self.sessions.get(key)
        connected = context.get('connected')
        if connected is False:
            if session is None:
                return None
            session['away_s'] = session.get('away_s', 0.) + hours * 3600
            if session['away_s'] < UNPLUG_CONFIRM_S:
                # Energy measured meanwhile still belongs to the session.
                session['actual_kwh'] += max(0., actual_w or 0.) * hours / 1000
                self.record(session, slot, 0.)
                return 0.
            return None
        soc = percent_value(context.get('soc'))
        if session is None and connected is not True and not (actual_w and actual_w > 0):
            # Neither plugged in nor charging: no session to follow.
            return 0.
        if session is None:
            # Only a confirmed plug-in starts charging to the target; with an unknown plug
            # state the comparison vehicle only follows the energy it really received.
            session = self.sessions[key] = self.new_session(soc if connected is True else None)
            _LOGGER.info('Savings comparison vehicle session started: vehicle=%s', key)
        session['away_s'] = 0.
        if connected is True:
            reason = self.settle_reason(session, context, soc)
            if reason is not None:
                self.pending += self.finish(key, reason)
                session = self.sessions[key] = self.new_session(soc)
                if reason == 'goal_reached':
                    session['reached'] = True
            self.update_goal(key, session, context, soc)
        energy = max(0., actual_w or 0.) * hours / 1000
        session['actual_kwh'] += energy
        session['power_w'] = max(session['power_w'], number(context.get('max_power_w')) or 0., max(0., actual_w or 0.))
        wanted = max(session['need_kwh'], session['actual_kwh']) - session['baseline_kwh']
        delivered = max(0., min(wanted, session['power_w'] * hours / 1000))
        session['baseline_kwh'] += delivered
        self.record(session, slot, delivered)
        return delivered

    @staticmethod
    def new_session(soc):
        return {'need_kwh': 0., 'actual_kwh': 0., 'baseline_kwh': 0., 'marginal_eur': 0., 'power_w': 0.,
                'slots': {}, 'start_soc': soc, 'target_soc': None, 'capacity_wh': None, 'efficiency': None,
                'goal_active': None}

    @staticmethod
    def settle_reason(session, context, soc):
        """Why a plugged-in session is settled now: 'goal_removed', 'goal_reached' or None.

        ``goal_active`` False means no charge goal applies (deleted or expired); None means
        unknown and settles nothing. A session that took no energy has nothing to settle.
        """
        if session['baseline_kwh'] <= 1e-9 and session['actual_kwh'] <= 1e-9:
            return None
        active = context.get('goal_active')
        if active is False and session.get('goal_active') is True:
            return 'goal_removed'
        target = percent_value(context.get('target_soc'))
        if active is True and soc is not None and target is not None:
            if soc < target:
                session.pop('reached', None)
            elif not session.get('reached'):
                return 'goal_reached'
        return None

    @staticmethod
    def update_goal(key, session, context, soc):
        """Follow the current target SoC, capacity and efficiency; the SoC at plug-in stays."""
        if 'slots' not in session:
            # A session of an earlier release keeps its fixed need.
            return
        active = context.get('goal_active')
        if active is not None:
            session['goal_active'] = active
        if session.get('start_soc') is None and soc is not None and session['actual_kwh'] <= 1e-6:
            session['start_soc'] = soc
        # Without an active goal the comparison vehicle follows the energy it really receives.
        target = percent_value(context.get('target_soc')) if active is not False else None
        if active is False:
            session['target_soc'], session['need_kwh'] = None, 0.
        capacity = number(context.get('capacity_wh'))
        rate = number(context.get('efficiency'))
        for name, value in (('target_soc', target), ('capacity_wh', capacity if capacity and capacity > 0 else None),
                            ('efficiency', rate if rate and 0 < rate <= 1 else None)):
            if value is not None:
                session[name] = value
        # A session of an earlier release lacks its SoC at plug-in and keeps its fixed need.
        start, target, capacity = session.get('start_soc'), session.get('target_soc'), session.get('capacity_wh')
        if None in (start, target, capacity):
            return
        need = max(0., target - start) * capacity / 100000 / (session.get('efficiency') or 1)
        if abs(need - session['need_kwh']) > 1e-6:
            if session['need_kwh'] > 0 or session['baseline_kwh'] > 0:
                _LOGGER.info('Savings comparison vehicle goal changed: vehicle=%s', key)
            session['need_kwh'] = need

    @staticmethod
    def simulated_soc(session, energy):
        """SoC of the comparison vehicle after ``energy`` kWh of this session, or None."""
        start, capacity = session.get('start_soc'), session.get('capacity_wh')
        if start is None or not capacity:
            return None
        return min(100., start + energy * (session.get('efficiency') or 1) * 100000 / capacity)

    @staticmethod
    def record(session, slot, delivered):
        """Remember the simulated charge per hour and the session energy at its end."""
        if slot is None or 'slots' not in session:
            return
        # A new hour books its imports; one restored from an earlier release has none.
        entry = session['slots'].setdefault(slot, Slot(import_kwh=0., import_eur=0.))
        entry.kwh += delivered
        entry.session_kwh = session['baseline_kwh']

    def finish(self, key, reason):
        """Corrections of the stored hours for what the comparison vehicle charged beyond
        the real session: a list of {'slot', 'vehicle', 'kwh', 'eur'[, 'sim_soc']}.

        A slot of None means the current interval (sessions without hourly slots)."""
        session = self.sessions.pop(key, None)
        if not session:
            return []
        excess = session['baseline_kwh'] - session['actual_kwh']
        slots = session.get('slots') or {}
        corrections = {}
        if excess > 1e-9 and session['baseline_kwh'] > 0:
            remaining = excess
            for slot, entry in reversed(list(slots.items())):
                if remaining <= 1e-9:
                    break
                take = min(entry.kwh, remaining)
                if take > 1e-12:
                    share = take / entry.kwh
                    corrections[slot] = {'slot': slot, 'vehicle': key, 'kwh': -take, 'eur': -entry.eur * share,
                                         **{name: -value * share for name, value in entry.imports().items()}}
                    remaining -= take
            if remaining > 1e-9:
                corrections[None] = {'slot': None, 'vehicle': key, 'kwh': -remaining,
                                     'eur': -remaining * session['marginal_eur'] / session['baseline_kwh']}
            # The simulated SoC of every hour follows the corrected energy.
            for slot, entry in slots.items():
                soc = (self.simulated_soc(session, min(entry.session_kwh, session['actual_kwh']))
                       if entry.session_kwh is not None else None)
                if soc is not None:
                    corrections.setdefault(slot, {'slot': slot, 'vehicle': key, 'kwh': 0., 'eur': 0.})['sim_soc'] = soc
        _LOGGER.info('Savings comparison vehicle session ended: vehicle=%s reason=%s corrected_hours=%d',
                     key, reason, sum(1 for item in corrections.values() if item['kwh'] < 0))
        return list(corrections.values())

    def flows(self, amount, row, result, load_w, sim_w, pv_w, hours, window):
        """Book the measured flows of the real home and the simulated ones of this interval."""
        kwh = hours / 1000
        grid = number(row.get('grid'))
        charge, discharge = number(row.get('battery_charge')), number(row.get('battery_discharge'))
        amount.update(pv_kwh=pv_w * kwh, real_load_kwh=load_w * kwh, sim_load_kwh=sim_w * kwh,
                      real_import_kwh=max(0., grid or 0.) * kwh, real_export_kwh=max(0., -(grid or 0.)) * kwh,
                      real_charge_kwh=max(0., charge or 0.) * kwh, real_discharge_kwh=max(0., discharge or 0.) * kwh,
                      sim_import_kwh=result['import_kwh'], sim_export_kwh=result['export_kwh'],
                      sim_direct_kwh=result['direct_kwh'], sim_charge_kwh=result['charge_kwh'],
                      sim_discharge_kwh=result['battery_kwh'], sim_battery_eur=result['battery_eur'])
        real = number(row.get('battery_soc'))
        content = self.content['full']
        amount['soc'] = {'real': real if real is not None and 0 <= real <= 100 else None,
                         'sim': content / window['capacity_kwh'] * 100
                         if window is not None and content is not None else None}

    def interval(self, row, hours, price_ct, feed_in_ct, window, vehicles, slot=None):
        """Book one interval of the comparison home; returns its amounts or None when the
        inputs are incomplete.

        Only the real load and PV generation of ``row`` are used. ``vehicles`` maps a
        vehicle key to (actual charging power in W, context). ``slot`` names the stored
        hour ('<hour>|<day>'); corrections of earlier hours are returned under
        'corrections' for the caller to apply to its stored hours (see ``correct``).
        """
        pv, load = number(row.get('solar')), number(row.get('house_total'))
        if pv is None or load is None or hours <= 0:
            return None
        if window is not None:
            self.start(window)
        amount = empty()
        amount['seconds'] = hours * 3600
        if row.get('estimated'):
            amount['estimated_seconds'] = amount['seconds']
        actual_car = sum(max(0., value or 0.) for value, _ in vehicles.values())
        rest = max(0., load - actual_car)
        baseline, corrections, socs = {}, [], {}
        for key, (watts, context) in vehicles.items():
            energy = self.vehicle(key, context, watts, hours, slot)
            if energy is None:
                corrections += self.finish(key, 'unplugged')
            else:
                baseline[key] = energy
                amount['car_actual_kwh'] += max(0., watts or 0.) * hours / 1000
                session = self.sessions.get(key)
                if session is not None:
                    socs[key + '|real'] = percent_value(context.get('soc'))
                    socs[key + '|sim'] = self.simulated_soc(session, session['baseline_kwh'])
        for key in [key for key in self.sessions if key not in vehicles]:
            corrections += self.finish(key, 'removed')
        corrections, self.pending = corrections + self.pending, []
        loads = {'rest': rest, 'full': rest + sum(baseline.values()) * 1000 / hours}
        for key in SCENARIOS:
            battery = (self.content[key], self.value[key]) if self.content[key] is not None else None
            result = step(battery, pv, loads[key], hours, window, price_ct, feed_in_ct)
            if result['battery'] is not None:
                self.content[key], self.value[key] = result['battery']
            amount[key + '_eur'] = result['cost_eur']
            import_eur = result['import_kwh'] * (price_ct or 0.) / 100
            amount.update({key + '_import_kwh': result['import_kwh'], key + '_import_eur': import_eur})
            if key == 'full':
                self.flows(amount, row, result, max(0., load), loads['full'], max(0., pv), hours, window)
        total = sum(baseline.values())
        marginal = amount['full_eur'] - amount['rest_eur']
        for key, energy in baseline.items():
            share = marginal * energy / total if total > 0 else 0.
            imports = {name: (amount['full_' + name] - amount['rest_' + name]) * energy / total if total > 0 else 0.
                       for name in VEHICLE_IMPORTS}
            amount['vehicles'][key] = {'eur': share, 'kwh': energy, **imports}
            session = self.sessions.get(key)
            if session is None:
                continue
            session['marginal_eur'] += share
            if slot is not None and 'slots' in session:
                entry = session['slots'][slot]
                entry.eur += share
                # Hours restored from an earlier release carry no imports.
                if entry.imports():
                    entry.import_kwh += imports['import_kwh']
                    entry.import_eur += imports['import_eur']
        amount['car_baseline_kwh'] = total
        amount['soc'].update({key: value for key, value in socs.items() if value is not None})
        stored = []
        for item in corrections:
            if item['slot'] is None:
                correct(amount, item, energy=False)
            else:
                stored.append(item)
        if stored:
            amount['corrections'] = stored
        return amount


def correct(amount, item, energy=True):
    """Apply one session correction to the stored amounts of an hour.

    Removed simulated charging lowers the comparison cost and vehicle energy; with
    ``energy`` it also lowers the simulated load and grid import (see module doc).
    """
    key, kwh, eur = item['vehicle'], item.get('kwh', 0.), item.get('eur', 0.)
    amount['car_baseline_kwh'] = amount.get('car_baseline_kwh', 0.) + kwh
    amount['full_eur'] = amount.get('full_eur', 0.) + eur
    if energy:
        amount['sim_load_kwh'] = max(0., amount.get('sim_load_kwh', 0.) + kwh)
        # The grid share of the removed charging, as the fixed tariff reprices it; an hour of an
        # earlier release does not know it and counts all of it as grid import.
        imported = item.get('import_kwh', kwh) if IMPORTS[0] in amount else kwh
        amount['sim_import_kwh'] = max(0., amount.get('sim_import_kwh', 0.) + imported)
    entry = amount.setdefault('vehicles', {}).setdefault(key, {'eur': 0., 'kwh': 0.})
    entry['eur'] += eur
    entry['kwh'] += kwh
    if energy and IMPORTS[0] in amount:
        for name in VEHICLE_IMPORTS:
            amount['full_' + name] += item.get(name, 0.)
            entry[name] = entry.get(name, 0.) + item.get(name, 0.)
    if item.get('sim_soc') is not None:
        amount.setdefault('soc', {})[key + '|sim'] = item['sim_soc']
    return amount


# Simulated flows with a cost other than the grid import.
PRICED_FLOWS = ('pv_kwh', 'sim_direct_kwh', 'sim_export_kwh', 'sim_charge_kwh', 'sim_discharge_kwh', 'sim_battery_eur')


def import_price(amount):
    """Grid price [ct/kWh] the stored comparison of an hour valued its import with, or None.

    Only an hour whose comparison home bought everything from the grid shows it: without PV
    and virtual battery its cost is the import alone.
    """
    kwh = amount.get('sim_import_kwh', 0.)
    if kwh <= 1e-9 or any(abs(amount.get(name, 0.)) > 1e-9 for name in PRICED_FLOWS):
        return None
    return amount.get('full_eur', 0.) / kwh * 100


def reprice(amount, price_ct, booked_ct):
    """Value the simulated grid import of a report copy at the fixed price of its day.

    The ledger report does the same with the real grid import; both homes keep one tariff.
    The virtual battery holds only PV surplus, so nothing else depends on the grid price.
    Hours of an earlier release lack the booked import cost: ``booked_ct`` is the price the
    ledger booked in that hour or ``import_price``, and the vehicle's energy counts as grid
    import. Returns False without such a price: the hour then has no comparison at the tariff
    of the report.
    """
    if price_ct is None:
        return True
    vehicles = amount.get('vehicles') or {}
    if IMPORTS[0] not in amount:
        full = amount.get('sim_import_kwh', 0.)
        if booked_ct is None:
            return full <= 1e-9
        if abs(booked_ct - price_ct) < 1e-9:
            return True
        rest = max(0., full - amount.get('car_baseline_kwh', 0.))
        energy = sum(value.get('kwh', 0.) for value in vehicles.values())
        for entry, prefix, kwh in [(amount, 'full_', full), (amount, 'rest_', rest)] + [
                (value, '', (full - rest) * value.get('kwh', 0.) / energy) for value in vehicles.values() if energy > 0]:
            entry.update({prefix + 'import_kwh': kwh, prefix + 'import_eur': kwh * booked_ct / 100})
        amount['estimated_seconds'] = amount.get('seconds', 0.)
    for entry, prefix in [(amount, 'full_'), (amount, 'rest_')] + [(value, '') for value in vehicles.values()]:
        entry[prefix + 'eur'] = (entry.get(prefix + 'eur', 0.) - entry.get(prefix + 'import_eur', 0.)
                                 + entry.get(prefix + 'import_kwh', 0.) * price_ct / 100)
    return True


def coverage(booked, consumers):
    """Share of a ledger hour that the comparison covers, 0..1.

    The comparison may cover only part of an hour, e.g. the hour it started in or an
    interval with incomplete readings. The ledger hour is then scaled by the real
    consumption of the covered intervals, or by their duration without consumption.
    """
    main = [value for name, value in consumers.items() if '/' not in name]
    seconds = max((number(value.get('seconds')) or 0. for value in main), default=0.)
    covered = number(booked.get('seconds')) or 0.
    if seconds <= 0 or covered >= seconds - 1:
        return 1.
    used = sum(number(value.get('kwh')) or 0. for value in main)
    load = number(booked.get('real_load_kwh')) or 0.
    if used > 1e-3 and load > 0:
        return min(1., load / used)
    return min(1., covered / seconds)


def ledger_amounts(consumers, export=None, share=1.):
    """Real costs of one hour from the ledger report's amounts per consumer.

    ``actual_eur`` is the net energy cost like the ledger's net cost without the grid
    base fee: consumer costs, battery energy at its book price, less the feed-in credit.
    ``share`` scales the hour to the part the comparison covers (see ``coverage``).
    """
    amount = {'actual_eur': 0., 'costs': {}, 'energy': {}}
    for name, value in consumers.items():
        cost = (number(value.get('cost_eur')) or 0.) * share
        if name == 'car' or name.startswith('car/'):
            amount['costs'][name] = cost
        elif name in ('house', 'heat'):
            amount['energy'][name] = (number(value.get('kwh')) or 0.) * share
        if '/' not in name:
            amount['actual_eur'] += cost
    if export is not None:
        amount['actual_eur'] -= (number(export.get('cost_eur')) or 0.) * share
    return amount


def _percent(part, whole):
    return min(100., max(0., (1 - part / whole) * 100)) if whole > 1e-6 else None


def compare(total):
    """Real and simulated home side by side: energy flows, costs, autarky and self-consumption.

    Autarky is the share of the consumption not drawn from the grid, self-consumption the
    share of the PV generation not exported; the SoCs are those at the end of the period.
    """
    pv, soc = total.get('pv_kwh', 0.), total.get('soc') or {}
    homes = {}
    for home, cost in (('real', total['actual_eur']), ('sim', total['full_eur'])):
        value = {name: total.get(f'{home}_{name}_kwh', 0.) for name in ('load', 'import', 'export', 'charge', 'discharge')}
        homes[home] = {**{name + '_kwh': amount for name, amount in value.items()}, 'cost_eur': cost,
                       'autarky_percent': _percent(value['import'], value['load']),
                       'self_consumption_percent': _percent(value['export'], pv), 'soc': soc.get(home)}
    homes['sim'].update(direct_kwh=total.get('sim_direct_kwh', 0.), battery_eur=total.get('sim_battery_eur', 0.))
    # Vehicle charging separately: energy, cost and, for a single vehicle, its SoC at the end.
    keys = {name.rsplit('|', 1)[0] for name in soc if '|' in name}
    single = next(iter(keys)) if len(keys) == 1 else None
    car_cost = (total.get('costs') or {}).get('car')
    vehicle = {'real_kwh': total.get('car_actual_kwh', 0.), 'sim_kwh': total.get('car_baseline_kwh', 0.),
               'real_cost_eur': car_cost, 'sim_cost_eur': total['full_eur'] - total['rest_eur'],
               'real_soc': soc.get(single + '|real') if single else None,
               'sim_soc': soc.get(single + '|sim') if single else None}
    other = {'real_cost_eur': total['actual_eur'] - (car_cost or 0.), 'sim_cost_eur': total['rest_eur']}
    return {'pv_kwh': pv, **homes, 'vehicle': vehicle, 'other': other}


def entry(comparison, saving, estimated):
    """One report row: costs without and with control, the saving and its share."""
    return {'comparison_eur': comparison, 'actual_eur': comparison - saving, 'saving_eur': saving,
            'percent': saving / comparison * 100 if comparison >= MIN_COMPARISON_EUR else None,
            'estimated': estimated}


def report(total):
    """Savings of a period from its booked amounts and the ledger's real costs.

    The vehicles' comparison cost is the extra cost of charging them at once and their
    actual cost comes from the ledger; the rest belongs to house and heat pump, which
    share it and its saving by their consumption.
    """
    costs, energy = total.get('costs') or {}, total.get('energy') or {}
    estimated = total['estimated_seconds'] > 0
    comparison = total['full_eur']
    overall = entry(comparison, comparison - total['actual_eur'], estimated)
    vehicles = total.get('vehicles') or {}
    car_comparison = total['full_eur'] - total['rest_eur']
    car = entry(car_comparison, car_comparison - (costs.get('car') or 0.), estimated)
    other = entry(total['rest_eur'], overall['saving_eur'] - car['saving_eur'], estimated)
    consumers = {'car': car}
    for key, value in vehicles.items():
        if key != 'car':
            consumers[key] = entry(value['eur'], value['eur'] - (costs.get(key) or 0.), estimated)
    used = {key: max(0., energy.get(key) or 0.) for key in ('house', 'heat')}
    for key, kwh in used.items():
        share = kwh / sum(used.values()) if sum(used.values()) > 0 else (1. if key == 'house' else 0.)
        consumers[key] = entry(other['comparison_eur'] * share, other['saving_eur'] * share, estimated)
    return {**overall, 'car_eur': car['saving_eur'], 'other_eur': other['saving_eur'],
            'car_actual_kwh': total['car_actual_kwh'], 'car_baseline_kwh': total['car_baseline_kwh'],
            'seconds': total['seconds'], 'compare': compare(total), 'consumers': consumers}
