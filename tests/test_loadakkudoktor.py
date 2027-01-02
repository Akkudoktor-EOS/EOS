import asyncio
from unittest.mock import patch

import numpy as np
import pendulum
import pytest
import pytest_asyncio
from pydantic import ValidationError

from akkudoktoreos.core.coreabc import get_ems, get_measurement
from akkudoktoreos.measurement.measurement import Measurement, MeasurementDataRecord
from akkudoktoreos.prediction.loadakkudoktor import (
    LoadAkkudoktor,
    LoadAkkudoktorAdjusted,
    LoadAkkudoktorCommonSettings,
    robust_mean_difference,
)
from akkudoktoreos.utils.datetimeutil import compare_datetimes, to_datetime, to_duration


@pytest.fixture
def loadakkudoktor(config_eos):
    """Fixture to initialise the LoadAkkudoktor instance."""
    settings = {
        "load": {
            "provider": "LoadAkkudoktor",
            "loadakkudoktor": {
                "loadakkudoktor_year_energy_kwh": "1000",
            },
        },
    }
    config_eos.merge_settings_from_dict(settings)
    assert config_eos.load.provider == "LoadAkkudoktor"
    assert config_eos.load.loadakkudoktor.loadakkudoktor_year_energy_kwh == 1000
    return LoadAkkudoktor()

@pytest.fixture
def loadakkudoktoradjusted(config_eos):
    """Fixture to initialise the LoadAkkudoktorAdjusted instance."""
    settings = {
        "load": {
            "provider": "LoadAkkudoktorAdjusted",
            "loadakkudoktor": {
                "loadakkudoktor_year_energy_kwh": "1000",
            },
        },
        "measurement": {
            "load_emr_keys": ["load0_mr", "load1_mr"]
        }
    }
    config_eos.merge_settings_from_dict(settings)
    assert config_eos.load.provider == "LoadAkkudoktorAdjusted"
    assert config_eos.load.loadakkudoktor.loadakkudoktor_year_energy_kwh == 1000
    # The adjustment ignores stale meter periods; run the tests next to their data.
    ems_class = type(get_ems())
    previous_start = ems_class._start_datetime
    get_ems().set_start_datetime(to_datetime("2024-01-02T00:00:00"))
    yield LoadAkkudoktorAdjusted()
    ems_class._start_datetime = previous_start

@pytest_asyncio.fixture
async def measurement_eos():
    """Fixture to initialise the Measurement instance."""
    # Load meter readings are in kWh
    measurement = get_measurement()
    # Another test of the same process can have left a measurement, e.g. of the current time.
    await measurement.delete_by_datetime()
    load0_mr = 500.0
    load1_mr = 500.0
    dt = to_datetime("2024-01-01T00:00:00")
    interval = to_duration("1 hour")
    for i in range(25):
        await measurement.insert_by_datetime(
            MeasurementDataRecord(
                date_time=dt,
                load0_mr=load0_mr,
                load1_mr=load1_mr,
            )
        )
        dt += interval
        # 0.05 kWh = 50 Wh
        load0_mr += 0.05
        load1_mr += 0.05
    min_dt = await measurement.min_datetime()
    max_dt = await measurement.max_datetime()
    assert min_dt is not None
    assert max_dt is not None
    assert compare_datetimes(min_dt, to_datetime("2024-01-01T00:00:00")).equal
    assert compare_datetimes(max_dt, to_datetime("2024-01-02T00:00:00")).equal
    return measurement


@pytest.fixture
def mock_load_profiles_file(tmp_path):
    """Fixture to create a mock load profiles file."""
    load_profiles_path = tmp_path / "load_profiles.npz"
    np.savez(
        load_profiles_path,
        yearly_profiles=np.random.rand(365, 24),  # Random load profiles
        yearly_profiles_std=np.random.rand(365, 24),  # Random standard deviation
    )
    return load_profiles_path


