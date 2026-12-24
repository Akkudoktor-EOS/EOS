"""Causal native presence forecasting; no household or controller is contacted."""

import functools
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from akkudoktoreos.measurement.measurement import Measurement
from akkudoktoreos.measurement.quality import MeasurementSample, SampleQuality
from akkudoktoreos.prediction.presence import (
    PresenceAbsence,
    PresenceCommonSettings,
    PresenceCorrection,
    PresenceDataRecord,
    PresenceHistory,
    PresenceZoneSettings,
    _local_clock,
    forecast_presence,
)
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Timezone,
    to_datetime,
    to_duration,
)

NOW = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)  # a Monday


class TestPresenceCalendar:
    """Local occupancy features preserve both daylight-saving transitions."""

    @pytest.mark.parametrize(
        "utc_start, expected_hours",
        [
            ("2026-03-29T00:45:00Z", [1.875, 3.125, 3.375, 3.625, 3.875]),
            ("2026-10-25T00:00:00Z", [2.125, 2.375, 2.625, 2.875, 2.125]),
        ],
    )
    def test_middle_of_slot_clock(self, utc_start: str, expected_hours: list[float]) -> None:
        start = to_datetime(utc_start, in_timezone="UTC").timestamp()
        stamps = start + np.arange(len(expected_hours)) * 900
        clock, weekend = _local_clock(stamps, Timezone("Europe/Berlin"))
        np.testing.assert_array_equal(clock, expected_hours)
        assert weekend.all()

    @pytest.mark.parametrize(
        "bound, expected_utc",
        [
            ("2026-03-29T02:30:00", "2026-03-29T01:30:00Z"),
            ("2026-10-25T02:30:00", "2026-10-25T00:30:00Z"),
            ("2026-10-25T02:30:00+01:00", "2026-10-25T01:30:00Z"),
        ],
    )
    def test_reported_local_absence(self, bound: str, expected_utc: str) -> None:
        absence = PresenceAbsence.model_validate({"start": bound})
        assert absence.resolve("Europe/Berlin") == (
            to_datetime(expected_utc, in_timezone="UTC").timestamp(),
            None,
        )

    @pytest.mark.parametrize("end", ["2026-03-29T03:05:00", "2026-03-29T03:55:00"])
    def test_spring_gap_rejects_nonpositive_elapsed_time(self, end: str) -> None:
        absence = PresenceAbsence.model_validate({"start": "2026-03-29T02:55:00", "end": end})
        with pytest.raises(ValueError, match="Absence end must be after its start"):
            absence.resolve("Europe/Berlin")

    @pytest.mark.parametrize(
        "start, end",
        [
            ("2026-03-29T01:55:00", "2026-03-29T03:05:00"),
            ("2026-10-25T02:55:00+02:00", "2026-10-25T02:05:00+01:00"),
        ],
    )
    def test_absence_crossing_clock_change_keeps_elapsed_time(self, start: str, end: str) -> None:
        absence = PresenceAbsence.model_validate({"start": start, "end": end})
        start_epoch, end_epoch = absence.resolve("Europe/Berlin")
        assert end_epoch is not None
        assert end_epoch - start_epoch == 600

    def test_aware_gap_absence_uses_the_supplied_offset_for_validation(self) -> None:
        after_gap = _berlin_stdlib_datetime("2026-03-29T01:05:00Z")
        # A caller-supplied wall time in the gap carries an explicit ZoneInfo offset.
        in_gap = after_gap.replace(hour=2, minute=55, fold=0)
        with pytest.raises(ValidationError, match="Absence end must be after its start"):
            PresenceAbsence(start=in_gap, end=after_gap)


def _berlin_stdlib_datetime(instant: str) -> datetime:
    utc = to_datetime(instant, in_timezone="UTC")
    return pd.Timestamp(utc).tz_convert("Europe/Berlin").to_pydatetime()


