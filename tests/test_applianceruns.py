"""Runs of household appliances: profiles, windows, deadlines, cycles and a run in progress.

Covers what the planning derives from the configuration and the state of one appliance: the
energy of a run per slot, the start slots its windows and deadlines allow (across midnight and
daylight saving changes), several cycles with a minimum gap, the load left of a run in progress
and the days of a daily appliance.
"""

import itertools
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError

from akkudoktoreos.config.configabc import CycleTimeWindowSequence
from akkudoktoreos.devices.appliancescheduling import (
    AppliancePlanInput,
    ApplianceTimes,
    daily_run_has_no_room,
    plan_appliance,
    resample_power_to_slot_energy,
)
from akkudoktoreos.devices.devicesabc import ConsumerScheduleMode
from akkudoktoreos.devices.models.appliance import ApplianceParams
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.objective import Objective, ObjectiveSettings
from akkudoktoreos.optimization.search import DeviceSearch, check_plan
from akkudoktoreos.optimization.search.settings import ApplianceSchedule, SearchSpace
from akkudoktoreos.optimization.solution import appliance_energy, planned_import_w
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime, to_duration

BERLIN = "Europe/Berlin"
MIDNIGHT = to_datetime("2026-09-16T00:00:00+02:00", in_timezone=BERLIN)
FLAT: dict[str, Any] = {"consumption_wh": 2000, "duration_h": 2}
# 10 minute steps: 200, 100 and 50 Wh, together 350 Wh in two slots of 15 minutes.
STEPS: dict[str, Any] = {
    "load_profile_power_w": [1200.0, 600.0, 300.0],
    "load_profile_interval_seconds": 600,
}


def appliance(
    slots: int,
    slot_h: float,
    *,
    completed_cycles: int = 0,
    run_started: Optional[DateTime] = None,
    **settings: Any,
) -> ApplianceTimes:
    """Return the appliance of the given settings on a grid."""
    return ApplianceTimes(
        HomeApplianceCommonSettings.model_validate({"device_id": "washer", **settings}),
        slot_h,
        slots,
        completed_cycles=completed_cycles,
        run_started=run_started,
    )


def washer(slots: int = 192, **settings: Any) -> ApplianceTimes:
    """Return a washer with the 10 minute profile on the 15 minute grid."""
    return appliance(slots, 0.25, **{**STEPS, **settings})


def allowed(times: ApplianceTimes, end: int, *, slot0: DateTime = MIDNIGHT, **bounds: Any) -> Any:
    """Return the allowed start slots up to slot ``end``."""
    return times.allowed_start_slots(
        slot0=slot0, **{"earliest_slot": 0, "horizon_end_slot": end, "cycle_index": 0, **bounds}
    )


def cycle_windows(*windows: tuple[str, str, int]) -> dict[str, Any]:
    """Return per-cycle windows from ``(start time, duration, cycle)``."""
    return {
        "windows": [
            {"start_time": start, "duration": duration, "value": cycle}
            for start, duration, cycle in windows
        ]
    }


def planning_problem(times: ApplianceTimes, cycles: int) -> PlanningProblem:
    """Return a problem in which the appliance is the only load, with a flat price."""
    slots = times.total_slots
    return PlanningProblem(
        slot_duration_h=times.slot_duration_h,
        pv_wh=np.zeros(slots),
        load_wh=np.zeros(slots),
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.zeros(slots),
        inverters=(InverterParams(max_power_w=1000.0, battery_index=None),),
        appliances=(
            ApplianceParams(
                run_energy_wh=tuple(times.run_energy_wh.tolist()),
                pinned_load_wh=tuple(times.pinned_load.tolist()),
            ),
        ),
        appliance_cycles=(max(cycles, 1),),
    )


def load_of(times: ApplianceTimes, starts: list[int]) -> np.ndarray:
    """Return the simulated load of the appliance [Wh per slot] for the given starts."""
    problem = planning_problem(times, len(starts))
    plan = Plan.idle(problem)
    plan.appliance_starts[0, : len(starts)] = starts
    result = simulate(problem, plan)
    # The appliance is the only load: all of its energy comes from the grid.
    np.testing.assert_allclose(result.grid_import_wh, result.appliance_wh)
    return result.appliance_wh


def searched_starts(times: ApplianceTimes, planned: AppliancePlanInput) -> list[int]:
    """Return the start slots the search chooses for the runs of the appliance."""
    problem = planning_problem(times, len(planned.runs))
    space = SearchSpace(
        (
            ApplianceSchedule(
                tuple(np.asarray(run.allowed_starts, dtype=np.int64) for run in planned.runs),
                planned.separation.slots,
                planned.separation.after_now,
            ),
        )
    )
    result = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), space=space).solve()
    assert result.violations == []
    return result.plan.appliance_starts[0].tolist()


