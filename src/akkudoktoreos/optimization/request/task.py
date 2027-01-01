"""The outcome of the request layer: everything an optimization run needs."""

from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np

from akkudoktoreos.devices.appliancescheduling import AppliancePlanInput
from akkudoktoreos.optimization.kernel.problem import PlanningProblem
from akkudoktoreos.optimization.objective import ObjectiveSettings
from akkudoktoreos.optimization.request.grid import Forecasts, TimeGrid
from akkudoktoreos.optimization.request.thermal import ThermalDeviceInfo
from akkudoktoreos.optimization.search.settings import SearchSettings, SearchSpace
from akkudoktoreos.optimization.solutionmodel import PlanningWarning


@dataclass(frozen=True, eq=False)
class GridSurcharge:
    """Extra price per slot with which the search avoids a loaded transformer.

    Only the search sees it. The simulation and the objective that are reported use the real
    prices of the problem.

    Attributes:
        import_eur_per_wh: Surcharge on power drawn from the grid, for the slots of the control
            horizon and then those of its tail [EUR/Wh].
        export_eur_per_wh: The same for power fed into the grid [EUR/Wh].
    """

    import_eur_per_wh: np.ndarray
    export_eur_per_wh: np.ndarray

    def applied_to(self, problem: PlanningProblem) -> PlanningProblem:
        """Return the problem with the prices of the search.

        A positive feed-in tariff does not fall below 0: a negative one would make the inverter
        curtail PV, which the surcharge is not meant to do.
        """

        def reduced(tariff: np.ndarray, surcharge: np.ndarray) -> np.ndarray:
            return np.maximum(tariff - surcharge, np.minimum(tariff, 0.0))

        on_import, on_export, slots = self.import_eur_per_wh, self.export_eur_per_wh, problem.slots
        return replace(
            problem,
            import_price_per_wh=problem.import_price_per_wh + on_import[:slots],
            feed_in_tariff_per_wh=reduced(problem.feed_in_tariff_per_wh, on_export[:slots]),
            tail_import_price_per_wh=problem.tail_import_price_per_wh + on_import[slots:],
            tail_feed_in_tariff_per_wh=reduced(
                problem.tail_feed_in_tariff_per_wh, on_export[slots:]
            ),
        )


@dataclass(frozen=True, eq=False)
class PlanningTask:
    """A planning task with its objective, search settings and the names of its devices.

    Attributes:
        problem: The given data: grid, forecasts, devices, grid connection.
        objective: Weights and targets of the objective.
        search: Control levels and effort limits of the search.
        space: Start slots the appliances may use.
        grid: The time grid (start of slot 0, interval, horizon).
        forecasts: The forecast series as read (control horizon plus tail, slot 0 not reduced).
        battery_ids: Device ids of the batteries, in plan order.
        vehicle_ids: Device ids of the vehicles.
        inverter_ids: Device ids of the inverters.
        appliance_ids: Device ids of the appliances.
        appliance_pinned_end_slots: First slot after the run in progress of each appliance (0 none).
        thermal: The thermal devices with the comfort bands they were built from.
        warnings: Parts the request left out or adjusted (heat pumps that could not be set up,
            a vehicle deadline moved to the first slot), copied into the solution.
        surcharge: Extra price of the search for a loaded transformer; None for none.
    """

    problem: PlanningProblem
    objective: ObjectiveSettings
    search: SearchSettings
    space: SearchSpace
    grid: TimeGrid
    forecasts: Forecasts
    battery_ids: tuple[str, ...] = ()
    vehicle_ids: tuple[str, ...] = ()
    inverter_ids: tuple[str, ...] = ()
    appliance_ids: tuple[str, ...] = ()
    appliance_pinned_end_slots: tuple[int, ...] = ()
    thermal: tuple[ThermalDeviceInfo, ...] = field(default_factory=tuple)
    appliance_inputs: tuple[AppliancePlanInput, ...] = ()
    warnings: tuple[PlanningWarning, ...] = ()
    surcharge: Optional[GridSurcharge] = None
