"""Soft battery reserve ``reserve_mode = "planning_floor"`` in OHMRAKEL42 (issue 1683).

The window reserve (``test_ohmrakel42reserve.py``) is a target: reached by each window start and
kept by a discharge floor. The planning floor is a price instead: per window occurrence the largest
shortfall of the planned state of charge below the reserve costs ``battery_reserve_value`` per
kWh, once. The plan refills the reserve where that is cheaper than the value, never at a higher
price, and keeps discharging where the import price is higher than the value. Reserve used by
consumption the last plan did not expect is carried from run to run.

The planning tests follow the example of the issue: a 29.4 kWh battery with 10 % minimum, a floor
of 50 % (value "auto", or a fixed one), a fixed tariff of 16.5 ct (00-05 h) and 26.5 ct (05-24 h)
and about 15 kWh of consumption per day.
"""

import dataclasses
import itertools
import math
from typing import Any, Callable, Optional
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import TimeWindowSequence, ValueTimeWindowSequence
from akkudoktoreos.devices.models.inverter import (
    InverterParams,
    reference_dc_to_ac_efficiency,
)
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.optimization.optimization import OptimizationCommonSettings
from akkudoktoreos.optimization.planner import (
    carry_planning_floors,
    run_planning,
    warm_start_of,
)
from akkudoktoreos.optimization.request import PlanningRequest
from akkudoktoreos.optimization.reserve import (
    PlanningFloor,
    ReserveMemory,
    auto_reserve_value,
    carried_floor,
    carry_floor,
    carry_running_floor,
    default_reserve_time_windows,
    planning_floor,
    planning_floor_shortfall,
    refill_end,
    refill_groups,
)
from akkudoktoreos.optimization.search import DeviceSearch, SearchSettings, check_plan
from akkudoktoreos.optimization.search.actions import reserve_discharge_allowed
from akkudoktoreos.optimization.search.moves import planning_floor_requirement
from akkudoktoreos.utils.datetimeutil import to_datetime

DAY = "2026-11-20"  # a Friday in winter, no daylight saving change
BERLIN = "Europe/Berlin"


def _windows(*windows: dict[str, Any]) -> TimeWindowSequence:
    return TimeWindowSequence.model_validate({"windows": list(windows)})


# ---------------------------------------------------------------------------
# Periods and shortfall (pure functions)
# ---------------------------------------------------------------------------


def _members(floor: PlanningFloor, period: int) -> list[int]:
    return floor.boundaries_of(period)


def _floor(entries: list[tuple[int, int, float]]) -> PlanningFloor:
    """A floor from ``(boundary, period, percent)`` entries."""
    return PlanningFloor(
        boundaries=tuple(entry[0] for entry in entries),
        periods=tuple(entry[1] for entry in entries),
        percents=tuple(entry[2] for entry in entries),
    )


class TestPlanningFloor:
    """Window occurrences and their boundary shortfalls."""

    def test_each_window_occurrence_is_one_period_with_its_end_boundary(self) -> None:
        slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
        floor = planning_floor(default_reserve_time_windows(), 50.0, slot0, 48, 3600)
        assert floor is not None
        assert floor.count == 2
        # 06:00-22:00: slot starts 6 ... 21 and the end boundary 22.
        assert _members(floor, 0) == list(range(6, 23))
        assert _members(floor, 1) == list(range(30, 47))
        assert floor.floor_at(5) == 0.0 and floor.floor_at(6) == 50.0
        assert floor.running_period == -1
        assert floor.keys[0][1] == to_datetime(f"{DAY}T06:00:00", in_timezone=BERLIN)

    def test_a_daily_24_hour_window_gives_one_period_per_day(self) -> None:
        """Back-to-back occurrences are not merged: each day has its own minimum."""
        slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
        windows = _windows({"start_time": "05:00", "duration": "24 hours"})
        floor = planning_floor(windows, 50.0, slot0, 48, 3600)
        assert floor is not None
        # 00:00-05:00 belongs to the occurrence of the day before, then one per day; the boundary
        # where one ends and the next starts belongs to both.
        assert _members(floor, 0) == list(range(0, 6))
        assert _members(floor, 1) == list(range(5, 30))
        assert _members(floor, 2) == list(range(29, 49))
        assert floor.count == 3 and floor.running_period == 0

    def test_planning_floor_on_quarter_hours_and_window_values(self) -> None:
        slot0 = to_datetime(f"{DAY}T04:00:00", in_timezone=BERLIN)
        windows = ValueTimeWindowSequence.model_validate(
            {"windows": [{"start_time": "05:00", "duration": "1 hour", "value": 30}]}
        )
        floor = planning_floor(windows, None, slot0, 12, 900, low_percent=10.0, high_percent=25.0)
        assert floor is not None
        # 05:00-06:00 are slots 4 ... 7, the end boundary is 8; the value is capped at 25 %.
        assert _members(floor, 0) == [4, 5, 6, 7, 8]
        assert floor.floor_at(4) == 25.0

    def test_no_occurrence_in_the_run(self) -> None:
        slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
        windows = _windows({"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"})
        assert planning_floor(windows, 50.0, slot0, 24, 3600) is None
        assert planning_floor(default_reserve_time_windows(), None, slot0, 24, 3600) is None

    def test_an_overlapping_window_does_not_split_the_longer_one(self) -> None:
        """12-13 h at 70 % listed before 06-22 h at 50 %: two periods, each counted once."""
        slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
        windows = ValueTimeWindowSequence.model_validate(
            {
                "windows": [
                    {"start_time": "12:00", "duration": "1 hour", "value": 70},
                    {"start_time": "06:00", "duration": "16 hours", "value": 50},
                ]
            }
        )
        floor = planning_floor(windows, None, slot0, 24, 3600)
        assert floor is not None and floor.count == 2
        day = floor.periods[floor.boundaries.index(6)]
        noon = 1 - day
        # 06-22 h has every slot outside 12-13 h, the end boundaries of both pieces included.
        assert _members(floor, day) == [*range(6, 13), *range(13, 23)]
        assert _members(floor, noon) == [12, 13]
        soc = [60.0] * 25
        soc[10], soc[18] = 40.0, 45.0  # two dips in the 06-22 h window
        shortfall = planning_floor_shortfall(floor, soc)
        assert shortfall[day] == pytest.approx(10.0)  # the largest one, once
        assert shortfall[noon] == pytest.approx(10.0)  # 70 - 60

    def test_the_end_of_a_window_counts_for_it_where_the_next_one_starts(self) -> None:
        """06-07 h at 60 % then 07-08 h at 20 %: discharging to 20 % in the first hour costs."""
        slot0 = to_datetime(f"{DAY}T06:00:00", in_timezone=BERLIN)
        windows = ValueTimeWindowSequence.model_validate(
            {
                "windows": [
                    {"start_time": "06:00", "duration": "1 hour", "value": 60},
                    {"start_time": "07:00", "duration": "1 hour", "value": 20},
                ]
            }
        )
        floor = planning_floor(windows, None, slot0, 2, 3600)
        assert floor is not None
        assert _members(floor, 0) == [0, 1] and _members(floor, 1) == [1, 2]
        assert floor.floor_at(1) == 60.0
        assert planning_floor_shortfall(floor, [60.0, 20.0, 20.0]) == [40.0, 0.0]

    def test_shortfall_is_the_largest_per_period(self) -> None:
        floor = _floor([(0, 0, 50.0), (1, 0, 50.0), (2, 0, 50.0), (4, 1, 50.0), (5, 1, 50.0)])
        assert planning_floor_shortfall(floor, [45.0, 30.0, 40.0, 5.0, 60.0, 55.0]) == [20.0, 0.0]

    def test_the_objective_charges_the_floor_capped_at_the_reachable_charge(self) -> None:
        floor = _floor([(0, 0, 50.0), (1, 0, 50.0), (2, 0, 50.0)])
        assert floor.effective_percents == (50.0, 50.0, 50.0)
        capped = dataclasses.replace(floor, caps=(30.0, 30.0, 80.0))
        assert capped.effective_percents == (30.0, 30.0, 50.0)
        assert capped.percents == floor.percents  # the carried floor is not changed

    def test_periods_without_a_refill_between_them_share_one_group(self) -> None:
        def reachable(rises: dict[int, float], slots: int = 12) -> list[float]:
            """The charge the battery can take for the reserve per slot [percent points]."""
            return [rises.get(slot, 0.0) for slot in range(slots)]

        # Periods at boundaries 2-3, 5-6 and 10-11.
        floor = _floor([(2, 0, 50.0), (3, 0, 50.0), (5, 1, 50.0), (6, 1, 50.0)])
        floor = _floor([*zip(floor.boundaries, floor.periods, floor.percents), (10, 2, 50.0)])
        assert floor.entry_groups == floor.periods
        assert refill_groups(floor, reachable({})) == (0, 0, 0)
        # A refill in slot 8 splits the last period off.
        groups = refill_groups(floor, reachable({8: 20.0}))
        assert groups == (0, 0, 1)
        assert dataclasses.replace(floor, groups=groups).entry_groups == (0, 0, 0, 0, 1)
        # A refill inside a period or after the last one does not split.
        assert refill_groups(floor, reachable({2: 20.0, 10: 20.0})) == (0, 0, 0)
        # A refill in the first gap only.
        assert refill_groups(floor, reachable({4: 20.0})) == (0, 1, 1)
        # Review r3 point 4: a few watts of PV surplus (below the tolerance) do not split.
        assert refill_groups(floor, reachable({4: 0.02, 8: 0.5})) == (0, 0, 0)
        # Overlapping and adjacent periods share their group, also with refills everywhere.
        overlap = _floor([(0, 0, 50.0), (4, 0, 50.0), (2, 1, 70.0), (3, 1, 70.0), (4, 2, 20.0)])
        assert refill_groups(overlap, reachable({s: 5.0 for s in range(6)}, 6)) == (0, 0, 0)
        assert refill_groups(_floor([]), []) == ()


# --- used floor: carried from run to run ---------------------------------------

KEY = (0, to_datetime(f"{DAY}T05:00:00", in_timezone=BERLIN))


def _memory(floor: float = 50.0) -> ReserveMemory:
    """The last run planned 60 % now (t=100) and 55 % one hour later."""
    return ReserveMemory(times=(100.0, 3700.0), soc_percent=(60.0, 55.0), floors={KEY: floor})