@pytest.mark.asyncio
class TestLoadAkkudoktor:

    async def test_loadakkudoktor_settings_validator(self):
        """Test the field validator for `loadakkudoktor_year_energy_kwh`."""
        settings = LoadAkkudoktorCommonSettings(loadakkudoktor_year_energy_kwh=1234)
        assert isinstance(settings.loadakkudoktor_year_energy_kwh, float)
        assert settings.loadakkudoktor_year_energy_kwh == 1234.0

        settings = LoadAkkudoktorCommonSettings(loadakkudoktor_year_energy_kwh=1234.56)
        assert isinstance(settings.loadakkudoktor_year_energy_kwh, float)
        assert settings.loadakkudoktor_year_energy_kwh == 1234.56

        with pytest.raises(ValidationError, match="loadakkudoktor_adjustment_days"):
            LoadAkkudoktorCommonSettings(loadakkudoktor_adjustment_days=0)

    async def test_loadakkudoktor_provider_id(self, loadakkudoktor):
        """Test the `provider_id` class method."""
        assert loadakkudoktor.provider_id() == "LoadAkkudoktor"

    @patch("akkudoktoreos.prediction.loadakkudoktor.np.load")
    async def test_load_data_from_mock(self, mock_np_load, mock_load_profiles_file, loadakkudoktor):
        """Test the `load_data` method."""
        # Mock numpy load to return data similar to what would be in the file
        mock_np_load.return_value = {
            "yearly_profiles": np.ones((365, 24)),
            "yearly_profiles_std": np.zeros((365, 24)),
        }

        # Test data loading
        data_year_energy = loadakkudoktor.load_data()
        assert data_year_energy is not None
        assert data_year_energy.shape == (365, 2, 24)

    async def test_load_data_from_file(self, loadakkudoktor):
        """Test `load_data` loads data from the profiles file."""
        data_year_energy = loadakkudoktor.load_data()
        assert data_year_energy is not None

    @patch("akkudoktoreos.prediction.loadakkudoktor.LoadAkkudoktor.load_data")
    async def test_update_data(self, mock_load_data, loadakkudoktor):
        """Test the `_update` method."""
        mock_load_data.return_value = np.random.rand(365, 2, 24)

        # Mock methods for updating values
        ems_eos = get_ems()
        ems_eos.set_start_datetime(pendulum.datetime(2024, 1, 1))

        # Assure there are no prediction records
        await loadakkudoktor.delete_by_datetime(start_datetime=None, end_datetime=None)
        assert len(loadakkudoktor) == 0

        # Execute the method
        await loadakkudoktor._update_data()

        # Validate that update_value is called
        assert len(loadakkudoktor) > 0


