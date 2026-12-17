"""Which configured vehicle is connected to which wallbox (charging point).

A charging point is a wallbox with its controller; its own vehicle row is its
default vehicle. Vehicles listed without a wallbox can charge at any point.

Per plug-in of a wallbox the assignment is decided in this order:

1. a manual choice of the user (a vehicle or a guest vehicle), valid until the
   wallbox is unplugged; a choice made while unplugged applies to the next plug-in,
2. the only vehicle whose own "connected" sensor switched on within the matching
   window around the plug-in of the wallbox (several such vehicles: ambiguous),
3. the only configured vehicle,
4. the only vehicle that is neither at another wallbox nor reported as not
   connected by its own sensor,
5. the default vehicle of the wallbox, unless its own sensor says it is not
   connected or it is at another wallbox.

Otherwise the wallbox stays unassigned: it shows no vehicle SoC until the user
chooses a vehicle. While the matching window runs, a later vehicle report can
still change the result; afterwards the decision is kept for the plug-in.
"""
from datetime import datetime
import json

from ..sdk.values import instant
from ..adapters.storage import save_json

GUEST = 'guest'
DEFAULT_WINDOW_S = 300
MIN_WINDOW_S = 30
MAX_WINDOW_S = 3600
SOURCES = ('manual', 'sensor', 'single', 'exclusion', 'default', 'ambiguous', 'unassigned', 'unplugged')


# Options of the controller that describe the connected vehicle rather than the wallbox.
CAR_KEYS = ('car_soc_entity', 'car_soc_scale', 'car_range_entity', 'capacity_wh', 'charging_efficiency',
            'max_current_a', 'max_phases')


def car_profile(options):
    return {key: options[key] for key in CAR_KEYS if key in options}


def guest_profile(home):
    """A guest or unknown vehicle: no own sensors, the limits of the wallbox's own vehicle."""
    return {**home, 'car_soc_entity': '', 'car_soc_scale': 'factor', 'car_range_entity': ''}


def load_assignments(path):
    """The remembered assignment; an unreadable file starts without one."""
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def save_assignments(path, value):
    save_json(path, value)


def checked_window(value):
    if type(value) is bool or not isinstance(value, (int, float)) or not MIN_WINDOW_S <= value <= MAX_WINDOW_S:
        raise ValueError('Invalid vehicle matching window')
    return int(value)


def connected_state(states, entity):
    """True/False from a binary sensor or a plug status; None when unknown."""
    if not entity:
        return None
    value = states.get(entity, {}).get('state')
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if value in {'on', 'true', 'connected', 'plugged', 'plugged_in', 'charging', 'yes'}:
        return True
    if value in {'off', 'false', 'disconnected', 'unplugged', 'not_connected', 'no'}:
        return False
    return None


def _stamp(value):
    return value.isoformat() if isinstance(value, datetime) else None