class TestRunEnergy:
    """The energy of a run per slot and the settings it comes from."""

    def test_both_runs_draw_their_full_energy(self) -> None:
        times = washer()
        # Slot 1: 200 Wh and half of the 100 Wh step, slot 2: the other half and 50 Wh.
        np.testing.assert_allclose(times.run_energy_wh, [250.0, 100.0])
        assert times.run_slots == 2
        load = load_of(times, [3, 12])
        np.testing.assert_allclose(load[3:5], [250.0, 100.0])
        np.testing.assert_allclose(load[12:14], [250.0, 100.0])
        assert load.sum() == pytest.approx(700.0)

    @pytest.mark.parametrize(
        ("input_s", "slot_s", "expected"),
        [
            # Slot 1: 10 min of 400 W and 5 min of 1600 W; slot 2: 5 min of 1600 W, 10 of 200 W.
            (600, 900, [200.0, 500.0 / 3]),
            # 15 min at 400 W; 5 min at 400 W and 10 at 1600 W; 10 min at 1600 W and 5 at 200 W;
            # 15 min at 200 W.
            (1200, 900, [100.0, 300.0, 850.0 / 3, 50.0]),
            (900, 3600, [550.0]),
            (3600, 900, [100.0] * 4 + [400.0] * 4 + [50.0] * 4),
        ],
    )
    def test_each_slot_gets_the_energy_of_its_part_of_the_profile(
        self, input_s: int, slot_s: int, expected: list[float]
    ) -> None:
        result = resample_power_to_slot_energy([400.0, 1600.0, 200.0], input_s, slot_s)
        np.testing.assert_allclose(result, expected)
        assert result.sum() == pytest.approx(2200 * input_s / 3600)

    @pytest.mark.parametrize("profile", [[], [-1], [float("nan")], [float("inf")]])
    def test_invalid_profiles_are_rejected(self, profile: list[float]) -> None:
        with pytest.raises(ValidationError):
            HomeApplianceCommonSettings.model_validate(
                {"device_id": "bad", "load_profile_power_w": profile}
            )

    @pytest.mark.parametrize(
        "flat",
        [{"duration_h": 2}, {"consumption_wh": 500}, {"duration_h": 2, "consumption_wh": 500}],
    )
    def test_a_profile_next_to_a_flat_load_is_rejected(self, flat: dict[str, int]) -> None:
        with pytest.raises(ValidationError, match="Conflicting"):
            HomeApplianceCommonSettings.model_validate(
                {"device_id": "bad", "load_profile_power_w": [100.0], **flat}
            )

    def test_saved_settings_give_the_same_appliance(self) -> None:
        settings = HomeApplianceCommonSettings.model_validate(
            {
                "device_id": "washer",
                "load_profile_power_w": [1200.0, 600.0],
                "load_profile_interval_seconds": 600,
                "schedule_mode": "DAILY",
                "num_cycles": 2,
                "min_cycle_gap_h": 1,
                "time_windows": {"windows": [{"start_time": "07:00", "duration": "12 hours"}]},
            }
        )
        restored = HomeApplianceCommonSettings.model_validate_json(settings.model_dump_json())
        assert restored.consumption_wh is None and restored.duration_h is None
        times = ApplianceTimes(restored, 0.25, 96)
        before = restored.model_dump()
        planned = plan_appliance(times, MIDNIGHT)
        # 20 minutes occupy two slots, then four slots of minimum gap.
        assert planned.separation.slots == 6
        assert times.schedule_mode == ConsumerScheduleMode.DAILY
        np.testing.assert_allclose(times.run_energy_wh, [250.0, 50.0])
        # From 07:00 (slot 28) on; the last run ends at 19:00 (slot 76).
        assert [(run.cycle, run.allowed_starts) for run in planned.runs] == [
            (0, tuple(range(28, 75))),
            (1, tuple(range(28, 75))),
        ]
        # Planning does not change the settings.
        assert restored.model_dump() == before

    def test_without_a_load_definition_the_defaults_apply(self) -> None:
        """3000 Wh over 3 h: 1000 Wh in each hourly slot."""
        np.testing.assert_allclose(appliance(24, 1.0).run_energy_wh, [1000.0] * 3)


class TestEnergyByStart:
    """A cycle whose load depends on when it starts: at 14:00 it needs more than at 17:00."""

    AT_14 = (450.0, 520.0, 390.0)
    AT_17 = (440.0, 500.0, 380.0)

    def problem(self, *, by_start: bool, first_slot_fraction: float = 1.0) -> PlanningProblem:
        """Return a day in 15 minute slots at a flat price, with the appliance as the only load."""
        rows = tuple(self.AT_14 if slot < 68 else self.AT_17 for slot in range(96))
        return PlanningProblem(
            slot_duration_h=0.25,
            pv_wh=np.zeros(96),
            load_wh=np.zeros(96),
            import_price_per_wh=np.full(96, 3e-4),
            feed_in_tariff_per_wh=np.zeros(96),
            inverters=(InverterParams(max_power_w=1000.0, battery_index=None),),
            appliances=(ApplianceParams(self.AT_14, None, rows if by_start else None),),
            first_slot_fraction=first_slot_fraction,
        )

    @pytest.mark.parametrize(
        ("by_start", "start", "expected"),
        [(False, 56, AT_14), (False, 68, AT_14), (True, 56, AT_14), (True, 68, AT_17)],
    )
    def test_each_start_has_its_own_load(
        self, by_start: bool, start: int, expected: tuple[float, ...]
    ) -> None:
        """Without rows per start, every start has the same load."""
        problem = self.problem(by_start=by_start)
        plan = Plan.idle(problem)
        plan.appliance_starts[0, 0] = start
        load = np.zeros(96)
        load[start : start + 3] = expected
        np.testing.assert_allclose(simulate(problem, plan).appliance_wh, load)
        task: Any = SimpleNamespace(problem=problem)
        np.testing.assert_allclose(appliance_energy(task, plan, 0), load)

    @pytest.mark.parametrize(("by_start", "expected"), [(False, 56), (True, 68)])
    def test_the_search_takes_the_start_that_needs_less(
        self, by_start: bool, expected: int
    ) -> None:
        """At a flat price only the load decides; with equal loads the earliest start wins."""
        problem = self.problem(by_start=by_start)
        starts = np.array([56, 68], dtype=np.int64)
        space = SearchSpace((ApplianceSchedule((starts,), 3),))
        result = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), space=space).solve()
        assert result.plan.appliance_starts[0].tolist() == [expected]

    def test_the_planned_import_of_a_start_right_now_uses_its_row(self) -> None:
        """The first 450 Wh count over a whole quarter of an hour, not over the half still ahead."""
        problem = self.problem(by_start=True, first_slot_fraction=0.5)
        appliance = replace(problem.appliances[0], run_energy_wh=(0.0, 0.0, 0.0))
        problem = replace(problem, appliances=(appliance,))
        plan = Plan.idle(problem)
        plan.appliance_starts[0, 0] = 0
        assert planned_import_w(problem, plan, simulate(problem, plan))[0] == pytest.approx(1800.0)

    def test_a_table_of_the_wrong_shape_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must have 3 values"):
            ApplianceParams(self.AT_14, run_energy_by_start_wh=(self.AT_14, (440.0, 500.0)))
        short = ApplianceParams(self.AT_14, run_energy_by_start_wh=(self.AT_14,) * 95)
        with pytest.raises(ValueError, match="must have 96 rows"):
            replace(self.problem(by_start=False), appliances=(short,))