@pytest.mark.asyncio
class TestLoadAkkudoktorAdjusted:

    async def test_isolated_weekend_outlier(
        self, loadakkudoktoradjusted: LoadAkkudoktorAdjusted, empty_measurement: Measurement
    ) -> None:
        """The latest Sunday spike does not raise the usual weekend load."""
        config = loadakkudoktoradjusted.config
        config.measurement.load_emr_keys = ["load0_mr"]
        start = to_datetime("2024-01-01T00:00:00", in_timezone=config.general.timezone)
        total_wh = 0
        for hour in range(28 * 24 + 1):
            await empty_measurement.update_value(start.add(hours=hour), "load0_mr", total_wh / 1000)
            total_wh += 2500 if hour == 27 * 24 + 1 else 400

        _, weekend = await loadakkudoktoradjusted._calculate_adjustment(np.full((366, 2, 24), 400))
        assert weekend[1] == pytest.approx(0, abs=1e-9)

    async def test_trim_threshold(
        self, loadakkudoktoradjusted: LoadAkkudoktorAdjusted, empty_measurement: Measurement
    ) -> None:
        """Only hours with five valid residuals lose their extremes."""
        config = loadakkudoktoradjusted.config
        config.measurement.load_emr_keys = ["load0_mr"]
        start = to_datetime("2024-01-01T00:00:00", in_timezone=config.general.timezone)
        for day in (0, 5):
            await empty_measurement.update_value(start.add(days=day), "load0_mr", float(day))
        hourly_kwh = np.full(5 * 24, np.nan)
        for day, residual in enumerate([500, 100, 400, 200, 300]):
            hourly_kwh[day * 24 + 1] = residual / 1000
            if day != 2:
                hourly_kwh[day * 24 + 2] = residual / 1000
        with patch.object(type(empty_measurement), "load_total_kwh", return_value=hourly_kwh):
            weekday, _ = await loadakkudoktoradjusted._calculate_adjustment(np.zeros((366, 2, 24)))

        assert weekday[1] == pytest.approx((400 / 3 + 200 / 2 + 300) / (1 / 3 + 1 / 2 + 1))
        assert weekday[2] == pytest.approx((500 / 5 + 100 / 4 + 200 / 2 + 300) / (1 / 5 + 1 / 4 + 1 / 2 + 1))

    async def test_trim_is_independent_of_input_order(self) -> None:
        """Equal differences are trimmed the same way in chronological and reversed order."""
        differences = list(
            zip([0.0, 1000.0, 1000.0, 2000.0, 0.0], [1 / 5, 1 / 4, 1 / 3, 1 / 2, 1.0], strict=True)
        )
        expected = (1000 / 4 + 1000 / 3) / (1 / 4 + 1 / 3 + 1)

        assert robust_mean_difference(differences) == pytest.approx(expected)
        assert robust_mean_difference(differences[::-1]) == pytest.approx(expected)

    async def test_calculate_adjustment(self, loadakkudoktoradjusted, measurement_eos):
        """Test `_calculate_adjustment` for various scenarios."""
        data_year_energy = np.random.rand(365, 2, 24)

        # Check the test setup
        assert loadakkudoktoradjusted.measurement is measurement_eos
        min_dt = await measurement_eos.min_datetime()
        assert min_dt == to_datetime("2024-01-01T00:00:00")
        max_dt = await measurement_eos.max_datetime()
        assert max_dt == to_datetime("2024-01-02T00:00:00")
        # Use same calculation as in _calculate_adjustment
        compare_start = max_dt - to_duration("7 days")
        if compare_datetimes(compare_start, min_dt).lt:
            # Not enough measurements for 7 days - use what is available
            compare_start = min_dt
        compare_end = max_dt
        compare_interval = to_duration("1 hour")
        load_total_kwh_array = await measurement_eos.load_total_kwh(
            start_datetime=compare_start,
            end_datetime=compare_end,
            interval=compare_interval,
        )
        np.testing.assert_allclose(load_total_kwh_array, [0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])

        # Call the method and validate results
        weekday_adjust, weekend_adjust = await loadakkudoktoradjusted._calculate_adjustment(data_year_energy)
        assert weekday_adjust.shape == (24,)
        assert weekend_adjust.shape == (24,)

        data_year_energy = np.zeros((365, 2, 24))
        weekday_adjust, weekend_adjust = await loadakkudoktoradjusted._calculate_adjustment(data_year_energy)

        assert weekday_adjust.shape == (24,)
        expected = np.array(
            [
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
                100.0,
            ]
        )
        np.testing.assert_allclose(weekday_adjust, expected)

        assert weekend_adjust.shape == (24,)
        expected = np.array(
            [
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
            ]
        )
        np.testing.assert_array_equal(weekend_adjust, expected)

    async def test_provider_adjustments_with_mock_data(self, loadakkudoktoradjusted):
        """Test full integration of adjustments with mock data."""
        with patch(
            "akkudoktoreos.prediction.loadakkudoktor.LoadAkkudoktorAdjusted._calculate_adjustment"
        ) as mock_adjust:
            mock_adjust.return_value = (np.zeros(24), np.zeros(24))

            # Test execution
            await loadakkudoktoradjusted._update_data()
            assert mock_adjust.called



@pytest_asyncio.fixture
async def empty_measurement(config_eos):
    """Own, empty measurement store (the singleton is shared between tests)."""
    measurement = get_measurement()
    await measurement.delete_by_datetime(None, None)
    # Warn-once state lives on the shared singleton; start each test fresh.
    measurement._reported_warnings.clear()
    config_eos.merge_settings_from_dict(
        {"devices": {"max_batteries": 1, "batteries": {"storage": {"profile_adjustment": {"nominal_capacity_wh": 2000}}}}}
    )
    try:
        yield measurement
    finally:
        await measurement.delete_by_datetime(None, None)


async def _adjustment_window(adjusted, measurement):
    measurement_class = type(measurement)
    original = measurement_class.load_total_kwh
    calls = []

    async def spy(self, *args, **kwargs):
        calls.append(kwargs)
        return await original(self, *args, **kwargs)

    with patch.object(measurement_class, "load_total_kwh", spy):
        result = await adjusted._calculate_adjustment(np.random.rand(365, 2, 24))
    return result, calls


