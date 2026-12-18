"""Serialize all controller work outside Home Assistant's event loop.

The coordinator owns the poll, settings changes and shutdown. EOS exchange, commissioning,
accounting, the start page and the history are services in ``bridge/`` that use its work
lock; the public ``async_*`` methods are the entry points of the panel and the entities.
"""
import asyncio
from datetime import datetime, timezone
from functools import partial
import logging
import sqlite3
from time import monotonic

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .bridge.accounting import AccountingService
from .bridge.appliance_entries import ApplianceEntries
from .bridge.appliances import ApplianceService
from .bridge.commissioning import Commissioning
from .bridge.eos_sync import EOSSync, desired_goal, sync_failure
from .bridge.forecast_overview import ForecastOverview
from .bridge.profiles import ProfileService
from .bridge.history import HistoryService
from .bridge.overview import OverviewService
from .bridge.weather_forecast import WeatherForecast
from .energy.accounting.report_values import current_day_values
from .energy.control.controller import Controller
from .energy.control.settings import changed_settings, settings_payload
from .energy.measurements.diagnostics import source_diagnostics
from .energy.sdk import DeviceNotReady
from .energy.sdk.failures import BackendError
from .energy.sdk.issues import IssueLog, failure_details
from .energy.sdk.states import ENTITY
from .energy.sdk.values import instant
from .energy.views.charge import charge_plan
from .energy.views.presentation import measured_pv_energy, mode_timeline, node_problems, plan_events
from .energy.views.pv import pv_effects, pv_hours, pv_now, weather_days
from .energy.views.status import view_state

_LOGGER = logging.getLogger(__name__)
# Charging switches whose state is logged on every change; other settings only by name,
# since targets and departure times are personal planning data.
LOGGED_SWITCHES = ('fast', 'pv', 'phase_auto', 'battery_pv_support', 'battery_pv_start')
CHANGE_SOURCES = ('panel', 'entity:user', 'entity:automation', 'entity:system')


class EnergyCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, app):
        super().__init__(hass, _LOGGER, name="EOS Energiezentrale", config_entry=entry)
        self.entry, self.app = entry, app
        self.work_lock = asyncio.Lock()
        self.closing = False
        self.issue_log = IssueLog(_LOGGER)
        self.control_status = None
        self.eos_run_status = None
        self.weather_forecast = WeatherForecast(hass)
        self.forecast_overview = ForecastOverview(self)
        self.profiles = ProfileService(self)
        self.eos_sync = EOSSync(self)
        self.commissioning = Commissioning(self)
        self.accounting = AccountingService(self)
        self.overview = OverviewService(self)
        self.history = HistoryService(self)
        self.appliances = ApplianceService(self)
        self.appliance_entries = ApplianceEntries(self)
        self.eos_sync.take_over()

    def _tick(self):
        with self.app.lock:
            clock = monotonic()
            controller = isinstance(self.app, Controller)
            if controller and not self.closing:
                self.app.resume_after_connection(clock)
            paused = False
            try:
                self.app.tick(datetime.now(timezone.utc), clock)
                self.app.errors.pop("device_pending", None)
                if self.app.armed:
                    self.app.errors.pop("runtime", None)
                if controller and self.app.connection_restored():
                    self.app.errors.pop("control_resume", None)
            except DeviceNotReady as error:
                self.app.errors["device_pending"] = error.entity
            except Exception as error:
                if controller and not self.closing and self.app.retry_command(error, clock):
                    # A storage command that briefly lacked its confirmation is sent again
                    # in the next cycle; control stays on.
                    _LOGGER.debug("Storage command retried: %s", type(error).__name__)
                else:
                    self.app.errors.pop("device_pending", None)
                    # An unreachable device pauses control; it resumes on its own (Issue #33).
                    paused = controller and not self.closing and self.app.pause_for_connection(error, clock)
                    self.app.errors.pop("runtime" if paused else "control_resume", None)
                    sync_failure(self.app, "control_resume" if paused else "runtime", error)
                    entity = getattr(error, "entity", None)
                    self.app.last_failure = {
                        "type": type(error).__name__,
                        "step": getattr(self.app, "control_step", "unknown"),
                        "at": datetime.now(timezone.utc).isoformat(),
                        "entity": entity if isinstance(entity, str) and ENTITY.fullmatch(entity) else None}
                    self.app.armed = False
                    self.app.restore_pending = False
                    if not self.closing and not paused:
                        try:
                            self.app.remember_control(False)
                        except Exception:
                            pass  # Persistence failure is exposed by the controller.
                    if self.app.owned:
                        try:
                            self.app.release(self.app.ha.states(), datetime.now(timezone.utc))
                        except Exception:
                            self.app.errors["release"] = "Device release unconfirmed"
            now = datetime.now(timezone.utc)
            result = self.app.snapshot(now)
            try:
                ledger = self.accounting.open()
                ledger.observe(result["live"], result.get("vehicles", []), self.accounting.savings_context(result))
                consumers = ['house'] + (['heat'] if result.get('features', {}).get('heat') else []) + (['car'] if result.get('features', {}).get('car') else [])
                result["accounting"] = current_day_values(ledger.report({"period":"day"}, now), self.accounting.day_historical, consumers)
                local = self.history.read_for_view(now)
                result['pv_today_kwh'] = measured_pv_energy(local, self.history.influx_rows, now, result['zone'])
                result['pv_price_ct'] = ledger.pv_price(now.isoformat())
                self.app.errors.pop("accounting", None)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
                # Reporting failures must never stop an otherwise safe charge.
                self.app.errors["accounting"] = type(error).__name__
                result['accounting'] = None
                result['pv_today_kwh'] = None
                result['pv_price_ct'] = None
                if isinstance(self.app, Controller):
                    self.app.record_failure("accounting", error)
            # Appliances come after storage and vehicles and only reserve import for a start.
            result['appliances'] = self.appliances.tick(now)
            result['appliances_status'] = self.appliances.status()
            # Read the start page layout here, in the executor; the presentation only uses it.
            self.overview.load()
            result["errors"] = self.app.visible_errors(now) if isinstance(self.app, Controller) else dict(self.app.errors)
            if isinstance(self.app, Controller):
                result['error_details'] = dict(self.app.error_details)
            return self._present(result)

    def _present(self, data):
        now = datetime.now(timezone.utc)
        retained = {key:self.data[key] for key in ('accounting', 'pv_today_kwh', 'pv_price_ct') if self.data and key in self.data}
        result = view_state({**retained, **data}, now)
        measured = result.get('pv_today_kwh')
        result['pv_forecast_totals'] = [{**row, 'total_kwh':row['kwh'] + measured if index == 0
            and row.get('kwh') is not None and measured is not None else row.get('kwh'),
            'includes_measured':index == 0 and row.get('kwh') is not None and measured is not None}
            for index, row in enumerate(result.get('pv_daily_forecast', []))]
        # The panel draws "now" at the snapshot time; split history and plan at the same instant.
        stamp = instant((result.get('live') or {}).get('time'))
        split = stamp if stamp is not None and stamp <= now else now
        result['mode_timeline'] = mode_timeline(result, self.history.for_view['local'], split)
        for vehicle in result.get('vehicles', []):
            vehicle['mode_timeline'] = mode_timeline(vehicle, self.history.for_view['vehicles'].get(vehicle['id'], []), split)
        result['source_diagnostics'] = source_diagnostics(result, now)
        # A persistently deviating measured site total hints at a missing source or a wrong meter.
        since = instant(result['source_diagnostics'].get('deviation_since'))
        self.issue_log.update('consumption', [{'id': 'consumption/house_total', 'code': 'house_total_deviation',
            'severity': 'info'}] if since and (now - since).total_seconds() >= 900 else [])
        self.issue_log.update('state', result['notices'])
        since = self.issue_log.active_since('state')
        result['notices'] = [{**notice, 'since':since.get(notice['id'])} for notice in result['notices']]
        result['resolved_notices'] = self.issue_log.recently_resolved('state', now)
        result['node_problems'] = node_problems(result['notices'], result.get('vehicles') or ())
        result['plan_events'] = plan_events(result, now)
        if result.get('features', {}).get('car'):
            result['charge_plan'] = charge_plan(result, now, result.get('pv_price_ct'))
        for vehicle in result.get('vehicles', []):
            vehicle['charge_plan'] = charge_plan({'armed':result.get('armed'), **vehicle}, now, result.get('pv_price_ct'))
        result['pv_now'] = pv_now(result, now)
        result['pv_effects'] = pv_effects(result, now)
        result['overview'] = self.overview.view(result, {'day': result.get('accounting')})
        result['tile_entities'] = self.overview.tile_entity_values(result)
        self.issue_log.update('indicators', [{'id':'battery_minimum', 'code':'battery_minimum', 'severity':'info'}]
                              if result['battery_low'] else [])
        if result['control_status'] != self.control_status:
            _LOGGER.info('EOS control status: %s', result['control_status'])
            self.control_status = result['control_status']
        run_status = result.get('eos_run', {}).get('state', 'unknown')
        if run_status != self.eos_run_status:
            _LOGGER.info('EOS calculation status: %s', run_status)
            self.eos_run_status = run_status
        return result

    def async_set_updated_data(self, data):
        super().async_set_updated_data(self._present(data))

    async def publish_snapshot(self):
        snapshot = await self.hass.async_add_executor_job(self.app.snapshot, datetime.now(timezone.utc))
        self.async_set_updated_data({**(self.data or {}), **snapshot})

    def report_failure(self, area, error, code):
        self.report_notice(area, code, failure_details(error))

    def report_notice(self, area, code, details=None):
        self.issue_log.update(area, [{'id':area, 'code':code, 'scope':area,
            'severity':'warning', 'details':details or {}}])

    def report_success(self, area):
        self.issue_log.update(area, [])

    async def _async_update_data(self):
        async with self.work_lock:
            if self.closing:
                return self.data
            self.eos_sync.schedule_polling()
            try:
                result = await self.hass.async_add_executor_job(self._tick)
            except (OSError, ValueError) as error:
                raise UpdateFailed("Local controller unavailable") from error
            self.accounting.schedule_refresh()
            self.overview.schedule_tile_refresh()
            self.eos_sync.schedule()
            self.appliances.schedule()
            return result

    def vehicle_controllers(self):
        if not isinstance(self.app, Controller):
            return ()
        return tuple(child for _, child, _ in self.app.controllers) if hasattr(self.app, "controllers") else (self.app,)

    def vehicle_settings(self):
        """Current daily settings per vehicle scope, for change logging."""
        return {f'vehicle/{index}': dict(vehicle.config.daily)
                for index, vehicle in enumerate(self.vehicle_controllers(), 1)}

    @staticmethod
    def log_settings_changes(before, after, source):
        """Log changed switches with their state and other changed settings by name only."""
        for scope, previous in before.items():
            current = after.get(scope, {})
            changed = sorted(key for key in previous.keys() | current.keys() if previous.get(key) != current.get(key))
            for key in changed:
                if key in LOGGED_SWITCHES:
                    _LOGGER.info('Charging mode changed: mode=%s state=%s scope=%s source=%s',
                                 key, 'on' if current.get(key) else 'off', scope, source)
            others = [key for key in changed if key not in LOGGED_SWITCHES]
            if others:
                _LOGGER.info('Charging settings changed: keys=%s scope=%s source=%s', ','.join(others), scope, source)

    async def async_change(self, *, enabled=None, settings=None, control=None, source='panel'):
        if source not in CHANGE_SOURCES:
            raise ValueError('Unknown change source')
        area = 'api/control' if enabled is not None or control is not None else 'api/settings'
        async with self.work_lock:
            if self.closing:
                raise ValueError("Integration is stopping")
            def snapshot():
                now = datetime.now(timezone.utc)
                with self.app.lock:
                    return {**self.app.snapshot(now), **self.appliances.snapshot(now)}

            def change(settings=settings):
                with self.app.lock:
                    now = datetime.now(timezone.utc)
                    before = self.vehicle_settings()
                    if settings is not None:
                        settings = settings_payload(settings, self.app.config.zone)
                    previous_goals = [(vehicle, desired_goal(vehicle, now))
                                      for vehicle in self.vehicle_controllers()]
                    previous_limits = ((self.app.battery_sync_managed(), self.app.battery_limits_request())
                                       if isinstance(self.app, Controller) else None)
                    manage_limits = bool(settings) and (
                        self.app.hands_over_battery_limits(settings.keys(), panel=source == 'panel')
                        if isinstance(self.app, Controller) else bool(settings.keys() & {"battery_min_soc", "battery_max_soc"}))
                    if enabled is not None:
                        try:
                            if not enabled:
                                self.appliances.stop_automatic()
                        finally:
                            # Neither an unconfirmed release nor unstored appliances keep the other part on.
                            self.app.set_armed(enabled)
                    if control is not None:
                        self.app.set_control(**control)
                    if settings is not None and "assigned_vehicle" in settings:
                        # Which vehicle is at a wallbox; changes no charging setting.
                        if settings.keys() - {"assigned_vehicle", "vehicle_id"}:
                            raise BackendError("Assign the vehicle separately", reason='unknown_fields')
                        self.app.assign_vehicle(settings.get("vehicle_id"), settings["assigned_vehicle"], now)
                        settings=None
                    if settings is not None and "vehicle_id" in settings:
                        identity=settings["vehicle_id"]
                        if not hasattr(self.app,"change_vehicle_settings"):
                            raise ValueError("No vehicle fleet configured")
                        self.app.change_vehicle_settings(identity,{key:value for key,value in settings.items() if key!="vehicle_id"})
                        settings=None
                    if settings is not None:
                        values = changed_settings(self.app.config.daily, settings,
                                                  self.app.config.options["regulation_interval_s"])
                        self.app.config.update(values, manage_battery_limits=manage_limits)
                        if hasattr(self.app,"persist_primary_settings"):
                            self.app.persist_primary_settings()
                    # The panel submits battery bounds with every vehicle edit.
                    # Preserve an existing confirmation (and any in-flight sync)
                    # when only the departure or target changed. The first explicit
                    # save still opts into managed limits, even for default bounds.
                    if manage_limits and (previous_limits is None or previous_limits !=
                            (self.app.battery_sync_managed(), self.app.battery_limits_request())):
                        self.eos_sync.battery_limits_changed()
                        self.app.battery_limits_confirmed = None
                        self.app.battery_limits_confirmed_at = None
                        self.app.sync_battery_limits(now, monotonic(), force=True)
                    if hasattr(self.app, 'share_general_settings'):
                        self.app.share_general_settings()
                    for vehicle, previous in previous_goals:
                        if previous != desired_goal(vehicle, now):
                            vehicle.goal_sync_revision += 1
                            vehicle.goal_at = None
                    self.log_settings_changes(before, self.vehicle_settings(), source)
                    return snapshot()
            try:
                result = await self.hass.async_add_executor_job(change)
            except Exception as error:
                self.report_failure(area, error, 'invalid_settings' if isinstance(error, ValueError) else 'change_unconfirmed')
                # A failed release already disarms the core; expose its pending
                # state immediately instead of showing an obsolete enabled switch.
                result = await self.hass.async_add_executor_job(snapshot)
                self.async_set_updated_data(result)
                raise
            if enabled is not None:
                _LOGGER.info('Control changed: area=all state=%s source=%s', 'on' if enabled else 'off', source)
            for name, value in (control or {}).items():
                _LOGGER.info('Control changed: area=%s state=%s source=%s', name, 'on' if value else 'off', source)
            self.eos_sync.schedule_battery()
            self.eos_sync.schedule_goals()
            self.report_success(area)
            self.async_set_updated_data(result)

    # Entry points of the panel and the entities ------------------------------------------
    async def async_eos_setup(self, values):
        return await self.commissioning.async_run(values)

    async def async_accounting(self, values):
        return await self.accounting.async_request(values)

    async def async_overview(self, values):
        return await self.overview.async_request(values)

    async def async_appliances(self, values):
        return await self.appliances.async_request(values)

    async def async_appliance_change(self, identity, values, source):
        """A setting of one appliance changed through its entity; logged by name, never by value."""
        if source not in CHANGE_SOURCES:
            raise ValueError('Unknown change source')
        try:
            await self.appliances.async_entity_change(identity, values)
        except Exception as error:
            self.report_failure('api/appliances', error,
                                'invalid_settings' if isinstance(error, ValueError) else 'change_unconfirmed')
            raise
        self.report_success('api/appliances')
        _LOGGER.info('Appliance settings changed: appliance=%s keys=%s source=%s',
                     identity, ','.join(sorted(values)), source)

    async def async_forecast_overview(self, values):
        return await self.forecast_overview.async_request(values)

    async def async_profiles(self, values):
        return await self.profiles.async_request(values)

    async def async_history(self):
        return await self.history.async_request()

    def register_tile_entity(self, item):
        self.overview.register_tile(item)

    def unregister_tile_entity(self, item):
        self.overview.unregister_tile(item)

    def tile_value(self, key):
        return self.overview.tile_value(key)

    async def async_weather_forecast(self, values):
        if values or self.closing:
            raise ValueError('Invalid weather forecast request')
        result = await self.weather_forecast.async_read(self.app.config.options)
        data, now = self.data or {}, datetime.now(timezone.utc)
        zone = data.get('zone') or self.app.config.options['timezone']
        # Pure in-memory presentation of already loaded data; no I/O in the event loop.
        result['hours'] = pv_hours(data.get('forecast'), result['rows'], now, zone, (data.get('live') or {}).get('weather'))
        result['days'] = weather_days(result['rows'], data.get('pv_forecast_totals'), data.get('pv_today_kwh'), now, zone)
        if result['status'] != 'available':
            self.report_notice('weather_forecast', result['status'], result.get('error_details'))
        else:
            self.report_success('weather_forecast')
        return result

    async def async_stop(self):
        # Mark shutdown before waiting for an in-flight tick, so a service
        # disappearing during HA shutdown does not clear the saved user intent.
        self.closing = True
        self.overview.cancel()
        self.eos_sync.cancel()
        self.appliances.cancel()
        if self.accounting.refresh_task and not self.accounting.refresh_task.done():
            self.accounting.refresh_task.cancel()
        async with self.work_lock:
            await self.hass.async_add_executor_job(partial(self.app.set_armed, False, persist=False))
            # Listeners owned by plugins close only after the confirmed device release.
            close = getattr(self.app, 'close_resources', None)
            if close is not None:
                await self.hass.async_add_executor_job(close)