class TestCarriedFloor:
    """Reserve deviations within one window."""

    def test_carried_floor_follows_the_deviation_from_the_last_plan(self) -> None:
        memory = _memory()
        # The plan was followed: the full floor, also where it planned a refill below it.
        assert carried_floor(memory, KEY, 100.0, 60.0, 50.0, 10.0) == pytest.approx(50.0)
        # 10 points less than planned. The plan kept 5 points above the floor (55 % one hour
        # later): these are used first, the floor drops by the other 5.
        assert carried_floor(memory, KEY, 100.0, 50.0, 50.0, 10.0) == pytest.approx(45.0)
        # Between two boundaries the expected SoC is interpolated (57.5 % half way).
        assert carried_floor(memory, KEY, 1900.0, 52.5, 50.0, 10.0) == pytest.approx(50.0)
        assert carried_floor(memory, KEY, 1900.0, 47.5, 50.0, 10.0) == pytest.approx(45.0)
        # A floor used in an earlier run stays used.
        assert carried_floor(_memory(40.0), KEY, 100.0, 60.0, 50.0, 10.0) == pytest.approx(40.0)
        # Not below the minimum SoC.
        assert carried_floor(memory, KEY, 100.0, 5.0, 50.0, 10.0) == pytest.approx(10.0)

    def test_more_than_planned_gives_the_floor_back_where_the_plan_ran_at_it(self) -> None:
        """The last run planned down to its lowered floor of 40 %."""
        at_floor = ReserveMemory((100.0, 3700.0), (45.0, 40.0), {KEY: 40.0})
        assert carried_floor(at_floor, KEY, 100.0, 50.0, 50.0, 10.0) == pytest.approx(45.0)
        assert carried_floor(at_floor, KEY, 100.0, 75.0, 50.0, 10.0) == pytest.approx(50.0)
        # A plan that stayed 15 points above its floor: more charge is more room above it.
        assert carried_floor(_memory(40.0), KEY, 100.0, 65.0, 50.0, 10.0) == pytest.approx(40.0)

    def test_consumption_from_charge_above_the_floor_keeps_the_floor(self) -> None:
        """The last plan keeps 80 %, the floor is 50 %: a reading of 60 % leaves the reserve."""
        memory = ReserveMemory((0.0, 3600.0, 7200.0), (80.0, 80.0, 80.0), {KEY: 50.0})
        assert carry_floor(memory, KEY, 3600.0, 60.0, 50.0, 10.0) == (50.0, 20.0, 50.0)
        # 35 points less: 30 of them from the charge above the floor, 5 from the reserve.
        assert carry_floor(memory, KEY, 3600.0, 45.0, 50.0, 10.0) == (45.0, 35.0, 45.0)
        # The plan goes on down to the floor later: every point is missing there.
        down = ReserveMemory((0.0, 3600.0, 7200.0), (80.0, 80.0, 50.0), {KEY: 50.0})
        assert carry_floor(down, KEY, 3600.0, 60.0, 50.0, 10.0)[0] == pytest.approx(30.0)
        # Only the time in which the floor would be lowered counts (here until 7200 s).
        assert carry_floor(down, KEY, 3600.0, 60.0, 50.0, 10.0, [3600.0])[0] == 50.0
        # A floor that is lowered already: the plan kept 80 %, which is 40 points above it.
        used = ReserveMemory((0.0, 3600.0), (80.0, 80.0), {KEY: 40.0})
        assert carry_floor(used, KEY, 3600.0, 45.0, 50.0, 10.0)[0] == 40.0
        assert carry_floor(used, KEY, 3600.0, 35.0, 50.0, 10.0)[0] == 35.0

    def test_the_spare_of_a_permitted_discharge_is_measured_from_the_lower_course(self) -> None:
        """The plan holds 60 %, the discharge permission leads to 55 %, the floor is 50 %.

        A controller that uses the permission is expected at 55 %: only 5 points lie between it
        and the floor, so a reading below 55 % has to lower the floor by all that goes further.
        The floor must not stay above the measured charge.
        """
        memory = ReserveMemory(
            (0.0, 3600.0, 7200.0),
            (60.0, 60.0, 60.0),
            {KEY: 50.0},
            allowed_soc_percent=(60.0, 55.0, 55.0),
        )
        # Inside the expected range: nothing is missing.
        assert carry_floor(memory, KEY, 3600.0, 57.0, 50.0, 10.0)[0] == pytest.approx(50.0)
        # 10 and 15 points below the permitted course, 5 of them above the floor.
        assert carry_floor(memory, KEY, 3600.0, 45.0, 50.0, 10.0)[0] == pytest.approx(45.0)
        assert carry_floor(memory, KEY, 3600.0, 40.0, 50.0, 10.0)[0] == pytest.approx(40.0)

    def test_readings_far_above_the_floor_leave_no_credit_behind(self) -> None:
        """Noisy readings while the plan stays 10 points above the floor, then a real load.

        Readings above the plan must not add up to a credit that hides the later load, and
        those below it must not lower the floor.
        """
        rng = np.random.default_rng(1689)
        floor, pending, unclipped = 50.0, 0.0, None
        measured = 75.0 + rng.uniform(-1.0, 1.0)
        counted = 0
        for _ in range(192):
            memory = ReserveMemory(
                (0.0, 300.0, 600.0),
                (measured, measured, 60.0),
                {KEY: floor},
                pending_percent=pending,
                unclipped_percent=unclipped,
            )
            measured = 75.0 + rng.uniform(-1.0, 1.0)
            floor, pending, unclipped = carry_floor(memory, KEY, 300.0, measured, 50.0, 10.0)
            assert (floor, unclipped) == (50.0, 50.0)
            assert abs(pending) <= 2.0
            counted += abs(pending) > 1.0
        assert counted > 20  # the sum did leave the tolerance, in both directions
        # 15 points of load the plan did not expect: 10 from the charge above the floor.
        memory = ReserveMemory(
            (0.0, 300.0, 600.0), (measured, measured, 60.0), {KEY: floor}, pending_percent=pending
        )
        floor = carry_floor(memory, KEY, 300.0, measured - 15.0, 50.0, 10.0)[0]
        assert floor == pytest.approx(45.0, abs=1.5)

    def test_carried_floor_without_a_usable_last_plan_respects_measured_charge(self) -> None:
        assert carried_floor(None, KEY, 100.0, 20.0, 50.0, 10.0) == 20.0
        assert carried_floor(None, KEY, 100.0, 5.0, 50.0, 10.0) == 10.0
        # The last plan does not cover now.
        assert carried_floor(_memory(), KEY, 5000.0, 20.0, 50.0, 10.0) == 20.0
        # Another occurrence: the floor of the last one does not carry over.
        other = (0, to_datetime("2026-11-21T05:00:00", in_timezone=BERLIN))
        assert carried_floor(_memory(30.0), other, 100.0, 20.0, 50.0, 10.0) == 50.0

    def test_small_measurement_errors_do_not_accumulate(self) -> None:
        floor = 50.0
        for _ in range(19):
            floor = carried_floor(_memory(floor), KEY, 1900.0, 57.0, 50.0, 10.0)
        assert floor == 50.0
        assert carried_floor(_memory(40.0), KEY, 1900.0, 58.5, 50.0, 10.0) == 40.0

    def test_small_deviations_add_up_across_runs(self) -> None:
        """0.6 points of unexpected load per run: below the tolerance, but none of it is lost.

        For example 29.4 kWh, an EMS interval of 5 minutes and 2.1 kW of load the forecast does
        not contain.
        """
        floor, pending, soc = 50.0, 0.0, 70.0
        for _ in range(12):
            planned = soc - 0.5  # the last run's plan for now; later it runs down to its floor
            memory = ReserveMemory(
                (0.0, 300.0, 600.0), (soc, planned, floor), {KEY: floor}, pending_percent=pending
            )
            soc = planned - 0.6
            floor, pending, _ = carry_floor(memory, KEY, 300.0, soc, 50.0, 10.0)
        assert pending == pytest.approx(12 * 0.6)
        assert floor == pytest.approx(50.0 - 12 * 0.6)

    def test_whole_percent_readings_do_not_lower_the_floor(self) -> None:
        """The battery follows the plan; only the reading is rounded down to whole percent.

        Each run plans from the rounded reading, so the rounding errors cancel out in the sum.
        """
        true_soc, floor, pending = 70.3, 50.0, 0.0
        measured = float(math.floor(true_soc))
        for _ in range(48):
            planned = measured - 0.37  # later the plan runs down to its floor
            memory = ReserveMemory(
                (0.0, 300.0, 600.0),
                (measured, planned, floor),
                {KEY: floor},
                pending_percent=pending,
            )
            true_soc -= 0.37
            measured = float(math.floor(true_soc))
            floor, pending, _ = carry_floor(memory, KEY, 300.0, measured, 50.0, 10.0)
            assert floor == 50.0
            assert abs(pending) <= 1.0

    @pytest.mark.parametrize("measured", [50.0, 48.0, 46.0, 44.0, 40.0])
    def test_a_reading_inside_the_expected_range_keeps_the_floor(self, measured: float) -> None:
        """Review r3 point 3: hold 50 %, the permission used 40 %; anything between is planned."""
        memory = ReserveMemory(
            (0.0, 300.0), (52.0, 50.0), {KEY: 50.0}, allowed_soc_percent=(52.0, 40.0)
        )
        assert carry_floor(memory, KEY, 300.0, measured, 50.0, 10.0)[:2] == (50.0, 0.0)
        # Below the range only the distance to its lower end counts.
        assert carry_floor(memory, KEY, 300.0, 37.0, 50.0, 10.0)[:2] == (47.0, 3.0)

    def test_noisy_readings_keep_the_floor_on_average(self) -> None:
        """Review r3: readings round(true +- 0.7); each run plans from its reading.

        The reading error of one run comes back with the opposite sign in the next one, so the
        sum of the deviations stays bounded, also where a reading above the full floor would
        have been cut off.
        """
        rng = np.random.default_rng(1689)
        true_soc, floor, pending, unclipped = 90.0, 50.0, 0.0, None
        measured = float(round(true_soc + rng.uniform(-0.7, 0.7)))
        floors = []
        for _ in range(192):
            planned = measured - 0.2  # later the plan runs down to its floor
            memory = ReserveMemory(
                (0.0, 300.0, 600.0),
                (measured, planned, floor),
                {KEY: floor},
                pending_percent=pending,
                unclipped_percent=unclipped,
            )
            true_soc -= 0.2
            measured = float(round(true_soc + rng.uniform(-0.7, 0.7)))
            floor, pending, unclipped = carry_floor(memory, KEY, 300.0, measured, 50.0, 10.0)
            floors.append(floor)
        assert min(floors) >= 50.0 - 2.5
        assert sum(floors) / len(floors) > 49.7
        assert floors[-1] >= 50.0 - 2.5

    def test_energy_above_the_plan_is_a_credit_against_later_consumption(self) -> None:
        """The plan holds the floor; 5 points more PV than planned, then 5 points of load."""
        memory = ReserveMemory((0.0, 300.0), (50.0, 50.0), {KEY: 50.0})
        floor, pending, unclipped = carry_floor(memory, KEY, 300.0, 55.0, 50.0, 10.0)
        assert (floor, pending, unclipped) == (50.0, -5.0, 55.0)
        # The next plan keeps the 55 % or runs down to the floor again: the floor stays.
        for later in (55.0, 50.0):
            memory = ReserveMemory(
                (0.0, 300.0, 600.0),
                (55.0, 55.0, later),
                {KEY: floor},
                pending_percent=pending,
                unclipped_percent=unclipped,
            )
            assert carry_floor(memory, KEY, 300.0, 50.0, 50.0, 10.0) == (50.0, 0.0, 50.0)
        # After a restart (floor = measured) energy above the plan raises the floor again.
        restart = ReserveMemory((0.0, 300.0), (30.0, 30.0), {KEY: 30.0})
        assert carry_floor(restart, KEY, 300.0, 35.0, 50.0, 10.0)[0] == 35.0

    def test_unexpected_load_during_a_planned_shortfall(self) -> None:
        memory = ReserveMemory((100.0, 3700.0), (50.0, 47.8), {KEY: 50.0})
        assert carried_floor(memory, KEY, 3700.0, 47.8, 50.0, 10.0) == 50.0
        assert carried_floor(memory, KEY, 3700.0, 37.6, 50.0, 10.0) == 37.6


HOUR = 3600.0
# A cheap band in the slots 1 ... 4 of a run: 20 points of charge per slot.
BAND = (0.0, 20.0, 20.0, 20.0, 20.0) + (0.0,) * 19


def _running(points: tuple[float, ...] = BAND, slots: int = 24, last: int = 14) -> PlanningFloor:
    """A floor of 50 % at the boundaries 0 ... ``last`` of a run that started in the window."""
    floor = _floor([(boundary, 0, 50.0) for boundary in range(last + 1)])
    return dataclasses.replace(floor, keys=(KEY,), refill_points=points[:slots])


def _times(start_hour: float, slots: int = 24) -> tuple[float, ...]:
    return tuple((start_hour + slot) * HOUR for slot in range(slots + 1))


def _held(start_hour: float, soc: float, floor: float, **values: Any) -> ReserveMemory:
    """The last run, one hour ago: it held the battery at ``soc`` with a floor of ``floor``."""
    times = _times(start_hour - 1.0)
    return ReserveMemory(times, (soc,) * len(times), {KEY: floor}, **values)


