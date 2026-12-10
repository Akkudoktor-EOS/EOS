"""Home appliances in the planning request: what EOS concludes from the reports of a client."""

import itertools
import math
from typing import Any, Optional

import pytest
from test_requestfixtures import (  # noqa: F401
    fake_measurement_fixture,
    forecast_series,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.appliancehistory import run_ends
from akkudoktoreos.devices.appliancescheduling import (
    ApplianceTimes,
    estimate_daily_load,
    plan_appliance,
)
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.optimization.planner import devices_of
from akkudoktoreos.optimization.request.devices import DeviceResolver
from akkudoktoreos.optimization.request.request import RuntimeForecasts
from akkudoktoreos.server.rest.optimizecompat import (
    ConfiguredCompatibilityPlanningRequest,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

NOON = "2026-06-10T14:00:00"
COUNT, STARTED = "washer.cycles_completed", "washer.run_started_at"
INVALID = [1.5, -1.0, math.nan, math.inf, "two"]


def at(moment: str) -> Any:
    """Return a moment in the time zone of the tests."""
    return to_datetime(moment, in_timezone="Europe/Berlin")


def devices(**washer: Any) -> dict[str, Any]:
    """Return a dishwasher that always fits and the washer of the test."""
    return {
        "inverters": {"inv1": {"profile_adjustment": {"nominal_power_w": 8000}}},
        "home_appliances": {
            "dishwasher": {"consumption_wh": 500, "duration_h": 1},
            "washer": {"consumption_wh": 1800, "duration_h": 2, **washer},
        },
    }


def windows(*hours: tuple[int, int]) -> dict[str, Any]:
    """Return one window from hour to hour per cycle."""
    return {
        "windows": [
            {"start_time": f"{start:02}:00", "duration": f"{end - start} hours", "value": cycle}
            for cycle, (start, end) in enumerate(hours)
        ]
    }


def codes(task: Any) -> list[tuple[str, list[str]]]:
    """Return the codes and devices of the warnings."""
    return [(warning.code, warning.devices) for warning in task.warnings]


def planned_runs(task: Any, device: str = "washer") -> int:
    """Return how many runs of a device are planned; without any there is one empty entry."""
    starts = task.space.appliances[task.appliance_ids.index(device)].allowed_starts
    return sum(len(allowed) > 0 for allowed in starts)


class TestCompletedCycles:
    """An invalid count must never start a finished appliance again."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", INVALID)
    async def test_without_a_valid_count_only_the_appliance_is_left_out(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        caplog: pytest.LogCaptureFixture,
        value: Any,
    ) -> None:
        fake_measurement.histories[COUNT] = [(at("2026-06-10T13:00:00"), value)]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert task.appliance_ids == ("dishwasher",)
        assert codes(task) == [("appliance_count_invalid", ["washer"])]
        assert "left out" in task.warnings[0].message
        assert task.warnings[0].message in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", INVALID)
    async def test_the_last_valid_count_of_the_day_is_used(
        self, config_eos: ConfigEOS, fake_measurement: Any, value: Any
    ) -> None:
        fake_measurement.histories[COUNT] = [
            (at("2026-06-10T13:00:00"), value),
            (at("2026-06-10T12:00:00"), 1.0),
        ]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert planned_runs(task) == 1
        assert codes(task) == [("appliance_count_invalid", ["washer"])]

    @pytest.mark.asyncio
    async def test_an_event_of_the_left_out_appliance_still_plans_the_others(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        fake_measurement.histories[COUNT] = [(at("2026-06-10T13:00:00"), "two")]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        refs = devices_of(task, ["washer", "dishwasher"])
        assert [(ref.kind, ref.index) for ref in refs] == [("appliance", 0)]
        with pytest.raises(ValueError, match="ghost"):
            devices_of(task, ["washer", "ghost"])

    @pytest.mark.asyncio
    async def test_a_count_above_the_cycles_means_all_are_done(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        fake_measurement.histories[COUNT] = [(at("2026-06-10T13:00:00"), 3.0)]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert planned_runs(task) == 0
        assert codes(task) == [("appliance_count_invalid", ["washer"])]

    @pytest.mark.asyncio
    async def test_a_valid_count_after_an_invalid_one_plans_again(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        fake_measurement.histories[COUNT] = [(at("2026-06-10T12:00:00"), math.nan)]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert "washer" not in task.appliance_ids
        fake_measurement.histories[COUNT].append((at("2026-06-10T13:00:00"), 0.0))
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert planned_runs(task) == 2
        assert codes(task) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reports", [[], [("2026-06-09T20:00:00", 1.0)]])
    async def test_without_a_report_today_the_count_is_zero(
        self, config_eos: ConfigEOS, fake_measurement: Any, reports: list[tuple[str, float]]
    ) -> None:
        """As in 0.4.0rc3; the count of the day before does not replace a missing one."""
        fake_measurement.histories[COUNT] = [(at(date), value) for date, value in reports]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert planned_runs(task) == 2
        assert codes(task) == []

    @pytest.mark.asyncio
    async def test_the_valid_count_of_yesterday_does_not_replace_an_invalid_one(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        fake_measurement.histories[COUNT] = [
            (at("2026-06-09T23:59:59"), 0.0),
            (at("2026-06-10T00:00:00"), math.nan),
        ]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert task.appliance_ids == ("dishwasher",)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", [3.0, *INVALID])
    @pytest.mark.parametrize("running", [False, True])
    async def test_v1_optimize_fails_as_in_rc3(
        self, config_eos: ConfigEOS, fake_measurement: Any, value: Any, running: bool
    ) -> None:
        await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        fake_measurement.histories[COUNT] = [(at("2026-06-10T13:00:00"), value)]
        if running:
            started = at("2026-06-10T13:30:00")
            fake_measurement.histories[STARTED] = [(started, started.timestamp())]
        with pytest.raises(ValueError, match="count of completed cycles of home appliance washer"):
            await ConfiguredCompatibilityPlanningRequest(
                forecasts=RuntimeForecasts(**forecast_series("optimize_input_1.json", 3600)),
            ).resolve()


class TestRunInProgressWithoutCount:
    """A reported run in progress is never ended by leaving the appliance out."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["ONCE", "DAILY"])
    @pytest.mark.parametrize(
        ("start", "age_s", "kept"),
        [
            (day, 2 * 2 * 3600 + offset, offset <= 0)
            for day in (NOON, "2026-10-25T05:00:00", "2027-03-28T06:00:00", "2026-06-10T02:00:00")
            for offset in (-1, 0, 1)
        ]
        + [(NOON, 60, True), (NOON, -60, False)],
    )
    async def test_it_is_kept_up_to_twice_its_duration(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        mode: str,
        start: str,
        age_s: int,
        kept: bool,
    ) -> None:
        now = at(start)
        fake_measurement.histories[COUNT] = [(now.start_of("day"), math.nan)]
        fake_measurement.histories[STARTED] = [
            (now.subtract(seconds=max(age_s, 0)), now.timestamp() - age_s)
        ]
        washer = devices(num_cycles=2, schedule_mode=mode)
        # The second planning stands for a restart with the same stored measurements.
        for _ in range(2):
            task = await resolve_task(config_eos, washer, {}, start=start)
            assert codes(task) == [("appliance_count_invalid", ["washer"])]
            assert ("washer" in task.appliance_ids) is kept
            if kept:
                index = task.appliance_ids.index("washer")
                assert task.appliance_pinned_end_slots[index] > 0
                assert planned_runs(task) == 0
                left = max(0.0, 1800 * (1 - age_s / 7200))
                pinned = task.problem.appliances[index].pinned_load_wh
                assert sum(pinned or ()) == pytest.approx(left, abs=1e-6)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reported", [None, 0.0, math.nan, "now"])
    async def test_without_a_valid_start_it_is_left_out(
        self, config_eos: ConfigEOS, fake_measurement: Any, reported: Any
    ) -> None:
        """Also after a crash that lost the report of the start."""
        fake_measurement.histories[COUNT] = [(at("2026-06-10T13:00:00"), math.nan)]
        if reported is not None:
            fake_measurement.histories[STARTED] = [(at("2026-06-10T13:30:00"), reported)]
        task = await resolve_task(config_eos, devices(num_cycles=2), {}, start=NOON)
        assert task.appliance_ids == ("dishwasher",)


class TestOnceAcrossMidnight:
    """A run of a ONCE appliance that goes past midnight never causes a second one."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reports", "now", "cycles", "runs"),
        [
            # The run is in progress, also past its duration and as one of two cycles.
            ([("10T23:00", "10T23:00")], "11T00:00", 1, 0),
            ([("10T22:00", "10T22:00")], "11T01:30", 1, 0),
            ([("10T23:00", "10T23:00")], "11T00:30", 2, 1),
            # It has just ended and the count is late, also if the run took longer than planned.
            ([("10T23:00", "10T23:00"), ("11T01:00", None)], "11T01:30", 1, 0),
            ([("10T21:50", "10T21:50"), ("11T00:10", None)], "11T00:15", 1, 0),
            # A newer start ends the run when that run began, even if it is reported late. A
            # late report of an older start does not end the newer run.
            (
                [("10T20:00", "10T20:00"), ("11T00:05", "10T23:00"), ("11T01:00", None)],
                "11T01:30",
                2,
                1,
            ),
            (
                [("10T23:00", "10T23:00"), ("10T23:30", "10T20:00"), ("11T01:00", None)],
                "11T01:30",
                1,
                0,
            ),
            # It ended before midnight, also before its duration: the next day has its own run.
            ([("10T20:00", "10T20:00"), ("10T22:00", None)], "11T00:15", 1, 1),
            ([("10T23:00", "10T23:00"), ("10T23:40", None)], "11T00:15", 1, 1),
        ],
    )
    async def test_no_second_run(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        reports: list[tuple[str, Optional[str]]],
        now: str,
        cycles: int,
        runs: int,
    ) -> None:
        fake_measurement.histories[STARTED] = [
            (at(f"2026-06-{sent}:00"), 0.0 if run is None else at(f"2026-06-{run}:00").timestamp())
            for sent, run in reports
        ]
        task = await resolve_task(
            config_eos, devices(num_cycles=cycles), {}, start=f"2026-06-{now}:00"
        )
        assert planned_runs(task) == runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sent", itertools.permutations(("22:30", "23:00", "23:10")))
    @pytest.mark.parametrize(
        ("runs", "cycles", "planned"),
        [
            # They overlap, so both may have run past midnight.
            (("22:30", "23:00"), 2, 0),
            (("22:30", "23:00", "23:05"), 4, 1),
            (("22:10", "22:20"), 3, 1),
            # The first run had ended when the second one began.
            (("20:00", "22:30"), 2, 1),
        ],
    )
    async def test_the_order_of_the_start_reports_does_not_matter(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        sent: tuple[str, ...],
        runs: tuple[str, ...],
        cycles: int,
        planned: int,
    ) -> None:
        reports = [
            (at(f"2026-06-10T{moment}:00"), at(f"2026-06-10T{run}:00").timestamp())
            for moment, run in zip(sent, runs)
        ]
        reports.append((at("2026-06-11T01:00:00"), 0.0))
        for order in itertools.permutations(reports):
            fake_measurement.histories[STARTED] = list(order)
            task = await resolve_task(
                config_eos, devices(num_cycles=cycles), {}, start="2026-06-11T01:30:00"
            )
            assert planned_runs(task) == planned

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["ONCE", "DAILY"])
    async def test_the_newest_start_is_in_progress_in_any_order(
        self, config_eos: ConfigEOS, fake_measurement: Any, mode: str
    ) -> None:
        starts = [at(f"2026-06-10T{moment}:00") for moment in ("12:00", "13:00", "13:30")]
        sent = [at(f"2026-06-10T13:{minute}:00") for minute in (40, 45, 50)]
        results = set()
        for order in itertools.permutations(starts):
            fake_measurement.histories[STARTED] = [
                (at("2026-06-10T11:00:00"), 0.0),
                *((moment, start.timestamp()) for moment, start in zip(sent, order)),
            ]
            washer = devices(num_cycles=4, schedule_mode=mode)
            task = await resolve_task(config_eos, washer, {}, start=NOON)
            index = task.appliance_ids.index("washer")
            results.add((planned_runs(task), task.appliance_pinned_end_slots[index]))
        assert len(results) == 1
        assert results.pop()[1] == 2

    @pytest.mark.parametrize(
        ("reports", "finished", "ends"),
        [
            ({}, [], {}),
            ({0: 0}, [], {}),
            ({0: 0}, [50], {0: 50}),
            # A report as finished before or with the last report of the start does not count.
            ({0: 60}, [50, 60], {}),
            ({0: 60}, [50, 60, 70], {0: 70}),
            # The next run ends the one before, if that one is over by its duration.
            ({0: 0, 100: 100}, [], {0: 100}),
            ({0: 0, 100: 100}, [130], {0: 100, 100: 130}),
            # A report as finished between two runs makes them unambiguous.
            ({0: 0, 60: 60}, [50], {0: 50}),
            ({0: 0, 60: 60}, [60], {0: 60}),
            # Without it they overlap, and each may have run as long as any of them.
            ({0: 0, 60: 60}, [], {0: 160, 60: 160}),
            ({0: 0, 60: 60}, [90], {0: 160, 60: 160}),
            ({0: 0, 60: 60}, [200], {0: 200, 60: 200}),
            ({0: 80, 60: 60}, [70], {0: 160, 60: 160}),
            # Without any report as finished, both may have run until the next one started.
            ({0: 0, 60: 60, 170: 170}, [], {0: 170, 60: 170}),
            # The first run was reported as finished at 130, before the start at 110 was known.
            ({0: 0, 110: 140}, [130], {0: 210, 110: 210}),
            ({0: 0, 110: 120}, [130], {0: 110, 110: 130}),
            # The next run after them ends both.
            ({0: 0, 60: 60, 170: 170}, [300], {0: 170, 60: 170, 170: 300}),
        ],
    )
    def test_the_ends_of_runs(
        self, reports: dict[float, float], finished: list[float], ends: dict[float, float]
    ) -> None:
        assert run_ends(reports, finished, 100) == ends
        turned = dict(reversed(reports.items()))
        assert run_ends(turned, list(reversed(finished)), 100) == ends

    @pytest.mark.asyncio
    @pytest.mark.parametrize("turned", [False, True])
    async def test_reports_at_the_same_time_count_in_any_order(
        self, config_eos: ConfigEOS, fake_measurement: Any, turned: bool
    ) -> None:
        sent = at("2026-06-10T23:00:00")
        reports = [
            (sent, 0.0),
            (sent, at("2026-06-10T22:30:00").timestamp()),
            (sent, sent.timestamp()),
        ]
        fake_measurement.histories[STARTED] = reports[::-1] if turned else reports
        resolver = DeviceResolver(None, {}, {}, 900)  # type: ignore[arg-type]
        washer = HomeApplianceCommonSettings(device_id="washer", consumption_wh=1, duration_h=2)
        started = await resolver._run_started(washer, at("2026-06-10T23:30:00"))
        assert started is not None
        assert started.timestamp() == sent.timestamp()
        for now, planned in (("00:00", 0), ("01:30", 0)):
            task = await resolve_task(
                config_eos, devices(num_cycles=2), {}, start=f"2026-06-11T{now}:00"
            )
            assert planned_runs(task) == planned

    @pytest.mark.asyncio
    async def test_starts_in_a_repeated_hour_are_two_runs(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """23:30 exists twice in the night of the time change, one hour apart."""
        first, second, now = (
            to_datetime(f"2026-04-05T{time}:00Z", in_timezone="America/Santiago")
            for time in ("02:30", "03:30", "05:00")
        )
        fake_measurement.histories[STARTED] = [
            (moment, moment.timestamp()) for moment in (first, second)
        ]
        resolver = DeviceResolver(None, {}, {}, 900)  # type: ignore[arg-type]
        device = HomeApplianceCommonSettings(device_id="washer", consumption_wh=1, duration_h=1)
        starts, reports, finished = await resolver._run_starts(device, now)
        assert [start.timestamp() for start in starts] == [first.timestamp(), second.timestamp()]
        assert run_ends(reports, finished, 3600) == {first.timestamp(): second.timestamp()}

    @pytest.mark.asyncio
    async def test_the_count_of_the_new_day_and_the_start_are_the_same_run(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        started, ended = at("2026-06-10T23:00:00"), at("2026-06-11T01:00:00")
        fake_measurement.histories[STARTED] = [(started, started.timestamp()), (ended, 0.0)]
        fake_measurement.histories[COUNT] = [(ended, 1.0)]
        task = await resolve_task(
            config_eos, devices(num_cycles=2), {}, start="2026-06-11T01:30:00"
        )
        assert planned_runs(task) == 1

    @pytest.mark.asyncio
    async def test_a_daily_appliance_still_runs_on_the_new_day(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        started = at("2026-06-10T23:00:00")
        fake_measurement.histories[STARTED] = [(started, started.timestamp())]
        washer = devices(schedule_mode="DAILY")
        task = await resolve_task(config_eos, washer, {}, start="2026-06-11T00:00:00")
        assert planned_runs(task) == 1


class TestRunsAndWarnings:
    """Which cycles are planned, and the cause a warning names."""

    @pytest.fixture
    def inputs(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """Collect what the request layer plans for each appliance."""
        found: dict[str, Any] = {}
        original = DeviceResolver._appliance

        async def appliance(self: DeviceResolver, device: Any) -> Optional[Any]:
            found[device.device_id] = await original(self, device)
            return found[device.device_id]

        monkeypatch.setattr(DeviceResolver, "_appliance", appliance)
        return found

    @pytest.mark.asyncio
    async def test_a_later_cycle_fits_without_an_earlier_one(
        self, config_eos: ConfigEOS, fake_measurement: Any, inputs: dict[str, Any]
    ) -> None:
        washer = devices(cycle_time_windows=windows((6, 7), (16, 22)))
        task = await resolve_task(config_eos, washer, {}, start="2026-06-10T05:00:00")
        assert [run.cycle for run in inputs["washer"].runs] == [1]
        assert codes(task) == [("appliance_cycles_reduced", ["washer"])]

    @pytest.mark.asyncio
    async def test_a_cycle_that_fails_on_one_day_stays_on_the_others(
        self, config_eos: ConfigEOS, fake_measurement: Any, inputs: dict[str, Any]
    ) -> None:
        washer = devices(schedule_mode="DAILY", cycle_time_windows=windows((6, 9), (16, 22)))
        await resolve_task(config_eos, washer, {}, start=NOON, horizon=34)
        runs = [(run.date.day, run.cycle) for run in inputs["washer"].runs]
        assert sorted(runs) == [(10, 1), (11, 0), (11, 1)]

    @pytest.mark.asyncio
    async def test_the_load_estimate_keeps_the_cycles_of_later_days(
        self, config_eos: ConfigEOS, fake_measurement: Any, inputs: dict[str, Any]
    ) -> None:
        washer = devices(
            duration_h=1, schedule_mode="DAILY", cycle_time_windows=windows((6, 9), (18, 21))
        )
        start = "2026-06-10T10:00:00"
        await resolve_task(config_eos, washer, {}, start=start)
        load = estimate_daily_load([inputs["washer"]], at(start), 24, 48, skip_planned_days=True)
        assert load.sum() == pytest.approx(2 * 1800)

    @pytest.mark.asyncio
    async def test_a_daily_run_may_start_at_the_planning(
        self, config_eos: ConfigEOS, fake_measurement: Any, inputs: dict[str, Any]
    ) -> None:
        """Planned 30 s after 01:00, the run may start right away, as the plan is dispatched.

        Within the first two minutes of the slot, the run counts as started at 01:00.
        """
        washer = devices(schedule_mode="DAILY", cycle_time_windows=windows((0, 5)))
        task = await resolve_task(config_eos, washer, {}, start="2026-06-10T01:00:30", horizon=34)
        runs = [(run.date.day, run.allowed_starts) for run in inputs["washer"].runs]
        assert runs == [(10, (0, 1, 2)), (11, (23, 24, 25, 26))]
        assert codes(task) == []

    @pytest.mark.asyncio
    async def test_a_daily_run_without_room_today_is_reported_beside_tomorrows_run(
        self, config_eos: ConfigEOS, fake_measurement: Any, inputs: dict[str, Any]
    ) -> None:
        """Planned 5 minutes after 09:00, the two-hour run ends after its window at 11:00."""
        washer = devices(schedule_mode="DAILY", cycle_time_windows=windows((9, 11)))
        task = await resolve_task(config_eos, washer, {}, start="2026-06-10T09:05:00", horizon=34)
        assert [run.date.day for run in inputs["washer"].runs] == [11]
        assert codes(task) == [("appliance_cycles_reduced", ["washer"])]
        assert "No run of home appliance washer is planned today" in task.warnings[0].message

    @pytest.mark.asyncio
    async def test_the_warning_tells_a_run_in_progress_from_no_run(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        started = at("2026-06-10T13:00:00")
        fake_measurement.histories[STARTED] = [(started, started.timestamp())]
        washer = devices(schedule_mode="DAILY", cycle_time_windows=windows((12, 13), (15, 16)))
        task = await resolve_task(config_eos, washer, {}, start=NOON)
        assert codes(task) == [("appliance_cycles_reduced", ["washer"])]
        assert "Only the run in progress" in task.warnings[0].message
        assert task.appliance_pinned_end_slots[task.appliance_ids.index("washer")] > 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("washer", "running", "path"),
        [
            # Without the deadline the gap still keeps one of the cycles out.
            (
                {
                    "num_cycles": 2,
                    "min_cycle_gap_h": 23,
                    "deadline_datetime": "2020-01-01T00:00:00Z",
                    "deadline_policy": "STRICT",
                },
                False,
                "",
            ),
            # The gap after the run in progress is part of the allowed starts.
            ({"num_cycles": 3, "min_cycle_gap_h": 20}, True, "/min_cycle_gap_h"),
            # Each cycle fits before the deadline, but not both.
            (
                {
                    "num_cycles": 2,
                    "deadline_datetime": "2026-06-10T12:00:00+02:00",
                    "deadline_policy": "STRICT",
                },
                False,
                "/deadline_datetime",
            ),
        ],
        ids=["deadline-and-gap", "gap-after-run", "joint-deadline"],
    )
    async def test_a_field_is_named_only_if_it_alone_is_the_cause(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        washer: dict[str, Any],
        running: bool,
        path: str,
    ) -> None:
        start = "2026-06-10T10:00:00"
        if running:
            fake_measurement.histories[STARTED] = [(at(start), at(start).timestamp())]
        task = await resolve_task(config_eos, devices(**washer), {}, start=start)
        assert len(task.warnings) == 1
        assert task.warnings[0].message.endswith(f"See devices/home_appliances/washer{path}.")

    def test_the_load_estimate_keeps_the_gap_to_a_planned_run(self) -> None:
        settings = HomeApplianceCommonSettings.model_validate(
            {
                "device_id": "washer",
                "consumption_wh": 1800,
                "duration_h": 2,
                "schedule_mode": "DAILY",
                "min_cycle_gap_h": 12,
                "cycle_time_windows": windows((6, 8), (16, 18)),
            }
        )
        slot0 = at("2026-06-10T00:00:00")
        planned = plan_appliance(ApplianceTimes(settings, 1.0, 10), slot0, allow_missing=True)
        assert [run.allowed_starts for run in planned.runs] == [(6,)]
        load = estimate_daily_load([planned], slot0, 10, 24, skip_planned_days=True)
        assert load.sum() == 0.0

    def test_the_load_estimate_chooses_the_orders_like_the_plan(self) -> None:
        """Either cycle may be open after the run at 10:00, only cycle 1 has a window left."""
        settings = HomeApplianceCommonSettings.model_validate(
            {
                "device_id": "washer",
                "consumption_wh": 1000,
                "duration_h": 2,
                "schedule_mode": "DAILY",
                "cycle_time_windows": {
                    "windows": [
                        {"start_time": start, "duration": "2 hours", "value": cycle}
                        for cycle, start in ((0, "10:00"), (1, "10:00"), (1, "18:00"))
                    ]
                },
            }
        )

        def planned(now: Any, slots: int) -> Any:
            model = ApplianceTimes(settings, 1.0, slots, completed_cycles=1)
            model.reported_starts, model.planning_time = [at("2026-06-10T10:00:00")], now
            return plan_appliance(model, now, allow_missing=True)

        noon = at("2026-06-10T12:00:00")
        early = planned(noon, 5)
        assert early.runs == ()
        load = estimate_daily_load([early], noon, 5, 12, skip_planned_days=True)
        assert load.tolist() == [0, 500, 500, 0, 0, 0, 0]
        # The plan at 17:00 runs what the estimate expected.
        later = planned(at("2026-06-10T17:00:00"), 7)
        assert [(run.cycle, run.allowed_starts) for run in later.runs] == [(1, (1,))]

    @pytest.mark.parametrize("starts", [{1: [3]}, {1: [3], 2: [3]}])
    def test_the_missing_runs_are_counted_with_the_rule_of_the_plan(
        self, monkeypatch: pytest.MonkeyPatch, starts: dict[int, list[int]]
    ) -> None:
        """Cycles 0 and 3 may both run, each other cycle only alone."""
        monkeypatch.setattr(
            ApplianceTimes, "open_orders", lambda self, now: ([], 2, {0, 0b1110, 0b0111}, 2)
        )
        monkeypatch.setattr(
            ApplianceTimes,
            "allowed_start_slots",
            lambda self, *, cycle_index, **_: starts.get(cycle_index, []),
        )
        settings = HomeApplianceCommonSettings(
            device_id="washer", consumption_wh=1000, duration_h=1, num_cycles=4
        )
        model = ApplianceTimes(settings, 1.0, 12, completed_cycles=2)
        planned = plan_appliance(model, at("2026-06-10T12:00:00"), allow_missing=True)
        assert len(planned.runs) == 1
        assert planned.missing_runs == 1

    def test_the_load_estimate_keeps_the_gap_to_all_planned_runs(self) -> None:
        """The earliest joint starts are 0 and 7, so a third run cannot start before 14."""
        settings = HomeApplianceCommonSettings.model_validate(
            {
                "device_id": "washer",
                "consumption_wh": 1000,
                "duration_h": 1,
                "num_cycles": 3,
                "schedule_mode": "DAILY",
                "min_cycle_gap_h": 6,
                "cycle_time_windows": windows((0, 24), (0, 24), (12, 13)),
            }
        )
        slot0 = at("2026-06-10T00:00:00")
        planned = plan_appliance(ApplianceTimes(settings, 1.0, 10), slot0, allow_missing=True)
        assert [run.cycle for run in planned.runs] == [0, 1]
        load = estimate_daily_load([planned], slot0, 10, 24, skip_planned_days=True)
        assert load.sum() == 0.0

    @pytest.mark.asyncio
    async def test_all_run_starts_of_the_day_count(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Two runs were reported as finished (0), but the count never came."""
        reports = []
        for hour in (8, 11):
            started = at(f"2026-06-10T{hour:02}:00:00")
            reports += [(started, started.timestamp()), (started.add(hours=2), 0.0)]
        fake_measurement.histories[STARTED] = reports
        task = await resolve_task(config_eos, devices(num_cycles=3), {}, start=NOON)
        assert planned_runs(task) == 1
