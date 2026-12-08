"""Home appliances around midnight, also in time zones that skip or repeat it."""

from typing import Any

import pytest
from test_requestfixtures import fake_measurement_fixture  # noqa: F401

from akkudoktoreos.config.configabc import TimeWindow
from akkudoktoreos.devices.appliancemasks import OrderMasks
from akkudoktoreos.devices.appliancescheduling import ApplianceTimes, plan_appliance
from akkudoktoreos.devices.devicesabc import ConsumerScheduleMode
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.optimization.request.devices import DeviceResolver
from akkudoktoreos.optimization.request.grid import build_time_grid
from akkudoktoreos.utils.datetimeutil import start_of_day, to_datetime

# The first day has no hour from 00:00 to 01:00, the second one is the day after.
SKIPPED = [
    ("America/Santiago", "2026-09-06", "2026-09-07"),
    ("America/Havana", "2026-03-08", "2026-03-09"),
]


def washer(*windows: tuple[str, str], **settings: Any) -> HomeApplianceCommonSettings:
    """Return a washer that runs for two hours, with one window per cycle."""
    return HomeApplianceCommonSettings.model_validate(
        {
            "device_id": "washer",
            "consumption_wh": 1000,
            "duration_h": 2,
            "schedule_mode": "DAILY",
            "cycle_time_windows": {
                "windows": [
                    {"start_time": start, "duration": duration, "value": cycle}
                    for cycle, (start, duration) in enumerate(windows)
                ]
            },
            **settings,
        }
    )


@pytest.mark.parametrize(
    ("timezone", "moment", "first"),
    [
        ("America/Santiago", "2026-09-06T15:00:00Z", "2026-09-06T04:00:00Z"),
        ("America/Havana", "2026-03-08T16:00:00Z", "2026-03-08T05:00:00Z"),
        # Midnight exists twice, the day starts with the first one.
        ("America/Havana", "2024-11-03T04:30:00Z", "2024-11-03T04:00:00Z"),
        ("America/Havana", "2024-11-03T17:00:00Z", "2024-11-03T04:00:00Z"),
        ("Europe/Berlin", "2026-10-25T12:00:00Z", "2026-10-24T22:00:00Z"),
        ("Europe/Berlin", "2027-03-28T12:00:00Z", "2027-03-27T23:00:00Z"),
        ("UTC", "2026-06-10T12:00:00Z", "2026-06-10T00:00:00Z"),
    ],
)
def test_the_first_moment_of_a_local_day(timezone: str, moment: str, first: str) -> None:
    local = to_datetime(moment, in_timezone=timezone)
    for fold in (0, 1):
        result = start_of_day(local.replace(fold=fold))
        assert result.timestamp() == to_datetime(first).timestamp()
        assert result.date() == local.date()
        assert result.subtract(microseconds=1).date() != local.date()


@pytest.mark.parametrize(("timezone", "day", "after"), SKIPPED)
def test_a_window_opens_on_the_date_of_its_reference(timezone: str, day: str, after: str) -> None:
    window = TimeWindow.model_validate({"start_time": "03:07", "duration": "23 hours"})
    opening = to_datetime(f"{day}T03:07:00", in_timezone=timezone).timestamp()
    for hour in ("00:15", "01:30", "12:00", "23:30"):
        reference = to_datetime(f"{after}T{hour}:00", in_timezone=timezone).subtract(days=1)
        assert window._window_start_end(reference)[0].timestamp() == opening
    moment = to_datetime(opening + 3600, in_timezone=timezone)
    assert window.contains(moment)


@pytest.mark.parametrize(("timezone", "day", "after"), SKIPPED)
def test_the_search_finds_the_windows_around_the_skipped_hour(
    timezone: str, day: str, after: str
) -> None:
    settings = washer(("03:07", "23 hours"), ("20:00", "10 hours"), ("22:30", "6 hours"))
    model = ApplianceTimes(settings, 1.0, 24)
    assert settings.cycle_time_windows is not None
    windows = settings.cycle_time_windows.windows
    masks = OrderMasks(None, [[w] for w in windows], 7200.0)
    for date in (day, after):
        for hour in range(5):
            start = to_datetime(f"{date}T{hour:02}:15:00", in_timezone=timezone)
            assert masks.of_run(start) == model.order_masks(start)
    # The first two windows opened on the day before and contain the whole run or its start.
    start = to_datetime(f"{after}T00:15:00", in_timezone=timezone)
    assert model.order_masks(start) == {0b110, 0b111}