@pytest.mark.asyncio
async def test_adjustment_buckets_stay_on_full_hours(loadakkudoktoradjusted, empty_measurement):
    """A newer off-hour record (e.g. a device SoC) must not shift the hourly buckets (#1447)."""
    loadakkudoktoradjusted.config.load.loadakkudoktor.loadakkudoktor_adjustment_days = 1_000_000
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr"]
    start_dt = to_datetime("2024-01-01T00:00:00", in_timezone=loadakkudoktoradjusted.config.general.timezone)
    end_dt = to_datetime("2024-01-02T00:00:00", in_timezone=loadakkudoktoradjusted.config.general.timezone)
    for hour in range(25):
        await empty_measurement.update_value(start_dt.add(hours=hour), "load0_mr", 500.0 + hour)
    await empty_measurement.update_value(
        to_datetime("2024-01-02T00:11:00", in_timezone=loadakkudoktoradjusted.config.general.timezone),
        "storage-soc-factor", 0.42
    )
    _, calls = await _adjustment_window(loadakkudoktoradjusted, empty_measurement)
    assert calls
    assert calls[0]["start_datetime"] == start_dt
    assert calls[0]["end_datetime"] == end_dt

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "records",
    [
        [("14:15", "load0_mr", 1000.0), ("14:26", "storage-soc-factor", 0.42)],
        [("14:11", "storage-soc-factor", 0.42)],
    ],
)
async def test_adjustment_within_first_hour_returns_zero(
    loadakkudoktoradjusted, empty_measurement, records
):
    """Less than one full hour of data yields no adjustment instead of an error."""
    timezone = loadakkudoktoradjusted.config.general.timezone
    for time, key, value in records:
        time_dt = to_datetime(f"2026-08-01T{time}:00", in_timezone=timezone)
        await empty_measurement.update_value(time_dt, key, value)
    (weekday, weekend), calls = await _adjustment_window(loadakkudoktoradjusted, empty_measurement)
    assert calls == []
    assert not weekday.any() and not weekend.any()


@pytest.mark.asyncio
async def test_adjustment_skips_hours_without_load_meter_coverage(
    loadakkudoktoradjusted, empty_measurement
):
    """Hours the load meters do not cover are unknown and must not adjust the profile."""
    # A Monday, in the zone whose local hours the adjustment buckets.
    timezone = loadakkudoktoradjusted.config.general.timezone
    dt = to_datetime("2024-01-01T00:00:00", in_timezone=timezone)
    for hour in range(13):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)
        await empty_measurement.update_value(dt.add(hours=hour), "load1_mr", 500.0 + hour)
    # Another channel keeps the store going until midnight.
    await empty_measurement.update_value(dt.add(hours=24), "storage-soc-factor", 0.42)

    (weekday, weekend), calls = await _adjustment_window(loadakkudoktoradjusted, empty_measurement)

    assert calls
    assert np.isfinite(weekday).all() and np.isfinite(weekend).all()
    assert (weekday[:12] != 0.0).all()
    assert (weekday[12:] == 0.0).all()


@pytest.mark.asyncio
async def test_adjustment_falls_back_when_the_meter_conversion_fails(
    loadakkudoktoradjusted, empty_measurement, caplog
):
    """A broken meter history disables the adjustment instead of the load prediction.

    The failure is an error once per streak, not on every prediction run.
    """
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr"]
    dt = to_datetime("2024-01-01T00:00:00", in_timezone=loadakkudoktoradjusted.config.general.timezone)
    for hour in range(25):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)

    def failure_levels() -> set[str]:
        levels = {r.levelname for r in caplog.records if "conversion failed" in r.getMessage()}
        caplog.clear()
        return levels

    with caplog.at_level("DEBUG"):
        with patch.object(
            type(empty_measurement),
            "load_total_kwh",
            side_effect=ValueError("Overlapping source energy intervals."),
        ):
            weekday, weekend = await loadakkudoktoradjusted._calculate_adjustment(
                np.random.rand(365, 2, 24)
            )
            assert failure_levels() == {"ERROR"}
            await loadakkudoktoradjusted._calculate_adjustment(np.random.rand(365, 2, 24))
            assert failure_levels() == {"DEBUG"}
        # A successful conversion ends the streak.
        await loadakkudoktoradjusted._calculate_adjustment(np.random.rand(365, 2, 24))
        with patch.object(
            type(empty_measurement),
            "load_total_kwh",
            side_effect=ValueError("Overlapping source energy intervals."),
        ):
            await loadakkudoktoradjusted._calculate_adjustment(np.random.rand(365, 2, 24))
        assert failure_levels() == {"ERROR"}

    assert (weekday == 0.0).all() and (weekend == 0.0).all()


