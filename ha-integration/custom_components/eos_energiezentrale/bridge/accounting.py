"""Energy accounting for the panel and the start page.

The local ledger is updated in the poll; EOS tariffs and battery values are refreshed on a
detached copy, and the network history (InfluxDB) is reconstructed outside the control
lock, so a slow backend never delays control.
"""
from copy import copy, deepcopy
from datetime import datetime, timedelta, timezone
from time import monotonic

from ..energy.accounting.estimates import MAX_GAP_SECONDS
from ..energy.accounting.history import merge_reconstruction, reconstruct
from ..energy.accounting.ledger import Accounting
from ..energy.accounting.report_values import report_values
from ..energy.control.controller import Controller
from ..energy.sdk.issues import TransientGrace
from ..energy.views.power_profile import battery_origin, day_bounds, power_profile
from ..energy.views.pv_report import pv_forecast

# Reconstructed history is reused for this long and for at most this many reports.
HISTORY_CACHE_S = 600
HISTORY_CACHE_SIZE = 32


class AccountingService:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.current = None
        self.cache = {}
        self.refresh_task = None
        # Changes with every settings change; results computed before are discarded.
        self.revision = 0
        # Today's reconstructed report, shown in the start page until the next full report.
        self.day_historical = None
        self.grace = TransientGrace()

    @property
    def app(self):
        return self.coordinator.app

    def open(self):
        """The ledger (executor only), created on first use."""
        if self.current is None:
            self.current = Accounting(self.app.config.directory, self.app.config.zone)
        if isinstance(self.app, Controller):
            self.current.capacity_override = self.app.battery_group_capacity()
        return self.current

    def savings_context(self, result):
        """Battery limits and the single vehicle's goal for the savings comparison."""
        options, daily = self.app.config.options, getattr(self.app.config, 'daily', {}) or {}
        limits = result.get('charge_limits') if isinstance(result.get('charge_limits'), dict) else {}
        live = result.get('live') if isinstance(result.get('live'), dict) else {}
        return {'battery': {'min_soc': daily.get('battery_min_soc'), 'max_soc': daily.get('battery_max_soc'),
                            'charge_w': options.get('battery_charge_w'), 'discharge_w': options.get('battery_discharge_w')},
                'vehicle': {'connected': live.get('car_connected'), 'soc': live.get('car_soc'),
                            'target_soc': result.get('charge_target_soc'), 'goal_active': result.get('charge_goal_active'),
                            'capacity_wh': limits.get('capacity_wh'),
                            'efficiency': limits.get('efficiency'), 'max_power_w': live.get('max_charge_power_w')}}

    def schedule_refresh(self):
        """Refresh EOS-derived accounting data without holding the device-control lock."""
        ledger = self.current
        if not isinstance(ledger, Accounting) or (self.refresh_task and not self.refresh_task.done()):
            return
        detached = copy(ledger)
        detached.settings = deepcopy(ledger.settings)
        settings = deepcopy(ledger.settings)
        self.refresh_task = self.coordinator.hass.async_create_background_task(
            self.refresh(ledger, detached, settings, self.revision), 'EOS accounting refresh')

    async def refresh(self, ledger, detached, settings, revision):
        coordinator = self.coordinator
        try:
            await coordinator.hass.async_add_executor_job(
                detached.refresh_eos, self.app.config.eos,
                self.app.config.options['battery_resource'], datetime.now(timezone.utc), not self.app.storage_absent())
        except Exception as error:
            coordinator.report_failure('accounting_refresh', error, 'accounting')
            return
        async with coordinator.work_lock:
            if (coordinator.closing or self.current is not ledger or ledger.settings != settings
                    or self.revision != revision):
                return
            for key in ('last_eos_attempt', 'eos_battery', 'eos_error', 'eos_failure_details',
                        'curves_reason', '_curve_state',
                        'last_pv_attempt', 'pv_tariff', 'pv_error', 'pv_failure_details'):
                setattr(ledger, key, getattr(detached, key, None))
            coordinator.report_success('accounting_refresh')
            now = datetime.now(timezone.utc)
            for key in ('eos_error', 'pv_error'):
                details = getattr(ledger, key.replace('_error', '_failure_details'))
                if not getattr(ledger, key):
                    self.grace.clear(key)
                    coordinator.report_success('accounting/' + key)
                elif self.grace.visible(key, details, now):
                    coordinator.report_notice('accounting/' + key, key, details)

    async def async_request(self, values):
        """A report (``period``, ``date``) or new accounting ``settings``."""
        coordinator = self.coordinator
        async with coordinator.work_lock:
            if coordinator.closing:
                raise ValueError('Integration is stopping')

            def read():
                ledger = self.open()
                if 'settings' in values:
                    if values.keys() != {'settings'}:
                        raise ValueError('Unexpected settings fields')
                    ledger.configure(values['settings'])
                    self.revision += 1
                    self.day_historical = None
                    return {'ok': True}
                report = ledger.report(values, datetime.now(timezone.utc))
                zone = self.app.config.options['timezone']
                if report.get('period') == 'day':
                    # The power profile of the day from the local minute history (about two days).
                    start, end = day_bounds(report['date'], zone)
                    margin = timedelta(seconds=MAX_GAP_SECONDS)
                    report['power_profile'] = power_profile(self.app.history.read_range(start - margin, end + margin),
                                                            report['date'], zone, origin=battery_origin(report))
                if report.get('period') in {'day', 'month', 'year'}:
                    # The PV report's forecast for the rest of the period, from the current EOS forecast.
                    report['pv_forecast'] = pv_forecast((coordinator.data or {}).get('forecast'), report,
                                                        datetime.now(timezone.utc), zone)
                return report
            result = await coordinator.hass.async_add_executor_job(read)
        if 'settings' in values:
            self.cache.clear()
            return result
        # Network history is read outside the control lock. A slow database must
        # never delay a scheduled charge or fresh local safety measurements.
        key = (result['period'], result['date'], result['started'], repr(result['settings']),
               repr(result['effective']), repr(result.get('pv_tariff')))
        cached = self.cache.get(key)
        if cached is not None and monotonic() - cached[0] < HISTORY_CACHE_S:
            return self._result(merge_reconstruction(result, deepcopy(cached[1])))
        vehicles = [(identity, app.config) for identity, app, _ in getattr(self.app, 'controllers', [])]
        try:
            historical = await coordinator.hass.async_add_executor_job(
                reconstruct, self.app.config, deepcopy(result), datetime.now(timezone.utc), vehicles)
        except (OSError, ValueError, KeyError, TypeError) as error:
            result['historical_error'] = True
            coordinator.report_failure('accounting_history', error, 'history_unavailable')
            return self._result(result)
        coordinator.report_success('accounting_history')
        if len(self.cache) >= HISTORY_CACHE_SIZE:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (monotonic(), historical)
        return self._result(merge_reconstruction(result, deepcopy(historical)))

    def _result(self, result):
        if (result['period'] == 'day' and result['date'] == datetime.now(self.app.config.zone).date().isoformat()
                and (self.current is None or result['settings'] == self.current.settings)):
            self.day_historical = deepcopy(result)
        options = self.app.config.options
        consumers = (['house'] + (['heat'] if options.get('heat_entity') else [])
                     + (['car'] if options.get('wallbox_type') != 'none' else []))
        return report_values(result, consumers)