class TestWindowsAndDeadlines:
    """The start slots that windows, earliest start and deadline allow."""

    def test_windows_of_a_cycle_and_of_the_appliance_intersect(self) -> None:
        times = appliance(
            192,
            0.25,
            completed_cycles=1,
            load_profile_power_w=[1200.0],
            load_profile_interval_seconds=1800,
            schedule_mode="DAILY",
            cycle_time_windows=cycle_windows(("06:00", "2 hours", 0), ("18:00", "2 hours", 1)),
            time_windows={"windows": [{"start_time": "18:30", "duration": "1 hour"}]},
        )
        # 18:30 is slot 74; the run of two slots must end by 19:30 (slot 78).
        assert allowed(times, 96, cycle_index=1) == [74, 75, 76]
        assert allowed(times, 96, cycle_index=0) == []
        # Completed cycles do not shift the cycle numbers of the next day.
        assert allowed(times, 192, earliest_slot=96, cycle_index=1) == [170, 171, 172]

    def test_cycle_numbers_with_a_gap_keep_their_windows(self) -> None:
        """The cycles are planned in the order of their numbers, which need not start at 0."""
        times = washer(
            96, cycle_time_windows=cycle_windows(("18:00", "1 hour", 5), ("06:00", "1 hour", 1))
        )
        assert times.num_cycles == 2
        assert allowed(times, 96, cycle_index=0) == [24, 25, 26]
        assert allowed(times, 96, cycle_index=1) == [72, 73, 74]
        assert times.order_mask(MIDNIGHT.add(hours=6), whole_run=True) == 0b01
        assert times.order_mask(MIDNIGHT.add(hours=18), whole_run=True) == 0b10

    def test_touching_windows_of_a_cycle_are_one_window(self) -> None:
        """The run of two slots needs both windows of 15 minutes."""
        times = washer(
            cycle_time_windows=cycle_windows(("08:00", "15 minutes", 0), ("08:15", "15 minutes", 0))
        )
        assert allowed(times, 96) == [32]

    def test_bounds_between_slots_are_rounded_inwards(self) -> None:
        times = washer(
            earliest_start_datetime="2026-09-16T08:01:00+02:00",
            deadline_datetime="2026-09-16T09:01:00+02:00",
            deadline_policy="STRICT",
        )
        # 08:15 is slot 33; a run from slot 34 ends at 09:00, one from slot 35 at 09:15.
        assert allowed(times, 96) == [33, 34]
        assert not times.deadline_missed([34], MIDNIGHT)
        assert times.deadline_missed([35], MIDNIGHT)

    def test_new_cycle_must_fit_after_the_observation(self) -> None:
        times = washer(
            slots=8,
            time_windows={"windows": [{"start_time": "00:00", "duration": "30 minutes"}]},
            deadline_datetime=MIDNIGHT.add(minutes=30),
            deadline_policy="STRICT",
        )
        assert allowed(times, 8) == [0]
        times.pin_run_in_progress(MIDNIGHT, MIDNIGHT.add(minutes=14))
        assert allowed(times, 8) == []

    def test_reported_cycle_uses_its_physical_duration(self) -> None:
        times = appliance(
            8,
            0.25,
            num_cycles=2,
            load_profile_power_w=[600.0],
            load_profile_interval_seconds=300,
            cycle_time_windows=cycle_windows(("00:30", "5 minutes", 0), ("00:37", "5 minutes", 1)),
        )
        started = MIDNIGHT.add(minutes=30)
        assert times.order_masks(started) == {1}
        times.reported_starts = [started]
        known, _, _, _ = times.open_orders(MIDNIGHT.add(minutes=45))
        assert known == [{1}]

    @pytest.mark.parametrize(("minute", "starts"), [(5, [0]), (6, [0]), (7, [])])
    def test_short_cycle_fits_the_window_and_deadline_from_now(
        self, minute: int, starts: list[int]
    ) -> None:
        times = appliance(
            8,
            0.25,
            load_profile_power_w=[600.0],
            load_profile_interval_seconds=300,
            earliest_start_datetime=MIDNIGHT.add(minutes=5),
            time_windows={"windows": [{"start_time": "00:04", "duration": "7 minutes"}]},
            deadline_datetime=MIDNIGHT.add(minutes=11),
            deadline_policy="STRICT",
        )
        times.pin_run_in_progress(MIDNIGHT, MIDNIGHT.add(minutes=minute))
        assert allowed(times, 8) == starts
        assert times.deadline_missed(starts, MIDNIGHT) == (not starts)

    def test_best_effort_gives_up_the_deadline_but_not_the_window(self) -> None:
        settings: dict[str, Any] = {
            "deadline_datetime": "2026-09-16T08:00:00+02:00",
            "time_windows": {"windows": [{"start_time": "09:00", "duration": "1 hour"}]},
        }
        times = washer(**settings)
        assert allowed(times, 96) == [36]  # 09:00
        assert times.deadline_relaxed
        assert times.deadline_missed([36], MIDNIGHT)
        strict = washer(**settings, deadline_policy="STRICT")
        assert allowed(strict, 96) == []
        assert not strict.deadline_relaxed

    def test_best_effort_places_several_cycles_as_early_as_possible_together(self) -> None:
        times = washer(
            num_cycles=2,
            min_cycle_gap_h=1,
            deadline_datetime="2026-09-16T08:00:00+02:00",
            time_windows={"windows": [{"start_time": "09:00", "duration": "3 hours"}]},
        )
        # 09:00 is slot 36; the last run ends at 12:00 (slot 48).
        assert allowed(times, 96) == list(range(36, 47))
        assert times.deadline_relaxed
        # The second run follows after two slots of the first and four of the gap.
        planned = plan_appliance(times, MIDNIGHT)
        assert [run.allowed_starts for run in planned.runs] == [(36,), (42,)]
        assert load_of(times, searched_starts(times, planned)).sum() == pytest.approx(700.0)

    @pytest.mark.parametrize("deadline", ["2026-09-16T07:00:00Z", "2026-09-16T09:00:00+02:00"])
    def test_the_offset_of_a_deadline_does_not_matter(self, deadline: str) -> None:
        times = washer(deadline_datetime=deadline, deadline_policy="STRICT")
        eight = MIDNIGHT.add(hours=8)
        # One hour, four slots, until the deadline.
        assert allowed(times, 16, slot0=eight) == [0, 1, 2]
        assert not times.deadline_missed([2], eight)
        assert times.deadline_missed([3], eight)

    @pytest.mark.parametrize(
        ("slot0", "start", "deadline", "missed"),
        [
            # The run ends at the first 02:45 (00:45 UTC), 45 minutes before the second 02:30.
            ("2026-10-25T01:45:00+02:00", 0, "2026-10-25T02:30:00+01:00", False),
            # The run ends at the second 02:15 (01:15 UTC), 45 minutes after the first 02:30.
            ("2026-10-25T01:00:00+02:00", 5, "2026-10-25T02:30:00+02:00", True),
        ],
    )
    def test_a_deadline_in_the_repeated_hour_compares_the_instants(
        self, slot0: str, start: int, deadline: str, missed: bool
    ) -> None:
        """In the hour the clocks go back, the same wall time occurs twice."""
        times = appliance(20, 0.25, consumption_wh=1000, duration_h=1, deadline_datetime=deadline)
        first = to_datetime(slot0, in_timezone=BERLIN)
        assert times.deadline_missed([start], first) is missed

    def test_the_restrictions_of_a_window_across_midnight_belong_to_its_opening_day(self) -> None:
        """The window opens on Tuesday at 23:00 and closes on Wednesday at 02:00 (slot 8)."""
        times = washer(
            time_windows={
                "windows": [
                    {
                        "start_time": "23:00",
                        "duration": "3 hours",
                        "date": "2026-09-15",
                        "day_of_week": 1,
                    }
                ]
            }
        )
        assert allowed(times, 96) == list(range(7))

    @pytest.mark.parametrize(("date", "expected"), [("2026-03-29", 8), ("2026-10-25", 16)])
    def test_a_clock_time_after_the_change_counts_elapsed_slots(
        self, date: str, expected: int
    ) -> None:
        """03:00 is 2 h after midnight in spring and 4 h after it in autumn."""
        midnight = to_datetime(f"{date}T00:00:00", in_timezone=BERLIN)
        times = washer(
            time_windows={"windows": [{"start_time": "03:00", "duration": "30 minutes"}]}
        )
        assert allowed(times, 100, slot0=midnight) == [expected]
        end = times.run_end_datetime(expected, midnight)
        assert (end.hour, end.minute) == (3, 30)

    @pytest.mark.parametrize("field", ["time_windows", "cycle_time_windows"])
    @pytest.mark.parametrize(
        ("window", "expected"),
        [
            # Opens at the second 02:30 (slot 14); the first one (slot 10) comes before it.
            ({"start_time": "02:30", "end_time": "04:00"}, list(range(14, 20))),
            # Closes at the second 02:30; a run from the first 02:30 to 02:45 is within it.
            ({"start_time": "01:00", "end_time": "02:30"}, list(range(4, 14))),
        ],
        ids=["opening", "closing"],
    )
    def test_a_window_boundary_in_the_repeated_hour_is_the_second_one(
        self, field: str, window: dict[str, Any], expected: list[int]
    ) -> None:
        autumn = to_datetime("2026-10-25T00:00:00", in_timezone=BERLIN)
        cycle = {"value": 0} if field == "cycle_time_windows" else {}
        windows: dict[str, Any] = {field: {"windows": [{**window, **cycle}]}}
        times = appliance(
            100,
            0.25,
            load_profile_power_w=[1000.0],
            load_profile_interval_seconds=900,
            **windows,
        )
        assert allowed(times, 24, slot0=autumn) == expected

    @pytest.mark.parametrize(("first_duration", "expected"), [("1 hour", []), ("2 hours", [9])])
    def test_windows_with_equal_clock_times_need_not_touch(
        self, first_duration: str, expected: list[int]
    ) -> None:
        """The run lasts from the first 02:15 (slot 9) to the second 02:45.

        The first window opens at 01:30. After one hour it closes at the first 02:30, one hour
        before the second window opens; after two hours it closes when that one opens.
        """
        autumn = to_datetime("2026-10-25T00:00:00", in_timezone=BERLIN)
        times = appliance(
            100,
            0.25,
            load_profile_power_w=[1000.0],
            load_profile_interval_seconds=5400,
            cycle_time_windows={
                "windows": [
                    {"start_time": "01:30", "duration": first_duration, "value": 0},
                    {"start_time": "02:30", "end_time": "03:30", "value": 0},
                ]
            },
        )
        assert allowed(times, 15, slot0=autumn, earliest_slot=9) == expected

    @pytest.mark.parametrize(
        ("start", "interval_s"),
        [
            ("2026-09-16T00:00:00", 1800),
            ("2026-09-16T10:15:00", 900),
            ("2026-03-28T00:00:00", 900),  # the clocks go forward
            ("2026-10-24T00:00:00", 1800),  # the clocks go back
        ],
    )
    def test_one_slot_runs_cover_the_windows_of_the_settings(
        self, start: str, interval_s: int
    ) -> None:
        """All boundaries lie on the grid: a one slot run fits where its start is covered."""
        windows = CycleTimeWindowSequence.model_validate(
            {
                "windows": [
                    {"start_time": "08:00", "duration": "3 hours", "value": 0},
                    {"start_time": "13:00", "duration": "2 hours", "value": 1},
                    {"start_time": "16:00", "duration": "1 hour", "value": 1},
                    {
                        "start_time": "22:00",
                        "duration": "1 hour",
                        "end_time": "02:30",
                        "day_of_week": 5,
                        "value": 2,
                    },
                    {"start_time": "00:00", "duration": "6 hours", "month": 3, "value": 3},
                    *(
                        {"start_time": "10:00", "duration": "2 hours", "date": date, "value": 4}
                        for date in ("2026-09-17", "2026-03-29")
                    ),
                    {"start_time": "00:00", "duration": "24 hours"},
                ]
            }
        )
        first = to_datetime(start, in_timezone=BERLIN)
        cycles, covered = windows.cycles_to_matrix(
            first, first.add(hours=72), to_duration(interval_s)
        )
        assert cycles == [0, 1, 2, 3, 4]
        slots = covered.shape[1]
        times = appliance(
            slots,
            interval_s / 3600,
            load_profile_power_w=[1000.0],
            load_profile_interval_seconds=interval_s,
            cycle_time_windows=windows,
        )
        for cycle in cycles:
            assert allowed(times, slots, slot0=first, cycle_index=cycle) == list(
                np.flatnonzero(covered[cycle])
            )