class TestPresenceCorrection:
    """Validate manual leases using elapsed time and preserve caller offsets."""

    @pytest.mark.parametrize(
        ("issued_utc", "valid_utc"),
        [
            pytest.param("2026-10-25T00:59:00Z", "2026-10-25T01:01:00Z", id="repeated-hour"),
            pytest.param("2026-03-26T11:00:00Z", "2026-04-02T11:00:00Z", id="spring-seven-days"),
            pytest.param("2026-10-22T11:00:00Z", "2026-10-29T11:00:00Z", id="fall-seven-days"),
        ],
    )
    def test_accepts_elapsed_lease_across_clock_changes(
        self, issued_utc: str, valid_utc: str
    ) -> None:
        issued_at = _berlin_stdlib_datetime(issued_utc)
        valid_until = _berlin_stdlib_datetime(valid_utc)
        assert issued_at.tzinfo is valid_until.tzinfo

        correction = PresenceCorrection(
            zone_id="area1", kind="away", issued_at=issued_at, valid_until=valid_until
        )

        serialized = correction.model_dump(mode="json")
        assert serialized["issued_at"] == issued_at.isoformat()
        assert serialized["valid_until"] == valid_until.isoformat()

    def test_rejects_elapsed_lease_over_seven_days_after_fall_change(self) -> None:
        issued_at = _berlin_stdlib_datetime("2026-10-22T11:00:00Z")
        valid_until = _berlin_stdlib_datetime("2026-10-29T12:00:00Z")

        with pytest.raises(ValidationError, match="at most seven days"):
            PresenceCorrection(
                zone_id="area1", kind="away", issued_at=issued_at, valid_until=valid_until
            )


def sample(at, value, status="measured", key="motion"):
    return MeasurementSample(
        date_time=at, key=key, value=value, quality=SampleQuality(status=status)
    )


def predict(samples, **changes):
    options: dict[str, Any] = dict(
        measurement_key="motion",
        now=NOW,
        starts=[NOW],
        timezone_name="UTC",
        settings=PresenceCommonSettings(),
    )
    options.update(changes)
    return forecast_presence(samples, **options)


def minutes(days, value_at, now=NOW):
    """One sample per minute of the last ``days`` days up to ``now``; ``value_at(t)`` gives it."""
    first = now - timedelta(days=days)
    return [
        sample(first + timedelta(minutes=i), value_at(first + timedelta(minutes=i)))
        for i in range(days * 1440 + 1)
    ]


def office_hours(t):
    """Present from 08:00 to 22:00 (UTC), away otherwise."""
    return 1.0 if 8 <= t.hour < 22 else 0.0


@functools.lru_cache(maxsize=None)
def routine_until(now=NOW):
    return minutes(21, office_hours, now=now)


@pytest.fixture
def routine():
    return list(routine_until())


def test_default_provider_is_disabled_and_enabled_requires_binding():
    assert PresenceCommonSettings().provider is None
    with pytest.raises(ValidationError):
        PresenceCommonSettings(provider="PresenceHistory")


def test_cold_start_is_unknown_with_comfort_and_no_fabricated_calendar():
    estimate = predict([])[0]
    assert estimate.probability is None
    assert estimate.require_comfort
    assert estimate.source == "unknown"


def test_too_little_covered_time_stays_unknown():
    history = [
        sample(NOW - timedelta(days=1) + timedelta(hours=2, minutes=i), 0.0) for i in range(5)
    ]
    estimate = predict(history, starts=[NOW + timedelta(hours=2)])[0]
    assert estimate.probability is None
    assert estimate.support_days == 0
    assert estimate.require_comfort


def test_slots_without_neighbours_teach_no_transition():
    # Every second quarter hour is observed for three days: slots enough, but no transition.
    history = [
        sample(NOW - timedelta(days=3) + timedelta(minutes=30 * q + m), 1.0)
        for q in range(144)
        for m in range(15)
    ]
    estimate = predict(history, starts=[NOW + timedelta(hours=1)])[0]
    assert estimate.probability is None and estimate.require_comfort


def test_future_samples_and_other_sensor_keys_cannot_change_forecast():
    base = [sample(NOW, 1.0)]
    poison = base + [sample(NOW + timedelta(seconds=1), 0.0), sample(NOW, 0.0, key="other")]
    assert [row.model_dump() for row in predict(base)] == [
        row.model_dump() for row in predict(poison)
    ]


def test_present_is_corrected_immediately_without_historical_training():
    estimate = predict([sample(NOW, 1.0)])[0]
    assert estimate.probability == 1
    assert estimate.require_comfort
    assert estimate.source == "sensor_present"


def test_the_pattern_is_recognised_and_the_state_decays_to_it():
    # Away since 22:00 the evening before, now 03:00 the next day: the room should be warm by
    # 09:00 and may be cool at 04:00, and the later forecast does not remember the state.
    now = datetime(2026, 11, 10, 3, tzinfo=timezone.utc)
    starts = [now + timedelta(minutes=15 * i) for i in range(1, 82)]
    out = predict(list(routine_until(now)), now=now, starts=starts)
    by_hour = {(row.date_time.hour, row.date_time.minute): row for row in out}
    assert by_hour[(4, 0)].probability < 0.05
    assert by_hour[(12, 0)].probability > 0.9
    assert by_hour[(23, 0)].probability < 0.3
    assert all(row.support_days >= 20 and not row.history_is_provisional for row in out)
    assert out[-1].probability == pytest.approx(out[-1].historical_probability, abs=0.02)


