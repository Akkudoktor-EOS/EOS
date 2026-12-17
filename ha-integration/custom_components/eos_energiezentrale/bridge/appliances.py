"""Household appliances in Home Assistant: panel requests, switching and the exchange with EOS."""
import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import logging
from time import monotonic

from homeassistant.helpers import entity_registry as er

from ..energy.control.appliances import BUTTONS, SWITCHES, Appliances, domain
from ..energy.control.controller import Controller
from ..energy.sdk.failures import BackendError
from ..energy.sdk.power_supply import PowerSupplyReading, configured_supply, requires_pause

_LOGGER = logging.getLogger(__name__)
# EOS gets the runs at once after a change; otherwise they are checked at this interval.
CHECK_S = 300
RETRY_S = 30
# The start of a run in progress is repeated, in case EOS lost its measurements.
START_REPEAT_S = 900
# Longest wait for Home Assistant to carry out a command; the control cycle never waits for it.
COMMAND_TIMEOUT_S = 15
# An older grid reading is no basis for an automatic start.
GRID_MAX_AGE_S = 45
OPERATIONS = ('save', 'remove', 'schedule', 'cancel', 'start', 'finish')
# Settings the Home Assistant entities of an appliance change.
ENTITY_FIELDS = frozenset({'auto', 'energy_wh', 'duration_min'})


