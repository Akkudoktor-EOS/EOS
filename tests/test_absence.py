"""Reported absences ("away from ... until ..."): presence provider, bands and request plumbing."""

import math
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from akkudoktoreos.measurement.quality import MeasurementSample, SampleQuality
from akkudoktoreos.prediction.presence import (
    PresenceAbsence,
    PresenceCommonSettings,
    PresenceEstimate,
    forecast_presence,
)
from akkudoktoreos.thermal.thermalcomfort import (
    DEFAULT_ABSENCE_MINIMUM_C,
    comfort_bands_from_presence,
    reported_absence_band,
)
from akkudoktoreos.thermal.thermalmodels import ThermalComfortBand
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

TZN = "Europe/Berlin"
KEY = "motion"
MONDAY = to_datetime("2026-07-06", in_timezone=TZN)
LIVE: dict[str, Any] = dict(
    absence_delay_seconds=900, allow_provisional_setback=True, absence_probability_threshold=0.4
)


def sample(stamp: DateTime, value: float) -> MeasurementSample:
    """Create a measured sample using the UTC representation of its instant."""
    return MeasurementSample(
        date_time=stamp.in_timezone("UTC"),
        key=KEY,
        value=value,
        quality=SampleQuality(status="measured"),
    )


def history(
    days: int, absent: Callable[[int, DateTime, int], bool], start: DateTime = MONDAY
) -> list[MeasurementSample]:
    """Generate one minute of occupancy observations at a time."""
    out = []
    for d in range(days):
        day = start.add(days=d)
        for m in range(1440):
            out.append(sample(day.add(minutes=m), 0.0 if absent(d, day, m) else 1.0))
    return out


def office(_day_offset: int, day: DateTime, minute: int) -> bool:
    """Return whether the resident is at work at this local minute."""
    return day.weekday() < 5 and 450 <= minute < 1020


def run(
    samples: list[MeasurementSample],
    now: DateTime,
    hours: int = 48,
    absences: Sequence[PresenceAbsence] | None = None,
    **cfg: Any,
) -> list[PresenceEstimate]:
    """Forecast presence from the next quarter-hour boundary."""
    now_utc = now.in_timezone("UTC")
    first = math.ceil(now_utc.timestamp() / 900) * 900
    first_start = to_datetime(first, in_timezone="UTC")
    starts: list[datetime] = [first_start.add(minutes=15 * i) for i in range(hours * 4)]
    return forecast_presence(
        samples,
        measurement_key=KEY,
        now=now_utc,
        starts=starts,
        timezone_name=TZN,
        settings=PresenceCommonSettings(**cfg),
        absences=absences,
    )


def until(data: list[MeasurementSample], now: DateTime) -> list[MeasurementSample]:
    """Retain observations available by the specified instant."""
    limit = now.in_timezone("UTC")
    return [s for s in data if s.date_time <= limit]


NOW = MONDAY.add(days=28, hours=9, minutes=5)  # Monday 09:05 after four weeks
DATA = until(history(29, office), NOW)


def at(estimates: list[PresenceEstimate], when: DateTime) -> PresenceEstimate:
    """Find the forecast interval with the specified start."""
    return next(e for e in estimates if e.date_time == when.in_timezone("UTC"))


def test_settings_default_to_no_absences() -> None:
    s = PresenceCommonSettings()
    assert s.absences == [] and s.absence_return_hold_minutes == 120


class TestPresenceAbsence:
    """Verify how reported periods handle dates and invalid input."""

    def test_naive_times_use_the_installation_zone_and_offsets_are_exact(self) -> None:
        start_text = "2026-11-14T13:55:00"
        end_text = "2026-11-15T14:00:00"
        a = PresenceAbsence(
            start=to_datetime(start_text, in_timezone=TZN, to_naiv=True),
            end=to_datetime(end_text, in_timezone=TZN, to_naiv=True),
        )
        start, end = a.resolve(TZN)
        assert start == to_datetime(start_text, in_timezone=TZN).timestamp()
        assert end == to_datetime(end_text, in_timezone=TZN).timestamp()
        b = PresenceAbsence.model_validate(
            {"start": "2026-11-14T12:55:00Z", "end": "2026-11-15T13:00:00+00:00"}
        )
        assert b.resolve("Asia/Tokyo")[0] == start  # an offset ignores the installation zone
        assert PresenceAbsence(start=a.start).resolve(TZN)[1] is None

    def test_invalid_absences_are_rejected(self) -> None:
        start = to_datetime("2026-11-14", in_timezone="UTC")
        end = start.add(days=1)
        with pytest.raises(ValidationError):
            PresenceAbsence(start=end.naive(), end=start.naive())
        with pytest.raises(ValidationError):
            PresenceAbsence(start=start, end=end.naive())
        with pytest.raises(ValidationError):
            PresenceCommonSettings(absence_return_hold_minutes=-1)

    def test_absences_load_from_the_configuration_dictionary(self) -> None:
        s = PresenceCommonSettings.model_validate(
            {
                "absences": [
                    {"start": "2026-11-14T13:55:00", "end": "2026-11-15T14:00:00", "label": "Reise"}
                ]
            }
        )
        assert s.absences[0].label == "Reise"
        again = PresenceCommonSettings.model_validate(s.model_dump())
        assert [a.model_dump() for a in again.absences] == [a.model_dump() for a in s.absences]


