"""EOS exchange outside the control lock: plan, forecast and price polling, and confirmed
synchronisation of battery limits, vehicle charging limits and vehicle goals.

Every request runs in the executor as a background task. Its result is applied under the
coordinator's work lock and only if the request still matches the current state; otherwise
a new request is scheduled.
"""
from datetime import datetime, timezone
from functools import partial
import logging
from time import monotonic

from ..energy.control.charge_plans import next_departure
from ..energy.control.controller import Controller
from ..energy.sdk.issues import failure_details

_LOGGER = logging.getLogger(__name__)
# Polling interval per EOS resource in seconds.
POLL_INTERVALS_S = (('plan', 15), ('solution', 60), ('prices', 60))


def desired_goal(app, now):
    """Target SoC and departure EOS should plan for, or None to clear the goal."""
    if app.vehicle_connected is False or getattr(app, 'soc_mode', None) == 'none':
        return None
    if app.vehicle_profile is not None and not app.vehicle_profile[-1]:
        return None
    departure = next_departure(app.config.daily, now, app.config.zone)
    return (app.goal_target(now), departure) if departure else None


def goal_reason(app, desired, retry):
    """Fixed reason why the vehicle goal is sent to EOS (no target or time values)."""
    if retry:
        return 'retry'
    if app.goal_at is None:
        return 'unconfirmed'
    if desired is None:
        if app.vehicle_connected is False:
            return 'cleared:vehicle_disconnected'
        if getattr(app, 'soc_mode', None) == 'none':
            return 'cleared:soc_unavailable'
        if app.vehicle_profile is not None and not app.vehicle_profile[-1]:
            return 'cleared:profile_inactive'
        return 'cleared:no_departure'
    if app.goal is None:
        return 'set'
    changed = [name for name, old, new in (('target', app.goal[0], desired[0]), ('departure', app.goal[1], desired[1]))
               if old != new]
    return 'changed:' + ','.join(changed) if changed else 'unchanged'


def profile_changes(confirmed, desired):
    """Names of the vehicle charging limits that differ from the confirmed ones."""
    if confirmed is None:
        return ['unconfirmed']
    return [name for name, old, new in zip(('maximum', 'minimum', 'rates', 'active'), confirmed, desired) if old != new]


def sync_failure(app, area, error):
    app.errors[area] = type(error).__name__
    if isinstance(app, Controller):
        app.error_details[area] = failure_details(error)


