"""Tests for the historical archive and market calendar of price calibration."""

import pytest

from akkudoktoreos.prediction import elecpricecalibration as calibration
from akkudoktoreos.utils.datetimeutil import to_datetime, to_iso_date


class TestCalibrationCalendar:
    """Keep Berlin market-day boundaries and UTC archive dates stable."""

    @pytest.mark.parametrize(
        ("model_day", "day", "first_hour", "last_hour", "count", "day_four_hours"),
        [
            (
                "20260325",
                "2026-03-25",
                "2026-03-26T23:00:00+00:00",
                "2026-03-30T21:00:00+00:00",
                95,
                23,
            ),
            (
                "2026-W43-3",
                "2026-10-21",
                "2026-10-22T22:00:00+00:00",
                "2026-10-26T22:00:00+00:00",
                97,
                25,
            ),
        ],
    )
    def test_archive_roundtrip_covers_both_berlin_clock_changes(
        self,
        model_day: str,
        day: str,
        first_hour: str,
        last_hour: str,
        count: int,
        day_four_hours: int,
    ) -> None:
        """DST shifts the UTC span and D+4 sample count while archived offsets stay stable."""
        raw = [[float(i)] * count for i in range(5)]
        start = to_datetime(first_hour, in_timezone="UTC")
        hours = [start.add(hours=i).in_timezone("Europe/Berlin").isoformat() for i in range(count)]
        archive = calibration.new_archive("synthetic")
        assert calibration.archive_raw(
            archive,
            raw,
            hours,
            model_day,
            basis_version="synthetic",
            model_month=day[:7],
            issued_at=f"{day}T08:30:00+01:00",
        )
        entry = archive["entries"][day]
        assert entry["model_day"] == day
        assert entry["issued_at"] == f"{day}T07:30:00+00:00"
        assert len(entry["hours_utc"]) == count
        assert entry["hours_utc"][0] == first_hour
        assert entry["hours_utc"][-1] == last_hour

        known = dict.fromkeys(hours, 1.0)
        issue = to_iso_date(day)
        for days_after_issue in (5, 6, 60, 61):
            records = calibration.observed_entries(
                archive,
                known,
                basis_version="synthetic",
                model_day=issue.add(days=days_after_issue),
                window_days=60,
            )
            if days_after_issue in (6, 60):
                assert len(records[issue][4]) == day_four_hours
                assert len(records[issue][5]) == 24
            else:
                assert records == {}

        corrected = calibration.apply_parameters(
            raw, hours, model_day, {4: (-1.0, 1.0), 5: (-2.0, 2.0)}, mode="additive"
        )
        assert corrected[0].count(-1.0) == day_four_hours
        assert corrected[0].count(-2.0) == 24
        assert corrected[0].count(0.0) == 48
        assert raw[0] == [0.0] * count

    def test_model_day_rejects_timestamp_and_invalid_calendar_date(self) -> None:
        """A model day is a valid date, whereas forecast hours must be aware instants."""
        with pytest.raises(ValueError, match="must not include a time"):
            calibration.apply_parameters(
                [], [], to_datetime("2026-01-01T00:00:00Z"), None, mode="additive"
            )
        with pytest.raises(ValueError, match="day is out of range"):
            calibration.apply_parameters([], [], "2026-02-29", None, mode="additive")
        with pytest.raises(ValueError, match="requires a timezone"):
            calibration.apply_parameters(
                [], ["2026-01-03T00:00:00"], "2026-01-01", None, mode="additive"
            )


def test_fit_parameters_uses_the_closed_causal_window_and_same_quantile_corrections() -> None:
    """Only issues from D−60 through D−6 contribute to the normalized fit."""
    day = to_iso_date("2026-06-17")
    records = {
        day.subtract(days=i): {
            horizon: [(-2.0, 4.0, 2.0)] if 6 <= i <= 60 else [(-100.0, 200.0, 1.0)]
            for horizon in (4, 5)
        }
        for i in range(62)
    }
    parameters, diagnostic = calibration.fit_parameters(
        records, day, window_days=60, mode="normalized"
    )
    assert parameters == {4: (-1.0, 2.0), 5: (-1.0, 2.0)}
    assert diagnostic["first_issue"] == "2026-04-18"
    assert diagnostic["last_issue"] == "2026-06-11"
    assert diagnostic["sample_days"] == 55
    assert diagnostic["status"] == "ready"