class Assignments:
    """Assignment of vehicles to charging points; the owner persists ``state()``."""

    def __init__(self, cars, points, window_s=DEFAULT_WINDOW_S, saved=None):
        # cars: {id: {'name': str, 'connected_entity': str}}, in configuration order.
        # points: {point id: default vehicle id or None}, in configuration order.
        self.cars = dict(cars)
        self.points = dict(points)
        self.window_s = checked_window(window_s)
        self.car_state = {car: {'connected': None, 'at': None} for car in self.cars}
        self.point_state = {point: self._empty() for point in self.points}
        self.changed = False
        self._restore(saved if isinstance(saved, dict) else {})

    @staticmethod
    def _empty():
        return {'vehicle': None, 'source': 'unplugged', 'manual': None, 'manual_session': False,
                'plugged': None, 'at': None, 'decided': False}

    def _valid_choice(self, value):
        return value == GUEST or value in self.cars

    def _restore(self, saved):
        cars, points = saved.get('cars'), saved.get('points')
        for car, value in (cars if isinstance(cars, dict) else {}).items():
            if car in self.car_state and isinstance(value, dict) and value.get('connected') in (True, False, None):
                at = instant(value.get('at')) if isinstance(value.get('at'), str) else None
                self.car_state[car] = {'connected': value.get('connected'), 'at': at}
        for point, value in (points if isinstance(points, dict) else {}).items():
            if point not in self.point_state or not isinstance(value, dict):
                continue
            state = self._empty()
            if value.get('plugged') in (True, False, None):
                state['plugged'] = value.get('plugged')
            state['at'] = instant(value.get('at')) if isinstance(value.get('at'), str) else None
            vehicle = value.get('vehicle')
            if vehicle is None or self._valid_choice(vehicle):
                state['vehicle'] = vehicle
            if value.get('source') in SOURCES:
                state['source'] = value['source']
            manual = value.get('manual')
            if manual is not None and self._valid_choice(manual):
                state['manual'] = manual
                state['manual_session'] = value.get('manual_session') is True
            state['decided'] = value.get('decided') is True
            # A vehicle removed from the configuration cannot remain assigned.
            if state['vehicle'] is None and state['source'] in {'manual', 'sensor', 'single', 'exclusion', 'default'}:
                state.update(source='unassigned', decided=False)
            self.point_state[point] = state

    def state(self):
        return {'cars': {car: {'connected': value['connected'], 'at': _stamp(value['at'])}
                         for car, value in self.car_state.items()},
                'points': {point: {**value, 'at': _stamp(value['at'])} for point, value in self.point_state.items()}}

    def observe(self, now, plugged, connected):
        """Update with the plug state of each wallbox and each vehicle's own sensor.

        ``plugged`` maps point id to True/False/None (None: wallbox state unknown,
        the previous assignment is kept); ``connected`` maps vehicle id to the state
        of its connected sensor (None: no sensor or unknown).
        """
        before = self.state()
        for car, value in connected.items():
            if car not in self.car_state:
                continue
            state = self.car_state[car]
            if value is True and state['connected'] is not True:
                # Without a known previous state the switch-on time is unknown.
                state['at'] = now if state['connected'] is False else None
            elif value is False:
                state['at'] = None
            if value is not None:
                state['connected'] = value
        for point, value in plugged.items():
            if point not in self.point_state or value is None:
                continue
            state = self.point_state[point]
            if value and state['plugged'] is not True:
                state.update(at=now if state['plugged'] is False else None, decided=False)
                if state['manual'] is not None:
                    state['manual_session'] = True
            elif not value and state['plugged'] is not False:
                if state['manual_session']:
                    state.update(manual=None, manual_session=False)
                state.update(at=None, decided=False)
            state['plugged'] = value
        for point in self.points:
            self._resolve(point, now)
        self.changed = self.changed or self.state() != before
        return self.changed

    def _taken(self, point):
        return {state['vehicle'] for key, state in self.point_state.items()
                if key != point and state['plugged'] is True and state['vehicle'] not in (None, GUEST)}

    def _resolve(self, point, now):
        state = self.point_state[point]
        if state['manual'] is not None:
            state.update(vehicle=state['manual'], source='manual')
            return
        if state['plugged'] is not True:
            only = next(iter(self.cars)) if len(self.cars) == 1 else None
            state.update(vehicle=only, source='single' if only else 'unplugged')
            return
        if state['decided']:
            return
        taken = self._taken(point)
        window_open = state['at'] is not None and (now - state['at']).total_seconds() < self.window_s
        candidates = []
        if state['at'] is not None:
            for car, value in self.car_state.items():
                if (car not in taken and value['connected'] is True and value['at'] is not None
                        and abs((value['at'] - state['at']).total_seconds()) <= self.window_s):
                    candidates.append(car)
        if len(candidates) == 1:
            vehicle, source = candidates[0], 'sensor'
        elif candidates:
            vehicle, source = None, 'ambiguous'
        else:
            eligible = [car for car in self.cars if car not in taken and self.car_state[car]['connected'] is not False]
            home = self.points.get(point)
            if len(self.cars) == 1:
                # The only vehicle is always assigned, whatever its own sensor reports.
                only = next(iter(self.cars))
                vehicle, source = (only, 'single') if only not in taken else (None, 'unassigned')
            elif len(eligible) == 1:
                vehicle, source = eligible[0], 'exclusion'
            elif home in eligible:
                vehicle, source = home, 'default'
            else:
                vehicle, source = None, 'unassigned'
        state.update(vehicle=vehicle, source=source, decided=not window_open)

    def choose(self, point, choice, now):
        """Manual choice: a vehicle id, GUEST, or None to return to the automatic decision."""
        if point not in self.point_state:
            raise ValueError('Unknown charging point')
        if choice is not None and not self._valid_choice(choice):
            raise ValueError('Unknown vehicle')
        state = self.point_state[point]
        before = self.state()
        if choice is None:
            state.update(manual=None, manual_session=False, decided=False)
        else:
            state.update(manual=choice, manual_session=state['plugged'] is True)
            if choice != GUEST:
                # A vehicle can only be at one wallbox: the other one becomes unassigned.
                for key, other in self.point_state.items():
                    if key == point or other['vehicle'] != choice:
                        continue
                    if other['manual'] == choice:
                        other.update(manual=None, manual_session=False)
                    other.update(vehicle=None, source='unassigned', decided=other['plugged'] is True)
        for key in self.points:
            self._resolve(key, now)
        self.changed = self.changed or self.state() != before
        return self.vehicle(point)

    def vehicle(self, point):
        return self.point_state[point]['vehicle']

    def view(self, point):
        state = self.point_state[point]
        vehicle = state['vehicle']
        return {'vehicle': vehicle, 'source': state['source'], 'manual': state['manual'] is not None,
                'pending': state['plugged'] is True and not state['decided'] and state['source'] != 'manual',
                'name': self.cars[vehicle]['name'] if vehicle in self.cars else None,
                'choices': [{'id': car, 'name': value['name']} for car, value in self.cars.items()],
                'window_s': self.window_s}

