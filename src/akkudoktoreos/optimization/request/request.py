"""Planning request: configuration, measurements and forecasts become a planning task.

``PlanningRequest.resolve`` reads the configured devices, the measurements and the forecast
providers and returns a ``PlanningTask``: the ``PlanningProblem`` with the objective and search
settings that belong to it. Runtime values (state of charge, forecast series) may replace what
would be read; everything else comes from the configuration.

"""

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Optional, Sequence

import numpy as np
from loguru import logger
from pydantic import ConfigDict, Field

from akkudoktoreos.core.coreabc import (
    ConfigMixin,
    MeasurementMixin,
    PredictionMixin,
    get_ems,
)
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.devices.appliancescheduling import estimate_daily_load
from akkudoktoreos.devices.models.inverter import (
    ac_charge_factor,
    pack_inverters,
    reference_dc_to_ac_efficiency,
    solve_ac_for_charge_dc_energy,
)
from akkudoktoreos.optimization.kernel.problem import (
    GridConnection,
    Plan,
    PlanningProblem,
)
from akkudoktoreos.optimization.kernel.simulate import simulate
from akkudoktoreos.optimization.objective import (
    ObjectiveSettings,
    TerminalValueSettings,
    ThermalObjectiveSettings,
)
from akkudoktoreos.optimization.request.devices import DeviceResolver, ElectricDevices
from akkudoktoreos.optimization.request.grid import (
    Forecasts,
    TimeGrid,
    build_time_grid,
    read_series,
    slice_forecasts,
)
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.request.thermal import (
    ThermalDeviceInfo,
    ThermalResolver,
)
from akkudoktoreos.optimization.reserve import (
    PlanningFloor,
    auto_reserve_value,
    refill_groups,
)
from akkudoktoreos.optimization.search.actions import export_possible
from akkudoktoreos.optimization.search.settings import (
    ApplianceSchedule,
    SearchSettings,
    SearchSpace,
)
from akkudoktoreos.optimization.searchsettings import SearchEffort
from akkudoktoreos.optimization.solutionmodel import PlanningWarning
from akkudoktoreos.optimization.terminalvalue import trailing_window
from akkudoktoreos.prediction.presence import PresenceAbsence

# Effort levels of the search: transitions per single device planning and passes over the devices.
EFFORT_DP_TRANSITIONS = {
    SearchEffort.LOW: 10_000,
    SearchEffort.NORMAL: 30_000,
    SearchEffort.HIGH: 100_000,
}
EFFORT_MAX_PASSES = {SearchEffort.LOW: 4, SearchEffort.NORMAL: 8, SearchEffort.HIGH: 12}


class RuntimeForecasts(PydanticBaseModel):
    """External series from local midnight on the optimization grid, in slot Wh and EUR per Wh.

    The grid interval is configured in the optimization settings. Omitted series are read from
    the configured providers, preserving their raw coverage.
    """

    model_config = ConfigDict(extra="forbid")

    pv_forecast_wh: Optional[list[float]] = None
    total_load: Optional[list[float]] = None
    electricity_price_per_wh: Optional[list[float]] = None
    feed_in_tariff_per_wh: Optional[list[float]] = None


class BlockedInterval(PydanticBaseModel):
    """A period in which a heat source must not run (a block by the user or the grid operator).

    A time without timezone is local time of the configured location (``general.timezone``).
    """

    model_config = ConfigDict(extra="forbid")

    start: datetime
    end: datetime