class TestLoweredFloorEnd:
    """A used floor is lowered until the next refill period, not to the end of the window."""

    def test_refill_end_is_the_end_of_the_first_period_that_can_refill(self) -> None:
        assert refill_end(BAND, 12.0, 14) == 5
        # Not enough in the whole band: there is no end before the occurrence ends.
        assert refill_end(BAND, 90.0, 14) is None
        # A period that is too short does not count, the next one does.
        two = (0.0, 20.0, 0.0, 0.0, 20.0, 20.0, 0.0)
        assert refill_end(two, 30.0, 7) == 6
        assert refill_end(two, 20.0, 7) == 2
        # The occurrence ends inside the second period: what is left of it is too short.
        assert refill_end(two, 30.0, 5) is None
        assert refill_end(two, 20.0, 5) == 2
        # A period up to the end of the occurrence ends with it.
        assert refill_end((0.0, 20.0, 20.0, 20.0), 30.0, 3) == 3
        assert refill_end((), 10.0, 14) is None
        assert refill_end((0.0,) * 24, 10.0, 14) is None

    def test_the_floor_is_lowered_until_the_end_of_the_refill_period(self) -> None:
        """A start at 38 % without a last plan, 10:00, the band 11:00-15:00."""
        floor = carry_running_floor(_running(), None, _times(10.0), 38.0, 10.0)
        assert floor.percents == (38.0,) * 5 + (50.0,) * 10
        assert floor.lowered_until == {KEY: 15.0 * HOUR}
        # More is missing than a weak band can refill: lowered to the end, and no end is kept.
        weak = _running((0.0, 5.0, 5.0, 5.0, 5.0) + (0.0,) * 19)
        floor = carry_running_floor(weak, None, _times(10.0), 10.0, 10.0)
        assert floor.percents == (10.0,) * 15
        assert floor.lowered_until == {}
        # Not below the floor: nothing changes.
        unchanged = _running()
        assert carry_running_floor(unchanged, None, _times(10.0), 60.0, 10.0) is unchanged

    def test_the_end_of_a_running_lowering_moves_earlier_but_not_later(self) -> None:
        """At 14:00 one hour of the band is left: 20 points, but 30 are missing."""
        at14 = _running(BAND[4:] + (0.0,) * 4, last=10)
        kept = _held(14.0, 20.0, 20.0, lowered_until={KEY: 15.0 * HOUR})
        floor = carry_running_floor(at14, kept, _times(14.0), 20.0, 10.0)
        assert floor.percents == (20.0,) + (50.0,) * 10
        assert floor.lowered_until == {KEY: 15.0 * HOUR}
        # Without the end of the last run the rest of the window would be lowered.
        fresh = carry_running_floor(at14, _held(14.0, 20.0, 20.0), _times(14.0), 20.0, 10.0)
        assert fresh.percents == (20.0,) * 11
        # The band got shorter (11:00-13:00): the earlier end applies.
        short = _running((0.0, 20.0, 20.0) + (0.0,) * 21)
        kept = _held(10.0, 38.0, 38.0, lowered_until={KEY: 15.0 * HOUR})
        floor = carry_running_floor(short, kept, _times(10.0), 38.0, 10.0)
        assert floor.percents == (38.0,) * 3 + (50.0,) * 12
        assert floor.lowered_until == {KEY: 13.0 * HOUR}
        # The band got longer again: the end that was kept stays.
        kept = _held(10.0, 38.0, 38.0, lowered_until={KEY: 13.0 * HOUR})
        floor = carry_running_floor(_running(), kept, _times(10.0), 38.0, 10.0)
        assert floor.percents == (38.0,) * 3 + (50.0,) * 12
        assert floor.lowered_until == {KEY: 13.0 * HOUR}

    def test_after_the_end_the_full_floor_applies_and_nothing_is_carried(self) -> None:
        """15:00: the lowering to 38 % with a sum of 12 points is over."""
        memory = _held(15.0, 38.0, 38.0, pending_percent=12.0, lowered_until={KEY: 15.0 * HOUR})
        assert carry_floor(memory, KEY, 15.0 * HOUR, 38.0, 50.0, 10.0) == (50.0, 0.0, 50.0)
        # One second before it still counts.
        assert carry_floor(memory, KEY, 15.0 * HOUR - 1.0, 38.0, 50.0, 10.0)[0] == 38.0
        # Consumption after the end starts a new lowering, here to the end of the window.
        at15 = _running((0.0,) * 24, last=9)
        floor = carry_running_floor(at15, memory, _times(15.0), 33.0, 10.0)
        assert floor.percents == (45.0,) * 10
        assert (floor.pending_percent, floor.lowered_until) == (5.0, {})

    def test_the_current_slot_refills_with_the_part_of_it_still_ahead(self) -> None:
        """A quarter of the current hour is left: a quarter of the charge of a whole slot."""
        problem = dataclasses.replace(_problem(30.0, 0.0), first_slot_fraction=0.25)
        points = PlanningRequest._refill_points(problem, 0, np.ones(4, dtype=bool))
        assert points.tolist() == pytest.approx([12.5, 50.0, 50.0, 50.0])

    def test_the_end_of_the_run_is_not_kept_as_the_end_of_a_lowering(self) -> None:
        """A run of four slots that ends inside the band: the next run sees further."""
        short = _running((20.0,) * 4, slots=4, last=4)
        floor = carry_running_floor(short, None, _times(11.0, slots=4), 38.0, 10.0)
        assert floor.percents == (38.0,) * 4 + (50.0,)
        assert floor.lowered_until == {}


class TestAutoReserveValue:
    """Reserve pricing with and without a profitable price spread."""

    def test_auto_value_lies_between_the_cheap_refill_and_the_expensive_price(self) -> None:
        # 16.5 / 26.5 ct, round trip 0.9: refill 18.33 ct, value halfway to 26.5 ct.
        value = auto_reserve_value([CHEAP, EXPENSIVE], [7e-5], 0.9, 0.95)
        assert value == pytest.approx((CHEAP / 0.9 + EXPENSIVE) / 2 * 1000)
        assert CHEAP / 0.9 * 1000 < value < EXPENSIVE * 1000

    def test_auto_value_with_a_flat_price_only_pays_for_pv_surplus(self) -> None:
        value = auto_reserve_value([1e-4] * 24, [7e-5] * 24, 0.9, 0.95)
        assert 7e-5 / 0.95 * 1000 < value < 1e-4 / 0.9 * 1000
        # A feed-in tariff above the refill: nothing pays, the reserve has no value.
        assert auto_reserve_value([1e-4] * 24, [1.2e-4] * 24, 0.9, 0.95) == 0.0
        assert auto_reserve_value([], [], 0.9, 0.95) == 0.0
        # Discharge losses must not make buying a stored kWh cheaper than its penalty.
        assert 0.095 < auto_reserve_value([1e-4], [9.5e-5], 0.9, 1.0) < 0.10

    def test_a_fixed_value_is_per_stored_kwh_in_the_refill_slots(self) -> None:
        """A fixed value prices a stored kWh, as the shortfall does: only charging losses count.

        16.5 ct through an inverter of 0.96 into a battery of 0.95 cost 18.1 ct per stored kWh,
        below a value of 0.19 EUR/kWh, although the whole round trip to the load (21.4 ct) lies
        above it.
        """
        battery = StorageParams(
            capacity_wh=10_000.0,
            initial_soc_pct=30.0,
            min_soc_pct=10.0,
            charging_efficiency=0.95,
            discharging_efficiency=0.95,
            max_charge_power_w=5_000.0,
            max_discharge_power_w=5_000.0,
        )
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(2),
            load_wh=np.zeros(2),
            import_price_per_wh=np.full(2, CHEAP),
            feed_in_tariff_per_wh=np.full(2, 7e-5),
            batteries=(battery,),
            inverters=(
                InverterParams(10_000.0, 0, dc_to_ac_efficiency=0.89, ac_to_dc_efficiency=0.96),
            ),
        )
        assert PlanningRequest._refill_slots(problem, 0, 0.19).all()
        assert not PlanningRequest._refill_slots(problem, 0, 0.18).any()
        # The automatic value is sized per kWh at the load: a refill has to pay back through the
        # whole round trip, so the same 0.19 does not refill there.
        assert not PlanningRequest._refill_slots(problem, 0, 0.19, automatic=True).any()

    def test_auto_value_stores_grid_energy_through_the_inverter(self) -> None:
        """Without a spread PV surplus is stored by the battery, grid energy also AC to DC."""
        value = auto_reserve_value([1e-4] * 24, [7e-5] * 24, 0.8, 0.95, 0.95 * 0.96)
        assert value == pytest.approx((7e-5 / 0.95 + 1e-4 / (0.95 * 0.96)) / 2 * 1000)
        # No stored kWh is bought for less than it costs through the inverter.
        assert value < 1e-4 / (0.95 * 0.96) * 1000

    @staticmethod
    def _grid_problem(inverter: InverterParams, max_charge_w: float = 5_000.0) -> PlanningProblem:
        """A lossless 10 kWh battery at 30 %, cheap import, no load and no PV."""
        battery = StorageParams(
            capacity_wh=10_000.0,
            initial_soc_pct=30.0,
            min_soc_pct=10.0,
            charging_efficiency=1.0,
            discharging_efficiency=1.0,
            max_charge_power_w=max_charge_w,
            max_discharge_power_w=5_000.0,
        )
        return PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(4),
            load_wh=np.zeros(4),
            import_price_per_wh=np.full(4, CHEAP),
            feed_in_tariff_per_wh=np.full(4, 7e-5),
            batteries=(battery,),
            inverters=(inverter,),
        )

    def test_no_refill_where_the_inverter_cannot_charge_from_the_grid(self) -> None:
        """An AC charge limit of 0: no refill slot and no grid charge in the refill points."""
        problem = self._grid_problem(InverterParams(10_000.0, 0, max_ac_charge_power_w=0.0))
        assert not PlanningRequest._refill_slots(problem, 0, 1.0).any()
        assert not PlanningRequest._refill_slots(problem, 0, 1.0, automatic=True).any()
        points = PlanningRequest._refill_points(problem, 0, np.ones(4, dtype=bool))
        assert points.tolist() == [0.0] * 4
        # The same battery behind an inverter that can charge it refills.
        able = self._grid_problem(InverterParams(10_000.0, 0))
        assert PlanningRequest._refill_slots(able, 0, 1.0).all()

    def test_refill_points_follow_the_ac_charge_limit(self) -> None:
        """2 kW AC charge limit on a 5 kW battery: 20 points per hour, as the simulation charges."""
        problem = self._grid_problem(InverterParams(10_000.0, 0, max_ac_charge_power_w=2_000.0))
        points = PlanningRequest._refill_points(problem, 0, np.ones(4, dtype=bool))
        assert points.tolist() == pytest.approx([20.0] * 4)
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 0] = 1.0
        result = simulate(problem, plan)
        assert result.charge_stored_wh[0, 0] / 10_000.0 * 100.0 == pytest.approx(points[0])

    def test_grid_charging_efficiency_is_read_at_the_charge_power(self) -> None:
        """A 400 W battery on a 10 kW inverter: the AC to DC curve at 4 % load, not at 100 %."""
        curve = ((0.0, 0.80), (0.04, 0.85), (1.0, 0.97))
        inverter = InverterParams(
            10_000.0, 0, ac_to_dc_efficiency=0.97, ac_to_dc_efficiency_curve=curve
        )
        problem = self._grid_problem(inverter, max_charge_w=400.0)
        grid_charging, _ = PlanningRequest._reserve_efficiencies(problem, 0)
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 0] = 1.0
        result = simulate(problem, plan)
        simulated = result.charge_stored_wh[0, 0] / result.battery_grid_charge_ac_wh[0, 0]
        assert grid_charging == pytest.approx(simulated, rel=1e-6)
        assert grid_charging < 0.86
        # 0.18 EUR per stored kWh: 16.5 ct pays through 0.97 (17.0 ct), not through 0.85 (19.4 ct).
        assert not PlanningRequest._refill_slots(problem, 0, 0.18).any()
        full = self._grid_problem(inverter, max_charge_w=10_000.0)
        assert PlanningRequest._refill_slots(full, 0, 0.18).all()


# --- the requirement of the planners ---------------------------------------------


