"""Single-writer controller with persistent explicit control intent."""
from copy import deepcopy
import logging
from dataclasses import replace
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from math import isclose
from threading import Event, RLock
from time import monotonic

from ..sdk.states import reading
from ..measurements.consumption import ConsumptionBalance, apply_balance
from ..sdk.contracts import BatteryCommand
from ..model.domain import (
    battery_command, current_for_power, current_instruction, estimate_soc, house_only, plan_series,
    plan_valid, pv_budget, within_import_limit,
)
from ..sdk.values import instant
from .charge_plans import next_departure
from ..adapters.history import History, forecast_rows, forecast_vehicle_resource, other_vehicles, vehicle_forecast
from ..adapters.native_forecast import planned_powers
from ..views.display import DisplayValues
from ..views.presentation import daily_pv_forecast, heat_utilization, power_references, weather_display
from .plugin_registry import describe
from .alignment import ChargeTransitionDisplay, report_times
from ..sdk.measurements import CAR_SOC_MAX_AGE_S
from ..measurements.sources import resolve_sources
from ..vehicles.limits import (
    VEHICLE_MAX_W, charging_profile, fixed_phases, optional_charger, plan_power, reported_box, vehicle_box,
    vehicle_phases,
)
from .late_charging import LateCharging, charge_power, latest_start
from .plan_fallback import FALLBACK_AFTER_S, PlanFallback, charge_seconds
from ..eos.measurements import MeasurementSync, device_samples
from ..sdk.failures import (
    BackendError, DeviceReadError, GridChargeUnavailable, brief_device_failure, connection_lost, forecast_failure_reason,
)
from ..sdk.issues import DEVICE_READ_GRACE_S, TransientGrace, failure_details
from .held_wallbox import stop_reason, support_floor_reached
from .pv_support import PVSupport
from .storage_power import PowerTrace, StoragePower, metered_power, reflects
from ..vehicles.projection import RANGE_MIN_SOC, RangeFactors, car_range_view, projected_vehicle_soc
from ..eos.status import RUN_GRACE_S, EOSRunStatus
from ..eos.prices import EOSPrices
from ..measurements.pv_availability import PVAvailability
from ..sdk.power_supply import checked_supply, configured_supply, requires_pause, supply_view
from ..sdk.contracts import BatteryReading, PowerSupplyReading, WallboxReading
from ..vehicles.idle import AREA as VEHICLE_IDLE, IdleReleaseWatch
from ..vehicles.assignment import (
    DEFAULT_WINDOW_S, GUEST, Assignments, car_profile, connected_state, guest_profile,
    load_assignments, save_assignments,
)

_LOGGER = logging.getLogger(__name__)
# While EOS replans after changed vehicle inputs, a running plan-based charge keeps
# its last decision instead of pausing; vehicles that end their session on a pause
# then keep charging. Bounded so an outdated decision cannot last.
PLAN_HOLD_S = 900
# The last plan-based decision must be this recent to be held.
PLAN_DECISION_MAX_AGE_S = 120
# A connected vehicle keeps its confirmed charging profile through a missing wallbox
# power reading this long, so one failed read does not clear its EOS goal and plan.
VEHICLE_POWER_GAP_S = 120

# Causes of a control-initiated wallbox pause that point to missing or unusable
# measurements or device data; logged as warnings, all other causes as information.
PAUSE_WARNINGS = frozenset({'wallbox_power_missing', 'wallbox_phases_missing', 'wallbox_current_missing',
                            'wallbox_limits_missing', 'grid_missing', 'battery_discharge_missing',
                            'solar_missing', 'measurement_feedback_timeout', 'wallbox_error',
                            'grid_limit_during_wallbox_hold'})

# Independently enabled control areas: the storage and the vehicle charging.
DOMAINS = ('battery', 'vehicle')


# Longest EOS computation during which the last finished forecast stays on display.
EOS_RUN_HOLD_S = 900


# A device outage while control is active pauses control instead of switching it off:
# control is taken back every CONNECTION_RETRY_S, at most for CONNECTION_GIVE_UP_S.
CONNECTION_RETRY_S = 60
CONNECTION_GIVE_UP_S = 1800
# A storage command that briefly lacks its confirmation is sent again in the next
# cycles for this long before it switches control off or pauses it as before.
COMMAND_RETRY_S = DEVICE_READ_GRACE_S
# A storage device that briefly cannot be read keeps its last confirmed grid report
# this long; a real backup report or a longer outage pauses control as before.
SUPPLY_GRACE_S = 60
# A storage or wallbox read that briefly fails keeps the last valid reading this long.
# Meanwhile no new command goes to that device; a longer outage acts as before.
READ_HOLD_S = DEVICE_READ_GRACE_S
# A wallbox keeps its last confirmed command this long while its readings drop out.
# A charging power sample is accepted for the same age elsewhere (VEHICLE_POWER_GAP_S,
# plugin diagnostics); the grid limit is still enforced meanwhile (Controller.tick).
WALLBOX_READ_HOLD_S = VEHICLE_POWER_GAP_S
# Wallbox states of a plugged vehicle; a change between them alone may be held.
PLUGGED_STATUSES = frozenset({'connected', 'charging'})
# Warning while the storage refuses a planned grid charge by its own setting; control holds the charge.
GRID_CHARGE = 'battery_grid_charge'
# Daily settings of the site, shared by all vehicles of a fleet and saved together in the panel.
SHARED_BATTERY_SETTINGS = {'battery_min_soc','battery_max_soc','battery_pv_support',
                           'battery_pv_start','battery_pv_min_soc','battery_pv_wait_s','battery_pv_surplus_w',
                           'reserve_w', 'regulation_interval_s', 'holiday_state', 'holiday_locality', 'holiday_catholic'}
# Errors from EOS requests; short communication failures are held back (status.TransientGrace).
EOS_ISSUE_AREAS = ('eos', 'eos_price', 'eos_measurements', 'goal', 'battery_limits', 'vehicle_limits')


def read_failed(value):
    """A device reading without a usable value: the device did not answer.

    A wallbox with a plugged vehicle but no power reading counts as well.
    """
    if isinstance(value, BatteryReading):
        return value.soc is None and value.charge is None and value.discharge is None
    if isinstance(value, WallboxReading):
        return value.watts is None and value.status in {'', 'unknown', 'unavailable'} | PLUGGED_STATUSES
    return False