@pytest.mark.parametrize(("timezone", "day", "after"), SKIPPED)
def test_a_run_after_midnight_is_not_repeated(timezone: str, day: str, after: str) -> None:
    """The run at 00:15 served cycle 0, whose window opened at 20:00 the day before."""
    now = to_datetime(f"{after}T03:00:00", in_timezone=timezone)
    settings = washer(("20:00", "10 hours"), ("10:00", "2 hours"))
    model = ApplianceTimes(settings, 1.0, 6, completed_cycles=1)
    model.reported_starts = [to_datetime(f"{after}T00:15:00", in_timezone=timezone)]
    model.planning_time = now
    assert plan_appliance(model, now, allow_missing=True).runs == ()


# The first moment of the day: 00:00, or 01:00 if the clock skips midnight.
MIDNIGHTS = [
    ("UTC", "2026-06-11"),
    ("Europe/Berlin", "2026-10-25"),
    ("Europe/Berlin", "2027-03-28"),
    ("America/New_York", "2026-11-01"),
    ("America/Santiago", "2026-04-05"),
    ("America/Santiago", "2026-09-06"),
    ("America/Havana", "2026-03-08"),
    ("America/Havana", "2024-11-03"),
]


@pytest.mark.parametrize(("timezone", "day"), MIDNIGHTS)
@pytest.mark.parametrize("reported", [True, False])
@pytest.mark.parametrize(
    ("mode", "seconds", "left"),
    [
        # A ONCE run that ends at midnight or later counts for the new day.
        ("ONCE", -1, 2),
        ("ONCE", 0, 1),
        ("ONCE", 1, 1),
        # A DAILY run counts for the day of its start.
        ("DAILY", 0, 2),
        ("DAILY", 1, 2),
    ],
)
def test_the_day_of_a_run_that_ends_at_midnight(
    timezone: str, day: str, reported: bool, mode: str, seconds: int, left: int
) -> None:
    now = start_of_day(to_datetime(f"{day}T12:00:00", in_timezone=timezone))
    end = now.add(seconds=seconds)
    start = end.subtract(hours=2)
    model = ApplianceTimes(washer(("22:00", "4 hours"), ("12:00", "2 hours")), 1.0, 24)
    model.schedule_mode = ConsumerScheduleMode(mode)
    model.reported_starts = [start]
    model.reported_ends = {start.timestamp(): end.timestamp()} if reported else {}
    assert model.open_orders(now)[3] == left


def test_a_run_that_ended_exactly_at_midnight_is_not_repeated() -> None:
    """The run from 22:00 to 0:00 was cycle 0, which may also run at 6:00."""
    settings = HomeApplianceCommonSettings.model_validate(
        {
            "device_id": "washer",
            "consumption_wh": 2000,
            "duration_h": 2,
            "cycle_time_windows": {
                "windows": [
                    {"start_time": start, "duration": "2 hours", "value": cycle}
                    for cycle, start in ((0, "22:00"), (0, "06:00"), (1, "12:00"))
                ]
            },
        }
    )
    now = to_datetime("2026-06-11T00:00:00", in_timezone="UTC")
    start = now.subtract(hours=2)
    model = ApplianceTimes(settings, 1.0, 23, completed_cycles=1)
    model.reported_starts, model.planning_time = [start], now
    model.reported_ends = {start.timestamp(): now.timestamp()}
    planned = plan_appliance(model, now, allow_missing=True)
    assert [(run.cycle, run.allowed_starts) for run in planned.runs] == [(1, (12,))]


def planned_cycles(
    hours: list[tuple[int, int, int]],
    now: Any,
    horizon: int,
    *,
    mode: str = "ONCE",
    cycles: int = 2,
    completed: int = 1,
    none_until: Any = None,
) -> list[int]:
    """Plan an appliance that runs for two hours; only its count is reported.

    Args:
        hours: Cycle, first hour and length [h] of each window.
        now: Moment of the planning.
        horizon: Length of the horizon [h].
        mode: Schedule mode.
        cycles: Number of cycles.
        completed: Completed cycles of the day.
        none_until: Last report of the day with a count of 0.
    """
    settings = HomeApplianceCommonSettings.model_validate(
        {
            "device_id": "washer",
            "consumption_wh": 2000,
            "duration_h": 2,
            "num_cycles": cycles,
            "schedule_mode": mode,
            "cycle_time_windows": {
                "windows": [
                    {"start_time": f"{hour:02}:00", "duration": f"{length} hours", "value": cycle}
                    for cycle, hour, length in hours
                ]
            },
        }
    )
    model = ApplianceTimes(settings, 1.0, horizon, completed_cycles=completed)
    model.planning_time = now
    model.none_completed_until = None if none_until is None else none_until.timestamp()
    planned = plan_appliance(model, now, allow_missing=True)
    return [run.cycle for run in planned.runs if run.date in (None, now.date())]