class TestPlanningFloorRequirement:
    """Placement of the reserve requirement during search."""

    def test_planner_requirement_sits_where_the_plan_is_closest_to_the_floor(self) -> None:
        boundary = np.array([1, 2, 3])
        period = np.array([0, 0, 0])
        floor_wh = np.array([500.0, 500.0, 500.0])
        required = planning_floor_requirement(
            boundary, period, floor_wh, np.array([600.0, 700, 520, 650]), 600
        )
        assert required.tolist() == [0.0, 0.0, 500.0, 0.0, 0.0]

    def test_planner_requirement_placements_where_the_plan_holds_its_minimum(self) -> None:
        boundary = np.array([1, 2, 3, 4])
        period = np.array([0, 0, 0, 0])
        floor_wh = np.full(4, 500.0)
        soc = np.array([600.0, 400, 300, 300])
        first = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, "first")
        last = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, "last")
        tied = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, "all")
        whole = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, "period")
        assert first.tolist() == [0.0, 0.0, 500.0, 0.0, 0.0]
        assert last.tolist() == [0.0, 0.0, 0.0, 0.0, 500.0]
        assert tied.tolist() == [0.0, 0.0, 500.0, 500.0, 500.0]
        assert whole.tolist() == [0.0, 500.0, 500.0, 500.0, 500.0]

    def test_planner_requirement_counts_the_measured_shortfall_once(self) -> None:
        """Started below the floor: only going lower than the start costs anything."""
        boundary = np.array([0, 1, 2])
        period = np.array([0, 0, 0])
        floor_wh = np.array([500.0, 500.0, 500.0])
        required = planning_floor_requirement(
            boundary, period, floor_wh, np.array([400.0, 380.0]), 450.0
        )
        # 100 Wh are missing at the start already; boundary 1 is the lowest after it.
        assert required.tolist() == [0.0, 400.0, 0.0]

    def test_planner_requirement_of_an_accepted_depth_holds_every_boundary(self) -> None:
        """A depth lowers the floor at every boundary, never below the measured shortfall."""
        boundary = np.array([0, 1, 2, 3])
        period = np.array([0, 0, 0, 0])
        floor_wh = np.full(4, 500.0)
        soc = np.array([450.0, 600.0, 300.0])
        deep = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, depth_wh=120.0)
        assert deep.tolist() == [0.0, 380.0, 380.0, 380.0]
        # 50 Wh are missing at the start: a smaller depth cannot ask for more than that.
        shallow = planning_floor_requirement(boundary, period, floor_wh, soc, 300.0, depth_wh=20.0)
        assert shallow.tolist() == [0.0, 450.0, 450.0, 450.0]

    def test_search_finds_a_deeper_shortfall_that_pays(self) -> None:
        """Six slots at 30/10/30/30/12/40 ct, start 45 %, floor 50 % at boundaries 1-5.

        The best plan discharges in the expensive first slot and accepts a deeper largest
        shortfall (the value of 0.25 EUR/kWh is below the import price it saves), then charges
        less in the cheap slot. A requirement on one boundary or on all of them (their
        shortfalls added up) cannot price that; the accepted depths can (``floor_depths``).
        The search must be at least as good as the best of all 6^6 plans of six simple options.
        """
        slots = 6
        battery = StorageParams(
            capacity_wh=29_400.0,
            initial_soc_pct=45.0,
            min_soc_pct=10.0,
            max_charge_power_w=6000.0,
            max_discharge_power_w=6000.0,
            charge_rates=(0.0, 0.25, 0.5, 0.75, 1.0),
        )
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(slots),
            load_wh=np.full(slots, 1000.0),
            import_price_per_wh=np.array([30.0, 10.0, 30.0, 30.0, 12.0, 40.0]) / 100_000.0,
            feed_in_tariff_per_wh=np.full(slots, 7e-5),
            batteries=(battery,),
            inverters=(InverterParams(10_000.0, 0),),
        )
        floor = PlanningFloor(tuple(range(1, 6)), (0,) * 5, (50.0,) * 5, value_eur_per_kwh=0.25)
        objective = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
        options = [(0.0, 0.0), (0.0, 1.0), (0.25, 0.0), (0.5, 0.0), (0.75, 0.0), (1.0, 0.0)]
        codes = list(itertools.product(range(len(options)), repeat=slots))
        best = math.inf
        for start in range(0, len(codes), 5000):
            plans = []
            for code in codes[start : start + 5000]:
                plan = Plan.idle(problem)
                for slot, option in enumerate(code):
                    grid, discharge = options[option]
                    plan.battery_grid_charge[0, slot] = grid
                    plan.battery_discharge_limit[0, slot] = discharge
                plans.append(plan)
            best = min(best, float(np.min(objective.evaluate_batch(plans).total_eur)))
        found = DeviceSearch(problem, objective).solve().plan
        total = objective.evaluate(found, simulate(problem, found)).total_eur
        assert total <= best + 1e-6


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _settings(**values: Any) -> BatteriesCommonSettings:
    return BatteriesCommonSettings(device_id="battery1", **values)


def test_reserve_mode_defaults_to_window() -> None:
    assert _settings().reserve_mode == "window"
    assert _settings(reserve_mode="planning_floor").reserve_mode == "planning_floor"
    with pytest.raises(ValidationError):
        _settings(reserve_mode="floor")


class TestReserveValueSetting:
    """Validation of the configured reserve value."""

    def test_reserve_value_defaults_to_auto(self) -> None:
        assert OptimizationCommonSettings().penalties["battery_reserve_value"] == "auto"

    @pytest.mark.parametrize("value", ["auto", "AUTO", 0, 0.25, "0.3"])
    def test_reserve_value_accepts_auto_and_prices(self, value: Any) -> None:
        OptimizationCommonSettings(penalties={"battery_reserve_value": value})

    @pytest.mark.parametrize("value", [-0.1, float("nan"), float("inf"), "cheap", True, False])
    def test_reserve_value_rejects_negative_and_non_finite_values(self, value: Any) -> None:
        with pytest.raises(ValidationError):
            OptimizationCommonSettings(penalties={"battery_reserve_value": value})


# ---------------------------------------------------------------------------
# Objective
# ---------------------------------------------------------------------------


def _problem(soc_pct: float, load_w: float, slots: int = 4) -> PlanningProblem:
    """A lossless 10 kWh battery without PV."""
    battery = StorageParams(
        capacity_wh=10_000.0,
        initial_soc_pct=soc_pct,
        min_soc_pct=10.0,
        charging_efficiency=1.0,
        discharging_efficiency=1.0,
        max_charge_power_w=5_000.0,
        max_discharge_power_w=5_000.0,
    )
    return PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, load_w),
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.full(slots, 7e-5),
        batteries=(battery,),
        inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=5_000.0),),
    )


def _discharging(problem: PlanningProblem) -> Plan:
    """Discharging allowed in every slot (the idle plan)."""
    return Plan.idle(problem)


class TestReserveObjective:
    """Full and partial objective evaluations."""

    def test_the_penalty_counts_the_largest_shortfall_once_per_period(self) -> None:
        """60 % start, 1 kWh per slot: 50, 40, 30, 20 % at the slot boundaries 1 ... 4."""
        problem = _problem(60.0, 1000.0)
        plan = _discharging(problem)
        result = simulate(problem, plan)
        soc = [*result.soc_pct[0].tolist(), result.final_soc_wh[0] / 100.0]
        floor = _floor([(0, 0, 45.0), (1, 0, 45.0), (2, 1, 45.0), (3, 1, 45.0), (4, 1, 45.0)])
        settings = ObjectiveSettings(planning_floors=(floor,), reserve_value_eur_per_kwh=0.2)
        breakdown = Objective(problem, settings).evaluate(plan, result)
        # Period 0: 45 - 50 < 0, none. Period 1: 45 - soc[4] percent points of 10 kWh at 0.2 EUR.
        shortfall_kwh = (45.0 - soc[4]) / 100.0 * 10.0
        assert breakdown.reserve_penalty_eur == pytest.approx(0.2 * shortfall_kwh)
        without = Objective(problem, ObjectiveSettings()).evaluate(plan, result)
        assert breakdown.total_eur == pytest.approx(
            without.total_eur + breakdown.reserve_penalty_eur
        )
        batch = Objective(problem, settings).evaluate_batch([plan])
        assert batch.reserve_penalty_eur[0] == pytest.approx(breakdown.reserve_penalty_eur)
        assert batch.total_eur[0] == pytest.approx(breakdown.total_eur)

    def test_partial_evaluation_counts_earlier_boundaries_of_the_period(self) -> None:
        """A partial run from slot 2 still sees the lower SoC before it in the same period."""
        problem = _problem(60.0, 1000.0)
        plan = _discharging(problem)
        # Discharge in slot 0, charge from the grid in slot 1, hold afterwards.
        plan.battery_discharge_limit[0, 1:] = 0.0
        plan.battery_grid_charge[0, 1] = 0.4
        full = simulate(problem, plan)
        soc = [*full.soc_pct[0].tolist(), full.final_soc_wh[0] / 100.0]
        assert soc[1] < min(soc[2:])  # the lowest point lies before slot 2
        floor = _floor([(boundary, 0, 55.0) for boundary in range(5)])
        objective = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
        whole = objective.evaluate(plan, full).reserve_penalty_eur
        assert whole == pytest.approx((55.0 - soc[1]) / 100.0 * 10.0 * 0.2)
        partial = simulate(problem, plan, 2, full.soc_wh[:, 2])
        tail = objective.evaluate(plan, partial, full.soc_pct[:, :2]).reserve_penalty_eur
        assert tail == pytest.approx(whole)

    def test_the_value_of_a_floor_takes_precedence_over_the_settings(self) -> None:
        problem = _problem(60.0, 1000.0)
        plan = _discharging(problem)
        result = simulate(problem, plan)
        floor = _floor([(boundary, 0, 45.0) for boundary in range(5)])
        shared = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
        own = PlanningFloor(floor.boundaries, floor.periods, floor.percents, value_eur_per_kwh=0.4)
        doubled = Objective(problem, ObjectiveSettings(planning_floors=(own,)))
        assert doubled.evaluate(plan, result).reserve_penalty_eur == pytest.approx(
            2 * shared.evaluate(plan, result).reserve_penalty_eur
        )
        bad = PlanningFloor(floor.boundaries, floor.periods, floor.percents, value_eur_per_kwh=-1.0)
        with pytest.raises(ValueError):
            Objective(problem, ObjectiveSettings(planning_floors=(bad,)))

    def test_discharge_flag_stays_false_in_a_full_charge_hold(self) -> None:
        """Held slots of a full charge are no holds for the reserve."""
        base = _problem(60.0, 1000.0)
        battery = dataclasses.replace(base.batteries[0], full_charge_hold_slots=2)
        problem = dataclasses.replace(base, batteries=(battery,))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, :] = 0.0
        floor = _floor([(boundary, 0, 55.0) for boundary in range(5)])
        objective = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
        flags = reserve_discharge_allowed(problem, objective, plan, SearchSettings())
        assert not flags[0][:2].any()
        # Without the hold the same slots are holds for the reserve.
        free = dataclasses.replace(
            base, batteries=(dataclasses.replace(battery, full_charge_hold_slots=0),)
        )
        unheld = reserve_discharge_allowed(
            free,
            Objective(free, ObjectiveSettings(planning_floors=(floor,))),
            plan,
            SearchSettings(),
        )
        assert unheld[0][:2].all()

    def test_discharge_flag_is_set_where_discharging_costs_the_same(self) -> None:
        """Flat price equal to the terminal value: holding and discharging tie, so it is allowed.

        An executor that only sees the mode would otherwise import at the same price while the
        battery waits, against the purpose of the flag.
        """
        for soc in (55.0, 80.0):
            base = _problem(soc, 1000.0)
            problem = dataclasses.replace(
                base,
                inverters=(
                    InverterParams(
                        10_000.0,
                        0,
                        max_ac_charge_power_w=5_000.0,
                        dc_to_ac_efficiency=1.0,
                        ac_to_dc_efficiency=1.0,
                    ),
                ),
            )
            plan = Plan.idle(problem)
            plan.battery_discharge_limit[0, :] = 0.0
            floor = _floor([(boundary, 0, 50.0) for boundary in range(5)])
            settings = ObjectiveSettings(
                planning_floors=(floor,),
                terminal_value=TerminalValueSettings(mode="FIXED", fixed_price_per_wh=3e-4),
            )
            objective = Objective(problem, settings)
            held = objective.evaluate(plan, simulate(problem, plan))
            free = Plan.idle(problem)
            used = objective.evaluate(free, simulate(problem, free))
            assert used.total_eur - used.reserve_penalty_eur == pytest.approx(
                held.total_eur - held.reserve_penalty_eur, abs=1e-9
            )
            flags = reserve_discharge_allowed(problem, objective, plan, SearchSettings())
            assert flags[0].all()

    def test_discharge_flag_stays_false_where_a_trial_discharges_nothing(self) -> None:
        """No forecast load in slot 0: a trial there changes nothing, which is not a tie.

        1 kWh above the minimum state of charge, 10 / 10 / 40 ct, loads of 1 kWh from slot 1 on:
        the plan keeps the energy for the 40 ct slot. Released in slot 0, an unplanned load of
        1 kWh there would take it, and the 40 ct slot would import instead (0.50 instead of
        0.20 EUR).
        """
        base = _problem(20.0, 1000.0, slots=3)
        problem = dataclasses.replace(
            base,
            load_wh=np.array([0.0, 1000.0, 1000.0]),
            import_price_per_wh=np.array([1e-4, 1e-4, 4e-4]),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, :2] = 0.0
        floor = _floor([(boundary, 0, 20.0) for boundary in range(3)])
        objective = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
        flags = reserve_discharge_allowed(problem, objective, plan, SearchSettings())
        assert flags[0].tolist() == [False, False, True]

    def test_discharge_flags_are_released_one_after_the_other(self) -> None:
        """Two early slots that tie alone must not both take the energy kept for 40 ct.

        2 kWh above the minimum, loads of 1 kWh at 10 / 10 / 40 ct, terminal value 10 ct: the
        plan imports in the two cheap slots and discharges in the expensive one. Discharging in
        slot 0 or in slot 1 alone ties; in both, slot 2 imports at 40 ct (0.40 instead of
        0.20 EUR). Only the first of them is released.
        """
        base = _problem(30.0, 1000.0, slots=3)
        problem = dataclasses.replace(base, import_price_per_wh=np.array([1e-4, 1e-4, 4e-4]))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, :2] = 0.0
        floor = _floor([(boundary, 0, 20.0) for boundary in range(4)])
        settings = ObjectiveSettings(
            planning_floors=(floor,),
            terminal_value=TerminalValueSettings(mode="FIXED", fixed_price_per_wh=1e-4),
        )
        objective = Objective(problem, settings)
        flags = reserve_discharge_allowed(problem, objective, plan, SearchSettings())
        assert flags[0].tolist() == [True, False, True]
        # Following the flags imports 1 kWh less at 10 ct and leaves 1 kWh less, worth 10 ct.
        followed = plan.copy()
        followed.battery_discharge_limit[0, 0] = plan.battery_discharge_limit[0, 2]
        assert simulate(problem, followed).total_cost_eur == pytest.approx(0.1)
        assert simulate(problem, plan).total_cost_eur == pytest.approx(0.2)

    def test_two_batteries_held_in_the_same_slot_both_keep_their_flag(self) -> None:
        """Both at 50 % with a reserve of 50 %, 500 Wh load per slot, four slots.

        Discharging either battery alone ties (lossless, terminal value = import price). On top
        of the first battery's released slot the second one discharges nothing, as the first
        already covers the forecast load; that is no reason to block it for unplanned load.
        """
        base = _problem(50.0, 500.0)
        inverter = InverterParams(
            10_000.0,
            0,
            max_ac_charge_power_w=5_000.0,
            dc_to_ac_efficiency=1.0,
            ac_to_dc_efficiency=1.0,
        )
        problem = dataclasses.replace(
            base,
            batteries=(base.batteries[0], base.batteries[0]),
            inverters=(inverter, dataclasses.replace(inverter, battery_index=1)),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:, :] = 0.0
        floor = _floor([(boundary, 0, 50.0) for boundary in range(5)])
        settings = ObjectiveSettings(
            planning_floors=(floor, floor),
            terminal_value=TerminalValueSettings(mode="FIXED", fixed_price_per_wh=3e-4),
        )
        objective = Objective(problem, settings)
        flags = reserve_discharge_allowed(problem, objective, plan, SearchSettings())
        assert flags[0].all()
        assert flags[1].all()

    def test_without_planning_floor_the_objective_is_unchanged(self) -> None:
        problem = _problem(60.0, 1000.0)
        plan = _discharging(problem)
        result = simulate(problem, plan)
        empty = Objective(problem, ObjectiveSettings(planning_floors=(None,)))
        plain = Objective(problem, ObjectiveSettings())
        assert empty.evaluate(plan, result) == plain.evaluate(plan, result)
        assert not plain.has_planning_floor and plain.planning_floor(0) is None