def test_the_state_is_carried_forward_with_the_rates_of_the_chain():
    # Present now (with a recent detection), the chain only forgets slowly in a steady pattern.
    now = datetime(2026, 11, 10, 12, 5, tzinfo=timezone.utc)
    starts = [now + timedelta(minutes=15 * i) for i in range(1, 8)]
    out = predict(list(routine_until(now)), now=now, starts=starts)
    assert out[0].source == "sensor_present"
    assert out[0].probability >= out[-1].probability >= out[-1].historical_probability - 1e-9
    assert out[0].probability > 0.95


def test_fit_recovers_known_rates():
    # A chain with constant rates a = 0.10 (absent to present) and b = 0.20 per quarter hour.
    rng = np.random.default_rng(7)
    days = 40
    state, quarters = 0, []
    for _ in range(days * 96):
        draw = rng.random()
        state = int(draw < 0.10) if state == 0 else int(draw >= 0.20)
        quarters.append(state)
    first = NOW - timedelta(days=days)
    history = [
        sample(first + timedelta(minutes=15 * q + m), float(state))
        for q, state in enumerate(quarters)
        for m in range(15)
    ]
    out = predict(history, starts=[NOW + timedelta(hours=h) for h in range(1, 13)])
    # stationary share a / (a + b) = 1/3, from a state that has been forgotten after a few hours
    assert np.mean([row.historical_probability for row in out]) == pytest.approx(1 / 3, abs=0.07)


def test_a_flash_of_the_radar_is_held_as_presence():
    # One detection every 5 minutes while at home (a flickering radar), nothing otherwise.
    def flicker(t):
        return 1.0 if 8 <= t.hour < 22 and t.minute % 5 == 0 else 0.0

    history = minutes(14, flicker)
    start = [NOW + timedelta(hours=1)]  # Monday 13:00
    held = predict(history, starts=start)[0]
    raw = predict(history, starts=start, settings=PresenceCommonSettings(occupancy_hold_seconds=0))[
        0
    ]
    assert held.historical_probability > 0.8
    assert raw.historical_probability < 0.5


def test_hold_is_a_union_clipped_to_the_covered_time():
    # Detections every minute and a long hold neither count more than the slot nor survive a gap
    # in the samples: the slot after an outage is not covered and teaches nothing.
    history = minutes(14, lambda t: 1.0)
    gap_start = NOW - timedelta(hours=1)
    kept = [s for s in history if not gap_start <= s.date_time < NOW - timedelta(minutes=20)]
    settings = PresenceCommonSettings(occupancy_hold_seconds=3600)
    out = predict(kept, settings=settings, starts=[NOW + timedelta(minutes=15)])
    assert out[0].probability is not None and 0 <= out[0].probability <= 1


def test_a_robot_vacuum_in_the_ignore_window_is_no_presence():
    # Away all day and night except a nightly robot run 01:15-02:50 (UTC) that the radar sees.
    def robot(t):
        return 1.0 if (t.hour, t.minute) >= (1, 15) and (t.hour, t.minute) < (2, 50) else 0.0

    history = minutes(14, robot)
    now = datetime(2026, 11, 9, 20, tzinfo=timezone.utc)
    starts = [now + timedelta(hours=5, minutes=15 * i) for i in range(1, 3)]  # 01:15, 01:30
    seen = predict(history, now=now, starts=starts)
    ignored = predict(history, now=now, starts=starts, ignore_windows=[("01:00", "03:00")])
    assert min(row.historical_probability for row in seen) > 0.5
    assert max(row.historical_probability for row in ignored) < 0.05
    # also the live sensor state: a detection inside the window is not presence
    live = history + [sample(datetime(2026, 11, 9, 2, tzinfo=timezone.utc), 1.0)]
    at_two = datetime(2026, 11, 9, 2, tzinfo=timezone.utc)
    kwargs = dict(now=at_two, starts=[at_two], ignore_windows=[("01:00", "03:00")])
    assert predict(live, **kwargs)[0].source != "sensor_present"
    assert predict(live, now=at_two, starts=[at_two])[0].source == "sensor_present"