class TestCycles:
    """Several cycles of one appliance and the gap between them."""

    @pytest.mark.parametrize(("completed", "remaining"), [(0, 3), (2, 1), (3, 0)])
    def test_only_the_cycles_not_completed_are_planned(
        self, completed: int, remaining: int
    ) -> None:
        planned = plan_appliance(washer(num_cycles=3, completed_cycles=completed), MIDNIGHT)
        assert [run.cycle for run in planned.runs] == list(range(completed, 3))
        assert len(planned.runs) == remaining

    def test_more_completed_than_configured_cycles_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="completed_cycles"):
            washer(num_cycles=2, completed_cycles=3)

    @pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
    def test_cycle_numbers_do_not_impose_an_order(self, order: tuple[int, ...]) -> None:
        """Windows of 2 h at 08:00, 12:00 and 16:00 fit runs of 2 h with gaps of 2 h exactly."""
        opening = ("08:00", "12:00", "16:00")
        times = appliance(
            24,
            1.0,
            **FLAT,
            min_cycle_gap_h=2,
            cycle_time_windows=cycle_windows(
                *[(time, "2 hours", cycle) for time, cycle in zip(opening, order)]
            ),
        )
        planned = plan_appliance(times, MIDNIGHT)
        assert [run.cycle for run in planned.runs] == list(order)
        assert searched_starts(times, planned) == [8, 12, 16]

    def test_a_later_window_that_would_drop_a_run_is_not_used(self) -> None:
        """Cycle 0 only fits 01:00 to 01:30 (slot 4), so cycle 1 runs at 00:00, not at 01:15."""
        times = appliance(
            8,
            0.25,
            load_profile_power_w=[1000.0, 1000.0],
            load_profile_interval_seconds=900,
            cycle_time_windows=cycle_windows(
                ("01:00", "30 minutes", 0), ("00:00", "30 minutes", 1), ("01:15", "30 minutes", 1)
            ),
        )
        assert allowed(times, 8, cycle_index=0) == [4]
        assert allowed(times, 8, cycle_index=1) == [0, 5]
        starts = searched_starts(times, plan_appliance(times, MIDNIGHT))
        assert starts == [0, 4]
        assert load_of(times, starts).sum() == pytest.approx(1000.0)

    @pytest.mark.parametrize("allow_missing", [True, False])
    def test_tight_window_can_precede_a_cycle_with_an_earlier_option(
        self, allow_missing: bool
    ) -> None:
        times = washer(
            slots=8,
            num_cycles=2,
            cycle_time_windows=cycle_windows(
                ("00:00", "30 minutes", 0), ("01:00", "30 minutes", 0), ("00:15", "30 minutes", 1)
            ),
        )
        planned = plan_appliance(times, MIDNIGHT, allow_missing=allow_missing)
        assert planned.missing_runs == 0
        assert [run.cycle for run in planned.runs] == [1, 0]
        assert searched_starts(times, planned) == [1, 4]

    @pytest.mark.parametrize("start", [191, 192])
    def test_a_run_past_the_horizon_is_neither_offered_nor_accepted(self, start: int) -> None:
        """The run takes two of the 192 slots, so slot 190 is the last start."""
        times = washer()
        planned = plan_appliance(times, MIDNIGHT)
        assert planned.runs[0].allowed_starts == tuple(range(191))
        problem = planning_problem(times, 1)
        space = SearchSpace((ApplianceSchedule((np.arange(191),), planned.separation.slots),))
        plan = Plan.idle(problem)
        plan.appliance_starts[0, 0] = 190
        assert check_plan(problem, plan, space) == []
        plan.appliance_starts[0, 0] = start
        assert [v.device for v in check_plan(problem, plan, space)] == ["appliance"]


