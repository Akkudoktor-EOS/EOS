"""Retrieves load forecast data from Akkudoktor load profiles."""

from typing import Optional

import numpy as np
from loguru import logger
from pydantic import Field, PrivateAttr

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.prediction.loadabc import LoadDataRecord, LoadProvider
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    compare_datetimes,
    to_datetime,
    to_duration,
)

# The load adjustment ignores meters whose common period ended longer ago than this.
LOAD_ADJUSTMENT_STALE_DAYS = 7

# Measurement history the load adjustment uses by default.
LOAD_ADJUSTMENT_DEFAULT_DAYS = 28

# The load adjustment drops the lowest and the highest difference from this many on.
LOAD_ADJUSTMENT_TRIM_MIN_COUNT = 5


def robust_mean_difference(differences: list[tuple[float, float]]) -> float:
    """Return the weighted mean difference, without the extremes if there are enough values.

    Args:
        differences (list[tuple[float, float]]): Difference and weight of every measured hour.

    Returns:
        float: The weighted mean, 0 without values.
    """
    if len(differences) >= LOAD_ADJUSTMENT_TRIM_MIN_COUNT:
        # Equal differences are ordered by weight, so the order of the input does not matter.
        differences = sorted(differences)[1:-1]
    if not differences:
        return 0.0
    return sum(value * weight for value, weight in differences) / sum(
        weight for _, weight in differences
    )


class LoadAkkudoktorCommonSettings(SettingsBaseModel):
    """Common settings for load data import from file."""

    loadakkudoktor_adjustment_days: int = Field(
        default=LOAD_ADJUSTMENT_DEFAULT_DAYS,
        gt=0,
        description="Maximum measurement history in days used by LoadAkkudoktorAdjusted.",
    )

    loadakkudoktor_year_energy_kwh: Optional[float] = Field(
        default=None,
        json_schema_extra={"description": "Yearly energy consumption (kWh).", "examples": [40421]},
    )


class LoadAkkudoktorDataRecord(LoadDataRecord):
    """Represents a load data record with extra fields for LoadAkkudoktor."""

    loadakkudoktor_mean_power_w: Optional[float] = Field(
        default=None, json_schema_extra={"description": "Predicted load mean value (W)."}
    )

    loadakkudoktor_std_power_w: Optional[float] = Field(
        default=None, json_schema_extra={"description": "Predicted load standard deviation (W)."}
    )


class LoadAkkudoktor(LoadProvider[LoadAkkudoktorDataRecord]):
    """Fetch Load forecast data from Akkudoktor load profiles."""

    records: list[LoadAkkudoktorDataRecord] = Field(
        default_factory=list,
        json_schema_extra={"description": "List of LoadAkkudoktorDataRecord records"},
    )

    @classmethod
    def provider_id(cls) -> str:
        """Return the unique identifier for the LoadAkkudoktor provider."""
        return "LoadAkkudoktor"

    def load_data(self) -> np.ndarray:
        """Loads data from the Akkudoktor load file."""
        load_file = self.config.package_root_path.joinpath("data/load_profiles.npz")
        data_year_energy = None
        try:
            file_data = np.load(load_file)
            profile_data = np.array(
                list(zip(file_data["yearly_profiles"], file_data["yearly_profiles_std"]))
            )
            # Calculate values in W by relative profile data and yearly consumption given in kWh
            data_year_energy = (
                profile_data * self.config.load.loadakkudoktor.loadakkudoktor_year_energy_kwh * 1000
            )
        except FileNotFoundError:
            error_msg = f"Error: File {load_file} not found."
            logger.error(error_msg)
            raise FileNotFoundError(error_msg)
        except Exception as e:
            error_msg = f"An error occurred while loading data: {e}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        return data_year_energy

    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        """Adds the load means and standard deviations."""
        data_year_energy = self.load_data()
        # We provide prediction starting at start of day, to be compatible to old system.
        # End date for prediction is prediction hours from now.
        date = self.ems_start_datetime.start_of("day")
        end_date = self.ems_start_datetime.add(hours=self.config.prediction.hours)
        while compare_datetimes(date, end_date).lt:
            # Extract mean (index 0) and standard deviation (index 1) for the given day and hour
            # Day indexing starts at 0, -1 because of that
            hourly_stats = data_year_energy[date.day_of_year - 1, :, date.hour]
            values = {
                "loadforecast_power_w": hourly_stats[0],
                "loadakkudoktor_mean_power_w": hourly_stats[0],
                "loadakkudoktor_std_power_w": hourly_stats[1],
            }
            await self.update_value(date, values)
            date += to_duration("1 hour")
        # We are working on fresh data (no cache), report update time
        self.update_datetime = to_datetime(in_timezone=self.config.general.timezone)


