import json
import threading
import traceback
import urllib.request
from asyncio import Lock, get_running_loop
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Callable, ClassVar, Optional, Sequence

from loguru import logger
from pydantic import computed_field

from akkudoktoreos.config.configabc import OHMRAKEL42_ALGORITHM_NAME
from akkudoktoreos.core.cache import CacheEnergyManagementStore
from akkudoktoreos.core.coreabc import (
    AdapterMixin,
    ConfigMixin,
    PredictionMixin,
    SingletonMixin,
)
from akkudoktoreos.core.emplan import (
    DDBCInstruction,
    EnergyManagementPlan,
    PlanningRejection,
)
from akkudoktoreos.core.emsdiagnostics import (
    DiagnosticEvent,
    save_report,
    set_report_id,
)
from akkudoktoreos.core.emsettings import (
    EnergyManagementMode,
)
from akkudoktoreos.core.emsettings import EnergyManagementStage as EnergyManagementStage
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.devices.settings.batteryresolution import BatteryResolutionError
from akkudoktoreos.optimization.forecast import ForecastCoverageError
from akkudoktoreos.optimization.optimization import OptimizationSolution
from akkudoktoreos.optimization.solutionmodel import Ohmrakel42Solution
from akkudoktoreos.thermal.thermalmodels import ThermalPlan
from akkudoktoreos.utils.datetimeutil import DateTime, compare_datetimes, to_datetime

if TYPE_CHECKING:
    # The device by device optimizer is imported on first use (it needs numba).
    from akkudoktoreos.optimization.planner import WarmStart
    from akkudoktoreos.optimization.request import PlanningRequest
    from akkudoktoreos.optimization.solution import PlanningOutcome


async def ems_manage_energy() -> None:
    """Repeating task for managing energy.

    This task should be executed by the server regularly
    to ensure proper energy management.
    """
    await EnergyManagement().run(_periodic=True)


async def ems_dispatch_instructions() -> None:
    """Repeating task that sends the planned instructions at their time, between two runs."""
    await EnergyManagement().dispatch_due_instructions()


class PredictionUpdateError(RuntimeError):
    """An explicitly requested prediction update failed.

    The message names no cause, which may hold credentials, e.g. in the URL of a provider. The
    cause is in the log.
    """


PLANNING_REJECTIONS = (PlanningRejection, BatteryResolutionError)

NOTIFY_TIMEOUT_SECONDS = 5.0
_notify_failing = False


def _post_notification(url: str, event: dict) -> None:
    """POST one event; log a failure once per failure streak, not every run."""
    global _notify_failing
    # The scheme is restricted to http(s) by the notify_url setting.
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=NOTIFY_TIMEOUT_SECONDS) as response:  # noqa: S310
            response.read()
    except Exception as exc:
        if not _notify_failing:
            logger.warning("Optimization notification to {} failed: {}", url, exc)
        _notify_failing = True
        return
    if _notify_failing:
        logger.info("Optimization notification to {} works again.", url)
    _notify_failing = False


def notify_optimization_completed(url: Optional[str], event: dict) -> Optional[threading.Thread]:
    """Tell ``ems.notify_url`` that a new solution is available.

    Runs in a background thread so a slow or unreachable receiver never delays
    the energy management run.
    """
    if not url:
        return None
    thread = threading.Thread(
        target=_post_notification, args=(url, event), name="eos-notify", daemon=True
    )
    thread.start()
    return thread