class TestForecastPresence:
    """Verify how reported periods interact with the occupancy forecast."""

    def test_reported_absence_beats_the_learned_pattern_and_the_return_gets_comfort(self) -> None:
        end = NOW.add(hours=24)
        absence = [PresenceAbsence(start=NOW.subtract(hours=1), end=end)]
        plain = run(DATA, NOW, **LIVE)
        est = run(DATA, NOW, absences=absence, **LIVE)
        # Monday 17:30 would be learned as present ...
        evening = NOW.replace(hour=18, minute=0)
        assert (
            at(plain, evening).require_comfort
            and not at(plain, evening).source == "reported_absence"
        )
        # ... but the report wins: reduction until the return
        assert (
            at(est, evening).source == "reported_absence" and not at(est, evening).require_comfort
        )
        assert at(est, evening).probability == 0.0
        # the slot with the return and the two hours after it need comfort
        ret = end.replace(minute=0, second=0, microsecond=0)
        for k in range(0, 8):
            slot = at(est, ret.add(minutes=15 * k))
            assert slot.require_comfort and slot.source == "reported_return"
        after = at(est, ret.add(hours=2, minutes=30))
        assert after.source != "reported_return"
        # the slot just before the return stays an absence slot
        assert at(est, ret.subtract(minutes=15)).source == "reported_absence"

    def test_return_slot_straddling_a_quarter_hour_is_comfortable(self) -> None:
        end = NOW.add(hours=10, minutes=7)  # not on the grid
        est = run(
            DATA, NOW, absences=[PresenceAbsence(start=NOW.subtract(hours=1), end=end)], **LIVE
        )
        straddle = (NOW.add(hours=10, minutes=0)).replace(second=0, microsecond=0)
        straddle = straddle.replace(minute=(straddle.minute // 15) * 15)
        assert at(est, straddle).source in ("reported_return", "reported_absence")
        first_after = [e for e in est if e.source == "reported_return"][0]
        first_after_start = to_datetime(first_after.date_time, in_timezone="UTC")
        assert first_after_start <= end.in_timezone("UTC") < first_after_start.add(minutes=15)

    def test_open_ended_absence_covers_the_whole_horizon_without_a_return(self) -> None:
        est = run(
            DATA, NOW, absences=[PresenceAbsence(start=NOW.subtract(hours=1))], hours=72, **LIVE
        )
        assert all(e.source == "reported_absence" for e in est[2:]) and not any(
            e.require_comfort for e in est[2:]
        )
        assert not any(e.source == "reported_return" for e in est)

    def test_a_future_absence_only_covers_its_own_period(self) -> None:
        start = (NOW.add(hours=6)).replace(minute=0)
        est = run(
            DATA, NOW, absences=[PresenceAbsence(start=start, end=start.add(hours=5))], **LIVE
        )
        kinds = [e.source for e in est]
        assert "reported_absence" in kinds and "reported_return" in kinds
        assert kinds[0] != "reported_absence"
        assert at(est, start.add(minutes=15)).source == "reported_absence"
        assert at(est, start.subtract(minutes=15)).source != "reported_absence"

    def test_two_back_to_back_absences_do_not_force_comfort_in_between(self) -> None:
        a = PresenceAbsence(start=NOW.subtract(hours=1), end=NOW.add(hours=5))
        b = PresenceAbsence(start=NOW.add(hours=5), end=NOW.add(hours=9))
        est = run(DATA, NOW, absences=[a, b], **LIVE)
        joint = (NOW.add(hours=5)).replace(minute=0, second=0, microsecond=0)
        assert at(est, joint.add(minutes=15)).source == "reported_absence"

    def test_someone_at_home_right_now_is_not_overruled_by_a_report(self) -> None:
        present = DATA + [sample(NOW, 1.0)]  # replaces the 09:05 sample (last wins)
        est = run(
            present,
            NOW,
            absences=[PresenceAbsence(start=NOW.subtract(hours=1), end=NOW.add(hours=24))],
            **LIVE,
        )
        assert est[0].source == "sensor_present" and est[0].require_comfort
        assert est[20].source == "reported_absence"

    def test_zone_filter_and_manual_comfort_priority(self) -> None:
        a = PresenceAbsence(start=NOW.subtract(hours=1), end=NOW.add(hours=24), zone_ids=["other"])
        assert a.zone_ids == ["other"]
        from akkudoktoreos.prediction.presence import PresenceCorrection

        absence = [PresenceAbsence(start=NOW.subtract(hours=1), end=NOW.add(hours=24))]
        corr = PresenceCorrection(
            zone_id="z",
            kind="comfort",
            issued_at=NOW.subtract(minutes=1),
            valid_until=NOW.add(hours=3),
        )
        now_utc = NOW.in_timezone("UTC")
        starts: list[datetime] = [now_utc.add(minutes=15 * i) for i in range(8)]
        est = forecast_presence(
            DATA,
            measurement_key=KEY,
            now=now_utc,
            starts=starts,
            timezone_name=TZN,
            settings=PresenceCommonSettings(**LIVE),
            correction=corr,
            absences=absence,
        )
        assert all(e.source == "manual_comfort" and e.require_comfort for e in est[:6])

    def test_reported_absence_days_do_not_enter_the_learned_pattern(self) -> None:
        # Week 3 the household is away all day (including evenings), reported as an absence.
        def away_week(d: int, day: DateTime, m: int) -> bool:
            return office(d, day, m) or (14 <= d < 19)

        polluted = until(history(29, away_week), NOW)
        window_start = (MONDAY.add(days=14)).in_timezone("UTC")
        window_end = (MONDAY.add(days=19)).in_timezone("UTC")
        clean = [s for s in polluted if not (window_start <= s.date_time < window_end)]
        report = [PresenceAbsence(start=MONDAY.add(days=14), end=MONDAY.add(days=19))]
        a = run(clean, NOW, **LIVE)
        ignoring = run(polluted, NOW, absences=report, **LIVE)
        naive = run(polluted, NOW, **LIVE)
        assert [e.model_dump() for e in a] == [e.model_dump() for e in ignoring]
        assert [e.model_dump() for e in a] != [e.model_dump() for e in naive]  # the report mattered


OCC = ThermalComfortBand(min_temperature_c=20.7, target_temperature_c=21.0, max_temperature_c=24.0)
UNOCC = ThermalComfortBand(
    min_temperature_c=16.0, target_temperature_c=16.3, max_temperature_c=21.5
)


def test_absence_band_minimum_order_and_default() -> None:
    assert reported_absence_band(OCC, UNOCC, None) == UNOCC
    low = reported_absence_band(OCC, UNOCC, 12.0)
    assert low.min_temperature_c == 12.0 and low.max_temperature_c == 21.5
    none = reported_absence_band(OCC, None, None)
    assert none.min_temperature_c == DEFAULT_ABSENCE_MINIMUM_C == 14.0
    assert none.min_temperature_c < none.target_temperature_c <= none.max_temperature_c
    assert (
        reported_absence_band(OCC, None, 30.0).min_temperature_c == OCC.min_temperature_c
    )  # never above comfort


def _estimates(
    kinds: Sequence[Literal["comfort", "history", "reported_absence", "reported_return"]],
) -> list[PresenceEstimate]:
    t0 = to_datetime("2026-11-14T14:00:00Z", in_timezone="UTC")
    out = []
    for i, kind in enumerate(kinds):
        comfort = kind in ("comfort", "reported_return")
        out.append(
            PresenceEstimate(
                date_time=t0.add(minutes=15 * i),
                probability=1.0 if comfort else 0.0,
                probability_upper=1.0 if comfort else 0.0,
                require_comfort=comfort,
                source="history" if kind == "comfort" else kind,
            )
        )
    return out


class TestComfortBandsFromPresence:
    """Verify comfort and protection bands around a reported absence."""

    def test_bands_use_the_absence_minimum_and_warm_up_before_the_return_even_without_zone_band(
        self,
    ) -> None:
        est = _estimates(["reported_absence" if i < 8 else "reported_return" for i in range(10)])
        reported = reported_absence_band(OCC, None, None)
        bands = comfort_bands_from_presence(
            est, OCC, None, preheat_seconds=3600, reported_absence=reported
        )
        assert bands[0] == reported  # far from the return: protection minimum only
        assert (
            bands[5].min_temperature_c == reported.min_temperature_c
            and bands[5].target_temperature_c == OCC.target_temperature_c
        )
        assert bands[8] == OCC and bands[9] == OCC
        # learned reductions keep the occupied band when the zone has no absence band
        learned = comfort_bands_from_presence(
            _estimates(["history"] * 2), OCC, None, reported_absence=reported
        )
        assert learned == (OCC, OCC)

    def test_default_arguments_keep_the_old_band_conversion(self) -> None:
        est = _estimates(
            ["reported_absence", "reported_absence", "reported_absence", "comfort", "comfort"]
        )
        old = comfort_bands_from_presence(est, OCC, UNOCC, preheat_seconds=900)
        same = comfort_bands_from_presence(
            est, OCC, UNOCC, preheat_seconds=900, reported_absence=None
        )
        assert old == same
        assert comfort_bands_from_presence(est, OCC, None) == tuple(OCC for _ in est)