class TestRunInProgress:
    """A run in progress is kept: the rest of it is a fixed load from the observation on."""

    SLOT0 = to_datetime("2026-11-14T01:00:00+01:00", in_timezone=BERLIN)
    NOW = to_datetime("2026-11-14T01:05:00+01:00", in_timezone=BERLIN)

    def running(self, started: Optional[str], **settings: Any) -> ApplianceTimes:
        """Return a 2000 Wh, 2 h appliance on six hourly slots, observed at 01:05."""
        times = appliance(
            6,
            1.0,
            run_started=None if started is None else to_datetime(started),
            **{**FLAT, **settings},
        )
        times.pin_run_in_progress(self.SLOT0, self.NOW)
        return times

    def test_the_rest_of_a_flat_run_starts_now(self) -> None:
        """1000 W since 00:47: 55 minutes of it in slot 0 and 47 in slot 1 are left."""
        times = self.running("2026-11-14T00:47:00+01:00")
        assert times.run_in_progress
        expected = [1000 * 55 / 60, 1000 * 47 / 60, 0.0, 0.0, 0.0, 0.0]
        np.testing.assert_allclose(times.pinned_load, expected)
        assert times.pinned_end_slot == 2
        assert times.pinned_end_datetime == to_datetime("2026-11-14T02:47:00+01:00")
        # The simulated load contains the rest, next to a further run.
        np.testing.assert_allclose(load_of(times, []), expected)
        np.testing.assert_allclose(
            load_of(times, [4]), np.array(expected) + [0.0, 0.0, 0.0, 0.0, 1000.0, 1000.0]
        )

    def test_the_rest_of_a_profile_run_follows_the_profile(self) -> None:
        """At 00:20 10 of 15 minutes at 2000 W and all 15 minutes at 100 W are left."""
        times = appliance(
            16,
            0.25,
            run_started=to_datetime("2026-11-14T00:00:00+01:00"),
            load_profile_power_w=[400.0, 2000.0, 100.0],
            load_profile_interval_seconds=900,
        )
        times.pin_run_in_progress(
            to_datetime("2026-11-14T00:15:00+01:00", in_timezone=BERLIN),
            to_datetime("2026-11-14T00:20:00+01:00", in_timezone=BERLIN),
        )
        np.testing.assert_allclose(times.pinned_load, [2000 * 10 / 60, 25.0] + [0.0] * 14)
        assert times.pinned_end_slot == 2

    def test_a_run_past_its_duration_keeps_the_first_slot(self) -> None:
        """The run of 2 h started 2 h 30 min ago; the minimum gap follows slot 0."""
        times = self.running("2026-11-13T22:35:00+01:00", num_cycles=2, min_cycle_gap_h=1)
        assert times.run_in_progress
        assert times.pinned_load.sum() == 0.0
        assert times.pinned_end_slot == 1
        assert times.pinned_end_datetime == self.NOW
        planned = plan_appliance(times, self.SLOT0)
        assert [(run.cycle, run.allowed_starts) for run in planned.runs] == [(1, (2, 3, 4))]

    @pytest.mark.parametrize(
        "started",
        [
            "2026-11-13T21:04:00+01:00",  # more than two durations (4 h) ago
            "2026-11-14T01:06:00+01:00",  # in the future
            None,
        ],
    )
    def test_without_a_plausible_start_nothing_is_kept(self, started: Optional[str]) -> None:
        times = self.running(started)
        assert not times.run_in_progress
        assert times.pinned_load.sum() == 0.0
        assert times.pinned_end_slot == 0
        assert times.next_cycle_earliest_slot() == 0
        assert times.completed_cycles_on(self.SLOT0.date()) == 0
        # The two-hour cycle can start at the observation or at any later full slot.
        assert [run.allowed_starts for run in plan_appliance(times, self.SLOT0).runs] == [
            (0, 1, 2, 3, 4)
        ]
        assert times.run_end_datetime(0, self.SLOT0) == self.NOW.add(hours=2)

    def test_it_counts_for_its_day_and_delays_the_next_cycle(self) -> None:
        times = self.running(
            "2026-11-14T00:47:00+01:00", num_cycles=2, min_cycle_gap_h=1, schedule_mode="DAILY"
        )
        today = self.SLOT0.date()
        assert times.completed_cycles_on(today) == 1
        assert times.completed_cycles_on(today.add(days=1)) == 0
        assert times.completed_cycles_on(today.subtract(days=1)) == 0
        # It ends at 02:47, so slot 2 is free; one hour of gap follows.
        assert times.next_cycle_earliest_slot() == 3
        planned = plan_appliance(times, self.SLOT0)
        assert [(run.cycle, run.date, run.allowed_starts) for run in planned.runs] == [
            (1, today, (3, 4))
        ]

    @pytest.mark.parametrize("completed", [1, 5])
    def test_it_never_counts_beyond_the_configured_cycles(self, completed: int) -> None:
        times = self.running("2026-11-14T00:47:00+01:00")
        times.completed_cycles = completed
        assert times.completed_cycles_on(self.SLOT0.date()) == 1
        assert plan_appliance(times, self.SLOT0).runs == ()

    @pytest.mark.parametrize(("deadline", "missed"), [("02:30", True), ("03:00", False)])
    def test_its_expected_end_counts_for_the_deadline(self, deadline: str, missed: bool) -> None:
        """The run ends at 02:47."""
        times = self.running(
            "2026-11-14T00:47:00+01:00", deadline_datetime=f"2026-11-14T{deadline}:00+01:00"
        )
        assert times.deadline_missed([], self.SLOT0) is missed