class Controller:
    def __init__(self, ha, config):
        self.ha, self.config = ha, config
        self.eos_prices = EOSPrices()
        self.input_options, _, self.source_configuration = resolve_sources(getattr(config, "options", {}), {},
            ((getattr(config, "battery", None), None), (getattr(config, "wallbox", None), None)), datetime.now(timezone.utc))
        self.history = History(config.directory / "history.sqlite3")
        self.lock = RLock()
        self.stop_event = Event()
        self.holding = set()
        self.armed = getattr(config, "control_enabled", False)
        scope = getattr(config, "control_scope", None)
        if isinstance(scope, Mapping):
            self.scope = {domain: scope.get(domain) is True for domain in DOMAINS}
        self.restore_pending = self.armed
        # A remembered intent may follow an unclean stop: devices can still hold
        # the last commands, so explicit OFF or a failed restore must release them.
        self.owned = self.armed
        # Set while control is paused for an unreachable device: the areas to take back,
        # since when and the next attempt ({'scope', 'since', 'retry'}).
        self.connection_pause = None
        self.live = {}
        self.power_supply = None
        self.confirmed_grid = None
        # Last valid device reading per read area with its time, and the areas whose
        # reading this cycle is such a held one (see read_control_input).
        self.valid_reads = {}
        self.read_hold = set()
        self.logged_holds = set()
        # Arguments of the EOS measurement exchange of the last cycle, sent after control.
        self.unsent_measurements = None
        self.battery_control_mode = None
        self.backup_paused = False
        self.backup_pause_applied = False
        self.display = {}
        self.pv_availability = PVAvailability()
        self.flow_display = {}
        settings=getattr(config,"options",{})
        self.flow_alignment=ChargeTransitionDisplay(settings.get("display_hold_s",900),settings.get("display_transition_s",30))
        self.display_values = DisplayValues(getattr(config,"options",{}).get("display_hold_s",900))
        self.plan = None
        self.resource_plans = {}
        self.eos_failure_since = {}
        # Since when no plan arrives while no device needs an instruction, see eos_run_state.
        self.plan_failure_since = None
        self.eos_run = EOSRunStatus()
        self.forecast = []
        # Household appliances about to start: storage and vehicle leave them this much of the
        # import limit (bridge/appliances.py).
        self.appliance_reserve_w = 0
        # Shared by all vehicles of a fleet, as they share the storage.
        self.storage_power = StoragePower()
        # Measured vehicle power before the last wallbox command.
        self.car_before_w = 0
        # Time and power of the last reduction of commanded_car_w, see release_car.
        self.car_reduced_at = self.car_reduced_w = None
        # Vehicle power the wallbox reported recently, see PowerTrace.
        self.car_trace = PowerTrace()
        # Time of the running cycle and the monotonic clock at its start, see command_time.
        self.cycle_at = self.cycle_started = None
        # Powers behind the factors of the native plan, see planned_powers.
        self.eos_powers = {}
        # A new plan arrived: its solution holds the powers its factors refer to, see forecast_due.
        self.forecast_refresh = False
        self.forecast_vehicle_resource = None
        self.forecast_failure_since = None
        self.forecast_failure = None
        self.errors = {}
        self.error_details = {}
        self.eos_grace = TransientGrace()
        self.failed_command = None
        self.command_retry_since = None
        self.control_step = "startup"
        self.last_failure = None
        self.goal = None
        self.goal_at = None
        self.battery_limits_confirmed = None
        self.battery_limits_confirmed_at = None
        self.last_battery_limits_attempt = -1000
        self.soc = self.soc_report = self.soc_time = None
        # Range per SoC percent from the last report with both values (display only),
        # remembered per vehicle across restarts.
        self.range_per_soc = None
        self.range_factors = RangeFactors(getattr(config, "directory", None))
        self.soc_missing_since = None
        # The first poll starts the grace period if no usable vehicle SoC exists.
        for status in ('missing', 'unavailable'):
            self.source_configuration[status] = [key for key in self.source_configuration[status]
                                                  if key != 'car_soc']
        self.soc_w = 0
        self.last_soc_publish = None
        self.last_write = None
        self.commanded_car_w = None
        # Display, history and accounting only; never a control input.
        self.consumption = ConsumptionBalance()
        self.candidate = None
        self.phase_target = None
        self.pv_session = False
        self.last_minute = None
        self.last_plan_fetch = self.last_forecast_fetch = self.last_goal_attempt = -1000
        self.last_price_fetch = -1000
        self.eos_was_calculating = False
        self.external_eos_polling = False
        self.external_battery_sync = False
        self.external_goal_sync = False
        self.goal_sync_ready = False
        self.goal_sync_revision = 0
        self.vehicle_connected = None
        self.vehicle_profile = None
        self.vehicle_profile_confirmed = None
        self.vehicle_profile_at = None
        self.vehicle_power_gap_since = None
        # Charging as late as possible for goals marked "late" (see late_charging).
        self.late_charging = LateCharging()
        self.late_logged = 'off'
        self.plan_fallback = PlanFallback()
        self.fallback_logged = 'off'
        # The wallbox reading of this cycle as the plugin reported it (see reported_box).
        self.wallbox_reading = None
        # Last logged cause of a control-initiated wallbox pause (see note_car_pause).
        self.car_pause_reason = None
        self.vehicle_idle = IdleReleaseWatch()
        # (planned W, plan-based PV charging, monotonic time) of the last plan-based cycle.
        self.plan_decision = None
        self.plan_hold_since = None
        self.external_vehicle_sync = False
        self.eos_measurements = MeasurementSync()
        self.setup_assignment()
        self.last_vehicle_sync = -1000
        self.pv_support = PVSupport()
        # Stop of a held wallbox that is not confirmed yet; repeated until it is, see held_wallbox.
        self.held_stop = None
        self.stop_unconfirmed = False

    @property
    def armed(self):
        """Any control area is enabled and has a matching controllable device."""
        return bool(self.control_domains())

    @armed.setter
    def armed(self, enabled):
        self.scope = {domain: bool(enabled) for domain in DOMAINS}

    @property
    def owned(self):
        """Devices may hold commands of this controller (per area: ``holding``)."""
        return bool(self.holding)

    @owned.setter
    def owned(self, value):
        # Keep an area whose release is still unconfirmed until it is released.
        self.holding = self.holding | self.control_domains() if value else set()

    def battery_controllable(self):
        battery = getattr(self.config, 'battery', None)
        driver = (getattr(self, 'support_driver', None) or getattr(self, 'battery_driver', None)
                  or (battery if hasattr(battery, 'features') else getattr(battery, 'driver', None)))
        features = getattr(driver, 'features', None)
        # Every battery command needs charge and discharge limits; a read-only
        # plugin (e.g. Victron without ESS control) offers no storage control.
        return bool(getattr(features, 'charge_limit', False) and getattr(features, 'discharge_limit', False))

    def vehicle_controllable(self):
        if getattr(self.config, 'options', {}).get('wallbox_type', 'none') == 'none':
            return False
        # A wallbox that is only measured (no control entities) offers no charging control.
        features = getattr(getattr(self.config, 'wallbox', None), 'features', None)
        return getattr(features, 'control', True) is not False

    def controllable(self, domain):
        return self.battery_controllable() if domain == 'battery' else self.vehicle_controllable()

    def control_domains(self):
        scope = getattr(self, 'scope', {})
        return {domain for domain in DOMAINS if scope.get(domain) and self.controllable(domain)}

    def control_view(self):
        domains = self.control_domains()
        return {domain: {'available': self.controllable(domain), 'enabled': domain in domains,
                         'release_pending': domain in self.holding and domain not in domains} for domain in DOMAINS}

    def close_resources(self):
        """After confirmed device release, stop listeners owned by this controller."""
        close = getattr(self.config.wallbox, 'close', None)
        if close is not None:
            close()

    def remember_control(self, enabled):
        scope = dict(enabled) if isinstance(enabled, Mapping) else {domain: enabled for domain in DOMAINS}
        store = getattr(self.config, "set_control_scope", None)
        if store is not None:
            # Legacy flag for older versions: every controllable area enabled.
            arguments = (scope, any(scope.values()) and all(
                scope[domain] for domain in DOMAINS if self.controllable(domain)))
        else:
            store = getattr(self.config, "set_control_enabled", None)
            arguments = (any(scope.values()),)
        if store is None:
            return
        try:
            store(*arguments)
        except Exception as error:
            self.record_failure("control_persistence", error)
            raise
        self.errors.pop("control_persistence", None)

    def set_control(self, *, battery=None, vehicle=None, persist=True):
        """Enable or release single control areas. Only an area with a matching
        controllable device can be enabled."""
        with self.lock:
            requested = {'battery': battery, 'vehicle': vehicle}
            if all(value is None for value in requested.values()):
                raise ValueError("Control area required")
            for domain, value in requested.items():
                if value is not None and type(value) is not bool:
                    raise ValueError("Explicit boolean required for control setting")
                if value and not self.controllable(domain):
                    raise ValueError("No controllable device for " + domain)
            self.connection_pause = None
            scope = {domain: bool(self.scope.get(domain) if value is None else value) and self.controllable(domain)
                     for domain, value in requested.items()}
            if not any(scope.values()):
                return self.set_armed(False, persist=persist)
            was_armed = self.armed
            added = {domain for domain in DOMAINS if scope[domain]} - self.control_domains()
            persistence_error = None
            if persist:
                try:
                    self.remember_control(scope)
                except Exception as error:
                    if added:
                        raise
                    persistence_error = error
            self.scope = scope
            if not was_armed:
                # A fresh takeover waits for valid readings and an EOS plan.
                self.restore_pending = True
            self.errors.pop("runtime", None)
            self.release_areas(self.holding - self.control_domains())
            if persistence_error is not None:
                raise persistence_error

    def release_areas(self, domains):
        """Return areas that are no longer controlled to autonomous operation."""
        if not domains:
            return
        # A charge started with storage support cannot continue without it.
        supported = [app for _, app, _ in getattr(self, 'controllers', ((None, self, None),))
                     if app.pv_support.session]
        for app in supported:
            app.pv_support.reset()
        self.pv_support.reset()
        if 'vehicle' in domains:
            self.commanded_car_w = None
            self.pv_session = False
            self.phase_target = self.candidate = None
        states, now, errors = self.ha.states(), datetime.now(timezone.utc), []
        if 'battery' in domains and 'vehicle' not in domains and 'vehicle' in self.control_domains():
            for app in supported:
                try:
                    app.config.wallbox.pause(app.config.wallbox.read(states, now))
                except Exception as error:
                    errors.append(error)
                else:
                    app.release_car(0)
                    app.pv_session = False
        for domain in DOMAINS:
            if domain not in domains:
                continue
            try:
                if domain == 'vehicle':
                    self.pause_vehicles(states, now)
                else:
                    self.release_battery(states)
            except Exception as error:
                errors.append(error)
            else:
                self.holding.discard(domain)
        if errors:
            self.errors["release"] = "Gerätefreigabe nicht bestätigt"
            raise errors[0]
        self.errors.pop("release", None)

    def pause_vehicles(self, states, now):
        self.config.wallbox.pause(self.config.wallbox.read(states, now))

    def set_armed(self, enabled, *, persist=True):
        with self.lock:
            if type(enabled) is not bool:
                raise ValueError("Explicit boolean required for control setting")
            # An explicit decision replaces an automatic resume after a device outage.
            self.connection_pause = None
            if enabled:
                if not any(self.controllable(domain) for domain in DOMAINS):
                    raise ValueError("No controllable device")
                if persist:
                    self.remember_control(True)
                self.restore_pending = True
                self.armed = True
                self.errors.pop("runtime", None)
                return
            self.armed = False
            self.pv_support.reset()
            self.commanded_car_w = None
            self.restore_pending = False
            persistence_error = None
            if persist:
                try:
                    self.remember_control(False)
                except Exception as error:
                    persistence_error = error
            if self.owned:
                try:
                    self.release(self.ha.states(), datetime.now(timezone.utc))
                except Exception:
                    self.errors["release"] = "Gerätefreigabe nicht bestätigt"
                    raise
                self.errors.pop("release", None)
            if persistence_error is not None:
                raise persistence_error

    def release(self, states, now, *, pause_wallbox=True):
        self.pv_support.reset()
        held = self.holding | self.control_domains()
        try:
            if pause_wallbox and 'vehicle' in held:
                self.pause_vehicles(states, now)
        finally:
            if 'battery' in held:
                self.release_battery(states)
        self.owned = False
        self.grid_charge_refused(None)
        self.pv_session = False
        self.phase_target = None
        self.candidate = None

    def release_battery(self, states):
        self.config.battery.release(states)
        if getattr(self.config.battery, 'meter_only', False) is not True:
            self.storage_power.confirmed(None, self.release_time())

    def release_time(self):
        """Time of a release, also outside a control cycle."""
        return self.command_time(self.cycle_at) or datetime.now(timezone.utc)

    def release_until_ready(self, states, now, *, pause_wallbox=True):
        """Return devices to autonomous operation while restored control waits.

        Without a readable wallbox only the battery is released; the wallbox
        stays owned, so its release is retried once it reports its state.
        """
        if not self.owned:
            return
        self.control_step = 'restore_release'
        try:
            if pause_wallbox:
                self.release(states, now)
            elif 'battery' in self.holding | self.control_domains():
                self.release_battery(states)
        except (OSError, ValueError) as error:
            # Keep the intent; retry on the next poll and keep the failure visible.
            self.record_failure('release', error)
        else:
            self.errors.pop('release', None)

    def retry_release(self, states, now):
        """Devices still owned while disarmed: an earlier release failed."""
        if self.armed:
            # A single released area failed to confirm; retry only that area.
            if self.holding - self.control_domains():
                self.control_step = 'release_retry'
                try:
                    self.release_areas(self.holding - self.control_domains())
                except (OSError, ValueError) as error:
                    self.record_failure('release', error)
            return
        if not self.owned:
            return
        self.control_step = 'release_retry'
        try:
            self.release(states, now)
        except (OSError, ValueError) as error:
            self.record_failure('release', error)
        else:
            self.errors.pop('release', None)

    def device_readiness(self, states, battery, box):
        """Whether battery and wallbox report their control state.

        Returns (battery, wallbox, switch): ``switch`` is False only for a
        configured enable entity without an explicit on/off state.
        """
        ids = getattr(self.config.battery, "ids", {})
        mode = ids.get("mode") if isinstance(ids, Mapping) else None
        battery_ready = battery.soc is not None and not (
            mode and states.get(mode, {}).get("state") in {None, "", "unknown", "unavailable"})
        ids = getattr(self.config.wallbox, "ids", {})
        enable = ids.get("enable") if isinstance(ids, Mapping) else None
        switch = not enable or states.get(enable, {}).get("state") in {"on", "off"}
        return battery_ready, switch and box.status not in {"", "unknown", "unavailable"}, switch

    def device_supply(self, reading, now):
        """Power supply of the storage read, bridging a single failed read.

        A failed or incomplete read reports an unknown status without a sample. While
        control is not paused, the last confirmed grid report (with its own sample time)
        stands in for up to SUPPLY_GRACE_S. An explicit report (backup, or an unknown
        source with a sample) always counts, and a pause still needs a fresh grid report.
        """
        if reading is None:
            return None
        checked = checked_supply(reading, now)
        if checked.mode == 'grid':
            self.confirmed_grid = checked
            return reading
        failed_read = reading.mode == 'unknown' and reading.sample is None
        last = self.confirmed_grid
        if (failed_read and not self.backup_paused and last is not None
                and 0 <= (now - last.sample).total_seconds() < SUPPLY_GRACE_S):
            return last
        self.confirmed_grid = None
        return reading

    def pause_for_backup(self, states, now, box):
        """Retain user intent until fresh grid status and confirmed cleanup."""
        mode = supply_view(self.power_supply, now)['state']
        # A supported status that is not grid operation pauses like backup until
        # a fresh grid report arrives (see requires_pause).
        if requires_pause(self.power_supply, now, self.config.options, states):
            self.backup_paused = True
        if not self.backup_paused:
            return False
        self.pv_support.reset()
        self.commanded_car_w = None
        self.last_write = None
        self.candidate = self.phase_target = None
        self.restore_pending = self.armed
        allow_ev = self.config.options.get('allow_backup_ev_charging', False) is True
        just_released = False
        if self.armed and not self.backup_pause_applied:
            self.control_step = 'backup_pause'
            try:
                self.release(states, now, pause_wallbox=not allow_ev)
            except (OSError, ValueError) as error:
                # A temporary device outage must not persist an explicit OFF.
                # Keep the failure visible and retry before allowing new control.
                self.record_failure('release', error)
                return True
            self.errors.pop('release', None)
            self.backup_pause_applied = True
            just_released = True
        if 'vehicle' in self.control_domains() and not allow_ev and not just_released:
            if box.enabled or box.status == 'charging' or (box.watts or 0) > 0:
                try:
                    self.config.wallbox.pause(box)
                except (OSError, ValueError) as error:
                    self.record_failure('wallbox_stop', error)
                    return True
                self.errors.pop('wallbox_stop', None)
            elif box.watts == 0 and box.status not in ('unknown', 'unavailable', ''):
                self.errors.pop('wallbox_stop', None)
        if mode == 'grid':
            if not self.armed:
                self.backup_paused = self.backup_pause_applied = False
            # Keep the recovery latch through the normal readiness gate below.
            # Missing device reads after grid return still need automatic retry.
            return False
        return True

    def read_control_input(self, driver, states, now, area):
        """Read a device, bridging a brief read failure with its last valid reading.

        A raised error or a reading without any value counts as failed. For up to
        READ_HOLD_S (a wallbox: WALLBOX_READ_HOLD_S) after the last valid reading that
        reading stands in and the area is marked in ``read_hold``: control then sends
        that device no new command. During a backup pause or after a longer outage the
        failure acts as before.
        """
        try:
            value = driver.read(states, now)
        except (OSError, ValueError) as error:
            if (held := self.held_read(area, now)) is not None:
                return held
            if not self.backup_paused:
                raise
            self.record_failure(area, error)
            return (BatteryReading(None, None, None) if area == 'battery_read' else
                    WallboxReading(None, 'unavailable', False, None, None, None, None, None))
        self.errors.pop(area, None)
        if read_failed(value):
            held = self.held_read(area, now, value)
            if held is None:
                return value
            supply = checked_supply(value.power_supply, now) if isinstance(value, BatteryReading) else None
            # Only the missing numbers are bridged, never a fresh report of the power supply.
            return replace(held, power_supply=supply) if supply is not None and supply.mode != 'unknown' else held
        self.valid_reads[area] = (value, now)
        self.read_hold.discard(area)
        self.note_hold_end(area, 'valid_reading')
        return value

    def held_read(self, area, now, value=None):
        """The last valid reading of a briefly failing read area, or None.

        A plugged wallbox answering without power is held only while its last valid
        reading was released for charging and nothing but the power and a change
        between connected and charging differs; any other change is never held.
        """
        last = self.valid_reads.get(area)
        limit = WALLBOX_READ_HOLD_S if area == 'wallbox_read' else READ_HOLD_S
        if (self.backup_paused or last is None
                or not 0 <= (now - last[1]).total_seconds() <= limit
                or (isinstance(value, WallboxReading) and value.status in PLUGGED_STATUSES
                    and (last[0].status not in PLUGGED_STATUSES or not last[0].enabled or
                         replace(value, watts=last[0].watts, sample=last[0].sample,
                                 status=last[0].status) != last[0]))):
            self.read_hold.discard(area)
            self.note_hold_end(area, 'not_held')
            return None
        self.read_hold.add(area)
        if area not in self.logged_holds:
            self.logged_holds.add(area)
            # Debug only: brief outages are bridged on purpose and must not flood the log.
            _LOGGER.debug('Device reading held: area=%s; the last valid reading stands in and the device '
                         'gets no new command', area)
        return last[0]

    def note_hold_end(self, area, reason):
        """Log the end of a held reading once: a valid reading again, or no longer bridgeable."""
        if area in self.logged_holds:
            self.logged_holds.discard(area)
            _LOGGER.debug('Device reading hold ended: area=%s reason=%s', area, reason)

    def run(self):
        while not self.stop_event.is_set():
            started = monotonic()
            with self.lock:
                self.resume_after_connection(started)
                try:
                    self.tick(datetime.now(timezone.utc), started)
                    self.errors.pop("runtime", None)
                    if self.connection_restored():
                        self.errors.pop("control_resume", None)
                except Exception as error:
                    if self.retry_command(error, started):
                        self.stop_event.wait(max(0.1, 5 - (monotonic() - started)))
                        continue
                    paused = self.pause_for_connection(error, started)
                    self.errors.pop("control_resume" if not paused else "runtime", None)
                    self.record_failure("control_resume" if paused else "runtime", error)
                    if self.armed and self.owned:
                        try:
                            self.release(self.ha.states(), datetime.now(timezone.utc))
                        except Exception:
                            self.errors["release"] = "Gerätefreigabe nicht bestätigt"
                    self.armed = False
                    self.restore_pending = False
                    if not paused:
                        try:
                            self.remember_control(False)
                        except Exception:
                            pass  # Persistence failure is exposed in errors.
            self.stop_event.wait(max(0.1, 5 - (monotonic() - started)))

    def battery_group_capacity(self):
        driver=getattr(self.config.battery,'driver',self.config.battery)
        if getattr(driver,'requires_dispatch_context',False) is True:
            return driver.site_summary['capacity_wh']
        return None

    def hands_over_battery_limits(self, keys, *, panel):
        """Whether saving these daily settings hands the storage limits over to EOS.

        Explicit limits always do. Saving the site settings in the panel does as well, also when
        only other fields were edited: the panel shows the limits with them and sends only the
        edited fields. A site without storage has no limits to hand over.
        """
        if keys & {"battery_min_soc","battery_max_soc"}:
            return True
        return panel and bool(keys & SHARED_BATTERY_SETTINGS) and not self.storage_absent()

    def battery_sync_managed(self):
        if self.storage_absent():
            return False
        return bool(getattr(self.config,'battery_limits_managed',False) or self.battery_group_capacity() is not None)

    def battery_limits_request(self):
        limits=(self.config.daily['battery_min_soc'],self.config.daily['battery_max_soc'])
        capacity=self.battery_group_capacity()
        return limits+(capacity,self.config.options['battery_charge_w'],self.config.options['battery_discharge_w']) if capacity is not None else limits

    def sync_battery_limits(self, now, clock, *, force=False):
        if self.external_battery_sync or not self.battery_sync_managed():
            return
        desired = self.battery_limits_request()
        interval = 60 if self.battery_limits_confirmed == desired else 30
        if not force and clock - self.last_battery_limits_attempt < interval:
            return
        self.last_battery_limits_attempt = clock
        try:
            self.config.eos.set_battery_limits(self.config.options["battery_resource"], *desired)
        except Exception as error:
            self.battery_limits_confirmed = None
            self.battery_limits_confirmed_at = None
            self.record_failure("battery_limits", error)
        else:
            self.battery_limits_confirmed = desired
            self.battery_limits_confirmed_at = now
            self.errors.pop("battery_limits", None)

    # Import limit: commands and the readings that contain them -------------------------------
    # Devices and grid meter report at different times; docs/DOCS.md shows the time line.
    def import_limit(self):
        """Grid import storage and vehicle may use together with everything else.

        Negative while an appliance about to start needs more than the limit, e.g. PV surplus.
        """
        return self.config.options['grid_limit_w'] - self.appliance_reserve_w

    def grid_sample(self):
        """Time of the grid reading of this cycle."""
        return instant(self.source_configuration['sources'].get('grid', {}).get('sample'))

    def limit_import(self, command, grid, discharge, charge, reserved, now):
        """Keep grid charging of the storage within the import limit, see within_import_limit."""
        return within_import_limit(command, self.import_limit(), grid,
                                   *self.metered_storage(discharge, charge, grid), reserved,
                                   current=self.storage_power.charge_w,
                                   changed_s=self.storage_power.changed_seconds(now))

    def metered_storage(self, discharge, charge, grid):
        """Discharge and charge of the storage as the current grid reading ``grid`` contains them."""
        sample = self.grid_sample()
        return (self.storage_power.metered_discharge(discharge, sample),
                self.storage_power.metered_charge(charge, sample, grid))

    def held_charge_unsafe(self, grid):
        """Grid charging goes on during a held storage reading although the grid forbids it."""
        return self.storage_power.charge_w > 0 and (grid is None or grid > self.import_limit())

    def storage_increase(self, charge, now, grid=None):
        """Grid charging power commanded but not contained in the grid reading yet."""
        power = self.storage_power
        return self.unmeasured_increase(power.charge_w, power.metered_charge(charge, self.grid_sample(), grid),
                                        power.charge_since, now)

    def discharge_withdrawn(self, discharge):
        """Discharge in the grid reading that the last storage command no longer allows."""
        return self.storage_power.withdrawn(discharge, self.grid_sample())

    def import_reserve(self, vehicles_w):
        """Loads EOS's own import threshold has to leave room for, besides the measured ones."""
        return vehicles_w + self.appliance_reserve_w

    def vehicle_increase(self, box, now):
        """Charging power released but not contained in the grid reading yet."""
        return self.unmeasured_increase(self.commanded_car_w or 0, self.metered_car(box, self.grid_sample()), self.last_write, now)

    def metered_car(self, box, sample):
        """Part of the measured vehicle power that the grid reading contains."""
        return metered_power(box.watts, box.sample, sample, since=self.last_write, before_w=self.car_before_w,
                             reduced_at=self.car_reduced_at, target_w=self.car_reduced_w, trace=self.car_trace)

    def note_car_reading(self, box):
        """The wallbox reading of this cycle."""
        self.car_trace.observe(box.watts, box.sample)

    def release_car(self, watts, before_w=None, at=None):
        """Record the charging power released to the wallbox, None while the vehicle is not controlled.

        A reduction starts at ``at`` (default: now in this cycle), and until the wallbox reports
        from after it, its former power frees no import. With ``before_w`` this is a new command:
        ``before_w`` is the power measured before it, and the grid reading follows from ``at``.
        """
        at = self.command_time(self.cycle_at) if at is None else at
        if watts is not None and (self.commanded_car_w is None or watts < self.commanded_car_w):
            self.car_reduced_at, self.car_reduced_w = at, watts
        self.commanded_car_w = watts
        if before_w is not None:
            self.car_before_w, self.last_write = before_w, at

    def unmeasured_increase(self, target, metered, since, now):
        """Reserved at least until a grid reading from after the command, then while the device settles."""
        settled = since is None or (now - since).total_seconds() > self.config.options.get('command_settle_s', 60)
        if settled and reflects(self.grid_sample(), since):
            return 0
        return max(0, target - (metered or 0))

    def planned_powers(self):
        """Powers EOS planned the storage with, as settings of battery_command.

        They belong to one plan. Until the solution of a newer plan is read, the smaller one of
        planned and local power is the base of its factors.
        """
        options, powers = self.config.options, self.eos_powers
        plan = self.resource_plans.get(options['battery_resource'], self.plan)
        if powers.get('plan') is None or not isinstance(plan, dict) or plan.get('id') == powers['plan']:
            return {key: value for key, value in powers.items() if key != 'vehicles'}
        return {**{key: value for key, value in powers.items() if key != 'vehicles'},
                **{key: min(powers[key], options[local]) for key, local in (
                    ('eos_charge_w', 'battery_charge_w'), ('eos_discharge_w', 'battery_discharge_w'))
                   if powers.get(key) is not None}}

    def planned_vehicle_w(self, maximum_w):
        """Charging power EOS planned this vehicle with; None when unknown.

        As in planned_powers, the solution of another plan never raises it above ``maximum_w``,
        the power this vehicle can charge with.
        """
        resource = self.config.options.get('vehicle_resource')
        planned = self.eos_powers.get('vehicles', {}).get(resource)
        plan = self.resource_plans.get(resource, self.plan)
        if planned is None or not isinstance(plan, dict) or plan.get('id') == self.eos_powers.get('plan'):
            return planned
        return min(planned, maximum_w)

    def storage_absent(self):
        """The device list names no storage: its power is then known to be zero."""
        driver = getattr(self.config.battery, 'driver', self.config.battery)
        summary = getattr(driver, 'site_summary', None)
        return isinstance(summary, dict) and summary.get('battery_count') == 0

    def eos_resources(self):
        configured=getattr(self,"fleet_resources",None)
        storage = set() if self.storage_absent() else {self.config.options['battery_resource']}
        if configured is not None:
            return storage | {
                app.config.options['vehicle_resource'] for _, app, _ in self.controllers
                if app.vehicle_connected is not False}
        options=self.config.options
        return storage | ({options["vehicle_resource"]} if options.get("wallbox_type")!="none" and self.vehicle_connected is not False else set())

    def plan_for(self,resource,now):
        failed=self.eos_failure_since.get(resource)
        if failed is not None and (now-failed).total_seconds()>=300:
            return None
        return self.resource_plans.get(resource,self.plan if failed is None else None)

    def order_for(self,resource,now):
        if not resource:
            return None
        if (self.config.options.get('wallbox_type')!='none'
                and resource == self.config.options.get('vehicle_resource') and self.vehicle_connected is False):
            return None
        plan=self.plan_for(resource,now)
        order=current_instruction(plan,resource,now)
        if (order is None and plan is not None and resource in self.eos_failure_since
                and resource!=self.config.options["battery_resource"]):
            # Age can be relaxed during an outage; validity bounds and stops cannot.
            order=current_instruction({**plan,"generated_at":now.isoformat()},resource,now)
        return order

    def update_eos(self, now, clock):
        if self.needs_eos_prices() and clock - self.last_price_fetch >= 60:
            self.last_price_fetch = clock
            try:
                rows = self.config.eos.electricity_prices(now)
            except Exception as error:
                self.apply_eos_prices(None, now, error)
            else:
                self.apply_eos_prices(rows, now)
        if clock - self.last_plan_fetch >= 15:
            self.last_plan_fetch = clock
            try:
                health = self.config.eos.health()
            except Exception:
                health = None
            self.apply_eos_health(health, now)
            try:
                candidate = self.config.eos.plan()
            except Exception as error:
                self.apply_eos_plan(None, now, error)
            else:
                self.apply_eos_plan(candidate, now)
        if self.forecast_due(now, clock - self.last_forecast_fetch >= 60):
            self.last_forecast_fetch = clock
            try:
                solution = self.config.eos.solution()
            except Exception as error:
                self.apply_eos_forecast(None, now, error)
            else:
                self.apply_eos_forecast(solution, now)

    def forecast_due(self, now, interval_over):
        """Whether to read the EOS solution now; both ways of polling EOS ask here.

        While EOS computes, its solution is in flux: keep showing the last finished forecast and
        fetch the new one as soon as the run ends. A run stuck beyond EOS_RUN_HOLD_S no longer holds.
        Only reads: the background polling asks from the event loop, while the state changes in
        apply_eos_health and apply_eos_forecast, serialised in the executor.
        """
        return not self.eos_run.busy(now, EOS_RUN_HOLD_S) and (
            interval_over or self.eos_was_calculating or self.forecast_refresh)

    def needs_eos_prices(self):
        if self.config.options.get('price_entity'):
            return False
        for driver in (getattr(self, 'battery_driver', self.config.battery), self.config.wallbox):
            declared = getattr(driver, 'measurement_keys', ())
            if isinstance(declared, tuple) and 'price' in declared:
                return False
        return True

    def apply_eos_prices(self, rows, now, error=None):
        try:
            if error is not None:
                raise error
            self.eos_prices.update(rows, now)
        except Exception as error:
            self.eos_prices.failed()
            self.record_failure('eos_price', error)
        else:
            self.errors.pop('eos_price', None)
            self.error_details.pop('eos_price', None)

    def apply_eos_health(self, health, now):
        with self.lock:
            self.eos_run.update(health, now)
            if self.eos_run.busy(now, EOS_RUN_HOLD_S):
                # Read again as soon as the run ends, see forecast_due.
                self.eos_was_calculating = True

    def eos_run_state(self, now):
        failures = list(self.eos_failure_since.values())
        if self.plan_failure_since is not None:
            failures.append(self.plan_failure_since)
        if self.forecast_failure_since is not None:
            failures.append(self.forecast_failure_since)
        return self.eos_run.snapshot(now, min(failures) if failures else None)

    def visible_errors(self, now):
        """Errors for notices and the log; control keeps using ``self.errors``."""
        errors = dict(self.errors)
        if self.vehicle_idle.active() is not None:
            # Display only: an idle vehicle never blocks control.
            errors[VEHICLE_IDLE] = 'VehicleNotCharging'
        if self.plan_fallback.state != 'off':
            # Display only: the fallback itself is regular control without an EOS plan.
            errors['plan_fallback'] = 'PlanFallback'
        present = [area for area in EOS_ISSUE_AREAS if area in errors]
        self.eos_grace.retain(present)
        for area in present:
            details = self.error_details.get(area, {})
            # Only a recorded exception of this error counts; a reason set without one is shown.
            if details.get('exception') == errors[area] and not self.eos_grace.visible(area, details, now):
                errors.pop(area)
        # A busy EOS may not even answer its health check; its last reported run still counts.
        if self.eos_run_state(now)['grace'] or self.eos_run.busy(now, RUN_GRACE_S):
            for area in ('eos', 'forecast'):
                errors.pop(area, None)
            for area in ('goal', 'battery_limits', 'vehicle_limits'):
                details = self.error_details.get(area, {})
                if (details.get('http_status') in (408, 409, 423, 429, 500, 502, 503, 504)
                        or details.get('exception') in ('TimeoutError', 'URLError', 'ConnectionError')):
                    errors.pop(area, None)
        return errors

    def apply_eos_plan(self, candidate, now, error=None):
        resources = self.eos_resources()
        try:
            if error is not None:
                raise error
            if (not isinstance(candidate, dict)
                    or instant(candidate.get("generated_at")) is None
                    or not isinstance(candidate.get("instructions"), list)):
                raise ValueError("EOS plan is not ready")
            candidate = deepcopy(candidate)
            boundary = getattr(self.config, 'eos_configured_at', None)
            if boundary is not None and instant(candidate['generated_at']) < boundary:
                raise BackendError('Waiting for a plan after EOS configuration', reason='setup_plan_pending')
            # Without storage and with every vehicle unplugged no device needs an instruction.
            incomplete = not resources and not plan_valid(candidate, now)
            accepted = not resources and not incomplete and (
                self.plan is None or instant(candidate["generated_at"]) >= instant(self.plan["generated_at"]))
            for resource in resources:
                previous = self.resource_plans.get(resource)
                newer = previous is None or instant(candidate["generated_at"]) >= instant(previous["generated_at"])
                if newer and current_instruction(candidate, resource, now) is not None:
                    self.resource_plans[resource] = candidate
                    self.eos_failure_since.pop(resource, None)
                    accepted = True
                else:
                    self.eos_failure_since.setdefault(resource, now)
                    incomplete = True
            if accepted:
                if self.plan is None or candidate.get("id") != self.plan.get("id"):
                    self.forecast_refresh = True
                self.plan = candidate
            self.plan_failure_since = (self.plan_failure_since or now) if incomplete and not resources else None
            if incomplete:
                # A plan older than an hour means EOS delivers no new plan, e.g. after a failed
                # prediction provider; otherwise the plan lacks an instruction for a device.
                age = (now - instant(candidate["generated_at"])).total_seconds()
                self.errors["eos"] = "PlanIncomplete"
                self.error_details['eos'] = {'exception': 'PlanIncomplete',
                                             'reason': 'plan_stale' if age >= 3600 else 'plan_incomplete'}
            else:
                self.errors.pop("eos", None)
        except Exception as error:
            for resource in resources:
                self.eos_failure_since.setdefault(resource,now)
            self.plan_failure_since = (self.plan_failure_since or now) if not resources else None
            self.record_failure("eos", error)

    def apply_eos_forecast(self, solution, now, error=None):
        # ``now`` may be the time of the request, before the calculation was reported.
        running = self.eos_run.running_since
        self.eos_was_calculating = running is not None and self.eos_run.busy(max(now, running), EOS_RUN_HOLD_S)
        if self.eos_was_calculating and self.forecast:
            # Asked before or while EOS calculates: its solution is in flux. The finished forecast
            # stays, and the new one is read as soon as the run ends.
            return
        # Read once for a new plan, also if this attempt fails; the interval repeats it.
        self.forecast_refresh = False
        try:
            if error is not None:
                raise error
            self.forecast = forecast_rows(solution, now, self.config.options.get("battery_resource"))
            self.forecast_vehicle_resource = forecast_vehicle_resource(solution)
            # Kept while the solution cannot be read: the plan and its shares stay in force.
            self.eos_powers = planned_powers(solution, self.config.options.get("battery_resource"))
            self.forecast_failure_since = None
            self.forecast_failure = None
            self.errors.pop("forecast", None)
        except Exception as error:
            self.forecast = []
            self.forecast_vehicle_resource = None
            if self.forecast_failure_since is None or now < self.forecast_failure_since:
                self.forecast_failure_since = now
            self.forecast_failure = type(error).__name__
            # The fixed cause selects the panel text and is logged with the issue.
            self.error_details['forecast'] = {**failure_details(error), 'reason': forecast_failure_reason(error)}
            self.report_forecast_availability(now)

    def report_forecast_availability(self, now):
        if self.forecast_failure_since is not None:
            if now < self.forecast_failure_since:
                self.forecast_failure_since = now
            if (now-self.forecast_failure_since).total_seconds() >= 300:
                self.errors['forecast'] = self.forecast_failure
                return
        self.errors.pop('forecast', None)

    def setup_assignment(self):
        """A single vehicle at its wallbox; a guest vehicle can be chosen instead.

        A fleet replaces this with the shared assignment of all its wallboxes."""
        options = getattr(self.config, 'options', {})
        self.assignment_point = 'vehicle'
        self.assignment_owner = True
        self.assignment_entities = {}
        self.home_car = car_profile(options)
        self.car_profiles = {'vehicle': self.home_car}
        self.assigned_car = 'vehicle'
        # 'sensor' or 'plugin' while a vehicle SoC source exists, 'none' without one.
        self.soc_mode = None
        self.assignments = None
        directory = getattr(self.config, 'directory', None)
        if options.get('wallbox_type', 'none') == 'none' or directory is None:
            return
        self.assignment_path = directory / 'assignment.json'
        self.assignments = Assignments({'vehicle': {'name': str(options.get('vehicle_name') or 'E-Auto').strip()}},
                                       {'vehicle': 'vehicle'}, options.get('vehicle_match_window_s', DEFAULT_WINDOW_S),
                                       load_assignments(self.assignment_path))

    def assignment_sensors(self, states):
        return {car: connected_state(states, entity) for car, entity in self.assignment_entities.items()}

    def store_assignments(self):
        if self.assignments is None or not self.assignments.changed:
            return
        try:
            save_assignments(self.assignment_path, self.assignments.state())
        except OSError as error:
            # Control continues with the assignment in memory; only a restart loses it.
            self.record_failure('assignment_save', error)
        else:
            self.assignments.changed = False
            self.errors.pop('assignment_save', None)

    def update_assignment(self, box, states, now):
        """Apply the vehicle connected to this wallbox before its values are read."""
        if self.assignments is None:
            return
        if self.assignment_owner:
            plugged = box.plugged if box.status not in ('unknown', 'unavailable', '') else None
            self.assignments.observe(now, {self.assignment_point: plugged}, self.assignment_sensors(states))
            self.store_assignments()
        self.apply_car(self.assignments.vehicle(self.assignment_point))

    def apply_car(self, vehicle):
        """Use the charging parameters and SoC sensor of the assigned vehicle.

        A guest or unassigned vehicle has no SoC sensor; it keeps the limits of the
        wallbox's own vehicle. A change starts a new SoC estimate and EOS goal."""
        if vehicle == self.assigned_car:
            return
        profile = self.car_profiles.get(vehicle) if vehicle not in (None, GUEST) else None
        self.config.options.update(profile or guest_profile(self.home_car))
        self.assigned_car = vehicle
        self.soc = self.soc_report = self.soc_time = None
        self.soc_w = 0
        self.range_per_soc = None
        self.soc_missing_since = None
        self.last_soc_publish = None
        self.goal_sync_revision += 1
        self.goal_at = None
        self.vehicle_profile_confirmed = None
        self.last_vehicle_sync = -1000

    def assign_vehicle(self, point, choice, now):
        """Manual choice for a wallbox: a vehicle id, 'guest' or 'auto'."""
        if self.assignments is None:
            raise BackendError('No wallbox configured', reason='invalid_vehicle', fields=('assigned_vehicle',))
        if not isinstance(choice, str):
            raise BackendError('Invalid vehicle choice', reason='invalid_vehicle', fields=('assigned_vehicle',))
        controllers = self.assignment_controllers()
        point = self.assignment_point if point is None else point
        if point not in {app.assignment_point for app in controllers}:
            raise BackendError('Unknown wallbox', reason='invalid_vehicle', fields=('vehicle_id',))
        try:
            self.assignments.choose(point, None if choice == 'auto' else choice, now)
        except ValueError as error:
            raise BackendError('Unknown vehicle', reason='invalid_vehicle', fields=('assigned_vehicle',)) from error
        self.store_assignments()
        for app in controllers:
            app.apply_car(self.assignments.vehicle(app.assignment_point))

    def assignment_controllers(self):
        return (self,)

    def vehicle_capacity(self):
        """The capacity EOS plans with; only sent where several vehicles share wallboxes."""
        if len(self.car_profiles) < 2:
            return None
        return self.config.options.get('capacity_wh')

    def assignment_view(self):
        if self.assignments is None:
            return None
        soc = {'sensor': 'vehicle', 'plugin': 'wallbox', 'none': 'none'}.get(self.soc_mode)
        return {**self.assignments.view(self.assignment_point), 'soc_source': soc,
                'plan_available': self.soc_mode != 'none'}

    def update_soc_mode(self):
        if self.config.options.get('wallbox_type') == 'none':
            self.soc_mode = None
            return
        source = self.source_configuration['sources'].get('car_soc', {}).get('source')
        self.soc_mode = 'none' if source is None else source.get('type', 'sensor')

    def update_soc(self, states, box, now):
        if self.config.options.get("wallbox_type") == "none":
            return False
        if self.soc_mode == 'none':
            # Neither the vehicle nor the wallbox report a SoC: no estimate, no warning.
            self.soc = self.soc_report = self.soc_time = None
            self.soc_w = 0
            self.report_soc_availability(None, now)
            return False
        options = self.input_options
        entity = options["car_soc_entity"]
        raw = reading(states, entity, now, "soc", CAR_SOC_MAX_AGE_S)
        if raw is not None:
            raw *= 100 if options["car_soc_scale"] == "factor" else 1
            raw = raw if 0 <= raw <= 100 else None
        self.report_soc_availability(raw, now)
        report = states.get(entity, {}).get("last_updated") if raw is not None else None
        watts = box.watts or 0
        elapsed = (now - self.soc_time).total_seconds() if self.soc_time else 0
        self.soc = estimate_soc(self.soc, raw, bool(report and report != self.soc_report),
                                box.charging, self.soc_w, watts, elapsed,
                                options["capacity_wh"], options["charging_efficiency"],
                                box.plugged or box.status in {"unknown", "unavailable"})
        self.soc_report = report or self.soc_report
        self.soc_time, self.soc_w = now, watts if box.charging else 0
        return raw is not None and isclose(raw, self.soc if self.soc is not None else -1, abs_tol=0.001)

    def update_range(self, states, now, measured):
        """Read the optional range sensor and learn the range per SoC percent.

        The factor needs a range and a measured (not estimated) SoC of the same
        vehicle; a low SoC would amplify rounding, so it keeps the last factor,
        also the one learned for this vehicle before a restart."""
        if self.config.options.get("wallbox_type") == "none":
            return None
        entity = self.input_options.get("car_range_entity", "")
        vehicle = getattr(self, "assigned_car", None)
        vehicle = vehicle if vehicle != GUEST else None
        if entity and self.range_per_soc is None:
            self.range_per_soc = self.range_factors.get(vehicle)
        raw = reading(states, entity, now, "range", CAR_SOC_MAX_AGE_S) if entity else None
        raw = raw if raw is not None and 0 <= raw <= 5000 else None
        source = self.source_configuration['sources'].get('car_range')
        if source is not None:
            source['value'] = raw
        if raw is not None and measured and self.soc is not None and self.soc >= RANGE_MIN_SOC:
            self.range_per_soc = raw / self.soc
            self.range_factors.learn(vehicle, self.range_per_soc)
        return raw

    def report_soc_availability(self, raw, now):
        # Vehicles may retain the same valid SoC for hours. Warn about an absent
        # or outdated value (CAR_SOC_MAX_AGE_S), not the short power sensor age.
        if raw is not None:
            self.soc_missing_since = None
        elif self.soc_missing_since is None or now < self.soc_missing_since:
            self.soc_missing_since = now
        report = self.source_configuration
        source = report['sources'].get('car_soc')
        if source is None:
            return
        if source['source'] is None:
            # Without a configured SoC source only fast and PV charging are offered.
            for status in ('missing', 'unavailable'):
                report[status] = [key for key in report[status] if key != 'car_soc']
            return
        source['available'] = raw is not None
        source['value'] = raw
        for status in ('missing', 'unavailable'):
            report[status] = [key for key in report[status] if key != 'car_soc']
        if self.soc_missing_since is not None and (now-self.soc_missing_since).total_seconds() > 300:
            status = 'missing' if source['source'] is None else 'unavailable'
            report[status] = sorted([*report[status], 'car_soc'])

    def goal_target(self, now):
        from .charge_plans import selected_goal
        goal = selected_goal(self.config.daily, now, self.config.zone)
        return goal[0] if goal else self.config.daily['target_soc']

    def late_decision(self, now, departure):
        """'off', 'hold' or 'charge' for the selected goal, and its latest start."""
        from .charge_plans import selected_late
        options, daily = self.config.options, self.config.daily
        power = charge_power(self.vehicle_profile[0] if self.vehicle_profile else None,
                             options.get('max_current_a'), self.charge_phases())
        target = self.goal_target(now)
        start = latest_start(self.soc, target, options.get('capacity_wh'), options.get('charging_efficiency'),
                             power, departure)
        late = (selected_late(daily, now, self.config.zone) and not daily['fast']
                and self.vehicle_connected is not False and self.soc_mode != 'none')
        return self.late_charging.decide(late, target, departure, self.soc, start, now), start

    def fallback_decision(self, now, clock, departure, enabled):
        """'off', 'wait' or 'charge' while EOS delivers no vehicle plan for an active goal."""
        options = self.config.options
        since = self.eos_failure_since.get(options.get('vehicle_resource'))
        active = (enabled and not self.config.daily['fast'] and self.vehicle_connected is not False
                  and self.soc_mode != 'none' and self.goal_active(now)
                  and since is not None and (now - since).total_seconds() >= FALLBACK_AFTER_S)
        target = self.goal_target(now)
        if active and self.soc is not None and self.soc < target and self.plan_fallback.needs_prices(clock):
            try:
                rows = self.config.eos.electricity_prices(now, until=departure)
                prices = [(instant(row['time']), instant(row['end']), row['price_ct']) for row in rows]
            except Exception as error:
                # Without prices the fallback charges right away; the cause stays visible.
                _LOGGER.warning('Vehicle plan fallback without prices: %s', type(error).__name__)
                prices = None
            self.plan_fallback.store_prices(prices, clock)
        power = charge_power(self.vehicle_profile[0] if self.vehicle_profile else None,
                             options.get('max_current_a'), self.charge_phases())
        needed = charge_seconds(self.soc, target, options.get('capacity_wh'),
                                options.get('charging_efficiency'), power)
        state = self.plan_fallback.decide(active, self.soc, target, departure, needed, now)
        if state == 'off':
            self.error_details.pop('plan_fallback', None)
        else:
            self.error_details['plan_fallback'] = {'exception': 'PlanFallback', 'reason': state,
                                                   'prices': bool(self.plan_fallback.prices)}
        if state != self.fallback_logged:
            # Only the decision; SoC, target and prices are not logged.
            log = _LOGGER.warning if state != 'off' and self.fallback_logged == 'off' else _LOGGER.info
            log('Vehicle plan fallback: state=%s', state)
            self.fallback_logged = state
        return state

    def charge_phases(self):
        options = self.config.options
        phases = self.live.get('phases') if isinstance(getattr(self, 'live', None), dict) else None
        if vehicle_phases(options) == 1:
            return 1
        return phases if phases in (1, 3) else vehicle_phases(options)

    def goal_active(self, now):
        """Whether an active charge goal with a coming departure applies."""
        from .charge_plans import selected_goal
        return selected_goal(self.config.daily, now, self.config.zone) is not None

    def sync_goal(self, now, clock, departure):
        if self.config.options.get('wallbox_type')=='none':
            return False
        daily = self.config.daily
        ready = (not optional_charger(self.config.wallbox) or
                 self.vehicle_profile is not None and self.vehicle_profile[-1])
        # Goal charging needs a vehicle SoC; without one EOS gets no goal.
        goal = ((self.goal_target(now), departure) if departure and self.vehicle_connected is not False and ready
                and self.soc_mode != 'none' else None)
        if self.external_goal_sync:
            self.goal_sync_ready = True
            return goal is not None and goal == self.goal and self.goal_at is not None
        if (goal != self.goal or self.goal_at is None) and clock - self.last_goal_attempt >= 30:
            self.last_goal_attempt = clock
            try:
                # No schedule means no optimizer-managed EV charging; local PV charging stays independent.
                target, deadline = goal or (0, None)
                self.config.eos.set_vehicle_goal(self.config.options["vehicle_resource"], target, deadline)
                self.goal, self.goal_at = goal, now
                self.errors.pop("goal", None)
            except Exception as error:
                self.record_failure("goal", error)
        return goal is not None and goal == self.goal and self.goal_at is not None

    def eos_measurement_samples(self, battery, box):
        """Validated SoC and power of the battery and the vehicle this controller owns.

        A fleet's vehicle controllers only read the shared battery; its owner sends it.
        """
        opts = self.config.options
        samples = []
        if getattr(self.config.battery, 'meter_only', False) is not True and not self.storage_absent():
            samples += device_samples(opts.get('battery_resource'), soc=battery.soc,
                                      charge_w=battery.charge, discharge_w=battery.discharge)
        if opts.get('wallbox_type') != 'none':
            samples += device_samples(opts.get('vehicle_resource'), soc=self.soc, charge_w=box.watts)
        return samples

    def sync_eos_measurements(self, now, clock, battery, box):
        """EOS plans from the measured SoC; without it EOS assumes 0 %. Failures are a notice only.

        A timeout while EOS calculates is no failure: the values follow when the run ends.
        """
        eos = self.config.eos
        if not callable(getattr(eos, 'put_measurement', None)):
            return
        try:
            done = self.eos_measurements.sync(eos, self.eos_measurement_samples(battery, box), now, clock,
                                              calculating=self.eos_run.busy(now, EOS_RUN_HOLD_S))
        except Exception as error:
            self.record_failure('eos_measurements', error)
        else:
            if done is not None:
                self.errors.pop('eos_measurements', None)

    def update_vehicle(self, box, now, clock):
        connected = box.plugged if box.status not in ('unknown', 'unavailable', '') else (
            False if optional_charger(self.config.wallbox) else None)
        if connected != self.vehicle_connected and (self.vehicle_connected is not None or connected is False):
            self.goal_sync_revision += 1
            self.goal_at = None
        self.vehicle_connected = connected
        if not optional_charger(self.config.wallbox):
            return
        profile = charging_profile(box, self.config.wallbox, self.config.options,
                                   self.config.daily, connected)
        # Keep a valid positive rating when the physical device disappears.
        if profile[0] is None and self.vehicle_profile is not None:
            profile = (*self.vehicle_profile[:2], (0.,), False)
        profile = self.bridge_power_gap(box, connected, profile, clock)
        if profile != self.vehicle_profile:
            self.goal_sync_revision += 1
            self.goal_at = None
        self.vehicle_profile = profile
        if (not self.external_vehicle_sync and
                clock - self.last_vehicle_sync >= (60 if profile == self.vehicle_profile_confirmed else 30)):
            self.last_vehicle_sync = clock
            try:
                capacity = self.vehicle_capacity()
                self.config.eos.set_vehicle_charging_limits(self.config.options['vehicle_resource'], *profile,
                                                            **({'capacity_wh': capacity} if capacity else {}))
            except Exception as error:
                self.record_failure('vehicle_limits', error)
                self.vehicle_profile_confirmed = None
            else:
                if self.vehicle_profile_confirmed != profile:
                    self.vehicle_profile_at = now
                self.vehicle_profile_confirmed = profile
                self.errors.pop('vehicle_limits', None)

    def bridge_power_gap(self, box, connected, profile, clock):
        """Keep an active profile while only the wallbox power reading is missing.

        Without this, one missing power sample marks the vehicle as not ready: its EOS
        goal is cleared and a running plan-based charge waits for a complete replan.
        Only the profile is kept; regulation still issues no charge command without
        a power reading. Bounded by VEHICLE_POWER_GAP_S; changed limits are never hidden.
        """
        previous = self.vehicle_profile
        gap = (box.watts is None and connected is True
               and box.status in ('connected', 'charging', 'wakeup')
               and previous is not None and previous[-1] and profile[:2] == previous[:2])
        if not gap:
            self.vehicle_power_gap_since = None
            return profile
        if self.vehicle_power_gap_since is None:
            self.vehicle_power_gap_since = clock
        return previous if clock - self.vehicle_power_gap_since <= VEHICLE_POWER_GAP_S else profile

    def note_car_pause(self, reason, box):
        """Log why control paused the wallbox, once per change of cause.

        Only fixed cause and mode identifiers are logged, never measurements. Missing
        device data is a warning; regular pauses (no demand, too little surplus) are info.
        """
        if reason == self.car_pause_reason:
            return
        self.car_pause_reason = reason
        daily = self.config.daily
        mode = 'fast' if daily['fast'] else 'pv' if daily['pv'] else 'plan'
        scope = getattr(self.config.wallbox, 'diagnostic_scope', None)
        scope = scope if isinstance(scope, str) else 'plugin/wallbox'
        level = logging.WARNING if reason in PAUSE_WARNINGS else logging.INFO
        _LOGGER.log(level, 'Vehicle charging paused by control: reason=%s mode=%s scope=%s charging=%s',
                    reason, mode, scope, bool(box.charging))

    def note_vehicle_plan(self, plan_ready, order, now):
        """Log the EOS plan decision for the vehicle whenever it changes.

        Shows whether the plan is ready or what it waits for, the planned mode and factor, when
        the current instruction began and when EOS computed the plan; no measurements.
        """
        resource = self.config.options.get('vehicle_resource')
        plan = self.plan_for(resource, now) if resource else None
        generated = plan.get('generated_at') if isinstance(plan, dict) else None
        state = 'ready' if plan_ready else (self.vehicle_planning_state(now) or 'not_planned')
        decision = (state, order.mode if order else None, round(order.factor, 3) if order else None,
                    order.when.isoformat() if order else None, generated if isinstance(generated, str) else None)
        if decision == getattr(self, 'vehicle_plan_logged', None):
            return
        self.vehicle_plan_logged = decision
        _LOGGER.info('Vehicle plan decision: state=%s order=%s factor=%s since=%s plan=%s', *decision)

    def note_car_release(self):
        if self.car_pause_reason is not None:
            _LOGGER.info('Vehicle charging released by control after pause: reason=%s', self.car_pause_reason)
            self.car_pause_reason = None

    def guard_held_wallbox(self, box, live, wanted):
        """Stop a held, released wallbox when fresh values of other devices require it.

        The held reading may be older than the last start, so a commanded power counts as
        released too. A stop ends any storage support, as in normal control. A failed stop
        stays a visible error and is repeated until confirmed, whatever caused it.
        """
        daily = self.config.daily
        if self.pv_support.active and support_floor_reached(
                live.get('battery_soc'), max(daily['battery_min_soc'], daily['battery_pv_min_soc'])):
            self.held_stop = 'battery_support_floor'
        if not box.enabled and not self.commanded_car_w:
            return
        reason = stop_reason(grid=live.get('grid'), grid_limit_w=self.config.options['grid_limit_w'],
                             pending=self.held_stop, vehicle_soc=self.soc, wanted=wanted)
        if reason is None:
            return
        self.held_stop = reason
        self.pv_support.reset()
        self.pv_session = False
        self.note_car_pause(reason, box)
        # The stop is sent even if the held reading still says "off".
        box = replace(box, enabled=True)
        try:
            self.config.wallbox.pause(box)
        except (OSError, ValueError):
            self.errors['wallbox_stop'] = 'StopUnconfirmed'
        else:
            self.release_car(0)
            self.held_stop = None
            self.errors.pop('wallbox_stop', None)

    def stop_idle_wallbox(self, box):
        """Stop a wallbox that must not charge, tolerating an unreachable one.

        An unreachable wallbox (status unknown) cannot be confirmed stopped. Its
        failed stop stays a visible error and is retried every poll, but it no
        longer turns control off; no charge command is issued meanwhile.
        A reachable wallbox that does not confirm the stop remains a control error.
        """
        try:
            self.config.wallbox.pause(box)
        except (OSError, ValueError) as error:
            if box.status not in {"", "unknown", "unavailable"}:
                raise
            self.record_failure('wallbox_stop', error)
            self.stop_unconfirmed = True
        else:
            self.release_car(0)

    def control_vehicle(self, box, live, planned, pv, now, clock, states):
        self.stop_unconfirmed = False
        try:
            self.regulate_car(box, live, planned, pv, now, clock, states)
        except (OSError, ValueError) as error:
            if (isinstance(error, DeviceReadError) and self.control_step != 'battery_support'
                    and self.held_read('wallbox_read', now) is not None):
                # The wallbox could not be read for this command and nothing was sent:
                # its last confirmed command stays in force like on a failed poll.
                return
            if self.control_step == 'battery_support' or not optional_charger(self.config.wallbox):
                raise
            self.pv_session = False
            self.pv_support.reset()
            self.candidate = self.phase_target = None
            self.record_failure('wallbox', error)
            self.note_car_pause('wallbox_error', box)
            if not box.plugged:
                self.errors['wallbox_stop'] = 'StopUnconfirmed'
                return
            try:
                self.config.wallbox.pause(box)
            except (OSError, ValueError):
                self.errors['wallbox_stop'] = 'StopUnconfirmed'
            else:
                self.release_car(0)
                self.errors.pop('wallbox_stop', None)
        else:
            self.errors.pop('wallbox', None)
            if not self.stop_unconfirmed:
                self.errors.pop('wallbox_stop', None)

    def begin_cycle(self, now):
        if self.cycle_at != now:
            self.cycle_at, self.cycle_started = now, monotonic()

    def command_time(self, now):
        """Time of a command in this cycle, at least ``now``: slow devices may have answered before it."""
        if now is None or self.cycle_at is None:
            return now
        return max(now, self.cycle_at + timedelta(seconds=int(monotonic() - self.cycle_started)))

    def tick(self, now, clock):
        """One control cycle, then the exchange with EOS that nothing here waits for."""
        self.control_tick(now, clock)
        self.send_measurements()

    def send_measurements(self):
        """Send the measurements of the last control cycle to EOS."""
        unsent, self.unsent_measurements = self.unsent_measurements, None
        if unsent is not None:
            self.sync_eos_measurements(*unsent)

    def control_tick(self, now, clock):
        self.control_step = "read_inputs"
        self.begin_cycle(now)
        self.unsent_measurements = None
        self.read_hold = set()
        self.vehicle_idle.begin()
        self.error_details.pop(VEHICLE_IDLE, None)
        self.sync_battery_limits(now, clock)
        if not self.external_eos_polling:
            self.update_eos(now, clock)
        states = self.ha.states()
        captured=getattr(states,"captured_at",None)
        if captured is not None and isinstance(captured,datetime) and captured.utcoffset() is not None:
            now=max(now,captured)
        self.errors.pop("ha", None)
        opts, daily = self.config.options, self.config.daily
        self.power_supply = (configured_supply(opts, states, now) if opts.get('backup_mode_entity') else
                             PowerSupplyReading('unknown', None) if self.power_supply is not None else None)
        # A configured status is known before any device read: latch first, so a
        # read failure during an unknown status keeps the remembered intent.
        if opts.get('backup_mode_entity') and requires_pause(self.power_supply, now, opts, states):
            self.backup_paused = True
        battery = self.read_control_input(self.config.battery, states, now, 'battery_read')
        if not opts.get('backup_mode_entity') and battery.power_supply is not None:
            self.power_supply = self.device_supply(battery.power_supply, now)
        if self.storage_absent():
            battery = replace(battery, charge=0, discharge=0)
        self.storage_power.observe(battery.charge, battery.charge_sample)
        # Latch before other reads: a later missing status can never imply grid
        # recovery after backup or an unknown status has been observed.
        if requires_pause(self.power_supply, now, opts, states):
            self.backup_paused = True
        box = self.read_control_input(self.config.wallbox, states, now, 'wallbox_read')
        self.update_assignment(box, states, now)
        opts = self.config.options
        self.wallbox_reading = box
        # With a fresh wallbox reading the normal control decides again.
        if 'wallbox_read' not in self.read_hold:
            self.held_stop = None
        box = vehicle_box(box, self.config.wallbox, opts)
        self.note_car_reading(box)
        self.update_vehicle(box, now, clock)
        opts, states, self.source_configuration = resolve_sources(opts, states,
            ((self.config.battery, battery), (self.config.wallbox, box)), now, eos_prices=self.eos_prices)
        self.input_options = opts
        self.update_soc_mode()
        self.pv_availability.observe(states, opts['pv_entity'], now)
        measured = self.update_soc(states, box, now)
        car_range = self.update_range(states, now, measured)
        live = {key: reading(states, opts[source + "_entity"], now, kind, age)
                for key, source, kind, age in (("solar", "pv", "solar", 45), ("grid", "grid", "power", 45),
                                               ("house_total", "house", "power", 120), ("heat", "heat", "power", 120),
                                               ("price", "price", "price", 3600), ("co2_intensity", "co2", "co2", 7200))}
        live.update(time=now.isoformat(), car=box.watts, battery_soc=battery.soc, car_soc=self.soc,
                    soc_source="vehicle" if measured else "estimate" if self.soc is not None else None,
                    car_status=box.status, car_connected=self.vehicle_connected,
                    car_available=box.status not in ('unknown', 'unavailable', ''),
                    max_phases=box.max_phases, max_charge_power_w=box.max_power_w,
                    effective_charge_power_w=self.vehicle_profile[0] if self.vehicle_profile else None,
                    phases=box.phases, amps=box.amps,
                    battery_charge=battery.charge, battery_discharge=battery.discharge)
        live.update(car_range_view(car_range, self.soc, self.range_per_soc))
        live["heat_load"] = heat_utilization(states,opts,now)
        live["weather"] = weather_display(states,opts,now)
        car_enabled = opts.get("wallbox_type") != "none"
        heat_enabled = bool(opts.get("heat_entity"))
        apply_balance(live, self.consumption.update(live, now, car_enabled=car_enabled, heat_enabled=heat_enabled,
                                                    commanded_car_w=self.commanded_car_w if self.armed else None,
                                                    island=supply_view(self.power_supply, now)['state'] == 'backup'),
                      car_enabled, heat_enabled)
        live["battery"] = (battery.charge - battery.discharge
                           if battery.charge is not None and battery.discharge is not None else None)
        battery_ids=getattr(self.config.battery,"ids",{})
        wallbox_ids=getattr(self.config.wallbox,"ids",{})
        self.display=self.display_values.update(states,live,opts,
            battery_ids if isinstance(battery_ids,Mapping) else {},
            wallbox_ids if isinstance(wallbox_ids,Mapping) else {},now)
        if live['solar'] is None and (retained := self.pv_availability.retained(now)) is not None:
            self.display['solar'] = retained
        times=report_times(states,opts,battery_ids if isinstance(battery_ids,Mapping) else {},
                           wallbox_ids if isinstance(wallbox_ids,Mapping) else {},now)
        self.flow_display=self.flow_alignment.update(live,times,now,car_enabled,heat_enabled,self.display,expected_car_w=self.commanded_car_w if 'vehicle' in self.control_domains() else None,command_at=self.last_write)
        battery_order = self.order_for(opts["battery_resource"], now)
        car_order = self.order_for(opts["vehicle_resource"], now) if car_enabled else None
        live["battery_mode"] = battery_order.mode if battery_order else None
        live["car_mode"] = car_order.mode if car_order else None
        live["car_actual_mode"] = ("NON_EXPORT" if box.charging and self.pv_session
                                   else "CHARGING" if box.charging
                                   else "IDLE" if box.plugged
                                   else "DISCONNECTED" if box.status not in {"unknown", "unavailable", ""} else None)
        departure = next_departure(daily, now, self.config.zone)
        live["departure"] = departure.isoformat() if departure else None
        self.live = live
        # Sent after control (tick): a slow EOS must not delay a stop or age the readings.
        self.unsent_measurements = (now, clock, battery, box)
        minute = int(now.timestamp()) // 60
        if minute != self.last_minute:
            self.history.write(now, live)
            self.last_minute = minute
        self.retry_release(states, now)
        if self.pause_for_backup(states, now, box):
            return
        if not self.armed:
            self.pv_support.reset()
            return
        if self.restore_pending and self.read_hold:
            # Control is not taken over on a held reading; the next valid read decides.
            return
        if self.restore_pending:
            # HA integrations and EOS can become ready after this integration.
            # Keep the remembered switch on but issue no regulation commands until
            # ready. Devices which already report their control state may still
            # hold commands from before an unclean stop, so release them meanwhile.
            battery_reachable, wallbox_reachable, switch_known = self.device_readiness(states, battery, box)
            # Only the enabled areas must be ready; measurements are always needed.
            domains = self.control_domains()
            ready = ((battery_order is not None and battery_reachable if 'battery' in domains else True)
                     and all(live[key] is not None for key in
                             ("solar", "grid", "battery_charge", "battery_discharge"))
                     and ('vehicle' not in domains or (switch_known and (self.vehicle_connected is False or
                          (wallbox_reachable and box.watts is not None
                           and box.phases in (1, 3) and box.amps is not None and box.step and box.maximum)))))
            if not ready:
                if battery_reachable or 'battery' not in self.holding | self.control_domains():
                    self.release_until_ready(states, now, pause_wallbox=wallbox_reachable or not car_enabled)
                return
            self.restore_pending = False
            self.backup_paused = self.backup_pause_applied = False
        self.owned = True
        domains = self.control_domains()
        car_enabled = car_enabled and 'vehicle' in domains
        if not car_enabled:
            self.pv_session = False
        published = (round(self.soc, 4) if self.soc is not None else None, measured)
        if car_enabled and published != self.last_soc_publish:
            self.ha.publish_soc(self.soc, measured)
            self.last_soc_publish = published
        synchronized = self.sync_goal(now, clock, departure) if car_enabled else False
        plan_ready = synchronized and self.vehicle_plan_ready(now)
        if car_enabled:
            self.note_vehicle_plan(plan_ready, car_order, now)
        planned = 0
        maximum_power = plan_power(opts)
        if optional_charger(self.config.wallbox):
            maximum_power = self.vehicle_profile[0] or 0
        if self.vehicle_connected is False:
            maximum_power = 0
        # Without any SoC source the vehicle decides when it is full.
        no_soc = self.soc_mode == 'none'
        if daily["fast"] and (no_soc or self.soc is not None and self.soc < daily["target_soc"]):
            planned = maximum_power
        elif (plan_ready
              and car_order and car_order.mode in {"GRID_SUPPORT_IMPORT", "FORCED_CHARGE"}
              and self.soc is not None and self.soc < self.goal_target(now)):
            # The factor refers to the power EOS planned this vehicle with.
            planned = min(maximum_power, (self.planned_vehicle_w(maximum_power) or maximum_power) * car_order.factor)
        plan_pv = (self.soc is not None and not daily["fast"] and not daily["pv"] and plan_ready
                   and car_order and car_order.mode == "NON_EXPORT" and self.soc < self.goal_target(now))
        pv = (not daily["fast"] and ((daily["pv"] and (no_soc or self.soc is not None and self.soc < daily["pv_target_soc"]))
                                     or bool(plan_pv)))
        late, late_start = self.late_decision(now, departure) if car_enabled else ('off', None)
        if late != self.late_logged:
            # Only the decision; SoC, target and the latest start time are not logged.
            _LOGGER.info('Vehicle late charging decision: state=%s', late)
            self.late_logged = late
        if late == 'charge':
            # The latest start has passed: full power until the goal, with or without an EOS plan.
            planned, plan_pv = maximum_power, False
        elif late == 'hold' and planned > 0:
            # Before the latest start the grid charge waits; PV surplus may still charge.
            planned, plan_pv, pv = 0, True, True
        fallback = self.fallback_decision(now, clock, departure, car_enabled and late == 'off')
        if fallback == 'charge' and planned == 0:
            planned, plan_pv = maximum_power, False
        live['plan_fallback'] = fallback
        live['late_charging'] = {'state': late, 'latest_start': late_start.isoformat() if late_start else None}
        planned, pv = self.hold_plan_decision(car_enabled and (plan_ready or late == 'charge' or fallback != 'off'),
                                              planned, bool(plan_pv),
                                              pv, box, now, clock)
        if not (pv and planned == 0):
            self.pv_session = False
        self.control_step = "wallbox_control"
        # A held wallbox reading keeps the last confirmed wallbox command.
        if car_enabled and 'wallbox_read' not in self.read_hold:
            self.control_vehicle(box, live, planned, pv, now, clock, states)
        if car_enabled and 'wallbox_read' not in self.read_hold:
            self.vehicle_idle.update(box, planned > 0 or pv, clock, self.config.wallbox)
        elif car_enabled:
            self.vehicle_idle.keep()
            self.guard_held_wallbox(box, live, planned > 0 or pv)
        if (reason := self.vehicle_idle.active()) is not None:
            self.error_details[VEHICLE_IDLE] = {'reason': reason}
        increase = self.vehicle_increase(box, now) if car_enabled else 0
        command = battery_command(battery_order, battery.soc,
                                  {**opts, **self.planned_powers(),
                                   "import_reserve_w": self.import_reserve(increase),
                                   "battery_min_soc": daily["battery_min_soc"],
                                   "battery_max_soc": daily["battery_max_soc"]},
                                  daily["battery_pv_support"] and box.charging and self.pv_session,
                                  live["grid"], *self.metered_storage(battery.discharge, battery.charge, live["grid"]))
        command = self.limit_import(command, live["grid"], battery.discharge, battery.charge, increase, now)
        if self.pv_support.active:
            command = BatteryCommand('limits', 0, opts['battery_discharge_w'])
        self.control_step = "battery_control"
        if 'battery' not in domains:
            live["battery_control"] = "auto"
            self.battery_control_mode = None
            self.grid_charge_refused(None)
            return
        if 'battery_read' in self.read_hold and self.battery_control_mode is not None:
            # A held storage reading keeps the last confirmed storage command, within the import limit.
            if not self.held_charge_unsafe(live["grid"]):
                live["battery_control"] = self.battery_control_mode
                return
            command = BatteryCommand('limits')
        if command is None:
            self.battery_call(self.config.battery.release, states)
            self.grid_charge_refused(None)
        else:
            minimum=max(daily['battery_min_soc'],daily['battery_pv_min_soc']) if self.pv_support.active else None
            command = self.battery_dispatch(command, live, minimum)
            command = self.battery_call(self.apply_battery, self.config.battery, command, states)
        live["battery_control"] = self.battery_control_mode = command.mode if command else "auto"

    def apply_battery(self, driver, command, states):
        """Send a storage command and return the one in effect.

        A storage that refuses a grid charge by its own setting (GridChargeUnavailable,
        nothing written) holds its charge instead: no discharge, PV may still charge.
        Control keeps running and shows a warning until a grid charge is accepted or
        no longer planned.
        """
        try:
            driver.apply(command, states)
        except GridChargeUnavailable as error:
            if command.mode != 'grid_charge':
                raise
            command = replace(command, mode='block_discharge', discharge_w=0)
            driver.apply(command, states)
            self.grid_charge_refused(error)
        else:
            self.grid_charge_refused(None)
        return command

    def grid_charge_refused(self, error):
        """Show or clear the warning that the storage refuses a planned grid charge.

        The notice log records its start and end (coordinator.issue_log).
        """
        if error is None:
            self.errors.pop(GRID_CHARGE, None)
            self.error_details.pop(GRID_CHARGE, None)
        else:
            self.record_failure(GRID_CHARGE, error)

    def battery_call(self, action, *args, grid=None):
        """Send a storage command; a failure is remembered so that a brief one is retried.

        ``grid`` is the grid reading the command was decided on, by default the live one.
        """
        # apply_battery(driver, command, states) passes the driver on; a driver method is the action.
        owner = args[0] if action == self.apply_battery and args else getattr(action, '__self__', None)
        if getattr(owner, 'meter_only', False) is True:
            return action(*args)  # One vehicle of a fleet: the fleet commands the shared storage.
        command = next((arg for arg in args if isinstance(arg, BatteryCommand)), None)
        before = self.storage_power.state()
        sent = (self.command_time(self.cycle_at), self.grid_sample(), self.live.get('battery_charge'),
                self.live.get('battery_discharge'), self.live.get('grid') if grid is None else grid)
        self.storage_power.sending(command, *sent)
        self.failed_command = None
        try:
            result = action(*args)
        except Exception as error:
            self.failed_command = error
            raise
        effective = result if isinstance(result, BatteryCommand) else command
        if command is not None and effective is not command and effective.mode != command.mode:
            # apply_battery held instead of a refused grid charge, of which nothing was written:
            # neither its import nor the hold time of a change counts, the held command does.
            self.storage_power.withdraw(before)
            self.storage_power.sending(effective, *sent)
        self.storage_power.confirmed(effective, self.command_time(self.cycle_at))
        self.command_retry_since = None
        return result

    def retry_command(self, error, clock):
        """Keep control on while a storage command briefly lacks its confirmation.

        Only a timeout, lost connection or late read-back of the storage command of
        this cycle counts, and only for COMMAND_RETRY_S. The next cycle sends the
        command again and its read-back confirms a setting the device applied late.
        Anything else, or a longer failure, switches control off or pauses it as before.
        """
        if error is not self.failed_command or not self.armed or not brief_device_failure(error):
            self.command_retry_since = None
            return False
        if self.command_retry_since is None:
            self.command_retry_since = clock
        if clock - self.command_retry_since >= COMMAND_RETRY_S:
            self.command_retry_since = None
            return False
        return True

    def regulate_car(self, box, live, planned, pv, now, clock, states):
        daily, opts, driver = self.config.daily, self.input_options, self.config.wallbox
        voltage = box.nominal_voltage or 230
        minimum_power = 6 * voltage
        fixed = fixed_phases(box, driver, daily)
        support_phases = 1 if daily['phase_auto'] and driver.features.phase_switching else fixed or box.phases
        support_minimum = minimum_power * (support_phases or 3)
        values = [live.get(key) for key in ('solar','grid','battery_charge','battery_discharge')]
        valid = (all(value is not None for value in values) and box.watts is not None
                 and box.plugged and box.phases in (1,3) and box.amps is not None
                 and box.step is not None and box.maximum is not None
                 and (not optional_charger(driver) or
                      self.vehicle_profile is not None and self.vehicle_profile[-1]))
        pv_balance = (box.watts - live['grid'] - live['battery_discharge']
                      + live['battery_charge']) if valid else None
        balance = pv_balance - daily['reserve_w'] if valid else None
        surplus = min(max(0, live['solar']), balance) if valid else None
        battery_driver = getattr(self, 'support_driver', getattr(self.config,'battery',None))
        features = getattr(battery_driver, 'features', None)
        support_floor = max(daily['battery_min_soc'],daily['battery_pv_min_soc'])
        # PV support and its SoC floor need storage control.
        battery_control = 'battery' in self.control_domains()
        floor_stop = (battery_control and daily['battery_pv_start'] and pv and planned == 0 and box.enabled
                      and (live.get('battery_soc') is None or live['battery_soc'] <= support_floor)
                      and (balance is None or balance < box.watts))
        was_supported = self.pv_support.session
        supported = self.pv_support.update(
            enabled=battery_control and daily['battery_pv_start'] and daily['battery_pv_support'],
            eligible=bool(pv and planned == 0 and valid and
                          getattr(features,'charge_limit',False) is True and
                          getattr(features,'discharge_limit',False) is True),
            soc=live.get('battery_soc'), floor=support_floor,
            wait=daily['battery_pv_wait_s'], clock=clock, surplus=surplus,
            minimum=support_minimum, required=support_minimum-balance if valid else 0,
            capacity=opts.get('battery_discharge_w',0), grid=live.get('grid'),
            threshold=daily['battery_pv_surplus_w'], pv_balance=pv_balance,
            running=box.charging and self.pv_session)
        live['car_battery_support'] = supported
        if supported:
            # Confirm self-consumption discharge and block battery charging before
            # enabling the EV. Never force discharge/export into the grid.
            self.control_step = 'battery_support'
            try:
                battery_driver.apply(self.battery_dispatch(
                    BatteryCommand('limits',0,opts['battery_discharge_w']),live,support_floor),states)
            except Exception:
                self.pv_support.reset()
                live['car_battery_support'] = False
                try:
                    driver.pause(box)
                except Exception:
                    self.errors['wallbox_stop'] = 'StopUnconfirmed'
                else:
                    self.release_car(0)
                raise
            self.control_step = 'wallbox_control'
        elif floor_stop or (was_supported and (not pv or surplus is None or surplus < support_minimum)):
            self.note_car_pause('battery_support_floor' if floor_stop else 'battery_support_ended', box)
            driver.pause(box)
            self.release_car(0)
            self.pv_session = False
            self.candidate = self.phase_target = None
            return
        if (not box.plugged or box.phases is None or box.amps is None or not box.step or not box.maximum
                or box.watts is None or live["grid"] is None or live["battery_discharge"] is None
                or (pv and live["solar"] is None) or (not pv and planned <= 0)):
            self.note_car_pause('vehicle_unplugged' if not box.plugged else
                                'wallbox_phases_missing' if box.phases is None else
                                'wallbox_current_missing' if box.amps is None else
                                'wallbox_limits_missing' if not box.step or not box.maximum else
                                'wallbox_power_missing' if box.watts is None else
                                'grid_missing' if live['grid'] is None else
                                'battery_discharge_missing' if live['battery_discharge'] is None else
                                'solar_missing' if pv and live['solar'] is None else 'no_charge_demand', box)
            self.stop_idle_wallbox(box)
            self.pv_session = False
            self.candidate = self.phase_target = None
            return
        grid, discharge = live["grid"], max(0, live["battery_discharge"])
        sample = self.grid_sample()
        limit = (self.vehicle_profile[0] or 0) if optional_charger(driver) else VEHICLE_MAX_W
        # Only what the grid reading contains is free again; storage charging under way is not.
        importable = (self.metered_car(box, sample) + self.import_limit() - grid - 100
                      - self.storage_increase(live.get('battery_charge'), now, grid))
        hard = min(limit, max(0, importable - self.storage_power.metered_discharge(discharge, sample)))
        if supported:
            # The storage may go on discharging, but it follows a start only after a while.
            hard = min(limit, max(0, min(importable, box.watts-grid+live['battery_charge']
                                         +opts['battery_discharge_w']-discharge-daily['reserve_w'])))
        if self.last_write is not None and grid<=opts["grid_limit_w"]:
            meter=states.get(opts["grid_entity"],{})
            grid_report=instant(meter.get("last_reported") or meter.get("last_updated"))
            elapsed=(now-self.last_write).total_seconds()
            new_reports=(grid_report is not None and grid_report>self.last_write
                         and box.sample is not None and box.sample>self.last_write)
            # Only the closed-loop PV correction needs a post-command power sample.
            # EOS supplies an absolute target; unchanged wallbox readings must not
            # prevent a later scheduled increase or reduction from being applied.
            awaiting_feedback = pv and planned == 0 and not new_reports
            if elapsed<daily["regulation_interval_s"] or awaiting_feedback:
                if awaiting_feedback and elapsed>=opts.get("command_settle_s",60):
                    self.note_car_pause('measurement_feedback_timeout', box)
                    driver.pause(box)
                    self.release_car(0)
                    self.pv_session=False
                    self.pv_support.reset()
                    live['car_battery_support'] = False
                live["car_control"]="waiting_measurements"
                return

        solar_only = pv and planned == 0
        relative = solar_only and box.charging
        surplus = (pv_budget(max(0, live["solar"]), grid, box.watts if box.enabled else 0,
                             discharge, daily["reserve_w"], box.phases if relative else None,
                             box.amps if relative else None, voltage) if pv else 0)
        desired = min(hard, max(planned, surplus))
        if supported:
            desired = min(hard, max(desired, support_minimum))
        nearest = pv and surplus > planned and box.charging and daily["reserve_w"] == 0 and box.step <= 0.1
        maximum = min(opts["max_current_a"], box.maximum)
        phase = box.phases
        if not getattr(getattr(driver,"features",None),"phase_switching",True):
            self.phase_target = None
        if supported:
            phase = support_phases
        elif daily["phase_auto"] and getattr(getattr(driver,"features",None),"phase_switching",True):
            if self.phase_target is not None:
                # Revalidate after opening the relay because export can have changed.
                phase = self.phase_target if desired >= minimum_power * self.phase_target else box.phases
            elif not box.enabled:
                phase = 3 if desired >= 3 * minimum_power + 150 else 1 if desired >= minimum_power + 150 else box.phases
            elif phase == 3 and desired < 3 * minimum_power and desired >= minimum_power:
                phase = 1
            elif phase == 1 and desired >= 3 * minimum_power + 150 and (not solar_only or box.amps >= maximum - 0.05):
                phase = 3
        elif fixed is not None:
            # Automatic selection is off and the user fixed the phases for this wallbox.
            phase = fixed
        if vehicle_phases(opts) == 1:
            # A single-phase vehicle never gains from three phases; keep the wallbox on one.
            phase = 1
        if getattr(getattr(driver, "features", None), "fixed_current", False) is True:
            # On/off charger (e.g. a switched socket): only its full power or nothing. Surplus
            # charging needs the whole power; a planned grid charge at least half of it. The
            # charger ignores any lower limit, so a configured maximum below it keeps it off.
            full = box.maximum * phase * voltage
            wanted = desired >= full if solar_only else max(planned, desired) >= full / 2
            amps = box.maximum if wanted and hard >= full and opts["max_current_a"] >= box.maximum else None
        else:
            amps = current_for_power(desired, phase, box.step, maximum, nearest and phase == box.phases, hard, voltage)
        transition = (phase, amps is not None)
        if (not supported and not box.enabled and pv and planned == 0 and desired < (minimum_power * phase + 150)
                and self.phase_target is None):
            amps = None
            transition = (phase, False)
        if self.phase_target is None and (phase != box.phases or amps is None or (not box.enabled and solar_only)):
            if self.candidate is None or self.candidate[0] != transition:
                self.candidate = (transition, clock)
            if not supported and clock - self.candidate[1] < opts["phase_wait_s"] and pv and hard >= minimum_power * box.phases:
                return
        else:
            self.candidate = None
        if amps is None:
            self.note_car_pause('below_minimum_power', box)
            driver.pause(box)
            self.release_car(0)
            self.pv_session = False
            self.phase_target = None
            return
        if phase != box.phases or self.phase_target is not None:
            self.phase_target = phase
            self.pv_session = False
            if not driver.phase(phase, box):
                return
            self.phase_target = None
        if not box.enabled or abs(box.amps - amps) >= 0.05:
            released = amps*phase*voltage
            before = self.metered_car(box, sample)
            reserved = (self.commanded_car_w, self.car_before_w, self.last_write, self.car_reduced_at, self.car_reduced_w)
            if released > (self.commanded_car_w or 0):
                # Reserved before it is sent: without an answer the start may still have arrived.
                self.release_car(released, before, self.command_time(now))
            try:
                driver.charge(amps, reported_box(box, self.wallbox_reading, driver, self.config.options))
            except DeviceReadError:
                # Nothing was sent (SDK contract): the previous command stays in force.
                (self.commanded_car_w, self.car_before_w, self.last_write,
                 self.car_reduced_at, self.car_reduced_w) = reserved
                raise
            self.note_car_release()
            self.release_car(released, before, self.command_time(now))
        elif callable(getattr(driver, "hold", None)):
            # The release stays unchanged; a driver may restart a vehicle that stopped by itself.
            restarts = driver.restarts
            try:
                driver.hold(amps, reported_box(box, self.wallbox_reading, driver, self.config.options))
            finally:
                if driver.restarts != restarts:
                    # The vehicle may draw its full power again, even if the restart failed:
                    # reserved like a new release (see WallboxDriver.restarts).
                    self.release_car(amps*phase*voltage, self.metered_car(box, sample), self.command_time(now))
            self.note_car_release()
        self.pv_session = solar_only
        live["car_control"] = 'pv_battery' if supported else "pv_only" if solar_only else "eos_pv" if pv else "grid_charge"

    def battery_dispatch(self, command, live, minimum=None):
        # Single-device plugins can ignore this optional context; grouped storage
        # needs individual SoC guards and one common charge/discharge direction.
        driver=getattr(self.config.battery,'driver',self.config.battery)
        if (getattr(driver,'requires_dispatch_context',False) is not True
                and getattr(driver,'uses_dispatch_context',False) is not True):
            return command
        values = [live.get(key) for key in ('grid','battery_discharge','battery_charge')]
        demand = values[0]+values[1]-values[2] if all(value is not None for value in values) else None
        required=self.pv_support.required_w if self.pv_support.active else 0
        return replace(command, min_soc=self.config.daily['battery_min_soc'] if minimum is None else minimum,
                       max_soc=self.config.daily['battery_max_soc'], net_demand_w=demand,
                       required_discharge_w=required)

    def pause_for_connection(self, error, clock):
        """Pause instead of switching control off when a device is only unreachable.

        True while control was active and the outage is short enough to resume on its own;
        False for any other failure, which keeps switching control off as before.
        """
        pause = self.connection_pause
        if not connection_lost(error) or (pause is None and not self.armed):
            self.connection_pause = None
            return False
        if pause is None:
            # Only the areas that were controlled are taken back.
            pause = self.connection_pause = {'scope': dict(self.scope), 'since': clock}
        elif clock - pause['since'] >= CONNECTION_GIVE_UP_S:
            self.connection_pause = None
            return False
        pause['retry'] = clock + CONNECTION_RETRY_S
        return True

    def resume_after_connection(self, clock):
        """Take control back after a paused outage. Like a manual takeover, the restart
        waits for valid readings and an EOS plan; a still unreachable device pauses again."""
        pause = self.connection_pause
        if pause is None or self.armed or clock < pause.get('retry', clock):
            return False
        scope = {domain: bool(pause['scope'].get(domain)) and self.controllable(domain) for domain in DOMAINS}
        if not any(scope.values()):
            self.connection_pause = None
            return False
        self.scope = scope
        self.restore_pending = True
        return True

    def connection_restored(self):
        """A control cycle after a resume succeeded: the outage is over."""
        if self.connection_pause is None or not self.armed:
            return False
        self.connection_pause = None
        return True

    def hold_plan_decision(self, plan_based, planned, plan_pv, pv, box, now, clock):
        """Keep a running plan-based charge while EOS replans after changed inputs.

        Returns the planned power and PV flag for this cycle. Only a decision from the
        previous plan-based cycle is held, only while the wallbox is released, the
        vehicle is connected and below its goal, and at most PLAN_HOLD_S. Fast
        charging and an explicit end of it are never held.
        """
        daily = self.config.daily
        if plan_based and not daily["fast"]:
            self.plan_decision = (planned, plan_pv, clock)
            self.end_plan_hold('plan_ready')
            return planned, pv
        resource = self.config.options.get('vehicle_resource')
        # EOS has delivered nothing usable beyond the outage allowance: unless it is known to
        # calculate, that is no replanning.
        expired = (resource in self.eos_failure_since and self.plan_for(resource, now) is None
                   and not self.eos_run.busy(now, PLAN_HOLD_S))
        waiting = (not daily["fast"] and self.vehicle_connected is not False and not expired
                   and self.vehicle_planning_state(now) is not None)
        decision = self.plan_decision
        if not waiting or decision is None or not (decision[0] > 0 or decision[1]) or not box.enabled:
            self.plan_decision = None if not waiting else decision
            self.end_plan_hold('ended')
            return planned, pv
        if self.plan_hold_since is None:
            if clock - decision[2] > PLAN_DECISION_MAX_AGE_S:
                self.plan_decision = None
                return planned, pv
            self.plan_hold_since = clock
            _LOGGER.info('Vehicle charging continues with the previous EOS plan while EOS replans')
        if clock - self.plan_hold_since > PLAN_HOLD_S:
            self.plan_decision = None
            self.end_plan_hold('timeout')
            return planned, pv
        return max(planned, decision[0]), pv or decision[1]

    def end_plan_hold(self, reason):
        if self.plan_hold_since is not None:
            self.plan_hold_since = None
            _LOGGER.info('Vehicle plan hold ended: %s', reason)

    def record_failure(self, area, error):
        self.errors[area] = type(error).__name__
        self.error_details[area] = failure_details(error)

    def vehicle_plan_ready(self, now):
        """Only use a generation sufficiently newer than confirmed EV inputs."""
        if self.config.options.get('wallbox_type')=='none':
            return False
        if self.goal_at is None or (optional_charger(self.config.wallbox) and
                (self.vehicle_profile is None or self.vehicle_profile != self.vehicle_profile_confirmed)):
            return False
        plan = self.plan_for(self.config.options["vehicle_resource"], now)
        generated = instant(plan.get("generated_at")) if isinstance(plan, dict) else None
        return bool(generated and
                    (generated - max(self.goal_at, self.vehicle_profile_at or self.goal_at)).total_seconds() >= 120)

    def vehicle_planning_state(self, now):
        """Describe normal synchronization separately from API failures."""
        daily = self.config.daily
        if ('vehicle' not in self.control_domains() or self.config.options.get("wallbox_type") == "none"
                or daily["fast"] or self.vehicle_connected is False or self.soc_mode == 'none'
                or (self.vehicle_profile is not None and not self.vehicle_profile[-1])
                or (self.soc is not None and self.soc >= self.goal_target(now))):
            return None
        departure = next_departure(daily, now, self.config.zone)
        if departure is None:
            return None
        if self.goal != (self.goal_target(now), departure) or self.goal_at is None:
            return "goal_pending"
        if optional_charger(self.config.wallbox) and (self.vehicle_profile is None or
                self.vehicle_profile != self.vehicle_profile_confirmed):
            return "limits_pending"
        return None if self.vehicle_plan_ready(now) else "plan_pending"

    def snapshot(self, now, *, pv_share=1):
        from .charge_plans import plan_view
        with self.lock:
            # A pending background retry must not delay the warning threshold.
            self.report_forecast_availability(now)
            opts = self.input_options
            absent = self.storage_absent()
            if absent:
                # Without storage any valid plan of a vehicle counts, also while none is plugged in.
                plans = [self.plan_for(resource, now) for resource in self.eos_resources()] or [self.plan]
                plan = max((item for item in plans if plan_valid(item, now)),
                           key=lambda item: instant(item["generated_at"]), default=None)
            else:
                plan = self.plan_for(opts["battery_resource"],now)
            generated = instant(plan.get("generated_at")) if isinstance(plan, dict) else None
            current = bool(generated and (absent or self.order_for(opts["battery_resource"],now) is not None))
            vehicle_resource=opts.get('vehicle_resource') if opts.get('wallbox_type')!='none' else None
            forecast=vehicle_forecast(self.forecast,self.forecast_vehicle_resource,vehicle_resource) if current else []
            projection = 'unavailable'
            charge_limits = None
            if vehicle_resource:
                phases = self.live.get('phases')
                auto = (self.config.daily['phase_auto'] and vehicle_phases(self.config.options) == 3 and
                        getattr(getattr(self.config.wallbox, 'features', None), 'phase_switching', False) is True)
                if vehicle_phases(self.config.options) == 1 and phases in (1, 3):
                    phases = 1
                maximum = self.vehicle_profile[0] if self.vehicle_profile else (
                    self.config.options.get('max_current_a', 0) * 230 * phases if phases in (1, 3) else 0)
                minimum = self.vehicle_profile[1] if self.vehicle_profile else 6 * 230 * (1 if auto else phases or 0)
                forecast, projection = projected_vehicle_soc(forecast, other_vehicles(self.forecast, vehicle_resource), now, self.live.get('car_soc'),
                    {**self.config.options, **self.config.daily}, connected=self.vehicle_connected,
                    maximum_w=maximum or 0, minimum_w=minimum or 0, pv_share=pv_share,
                    foreign_vehicle=self.forecast_vehicle_resource != vehicle_resource,
                    controlled='vehicle' in self.control_domains())
                # Display-only inputs for the charge plan view; control keeps its own limits.
                charge_limits = {"capacity_wh": opts.get("capacity_wh"), "efficiency": opts.get("charging_efficiency"),
                                 "maximum_w": maximum or None, "max_current_a": opts.get("max_current_a"),
                                 "phases": None if auto else phases}
            driver=getattr(self.config.battery,'driver',self.config.battery)
            plugin_reads={kind:getattr(value,'telemetry_status',[]) for kind,value in
                          (('battery',driver),('wallbox',self.config.wallbox))}
            group=getattr(driver,'site_summary',None)
            plan_end = (instant(plan.get("valid_until")) or (instant(plan.get("valid_from")) or generated)
                        + timedelta(hours=24)) if current else None
            return {"power_supply": supply_view(self.power_supply, now),
                    "charge_plan_view": plan_view(self.config.daily, now, self.config.zone),
                    "eos_run": self.eos_run_state(now),
                    "vehicle_forecast_source": projection,
                    "charge_target_soc": self.goal_target(now),
                    "charge_goal_active": self.goal_active(now),
                    "charge_limits": charge_limits,
                    "charge_departure": departure.isoformat() if (departure := next_departure(self.config.daily, now, self.config.zone)) else None,
                    "plan_generated_at": generated.isoformat() if current else None,
                    "source_configuration":self.pv_availability.decorate(deepcopy(self.source_configuration), now),
                    "plugin_read_issues":{key:deepcopy(value) if isinstance(value,list) else [] for key,value in plugin_reads.items()},
                    "battery_group":deepcopy(group) if isinstance(group,dict) else None,
                    "pv_battery_support": {"active":self.pv_support.active,
                        "session":self.pv_support.session,
                        "required_w":self.pv_support.required_w},
                    "vehicle_limits": {"profile":self.vehicle_profile,
                        "confirmed":self.vehicle_profile is not None and self.vehicle_profile == self.vehicle_profile_confirmed},
                    "vehicle_planning": self.vehicle_planning_state(now),
                    "assignment": self.assignment_view(),
                    "vehicle_plan_hold": self.plan_hold_since is not None,
                    "power_reference":power_references(opts,self.live,getattr(self.config.wallbox,"features",None)),
                    "heat_load_configured":bool(opts.get("heat_load_entity")), "live": dict(self.live), "display": dict(self.display), "flow_display": dict(self.flow_display), "settings": dict(self.config.daily),
                    "battery_limits": {
                        "managed": self.battery_sync_managed(),
                        "confirmed": self.battery_limits_confirmed == self.battery_limits_request(),
                        "confirmed_at": self.battery_limits_confirmed_at.isoformat()
                            if self.battery_limits_confirmed_at else None},
                    "control_waiting": self.armed and self.restore_pending,
                    "control_paused": self.backup_paused,
                    "armed": self.armed, "release_pending": bool(self.holding - self.control_domains()),
                    "control": self.control_view(),
                    "eos_measurements": self.eos_measurements.diagnostics(),
                    "eos_cache": {resource:{"remaining_s":max(0,300-(now-failed).total_seconds())} for resource,failed in self.eos_failure_since.items() if resource in self.resource_plans and (now-failed).total_seconds()<300 and self.order_for(resource,now) is not None},
                    "errors": self.visible_errors(now), "error_details": dict(self.error_details), "last_failure": self.last_failure, "zone": opts["timezone"],
                    "features": {"car": opts.get("wallbox_type") != "none", "heat": bool(opts.get("heat_entity"))},
                    "vehicle_name": opts.get("vehicle_name", "E-Auto").strip(),
                    "plugins": {"battery":describe(self.config.battery),"wallbox":describe(self.config.wallbox)},
                    "influx_configured": bool(self.config.influx.url),
                    "forecast": forecast, "pv_daily_forecast": daily_pv_forecast(self.forecast if current else [], now, opts["timezone"]), "plan_end": plan_end.isoformat() if plan_end else None,
                    "plan": {key: [{"time": item.when.isoformat(), "mode": item.mode, "factor": item.factor}
                                   for item in plan_series(self.plan_for(opts[resource],now), opts[resource])]
                             if (key != "car" or opts.get("wallbox_type") != "none") and self.order_for(opts[resource],now) is not None else [] for key, resource in (("battery", "battery_resource"),
                                                                        ("car", "vehicle_resource"))}}