class ApplianceService:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.appliances = None
        self.readable = True
        self.task = None
        self.confirmed = None
        self.checked_at = float('-inf')
        self.reported = {}
        self.eos_failure = None
        self.command_tasks = {}
        self.own = frozenset()

    @property
    def app(self):
        return self.coordinator.app

    def load(self):
        """Stored appliances (executor only); a damaged file is reported and left as it is."""
        if self.appliances is None and self.readable:
            appliances = Appliances(self.app.config.directory, self.app.config.zone)
            try:
                appliances.load()
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                self.readable = False
                self.coordinator.report_failure('appliances', error, 'appliances_unreadable')
            else:
                self.appliances = appliances
        return self.appliances

    def plan(self):
        """The last accepted EOS plan; its age is checked for every instruction."""
        plan = getattr(self.app, 'plan', None)
        return plan if isinstance(plan, dict) else None

    def status(self):
        """Fixed reason why runs cannot be planned, or None."""
        return 'unreadable' if not self.readable else self.eos_failure

    def tick(self, now):
        """One control cycle (executor, controller lock held); returns the view for the snapshot."""
        appliances = self.load()
        if appliances is None:
            return []
        plan = self.plan()
        if not self.coordinator.closing:
            appliances.reserved = self.reserved() | self.own
            appliances.paused = self.backup_operation(now)
            appliances.free_w = self.free_import(now)
            appliances.limit_w = self.app.config.options.get('grid_limit_w')
            appliances.tick(self.app.ha, plan, now)
            self.app.appliance_reserve_w = appliances.reserve_w(now)
            self.coordinator.issue_log.update('appliances_command', [
                {'id': f'appliance/{identity}', 'code': 'appliance_command', 'scope': f'appliance/{identity}',
                 'severity': 'warning', 'details': details} for identity, details in appliances.failures.items()])
            self.coordinator.issue_log.update('appliances_storage', [
                {'id': 'appliances/storage', 'code': 'appliances_unsaved', 'scope': 'appliances', 'severity': 'warning'}]
                if appliances.unsaved else [])
        return appliances.view(plan, now)

    def snapshot(self, now):
        """Appliances for a snapshot outside the regular cycle (executor, controller lock held)."""
        appliances = self.load()
        return {'appliances': [] if appliances is None else appliances.view(self.plan(), now),
                'appliances_status': self.status()}

    def backup_operation(self, now):
        """Without confirmed grid operation nothing starts on its own.

        Storage and wallbox stay paused until they are ready again (``backup_paused``); appliances only
        need the grid.
        """
        supply = getattr(self.app, 'power_supply', None)
        options = self.app.config.options
        entity = options.get('backup_mode_entity')
        states = {entity: self.app.ha.state(entity)} if entity else {}
        if entity:
            # Read again: the controller's reading may be older than a change to backup power.
            supply = configured_supply(options, states, now)
        if not isinstance(supply, PowerSupplyReading):
            return False
        return requires_pause(supply, now, options, states)

    def free_import(self, now):
        """Grid import still free for automatic starts in W; None without a grid meter.

        Missing or old readings leave nothing free, commands not measured yet count in full.
        """
        app = self.app
        if not isinstance(app, Controller) or app.source_configuration['sources'].get('grid', {}).get('source') is None:
            return None
        grid, measured = app.live.get('grid'), app.grid_sample()
        if grid is None or measured is None or not 0 <= (now - measured).total_seconds() < GRID_MAX_AGE_S:
            return 0
        pending = app.discharge_withdrawn(app.live.get('battery_discharge')) + app.storage_increase(
            app.live.get('battery_charge'), now, grid) + sum(
            vehicle.vehicle_increase(vehicle.wallbox_reading, now) for vehicle in self.coordinator.vehicle_controllers()
            if vehicle.wallbox_reading is not None)
        return app.config.options['grid_limit_w'] - grid - pending

    def stop_automatic(self):
        appliances = self.load()
        if appliances is not None:
            appliances.stop_automatic()

    # Panel requests ----------------------------------------------------------------------------
    def choices(self):
        """Entities that can be assigned; reads HA's state machine in the event loop."""
        result = {'control': [], 'power': []}
        taken = self.reserved() | self.own_entities()
        for state in self.coordinator.hass.states.async_all():
            if state.entity_id in taken:
                continue
            kind = ('control' if state.domain in SWITCHES | BUTTONS else 'power' if state.domain == 'sensor'
                    and state.attributes.get('unit_of_measurement') in ('W', 'kW') else None)
            if kind:
                result[kind].append({'entity': state.entity_id, 'name': state.name})
        return {kind: sorted(rows, key=lambda row: (row['name'].casefold(), row['entity'])) for kind, rows in result.items()}

    def reserved(self):
        """Every entity controlled elsewhere in the integration, e.g. the switch of any wallbox."""
        found = set()

        def collect(value):
            if isinstance(value, dict):
                for item in value.values():
                    collect(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    collect(item)
            elif isinstance(value, str):
                if value[:1] in ('[', '{'):
                    # Devices and vehicles are stored as JSON text inside the options.
                    try:
                        collect(json.loads(value))
                    except ValueError:
                        return
                elif value.split('.', 1)[0] in SWITCHES | BUTTONS:
                    found.add(value)
        collect(self.app.config.options)
        # Every vehicle has its own options; drivers add entity ids the user never had to enter.
        for config in (self.app.config, *(app.config for app in self.coordinator.vehicle_controllers())):
            collect(config.options)
            for driver in (config.battery, config.wallbox):
                ids = getattr(driver, 'ids', None)
                collect(dict(ids) if isinstance(ids, Mapping) else None)
        return frozenset(found)

    def own_entities(self):
        """Switches of this integration (event loop): one of them as appliance would control itself."""
        registry = er.async_get(self.coordinator.hass)
        if hasattr(registry, 'entities'):
            self.own = frozenset(entry.entity_id for entry in
                                 er.async_entries_for_config_entry(registry, self.coordinator.entry.entry_id))
        return self.own

    async def async_request(self, values):
        """List the appliances, or apply exactly one operation first."""
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        if len(values) > 1 or values.keys() - set(OPERATIONS):
            raise BackendError('Unknown appliance request', reason='unknown_fields')
        choices = self.choices()
        async with coordinator.work_lock:
            def run():
                with self.app.lock:
                    appliances = self.load()
                    if appliances is None:
                        raise BackendError('Stored appliances are unreadable', reason='appliances_unreadable')
                    now = datetime.now(timezone.utc)
                    appliances.reserved = self.reserved() | self.own
                    for operation, value in values.items():
                        self.apply(appliances, operation, value, now)
                    return appliances.view(self.plan(), now)
            rows = await coordinator.hass.async_add_executor_job(run)
            if values:
                self.publish(rows)
        return {'appliances': rows, 'choices': choices}

    async def async_entity_change(self, identity, values):
        """Change single settings of one appliance from its Home Assistant entities.

        The stored appliance stays the only copy: "auto" alone keeps the run and its plan, any other
        value is an edit like one in the panel, so EOS plans the run anew.
        """
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        if not values or values.keys() - ENTITY_FIELDS:
            raise BackendError('Unknown appliance setting', reason='unknown_fields')
        self.own_entities()
        async with coordinator.work_lock:
            def run():
                with self.app.lock:
                    appliances = self.load()
                    if appliances is None:
                        raise BackendError('Stored appliances are unreadable', reason='appliances_unreadable')
                    now = datetime.now(timezone.utc)
                    appliances.reserved = self.reserved() | self.own
                    if values.keys() == {'auto'}:
                        appliances.allow_automatic(identity, values['auto'])
                    else:
                        appliances.configure({**appliances.row(identity)['config'], **values}, now)
                    return appliances.view(self.plan(), now)
            self.publish(await coordinator.hass.async_add_executor_job(run))

    def apply(self, appliances, operation, value, now):
        if operation == 'save':
            appliances.configure(value, now)
        elif not isinstance(value, str):
            raise BackendError('Invalid appliance id', reason='invalid_type')
        elif operation == 'remove':
            appliances.remove(value)
        elif operation == 'schedule':
            appliances.schedule(value, now)
        elif operation == 'cancel':
            appliances.cancel(value, now)
        elif operation == 'start':
            appliances.start(value, self.app.ha, now)
        else:
            appliances.finish(value, self.app.ha, now)

    # EOS ---------------------------------------------------------------------------------------
    def publish(self, rows):
        """Show a change at once, before the next poll, and send what follows from it."""
        if self.coordinator.data:
            self.coordinator.data = {**self.coordinator.data, 'appliances': rows}
            # Entities of the appliances, and of a new or removed one, follow at once.
            self.coordinator.async_update_listeners()
        self.schedule()

    def schedule(self):
        """Send queued commands and changed runs in the background (event loop, work lock held).

        Commands wait outside the lock: a device that hangs must not hold up storage and wallbox.
        Their results are adopted under it, and the state machine awaits every result.
        """
        appliances = self.appliances
        if appliances is None or self.coordinator.closing:
            return
        self.own_entities()
        for command in appliances.take_commands():
            # A newer command replaces one Home Assistant has not finished yet.
            previous = self.command_tasks.get(command.identity)
            if previous and not previous.done():
                previous.cancel()
            self.command_tasks[command.identity] = self.coordinator.hass.async_create_background_task(
                self._command(appliances, command), 'EOS appliance command')
        self._schedule_sync(appliances)

    async def _command(self, appliances, command):
        coordinator, error = self.coordinator, None
        kind = domain(command.entity)
        service = 'press' if kind in BUTTONS else 'turn_on' if command.on else 'turn_off'
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT_S):
                await coordinator.hass.services.async_call(kind, service, {'entity_id': command.entity}, blocking=True)
        except Exception as caught:
            error = caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return

            def adopt():
                with self.app.lock:
                    appliances.command_done(command, error)
                    return self.tick(datetime.now(timezone.utc))
            self.publish(await coordinator.hass.async_add_executor_job(adopt))

    def _schedule_sync(self, appliances):
        """Send changed runs and starts to EOS in the background; without appliances EOS is not asked."""
        if self.task and not self.task.done():
            return
        desired, started = appliances.devices(), appliances.started()
        if not desired and not appliances.published:
            return
        clock = monotonic()
        self.reported = {name: at for name, at in self.reported.items() if name in started}
        due = {name: at for name, at in started.items() if clock - self.reported.get(name, float('-inf')) >= START_REPEAT_S}
        changed = desired != self.confirmed or bool(due)
        if clock - self.checked_at < (RETRY_S if changed and self.confirmed is None else 0 if changed else CHECK_S):
            return
        self.checked_at = clock
        self.task = self.coordinator.hass.async_create_background_task(
            self._sync(appliances, desired, due), 'EOS appliance sync')

    async def _sync(self, appliances, desired, due):
        coordinator, error = self.coordinator, None

        def remember(identities):
            with self.app.lock:
                appliances.publish(identities, datetime.now(timezone.utc))

        def send():
            eos, now = self.app.config.eos, datetime.now(timezone.utc)
            eos.set_home_appliances(owned, desired)
            for name, start in due.items():
                eos.put_measurement(name + '.run_started_at', start.timestamp(), now)
        try:
            async with coordinator.work_lock:
                if coordinator.closing:
                    return
                # Known before they are written: after a crash the next start still removes them.
                await coordinator.hass.async_add_executor_job(remember, desired)
                owned = set(appliances.published) | desired.keys()
            await coordinator.hass.async_add_executor_job(send)
        except Exception as caught:
            error = caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return
            if error is not None:
                self.confirmed = None
                unsupported = isinstance(error, BackendError) and error.reason == 'appliances_unsupported'
                self.eos_failure = 'unsupported' if unsupported else 'unconfirmed'
                coordinator.report_failure('appliances_eos', error, 'appliances_unconfirmed')
                return
            if self.confirmed != desired:
                _LOGGER.info('Appliance runs sent to EOS: count=%d', len(desired))
            self.reported.update(dict.fromkeys(due, monotonic()))
            self.confirmed, self.eos_failure = desired, None
            coordinator.report_success('appliances_eos')

    def cancel(self):
        for task in (self.task, *self.command_tasks.values()):
            if task and not task.done():
                task.cancel()
