import json
from pathlib import Path

import numpy as np
import numpy.testing as npt
import pandas as pd
import pytest

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.optimization.forecast import bounded_forecast_array
from akkudoktoreos.prediction.pvforecastimport import PVForecastImport
from akkudoktoreos.utils.datetimeutil import compare_datetimes, to_datetime, to_duration

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")

FILE_TESTDATA_PVFORECASTIMPORT_1_JSON = DIR_TESTDATA.joinpath("import_input_1.json")


@pytest.fixture
def provider(sample_import_1_json, config_eos):
    """Fixture to create a PVForecastProvider instance."""
    settings = {
        "pvforecast": {
            "provider": "PVForecastImport",
            "pvforecastimport": {
                "import_file_path": str(FILE_TESTDATA_PVFORECASTIMPORT_1_JSON),
                "import_json": json.dumps(sample_import_1_json),
            },
        }
    }
    config_eos.merge_settings_from_dict(settings)
    provider = PVForecastImport()
    provider._db_reset_state()
    assert provider.enabled()
    return provider


@pytest.fixture
def sample_import_1_json():
    """Fixture that returns sample forecast data report."""
    with FILE_TESTDATA_PVFORECASTIMPORT_1_JSON.open("r", encoding="utf-8", newline=None) as f_res:
        input_data = json.load(f_res)
    return input_data


# ------------------------------------------------
# General forecast
# ------------------------------------------------


def test_singleton_instance(provider):
    """Test that PVForecastForecast behaves as a singleton."""
    another_instance = PVForecastImport()
    assert provider is another_instance


def test_invalid_provider(provider, config_eos):
    """Test requesting an unsupported provider."""
    settings = {
        "pvforecast": {
            "provider": "<invalid>",
            "pvforecastimport": {
                "import_file_path": str(FILE_TESTDATA_PVFORECASTIMPORT_1_JSON),
            },
        }
    }
    with pytest.raises(ValueError, match="not a valid PV forecast provider"):
        config_eos.merge_settings_from_dict(settings)


# ------------------------------------------------
# Import
# ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start_datetime, from_file",
    [
        ("2024-11-10 00:00:00", True),  # No DST in Germany
        ("2024-08-10 00:00:00", True),  # DST in Germany
        ("2024-03-31 00:00:00", True),  # DST change in Germany (23 hours/ day)
        ("2024-10-27 00:00:00", True),  # DST change in Germany (25 hours/ day)
        ("2024-11-10 00:00:00", False),  # No DST in Germany
        ("2024-08-10 00:00:00", False),  # DST in Germany
        ("2024-03-31 00:00:00", False),  # DST change in Germany (23 hours/ day)
        ("2024-10-27 00:00:00", False),  # DST change in Germany (25 hours/ day)
    ],
)
async def test_import(provider, sample_import_1_json, start_datetime, from_file, config_eos):
    """Test fetching forecast from import."""
    key = "pvforecast_ac_power"
    ems_eos = get_ems()
    ems_eos.set_start_datetime(to_datetime(start_datetime, in_timezone="Europe/Berlin"))
    if from_file:
        config_eos.pvforecast.pvforecastimport.import_json = None
        assert config_eos.pvforecast.pvforecastimport.import_json is None
    else:
        config_eos.pvforecast.pvforecastimport.import_file_path = None
        assert config_eos.pvforecast.pvforecastimport.import_file_path is None
    await provider.delete_by_datetime(start_datetime=None, end_datetime=None)

    # Call the method
    await provider.update_data()

    # Assert: Verify the result is as expected
    assert provider.ems_start_datetime is not None
    assert provider.total_hours is not None
    assert compare_datetimes(provider.ems_start_datetime, ems_eos.start_datetime).equal

    expected_values = sample_import_1_json[key]
    result_values = await provider.key_to_array(
        key=key,
        start_datetime=provider.ems_start_datetime,
        end_datetime=provider.ems_start_datetime + to_duration(f"{len(expected_values)} hours"),
        interval=to_duration("1 hour"),
    )
    # Allow for some difference due to value calculation on DST change
    npt.assert_allclose(result_values, expected_values, rtol=0.001)