# ---------------------------------------------------------------------------
# Planning from the configuration: the example of the issue
# ---------------------------------------------------------------------------

CHEAP, EXPENSIVE = 0.000165, 0.000265  # EUR/Wh
LOAD_W = 625.0  # 15 kWh per day
BATTERY: dict[str, Any] = {
    "min_soc_percentage": 10,
    "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
    "profile_adjustment": {"nominal_capacity_wh": 29400, "max_charge_power_w": 6000},
}
INVERTER: dict[str, Any] = {
    "battery_id": "storage",
    "profile_adjustment": {"nominal_power_w": 10000},
}
# The day from 05:00 (after the cheap charge) to midnight: its lowest point is the evening.
DAY_WINDOW = {"windows": [{"start_time": "05:00", "duration": "19 hours"}]}
FLOOR: dict[str, Any] = {
    "reserve_mode": "planning_floor",
    "reserve_soc_percentage": 50,
    "reserve_soc_time_windows": DAY_WINDOW,
}


def _two_prices(hour: int) -> float:
    return CHEAP if hour % 24 < 5 else EXPENSIVE


def _forecasts(
    pv_w: Optional[dict[int, float]] = None,
    price: Callable[[int], float] = _two_prices,
    load_w: float = LOAD_W,
) -> dict[str, Any]:
    """Hourly series from local midnight of DAY (the request reads them from there)."""
    hours = 48
    return {
        "pv_forecast_wh": [(pv_w or {}).get(hour % 24, 0.0) for hour in range(hours)],
        "total_load": [load_w] * hours,
        "electricity_price_per_wh": [price(hour) for hour in range(hours)],
        "feed_in_tariff_per_wh": [0.00007] * hours,
    }


async def _task(
    config_eos: ConfigEOS,
    soc: float,
    *,
    hour: int = 0,
    horizon: int = 24,
    battery: Optional[dict[str, Any]] = None,
    inverter: Optional[dict[str, Any]] = None,
    value: Any = "auto",
    pv_w: Optional[dict[int, float]] = None,
    price: Callable[[int], float] = _two_prices,
    load_w: float = LOAD_W,
) -> Any:
    extra: dict[str, Any] = {
        "optimization": {
            "algorithm": "OHMRAKEL42",
            "genetic": {
                "horizon_hours": horizon,
                "tail_horizon_hours": 0,
                "terminal_value_mode": "FIXED",
                "interval_sec": 3600,
            },
            "penalties": {"battery_reserve_value": value},
        }
    }
    return await resolve_task(
        config_eos,
        {
            "batteries": {"storage": {**BATTERY, **(battery or {})}},
            "inverters": {"inverter": {**INVERTER, **(inverter or {})}},
        },
        {"storage": soc},
        horizon=horizon,
        forecasts=_forecasts(pv_w, price, load_w),
        start=f"{DAY}T{hour:02d}:00:00+01:00",
        extra=extra,
    )


async def _plan(config_eos: ConfigEOS, soc: float, previous: Any = None, **kwargs: Any) -> Any:
    task = await _task(config_eos, soc, **kwargs)
    return task, run_planning(task, previous)


def _soc(outcome: Any) -> list[float]:
    result = outcome.result
    capacity = outcome.task.problem.batteries[0].capacity_wh
    return [*result.soc_pct[0].tolist(), float(result.final_soc_wh[0] / capacity * 100)]


async def _followed(
    config_eos: ConfigEOS, task: Any, outcome: Any, hour: int, *, after: int = 1, **kwargs: Any
) -> Any:
    """The task ``after`` hours later, the plan followed, with the warm start of the last run.

    As in the energy management, the warm start comes from the outcome's task (with the floor
    the run used).
    """
    capacity = task.problem.batteries[0].capacity_wh
    soc = float(outcome.result.soc_wh[0, after] / capacity * 100)
    previous = warm_start_of(outcome.task, outcome.plan)
    return soc, await _task(config_eos, soc, hour=hour, **kwargs), previous


def _flat(hour: int) -> float:
    return 0.0001


# One window from the morning to midnight with a cheap band at noon inside it.
LONG_WINDOW = {"windows": [{"start_time": "06:00", "duration": "18 hours"}]}


def _band_prices(hour: int) -> float:
    """10 ct 00-05 h, 13 ct 11-15 h, 30 ct otherwise [EUR/Wh]."""
    hour %= 24
    return 0.0001 if hour < 5 else 0.00013 if 11 <= hour < 15 else 0.0003


