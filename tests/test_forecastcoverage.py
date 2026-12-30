"""Raw forecast coverage must survive resampling without inventing valid intervals."""

from unittest.mock import AsyncMock, Mock

import numpy as np
import pandas as pd
import pytest

from akkudoktoreos.optimization.forecast import bounded_forecast_array
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration


@pytest.mark.asyncio
@pytest.mark.parametrize("drop,missing", [(1, 4), (2, 8)])
async def test_hourly_gaps_and_unavailable_tail_are_not_forward_filled(drop, missing):
    index = pd.date_range("2026-09-16T00:00:00Z", periods=4, freq="h").delete(drop)
    prediction = Mock(key_to_raw_series=AsyncMock(return_value=pd.Series([100.0] * 3, index=index)))
    start = to_datetime("2026-09-16T00:00:00Z", in_timezone="UTC")
    values = await bounded_forecast_array(
        prediction,
        key="pv",
        start_datetime=start,
        end_datetime=start.add(hours=5),
        interval=to_duration(900),
    )
    assert np.isnan(values[missing : missing + 4]).all()
    assert np.isnan(values[16:]).all()
    assert np.isfinite(values[:4]).all()


@pytest.mark.asyncio
async def test_downsampling_requires_complete_coverage_and_uses_interval_average():
    index = pd.date_range("2026-09-16T00:00:00Z", periods=8, freq="15min")
    series = pd.Series([100.0, 200.0, 300.0, 400.0, 100.0, np.nan, 100.0, 100.0], index=index)
    prediction = Mock(key_to_raw_series=AsyncMock(return_value=series))
    start = to_datetime("2026-09-16T00:00:00Z", in_timezone="UTC")
    values = await bounded_forecast_array(
        prediction,
        key="pv",
        start_datetime=start,
        end_datetime=start.add(hours=2),
        interval=to_duration(3600),
    )
    assert values[0] == 250.0
    assert np.isnan(values[1])


@pytest.mark.asyncio
async def test_non_aligned_source_intervals_are_weighted_by_actual_overlap():
    index = pd.date_range("2026-09-16T00:05:00Z", periods=4, freq="15min")
    prediction = Mock(
        key_to_raw_series=AsyncMock(
            return_value=pd.Series([100.0, 400.0, 700.0, 1000.0], index=index)
        )
    )
    start = to_datetime("2026-09-16T00:00:00Z", in_timezone="UTC")
    values = await bounded_forecast_array(
        prediction,
        key="pv",
        start_datetime=start,
        end_datetime=start.add(hours=1),
        interval=to_duration(900),
    )
    assert np.isnan(values[0])
    assert values[1] == pytest.approx(300.0)
    assert values[2] == pytest.approx(600.0)


HOUR = 3600
QUARTER = 900


class TestBoundedForecastArray:
    """Validity of each stored value on a time grid that is not the same everywhere."""

    START = to_datetime("2026-09-16T00:00:00Z", in_timezone="UTC")

    async def _read(self, offsets, *, hours, interval, values=None):
        """Read a series with values at the given offsets [s] from START."""
        index = pd.DatetimeIndex([self.START.add(seconds=offset) for offset in offsets])
        series = pd.Series([100.0] * len(offsets) if values is None else values, index=index)
        return await bounded_forecast_array(
            Mock(key_to_raw_series=AsyncMock(return_value=series)),
            key="pv",
            start_datetime=self.START,
            end_datetime=self.START.add(hours=hours),
            interval=to_duration(interval),
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interval", [QUARTER, HOUR])
    @pytest.mark.parametrize(
        "earlier",
        [
            pytest.param([-8 * QUARTER + i * QUARTER for i in range(8)], id="grid-change-at-start"),
            pytest.param([-48 * HOUR, -48 * HOUR + 420], id="close-pair-two-days-ago"),
            pytest.param([i * QUARTER for i in range(-4, 8)], id="grid-change-within-horizon"),
        ],
    )
    async def test_closer_values_elsewhere_do_not_shorten_hourly_values(self, earlier, interval):
        offsets = sorted({*earlier, *(hour * HOUR for hour in range(2 if earlier[-1] > 0 else 0, 12))})
        values = await self._read(offsets, hours=12, interval=interval)
        assert np.isfinite(values).all()

    @pytest.mark.asyncio
    async def test_records_without_value_are_no_timestamps(self):
        """Another key of the provider comes every 15 minutes."""
        values = await self._read(
            [i * QUARTER for i in range(48)],
            hours=12,
            interval=HOUR,
            values=[100.0 if i % 4 == 0 else np.nan for i in range(48)],
        )
        assert (values == 100.0).all()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "missing",
        [[5], [5, 7], [5, 6, 7], [4, 5, 6, 7], [5, 7, 9], [16], [18], [44]],
    )
    async def test_gap_stays_a_gap_next_to_a_grid_change(self, missing):
        """15-minute values until 04:00, hourly ones after; a missing value is never bridged."""
        grid = [i * QUARTER for i in range(16)] + [hour * HOUR for hour in range(4, 16)]
        validity = {offset: QUARTER if offset < 4 * HOUR else HOUR for offset in grid}
        removed = {slot * QUARTER for slot in missing if slot < 16}
        removed |= {(4 + slot - 16) * HOUR for slot in missing if 16 <= slot < 28}
        removed |= {11 * HOUR for slot in missing if slot == 44}
        values = await self._read(
            [offset for offset in grid if offset not in removed], hours=16, interval=QUARTER
        )
        expected = np.zeros(64, dtype=bool)
        for offset in removed:
            first = offset // QUARTER
            expected[first : first + validity[offset] // QUARTER] = True
        np.testing.assert_array_equal(np.isnan(values), expected)

    @pytest.mark.asyncio
    async def test_a_gap_right_after_the_grid_change_is_not_shortened(self):
        """The value before the gap may be the last 15-minute one: it counts for 15 minutes."""
        offsets = [i * QUARTER for i in range(16)] + [hour * HOUR for hour in (4, 6, 7, 8, 9, 10)]
        values = await self._read(offsets, hours=10, interval=QUARTER)
        assert np.flatnonzero(np.isnan(values)).tolist() == list(range(17, 24))

    @pytest.mark.asyncio
    async def test_records_without_value_after_a_single_value_mark_missing_ones(self):
        values = await self._read(
            [0, QUARTER, 2 * QUARTER], hours=1, interval=QUARTER, values=[100.0, np.nan, np.nan]
        )
        assert np.isfinite(values).tolist() == [True, False, False, False]

    @pytest.mark.asyncio
    async def test_change_from_hourly_to_quarter_hourly(self):
        offsets = [hour * HOUR for hour in range(6)] + [6 * HOUR + i * QUARTER for i in range(8)]
        values = await self._read(offsets, hours=9, interval=QUARTER)
        assert np.isfinite(values[:32]).all()
        assert np.isnan(values[32:]).all()