class TestImportOnAnotherTimeGrid:
    """An import replaces the values of an earlier import within its intervals."""

    KEY = "pvforecast_ac_power"

    async def _missing(self, provider, start):
        values = await bounded_forecast_array(
            provider,
            key=self.KEY,
            start_datetime=start,
            end_datetime=start.add(hours=24),
            interval=to_duration(900),
        )
        return int(np.isnan(values).sum())

    @pytest.mark.asyncio
    async def test_default_start_on_quarter_hours(self, provider, config_eos):
        data = {self.KEY: [1000.0 + i for i in range(48)]}
        config_eos.merge_settings_from_dict(
            {
                "pvforecast": {
                    "pvforecastimport": {"import_file_path": None, "import_json": json.dumps(data)}
                }
            }
        )
        for clock in ("10:00", "10:15", "10:30", "10:45", "11:00"):
            start = get_ems().set_start_datetime(
                to_datetime(f"2026-12-21 {clock}:00"), interval_seconds=900
            )
            await provider.update_data(force_enable=True, force_update=True)
            assert await self._missing(provider, start) == 0

    @pytest.mark.asyncio
    async def test_null_and_other_keys_keep_stored_values(self, provider):
        start = to_datetime("2026-12-21 10:00:00")
        await provider.import_from_dict(
            {
                "start_datetime": start,
                "interval": "15 minutes",
                self.KEY: [float(i) for i in range(8)],
                "pvforecast_dc_power": [float(i) for i in range(8)],
            }
        )
        await provider.import_from_dict({"start_datetime": start, self.KEY: [500.0, None]})
        series = await provider.key_to_raw_series(self.KEY)
        assert series.to_list() == [500.0, *(float(i) for i in range(1, 8))]
        assert len(await provider.key_to_raw_series("pvforecast_dc_power")) == 8

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stored_from, imported_from, hours, expected",
        [
            (-70, 45, 1, [5000.0] * 3 + [0.0]),
            # Fewer gaps in the past do not make up for one ahead.
            (-225, -180, 4, [0.0] + [5000.0] * 3),
            (-225, -180, 3, [5000.0] * 4),
        ],
    )
    async def test_import_leaves_no_gap_ahead(
        self, provider, stored_from, imported_from, hours, expected
    ):
        """An import that starts before or after the current time leaves no gap ahead."""
        start = get_ems().set_start_datetime(interval_seconds=3600)
        for minutes, power in ((stored_from, [5000.0] * 14), (imported_from, [0.0] * hours)):
            await provider.import_from_dataframe(
                pd.DataFrame({self.KEY: power}),
                start_datetime=start.add(minutes=minutes),
                interval=to_duration("1 hour"),
            )
        values = await bounded_forecast_array(
            provider,
            key=self.KEY,
            start_datetime=start,
            end_datetime=start.add(hours=1),
            interval=to_duration(900),
        )
        np.testing.assert_allclose(values, expected)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "source, stored_grid, hours, expected",
        [
            ("dataframe with datetime index", (0, 15), 3, [3750.0] * 3 + [5000.0] * 3),
            ("dataframe with datetime index", (0, 15), 4, [0.0] * 4 + [5000.0] * 2),
            ("dataframe", (0, 15), 4, [0.0] * 4 + [5000.0] * 2),
            ("dict", (0, 15), 3, [3750.0] * 3 + [5000.0] * 3),
            ("dict", (0, 15), 4, [0.0] * 4 + [5000.0] * 2),
            # Hourly values from a quarter past. The last one replaced leaves a gap of 15 minutes,
            # a single one is not worth it, also if there are fewer gaps before the import then.
            ("dataframe", (-45, 60), 4, [0.0] * 4 + [np.nan, 5000.0]),
            ("dict", (-165, 60), 2, [0.0] * 2 + [np.nan] + [5000.0] * 3),
            ("dataframe", (-165, 60), 1, [3750.0] + [5000.0] * 5),
        ],
    )
    async def test_import_on_another_time_grid(
        self, provider, config_eos, source, stored_grid, hours, expected
    ):
        """Hourly values replace stored ones on another time grid without additional gaps."""
        # Daylight saving time ends after the first hour and repeats it.
        config_eos.merge_settings_from_dict({"general": {"timezone": "Europe/Berlin"}})
        start = to_datetime("2026-10-25T00:00:00Z", in_timezone="Europe/Berlin")

        async def import_values(start, values, minutes):
            frame = pd.DataFrame({self.KEY: values})
            if source == "dict":
                await provider.import_from_dict(
                    {
                        "start_datetime": start,
                        "interval": f"{minutes} minutes",
                        self.KEY: values,
                    }
                )
            elif source == "dataframe with datetime index":
                frame.index = pd.date_range(
                    start.isoformat(), periods=len(values), freq=f"{minutes}min"
                )
                await provider.import_from_dataframe(frame)
            else:
                await provider.import_from_dataframe(
                    frame, start_datetime=start, interval=to_duration(f"{minutes} minutes")
                )

        offset, minutes = stored_grid
        await import_values(start.add(minutes=offset), [5000.0] * 24, minutes)
        await import_values(start, [0.0] * hours, 60)
        values = await bounded_forecast_array(
            provider,
            key=self.KEY,
            start_datetime=start,
            end_datetime=start.add(hours=6),
            interval=to_duration("1 hour"),
        )
        npt.assert_array_equal(values, expected)

    @pytest.mark.asyncio
    async def test_rejected_import_keeps_stored_values(self, provider):
        """A value that is not numeric rejects the import before any key is changed."""
        index = pd.date_range("2026-12-21T10:00:00Z", periods=24, freq="15min")
        old = pd.DataFrame({self.KEY: 5000.0, "pvforecast_dc_power": 5000.0}, index=index)
        await provider.import_from_dataframe(old)
        new = old[::4].astype(object) * 0
        new.iloc[-1, 1] = "abc"
        with pytest.raises(ValueError, match="pvforecast_dc_power"):
            await provider.import_from_dataframe(new)
        with pytest.raises(ValueError, match="pvforecast_dc_power"):
            await provider.import_from_dict(
                {"start_datetime": index[0], **new.to_dict(orient="list")}
            )
        for key in old.columns:
            assert (await provider.key_to_raw_series(key)).to_list() == [5000.0] * 24

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "minutes, kept",
        [
            ([0], range(15, 420, 15)),  # one timestamp has no known interval
            ([60, 0, 120, 90, 30], range(150, 420, 15)),  # unsorted
            ([0, 360], [*range(15, 360, 15), *range(375, 420, 15)]),  # a gap belongs to no value
            ([-17, 0, 60, 120, 180, 240, 300, 360], []),  # another first step
        ],
    )
    async def test_dataframe_replaces_only_its_intervals(self, provider, minutes, kept):
        """Values outside the intervals of the datetime index stay, at most one hour each."""
        start = to_datetime("2026-12-21 10:00:00")
        for value, offsets in ((5000.0, range(0, 420, 15)), (0.0, minutes)):
            index = pd.DatetimeIndex([start.add(minutes=offset) for offset in offsets])
            await provider.import_from_dataframe(pd.DataFrame({self.KEY: value}, index=index))
        series = await provider.key_to_raw_series(self.KEY)
        expected = {offset: 0.0 for offset in minutes} | {offset: 5000.0 for offset in kept}
        assert series.to_list() == [expected[offset] for offset in sorted(expected)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "local_times, expected",
        [
            (["2026-01-01 12:00", "2026-07-01 12:00"], {"01-01T11:00": 0, "07-01T10:00": 1}),
            # The end of daylight saving time repeats 02:00.
            (
                ["2026-10-25 01:00", "2026-10-25 02:00", "2026-10-25 02:00", "2026-10-25 03:00"],
                {"10-24T23:00": 0, "10-25T00:00": 1, "10-25T01:00": 2, "10-25T02:00": 3},
            ),
            (["2026-10-25 02:00", "2026-10-25 03:00"], {"10-25T01:00": 0, "10-25T02:00": 1}),
            # The clock goes back where the times do, also if they do not occur twice.
            (
                ["2026-10-25 02:00", "2026-10-25 02:30", "2026-10-25 02:00"],
                {"10-25T00:00": 0, "10-25T00:30": 1, "10-25T01:00": 2},
            ),
            (
                ["2026-10-25 02:05", "2026-10-25 02:35", "2026-10-25 02:10", "2026-10-25 02:40"],
                {"10-25T00:05": 0, "10-25T00:35": 1, "10-25T01:10": 2, "10-25T01:40": 3},
            ),
            # Newest first.
            (
                ["2026-10-25 03:00", "2026-10-25 02:10", "2026-10-25 02:35", "2026-10-25 02:05"],
                {"10-25T00:05": 3, "10-25T00:35": 2, "10-25T01:10": 1, "10-25T02:00": 0},
            ),
            # A step back outside of the repeated hour.
            (
                ["2026-10-25 02:00", "2026-10-25 02:00", "2026-10-25 03:00", "2026-10-25 01:00"],
                {"10-24T23:00": 3, "10-25T00:00": 0, "10-25T01:00": 1, "10-25T02:00": 2},
            ),
            # The start of daylight saving time skips 02:00 to 03:00. Not in ascending order.
            (
                ["2026-03-29 03:00", "2026-03-29 01:45", "2026-03-29 02:00", "2026-03-29 02:15"],
                {"03-29T00:45": 1, "03-29T01:00": 0},
            ),
        ],
    )
    async def test_dataframe_index_without_timezone(
        self, provider, config_eos, local_times, expected
    ):
        """An index without a time zone holds local times of the location, not UTC."""
        config_eos.merge_settings_from_dict({"general": {"timezone_override": "Europe/Berlin"}})
        frame = pd.DataFrame({self.KEY: range(len(local_times))}, index=pd.to_datetime(local_times))
        await provider.import_from_dataframe(frame)
        series = await provider.key_to_raw_series(self.KEY)
        assert {f"{time:%m-%dT%H:%M}": value for time, value in series.items()} == expected

    @pytest.mark.asyncio
    async def test_dataframe_index_at_another_location(self, provider, config_eos, caplog):
        """The clock changes are those of the location, also of several years in one dataframe."""
        config_eos.merge_settings_from_dict({"general": {"timezone_override": "Pacific/Auckland"}})
        times = ["02:05", "02:35", "02:10", "02:40"]
        local_times = [f"{day} {time}" for day in ("2026-04-05", "2025-04-06") for time in times]
        # Skipped in spring.
        local_times.append("2026-09-27 02:00")
        frame = pd.DataFrame({self.KEY: range(len(local_times))}, index=pd.to_datetime(local_times))
        with caplog.at_level("WARNING"):
            await provider.import_from_dataframe(frame)
        series = await provider.key_to_raw_series(self.KEY)
        expected = ["04-04T13:05", "04-04T13:35", "04-04T14:10", "04-04T14:40"]
        expected = [f"2026-{time}" for time in expected] + [
            f"2025-{time.replace('04-04', '04-05')}" for time in expected
        ]
        assert {f"{time:%Y-%m-%dT%H:%M}": value for time, value in series.items()} == {
            time: value for value, time in enumerate(expected)
        }
        assert "Ignoring 1 imported rows from 2026-09-27 02:00:00 on" in caplog.text

    @pytest.mark.asyncio
    async def test_dataframe_index_with_the_same_rows_twice(self, provider, config_eos):
        """The later rows win, also in the hour that is repeated in autumn."""
        config_eos.merge_settings_from_dict({"general": {"timezone_override": "Europe/Berlin"}})
        local_times = pd.to_datetime(["2026-10-25 02:00", "2026-10-25 02:30"] * 4)
        frame = pd.DataFrame({self.KEY: range(len(local_times))}, index=local_times)
        await provider.import_from_dataframe(frame)
        series = await provider.key_to_raw_series(self.KEY)
        assert {f"{time:%H:%M}": value for time, value in series.items()} == {
            "00:00": 4,
            "00:30": 5,
            "01:00": 6,
            "01:30": 7,
        }

    @pytest.mark.asyncio
    async def test_dataframe_index_with_missing_time(self, provider):
        """A missing time is an error, also next to 1970-01-01 00:00, which is stored as 0."""
        frame = pd.DataFrame({self.KEY: [0.0, 1.0]}, index=pd.DatetimeIndex(["1970-01-01", pd.NaT]))
        with pytest.raises(ValueError, match="Invalid datetime index"):
            await provider.import_from_dataframe(frame)

    @pytest.mark.asyncio
    async def test_dict_start_without_timezone(self, provider, config_eos):
        """A start as datetime object without a time zone is local time, as a string is."""
        config_eos.merge_settings_from_dict({"general": {"timezone_override": "Europe/Berlin"}})
        start = pd.Timestamp("2026-01-01 12:00")
        await provider.import_from_dict({"start_datetime": start, self.KEY: [1.0]})
        series = await provider.key_to_raw_series(self.KEY)
        assert series.index.tolist() == [pd.Timestamp("2026-01-01T11:00:00Z")]