class TestPresenceZoneSettings:
    """Daily ignore windows use the wall clock in the configured location."""

    def test_local_window_can_cross_midnight(self) -> None:
        settings = PresenceZoneSettings(measurement_key="m", ignore_windows=[("22:00", "02:00")])
        assert settings.ignore_windows == [("22:00", "02:00")]

    @pytest.mark.parametrize(
        "window", [("late", "02:00"), ("22:00+01:00", "02:00"), ("22:00", "02:00Z")]
    )
    def test_offsets_and_invalid_clocks_are_rejected(self, window: tuple[str, str]) -> None:
        with pytest.raises(ValidationError):
            PresenceZoneSettings(measurement_key="m", ignore_windows=[window])


@pytest.mark.parametrize(
    "status,value", [("invalid", 0.0), ("unavailable", None), ("estimated", 0.0)]
)
def test_nonmeasured_sensor_data_is_not_absence(routine, status, value):
    estimate = predict(routine + [sample(NOW, value, status)])[0]
    assert estimate.require_comfort
    assert estimate.source == "unknown"


def test_an_unhealthy_sensor_starts_the_chain_at_the_profile(routine):
    # The last sample is stale: the near future follows the profile, never a state, and keeps comfort.
    now = NOW + timedelta(hours=3)
    out = predict(routine, now=now, starts=[now + timedelta(minutes=15 * i) for i in (1, 2)])
    assert [row.source for row in out] == ["unknown", "unknown"]
    assert all(row.require_comfort for row in out)
    assert all(row.probability == row.historical_probability for row in out)


def test_absence_requires_continuous_valid_delay_and_history_support():
    now = NOW.replace(hour=23)  # the routine has been away for an hour by now
    history = list(routine_until(now))
    estimate = predict(history, now=now, starts=[now])[0]
    assert estimate.source == "sensor_absent"
    assert not estimate.require_comfort
    gap = [
        s
        for s in history
        if not now - timedelta(minutes=25) <= s.date_time <= now - timedelta(minutes=20)
    ]
    assert predict(gap, now=now, starts=[now])[0].source == "unknown"  # the chain is broken
    assert predict(history[-40:], now=now, starts=[now])[0].require_comfort  # no history yet


def test_too_little_history_never_lowers_comfort_unless_opted_in():
    history = minutes(3, lambda t: 0.0)
    start = [NOW + timedelta(hours=2)]
    closed = predict(history, starts=start)[0]
    assert closed.history_is_provisional and closed.support_days == 3 and closed.require_comfort
    opted = PresenceCommonSettings(
        allow_provisional_setback=True, absence_probability_threshold=0.4
    )
    assert not predict(history, starts=start, settings=opted)[0].require_comfort


def test_invalid_replacement_of_same_timestamp_wins():
    estimate = predict([sample(NOW, 1.0), sample(NOW, None, "invalid")])[0]
    assert estimate.source == "unknown"
    assert estimate.probability is None


def test_manual_away_expires_and_observed_presence_can_correct_it():
    correction = PresenceCorrection(
        zone_id="area1", kind="away", issued_at=NOW, valid_until=NOW + timedelta(hours=1)
    )
    starts = [NOW + timedelta(minutes=minute) for minute in (0, 45, 60)]
    result = predict([], starts=starts, correction=correction)
    assert [row.require_comfort for row in result] == [False, False, True]
    assert predict([sample(NOW, 1.0)], correction=correction)[0].require_comfort


def test_manual_comfort_overrides_supported_absence(routine):
    correction = PresenceCorrection(
        zone_id="area1", kind="comfort", issued_at=NOW, valid_until=NOW + timedelta(hours=1)
    )
    assert predict(routine, correction=correction)[0].source == "manual_comfort"


def test_naive_times_and_nonprospective_intervals_rejected():
    with pytest.raises(ValueError, match="aware"):
        predict([], now=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError, match="prospective"):
        predict([], starts=[NOW - timedelta(seconds=1)])