@pytest.mark.asyncio
async def test_adjustment_without_load_meters_is_zero(loadakkudoktoradjusted, empty_measurement):
    """Without configured load meters there is nothing to adjust from."""
    loadakkudoktoradjusted.config.measurement.load_emr_keys = None
    for day in (1, 2):
        await empty_measurement.update_value(
            to_datetime(f"2024-01-0{day}T00:00:00"), "storage-soc-factor", 0.5
        )

    (weekday, weekend), calls = await _adjustment_window(loadakkudoktoradjusted, empty_measurement)

    assert calls == []
    assert (weekday == 0.0).all() and (weekend == 0.0).all()


@pytest.mark.asyncio
async def test_adjustment_window_follows_the_load_meters(
    loadakkudoktoradjusted, empty_measurement
):
    """A load meter lagging behind other channels still gives its last 7 days."""
    loadakkudoktoradjusted.config.load.loadakkudoktor.loadakkudoktor_adjustment_days = 7
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr"]
    dt = to_datetime("2024-01-01T00:00:00", in_timezone=loadakkudoktoradjusted.config.general.timezone)
    for hour in range(10 * 24 + 1):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)
    # SoC keeps reporting three days after the load meter stopped.
    await empty_measurement.update_value(dt.add(days=13), "storage-soc-factor", 0.42)

    _, calls = await _adjustment_window(loadakkudoktoradjusted, empty_measurement)

    assert calls
    assert compare_datetimes(calls[0]["end_datetime"], dt.add(days=10)).equal
    assert compare_datetimes(calls[0]["start_datetime"], dt.add(days=3)).equal


@pytest.mark.asyncio
async def test_adjustment_ignores_a_stale_load_meter_period(
    loadakkudoktoradjusted, empty_measurement, caplog
):
    """A load meter that stopped long ago must not adjust today's profile with old weeks."""
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr"]
    dt = to_datetime("2024-01-01T00:00:00", in_timezone=loadakkudoktoradjusted.config.general.timezone)
    for hour in range(3 * 24 + 1):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)
    get_ems().set_start_datetime(dt.add(days=30))

    def stale_warnings() -> int:
        return sum(
            record.levelname == "WARNING"
            and "load meter 'load0_mr' last reported at" in record.getMessage()
            for record in caplog.records
        )

    with caplog.at_level("WARNING"):
        (weekday, weekend), calls = await _adjustment_window(
            loadakkudoktoradjusted, empty_measurement
        )
        first_run = stale_warnings()
        await _adjustment_window(loadakkudoktoradjusted, empty_measurement)

    assert calls == []
    assert (weekday == 0.0).all() and (weekend == 0.0).all()
    assert first_run > 0
    assert stale_warnings() == first_run


@pytest.mark.asyncio
async def test_adjustment_names_a_load_meter_without_readings(
    loadakkudoktoradjusted, empty_measurement, caplog
):
    """A configured load meter key without readings (e.g. a typo) is named in a warning."""
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr", "load0_mr_typo"]
    dt = to_datetime("2024-01-01T00:00:00")
    for hour in range(25):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)

    with caplog.at_level("WARNING"):
        (weekday, weekend), calls = await _adjustment_window(
            loadakkudoktoradjusted, empty_measurement
        )

    assert calls == []
    assert (weekday == 0.0).all() and (weekend == 0.0).all()
    assert "['load0_mr_typo'] have no valid readings" in caplog.text


@pytest.mark.asyncio
async def test_adjustment_names_a_replaced_load_meter(
    loadakkudoktoradjusted, empty_measurement, caplog
):
    """Meters that share no period (a replaced meter still configured) are named."""
    loadakkudoktoradjusted.config.measurement.load_emr_keys = ["load0_mr", "load1_mr"]
    dt = to_datetime("2024-01-01T00:00:00")
    for hour in range(25):
        await empty_measurement.update_value(dt.add(hours=hour), "load0_mr", 500.0 + hour)
        await empty_measurement.update_value(dt.add(days=2, hours=hour), "load1_mr", 900.0 + hour)

    with caplog.at_level("WARNING"):
        (weekday, weekend), calls = await _adjustment_window(
            loadakkudoktoradjusted, empty_measurement
        )

    assert calls == []
    assert (weekday == 0.0).all() and (weekend == 0.0).all()
    assert "meter 'load0_mr' last reported at" in caplog.text
    assert "the meters share no period" in caplog.text