@pytest.mark.asyncio
class TestReservePlanning:
    """Planning and control for the example battery."""

    async def test_planning_floor_reaches_the_task_without_a_discharge_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await _task(config_eos, 30.0, battery=FLOOR)
        assert task.objective.reserve_targets == (None,)
        (floor,) = task.objective.planning_floors
        assert floor is not None and floor.count == 1
        assert task.problem.batteries[0].discharge_floor_pct is None
        # "auto": between the cheap refill and the expensive price. The refill counts the whole
        # way from the grid into the battery and to the load, with both inverter conversions;
        # the way into the battery as the simulation charges at the highest grid charge level.
        unit = task.problem.batteries[0]
        inverter = task.problem.inverters[0]
        quiet = dataclasses.replace(
            task.problem,
            pv_wh=np.zeros(task.problem.slots),
            load_wh=np.zeros(task.problem.slots),
        )
        plan = Plan.idle(quiet)
        plan.battery_discharge_limit[0, :] = 0.0
        plan.battery_grid_charge[0, 1] = max(unit.charge_rates)
        charged = simulate(quiet, plan)
        grid_charging = charged.charge_stored_wh[0, 1] / charged.battery_grid_charge_ac_wh[0, 1]
        round_trip = (
            grid_charging
            * unit.discharging_efficiency
            * reference_dc_to_ac_efficiency(inverter, task.problem.slot_duration_h)
        )
        assert round_trip < 0.9 * unit.charging_efficiency * unit.discharging_efficiency
        refill = CHEAP / round_trip * 1000
        assert floor.value_eur_per_kwh == pytest.approx((refill + EXPENSIVE * 1000) / 2)
        fixed = await _task(config_eos, 30.0, battery=FLOOR, value=0.2)
        assert fixed.objective.planning_floors[0].value_eur_per_kwh == pytest.approx(0.2)

    @pytest.mark.parametrize(("inverter_efficiency", "refilled"), [(1.0, True), (0.95, False)])
    async def test_the_auto_value_and_the_refill_count_the_inverter_losses(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        inverter_efficiency: float,
        refilled: bool,
    ) -> None:
        """28 ct for two hours, then 31.5 ct, no load, start at 30 %, battery 0.95 / 0.95.

        Through a lossless inverter energy bought at 28 ct breaks even at 31.0 ct, below the
        31.5 ct it saves later: the reserve is refilled. Through an inverter of 0.95 / 0.95 it
        breaks even at 34.4 ct, above every price of the run: nothing is bought for the reserve.
        """

        def price(hour: int) -> float:
            return 0.00028 if hour % 24 < 2 else 0.000315

        battery = {
            **FLOOR,
            "profile_adjustment": {
                **BATTERY["profile_adjustment"],
                "charge_efficiency": 0.95,
                "discharge_efficiency": 0.95,
            },
        }
        inverter = {
            "profile_adjustment": {
                **INVERTER["profile_adjustment"],
                "ac_to_dc_efficiency": inverter_efficiency,
                "dc_to_ac_efficiency": inverter_efficiency,
            }
        }
        task, outcome = await _plan(
            config_eos, 30.0, battery=battery, inverter=inverter, price=price, load_w=0.0
        )
        round_trip = 0.95 * 0.95 * inverter_efficiency * inverter_efficiency
        (floor,) = task.objective.planning_floors
        bought_kwh = float(outcome.result.battery_grid_charge_ac_wh[0].sum()) / 1000.0
        if refilled:
            assert floor.value_eur_per_kwh == pytest.approx((280.0 / round_trip + 315.0) / 2000)
            assert bought_kwh > 0.0
            assert outcome.plan.battery_grid_charge[0, 2:].sum() == 0.0
            assert min(_soc(outcome)[5:]) >= 50.0 - 2.5
        else:
            # No price of the run pays for the losses: the value stays below a grid refill.
            assert 280.0 / round_trip > 315.0
            assert bought_kwh == 0.0
            assert floor.value_eur_per_kwh < 0.28 / (0.95 * inverter_efficiency)
        refill_slots = PlanningRequest._refill_slots(
            task.problem, 0, floor.value_eur_per_kwh, automatic=True
        )
        assert bool(refill_slots[:2].all()) is refilled
        assert not refill_slots[2:].any()

    async def test_window_mode_set_explicitly_plans_exactly_as_before(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Explicit window mode gives the same plan as the default."""
        window = {"reserve_soc_percentage": 50, "reserve_soc_time_windows": DAY_WINDOW}
        task_a, default = await _plan(config_eos, 30.0, battery=window)
        task_b, explicit = await _plan(
            config_eos, 30.0, battery={**window, "reserve_mode": "window"}
        )
        assert task_a.objective == task_b.objective
        assert task_b.objective.planning_floors == (None,)
        for name in ("battery_grid_charge", "battery_discharge_limit", "battery_pv_charge"):
            assert np.array_equal(getattr(default.plan, name), getattr(explicit.plan, name))
        assert default.solution.objective == explicit.solution.objective

    async def test_without_reserve_the_night_charge_only_covers_the_day(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Without a reserve the plan runs the battery down to its minimum."""
        _, outcome = await _plan(config_eos, 30.0)
        soc = _soc(outcome)
        assert min(soc[5:]) < 20.0
        assert "reserve_penalty_eur" not in outcome.solution.objective

    async def test_night_charge_keeps_the_lowest_point_of_the_day_at_the_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task, outcome = await _plan(config_eos, 30.0, battery=FLOOR)
        soc = _soc(outcome)
        plan = outcome.plan
        # About 50 %: the charge levels are steps of 1.5 kWh (5 % of the battery).
        assert min(soc[5:]) >= 50.0 - 2.5
        # Charged at 16.5 ct only; never at 26.5 ct.
        assert plan.battery_grid_charge[0, :5].sum() > 0.0
        assert plan.battery_grid_charge[0, 5:].sum() == 0.0
        # The battery covers the load all day: the floor is no hold.
        assert (plan.battery_discharge_limit[0, 5:] > 0.0).all()
        # At most the 2.5 points of the tolerance above: 0.74 kWh at 0.20 EUR.
        assert outcome.solution.objective["reserve_penalty_eur"] <= 0.15
        assert check_plan(task.problem, plan, task.space, task.search) == []

    async def test_first_run_inside_the_window_uses_the_full_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A first reading above the reserve keeps the configured floor."""
        task = await _task(config_eos, 57.0, hour=16, battery=FLOOR)
        assert carry_planning_floors(task, None) is task
        (floor,) = task.objective.planning_floors
        assert floor is not None and floor.count == 2 and floor.running_period == 0
        assert set(floor.percents) == {50.0}

    async def test_a_followed_plan_keeps_the_floor_with_a_refill_inside_the_window(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Review point 1: a cheap slot inside the window refills; following the plan is no use.

        10 ct 00-05 h, 13 ct 11-15 h, 30 ct otherwise. The battery dips below the floor before the
        noon refill without anything unplanned happening: the floor of the running occurrence stays.
        """

        def price(hour: int) -> float:
            hour %= 24
            return 0.0001 if hour < 5 else 0.00013 if 11 <= hour < 15 else 0.0003

        task, outcome = await _plan(config_eos, 30.0, hour=4, battery=FLOOR, price=price)
        for hour in range(5, 9):
            soc, task, previous = await _followed(
                config_eos, task, outcome, hour, battery=FLOOR, price=price
            )
            carried = carry_planning_floors(task, previous)
            (floor,) = carried.objective.planning_floors
            assert floor is not None
            assert floor.period_floor(floor.running_period) == pytest.approx(50.0, abs=0.01)
            outcome = run_planning(task, previous)

    async def test_used_floor_is_not_held_nor_refilled_at_the_expensive_price(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The example of the issue: a 3 kWh dryer at 15:00 that the plan did not contain.

        The run at 16:00 measures 3 kWh (10.2 points) less than the 15:00 plan expected. That
        plan would have kept 3 points above the floor at midnight; the floor of the day drops by
        the other 7.2, so the battery keeps covering the load as planned (no hold, no import at
        26.5 ct to refill) and is refilled in the next night for the next day.
        """
        task15, outcome15 = await _plan(config_eos, 75.0, hour=15, battery=FLOOR)
        capacity = task15.problem.batteries[0].capacity_wh
        expected = float(outcome15.result.soc_wh[0, 1] / capacity * 100)
        measured = expected - 3000.0 / capacity * 100
        # 16:00 ... 24:00 are the boundaries 1 ... 9 of the 15:00 plan.
        spare = min(_soc(outcome15)[1:10]) - 50.0
        assert 2.0 < spare < 4.0
        previous = warm_start_of(outcome15.task, outcome15.plan)
        task, outcome = await _plan(config_eos, measured, previous, hour=16, battery=FLOOR)
        (floor,) = outcome.task.objective.planning_floors
        assert floor is not None
        used = expected - measured - spare
        assert floor.period_floor(0) == pytest.approx(50.0 - used, abs=0.01)
        assert floor.period_floor(1) == 50.0  # the next occurrence: the full floor
        soc = _soc(outcome)
        plan = outcome.plan
        # 16:00 ... 24:00 are slots 0 ... 7, the night 00:00-05:00 slots 8 ... 12.
        assert plan.battery_grid_charge[0, :8].sum() == 0.0
        assert (plan.battery_discharge_limit[0, :8] > 0.0).all()
        assert soc[8] < 45.0
        assert plan.battery_grid_charge[0, 8:13].sum() > 0.0
        assert min(soc[13:]) >= 50.0 - 2.5
        frame = outcome.optimization_solution.solution.to_dataframe()
        assert frame["storage_discharge_allowed"].iloc[:8].eq(1.0).all()
        assert check_plan(task.problem, plan, task.space, task.search) == []
        # The used floor stays used in the following run of the same occurrence.
        _, task17, previous17 = await _followed(config_eos, task, outcome, 17, battery=FLOOR)
        (floor17,) = carry_planning_floors(task17, previous17).objective.planning_floors
        assert floor17 is not None
        assert floor17.period_floor(0) == pytest.approx(floor.period_floor(0), abs=0.01)

    async def test_kept_floor_is_held_when_going_below_costs_more(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Starting exactly at the reserve keeps the configured floor."""
        _, outcome = await _plan(config_eos, 50.0, hour=16, battery=FLOOR)
        assert min(_soc(outcome)[:9]) >= 50.0 - 2.5
        assert min(_soc(outcome)[13:]) >= 50.0 - 2.5

    async def test_a_value_below_the_refill_price_does_not_refill(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The value decides: at 0.10 EUR/kWh a night refill at 16.5 ct does not pay."""
        _, plain = await _plan(config_eos, 30.0)  # first: the settings of a run carry over
        _, cheap = await _plan(config_eos, 30.0, battery=FLOOR, value=0.10)
        assert min(_soc(cheap)[5:]) < 20.0
        assert cheap.plan.battery_grid_charge.sum() == pytest.approx(
            plain.plan.battery_grid_charge.sum(), abs=0.5
        )

    async def test_pv_surplus_refills_the_floor_instead_of_the_grid(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Before a sunny day the night charge leaves room for the PV that arrives later."""
        sunny = {hour: 4000.0 for hour in range(10, 15)}  # 20 kWh, 16.9 kWh surplus at 10-15 h
        _, dark = await _plan(config_eos, 30.0, battery=FLOOR)
        _, sun = await _plan(config_eos, 30.0, battery=FLOOR, pv_w=sunny)
        soc = _soc(sun)
        assert sun.plan.battery_grid_charge.sum() < dark.plan.battery_grid_charge.sum()
        assert min(soc[5:]) >= 50.0 - 0.5
        # The floor is reached by the PV: less charged in the night than without sun.
        assert soc[5] < _soc(dark)[5] - 5.0

    async def test_slots_held_only_for_the_floor_allow_discharging(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A value above the import price holds the battery before the window opens.

        Window 12:00-24:00, run at 06:00 at 50 %: discharging before noon would cost more of the
        floor (0.60 EUR/kWh) than it saves (26.5 ct), so the plan holds. The hold is only for the
        floor, so the flag allows unplanned consumption to use it.
        """
        noon = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {
                "windows": [{"start_time": "12:00", "duration": "12 hours"}]
            },
        }
        _, outcome = await _plan(config_eos, 50.0, hour=6, battery=noon, value=0.60)
        plan = outcome.plan
        frame = outcome.optimization_solution.solution.to_dataframe()
        held = (plan.battery_discharge_limit[0] == 0.0) & (plan.battery_grid_charge[0] == 0.0)
        assert held[:6].any()
        allowed = frame["storage_discharge_allowed"].to_numpy()
        assert (allowed[:6][held[:6]] == 1.0).all()
        # The instructions keep the mode of the plan; only the flag tells the executor.
        assert frame["storage_non_export_op_mode"].to_numpy()[:6][held[:6]].max() == 1.0

    async def test_a_fixed_value_above_a_flat_price_refills_the_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Review point 2: 10 ct all day, value 0.20 EUR/kWh, start at 30 %.

        The plan sits at its lowest SoC at many boundaries; the search tries more than the first of
        them and finds the refill that the objective prefers.
        """
        task, outcome = await _plan(config_eos, 30.0, battery=FLOOR, value=0.2, price=_flat)
        assert outcome.plan.battery_grid_charge[0].sum() > 0.0
        assert min(_soc(outcome)[5:]) >= 50.0 - 2.5
        objective = Objective(task.problem, task.objective)
        idle = Plan.idle(task.problem)
        without_refill = objective.evaluate(idle, simulate(task.problem, idle)).total_eur
        assert outcome.solution.objective["total_eur"] < without_refill

    @pytest.mark.parametrize("horizon", [24, 48])
    async def test_the_auto_value_never_refills_from_the_grid_at_a_flat_price(
        self, config_eos: ConfigEOS, fake_measurement: Any, horizon: int
    ) -> None:
        """A grid refill at a flat price costs more than the consumption it covers would later."""
        _, outcome = await _plan(config_eos, 30.0, battery=FLOOR, price=_flat, horizon=horizon)
        assert outcome.plan.battery_grid_charge.sum() == 0.0
        # PV surplus still refills it.
        sunny = {hour: 4000.0 for hour in range(10, 15)}
        _, sun = await _plan(
            config_eos, 30.0, battery=FLOOR, price=_flat, pv_w=sunny, horizon=horizon
        )
        assert sun.plan.battery_grid_charge.sum() == 0.0
        assert max(_soc(sun)[10:16]) > 50.0

    @pytest.mark.parametrize(
        "windows",
        [
            [{"start_time": "08:00", "duration": "1 hour"}],
            [
                {"start_time": "08:00", "duration": "1 hour"},
                {"start_time": "12:00", "duration": "1 hour"},
            ],
        ],
    )
    async def test_two_windows_before_the_cheap_night_buy_nothing_expensive(
        self, config_eos: ConfigEOS, fake_measurement: Any, windows: list[dict[str, Any]]
    ) -> None:
        """Start at 06:00 at the minimum, no load, 26.5 ct until midnight, windows 08-09 h (12-13 h).

        One stored kWh covers both windows. With the value counted per window, the second window
        made a grid charge at 26.5 ct pay; it is worth the value once.
        """
        battery = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {"windows": windows},
        }
        _, outcome = await _plan(config_eos, 10.0, hour=6, battery=battery, load_w=0.0)
        # 06:00 ... 24:00 are slots 0 ... 17, all at 26.5 ct.
        assert outcome.plan.battery_grid_charge[0, :18].sum() == 0.0
        floor = outcome.task.objective.planning_floors[0]
        assert floor.count == len(windows)
        assert set(floor.groups) == {0}

    async def test_a_second_window_does_not_weaken_the_first_one(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Review r3 point 1: 00:00 at 10 %, windows 08-09 h and 20-21 h in one refill group.

        With the value shared as V/n per window, a plan that is short only in the later window
        paid V/2 and dropped to about 20 % at 20-21 h. The group counts its largest shortfall
        once at the full value, so the evening keeps the floor as with that window alone.
        """
        windows = [
            {"start_time": "08:00", "duration": "1 hour"},
            {"start_time": "20:00", "duration": "1 hour"},
        ]
        battery = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {"windows": windows},
        }
        _, outcome = await _plan(config_eos, 10.0, battery=battery)
        floor = outcome.task.objective.planning_floors[0]
        assert floor.groups == (0, 0)
        soc = _soc(outcome)
        assert min(soc[20:22]) >= 50.0 - 2.5
        assert min(soc[8:10]) >= 50.0 - 2.5
        # Charged in the cheap night only.
        assert outcome.plan.battery_grid_charge[0, 5:].sum() == 0.0

    async def test_a_few_watts_of_pv_surplus_do_not_split_a_group(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Review r3 point 4: 5 W surplus at 10 h between windows 08-09 h and 12-13 h."""
        windows = [
            {"start_time": "08:00", "duration": "1 hour"},
            {"start_time": "12:00", "duration": "1 hour"},
        ]
        battery = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {"windows": windows},
        }
        _, small = await _plan(config_eos, 10.0, battery=battery, pv_w={10: LOAD_W + 5.0})
        _, none = await _plan(config_eos, 10.0, battery=battery)
        assert small.task.objective.planning_floors[0].groups == (0, 0)
        assert small.plan.battery_grid_charge[0].sum() == pytest.approx(
            none.plan.battery_grid_charge[0].sum(), abs=0.3
        )

    @pytest.mark.parametrize("switchable", [True, False])
    async def test_each_battery_gets_its_own_reachable_charge(
        self, config_eos: ConfigEOS, fake_measurement: Any, switchable: bool
    ) -> None:
        """Review r3 point 2: batteries a and b, a floor 16-22 h only on b, PV 4 kW 9-15 h.

        One simulation for both gave all PV to a, so b's cap stayed at 10 % even where a may
        switch its PV charge off. Each battery now has its own course, in which the batteries
        that may switch PV off take none; a battery that cannot keeps taking it first, and
        then b's reserve is out of reach and costs nothing.
        """
        floor_b = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {
                "windows": [{"start_time": "16:00", "duration": "6 hours"}]
            },
        }
        devices = {
            "batteries": {
                "a": {**BATTERY, "pv_charge_switchable": switchable},
                "b": {**BATTERY, **floor_b},
            },
            "inverters": {
                "inverter_a": {**INVERTER, "battery_id": "a"},
                "inverter_b": {**INVERTER, "battery_id": "b"},
            },
        }
        extra = {
            "optimization": {
                "algorithm": "OHMRAKEL42",
                "genetic": {
                    "horizon_hours": 24,
                    "tail_horizon_hours": 0,
                    "terminal_value_mode": "FIXED",
                    "interval_sec": 3600,
                },
                "penalties": {"battery_reserve_value": "auto"},
            }
        }
        pv = {hour: 4000.0 for hour in range(9, 15)}
        task = await resolve_task(
            config_eos,
            devices,
            {"a": 10.0, "b": 10.0},
            horizon=24,
            forecasts=_forecasts(pv),
            start=f"{DAY}T06:00:00+01:00",
            extra=extra,
        )
        index = list(task.battery_ids).index("b")
        floor = task.objective.planning_floors[index]
        assert floor is not None
        outcome = run_planning(task, None)
        if not switchable:
            assert max(floor.effective_percents) == pytest.approx(10.0, abs=0.5)
            assert outcome.breakdown.reserve_penalty_eur == pytest.approx(0.0, abs=1e-6)
            return
        assert min(floor.effective_percents) >= 50.0 - 1e-6
        capacity = task.problem.batteries[index].capacity_wh
        soc_b = [
            *outcome.result.soc_pct[index].tolist(),
            float(outcome.result.final_soc_wh[index] / capacity * 100),
        ]
        # 06:00 is slot 0: the window 16-22 h covers boundaries 10 ... 16.
        assert min(soc_b[10:17]) >= 50.0 - 2.5

    @pytest.mark.parametrize("switchable", [True, False])
    async def test_pv_another_battery_takes_first_does_not_split_a_group(
        self, config_eos: ConfigEOS, fake_measurement: Any, switchable: bool
    ) -> None:
        """Batteries a and b, windows 08-09 h and 18-19 h only on b, PV 3 kW 11-15 h.

        a comes first in inverter order and takes all of the surplus (9.5 kWh into 23.5 kWh of
        room). Where a cannot switch its PV charge off, b gets none of it: there is no chance to
        refill b between its windows, so they are one refill group and the PV is no refill of b.
        Where a may switch it off, the PV refills b and splits the group.
        """
        windows = [
            {"start_time": "08:00", "duration": "1 hour"},
            {"start_time": "18:00", "duration": "1 hour"},
        ]
        floor_b = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {"windows": windows},
        }
        devices = {
            "batteries": {
                "a": {**BATTERY, "pv_charge_switchable": switchable},
                "b": {**BATTERY, **floor_b},
            },
            "inverters": {
                "inverter_a": {**INVERTER, "battery_id": "a"},
                "inverter_b": {**INVERTER, "battery_id": "b"},
            },
        }
        extra = {
            "optimization": {
                "algorithm": "OHMRAKEL42",
                "genetic": {
                    "horizon_hours": 24,
                    "tail_horizon_hours": 0,
                    "terminal_value_mode": "FIXED",
                    "interval_sec": 3600,
                },
                "penalties": {"battery_reserve_value": "auto"},
            }
        }
        pv = {hour: 3000.0 for hour in range(11, 15)}
        task = await resolve_task(
            config_eos,
            devices,
            {"a": 20.0, "b": 30.0},
            horizon=24,
            forecasts=_forecasts(pv, _flat),
            start=f"{DAY}T06:00:00+01:00",
            extra=extra,
        )
        index = list(task.battery_ids).index("b")
        floor = task.objective.planning_floors[index]
        assert floor is not None and floor.count == 2
        # 06:00 is slot 0: the PV hours 11-15 h are slots 5 ... 8.
        if switchable:
            assert floor.groups == (0, 1)
            assert min(floor.refill_points[5:9]) > 1.0
        else:
            assert floor.groups == (0, 0)
            assert max(floor.refill_points[5:9]) == pytest.approx(0.0, abs=1e-9)

    async def test_pv_another_battery_takes_first_on_the_second_day(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """As above over 48 h: a discharges for the load overnight and takes the PV again.

        Windows 08-09 h and 18-19 h every day on b, PV 3.5 kW 11-15 h on both days, a at 60 %
        first in inverter order and not switchable. In the helper simulation a must not hold its
        charge, or it is full after day one and b would get the PV of day two as a refill that splits
        the windows of day two into groups.
        """
        windows = [
            {"start_time": "08:00", "duration": "1 hour"},
            {"start_time": "18:00", "duration": "1 hour"},
        ]
        devices = {
            "batteries": {
                "a": {**BATTERY, "pv_charge_switchable": False},
                "b": {
                    **BATTERY,
                    "reserve_mode": "planning_floor",
                    "reserve_soc_percentage": 50,
                    "reserve_soc_time_windows": {"windows": windows},
                },
            },
            "inverters": {
                "inverter_a": {**INVERTER, "battery_id": "a"},
                "inverter_b": {**INVERTER, "battery_id": "b"},
            },
        }
        extra = {
            "optimization": {
                "algorithm": "OHMRAKEL42",
                "genetic": {
                    "horizon_hours": 48,
                    "tail_horizon_hours": 0,
                    "terminal_value_mode": "FIXED",
                    "interval_sec": 3600,
                },
                "penalties": {"battery_reserve_value": "auto"},
            }
        }
        pv = {hour: 3500.0 for hour in range(11, 15)}
        task = await resolve_task(
            config_eos,
            devices,
            {"a": 60.0, "b": 30.0},
            horizon=48,
            forecasts=_forecasts(pv, _flat),
            start=f"{DAY}T00:00:00+01:00",
            extra=extra,
        )
        index = list(task.battery_ids).index("b")
        floor = task.objective.planning_floors[index]
        assert floor is not None and floor.count == 4
        # 00:00 is slot 0: the PV hours are slots 11 ... 14 and 35 ... 38.
        assert max(floor.refill_points[11:15]) == pytest.approx(0.0, abs=1e-9)
        assert max(floor.refill_points[35:39]) == pytest.approx(0.0, abs=1e-9)
        assert len(set(floor.groups)) == 1

    async def test_a_window_after_expensive_hours_buys_nothing_expensive(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """06:00 at the minimum, 1 window 08-09 h, normal load, 26.5 ct until midnight.

        Energy bought before the window and used after it costs only the battery losses, yet it
        would earn the full value: the floor is capped at what holding and refill slots reach.
        """
        battery = {
            "reserve_mode": "planning_floor",
            "reserve_soc_percentage": 50,
            "reserve_soc_time_windows": {
                "windows": [{"start_time": "08:00", "duration": "1 hour"}]
            },
        }
        _, outcome = await _plan(config_eos, 10.0, hour=6, battery=battery)
        assert outcome.plan.battery_grid_charge[0, :18].sum() == 0.0
        floor = outcome.task.objective.planning_floors[0]
        assert max(floor.effective_percents) == pytest.approx(10.0, abs=0.5)
        assert set(floor.percents) == {50.0}

    async def test_a_missed_night_charge_waits_for_the_next_cheap_night(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """06:00 at 30 % inside the day window: no refill at 26.5 ct, the next night refills."""
        _, outcome = await _plan(config_eos, 30.0, hour=6, battery=FLOOR)
        plan = outcome.plan
        # 06:00 ... 24:00 are slots 0 ... 17, the next night 00:00-05:00 slots 18 ... 22.
        assert plan.battery_grid_charge[0, :18].sum() == 0.0
        assert plan.battery_grid_charge[0, 18:23].sum() > 0.0
        assert min(_soc(outcome)[23:]) >= 50.0 - 2.5

    async def test_arbitrage_outside_the_refill_slots_is_kept(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """29 ct before a 40 ct peak pays without the reserve; the reserve adds nothing to it.

        The auto value is about 31 ct (halfway from 20 ct / 0.9 to 40 ct), so 29 ct / 0.9 is no
        refill slot. The cap of the floor must not take this charge away from the plan.
        """

        def price(hour: int) -> float:
            hour %= 24
            if hour < 5:
                return 0.0002
            if hour < 10:
                return 0.00029
            return 0.0004 if 17 <= hour < 21 else 0.0003

        _, plain = await _plan(config_eos, 10.0, hour=6, price=price)
        _, floor = await _plan(config_eos, 10.0, hour=6, battery=FLOOR, price=price)
        assert plain.plan.battery_grid_charge[0, :4].sum() > 0.0
        assert floor.plan.battery_grid_charge[0, :18].sum() == pytest.approx(
            plain.plan.battery_grid_charge[0, :18].sum(), abs=0.5
        )

    async def test_daily_windows_with_a_cheap_night_between_them_count_each(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A 48-hour run over two days: the night refill separates the occurrences."""
        _, outcome = await _plan(config_eos, 30.0, battery=FLOOR, horizon=48)
        floor = outcome.task.objective.planning_floors[0]
        assert floor.count == 2 and floor.groups == (0, 1)
        soc = _soc(outcome)
        assert min(soc[5:24]) >= 50.0 - 2.5
        assert min(soc[29:48]) >= 50.0 - 2.5
        assert outcome.plan.battery_grid_charge[0, 24:29].sum() > 0.0

    @pytest.mark.parametrize("soc", [49.95, 50.0, 50.2])
    async def test_window_mode_flag_is_true_where_the_battery_is_held_for_the_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any, soc: float
    ) -> None:
        """Review point 3: the trial runs without the discharge floor of the window reserve."""
        window = {"reserve_soc_percentage": 50, "reserve_soc_time_windows": DAY_WINDOW}
        _, outcome = await _plan(config_eos, soc, hour=8, battery=window)
        plan = outcome.plan
        frame = outcome.optimization_solution.solution.to_dataframe()
        # 08:00 ... 24:00: held at the reserve or discharging, the battery may cover more load;
        # slots that charge back to the reserve from the grid are no holds.
        free = (plan.battery_grid_charge[0, :16] == 0.0) & (plan.battery_export[0, :16] == 0.0)
        assert free.sum() >= 14
        assert (frame["storage_discharge_allowed"].to_numpy()[:16][free] == 1.0).all()

    async def test_no_discharge_flag_without_a_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        _, outcome = await _plan(config_eos, 30.0)
        frame = outcome.optimization_solution.solution.to_dataframe()
        assert "storage_discharge_allowed" not in frame.columns

    @pytest.mark.parametrize("allowed", [1.0, 0.0, None])
    async def test_home_assistant_battery_instruction_carries_the_flag(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        monkeypatch: pytest.MonkeyPatch,
        allowed: Optional[float],
    ) -> None:
        """The battery entity gets ``discharge_allowed`` from the solution row of the current slot."""
        from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
        from akkudoktoreos.core.coreabc import get_ems
        from akkudoktoreos.core.emplan import FRBCInstruction
        from akkudoktoreos.core.ems import EnergyManagementStage
        from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame

        _, outcome = await _plan(config_eos, 57.0, hour=16, battery=FLOOR)
        frame = outcome.optimization_solution.solution.to_dataframe()
        if allowed is None:
            frame = frame.drop(columns=["storage_discharge_allowed"])
        else:
            frame["storage_discharge_allowed"] = 1.0 - allowed
            frame.loc[frame.index[1], "storage_discharge_allowed"] = allowed
        solution = outcome.optimization_solution.model_copy(
            update={
                "solution": PydanticDateTimeDataFrame.from_dataframe(frame),
                "valid_until": None,
            }
        )
        active = next(
            item
            for item in outcome.energy_management_plan.instructions
            if item.resource_id == "storage" and isinstance(item, FRBCInstruction)
        )
        moment = solution.solution.to_dataframe().index[1]
        fake_plan = MagicMock()
        fake_plan.get_active_instructions.return_value = [active]
        instances: dict[Any, Any] = HomeAssistantAdapter._instances
        monkeypatch.delitem(instances, HomeAssistantAdapter, raising=False)
        ems = get_ems()
        with (
            patch("pandas.Timestamp.now", return_value=moment),
            patch.object(type(ems), "plan", return_value=fake_plan),
            patch.object(type(ems), "optimization_solution", return_value=solution),
            patch.object(type(ems), "stage", return_value=EnergyManagementStage.CONTROL_DISPATCH),
        ):
            adapter = HomeAssistantAdapter()
            entity = adapter._entity_id_from_resource_id("storage")
            config_eos.set_nested_value(
                "adapter/homeassistant/device_instruction_entity_ids", [entity]
            )
            with patch.object(HomeAssistantAdapter, "set_entity_state") as state:
                await adapter._update_data()
        fake_plan.get_active_instructions.assert_called_once_with(
            to_datetime(moment.to_pydatetime(), in_timezone="UTC")
        )
        calls = [call for call in state.call_args_list if call.args[0] == entity]
        assert calls
        attributes = calls[-1].args[2]
        if allowed is None:
            assert "discharge_allowed" not in attributes
        else:
            assert attributes["discharge_allowed"] is (allowed == 1.0)


@pytest.mark.asyncio
class TestReserveReplanning:
    """Exercise the warm start with measurements from the previous hour."""

    async def test_missed_charge_before_opening(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        _, before = await _plan(config_eos, 20.0, hour=4, battery=FLOOR)
        assert before.plan.battery_grid_charge[0, 0] > 0
        measured = _soc(before)[1] - 3000 / 29400 * 100
        task = await _task(config_eos, measured, hour=5, battery=FLOOR)
        assert carry_planning_floors(task, warm_start_of(before.task, before.plan)) is task

    async def test_opening_beyond_the_previous_horizon(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        _, before = await _plan(config_eos, 20.0, hour=4, horizon=1, battery=FLOOR)
        previous = warm_start_of(before.task, before.plan)
        assert not previous.reserve
        task = await _task(config_eos, 20.0, hour=5, battery=FLOOR)
        assert carry_planning_floors(task, previous) is task

    async def test_after_restart_only_the_active_floor_is_capped(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        _, outcome = await _plan(config_eos, 37.6, hour=16, battery=FLOOR)
        floor = outcome.task.objective.planning_floors[0]
        assert floor.period_floor(0) == pytest.approx(37.6)
        assert floor.period_floor(1) == 50.0
        frame = outcome.optimization_solution.solution.to_dataframe()
        assert frame["storage_discharge_allowed"].iloc[:8].eq(1.0).all()
        assert not outcome.plan.battery_grid_charge[0, :8].any()

    @pytest.mark.parametrize("load_w", [0.0, 500.0])
    @pytest.mark.parametrize("restart", [False, True])
    async def test_a_used_floor_is_refilled_in_the_cheap_band_of_a_long_window(
        self, config_eos: ConfigEOS, fake_measurement: Any, load_w: float, restart: bool
    ) -> None:
        """One window 06:00-24:00; 10 ct 00-05 h, 13 ct 11-15 h, 30 ct otherwise.

        The run at 10:00 measures 12 points less than the 09:00 plan expected (or starts at 38 %
        without a last plan). The floor is lowered only until the end of the cheap band, in which
        the missing charge can be refilled: from 15:00 on the configured floor applies again, as
        it does with two windows 06:00-11:00 and 15:00-24:00.
        """
        battery = {**FLOOR, "reserve_soc_time_windows": LONG_WINDOW}
        previous, measured = None, 38.0
        if not restart:
            _, at9 = await _plan(
                config_eos, 50.0, hour=9, battery=battery, price=_band_prices, load_w=load_w
            )
            measured = _soc(at9)[1] - 12.0
            previous = warm_start_of(at9.task, at9.plan, at9.discharge_allowed)
        task, outcome = await _plan(
            config_eos,
            measured,
            previous,
            hour=10,
            battery=battery,
            price=_band_prices,
            load_w=load_w,
        )
        floor = outcome.task.objective.planning_floors[0]
        entries = dict(zip(floor.boundaries_of(0), floor.percents))
        # 10:00 is boundary 0, the band 11:00-15:00 slots 1 ... 4, 24:00 boundary 14.
        assert max(entries[boundary] for boundary in range(5)) < 50.0 - 9.0
        assert {entries[boundary] for boundary in range(5, 15)} == {50.0}
        soc = _soc(outcome)
        plan = outcome.plan
        assert plan.battery_grid_charge[0, 1:5].sum() > 0.0
        assert plan.battery_grid_charge[0, 0] == 0.0
        assert plan.battery_grid_charge[0, 5:14].sum() == 0.0
        assert min(soc[5:15]) >= 50.0 - 2.5
        assert check_plan(task.problem, plan, task.space, task.search) == []

    async def test_a_lowered_floor_ends_with_the_refill_period_in_every_run(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The same day from 20 % at 10:00, the plan followed: lowered until 15:00 in every run.

        The 30 points that are missing need two hours of the band. At 14:00 the rest of the band
        is too short for them; the end of the lowering must not move to the end of the window
        then. At 15:00 it is over: the full floor, and nothing carried.
        """
        battery = {**FLOOR, "reserve_soc_time_windows": LONG_WINDOW}
        kwargs: dict[str, Any] = {"battery": battery, "price": _band_prices, "load_w": 0.0}
        task, outcome = await _plan(config_eos, 20.0, hour=10, **kwargs)
        for hour, after in ((10, 4), (14, 1)):
            floor = outcome.task.objective.planning_floors[0]
            entries = dict(zip(floor.boundaries_of(0), floor.percents))
            lowered = [boundary for boundary, percent in entries.items() if percent < 50.0]
            assert lowered == list(range(15 - hour)), hour
            assert entries[0] == pytest.approx(20.0), hour
            soc, task, previous = await _followed(
                config_eos, task, outcome, hour + after, after=after, **kwargs
            )
            if hour == 10:
                outcome = run_planning(task, previous)
        assert soc >= 50.0 - 2.5
        floor = carry_planning_floors(task, previous).objective.planning_floors[0]
        assert floor is not None and set(floor.percents[: len(floor.boundaries_of(0))]) == {50.0}
        assert (floor.pending_percent, floor.lowered_until) == (0.0, {})

    async def test_consumption_from_charge_above_the_floor_uses_the_spare_of_the_plan_first(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """15:00 at 85 %: the plan runs down to 63 % by midnight, 13 points above the floor.

        20 points the plan did not expect leave the battery at 62.6 % at 16:00, still above the
        floor. The plan from there reaches 43 % at midnight: the floor drops to that, not to 30 %.
        """
        _, at15 = await _plan(config_eos, 85.0, hour=15, battery=FLOOR)
        soc15 = _soc(at15)
        lowest = min(soc15[1:10])  # 16:00 ... 24:00
        assert lowest > 60.0
        previous = warm_start_of(at15.task, at15.plan, at15.discharge_allowed)
        _, at16 = await _plan(config_eos, soc15[1] - 20.0, previous, hour=16, battery=FLOOR)
        floor = at16.task.objective.planning_floors[0]
        assert floor.period_floor(0) == pytest.approx(lowest - 20.0, abs=0.01)
        assert floor.pending_percent == pytest.approx(20.0)
        assert min(_soc(at16)[:9]) >= floor.period_floor(0) - 0.5
        # 5 points: all of them from the charge the plan kept above the floor.
        task = await _task(config_eos, soc15[1] - 5.0, hour=16, battery=FLOOR)
        (kept,) = carry_planning_floors(task, previous).objective.planning_floors
        assert kept is not None and set(kept.percents) == {50.0}
        assert kept.pending_percent == pytest.approx(5.0)

    async def test_executor_follows_discharge_permission(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        measured = 50.0
        previous = None
        for hour in range(16, 18):
            task, outcome = await _plan(config_eos, measured, previous, hour=hour, battery=FLOOR)
            assert outcome.task.objective.planning_floors[0].period_floor(0) == 50.0
            frame = outcome.optimization_solution.solution.to_dataframe()
            assert frame["storage_discharge_allowed"].iloc[0] == 1.0
            assert outcome.plan.battery_discharge_limit[0, 0] == 0.0
            previous = warm_start_of(outcome.task, outcome.plan, outcome.discharge_allowed)
            executed = outcome.plan.copy()
            executed.battery_discharge_limit[0, 0] = task.search.discharge_levels_of(0)[-1]
            measured = float(simulate(task.problem, executed).soc_pct[0, 1])
        # Only the extra load beyond the permitted forecast discharge uses the floor.
        task = await _task(config_eos, measured - 5.0, hour=18, battery=FLOOR)
        carried = carry_planning_floors(task, previous)
        floor = carried.objective.planning_floors[0]
        assert floor is not None and floor.period_floor(0) == pytest.approx(45.0)

    async def test_negative_import_prices(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        _, outcome = await _plan(
            config_eos, 30.0, battery=FLOOR, price=lambda h: -0.0002 if h < 5 else 0.0001
        )
        assert outcome.task.objective.planning_floors[0].value_eur_per_kwh == 0.0

    async def test_short_horizon_with_additional_load(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The plan itself goes below the floor: 0.20 EUR/kWh is less than a kWh saves."""
        _, before = await _plan(config_eos, 50.0, hour=15, battery=FLOOR, horizon=12, value=0.2)
        expected = _soc(before)[1]
        assert expected < 50.0
        measured = expected - 3000 / 29400 * 100
        previous = warm_start_of(before.task, before.plan)
        _, after = await _plan(
            config_eos, measured, previous, hour=16, battery=FLOOR, horizon=12, value=0.2
        )
        assert after.task.objective.planning_floors[0].period_floor(0) == pytest.approx(measured)
        frame = after.optimization_solution.solution.to_dataframe()
        assert frame["storage_discharge_allowed"].iloc[:8].eq(1.0).all()
        assert not after.plan.battery_grid_charge[0, :8].any()

    @pytest.mark.parametrize(("horizon", "priority"), [(1, 70), (24, 70), (1, None), (24, None)])
    async def test_interrupted_occurrence_keeps_its_own_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any, horizon: int, priority: Optional[int]
    ) -> None:
        windows = {
            "windows": [
                {"start_time": "12:00", "duration": "1 hour", "value": priority},
                {"start_time": "06:00", "duration": "16 hours", "value": 50},
            ]
        }
        battery = {"reserve_mode": "planning_floor", "reserve_soc_time_windows": windows}
        _, before = await _plan(config_eos, 40.0, hour=11, battery=battery)
        previous = warm_start_of(before.task, before.plan)
        _, noon = await _plan(config_eos, 35.0, previous, hour=12, battery=battery, horizon=horizon)
        floor = noon.task.objective.planning_floors[0]
        if priority is not None:
            assert floor.period_floor(0) == priority
        if horizon == 1:
            assert floor.count == int(priority is not None)
            if priority is None:
                assert "reserve_penalty_eur" not in noon.solution.objective
                frame = noon.optimization_solution.solution.to_dataframe()
                assert "storage_discharge_allowed" not in frame.columns
        else:
            assert floor.period_floor(int(priority is not None)) == 40.0
        previous = warm_start_of(noon.task, noon.plan)
        task = await _task(config_eos, 55.0, hour=13, battery=battery)
        resumed = carry_planning_floors(task, previous)
        resumed_floor = resumed.objective.planning_floors[0]
        assert resumed_floor is not None and resumed_floor.period_floor(0) == 40.0

    async def test_an_interrupted_occurrence_keeps_the_end_of_its_lowering(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """06:00-22:00 at 50 %, 12:00-13:00 at 70 % first; a start at 38 % at 11:00.

        The lowering ends with the cheap band at 15:00, also behind the window that interrupts
        the occurrence, while it is interrupted and when it runs again.
        """
        windows = {
            "windows": [
                {"start_time": "12:00", "duration": "1 hour", "value": 70},
                {"start_time": "06:00", "duration": "16 hours", "value": 50},
            ]
        }
        battery = {"reserve_mode": "planning_floor", "reserve_soc_time_windows": windows}
        kwargs: dict[str, Any] = {
            "battery": battery,
            "price": _band_prices,
            "load_w": 0.0,
            "horizon": 12,
        }
        task, outcome = await _plan(config_eos, 38.0, hour=11, **kwargs)
        for hour, after in ((11, 1), (12, 1), (13, 2), (15, 0)):
            floor = outcome.task.objective.planning_floors[0]
            long = next(period for period, key in enumerate(floor.keys) if key[0] == 1)
            entries = {
                boundary: percent
                for boundary, period, percent in zip(
                    floor.boundaries, floor.periods, floor.percents
                )
                if period == long
            }
            lowered = {boundary for boundary, percent in entries.items() if percent < 50.0}
            assert lowered == {boundary for boundary in entries if hour + boundary < 15}, hour
            assert all(entries[boundary] == pytest.approx(38.0) for boundary in lowered), hour
            if not after:
                break
            _, task, previous = await _followed(
                config_eos, task, outcome, hour + after, after=after, **kwargs
            )
            if hour < 13:
                outcome = run_planning(task, previous)
            else:
                outcome = dataclasses.replace(outcome, task=carry_planning_floors(task, previous))

    async def test_whole_percent_sensor_keeps_the_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        measured = 85.0
        previous = None
        for hour in range(15, 17):
            _, outcome = await _plan(config_eos, measured, previous, hour=hour, battery=FLOOR)
            assert outcome.task.objective.planning_floors[0].period_floor(0) == 50.0
            previous = warm_start_of(outcome.task, outcome.plan, outcome.discharge_allowed)
            measured = float(np.floor(_soc(outcome)[1]))