@pytest.mark.asyncio
async def test_native_provider_roundtrip_uses_measurement_quality_and_prediction_keys(
    config_eos, monkeypatch
):
    from akkudoktoreos.core.coreabc import get_measurement, get_prediction
    from akkudoktoreos.prediction import presence as module

    config_eos.merge_settings_from_dict(
        {
            "presence": {
                "provider": "PresenceHistory",
                "zones": {"area1": {"measurement_key": "motion"}},
            },
            "measurement": {"channels": {"motion": {"quantity": "presence", "unit": "1"}}},
            "prediction": {"hours": 1},
        }
    )

    def fixed_issue_time(value: Any = None, **kwargs: Any) -> DateTime:
        return to_datetime(NOW if value is None else value, **kwargs)

    monkeypatch.setattr(module, "to_datetime", fixed_issue_time)
    provider = next(row for row in get_prediction().providers if isinstance(row, PresenceHistory))
    monkeypatch.setattr(type(provider), "ems_start_datetime", NOW)
    # A private attribute lives in __pydantic_private__: monkeypatch.setattr would delete it on undo
    # and break the shared provider for later tests (#1637).
    private = provider.__pydantic_private__
    assert private is not None
    monkeypatch.setitem(private, "_corrections", {})
    await get_measurement().import_samples([sample(NOW, 1.0)])
    await provider._update_data()
    values = await provider.key_to_lists(
        "presence_probability_area1",
        start_datetime=to_datetime(NOW),
        end_datetime=to_datetime(NOW + timedelta(hours=1)),
    )
    assert values[1][0] == 1.0
    assert "presence_comfort_area1" in PresenceDataRecord.record_keys()
    assert provider.enabled()


@pytest.mark.parametrize("kind", ["away", "comfort"])
def test_native_eos_datetimes_preserve_timezone_at_correction_return_boundary(kind):
    correction = PresenceCorrection(
        zone_id="area1", kind=kind, issued_at=NOW, valid_until=NOW + timedelta(minutes=30)
    )
    starts = [to_datetime(NOW + timedelta(minutes=m)) for m in (0, 15, 30)]
    result = predict([], now=to_datetime(NOW), starts=starts, correction=correction)
    assert [r.source for r in result] == (
        ["manual_away", "manual_away", "unknown"]
        if kind == "away"
        else ["manual_comfort", "manual_comfort", "unknown"]
    )


class TestPartialPresenceInterval:
    """Reported and manual schedules apply through the end of the remaining first quarter."""

    @pytest.mark.parametrize("manual", [False, True])
    def test_the_first_interval_ends_at_the_clock_change(
        self, manual: bool, set_other_timezone: Callable[[str], str]
    ) -> None:
        set_other_timezone("Asia/Singapore")
        zone = "Europe/Berlin"
        observation = to_datetime("2026-10-25T02:58:00+02:00", in_timezone=zone)
        edge = to_datetime("2026-10-25T02:00:00+01:00", in_timezone=zone)
        # The local clock repeats an hour two minutes after this observation.
        options: dict[str, Any]
        if manual:
            options = {
                "correction": PresenceCorrection(
                    zone_id="area1", kind="away", issued_at=observation, valid_until=edge
                )
            }
        else:
            options = {"absences": [PresenceAbsence(start=observation, end=edge)]}
        estimates = predict(
            [],
            now=observation,
            starts=[observation, edge],
            first_interval_end=edge,
            timezone_name=zone,
            **options,
        )
        assert [estimate.source for estimate in estimates] == (
            ["manual_away", "unknown"] if manual else ["reported_absence", "reported_return"]
        )
        assert [estimate.require_comfort for estimate in estimates] == [False, True]

    @pytest.mark.parametrize(("minutes", "next_slot"), [(0, False), (12, True), (16, False)])
    def test_the_partial_interval_must_end_within_the_first_quarter(
        self, minutes: int, next_slot: bool
    ) -> None:
        observation = to_datetime("2026-01-15T10:05:00Z", in_timezone="UTC")
        edge = observation + to_duration("10 minutes")
        with pytest.raises(ValueError, match="interval"):
            predict(
                [],
                now=observation,
                starts=[observation, edge] if next_slot else [observation],
                first_interval_end=observation + to_duration(f"{minutes} minutes"),
            )


@pytest.mark.asyncio
async def test_the_forecast_is_calculated_outside_the_event_loop(config_eos):
    """Weeks of samples take up to seconds to evaluate."""
    config_eos.merge_settings_from_dict(
        {"presence": {"zones": {"living": {"measurement_key": "presence-living"}}}}
    )
    threads = []

    def forecast(*_args, **_kwargs):
        threads.append(threading.get_ident())
        return []

    now = to_datetime("2026-06-10T12:00:00+02:00")
    with (
        patch.object(Measurement, "get_samples", AsyncMock(return_value=[])),
        patch("akkudoktoreos.prediction.presence.forecast_presence", side_effect=forecast),
    ):
        await PresenceHistory().forecast_zone("living", now=now, starts=[now])
    assert len(threads) == 1 and threads[0] != threading.get_ident()