class TestRunsFromTheDayBefore:
    """A completed run without a reported start may have begun on the day before."""

    NIGHT = [(0, 23, 2), (0, 12, 2), (1, 0, 4)]
    NOON_AND_EVENING = [(0, 12, 2), (1, 22, 2)]

    @pytest.mark.parametrize(("timezone", "day"), MIDNIGHTS)
    def test_a_once_cycle_is_not_repeated(self, timezone: str, day: str) -> None:
        """The run was cycle 0 from 23:00, or cycle 1 if it was shorter."""
        midnight = start_of_day(to_datetime(f"{day}T12:00:00", in_timezone=timezone))
        # With two midnights, cycle 1 only opens at the second one: the run was cycle 0.
        planned = [1] if day == "2024-11-03" else []
        assert planned_cycles(self.NIGHT, midnight.add(hours=1), 24) == planned

    @pytest.mark.parametrize(("seconds", "found"), [(0, True), (1, False)])
    @pytest.mark.parametrize(("timezone", "day"), MIDNIGHTS)
    def test_it_may_have_ended_exactly_at_midnight(
        self, timezone: str, day: str, seconds: int, found: bool
    ) -> None:
        """Only the start exactly one run before midnight is in the window."""
        midnight = start_of_day(to_datetime(f"{day}T12:00:00", in_timezone=timezone))
        opening = midnight.subtract(hours=2, seconds=seconds)
        settings = washer(("12:00", "2 hours"), (opening.format("HH:mm:ss"), "1 second"))
        model = ApplianceTimes(settings, 1.0, 24, completed_cycles=1)
        model.schedule_mode = ConsumerScheduleMode.ONCE
        known, unknown, possible, left = model.open_orders(midnight.add(hours=1))
        assert (known, unknown) == (([{0, 2}], 0) if found else ([], 1))
        assert (possible, left) == ({0}, 1)

    def test_only_one_run_may_have_begun_on_the_day_before(self) -> None:
        """Two runs since midnight cannot both have been in the evening windows."""
        hours = [(0, 22, 2), (1, 22, 2), (2, 12, 2)]
        now = to_datetime("2026-06-11T15:00:00", in_timezone="UTC")
        assert planned_cycles(hours, now, 9, cycles=3, completed=2) == [0]

    @pytest.mark.parametrize(
        ("none_until", "planned"),
        [
            # A run from before midnight may last until 4:00, so only then 0 rules it out.
            (None, []),
            ("2026-06-11T00:00:00", []),
            ("2026-06-11T03:59:59", []),
            ("2026-06-11T04:00:00", [1]),
            ("2026-06-11T08:00:00", [1]),
        ],
    )
    def test_a_count_of_0_rules_it_out(self, none_until: Any, planned: list[int]) -> None:
        now = to_datetime("2026-06-11T15:00:00", in_timezone="UTC")
        until = None if none_until is None else to_datetime(none_until, in_timezone="UTC")
        assert planned_cycles(self.NOON_AND_EVENING, now, 9, none_until=until) == planned

    @pytest.mark.parametrize(("minutes", "found"), [(10, False), (15, True)])
    def test_the_duration_of_the_run_decides_and_not_its_slots(
        self, minutes: int, found: bool
    ) -> None:
        """A run of 10 minutes from 23:48 at the latest ends before midnight."""
        settings = washer(
            ("12:00", "1 hour"),
            ("23:30", "18 minutes"),
            duration_h=None,
            consumption_wh=None,
            load_profile_power_w=[1000.0],
            load_profile_interval_seconds=60 * minutes,
        )
        model = ApplianceTimes(settings, 0.25, 48, completed_cycles=1)
        model.schedule_mode = ConsumerScheduleMode.ONCE
        assert model.run_slots == 1
        now = to_datetime("2026-06-11T13:00:00", in_timezone="UTC")
        known, unknown, possible, _ = model.open_orders(now)
        assert (bool(known), unknown) == (found, 0 if found else 1)
        assert possible == {0, 1}

    def test_a_daily_run_counts_for_the_day_of_its_start(self) -> None:
        """So a run from the evening before leaves the cycles of the new day open."""
        night = to_datetime("2026-06-11T01:00:00", in_timezone="UTC")
        assert planned_cycles(self.NIGHT, night, 23, mode="DAILY") == [0]
        afternoon = to_datetime("2026-06-11T15:00:00", in_timezone="UTC")
        assert planned_cycles(self.NOON_AND_EVENING, afternoon, 9, mode="DAILY") == [1]

    @pytest.mark.parametrize("hours", [2, 24])
    @pytest.mark.parametrize("timezone", ["UTC", "Europe/Berlin", "America/Santiago"])
    def test_all_searches_use_the_same_starts(self, timezone: str, hours: int) -> None:
        """The last one evaluates each start on its own, every 45 seconds."""
        day = "2026-09-06" if timezone == "America/Santiago" else "2027-03-28"
        midnight = start_of_day(to_datetime(f"{day}T12:00:00", in_timezone=timezone))
        first: list[Any] = []

        class Search(ApplianceTimes):
            def _masks_of_starts(self, fast: Any, start: Any, last: Any, step: float) -> set[int]:
                first.append((start.timestamp(), last.timestamp()))
                return {0}

        for slot_h in (1.0, 0.0125):
            settings = washer(("12:00", "2 hours"), ("18:00", "2 hours"), duration_h=hours)
            model = Search(settings, slot_h, 24, completed_cycles=1)
            model.schedule_mode = ConsumerScheduleMode.ONCE
            now = midnight.add(minutes=30)
            model.open_orders(now)
            assert first == [
                (midnight.timestamp(), now.timestamp()),
                (midnight.timestamp() - hours * 3600, midnight.timestamp()),
            ]
            first.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reports", "none_until"),
    [
        ([], None),
        ([("14:00", 1.0)], None),
        ([("08:00", 0.0), ("14:00", 1.0)], "08:00"),
        ([("14:00", 1.0), ("08:00", 0.0), ("06:00", 0.0)], "08:00"),
        # A count that starts again does not tell when the first run was.
        ([("01:00", 1.0), ("08:00", 0.0), ("14:00", 1.0)], None),
        ([("05:00", 0.0), ("06:00", 1.0), ("08:00", 0.0), ("14:00", 1.0)], "05:00"),
        ([("05:00", "two"), ("08:00", 0.0), ("14:00", 1.0)], None),
        ([("05:00", None), ("08:00", 0.0), ("16:00", 0.0)], "08:00"),
        # A number that is too large for a float is no count.
        ([("05:00", 0.0), ("08:00", 10**400), ("14:00", 1.0)], "05:00"),
    ],
)
async def test_until_when_no_cycle_was_completed(
    config_eos: Any,
    fake_measurement: Any,
    reports: list[tuple[str, Any]],
    none_until: Any,
) -> None:
    def at(hour: str) -> Any:
        return to_datetime(f"2026-06-11T{hour}:00", in_timezone="Europe/Berlin")

    now = at("15:00")
    if reports:
        fake_measurement.histories["washer.cycles_completed"] = [
            (at(hour), count) for hour, count in reports
        ]
    grid = build_time_grid(
        interval_seconds=3600,
        horizon_hours=24,
        tail_horizon_hours=0,
        prediction_hours=48,
        start=now,
        observation=now,
    )
    resolver = DeviceResolver(grid, {}, {}, 900)
    until = (await resolver._completed_cycles(washer(("12:00", "2 hours")), 1))[2]
    assert until == (None if none_until is None else at(none_until).timestamp())