class PlanningRequest(ConfigMixin, MeasurementMixin, PredictionMixin, PydanticBaseModel):
    """Supply observations while hardware, tariffs and scheduling remain in the configuration.

    An explicit SoC takes precedence over a fresh measurement. Without a usable measurement a
    storage starts at 0 % and a warning says so.
    """

    model_config = ConfigDict(extra="forbid")

    soc: dict[str, Annotated[float, Field(ge=0, le=100)]] = Field(default_factory=dict)
    forecasts: RuntimeForecasts = Field(default_factory=RuntimeForecasts)
    vehicle_available: dict[str, list[bool]] = Field(
        default_factory=dict,
        description=(
            "Per vehicle id whether it is plugged in, one value per slot from the run on. "
            "A vehicle without an entry is plugged in all the time."
        ),
    )

    heat_source_blocks: dict[str, list[BlockedInterval]] = Field(
        default_factory=dict,
        description=(
            "Per heat source id the periods in which it must not run. A slot that overlaps "
            "a period is blocked."
        ),
    )
    absences: list[PresenceAbsence] = Field(
        default_factory=list,
        description=(
            "Reported absences of this run, added to presence.absences of the configuration "
            "for the presence forecast of the thermal zones."
        ),
    )

    async def resolve(self) -> PlanningTask:
        """Resolve the planning task inside the EMS lock, after its slot start has been set.

        Raises:
            ValueError: For incomplete or inconsistent configuration, devices, forecasts or
                measurements; the message names the cause.
        """
        config = self.config
        if (reason := config.planning_block()) is not None:
            raise ValueError(reason)
        config.validate_optimization_horizons()
        ems = get_ems()
        settings = config.optimization
        grid = build_time_grid(
            interval_seconds=settings.interval_sec,
            horizon_hours=settings.horizon_hours,
            tail_horizon_hours=settings.tail_horizon_hours,
            prediction_hours=config.prediction.hours,
            start=ems.start_datetime,
            observation=ems.observation_datetime,
        )
        forecasts, forecast_warnings = await self._forecasts(grid)
        devices = await DeviceResolver(
            grid,
            dict(self.soc),
            self.vehicle_available,
            settings.measurement_max_age_seconds,
            import_price_per_wh=forecasts.price_per_wh,
        ).resolve()
        thermal, warnings = await ThermalResolver(
            grid, self.heat_source_blocks, self.absences
        ).resolve_available()
        problem = self._problem(grid, devices, forecasts, thermal)
        search = self._search(devices)
        objective = self._objective(grid, devices, forecasts, thermal, problem, search)
        return PlanningTask(
            problem=problem,
            objective=objective,
            search=search,
            space=SearchSpace(
                tuple(
                    ApplianceSchedule(
                        tuple(np.asarray(run.allowed_starts, dtype=np.int64) for run in item.runs)
                        or (np.zeros(0, dtype=np.int64),),
                        item.separation.slots,
                        item.separation.after_now,
                    )
                    for item in devices.appliance_inputs
                )
            ),
            grid=grid,
            forecasts=forecasts,
            battery_ids=tuple(devices.battery_ids),
            vehicle_ids=tuple(devices.vehicle_ids),
            inverter_ids=tuple(devices.inverter_ids),
            appliance_ids=tuple(devices.appliance_ids),
            appliance_pinned_end_slots=tuple(
                item.model.pinned_end_slot for item in devices.appliance_inputs
            ),
            thermal=tuple(thermal),
            appliance_inputs=tuple(devices.appliance_inputs),
            warnings=tuple(forecast_warnings) + tuple(devices.warnings) + tuple(warnings),
        )

    async def _forecasts(self, grid: TimeGrid) -> tuple[Forecasts, list[PlanningWarning]]:
        """Read or take the four forecast series and cut them to the grid.

        The providers are updated once if a series is read. A failing provider does not stop
        the planning (#1696): it plans with the data held and notes the failure; series that
        still miss values in the control horizon stop it in ``slice_forecasts``.
        """
        supplied = self.forecasts
        given = (
            supplied.pv_forecast_wh,
            supplied.total_load,
            supplied.electricity_price_per_wh,
            supplied.feed_in_tariff_per_wh,
        )
        warnings: list[PlanningWarning] = []
        if any(values is None for values in given):
            try:
                await self.prediction.update_data()
            except Exception as e:
                cause = str(e).splitlines()[0] if str(e) else type(e).__name__
                logger.warning(f"Prediction update failed, planning with the data held: {cause}")
                warnings.append(
                    PlanningWarning(
                        code="prediction_update_failed",
                        message=f"The predictions could not be updated; planned with the data "
                        f"held. {cause}",
                    )
                )

        async def series(
            values: Optional[list[float]], key: str, energy: bool = False
        ) -> np.ndarray:
            return await read_series(self.prediction, grid, key, energy=energy, supplied=values)

        pv = await series(supplied.pv_forecast_wh, "pvforecast_ac_power", energy=True)
        load = await series(supplied.total_load, "loadforecast_power_w", energy=True)
        prices = await series(supplied.electricity_price_per_wh, "elecprice_marketprice_wh")
        tariffs = await series(supplied.feed_in_tariff_per_wh, "feed_in_tariff_wh")
        return slice_forecasts(grid, pv, load, prices, tariffs), warnings

    def _problem(
        self,
        grid: TimeGrid,
        devices: ElectricDevices,
        forecasts: Forecasts,
        thermal: list[ThermalDeviceInfo],
    ) -> PlanningProblem:
        """Assemble the planning problem; slot 0 of PV and load is reduced to the part ahead."""
        control = forecasts.control_slots
        fraction = grid.first_slot_fraction
        pv = forecasts.pv_wh[:control].copy()
        load = forecasts.load_wh[:control].copy()
        if fraction < 1.0:
            pv[0] *= fraction
            load[0] *= fraction
        limits = self.config.devices.grid_connection
        return PlanningProblem(
            slot_duration_h=grid.slot_duration_h,
            pv_wh=pv,
            load_wh=load,
            import_price_per_wh=forecasts.price_per_wh[:control],
            feed_in_tariff_per_wh=forecasts.tariff_per_wh[:control],
            batteries=tuple(devices.batteries),
            vehicles=tuple(devices.vehicles),
            inverters=tuple(devices.inverters),
            appliances=tuple(devices.appliances),
            appliance_cycles=tuple(max(len(item.runs), 1) for item in devices.appliance_inputs),
            thermal=tuple(info.params for info in thermal),
            grid=GridConnection(limits.import_limit_w, limits.export_limit_w),
            first_slot_fraction=fraction,
            direct_marketing=bool(self.config.feedintariff.direct_marketing_enabled),
            tail_pv_wh=forecasts.pv_wh[control:],
            tail_load_wh=forecasts.load_wh[control:],
            tail_import_price_per_wh=forecasts.price_per_wh[control:],
            tail_feed_in_tariff_per_wh=forecasts.tariff_per_wh[control:],
        )

    def _planning_floors(
        self, devices: ElectricDevices, problem: PlanningProblem
    ) -> tuple[Optional[PlanningFloor], ...]:
        """Return the soft reserves with the value of each battery.

        ``optimization.penalties.battery_reserve_value`` is a price per stored kWh, or ``"auto"``
        (default): the value is then derived from the prices of the run and the efficiencies of
        the battery and its inverter (``auto_reserve_value``, ``_reserve_efficiencies``). The
        reserve already used in the running window is carried by the planner
        (``carry_planning_floors``).

        The floor is capped at the state of charge the battery can reach by holding, PV
        surplus and grid charging in the slots where a refill pays (``_refill_slots``,
        ``PlanningFloor.effective_percents``). Window occurrences without a
        refill of more than the tolerance between them form one refill group (``refill_groups``).
        """
        floors = tuple(devices.planning_floors)
        if not any(floor is not None for floor in floors):
            return floors
        setting = self.config.optimization.penalties.get("battery_reserve_value", "auto")
        valued: list[Optional[PlanningFloor]] = []
        for index, floor in enumerate(floors):
            if floor is None:
                valued.append(None)
                continue
            unit = problem.batteries[index]
            automatic = str(setting).strip().lower() == "auto"
            if automatic:
                grid_charging, delivery = self._reserve_efficiencies(problem, index)
                value = auto_reserve_value(
                    problem.import_price_per_wh,
                    problem.feed_in_tariff_per_wh,
                    grid_charging * delivery,
                    unit.charging_efficiency,
                    grid_charging,
                )
                logger.debug(
                    "Soft reserve value of battery {}: {:.4f} EUR/kWh (auto).", index, value
                )
            else:
                value = float(setting)
            refill = self._refill_slots(problem, index, value, automatic)
            switchable = tuple(
                bool(device.pv_charge_switchable) for device in devices.battery_settings
            )
            course = self._reachable_course(problem, index, refill, switchable)
            if course is None:
                valued.append(replace(floor, value_eur_per_kwh=value))
                continue
            reachable, taken = course
            points = tuple(self._refill_points(problem, index, refill, taken).tolist())
            groups = refill_groups(floor, points)
            caps = tuple(
                float(reachable[min(boundary, len(reachable) - 1)]) for boundary in floor.boundaries
            )
            valued.append(
                replace(
                    floor, value_eur_per_kwh=value, groups=groups, caps=caps, refill_points=points
                )
            )
        return tuple(valued)

    @staticmethod
    def _grid_charge_level(problem: PlanningProblem, index: int) -> float:
        """Return the highest grid charge level of a battery that its inverter can execute.

        A fraction of the rated charge power, as in the simulation (``ac_charge_factor``): the
        highest charge level, capped by the AC charge limit of the inverter. 0 where the battery
        cannot charge from the grid: no inverter, an AC charge limit of 0 or an AC to DC
        efficiency of 0.
        """
        unit = problem.batteries[index]
        top = max((float(rate) for rate in unit.charge_rates), default=0.0)
        position = next(
            (
                position
                for position, inverter in enumerate(problem.inverters)
                if inverter.battery_index == index
            ),
            None,
        )
        if position is None or top <= 0.0:
            return 0.0
        fields, _, _ = pack_inverters(problem.inverters)
        return float(ac_charge_factor(fields, unit.max_charge_power_w, position, top))

    @classmethod
    def _reserve_efficiencies(cls, problem: PlanningProblem, index: int) -> tuple[float, float]:
        """Return the efficiency of grid energy into a battery and of its energy to the load.

        Both count the inverter as the simulation does: grid energy passes the AC to DC
        conversion and the charging losses, stored energy the discharging losses and the DC to
        AC conversion. Grid energy is counted at the power of a refill, the highest grid charge
        level the inverter can execute (``_grid_charge_level``), on the efficiency curves where
        the battery or the inverter has one. Stored energy depends on the load, so it is read at
        the reference load (``reference_dc_to_ac_efficiency``), as for the break-even of grid
        charging (``break_even_unit_cost``). PV surplus is stored without the inverter.
        """
        unit = problem.batteries[index]
        inverter = next((item for item in problem.inverters if item.battery_index == index), None)
        if inverter is None:
            return unit.charging_efficiency, unit.discharging_efficiency
        charging = unit.charging_efficiency
        conversion = inverter.ac_to_dc_efficiency
        level = cls._grid_charge_level(problem, index)
        if level > 0.0:
            if unit.charging_efficiency_curve is not None:
                fractions, efficiencies = zip(*unit.charging_efficiency_curve)
                charging = float(np.interp(level, fractions, efficiencies))
            curve = inverter.ac_to_dc_efficiency_curve
            if curve is not None and unit.max_charge_power_w > 0.0:
                # The DC energy of one hour at the level and the AC energy drawn for it.
                _, curve_x, curve_y = pack_inverters((inverter,))
                dc_wh = unit.max_charge_power_w * level
                ac_wh = float(
                    solve_ac_for_charge_dc_energy(
                        curve_x, curve_y, 0, len(curve), dc_wh, inverter.max_power_w
                    )
                )
                if ac_wh > 0.0:
                    conversion = dc_wh / ac_wh
        return (
            conversion * charging,
            unit.discharging_efficiency
            * reference_dc_to_ac_efficiency(inverter, problem.slot_duration_h),
        )

    @classmethod
    def _refill_slots(
        cls, problem: PlanningProblem, index: int, value: float, automatic: bool = False
    ) -> np.ndarray:
        """Return per slot whether a grid charge for the reserve pays.

        A fixed value is the price of a stored kWh, the unit in which the objective prices the
        shortfall: a slot pays where its price divided by the efficiency from the grid into the
        battery (AC to DC conversion and charging) lies below it. The automatic value is derived
        from the prices of the run per kWh at the load (``auto_reserve_value``): there the
        price is divided by the whole round trip from the grid into the battery and to the load,
        so energy is not bought for the reserve where no price of the run pays it back
        (``_reserve_efficiencies``). A battery its inverter cannot charge from the grid has no
        refill slot (``_grid_charge_level``).
        """
        prices = np.asarray(problem.import_price_per_wh, dtype=float) * 1000.0
        if cls._grid_charge_level(problem, index) <= 0.0:
            return np.zeros(prices.shape, dtype=bool)
        grid_charging, delivery = cls._reserve_efficiencies(problem, index)
        efficiency = grid_charging * delivery if automatic else grid_charging
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.asarray(
                np.isfinite(prices) & (efficiency > 0.0) & (prices / efficiency < value)
            )

    @classmethod
    def _refill_points(
        cls,
        problem: PlanningProblem,
        index: int,
        grid: np.ndarray,
        taken_wh: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """Return per slot the charge the battery can take for the reserve [percent points].

        PV surplus, plus grid charging in the refill slots at the highest level the inverter can
        execute (``_grid_charge_level``), limited to the rated charge power and counted after
        the charging losses. The current slot counts with the part of it that is still ahead.
        ``taken_wh`` is the PV surplus per slot that batteries before this one in inverter order
        take first [Wh] (see ``_reachable_course``); it is no refill for this battery.
        """
        unit = problem.batteries[index]
        slot_wh = np.full(problem.slots, unit.max_charge_power_w * problem.slot_duration_h)
        if problem.slots:
            slot_wh[0] *= problem.first_slot_fraction
        top = cls._grid_charge_level(problem, index)
        surplus = np.maximum(
            0.0, np.asarray(problem.pv_wh, dtype=float) - np.asarray(problem.load_wh, dtype=float)
        )
        if taken_wh is not None:
            surplus = np.maximum(0.0, surplus - np.asarray(taken_wh, dtype=float))
        energy = np.minimum(slot_wh, surplus + np.where(grid, slot_wh * top, 0.0))
        return np.asarray(energy * unit.charging_efficiency / unit.capacity_wh * 100.0)

    @staticmethod
    def _reachable_soc(
        problem: PlanningProblem,
        index: int,
        grid: np.ndarray,
        pv_switchable: Sequence[bool] = (),
    ) -> Optional[np.ndarray]:
        """Return the state of charge a battery reaches without expensive refills [%].

        A simulation in which this battery holds its charge (no discharge), charges from PV
        surplus and from the grid at its highest level in the refill slots (``_refill_slots``).
        The other batteries discharge for the load as in the idle plan; those that may switch
        their PV charge off (``pv_switchable``) take no PV, so each battery's course is its own (one simulation per battery with a soft
        reserve). A battery that cannot switch it off keeps taking PV surplus in inverter order,
        as it does in every plan.

        Returns:
            The state of charge at every slot boundary (``slots + 1``), None without capacity.
        """
        course = PlanningRequest._reachable_course(problem, index, grid, pv_switchable)
        return None if course is None else course[0]

    @staticmethod
    def _reachable_course(
        problem: PlanningProblem,
        index: int,
        grid: np.ndarray,
        pv_switchable: Sequence[bool] = (),
    ) -> Optional[tuple[np.ndarray, np.ndarray]]:
        """Return the course of ``_reachable_soc`` and the PV surplus other batteries take first.

        Returns:
            The state of charge at every slot boundary (``slots + 1``) [%] and, per slot, the PV
            surplus that the batteries before this one in inverter order take in the same
            simulation [Wh]; None without capacity.
        """
        unit = problem.batteries[index]
        if unit.capacity_wh <= 0.0:
            return None
        plan = Plan.idle(problem)
        # Only this battery holds. The others discharge as in the idle plan, so a battery
        # before it in inverter order empties over the night and takes PV surplus again on
        # the next day, as in every plan.
        plan.battery_discharge_limit[index, :] = 0.0
        for other in range(len(problem.batteries)):
            if other != index and other < len(pv_switchable) and pv_switchable[other]:
                plan.battery_pv_charge[other, :] = 0.0
        top = max((float(rate) for rate in unit.charge_rates), default=0.0)
        plan.battery_grid_charge[index, grid] = top
        result = simulate(problem, plan)
        order = [inverter.battery_index for inverter in problem.inverters]
        ahead = order[: order.index(index)] if index in order else []
        taken = np.zeros(problem.slots)
        for earlier in ahead:
            if earlier is not None and earlier != index:
                taken += result.battery_pv_charge_wh[earlier]
        final = result.final_soc_wh[index] / unit.capacity_wh * 100.0
        soc = np.append(result.soc_pct[index], final)
        return soc, taken

    def _objective(
        self,
        grid: TimeGrid,
        devices: ElectricDevices,
        forecasts: Forecasts,
        thermal: list[ThermalDeviceInfo],
        problem: PlanningProblem,
        search: SearchSettings,
    ) -> ObjectiveSettings:
        """Build the objective settings: terminal value, targets and penalty prices."""
        settings = self.config.optimization
        penalties = settings.penalties
        auto = str(settings.terminal_value_mode) == "AUTO"
        window_slots = max(int(settings.terminal_value_window_hours) * grid.slots_per_hour, 1)
        window_estimate: Optional[np.ndarray] = None
        tail_estimate: Optional[np.ndarray] = None
        if auto and devices.batteries:
            # Daily appliances keep running after the horizon: their expected load is part of
            # the demand the tail and the continuation curve evaluate.
            control = forecasts.control_slots
            end_slot = control + forecasts.tail_slots
            base = trailing_window(forecasts.load_wh, end_slot, window_slots)
            inputs = devices.appliance_inputs
            window_estimate = estimate_daily_load(
                inputs, grid.start, end_slot - len(base), end_slot
            )
            if grid.requested_tail_slots > 0:
                tail_estimate = estimate_daily_load(
                    inputs, grid.start, control, end_slot, skip_planned_days=True
                )
        # The tail pools stored energy. Only shared levels can be used without assuming that
        # energy stored in a battery may be sold at a level forbidden for that battery.
        export_levels = [
            set(search.export_levels_of(index)) if export_possible(problem, index) else set()
            for index in range(len(problem.batteries))
        ]
        shared_export_levels = set.intersection(*export_levels) if export_levels else set()
        # Local discharge of the pool: each battery at its own highest ceiling.
        discharge_w = sum(unit.max_discharge_power_w for unit in problem.batteries)
        ceiling_w = sum(
            unit.max_discharge_power_w * max(search.discharge_levels_of(index), default=0.0)
            for index, unit in enumerate(problem.batteries)
        )
        terminal = TerminalValueSettings(
            mode="AUTO" if auto else "FIXED",
            fixed_price_per_wh=settings.terminal_value_euro_per_kwh / 1000,
            lookahead=grid.requested_tail_slots > 0,
            window_slots=window_slots,
            tail_charge_rates=devices.charge_rates,
            tail_discharge_limit=ceiling_w / discharge_w if discharge_w > 0.0 else 1.0,
            tail_export_rates=tuple(sorted(shared_export_levels, reverse=True)),
            tail_pv_charge_switchable=all(
                search.pv_switchable_of(index) for index in range(len(problem.batteries))
            ),
            appliance_estimate_window_wh=window_estimate,
            appliance_estimate_tail_wh=tail_estimate,
        )
        limits = self.config.devices.grid_connection
        thermal_prices = ThermalObjectiveSettings()
        if thermal:
            thermal_prices = ThermalObjectiveSettings(
                comfort_eur_per_kh=max(info.comfort_eur_per_kh for info in thermal),
                protection_eur_per_kh=max(info.protection_eur_per_kh for info in thermal),
            )
        return ObjectiveSettings(
            terminal_value=terminal,
            vehicle_targets=tuple(devices.vehicle_targets),
            full_charge_targets=tuple(devices.full_charge_targets),
            reserve_targets=tuple(devices.reserve_targets),
            vehicle_miss_eur_per_pct=float(penalties.get("ev_soc_miss", 10)),
            full_charge_miss_eur_per_pct=float(penalties.get("battery_full_charge_miss", 10)),
            reserve_miss_eur_per_pct_h=float(penalties.get("battery_reserve_miss", 10)),
            planning_floors=self._planning_floors(devices, problem),
            ac_break_even_factor=float(penalties.get("ac_charge_break_even", 1.0)),
            import_limit_eur_per_kwh=limits.import_limit_penalty_eur_per_kwh,
            thermal=thermal_prices,
        )

    def _search(self, devices: ElectricDevices) -> SearchSettings:
        """Build the search settings from the device settings and the search block."""
        common = self.config.optimization.search
        discharge = tuple(
            (tuple(sorted(device.discharge_rates or ())) or (1.0,))
            if device.adapter_supports_discharge_limit
            else (1.0,)
            for device in devices.battery_settings
        )
        export = tuple(
            tuple(sorted(device.grid_export_rates))
            if device.grid_export_rates is not None
            else (1.0,)
            for device in devices.battery_settings
        )
        return SearchSettings(
            battery_discharge_levels=discharge,
            battery_export_levels=export,
            battery_pv_switchable=tuple(
                bool(device.pv_charge_switchable) for device in devices.battery_settings
            ),
            dp_transitions=EFFORT_DP_TRANSITIONS[common.effort],
            max_passes=EFFORT_MAX_PASSES[common.effort],
            time_budget_s=common.time_budget_seconds,
        )


class EnergyManagementRunRequest(PlanningRequest):
    """Body of a run with the stored configuration: runtime values and changed devices."""

    changed_devices: list[str] = Field(
        default_factory=list,
        description=(
            "Ids of devices an event concerns (a vehicle that leaves earlier, a battery that "
            "fails, a block of the heat pump). They are planned first, starting from the plan "
            "of the last run. An unknown id is an error."
        ),
    )