class TestDailyAppliance:
    """A day without a run is either nothing to plan or a run that does not fit."""

    NOON_WINDOW = {"windows": [{"start_time": "10:00", "end_time": "13:00"}]}

    @staticmethod
    def planned(start: str, slots: int, **settings: Any) -> tuple[AppliancePlanInput, DateTime]:
        """Plan a daily appliance (1000 Wh, 1 h by default) on an hourly grid in UTC."""
        slot0 = to_datetime(start, in_timezone="UTC")
        defaults = {"consumption_wh": 1000, "duration_h": 1, "schedule_mode": "DAILY"}
        times = appliance(slots, 1.0, **{**defaults, **settings})
        return plan_appliance(times, slot0), slot0

    @pytest.mark.parametrize(
        "settings",
        [
            {"duration_h": 5, "time_windows": NOON_WINDOW},
            # The first full hour in the window is 11:00, that run would end at 13:00.
            {
                "duration_h": 2,
                "time_windows": {"windows": [{"start_time": "10:30", "end_time": "12:30"}]},
            },
            {"deadline_datetime": "2026-09-11T12:00:00Z", "deadline_policy": "STRICT"},
        ],
        ids=["run-longer-than-window", "window-off-the-slot-grid", "past-strict-deadline"],
    )
    def test_open_windows_without_room_for_the_run_are_noticed(
        self, settings: dict[str, Any]
    ) -> None:
        planned, slot0 = self.planned("2026-09-12T00:00:00Z", 48, **settings)
        assert planned.runs == ()
        assert daily_run_has_no_room(planned, slot0)

    @pytest.mark.parametrize(
        ("start", "slots", "settings"),
        [
            # A Monday; the window opens on Saturdays only.
            (
                "2026-09-14T00:00:00Z",
                48,
                {"time_windows": {"windows": [{**NOON_WINDOW["windows"][0], "day_of_week": 5}]}},
            ),
            ("2026-09-14T00:00:00Z", 48, {"earliest_start_datetime": "2026-09-20T10:00:00Z"}),
            # Today's cycle is done; the horizon ends at 11:00, inside the window of tomorrow.
            (
                "2026-09-12T11:00:00Z",
                24,
                {"duration_h": 2, "completed_cycles": 1, "time_windows": NOON_WINDOW},
            ),
            ("2026-09-12T00:00:00Z", 24, {"completed_cycles": 1, "time_windows": NOON_WINDOW}),
        ],
        ids=["other-weekday", "earliest-start-later", "ends-in-the-window", "done-today"],
    )
    def test_without_an_open_window_there_is_nothing_to_plan(
        self, start: str, slots: int, settings: dict[str, Any]
    ) -> None:
        planned, slot0 = self.planned(start, slots, **settings)
        assert planned.runs == ()
        assert not daily_run_has_no_room(planned, slot0)

    def test_past_the_window_of_today_the_appliance_runs_tomorrow(self) -> None:
        """From 14:00 on, 10:00 to 12:00 of the next day are slots 20 to 22."""
        planned, _ = self.planned("2026-09-12T14:00:00Z", 24, time_windows=self.NOON_WINDOW)
        assert [(str(run.date), run.allowed_starts) for run in planned.runs] == [
            ("2026-09-13", (20, 21, 22))
        ]