class EOSSync:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.poll_tasks = {}
        self.reset_polling()
        self.battery_task = None
        self.battery_revision = 0
        self.battery_last = float('-inf')
        self.battery_last_revision = -1
        self.goal_tasks = {}
        self.goal_last = {}
        self.vehicle_tasks = {}
        self.vehicle_last = {}

    @property
    def app(self):
        return self.coordinator.app

    def take_over(self):
        """The coordinator, not the controller's own tick, talks to EOS."""
        app = self.app
        if isinstance(app, Controller):
            app.external_eos_polling = True
            app.external_battery_sync = True
            app.external_goal_sync = True
            app.external_vehicle_sync = True
            for _, child, _ in getattr(app, 'controllers', ()):
                child.external_battery_sync = True
                child.external_goal_sync = True
                child.external_vehicle_sync = True

    def reset_polling(self):
        """Poll every EOS resource at the next opportunity."""
        self.poll_started = {kind: float('-inf') for kind, _ in POLL_INTERVALS_S}

    def battery_limits_changed(self):
        """New battery limits supersede a confirmation and any request still in flight."""
        self.battery_revision += 1

    def schedule(self):
        self.schedule_battery()
        self.schedule_goals()
        self.schedule_vehicles()

    def cancel(self):
        tasks = [self.battery_task, *self.goal_tasks.values(), *self.vehicle_tasks.values(), *self.poll_tasks.values()]
        for task in tasks:
            if task and not task.done():
                task.cancel()

    # Vehicle charging limits -----------------------------------------------------------------
    def schedule_vehicles(self):
        if self.coordinator.closing:
            return
        for app in self.coordinator.vehicle_controllers():
            desired = app.vehicle_profile
            if desired is None or app.config.options.get('wallbox_type') == 'none':
                continue
            resource = app.config.options['vehicle_resource']
            task = self.vehicle_tasks.get(resource)
            if task and not task.done():
                continue
            previous = self.vehicle_last.get(resource)
            interval = 60 if desired == app.vehicle_profile_confirmed else 30
            if previous and previous[0] == desired and monotonic() - previous[1] < interval:
                continue
            self.vehicle_last[resource] = (desired, monotonic())
            changes = profile_changes(app.vehicle_profile_confirmed, desired)
            # A changed profile makes EOS replan the vehicle; an unchanged refresh does not.
            _LOGGER.log(logging.INFO if changes else logging.DEBUG,
                        'Vehicle charging limits sent to EOS: changed=%s active=%s resource=%s',
                        ','.join(changes) or 'none', bool(desired[-1]), resource)
            self.vehicle_tasks[resource] = self.coordinator.hass.async_create_background_task(
                self._sync_vehicle(app, resource, desired), 'EOS vehicle limits sync')

    async def _sync_vehicle(self, app, resource, desired):
        coordinator, error = self.coordinator, None
        try:
            capacity = app.vehicle_capacity() if hasattr(app, 'vehicle_capacity') else None
            await coordinator.hass.async_add_executor_job(partial(
                app.config.eos.set_vehicle_charging_limits, resource, *desired,
                **({'capacity_wh': capacity} if capacity else {})))
        except Exception as caught:
            error = caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return
            if desired == app.vehicle_profile:
                if error is None:
                    changed = app.vehicle_profile_confirmed != desired
                    app.vehicle_profile_confirmed = desired
                    if changed:
                        app.vehicle_profile_at = datetime.now(timezone.utc)
                    app.errors.pop('vehicle_limits', None)
                else:
                    app.vehicle_profile_confirmed = None
                    sync_failure(app, 'vehicle_limits', error)
            self.vehicle_tasks.pop(resource, None)
            await coordinator.publish_snapshot()
            if desired != app.vehicle_profile:
                self.schedule_vehicles()

    # Vehicle goals ---------------------------------------------------------------------------
    def schedule_goals(self):
        if not isinstance(self.app, Controller) or 'vehicle' not in self.app.control_domains():
            return
        for app in self.coordinator.vehicle_controllers():
            if (not app.goal_sync_ready or app.restore_pending
                    or app.config.options.get('wallbox_type') == 'none'):
                continue
            resource = app.config.options['vehicle_resource']
            task = self.goal_tasks.get(resource)
            if task and not task.done():
                continue
            desired = desired_goal(app, datetime.now(timezone.utc))
            if desired == app.goal and app.goal_at is not None:
                continue
            previous = self.goal_last.get(resource)
            if previous and previous[:2] == (desired, app.goal_sync_revision) and monotonic() - previous[2] < 30:
                continue
            revision = app.goal_sync_revision
            # Each sent goal makes EOS replan the vehicle; log why (fixed reasons only).
            _LOGGER.info('Vehicle goal sent to EOS: reason=%s resource=%s',
                         goal_reason(app, desired, bool(previous and previous[:2] == (desired, revision))), resource)
            self.goal_last[resource] = (desired, revision, monotonic())
            self.goal_tasks[resource] = self.coordinator.hass.async_create_background_task(
                self._sync_goal(app, resource, desired, revision), 'EOS vehicle goal sync')

    async def _sync_goal(self, app, resource, desired, revision):
        coordinator, error = self.coordinator, None
        target, deadline = desired or (0, None)
        try:
            await coordinator.hass.async_add_executor_job(app.config.eos.set_vehicle_goal, resource, target, deadline)
        except Exception as caught:
            error = caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return
            current = desired_goal(app, datetime.now(timezone.utc))
            if revision == app.goal_sync_revision and desired == current:
                if error is None:
                    app.goal, app.goal_at = desired, datetime.now(timezone.utc)
                    app.errors.pop('goal', None)
                else:
                    app.goal_at = None
                    sync_failure(app, 'goal', error)
            self.goal_tasks.pop(resource, None)
            await coordinator.publish_snapshot()
            if revision != app.goal_sync_revision or desired != current:
                self.schedule_goals()

    # Battery limits --------------------------------------------------------------------------
    def schedule_battery(self):
        app = self.app
        if (not isinstance(app, Controller) or not app.battery_sync_managed()
                or (self.battery_task and not self.battery_task.done())):
            return
        desired = app.battery_limits_request()
        interval = 60 if app.battery_limits_confirmed == desired else 30
        if self.battery_last_revision == self.battery_revision and monotonic() - self.battery_last < interval:
            return
        self.battery_last = monotonic()
        self.battery_last_revision = self.battery_revision
        self.battery_task = self.coordinator.hass.async_create_background_task(
            self._sync_battery(desired, self.battery_revision), 'EOS battery limits sync')

    async def _sync_battery(self, desired, revision):
        coordinator, app, error = self.coordinator, self.app, None
        try:
            await coordinator.hass.async_add_executor_job(
                app.config.eos.set_battery_limits, app.config.options['battery_resource'], *desired)
        except Exception as caught:
            error = caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return
            current = app.battery_limits_request()
            if revision == self.battery_revision and desired == current:
                if error is None:
                    app.battery_limits_confirmed = desired
                    app.battery_limits_confirmed_at = datetime.now(timezone.utc)
                    app.errors.pop('battery_limits', None)
                else:
                    app.battery_limits_confirmed = None
                    app.battery_limits_confirmed_at = None
                    sync_failure(app, 'battery_limits', error)
                await coordinator.publish_snapshot()
            self.battery_task = None
            if revision != self.battery_revision or desired != current:
                self.schedule_battery()

    # Plan, forecast and price polling --------------------------------------------------------
    def schedule_polling(self):
        if not isinstance(self.app, Controller):
            return
        now = monotonic()
        for kind, interval in POLL_INTERVALS_S:
            if kind == 'prices' and not self.app.needs_eos_prices():
                continue
            task = self.poll_tasks.get(kind)
            if task and not task.done():
                continue
            due = now - self.poll_started.get(kind, float('-inf')) >= interval
            if kind == 'solution':
                # Only reads the controller state: it changes in the executor, under the work lock.
                due = self.app.forecast_due(datetime.now(timezone.utc), due)
            if not due:
                continue
            self.poll_started[kind] = now
            self.poll_tasks[kind] = self.coordinator.hass.async_create_background_task(
                self.poll(kind), 'EOS ' + kind + ' polling')

    async def poll(self, kind):
        coordinator, app = self.coordinator, self.app
        hass = coordinator.hass
        if kind == 'plan':
            try:
                health = await hass.async_add_executor_job(app.config.eos.health)
            except Exception:
                health = None
            async with coordinator.work_lock:
                if coordinator.closing:
                    return
                await hass.async_add_executor_job(app.apply_eos_health, health, datetime.now(timezone.utc))
                if coordinator.data is not None:
                    await coordinator.publish_snapshot()
        started = datetime.now(timezone.utc)
        try:
            call = partial(app.config.eos.electricity_prices, started) if kind == 'prices' else getattr(app.config.eos, kind)
            result = await hass.async_add_executor_job(call)
            error = None
        except Exception as caught:
            result, error = None, caught
        async with coordinator.work_lock:
            if coordinator.closing:
                return
            boundary = getattr(app.config, 'eos_configured_at', None)
            if isinstance(boundary, type(started)) and started < boundary:
                return

            def apply():
                with app.lock:
                    now = started if error is not None else datetime.now(timezone.utc)
                    if kind == 'plan':
                        app.apply_eos_plan(result, now, error)
                    elif kind == 'prices':
                        app.apply_eos_prices(result, now, error)
                    else:
                        app.apply_eos_forecast(result, now, error)
            await hass.async_add_executor_job(apply)
            await coordinator.publish_snapshot()