@pytest.mark.asyncio
async def test_a_reported_run_does_not_rule_out_another_run_at_midnight(
    config_eos: Any, fake_measurement: Any
) -> None:
    """The run at 22:00 may have ended early, and another one ran from 23:00 to 1:00.

    The report as finished at 1:00 does not tell which of them ended. The second run may have
    been cycle 1, so cycle 1 is left out rather than repeated.
    """

    def at(moment: str) -> Any:
        return to_datetime(f"2026-06-{moment}:00", in_timezone="Europe/Berlin")

    now, started = at("11T15:00"), at("10T22:00")
    fake_measurement.histories["washer.run_started_at"] = [
        (started, started.timestamp()),
        (at("11T01:00"), 0.0),
    ]
    fake_measurement.histories["washer.cycles_completed"] = [(now, 2.0)]
    grid = build_time_grid(
        interval_seconds=3600,
        horizon_hours=24,
        tail_horizon_hours=0,
        prediction_hours=48,
        start=now,
        observation=now,
    )
    settings = washer(
        ("22:00", "2 hours"), ("23:00", "2 hours"), ("00:00", "14 hours"), schedule_mode="ONCE"
    )
    planned = await DeviceResolver(grid, {}, {}, 900)._appliance(settings)
    assert planned is not None
    assert 1 not in [run.cycle for run in planned.runs]