class TestStartAtThePlanning:
    """A run may start at the planning time, within slot 0.

    The adapters dispatch a plan once, at the end of its energy management run, with the
    instructions active then. A run planned for the next slot is therefore only started by the
    next planning, which begins a little after that slot. If that planning may not start the run
    in its slot 0, every planning moves the run by a slot and it never starts. A start within
    the first two minutes of the slot counts as a start at the slot start.
    """

    # A heating rod: 6000 Wh in 2 h, one daily cycle from 00:00 for 5 hours.
    HEATER: dict[str, Any] = {
        "consumption_wh": 6000,
        "duration_h": 2,
        "schedule_mode": "DAILY",
        "deadline_policy": "BEST_EFFORT",
        "cycle_time_windows": cycle_windows(("00:00", "5 hours", 0)),
    }

    @classmethod
    def planned(
        cls, hour: int, seconds: int = 30, **settings: Any
    ) -> tuple[AppliancePlanInput, DateTime]:
        """Plan the heater some seconds after the hour, on 48 hourly slots."""
        slot0 = to_datetime(f"2026-12-10T{hour:02}:00:00+01:00", in_timezone=BERLIN)
        times = appliance(48, 1.0, **{**cls.HEATER, **settings})
        times.pin_run_in_progress(slot0, slot0.add(seconds=seconds))
        return plan_appliance(times, slot0, allow_missing=True), slot0

    @pytest.mark.parametrize(
        ("hour", "today"), [(0, (0, 1, 2, 3)), (1, (0, 1, 2)), (2, (0, 1)), (3, (0,))]
    )
    def test_todays_run_may_start_at_the_planning(self, hour: int, today: tuple[int, ...]) -> None:
        """Started at hh:00:30, the run counts as started at the hour; it ends 30 s later."""
        planned, slot0 = self.planned(hour)
        runs = [(run.date, run.allowed_starts) for run in planned.runs]
        assert runs[0] == (slot0.date(), today)
        assert runs[1][0] == slot0.add(days=1).date()
        assert not daily_run_has_no_room(planned, slot0)
        assert planned.model.run_end_datetime(0, slot0) == slot0.add(hours=2, seconds=30)

    def test_a_planning_on_the_slot_boundary_needs_no_shift(self) -> None:
        planned, slot0 = self.planned(1, seconds=0)
        assert planned.runs[0].allowed_starts == (0, 1, 2)
        assert planned.model.run_end_datetime(0, slot0) == slot0.add(hours=2)

    @pytest.mark.parametrize(("seconds", "today"), [(120, True), (121, False), (300, False)])
    def test_after_the_grace_the_start_must_fit_from_the_planning(
        self, seconds: int, today: bool
    ) -> None:
        """From 03:02:01 on, the run would end after the window at 05:00."""
        planned, slot0 = self.planned(3, seconds)
        assert (planned.runs[0].date == slot0.date()) is today

    def test_after_the_grace_a_run_that_fits_starts_at_the_planning(self) -> None:
        planned, slot0 = self.planned(1, 300)
        assert planned.runs[0].allowed_starts == (0, 1, 2)
        assert planned.model.run_end_datetime(0, slot0) == slot0.add(hours=2, minutes=5)

    @pytest.mark.parametrize(
        ("hour", "settings"),
        [
            (3, {}),
            # A window of the run's length leaves no room once the grace has passed.
            (9, {"cycle_time_windows": cycle_windows(("09:00", "2 hours", 0))}),
        ],
        ids=["end-of-window", "window-of-the-run-length"],
    )
    def test_no_room_today_is_noticed_although_tomorrow_is_planned(
        self, hour: int, settings: dict[str, Any]
    ) -> None:
        planned, slot0 = self.planned(hour, 300, **settings)
        assert [run.date for run in planned.runs][0] == slot0.add(days=1).date()
        assert planned.missing_runs == 0
        assert daily_run_has_no_room(planned, slot0)

    def test_a_window_of_the_run_length_fits_within_the_grace(self) -> None:
        window = cycle_windows(("09:00", "2 hours", 0))
        planned, slot0 = self.planned(9, cycle_time_windows=window)
        assert [(run.date, run.allowed_starts[0]) for run in planned.runs] == [
            (slot0.date(), 0),
            (slot0.add(days=1).date(), 24),
        ]

    @pytest.mark.parametrize(
        ("hour", "completed"), [(6, 0), (3, 1)], ids=["window-closed", "done-today"]
    )
    def test_without_a_due_run_today_nothing_is_missing(self, hour: int, completed: int) -> None:
        planned, slot0 = self.planned(hour, 300, completed_cycles=completed)
        assert [run.date for run in planned.runs][0] == slot0.add(days=1).date()
        assert not daily_run_has_no_room(planned, slot0)

    @pytest.mark.parametrize(("seconds", "allowed"), [(30, (0,)), (300, ())])
    def test_a_strict_deadline_counts_from_the_slot_within_the_grace(
        self, seconds: int, allowed: tuple[int, ...]
    ) -> None:
        """The run must end by 03:00; started at 01:05 it ends at 03:05."""
        deadline = {"deadline_datetime": "2026-12-10T03:00:00+01:00", "deadline_policy": "STRICT"}
        planned, slot0 = self.planned(1, seconds, **deadline)
        today = [run.allowed_starts for run in planned.runs if run.date == slot0.date()]
        assert today == ([allowed] if allowed else [])
        if allowed:
            assert not planned.model.deadline_missed([0], slot0)
