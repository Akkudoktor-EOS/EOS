"""The limits of the exact rule, and the search for the start of a day-long run."""

from typing import Any

import pytest
from test_requestfixtures import fake_measurement_fixture, resolve_task  # noqa: F401

from akkudoktoreos.devices.appliancemasks import OrderMasks
from akkudoktoreos.devices.appliancescheduling import ApplianceTimes
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.utils.datetimeutil import start_of_day, to_datetime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count, cycles, strict", [(10, 2, 0), (11, 2, 11), (10, 8, 0), (10, 9, 10)]
)
async def test_the_strict_rule_starts_above_the_limits(
    config_eos: Any, fake_measurement: Any, count: int, cycles: int, strict: int
) -> None:
    devices = {
        "inverters": {"inv1": {"profile_adjustment": {"nominal_power_w": 8000}}},
        "home_appliances": {
            f"dev{i}": {
                "consumption_wh": 100,
                "duration_h": 1,
                "num_cycles": cycles,
                "schedule_mode": "DAILY",
            }
            for i in range(count)
        },
    }
    task = await resolve_task(config_eos, devices, {})
    found = [w for w in task.warnings if w.code == "appliance_rule_strict"]
    assert len(found) == strict
    assert sorted(w.devices[0] for w in found) == sorted(f"dev{i}" for i in range(strict))


def day_long_washer(
    cycles: int, *, completed: int, slot_h: float = 1.0, **settings: Any
) -> ApplianceTimes:
    """Return a washer that runs for 24 hours."""
    washer = HomeApplianceCommonSettings.model_validate(
        {
            "device_id": "washer",
            "consumption_wh": 1000,
            "duration_h": 24,
            "num_cycles": cycles,
            "schedule_mode": "DAILY",
            **settings,
        }
    )
    return ApplianceTimes(washer, slot_h, 34, completed_cycles=completed)


@pytest.mark.parametrize(("completed", "cycles", "searched"), [(1, 1, False), (1, 2, True)])
def test_a_day_long_run_is_only_searched_if_a_run_is_left(
    monkeypatch: pytest.MonkeyPatch, completed: int, cycles: int, searched: bool
) -> None:
    """The search for the unknown start takes seconds and changes nothing without a run left."""
    moments: list[Any] = []

    def order_masks(self: ApplianceTimes, start: Any) -> set[int]:
        moments.append(start)
        return {0}

    def of_samples(self: OrderMasks, midnight: Any, now: Any, step: int) -> set[int]:
        moments.append(midnight)
        return {0}

    monkeypatch.setattr(ApplianceTimes, "order_masks", order_masks)
    monkeypatch.setattr(OrderMasks, "of_samples", of_samples)
    now = to_datetime("2026-06-10T23:00:00", in_timezone="Europe/Berlin")
    known, unknown, _, left = day_long_washer(cycles, completed=completed).open_orders(now)
    assert (known, unknown, left) == ([], completed, cycles - completed)
    assert bool(moments) == searched


@pytest.mark.parametrize(("utc", "count"), [("00:30", 201), ("01:30", 281)])
def test_all_possible_starts_count_in_the_repeated_hour(
    monkeypatch: pytest.MonkeyPatch, utc: str, count: int
) -> None:
    """02:30 exists twice on 2026-10-25; the starts until then are 2.5 or 3.5 hours."""
    moments: list[float] = []

    def order_masks(self: ApplianceTimes, start: Any) -> set[int]:
        moments.append(start.timestamp())
        return {0}

    monkeypatch.setattr(ApplianceTimes, "order_masks", order_masks)
    now = to_datetime(f"2026-10-25T{utc}:00Z", in_timezone="Europe/Berlin")
    # Starts every 45 seconds do not meet the minutes, so each one is searched on its own.
    day_long_washer(2, completed=1, slot_h=0.0125).open_orders(now)
    midnight = now.start_of("day").timestamp()
    assert moments == [midnight + 45 * index for index in range(count)]


def masks_of_run(model: ApplianceTimes, start: Any) -> set[int]:
    """Return what ``order_masks`` returns, for windows that open and close on quarter hours."""
    touched = 0
    for quarter in range(96):
        touched |= model.order_mask(start.add(minutes=15 * quarter), whole_run=False)
    whole = model.order_mask(start, whole_run=True)
    return {whole, model.order_mask(start, whole_run=False), touched}


@pytest.mark.parametrize(
    ("timezone", "day"),
    [
        ("Europe/Berlin", "2026-06-10"),
        ("Europe/Berlin", "2026-10-25"),
        ("Europe/Berlin", "2026-11-01"),
        ("Europe/Berlin", "2027-03-14"),
        ("Europe/Berlin", "2027-03-28"),
        ("America/New_York", "2026-06-10"),
        ("America/New_York", "2026-10-25"),
        ("America/New_York", "2026-11-01"),
        ("America/New_York", "2027-03-14"),
        ("America/New_York", "2027-03-28"),
    ],
)
def test_the_search_of_day_long_runs_is_the_same_as_for_each_start(
    monkeypatch: pytest.MonkeyPatch, timezone: str, day: str
) -> None:
    """The shared search gives the same masks as each start on its own, also at a time change."""
    model = day_long_washer(
        4,
        completed=1,
        cycle_time_windows={
            "windows": [
                {"start_time": start, "duration": duration, "value": cycle}
                for cycle, (start, duration) in enumerate(
                    [
                        ("00:00", "24 hours"),
                        ("00:15", "25 hours"),
                        ("02:00", "23 hours"),
                        # Only the second half of a run touches this window.
                        ("14:00", "2 hours"),
                    ]
                )
            ]
        },
    )
    now = to_datetime(f"{day}T00:30:00", in_timezone=timezone)
    started = start_of_day(now)
    direct = masks_of_run(model, started)
    expected = {0} | direct
    for minutes in (15, 30):
        expected |= masks_of_run(model, started.add(minutes=minutes))

    def order_masks(self: ApplianceTimes, start: Any) -> set[int]:
        raise AssertionError("each start is searched on its own")

    monkeypatch.setattr(ApplianceTimes, "order_masks", order_masks)
    assert model.open_orders(now) == ([], 1, expected, 3)
    model.reported_starts = [started]
    assert model.open_orders(now) == ([direct], 0, {0}, 3)


@pytest.mark.parametrize(
    ("start", "window", "masks"),
    [
        # It ends at 13:00, an hour after the window has closed.
        ("2027-03-27T12:00:00", "12:00", {0, 1}),
        # It ends at 11:00, before the window closes.
        ("2026-10-24T12:00:00", "11:30", {1}),
    ],
)
def test_a_day_long_run_takes_24_hours_at_a_time_change(
    start: str, window: str, masks: set[int]
) -> None:
    """The run does not end at the local time of its start, but the window closes at one."""
    model = day_long_washer(
        1,
        completed=0,
        cycle_time_windows={
            "windows": [{"start_time": window, "duration": "24 hours", "value": 0}]
        },
    )
    started = to_datetime(start, in_timezone="Europe/Berlin")
    model.reported_starts = [started]
    assert model.order_masks(started) == masks
    assert model.open_orders(started.add(minutes=30))[0] == [masks]