class EnergyManagement(
    SingletonMixin, ConfigMixin, PredictionMixin, AdapterMixin, PydanticBaseModel
):
    """Energy management."""

    # Start datetime.
    _start_datetime: ClassVar[Optional[DateTime]] = None
    _observation_datetime: ClassVar[Optional[DateTime]] = None

    # last run datetime. Used by energy management task
    _last_run_datetime: ClassVar[Optional[DateTime]] = None
    # Time of the last control dispatch. Later instructions of the plan are not sent yet.
    _last_dispatch_datetime: ClassVar[Optional[DateTime]] = None
    _reported_forecast_gap: ClassVar[tuple[str, ...] | None] = None

    # Current energy management stage
    _stage: ClassVar[EnergyManagementStage] = EnergyManagementStage.IDLE

    # energy management plan of latest energy management run with optimization
    _plan: ClassVar[Optional[EnergyManagementPlan]] = None

    # opimization solution of the latest energy management run
    _optimization_solution: ClassVar[Optional[OptimizationSolution]] = None

    # Solution of the device by device algorithm of latest energy management run with optimization
    _ohmrakel42_solution: ClassVar[Optional[Ohmrakel42Solution]] = None
    _planning_outcome: ClassVar[Optional["PlanningOutcome"]] = None

    # Thermal plans (one per heat source) of the latest device by device run
    _thermal_plans: ClassVar[list[ThermalPlan]] = []

    # Plan of the latest device by device run, the start of the next one
    _ohmrakel42_warm_start: ClassVar[Optional["WarmStart"]] = None

    # energy management lock (for energy management run)
    _run_lock: ClassVar[Lock] = Lock()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def start_datetime(self) -> DateTime:
        """The starting datetime of the current or latest energy management."""
        if EnergyManagement._start_datetime is None:
            return EnergyManagement.set_start_datetime()
        return EnergyManagement._start_datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def last_run_datetime(self) -> Optional[DateTime]:
        """The datetime the last energy management was run."""
        return EnergyManagement._last_run_datetime

    @property
    def observation_datetime(self) -> DateTime:
        """Unrounded run time used to assess the freshness of runtime measurements."""
        return EnergyManagement._observation_datetime or self.start_datetime

    @classmethod
    def set_start_datetime(
        cls, start_datetime: Optional[DateTime] = None, interval_seconds: Optional[int] = None
    ) -> DateTime:
        """Set the start datetime for the next energy management run.

        If no datetime is provided, the current datetime is used.

        The start is rounded down to the selected algorithm slot using elapsed
        time, retaining the correct offset during repeated DST hours.

        Args:
            start_datetime (Optional[DateTime]): The datetime to set as the start.
                If None, the current datetime is used.
            interval_seconds: Explicit slot duration; otherwise use the configured interval.

        Returns:
            DateTime: The adjusted start datetime.
        """
        if start_datetime is None:
            start_datetime = to_datetime()
        cls._observation_datetime = start_datetime
        if interval_seconds is None:
            interval_seconds = cls.config.optimization.interval_sec
        if interval_seconds not in (900, 3600):
            raise ValueError("Optimization slots must be 900 or 3600 seconds.")
        midnight = start_datetime.start_of("day").int_timestamp
        elapsed = start_datetime.int_timestamp - midnight
        cls._start_datetime = to_datetime(
            midnight + (elapsed // interval_seconds) * interval_seconds,
            in_timezone=start_datetime.timezone_name,
        )
        return cls._start_datetime

    @classmethod
    def stage(cls) -> EnergyManagementStage:
        """Get the the stage of the energy management.

        Returns:
            EnergyManagementStage: The current stage of energy management.
        """
        return cls._stage

    @classmethod
    def plan(cls) -> Optional[EnergyManagementPlan]:
        """Get the latest energy management plan.

        Returns:
            Optional[EnergyManagementPlan]: The latest energy management plan or None.
        """
        return cls._plan

    @classmethod
    def _drop_unsupported_instructions(cls) -> None:
        """Remove the instructions of the batteries that no longer support the latest plan.

        Called when a run gave no new plan. A battery loses all its instructions if its running
        or a later one needs an operation mode that ``supported_operation_modes`` does not
        contain (any more): only the last one would otherwise stay active without an end. The
        instructions of the other devices stay. Without another device, the plan keeps the
        instructions to read, but is no longer valid.
        """
        plan = cls._plan
        supported = {
            battery.device_id: battery.supported_operation_modes
            for battery in (cls.config.devices.batteries or {}).values()
            if battery.supported_operation_modes is not None
        }
        if plan is None or not supported:
            return
        now = to_datetime(in_timezone=cls.config.general.timezone)
        if plan.valid_until is not None and compare_datetimes(plan.valid_until, now).le:
            return
        remaining = plan.get_active_instructions(now) + [
            instruction
            for instruction in plan.instructions
            if compare_datetimes(instruction.execution_time, now).gt
        ]
        dropped: set[str] = set()
        for instruction in remaining:
            battery_id = instruction.resource_id
            modes = supported.get(battery_id)
            mode = getattr(instruction, "operation_mode_id", None)
            if modes is None or mode is None or mode in modes or battery_id in dropped:
                continue
            dropped.add(battery_id)
            logger.error(
                "The latest plan needs the operation mode {} of battery {} at {}, which is not in "
                "its supported_operation_modes. The plan does not control it any more.",
                mode,
                battery_id,
                instruction.execution_time,
            )
        if dropped:
            instructions = [i for i in plan.instructions if i.resource_id not in dropped]
            if instructions:
                cls._plan = plan.model_copy(update={"instructions": instructions})
            else:  # The plan would show nothing any more: end it instead.
                cls._plan = plan.model_copy(update={"valid_until": now})

    @classmethod
    def optimization_solution(cls) -> Optional[OptimizationSolution]:
        """Get the latest optimization solution.

        Returns:
            Optional[OptimizationSolution]: The latest optimization solution.
        """
        return cls._optimization_solution

    @classmethod
    def planning_outcome(cls) -> Optional["PlanningOutcome"]:
        """Get the latest successful configuration-based planning outcome."""
        return cls._planning_outcome

    @classmethod
    def ohmrakel42_solution(cls) -> Optional[Ohmrakel42Solution]:
        """Get the latest OHMRAKEL42 solution."""
        return cls._ohmrakel42_solution

    @classmethod
    def thermal_plans(cls) -> list[ThermalPlan]:
        """Get the thermal plans (one per heat source) of the latest device by device run."""
        return list(cls._thermal_plans)

    @classmethod
    def instruction_due(cls) -> bool:
        """Return whether an instruction became active since the last control dispatch.

        Only in the mode "OPTIMIZATION": in the other modes EOS controls nothing by itself. After
        a change to that mode, a run has to send its plan first. Home appliances (DDBC
        instructions) are left to the runs, see ``adapter.dispatch.active_instructions()``.
        """
        if cls.config.ems.mode != EnergyManagementMode.OPTIMIZATION:
            cls._last_dispatch_datetime = None
        plan, last_dispatch = cls._plan, cls._last_dispatch_datetime
        if plan is None or last_dispatch is None:
            return False
        return any(
            not isinstance(instruction, DDBCInstruction)
            and instruction.execution_time.timestamp() > last_dispatch.timestamp()
            for instruction in plan.get_active_instructions(to_datetime())
        )

    async def dispatch_due_instructions(self) -> None:
        """Send the active instructions of the last plan if one is due, without a new run.

        During a run nothing is sent, as the run sends the active instructions at its end.
        """
        if EnergyManagement._run_lock.locked():
            return
        async with EnergyManagement._run_lock:
            if not self.instruction_due():
                return
            try:
                await self._dispatch(EnergyManagementStage.INSTRUCTION_DISPATCH)
            finally:
                EnergyManagement._stage = EnergyManagementStage.IDLE

    async def _dispatch(self, stage: EnergyManagementStage) -> bool:
        """Let the adapters send the active instructions. The caller holds the run lock.

        Args:
            stage: CONTROL_DISPATCH at the end of a run, INSTRUCTION_DISPATCH between two runs.

        Returns:
            False if an adapter failed. The error is in the log.
        """
        EnergyManagement._stage = stage
        # Before sending: an instruction that becomes active meanwhile is sent afterwards.
        EnergyManagement._last_dispatch_datetime = to_datetime()
        try:
            await self.adapter.update_data()
        except Exception as e:
            trace = "".join(traceback.TracebackException.from_exception(e).format())
            logger.error(f"Adapter update failed - phase {EnergyManagement._stage}:\n{e}\n{trace}")
            return False
        return True

    async def update_prediction_provider(
        self,
        provider_id: str,
        force_enable: Optional[bool] = False,
        force_update: Optional[bool] = False,
    ) -> None:
        """Update the data of one prediction provider, no other provider and no adapter.

        Args:
            provider_id (str): ID of the provider to update.
            force_enable (bool, optional): If True, updates the provider even if it is disabled.
                Otherwise nothing is done for a disabled provider.
            force_update (bool, optional): If True, forces data to be refreshed even if a cached
                version is still valid.

        Raises:
            ValueError: If the provider is unknown.
            PredictionUpdateError: If the provider fails.
        """
        provider = self.prediction.provider_by_id(provider_id)
        # Ensure there is only one optimization/ energy management run at a time
        async with EnergyManagement._run_lock:
            EnergyManagement._stage = EnergyManagementStage.FORECAST_RETRIEVAL
            try:
                self.set_start_datetime(to_datetime(in_timezone=self.config.general.timezone))
                # The results of the last run may depend on the former data.
                CacheEnergyManagementStore().clear()
                async with self.prediction._container_lock:
                    await provider.update_data(force_enable=force_enable, force_update=force_update)
            except Exception as e:
                trace = "".join(traceback.TracebackException.from_exception(e).format())
                logger.error(f"Prediction provider {provider_id} update failed:\n{e}\n{trace}")
                raise PredictionUpdateError(
                    f"Prediction provider '{provider_id}' failed, see the EOS log."
                ) from None
            finally:
                EnergyManagement._stage = EnergyManagementStage.IDLE

    @asynccontextmanager
    async def _diagnose_run(self, *, periodic: bool) -> AsyncIterator[list[DiagnosticEvent]]:
        events: list[DiagnosticEvent] = []
        reported_gap: tuple[str, ...] | None = None
        try:
            yield events
        except (*PLANNING_REJECTIONS, PredictionUpdateError):
            raise
        except Exception as exc:
            coverage_failure = None
            if isinstance(exc, ValueError) and DiagnosticEvent.TASK_RESOLVED not in events:
                if not periodic or not isinstance(exc, ForecastCoverageError):
                    raise
                coverage_failure = exc
            try:
                set_report_id(exc, None)
                coverage = coverage_failure.coverage if coverage_failure else None
                missing_series = None
                if coverage is not None:
                    control = coverage.control
                    missing_series = tuple(
                        name
                        for name, valid_slots in (
                            ("pv", control.pv),
                            ("load", control.load),
                            ("import_price", control.import_price),
                            ("feed_in_tariff", control.feed_in_tariff),
                        )
                        if valid_slots < control.requested_slots
                    )
                if (
                    missing_series is None
                    or missing_series != EnergyManagement._reported_forecast_gap
                ):
                    identifier = save_report(
                        exc,
                        events,
                        stage=self.stage(),
                        config=self.config,
                        forecast_coverage=coverage,
                    )
                    set_report_id(exc, identifier)
                    logger.error("EMS diagnostic report {}", identifier)
                reported_gap = missing_series
            except Exception:
                logger.opt(exception=True).warning("Could not save EMS diagnostic report")
            raise
        finally:
            if periodic:
                EnergyManagement._reported_forecast_gap = reported_gap
            EnergyManagement._stage = EnergyManagementStage.IDLE

    async def run(
        self,
        start_datetime: Optional[DateTime] = None,
        mode: Optional[EnergyManagementMode] = None,
        ohmrakel42_request: Optional["PlanningRequest"] = None,
        changed_devices: Optional[Sequence[str]] = None,
        binary_discharge: bool = False,
        include_outcome: bool = False,
        force_enable: Optional[bool] = False,
        force_update: Optional[bool] = False,
        before_publish: Optional[Callable[["PlanningOutcome"], None]] = None,
        *,
        _periodic: bool = False,
    ) -> "Ohmrakel42Solution | PlanningOutcome | None":
        """Run the energy management.

        This method initializes the energy management run by setting its
        start datetime, updating predictions, and optionally starting
        optimization depending on the selected mode or configuration.

        Args:
            start_datetime (DateTime): The starting timestamp of the energy management run.
            mode (EnergyManagementMode): The management mode to use. Must be one of:
                - "OPTIMIZATION": Runs the optimization process.
                - "PREDICTION": Updates the forecast without optimization.
                - "DISABLED": Does not run.

                Defaults to the mode defined in the current configuration.
            ohmrakel42_request (PlanningRequest, optional): Runtime values (state of charge,
                forecasts, blocks, absences) for the `OHMRAKEL42` algorithm. Everything else
                is resolved from the current configuration and predictions.
            changed_devices (Sequence[str], optional): Ids of devices an event concerns
                (for example a vehicle that leaves earlier). The `OHMRAKEL42` algorithm plans
                them first, starting from the last plan. An unknown id is an error.
            include_outcome: Include the simulation and plan for callers translating the result.
            binary_discharge: Limit discharge to on/off for compatibility clients.
            force_enable (bool, optional): If True, updates also the prediction providers that
                are disabled. Adapters that are not selected never run: they change settings
                and control devices.
            force_update (bool, optional): If True, forces data to be refreshed
                even if a cached version is still valid.
            before_publish: Called with the outcome before it is published, e.g. to build a
                response from it. It must only read the outcome. If it raises, nothing is
                published or dispatched. It blocks the event loop, so it has to be short.
            _periodic: Set by the scheduler to report failures caused by forecast gaps.

        Returns:
            The native optimization solution produced by this run, or None when
            no optimization completed. Previous successful results remain available
            through the solution getters after an aborted run.

        Raises:
            PredictionUpdateError: If `mode` is given as "PREDICTION" and an enabled provider
                fails. The other providers are updated nevertheless.
        """
        prediction_requested = mode == EnergyManagementMode.PREDICTION
        async with EnergyManagement._run_lock, self._diagnose_run(periodic=_periodic) as events:
            if mode is None:
                mode = self.config.ems.mode

            if mode not in EnergyManagementMode._value2member_map_:
                raise ValueError(f"Unknown energy management mode {mode}.")
            if mode == EnergyManagementMode.DISABLED:
                logger.info("Energy management run disabled.")
                return None

            def log_event(message: DiagnosticEvent) -> None:
                events.append(message)
                logger.info(message.value)

            log_event(DiagnosticEvent.RUN_STARTED)

            # --- Data Aquisition ---
            EnergyManagement._stage = EnergyManagementStage.DATA_ACQUISITION

            # Remember/ set the start datetime of this energy management run.
            # None leads to current time as start datetime
            if start_datetime is None:
                start_datetime = to_datetime(in_timezone=self.config.general.timezone)
            self.set_start_datetime(start_datetime)

            # Throw away any memory cached results of the last energy management run.
            CacheEnergyManagementStore().clear()

            # --- Adapter update     ---
            try:
                await self.adapter.update_data()
            except Exception as e:
                trace = "".join(traceback.TracebackException.from_exception(e).format())
                error_msg = (
                    f"Adapter update failed - phase {EnergyManagement._stage}:\n{e}\n{trace}"
                )
                logger.error(error_msg)
                events.append(DiagnosticEvent.ACQUISITION_FAILED)

            # --- Prediction ---
            EnergyManagement._stage = EnergyManagementStage.FORECAST_RETRIEVAL

            # Update the predictions
            log_event(DiagnosticEvent.PREDICTION_STARTED)
            prediction_error: Exception | None = None
            try:
                await self.prediction.update_data(
                    force_enable=force_enable, force_update=force_update
                )
            except Exception as e:
                trace = "".join(traceback.TracebackException.from_exception(e).format())
                error_msg = (
                    f"Prediction update failed - phase {EnergyManagement._stage}:\n{e}\n{trace}"
                )
                logger.error(error_msg)
                events.append(DiagnosticEvent.PREDICTION_FAILED)
                prediction_error = e

            if mode == EnergyManagementMode.PREDICTION:
                if prediction_error is not None and prediction_requested:
                    raise PredictionUpdateError(
                        "At least one enabled prediction provider failed, see the EOS log. "
                        "The other providers were updated."
                    ) from prediction_error
                logger.info("Energy management run done (predictions updated)")
                return None

            # --- Optimization ---
            EnergyManagement._stage = EnergyManagementStage.OPTIMIZATION
            optimization_start = to_datetime()
            log_event(DiagnosticEvent.OPTIMIZATION_STARTED)

            algorithm = OHMRAKEL42_ALGORITHM_NAME
            from akkudoktoreos.optimization.planner import run_planning, warm_start_of
            from akkudoktoreos.optimization.request import PlanningRequest

            logger.info(f"{algorithm}: Starting planning task preparation.")
            try:
                request = (
                    ohmrakel42_request if ohmrakel42_request is not None else PlanningRequest()
                )
                # The predictions were updated above; a failed update is tried once more.
                task = await request.resolve(predictions_updated=prediction_error is None)
                events.append(DiagnosticEvent.TASK_RESOLVED)
                if binary_discharge:
                    task = replace(
                        task,
                        search=replace(
                            task.search,
                            battery_discharge_levels=((1.0,),) * len(task.battery_ids),
                        ),
                    )
                previous = EnergyManagement._ohmrakel42_warm_start
                ttl_seconds = self.config.thermal.plan_ttl_seconds
                changed = list(changed_devices or [])

                # --- Planning (CPU-bound → MUST offload) ---
                loop = get_running_loop()
                outcome = await loop.run_in_executor(
                    None, lambda: run_planning(task, previous, changed, ttl_seconds)
                )
                # The outcome's task may be the one without heat pumps (see ``run_planning``).
                warm_start = warm_start_of(outcome.task, outcome.plan)
                if before_publish is not None:
                    before_publish(outcome)
            except Exception:
                # A failed planning is loud: the cause goes to the caller, no plan is made up.
                logger.exception(f"{algorithm}: Energy management optimization failed.")
                events.append(DiagnosticEvent.OPTIMIZATION_FAILED)
                self._drop_unsupported_instructions()
                raise

            # Publish a consistent set without yielding to another coroutine.
            EnergyManagement._planning_outcome = outcome
            EnergyManagement._ohmrakel42_solution = outcome.solution
            EnergyManagement._optimization_solution = outcome.optimization_solution
            EnergyManagement._plan = outcome.energy_management_plan
            EnergyManagement._thermal_plans = list(outcome.thermal_plans)
            if outcome.thermal_plans and ttl_seconds <= self.config.ems.interval:
                # The next run starts at the earliest one interval after the end of this one.
                logger.warning(
                    "The thermal plan is valid for {} s, but the next run starts after {:g} s at "
                    "the earliest. Set thermal.plan_ttl_seconds higher than ems.interval plus the "
                    "duration of two runs.",
                    ttl_seconds,
                    self.config.ems.interval,
                )
            EnergyManagement._ohmrakel42_warm_start = warm_start

            logger.debug("{}: Energy management solution:\n{}", algorithm, outcome.solution)

            optimization_duration = to_datetime() - optimization_start
            logger.info(
                "{}: Energy management optimization completed in {:.1f} seconds.",
                algorithm,
                optimization_duration.total_seconds(),
            )

            logger.debug(
                "{}: Energy management optimization solution:\n{}",
                algorithm,
                EnergyManagement._optimization_solution,
            )
            logger.debug("{}: Energy management plan:\n{}", algorithm, EnergyManagement._plan)

            logger.info("{}: Energy management run done (optimization updated)", algorithm)
            notify_optimization_completed(
                getattr(self.config.ems, "notify_url", None),
                {
                    "event": "optimization_completed",
                    "algorithm": str(algorithm),
                    "completed_at": to_datetime().to_iso8601_string(),
                    "duration_s": round(optimization_duration.total_seconds(), 1),
                },
            )

            # --- Dispatch control by adapters ---
            if not await self._dispatch(EnergyManagementStage.CONTROL_DISPATCH):
                events.append(DiagnosticEvent.DISPATCH_FAILED)

            # --- Idle ---
            # Remember energy run datetime.
            EnergyManagement._last_run_datetime = to_datetime()

            # energy management run finished
            return outcome if include_outcome else outcome.solution
