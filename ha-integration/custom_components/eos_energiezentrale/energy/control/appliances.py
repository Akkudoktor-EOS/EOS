"""Household appliances: configuration, requested runs and switching at the time EOS plans.

EOS plans when an appliance runs; this module decides which run EOS may plan and reports and
switches it. Every run has its own EOS device id. EOS counts a finished run for the whole day, so
a second run on the same day needs a new id, and an instruction of an old plan can never start it.

Appliances are independent of storage and wallbox control. Commands are only queued here and sent
outside the control cycle (bridge/appliances.py), so a device that does not answer delays nothing.
The reported state of a switch, not the answer to a command, decides whether a run started or ended.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging
import re
import unicodedata

from ..adapters.storage import save_json
from ..model.domain import current_instruction, plan_series
from ..sdk.failures import BackendError
from ..sdk.issues import failure_details
from ..sdk.states import ENTITY, reading
from ..sdk.values import instant

_LOGGER = logging.getLogger(__name__)
KINDS = ('dishwasher', 'washer', 'dryer', 'water_heater', 'pump', 'other')
REPEATS = ('request', 'daily')
SWITCHES = frozenset({'switch', 'input_boolean'})
BUTTONS = frozenset({'button', 'input_button'})
# EOS applies a stricter rule above ten appliances; some may be configured in EOS itself.
MAX_APPLIANCES = 8
# EOS takes a load profile in fixed steps; run times are multiples of it.
STEP_MIN = 15
# A run on request may take any time of one day, so it needs some room in it.
MAX_DURATION_MIN = 1380
TIME = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d\Z')
IDENTITY = re.compile(r'[a-z][a-z0-9_]{0,31}\Z')
FIELDS = frozenset({'id', 'name', 'kind', 'entity', 'power_entity', 'energy_wh', 'duration_min',
                    'window_start', 'window_end', 'repeat', 'auto'})
# Below this power an appliance counts as finished, once its run time is over.
IDLE_W = 5
IDLE_S = 300
# A device switched off by hand for this long ends its run.
OFF_S = 60
# Pause between repeated commands, and how long a switch may take to report its new state.
RETRY_S = 30
CONFIRM_S = 300
# A button shows its last press at once; one that does not was not pressed.
PRESS_CONFIRM_S = 60
# After a withdrawn start its command may still arrive; the device is watched this long.
SETTLE_S = 60
# EOS brings removed devices back when its whole configuration is written; own ids stay known this long.
PUBLISHED_DAYS = 90
# EOS may plan a run for the last moment that fits; the next cycle comes a little later.
START_GRACE_S = 300
# An older power value says nothing about the device anymore.
POWER_MAX_AGE_S = 600
# The grid meter shows a started appliance after this time at the latest.
METER_S = 60
RECENT_H = 48
# Phases of a run after its start was requested; before that a run has no phase.
STARTING, RUNNING, STOPPING, FAILED = 'starting', 'running', 'stopping', 'failed'
ACTIVE = frozenset({STARTING, RUNNING, STOPPING})


@dataclass(frozen=True)
class Command:
    """One switch or button command for a run, to be sent outside the control cycle."""
    identity: str
    run: str
    entity: str
    on: bool


def rejected(reason, *fields):
    raise BackendError('Invalid appliance', reason=reason, fields=fields)


def domain(entity):
    return entity.split('.', 1)[0] if entity else ''


def validate(row):
    """One appliance as submitted by the panel or read from the file; unknown fields are refused."""
    if not isinstance(row, dict) or row.keys() - FIELDS:
        rejected('unknown_fields')
    value = {'kind': 'other', 'entity': '', 'power_entity': '', 'window_start': '00:00', 'window_end': '00:00',
             'repeat': 'request', 'auto': False, **row}
    name = value.get('name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not name.isprintable():
        rejected('invalid_appliance', 'name')
    value['name'] = name.strip()
    if value['kind'] not in KINDS:
        rejected('invalid_appliance', 'kind')
    if value['repeat'] not in REPEATS:
        rejected('invalid_appliance', 'repeat')
    if type(value['auto']) is not bool:
        rejected('invalid_type', 'auto')
    entity = value['entity']
    if not isinstance(entity, str) or entity and (not ENTITY.fullmatch(entity) or domain(entity) not in SWITCHES | BUTTONS):
        rejected('invalid_entity', 'entity')
    power = value['power_entity']
    if not isinstance(power, str) or power and (not ENTITY.fullmatch(power) or domain(power) != 'sensor'):
        rejected('invalid_entity', 'power_entity')
    if value['auto'] and not entity:
        rejected('entity_required', 'entity')
    if type(value.get('energy_wh')) is not int or not 1 <= value['energy_wh'] <= 50000:
        rejected('out_of_range', 'energy_wh')
    duration = value.get('duration_min')
    if type(duration) is not int or duration % STEP_MIN or not STEP_MIN <= duration <= MAX_DURATION_MIN:
        rejected('out_of_range', 'duration_min')
    for key in ('window_start', 'window_end'):
        if not isinstance(value[key], str) or not TIME.fullmatch(value[key]):
            rejected('invalid_appliance', key)
    if window_minutes(value) < duration:
        rejected('window_too_short', 'window_start', 'window_end')
    return value


def window_minutes(config):
    """Length of the allowed time of day; equal bounds mean the whole day."""
    start, end = (int(config[key][:2]) * 60 + int(config[key][3:]) for key in ('window_start', 'window_end'))
    return (end - start) % 1440 or 1440


def occurrence(config, now, zone, after=None):
    """Next window in which a complete run still fits, as (earliest start, latest end).

    ``after`` skips windows that begin before it, so a daily appliance runs once per window.
    """
    length = timedelta(minutes=config['duration_min'])
    if config['repeat'] == 'request' and window_minutes(config) == 1440:
        return now, now + timedelta(days=1)
    local = now.astimezone(zone).date()
    for offset in range(-1, 4):
        day = local + timedelta(days=offset)
        bounds = []
        for key, days in (('window_start', 0), ('window_end', int(config['window_end'] <= config['window_start']))):
            hour, minute = map(int, config[key].split(':'))
            date = day + timedelta(days=days)
            bounds.append(datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone))
        start, end = (bound.astimezone(now.tzinfo) for bound in bounds)
        if (after is None or start >= after) and max(start, now) + length <= end:
            return start, end
    return None


def new_run(config, now, window, after):
    """A run EOS may plan. ``after`` closes daily windows up to that time once the run is over.

    Seconds keep two runs apart; EOS measurement keys derive from this id.
    """
    return {'id': f"{config['id']}_{now:%Y%m%d%H%M%S}", 'earliest': window[0].isoformat(), 'deadline': window[1].isoformat(),
            'after': after, 'phase': None, 'started': None, 'automatic': False, 'aborted': False, 'before': None}


def average_w(config):
    return config['energy_wh'] * 60 / config['duration_min']


def phase(row):
    return row['run']['phase'] if row['run'] else None


def identity_for(config, taken):
    """Stable readable id from the name; it becomes part of the EOS device id."""
    text = unicodedata.normalize('NFKD', config['name'].replace('ß', 'ss')).encode('ascii', 'ignore').decode().lower()
    base = re.sub(r'[^a-z0-9]+', '_', text).strip('_')[:24]
    base = base if IDENTITY.fullmatch(base) else config['kind']
    return next(name for name in (base, *(f'{base}_{index}' for index in range(2, 99))) if name not in taken)


class Appliances:
    """Stored appliances and their runs. Callers hold the controller lock."""

    def __init__(self, directory, zone):
        self.path, self.zone = directory / 'appliances.json', zone
        self.rows = None
        # Device ids this integration wrote to EOS; only these are ever changed or removed there.
        self.published = []
        # A decision that applies already but could not be stored yet.
        self.unsaved = False
        # Entities controlled by other parts of the integration; set by the caller.
        self.reserved = frozenset()
        # In backup power operation nothing is started automatically; set by the caller.
        self.paused = False
        # Grid import still free for automatic starts in W, None without a limit; set by the caller.
        self.free_w = self.limit_w = None
        # Planned starts that wait for free import, and started loads the meter may not show yet.
        self.waiting = set()
        self.unmeasured = {}
        self.commands = []
        # The last command per appliance until its result is known, and buttons whose press was accepted.
        self.in_flight = {}
        self.pressed = set()
        self.stop_since = {}
        self.retry_at = {}
        self.low_since = {}
        self.off_since = {}
        self.failures = {}

    # Storage -----------------------------------------------------------------------------------
    def load(self):
        """Read the file once. A damaged file is reported and never overwritten by a guess."""
        if self.rows is not None:
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            self.rows = []
            return
        rows = []
        for row in data['appliances']:
            config = validate(row['config'])
            if not IDENTITY.fullmatch(config.get('id', '')):
                raise ValueError('Invalid stored appliance')
            run = row.get('run')
            if run is not None and (not isinstance(run['id'], str) or None in (instant(run['earliest']), instant(run['deadline']))
                                    or type(run['aborted']) is not bool or type(run['automatic']) is not bool
                                    or not {'after', 'before'} <= run.keys()
                                    or run['phase'] not in {None, FAILED, *ACTIVE}
                                    or run['phase'] is not None and instant(run['started']) is None):
                raise ValueError('Invalid stored appliance run')
            if run is not None and run['phase'] == STARTING and domain(config['entity']) in BUTTONS:
                # Home Assistant stopped during the press; whether it arrived is unknown.
                run['phase'] = FAILED
                self._failed(config['id'], BackendError('Button press interrupted', reason='settings_unconfirmed'))
            recent = [item for item in row.get('recent', []) if instant(item['start']) and instant(item['end'])]
            rows.append({'config': config, 'run': run, 'recent': recent, 'after': row.get('after'),
                         'missed': row.get('missed')})
        self.published = [item for item in data.get('published', []) if isinstance(item, str)]
        self.rows = rows

    def save(self):
        save_json(self.path, {'appliances': self.rows, 'published': self.published})
        self.unsaved = False

    def change(self, edit):
        """Apply an edit and store it; a failed write leaves the state as it was."""
        rows, published = [(row, deepcopy(row)) for row in self.rows], self.published
        try:
            result = edit()
            self.save()
            return result
        except Exception:
            # The same row objects again: a cycle in progress keeps working on them.
            for row, stored in rows:
                row.clear()
                row.update(stored)
            self.rows[:], self.published = [row for row, _ in rows], published
            raise

    def row(self, identity):
        row = next((row for row in self.rows if row['config']['id'] == identity), None)
        if row is None:
            rejected('appliance_missing')
        return row

    # Requests of the panel ---------------------------------------------------------------------
    def configure(self, values, now):
        """Create or edit an appliance."""
        config = validate(values)
        others = [row['config'] for row in self.rows if row['config']['id'] != config.get('id')]
        if config['entity'] and (config['entity'] in self.reserved or config['entity'] in {item['entity'] for item in others}):
            rejected('entity_in_use', 'entity')
        if 'id' in config:
            row = self.row(config['id'])
            if phase(row) in ACTIVE:
                rejected('appliance_running')
        elif len(self.rows) >= MAX_APPLIANCES:
            rejected('too_many_appliances')
        else:
            config['id'] = identity_for(config, {item['id'] for item in others})
            row = None

        def edit():
            target = row
            if target is None:
                target = {'config': config, 'run': None, 'recent': [], 'after': None, 'missed': None}
                self.rows.append(target)
            # After an unconfirmed start the device may be running: only the user plans another run.
            unsure = phase(target) == FAILED
            scheduled = (target['run'] is not None and not unsure
                         and target['config']['repeat'] == config['repeat'] == 'request')
            # A daily run already done keeps its window closed when only other values change.
            daily = target['config']['repeat'] == config['repeat'] == 'daily'
            after = target['run']['after'] if unsure else target['after'] if daily else None
            target.update(config=config, run=None, after=after, missed=None)
            # An edited request is planned anew; a daily appliance gets its run from the next tick.
            if scheduled:
                self._plan_run(target, now)
        self.change(edit)
        self._forget(config['id'])
        return config['id']

    def remove(self, identity):
        row = self.row(identity)
        # A device that never confirms "off", e.g. a plug that is gone, can still be removed.
        if phase(row) in (STARTING, RUNNING):
            rejected('appliance_running')
        self.change(lambda: self.rows.remove(row))
        self._forget(identity)

    def schedule(self, identity, now):
        row = self.row(identity)
        if row['run'] is None:
            self.change(lambda: self._plan_run(row, now))
        self.failures.pop(identity, None)

    def cancel(self, identity, now):
        """Withdraw a run that has not started; a daily appliance skips this window."""
        row = self.row(identity)
        if row['run'] is None:
            return
        if phase(row) in ACTIVE:
            rejected('appliance_running')
        self.change(lambda: row.update(run=None, after=row['run']['after'], missed=None))
        self._forget(identity)

    def start(self, identity, ha, now):
        """Start now by hand: switches the assigned entity, or only reports a run started at the device."""
        row = self.row(identity)
        if phase(row) in ACTIVE:
            return
        self._require_ready(row, ha)

        def edit():
            config = row['config']
            if row['run'] is None and config['repeat'] == 'daily':
                self._plan_run(row, now)
            run, after = row['run'], row['after']
            if run is not None:
                latest = instant(run['deadline']) - timedelta(minutes=config['duration_min'])
                if instant(run['earliest']) <= now <= latest:
                    return
                after = run['after'] if now > latest else after
            # Outside its window this is an extra run; it does not replace a daily run still to come.
            row.update(missed=None, run=new_run(config, now, (now, now + timedelta(days=1)), after))
        self.change(edit)
        self._start(row, ha, now, automatic=False)

    def finish(self, identity, ha, now):
        row = self.row(identity)
        if phase(row) in ACTIVE:
            self._stop(row, ha, now)

    def allow_automatic(self, identity, enabled):
        """Allow or withdraw automatic starts of one appliance; its run and the EOS plan stay as they are.

        Withdrawn, an automatic start the device has not confirmed yet is taken back, as when all control
        is switched off. A run that was started by hand or already runs is not affected.
        """
        if type(enabled) is not bool:
            rejected('invalid_type', 'auto')
        row = self.row(identity)
        entity = row['config']['entity']
        if enabled and not entity:
            rejected('entity_required', 'entity')
        if enabled and entity in self.reserved:
            rejected('entity_in_use', 'entity')
        withdraw = (not enabled and phase(row) == STARTING and row['run']['automatic']
                    and domain(entity) in SWITCHES)

        def edit():
            row['config']['auto'] = enabled
            if withdraw:
                row['run'].update(phase=STOPPING, aborted=True)
        self.change(edit)
        if withdraw:
            self.retry_at.pop(identity, None)

    def stop_automatic(self):
        """Switching off all control also ends automatic starts.

        A confirmed run is completed; a start the device has not confirmed yet is withdrawn. This
        applies at once, even if it cannot be stored.
        """
        for row in self.rows or []:
            self.unsaved |= row['config']['auto']
            row['config']['auto'] = False
            if phase(row) == STARTING and domain(row['config']['entity']) in SWITCHES:
                row['run'].update(phase=STOPPING, aborted=True)
                self.retry_at.pop(row['config']['id'], None)
                self.unsaved = True
        if self.unsaved:
            self.save()

    # Runs --------------------------------------------------------------------------------------
    def _plan_run(self, row, now):
        config = row['config']
        after = instant(row['after']) if config['repeat'] == 'daily' else None
        window = occurrence(config, now, self.zone, after)
        if window is not None:
            row.update(missed=None, run=new_run(config, now, window, window[1].isoformat()))

    def tick(self, ha, plan, now):
        """Advance every run. ``plan`` is the plan EOS delivered last, validated per instruction."""
        if self.unsaved:
            try:
                self.save()
            except OSError as error:
                # Tried again in the next cycle; the devices are handled meanwhile.
                _LOGGER.debug('Appliances could not be stored: exception=%s', type(error).__name__)
        self.waiting = set()
        for row in self.rows or []:
            identity = row['config']['id']
            try:
                self._advance(row, ha, plan, now)
            except Exception as error:
                # One device that cannot be reached must not stop the others or storage control.
                self._failed(identity, error)

    def _failed(self, identity, error):
        self.failures[identity] = failure_details(error)

    def _forget(self, identity):
        for store in (self.low_since, self.off_since, self.stop_since, self.failures, self.retry_at):
            store.pop(identity, None)
        self.pressed.discard(identity)

    def _ordered(self, row, plan, now):
        """EOS plans the run for now and starting it on its own is allowed."""
        run = row['run']
        order = current_instruction(plan, run['id'], now)
        return (row['config']['auto'] and not self.paused and order is not None and order.mode == 'RUN'
                and now >= instant(run['earliest']) and self._late(row, now) <= START_GRACE_S)

    @staticmethod
    def _late(row, now):
        """Seconds since the last moment at which the complete run still fitted."""
        return (now - (instant(row['run']['deadline']) - timedelta(minutes=row['config']['duration_min']))).total_seconds()

    def _advance(self, row, ha, plan, now):
        config, run = row['config'], row['run']
        if run is None:
            if config['repeat'] == 'daily' and occurrence(config, now, self.zone, instant(row['after'])) is not None:
                self.change(lambda: self._plan_run(row, now))
            return
        if phase(row) in ACTIVE:
            self._observe(row, ha, plan, now)
            return
        if phase(row) == FAILED and domain(config['entity']) in SWITCHES:
            state = self._switch_state(row, ha)
            if state == 'on':
                # The device reacted late: from now on its run is supervised like any other.
                self._confirm(row, now)
            if state != 'off':
                return
        if self._late(row, now) > START_GRACE_S:
            _LOGGER.info('Appliance run missed its window: appliance=%s', config['id'])
            self.change(lambda: row.update(run=None, after=run['after'], missed=run['deadline']))
            self._forget(config['id'])
            return
        if phase(row) is None and (self._ordered(row, plan, now) or config['id'] in self.failures):
            self._require_ready(row, ha)
            self.failures.pop(config['id'], None)
            if self._ordered(row, plan, now):
                if self._fits(row, now):
                    self._start(row, ha, now, automatic=True)
                else:
                    self.waiting.add(config['id'])

    def _fits(self, row, now):
        """The average power of the run still fits into the grid import limit."""
        others = self._unmeasured_w(now, without=row['config']['id'])
        return self.free_w is None or average_w(row['config']) <= self.free_w - others

    def _unmeasured_w(self, now, without=None):
        """Started loads the meter may not show yet; a start not confirmed may still arrive."""
        starting = {row['config']['id']: row for row in self.rows or [] if phase(row) == STARTING}
        for identity, row in starting.items():
            # After a restart the command of a pending start is only known from its stored run.
            self.unmeasured.setdefault(identity, (average_w(row['config']), now))
        self.unmeasured = {identity: (watts, since) for identity, (watts, since) in self.unmeasured.items()
                           if identity in starting or 0 <= (now - since).total_seconds() < METER_S}
        return sum(watts for identity, (watts, _) in self.unmeasured.items() if identity != without)

    def reserve_w(self, now):
        """Import that storage and vehicle charging leave free for starts waiting or under way.

        An appliance above the whole grid limit needs PV surplus to start. The others could be held
        back for its whole planned window without any, so it waits without a reservation.
        """
        unmeasured = self._unmeasured_w(now)
        waiting = [average_w(row['config']) for row in self.rows or []
                   if row['config']['id'] in self.waiting - self.unmeasured.keys()]
        return unmeasured + sum(watts for watts in waiting if self.limit_w is None or watts <= self.limit_w)

    def _due(self, identity, now):
        last = self.retry_at.get(identity)
        return last is None or not 0 <= (now - last).total_seconds() < RETRY_S

    def _send(self, row, now, on):
        config = row['config']
        self.retry_at[config['id']] = now
        if config['entity'] in self.reserved:
            # Assigned elsewhere in the meantime: never compete with the other control.
            rejected('entity_in_use', 'entity')
        if on:
            self.unmeasured[config['id']] = (average_w(config), now)
        command = Command(config['id'], row['run']['id'], config['entity'], on)
        self.in_flight[config['id']] = command
        self.commands.append(command)

    def take_commands(self):
        commands, self.commands = self.commands, []
        return commands

    def _require_ready(self, row, ha):
        """Home Assistant silently drops commands to an unavailable entity, so none is sent to one."""
        entity = row['config']['entity']
        if not entity:
            return
        if entity in self.reserved:
            rejected('entity_in_use', 'entity')
        state = ha.state(entity).get('state')
        if state not in ('on', 'off') if domain(entity) in SWITCHES else state in (None, 'unavailable'):
            rejected('entity_unavailable', 'entity')

    @staticmethod
    def _switch_state(row, ha):
        entity = row['config']['entity']
        return ha.state(entity).get('state') if domain(entity) in SWITCHES else None

    def _start(self, row, ha, now, *, automatic):
        """Store the start before the command leaves, so a restart in between never starts a second run."""
        identity, entity = row['config']['id'], row['config']['entity']
        before = ha.state(entity).get('state') if domain(entity) in BUTTONS else None
        self.change(lambda: row['run'].update(phase=STARTING if entity else RUNNING, started=now.isoformat(),
                                              automatic=automatic, aborted=False, before=before))
        self._forget(identity)
        if entity:
            self._send(row, now, True)
        _LOGGER.info('Appliance run started: appliance=%s switched=%s', identity, bool(entity))

    def _confirm(self, row, now):
        """The device runs; its time counts from here, not from the first command.

        After a restart during the start the moment is unknown. The earlier time of the command then
        keeps the run short. A start given up on was "off" before, so the device was switched on just now.
        """
        sent = phase(row) == FAILED or row['config']['id'] in self.retry_at
        # It draws power from now on; the meter follows later.
        self.unmeasured[row['config']['id']] = (average_w(row['config']), now)
        row['run'].update(phase=RUNNING, started=now.isoformat() if sent else row['run']['started'])
        self.failures.pop(row['config']['id'], None)
        # The run must end in time even if this cannot be stored; saving is repeated.
        self.unsaved = True
        try:
            self.save()
        except OSError as error:
            _LOGGER.debug('Appliances could not be stored: exception=%s', type(error).__name__)

    def command_done(self, command, error):
        """Result of a sent command; whether a switch followed it is read from its state in the next cycle."""
        if self.in_flight.get(command.identity) is command:
            del self.in_flight[command.identity]
        row = next((row for row in self.rows or [] if row['run'] and row['run']['id'] == command.run), None)
        if row is None or phase(row) not in (STARTING, STOPPING):
            return
        if error is not None:
            self._failed(command.identity, error)
        elif domain(command.entity) in BUTTONS:
            self.pressed.add(command.identity)

    def _observe_start(self, row, ha, plan, now):
        """Wait until the device confirms its start; only a switch can be commanded again safely."""
        run, identity, entity = row['run'], row['config']['id'], row['config']['entity']
        state = ha.state(entity).get('state')
        elapsed = (now - instant(run['started'])).total_seconds()
        if domain(entity) in BUTTONS:
            # A button shows its last press, but also one whose command failed afterwards.
            pressed, before = instant(state), instant(run['before'])
            # Only a press within the time of this start counts, not one restored from earlier.
            own = pressed is not None and 0 <= (pressed - instant(run['started'])).total_seconds() <= PRESS_CONFIRM_S
            if identity in self.pressed and own and (before is None or pressed > before):
                self._confirm(row, now)
            elif elapsed > PRESS_CONFIRM_S or identity not in self.in_flight and identity not in self.pressed:
                # Whether the press arrived is unknown. The user decides.
                self.change(lambda: run.update(phase=FAILED))
                if identity not in self.failures:
                    raise BackendError('Button press not confirmed', reason='settings_unconfirmed')
        elif state == 'on':
            self._confirm(row, now)
        elif elapsed > CONFIRM_S:
            self.change(lambda: run.update(phase=FAILED))
            raise BackendError('Appliance did not switch on', reason='settings_unconfirmed')
        elif self._due(identity, now) and (not run['automatic'] or self._ordered(row, plan, now)):
            if run['automatic'] and not self._fits(row, now):
                return
            self._require_ready(row, ha)
            self._send(row, now, True)

    def _observe(self, row, ha, plan, now):
        """Confirm a start, or end a run by its time, its measured power or a device switched off by hand."""
        config, run = row['config'], row['run']
        identity = config['id']
        if phase(row) == STOPPING:
            self._stop(row, ha, now)
            return
        if phase(row) == STARTING:
            self._observe_start(row, ha, plan, now)
            return
        elapsed = (now - instant(run['started'])).total_seconds()
        state = self._switch_state(row, ha)
        if state == 'off':
            since = self.off_since.setdefault(identity, now)
            if (now - since).total_seconds() >= OFF_S:
                self._stop(row, ha, now)
            return
        self.off_since.pop(identity, None)
        duration = config['duration_min'] * 60
        power = None
        if config['power_entity']:
            power = reading({config['power_entity']: ha.state(config['power_entity'])}, config['power_entity'], now,
                            'power', POWER_MAX_AGE_S)
        if power is not None and power < IDLE_W:
            self.low_since.setdefault(identity, now)
        else:
            self.low_since.pop(identity, None)
        idle = (now - self.low_since.get(identity, now)).total_seconds() >= IDLE_S
        # Measured power may extend a run up to twice its time, also when the sensor is lost.
        if elapsed >= duration and (not config['power_entity'] or idle or elapsed >= 2 * duration):
            self._stop(row, ha, now)

    def _stop(self, row, ha, now):
        """End a run. A switched device ends it only by reporting "off"; until then the command is repeated.

        "off" proves nothing while a command is under way or right after an unconfirmed start: that start
        may still arrive. So "off" is commanded at least once and the device watched for SETTLE_S.
        """
        run, identity = row['run'], row['config']['id']
        settling = (now - self.stop_since.get(identity, now)).total_seconds() < SETTLE_S
        unsettled = identity in self.in_flight or (run['aborted'] or phase(row) == STARTING) and settling
        if domain(row['config']['entity']) in SWITCHES and (unsettled or self._switch_state(row, ha) != 'off'):
            if phase(row) != STOPPING:
                # Switching off never depends on storage; what could not be stored is repeated.
                run.update(phase=STOPPING, aborted=phase(row) == STARTING)
                self.unsaved = True
                self.retry_at.pop(identity, None)
            since = self.stop_since.setdefault(identity, now)
            if self._due(identity, now):
                self._send(row, now, False)
            if self.unsaved:
                self.save()
            if (now - since).total_seconds() > CONFIRM_S:
                raise BackendError('Appliance did not switch off', reason='settings_unconfirmed')
            return
        recent = [item for item in row['recent'] if instant(item['end']) > now - timedelta(hours=RECENT_H)]
        if not run['aborted'] and phase(row) != STARTING:
            recent.append({'start': run['started'], 'end': now.isoformat()})
        self.change(lambda: row.update(run=None, after=run['after'], missed=None, recent=recent))
        self._forget(identity)
        _LOGGER.info('Appliance run finished: appliance=%s', identity)

    # EOS ---------------------------------------------------------------------------------------
    def devices(self):
        """EOS appliance per open run. The load profile keeps quarter-hour run times exact."""
        result = {}
        for row in self.rows or []:
            config, run = row['config'], row['run']
            if run is not None:
                steps = config['duration_min'] // STEP_MIN
                result[run['id']] = {
                    'device_id': run['id'], 'schedule_mode': 'ONCE', 'num_cycles': 1,
                    'load_profile_power_w': [round(config['energy_wh'] * 60 / config['duration_min'], 3)] * steps,
                    'load_profile_interval_seconds': STEP_MIN * 60,
                    'earliest_start_datetime': run['earliest'], 'deadline_datetime': run['deadline'],
                    'deadline_policy': 'STRICT'}
        return result

    def started(self):
        """Start per EOS device that is confirmed to run, to be reported as measurement."""
        return {row['run']['id']: instant(row['run']['started']) for row in self.rows or []
                if phase(row) == RUNNING or phase(row) == STOPPING and not row['run']['aborted']}

    def publish(self, identities, now):
        """Remember ids before they are written, so nothing stays behind in EOS; see PUBLISHED_DAYS."""
        oldest = f'{now - timedelta(days=PUBLISHED_DAYS):%Y%m%d%H%M%S}'
        wanted = sorted(name for name in {*self.published, *identities} if name.rsplit('_', 1)[-1] >= oldest)
        if wanted != self.published:
            self.change(lambda: setattr(self, 'published', wanted))

    # View --------------------------------------------------------------------------------------
    def view(self, plan, now):
        return [self._view(row, plan, now) for row in self.rows or []]

    def _view(self, row, plan, now):
        config, run = row['config'], row['run']
        length = timedelta(minutes=config['duration_min'])
        planned = planned_run(plan, run['id'], now) if run else None
        start = end = None
        if phase(row) in ACTIVE:
            start = instant(run['started'])
            end = max(now, start + length)
            state = phase(row)
        elif phase(row) == FAILED:
            state = 'failed'
        elif planned:
            start, end = planned
            state = 'due' if start <= now else 'planned'
        elif run:
            state = 'waiting'
        else:
            state = 'missed' if row['missed'] else 'off'
        history = [(instant(item['start']), instant(item['end'])) for item in row['recent']]
        bars = history
        if start and state != 'starting':
            # A planned time that has passed without a start is no history.
            bars = [*history, (start if phase(row) in ACTIVE else max(start, now), end)]
        return {**config, 'state': state, 'start': start and start.isoformat(), 'end': end and end.isoformat(),
                'earliest': run and run['earliest'], 'deadline': run and run['deadline'],
                'error': config['id'] in self.failures,
                'mode_timeline': run_timeline(bars, now, unplanned=run is not None and start is None)}


def planned_run(plan, resource, now):
    """Start and end of the run EOS plans; None without a valid plan for this run."""
    if current_instruction(plan, resource, now) is None:
        return None
    rows = plan_series(plan, resource)
    for index, row in enumerate(rows):
        stop = rows[index + 1].when if index + 1 < len(rows) else plan_end(plan)
        if row.mode == 'RUN' and stop is not None and stop > now:
            return row.when, stop
    return None


def plan_end(plan):
    return instant(plan.get('valid_until')) if isinstance(plan, dict) else None


def run_timeline(bars, now, *, unplanned):
    """RUN and OFF intervals of the last and the next 24 hours, split at now.

    For a run EOS has not planned yet the future is unknown, not "off".
    """
    first, last = now - timedelta(days=1), now + timedelta(days=1)
    edges = sorted({first, now, last, *(edge for bar in bars for edge in bar if first < edge < last)})

    def mode(start, stop):
        if any(bar[0] <= start and stop <= bar[1] for bar in bars):
            return 'RUN'
        return None if unplanned and start >= now else 'OFF'
    return [{'start': start.timestamp() * 1000, 'end': stop.timestamp() * 1000, 'mode': mode(start, stop),
             'kind': 'history' if stop <= now else 'plan'} for start, stop in zip(edges, edges[1:])]