class LoadAkkudoktorAdjusted(LoadAkkudoktor):
    """Fetch Load forecast data from Akkudoktor load profiles with adjustment by measurements."""

    # End of the load meter period last warned about as stale (warned once).
    _stale_adjustment_reported_end: Optional[DateTime] = PrivateAttr(default=None)

    @classmethod
    def provider_id(cls) -> str:
        """Return the unique identifier for the LoadAkkudoktor provider."""
        return "LoadAkkudoktorAdjusted"

    async def _calculate_adjustment(
        self, data_year_energy: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Calculate weekday and week end adjustment from total load measurement data.

        Returns:
            weekday_adjust (np.ndarray): hourly adjustment for Monday to Friday.
            weekend_adjust (np.ndarray): hourly adjustment for Saturday and Sunday.
        """
        weekday_adjust = np.zeros(24)
        weekend_adjust = np.zeros(24)

        if not self.config.measurement.load_emr_keys:
            logger.info(
                "LoadAkkudoktorAdjusted: measurement.load_emr_keys is not configured - "
                "no load adjustment."
            )
            return (weekday_adjust, weekend_adjust)

        # Compare against the period every load meter reports, not the whole store:
        # other channels (PV, SoC) often reach further than the load meters.
        period = await self.measurement.keys_common_period(
            self.config.measurement.load_emr_keys, "LoadAkkudoktorAdjusted"
        )
        if period is None:
            return (weekday_adjust, weekend_adjust)
        min_dt, max_dt = period.first, period.last
        if compare_datetimes(
            max_dt.add(days=LOAD_ADJUSTMENT_STALE_DAYS), self.ems_start_datetime
        ).lt:
            # A week that old says nothing about the current load profile.
            message = (
                f"LoadAkkudoktorAdjusted: load meter '{period.last_key}' last reported at "
                f"{max_dt}, more than {LOAD_ADJUSTMENT_STALE_DAYS} days ago - no load "
                "adjustment."
            )
            if (
                self._stale_adjustment_reported_end is not None
                and compare_datetimes(self._stale_adjustment_reported_end, max_dt).equal
            ):
                logger.debug(message)
            else:
                self._stale_adjustment_reported_end = max_dt
                logger.warning(message)
            return (weekday_adjust, weekend_adjust)

        # Keep the hourly buckets on full hours (#1447).
        compare_end = max_dt.start_of("hour")
        compare_start = min_dt.start_of("hour")
        if compare_datetimes(compare_start, min_dt).lt:
            compare_start = compare_start.add(hours=1)
        history_days = self.config.load.loadakkudoktor.loadakkudoktor_adjustment_days
        if history_days <= compare_end.toordinal() - compare_start.toordinal():
            window_start = compare_end.subtract(days=history_days)
            if compare_datetimes(compare_start, window_start).lt:
                compare_start = window_start
        if not compare_datetimes(compare_start, compare_end).lt:
            # Less than one full hour of measurements - no adjustment yet
            return (weekday_adjust, weekend_adjust)
        compare_interval = to_duration("1 hour")

        try:
            load_total_kwh_array = await self.measurement.load_total_kwh(
                start_datetime=compare_start,
                end_datetime=compare_end,
                interval=compare_interval,
            )
        except ValueError as exc:
            self.measurement.report_conversion_failure(
                "LoadAkkudoktorAdjusted",
                f"Load adjustment: load meter energy conversion failed - no adjustment: {exc}",
            )
            return (weekday_adjust, weekend_adjust)
        self.measurement.clear_conversion_failure("LoadAkkudoktorAdjusted")
        missing_hours = int(np.isnan(load_total_kwh_array).sum())
        if missing_hours:
            logger.debug(
                f"Load adjustment: {missing_hours} of {len(load_total_kwh_array)} hours lack "
                "full load meter coverage and are skipped."
            )
        weekday_samples: list[list[tuple[float, float]]] = [[] for _ in range(24)]
        weekend_samples: list[list[tuple[float, float]]] = [[] for _ in range(24)]
        compare_dt = compare_start
        for i in range(len(load_total_kwh_array)):
            if np.isnan(load_total_kwh_array[i]):
                # Unknown load (meter gap): no information about this hour.
                compare_dt += compare_interval
                continue
            load_total_wh = load_total_kwh_array[i] * 1000
            hour = compare_dt.hour

            # Weight calculated by distance in days to the latest measurement
            weight = 1 / ((compare_end - compare_dt).days + 1)

            # Extract mean (index 0) and standard deviation (index 1) for the given day and hour
            # Day indexing starts at 0, -1 because of that
            day_idx = compare_dt.day_of_year - 1
            hourly_stats = data_year_energy[day_idx, :, hour]

            samples = weekday_samples if compare_dt.day_of_week < 5 else weekend_samples
            samples[hour].append((load_total_wh - hourly_stats[0], weight))
            compare_dt += compare_interval

        for samples, adjustment in (
            (weekday_samples, weekday_adjust),
            (weekend_samples, weekend_adjust),
        ):
            for hour, observations in enumerate(samples):
                adjustment[hour] = robust_mean_difference(observations)

        return (weekday_adjust, weekend_adjust)

    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        """Adds the load means and standard deviations."""
        data_year_energy = self.load_data()
        weekday_adjust, weekend_adjust = await self._calculate_adjustment(data_year_energy)
        # We provide prediction starting at start of day, to be compatible to old system.
        # End date for prediction is prediction hours from now.
        date = self.ems_start_datetime.start_of("day")
        end_date = self.ems_start_datetime.add(hours=self.config.prediction.hours)
        while compare_datetimes(date, end_date).lt:
            # Extract mean (index 0) and standard deviation (index 1) for the given day and hour
            # Day indexing starts at 0, -1 because of that
            hourly_stats = data_year_energy[date.day_of_year - 1, :, date.hour]
            values = {
                "loadakkudoktor_mean_power_w": hourly_stats[0],
                "loadakkudoktor_std_power_w": hourly_stats[1],
            }
            if date.day_of_week < 5:
                # Monday to Friday (0..4)
                value_adjusted = hourly_stats[0] + weekday_adjust[date.hour]
            else:
                # Saturday, Sunday (5, 6)
                value_adjusted = hourly_stats[0] + weekend_adjust[date.hour]
            values["loadforecast_power_w"] = max(0, value_adjusted)
            await self.update_value(date, values)
            date += to_duration("1 hour")
        # We are working on fresh data (no cache), report update time
        self.update_datetime = to_datetime(in_timezone=self.config.general.timezone)
